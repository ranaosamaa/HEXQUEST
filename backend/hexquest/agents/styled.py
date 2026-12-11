"""
Playing styles that change during a match, chosen by a reasoning "coach".

Every thinking agent can play in the style of any other: Warlord (one-step utility), Strategist (Monte Carlo
planning), Tactician (BDI) and Oracle (learned evaluator). The lobby picks the style a seat STARTS with; a
StyledAgent then plays that seat and, every few rounds (and early when it is losing land), asks its coach
which style suits the situation now:

    LLMCoach    describes the position in plain words to a large language model (Groq, see hexquest/llm.py)
                and asks for a style and a one-sentence reason, as JSON. Any failure (no key, no network,
                a slow or unusable answer) falls back to the rule coach for that decision.
    RuleCoach   the same decision by fixed, deterministic rules. Used when the LLM is unavailable, and by
                tournaments, so their results stay reproducible.

The coach only chooses WHICH algorithm decides; every move is still made by that algorithm through the normal
agent interface, from the same observation, under the same time limit. Each style keeps its own agent (and
its memory, e.g. the Tactician's beliefs) for the whole match. The Wanderer is the random baseline and is
never coached.

Each decision's trace carries a "style" section (current style, coach, last reason), so the Agent Inspector
shows it, and a style change is announced in the match feed.
"""
import time
from typing import Dict, List, Optional, Tuple

from ..engine import scores, territory
from .base import Agent

STYLES = ("greedy", "planner", "adaptive", "learner")
STYLE_NAMES = {"greedy": "Warlord", "planner": "Strategist", "adaptive": "Tactician", "learner": "Oracle"}
BY_NAME = {v.lower(): k for k, v in STYLE_NAMES.items()}
STYLE_SUMMARIES = {
    "greedy": "Warlord: fast and greedy; each turn takes the move with the best immediate gain. Good when free "
              "land is plentiful and quick, solid moves are enough.",
    "planner": "Strategist: simulates many possible next rounds before every move and plays for the final "
               "score. Strongest in tight races and the endgame, and when behind and needing to find gains.",
    "adaptive": "Tactician: watches each rival, then commits to defending, retaliating or expanding. Best when "
                "under attack or when rivals are fighting over land.",
    "learner": "Oracle: judgement learned from thousands of practice games; turns coins into land efficiently. "
               "Good for protecting a lead and in steady, quiet positions.",
}
COACHES = ("llm", "rules", "off")
INTERVAL = 4              # rounds between regular consultations
LLM_TIMEOUT = 3.0         # seconds the coach may spend on the LLM (the move itself keeps the rest)
MIN_MOVE_TIME = 1.5       # never call the LLM when less than this would be left for the move


def is_coachable(spec: str) -> bool:
    return str(spec or "").partition(":")[0].strip().lower() in STYLES


# ---------------------------------------------------------------------------- the situation

def situation(obs, seat: int, memory: dict) -> dict:
    """What the coach is told: public information only, the same a human player sees."""
    sc, cells = scores(obs), territory(obs)
    rivals = [q for q in range(obs.n) if q != seat and obs.active[q]]
    best_rival = max(rivals, key=lambda q: sc[q]) if rivals else None
    ranks = sorted(range(obs.n), key=lambda q: -sc[q])
    nbrs, owner, gar, blocked = obs.board.nbrs, obs.owner, obs.garrison, obs.blocked_until
    exposed = attackable = expandable = free = 0
    for c in range(obs.board.n):
        o = owner[c]
        if o == -1:
            if blocked[c] <= obs.round:
                free += 1
                if any(owner[x] == seat for x in nbrs[c]):
                    expandable += 1
            continue
        if o != seat:
            continue
        enemy = [x for x in nbrs[c] if owner[x] >= 0 and owner[x] != seat]
        exposed += any(gar[x] >= gar[c] for x in enemy)
        attackable += gar[c] >= 2 and any(gar[c] > gar[x] for x in enemy)
    prev_cells = memory.get("cells", cells[seat])
    prev_rivals = memory.get("rival_cells", {})
    return {
        "round": obs.round, "rounds": obs.cfg.rounds, "progress": round((obs.round - 1) / obs.cfg.rounds, 2),
        "my_score": sc[seat], "rank": ranks.index(seat) + 1, "players": sum(obs.active),
        "gap": sc[seat] - (sc[best_rival] if best_rival is not None else 0),   # > 0: my lead over the best rival
        "my_hexes": cells[seat], "coins": obs.resources[seat], "gather_level": obs.level[seat],
        "lost": max(0, prev_cells - cells[seat]),
        "gained": max(0, cells[seat] - prev_cells),
        "exposed": exposed, "attack_options": attackable, "expandable": expandable, "free_hexes": free,
        "rivals": [{"seat": q + 1, "score": sc[q], "hexes": cells[q],
                    "growth": cells[q] - prev_rivals.get(q, cells[q])} for q in rivals],
    }


def describe(sit: dict, current: str, held: int, history: List[str]) -> str:
    lines = [
        f"Round {sit['round']} of {sit['rounds']}.",
        f"Me: score {sit['my_score']}, rank {sit['rank']} of {sit['players']}, {sit['my_hexes']} hexes, "
        f"{sit['coins']} coins, gather level {sit['gather_level']}.",
        ("I lead the best rival by " if sit["gap"] >= 0 else "I trail the leader by ") + f"{abs(sit['gap'])} points.",
        f"Since the last check I lost {sit['lost']} hexes and gained {sit['gained']}.",
        f"My border: {sit['exposed']} hexes face an equal or stronger enemy stack; "
        f"{sit['attack_options']} of my hexes could attack a weaker neighbour.",
        f"Free land: {sit['expandable']} free hexes touch my land; {sit['free_hexes']} free hexes on the board.",
        "Rivals: " + "; ".join(f"seat {r['seat']} score {r['score']}, {r['hexes']} hexes "
                               f"({r['growth']:+d} since last check)" for r in sit["rivals"]) + ".",
        f"Current style: {STYLE_NAMES[current]}, held for {held} rounds."
        + (f" Earlier styles: {', '.join(history[-4:])}." if history else ""),
    ]
    return "\n".join(lines)


SYSTEM_PROMPT = (
    "You coach one computer player in HexQuest, a turn-based territory game on a hex map. Each round every "
    "player makes one move (move, claim a free hex, reinforce, attack a neighbour with dice, gather coins, "
    "upgrade gathering). At the end each hex is worth 20 points and each coin 1 point; the highest score "
    "wins. Your only job is to pick the PLAYING STYLE the player uses for the next few rounds. The styles:\n"
    + "\n".join("- " + STYLE_SUMMARIES[s] for s in STYLES)
    + "\nSwitching has no cost, but only switch when the situation calls for it. Reply with a JSON object "
    'only: {"style": "warlord" | "strategist" | "tactician" | "oracle", "reason": "<one sentence, at most 20 '
    'words, about this position>"}'
)


# ---------------------------------------------------------------------------- coaches

class RuleCoach:
    name = "rules"

    def decide(self, sit: dict, current: str, held: int, history: List[str], timeout: float) -> Tuple[str, str]:
        p, gap = sit["progress"], sit["gap"]
        if sit["lost"] >= 2 or (sit["exposed"] >= 3 and sit["exposed"] * 2 >= sit["my_hexes"]):
            return "adaptive", f"Lost {sit['lost']} hexes and {sit['exposed']} border hexes are threatened: defend and strike back."
        if p >= 0.7 and gap <= 60:
            return "planner", "The endgame is close: plan ahead for the final score."
        if gap < -80:
            return "planner", f"Trailing by {-gap} points: look further ahead to find gains."
        if gap > 60:
            return "learner", f"Leading by {gap} points: convert coins to land efficiently and keep the lead."
        if p < 0.4 and sit["expandable"] >= 4:
            return "greedy", f"{sit['expandable']} free hexes touch my land: grab the best one each turn."
        return current, "No reason to change: keep the current style."


_PLAIN = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
                        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2026": "...",
                        "\u00a0": " ", "\u202f": " "})


def plain(text: str) -> str:
    """Models like typographic dashes and quotes; the game's fonts may not have them."""
    return text.translate(_PLAIN)


class LLMCoach:
    name = "llm"

    def __init__(self, client=None):
        if client is None:
            from .. import llm
            client = llm.client()
        self.client = client
        self.fallback = RuleCoach()
        self.last_source = "llm"

    def decide(self, sit: dict, current: str, held: int, history: List[str], timeout: float) -> Tuple[str, str]:
        from ..llm import LLMError
        try:
            out = self.client.chat_json(SYSTEM_PROMPT, describe(sit, current, held, history), timeout=timeout)
            style = BY_NAME.get(str(out.get("style", "")).strip().lower())
            if style is None:
                raise LLMError(f"unknown style {out.get('style')!r}")
            reason = plain(" ".join(str(out.get("reason", "")).split()))[:160] or "No reason given."
            self.last_source = "llm"
            return style, reason
        except LLMError as e:
            self.last_source = f"rules (LLM: {e})"
            return self.fallback.decide(sit, current, held, history, timeout)


def make_coach(kind: str, client=None):
    return LLMCoach(client) if kind == "llm" else RuleCoach()


# ---------------------------------------------------------------------------- the agent

class StyledAgent(Agent):
    """Plays a seat in one of STYLES at a time; the coach changes the style during the match."""
    version = "0.1"

    def __init__(self, seed=0, start="greedy", coach="rules", interval=INTERVAL, client=None, specs=None):
        super().__init__(seed)
        base = str(start).partition(":")[0].strip().lower()
        if base not in STYLES:
            raise ValueError(f"{start!r} cannot be coached (styles: {', '.join(STYLES)})")
        self.start = base
        self.specs: Dict[str, str] = {s: s for s in STYLES}
        self.specs.update(specs or {})
        self.specs[base] = str(start)                 # keep the lobby's parameters for the starting style
        self.coach_kind = coach if coach in COACHES and coach != "off" else "rules"
        self.coach = make_coach(self.coach_kind, client)
        self.interval = max(1, int(interval))
        self.agents: Dict[str, Agent] = {}
        self.match_info: Optional[dict] = None
        self._clear()

    def _clear(self):
        self.current = self.start
        self.since_round = 1
        self.next_round = 1 + self.interval
        self.consulted_round = 0
        self.history: List[str] = []
        self.memory: dict = {}
        self.last_reason = "Starting style chosen in the lobby."
        self.last_source = "lobby"
        self.changes: List[dict] = []                 # every switch, for the trace and tests
        self.pending: Optional[dict] = None           # the latest switch, until the server announces it

    @property
    def name(self) -> str:                            # the style playing now (the inspector labels it)
        return self.current

    @property
    def label(self) -> str:
        return f"{self._agent(self.current).label}+coach"

    @property
    def model_version(self) -> str:
        return getattr(self._agent(self.current), "model_version", "")

    def _agent(self, style: str) -> Agent:
        if style not in self.agents:
            from . import make_agent
            a = make_agent(self.specs[style], self.seed)
            if self.match_info is not None:
                a.reset(self.match_info)
            self.agents[style] = a
        return self.agents[style]

    def reset(self, match_info: dict) -> None:
        self._clear()                                 # back to the starting style first (it seeds the RNG)
        super().reset(match_info)
        self.match_info = dict(match_info)
        for a in self.agents.values():
            a.reset(self.match_info)

    def pop_style_change(self) -> Optional[dict]:
        ev, self.pending = self.pending, None
        return ev

    def _due(self, sit: dict) -> bool:
        if sit["round"] == self.consulted_round:
            return False                              # at most one consultation per round
        return sit["round"] >= self.next_round or sit["lost"] >= 2

    def _consult(self, obs, seat: int, sit: dict, deadline: Optional[float]) -> None:
        held = sit["round"] - self.since_round
        timeout = LLM_TIMEOUT
        if deadline is not None:
            timeout = min(timeout, deadline - time.perf_counter() - MIN_MOVE_TIME)
        if self.coach_kind == "llm" and timeout < 0.3:
            style, reason, source = (*RuleCoach().decide(sit, self.current, held, self.history, 0.0),
                                     "rules (no time for the LLM)")
        else:
            style, reason = self.coach.decide(sit, self.current, held, self.history, max(0.3, timeout))
            source = getattr(self.coach, "last_source", self.coach.name)
        self.consulted_round = sit["round"]
        self.next_round = sit["round"] + self.interval
        self.last_reason, self.last_source = reason, source
        self.memory = {"cells": sit["my_hexes"], "rival_cells": {r["seat"] - 1: r["hexes"] for r in sit["rivals"]}}
        if style != self.current:
            change = {"round": sit["round"], "from": STYLE_NAMES[self.current], "to": STYLE_NAMES[style],
                      "reason": reason, "source": source}
            self.history.append(STYLE_NAMES[self.current])
            self.current, self.since_round = style, sit["round"]
            self.changes.append(change)
            self.pending = change

    def choose(self, obs, seat, legal, deadline):
        if not self.memory:
            self.memory = {"cells": territory(obs)[seat], "rival_cells": {}}
        sit = situation(obs, seat, self.memory)
        changed = False
        if self._due(sit):
            before = self.current
            self._consult(obs, seat, sit, deadline)
            changed = self.current != before
        agent = self._agent(self.current)
        action = agent.choose(obs, seat, legal, deadline)
        trace = dict(agent.last_trace)
        trace["style"] = {"current": STYLE_NAMES[self.current], "since_round": self.since_round,
                          "coach": self.last_source, "reason": self.last_reason,
                          "changed_now": changed, "next_check": self.next_round}
        self.last_trace = trace
        return action
