"""
Headless training environment (proposal section 12.1), in the style of PettingZoo's AEC API.

It wraps the SAME engine the server uses - there is no second rules implementation - and adds only
fixed-size encodings and rewards:

    env = HexQuestEnv(n_players=2)
    env.reset(seed=7)
    while not env.done:
        seat = env.agent_selection                      # "player_0", ...
        obs, reward, terminated, truncated, info = env.last()
        action = pick(obs["observation"], obs["action_mask"])
        env.step(action)                                # index into the fixed action space

Optionally some seats are played by fixed opponent agents (opponents={1: GreedyAgent()}); step()
then advances through their turns automatically, so only the learning seats ever see a decision.

Observation (seat-relative, padded to the largest board and six players, no hidden information):
    per cell (91 slots):  mine, opponent's, neutral, garrison/9, deposit/6, blocked,
                          my leader here, an opponent leader here, padding flag
    globals:              round progress, my resources/30, my gather level/3, active-player share
    per opponent (5):     present, active, resources/30, gather level/3, cell share
Action space: type * MAX_CELLS + target cell for Move/Claim/Reinforce/Attack, then Gather, Upgrade, Pass.
An Attack index uses the strongest owned neighbour of the target as the source.
Reward: 0 until the end, then +1 win / 0 tie share / -1 loss plus score margin / 100.
"""
from typing import Dict, List, Optional

from .engine import (GameState, apply_action, legal_actions, new_game, observation, scores, state_hash,
                     winners)
from .rules import ATTACK, CLAIM, GATHER, MOVE, PASS, REINFORCE, UPGRADE, RulesConfig

MAX_CELLS = 169           # radius 7, the largest board
MAX_PLAYERS = 6
CELL_FEATURES = 9
GLOBAL_FEATURES = 4
OPP_FEATURES = 5
OBS_SIZE = MAX_CELLS * CELL_FEATURES + GLOBAL_FEATURES + (MAX_PLAYERS - 1) * OPP_FEATURES
POSITIONAL = (MOVE, CLAIM, REINFORCE, ATTACK)
N_ACTIONS = len(POSITIONAL) * MAX_CELLS + 3
GATHER_INDEX, UPGRADE_INDEX, PASS_INDEX = N_ACTIONS - 3, N_ACTIONS - 2, N_ACTIONS - 1


def encode_action(action: tuple) -> int:
    atype, _, dst = action
    if atype == GATHER:
        return GATHER_INDEX
    if atype == UPGRADE:
        return UPGRADE_INDEX
    if atype == PASS:
        return PASS_INDEX
    return POSITIONAL.index(atype) * MAX_CELLS + dst


def decode_action(s: GameState, seat: int, index: int) -> Optional[tuple]:
    """Index -> the matching legal engine action, or None if that index is not legal now."""
    best = None
    for a in legal_actions(s, seat):
        if encode_action(a) == index:
            if a[0] != ATTACK:
                return a
            if best is None or s.garrison[a[1]] > s.garrison[best[1]]:
                best = a
    return best


def action_mask(s: GameState, seat: int) -> List[int]:
    mask = [0] * N_ACTIONS
    for a in legal_actions(s, seat):
        mask[encode_action(a)] = 1
    return mask


def encode_observation(o: GameState, seat: int) -> List[float]:
    """Fixed-size, seat-relative vector of a (public) observation."""
    vec: List[float] = []
    leaders_opp = {o.leader[q] for q in range(o.n) if q != seat and o.active[q]}
    my_leader = o.leader[seat]
    cells = [0] * o.n
    for c in range(o.board.n):
        owner = o.owner[c]
        if owner >= 0:
            cells[owner] += 1
        vec += [1.0 if owner == seat else 0.0, 1.0 if owner not in (-1, seat) else 0.0,
                1.0 if owner == -1 else 0.0, o.garrison[c] / o.cfg.max_garrison, o.deposit[c] / o.cfg.deposit_cap,
                1.0 if o.is_blocked(c) else 0.0, 1.0 if c == my_leader else 0.0,
                1.0 if c in leaders_opp else 0.0, 0.0]
    vec += ([0.0] * (CELL_FEATURES - 1) + [1.0]) * (MAX_CELLS - o.board.n)     # padding slots
    ru = o.cfg.resource_unit
    vec += [(o.round - 1) / o.cfg.rounds, o.resources[seat] / ru, o.level[seat] / 3.0, sum(o.active) / o.n]
    others = [q for q in range(o.n) if q != seat]
    for k in range(MAX_PLAYERS - 1):
        if k < len(others):
            q = others[k]
            vec += [1.0, 1.0 if o.active[q] else 0.0, o.resources[q] / ru, o.level[q] / 3.0, cells[q] / o.board.n]
        else:
            vec += [0.0] * OPP_FEATURES
    return vec


class HexQuestEnv:
    metadata = {"name": "hexquest_v1", "is_parallelizable": False}

    def __init__(self, n_players: int = 2, rules: Optional[RulesConfig] = None, opponents: Optional[Dict] = None):
        self.n_players = n_players
        self.rules = rules or RulesConfig()
        self.opponents = dict(opponents or {})
        self.state: Optional[GameState] = None
        self.possible_agents = [f"player_{i}" for i in range(n_players)]
        self.agents: List[str] = []
        self.rewards: Dict[str, float] = {}
        self.terminations: Dict[str, bool] = {}
        self.truncations: Dict[str, bool] = {}
        self.infos: Dict[str, dict] = {}
        self.seed_value = 0

    # ------------------------------------------------------------------ AEC API

    def reset(self, seed: int = 0, options: Optional[dict] = None) -> None:
        n = (options or {}).get("n_players", self.n_players)
        self.n_players = n
        self.possible_agents = [f"player_{i}" for i in range(n)]
        self.seed_value = seed
        self.state = new_game(n, seed, self.rules)
        self.agents = list(self.possible_agents)
        self.rewards = {a: 0.0 for a in self.agents}
        self.terminations = {a: False for a in self.agents}
        self.truncations = {a: False for a in self.agents}
        self.infos = {a: {} for a in self.agents}
        for seat, agent in self.opponents.items():
            agent.reset({"seat": seat, "n_players": n, "seed": seed})
        self._play_opponents()

    @property
    def agent_selection(self) -> str:
        return f"player_{self.state.current}"

    @property
    def done(self) -> bool:
        return self.state.done

    def observe(self, agent: str) -> dict:
        seat = int(agent.split("_")[1])
        return {"observation": encode_observation(observation(self.state, seat), seat),
                "action_mask": action_mask(self.state, seat)}

    def last(self):
        a = self.agent_selection
        return self.observe(a), self.rewards[a], self.terminations[a], self.truncations[a], self.infos[a]

    def step(self, action_index: int) -> None:
        if self.state.done:
            raise RuntimeError("episode is over; call reset()")
        seat = self.state.current
        action = decode_action(self.state, seat, int(action_index))
        if action is None:
            raise ValueError(f"action {action_index} is not legal for player_{seat}")
        self.rewards = {a: 0.0 for a in self.agents}
        apply_action(self.state, action)
        self._play_opponents()
        if self.state.done:
            self._finish()

    # ------------------------------------------------------------------ helpers

    def _play_opponents(self) -> None:
        s = self.state
        while not s.done and s.current in self.opponents:
            p = s.current
            apply_action(s, self.opponents[p].choose(observation(s, p), p, legal_actions(s, p), None))
        if s.done:
            self._finish()

    def _finish(self) -> None:
        sc, win = scores(self.state), winners(self.state)
        for p, a in enumerate(self.agents):
            margin = sc[p] - max(x for q, x in enumerate(sc) if q != p)
            outcome = (1.0 / len(win) if len(win) > 1 else 1.0) if p in win else -1.0
            self.rewards[a] = outcome + margin / self.rules.score_unit
            self.terminations[a] = True
            self.infos[a] = {"score": sc[p], "winners": win, "state_hash": state_hash(self.state)}
