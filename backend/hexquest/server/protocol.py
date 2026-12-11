"""
Wire format shared with the Unity client (Assets/Scripts/Data/Models.cs).

Field names, nesting and integer enums match Unity's JsonUtility classes exactly:
HexCoord = {"q","r"}; ActionType/SeatType/CellStatus travel as ints. JsonUtility cannot read
dictionaries or top-level arrays, so every message is an object and maps become lists.

Server -> client
    STATE        authoritative snapshot, per connection (legal_actions only for the seat you control)
    SNAPSHOT     same fields as STATE plus event_seq; sent after JOIN / SYNC (reconnect, resync)
    RESULT       one accepted (or rejected) action, with dice and effect data
    EVENT        resource shift, blocked cells or dropout as it takes effect
    DECISION     an agent's decision trace (inspector): latency, candidates, profile values
    JOINED       your match id, seat token, the seats you control and whether you are the host
    SEAT_UPDATE  controller change of a seat (join, takeover, handback, disconnect autopilot, dropout)
    ERROR        {"message", "code"}
    PONG         reply to PING / HEARTBEAT
Client -> server
    START        create a match (host). seats: ["human", "agent:planner", ...] or legacy agents list
    JOIN         {match_id, token} to reconnect, or {match_id, seat} to claim an open human seat,
                 or {match_id, seat:-1} to spectate
    ACTION       {match_id, turn_id, player_id, action_type, source, target, request_id,
                  expected_state_revision}
    SEAT_REQUEST {match_id, seat, change: takeover | handback | spectate, request_id}
    SYNC         ask for a fresh SNAPSHOT
    PING / HEARTBEAT

Speech acts (agent communication, FIPA ACL / KQML): every message also carries a "performative" field
that names the communicative act it performs, so the protocol reads as a conversation between agents
(the server, each AI agent and each human client are all participants):

    request           ACTION, START, JOIN, SEAT_REQUEST, SYNC, QUEUE      "please do this"
    agree / refuse    RESULT accepted / RESULT rejected (with the reason)  the answer to a request
    inform            STATE, SNAPSHOT, EVENT, DECISION, SEAT_UPDATE, ...   "this is now true"
    failure           ERROR                                                "I tried and could not"
    query-ref         PING / HEARTBEAT                                     "are you there?"
    cfp / propose     the matchmaker's Contract Net (dist/matchmaker.py)   call for proposals, bids
    accept-proposal / reject-proposal                                      the award and the losers

The field is informational: dispatch still uses "type", and clients that do not know the field ignore it.
"""
from functools import lru_cache
from typing import List, Optional

from ..engine import GameState, attack_dice, legal_actions, scores
from ..rules import ACTION_NAMES, ATTACK, CLAIM, GATHER, MOVE, PASS, REINFORCE, UPGRADE

PROTOCOL_VERSION = 2

PERFORMATIVES = {
    "ACTION": "request", "START": "request", "JOIN": "request", "SEAT_REQUEST": "request", "SYNC": "request",
    "QUEUE": "request", "CANCEL_QUEUE": "cancel", "PING": "query-ref", "HEARTBEAT": "query-ref",
    "STATE": "inform", "SNAPSHOT": "inform", "EVENT": "inform", "DECISION": "inform", "JOINED": "inform",
    "SEAT_UPDATE": "inform", "PONG": "inform", "QUEUE_STATUS": "inform", "MATCH_FOUND": "inform",
    "NOTICE": "inform", "ERROR": "failure",
}


def performative(msg: dict) -> str:
    """FIPA-ACL performative of a message. RESULT is the answer to a request: agree or refuse."""
    kind = msg.get("type", "")
    if kind == "RESULT":
        return "agree" if msg.get("accepted") else "refuse"
    if kind == "SEAT_UPDATE" and msg.get("accepted") is False:
        return "refuse"
    return PERFORMATIVES.get(kind, "inform")


def stamp(msg: dict) -> dict:
    """Add the performative (in place, idempotent) and return the message."""
    if isinstance(msg, dict) and "performative" not in msg:
        msg["performative"] = performative(msg)
    return msg
SEAT_EMPTY, SEAT_HUMAN, SEAT_AGENT = 0, 1, 2
POSITIONAL = (MOVE, CLAIM, REINFORCE, ATTACK)


def _coord(s: GameState, cell: int) -> dict:
    q, r = s.board.coords[cell] if cell >= 0 else (0, 0)
    return {"q": q, "r": r}


def _cost(s: GameState, p: int, atype: int) -> int:
    cfg = s.cfg
    if atype == CLAIM:
        return cfg.claim_cost
    if atype == REINFORCE:
        return cfg.reinforce_cost
    if atype == UPGRADE:
        return cfg.upgrade_cost(s.level[p])
    return 0


def turn_id(s: GameState) -> int:
    return s.steps + 1


# ---------------------------------------------------------------------------- attack odds (assistance)

@lru_cache(maxsize=None)
def _dice_dist(n: int) -> tuple:
    """Distribution of the sum of n six-sided dice: tuple index = total."""
    dist = [1.0]
    for _ in range(n):
        nxt = [0.0] * (len(dist) + 6)
        for total, p in enumerate(dist):
            for face in range(1, 7):
                nxt[total + face] += p / 6.0
        dist = nxt
    return tuple(dist)


@lru_cache(maxsize=None)
def attack_odds(attackers: int, defenders: int) -> float:
    """Exact probability that the attacker's total beats the defender's (ties favour the defender)."""
    a, d = _dice_dist(attackers), _dice_dist(defenders)
    cum_d, run = [], 0.0
    for p in d:
        run += p
        cum_d.append(run)
    return sum(pa * cum_d[min(total - 1, len(cum_d) - 1)] for total, pa in enumerate(a) if total > 0)


# ---------------------------------------------------------------------------- STATE / SNAPSHOT

def legal_entry(s: GameState, seat: int, action: tuple, with_odds: bool) -> dict:
    atype, src, dst = action
    positional = atype in POSITIONAL
    leader = _coord(s, s.leader[seat])
    odds = attack_odds(s.garrison[src], s.garrison[dst]) if (with_odds and atype == ATTACK) else 0.0
    return {"action_type": atype,
            "source": _coord(s, src) if positional else leader,
            "target": _coord(s, dst) if positional else leader,
            "cost": _cost(s, seat, atype), "odds": round(odds, 4)}


def state_message(s: GameState, match_id: str, seats: List[dict], your_seats=(), acting: bool = False,
                  deadline_seconds: float = 0.0, turn_seconds: float = 0.0, event_seq: int = 0,
                  assistance: bool = False, suggestion: Optional[tuple] = None,
                  kind: str = "STATE") -> dict:
    """seats[p] = {name, seat_type, controller_id, controller_type, agent_spec, model_version, connected,
    missed_turns}. `acting` = the current seat is waiting for THIS connection's input."""
    sc = scores(s)
    cells = [{
        "coord": _coord(s, i), "owner": s.owner[i], "garrison": s.garrison[i],
        "deposit": s.deposit[i], "status": 1 if s.is_blocked(i) else 0,
    } for i in range(s.board.n)]

    players = [{
        "player_id": p, "name": seats[p]["name"], "seat_type": seats[p]["seat_type"],
        "controller_id": seats[p]["controller_id"], "controller_type": seats[p]["controller_type"],
        "agent_spec": seats[p].get("agent_spec", ""), "model_version": seats[p].get("model_version", ""),
        "connected": bool(seats[p].get("connected", True)), "missed_turns": int(seats[p].get("missed_turns", 0)),
        "leader": _coord(s, s.leader[p]),
        "resources": s.resources[p], "gather_level": s.level[p],
        "active": s.active[p], "score": sc[p],
    } for p in range(s.n)]

    legal = []
    if acting and not s.done and s.current in your_seats:
        legal = [legal_entry(s, s.current, a, assistance) for a in legal_actions(s, s.current)]

    msg = {
        "type": kind, "protocol_version": PROTOCOL_VERSION, "match_id": match_id,
        "turn_id": turn_id(s), "round": min(s.round, s.cfg.rounds), "max_rounds": s.cfg.rounds,
        "active_player": -1 if s.done else s.current, "state_revision": turn_id(s),
        "game_over": s.done, "cells": cells, "players": players, "legal_actions": legal,
        "your_seats": sorted(your_seats), "deadline_seconds": round(max(0.0, deadline_seconds), 2),
        "turn_seconds": float(turn_seconds), "event_seq": event_seq, "assistance": bool(assistance),
        "has_suggestion": suggestion is not None and bool(legal),
        "suggestion": (legal_entry(s, s.current, suggestion, assistance) if suggestion is not None and legal
                       else {"action_type": PASS, "source": {"q": 0, "r": 0}, "target": {"q": 0, "r": 0},
                             "cost": 0, "odds": 0.0}),
        "rules": rules_summary(s),
    }
    return msg


def rules_summary(s: GameState) -> dict:
    """The numbers the client shows in tooltips and explanations (never used to decide legality)."""
    c = s.cfg
    return {"version": c.version, "claim_cost": c.claim_cost, "reinforce_cost": c.reinforce_cost,
            "upgrade_base_cost": c.upgrade_base_cost, "upgrade_step_cost": c.upgrade_step_cost,
            "max_gather_level": c.max_gather_level, "max_garrison": c.max_garrison,
            "gather_base": c.gather_base, "gather_per_level": c.gather_per_level,
            "points_per_cell": c.points_per_cell, "points_per_resource": c.points_per_resource}


# ---------------------------------------------------------------------------- RESULT / EVENT / DECISION

def result_message(actor: int, atype: int, accepted: bool, summary: str, error: str = "",
                   target: Optional[dict] = None, amount: int = 0, roll_a: int = 0, roll_b: int = 0,
                   won: bool = False, actor_type: str = "", seq: int = 0, request_id: str = "",
                   source: Optional[dict] = None, dice_a: Optional[list] = None, dice_b: Optional[list] = None,
                   defender: int = -1) -> dict:
    """RESULT message. target/amount/rolls/dice/won feed the client's sound, dice and visual effects."""
    return {"type": "RESULT", "actor": actor, "action_type": atype, "accepted": accepted,
            "error": error, "summary": summary, "target": target or {"q": 0, "r": 0},
            "source": source or {"q": 0, "r": 0},
            "amount": amount, "roll_a": roll_a, "roll_b": roll_b, "won": won,
            "dice_a": list(dice_a or []), "dice_b": list(dice_b or []), "defender": defender,
            "actor_type": actor_type, "seq": seq, "request_id": request_id or ""}


def result_for_action(s_before: GameState, name: str, action: tuple, info, names: List[str],
                      actor_type: str = "", seq: int = 0, request_id: str = "") -> dict:
    """Accepted-action RESULT built from the state BEFORE the action was applied."""
    atype, src, dst = action
    actor = s_before.current
    cell = dst if dst >= 0 else s_before.leader[actor]
    amount = roll_a = roll_b = 0
    won = False
    dice_a = dice_b = None
    defender = -1
    if atype == GATHER:
        amount = s_before.cfg.gather_amount(s_before.level[actor], s_before.deposit[s_before.leader[actor]])
    elif atype == ATTACK and info:
        roll_a, roll_b, won = info
        dice_a, dice_b = attack_dice(s_before, src, dst)        # the faces that produced those totals
        defender = s_before.owner[dst]
    return result_message(actor, atype, True, describe(s_before, name, action, info, names),
                          target=_coord(s_before, cell), amount=amount, roll_a=roll_a, roll_b=roll_b,
                          won=bool(won), actor_type=actor_type, seq=seq, request_id=request_id,
                          source=_coord(s_before, src) if src >= 0 else None, dice_a=dice_a, dice_b=dice_b,
                          defender=defender)


def event_message(s: GameState, ev: dict, event_id: int, names: List[str]) -> dict:
    kind = ev["kind"]
    if kind == "resource_shift":
        summary = f"Resource {'surge' if ev['delta'] > 0 else 'depletion'} around {s.board.coords[ev['center']]}"
    elif kind == "blocked_cells":
        summary = f"{len(ev['cells'])} hexes become impassable for {ev['duration']} rounds"
    else:
        summary = f"{names[ev['seat']]} has left the quest"
    return {"type": "EVENT", "event_id": event_id, "kind": kind, "round": s.round,
            "cells": [_coord(s, c) for c in ev["cells"]], "duration": ev.get("duration", 0),
            "delta": ev.get("delta", 0), "seat": ev.get("seat", -1), "summary": summary}


def style_message(seat: int, name: str, change: dict, event_id: int, rnd: int) -> dict:
    """A coached agent changed its playing style (see agents/styled.py). Sent as an EVENT so every client's
    feed shows it; it is not a rules event, so it is not stored in the event log (the decision trace has it)."""
    how = "the LLM coach" if change.get("source") == "llm" else "its rule coach"
    return {"type": "EVENT", "event_id": event_id, "kind": "style_change", "round": rnd, "cells": [],
            "duration": 0, "delta": 0, "seat": seat,
            "summary": f"{name} switches from {change['from']} to {change['to']} style ({how}): {change['reason']}"}


def _label(s: GameState, a) -> str:
    atype, src, dst = int(a[0]), int(a[1]), int(a[2])
    name = ACTION_NAMES[atype]
    return f"{name} {s.board.coords[dst]}" if dst >= 0 else name


def decision_message(s_before: GameState, seat: int, controller_id: str, actor_type: str, model_version: str,
                     latency: float, trace: dict, failure: Optional[str], seq: int, agent_name: str = "") -> dict:
    """Agent decision for the inspector. Candidates are [type, src, dst, value] rows from the trace.
    agent_name (the spec, e.g. "adaptive") adds where the agent sits in the agent taxonomy."""
    from ..agents import agent_type
    kind = agent_type(agent_name) if agent_name else {"type": "", "architecture": "", "note": ""}
    cands = []
    for row in trace.get("candidates", []) or []:
        atype, src, dst, value = row
        cands.append({"action_type": int(atype), "source": _coord(s_before, int(src)),
                      "target": _coord(s_before, int(dst)), "value": float(value),
                      "label": _label(s_before, row)})
    details = []

    def flat(key, v):                      # nested trace dicts become "profile.threat"-style rows
        if isinstance(v, dict):
            for k, x in v.items():
                flat(f"{key}.{k}", x)
        elif isinstance(v, (list, tuple)):
            details.append({"key": key, "value": ", ".join(str(x) for x in v) or "-"})
        else:
            details.append({"key": key, "value": str(v)})

    for k, v in trace.items():
        if k not in ("candidates", "values"):
            flat(k, v)
    if failure:
        details.insert(0, {"key": "failure", "value": failure})
    if failure:
        summary = f"failed ({failure}) - passed"
    elif cands:
        summary = cands[0]["label"]
    else:
        summary = "explored at random" if trace.get("explore") else "decided"
    return {"type": "DECISION", "seat": seat, "seq": seq, "turn_id": turn_id(s_before), "round": s_before.round,
            "controller_id": controller_id, "actor_type": actor_type, "model_version": model_version or "",
            "latency_ms": round(latency * 1000.0, 2), "summary": summary, "candidates": cands, "details": details,
            "agent_type": kind["type"], "architecture": kind["architecture"], "agent_note": kind["note"]}


def seat_update_message(match_id: str, seat: int, previous: str, new: str, controller_id: str, agent_spec: str,
                        model_version: str, effective_turn: int, reason: str, accepted: bool = True,
                        error: str = "", request_id: str = "") -> dict:
    return {"type": "SEAT_UPDATE", "match_id": match_id, "seat": seat, "previous": previous, "new": new,
            "controller_id": controller_id, "agent_spec": agent_spec, "model_version": model_version or "",
            "effective_turn": effective_turn, "reason": reason, "accepted": accepted, "error": error,
            "request_id": request_id or ""}


def error_message(message: str, code: str = "") -> dict:
    return {"type": "ERROR", "message": message, "code": code}


# ---------------------------------------------------------------------------- parsing and text

def parse_action(msg: dict, s: GameState) -> Optional[tuple]:
    """Convert a client ACTION message to an engine action tuple, or None if malformed."""
    try:
        atype = int(msg["action_type"])
        if atype in (GATHER, UPGRADE, PASS):
            return (atype, -1, -1)
        src = s.board.index[(int(msg["source"]["q"]), int(msg["source"]["r"]))]
        dst = s.board.index[(int(msg["target"]["q"]), int(msg["target"]["r"]))]
        return (atype, src, dst)
    except (KeyError, TypeError, ValueError):
        return None


def describe(s_before: GameState, name: str, action: tuple, info, names: List[str]) -> str:
    """Human-readable event-feed line. `s_before` is the state before the action was applied."""
    atype, src, dst = action
    where = s_before.board.coords[dst] if dst >= 0 else None
    if atype == MOVE:
        return f"{name} moves to {where}"
    if atype == CLAIM:
        return f"{name} claims {where}"
    if atype == REINFORCE:
        return f"{name} reinforces {where}"
    if atype == ATTACK:
        atk, dfn, won = info
        defender = names[s_before.owner[dst]]
        return f"{name} attacks {defender} at {where}: {atk} vs {dfn} - {'captured!' if won else 'repelled'}"
    if atype == GATHER:
        p = s_before.current
        gain = s_before.cfg.gather_amount(s_before.level[p], s_before.deposit[s_before.leader[p]])
        return f"{name} gathers +{gain}"
    if atype == UPGRADE:
        return f"{name} upgrades gathering to Lv {s_before.level[s_before.current] + 1}"
    return f"{name} passes"
