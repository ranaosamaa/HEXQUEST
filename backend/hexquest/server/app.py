"""
Run:  uvicorn hexquest.server.app:app --port 8765
Unity connects to ws://127.0.0.1:8765/ws

This is the single-process server: connection layer, matchmaking and game execution in one process.
The distributed deployment (hexquest.dist: gateway + matchmaker + several game workers + Redis +
PostgreSQL) reuses create_app() for every game worker and add_read_routes() for the gateway, and speaks
exactly the same protocol to the client.

HTTP (read-only, used by the Unity menus, the agent inspector and operations):
    GET /health                    liveness + database check (used by Docker / smoke tests)
    GET /metrics                   counters: matches, connections, actions
    GET /agents                    agent catalogue and the deployed Learner model version
    GET /models                    model registry (versioned Learner checkpoints)
    GET /training/curve            learning curve of the deployed model (training_log.csv)
    GET /matches?limit=&status=    saved matches, newest first
    GET /matches/{id}              full record: seats, actions, events, seat changes, decisions
    GET /matches/{id}/replay       frames for the replay viewer (re-simulated, hash-checked)
    GET /halloffame                wins per champion, merged from every server's CRDT replica
    GET /rules/ask?q=              "Ask the Rulebook": retrieval-augmented answer with its sources
    GET /agents/types              where every agent sits in the agent taxonomy (inspector, documentation)

WebSocket messages: see protocol.py. QUEUE / CANCEL_QUEUE (matchmaking) are handled here by an
in-process matchmaker; in the distributed deployment the gateway hands them to the matchmaker service.

Environment: HEXQUEST_DB (SQLite path or postgresql:// URL), HEXQUEST_READ_DB (optional hot-standby replica
for the read-only routes), HEXQUEST_AGENT_DELAY (seconds between agent moves), HEXQUEST_LOG_LEVEL.
"""
import asyncio
import csv
import json
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect

from .. import matchmaking as MM
from ..agents import AGENT_TYPES, CATALOGUE, LEARNING_AGENT_COMPONENTS, display_name
from ..crdt import HALL_OF_FAME, merged
from .. import llm, rulebook
from ..agents.model_io import resolve_model
from ..rules import RULES_VERSION
from ..store import DEFAULT_DB, MatchStore, read_store, redact, replay_frames
from . import protocol as P
from .session import Conn, MatchManager

MODELS_DIR = Path(__file__).resolve().parents[2] / "models"
log = logging.getLogger("hexquest.server")


def json_line_logging() -> None:
    """Structured logs: one JSON object per line on stderr (picked up by Docker / the host)."""
    if getattr(json_line_logging, "done", False):
        return

    class Fmt(logging.Formatter):
        def format(self, r):
            return json.dumps({"t": round(r.created, 3), "level": r.levelname, "logger": r.name,
                               "msg": r.getMessage(), **({"exc": self.formatException(r.exc_info)} if r.exc_info else {})})

    h = logging.StreamHandler()
    h.setFormatter(Fmt())
    root = logging.getLogger("hexquest")
    root.addHandler(h)
    root.setLevel(os.environ.get("HEXQUEST_LOG_LEVEL", "INFO"))
    root.propagate = False
    json_line_logging.done = True


def _registry() -> dict:
    path = MODELS_DIR / "registry.json"
    if path.is_file():
        with open(path) as f:
            return json.load(f)
    return {"models": []}


def _curve(path: Path) -> list:
    if not path.is_file():
        return []
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        out.append({"games": int(r["games"]), "win_vs_greedy": float(r["win_vs_greedy"]),
                    "ci_lo": float(r["ci_lo"]), "ci_hi": float(r["ci_hi"]),
                    "margin_vs_greedy": float(r["margin_vs_greedy"]), "win_vs_random": float(r["win_vs_random"]),
                    "best": r.get("best") in ("True", "true", "1")})
    return out


def _replay_payload(store: MatchStore, match_id: str) -> dict:
    match = store.get_match(match_id)
    if match is None:
        raise KeyError(match_id)
    names = match["settings"].get("seat_names") or []
    seats = []
    for row in match["seats"]:
        i = row["seat"]
        human = row["controller_type"] == "human"
        name = names[i] if i < len(names) and names[i] else (
            f"Hero {i + 1}" if human else display_name(row["agent_name"] or "agent"))
        seats.append({"name": name, "seat_type": P.SEAT_HUMAN if human else P.SEAT_AGENT,
                      "controller_type": row["controller_type"], "controller_id": row["controller_id"],
                      "agent_spec": row["agent_name"], "model_version": row["model_version"], "connected": True})
    names = [s["name"] for s in seats]
    events = {}
    for e in store.events(match_id):
        events.setdefault(e["seq"], []).append(e["payload"])
    frames, verified = [], True
    for row, before, after, info, ok in replay_frames(store, match_id):
        verified &= ok
        state = P.state_message(after, match_id, seats)
        state["type"] = "STATE"
        frame = {"seq": 0, "state": state, "result": P.result_message(-1, P.PASS, True, "The quest begins"),
                 "events": [], "hash_ok": ok, "actor_type": ""}
        if row is not None:
            frame["seq"] = row["seq"]
            frame["actor_type"] = row["actor_type"]
            if row["action_type"] == 7:          # DROP marker
                frame["result"] = P.result_message(row["seat"], P.PASS, True, f"{names[row['seat']]} leaves the quest")
            else:
                action = (row["action_type"], row["src"], row["dst"])
                frame["result"] = P.result_for_action(before, names[row["seat"]], action, info, names,
                                                      row["actor_type"], row["seq"])
                if row["failure"]:
                    frame["result"]["summary"] += f"  ({row['failure']})"
            frame["events"] = [P.event_message(after, ev, k + 1, names) for k, ev in enumerate(events.get(row["seq"], []))]
        frames.append(frame)
    return {"match_id": match_id, "rules_version": match["rules_version"], "map_seed": match["map_seed"],
            "status": match["status"], "verified": verified, "frames": frames,
            "final_scores": match["final_scores"], "seat_changes": len(store.seat_changes(match_id))}


def add_read_routes(app: FastAPI, store, live_states: Optional[Callable[[], Awaitable[List[dict]]]] = None) -> None:
    """Read-only HTTP used by the Unity menus, the inspector and operations. Served by the single-process
    server and by the gateway (which reads the shared database). `store` may be a ReplicaReads (hot standby).
    `live_states` returns CRDT replica states that may be newer than the saved ones (this server's own
    replica, or what the workers gossip through Redis)."""

    @app.get("/agents")
    async def agents():
        _, model = resolve_model()
        return {"agents": [{"spec": k, "name": display_name(k), "description": v,
                            "agent_type": AGENT_TYPES[k]["type"], "architecture": AGENT_TYPES[k]["architecture"],
                            "model_version": model if k == "learner" else ""}
                           for k, v in CATALOGUE.items()]}

    @app.get("/agents/types")
    async def agent_types():
        return {"types": [{"spec": k, "name": display_name(k), **v} for k, v in AGENT_TYPES.items()],
                "learning_agent": LEARNING_AGENT_COMPONENTS}

    @app.get("/halloffame")
    async def hall_of_fame():
        states = list(store.load_crdt(HALL_OF_FAME))
        if live_states is not None:
            try:
                states += await live_states()
            except Exception:
                log.warning("live hall of fame states unavailable", exc_info=True)
        hall = merged(states)
        return {"leaders": hall.leaderboard(), "replicas": hall.replicas()}

    @app.get("/rules/ask")
    async def rules_ask(q: str = ""):
        return await asyncio.get_running_loop().run_in_executor(None, rulebook.ask, q)

    @app.get("/models")
    async def models():
        reg = _registry()
        _, deployed = resolve_model()
        return {"deployed": deployed, "models": reg.get("models", [])}

    @app.get("/training/curve")
    async def training_curve(model_id: str = ""):
        reg = _registry()
        path = MODELS_DIR / "training_log.csv"
        for m in reg.get("models", []):
            if model_id and m.get("model_id") == model_id and m.get("curve"):
                path = MODELS_DIR / m["curve"]
        _, deployed = resolve_model()
        return {"model_id": model_id or deployed, "points": _curve(path)}

    @app.get("/matches")
    async def matches(limit: int = 30, status: Optional[str] = None):
        rows = store.list_matches(min(max(1, limit), 200), status)
        return {"matches": [{"match_id": m["id"], "source": m["source"] or "", "status": m["status"],
                             "player_count": m["player_count"], "map_seed": m["map_seed"],
                             "rounds": m["rounds_planned"], "started_at": m["started_at"] or 0.0,
                             "n_actions": m["n_actions"], "final_scores": m["final_scores"],
                             "seats": [display_name(s["agent_name"]) if s["agent_name"] else "Player"
                                       for s in m["seats"]]}
                            for m in rows]}

    @app.get("/matches/{match_id}")
    async def match_detail(match_id: str):
        from ..replay import export_match
        if store.get_match(match_id) is None:
            raise HTTPException(404, "no such match")
        return export_match(store, match_id)

    @app.get("/matches/{match_id}/replay")
    async def match_replay(match_id: str):
        try:
            return _replay_payload(store, match_id)
        except KeyError:
            raise HTTPException(404, "no such match")


class LocalMatchmaker:
    """Matchmaking inside the single-process server: tickets live in memory, matches are created on the
    local MatchManager. (The distributed matchmaker keeps tickets in Redis and creates matches on the
    least-loaded game worker; both use hexquest.matchmaking for the grouping policy.)"""

    TICK = 0.25

    def __init__(self, manager: MatchManager):
        self.manager = manager
        self.waiting: Dict[str, tuple] = {}         # ticket id -> (Ticket, Conn)
        self.task: Optional[asyncio.Task] = None
        self.counters = {"tickets": 0, "matches": 0, "cancelled": 0}
        self.wait_times: List[float] = []

    async def enqueue(self, conn: Conn, msg: dict) -> None:
        old = getattr(conn, "ticket", None)
        if old:
            self.waiting.pop(old, None)
        t = MM.Ticket.new(msg.get("players", 4), msg.get("fill_after", MM.DEFAULT_FILL_AFTER),
                          conn.client_id, conn.display_name)
        conn.ticket = t.ticket_id
        self.waiting[t.ticket_id] = (t, conn)
        self.counters["tickets"] += 1
        await conn.push(MM.queued_message(t, self._counts()))
        if self.task is None or self.task.done():
            self.task = asyncio.get_running_loop().create_task(self._loop())

    async def cancel(self, conn: Conn, notify: bool = True) -> None:
        tid = getattr(conn, "ticket", None)
        if tid and self.waiting.pop(tid, None) is not None:
            self.counters["cancelled"] += 1
            if notify:
                await conn.push({"type": "QUEUE_CANCELLED", "ticket_id": tid})
        conn.ticket = None

    def _counts(self) -> Dict[int, int]:
        return MM.queue_counts([t for t, _ in self.waiting.values()])

    async def _loop(self) -> None:
        last_status = 0.0
        while self.waiting:
            await asyncio.sleep(self.TICK)
            for tid, (t, c) in list(self.waiting.items()):
                if not c.alive:
                    self.waiting.pop(tid, None)
            now = time.time()
            for group in MM.form_matches([t for t, _ in self.waiting.values()], now):
                conns = [self.waiting.pop(t.ticket_id)[1] for t in group]
                try:
                    match, tokens = await self.manager.create_reserved(
                        MM.start_for(group, random.randint(1, 10**6)), MM.humans_of(group))
                except Exception:
                    log.exception("matchmaking could not create a match")
                    for t, c in zip(group, conns):
                        await c.push(P.error_message("Matchmaking failed, please search again.", "matchmaking_failed"))
                    continue
                self.counters["matches"] += 1
                for t, c, tok in zip(group, conns, tokens):
                    self.wait_times.append(now - t.created)
                    c.ticket = None
                    await c.push(MM.found_message(t, match.match_id, tok["seat"], tok["token"], self.manager.worker_id))
            if now - last_status >= 1.0:
                last_status = now
                counts = self._counts()
                for t, c in list(self.waiting.values()):
                    await c.push(MM.queued_message(t, counts, now))
        self.wait_times = self.wait_times[-500:]


def create_app(agent_delay: float = 1.2, db: Optional[str] = None, ownership=None, worker_id: str = "local",
               on_startup: Optional[List[Callable[[FastAPI], Awaitable[None]]]] = None,
               on_shutdown: Optional[List[Callable[[FastAPI], Awaitable[None]]]] = None) -> FastAPI:
    """The game server. Used as-is for the single-process deployment, and by every game worker of the
    distributed deployment (with `ownership` = the worker's lease manager)."""
    json_line_logging()
    store = MatchStore(db or DEFAULT_DB)
    manager = MatchManager(store, agent_delay, ownership=ownership, worker_id=worker_id)
    matchmaker = LocalMatchmaker(manager)
    stats = {"connections": 0, "open_connections": 0, "started": time.time()}

    @asynccontextmanager
    async def lifespan(_app):
        log.info("server up, worker=%s db=%s", worker_id, redact(store.path))
        for fn in on_startup or []:
            await fn(_app)
        yield
        for fn in on_shutdown or []:
            await fn(_app)
        await manager.shutdown()
        log.info("server down")

    app = FastAPI(title="HexQuest server", lifespan=lifespan)
    app.state.manager, app.state.store, app.state.stats = manager, store, stats
    app.state.matchmaker = matchmaker

    @app.get("/health")
    async def health():
        db_ok = store.ping()
        return {"ok": db_ok, "role": "worker" if ownership is not None else "server", "worker": worker_id,
                "rules_version": RULES_VERSION, "protocol_version": P.PROTOCOL_VERSION,
                "db": "ok" if db_ok else "error", "db_kind": store.kind,
                "uptime_s": round(time.time() - stats["started"]),
                "matches_live": len(manager.live()),
                "llm": llm.status(),
                **({"read_replica": reads.status()} if reads is not store else {})}

    @app.get("/metrics")
    async def metrics():
        waits = sorted(matchmaker.wait_times)
        return {**manager.counters, "worker": worker_id, "connections_total": stats["connections"],
                "connections_open": stats["open_connections"],
                "matches_in_memory": len(manager.matches), "matches_live": len(manager.live()),
                "persist_ms": manager.persist_summary(),
                "matchmaking": {**matchmaker.counters, "waiting": len(matchmaker.waiting),
                                "wait_p50_s": round(waits[len(waits) // 2], 2) if waits else 0.0}}

    async def own_hall():
        return [manager.hall.state()]

    reads = read_store(store)
    add_read_routes(app, reads, own_hall)

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        await websocket.accept()
        conn = Conn(websocket.send_json, close=lambda code: websocket.close(code))
        stats["connections"] += 1
        stats["open_connections"] += 1
        try:
            while True:
                try:
                    msg = json.loads(await websocket.receive_text())
                    kind = msg.get("type")
                except (ValueError, AttributeError):
                    await conn.push(P.error_message("invalid JSON", "bad_json"))
                    continue
                try:
                    await _dispatch(conn, msg, kind)
                except WebSocketDisconnect:
                    raise
                except Exception as e:
                    log.exception("error handling %s", kind)
                    await conn.push(P.error_message(f"server error: {e}", "server_error"))
        except WebSocketDisconnect:
            pass
        finally:
            conn.alive = False
            stats["open_connections"] -= 1
            await matchmaker.cancel(conn, notify=False)
            if conn.match is not None:
                await conn.match.detach(conn)

    async def _dispatch(conn: Conn, msg: dict, kind):
        if kind in ("START", "JOIN", "QUEUE"):
            conn.client_id = str(msg.get("client_id", "") or conn.client_id)[:64]
            conn.display_name = str(msg.get("display_name", "") or conn.display_name)[:32]
        if kind == "QUEUE":
            await matchmaker.enqueue(conn, msg)
        elif kind == "CANCEL_QUEUE":
            await matchmaker.cancel(conn)
        elif kind == "START":
            await matchmaker.cancel(conn, notify=False)
            old = conn.match
            if old is not None:
                if old.is_host(conn) and old.status == "running":
                    await old.cancel("abandoned")        # the host restarted: the old match ends
                await old.detach(conn)
            await manager.create(conn, msg)
        elif kind == "JOIN":
            match, err = await manager.locate(str(msg.get("match_id", "")))
            if match is None:
                if err == "not_owner":                 # distributed: another worker runs it (gateway retries)
                    await conn.push(P.error_message("That match runs on another game worker.", "not_owner"))
                    return
                await conn.push(P.error_message("No such match (it may have finished or the code is wrong).",
                                                "no_such_match"))
                return
            if store is not None and conn.client_id:
                store.touch_player(conn.client_id, conn.display_name)
            seat = msg.get("seat")
            err = await match.attach(conn, msg.get("token") or None,
                                     int(seat) if isinstance(seat, int) else None,
                                     reason="reconnect" if msg.get("token") else "join")
            if err:
                await conn.push(P.error_message(f"Cannot join: {err.replace('_', ' ')}", err))
        elif kind == "ACTION" and conn.match is not None:
            await conn.match.handle_action(conn, msg)
        elif kind == "SEAT_REQUEST" and conn.match is not None:
            await conn.match.handle_seat_request(conn, msg)
        elif kind == "SYNC" and conn.match is not None:
            await conn.match.send_state(conn, "SNAPSHOT")
        elif kind in ("PING", "HEARTBEAT"):
            await conn.push({"type": "PONG"})
        else:
            await conn.push(P.error_message(f"unexpected message '{kind}'", "unexpected"))

    return app


def __getattr__(name):
    """`uvicorn hexquest.server.app:app` builds the server on first access, so importing this module
    (the gateway reuses add_read_routes) never opens a database by itself."""
    if name == "app":
        globals()["app"] = create_app(float(os.environ.get("HEXQUEST_AGENT_DELAY", "1.2")))
        return globals()["app"]
    raise AttributeError(name)
