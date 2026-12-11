"""Course-alignment features: agent architectures (BDI), the agent taxonomy, speech acts,
exactly-once moves across failover, the Hall of Fame CRDT, the rulebook RAG, the game-theory analysis,
parameter-server training and read-replica routing."""
import itertools
import json

import pytest
from fastapi.testclient import TestClient

from hexquest.agents import AGENT_TYPES, CATALOGUE, DISPLAY_NAMES, REGISTRY, make_agent
from hexquest.agents.adaptive import COMMIT_TURNS, AdaptiveAgent
from hexquest.crdt import GCounter, GCounterMap, HallOfFame, merged
from hexquest.engine import new_game
from hexquest import gametheory as GT
from hexquest import rulebook
from hexquest.learn.distributed import ParameterServer, worker_step
from hexquest.agents.features import FEATURE_NAMES
from hexquest.rules import RulesConfig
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
    assert set(REGISTRY) == {"random", "greedy", "planner", "adaptive", "learner"}
    assert "Critic" in AGENT_TYPES["learner"]["note"]          # the learning agent's components are named


# ------------------------------------------------------------------ CRDT

def _states():
    a, b, c = HallOfFame("w1"), HallOfFame("w2"), HallOfFame("w3")
    a.record(["Oracle", "Warlord"], ["Oracle"])
    b.record(["Oracle", "Heroes"], ["Heroes"])
    b.record(["Strategist", "Oracle"], ["Strategist", "Oracle"])
    c.record(["Warlord", "Tactician"], ["Warlord"])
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
    M = GT.payoff_matrix(["random", "greedy"], games=2, cfg=SMALL)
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
