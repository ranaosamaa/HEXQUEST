"""
Matchmaking service and failure supervisor (distributed-systems proposal: "Matchmaking service: groups
players and assigns matches to available workers"; "handling server failures without losing game
progress").

Two loops, run only by the elected leader (a second copy of this service waits as a hot standby and takes
over when the leader's lease expires):

    matchmaking  every TICK_S: read the waiting tickets from Redis, group them with
                 hexquest.matchmaking.form_matches, place each match on a worker with the CONTRACT NET
                 protocol (below), and send every player MATCH_FOUND through the gateway that holds their
                 socket. Tickets are removed before the match is created, so two matchmakers can never
                 seat the same player twice; if creation fails they are put back.
    supervision  every SUPERVISE_S: every match in hq:running whose lease has expired lost its worker.
                 Give it to the least-loaded live worker (command "recover"): that worker wins the lease,
                 rebuilds the state from the database (snapshot + action log, every hash checked) and
                 continues the match; players are moved there by their gateway.

Contract Net (Smith, 1980; the task-allocation protocol of multi-agent systems). The matchmaker is the
MANAGER and every live game worker is a potential CONTRACTOR:

    1. cfp               the manager announces the task ("host a match for N seats") to every live worker
    2. propose / refuse  each worker answers within the deadline with a bid (its cost: load, database
                         latency, open sockets - things only it knows precisely) or refuses (full, draining)
    3. accept-proposal   the manager awards the task to the cheapest bid ("create" on that worker)
    4. reject-proposal   the other bidders are told they lost (one-way message)
    5. inform / failure  the winner reports the new match (inform) or that it could not (failure); on
                         failure the manager awards the next-best bid

Bids come from the workers themselves, so placement uses fresh, first-hand state instead of heartbeats that
may be a second old. It costs one round trip per match, which is fine for matchmaking; failure recovery
stays on the faster "power of two choices" (pick_worker) because there every second counts.
HEXQUEST_PLACEMENT=p2c switches new matches back to power of two choices (used to compare the two).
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
CFP_TIMEOUT_S = 1.0
PLACEMENT = os.environ.get("HEXQUEST_PLACEMENT", "contract-net").lower()


class MatchmakerService:
    def __init__(self, coord: Coordinator, holder: str = "", placement: str = ""):
        self.coord = coord
        self.placement = (placement or PLACEMENT).lower()
        self.holder = holder or os.environ.get("HEXQUEST_MATCHMAKER_ID") or "mm-" + uuid.uuid4().hex[:6]
        self.leading = False
        self.counters = {"matches": 0, "recoveries": 0, "recovery_failures": 0, "no_capacity": 0,
                         "cfps": 0, "proposals": 0, "refusals": 0, "awards_failed": 0}
        self.last_auction: dict = {}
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
            if self.placement == "p2c":
                worker = pick_worker(workers)
                bidders = [worker] if worker is not None else []
            else:
                bidders = await self.call_for_proposals(workers, group)
            if not bidders:
                self.counters["no_capacity"] += 1
                log.warning("no worker has capacity for a matched group of %d", len(group))
                return
            claimed = [t for t in group if await self.coord.remove_ticket(t.ticket_id, cancelled=False)]
            if len(claimed) != len(group):           # someone cancelled meanwhile: put the rest back
                for t in claimed:
                    await self.coord.add_ticket(t.to_dict())
                continue
            start = MM.start_for(group, random.randint(1, 10 ** 6))
            reply, worker = None, None
            for i, w in enumerate(bidders):          # accept-proposal, best bid first; next one on failure
                reply = await self.coord.call(w["id"], "create", timeout=10, start=start, humans=MM.humans_of(group))
                if reply and reply.get("ok"):
                    worker = w
                    for loser in bidders[i + 1:]:
                        await self.coord.tell(loser["id"], "reject-proposal", task="host_match")
                    break
                self.counters["awards_failed"] += 1
                log.warning("worker %s could not create a match: %s", w["id"], reply)
                w["draining"] = True                 # skip it for the rest of this tick
            if worker is None:
                for t in group:
                    await self.coord.add_ticket(t.to_dict())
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

    async def call_for_proposals(self, workers: List[dict], group) -> List[dict]:
        """Contract Net steps 1-2: announce the task, collect bids, return the proposers cheapest first."""
        live = [w for w in workers if not w.get("draining")]
        if not live:
            return []
        task = {"task": "host_match", "seats": group[0].players, "humans": len(group),
                "deadline_s": CFP_TIMEOUT_S}
        self.counters["cfps"] += 1
        replies = await asyncio.gather(*(self.coord.call(w["id"], "cfp", timeout=CFP_TIMEOUT_S, task=task)
                                         for w in live))
        bids = []
        for w, r in zip(live, replies):
            if r and r.get("performative") == "propose":
                self.counters["proposals"] += 1
                bids.append((float(r.get("cost", 1.0)), w["id"], w))
            else:
                self.counters["refusals"] += 1
        bids.sort(key=lambda b: (b[0], b[1]))
        self.last_auction = {"task": task, "bids": [{"worker": wid, "cost": c} for c, wid, _ in bids],
                             "refused": len(live) - len(bids), "at": time.time()}
        log.info("contract net: cfp to %d worker(s), bids %s, %d refused", len(live),
                 ", ".join(f"{wid}={c:.3f}" for c, wid, _ in bids) or "none", len(live) - len(bids))
        return [w for _, _, w in bids]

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
