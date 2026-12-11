"""
Tournament runner. Examples:
    python -m hexquest.tournament --agents greedy random --games 200
    python -m hexquest.tournament --agents planner greedy random --games 60 --workers 4
    python -m hexquest.tournament --agents "planner:rollouts=24" greedy --games 100 --events

Seats rotate every game so no agent keeps a positional advantage. Repeated names are pooled.

Every run is saved in its own folder, backend/reports/tournaments/<date>-<time>_<agents>/ (or --out):
    results.json   everything below in one file (format "hexquest-tournament/1")
    summary.csv    one row per agent: win rate and its 95% CI, score, margin, territory, latency, failures
    games.csv      one row per agent per game: seat, seed, score, margin, cells, rank, win share, latency
    report.md      the summary table, head-to-head table and the charts
    charts/*.png   made by hexquest.tournament_charts (also on its own: python -m hexquest.tournament_charts DIR)
"""
import argparse
import csv
import dataclasses
import json
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .agents import seat_agent
from .rules import RulesConfig
from .runner import play_match
from .stats import mean_ci, percentile, wilson

FORMAT = "hexquest-tournament/1"
REPORTS = Path(__file__).resolve().parents[1] / "reports" / "tournaments"


_STORES = {}


def _store_for(path):
    """One MatchStore per worker process (SQLite connections are not shared across processes)."""
    if path not in _STORES:
        from .store import MatchStore
        _STORES[path] = MatchStore(path)
    return _STORES[path]


def _play_one(task):
    specs, game, seed0, cfg_dict, time_budget, db, tag, coach = task
    n = len(specs)
    lineup = [(game + i) % n for i in range(n)]            # rotate seats
    seed = seed0 + game
    agents = [seat_agent(specs[k], seed, coach) for k in lineup]
    store = _store_for(db) if db else None
    rec = play_match(agents, seed, RulesConfig(**cfg_dict), time_budget=time_budget, store=store,
                     match_id=f"t{tag}-g{game}" if store else None, source="tournament")
    return lineup, rec


def run_tournament(specs, games, seed0=0, cfg=None, workers=1, time_budget=5.0, db=None, rows=None,
                   coach="off"):
    """coach: "off" (default), "rules" or "llm": coached agents change style during each game (agents/styled.py).
    db: optional SQLite path; every game is then saved and can be replayed (python -m hexquest.replay).
    rows: optional list that receives one dict per game (seed, lineup, scores, cells, winners, latency...)."""
    cfg = cfg or RulesConfig()
    tag = f"{int(time.time()) % 10**8}"
    tasks = [(specs, g, seed0, dataclasses.asdict(cfg), time_budget, db, tag, coach) for g in range(games)]
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            outcomes = list(ex.map(_play_one, tasks, chunksize=1))
    else:
        outcomes = [_play_one(t) for t in tasks]

    stat = defaultdict(lambda: {"games": 0, "wins": 0.0, "scores": [], "margins": [],
                                "territory": [], "efficiency": [], "lat": [], "fail": 0, "completed": 0})
    for g, (lineup, rec) in enumerate(outcomes):
        if rows is not None:
            rows.append({
                "game": g, "seed": seed0 + g, "rounds_played": rec.rounds_played,
                "seats": [specs[k] for k in lineup], "scores": list(rec.scores), "territory": list(rec.territory),
                "winners": list(rec.winners),
                "lat_mean_ms": [1e3 * sum(l) / max(1, len(l)) for l in rec.latencies],
                "lat_max_ms": [1e3 * max(l, default=0.0) for l in rec.latencies],
                "decisions": [len(l) for l in rec.latencies],
                "failures": [sum(f.values()) for f in rec.failures],
                "efficiency": [rec.scores[q] / max(1, rec.income[q]) if rec.income else 0.0
                               for q in range(len(lineup))],
            })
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


def _ms(x: float) -> str:
    return f"{x:.1f}" if x >= 1 else f"{x:.2f}"


def write_markdown(path, summary, specs, games, cfg, data=None, charts=None) -> None:
    meta = (data or {}).get("meta", {})
    lines = ["# Tournament report", "",
             f"- agents: {', '.join(specs)}",
             f"- games: {games}, {len(specs)} players per game, seats rotated every game "
             f"(fair share = {1 / len(specs):.0%})",
             f"- rules version {cfg.version}, board radius {cfg.board_radius}, {cfg.rounds} rounds, "
             f"dropout events {'on' if cfg.p_dropout > 0 else 'off'}"]
    if meta:
        lines.append(f"- seeds {meta.get('seed', 0)} to {meta.get('seed', 0) + games - 1}, "
                     f"{meta.get('workers', 1)} worker process(es), {meta.get('seconds', 0):.1f} s")
    lines += [f"- generated: {time.strftime('%Y-%m-%d %H:%M:%S')}", "",
              "## Results", "",
              "| agent | win rate | 95% CI | score | margin | cells | efficiency | p50 ms | p95 ms | failures |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for spec, r in summary.items():
        lines.append(f"| {spec} | {r['win_rate']:.1%} | [{r['ci'][0]:.1%}, {r['ci'][1]:.1%}] | "
                     f"{r['score']:.1f} ± {r['score_ci']:.1f} | {r['margin']:+.1f} ± {r['margin_ci']:.1f} | "
                     f"{r['territory']:.1f} | {r['efficiency']:.2f} | {_ms(r['lat_p50_ms'])} | {_ms(r['lat_p95_ms'])} | "
                     f"{r['failures']} |")
    if data and data.get("head_to_head"):
        names = list(data["head_to_head"])
        lines += ["", "## Head to head", "",
                  "Share of shared games in which the row agent finished ahead of the column agent.", "",
                  "| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
        for a in names:
            cells = ["-" if a == b or data["head_to_head"][a][b] is None else f"{data['head_to_head'][a][b]:.2f}"
                     for b in names]
            lines.append(f"| **{a}** | " + " | ".join(cells) + " |")
    lines += ["", "## How it is measured", "",
              "- **Win rate**: share of games won; a tie for first gives each tied seat an equal share. "
              "The 95% interval is a Wilson score interval.",
              "- **Score**: final score (20 per hex + 1 per coin). **Margin**: own score minus the best rival's "
              "score (positive = won by that much).",
              "- **Cells**: hexes held at the end. **Efficiency**: final score / (starting + gathered coins).",
              "- **p50 / p95 ms**: median and 95th percentile time per decision. **Failures**: crashes, "
              "illegal moves and decisions over 1.5 x the time budget, each played as a Pass.",
              "- Intervals for means use the normal approximation (mean ± 1.96 standard errors)."]
    if charts:
        lines += ["", "## Charts", ""]
        for title, file in charts:
            lines += [f"### {title}", "", f"![{title}](charts/{file})", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------- saved results

def _ranks(scores, territory):
    """1 = best. Seats with the same (score, cells) share the better rank."""
    keys = list(zip(scores, territory))
    return [1 + sum(1 for o in keys if o > k) for k in keys]


def seat_rows(games_rows):
    """One row per agent per game (the long format used by games.csv and the charts)."""
    out = []
    for r in games_rows:
        n = len(r["seats"])
        ranks = _ranks(r["scores"], r["territory"])
        for seat in range(n):
            best_other = max(r["scores"][q] for q in range(n) if q != seat)
            out.append({
                "game": r["game"], "seed": r["seed"], "agent": r["seats"][seat], "seat": seat,
                "score": r["scores"][seat], "margin": r["scores"][seat] - best_other,
                "territory": r["territory"][seat], "rank": ranks[seat],
                "win_share": round(1.0 / len(r["winners"]), 4) if seat in r["winners"] else 0.0,
                "efficiency": round(r["efficiency"][seat], 4),
                "lat_mean_ms": round(r["lat_mean_ms"][seat], 3), "lat_max_ms": round(r["lat_max_ms"][seat], 3),
                "decisions": r["decisions"][seat], "failures": r["failures"][seat],
                "rounds_played": r["rounds_played"],
            })
    return out


def head_to_head(games_rows, specs):
    """ahead[a][b]: share of the games with both a and b in which a finished strictly ahead of b
    (higher score, then more cells); ties count half. With repeated names the copies are pooled."""
    names = list(dict.fromkeys(specs))
    won = {a: {b: 0.0 for b in names} for a in names}
    met = {a: {b: 0 for b in names} for a in names}
    for r in games_rows:
        keys = list(zip(r["scores"], r["territory"]))
        for i, a in enumerate(r["seats"]):
            for j, b in enumerate(r["seats"]):
                if i == j:
                    continue
                met[a][b] += 1
                won[a][b] += 1.0 if keys[i] > keys[j] else 0.5 if keys[i] == keys[j] else 0.0
    return {a: {b: (round(won[a][b] / met[a][b], 4) if met[a][b] else None) for b in names} for a in names}


def seat_win_rates(games_rows, specs):
    """Win share of each agent per seat position: a check that seat rotation removed the seat advantage."""
    n = len(specs)
    wins = defaultdict(lambda: [0.0] * n)
    played = defaultdict(lambda: [0] * n)
    for r in games_rows:
        for seat, a in enumerate(r["seats"]):
            played[a][seat] += 1
            if seat in r["winners"]:
                wins[a][seat] += 1.0 / len(r["winners"])
    return {a: [round(wins[a][q] / played[a][q], 4) if played[a][q] else None for q in range(n)]
            for a in dict.fromkeys(specs)}


def default_out_dir(specs) -> Path:
    tag = "-vs-".join(re.sub(r"[^A-Za-z0-9=]+", "_", s.split(":")[0]) for s in dict.fromkeys(specs))[:60]
    return REPORTS / f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}"


def save_results(out_dir, summary, games_rows, specs, games, cfg, meta) -> Path:
    """Write results.json, summary.csv, games.csv and report.md into out_dir and return the folder."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    long_rows = seat_rows(games_rows)
    data = {
        "format": FORMAT,
        "meta": {**meta, "agents": list(specs), "games": games, "players": len(specs),
                 "fair_share": 1 / len(specs), "rules_version": cfg.version, "board_radius": cfg.board_radius,
                 "rounds": cfg.rounds, "dropout_events": cfg.p_dropout > 0,
                 "generated": time.strftime("%Y-%m-%d %H:%M:%S")},
        "summary": summary,
        "head_to_head": head_to_head(games_rows, specs),
        "seat_win_rates": seat_win_rates(games_rows, specs),
        "games": games_rows,
    }
    (out / "results.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    cols = ["agent", "games", "win_rate", "win_rate_ci_low", "win_rate_ci_high", "score", "score_ci", "margin",
            "margin_ci", "territory", "territory_ci", "efficiency", "efficiency_ci", "lat_p50_ms", "lat_p95_ms",
            "lat_max_ms", "failures", "failure_rate", "completion_rate"]
    with open(out / "summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for spec, r in summary.items():
            flat = {**r, "agent": spec, "win_rate_ci_low": r["ci"][0], "win_rate_ci_high": r["ci"][1]}
            w.writerow([round(flat[c], 4) if isinstance(flat[c], float) else flat[c] for c in cols])
    with open(out / "games.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(long_rows[0].keys()) if long_rows else ["game"])
        w.writeheader()
        w.writerows(long_rows)
    write_markdown(out / "report.md", summary, specs, games, cfg, data=data)
    return out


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
    ap.add_argument("--out", help="results folder (default: backend/reports/tournaments/<date>-<time>_<agents>)")
    ap.add_argument("--no-save", action="store_true", help="only print the table")
    ap.add_argument("--no-charts", action="store_true", help="save the results but do not draw the charts")
    ap.add_argument("--coach", choices=["off", "rules", "llm"], default="off",
                    help="let the thinking agents change style during each game (llm needs GROQ_API_KEY)")
    a = ap.parse_args()

    cfg = RulesConfig(board_radius=a.radius, p_dropout=0.02 if a.events else 0.0)
    rows = []
    t0 = time.perf_counter()
    stat = run_tournament(a.agents, a.games, a.seed, cfg, a.workers, db=a.db, rows=rows, coach=a.coach)
    seconds = time.perf_counter() - t0
    summary = report(stat, a.agents, a.games)
    if not a.no_save:
        out = save_results(a.out or default_out_dir(a.agents), summary, rows, a.agents, a.games, cfg,
                           {"seed": a.seed, "workers": a.workers, "seconds": round(seconds, 2), "db": a.db or "",
                            "coach": a.coach})
        print(f"\nresults saved in {out}")
        if not a.no_charts:
            try:
                from .tournament_charts import make_charts
                files = make_charts(out)
                print(f"{len(files)} charts in {out / 'charts'}")
            except ImportError:
                print("charts skipped: matplotlib is not installed (pip install matplotlib), then run\n"
                      f"  python -m hexquest.tournament_charts \"{out}\"")
    if a.json:
        with open(a.json, "w") as f:
            json.dump(summary, f, indent=1)
    if a.report:
        write_markdown(a.report, summary, a.agents, a.games, cfg)
        print(f"\nreport written to {a.report}")


if __name__ == "__main__":
    main()
