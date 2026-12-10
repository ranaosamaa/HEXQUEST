"""
Game worker (distributed-systems proposal: "Game workers validate actions, manage turns, and maintain
individual match states. Multiple workers execute independent matches concurrently.")

A worker is the ordinary game server (hexquest.server.app.create_app: authoritative state, sequential
turn processing, persist-before-broadcast) plus cluster membership:

    heartbeat     every HEARTBEAT_S: publish load (live matches, connections, capacity) and renew the
                  lease of every match it runs
    commands      a Redis list per worker: "create" (a matchmade match), "recover" (take over a match
                  whose worker died), "drain"
    ownership     a match runs only where its lease is held. Creating one takes the lease; restoring one
                  must win it first; a lease found in another worker's hands evicts the local copy
    self-fencing  if the worker cannot reach Redis for most of a lease period it stops all its matches by
                  itself, because the supervisor may already be moving them elsewhere
    drain         on a clean shutdown the worker stops its matches and hands the leases back at once, so
                  they resume on other workers without waiting for the lease to expire

Clients never talk to a worker directly: the gateway proxies their WebSocket to the owner.
"""
import asyncio
import logging
import os
import socket
import time
from typing import Optional, Set

from ..server.app import create_app
from .coord import HEARTBEAT_S, Coordinator

log = logging.getLogger("hexquest.worker")


def default_url(port: int) -> str:
    host = os.environ.get("HEXQUEST_WORKER_HOST")
    if not host:
        try:
            host = socket.gethostbyname(socket.gethostname())     # the container's address under Docker
        except OSError:
            host = "127.0.0.1"
    return f"ws://{host}:{port}/ws"


class WorkerOwnership:
    """The MatchManager's view of the cluster: which matches this worker may run."""

    def __init__(self, coord: Coordinator, worker_id: str):
        self.coord = coord
        self.worker_id = worker_id
        self.owned: Set[str] = set()
        self.epochs = {}
        self.valid_until = {}             # match -> monotonic time until which our lease surely holds
        self.margin = 0.75                # trust a lease for 75% of its length after the last renewal
        self.accepting = True             # False while draining or dying: never take a match then

    def _valid(self, match_id: str, since: float) -> None:
        self.valid_until[match_id] = since + self.margin * self.coord.lease_ms / 1000.0

    async def claim(self, match_id: str) -> None:
        t = time.monotonic()
        self.epochs[match_id] = await self.coord.claim(match_id, self.worker_id)
        self.owned.add(match_id)
        self._valid(match_id, t)

    async def acquire(self, match_id: str) -> bool:
        if not self.accepting:
            return False
        t = time.monotonic()
        epoch = await self.coord.acquire(match_id, self.worker_id)
        if epoch is None:
            return False
        self.epochs[match_id] = epoch
        self.owned.add(match_id)
        self._valid(match_id, t)
        return True

    def renewed(self, match_ids, since: float) -> None:
        for m in match_ids:
            if m in self.owned:
                self._valid(m, since)

    def lost(self, match_id: str) -> None:
        self.owned.discard(match_id)
        self.valid_until.pop(match_id, None)

    def may_write(self, match_id: str) -> bool:
        return match_id in self.owned and time.monotonic() < self.valid_until.get(match_id, 0.0)

    def finished(self, match_id: str) -> None:
        self._release(match_id, finished=True)

    def abandon(self, match_id: str) -> None:
        """Could not restore it here: give the lease back but keep it on the supervisor's list."""
        self._release(match_id, finished=False)

    def _release(self, match_id: str, finished: bool) -> None:
        if match_id in self.owned:
            self.lost(match_id)
            try:
                asyncio.get_running_loop().create_task(
                    self.coord.release(match_id, self.worker_id, finished=finished))
            except RuntimeError:
                pass


class WorkerRuntime:
    def __init__(self, app, coord: Coordinator, ownership: WorkerOwnership, worker_id: str, url: str,
                 capacity: int):
        self.app = app
        self.coord = coord
        self.ownership = ownership
        self.worker_id = worker_id
        self.url = url
        self.capacity = capacity
        self.tasks = []
        self.draining = False
        self.crashed = False
        self.last_renew_ok = time.monotonic()
        self.started = time.time()
        self.counters = {"commands": 0, "recovered": 0, "self_fenced": 0, "leases_lost": 0}

    @property
    def manager(self):
        return self.app.state.manager

    def info(self) -> dict:
        m, st = self.manager, self.app.state.stats
        return {"id": self.worker_id, "url": self.url, "capacity": self.capacity, "pid": os.getpid(),
                "matches_live": len(m.live()), "connections_open": st["open_connections"],
                "actions": m.counters["actions"], "matches_created": m.counters["matches_created"],
                "matches_restored": m.counters["matches_restored"], "draining": self.draining,
                "persist_ms": m.persist_summary(), "started": self.started, **self.counters}

    async def start(self) -> None:
        await self.coord.heartbeat_worker(self.info())
        self.tasks = [asyncio.get_running_loop().create_task(self._heartbeat()),
                      asyncio.get_running_loop().create_task(self._commands())]
        log.info("worker %s registered at %s (capacity %d)", self.worker_id, self.url, self.capacity)

    async def _heartbeat(self) -> None:
        lease_s = self.coord.lease_ms / 1000.0
        while True:
            try:
                t = time.monotonic()
                await self.coord.heartbeat_worker(self.info())
                owned = sorted(self.ownership.owned)
                lost = await self.coord.renew(self.worker_id, owned)
                self.last_renew_ok = time.monotonic()
                self.ownership.renewed([m for m in owned if m not in lost], t)
                await self._gossip_hall()
                for m in lost:
                    self.counters["leases_lost"] += 1
                    self.ownership.lost(m)
                    await self.manager.evict(m, "lease taken by another worker")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("heartbeat failed: %s", e)
                if time.monotonic() - self.last_renew_ok > 0.8 * lease_s and self.ownership.owned:
                    # Cut off from the coordinator: our leases are about to expire and the supervisor will
                    # restart these matches elsewhere. Stop them here first (no split brain).
                    self.counters["self_fenced"] += len(self.ownership.owned)
                    for m in sorted(self.ownership.owned):
                        await self.manager.evict(m, "cannot renew lease (self-fencing)")
                        self.ownership.lost(m)
            await asyncio.sleep(HEARTBEAT_S)

    async def _gossip_hall(self) -> None:
        """Anti-entropy for the Hall of Fame CRDT: publish this replica's state, merge everyone else's."""
        hall = self.manager.hall
        try:
            await self.coord.publish_crdt("hall_of_fame", hall.replica, hall.state())
            for st in await self.coord.crdt_states("hall_of_fame"):
                if st.get("replica") != hall.replica:
                    hall.merge_state(st)
        except Exception as e:
            log.debug("hall of fame gossip skipped: %s", e)

    async def _commands(self) -> None:
        while True:
            try:
                cmd = await self.coord.next_command(self.worker_id, timeout=1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("command queue unavailable: %s", e)
                await asyncio.sleep(1.0)
                continue
            if cmd is None:
                continue
            self.counters["commands"] += 1
            try:
                reply = await self._handle(cmd)
            except Exception as e:
                log.exception("command %s failed", cmd.get("op"))
                reply = {"ok": False, "error": str(e)}
            if cmd.get("req"):
                try:
                    await self.coord.reply(cmd["req"], {"worker": self.worker_id, **reply})
                except Exception:
                    log.exception("could not reply to %s", cmd.get("op"))

    async def _handle(self, cmd: dict) -> dict:
        op = cmd.get("op")
        if op == "cfp":
            return self.bid(cmd.get("task") or {})
        if op == "reject-proposal":
            self.counters["bids_lost"] = self.counters.get("bids_lost", 0) + 1
            return {"ok": True}
        if op == "create":                                  # = accept-proposal in the Contract Net
            if self.draining:
                return {"ok": False, "error": "draining"}
            match, tokens = await self.manager.create_reserved(cmd.get("start") or {}, cmd.get("humans") or [])
            return {"ok": True, "match_id": match.match_id, "tokens": tokens}
        if op == "recover":
            if self.draining:
                return {"ok": False, "error": "draining"}
            m, err = await self.manager.locate(str(cmd.get("match_id", "")))
            if m is not None:
                self.counters["recovered"] += 1
            return {"ok": m is not None, "error": err or "", "seq": m.seq if m else 0}
        if op == "drain":
            await self.drain()
            return {"ok": True}
        if op == "ping":
            return {"ok": True}
        return {"ok": False, "error": "unknown_op"}

    def bid(self, task: dict) -> dict:
        """Contract Net participant: answer a call for proposals to host a match.

        refuse  when draining or full;
        propose otherwise, with a COST (lower is better) built from what this worker knows best about
                itself and the matchmaker cannot see precisely: its live load, its recent persistence
                latency (a slow database connection makes every move slower) and its open sockets.
        Bids are not binding: the award ("create") is checked again and may still be refused."""
        self.counters["cfps"] = self.counters.get("cfps", 0) + 1
        if self.draining:
            return {"ok": False, "performative": "refuse", "reason": "draining"}
        live = len(self.manager.live())
        free = self.capacity - live
        if free < 1:
            return {"ok": False, "performative": "refuse", "reason": "full"}
        p50 = float(self.manager.persist_summary().get("p50", 0.0))
        conns = int(self.app.state.stats.get("open_connections", 0))
        cost = live / self.capacity + 0.25 * min(1.0, p50 / 50.0) + 0.001 * conns
        return {"ok": True, "performative": "propose", "cost": round(cost, 4), "free": free,
                "persist_p50_ms": p50, "matches_live": live}

    async def drain(self) -> None:
        """Stop every match here and give the leases back so other workers resume them right away."""
        self.draining = True
        self.ownership.accepting = False
        for m in sorted(self.ownership.owned):
            await self.manager.evict(m, "worker draining")
            try:
                await self.coord.release(m, self.worker_id, finished=False)
            except Exception:
                pass
        self.ownership.owned.clear()

    async def stop(self) -> None:
        if self.crashed:
            return
        for t in self.tasks:
            t.cancel()
        try:
            await self.drain()
            await self.coord.remove_worker(self.worker_id)
        except Exception:
            log.exception("clean deregistration failed")
        log.info("worker %s stopped", self.worker_id)

    async def simulate_crash(self) -> None:
        """Tests: die without telling anyone (no lease release, no deregistration, sockets dropped)."""
        self.crashed = True
        self.ownership.accepting = False
        for t in self.tasks:
            t.cancel()
        for mid in list(self.manager.matches):
            m = self.manager.matches.pop(mid)
            if m.task and not m.task.done():
                m.task.cancel()
            for c in list(m.conns):
                await c.close(1011)
        self.ownership.owned.clear()


def create_worker_app(coord: Coordinator, worker_id: str, url: str, db: Optional[str] = None,
                      agent_delay: float = 1.2, capacity: int = 50):
    ownership = WorkerOwnership(coord, worker_id)
    holder = {}

    async def _start(app):
        rt = WorkerRuntime(app, coord, ownership, worker_id, url, capacity)
        holder["rt"] = rt
        app.state.runtime = rt
        await rt.start()

    async def _stop(app):
        if "rt" in holder:
            await holder["rt"].stop()

    app = create_app(agent_delay, db, ownership=ownership, worker_id=worker_id,
                     on_startup=[_start], on_shutdown=[_stop])

    @app.get("/worker")
    async def worker_info():
        rt = holder.get("rt")
        return rt.info() if rt else {"id": worker_id, "starting": True}

    return app
