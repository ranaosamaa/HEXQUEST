"""
Load tests and the scaling experiment (distributed-systems proposal: "Evaluate performance, consistency and
scalability under different workloads"; "performance measurements comparing single-worker and
multi-worker deployments, including latency, throughput, concurrent match capacity and recovery time").

Every match is driven by one bot client over the real WebSocket protocol, through the gateway(s): the bot
plays the human seat with seeded random legal moves and answers instantly, the other seats are computer
players running on the server. A slot starts a new match as soon as its match ends, so N matches are live
for the whole measurement window. Two workloads:

    stress    agents do not pause (HEXQUEST_AGENT_DELAY=0) and are cheap (Warlord, Tactician, Wanderer):
              finds the throughput ceiling of a deployment and which component saturates first
    capacity  the real pacing (1.2 s per computer turn) and the lobby's default opponents, including the
              Strategist: how many concurrent matches a deployment holds within the latency targets

Measured
    throughput      actions applied per second, whole deployment
    latency         bot ACTION sent -> its RESULT received (gateway + worker validation + database write +
                    broadcast), p50 / p95 / p99
    turn overhead   (capacity) time a computer turn took beyond its planned pause: agent computation plus
                    any queueing on an overloaded worker
    capacity        largest N within the targets (p95 latency <= --slo-ms; capacity workload also p95 turn
                    overhead <= --overhead-slo-ms)
    consistency     each RESULT seq is exactly last+1 and no STATE is older than one already seen (also across
                    a failover); afterwards every stored match is replayed and its hashes checked, and its
                    action sequence must have no gaps
    recovery        a worker is hard-killed mid-run: for every match it was running, the time from the kill until
                    the client is back in that match on another worker (its SNAPSHOT or next action); matches lost

    python -m hexquest.loadtest run   --url ws://127.0.0.1:8765/ws --matches 16 --duration 30
    python -m hexquest.loadtest bench --workload stress   --workers 1 2 4 --matches 8 16 32 64
    python -m hexquest.loadtest bench --workload capacity --workers 1 2 4 --matches 8 16 32 64 --failover
(bench starts and stops its own local clusters; results go to reports/ds/)
"""
import argparse
import asyncio
import json
import random
import shutil
import statistics
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import websockets

REPORTS = Path(__file__).resolve().parents[1] / "reports" / "ds"
ATTACK = 3

WORKLOADS = {
    "stress": {"seats": ["human", "agent:greedy", "agent:adaptive", "agent:random"], "agent_delay": 0.0,
               "rounds": 20},
    "capacity": {"seats": ["human", "agent:planner", "agent:greedy", "agent:random"], "agent_delay": 1.2,
                 "rounds": 40},
}
SEATS = WORKLOADS["stress"]["seats"]


def pct(xs: List[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def dist(xs: List[float]) -> dict:
    return {"n": len(xs), "p50": round(pct(xs, 0.5), 2), "p95": round(pct(xs, 0.95), 2),
            "p99": round(pct(xs, 0.99), 2), "mean": round(statistics.fmean(xs), 2) if xs else 0.0}


@dataclass
class RunStats:
    duration: float = 0.0
    actions: int = 0
    latencies_ms: List[float] = field(default_factory=list)
    overhead_ms: List[float] = field(default_factory=list)
    matches_started: int = 0
    matches_completed: int = 0
    errors: Dict[str, int] = field(default_factory=dict)
    order_violations: int = 0
    stale_states: int = 0
    failovers: int = 0
    recovery_s: List[float] = field(default_factory=list)
    lost_matches: int = 0
    match_ids: List[str] = field(default_factory=list)
    started: float = 0.0
    kill_time: Optional[float] = None

    def error(self, code: str) -> None:
        self.errors[code] = self.errors.get(code, 0) + 1

    def merge(self, other: "RunStats") -> "RunStats":
        self.duration = max(self.duration, other.duration)
        for k in ("actions", "matches_started", "matches_completed", "order_violations", "stale_states",
                  "failovers", "lost_matches"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        for k in ("latencies_ms", "overhead_ms", "recovery_s", "match_ids"):
            getattr(self, k).extend(getattr(other, k))
        for code, n in other.errors.items():
            self.errors[code] = self.errors.get(code, 0) + n
        return self

    def summary(self) -> dict:
        dur = max(1e-6, self.duration)
        return {"duration_s": round(dur, 2), "actions": self.actions,
                "throughput_aps": round(self.actions / dur, 1),
                "latency_ms": dist(self.latencies_ms), "turn_overhead_ms": dist(self.overhead_ms),
                "matches_started": self.matches_started, "matches_completed": self.matches_completed,
                "errors": self.errors, "order_violations": self.order_violations,
                "stale_states": self.stale_states, "failovers": self.failovers,
                "recovery_s": {"n": len(self.recovery_s), "p50": round(pct(self.recovery_s, 0.5), 2),
                               "max": round(max(self.recovery_s), 2) if self.recovery_s else 0.0},
                "lost_matches": self.lost_matches}


async def _slot(url: str, slot: int, stats: RunStats, measure_from: float, stop_at: float, wl: dict,
                seed: int) -> None:
    rng = random.Random(seed * 1000 + slot)
    while time.perf_counter() < stop_at:
        try:
            await _one_match(url, slot, stats, measure_from, stop_at, wl, rng)
        except (OSError, websockets.WebSocketException, asyncio.TimeoutError) as e:
            stats.error(type(e).__name__)
            await asyncio.sleep(0.5)


async def _one_match(url, slot, stats: RunStats, measure_from, stop_at, wl, rng) -> None:
    seats, delay = wl["seats"], float(wl["agent_delay"])
    async with websockets.connect(url, max_size=None, open_timeout=10) as ws:
        await ws.send(json.dumps({"type": "START", "player_count": len(seats), "rounds": wl["rounds"],
                                  "map_seed": rng.randint(1, 10 ** 6), "seats": seats, "human_turn_seconds": 0,
                                  "client_id": f"bot-{slot}", "display_name": f"Bot {slot}"}))
        stats.matches_started += 1
        pending: Dict[str, float] = {}
        last_seq, last_version = 0, -1
        in_failover = waiting_recovery = False
        mine: List[int] = []
        last_t: Optional[float] = None
        last_attack = False
        while True:
            remaining = stop_at - time.perf_counter()
            if remaining <= 0:
                if waiting_recovery:
                    stats.lost_matches += 1
                return
            try:
                raw = await asyncio.wait_for(ws.recv(), min(remaining, 60.0))
            except asyncio.TimeoutError:
                if time.perf_counter() < stop_at:
                    stats.error("timeout")
                if waiting_recovery:
                    stats.lost_matches += 1
                return
            now = time.perf_counter()
            measuring = measure_from <= now <= stop_at
            m = json.loads(raw)
            t = m.get("type")
            if t == "JOINED":
                mine = list(m.get("seats") or [])
                if m.get("match_id") and m["match_id"] not in stats.match_ids:
                    stats.match_ids.append(m["match_id"])
            elif t == "RESULT":
                if not m.get("accepted"):
                    stats.error(m.get("error") or "rejected")
                    continue
                seq, actor = int(m.get("seq", 0)), int(m.get("actor", -1))
                if actor >= 0 and seq > 0:
                    if seq <= last_seq:
                        continue                              # already covered by a snapshot: ignore
                    if seq != last_seq + 1 and not in_failover:
                        stats.order_violations += 1
                    if (last_t is not None and actor not in mine and not in_failover and measuring
                            and m.get("actor_type") == "agent"):
                        planned = delay * (2.0 if last_attack else 1.0)
                        stats.overhead_ms.append(max(0.0, (now - last_t - planned) * 1000.0))
                    last_seq, last_t, last_attack = seq, now, m.get("action_type") == ATTACK
                    in_failover = False
                    if measuring:
                        stats.actions += 1
                    if waiting_recovery and stats.kill_time is not None:
                        stats.recovery_s.append(now - stats.kill_time)
                        waiting_recovery = False
                rid = m.get("request_id") or ""
                if rid in pending:
                    sent = pending.pop(rid)
                    if sent >= measure_from and measuring:
                        stats.latencies_ms.append((now - sent) * 1000.0)
            elif t in ("STATE", "SNAPSHOT"):
                v = int(m.get("version", m.get("event_seq", 0)))
                if t == "STATE" and v < last_version:
                    stats.stale_states += 1
                    continue
                last_version = v
                if t == "SNAPSHOT":
                    last_seq = max(last_seq, v)                # authoritative after (re)joining
                    last_t = None
                    if waiting_recovery and stats.kill_time is not None:
                        stats.recovery_s.append(now - stats.kill_time)   # back in the match, on a live worker
                        waiting_recovery = False
                if m.get("game_over"):
                    stats.matches_completed += 1
                    return
                if m.get("legal_actions") and m.get("active_player") in (m.get("your_seats") or []):
                    a = rng.choice(m["legal_actions"])
                    rid = uuid.uuid4().hex[:12]
                    pending[rid] = time.perf_counter()
                    await ws.send(json.dumps({
                        "type": "ACTION", "match_id": m["match_id"], "turn_id": m["turn_id"],
                        "expected_state_revision": m["state_revision"], "player_id": m["active_player"],
                        "action_type": a["action_type"], "source": a["source"], "target": a["target"],
                        "request_id": rid}))
            elif t == "NOTICE" and m.get("code") == "failover":
                stats.failovers += 1
                in_failover = waiting_recovery = True
                pending.clear()
            elif t == "ERROR":
                stats.error(m.get("code") or "error")
                if m.get("code") in ("worker_lost", "no_workers"):
                    if waiting_recovery:
                        stats.lost_matches += 1
                    return


async def run_load(url: str, matches: int, duration: float, workload="stress", seed: int = 1,
                   kill_at: Optional[float] = None, kill=None, warmup: float = 3.0) -> RunStats:
    """Drive `matches` concurrent matches for warm-up + duration seconds. url may list several gateways
    separated by commas (slots are spread over them)."""
    wl = WORKLOADS[workload] if isinstance(workload, str) else workload
    stats = RunStats()
    t0 = time.perf_counter()
    measure_from, stop_at = t0 + warmup, t0 + warmup + duration
    urls = [u for u in str(url).split(",") if u]
    tasks = [asyncio.create_task(_slot(urls[i % len(urls)], i, stats, measure_from, stop_at, wl, seed))
             for i in range(matches)]
    stats.started = measure_from
    if kill_at is not None and kill is not None:
        await asyncio.sleep(warmup + kill_at)
        stats.kill_time = time.perf_counter()
        await asyncio.get_running_loop().run_in_executor(None, kill)
    await asyncio.gather(*tasks, return_exceptions=True)
    stats.duration = min(time.perf_counter(), stop_at) - measure_from
    return stats


def _proc_entry(url: str, matches: int, duration: float, workload: str, seed: int) -> dict:
    return asdict(asyncio.run(run_load(url, matches, duration, workload, seed)))


def run_parallel(urls: List[str], matches: int, duration: float, workload: str, procs: int,
                 seed: int = 1) -> RunStats:
    """The same load from several client processes (one Python process cannot drive thousands of actions/s)."""
    procs = max(1, min(procs, matches))
    shares = [matches // procs + (1 if i < matches % procs else 0) for i in range(procs)]
    total = RunStats()
    with ProcessPoolExecutor(procs) as ex:
        futs = []
        for i, n in enumerate(shares):
            mine = ",".join(urls[(i + k) % len(urls)] for k in range(len(urls)))
            futs.append(ex.submit(_proc_entry, mine, n, duration, workload, seed * 100 + i))
        for f in futs:
            total.merge(RunStats(**f.result()))
    return total


# ---------------------------------------------------------------------------- consistency audit

def audit_store(db: str, match_ids: List[str]) -> dict:
    """Replay every match the run touched; check hashes and that seq numbers have no gaps or doubles."""
    from .store import MatchStore, verify_match
    for attempt in range(10):
        try:                              # Windows: killed processes may hold the SQLite lock files briefly
            store = MatchStore(db)
            break
        except Exception:
            if attempt == 9:
                raise
            time.sleep(1.0)
    checked = reproduced = gaps = 0
    for mid in match_ids:
        if store.get_match(mid) is None:
            continue
        checked += 1
        seqs = [a["seq"] for a in store.actions(mid)]
        if seqs != list(range(1, len(seqs) + 1)):
            gaps += 1
        if verify_match(store, mid)["reproduced"]:
            reproduced += 1
    store.close()
    return {"matches_checked": checked, "reproduced": reproduced, "seq_gaps": gaps}


# ---------------------------------------------------------------------------- bench (local clusters)

def _cluster(workers: int, db: str, port: int, agent_delay: float, gateways: int):
    from .cluster import LocalCluster
    return LocalCluster(workers=workers, port=port, worker_port=port + 100, db=db, agent_delay=agent_delay,
                        capacity=1000, quiet=True, redis_port=port + 60, gateways=gateways).start()


def _worker_stats(c) -> List[dict]:
    import urllib.request
    out = []
    for i in range(c.n_workers):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{c.worker_port + i}/metrics", timeout=3) as r:
                out.append(json.load(r).get("persist_ms", {}))
        except Exception:
            pass
    return out


def bench(workload: str, workers_list: List[int], matches_list: List[int], duration: float, failover: bool,
          slo_ms: float, overhead_slo_ms: float, out_dir: Path, port: int = 10100, procs: int = 4) -> dict:
    wl = WORKLOADS[workload]
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for w in workers_list:
        for n in matches_list:
            tmp = tempfile.mkdtemp(prefix="hqbench-")
            db = str(Path(tmp) / "bench.db")
            print(f"[bench:{workload}] {w} worker(s) + {w} gateway(s), {n} concurrent matches, {duration:.0f}s ...",
                  flush=True)
            c = _cluster(w, db, port, wl["agent_delay"], gateways=w)
            try:
                st = run_parallel(c.ws_urls, n, duration, workload, procs)
                persist = _worker_stats(c)
            finally:
                c.stop()
            row = {"workers": w, "gateways": w, "matches": n, **st.summary(),
                   "units_per_commit": [p.get("units_per_commit", 0) for p in persist],
                   "audit": audit_store(db, st.match_ids)}
            results.append(row)
            print(f"        {row['throughput_aps']} actions/s, latency p95 {row['latency_ms']['p95']} ms, "
                  f"turn overhead p95 {row['turn_overhead_ms']['p95']} ms, audit {row['audit']}", flush=True)
            shutil.rmtree(tmp, ignore_errors=True)
            port += 200
    rec = None
    if failover:
        w = max(3, max(workers_list))
        n = 12 if workload == "capacity" else 16
        tmp = tempfile.mkdtemp(prefix="hqbench-")
        db = str(Path(tmp) / "bench.db")
        print(f"[bench:{workload}] failover: {w} workers, {n} matches, worker 1 hard-killed after 10 s ...", flush=True)
        c = _cluster(w, db, port, wl["agent_delay"], gateways=1)
        try:
            st = asyncio.run(run_load(c.ws_url, n, max(duration, 30.0), workload, kill_at=10.0,
                                      kill=lambda: c.kill("worker1")))
        finally:
            c.stop()
        rec = {"workers": w, "matches": n, **st.summary(), "audit": audit_store(db, st.match_ids)}
        print(f"        recovery {rec['recovery_s']}, lost {rec['lost_matches']}, audit {rec['audit']}", flush=True)
        shutil.rmtree(tmp, ignore_errors=True)
    report = {"workload": workload, "settings": wl, "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
              "duration_s": duration, "slo_ms": slo_ms, "overhead_slo_ms": overhead_slo_ms, "client_procs": procs,
              "runs": results, "failover": rec, "machine": _machine(),
              "capacity": _capacity(results, slo_ms, overhead_slo_ms if workload == "capacity" else None)}
    stamp = f"{workload}_{time.strftime('%Y%m%d-%H%M%S')}"
    (out_dir / f"{stamp}.json").write_text(json.dumps(report, indent=2))
    (out_dir / f"{stamp}.svg").write_text(_svg(results, workload))
    (out_dir / f"{stamp}.md").write_text(_markdown(report, f"{stamp}.svg"))
    print(f"[bench] report: {out_dir / (stamp + '.md')}")
    return report


def _machine() -> dict:
    import os
    import platform
    return {"cpus": os.cpu_count(), "python": platform.python_version(), "os": platform.platform()}


def _ok(r: dict, slo_ms: float, overhead_slo_ms: Optional[float], pace: float) -> bool:
    if r["latency_ms"]["n"] < 5 or r["latency_ms"]["p95"] > slo_ms or r["order_violations"] or r["audit"]["seq_gaps"]:
        return False
    if pace > 0 and r["throughput_aps"] / r["matches"] < 0.75 * pace:
        return False                      # the matches slowed down: the deployment is overloaded
    if sum(r["errors"].values()):
        return False
    return overhead_slo_ms is None or r["turn_overhead_ms"]["p95"] <= overhead_slo_ms


def _capacity(results: List[dict], slo_ms: float, overhead_slo_ms: Optional[float]) -> Dict[str, int]:
    cap: Dict[str, int] = {}
    pace = max((r["throughput_aps"] / r["matches"] for r in results), default=0.0)   # unloaded per-match pace
    for r in results:
        key = str(r["workers"])
        cap.setdefault(key, 0)
        if _ok(r, slo_ms, overhead_slo_ms, pace):
            cap[key] = max(cap[key], r["matches"])
    return cap


def _markdown(rep: dict, svg_name: str) -> str:
    wl, cap_rule = rep["settings"], f"p95 action latency <= {rep['slo_ms']:.0f} ms"
    if rep["workload"] == "capacity":
        cap_rule += f" and p95 computer-turn overhead <= {rep['overhead_slo_ms']:.0f} ms"
    cap_rule += ", every match keeping >= 75% of its unloaded pace"
    agents = ", ".join(s[6:] for s in wl["seats"] if s.startswith("agent:"))
    lines = [f"# Distributed server: {rep['workload']} workload ({rep['generated']})", "",
             f"N concurrent matches of {len(wl['seats'])} seats: one bot client plays the human seat through the "
             f"gateway, computer players ({agents}) run on the workers. {wl['rounds']} rounds, default rules, "
             f"computer think pause {wl['agent_delay']} s. Each deployment size k runs k game workers and k gateways "
             f"(separate processes), one matchmaker, the embedded Redis-compatible server and one shared SQLite file. "
             f"Load from {rep['client_procs']} client processes; {rep['duration_s']:.0f} s measured after a 3 s warm-up. "
             f"Machine: {rep['machine']['cpus']} logical CPUs, Python {rep['machine']['python']}.", "",
             "| Workers | Matches | Actions/s | Latency p50 ms | p95 ms | p99 ms | Turn overhead p95 ms | "
             "Writes per commit | Errors | Order violations | Replays reproduced |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rep["runs"]:
        a = r["audit"]
        upc = r.get("units_per_commit") or []
        lines.append(f"| {r['workers']} | {r['matches']} | {r['throughput_aps']} | {r['latency_ms']['p50']} | "
                     f"{r['latency_ms']['p95']} | {r['latency_ms']['p99']} | {r['turn_overhead_ms']['p95']} | "
                     f"{round(sum(upc) / len(upc), 2) if upc else '-'} | {sum(r['errors'].values())} | "
                     f"{r['order_violations']} | {a['reproduced']}/{a['matches_checked']} |")
    lines += ["", f"![throughput and latency]({svg_name})", "",
              f"**Concurrent match capacity** (largest N tested with {cap_rule}, no errors): " +
              ", ".join(f"{w} worker(s): {n or 'below the smallest N'}"
                        for w, n in sorted(rep["capacity"].items(), key=lambda x: int(x[0]))), ""]
    by_w: Dict[int, List[dict]] = {}
    for r in rep["runs"]:
        by_w.setdefault(r["workers"], []).append(r)
    if len(by_w) > 1:
        top = max(r["matches"] for r in rep["runs"])
        base = next((r for r in by_w[min(by_w)] if r["matches"] == top), None)
        if base and base["throughput_aps"] > 0:
            parts = []
            for w in sorted(by_w):
                rr = next((r for r in by_w[w] if r["matches"] == top), None)
                if rr:
                    parts.append(f"{w} worker(s) {rr['throughput_aps'] / base['throughput_aps']:.2f}x")
            lines += [f"**Throughput at {top} matches, relative to {min(by_w)} worker:** " + ", ".join(parts), ""]
    f = rep.get("failover")
    if f:
        lines += ["## Failure recovery", "",
                  f"{f['workers']} workers, {f['matches']} concurrent matches; worker 1 hard-killed (process kill, no "
                  f"clean shutdown) 10 s into the window.", "",
                  f"- matches that failed over: {f['failovers']}",
                  f"- recovery time (kill -> client back in its match on another worker): median "
                  f"{f['recovery_s']['p50']} s, max {f['recovery_s']['max']} s (n={f['recovery_s']['n']})",
                  f"- matches lost: {f['lost_matches']}",
                  f"- sequence-order violations seen by clients: {f['order_violations']}, stale states: {f['stale_states']}",
                  f"- stored matches replayed with every hash matching: {f['audit']['reproduced']}/"
                  f"{f['audit']['matches_checked']}; gaps in an action sequence: {f['audit']['seq_gaps']}", ""]
    return "\n".join(lines) + "\n"


def _svg(results: List[dict], workload: str) -> str:
    W, H, pad = 960, 380, 56
    xs = sorted({r["matches"] for r in results})
    ws = sorted({r["workers"] for r in results})
    colours = ["#1F6BFF", "#FF2E2E", "#16C24F", "#B03CFF", "#FFC400"]
    second = ((lambda r: r["turn_overhead_ms"]["p95"]), "Computer-turn overhead p95 (ms)") if workload == "capacity" \
        else ((lambda r: r["latency_ms"]["p95"]), "Action latency p95 (ms)")

    def panel(x0, key, title):
        vals = [key(r) for r in results] or [1.0]
        top = (max(vals) * 1.1) or 1.0
        pw, ph = W / 2 - pad * 1.5, H - pad * 2

        def px(i):
            return x0 + pad + (pw * i / max(1, len(xs) - 1))

        def py(v):
            return pad + ph - ph * v / top
        out = [f'<text x="{x0 + pad + pw / 2:.0f}" y="26" text-anchor="middle" font-size="15" font-weight="bold">{title}</text>',
               f'<line x1="{x0 + pad}" y1="{pad + ph}" x2="{x0 + pad + pw}" y2="{pad + ph}" stroke="#888"/>',
               f'<line x1="{x0 + pad}" y1="{pad}" x2="{x0 + pad}" y2="{pad + ph}" stroke="#888"/>',
               f'<text x="{x0 + pad - 6}" y="{pad + 4}" text-anchor="end" font-size="11">{top:.0f}</text>',
               f'<text x="{x0 + pad - 6}" y="{pad + ph}" text-anchor="end" font-size="11">0</text>',
               f'<text x="{x0 + pad + pw / 2:.0f}" y="{H - 12}" text-anchor="middle" font-size="12">concurrent matches</text>']
        for i, x in enumerate(xs):
            out.append(f'<text x="{px(i):.0f}" y="{pad + ph + 16}" text-anchor="middle" font-size="11">{x}</text>')
        for j, w in enumerate(ws):
            pts = [(px(xs.index(r["matches"])), py(key(r)))
                   for r in sorted(results, key=lambda r: r["matches"]) if r["workers"] == w]
            c = colours[j % len(colours)]
            out.append(f'<polyline fill="none" stroke="{c}" stroke-width="2.5" '
                       f'points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}"/>')
            out += [f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3.5" fill="{c}"/>' for a, b in pts]
            out.append(f'<text x="{x0 + pad + 10}" y="{pad + 16 + 16 * j}" font-size="12" fill="{c}">{w} worker(s)</text>')
        return out
    body = panel(0, lambda r: r["throughput_aps"], "Throughput (actions/s)") + panel(W / 2, second[0], second[1])
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif">'
            f'<rect width="100%" height="100%" fill="white"/>' + "".join(body) + "</svg>")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m hexquest.loadtest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="load an already running server or cluster")
    r.add_argument("--url", default="ws://127.0.0.1:8765/ws", help="one gateway, or several separated by commas")
    r.add_argument("--workload", choices=sorted(WORKLOADS), default="stress")
    r.add_argument("--matches", type=int, default=8)
    r.add_argument("--duration", type=float, default=20.0)
    r.add_argument("--kill-at", type=float, default=None, help="seconds into the window to run --kill-cmd")
    r.add_argument("--kill-cmd", default="", help='e.g. "docker kill hexquest-worker-1"')
    r.add_argument("--db", default="", help="audit the stored matches afterwards (SQLite path or postgresql:// URL)")
    r.add_argument("--json", default="")
    r.add_argument("--require-recovery", action="store_true", help="exit 1 if a match was lost or inconsistent")
    b = sub.add_parser("bench", help="start local clusters and compare worker counts")
    b.add_argument("--workload", choices=sorted(WORKLOADS), default="stress")
    b.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    b.add_argument("--matches", type=int, nargs="+", default=[8, 16, 32, 64])
    b.add_argument("--duration", type=float, default=20.0)
    b.add_argument("--failover", action="store_true")
    b.add_argument("--slo-ms", type=float, default=None,
                   help="p95 action-latency target (default 200 ms for stress, 500 ms for capacity)")
    b.add_argument("--overhead-slo-ms", type=float, default=1500.0)
    b.add_argument("--procs", type=int, default=4, help="client processes generating the load")
    b.add_argument("--out", default=str(REPORTS))
    args = ap.parse_args(argv)
    if args.cmd == "bench":
        slo = args.slo_ms if args.slo_ms is not None else (500.0 if args.workload == "capacity" else 200.0)
        bench(args.workload, args.workers, args.matches, args.duration, args.failover, slo,
              args.overhead_slo_ms, Path(args.out), procs=args.procs)
        return
    kill = (lambda: subprocess.run(args.kill_cmd, shell=True, check=False)) if args.kill_cmd else None
    st = asyncio.run(run_load(args.url, args.matches, args.duration, args.workload, kill_at=args.kill_at, kill=kill))
    out = st.summary()
    if args.db:
        out["audit"] = audit_store(args.db, st.match_ids)
    print(json.dumps(out, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=2))
    if args.require_recovery:
        bad = bool(out["lost_matches"] or out["order_violations"] or out["stale_states"])
        if "audit" in out:
            a = out["audit"]
            bad = bad or a["reproduced"] != a["matches_checked"] or bool(a["seq_gaps"])
        if args.kill_cmd and not out["failovers"]:
            bad = True
        raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
