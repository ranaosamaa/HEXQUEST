"""
Durable match records (proposal section 13) in SQLite.

Every match keeps enough to be reproduced and audited:
    matches         id, rules (version + full config), seed, player count, status, result
    match_players   per seat: controller type, identity, agent and model version, assistance
    actions         every applied action in order, with actor type, dice, state revision and hash
    rejections      refused requests (stale, illegal, out of turn) - kept apart so replay ignores them
    events          board events (resource shift, blocked cells, dropout) as they took effect
    seat_changes    takeover / handback / disconnect autopilot, accepted or refused
    agent_decisions agent traces (values, candidates, rollouts) for the inspector and audits
    snapshots       canonical state every round, used for restart recovery and integrity checks
    players         pseudonymous identities (client id + display name, nothing personal)

The engine is deterministic, so seed + rules + action list reproduce a match exactly;
replay_frames() re-runs it and checks every logged state hash on the way.

SQLite runs in WAL mode so a tournament can write from several processes. The same schema works
on PostgreSQL with minor type changes if the team moves the records off the host's disk.
"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, List, Optional

from .engine import (GameState, apply_action, drop_player, new_game, state_from_dict, state_hash,
                     state_to_dict)
from .rules import DROP, RulesConfig

DEFAULT_DB = os.environ.get("HEXQUEST_DB", str(Path(__file__).resolve().parents[1] / "data" / "hexquest.db"))
SCHEMA_VERSION = 1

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
CREATE INDEX IF NOT EXISTS idx_matches_started ON matches (started_at);
"""


class MatchStore:
    """Thin, thread-safe wrapper around one SQLite file. Every write commits before returning,
    so callers can acknowledge an action only after it is durable."""

    def __init__(self, path: str = DEFAULT_DB):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        self.db.commit()

    # ------------------------------------------------------------------ low level

    def _write(self, sql: str, args: Iterable = ()) -> None:
        with self._lock:
            self.db.execute(sql, tuple(args))
            self.db.commit()

    def _rows(self, sql: str, args: Iterable = ()) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, tuple(args)).fetchall()]

    def ping(self) -> bool:
        try:
            self._rows("SELECT 1")
            return True
        except sqlite3.Error:
            return False

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def backup(self, dest: str) -> str:
        """Consistent online copy (safe while the server is writing)."""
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
        with self._lock:
            self.db.execute(
                "INSERT INTO players VALUES (?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET "
                "display_name=excluded.display_name, last_seen=excluded.last_seen",
                (client_id, display_name, now, now))
            self.db.commit()

    # ------------------------------------------------------------------ match lifecycle

    def create_match(self, match_id: str, state: GameState, seed: int, seats: List[dict],
                     source: str = "server", settings: Optional[dict] = None) -> None:
        """seats: [{controller_type, controller_id, agent_name, agent_version, model_version, assistance}]"""
        cfg = state.cfg
        with self._lock:
            self.db.execute(
                "INSERT INTO matches (id, source, rules_version, rules_json, map_seed, event_seed, player_count,"
                " rounds_planned, settings_json, status, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (match_id, source, cfg.version, json.dumps(cfg.to_dict()), seed, seed, state.n, cfg.rounds,
                 json.dumps(settings or {}), "running", time.time()))
            for seat, info in enumerate(seats):
                self.db.execute(
                    "INSERT INTO match_players VALUES (?,?,?,?,?,?,?,?)",
                    (match_id, seat, info.get("controller_type", "agent"), info.get("controller_id", ""),
                     info.get("agent_name", ""), info.get("agent_version", ""), info.get("model_version", ""),
                     1 if info.get("assistance") else 0))
            self.db.commit()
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
                   trace: Optional[dict] = None) -> None:
        atype, src, dst = action
        roll_a, roll_b, won = info if info else (0, 0, False)
        with self._lock:
            self.db.execute(
                "INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (match_id, seq, turn, round_, seat, actor_type, controller_id, model_version, atype, src, dst,
                 failure, roll_a, roll_b, 1 if won else 0, s_after.steps, state_hash(s_after),
                 round(latency * 1000.0, 3), time.time()))
            if trace:
                self.db.execute("INSERT OR REPLACE INTO agent_decisions VALUES (?,?,?,?,?)",
                                (match_id, seq, seat, controller_id, json.dumps(trace, default=str)))
            self.db.commit()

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
        self._write("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?)",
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

    def last_snapshot(self, match_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM snapshots WHERE match_id=? ORDER BY seq DESC LIMIT 1", (match_id,))
        return rows[0] if rows else None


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
