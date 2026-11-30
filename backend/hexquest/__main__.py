"""
One entry point for every server program, used by `python -m hexquest ...` and by the bundled
hexquest-server.exe that ships with the standalone game (see tools/build_app.py).

    hexquest-server                          the single-process game server on 127.0.0.1:8765
    hexquest-server serve [--host H] [--port P] [--db PATH] [--agent-delay S] [--parent-pid PID]
    hexquest-server cluster up --workers 3   the distributed server (gateway, matchmaker, workers)
    hexquest-server cluster gateway|worker|matchmaker|redis ...
    hexquest-server replay ... | ops ... | loadtest ...

--parent-pid: the game passes its own process id; the server exits by itself when the game is gone, so a
crashed game never leaves a server running in the background.
"""
import argparse
import multiprocessing
import os
import sys
import threading
import time


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        SYNCHRONIZE, WAIT_TIMEOUT = 0x00100000, 0x102
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _watch_parent(pid: int) -> None:
    def run():
        while _pid_alive(pid):
            time.sleep(1.0)
        os._exit(0)
    threading.Thread(target=run, name="parent-watch", daemon=True).start()


def serve(argv) -> None:
    ap = argparse.ArgumentParser(prog="hexquest-server serve")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db", default="", help="match database (default: HEXQUEST_DB, else the project's backend/data, else <game folder>/data)")
    ap.add_argument("--agent-delay", type=float, default=None)
    ap.add_argument("--parent-pid", type=int, default=0)
    args = ap.parse_args(argv)
    if args.db:
        os.environ["HEXQUEST_DB"] = args.db
    if args.parent_pid:
        _watch_parent(args.parent_pid)
    import uvicorn
    from .server.app import create_app
    from .store import DEFAULT_DB
    delay = float(os.environ.get("HEXQUEST_AGENT_DELAY", "1.2")) if args.agent_delay is None else args.agent_delay
    app = create_app(delay, os.environ.get("HEXQUEST_DB") or DEFAULT_DB)
    print(f"HexQuest server on ws://{args.host}:{args.port}/ws", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


def main(argv=None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and not argv[0].startswith("-") else "serve"
    if cmd == "serve":
        serve(argv)
    elif cmd == "cluster":
        from .cluster import main as run
        run(argv)
    elif cmd == "replay":
        from .replay import main as run
        run(argv)
    elif cmd == "ops":
        from .ops import main as run
        raise SystemExit(run(argv))
    elif cmd == "loadtest":
        from .loadtest import main as run
        run(argv)
    elif cmd in ("help", "--help"):
        print(__doc__)
    else:
        print(f"unknown command '{cmd}'\n{__doc__}")
        raise SystemExit(2)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
