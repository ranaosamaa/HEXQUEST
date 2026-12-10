"""
Conflict-free replicated data types for the Hall of Fame (state-based CRDTs).

Every game server (the single-process server, or each game worker of the cluster) is a REPLICA. When a
match ends, the replica that ran it records the result in its own copy, with no locking and no message to
anyone. Replicas exchange their whole state from time to time (each worker publishes it with its heartbeat;
the gateway and every replica merge what they see), and merging is:

    commutative   merge(a, b) == merge(b, a)
    associative   merge(merge(a, b), c) == merge(a, merge(b, c))
    idempotent    merge(a, a) == a

so replicas that have seen the same updates hold the same value, whatever order or how many times the
states arrive (strong eventual consistency). A worker that crashes loses nothing: its slot lives on in every
copy that merged it, and in the database row it saved.

GCounter      grow-only counter: one slot per replica, a replica only increments its OWN slot,
              merge = slot-wise max, value = sum of the slots.
GCounterMap   a map of GCounters (one per key), merged key by key.
HallOfFame    wins and games played per champion (agent display name, or "Heroes" for human players).
"""
import json
import threading
import time
from typing import Dict, Iterable, List, Optional

HALL_OF_FAME = "hall_of_fame"


class GCounter:
    __slots__ = ("slots",)

    def __init__(self, slots: Optional[Dict[str, int]] = None):
        self.slots: Dict[str, int] = {k: int(v) for k, v in (slots or {}).items()}

    def increment(self, replica: str, n: int = 1) -> None:
        if n < 0:
            raise ValueError("a grow-only counter cannot decrease")
        self.slots[replica] = self.slots.get(replica, 0) + n

    def merge(self, other: "GCounter") -> "GCounter":
        for r, v in other.slots.items():
            if v > self.slots.get(r, 0):
                self.slots[r] = v
        return self

    @property
    def value(self) -> int:
        return sum(self.slots.values())

    def to_dict(self) -> Dict[str, int]:
        return dict(self.slots)

    def __eq__(self, other) -> bool:
        return isinstance(other, GCounter) and {k: v for k, v in self.slots.items() if v} == \
            {k: v for k, v in other.slots.items() if v}


class GCounterMap:
    def __init__(self, data: Optional[Dict[str, Dict[str, int]]] = None):
        self.counters: Dict[str, GCounter] = {k: GCounter(v) for k, v in (data or {}).items()}

    def increment(self, key: str, replica: str, n: int = 1) -> None:
        self.counters.setdefault(key, GCounter()).increment(replica, n)

    def merge(self, other: "GCounterMap") -> "GCounterMap":
        for k, c in other.counters.items():
            self.counters.setdefault(k, GCounter()).merge(c)
        return self

    def value(self, key: str) -> int:
        c = self.counters.get(key)
        return c.value if c else 0

    def keys(self) -> List[str]:
        return list(self.counters)

    def to_dict(self) -> Dict[str, Dict[str, int]]:
        return {k: c.to_dict() for k, c in self.counters.items()}

    def __eq__(self, other) -> bool:
        if not isinstance(other, GCounterMap):
            return False
        keys = set(self.counters) | set(other.counters)
        return all(self.counters.get(k, GCounter()) == other.counters.get(k, GCounter()) for k in keys)


class HallOfFame:
    """Thread-safe replica of the Hall of Fame. `replica` must be unique per server process."""

    def __init__(self, replica: str):
        self.replica = replica
        self.wins = GCounterMap()
        self.games = GCounterMap()
        self.updated = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ local updates (no coordination)

    def record(self, champions: Iterable[str], winners: Iterable[str]) -> None:
        """One finished match: every seat's champion played a game, every winner won one (a shared win
        counts for each winner)."""
        with self._lock:
            for c in champions:
                self.games.increment(c, self.replica)
            for c in winners:
                self.wins.increment(c, self.replica)
            self.updated = time.time()

    # ------------------------------------------------------------------ state exchange

    def state(self) -> dict:
        with self._lock:
            return {"replica": self.replica, "wins": self.wins.to_dict(), "games": self.games.to_dict(),
                    "updated": self.updated}

    def merge_state(self, state: dict) -> None:
        if not state:
            return
        with self._lock:
            self.wins.merge(GCounterMap(state.get("wins")))
            self.games.merge(GCounterMap(state.get("games")))
            self.updated = max(self.updated, float(state.get("updated", 0.0)))

    def merge_json(self, raw: Optional[str]) -> None:
        if raw:
            self.merge_state(json.loads(raw))

    # ------------------------------------------------------------------ reading

    def leaderboard(self) -> List[dict]:
        with self._lock:
            names = set(self.wins.keys()) | set(self.games.keys())
            rows = [{"name": n, "wins": self.wins.value(n), "games": self.games.value(n)} for n in names]
        for r in rows:
            r["win_rate"] = round(r["wins"] / r["games"], 3) if r["games"] else 0.0
        rows.sort(key=lambda r: (-r["wins"], -r["win_rate"], r["name"]))
        return rows

    def replicas(self) -> List[str]:
        with self._lock:
            seen = set()
            for m in (self.wins, self.games):
                for c in m.counters.values():
                    seen.update(c.slots)
            return sorted(seen)


def merged(states: Iterable[dict], replica: str = "reader") -> HallOfFame:
    """A read-only view: the merge of every replica state given."""
    h = HallOfFame(replica)
    for st in states:
        h.merge_state(st)
    return h
