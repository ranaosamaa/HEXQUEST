"""Playing styles that change during a match: the coached StyledAgent, the rule and LLM coaches, the Groq
client (against a local stand-in for the API) and the server's lobby setting."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from hexquest import llm
from hexquest.agents import make_agent, seat_agent
from hexquest.agents import styled
from hexquest.agents.styled import STYLES, LLMCoach, RuleCoach, StyledAgent
from hexquest.rules import RulesConfig
from hexquest.runner import play_match
from hexquest.server.app import create_app

SMALL = RulesConfig(board_radius=4, rounds=12)


class FakeClient:
    """Stands in for GroqClient: returns a fixed answer, or raises like a failing service."""

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.prompts = answer, error, []

    def chat_json(self, system, user, timeout=3.0, max_tokens=160):
        self.prompts.append((system, user, timeout))
        if self.error:
            raise llm.LLMError(self.error)
        return self.answer


# ------------------------------------------------------------------ the agent

def test_only_thinking_agents_are_coached():
    assert isinstance(seat_agent("planner", 1, "rules"), StyledAgent)
    assert not isinstance(seat_agent("random", 1, "rules"), StyledAgent)      # the baseline stays random
    assert not isinstance(seat_agent("greedy", 1, "off"), StyledAgent)
    with pytest.raises(ValueError):
        StyledAgent(start="random")


def test_rule_coached_games_are_legal_and_reproducible():
    def game():
        agents = [seat_agent("greedy", 1, "rules"), make_agent("adaptive", 2), seat_agent("learner", 3, "rules")]
        rec = play_match(agents, seed=5, cfg=SMALL, time_budget=None, record_traces=True)
        return rec, agents
    (r1, a1), (r2, _) = game(), game()
    assert r1.final_hash == r2.final_hash and r1.actions == r2.actions
    assert sum(sum(f.values()) for f in r1.failures) == 0
    styles = [t["style"] for _, seat, t in r1.traces if seat == 0]
    assert styles and all(s["current"] in styled.STYLE_NAMES.values() for s in styles)


def test_the_llm_coach_switches_style_and_the_trace_says_why():
    fake = FakeClient({"style": "Tactician", "reason": "Two rivals are pushing into my land."})
    a = StyledAgent(seed=1, start="greedy", coach="llm", interval=3, client=fake)
    play_match([a, make_agent("greedy", 2)], seed=3, cfg=SMALL, time_budget=None)
    assert a.changes and a.changes[0] == {"round": 4, "from": "Warlord", "to": "Tactician",
                                          "reason": "Two rivals are pushing into my land.", "source": "llm"}
    assert a.current == "adaptive" and a.name == "adaptive"
    system, user, timeout = fake.prompts[0]
    assert "Strategist" in system and '"style"' in system                    # the styles and the JSON format
    assert "Round 4 of 12" in user and "Current style: Warlord" in user
    assert a.last_trace["style"]["current"] == "Tactician" and a.last_trace["style"]["coach"] == "llm"
    assert a.pop_style_change()["to"] == "Tactician" and a.pop_style_change() is None


def test_a_failing_or_nonsense_llm_falls_back_to_the_rule_coach():
    for fake in (FakeClient(error="HTTP 429"), FakeClient({"style": "berserker", "reason": "?"})):
        a = StyledAgent(seed=1, start="greedy", coach="llm", interval=3, client=fake)
        rec = play_match([a, make_agent("greedy", 2)], seed=3, cfg=SMALL, time_budget=None)
        assert sum(sum(f.values()) for f in rec.failures) == 0
        assert a.last_source.startswith("rules (LLM:")


def test_the_rule_coach_reacts_to_the_situation():
    sit = {"progress": 0.2, "gap": 0, "lost": 3, "exposed": 1, "my_hexes": 8, "expandable": 2}
    c = RuleCoach()
    assert c.decide(sit, "greedy", 2, [], 0)[0] == "adaptive"                 # losing land: defend
    assert c.decide({**sit, "lost": 0, "progress": 0.8, "gap": -20}, "greedy", 2, [], 0)[0] == "planner"
    assert c.decide({**sit, "lost": 0, "gap": 120}, "greedy", 2, [], 0)[0] == "learner"
    assert c.decide({**sit, "lost": 0, "expandable": 6}, "planner", 2, [], 0)[0] == "greedy"
    assert c.decide({**sit, "lost": 0}, "planner", 2, [], 0)[0] == "planner"   # nothing to react to


def test_every_style_has_a_name_and_a_description():
    for s in STYLES:
        assert s in styled.STYLE_NAMES and s in styled.STYLE_SUMMARIES


# ------------------------------------------------------------------ the Groq client

class _FakeGroq(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _FakeGroq.seen.append((dict(self.headers), body))
        if self.headers.get("Authorization") != "Bearer test-key":
            self.send_response(401)
            self.end_headers()
            return
        out = {"choices": [{"message": {"content": json.dumps({"style": "oracle", "reason": "Keep the lead."})}}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_groq():
    srv = HTTPServer(("127.0.0.1", 0), _FakeGroq)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/openai/v1/chat/completions"
    srv.shutdown()


def test_groq_client_sends_a_json_mode_chat_request(fake_groq, monkeypatch):
    monkeypatch.delenv("HEXQUEST_LLM", raising=False)
    c = llm.GroqClient(api_key="test-key", model="test-model", url=fake_groq)
    assert c.chat_json("system text", "user text") == {"style": "oracle", "reason": "Keep the lead."}
    headers, body = _FakeGroq.seen[-1]
    assert body["model"] == "test-model" and body["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert headers["User-Agent"].startswith("hexquest")


def test_groq_client_errors_become_llm_errors_and_it_rests(fake_groq, monkeypatch):
    monkeypatch.delenv("HEXQUEST_LLM", raising=False)
    c = llm.GroqClient(api_key="wrong-key", url=fake_groq)
    with pytest.raises(llm.LLMError, match="401"):
        c.chat_json("s", "u")
    assert not c.available and c.status()["failures"] == 1              # no more calls for a while
    with pytest.raises(llm.LLMError, match="resting"):
        c.chat_json("s", "u")
    with pytest.raises(llm.LLMError, match="GROQ_API_KEY"):
        llm.GroqClient(api_key="").chat_json("s", "u")


def test_the_key_is_read_from_the_environment_or_a_dot_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "BACKEND", tmp_path / "nowhere")
    monkeypatch.chdir(tmp_path)
    assert llm.setting("GROQ_API_KEY") == ""
    (tmp_path / ".env").write_text("# my settings\nGROQ_API_KEY = \"gsk_from_file\"\nGROQ_MODEL=openai/gpt-oss-20b\n")
    assert llm.setting("GROQ_API_KEY") == "gsk_from_file"
    assert llm.GroqClient().model == "openai/gpt-oss-20b"
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_env")
    assert llm.setting("GROQ_API_KEY") == "gsk_from_env"                   # the environment wins
    monkeypatch.setenv("HEXQUEST_LLM", "off")
    assert not llm.GroqClient().configured


# ------------------------------------------------------------------ the server

def test_lobby_style_coach_changes_styles_and_announces_them(tmp_path, monkeypatch):
    monkeypatch.setattr(RuleCoach, "decide", lambda self, sit, cur, held, hist, t:
                        ("planner" if cur != "planner" else "adaptive", "test switch"))
    with TestClient(create_app(agent_delay=0, db=str(tmp_path / "t.db"))) as client, \
            client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "START", "player_count": 2, "board_radius": 4, "rounds": 6, "map_seed": 3,
                      "agents": ["greedy"], "style_coach": "rules"})
        events, decisions = [], []
        while True:
            m = ws.receive_json()
            if m["type"] == "EVENT" and m["kind"] == "style_change":
                events.append(m)
            elif m["type"] == "DECISION":
                decisions.append(m)
            elif m["type"] in ("STATE", "SNAPSHOT"):
                if m["game_over"]:
                    break
                if m["active_player"] == 0 and m["legal_actions"]:
                    pass_ = next(l for l in m["legal_actions"] if l["action_type"] == 6)
                    ws.send_json({"type": "ACTION", "match_id": m["match_id"], "turn_id": m["turn_id"],
                                  "player_id": 0, "action_type": 6, "source": pass_["source"],
                                  "target": pass_["target"], "request_id": f"p{m['turn_id']}",
                                  "expected_state_revision": m["state_revision"]})
        assert events and events[0]["seat"] == 1 and events[0]["round"] == 5
        assert "switches from Warlord to Strategist style" in events[0]["summary"]
        keys = {row["key"]: row["value"] for row in decisions[-1]["details"]}
        assert keys["style.current"] == "Strategist" and keys["style.reason"] == "test switch"
        assert client.get("/health").json()["llm"]["model"]
