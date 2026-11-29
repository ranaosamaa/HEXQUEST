"""
Tournament runner. Examples:
    python -m hexquest.tournament --agents greedy random --games 200
    python -m hexquest.tournament --agents planner greedy random --games 60 --workers 4
    python -m hexquest.tournament --agents "planner:rollouts=24" greedy --games 100 --events

Seats rotate every game so no agent keeps a positional advantage. Repeated names are pooled.
"""
import argparse
import dataclasses
import json
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from .agents import make_agent
from .rules import RulesConfig
from .runner import play_match
from .stats import mean_ci, percentile, wilson


_STORES = {}


def _store_for(path):
    """One MatchStore per worker process (SQLite connections are not shared across processes)."""
    if path not in _STORES:
        from .store import MatchStore
        _STORES[path] = MatchStore(path)
    return _STORES[path]


def _play_one(task):
    specs, game, seed0, cfg_dict, time_budget, db, tag = task
    n = len(specs)
    lineup = [(game + i) % n for i in range(n)]            # rotate seats
    seed = seed0 + game
    agents = [make_agent(specs[k], seed=seed) for k in lineup]
    store = _store_for(db) if db else None
    rec = play_match(agents, seed, RulesConfig(**cfg_dict), time_budget=time_budget, store=store,
                     match_id=f"t{tag}-g{game}" if store else None, source="tournament")
    return lineup, rec


def run_tournament(specs, games, seed0=0, cfg=None, workers=1, time_budget=5.0, db=None):
    """db: optional SQLite path; every game is then saved and can be replayed (python -m hexquest.replay)."""
    cfg = cfg or RulesConfig()
    tag = f"{int(time.time()) % 10**8}"
    tasks = [(specs, g, seed0, dataclasses.asdict(cfg), time_budget, db, tag) for g in range(games)]
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            outcomes = list(ex.map(_play_one, tasks, chunksize=1))
    else:
        outcomes = [_play_one(t) for t in tasks]

    stat = defaultdict(lambda: {"games": 0, "wins": 0.0, "scores": [], "margins": [],
                                "territory": [], "efficiency": [], "lat": [], "fail": 0, "completed": 0})
    for lineup, rec in outcomes:
        for seat, k in enumerate(lineup):
            st = stat[specs[k]]
            st["games"] += 1
            if seat in rec.winners:
                st["wins"] += 1.0 / len(rec.winners)
            others = [rec.scores[q] for q in range(len(lineup)) if q != seat]
            st["scores"].append(rec.scores[seat])
            st["margins"].append(rec.scores[seat] - max(others))
            st["territory"].append(rec.territory[seat])
            # resource efficiency: final score per resource the seat ever had (start + gathered)
            st["efficiency"].append(rec.scores[seat] / max(1, rec.income[seat]) if rec.income else 0.0)
            st["lat"].extend(rec.latencies[seat])
            st["fail"] += sum(rec.failures[seat].values())
            st["completed"] += 1 if rec.rounds_played >= cfg.rounds else 0
    return stat


def summarise(stat, specs, games) -> dict:
    """Plain-dict summary used by the console report and the saved JSON/Markdown reports."""
    out = {}
    for spec in dict.fromkeys(specs):
        st = stat[spec]
        lo, hi = wilson(st["wins"], st["games"])
        sm, sh = mean_ci(st["scores"])
        mm, mh = mean_ci(st["margins"])
        tm, th = mean_ci(st["territory"])
        em, eh = mean_ci(st["efficiency"])
        n_dec = max(1, len(st["lat"]))
        out[spec] = {
            "games": st["games"], "win_rate": st["wins"] / st["games"], "ci": [lo, hi],
            "score": sm, "score_ci": sh, "margin": mm, "margin_ci": mh, "territory": tm, "territory_ci": th,
            "efficiency": em, "efficiency_ci": eh,
            "lat_p50_ms": percentile(st["lat"], .5) * 1e3, "lat_p95_ms": percentile(st["lat"], .95) * 1e3,
            "lat_max_ms": max(st["lat"], default=0.0) * 1e3,
            "failures": st["fail"], "failure_rate": st["fail"] / n_dec,
            "completion_rate": st["completed"] / st["games"],
        }
    return out


def report(stat, specs, games):
    n = len(specs)
    summary = summarise(stat, specs, games)
    print(f"{games} games, {n} players, seats rotated. Fair share = {1/n:.0%}\n")
    print(f"{'agent':28} {'win rate':>9} {'95% CI':>15} {'score':>12} {'margin':>12} {'cells':>6} "
          f"{'eff':>5} {'lat p50/p95 ms':>15} {'fail':>5}")
    for spec, r in summary.items():
        print(f"{spec:28} {r['win_rate']:9.1%} [{r['ci'][0]:5.1%},{r['ci'][1]:5.1%}] "
              f"{r['score']:6.1f}±{r['score_ci']:4.1f} {r['margin']:+7.1f}±{r['margin_ci']:4.1f} "
              f"{r['territory']:6.1f} {r['efficiency']:5.2f} {r['lat_p50_ms']:7.1f}/{r['lat_p95_ms']:<7.1f} "
              f"{r['failures']:5d}")
    return summary


def write_markdown(path, summary, specs, games, cfg) -> None:
    lines = [f"# Tournament report", "", f"- agents: {', '.join(specs)}", f"- games: {games} (seats rotated)",
             f"- rules version: {cfg.version}, board radius {cfg.board_radius}, {cfg.rounds} rounds",
             f"- generated: {time.strftime('%Y-%m-%d %H:%M:%S')}", "",
             "| agent | win rate | 95% CI | score | margin | cells | efficiency | p50 ms | p95 ms | failures |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for spec, r in summary.items():
        lines.append(f"| {spec} | {r['win_rate']:.1%} | [{r['ci'][0]:.1%}, {r['ci'][1]:.1%}] | "
                     f"{r['score']:.1f} ± {r['score_ci']:.1f} | {r['margin']:+.1f} ± {r['margin_ci']:.1f} | "
                     f"{r['territory']:.1f} | {r['efficiency']:.2f} | {r['lat_p50_ms']:.1f} | {r['lat_p95_ms']:.1f} | "
                     f"{r['failures']} |")
    lines += ["", "Efficiency = final score / (starting + gathered resources). "
              "CIs are 95% (Wilson for win rate, normal approximation otherwise)."]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", nargs="+", required=True, help="one spec per seat, e.g. planner greedy random")
    ap.add_argument("--games", type=int, default=100)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--radius", type=int, default=5, help="5 = 91 cells, 6 = 127, 7 = 169")
    ap.add_argument("--events", action="store_true", help="enable dropout events too")
    ap.add_argument("--json", help="write raw summary to this file")
    ap.add_argument("--report", help="write a Markdown report to this file")
    ap.add_argument("--db", help="save every game to this SQLite file for replay/audit")
    a = ap.parse_args()

    cfg = RulesConfig(board_radius=a.radius, p_dropout=0.02 if a.events else 0.0)
    stat = run_tournament(a.agents, a.games, a.seed, cfg, a.workers, db=a.db)
    summary = report(stat, a.agents, a.games)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(summary, f, indent=1)
    if a.report:
        write_markdown(a.report, summary, a.agents, a.games, cfg)
        print(f"\nreport written to {a.report}")


if __name__ == "__main__":
    main()
