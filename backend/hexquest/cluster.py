"""
Run the distributed HexQuest server (distributed-systems proposal, section 5).

    clients / AI bots --ws--> gateway --ws--> game worker 1..N --> PostgreSQL (or a shared SQLite file)
                                 |              |
                                 +--- Redis ----+--- matchmaker + supervisor

Roles (each is its own process / container):
    python -m hexquest.cluster gateway     [--port 8765]
    python -m hexquest.cluster worker      [--port 9101] [--id w1] [--capacity 50]
    python -m hexquest.cluster matchmaker
    python -m hexquest.cluster redis       [--port 6379]   embedded Redis-compatible server for local runs

Everything on this PC with one command (no Docker, no Redis install needed):
    python -m hexquest.cluster up --workers 3
Unity connects to the gateway exactly as to the single-process server: ws://127.0.0.1:8765/ws.

Settings (flags or environment):
    --redis / HEXQUEST_REDIS        redis://host:6379/0
    --db    / HEXQUEST_DB           postgresql://user:pw@host/db  or a SQLite file shared by local processes
    HEXQUEST_AGENT_DELAY            seconds an agent "thinks" before moving (1.2; 0 for load tests)
    HEXQUEST_WORKER_URL             how the gateway reaches this worker (default ws://<own address>:<port>/ws)
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_REDIS = os.environ.get("HEXQUEST_REDIS", "redis://127.0.0.1:6379/0")


def _db_default() -> str:
    from .store import DEFAULT_DB
    return DEFAULT_DB


def run_gateway(args) -> None:
    import uvicorn
    from .dist.coord import Coordinator
    from .dist.gateway import create_gateway_app
    app = create_gateway_app(Coordinator.from_url(args.redis), args.db, args.id or None)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", ws_max_size=16 * 1024 * 1024)


def run_worker(args) -> None:
    import uvicorn
    # Agents compute on a thread of this process: hand the interpreter lock back to the event loop more
    # often (default 5 ms) so players' actions are answered promptly while an agent is thinking.
    sys.setswitchinterval(float(os.environ.get("HEXQUEST_SWITCH_INTERVAL_MS", "1")) / 1000.0)
    from .dist.coord import Coordinator
    from .dist.worker import create_worker_app, default_url
    import socket
    worker_id = args.id or os.environ.get("HEXQUEST_WORKER_ID") or f"w-{socket.gethostname()}-{args.port}"
    url = os.environ.get("HEXQUEST_WORKER_URL") or default_url(args.port)
    delay = float(os.environ.get("HEXQUEST_AGENT_DELAY", "1.2") if args.agent_delay is None else args.agent_delay)
    app = create_worker_app(Coordinator.from_url(args.redis), worker_id, url, args.db, delay, args.capacity)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


def run_matchmaker(args) -> None:
    from .dist.coord import Coordinator
    from .dist.matchmaker import MatchmakerService
    from .server.app import json_line_logging
    json_line_logging()

    async def main():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass                                   # Windows: Ctrl+C raises KeyboardInterrupt instead
        await MatchmakerService(Coordinator.from_url(args.redis), args.id or "").run(stop)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


def run_redis(args) -> None:
    from fakeredis import TcpFakeServer
    server = TcpFakeServer((args.host, args.port), server_type="redis")
    print(f"embedded Redis-compatible server on {args.host}:{args.port} (for local runs; use real Redis in production)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------------------- local cluster

def _wait_http(url: str, timeout: float = 30.0, want_ok: bool = False) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                body = json.load(r)
                if not want_ok or body.get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _port_open(host: str, port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


class LocalCluster:
    """Starts the roles as child processes on this machine (used by `up` and by the benchmark)."""

    def __init__(self, workers: int = 3, port: int = 8765, worker_port: int = 9101, redis: str = "",
                 db: str = "", agent_delay: float = 1.2, capacity: int = 50, quiet: bool = False,
                 redis_port: int = 6390, gateways: int = 1):
        self.n_workers = workers
        self.n_gateways = max(1, gateways)
        self.port = port
        self.worker_port = worker_port
        self.redis = redis
        self.redis_port = redis_port
        self.db = db or _db_default()
        self.agent_delay = agent_delay
        self.capacity = capacity
        self.quiet = quiet
        self.procs = {}
        self.env = {**os.environ, "PYTHONUNBUFFERED": "1", "HEXQUEST_WORKER_HOST": os.environ.get("HEXQUEST_WORKER_HOST", "127.0.0.1")}

    def _spawn(self, name: str, *argv) -> subprocess.Popen:
        out = subprocess.DEVNULL if self.quiet else None
        if getattr(sys, "frozen", False):        # the bundled hexquest-server.exe runs every role itself
            cmd, cwd = [sys.executable, "cluster", *argv], None
        else:
            cmd, cwd = [sys.executable, "-m", "hexquest.cluster", *argv], str(Path(__file__).resolve().parents[1])
        p = subprocess.Popen(cmd, env=self.env, cwd=cwd, stdout=out, stderr=out)
        self.procs[name] = p
        return p

    def start(self) -> "LocalCluster":
        if not self.redis:
            self.redis = f"redis://127.0.0.1:{self.redis_port}/0"
            if not _port_open("127.0.0.1", self.redis_port):
                self._spawn("redis", "redis", "--port", str(self.redis_port))
                deadline = time.time() + 15
                while not _port_open("127.0.0.1", self.redis_port) and time.time() < deadline:
                    time.sleep(0.1)
        common = ["--redis", self.redis, "--db", self.db]
        for i in range(self.n_workers):
            self.start_worker(i)
        self._spawn("matchmaker", "matchmaker", *common)
        for g in range(self.n_gateways):
            self._spawn("gateway" if g == 0 else f"gateway{g + 1}", "gateway", "--port", str(self.port + g), *common)
        for g in range(self.n_gateways):
            if not _wait_http(f"http://127.0.0.1:{self.port + g}/health", 60, want_ok=True):
                self.stop()
                raise RuntimeError("the cluster did not become healthy (see the output above)")
        self.wait_workers(self.n_workers)
        return self

    def start_worker(self, i: int) -> subprocess.Popen:
        port = self.worker_port + i
        return self._spawn(f"worker{i + 1}", "worker", "--port", str(port), "--id", f"w{i + 1}",
                           "--capacity", str(self.capacity), "--agent-delay", str(self.agent_delay),
                           "--redis", self.redis, "--db", self.db)

    def wait_workers(self, n: int, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2) as r:
                    if json.load(r).get("workers", 0) >= n:
                        return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def kill(self, name: str) -> None:
        """Hard-kill one role (no clean shutdown, like a crashed machine)."""
        p = self.procs.get(name)
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(10)

    def stop(self) -> None:
        for name in (sorted(n for n in self.procs if n.startswith("gateway")) + ["matchmaker"] +
                     sorted(n for n in self.procs if n.startswith("worker")) + ["redis"]):
            p = self.procs.get(name)
            if p is None or p.poll() is not None:
                continue
            p.terminate()
        for p in self.procs.values():
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    @property
    def ws_urls(self) -> list:
        return [f"ws://127.0.0.1:{self.port + g}/ws" for g in range(self.n_gateways)]


def run_up(args) -> None:
    cluster = LocalCluster(args.workers, args.port, args.worker_port, args.redis_url or "", args.db,
                           float(os.environ.get("HEXQUEST_AGENT_DELAY", "1.2")), args.capacity,
                           gateways=args.gateways)
    try:
        cluster.start()
    except RuntimeError as e:
        print(e)
        sys.exit(1)
    print(f"\nHexQuest cluster is up: {args.workers} game worker(s), matchmaker, {args.gateways} gateway(s).")
    print(f"  Unity / clients:  {', '.join(cluster.ws_urls)}")
    print(f"  cluster view:     http://127.0.0.1:{args.port}/cluster")
    print(f"  metrics:          http://127.0.0.1:{args.port}/metrics")
    print(f"  coordination:     {cluster.redis}")
    print("Press Ctrl+C to stop everything.\n", flush=True)
    try:
        while True:
            time.sleep(1.0)
            for name, p in list(cluster.procs.items()):
                if p.poll() is not None and name.startswith("worker") and args.restart:
                    print(f"{name} exited ({p.returncode}) - restarting it", flush=True)
                    cluster.start_worker(int(name[6:]) - 1)
    except KeyboardInterrupt:
        pass
    finally:
        cluster.stop()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m hexquest.cluster", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="role", required=True)

    def common(p, port):
        p.add_argument("--host", default="0.0.0.0")
        p.add_argument("--port", type=int, default=port)
        p.add_argument("--redis", default=DEFAULT_REDIS)
        p.add_argument("--db", default=None)
        p.add_argument("--id", default="")

    common(sub.add_parser("gateway", help="connection layer (clients connect here)"), 8765)
    w = sub.add_parser("worker", help="game worker (runs matches)")
    common(w, 9101)
    w.add_argument("--capacity", type=int, default=int(os.environ.get("HEXQUEST_WORKER_CAPACITY", "50")))
    w.add_argument("--agent-delay", type=float, default=None)
    common(sub.add_parser("matchmaker", help="matchmaking + failure supervisor"), 0)
    r = sub.add_parser("redis", help="embedded Redis-compatible server for local runs")
    r.add_argument("--host", default="127.0.0.1")
    r.add_argument("--port", type=int, default=6379)
    u = sub.add_parser("up", help="start a whole cluster on this machine")
    u.add_argument("--workers", type=int, default=3)
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--worker-port", type=int, default=9101)
    u.add_argument("--gateways", type=int, default=1, help="gateways on --port, --port+1, ...")
    u.add_argument("--redis-url", default="", help="use this Redis instead of the embedded one")
    u.add_argument("--db", default="", help="database shared by all workers (default: the local SQLite file)")
    u.add_argument("--capacity", type=int, default=50)
    u.add_argument("--restart", action="store_true", help="restart crashed workers automatically")
    args = ap.parse_args(argv)
    {"gateway": run_gateway, "worker": run_worker, "matchmaker": run_matchmaker, "redis": run_redis,
     "up": run_up}[args.role](args)


if __name__ == "__main__":
    main()
