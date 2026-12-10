"""
Distributed training of the Oracle: data parallelism with a parameter server.

The single-process trainer (trainer.py) plays one game, updates the weights, plays the next. Self-play is
the expensive part and every game is independent given the current weights, so the work is split over
several worker processes (the same ideas as TensorFlow's distribution strategies in the labs):

    parameter server  this process: holds the weight vector w and its version number
    workers           K processes: PULL the current w, play G self-play / opponent-pool games with it,
                      compute the gradient of the TD(lambda) regression loss on those games, PUSH it back

Two update disciplines:

    sync   (like MirroredStrategy / MultiWorkerMirroredStrategy) every step all K workers start from the
           SAME w; the server waits for all of them, averages their gradients (an all-reduce) and applies
           one update. Equivalent to one big batch of K*G games: deterministic, but every step waits for the
           slowest worker (stragglers).
    async  (like ParameterServerStrategy) each worker's gradient is applied the moment it arrives and the
           worker immediately pulls the newest w. Nobody waits, but a gradient may have been computed on
           weights that are already a few versions old (STALENESS, reported below).

    python -m hexquest.learn.distributed --workers 4 --mode sync --games 800
    python -m hexquest.learn.distributed --workers 4 --mode async --games 800 --baseline

--baseline also runs the same budget with ONE worker, so the report shows the speed-up (it is below K:
starting processes and shipping weights and gradients costs time, as the labs point out). The result is saved
as models/learner_distributed.json; it is never deployed automatically (the pipeline's paired evaluation
decides that).
"""
import argparse
import random
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path
from typing import List, Sequence

from ..agents import make_agent
from ..agents.features import DEFAULT_WEIGHTS, FEATURE_NAMES
from ..agents.learner import LearnerAgent
from ..agents.model_io import save_model
from ..rules import RulesConfig
from .evaluate import head_to_head
from .trainer import dot, lambda_targets, play_training_game

BACKEND = Path(__file__).resolve().parents[2]
OPPONENTS = ("greedy", "adaptive", "random")
OPP_WEIGHTS = (0.6, 0.2, 0.2)


# ---------------------------------------------------------------------------- worker side

def worker_step(task: dict) -> dict:
    """Play task["games"] games with weights task["w"] and return the summed gradient (one data shard)."""
    t0 = time.perf_counter()
    w = task["w"]
    rules = RulesConfig(**task["rules"])
    rng = random.Random(task["seed"])
    grad = [0.0] * len(w)
    n = 0
    abs_err = 0.0
    for g in range(task["games"]):
        seed = task["seed"] * 1000 + g
        players = rng.choice((2, 3))
        if rng.random() < task["self_play"]:
            agents = [LearnerAgent(seed + i, weights=w, epsilon=task["eps"]) for i in range(players)]
            seats = list(range(players))
        else:
            seat = rng.randrange(players)
            opp = rng.choices(OPPONENTS, weights=OPP_WEIGHTS)[0]
            agents = [make_agent(opp, seed + i) for i in range(players)]
            agents[seat] = LearnerAgent(seed + seat, weights=w, epsilon=task["eps"])
            seats = [seat]
        traj, returns, _ = play_training_game(agents, seats, seed, rules)
        for s, feats in traj.items():
            values = [dot(w, f) for f in feats]
            for f, target in zip(feats, lambda_targets(values, returns[s], task["lam"])):
                err = max(-task["clip"], min(task["clip"], target - dot(w, f)))
                abs_err += abs(err)
                for i, x in enumerate(f):
                    grad[i] += err * x
                n += 1
    return {"grad": grad, "n": n, "abs_err": abs_err, "games": task["games"], "version": task["version"],
            "seconds": time.perf_counter() - t0, "worker_seed": task["seed"]}


# ---------------------------------------------------------------------------- parameter server

class ParameterServer:
    def __init__(self, w0: Sequence[float], alpha: float, frozen: Sequence[bool]):
        self.w = list(w0)
        self.version = 0
        self.alpha = alpha
        self.frozen = list(frozen)

    def apply(self, grads: List[dict]) -> None:
        """One update from one or more workers' gradients: averaged over all their samples (all-reduce)."""
        n = sum(g["n"] for g in grads)
        if n == 0:
            return
        for i in range(len(self.w)):
            if not self.frozen[i]:
                self.w[i] += self.alpha * sum(g["grad"][i] for g in grads) / n
        self.version += 1


def train_distributed(games: int = 800, workers: int = 4, mode: str = "sync", games_per_task: int = 10,
                      alpha: float = 0.02, lam: float = 0.5, eps: float = 0.1, self_play: float = 0.5,
                      clip: float = 10.0, seed: int = 0, rules: dict = None, log=print) -> dict:
    rules = rules or {}
    frozen = [n == "score_margin" for n in FEATURE_NAMES]
    ps = ParameterServer(DEFAULT_WEIGHTS, alpha, frozen)
    tasks_total = max(1, games // games_per_task)
    next_seed = [seed * 100_000 + 1]
    staleness: List[int] = []
    errs: List[float] = []
    t0 = time.perf_counter()
    worker_seconds = 0.0

    def make_task():
        s = next_seed[0]
        next_seed[0] += 1
        return {"w": list(ps.w), "version": ps.version, "games": games_per_task, "seed": s, "eps": eps,
                "lam": lam, "clip": clip, "self_play": self_play, "rules": rules}

    with ProcessPoolExecutor(workers) as pool:
        done_tasks = 0
        if mode == "sync":
            while done_tasks < tasks_total:
                k = min(workers, tasks_total - done_tasks)
                results = list(pool.map(worker_step, [make_task() for _ in range(k)]))   # barrier
                ps.apply(results)                                                        # all-reduce + update
                for r in results:
                    staleness.append(0)
                    errs.append(r["abs_err"] / max(1, r["n"]))
                    worker_seconds += r["seconds"]
                done_tasks += k
        else:
            running = {pool.submit(worker_step, make_task()) for _ in range(min(workers, tasks_total))}
            submitted = len(running)
            while running:
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for fut in finished:
                    r = fut.result()
                    staleness.append(ps.version - r["version"])      # updates applied since it pulled w
                    ps.apply([r])                                     # applied at once, no barrier
                    errs.append(r["abs_err"] / max(1, r["n"]))
                    worker_seconds += r["seconds"]
                    done_tasks += 1
                    if submitted < tasks_total:
                        running.add(pool.submit(worker_step, make_task()))
                        submitted += 1
    wall = time.perf_counter() - t0
    played = tasks_total * games_per_task
    out = {"mode": mode, "workers": workers, "games": played, "updates": ps.version, "wall_s": round(wall, 2),
           "games_per_s": round(played / wall, 2), "worker_busy_s": round(worker_seconds, 2),
           "utilisation": round(worker_seconds / (wall * workers), 3),
           "staleness_mean": round(sum(staleness) / max(1, len(staleness)), 2),
           "staleness_max": max(staleness) if staleness else 0,
           "mean_abs_error_last": round(sum(errs[-workers:]) / max(1, len(errs[-workers:])), 3),
           "weights": ps.w}
    log(f"{mode:5} x{workers}: {played} games, {ps.version} updates in {wall:.1f}s "
        f"({out['games_per_s']} games/s, utilisation {out['utilisation']:.0%}, "
        f"staleness mean {out['staleness_mean']} max {out['staleness_max']})")
    return out


def main():
    ap = argparse.ArgumentParser(description="Train the Oracle with K worker processes and a parameter server.")
    ap.add_argument("--games", type=int, default=800)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--mode", choices=("sync", "async"), default="sync")
    ap.add_argument("--games-per-task", type=int, default=10, help="games each worker plays per pull/push")
    ap.add_argument("--alpha", type=float, default=0.02)
    ap.add_argument("--lam", type=float, default=0.5)
    ap.add_argument("--eps", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--eval-games", type=int, default=100, help="paired evaluation games vs Warlord (0 = skip)")
    ap.add_argument("--baseline", action="store_true", help="also run the same budget with one worker")
    ap.add_argument("--out", default=str(BACKEND / "models" / "learner_distributed.json"))
    a = ap.parse_args()

    kw = dict(games=a.games, games_per_task=a.games_per_task, alpha=a.alpha, lam=a.lam, eps=a.eps, seed=a.seed)
    runs = []
    if a.baseline:
        runs.append(train_distributed(workers=1, mode=a.mode, **kw))
    res = train_distributed(workers=a.workers, mode=a.mode, **kw)
    runs.append(res)
    if a.baseline:
        print(f"speed-up with {a.workers} workers: {res['games_per_s'] / runs[0]['games_per_s']:.2f}x "
              f"(ideal {a.workers}x; the rest is process start-up, weight/gradient transfer and stragglers)")
    if a.eval_games:
        greedy = lambda sd: make_agent("greedy", sd)
        before = head_to_head(DEFAULT_WEIGHTS, greedy, a.eval_games)
        after = head_to_head(res["weights"], greedy, a.eval_games)
        print(f"vs Warlord (paired, {a.eval_games} games): untrained {before['win_rate']:.1%} "
              f"margin {before['margin']:+.1f}  ->  trained {after['win_rate']:.1%} margin {after['margin']:+.1f}")
        res["eval"] = {"before": before["win_rate"], "after": after["win_rate"], "margin_after": after["margin"]}
    save_model(a.out, res["weights"], {k: v for k, v in res.items() if k != "weights"})
    print(f"saved {Path(a.out).name} (not deployed)")


if __name__ == "__main__":
    main()
