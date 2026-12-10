"""
Durable match records (proposal section 13) in SQLite or PostgreSQL.

Every match keeps enough to be reproduced and audited:
    matches         id, rules (version + full config), seed, player count, status, result
    match_players   per seat: controller type, identity, agent and model version, assistance
    actions         every applied action in order, with actor type, dice, state revision and hash
    rejections      refused requests (stale, illegal, out of turn) - kept apart so replay ignores them
    events          board events (resource shift, blocked cells, dropout) as they took effect
    seat_changes    takeover / handback / disconnect autopilot, accepted or refused
    agent_decisions agent traces (values, candidates, rollouts) for the inspector and audits
    snapshots       canonical state every round, used for restart recovery and integrity checks
    applied_requests  client request id -> the seq it produced (exactly-once moves, see below)
    players         pseudonymous identities (client id + display name, nothing personal)

The engine is deterministic, so seed + rules + action list reproduce a match exactly;
replay_frames() re-runs it and checks every logged state hash on the way.

Backends (chosen by the location string, see MatchStore):
    a file path / ":memory:"     SQLite in WAL mode (development, tests, single host; several local
                                 processes may share one file)
    postgresql://user:pw@host/db PostgreSQL (the distributed deployment: every game worker, the gateway and
                                 the matchmaker share one database, so any worker can recover any match)
The SQL below is written once in the dialect both accept (upserts use ON CONFLICT); only the column types
and the placeholder style are translated for PostgreSQL.

The primary key (match_id, seq) of `actions` is also the last line of defence against two workers running
the same match after a network partition: only one of them can commit a given seq, the other one gets an
integrity error, fails closed and pauses its copy.

RPC semantics for player moves: a client may resend an ACTION when it does not see the answer (lost reply,
gateway failover, reconnect). Each ACTION carries a request id; the id is stored in applied_requests in the
SAME transaction as the action itself, and its primary key (match_id, request_id) rejects a second copy. A
worker that takes over a match after a crash reloads these ids, so duplicate suppression survives failover:
at-most-once execution, and with the client retrying until it sees a reply (or the next STATE), every move
takes effect exactly once.
"""
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from .engine import (GameState, apply_action, drop_player, new_game, state_from_dict, state_hash,
                     state_to_dict)
from .rules import DROP, RulesConfig

PROJECT_DB = Path(__file__).resolve().parents[1] / "data" / "hexquest.db"     # backend/data/hexquest.db


def _default_db() -> str:
    """Where matches are saved unless HEXQUEST_DB says otherwise. Always inside the project or the game's
    own folder (never the user profile):
        running from the source tree        backend/data/hexquest.db
        bundled server (standalone game)    the project's backend/data/hexquest.db when the game folder is
                                            inside the project (e.g. HEXQUEST/Build/HexQuest), so the game
                                            and the development server share one match history; otherwise
                                            <game folder>/data/hexquest.db"""
    if os.environ.get("HEXQUEST_DB"):
        return os.environ["HEXQUEST_DB"]
    import sys
    if not getattr(sys, "frozen", False):
        return str(PROJECT_DB)
    server_dir = Path(sys.executable).resolve().parent              # <game folder>/Server
    for folder in server_dir.parents:
        if (folder / "backend" / "hexquest").is_dir():               # the HEXQUEST project
            return str(folder / "backend" / "data" / "hexquest.db")
    return str(server_dir.parent / "data" / "hexquest.db")


DEFAULT_DB = _default_db()
SCHEMA_VERSION = 1


def is_postgres(location: str) -> bool:
    return str(location).startswith(("postgres://", "postgresql://"))


def redact(location: str) -> str:
    """Location without the password, for logs and /health."""
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", str(location))


def _pg_sql(sql: str) -> str:
    return sql.replace("?", "%s")


def _pg_schema(schema: str) -> List[str]:
    ddl = (schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
                 .replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION"))
    return [stmt.strip() for stmt in ddl.split(";") if stmt.strip()]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS players (
    client_id TEXT PRIMARY KEY, display_name TEXT, created_at REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY, source TEXT, rules_version TEXT, rules_json TEXT,
    map_seed INTEGER, event_seed INTEGER, player_count INTEGER, rounds_planned INTEGER,
    settings_json TEXT, status TEXT, termination TEXT,
    started_at REAL, ended_at REAL, final_scores TEXT, winners TEXT, final_hash TEXT);
CREATE TABLE IF NOT EXISTS match_players (
    match_id TEXT, seat INTEGER, controller_type TEXT, controller_id TEXT,
    agent_name TEXT, agent_version TEXT, model_version TEXT, assistance_enabled INTEGER,
    PRIMARY KEY (match_id, seat));
CREATE TABLE IF NOT EXISTS actions (
    match_id TEXT, seq INTEGER, turn_id INTEGER, round INTEGER, seat INTEGER,
    actor_type TEXT, controller_id TEXT, model_version TEXT,
    action_type INTEGER, src INTEGER, dst INTEGER, failure TEXT,
    roll_a INTEGER, roll_b INTEGER, won INTEGER,
    state_revision INTEGER, state_hash TEXT, latency_ms REAL, created_at REAL,
    PRIMARY KEY (match_id, seq));
CREATE TABLE IF NOT EXISTS rejections (
    id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, turn_id INTEGER, seat INTEGER,
    request_id TEXT, reason TEXT, payload TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, seq INTEGER, round INTEGER,
    kind TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS seat_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, seat INTEGER, previous TEXT, new TEXT,
    controller_id TEXT, effective_turn INTEGER, reason TEXT, accepted INTEGER, created_at REAL);
CREATE TABLE IF NOT EXISTS agent_decisions (
    match_id TEXT, seq INTEGER, seat INTEGER, agent TEXT, trace TEXT,
    PRIMARY KEY (match_id, seq));
CREATE TABLE IF NOT EXISTS snapshots (
    match_id TEXT, seq INTEGER, round INTEGER, state_hash TEXT, state TEXT,
    PRIMARY KEY (match_id, seq));
CREATE TABLE IF NOT EXISTS applied_requests (
    match_id TEXT, request_id TEXT, seq INTEGER, created_at REAL,
    PRIMARY KEY (match_id, request_id));
CREATE TABLE IF NOT EXISTS crdt_state (
    name TEXT, replica TEXT, state TEXT, updated_at REAL,
    PRIMARY KEY (name, replica));
CREATE INDEX IF NOT EXISTS idx_matches_started ON matches (started_at);
"""


class MatchStore:
    """Thin, thread-safe wrapper around one database connection. Every write commits before returning,
    so callers can acknowledge an action only after it is durable."""

    def __init__(self, path: str = DEFAULT_DB, read_only: bool = False):
        self.path = str(path)
        self.read_only = read_only            # a hot-standby replica: never create the schema or write
        self.kind = "postgres" if is_postgres(self.path) else "sqlite"
        self._lock = threading.RLock()
        self._depth = 0                       # nested units of work commit once, at the outermost level
        self._connect()

    def _connect(self) -> None:
        if self.kind == "postgres":
            import psycopg                          # only needed for the distributed deployment
            from psycopg.rows import dict_row
            self.db = psycopg.connect(self.path, autocommit=True, row_factory=dict_row, connect_timeout=10)
            if self.read_only:
                return
            for attempt in range(5):
                try:                                # several services may create the schema at the same moment
                    with self.db.transaction():
                        for stmt in _pg_schema(SCHEMA):
                            self.db.execute(stmt)
                        self.db.execute("INSERT INTO meta VALUES ('schema_version', %s) ON CONFLICT DO NOTHING",
                                        (str(SCHEMA_VERSION),))
                    break
                except psycopg.errors.UniqueViolation:
                    time.sleep(0.2 * (attempt + 1))
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        if self.read_only:
            return
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT INTO meta VALUES ('schema_version', ?) ON CONFLICT DO NOTHING", (str(SCHEMA_VERSION),))
        self.db.commit()

    # ------------------------------------------------------------------ low level

    def _sql(self, sql: str) -> str:
        return _pg_sql(sql) if self.kind == "postgres" else sql

    @contextmanager
    def _tx(self):
        """One atomic unit of work; committed (durable) when the outermost block ends. Nesting is what
        group commit uses: several matches' writes inside one transaction()."""
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            self._depth = 1
            try:
                if self.kind == "postgres":
                    if self.db.closed:
                        self._connect()             # the database restarted: reconnect once
                    with self.db.transaction():
                        yield self
                else:
                    try:
                        yield self
                        self.db.commit()
                    except Exception:
                        self.db.rollback()
                        raise
            finally:
                self._depth = 0

    def transaction(self):
        """Public form of _tx() for callers that batch several writes (see GroupCommitWriter)."""
        return self._tx()

    def _exec(self, sql: str, args: Iterable = ()) -> None:
        self.db.execute(self._sql(sql), tuple(args))

    def _write(self, sql: str, args: Iterable = ()) -> None:
        with self._tx():
            self._exec(sql, args)

    def _write_many(self, statements: Sequence[Tuple[str, Iterable]]) -> None:
        with self._tx():
            for sql, args in statements:
                self._exec(sql, args)

    def _rows(self, sql: str, args: Iterable = ()) -> List[dict]:
        with self._lock:
            if self.kind == "postgres" and self.db.closed:
                self._connect()
            return [dict(r) for r in self.db.execute(self._sql(sql), tuple(args)).fetchall()]

    def ping(self) -> bool:
        try:
            self._rows("SELECT 1 AS one")
            return True
        except Exception:
            return False

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def backup(self, dest: str) -> str:
        """Consistent online copy of a SQLite store (safe while the server is writing).
        PostgreSQL is backed up with its own tools (pg_dump), see the README section on operations."""
        if self.kind == "postgres":
            raise NotImplementedError("PostgreSQL stores are backed up with pg_dump (see the README section on operations)")
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            target = sqlite3.connect(dest)
            with target:
                self.db.backup(target)
            target.close()
        return dest

    # ------------------------------------------------------------------ identities

    def touch_player(self, client_id: str, display_name: str) -> None:
        now = time.time()
        self._write("INSERT INTO players VALUES (?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET "
                    "display_name=excluded.display_name, last_seen=excluded.last_seen",
                    (client_id, display_name, now, now))

    # ------------------------------------------------------------------ match lifecycle

    def create_match(self, match_id: str, state: GameState, seed: int, seats: List[dict],
                     source: str = "server", settings: Optional[dict] = None) -> None:
        """seats: [{controller_type, controller_id, agent_name, agent_version, model_version, assistance}]"""
        cfg = state.cfg
        with self._tx():
            self._exec(
                "INSERT INTO matches (id, source, rules_version, rules_json, map_seed, event_seed, player_count,"
                " rounds_planned, settings_json, status, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (match_id, source, cfg.version, json.dumps(cfg.to_dict()), seed, seed, state.n, cfg.rounds,
                 json.dumps(settings or {}), "running", time.time()))
            for seat, info in enumerate(seats):
                self._exec(
                    "INSERT INTO match_players VALUES (?,?,?,?,?,?,?,?)",
                    (match_id, seat, info.get("controller_type", "agent"), info.get("controller_id", ""),
                     info.get("agent_name", ""), info.get("agent_version", ""), info.get("model_version", ""),
                     1 if info.get("assistance") else 0))
        self.snapshot(match_id, 0, state)

    def update_seat(self, match_id: str, seat: int, info: dict) -> None:
        self._write(
            "UPDATE match_players SET controller_type=?, controller_id=?, agent_name=?, agent_version=?,"
            " model_version=? WHERE match_id=? AND seat=?",
            (info.get("controller_type", ""), info.get("controller_id", ""), info.get("agent_name", ""),
             info.get("agent_version", ""), info.get("model_version", ""), match_id, seat))

    def update_settings(self, match_id: str, settings: dict) -> None:
        self._write("UPDATE matches SET settings_json=? WHERE id=?", (json.dumps(settings), match_id))

    def log_action(self, match_id: str, seq: int, s_after: GameState, turn: int, round_: int, seat: int,
                   action: tuple, actor_type: str, controller_id: str = "", model_version: str = "",
                   failure: Optional[str] = None, info=None, latency: float = 0.0,
                   trace: Optional[dict] = None, request_id: str = "") -> None:
        atype, src, dst = action
        roll_a, roll_b, won = info if info else (0, 0, False)
        with self._tx():
            self._exec(
                "INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (match_id, seq, turn, round_, seat, actor_type, controller_id, model_version, atype, src, dst,
                 failure, roll_a, roll_b, 1 if won else 0, s_after.steps, state_hash(s_after),
                 round(latency * 1000.0, 3), time.time()))
            if request_id:                  # same transaction: the move and its request id commit together
                self._exec("INSERT INTO applied_requests VALUES (?,?,?,?)", (match_id, request_id, seq, time.time()))
            if trace:
                self._exec("INSERT INTO agent_decisions VALUES (?,?,?,?,?) ON CONFLICT(match_id, seq) DO UPDATE SET"
                           " seat=excluded.seat, agent=excluded.agent, trace=excluded.trace",
                           (match_id, seq, seat, controller_id, json.dumps(trace, default=str)))

    def log_rejection(self, match_id: str, turn: int, seat: int, request_id: str, reason: str, payload: dict) -> None:
        self._write("INSERT INTO rejections (match_id, turn_id, seat, request_id, reason, payload, created_at)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (match_id, turn, seat, request_id or "", reason, json.dumps(payload, default=str), time.time()))

    def log_event(self, match_id: str, seq: int, round_: int, kind: str, payload: dict) -> None:
        self._write("INSERT INTO events (match_id, seq, round, kind, payload) VALUES (?,?,?,?,?)",
                    (match_id, seq, round_, kind, json.dumps(payload)))

    def log_seat_change(self, match_id: str, seat: int, previous: str, new: str, controller_id: str,
                        effective_turn: int, reason: str, accepted: bool) -> None:
        self._write("INSERT INTO seat_changes (match_id, seat, previous, new, controller_id, effective_turn,"
                    " reason, accepted, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (match_id, seat, previous, new, controller_id, effective_turn, reason, 1 if accepted else 0,
                     time.time()))

    def snapshot(self, match_id: str, seq: int, state: GameState) -> None:
        self._write("INSERT INTO snapshots VALUES (?,?,?,?,?) ON CONFLICT(match_id, seq) DO UPDATE SET"
                    " round=excluded.round, state_hash=excluded.state_hash, state=excluded.state",
                    (match_id, seq, state.round, state_hash(state), json.dumps(state_to_dict(state))))

    def finish_match(self, match_id: str, state: Optional[GameState], termination: str,
                     scores_: Optional[List[int]] = None, winners_: Optional[List[int]] = None) -> None:
        self._write("UPDATE matches SET status=?, termination=?, ended_at=?, final_scores=?, winners=?, final_hash=?"
                    " WHERE id=?",
                    ("finished" if termination == "completed" else termination, termination, time.time(),
                     json.dumps(scores_ or []), json.dumps(winners_ or []),
                     state_hash(state) if state is not None else "", match_id))

    # ------------------------------------------------------------------ reading

    def list_matches(self, limit: int = 50, status: Optional[str] = None) -> List[dict]:
        sql = ("SELECT m.*, (SELECT COUNT(*) FROM actions a WHERE a.match_id=m.id) AS n_actions FROM matches m")
        args: list = []
        if status:
            sql += " WHERE m.status=?"
            args.append(status)
        sql += " ORDER BY m.started_at DESC LIMIT ?"
        args.append(limit)
        out = []
        for r in self._rows(sql, args):
            r["final_scores"] = json.loads(r["final_scores"] or "[]")
            r["winners"] = json.loads(r["winners"] or "[]")
            r["seats"] = self.seats(r["id"])
            r.pop("rules_json", None)
            out.append(r)
        return out

    def get_match(self, match_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM matches WHERE id=?", (match_id,))
        if not rows:
            return None
        m = rows[0]
        m["rules"] = json.loads(m.pop("rules_json"))
        m["settings"] = json.loads(m.pop("settings_json") or "{}")
        m["final_scores"] = json.loads(m["final_scores"] or "[]")
        m["winners"] = json.loads(m["winners"] or "[]")
        m["seats"] = self.seats(match_id)
        return m

    def seats(self, match_id: str) -> List[dict]:
        return self._rows("SELECT * FROM match_players WHERE match_id=? ORDER BY seat", (match_id,))

    def actions(self, match_id: str) -> List[dict]:
        return self._rows("SELECT * FROM actions WHERE match_id=? ORDER BY seq", (match_id,))

    def events(self, match_id: str) -> List[dict]:
        rows = self._rows("SELECT * FROM events WHERE match_id=? ORDER BY id", (match_id,))
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows

    def seat_changes(self, match_id: str) -> List[dict]:
        return self._rows("SELECT * FROM seat_changes WHERE match_id=? ORDER BY id", (match_id,))

    def rejections(self, match_id: str) -> List[dict]:
        return self._rows("SELECT * FROM rejections WHERE match_id=? ORDER BY id", (match_id,))

    def decisions(self, match_id: str) -> List[dict]:
        rows = self._rows("SELECT * FROM agent_decisions WHERE match_id=? ORDER BY seq", (match_id,))
        for r in rows:
            r["trace"] = json.loads(r["trace"])
        return rows

    def applied_requests(self, match_id: str) -> dict:
        """request id -> seq of every client request that changed this match (exactly-once moves)."""
        return {r["request_id"]: r["seq"] for r in
                self._rows("SELECT request_id, seq FROM applied_requests WHERE match_id=?", (match_id,))}

    # ------------------------------------------------------------------ replicated data types

    def save_crdt(self, name: str, replica: str, state: dict) -> None:
        self._write("INSERT INTO crdt_state VALUES (?,?,?,?) ON CONFLICT(name, replica) DO UPDATE SET"
                    " state=excluded.state, updated_at=excluded.updated_at",
                    (name, replica, json.dumps(state), time.time()))

    def load_crdt(self, name: str) -> List[dict]:
        """Every replica's last saved state of one CRDT (the caller merges them)."""
        return [json.loads(r["state"]) for r in
                self._rows("SELECT state FROM crdt_state WHERE name=?", (name,))]

    def last_snapshot(self, match_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM snapshots WHERE match_id=? ORDER BY seq DESC LIMIT 1", (match_id,))
        return rows[0] if rows else None


# ---------------------------------------------------------------------------- read replica

LIST_METHODS = ("list_matches", "load_crdt")
MATCH_METHODS = ("get_match", "seats", "actions", "events", "seat_changes", "rejections", "decisions",
                 "last_snapshot", "applied_requests")


class ReplicaReads:
    """Read-only views (Chronicles, replays, match details, Hall of Fame) served from a HOT STANDBY.

    PostgreSQL streams the primary's write-ahead log to the standby (asynchronous replication, see
    docker-compose.yml), so the standby is a few milliseconds behind. That is fine for the history pages,
    and it moves read load off the primary that every game worker writes to. Consistency rules:

        * every write still goes to the primary (this object exposes no write methods)
        * lists (Chronicles, Hall of Fame) come from the replica: they may miss the last few milliseconds
          of results (eventual consistency)
        * one match is read from the replica only when the replica already shows it FINISHED. The WAL is
          replayed in commit order, so a replica that has the "finished" row also has every action logged
          before it: the replay is complete and cannot change any more. A running match, or one the
          replica has not seen yet (a player opening the replay of the match they just finished), is read
          from the primary, so players always read their own writes.
        * if the replica is down or errors, reads fall back to the primary (availability over freshness)

    Game workers, recovery and the matchmaker never use this: they need the latest state."""

    def __init__(self, primary: "MatchStore", replica_location: str):
        self.primary = primary
        self.location = replica_location
        self.counters = {"replica_reads": 0, "primary_reads": 0, "replica_errors": 0}
        self._final: set = set()                      # matches the replica holds completely
        self.replica: Optional[MatchStore] = None
        self._next_try = 0.0
        self._connect_replica()

    def _connect_replica(self) -> None:
        """(Re)connect to the standby; while it is unreachable, retry at most every 10 s (the gateway may
        start before the standby has finished cloning the primary)."""
        if self.replica is not None or time.monotonic() < self._next_try:
            return
        try:
            self.replica = MatchStore(self.location, read_only=True)
        except Exception:
            self.replica = None
            self._next_try = time.monotonic() + 10.0

    @property
    def kind(self) -> str:
        return self.primary.kind

    @property
    def path(self) -> str:
        return self.primary.path

    def _source(self, match_id: Optional[str] = None) -> "MatchStore":
        self._connect_replica()
        if self.replica is None:
            return self.primary
        if match_id is None or match_id in self._final:
            return self.replica
        try:
            rows = self.replica._rows("SELECT status FROM matches WHERE id=?", (match_id,))
        except Exception:
            self.counters["replica_errors"] += 1
            return self.primary
        if rows and rows[0]["status"] not in ("running", None):
            self._final.add(match_id)
            return self.replica
        return self.primary

    def _read(self, name: str, *args, **kw):
        src = self._source(args[0] if name in MATCH_METHODS and args else None)
        try:
            out = getattr(src, name)(*args, **kw)
            self.counters["replica_reads" if src is self.replica else "primary_reads"] += 1
            return out
        except Exception:
            if src is self.primary:
                raise
            self.counters["replica_errors"] += 1
            self.counters["primary_reads"] += 1
            return getattr(self.primary, name)(*args, **kw)

    def __getattr__(self, name):
        if name in LIST_METHODS or name in MATCH_METHODS:
            return lambda *a, **kw: self._read(name, *a, **kw)
        if name in ("ping", "close", "kind", "path"):
            return getattr(self.primary, name)
        raise AttributeError(f"{name} is not available on the read path")

    def lag_seconds(self) -> Optional[float]:
        """How far the standby is behind (PostgreSQL only); None when unknown.

        0 when the standby has replayed everything it received. Otherwise the age of the last replayed
        commit: "now - last replay time" alone keeps growing while the database is idle, which would report
        a caught-up standby as lagging."""
        if self.replica is None or self.replica.kind != "postgres":
            return None
        try:
            rows = self.replica._rows(
                "SELECT CASE WHEN pg_last_wal_receive_lsn() = pg_last_wal_replay_lsn() THEN 0 "
                "ELSE EXTRACT(EPOCH FROM (now() - pg_last_xact_replay_timestamp())) END AS lag")
            return round(float(rows[0]["lag"]), 3) if rows and rows[0]["lag"] is not None else 0.0
        except Exception:
            return None

    def status(self) -> dict:
        return {"replica": redact(self.location), "replica_up": self.replica is not None and self.replica.ping(),
                "lag_s": self.lag_seconds(), **self.counters}


def read_store(primary: "MatchStore"):
    """The store the read-only HTTP routes use: the hot standby named by HEXQUEST_READ_DB, else the primary."""
    loc = os.environ.get("HEXQUEST_READ_DB", "").strip()
    return ReplicaReads(primary, loc) if loc else primary


# ---------------------------------------------------------------------------- rebuilding matches

def rules_of(match: dict) -> RulesConfig:
    return RulesConfig(**match["rules"])


def _apply_logged(s: GameState, row: dict):
    if row["action_type"] == DROP:
        drop_player(s, row["seat"])
        return None
    if row["seat"] != s.current:
        raise ValueError(f"action log out of order at seq {row['seq']}")
    return apply_action(s, (row["action_type"], row["src"], row["dst"]))


def rebuild_state(store: MatchStore, match_id: str, use_snapshot: bool = True) -> GameState:
    """Authoritative state of a stored match: last durable snapshot + the actions after it.
    Raises ValueError if any logged state hash disagrees (corrupt or tampered log)."""
    match = store.get_match(match_id)
    if match is None:
        raise KeyError(match_id)
    cfg = rules_of(match)
    snap = store.last_snapshot(match_id) if use_snapshot else None
    if snap:
        s = state_from_dict(json.loads(snap["state"]), match["player_count"], match["map_seed"], cfg)
        if state_hash(s) != snap["state_hash"]:
            raise ValueError(f"snapshot {snap['seq']} hash mismatch")
        start_seq = snap["seq"]
    else:
        s, start_seq = new_game(match["player_count"], match["map_seed"], cfg), 0
    for row in store.actions(match_id):
        if row["seq"] <= start_seq:
            continue
        _apply_logged(s, row)
        if state_hash(s) != row["state_hash"]:
            raise ValueError(f"state hash mismatch after seq {row['seq']}")
    return s


def replay_frames(store: MatchStore, match_id: str):
    """Re-run a stored match from its seed and action log. Yields (row_or_None, state_before, state_after, info, ok)
    for every action; the first item is the initial position (row None). `ok` is False if the recomputed
    state hash disagrees with the one logged when the action was played."""
    match = store.get_match(match_id)
    if match is None:
        raise KeyError(match_id)
    s = new_game(match["player_count"], match["map_seed"], rules_of(match))
    yield None, None, s.clone(), None, True
    for row in store.actions(match_id):
        before = s.clone()
        info = _apply_logged(s, row)
        yield row, before, s.clone(), info, state_hash(s) == row["state_hash"]


def verify_match(store: MatchStore, match_id: str) -> dict:
    """Replay a stored match and report whether every step and the final result reproduce."""
    steps = mismatches = 0
    last = None
    for row, _, after, _, ok in replay_frames(store, match_id):
        if row is None:
            last = after
            continue
        steps += 1
        mismatches += 0 if ok else 1
        last = after
    match = store.get_match(match_id)
    final_ok = (not match["final_hash"]) or state_hash(last) == match["final_hash"]
    return {"match_id": match_id, "steps": steps, "mismatches": mismatches, "final_hash_ok": final_ok,
            "reproduced": mismatches == 0 and final_ok}
