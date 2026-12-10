"""
Game-theoretic analysis of the agents (the "meta-game").

Picture a two-player HexQuest match as a game in which each player's STRATEGY is the choice of agent
(Wanderer, Sentinel, Warlord, ...). Playing every pair of agents many times gives the payoff matrix of that
meta-game, and the usual solution concepts then say which agents are worth choosing:

    payoff        A[i][j] = expected payoff of agent i against agent j. Two payoffs are measured:
                  win rate (shared wins count 1/n) and mean score margin. HexQuest's two-player win rate
                  is CONSTANT-SUM (A[i][j] + A[j][i] = 1): every outcome is Pareto optimal, since one
                  player can only gain what the other loses.
    best response BR(j) = the agent(s) with the highest payoff against j.
    dominance     agent i strictly dominates k if it does better than k against every opponent; strictly
                  dominated agents are removed repeatedly (iterated elimination).
    pure Nash     a pair (i, j) where each agent is a best response to the other. In a symmetric game the
                  interesting ones are (i, i): nobody gains by switching away from i.
    mixed Nash    a probability mix over agents that no single agent beats. For a two-player constant-sum
                  game it is the minimax strategy; it is found here by fictitious play (each round, both
                  players best-respond to the other's empirical mix), which converges for such games.

Every pair is played on PAIRED seeds: each map is played from both seats, so map luck and first-mover
advantage cancel (the same design as the Learner's evaluation).

Board size: on the default 91-hex board two heroes start so far apart that, in a TWO-player game, they
rarely meet within 40 rounds; every competent agent then claims and gathers the same amount and the
matrix is all ties. The meta-game is therefore played on the 61-hex board (radius 4, the size used by the
tests), where land runs out and the agents' choices decide the result. --radius changes it.

Run:  python -m hexquest.gametheory --agents random reactive greedy adaptive learner --games 40
      (add "planner:rollouts=20" for the Strategist; it is much slower)
Writes reports/game_theory.md and reports/game_theory.json.
"""
import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Sequence

from .agents import display_name, make_agent
from .rules import RulesConfig
from .runner import play_match
from .stats import mean_ci

REPORTS = Path(__file__).resolve().parents[1] / "reports"
SEED_BASE = 5_000_000


def _pair_game(task):
    a, b, seed, flip, cfg = task
    specs = [b, a] if flip else [a, b]
    agents = [make_agent(s, seed) for s in specs]
    rec = play_match(agents, seed, RulesConfig(**cfg), time_budget=None)
    ia, ib = (1, 0) if flip else (0, 1)
    wa = (1.0 / len(rec.winners)) if ia in rec.winners else 0.0
    return a, b, wa, rec.scores[ia] - rec.scores[ib]


def payoff_matrix(specs: Sequence[str], games: int, cfg: RulesConfig = None, workers: int = 1) -> dict:
    """Round robin. `games` per pair (rounded to even: each seed from both seats). Self-play is 0.5 / 0."""
    cfg = cfg or RulesConfig()
    games += games % 2
    tasks = []
    for a, b in combinations(specs, 2):
        for g in range(games):
            tasks.append((a, b, SEED_BASE + g // 2, bool(g % 2), cfg.to_dict()))
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            results = list(ex.map(_pair_game, tasks, chunksize=4))
    else:
        results = [_pair_game(t) for t in tasks]
    n = len(specs)
    idx = {s: i for i, s in enumerate(specs)}
    wins = [[0.5 if i == j else 0.0 for j in range(n)] for i in range(n)]
    margin = [[0.0] * n for _ in range(n)]
    ci = [[0.0] * n for _ in range(n)]
    per_pair: Dict[tuple, List[tuple]] = {}
    for a, b, wa, m in results:
        per_pair.setdefault((a, b), []).append((wa, m))
    for (a, b), rows in per_pair.items():
        i, j = idx[a], idx[b]
        w = sum(r[0] for r in rows) / len(rows)
        mm, h = mean_ci([r[1] for r in rows])
        wins[i][j], wins[j][i] = w, 1.0 - w
        margin[i][j], margin[j][i] = mm, -mm
        ci[i][j] = ci[j][i] = h
    return {"specs": list(specs), "games_per_pair": games, "win": wins, "margin": margin, "margin_ci": ci}


# ---------------------------------------------------------------------------- solution concepts

def best_responses(A: List[List[float]], tol: float = 1e-9) -> List[List[int]]:
    """br[j] = row strategies maximising A[.][j]."""
    n = len(A)
    out = []
    for j in range(n):
        best = max(A[i][j] for i in range(n))
        out.append([i for i in range(n) if A[i][j] >= best - tol])
    return out


def iterated_dominance(A: List[List[float]]) -> List[int]:
    """Strategies that survive iterated elimination of strictly dominated strategies (symmetric game)."""
    alive = list(range(len(A)))
    changed = True
    while changed and len(alive) > 1:
        changed = False
        for k in list(alive):
            if any(all(A[i][j] > A[k][j] for j in alive) for i in alive if i != k):
                alive.remove(k)
                changed = True
                break
    return alive


def pure_nash(A: List[List[float]], tol: float = 1e-9) -> List[tuple]:
    """Symmetric game: (i, j) is a Nash equilibrium if i is a best response to j and j to i."""
    br = best_responses(A, tol)
    n = len(A)
    return [(i, j) for i in range(n) for j in range(n) if i in br[j] and j in br[i] and i <= j]


def fictitious_play(A: List[List[float]], iters: int = 20000) -> dict:
    """Mixed equilibrium of the two-player game (row payoff A, column payoff 1-A or -A: zero-sum view).
    Returns the empirical mixes and the game value."""
    n = len(A)
    row_counts, col_counts = [0] * n, [0] * n
    row_counts[0] = col_counts[0] = 1
    row_pay = [A[i][0] for i in range(n)]              # payoff of each row vs the column's history
    col_pay = [A[0][j] for j in range(n)]              # row's payoff vs each column (column minimises)
    for _ in range(iters):
        i = max(range(n), key=lambda k: (row_pay[k], -k))
        j = min(range(n), key=lambda k: (col_pay[k], k))
        row_counts[i] += 1
        col_counts[j] += 1
        for k in range(n):
            row_pay[k] += A[k][j]
            col_pay[k] += A[i][k]
    rt, ct = sum(row_counts), sum(col_counts)
    x = [c / rt for c in row_counts]
    y = [c / ct for c in col_counts]
    lower = min(sum(x[i] * A[i][j] for i in range(n)) for j in range(n))   # what x guarantees
    upper = max(sum(A[i][j] * y[j] for j in range(n)) for i in range(n))   # what y concedes at most
    return {"row_mix": x, "col_mix": y, "value_bounds": (lower, upper)}


def analyse(M: dict) -> dict:
    specs, W, G = M["specs"], M["win"], M["margin"]
    names = [display_name(s) for s in specs]
    fp = fictitious_play(W)
    support = {names[i]: round(p, 3) for i, p in enumerate(fp["row_mix"]) if p >= 0.02}
    return {
        "agents": names,
        "best_responses": {names[j]: [names[i] for i in br] for j, br in enumerate(best_responses(W))},
        "undominated": [names[i] for i in iterated_dominance(W)],
        "pure_nash": [(names[i], names[j]) for i, j in pure_nash(W)],
        "mixed_nash": support,
        "game_value": [round(v, 3) for v in fp["value_bounds"]],
        "constant_sum": all(abs(W[i][j] + W[j][i] - 1.0) < 1e-6 for i in range(len(W)) for j in range(len(W))),
        "mean_win_rate": {names[i]: round(sum(W[i][j] for j in range(len(W)) if j != i) / max(1, len(W) - 1), 3)
                          for i in range(len(W))},
        "margin_best_responses": {names[j]: [names[i] for i in br] for j, br in enumerate(best_responses(G))},
    }


def markdown(M: dict, R: dict, seconds: float) -> str:
    names = R["agents"]
    lines = ["# HexQuest meta-game: agents as strategies", "",
             f"{M['games_per_pair']} paired games per pair (every map from both seats), 2 players, "
             f"{seconds:.0f} s.", "",
             "## Win-rate payoff matrix (row agent against column agent)", "",
             "| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for i, n in enumerate(names):
        lines.append(f"| **{n}** | " + " | ".join(f"{M['win'][i][j]:.2f}" for j in range(len(names))) + " |")
    lines += ["", "## Mean score margin (row minus column, 95% CI)", "",
              "| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for i, n in enumerate(names):
        lines.append(f"| **{n}** | " + " | ".join(
            "-" if i == j else f"{M['margin'][i][j]:+.0f} ±{M['margin_ci'][i][j]:.0f}" for j in range(len(names))) + " |")
    lines += ["", "## Solution concepts", "",
              f"* Constant-sum (win rates add up to 1, every outcome Pareto optimal): **{R['constant_sum']}**",
              "* Best response to each agent: " + "; ".join(f"{k} -> {', '.join(v)}" for k, v in R["best_responses"].items()),
              f"* Survive iterated elimination of strictly dominated agents: **{', '.join(R['undominated'])}**",
              "* Pure Nash equilibria: " + (", ".join(f"({a}, {b})" for a, b in R["pure_nash"]) or "none"),
              "* Mixed Nash equilibrium (fictitious play): " + ", ".join(f"{k} {v:.0%}" for k, v in R["mixed_nash"].items()),
              f"* Game value for the row player: between {R['game_value'][0]:.3f} and {R['game_value'][1]:.3f}",
              "* Mean win rate against the field: " + ", ".join(f"{k} {v:.0%}" for k, v in
                                                              sorted(R["mean_win_rate"].items(), key=lambda kv: -kv[1])),
              "", "Reading: an agent in the equilibrium mix is one a rational player would pick knowing the others "
              "might too; an eliminated agent is never worth choosing. A non-transitive cycle in the best "
              "responses (A beats B beats C beats A) would show up as a mixed equilibrium with several agents."]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="Payoff matrix and equilibria of the agent meta-game.")
    ap.add_argument("--agents", nargs="+", default=["random", "reactive", "greedy", "adaptive", "learner"])
    ap.add_argument("--games", type=int, default=40, help="games per pair (even: each map from both seats)")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--radius", type=int, default=4, help="board radius (default 4: 61 hexes, see above)")
    ap.add_argument("--rounds", type=int, default=None)
    ap.add_argument("--out", default=str(REPORTS))
    a = ap.parse_args()
    kw = {k: v for k, v in (("board_radius", a.radius), ("rounds", a.rounds)) if v is not None}
    cfg = RulesConfig(**kw)
    t0 = time.time()
    M = payoff_matrix(a.agents, a.games, cfg, a.workers)
    R = analyse(M)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    md = markdown(M, R, time.time() - t0)
    (out / "game_theory.md").write_text(md, encoding="utf-8")
    (out / "game_theory.json").write_text(json.dumps({"matrix": M, "analysis": R}, indent=1), encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
