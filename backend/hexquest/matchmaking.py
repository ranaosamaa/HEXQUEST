"""
Matchmaking policy (distributed-systems proposal: "a matchmaking service for 2-6 players per match").

A player asks for a match of N seats (2-6) by sending QUEUE. Waiting players are kept as tickets; the
policy groups them, oldest first:

    * N tickets that asked for N seats  -> a match of N humans
    * the oldest ticket of a group has waited longer than its `fill_after` (seconds, 0 = never) ->
      start now with the humans who are there and fill the empty seats with computer players

The policy is a pure function of the tickets and the clock, so it is unit-tested without any network and
is shared by the single-process server (in memory) and the distributed matchmaker service (tickets in
Redis). Game rules are never touched: a matchmade match uses the default rules; only lobby-level options
(seat controllers, turn timer, start-up wait) are chosen here.
"""
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

MIN_PLAYERS, MAX_PLAYERS = 2, 6
FILL_AGENTS = ["adaptive", "greedy", "planner", "learner", "random"]
DEFAULT_FILL_AFTER = 20.0          # seconds a lone player waits before computer players fill the seats
MATCH_TURN_SECONDS = 60.0          # lobby default turn timer, used for matchmade games
AWAIT_HUMANS_S = 15.0              # matched players get this long to connect before the first turn


@dataclass
class Ticket:
    ticket_id: str
    players: int                   # seats wanted (2-6)
    fill_after: float = DEFAULT_FILL_AFTER
    client_id: str = ""
    display_name: str = ""
    created: float = field(default_factory=time.time)
    gateway: str = ""              # distributed mode: which gateway holds this player's socket

    @staticmethod
    def new(players, fill_after=DEFAULT_FILL_AFTER, client_id="", display_name="", gateway="", now=None):
        try:
            players = int(players)
        except (TypeError, ValueError):
            players = 4
        try:
            fill_after = float(fill_after)
        except (TypeError, ValueError):
            fill_after = DEFAULT_FILL_AFTER
        return Ticket(ticket_id="t" + uuid.uuid4().hex[:10],
                      players=max(MIN_PLAYERS, min(MAX_PLAYERS, players)),
                      fill_after=max(0.0, min(300.0, fill_after)),
                      client_id=str(client_id or "")[:64], display_name=str(display_name or "")[:32],
                      created=time.time() if now is None else now, gateway=gateway)

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Ticket":
        return Ticket(**{k: d[k] for k in Ticket.__dataclass_fields__ if k in d})


def form_matches(tickets: List[Ticket], now: Optional[float] = None) -> List[List[Ticket]]:
    """Groups of tickets that should start a match now. Each ticket appears in at most one group."""
    now = time.time() if now is None else now
    buckets: Dict[int, List[Ticket]] = {}
    for t in tickets:
        buckets.setdefault(t.players, []).append(t)
    groups: List[List[Ticket]] = []
    for size, waiting in sorted(buckets.items()):
        waiting.sort(key=lambda t: (t.created, t.ticket_id))
        while len(waiting) >= size:                       # full tables first, first come first served
            groups.append(waiting[:size])
            waiting = waiting[size:]
        if waiting:
            oldest = waiting[0]
            if oldest.fill_after > 0 and now - oldest.created >= oldest.fill_after:
                groups.append(waiting)                    # fewer than `size` humans: agents fill the rest
    return groups


def queue_counts(tickets: List[Ticket]) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for t in tickets:
        out[t.players] = out.get(t.players, 0) + 1
    return out


def start_for(group: List[Ticket], seed: int) -> dict:
    """The START request (lobby options only) for a matched group."""
    size = group[0].players
    seats = ["human"] * len(group)
    k = 0
    while len(seats) < size:
        seats.append("agent:" + FILL_AGENTS[k % len(FILL_AGENTS)])
        k += 1
    return {"player_count": size, "map_seed": seed, "seats": seats,
            "human_turn_seconds": MATCH_TURN_SECONDS, "disconnect_policy": "autopilot",
            "await_humans_s": AWAIT_HUMANS_S}


def humans_of(group: List[Ticket]) -> List[dict]:
    return [{"client_id": t.client_id, "display_name": t.display_name, "ticket_id": t.ticket_id} for t in group]


def queued_message(t: Ticket, counts: Dict[int, int], now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    return {"type": "QUEUED", "ticket_id": t.ticket_id, "players": t.players,
            "in_queue": counts.get(t.players, 1), "waiting_seconds": round(now - t.created, 1),
            "fill_after": t.fill_after}


def found_message(t: Ticket, match_id: str, seat: int, token: str, worker: str = "") -> dict:
    return {"type": "MATCH_FOUND", "ticket_id": t.ticket_id, "match_id": match_id, "seat": seat,
            "token": token, "players": t.players, "worker": worker}
