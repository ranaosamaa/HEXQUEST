"""
Run:  uvicorn hexquest.server.app:app --port 8765
Unity connects to ws://127.0.0.1:8765/ws

HTTP (read-only, used by the Unity menus, the agent inspector and operations):
    GET /health                    liveness + database check (used by Docker / smoke tests)
    GET /metrics                   counters: matches, connections, actions
    GET /agents                    agent catalogue and the deployed Learner model version
    GET /models                    model registry (versioned Learner checkpoints)
    GET /training/curve            learning curve of the deployed model (training_log.csv)
    GET /matches?limit=&status=    saved matches, newest first
    GET /matches/{id}              full record: seats, actions, events, seat changes, decisions
    GET /matches/{id}/replay       frames for the replay viewer (re-simulated, hash-checked)

Environment: HEXQUEST_DB (SQLite path), HEXQUEST_AGENT_DELAY (seconds between agent moves),
HEXQUEST_LOG_LEVEL.
"""
import csv
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect

from ..agents import CATALOGUE
from ..agents.model_io import resolve_model
from ..rules import RULES_VERSION
from ..store import DEFAULT_DB, MatchStore, replay_frames
from . import protocol as P
from .session import Conn, MatchManager

MODELS_DIR = Path(__file__).resolve().parents[2] / "models"
log = logging.getLogger("hexquest.server")


def _json_line_logging() -> None:
    """Structured logs: one JSON object per line on stderr (picked up by Docker / the host)."""
    if getattr(_json_line_logging, "done", False):
        return

    class Fmt(logging.Formatter):
        def format(self, r):
            return json.dumps({"t": round(r.created, 3), "level": r.levelname, "logger": r.name,
                               "msg": r.getMessage(), **({"exc": self.formatException(r.exc_info)} if r.exc_info else {})})

    h = logging.StreamHandler()
    h.setFormatter(Fmt())
    root = logging.getLogger("hexquest")
    root.addHandler(h)
    root.setLevel(os.environ.get("HEXQUEST_LOG_LEVEL", "INFO"))
    root.propagate = False
    _json_line_logging.done = True


def _registry() -> dict:
    path = MODELS_DIR / "registry.json"
    if path.is_file():
        with open(path) as f:
            return json.load(f)
    return {"models": []}


def _curve(path: Path) -> list:
    if not path.is_file():
        return []
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        out.append({"games": int(r["games"]), "win_vs_greedy": float(r["win_vs_greedy"]),
                    "ci_lo": float(r["ci_lo"]), "ci_hi": float(r["ci_hi"]),
                    "margin_vs_greedy": float(r["margin_vs_greedy"]), "win_vs_random": float(r["win_vs_random"]),
                    "best": r.get("best") in ("True", "true", "1")})
    return out


def _replay_payload(store: MatchStore, match_id: str) -> dict:
    match = store.get_match(match_id)
    if match is None:
        raise KeyError(match_id)
    names = match["settings"].get("seat_names") or []
    seats = []
    for row in match["seats"]:
        i = row["seat"]
        human = row["controller_type"] == "human"
        name = names[i] if i < len(names) and names[i] else (
            f"Hero {i + 1}" if human else f"{(row['agent_name'] or 'agent').title()} {i}")
        seats.append({"name": name, "seat_type": P.SEAT_HUMAN if human else P.SEAT_AGENT,
                      "controller_type": row["controller_type"], "controller_id": row["controller_id"],
                      "agent_spec": row["agent_name"], "model_version": row["model_version"], "connected": True})
    names = [s["name"] for s in seats]
    events = {}
    for e in store.events(match_id):
        events.setdefault(e["seq"], []).append(e["payload"])
    frames, verified = [], True
    for row, before, after, info, ok in replay_frames(store, match_id):
        verified &= ok
        state = P.state_message(after, match_id, seats)
        state["type"] = "STATE"
        frame = {"seq": 0, "state": state, "result": P.result_message(-1, P.PASS, True, "The quest begins"),
                 "events": [], "hash_ok": ok, "actor_type": ""}
        if row is not None:
            frame["seq"] = row["seq"]
            frame["actor_type"] = row["actor_type"]
            if row["action_type"] == 7:          # DROP marker
                frame["result"] = P.result_message(row["seat"], P.PASS, True, f"{names[row['seat']]} leaves the quest")
            else:
                action = (row["action_type"], row["src"], row["dst"])
                frame["result"] = P.result_for_action(before, names[row["seat"]], action, info, names,
                                                      row["actor_type"], row["seq"])
                if row["failure"]:
                    frame["result"]["summary"] += f"  ({row['failure']})"
            frame["events"] = [P.event_message(after, ev, k + 1, names) for k, ev in enumerate(events.get(row["seq"], []))]
        frames.append(frame)
    return {"match_id": match_id, "rules_version": match["rules_version"], "map_seed": match["map_seed"],
            "status": match["status"], "verified": verified, "frames": frames,
            "final_scores": match["final_scores"], "seat_changes": len(store.seat_changes(match_id))}


def create_app(agent_delay: float = 0.35, db: Optional[str] = None) -> FastAPI:
    _json_line_logging()
    store = MatchStore(db or DEFAULT_DB)
    manager = MatchManager(store, agent_delay)
    stats = {"connections": 0, "open_connections": 0, "started": time.time()}

    @asynccontextmanager
    async def lifespan(_app):
        log.info("server up, db=%s", store.path)
        yield
        await manager.shutdown()
        log.info("server down")

    app = FastAPI(title="HexQuest server", lifespan=lifespan)
    app.state.manager, app.state.store = manager, store

    @app.get("/health")
    async def health():
        db_ok = store.ping()
        return {"ok": db_ok, "rules_version": RULES_VERSION, "protocol_version": P.PROTOCOL_VERSION,
                "db": "ok" if db_ok else "error", "uptime_s": round(time.time() - stats["started"]),
                "matches_live": sum(1 for m in manager.matches.values() if m.status == "running")}

    @app.get("/metrics")
    async def metrics():
        return {**manager.counters, "connections_total": stats["connections"],
                "connections_open": stats["open_connections"],
                "matches_in_memory": len(manager.matches),
                "matches_live": sum(1 for m in manager.matches.values() if m.status == "running")}

    @app.get("/agents")
    async def agents():
        _, model = resolve_model()
        return {"agents": [{"spec": k, "description": v, "model_version": model if k == "learner" else ""}
                           for k, v in CATALOGUE.items()]}

    @app.get("/models")
    async def models():
        reg = _registry()
        _, deployed = resolve_model()
        return {"deployed": deployed, "models": reg.get("models", [])}

    @app.get("/training/curve")
    async def training_curve(model_id: str = ""):
        reg = _registry()
        path = MODELS_DIR / "training_log.csv"
        for m in reg.get("models", []):
            if model_id and m.get("model_id") == model_id and m.get("curve"):
                path = MODELS_DIR / m["curve"]
        _, deployed = resolve_model()
        return {"model_id": model_id or deployed, "points": _curve(path)}

    @app.get("/matches")
    async def matches(limit: int = 30, status: Optional[str] = None):
        rows = store.list_matches(min(max(1, limit), 200), status)
        return {"matches": [{"match_id": m["id"], "source": m["source"] or "", "status": m["status"],
                             "player_count": m["player_count"], "map_seed": m["map_seed"],
                             "rounds": m["rounds_planned"], "started_at": m["started_at"] or 0.0,
                             "n_actions": m["n_actions"], "final_scores": m["final_scores"],
                             "seats": [s["agent_name"] or s["controller_type"] for s in m["seats"]]}
                            for m in rows]}

    @app.get("/matches/{match_id}")
    async def match_detail(match_id: str):
        from ..replay import export_match
        if store.get_match(match_id) is None:
            raise HTTPException(404, "no such match")
        return export_match(store, match_id)

    @app.get("/matches/{match_id}/replay")
    async def match_replay(match_id: str):
        try:
            return _replay_payload(store, match_id)
        except KeyError:
            raise HTTPException(404, "no such match")

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        await websocket.accept()
        conn = Conn(websocket.send_json)
        stats["connections"] += 1
        stats["open_connections"] += 1
        try:
            while True:
                try:
                    msg = json.loads(await websocket.receive_text())
                    kind = msg.get("type")
                except (ValueError, AttributeError):
                    await conn.push(P.error_message("invalid JSON", "bad_json"))
                    continue
                try:
                    await _dispatch(conn, msg, kind)
                except WebSocketDisconnect:
                    raise
                except Exception as e:
                    log.exception("error handling %s", kind)
                    await conn.push(P.error_message(f"server error: {e}", "server_error"))
        except WebSocketDisconnect:
            pass
        finally:
            conn.alive = False
            stats["open_connections"] -= 1
            if conn.match is not None:
                await conn.match.detach(conn)

    async def _dispatch(conn: Conn, msg: dict, kind):
        if kind in ("START", "JOIN"):
            conn.client_id = str(msg.get("client_id", "") or conn.client_id)[:64]
            conn.display_name = str(msg.get("display_name", "") or conn.display_name)[:32]
        if kind == "START":
            old = conn.match
            if old is not None:
                if old.is_host(conn) and old.status == "running":
                    await old.cancel("abandoned")        # the host restarted: the old match ends
                await old.detach(conn)
            await manager.create(conn, msg)
        elif kind == "JOIN":
            match = manager.get(str(msg.get("match_id", "")))
            if match is None:
                await conn.push(P.error_message("No such match (it may have finished or the code is wrong).",
                                                "no_such_match"))
                return
            if store is not None and conn.client_id:
                store.touch_player(conn.client_id, conn.display_name)
            seat = msg.get("seat")
            err = await match.attach(conn, msg.get("token") or None,
                                     int(seat) if isinstance(seat, int) else None,
                                     reason="reconnect" if msg.get("token") else "join")
            if err:
                await conn.push(P.error_message(f"Cannot join: {err.replace('_', ' ')}", err))
        elif kind == "ACTION" and conn.match is not None:
            await conn.match.handle_action(conn, msg)
        elif kind == "SEAT_REQUEST" and conn.match is not None:
            await conn.match.handle_seat_request(conn, msg)
        elif kind == "SYNC" and conn.match is not None:
            await conn.match.send_state(conn, "SNAPSHOT")
        elif kind in ("PING", "HEARTBEAT"):
            await conn.push({"type": "PONG"})
        else:
            await conn.push(P.error_message(f"unexpected message '{kind}'", "unexpected"))

    return app


app = create_app(float(os.environ.get("HEXQUEST_AGENT_DELAY", "0.35")))
