"""End-to-end tests of the WebSocket protocol, acting exactly like the Unity client does."""
import itertools
import random
import time

import pytest
from fastapi.testclient import TestClient

from hexquest.server.app import create_app
from hexquest.store import MatchStore, verify_match

STATE_KEYS = {"type", "protocol_version", "match_id", "turn_id", "round", "max_rounds", "active_player",
              "state_revision", "game_over", "cells", "players", "legal_actions", "your_seats",
              "deadline_seconds", "turn_seconds", "event_seq", "assistance", "has_suggestion", "suggestion",
              "rules", "version", "waiting_for_players", "performative"}
CELL_KEYS = {"coord", "owner", "garrison", "deposit", "status"}
PLAYER_KEYS = {"player_id", "name", "seat_type", "controller_id", "controller_type", "agent_spec", "model_version",
               "connected", "missed_turns", "leader", "resources", "gather_level", "active", "score"}
LEGAL_KEYS = {"action_type", "source", "target", "cost", "odds"}
RESULT_KEYS = {"type", "actor", "action_type", "accepted", "error", "summary", "target", "amount", "roll_a",
               "roll_b", "won", "actor_type", "seq", "request_id", "source", "dice_a", "dice_b", "defender",
               "performative"}
_ids = itertools.count()


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(agent_delay=0, db=str(tmp_path / "t.db"))) as c:
        yield c


def start(ws, **kw):
    ws.send_json({"type": "START", "player_count": 3, "board_radius": 4, "rounds": 5, "map_seed": 7,
                  "agents": ["greedy", "random"], **kw})


def read_until(ws, pred, limit=5000):
    """Collect messages until pred(msg) is true. Returns (all messages before, the matching one)."""
    seen = []
    for _ in range(limit):
        m = ws.receive_json()
        if pred(m):
            return seen, m
        seen.append(m)
    raise AssertionError("message never arrived")


def my_turn(seat=0):
    return lambda m: m["type"] in ("STATE", "SNAPSHOT") and (m["game_over"] or (
        m["active_player"] == seat and m["legal_actions"]))


def read_until_my_turn(ws, seat=0):
    """Until it is this seat's turn to act (or the game ends). Returns (results, last_state)."""
    seen, st = read_until(ws, my_turn(seat))
    return [m for m in seen if m["type"] == "RESULT"], st


def action_from(state, legal, **over):
    msg = {"type": "ACTION", "match_id": state["match_id"], "turn_id": state["turn_id"],
           "player_id": state["active_player"], "action_type": legal["action_type"], "source": legal["source"],
           "target": legal["target"], "request_id": f"r{next(_ids)}", "expected_state_revision": state["state_revision"]}
    msg.update(over)
    return msg


def joined(ws):
    return read_until(ws, lambda m: m["type"] == "JOINED")[1]


# ------------------------------------------------------------------ protocol basics

def test_health(client):
    h = client.get("/health").json()
    assert h["ok"] is True and h["db"] == "ok"


def test_messages_match_the_unity_model_field_names_exactly(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        results, st = read_until_my_turn(ws)
        assert set(st) == STATE_KEYS
        assert len(st["cells"]) == 61 and len(st["players"]) == 3
        assert set(st["cells"][0]) == CELL_KEYS and set(st["cells"][0]["coord"]) == {"q", "r"}
        assert set(st["players"][0]) == PLAYER_KEYS
        assert st["legal_actions"] and set(st["legal_actions"][0]) == LEGAL_KEYS
        assert st["players"][0]["name"] == "You" and st["players"][0]["seat_type"] == 1
        assert st["players"][1]["seat_type"] == 2 and st["your_seats"] == [0]
        if results:
            assert set(results[0]) == RESULT_KEYS


def test_play_a_full_match_like_the_client_does(client):
    rng = random.Random(1)
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        my_moves = 0
        while not st["game_over"]:
            ws.send_json(action_from(st, rng.choice(st["legal_actions"])))
            my_moves += 1
            results, st = read_until_my_turn(ws)
            assert results[0]["accepted"] and results[0]["actor"] == 0
            assert {r["actor"] for r in results[1:]} <= {1, 2}      # then only the agents act
        assert my_moves == 5                                         # one action per round
        assert st["active_player"] == -1 and st["legal_actions"] == []
        assert max(p["score"] for p in st["players"]) > 0


def test_agents_act_between_human_turns_and_are_labelled(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, agents=["planner:rollouts=4", "adaptive"])
        _, st = read_until_my_turn(ws)
        assert st["players"][1]["controller_id"].startswith("planner")
        assert st["players"][1]["name"] == "Strategist"
        assert st["players"][2]["controller_id"].startswith("adaptive")
        pass_ = next(l for l in st["legal_actions"] if l["action_type"] == 6)
        ws.send_json(action_from(st, pass_))
        results, st2 = read_until_my_turn(ws)
        assert [r["actor"] for r in results] == [0, 1, 2]
        assert st2["turn_id"] > st["turn_id"]


def test_agent_decisions_are_published_for_the_inspector(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, agents=["greedy", "adaptive"])
        _, st = read_until_my_turn(ws)
        ws.send_json(action_from(st, st["legal_actions"][-1]))
        seen, _ = read_until(ws, my_turn())
        decisions = [m for m in seen if m["type"] == "DECISION"]
        assert {d["seat"] for d in decisions} == {1, 2}
        d = decisions[0]
        assert d["candidates"] and d["candidates"][0]["label"] and d["latency_ms"] >= 0
        adaptive = next(d for d in decisions if d["seat"] == 2)
        assert any(row["key"].startswith("profile.") for row in adaptive["details"])


def test_stale_illegal_duplicate_and_out_of_turn_actions_are_rejected_then_resynced(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        legal = st["legal_actions"][0]

        bad = {
            "stale_request": action_from(st, legal, expected_state_revision=st["state_revision"] - 1),
            "illegal_action": action_from(st, legal, action_type=3, source={"q": 0, "r": 0}, target={"q": 0, "r": 0}),
            "not_your_turn": action_from(st, legal, player_id=1),
        }
        for code, msg in bad.items():
            ws.send_json(msg)
            res = ws.receive_json()
            assert res["type"] == "RESULT" and res["accepted"] is False and res["error"] == code
            resync = ws.receive_json()                      # server re-sends authoritative state
            assert resync["type"] == "STATE" and resync["turn_id"] == st["turn_id"]

        good = action_from(st, legal)
        ws.send_json(good)                                  # the session is still healthy
        assert ws.receive_json()["accepted"] is True
        _, st = read_until_my_turn(ws)
        ws.send_json({**action_from(st, st["legal_actions"][0]), "request_id": good["request_id"]})
        assert ws.receive_json()["error"] == "duplicate_request"   # idempotency key


def test_restart_replaces_the_match(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, map_seed=1)
        _, a = read_until_my_turn(ws)
        start(ws, map_seed=2)
        _, b = read_until_my_turn(ws)
        assert a["match_id"] != b["match_id"]
    store = client.app.state.store
    assert store.get_match(a["match_id"])["status"] == "abandoned"


def test_protocol_errors_do_not_kill_the_connection(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text("not json")
        assert ws.receive_json()["type"] == "ERROR"
        ws.send_json({"type": "ACTION"})                   # no match yet
        assert ws.receive_json()["type"] == "ERROR"
        ws.send_json({"type": "PING"})
        assert ws.receive_json()["type"] == "PONG"
        ws.send_json({"type": "JOIN", "match_id": "nope"})
        assert ws.receive_json()["code"] == "no_such_match"


def test_no_hidden_information_leaks(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        blob = str(st)
        for secret in ("schedule", "rng", "dice", "seed", "token"):
            assert secret not in blob


def test_result_messages_carry_effect_data(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        gather = next(l for l in st["legal_actions"] if l["action_type"] == 4)
        ws.send_json(action_from(st, gather))
        res = ws.receive_json()
        assert res["accepted"] and res["action_type"] == 4 and res["amount"] >= 1
        assert res["target"] == st["players"][0]["leader"]   # gathering happens under the hero
        assert res["actor_type"] == "human" and res["seq"] >= 1


# ------------------------------------------------------------------ persistence and replay

def test_every_server_match_is_saved_and_replays_exactly(client):
    rng = random.Random(3)
    with client.websocket_connect("/ws") as ws:
        start(ws, agents=["greedy", "adaptive"])
        _, st = read_until_my_turn(ws)
        while not st["game_over"]:
            ws.send_json(action_from(st, rng.choice(st["legal_actions"])))
            _, st = read_until_my_turn(ws)
    store = client.app.state.store
    m = store.get_match(st["match_id"])
    assert m["status"] == "finished" and m["final_scores"] == [p["score"] for p in st["players"]]
    assert verify_match(store, st["match_id"])["reproduced"]
    acts = store.actions(st["match_id"])
    assert {a["actor_type"] for a in acts} == {"human", "agent"}
    assert store.decisions(st["match_id"])                  # agent traces kept for audits

    listed = client.get("/matches").json()["matches"]
    assert listed[0]["match_id"] == st["match_id"]
    rep = client.get(f"/matches/{st['match_id']}/replay").json()
    assert rep["verified"] and len(rep["frames"]) == len(acts) + 1
    last = rep["frames"][-1]["state"]
    assert [p["score"] for p in last["players"]] == [p["score"] for p in st["players"]]
    assert client.get("/matches/nope/replay").status_code == 404


# ------------------------------------------------------------------ reconnect and snapshot recovery

def test_reconnect_with_token_resumes_the_same_match_from_a_snapshot(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, disconnect_policy="pass", disconnect_grace=30)
        j = joined(ws)
        _, st = read_until_my_turn(ws)
        ws.send_json(action_from(st, st["legal_actions"][-1]))
        _, st = read_until_my_turn(ws)
    # connection dropped while it was our turn; the match waits (pass policy, grace period)
    with client.websocket_connect("/ws") as ws2:
        ws2.send_json({"type": "JOIN", "match_id": j["match_id"], "token": j["token"]})
        j2 = joined(ws2)
        assert j2["seats"] == [0] and j2["host"] is True
        snap = read_until(ws2, lambda m: m["type"] == "SNAPSHOT")[1]
        assert snap["turn_id"] == st["turn_id"] and snap["cells"] == st["cells"]
        _, st2 = read_until_my_turn(ws2)
        ws2.send_json(action_from(st2, st2["legal_actions"][-1]))
        assert read_until(ws2, lambda m: m["type"] == "RESULT")[1]["accepted"] is True


def test_bad_token_is_refused(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        j = joined(ws)
        with client.websocket_connect("/ws") as other:
            other.send_json({"type": "JOIN", "match_id": j["match_id"], "token": "forged"})
            assert read_until(other, lambda m: m["type"] == "ERROR")[1]["code"] == "bad_token"


def test_disconnected_human_is_covered_by_the_autopilot(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, rounds=4, disconnect_policy="autopilot")
        j = joined(ws)
        read_until_my_turn(ws)
    deadline = time.time() + 20
    store = client.app.state.store
    while store.get_match(j["match_id"])["status"] == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert store.get_match(j["match_id"])["status"] == "finished"   # the match carried on without us
    actors = {a["actor_type"] for a in store.actions(j["match_id"]) if a["seat"] == 0}
    assert "autopilot" in actors
    reasons = [c["reason"] for c in store.seat_changes(j["match_id"])]
    assert "disconnect" in reasons


def test_spectator_sees_the_match_but_cannot_act(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        j = joined(ws)
        _, st = read_until_my_turn(ws)
        with client.websocket_connect("/ws") as spec:
            spec.send_json({"type": "JOIN", "match_id": j["match_id"], "seat": -1})
            sj = joined(spec)
            assert sj["spectator"] is True and sj["seats"] == []
            snap = read_until(spec, lambda m: m["type"] == "SNAPSHOT")[1]
            assert snap["legal_actions"] == [] and snap["your_seats"] == []
            spec.send_json(action_from(snap, st["legal_actions"][0], player_id=0))
            assert read_until(spec, lambda m: m["type"] == "RESULT")[1]["error"] == "not_your_turn"


# ------------------------------------------------------------------ seat control

def test_host_takes_over_an_agent_seat_and_hands_it_back(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, agents=["greedy", "random"])
        _, st = read_until_my_turn(ws)
        ws.send_json({"type": "SEAT_REQUEST", "match_id": st["match_id"], "seat": 2, "change": "takeover",
                      "request_id": "s1"})
        up = read_until(ws, lambda m: m["type"] == "SEAT_UPDATE" and m["seat"] == 2)[1]
        assert up["accepted"] and up["previous"] == "agent" and up["new"] == "human" and up["reason"] == "takeover"
        _, st = read_until(ws, lambda m: m["type"] == "STATE" and m["active_player"] == 0 and m["legal_actions"])
        assert st["your_seats"] == [0, 2] and st["players"][2]["seat_type"] == 1

        ws.send_json(action_from(st, st["legal_actions"][-1]))       # seat 0 passes
        _, st = read_until_my_turn(ws, seat=2)                          # now we play seat 2 ourselves
        assert st["active_player"] == 2
        ws.send_json(action_from(st, st["legal_actions"][-1]))
        res = read_until(ws, lambda m: m["type"] == "RESULT")[1]
        assert res["accepted"] and res["actor"] == 2 and res["actor_type"] == "human"

        ws.send_json({"type": "SEAT_REQUEST", "match_id": st["match_id"], "seat": 2, "change": "handback",
                      "request_id": "s2"})
        up = read_until(ws, lambda m: m["type"] == "SEAT_UPDATE" and m["seat"] == 2)[1]
        assert up["accepted"] and up["new"] == "agent"
        _, st = read_until_my_turn(ws)
        assert st["your_seats"] == [0]
    store = client.app.state.store
    changes = [(c["seat"], c["reason"], c["accepted"]) for c in store.seat_changes(st["match_id"])]
    assert (2, "takeover", 1) in changes and (2, "handback", 1) in changes


def test_conflicting_or_unauthorised_seat_changes_are_rejected(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, seats=["human", "human", "agent:greedy"])
        j = joined(ws)
        with client.websocket_connect("/ws") as guest:
            guest.send_json({"type": "JOIN", "match_id": j["match_id"], "seat": 1, "display_name": "Guest"})
            assert joined(guest)["seats"] == [1]
            guest.send_json({"type": "SEAT_REQUEST", "match_id": j["match_id"], "seat": 2, "change": "takeover"})
            up = read_until(guest, lambda m: m["type"] == "SEAT_UPDATE" and not m["accepted"])[1]
            assert up["error"] == "not_authorised"                     # only the host may take over agents
            guest.send_json({"type": "SEAT_REQUEST", "match_id": j["match_id"], "seat": 0, "change": "handback"})
            up = read_until(guest, lambda m: m["type"] == "SEAT_UPDATE" and not m["accepted"])[1]
            assert up["error"] == "not_seat_owner"
            ws.send_json({"type": "SEAT_REQUEST", "match_id": j["match_id"], "seat": 1, "change": "takeover"})
            up = read_until(ws, lambda m: m["type"] == "SEAT_UPDATE" and m["seat"] == 1 and not m["accepted"])[1]
            assert up["error"] == "seat_taken"                         # a seat never has two controllers


def test_two_humans_and_an_agent_play_a_full_match(client):
    rng = random.Random(5)
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as guest:
        start(host, rounds=3, seats=["human", "human", "agent:greedy"])
        j = joined(host)
        guest.send_json({"type": "JOIN", "match_id": j["match_id"], "seat": 1, "display_name": "Bea"})
        assert joined(guest)["seats"] == [1]
        socks = {0: host, 1: guest}
        done = False
        while not done:
            for seat, ws in socks.items():
                _, st = read_until(ws, lambda m: m["type"] in ("STATE", "SNAPSHOT") and (
                    m["game_over"] or (m["active_player"] == seat and m["legal_actions"])))
                if st["game_over"]:
                    done = True
                    break
                ws.send_json(action_from(st, rng.choice(st["legal_actions"])))
        assert st["players"][1]["name"] == "Bea"
    store = client.app.state.store
    acts = store.actions(j["match_id"])
    assert {a["seat"] for a in acts if a["actor_type"] == "human"} == {0, 1}


def test_human_turn_timer_passes_and_then_hands_over_to_autopilot(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, rounds=40, human_turn_seconds=0.3, max_missed_turns=2, disconnect_policy="autopilot")
        j = joined(ws)
        _, st = read_until_my_turn(ws)
        assert 0 < st["deadline_seconds"] <= 0.3 and st["turn_seconds"] == 0.3
        res = read_until(ws, lambda m: m["type"] == "RESULT" and m["actor"] == 0)[1]
        assert "ran out of time" in res["summary"] and res["action_type"] == 6
        up = read_until(ws, lambda m: m["type"] == "SEAT_UPDATE" and m["new"] == "autopilot")[1]
        assert up["reason"] == "timeout_autopilot"
        res = read_until(ws, lambda m: m["type"] == "RESULT" and m["actor"] == 0)[1]
        assert res["actor_type"] == "autopilot"
        for attempt in range(100):     # refused with mid_turn while the autopilot is computing: retry
            ws.send_json({"type": "SEAT_REQUEST", "match_id": j["match_id"], "seat": 0, "change": "takeover",
                          "request_id": f"resume{attempt}"})
            up = read_until(ws, lambda m: m["type"] == "SEAT_UPDATE" and m["request_id"] == f"resume{attempt}")[1]
            if up["accepted"] or up["error"] != "mid_turn":
                break
        assert up["accepted"] and up["reason"] == "resume"


def test_assistance_adds_odds_and_a_suggestion_only_when_enabled(client):
    with client.websocket_connect("/ws") as ws:
        start(ws, assistance=True)
        _, st = read_until_my_turn(ws)
        assert st["assistance"] and st["has_suggestion"]
        sug = st["suggestion"]
        assert any(l["action_type"] == sug["action_type"] and l["target"] == sug["target"] for l in st["legal_actions"])
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        assert not st["assistance"] and not st["has_suggestion"]


def test_backend_restart_recovers_a_running_match(tmp_path):
    db = str(tmp_path / "r.db")
    with TestClient(create_app(agent_delay=0, db=db)) as c1, c1.websocket_connect("/ws") as ws:
        start(ws, disconnect_policy="pass", disconnect_grace=60)
        j = joined(ws)
        _, st = read_until_my_turn(ws)
        ws.send_json(action_from(st, st["legal_actions"][-1]))
        _, before = read_until_my_turn(ws)
    # server process gone; a fresh one opens the same database
    with TestClient(create_app(agent_delay=0, db=db)) as c2, c2.websocket_connect("/ws") as ws:
        ws.send_json({"type": "JOIN", "match_id": j["match_id"], "token": j["token"]})
        assert joined(ws)["seats"] == [0]
        snap = read_until(ws, lambda m: m["type"] == "SNAPSHOT")[1]
        assert snap["cells"] == before["cells"] and snap["turn_id"] == before["turn_id"]
        assert c2.get("/metrics").json()["matches_restored"] == 1


def test_persistence_failure_pauses_the_match_instead_of_losing_history(client):
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        store = client.app.state.store

        def broken(*a, **k):
            raise OSError("disk full")
        store.log_action = broken
        ws.send_json(action_from(st, st["legal_actions"][-1]))
        err = read_until(ws, lambda m: m["type"] == "ERROR")[1]
        assert err["code"] == "persistence_failure"


def test_read_only_endpoints_for_the_client(client):
    agents = client.get("/agents").json()["agents"]
    assert {a["spec"] for a in agents} >= {"random", "greedy", "planner", "adaptive", "learner"}
    assert "deployed" in client.get("/models").json()
    assert isinstance(client.get("/training/curve").json()["points"], list)
    assert client.get("/metrics").json()["matches_created"] >= 0


def test_attack_results_carry_the_real_dice_faces(client):
    """An attack RESULT lists the individual dice, and they add up to the resolved totals."""
    from hexquest.engine import apply_action, new_game
    from hexquest.server.protocol import result_for_action
    with client.websocket_connect("/ws") as ws:
        start(ws)
        _, st = read_until_my_turn(ws)
        assert st["rules"]["claim_cost"] > 0 and st["rules"]["points_per_cell"] > 0
    s = new_game(2, 3)
    p = s.current
    src = s.leader[p]
    nb = s.board.nbrs[src][0]
    s.owner[nb], s.garrison[nb], s.garrison[src] = 1 - p, 3, 5
    for k in range(30):
        before = s.clone()
        before.rng = k * 104729 + 7
        after = before.clone()
        info = apply_action(after, (3, src, nb))
        r = result_for_action(before, "A", (3, src, nb), info, ["A", "B"])
        assert len(r["dice_a"]) == 5 and len(r["dice_b"]) == 3
        assert sum(r["dice_a"]) == r["roll_a"] and sum(r["dice_b"]) == r["roll_b"]
        assert r["won"] == (r["roll_a"] > r["roll_b"]) and r["defender"] == 1 - p
