"""
Shared coordination state in Redis (distributed-systems proposal, "Storage layer: Redis manages queues
and shared coordination").

Everything is built from plain keys with expiry (leases) and lists (queues), so it works on any Redis and
on the embedded fake Redis used for local runs and tests.

    hq:worker:<id>            JSON heartbeat of a game worker (url, load, capacity); expires after LEASE_MS
    hq:workers                set of worker ids ever seen (dead ones are pruned when listed)
    hq:owner:<match>          id of the worker that runs the match; expires after LEASE_MS unless renewed
    hq:epoch:<match>          incremented each time the match changes owner (fencing / audit)
    hq:running                set of matches that are running somewhere (the supervisor's work list)
    hq:cmd:<worker>           list: commands for one worker (create a matchmade match, recover a match)
    hq:reply:<request>        list: the worker's answer to one command
    hq:mm:tickets             hash ticket id -> ticket JSON (matchmaking queue)
    hq:mm:alive:<ticket>      the player's gateway still holds the socket (expires if the gateway dies)
    hq:mm:counts              hash seats -> number of waiting tickets (for queue status messages)
    hq:gw:<gateway>           list: notifications for one gateway (MATCH_FOUND for its players)
    hq:leader:<role>          leader lease (only one matchmaker / supervisor acts at a time)
    hq:mm:stats               hash of matchmaking counters
    hq:crdt:<name>            hash replica id -> that replica's CRDT state (Hall of Fame; never expires)

Leases: a worker heartbeats every HEARTBEAT_S and renews the owner keys of its matches at the same
time. If it crashes, or is cut off from Redis, its keys expire after LEASE_MS and the supervisor moves
its matches to live workers, which rebuild them from PostgreSQL (snapshot + action log). A worker that
finds one of its leases taken by someone else evicts that match immediately.
"""
import asyncio
import json
import random
import time
import uuid
from typing import Dict, List, Optional

PREFIX = "hq:"
LEASE_MS = 4000
HEARTBEAT_S = 1.0
TICKET_TTL_MS = 6000


def connect(url: str):
    """redis.asyncio client for a URL; "fake://" gives an in-process fake (tests, demos)."""
    if url.startswith("fake://"):
        import fakeredis
        return fakeredis.FakeAsyncRedis(decode_responses=True)
    import redis.asyncio as redis
    return redis.from_url(url, decode_responses=True, health_check_interval=10)


def pick_worker(workers: List[dict], exclude: tuple = (), recent: Optional[Dict[str, int]] = None,
                rng=random) -> Optional[dict]:
    """Choose a live worker with free capacity for a new or recovered match.

    "Power of two choices": sample two eligible workers at random and take the less loaded one. Load
    reports are up to a heartbeat old, so always taking the least-loaded worker would send every match that
    starts in the same second to the same worker (herding); two random choices spread them while still
    avoiding busy workers. `recent` adds placements this caller made since the last heartbeat."""
    recent = recent or {}

    def load(w):
        cap = max(1, int(w.get("capacity", 50)))
        live = int(w.get("matches_live", 0)) + int(w.get("reserved", 0)) + recent.get(w["id"], 0)
        return live, cap

    eligible = []
    for w in workers:
        if w["id"] in exclude or w.get("draining"):
            continue
        live, cap = load(w)
        if live < cap:
            eligible.append(w)
    if not eligible:
        return None
    if len(eligible) == 1:
        return eligible[0]

    def key(w):
        live, cap = load(w)
        return (live / cap, int(w.get("connections_open", 0)), w["id"])
    a, b = rng.sample(eligible, 2)
    return min((a, b), key=key)


class Coordinator:
    def __init__(self, redis, prefix: str = PREFIX, lease_ms: int = LEASE_MS):
        self.r = redis
        self.p = prefix
        self.lease_ms = lease_ms

    @classmethod
    def from_url(cls, url: str, **kw) -> "Coordinator":
        return cls(connect(url), **kw)

    def k(self, *parts) -> str:
        return self.p + ":".join(str(x) for x in parts)

    async def ping(self) -> bool:
        try:
            return bool(await self.r.ping())
        except Exception:
            return False

    async def close(self) -> None:
        try:
            await self.r.aclose()
        except Exception:
            pass

    # ------------------------------------------------------------------ workers

    async def heartbeat_worker(self, info: dict) -> None:
        info = {**info, "ts": time.time()}
        p = self.r.pipeline()
        p.set(self.k("worker", info["id"]), json.dumps(info), px=self.lease_ms)
        p.sadd(self.k("workers"), info["id"])
        await p.execute()

    async def remove_worker(self, worker_id: str) -> None:
        p = self.r.pipeline()
        p.delete(self.k("worker", worker_id))
        p.srem(self.k("workers"), worker_id)
        await p.execute()

    async def workers(self) -> List[dict]:
        ids = sorted(await self.r.smembers(self.k("workers")))
        if not ids:
            return []
        raw = await self.r.mget([self.k("worker", i) for i in ids])
        out, dead = [], []
        for wid, val in zip(ids, raw):
            if val:
                out.append(json.loads(val))
            else:
                dead.append(wid)
        if dead:
            await self.r.srem(self.k("workers"), *dead)
        return out

    async def worker(self, worker_id: str) -> Optional[dict]:
        val = await self.r.get(self.k("worker", worker_id))
        return json.loads(val) if val else None

    # ------------------------------------------------------------------ match ownership (leases)

    async def claim(self, match_id: str, worker_id: str) -> int:
        """A new match: this worker owns it unconditionally."""
        p = self.r.pipeline()
        p.set(self.k("owner", match_id), worker_id, px=self.lease_ms)
        p.incr(self.k("epoch", match_id))
        p.sadd(self.k("running"), match_id)
        res = await p.execute()
        return int(res[1])

    async def acquire(self, match_id: str, worker_id: str) -> Optional[int]:
        """Take over a match whose lease is free (its worker died). Returns the new epoch, or None if a
        live worker holds it. Holding it already counts as success."""
        key = self.k("owner", match_id)
        if await self.r.set(key, worker_id, nx=True, px=self.lease_ms):
            epoch = await self.r.incr(self.k("epoch", match_id))
            await self.r.sadd(self.k("running"), match_id)
            return int(epoch)
        if await self.r.get(key) == worker_id:
            await self.r.pexpire(key, self.lease_ms)
            return int(await self.r.get(self.k("epoch", match_id)) or 0)
        return None

    async def renew(self, worker_id: str, match_ids: List[str]) -> List[str]:
        """Extend this worker's leases. Returns the matches whose lease now belongs to someone else."""
        if not match_ids:
            return []
        keys = [self.k("owner", m) for m in match_ids]
        owners = await self.r.mget(keys)
        lost, p = [], self.r.pipeline()
        for m, key, owner in zip(match_ids, keys, owners):
            if owner == worker_id:
                p.pexpire(key, self.lease_ms)
            elif owner is None:
                p.set(key, worker_id, nx=True, px=self.lease_ms)   # expired but nobody took it: keep it
            else:
                lost.append(m)
        await p.execute()
        if any(o is None for o in owners):
            again = await self.r.mget([self.k("owner", m) for m in match_ids])
            lost = [m for m, o in zip(match_ids, again) if o != worker_id]
        return lost

    async def release(self, match_id: str, worker_id: str, finished: bool = True) -> None:
        key = self.k("owner", match_id)
        if await self.r.get(key) == worker_id:
            await self.r.delete(key)
        if finished:
            await self.r.srem(self.k("running"), match_id)

    async def owner(self, match_id: str) -> Optional[str]:
        return await self.r.get(self.k("owner", match_id))

    async def epoch(self, match_id: str) -> int:
        return int(await self.r.get(self.k("epoch", match_id)) or 0)

    async def running(self) -> List[str]:
        return sorted(await self.r.smembers(self.k("running")))

    async def owners(self, match_ids: List[str]) -> Dict[str, Optional[str]]:
        if not match_ids:
            return {}
        vals = await self.r.mget([self.k("owner", m) for m in match_ids])
        return dict(zip(match_ids, vals))

    async def forget_running(self, match_id: str) -> None:
        await self.r.srem(self.k("running"), match_id)

    # ------------------------------------------------------------------ worker commands

    async def call(self, worker_id: str, op: str, timeout: float = 10.0, **payload) -> Optional[dict]:
        """Send a command to one worker and wait for its reply (None on timeout)."""
        req = uuid.uuid4().hex[:12]
        await self.r.rpush(self.k("cmd", worker_id), json.dumps({"op": op, "req": req, **payload}))
        res = await self.r.blpop([self.k("reply", req)], timeout=max(1, int(round(timeout))))
        if res is None:
            return None
        return json.loads(res[1])

    async def tell(self, worker_id: str, op: str, **payload) -> None:
        """One-way message to a worker (no reply expected)."""
        await self.r.rpush(self.k("cmd", worker_id), json.dumps({"op": op, **payload}))

    async def next_command(self, worker_id: str, timeout: int = 1) -> Optional[dict]:
        res = await self.r.blpop([self.k("cmd", worker_id)], timeout=timeout)
        return json.loads(res[1]) if res else None

    async def reply(self, req: str, payload: dict) -> None:
        key = self.k("reply", req)
        p = self.r.pipeline()
        p.rpush(key, json.dumps(payload))
        p.expire(key, 30)
        await p.execute()

    # ------------------------------------------------------------------ matchmaking queue

    async def add_ticket(self, ticket: dict) -> None:
        p = self.r.pipeline()
        p.hset(self.k("mm", "tickets"), ticket["ticket_id"], json.dumps(ticket))
        p.set(self.k("mm", "alive", ticket["ticket_id"]), "1", px=TICKET_TTL_MS)
        p.hincrby(self.k("mm", "stats"), "tickets", 1)
        await p.execute()

    async def refresh_tickets(self, ticket_ids: List[str]) -> None:
        if not ticket_ids:
            return
        p = self.r.pipeline()
        for t in ticket_ids:
            p.set(self.k("mm", "alive", t), "1", px=TICKET_TTL_MS)
        await p.execute()

    async def remove_ticket(self, ticket_id: str, cancelled: bool = True) -> bool:
        p = self.r.pipeline()
        p.hdel(self.k("mm", "tickets"), ticket_id)
        p.delete(self.k("mm", "alive", ticket_id))
        removed = (await p.execute())[0]
        if removed and cancelled:
            await self.r.hincrby(self.k("mm", "stats"), "cancelled", 1)
        return bool(removed)

    async def tickets(self) -> List[dict]:
        """Waiting tickets whose player is still connected (abandoned ones are removed)."""
        raw = await self.r.hgetall(self.k("mm", "tickets"))
        if not raw:
            return []
        ids = sorted(raw)
        alive = await self.r.mget([self.k("mm", "alive", t) for t in ids])
        out, dead = [], []
        for t, a in zip(ids, alive):
            (out if a else dead).append(t)
        if dead:
            await self.r.hdel(self.k("mm", "tickets"), *dead)
        return [json.loads(raw[t]) for t in out]

    async def set_counts(self, counts: Dict[int, int]) -> None:
        key = self.k("mm", "counts")
        p = self.r.pipeline()
        p.delete(key)
        if counts:
            p.hset(key, mapping={str(k): v for k, v in counts.items()})
        await p.execute()

    async def counts(self) -> Dict[int, int]:
        raw = await self.r.hgetall(self.k("mm", "counts"))
        return {int(k): int(v) for k, v in raw.items()}

    async def mm_stats(self) -> Dict[str, float]:
        raw = await self.r.hgetall(self.k("mm", "stats"))
        return {k: float(v) for k, v in raw.items()}

    async def note_match_made(self, wait_seconds: List[float]) -> None:
        p = self.r.pipeline()
        p.hincrby(self.k("mm", "stats"), "matches", 1)
        p.hincrbyfloat(self.k("mm", "stats"), "wait_total_s", float(sum(wait_seconds)))
        p.hincrby(self.k("mm", "stats"), "players_matched", len(wait_seconds))
        await p.execute()

    async def notify_gateway(self, gateway: str, payload: dict) -> None:
        key = self.k("gw", gateway)
        p = self.r.pipeline()
        p.rpush(key, json.dumps(payload))
        p.expire(key, 60)
        await p.execute()

    async def next_notification(self, gateway: str, timeout: int = 1) -> Optional[dict]:
        res = await self.r.blpop([self.k("gw", gateway)], timeout=timeout)
        return json.loads(res[1]) if res else None

    # ------------------------------------------------------------------ leader election

    # ------------------------------------------------------------------ CRDT state exchange

    async def publish_crdt(self, name: str, replica: str, state: dict) -> None:
        """Gossip this replica's state (state-based CRDT: the whole state, merged by the readers)."""
        await self.r.hset(self.k("crdt", name), replica, json.dumps(state))

    async def crdt_states(self, name: str) -> List[dict]:
        raw = await self.r.hgetall(self.k("crdt", name))
        return [json.loads(v) for v in raw.values()]

    async def lead(self, role: str, holder: str, ttl_ms: Optional[int] = None) -> bool:
        ttl_ms = ttl_ms or self.lease_ms
        key = self.k("leader", role)
        if await self.r.set(key, holder, nx=True, px=ttl_ms):
            return True
        if await self.r.get(key) == holder:
            await self.r.pexpire(key, ttl_ms)
            return True
        return False

    async def leader(self, role: str) -> Optional[str]:
        return await self.r.get(self.k("leader", role))


async def sleep_until(deadline: float) -> None:
    await asyncio.sleep(max(0.0, deadline - time.monotonic()))
