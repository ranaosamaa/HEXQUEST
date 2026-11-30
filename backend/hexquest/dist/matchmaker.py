"""
Matchmaking service and failure supervisor (distributed-systems proposal: "Matchmaking service: groups
players and assigns matches to available workers"; "handling server failures without losing game
progress").

Two loops, run only by the elected leader (a second copy of this service waits as a hot standby and takes
over when the leader's lease expires):

    matchmaking  every TICK_S: read the waiting tickets from Redis, group them with
                 hexquest.matchmaking.form_matches, create each match on the least-loaded live worker
                 (command "create" on that worker's queue) and send every player MATCH_FOUND through the
                 gateway that holds their socket. Tickets are removed before the match is created, so two
                 matchmakers can never seat the same player twice; if creation fails they are put back.
    supervision  every SUPERVISE_S: every match in hq:running whose lease has expired lost its worker.
                 Give it to the least-loaded live worker (command "recover"): that worker wins the lease,
                 rebuilds the state from the database (snapshot + action log, every hash checked) and
                 continues the match; players are moved there by their gateway.
"""
import asyncio
import logging
import os
import random
import time
import uuid
from typing import Dict, List

from .. import matchmaking as MM
from .coord import Coordinator, pick_worker

log = logging.getLogger("hexquest.matchmaker")

TICK_S = 0.25
SUPERVISE_S = 0.5


class MatchmakerService:
    def __init__(self, coord: Coordinator, holder: str = ""):
        self.coord = coord
        self.holder = holder or os.environ.get("HEXQUEST_MATCHMAKER_ID") or "mm-" + uuid.uuid4().hex[:6]
        self.leading = False
        self.counters = {"matches": 0, "recoveries": 0, "recovery_failures": 0, "no_capacity": 0}
        self.recovery_times: List[float] = []
        self._orphan_seen: Dict[str, float] = {}

    async def run(self, stop: asyncio.Event) -> None:
        last_supervise = 0.0
        log.info("matchmaker %s started", self.holder)
        while not stop.is_set():
            try:
                leading = await self.coord.lead("matchmaker", self.holder)
                if leading != self.leading:
                    log.info("matchmaker %s is %s", self.holder, "the leader" if leading else "on standby")
                    self.leading = leading
                if leading:
                    await self.match_tick()
                    if time.monotonic() - last_supervise >= SUPERVISE_S:
                        last_supervise = time.monotonic()
                        await self.supervise_tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("matchmaker tick failed: %s", e)
                await asyncio.sleep(1.0)
            try:
                await asyncio.wait_for(stop.wait(), TICK_S)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ matchmaking

    async def match_tick(self) -> None:
        tickets = [MM.Ticket.from_dict(d) for d in await self.coord.tickets()]
        await self.coord.set_counts(MM.queue_counts(tickets))
        groups = MM.form_matches(tickets)
        if not groups:
            return
        workers = await self.coord.workers()
        for group in groups:
            worker = pick_worker(workers)
            if worker is None:
                self.counters["no_capacity"] += 1
                log.warning("no worker has capacity for a matched group of %d", len(group))
                return
            claimed = [t for t in group if await self.coord.remove_ticket(t.ticket_id, cancelled=False)]
            if len(claimed) != len(group):           # someone cancelled meanwhile: put the rest back
                for t in claimed:
                    await self.coord.add_ticket(t.to_dict())
                continue
            reply = await self.coord.call(worker["id"], "create", timeout=10,
                                          start=MM.start_for(group, random.randint(1, 10 ** 6)),
                                          humans=MM.humans_of(group))
            if not reply or not reply.get("ok"):
                log.warning("worker %s could not create a match: %s", worker["id"], reply)
                for t in group:
                    await self.coord.add_ticket(t.to_dict())
                worker["draining"] = True            # skip it for the rest of this tick
                continue
            worker["reserved"] = int(worker.get("reserved", 0)) + 1
            now = time.time()
            for t, tok in zip(group, reply["tokens"]):
                await self.coord.notify_gateway(t.gateway, {
                    "ticket_id": t.ticket_id,
                    "msg": MM.found_message(t, reply["match_id"], tok["seat"], tok["token"], worker["id"])})
            await self.coord.note_match_made([now - t.created for t in group])
            self.counters["matches"] += 1
            log.info("matched %d player(s) into %s on %s", len(group), reply["match_id"], worker["id"])

    # ------------------------------------------------------------------ supervision

    async def supervise_tick(self) -> None:
        running = await self.coord.running()
        if not running:
            return
        owners = await self.coord.owners(running)
        orphans = [m for m, o in owners.items() if o is None]
        now = time.monotonic()
        for m in list(self._orphan_seen):
            if m not in orphans:
                self._orphan_seen.pop(m, None)
        if not orphans:
            return
        workers = await self.coord.workers()
        jobs = []
        for m in orphans:
            first = self._orphan_seen.setdefault(m, now)
            worker = pick_worker(workers)
            if worker is None:
                return
            worker["reserved"] = int(worker.get("reserved", 0)) + 1
            jobs.append(self._recover(m, worker, first))
        await asyncio.gather(*jobs)

    async def _recover(self, match_id: str, worker: dict, orphaned_at: float) -> None:
        reply = await self.coord.call(worker["id"], "recover", timeout=20, match_id=match_id)
        if reply and reply.get("ok"):
            self.counters["recoveries"] += 1
            self.recovery_times.append(time.monotonic() - orphaned_at)
            self._orphan_seen.pop(match_id, None)
            log.info("recovered %s on %s at seq %s", match_id, worker["id"], reply.get("seq"))
        elif reply and reply.get("error") == "no_such_match":
            await self.coord.forget_running(match_id)       # it had finished; nothing to resume
            self._orphan_seen.pop(match_id, None)
        elif reply and reply.get("error") == "not_owner":
            pass                                             # a gateway's JOIN restored it first
        else:
            self.counters["recovery_failures"] += 1
            log.warning("recovery of %s on %s failed: %s", match_id, worker["id"], reply)
