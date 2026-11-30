"""
Operations helpers (README, "Operations: health, backups, recovery, updates").

    python -m hexquest.ops backup  [--db PATH] [--out DIR] [--keep 14]   online, consistent SQLite backup
    python -m hexquest.ops restore BACKUP [--db PATH] [--force]           put a backup back (server stopped!)
    python -m hexquest.ops check   [--db PATH]                            integrity check + replay every match
    python -m hexquest.ops smoke   [--url http://127.0.0.1:8765]          post-deploy smoke test (exit 1 = roll back)
"""
import argparse
import asyncio
import json
import shutil
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

from .store import is_postgres, DEFAULT_DB, MatchStore, verify_match


PG_HINT = ("{what} works on SQLite files. The database is PostgreSQL: use pg_dump / psql "
           "(e.g. docker compose exec postgres pg_dump -U hexquest hexquest > backup.sql), see the README section on operations.")


def backup(db: str, out_dir: str, keep: int) -> str:
    if is_postgres(db):
        raise SystemExit(PG_HINT.format(what="backup"))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dest = out / f"hexquest-{time.strftime('%Y%m%d-%H%M%S')}.db"
    MatchStore(db).backup(str(dest))
    olds = sorted(out.glob("hexquest-*.db"))
    for old in olds[:-keep] if keep > 0 else []:
        old.unlink()
    return str(dest)


def integrity(db: str) -> str:
    con = sqlite3.connect(db)
    try:
        return con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()


def restore(src: str, db: str, force: bool = False) -> None:
    if is_postgres(db):
        raise SystemExit(PG_HINT.format(what="restore"))
    if integrity(src) != "ok":
        raise SystemExit(f"{src} failed the integrity check; not restoring it")
    target = Path(db)
    if target.exists():
        if not force:
            raise SystemExit(f"{db} exists. Stop the server, then re-run with --force "
                             "(the current file is kept as .before-restore).")
        shutil.copyfile(target, str(target) + ".before-restore")
        for suffix in ("-wal", "-shm"):
            side = Path(str(target) + suffix)
            if side.exists():
                side.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, target)


def check(db: str) -> int:
    print(f"integrity: {'(PostgreSQL: checked by the server)' if is_postgres(db) else integrity(db)}")
    store = MatchStore(db)
    finished = store.list_matches(10**6, status="finished")
    bad = [m["id"] for m in finished if not verify_match(store, m["id"])["reproduced"]]
    running = store.list_matches(10**6, status="running")
    print(f"{len(finished) - len(bad)}/{len(finished)} finished matches replay exactly; "
          f"{len(running)} running (recoverable on JOIN)")
    for mid in bad:
        print(f"  NOT REPRODUCED: {mid}")
    return 1 if bad else 0


async def _smoke_ws(ws_url: str) -> str:
    import websockets
    async with websockets.connect(ws_url, open_timeout=10) as ws:
        await ws.send(json.dumps({"type": "START", "player_count": 2, "rounds": 2, "map_seed": 1,
                                  "agents": ["random"], "display_name": "smoke-test"}))
        deadline = time.time() + 20
        while time.time() < deadline:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
            if msg.get("type") == "STATE" and msg.get("legal_actions"):
                return msg["match_id"]
    raise RuntimeError("no playable STATE within 20 s")


def smoke(url: str) -> int:
    base = url.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/health", timeout=10) as r:
            health = json.loads(r.read())
        assert health.get("ok") is True, f"health not ok: {health}"
        print(f"health ok: rules {health.get('rules_version')}, db {health.get('db')}")
        ws_url = ("wss://" + base[8:] if base.startswith("https://") else "ws://" + base.split("://", 1)[-1]) + "/ws"
        mid = asyncio.run(_smoke_ws(ws_url))
        print(f"websocket ok: started match {mid} and received a playable STATE")
        with urllib.request.urlopen(base + "/matches?limit=5", timeout=10) as r:
            assert any(m["match_id"] == mid for m in json.loads(r.read())["matches"]), "match was not persisted"
        print("persistence ok: the smoke match is in the database")
        print("SMOKE TEST PASSED")
        return 0
    except Exception as e:
        print(f"SMOKE TEST FAILED: {e}  -> roll back (see the README section on operations)")
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="HexQuest operations")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--db", default=DEFAULT_DB)
    b.add_argument("--out", default=str(Path(DEFAULT_DB).parent / "backups"))
    b.add_argument("--keep", type=int, default=14)
    r = sub.add_parser("restore")
    r.add_argument("backup")
    r.add_argument("--db", default=DEFAULT_DB)
    r.add_argument("--force", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("--db", default=DEFAULT_DB)
    s = sub.add_parser("smoke")
    s.add_argument("--url", default="http://127.0.0.1:8765")
    a = ap.parse_args(argv)

    if a.cmd == "backup":
        print(f"backup written: {backup(a.db, a.out, a.keep)}")
        return 0
    if a.cmd == "restore":
        restore(a.backup, a.db, a.force)
        print(f"restored {a.backup} -> {a.db}")
        return 0
    if a.cmd == "check":
        return check(a.db)
    return smoke(a.url)


if __name__ == "__main__":
    sys.exit(main())
