"""
Gateway: the connection layer (distributed-systems proposal: "Handles API requests and WebSocket
communication using Python and FastAPI").

Clients (Unity, bots, the load tester) connect only here, at ws://<gateway>/ws, with the same protocol as
the single-process server. For every client socket the gateway keeps one upstream socket to the game worker
that owns the client's match:

    START          pick the least-loaded live worker, open an upstream socket, forward the request
    JOIN           find the match's owner (Redis lease); if nobody owns it (its worker died) pick a live
                   worker, which wins the lease and rebuilds the match from the database. A worker that
                   answers "not_owner" lost a race: ask again
    QUEUE          hand the player to the matchmaker service (a ticket in Redis); MATCH_FOUND comes back
                   through this gateway's notification list and the client then JOINs with its token
    PING           answered here
    anything else  forwarded unchanged to the owner

Failover: when the upstream socket drops while the client is in a match (worker crash, lease moved,
worker draining), the gateway tells the client (NOTICE failover), waits for a new owner, re-JOINs with the
client's seat token and forwards the SNAPSHOT. The client keeps its socket; its view jumps to the
authoritative state, versioned by the action sequence number.

HTTP: the read-only routes of the single-process server (matches, replays, agents, models) served from
the shared database, plus /health, /metrics and /cluster for the whole deployment.
"""
import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Dict, List, Optional

import websockets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .. import matchmaking as MM
from ..rules import RULES_VERSION
from ..server import protocol as P
from ..server.app import add_read_routes, json_line_logging
from ..store import read_store, DEFAULT_DB, MatchStore, redact
from .coord import Coordinator, pick_worker

log = logging.getLogger("hexquest.gateway")

FAILOVER_DEADLINE_S = 45.0
ROUTE_DEADLINE_S = 20.0


class Upstream:
    def __init__(self, ws, worker_id: str):
        self.ws = ws
        self.worker_id = worker_id
        self.task: Optional[asyncio.Task] = None
        self.closing = False


class ClientSession:
    def __init__(self, gw: "Gateway", websocket: WebSocket):
        self.gw = gw
        self.client = websocket
        self.id = uuid.uuid4().hex[:8]
        self.up: Optional[Upstream] = None
        self.match_id: Optional[str] = None
        self.token: Optional[str] = None
        self.client_id = ""
        self.display_name = ""
        self.ticket: Optional[MM.Ticket] = None
        self.closed = False
        self.failing_over = False
        self.send_lock = asyncio.Lock()

    async def push(self, msg) -> None:
        if self.closed:
            return
        try:
            async with self.send_lock:
                if isinstance(msg, str):
                    await self.client.send_text(msg)
                else:
                    await self.client.send_json(P.stamp(msg))
        except Exception:
            self.closed = True

    # ------------------------------------------------------------------ client -> gateway

    async def handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
            kind = msg.get("type")
        except (ValueError, AttributeError):
            await self.push(P.error_message("invalid JSON", "bad_json"))
            return
        if kind in ("START", "JOIN", "QUEUE"):
            self.client_id = str(msg.get("client_id", "") or self.client_id)[:64]
            self.display_name = str(msg.get("display_name", "") or self.display_name)[:32]
        if kind in ("PING", "HEARTBEAT"):
            await self.push({"type": "PONG"})
        elif kind == "QUEUE":
            await self.leave_match()
            await self.enqueue(msg)
        elif kind == "CANCEL_QUEUE":
            await self.cancel_ticket(notify=True)
        elif kind == "START":
            await self.cancel_ticket(notify=False)
            await self.leave_match()
            await self.start(raw)
        elif kind == "JOIN":
            await self.cancel_ticket(notify=False)
            if self.up is not None and str(msg.get("match_id", "")) != self.match_id:
                await self.leave_match()
            if self.up is None:
                await self.route_join(str(msg.get("match_id", "")), raw)
            else:
                await self.forward(raw)
        elif self.up is not None:
            await self.forward(raw)
        elif not self.failing_over:
            await self.push(P.error_message(f"unexpected message '{kind}' (not in a match)", "unexpected"))

    async def forward(self, raw: str) -> None:
        up = self.up
        if up is None:
            return
        try:
            await up.ws.send(raw)
        except Exception:
            pass                        # the reader notices the dead socket and fails over

    # ------------------------------------------------------------------ matchmaking

    async def enqueue(self, msg: dict) -> None:
        await self.cancel_ticket(notify=False)
        t = MM.Ticket.new(msg.get("players", 4), msg.get("fill_after", MM.DEFAULT_FILL_AFTER),
                          self.client_id, self.display_name, gateway=self.gw.id)
        self.ticket = t
        self.gw.tickets[t.ticket_id] = self
        await self.gw.coord.add_ticket(t.to_dict())
        await self.push(MM.queued_message(t, await self.gw.coord.counts() or {t.players: 1}))

    async def cancel_ticket(self, notify: bool) -> None:
        t, self.ticket = self.ticket, None
        if t is None:
            return
        self.gw.tickets.pop(t.ticket_id, None)
        try:
            await self.gw.coord.remove_ticket(t.ticket_id)
        except Exception:
            pass
        if notify:
            await self.push({"type": "QUEUE_CANCELLED", "ticket_id": t.ticket_id})

    async def matched(self, msg: dict) -> None:
        self.ticket = None
        await self.push(msg)

    # ------------------------------------------------------------------ routing to workers

    async def _open(self, worker: dict) -> Optional[Upstream]:
        try:
            ws = await asyncio.wait_for(websockets.connect(worker["url"], max_size=None, open_timeout=5,
                                                           ping_interval=5, ping_timeout=10), 6)
        except Exception as e:
            log.warning("cannot reach worker %s at %s: %s", worker["id"], worker["url"], e)
            return None
        return Upstream(ws, worker["id"])

    def _attach(self, up: Upstream) -> None:
        self.up = up
        up.task = asyncio.get_running_loop().create_task(self._pump(up))

    async def start(self, raw: str) -> None:
        tried = set()
        for _ in range(4):
            worker = pick_worker(await self.gw.coord.workers(), tuple(tried), self.gw.recent_placements())
            if worker is None:
                break
            tried.add(worker["id"])
            up = await self._open(worker)
            if up is None:
                continue
            await up.ws.send(raw)
            self._attach(up)
            self.gw.counters["matches_routed"] += 1
            self.gw.placed(worker["id"])
            return
        await self.push(P.error_message("No game worker is available right now. Try again in a moment.",
                                        "no_workers"))

    async def _choose(self, match_id: str, exclude: tuple) -> Optional[dict]:
        owner = await self.gw.coord.owner(match_id)
        if owner:
            w = await self.gw.coord.worker(owner)
            return w                     # None: the owner died but its lease has not expired yet -> wait
        return pick_worker(await self.gw.coord.workers(), exclude, self.gw.recent_placements())

    async def route_join(self, match_id: str, raw: str, deadline_s: float = ROUTE_DEADLINE_S,
                         quiet: bool = False) -> bool:
        """Connect to the match's owner (or a worker that can take it over) and JOIN there."""
        deadline = time.monotonic() + deadline_s
        exclude: tuple = ()
        while time.monotonic() < deadline and not self.closed:
            worker = await self._choose(match_id, exclude)
            if worker is None:
                await asyncio.sleep(0.25)
                continue
            up = await self._open(worker)
            if up is None:
                exclude = (worker["id"],)
                await asyncio.sleep(0.25)
                continue
            try:
                await up.ws.send(raw)
                while True:
                    first = json.loads(await asyncio.wait_for(up.ws.recv(), 15))
                    if first.get("type") in ("JOINED", "ERROR"):
                        break
            except Exception:
                await self._close_up(up)
                await asyncio.sleep(0.25)
                continue
            if first.get("type") == "ERROR":
                await self._close_up(up)
                code = first.get("code")
                if code == "not_owner":
                    await asyncio.sleep(0.2)                     # lost a race for the lease: ask again
                    continue
                if code in ("server_error", "persistence_failure") or (quiet and code == "no_such_match"):
                    await asyncio.sleep(0.5)                     # transient while a worker restores it
                    continue
                if not quiet:
                    await self.push(first)
                return False
            self.match_id, self.token = first.get("match_id"), first.get("token")
            await self.push({**first, "worker": up.worker_id})
            self._attach(up)
            return True
        if not quiet:
            await self.push(P.error_message("The match could not be reached on any game worker.", "no_workers"))
        return False

    async def _pump(self, up: Upstream) -> None:
        """Worker -> client. When the worker goes away, move the client to the match's new owner."""
        try:
            async for raw in up.ws:
                if isinstance(raw, bytes):
                    raw = raw.decode()
                if '"JOINED"' in raw:
                    try:
                        j = json.loads(raw)
                        if j.get("type") == "JOINED":
                            self.match_id, self.token = j.get("match_id"), j.get("token")
                    except ValueError:
                        pass
                await self.push(raw)
        except Exception:
            pass
        if up.closing or self.closed or self.up is not up:
            return
        self.up = None
        if self.match_id and self.token:
            await self.failover(up.worker_id)
        else:
            await self.push(P.error_message("Lost the connection to the game worker.", "worker_lost"))

    async def failover(self, lost_worker: str) -> None:
        self.failing_over = True
        t0 = time.monotonic()
        self.gw.counters["failovers_started"] += 1
        await self.push({"type": "NOTICE", "code": "failover",
                         "message": "Game server lost - moving your match to another server..."})
        join = json.dumps({"type": "JOIN", "match_id": self.match_id, "token": self.token,
                           "client_id": self.client_id, "display_name": self.display_name})
        ok = await self.route_join(self.match_id, join, FAILOVER_DEADLINE_S, quiet=True)
        self.failing_over = False
        if ok:
            dt = time.monotonic() - t0
            self.gw.failover_times.append(dt)
            self.gw.counters["failovers_ok"] += 1
            await self.push({"type": "NOTICE", "code": "recovered", "seconds": round(dt, 2),
                             "message": f"Match restored on another server ({dt:.1f} s)"})
            log.info("session %s: match %s moved from %s in %.2fs", self.id, self.match_id, lost_worker, dt)
        else:
            self.gw.counters["failovers_failed"] += 1
            await self.push(P.error_message("The game server was lost and the match could not be restored.",
                                            "worker_lost"))

    async def _close_up(self, up: Optional[Upstream]) -> None:
        if up is None:
            return
        up.closing = True
        try:
            await up.ws.close()
        except Exception:
            pass

    async def leave_match(self) -> None:
        up, self.up = self.up, None
        self.match_id = self.token = None
        await self._close_up(up)

    async def close(self) -> None:
        self.closed = True
        await self.cancel_ticket(notify=False)
        await self.leave_match()


class Gateway:
    def __init__(self, coord: Coordinator, store: MatchStore, gateway_id: str):
        self.coord = coord
        self.store = store
        self.id = gateway_id
        self.sessions: Dict[str, ClientSession] = {}
        self.tickets: Dict[str, ClientSession] = {}
        self.tasks: List[asyncio.Task] = []
        self.failover_times: List[float] = []
        self._placements: List[tuple] = []           # (time, worker) of matches this gateway placed
        self.started = time.time()
        self.counters = {"connections_total": 0, "matches_routed": 0, "failovers_started": 0,
                         "failovers_ok": 0, "failovers_failed": 0, "matched": 0}

    def placed(self, worker_id: str) -> None:
        self._placements.append((time.monotonic(), worker_id))

    def recent_placements(self) -> Dict[str, int]:
        """Matches placed in the last 2 s, which the workers' load reports may not show yet."""
        cutoff = time.monotonic() - 2.0
        self._placements = [p for p in self._placements if p[0] >= cutoff]
        out: Dict[str, int] = {}
        for _, w in self._placements:
            out[w] = out.get(w, 0) + 1
        return out

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.tasks = [loop.create_task(self._notifications()), loop.create_task(self._queue_status())]

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        for s in list(self.sessions.values()):
            await s.close()

    async def _notifications(self) -> None:
        while True:
            try:
                note = await self.coord.next_notification(self.id, timeout=1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("notification queue unavailable: %s", e)
                await asyncio.sleep(1.0)
                continue
            if not note:
                continue
            session = self.tickets.pop(note.get("ticket_id", ""), None)
            if session is not None:
                self.counters["matched"] += 1
                await session.matched(note["msg"])

    async def _queue_status(self) -> None:
        """Keep this gateway's tickets alive and tell waiting players how the queue looks."""
        while True:
            await asyncio.sleep(1.0)
            try:
                live = {tid: s for tid, s in self.tickets.items() if not s.closed and s.ticket is not None}
                await self.coord.refresh_tickets(sorted(live))
                if live:
                    counts = await self.coord.counts()
                    now = time.time()
                    for s in live.values():
                        await s.push(MM.queued_message(s.ticket, counts, now))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("queue status failed: %s", e)

    async def cluster(self) -> dict:
        workers = await self.coord.workers()
        running = await self.coord.running()
        owners = await self.coord.owners(running)
        return {"gateway": self.id, "workers": workers,
                "running_matches": [{"match_id": m, "owner": o} for m, o in sorted(owners.items())],
                "orphaned": sorted(m for m, o in owners.items() if o is None),
                "queue": {str(k): v for k, v in (await self.coord.counts()).items()},
                "matchmaker_leader": await self.coord.leader("matchmaker"),
                "matchmaking": await self.coord.mm_stats()}


def create_gateway_app(coord: Coordinator, db: Optional[str] = None, gateway_id: Optional[str] = None) -> FastAPI:
    json_line_logging()
    store = MatchStore(db or DEFAULT_DB)
    gw = Gateway(coord, store, gateway_id or os.environ.get("HEXQUEST_GATEWAY_ID") or "gw-" + uuid.uuid4().hex[:6])

    @asynccontextmanager
    async def lifespan(_app):
        await gw.start()
        log.info("gateway %s up, db=%s", gw.id, redact(store.path))
        yield
        await gw.stop()

    app = FastAPI(title="HexQuest gateway", lifespan=lifespan)
    app.state.gateway, app.state.store = gw, store

    @app.get("/health")
    async def health():
        redis_ok = await coord.ping()
        db_ok = store.ping()
        workers = await coord.workers() if redis_ok else []
        return {"ok": redis_ok and db_ok and bool(workers), "role": "gateway", "gateway": gw.id,
                "rules_version": RULES_VERSION, "protocol_version": P.PROTOCOL_VERSION,
                "redis": "ok" if redis_ok else "error", "db": "ok" if db_ok else "error", "db_kind": store.kind,
                "workers": len(workers), "uptime_s": round(time.time() - gw.started),
                "matches_live": sum(int(w.get("matches_live", 0)) for w in workers),
                **({"read_replica": app.state.reads.status()} if app.state.reads is not store else {})}

    @app.get("/metrics")
    async def metrics():
        workers = await coord.workers()
        ft = sorted(gw.failover_times)
        return {"gateway": gw.id, **gw.counters, "sessions_open": len(gw.sessions), "tickets_waiting": len(gw.tickets),
                "failover_p50_s": round(ft[len(ft) // 2], 2) if ft else 0.0,
                "failover_max_s": round(ft[-1], 2) if ft else 0.0,
                "workers": len(workers),
                "matches_live": sum(int(w.get("matches_live", 0)) for w in workers),
                "actions": sum(int(w.get("actions", 0)) for w in workers),
                "per_worker": [{k: w.get(k) for k in ("id", "matches_live", "connections_open", "actions",
                                                      "capacity", "draining", "persist_ms")} for w in workers],
                "matchmaking": await coord.mm_stats()}

    @app.get("/cluster")
    async def cluster():
        return await gw.cluster()

    async def gossiped_hall():
        return await coord.crdt_states("hall_of_fame")

    reads = read_store(store)
    app.state.reads = reads
    add_read_routes(app, reads, gossiped_hall)

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        await websocket.accept()
        s = ClientSession(gw, websocket)
        gw.sessions[s.id] = s
        gw.counters["connections_total"] += 1
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    await s.handle(raw)
                except WebSocketDisconnect:
                    raise
                except Exception as e:
                    log.exception("gateway error")
                    await s.push(P.error_message(f"gateway error: {e}", "server_error"))
        except WebSocketDisconnect:
            pass
        finally:
            gw.sessions.pop(s.id, None)
            await s.close()

    return app
