"""Course-alignment features: agent architectures (subsumption, BDI), the agent taxonomy, speech acts,
exactly-once moves across failover, the Hall of Fame CRDT, the rulebook RAG, the game-theory analysis,
parameter-server training and read-replica routing."""
import itertools
import json

import pytest
from fastapi.testclient import TestClient

from hexquest.agents import AGENT_TYPES, CATALOGUE, DISPLAY_NAMES, REGISTRY, make_agent
from hexquest.agents.adaptive import COMMIT_TURNS, AdaptiveAgent
from hexquest.agents.reactive import LAYERS, ReactiveAgent
from hexquest.crdt import GCounter, GCounterMap, HallOfFame, merged
from hexquest.engine import legal_actions, new_game, observation
from hexquest import gametheory as GT
from hexquest import rulebook
from hexquest.learn.distributed import ParameterServer, worker_step
from hexquest.agents.features import FEATURE_NAMES
from hexquest.rules import REINFORCE, RulesConfig
from hexquest.runner import play_match
from hexquest.server import protocol as P
from hexquest.server.app import create_app
from hexquest.store import MatchStore, ReplicaReads

SMALL = RulesConfig(board_radius=4, rounds=6)


# ------------------------------------------------------------------ agent taxonomy

def test_every_agent_has_a_name_a_description_and_a_type():
    for spec in REGISTRY:
        assert spec in CATALOGUE and spec in DISPLAY_NAMES and spec in AGENT_TYPES
        assert AGENT_TYPES[spec]["type"] and AGENT_TYPES[spec]["architecture"]
    assert DISPLAY_NAMES["reactive"] == "Sentinel"
    assert "Critic" in AGENT_TYPES["learner"]["note"]          # the learning agent's components are named


# ------------------------------------------------------------------ subsumption agent

def test_sentinel_plays_full_legal_games_and_reports_its_layers():
    rec = play_match([make_agent("reactive", 1), make_agent("greedy", 2)], seed=3, cfg=SMALL,
                     time_budget=None, record_traces=True)
    assert sum(sum(f.values()) for f in rec.failures) == 0
    traces = [t for _, seat, t in rec.traces if seat == 0]
    assert traces and all(t["fired"] in LAYERS for t in traces)
    assert all(t["candidates"][0][3] >= c[3] for t in traces for c in t["candidates"])   # winner = top layer


def test_sentinel_defend_layer_subsumes_the_lower_layers():
    s = new_game(2, 1, SMALL)
    a = ReactiveAgent()
    a.reset({"seat": 0, "n_players": 2, "seed": 1})
    home = s.leader[0]
    enemy = s.board.nbrs[home][0]
    s.owner[enemy], s.garrison[enemy] = 1, 6                 # a big enemy stack next to my home hex
    s.garrison[home] = 2
    action = a.choose(observation(s, 0), 0, legal_actions(s, 0), None)
    assert action == (REINFORCE, home, home) and a.last_trace["fired"] == "defend"
    assert "expand" in a.last_trace["suppressed"] or "gather" in a.last_trace["suppressed"]


# ------------------------------------------------------------------ BDI agent

def test_tactician_commits_to_an_intention_and_reconsiders_when_attacked():
    a = AdaptiveAgent(seed=1)
    a.reset({"seat": 0, "n_players": 2, "seed": 1})
    s = new_game(2, 1)
    names = []
    for _ in range(COMMIT_TURNS + 2):
        a.observe(observation(s, 0), 0)
        a.adapt(observation(s, 0), 0)
        bdi = a.deliberate(observation(s, 0), 0)
        names.append(a.intention)
        assert bdi["architecture"].startswith("BDI") and bdi["desires"]
    assert names[0][1] == 1 and names[1][1] == 2                # the intention is kept (commitment)
    assert any(n[1] == 1 for n in names[1:])                     # ... but not forever
    hit = s.clone()
    hit.owner[[c for c in range(s.board.n) if s.owner[c] == 0][0]] = 1
    a.observe(observation(hit, 0), 0)
    a.adapt(observation(hit, 0), 0)
    bdi = a.deliberate(observation(hit, 0), 0)
    assert bdi["reconsidered"] == "world changed" and a.intention[0] in ("defend", "retaliate")


def test_tactician_decision_trace_carries_beliefs_desires_and_intention():
    rec = play_match([make_agent("adaptive", 1), make_agent("greedy", 2)], seed=5, cfg=SMALL,
                     time_budget=None, record_traces=True)
    t = next(t for _, seat, t in rec.traces if seat == 0)
    assert {"beliefs", "desires", "intention"} <= set(t["bdi"])


# ------------------------------------------------------------------ speech acts

def test_messages_carry_fipa_performatives():
    assert P.stamp({"type": "RESULT", "accepted": True})["performative"] == "agree"
    assert P.stamp({"type": "RESULT", "accepted": False})["performative"] == "refuse"
    assert P.stamp({"type": "STATE"})["performative"] == "inform"
    assert P.stamp({"type": "ERROR"})["performative"] == "failure"
    assert P.stamp({"type": "STATE", "performative": "x"})["performative"] == "x"     # idempotent


def test_decision_messages_name_the_agent_type():
    s = new_game(2, 1, SMALL)
    msg = P.decision_message(s, 0, "adaptive-0.1", "agent", "", 0.01, {}, None, 1, "adaptive")
    assert msg["architecture"].startswith("BDI") and msg["agent_type"]


# ------------------------------------------------------------------ exactly-once moves

def test_request_ids_are_durable_with_the_action_and_unique(tmp_path):
    store = MatchStore(str(tmp_path / "x.db"))
    s = new_game(2, 1, SMALL)
    store.create_match("m1", s, 1, [{}, {}])
    a = legal_actions(s, 0)[0]
    from hexquest.engine import apply_action
    after = s.clone()
    apply_action(after, a)
    store.log_action("m1", 1, after, 1, 1, 0, a, "human", request_id="req-1")
    assert store.applied_requests("m1") == {"req-1": 1}
    with pytest.raises(Exception):                            # a second copy of the same request is refused
        store.log_action("m1", 2, after, 2, 1, 1, a, "human", request_id="req-1")
    assert [r["seq"] for r in store.actions("m1")] == [1]     # ... and nothing of it was written


def test_a_restored_match_still_rejects_moves_it_already_applied(tmp_path):
    db = str(tmp_path / "s.db")
    app = create_app(agent_delay=0.0, db=db)
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "START", "player_count": 2, "rounds": 3, "board_radius": 4,
                      "seats": ["human", "agent:random"], "human_turn_seconds": 0})
        st = None
        while True:
            m = ws.receive_json()
            if m["type"] in ("STATE", "SNAPSHOT") and m["legal_actions"]:
                st = m
                break
        a = st["legal_actions"][0]
        ws.send_json({"type": "ACTION", "match_id": st["match_id"], "turn_id": st["turn_id"],
                      "expected_state_revision": st["state_revision"], "player_id": 0,
                      "action_type": a["action_type"], "source": a["source"], "target": a["target"],
                      "request_id": "move-once"})
        while True:
            m = ws.receive_json()
            if m["type"] == "RESULT" and m.get("request_id") == "move-once":
                assert m["accepted"] and m["performative"] == "agree"
                break
        match_id = st["match_id"]
    store = MatchStore(db)
    assert "move-once" in store.applied_requests(match_id)
    # a fresh server (another worker after failover) reloads the ids together with the match
    app2 = create_app(agent_delay=0.0, db=db)

    async def restore():
        m = app2.state.manager.restore(match_id)
        return None if m is None else set(m.seen_requests)

    with TestClient(app2) as client2:
        seen = client2.portal.call(restore)
    assert seen is not None and "move-once" in seen


# ------------------------------------------------------------------ CRDT

def _states():
    a, b, c = HallOfFame("w1"), HallOfFame("w2"), HallOfFame("w3")
    a.record(["Oracle", "Warlord"], ["Oracle"])
    b.record(["Oracle", "Heroes"], ["Heroes"])
    b.record(["Strategist", "Oracle"], ["Strategist", "Oracle"])
    c.record(["Warlord", "Sentinel"], ["Warlord"])
    return [a.state(), b.state(), c.state()]


def test_gcounter_merge_is_commutative_associative_and_idempotent():
    x, y, z = GCounter({"a": 3}), GCounter({"a": 1, "b": 2}), GCounter({"c": 5})
    m = lambda p, q: GCounter(p.to_dict()).merge(q)
    assert m(x, y) == m(y, x)
    assert m(m(x, y), z) == m(x, m(y, z))
    assert m(x, x) == x and m(x, y).value == 5
    with pytest.raises(ValueError):
        x.increment("a", -1)


def test_hall_of_fame_converges_whatever_the_merge_order():
    views = [merged(order).leaderboard() for order in itertools.permutations(_states())]
    assert all(v == views[0] for v in views)
    twice = merged(_states() + _states()).leaderboard()        # duplicated gossip changes nothing
    assert twice == views[0]
    top = {r["name"]: r for r in views[0]}
    assert top["Oracle"]["wins"] == 2 and top["Oracle"]["games"] == 3


def test_hall_of_fame_endpoint_counts_finished_matches(tmp_path):
    db = str(tmp_path / "h.db")
    app = create_app(agent_delay=0.0, db=db)
    with TestClient(app) as client:
        app.state.manager.hall.record(["Oracle", "Warlord"], ["Oracle"])
        MatchStore(db).save_crdt("hall_of_fame", "old-worker", HallOfFame("old-worker").state())
        body = client.get("/halloffame").json()
        assert body["leaders"][0]["name"] == "Oracle" and body["leaders"][0]["wins"] == 1
        assert "local" in body["replicas"]


# ------------------------------------------------------------------ rulebook RAG

def test_rulebook_answers_from_the_rules_and_cites_its_sources():
    r = rulebook.ask("How much does a claim cost?", use_llm=False)
    assert r["found"] and str(RulesConfig().claim_cost) in r["answer"] and r["sources"][0]["section"] == "Claim"
    r = rulebook.ask("who wins a tie", use_llm=False)
    assert r["found"] and "land" in r["answer"]


def test_rulebook_refuses_questions_it_cannot_ground():
    r = rulebook.ask("what is the capital of france", use_llm=False)
    assert not r["found"] and "does not cover" in r["answer"]
    assert len(rulebook.clean_question("x" * 1000 + "\x00")) == rulebook.MAX_QUESTION


def test_rulebook_quotes_the_configured_numbers():
    r = rulebook.ask("claim cost", cfg=RulesConfig(claim_cost=13), use_llm=False)
    assert "13 coins" in r["answer"]


# ------------------------------------------------------------------ game theory

def test_solution_concepts_on_known_games():
    rps = [[0.5, 0.0, 1.0], [1.0, 0.5, 0.0], [0.0, 1.0, 0.5]]            # rock, paper, scissors
    fp = GT.fictitious_play(rps, iters=30000)
    assert all(abs(p - 1 / 3) < 0.03 for p in fp["row_mix"])
    assert GT.pure_nash(rps) == [] and GT.iterated_dominance(rps) == [0, 1, 2]
    dom = [[0.5, 0.9, 0.8], [0.1, 0.5, 0.6], [0.2, 0.4, 0.5]]            # strategy 0 dominates
    assert GT.iterated_dominance(dom) == [0] and GT.pure_nash(dom) == [(0, 0)]


def test_payoff_matrix_is_constant_sum():
    M = GT.payoff_matrix(["random", "reactive"], games=2, cfg=SMALL)
    assert abs(M["win"][0][1] + M["win"][1][0] - 1.0) < 1e-9
    assert GT.analyse(M)["constant_sum"]


# ------------------------------------------------------------------ parameter-server training

def test_worker_gradient_and_parameter_server_update():
    w = [0.0] * len(FEATURE_NAMES)
    r = worker_step({"w": w, "version": 0, "games": 1, "seed": 7, "eps": 0.1, "lam": 0.5, "clip": 10.0,
                     "self_play": 1.0, "rules": {"board_radius": 4, "rounds": 4}})
    assert len(r["grad"]) == len(w) and r["n"] > 0
    frozen = [n == "score_margin" for n in FEATURE_NAMES]
    ps = ParameterServer(w, 0.1, frozen)
    ps.apply([r, r])
    assert ps.version == 1 and ps.w[FEATURE_NAMES.index("score_margin")] == 0.0
    assert any(x != 0.0 for x in ps.w)


# ------------------------------------------------------------------ read replica

def test_replica_reads_fall_back_to_the_primary_until_the_match_is_final(tmp_path):
    primary = MatchStore(str(tmp_path / "primary.db"))
    replica_path = str(tmp_path / "replica.db")
    MatchStore(replica_path)                                   # an (empty) standby
    reads = ReplicaReads(primary, replica_path)
    s = new_game(2, 1, SMALL)
    primary.create_match("m1", s, 1, [{}, {}])
    assert reads.get_match("m1")["id"] == "m1"                 # not on the replica yet: read your writes
    assert reads.counters["primary_reads"] == 1
    # the standby catches up and has the finished match: reads move there
    rep = MatchStore(replica_path)
    rep.create_match("m1", s, 1, [{}, {}])
    rep.finish_match("m1", s, "completed", [0, 0], [0, 1])
    assert reads.get_match("m1")["status"] == "finished"
    assert reads.counters["replica_reads"] == 1
    with pytest.raises(AttributeError):
        reads.log_action                                       # no writes through the read path
