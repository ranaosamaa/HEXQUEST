"""
Sentinel: a purely REACTIVE agent built as a subsumption architecture (Brooks, 1986).

No world model, no lookahead, no evaluator: the agent maps what it perceives right now straight to an
action through a stack of simple behaviours. Each layer has a condition ("does this situation apply?")
and an action. The layers are checked from the top; the first one whose condition fires SUBSUMES
(inhibits) every layer below it, so a higher-priority competence always wins.

    0  Defend    one of my hexes is likely to fall to a neighbouring stack   -> reinforce it
    1  Strike    an enemy hex next to mine can be taken with good odds        -> attack it
    2  Expand    I can afford a claim                                         -> claim the richest free hex
    3  Invest    early in the game and I can afford an upgrade                -> upgrade gathering
    4  Forage    a neighbouring hex holds a much richer deposit               -> move my hero there
    5  Gather    always applies                                               -> gather where I stand

Being reactive makes it fast (microseconds per decision) and robust, but it cannot plan: it never saves
up for a later turn or weighs two goals against each other. Tournaments against the deliberative agents
(Strategist, Tactician) show what that costs. The decision trace lists every layer that wanted to act,
so the inspector shows which layer won and which ones it suppressed.
"""
from .base import Agent
from ..rules import ATTACK, CLAIM, GATHER, MOVE, PASS, REINFORCE, UPGRADE

LAYERS = ("defend", "strike", "expand", "invest", "forage", "gather")


def win_odds(attackers: int, defenders: int) -> float:
    from ..server.protocol import attack_odds        # exact dice odds (same table the advisor uses)
    return attack_odds(attackers, defenders)


class ReactiveAgent(Agent):
    name = "reactive"
    version = "0.1"

    def __init__(self, seed=0, defend_at=0.5, strike_at=0.65, forage_gain=3, invest_until=0.5):
        super().__init__(seed)
        self.defend_at = float(defend_at)        # reinforce when an enemy stack would win with this chance
        self.strike_at = float(strike_at)        # attack only with at least this chance of winning
        self.forage_gain = int(forage_gain)      # move when a neighbour's deposit is this much richer
        self.invest_until = float(invest_until)  # upgrade only during the first half of the game

    # ------------------------------------------------------------------ the layers (perception -> proposal)

    def _defend(self, s, seat, by_type):
        best, best_risk = None, self.defend_at
        for a in by_type.get(REINFORCE, ()):
            c = a[2]
            risk = max((win_odds(s.garrison[x], s.garrison[c]) for x in s.board.nbrs[c]
                        if s.owner[x] not in (-1, seat) and s.garrison[x] >= 2), default=0.0)
            risk += 0.01 * s.deposit[c]                       # protect rich hexes first
            if risk > best_risk:
                best, best_risk = a, risk
        return best, best_risk

    def _strike(self, s, seat, by_type):
        best, best_v = None, 0.0
        for a in by_type.get(ATTACK, ()):
            p = win_odds(s.garrison[a[1]], s.garrison[a[2]])
            if p >= self.strike_at and p * (1 + 0.1 * s.deposit[a[2]]) > best_v:
                best, best_v = a, p * (1 + 0.1 * s.deposit[a[2]])
        return best, best_v

    def _expand(self, s, seat, by_type):
        claims = by_type.get(CLAIM, ())
        if not claims:
            return None, 0.0
        def key(a):
            mine = sum(1 for x in s.board.nbrs[a[2]] if s.owner[x] == seat)
            return (s.deposit[a[2]], mine, -a[2])
        a = max(claims, key=key)
        return a, float(s.deposit[a[2]])

    def _invest(self, s, seat, by_type):
        progress = (s.round - 1) / s.cfg.rounds
        if by_type.get(UPGRADE) and progress < self.invest_until:
            return by_type[UPGRADE][0], 1.0 - progress
        return None, 0.0

    def _forage(self, s, seat, by_type):
        here = s.deposit[s.leader[seat]] if s.leader[seat] >= 0 else 0
        best, gain = None, self.forage_gain - 1
        for a in by_type.get(MOVE, ()):
            g = s.deposit[a[2]] - here
            if g > gain:
                best, gain = a, g
        return best, float(gain)

    def _gather(self, s, seat, by_type):
        if by_type.get(GATHER):
            return by_type[GATHER][0], 0.0
        return by_type.get(PASS, [(PASS, -1, -1)])[0], 0.0

    # ------------------------------------------------------------------ arbitration

    def choose(self, obs, seat, legal, deadline):
        by_type = {}
        for a in legal:
            by_type.setdefault(a[0], []).append(a)
        proposals = []
        for i, layer in enumerate(LAYERS):
            action, strength = getattr(self, "_" + layer)(obs, seat, by_type)
            if action is not None:
                proposals.append((i, layer, action, strength))
        winner = proposals[0] if proposals else (len(LAYERS), "pass", (PASS, -1, -1), 0.0)
        # inspector rows: the winning layer first, then the competences it suppressed. The "value" is the
        # layer's priority (higher = more important), not an estimate of how good the move is.
        cands = [[*a, float(len(LAYERS) - i)] for i, _, a, _ in proposals]
        self.last_trace = {
            "architecture": "subsumption (reactive)",
            "fired": winner[1],
            "suppressed": [p[1] for p in proposals[1:]] or ["-"],
            "trigger_strength": round(winner[3], 3),
            "candidates": cands,
        }
        return winner[2] if winner[2] in legal else legal[-1]
