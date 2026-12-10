"""
Adaptive agent (proposal section 12): opponent-aware, reacts WITHIN one match using hand-designed rules.

It learns nothing from reward and keeps no weights between matches (that is the Learner's job).
Each turn it compares the new observation with the one it saw on its previous turn and infers what
happened in between - only from public board information, never from hidden events or dice:

    per opponent   claims (neutral -> theirs), captures (any -> theirs), captures from me,
                   gathers (their resources went up), repelled attacks on me (my garrison fell)
    events         resource shifts (deposits changed), newly blocked cells, dropouts (seat went inactive)
    my economy     income on my leader's cell versus the board's best deposits

These counts are kept as exponential moving averages, so the profile follows the opponents' CURRENT
behaviour. The profile then reshapes the Greedy evaluator's weights:

    under attack          -> value garrisons more, fear exposed borders more, counter-attack more
    opponents expanding   -> value claimable land and territory lead more (race for land)
    quiet opponents       -> spend less on garrisons, expand and gather more
    income collapsed      -> value moving to richer deposits and owning deposits
    a seat dropped out    -> grab its undefended land (attack options, extra bias against that seat)

and adds small action biases: attacks against the leading opponent or an abandoned seat get a bonus,
and attacks against the seat that keeps attacking it (retaliation) get a bonus when it is stronger.

BDI view (belief-desire-intention, the practical-reasoning architecture of the course):

    beliefs      the opponent profile above (revised every turn by observe(): belief revision)
    desires      options generated from the beliefs, each with a strength:
                 defend, retaliate, expand, enrich, exploit (a seat dropped out), grow (the default)
    intention    the desire the agent COMMITS to. It is kept while it stays relevant (its strength is at
                 least half of the strongest desire) for up to COMMIT_TURNS turns; it is reconsidered
                 early when the world changes in a way that matters (I was hit, a seat dropped out, a
                 deposit shifted). This is a bounded "single-minded" commitment: not so bold that it
                 ignores an attack, not so cautious that it changes its mind every turn.
    means-ends   the intention selects the plan: it emphasises the evaluator features that serve it
                 (defend -> garrison / exposed borders, expand -> claimable land, ...) on top of the
                 belief-driven re-weighting, and the one-step lookahead then picks the concrete action.
"""
from .features import DEFAULT_WEIGHTS, FEATURE_NAMES
from .greedy import GreedyAgent
from ..rules import ATTACK, MOVE

IDX = {n: i for i, n in enumerate(FEATURE_NAMES)}
DECAY = 0.7          # EMA factor per observed turn: ~3 turns of memory
COMMIT_TURNS = 4     # an intention is kept at most this many turns before it is reconsidered
EMPHASIS = 0.35      # how strongly the committed intention boosts the features that serve it

# means-ends: which evaluator features each intention emphasises
PLANS = {
    "defend": ("garrison", "exposed"),
    "retaliate": ("attack_options", "garrison"),
    "expand": ("expandable", "cell_lead"),
    "enrich": ("income_here", "owned_deposit"),
    "exploit": ("attack_options", "cell_lead"),
    "grow": ("upgrade_early", "cell_share"),
}


class AdaptiveAgent(GreedyAgent):
    name = "adaptive"
    version = "0.1"

    def __init__(self, seed=0, sensitivity=2.5, weights=None):
        super().__init__(seed, weights=weights)
        self.base_weights = self.weights
        self.sensitivity = float(sensitivity)
        self._clear()

    def _clear(self):
        self.prev = None
        self.opp = {}                 # seat -> dict of EMA rates
        self.threat = 0.0             # EMA of attacks / captures against me per turn
        self.expansion = 0.0          # EMA of opponent claims per turn
        self.income_drop = 0.0        # EMA of how much my gather income fell vs the best deposits
        self.dropped = set()
        self.events = {"shifts": 0, "blocks": 0, "dropouts": 0}
        self.profile = {}
        self.desires = {}
        self.intention = None         # (name, turns held)
        self.world_changed = False    # set by observe() when something relevant happened

    def reset(self, match_info):
        super().reset(match_info)
        self._clear()
        self.weights = self.base_weights

    # ------------------------------------------------------------------ observing

    def _stats(self, q):
        return self.opp.setdefault(q, {"claims": 0.0, "captures": 0.0, "hits_on_me": 0.0, "gathers": 0.0})

    def observe(self, obs, seat):
        prev = self.prev
        self.prev = obs
        if prev is None:
            return
        claims, captures, hits, gathers = {}, {}, {}, {}
        hit_me = 0
        for c in range(obs.board.n):
            a, b = prev.owner[c], obs.owner[c]
            if a == b:
                if b == seat and obs.garrison[c] < prev.garrison[c]:
                    # my garrison fell without losing the cell: a repelled attack. Blame a strong neighbour.
                    nbr = [obs.owner[x] for x in obs.board.nbrs[c] if obs.owner[x] not in (-1, seat)]
                    if nbr:
                        hits[nbr[0]] = hits.get(nbr[0], 0) + 1
                        hit_me += 1
                continue
            if b < 0 or b == seat:
                continue
            if a == -1:
                claims[b] = claims.get(b, 0) + 1
            else:
                captures[b] = captures.get(b, 0) + 1
                if a == seat:
                    hits[b] = hits.get(b, 0) + 1
                    hit_me += 1
        for q in range(obs.n):
            if q == seat:
                continue
            if prev.active[q] and not obs.active[q]:
                self.dropped.add(q)
                self.events["dropouts"] += 1
            if obs.resources[q] > prev.resources[q]:
                gathers[q] = 1
            st = self._stats(q)
            for key, src in (("claims", claims), ("captures", captures), ("hits_on_me", hits), ("gathers", gathers)):
                st[key] = DECAY * st[key] + (1 - DECAY) * src.get(q, 0)

        if any(obs.deposit[c] != prev.deposit[c] for c in range(obs.board.n)):
            self.events["shifts"] += 1
        if any(obs.blocked_until[c] > obs.round and prev.blocked_until[c] <= prev.round for c in range(obs.board.n)):
            self.events["blocks"] += 1

        shifted = any(obs.deposit[c] != prev.deposit[c] for c in range(obs.board.n))
        self.world_changed = bool(hit_me) or any(prev.active[q] and not obs.active[q] for q in range(obs.n)) or shifted
        self.threat = DECAY * self.threat + (1 - DECAY) * hit_me
        self.expansion = DECAY * self.expansion + (1 - DECAY) * sum(claims.values())
        leader = obs.leader[seat]
        if leader >= 0:
            best_dep = max(obs.deposit)
            gap = (best_dep - obs.deposit[leader]) / max(1, best_dep)
            self.income_drop = DECAY * self.income_drop + (1 - DECAY) * gap

    # ------------------------------------------------------------------ adapting

    def adapt(self, obs, seat):
        k = self.sensitivity
        w = list(self.base_weights)
        threat = min(2.0, self.threat)
        expansion = min(3.0, self.expansion)
        quiet = 1.0 if threat < 0.05 and obs.round > 3 else 0.0

        w[IDX["garrison"]] *= 1 + k * (0.6 * threat - 0.3 * quiet)
        w[IDX["exposed"]] *= 1 + k * 0.8 * threat
        w[IDX["attack_options"]] *= 1 + k * (0.4 * threat + 0.5 * bool(self.dropped))
        w[IDX["expandable"]] *= 1 + k * (0.25 * expansion + 0.3 * quiet)
        w[IDX["cell_lead"]] *= 1 + k * 0.2 * expansion
        w[IDX["income_here"]] *= 1 + k * 1.2 * self.income_drop
        w[IDX["owned_deposit"]] *= 1 + k * 0.6 * self.income_drop
        self.weights = tuple(w)

        attacker = max(self.opp, key=lambda q: self.opp[q]["hits_on_me"], default=None)
        self.profile = {
            "threat": round(threat, 3), "expansion": round(expansion, 3), "quiet": bool(quiet),
            "income_drop": round(self.income_drop, 3), "dropped": sorted(self.dropped),
            "main_attacker": attacker if attacker is not None and self.opp[attacker]["hits_on_me"] > 0.05 else None,
            "events_seen": dict(self.events),
            "opponents": {q: {k2: round(v, 2) for k2, v in st.items()} for q, st in self.opp.items()},
        }

    # ------------------------------------------------------------------ BDI deliberation

    def generate_desires(self, obs, seat):
        """Options and how strongly the current beliefs support each one."""
        p = self.profile
        progress = (obs.round - 1) / obs.cfg.rounds
        free = sum(1 for c in range(obs.board.n) if obs.owner[c] == -1)
        return {
            "defend": round(2.0 * p.get("threat", 0.0), 3),
            "retaliate": round(1.5 * p.get("threat", 0.0) if p.get("main_attacker") is not None else 0.0, 3),
            "expand": round(0.25 * p.get("expansion", 0.0) + 0.4 * free / obs.board.n + 0.3 * p.get("quiet", False), 3),
            "enrich": round(1.0 * p.get("income_drop", 0.0), 3),
            "exploit": round(0.8 if p.get("dropped") else 0.0, 3),
            "grow": round(0.3 * (1.0 - progress), 3),
        }

    def deliberate(self, obs, seat):
        """Filter the desires into one committed intention and apply its plan to the weights."""
        self.desires = self.generate_desires(obs, seat)
        strongest = max(self.desires, key=lambda d: (self.desires[d], d))
        name, held = self.intention or (None, 0)
        keep = (name is not None and held < COMMIT_TURNS and not self.world_changed
                and self.desires.get(name, 0.0) >= 0.5 * self.desires[strongest] and self.desires[name] > 0)
        if keep:
            self.intention = (name, held + 1)
            reason = "committed"
        else:
            reason = ("world changed" if self.world_changed and name else
                      "commitment expired" if name and held >= COMMIT_TURNS else
                      "first deliberation" if name is None else "no longer relevant")
            self.intention = (strongest, 1)
        self.world_changed = False
        w = list(self.weights)
        for feat in PLANS[self.intention[0]]:
            w[IDX[feat]] *= 1 + EMPHASIS          # negative weights (exposed) grow more negative: more caution
        self.weights = tuple(w)
        top = sorted(self.desires.items(), key=lambda kv: kv[1], reverse=True)[:3]
        return {"architecture": "BDI (practical reasoning)",
                "beliefs": {"threat": self.profile.get("threat", 0.0), "expansion": self.profile.get("expansion", 0.0),
                            "income_drop": self.profile.get("income_drop", 0.0),
                            "main_attacker": self.profile.get("main_attacker"),
                            "dropped": self.profile.get("dropped", [])},
                "desires": [f"{d} {v:.2f}" for d, v in top],
                "intention": f"{self.intention[0]} (turn {self.intention[1]} of {COMMIT_TURNS})",
                "reconsidered": reason if reason != "committed" else "no"}

    def action_bias(self, obs, seat, action):
        if action[0] == ATTACK:
            target = obs.owner[action[2]]
            bias = 0.0
            if target in self.dropped:
                bias += 0.25                          # abandoned land does not fight back
            scores = [obs.resources[q] + 10 * obs.owner.count(q) for q in range(obs.n)]
            leader_q = max((q for q in range(obs.n) if q != seat and obs.active[q]), key=lambda q: scores[q], default=None)
            if target == leader_q:
                bias += 0.08                          # slow down whoever is winning
            if target == self.profile.get("main_attacker") and obs.garrison[action[1]] > obs.garrison[action[2]]:
                bias += 0.12                          # retaliate when we hold the stronger stack
            return bias
        if action[0] == MOVE and self.income_drop > 0.4:
            return 0.02 * obs.deposit[action[2]]      # walk towards richer ground after a depletion
        return 0.0

    def choose(self, obs, seat, legal, deadline):
        self.observe(obs, seat)                    # belief revision
        self.adapt(obs, seat)                      # beliefs -> base re-weighting
        bdi = self.deliberate(obs, seat)           # desires -> intention -> plan emphasis
        action = super().choose(obs, seat, legal, deadline)
        self.last_trace["bdi"] = bdi
        self.last_trace["profile"] = self.profile
        self.last_trace["weights"] = {n: round(w, 3) for n, w in zip(FEATURE_NAMES, self.weights)
                                      if abs(w - DEFAULT_WEIGHTS[IDX[n]]) > 1e-6}
        return action
