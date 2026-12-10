"""
Charts for a saved tournament. Reads the results.json that `python -m hexquest.tournament` writes and saves
PNG charts in a charts/ folder next to it, then adds them to that run's report.md.

    python -m hexquest.tournament_charts backend/reports/tournaments/<run folder>
    python -m hexquest.tournament_charts --latest          # the most recent run
    python -m hexquest.tournament_charts --all             # every saved run

Every chart uses the same colour for the same agent (the colours of the lobby's hexes), the same order
(the order the agents were given) and the same fonts, so charts from different runs can be compared.
Needs matplotlib (pip install matplotlib); the game server never imports this module.
"""
import argparse
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")                       # files only, no window
import matplotlib.pyplot as plt             # noqa: E402

from .agents import display_name            # noqa: E402
from .tournament import FORMAT, REPORTS     # noqa: E402

COLOURS = {"random": "#17BEBB", "reactive": "#9B5DE5", "greedy": "#2F6BFF", "planner": "#E63946",
           "adaptive": "#F4B400", "learner": "#2BA84A"}
EXTRA = ["#8D6E63", "#546E7A", "#D81B60", "#00897B", "#5E35B1", "#FB8C00"]
INK, GRID, FAIR = "#1E2A4A", "#D9D4C7", "#A86A12"

CHARTS = [
    ("win_rate.png", "Win rate with 95% confidence interval"),
    ("score_margin.png", "Score margin over the best rival"),
    ("territory.png", "Hexes held at the end"),
    ("decision_time.png", "Time per decision"),
    ("seat_fairness.png", "Win rate by seat"),
    ("win_rate_over_games.png", "Win rate as games accumulate"),
    ("head_to_head.png", "Head to head"),
]


def _style():
    plt.rcParams.update({
        "figure.figsize": (8, 4.6), "figure.dpi": 150, "savefig.bbox": "tight", "font.size": 10,
        "axes.edgecolor": GRID, "axes.labelcolor": INK, "axes.titlecolor": INK, "axes.titleweight": "bold",
        "axes.titlesize": 12, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
        "axes.spines.top": False, "axes.spines.right": False, "xtick.color": INK, "ytick.color": INK,
        "legend.frameon": False,
    })


def _label(spec: str) -> str:
    base = spec.split(":")[0]
    name = display_name(base)
    return name if spec == base else f"{name}\n({spec.split(':', 1)[1]})"


def _colours(agents):
    out, k = {}, 0
    for a in agents:
        base = a.split(":")[0]
        if base in COLOURS and COLOURS[base] not in out.values():
            out[a] = COLOURS[base]
        else:
            out[a] = EXTRA[k % len(EXTRA)]
            k += 1
    return out


def _subtitle(meta) -> str:
    return (f"{meta['games']} games, {meta['players']} players each, board radius {meta['board_radius']}, "
            f"rules {meta['rules_version']}")


def _save(fig, ax, out, name, title, meta):
    ax.set_title(title, loc="left", pad=18)
    ax.text(0, 1.02, _subtitle(meta), transform=ax.transAxes, fontsize=8.5, color="#6B6B6B")
    fig.savefig(out / name)
    plt.close(fig)
    return name


def make_charts(run_dir) -> list:
    """Draw every chart for one saved run; returns the chart file names."""
    run = Path(run_dir)
    data = json.loads((run / "results.json").read_text(encoding="utf-8"))
    if data.get("format") != FORMAT:
        raise ValueError(f"{run / 'results.json'} is not a {FORMAT} file")
    meta, summary, games = data["meta"], data["summary"], data["games"]
    agents = list(summary)
    col = _colours(agents)
    labels = [_label(a) for a in agents]
    out = run / "charts"
    out.mkdir(exist_ok=True)
    _style()
    files = []

    # 1. win rate with Wilson CI, against the fair share
    fig, ax = plt.subplots()
    wr = [summary[a]["win_rate"] for a in agents]
    err = [[w - summary[a]["ci"][0] for a, w in zip(agents, wr)], [summary[a]["ci"][1] - w for a, w in zip(agents, wr)]]
    ax.bar(labels, wr, color=[col[a] for a in agents], yerr=err, capsize=5, ecolor=INK, width=0.6)
    ax.axhline(meta["fair_share"], color=FAIR, ls="--", lw=1.2, label=f"fair share ({meta['fair_share']:.0%})")
    for i, w in enumerate(wr):
        ax.text(i, err[1][i] + w + 0.015, f"{w:.0%}", ha="center", color=INK, fontsize=9)
    ax.set_ylim(0, 1.05)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_ylabel("games won")
    ax.legend(loc="upper right")
    files.append(_save(fig, ax, out, *CHARTS[0], meta))

    # 2 + 3. distributions per agent (box plots) for margin and territory
    for (fname, title), key, ylabel, zero in ((CHARTS[1], "margin", "own score - best rival's score", True),
                                             (CHARTS[2], "territory", "hexes", False)):
        series = []
        for a in agents:
            vals = []
            for g in games:
                for seat, s in enumerate(g["seats"]):
                    if s != a:
                        continue
                    if key == "margin":
                        vals.append(g["scores"][seat] - max(g["scores"][q] for q in range(len(g["seats"])) if q != seat))
                    else:
                        vals.append(g["territory"][seat])
            series.append(vals)
        fig, ax = plt.subplots()
        bp = ax.boxplot(series, patch_artist=True, widths=0.55, showmeans=True,
                        meanprops={"marker": "D", "markerfacecolor": "white", "markeredgecolor": INK, "markersize": 5},
                        medianprops={"color": INK}, flierprops={"markersize": 3, "markeredgecolor": "#888"})
        ax.set_xticks(range(1, len(labels) + 1), labels)
        for patch, a in zip(bp["boxes"], agents):
            patch.set_facecolor(col[a])
            patch.set_alpha(0.85)
        if zero:
            ax.axhline(0, color=FAIR, lw=1.2, ls="--")
        ax.set_ylabel(ylabel)
        ax.text(1, -0.16, "box: middle half of the games, line: median, diamond: mean", transform=ax.transAxes,
                ha="right", fontsize=8, color="#6B6B6B")
        files.append(_save(fig, ax, out, fname, title, meta))

    # 4. decision time p50 / p95 on a log scale
    fig, ax = plt.subplots()
    xs = range(len(agents))
    p50 = [max(summary[a]["lat_p50_ms"], 0.01) for a in agents]
    p95 = [max(summary[a]["lat_p95_ms"], 0.01) for a in agents]
    ax.bar([x - 0.18 for x in xs], p50, width=0.36, color=[col[a] for a in agents], label="median (p50)")
    ax.bar([x + 0.18 for x in xs], p95, width=0.36, color=[col[a] for a in agents], alpha=0.45, hatch="//",
           edgecolor=INK, linewidth=0.3, label="95th percentile (p95)")
    for x, a, v in zip(xs, agents, p95):
        ax.text(x + 0.18, v * 1.15, f"{v:.1f}" if v >= 1 else f"{v:.2f}", ha="center", fontsize=8, color=INK)
    ax.set_yscale("log")
    ax.set_xticks(list(xs), labels)
    ax.set_ylabel("milliseconds per decision (log scale)")
    ax.legend(loc="upper left")
    files.append(_save(fig, ax, out, *CHARTS[3], meta))

    # 5. win rate per seat: rotation should leave no seat advantage
    fig, ax = plt.subplots()
    n = meta["players"]
    width = 0.8 / n
    for q in range(n):
        vals = [data["seat_win_rates"][a][q] or 0.0 for a in agents]
        ax.bar([x - 0.4 + width * (q + 0.5) for x in xs], vals, width=width * 0.92,
               color=[col[a] for a in agents], alpha=1.0 - 0.55 * q / max(1, n - 1), edgecolor=INK, linewidth=0.3)
    ax.axhline(meta["fair_share"], color=FAIR, ls="--", lw=1.2)
    ax.set_xticks(list(xs), labels)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_ylabel("games won from that seat")
    ax.text(1, -0.16, f"bars left to right: seat 1 to seat {n} (darker = earlier seat); dashed: fair share",
            transform=ax.transAxes, ha="right", fontsize=8, color="#6B6B6B")
    files.append(_save(fig, ax, out, *CHARTS[4], meta))

    # 6. cumulative win rate: does the result settle?
    fig, ax = plt.subplots()
    for a, lab in zip(agents, labels):
        won, played, xs_, ys_ = 0.0, 0, [], []
        for g in games:
            for seat, s in enumerate(g["seats"]):
                if s == a:
                    played += 1
                    if seat in g["winners"]:
                        won += 1.0 / len(g["winners"])
            if played:
                xs_.append(g["game"] + 1)
                ys_.append(won / played)
        ax.plot(xs_, ys_, color=col[a], lw=1.8, label=lab.replace("\n", " "))
    ax.axhline(meta["fair_share"], color=FAIR, ls="--", lw=1.2)
    ax.set_ylim(0, 1)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_xlabel("games played")
    ax.set_ylabel("win rate so far")
    ax.legend(loc="center left", bbox_to_anchor=(1.0, 0.5))
    files.append(_save(fig, ax, out, *CHARTS[5], meta))

    # 7. head to head heat map
    h2h = data["head_to_head"]
    m = [[(h2h[a][b] if a != b and h2h[a][b] is not None else float("nan")) for b in agents] for a in agents]
    fig, ax = plt.subplots(figsize=(1.4 + 1.1 * len(agents), 1.0 + 0.9 * len(agents)))
    im = ax.imshow(m, cmap="RdYlGn", vmin=0, vmax=1)
    ax.grid(False)
    short = [l.replace("\n", " ") for l in labels]
    ax.set_xticks(range(len(agents)), short, rotation=30, ha="right")
    ax.set_yticks(range(len(agents)), short)
    for i in range(len(agents)):
        for j in range(len(agents)):
            v = m[i][j]
            ax.text(j, i, "-" if i == j or v != v else f"{v:.2f}", ha="center", va="center", fontsize=9,
                    color="white" if v == v and (v < 0.2 or v > 0.8) else INK)
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="row finished ahead of column")
    files.append(_save(fig, ax, out, *CHARTS[6], meta))

    _add_to_report(run, files)
    return files


def _add_to_report(run: Path, files) -> None:
    rep = run / "report.md"
    if not rep.exists():
        return
    text = re.split(r"\n## Charts\n", rep.read_text(encoding="utf-8"))[0].rstrip("\n")
    titles = dict(CHARTS)
    text += "\n\n## Charts\n\n" + "".join(f"### {titles[f]}\n\n![{titles[f]}](charts/{f})\n\n" for f in files)
    rep.write_text(text, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", help="run folders (or results.json files)")
    ap.add_argument("--latest", action="store_true", help="the most recent run in backend/reports/tournaments")
    ap.add_argument("--all", action="store_true", help="every run in backend/reports/tournaments")
    a = ap.parse_args()
    saved = sorted(p.parent for p in REPORTS.glob("*/results.json"))
    runs = [Path(r).parent if r.endswith(".json") else Path(r) for r in a.runs]
    if a.latest and saved:
        runs.append(saved[-1])
    if a.all:
        runs += saved
    if not runs:
        ap.error("name a run folder, or use --latest / --all")
    for r in runs:
        files = make_charts(r)
        print(f"{r}: {len(files)} charts in {r / 'charts'}")


if __name__ == "__main__":
    main()
