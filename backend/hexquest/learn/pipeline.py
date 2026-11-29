"""
One command for the whole Learner workflow (proposal section 12.1 / 15):

    python -m hexquest.learn.pipeline --games 3000 --runs 3 --eval-games 400

1. trains `--runs` independent runs (different training seeds) from the same starting weights;
2. evaluates every run's best checkpoint AND the untrained version on held-out seeds that neither
   training nor checkpoint selection ever used (paired design: same seeds and seats for both);
3. registers every checkpoint in models/registry.json (id, parent, algorithm, hyper-parameters,
   seeds, code commit, rules version, games, wall-clock, evaluation scores, file hash, status);
4. promotes the best run to models/learner_best.json ONLY if its gain over the untrained version is
   statistically supported (paired 95% CI of the margin gain above zero); otherwise it stays a
   "candidate" and the deployed model is unchanged (--no-promote never touches the deployment);
5. writes a Markdown + JSON report and an SVG learning-curve plot to reports/.

Models whose rules_version differs from the current rules are marked "stale" in the registry.
"""
import argparse
import json
import shutil
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from ..agents import make_agent
from ..agents.features import DEFAULT_WEIGHTS, FEATURE_NAMES
from ..agents.model_io import file_hash, load_model, model_id, save_model
from ..rules import RULES_VERSION, RulesConfig
from .evaluate import paired_improvement
from .trainer import TrainConfig, train

BACKEND = Path(__file__).resolve().parents[2]
HELD_OUT_SEEDS = 9_000_000             # disjoint from training seeds and checkpoint-selection seeds (1e6)
ALGORITHM = "linear value function, afterstate TD(lambda) / Monte Carlo targets, epsilon-greedy self-play"


def code_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=BACKEND, capture_output=True,
                              text=True, timeout=10).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def load_registry(models_dir: Path) -> dict:
    path = models_dir / "registry.json"
    reg = json.loads(path.read_text()) if path.is_file() else {"models": []}
    for m in reg["models"]:
        if m.get("rules_version") != RULES_VERSION and m.get("status") != "retired":
            m["stale"] = True          # rules changed: re-evaluate before trusting it
    return reg


def save_registry(models_dir: Path, reg: dict) -> None:
    (models_dir / "registry.json").write_text(json.dumps(reg, indent=1))


def svg_curves(runs, path: Path, width=720, height=360) -> None:
    """Dependency-free SVG plot: held-out-selection win rate vs Greedy against training games."""
    pad_l, pad_b, pad_t, pad_r = 60, 44, 24, 150
    max_g = max((r["history"][-1]["games"] for r in runs if r["history"]), default=1) or 1
    def x(g): return pad_l + (width - pad_l - pad_r) * g / max_g
    def y(v): return pad_t + (height - pad_t - pad_b) * (1 - v)
    colours = ["#2a6fdb", "#d6483f", "#2fb59b", "#8a5be0", "#d79a22", "#555"]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" font-family="sans-serif" font-size="12">',
           f'<rect width="{width}" height="{height}" fill="white"/>']
    for v in (0.0, 0.25, 0.5, 0.75, 1.0):
        out.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#ddd"/>')
        out.append(f'<text x="{pad_l - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:.0%}</text>')
    out.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(0.5):.1f}" y2="{y(0.5):.1f}" stroke="#999" stroke-dasharray="4 3"/>')
    for k, r in enumerate(runs):
        c = colours[k % len(colours)]
        pts = " ".join(f"{x(h['games']):.1f},{y(h['win_vs_greedy']):.1f}" for h in r["history"])
        band = [f"{x(h['games']):.1f},{y(h['ci_hi']):.1f}" for h in r["history"]] + \
               [f"{x(h['games']):.1f},{y(h['ci_lo']):.1f}" for h in reversed(r["history"])]
        out.append(f'<polygon points="{" ".join(band)}" fill="{c}" fill-opacity="0.12" stroke="none"/>')
        out.append(f'<polyline points="{pts}" fill="none" stroke="{c}" stroke-width="2"/>')
        out.append(f'<text x="{width - pad_r + 10}" y="{pad_t + 16 + 18 * k}" fill="{c}">run {r["run"]} (seed {r["seed"]})</text>')
    out.append(f'<text x="{(width - pad_r + pad_l) / 2:.0f}" y="{height - 10}" text-anchor="middle">training games</text>')
    out.append(f'<text x="14" y="{height / 2:.0f}" transform="rotate(-90 14 {height / 2:.0f})" text-anchor="middle">win rate vs Greedy</text>')
    out.append("</svg>")
    path.write_text("\n".join(out))


def run_pipeline(games: int, runs: int, eval_games: int, players: tuple, models_dir: Path, reports_dir: Path,
                 seed0: int = 0, promote: bool = True, train_eval_games: int = 100, eval_every: int = 250,
                 log=print) -> dict:
    models_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    reg = load_registry(models_dir)
    commit = code_commit()
    rules = RulesConfig()
    base = list(DEFAULT_WEIGHTS)
    base_id = model_id(base)
    greedy = lambda sd: make_agent("greedy", sd)
    random_ = lambda sd: make_agent("random", sd)

    results = []
    for k in range(runs):
        seed = seed0 + k
        run_dir = models_dir / "runs" / f"{stamp}-r{k}"
        cfg = TrainConfig(games=games, players=players, seed=seed, out_dir=str(run_dir),
                          eval_games=train_eval_games, eval_every=eval_every)
        log(f"\n=== run {k}  (training seed {seed}) ===")
        t0 = time.time()
        best_w, history = train(cfg, log=log)
        wall = time.time() - t0
        best_path = run_dir / "learner_best.json"
        log(f"held-out evaluation of run {k} ({eval_games} games per opponent) ...")
        vs_g = paired_improvement(best_w, base, greedy, eval_games, 2, rules, HELD_OUT_SEEDS)
        vs_r = paired_improvement(best_w, base, random_, max(40, eval_games // 4), 2, rules, HELD_OUT_SEEDS)
        mid = model_id(best_w)
        entry = {
            "model_id": mid, "parent_model_id": base_id, "algorithm": ALGORITHM,
            "hyperparameters": {k2: v for k2, v in asdict(cfg).items() if k2 not in ("out_dir", "init_path", "rules")},
            "training_seed": seed, "code_commit": commit, "rules_version": RULES_VERSION,
            "games_trained": games, "wall_clock_s": round(wall, 1), "created": stamp,
            "file": str(best_path.relative_to(models_dir)).replace("\\", "/"), "file_hash": file_hash(best_path),
            "curve": str((run_dir / "training_log.csv").relative_to(models_dir)).replace("\\", "/"),
            "eval": {"held_out_seed_base": HELD_OUT_SEEDS, "games": eval_games,
                     "vs_greedy": vs_g["new"], "untrained_vs_greedy": vs_g["old"],
                     "margin_gain_vs_untrained": round(vs_g["margin_gain"], 2),
                     "margin_gain_ci": round(vs_g["margin_gain_ci"], 2), "significant": vs_g["significant"],
                     "vs_random": vs_r["new"]},
            "status": "candidate",
        }
        reg["models"] = [m for m in reg["models"] if m.get("model_id") != mid] + [entry]
        results.append({"run": k, "seed": seed, "entry": entry, "history": history, "weights": best_w})
        log(f"run {k}: model {mid}  vs greedy {vs_g['new']['win_rate']:.1%} "
            f"(untrained {vs_g['old']['win_rate']:.1%})  margin gain {vs_g['margin_gain']:+.1f} "
            f"± {vs_g['margin_gain_ci']:.1f}  -> {'significant' if vs_g['significant'] else 'not significant'}")

    best = max(results, key=lambda r: (r["entry"]["eval"]["significant"], r["entry"]["eval"]["vs_greedy"]["win_rate"]))
    promoted = False
    if promote and best["entry"]["eval"]["significant"]:
        for m in reg["models"]:
            if m.get("status") == "accepted":
                m["status"] = "retired"
        best["entry"]["status"] = "accepted"
        src = models_dir / best["entry"]["file"]
        shutil.copyfile(src, models_dir / "learner_best.json")
        shutil.copyfile(models_dir / best["entry"]["curve"], models_dir / "training_log.csv")
        promoted = True
        log(f"\nPROMOTED model {best['entry']['model_id']} to {models_dir / 'learner_best.json'}")
    else:
        log("\nNo run showed a statistically supported gain (or --no-promote): deployment unchanged.")
    save_registry(models_dir, reg)

    # ------------------------------------------------------------------ report
    svg = reports_dir / f"learning_{stamp}.svg"
    svg_curves(results, svg)
    lines = ["# Learner training and evaluation report", "",
             f"- generated {stamp}, code commit `{commit}`, rules version {RULES_VERSION}",
             f"- {runs} independent runs x {games} training games ({', '.join(map(str, players))} players)",
             f"- held-out evaluation: {eval_games} paired games per opponent, seeds from {HELD_OUT_SEEDS:,} "
             "(never used for training or checkpoint selection)",
             f"- algorithm: {ALGORITHM}", "",
             "| run | model | win vs Greedy | 95% CI | untrained vs Greedy | margin gain vs untrained (95% CI) | win vs Random | train time | status |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        e, ev = r["entry"], r["entry"]["eval"]
        lines.append(f"| {r['run']} | `{e['model_id']}` | {ev['vs_greedy']['win_rate']:.1%} | "
                     f"[{ev['vs_greedy']['ci'][0]:.1%}, {ev['vs_greedy']['ci'][1]:.1%}] | "
                     f"{ev['untrained_vs_greedy']['win_rate']:.1%} | {ev['margin_gain_vs_untrained']:+.1f} ± "
                     f"{ev['margin_gain_ci']:.1f} {'(significant)' if ev['significant'] else ''} | "
                     f"{ev['vs_random']['win_rate']:.1%} | {e['wall_clock_s']:.0f} s | {e['status']} |")
    lines += ["", f"Training cost: {runs * games} games in {sum(r['entry']['wall_clock_s'] for r in results):.0f} s "
              "of wall-clock time on this machine.", "",
              f"Deployment: {'promoted `' + best['entry']['model_id'] + '`' if promoted else 'unchanged'}.", "",
              f"![learning curves]({svg.name})", "", "## Learned weights of the best run", "",
              "| feature | initial | learned |", "|---|---|---|"]
    for name, a, b in zip(FEATURE_NAMES, base, best["weights"]):
        lines.append(f"| {name} | {a:.2f} | {b:.2f} |")
    lines += ["", "Interpretation: a run counts as an improvement only when the paired 95% confidence interval of "
              "its score-margin gain over the untrained version (same seeds, same seats) lies above zero. "
              "Dice variance and seat advantage are controlled by the paired design but remain limitations."]
    md = reports_dir / f"learning_{stamp}.md"
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    js = reports_dir / f"learning_{stamp}.json"
    js.write_text(json.dumps({"runs": [{"run": r["run"], "seed": r["seed"], "entry": r["entry"],
                                         "history": r["history"]} for r in results],
                              "promoted": promoted}, indent=1))
    log(f"report: {md}")
    return {"results": results, "promoted": promoted, "report": str(md), "registry": reg}


def main():
    ap = argparse.ArgumentParser(description="Train, evaluate, register and (if justified) deploy the Learner.")
    ap.add_argument("--games", type=int, default=3000, help="training games per run")
    ap.add_argument("--runs", type=int, default=3, help="independent training runs (different seeds)")
    ap.add_argument("--eval-games", type=int, default=400, help="held-out paired games per opponent")
    ap.add_argument("--train-eval-games", type=int, default=100, help="games per checkpoint-selection evaluation")
    ap.add_argument("--eval-every", type=int, default=250)
    ap.add_argument("--players", type=int, nargs="+", default=[2, 3])
    ap.add_argument("--seed", type=int, default=0, help="training seed of the first run")
    ap.add_argument("--models", default=str(BACKEND / "models"))
    ap.add_argument("--reports", default=str(BACKEND / "reports"))
    ap.add_argument("--no-promote", action="store_true")
    a = ap.parse_args()
    run_pipeline(a.games, a.runs, a.eval_games, tuple(a.players), Path(a.models), Path(a.reports), a.seed,
                 not a.no_promote, a.train_eval_games, a.eval_every)


if __name__ == "__main__":
    main()
