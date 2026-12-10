"""Match records, replay from the database, restart recovery, the training environment and agent fallbacks."""
import json
import random

import pytest

from hexquest.agents import make_agent
from hexquest.agents import model_io
from hexquest.agents.adaptive import AdaptiveAgent
from hexquest.agents.features import DEFAULT_WEIGHTS, FEATURE_NAMES
from hexquest.agents.learner import LearnerAgent
from hexquest.engine import (apply_action, legal_actions, new_game, observation, state_from_dict, state_hash,
                             state_to_dict)
from hexquest.env import N_ACTIONS, OBS_SIZE, HexQuestEnv, decode_action, encode_action
from hexquest.rules import RulesConfig
from hexquest.runner import play_match
from hexquest.store import MatchStore, rebuild_state, replay_frames, verify_match
from hexquest.tournament import run_tournament

EVENTS = RulesConfig(p_resource_shift=0.4, p_blocked_cells=0.3, p_dropout=0.05)


@pytest.fixture
def store(tmp_path):
    s = MatchStore(str(tmp_path / "m.db"))
    yield s
    s.close()


# ------------------------------------------------------------------ persistence and replay

def test_headless_match_is_saved_and_replays_from_its_log(store):
    agents = [make_agent(x, 3) for x in ("greedy", "adaptive", "random", "planner:rollouts=3")]
    rec = play_match(agents, seed=11, cfg=EVENTS, store=store, match_id="mA")
    m = store.get_match("mA")
    assert m["status"] == "finished" and m["final_scores"] == rec.scores and m["final_hash"] == rec.final_hash
    assert [s["agent_name"] for s in m["seats"]] == ["greedy", "adaptive", "random", "planner"]
    assert len(store.actions("mA")) == len(rec.actions)
    assert verify_match(store, "mA")["reproduced"]
    kinds = {e["kind"] for e in store.events("mA")}
    assert kinds & {"resource_shift", "blocked_cells"}              # events exercised and logged
    assert store.decisions("mA")                                       # decision traces kept


def test_tampered_log_is_detected(store):
    play_match([make_agent("greedy", 1), make_agent("random", 1)], seed=5, store=store, match_id="mT")
    store.db.execute("UPDATE actions SET action_type=6, src=-1, dst=-1 WHERE match_id='mT' AND seq=3")
    store.db.commit()
    assert not verify_match(store, "mT")["reproduced"]
    with pytest.raises(ValueError):
        rebuild_state(store, "mT", use_snapshot=False)


def test_snapshot_plus_log_equals_full_replay(store):
    play_match([make_agent("greedy", 2), make_agent("greedy", 3), make_agent("random", 4)], seed=8,
               cfg=EVENTS, store=store, match_id="mS")
    assert store.last_snapshot("mS")["seq"] > 0
    a, b = rebuild_state(store, "mS"), rebuild_state(store, "mS", use_snapshot=False)
    assert state_hash(a) == state_hash(b) == store.get_match("mS")["final_hash"]


def test_state_dict_roundtrip_keeps_the_dice_stream():
    s = new_game(3, 42, EVENTS)
    rng = random.Random(0)
    for _ in range(25):
        apply_action(s, rng.choice(legal_actions(s, s.current)))
    t = state_from_dict(json.loads(json.dumps(state_to_dict(s))), 3, 42, EVENTS)
    assert state_hash(t) == state_hash(s)
    for _ in range(40):                       # and it continues identically, dice included
        a = rng.choice(legal_actions(s, s.current))
        apply_action(s, a)
        apply_action(t, a)
    assert state_hash(t) == state_hash(s)


def test_tournament_can_save_every_game(tmp_path):
    db = str(tmp_path / "t.db")
    run_tournament(["greedy", "random"], 4, db=db)
    st = MatchStore(db)
    assert len(st.list_matches()) == 4 and all(verify_match(st, m["id"])["reproduced"] for m in st.list_matches())


def test_replay_frames_start_from_the_initial_position(store):
    rec = play_match([make_agent("random", 1), make_agent("random", 2)], seed=9, store=store, match_id="mF")
    frames = list(replay_frames(store, "mF"))
    assert frames[0][0] is None and len(frames) == len(rec.actions) + 1
    assert state_hash(frames[-1][2]) == rec.final_hash and all(f[4] for f in frames)


def test_round_one_dropout_of_seat_zero_starts_with_an_active_seat():
    cfg = RulesConfig(p_dropout=1.0)
    for seed in range(200):
        s = new_game(3, seed, cfg)
        assert s.active[s.current]
        assert legal_actions(s, s.current)


# ------------------------------------------------------------------ training environment

def test_env_matches_the_engine_for_the_same_seed_and_actions():
    env = HexQuestEnv(n_players=3, rules=EVENTS)
    env.reset(seed=21)
    s = new_game(3, 21, EVENTS)
    rng = random.Random(4)
    while not env.done:
        obs, reward, term, trunc, info = env.last()
        legal = [i for i, m in enumerate(obs["action_mask"]) if m]
        idx = rng.choice(legal)
        engine_action = decode_action(s, s.current, idx)
        assert engine_action in legal_actions(s, s.current)
        env.step(idx)
        apply_action(s, engine_action)
        assert state_hash(env.state) == state_hash(s)              # parity, every step
    assert sum(1 for v in env.terminations.values() if v) == 3


def test_env_observation_is_fixed_size_and_hides_hidden_information():
    env = HexQuestEnv(n_players=2, rules=RulesConfig(board_radius=4))
    env.reset(seed=1)
    o = env.observe("player_0")
    assert len(o["observation"]) == OBS_SIZE and len(o["action_mask"]) == N_ACTIONS
    env2 = HexQuestEnv(n_players=2, rules=RulesConfig(board_radius=4))
    env2.reset(seed=1)
    env2.state.rng ^= 0xFFFF                       # different future dice...
    env2.state.schedule = {}                       # ...and no future events
    assert env2.observe("player_0") == o           # ...cannot be seen in the observation


def test_env_with_fixed_opponents_only_asks_the_learning_seat():
    env = HexQuestEnv(n_players=3, opponents={1: make_agent("greedy", 1), 2: make_agent("random", 2)})
    env.reset(seed=3)
    rng = random.Random(0)
    steps = 0
    while not env.done:
        assert env.agent_selection == "player_0"
        obs = env.observe("player_0")
        env.step(rng.choice([i for i, m in enumerate(obs["action_mask"]) if m]))
        steps += 1
    assert steps == env.rules.rounds
    r = env.rewards
    assert set(r) == {"player_0", "player_1", "player_2"} and any(v != 0 for v in r.values())


def test_action_encoding_roundtrips():
    s = new_game(2, 5)
    for a in legal_actions(s, 0):
        assert decode_action(s, 0, encode_action(a))[0] == a[0]


# ------------------------------------------------------------------ adaptive agent

def test_adaptive_reacts_to_being_attacked():
    a = AdaptiveAgent(seed=1)
    a.reset({"seat": 0, "n_players": 2, "seed": 1})
    s = new_game(2, 1)
    a.observe(observation(s, 0), 0)
    hit = s.clone()
    my_cells = [c for c in range(s.board.n) if s.owner[c] == 0]
    hit.owner[my_cells[0]] = 1                               # opponent captured one of my cells
    a.observe(observation(hit, 0), 0)
    a.adapt(observation(hit, 0), 0)
    assert a.profile["threat"] > 0 and a.profile["main_attacker"] == 1
    i = FEATURE_NAMES.index("garrison")
    assert a.weights[i] > DEFAULT_WEIGHTS[i]                 # defends more after an attack


def test_adaptive_resets_between_matches():
    a = AdaptiveAgent(seed=1)
    play_match([a, make_agent("greedy", 2)], seed=4)
    assert a.profile
    a.reset({"seat": 0, "n_players": 2, "seed": 9})
    assert a.profile == {} and a.prev is None and a.weights == a.base_weights


# ------------------------------------------------------------------ learner model failure handling

def test_corrupt_model_file_falls_back_to_greedy_and_is_flagged(tmp_path, monkeypatch):
    path = tmp_path / "bad.json"
    model_io.save_model(path, [1.0] * len(FEATURE_NAMES))
    doc = json.loads(path.read_text())
    doc["weights"][0] = 99.0                                  # edited without updating model_id
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        model_io.load_model(path)
    monkeypatch.setattr(model_io, "REPO_MODEL", tmp_path / "missing.json")   # only the bad file exists
    monkeypatch.delenv("HEXQUEST_MODEL", raising=False)
    monkeypatch.chdir(tmp_path)
    w, mid = model_io.resolve_model(str(path))
    assert mid == "fallback-greedy" and w == DEFAULT_WEIGHTS
    assert LearnerAgent(1, path=str(path)).version == "fallback-greedy"


def test_learner_falls_back_to_greedy_when_a_decision_fails(monkeypatch):
    agent = LearnerAgent(1, weights=DEFAULT_WEIGHTS)
    s = new_game(2, 3)
    monkeypatch.setattr("hexquest.agents.greedy.GreedyAgent.action_bias",
                        lambda self, o, seat, a: (_ for _ in ()).throw(RuntimeError("boom"))
                        if isinstance(self, LearnerAgent) else 0.0)
    action = agent.choose(observation(s, 0), 0, legal_actions(s, 0), None)
    assert action in legal_actions(s, 0)
    assert agent.last_trace["fallback"] == "RuntimeError" and agent.fallbacks == 1


def test_tournament_saves_a_complete_results_folder(tmp_path):
    from hexquest.rules import RulesConfig
    from hexquest.tournament import FORMAT, run_tournament, save_results, summarise
    specs, games, cfg, rows = ["greedy", "random"], 4, RulesConfig(), []
    stat = run_tournament(specs, games, cfg=cfg, rows=rows)
    out = save_results(tmp_path / "run", summarise(stat, specs, games), rows, specs, games, cfg, {"seed": 0})
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["format"] == FORMAT and len(data["games"]) == games
    assert data["head_to_head"]["greedy"]["random"] + data["head_to_head"]["random"]["greedy"] == 1.0
    # every game has each agent once: the long CSV has one row per agent per game
    lines = (out / "games.csv").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 + games * len(specs)
    assert (out / "summary.csv").exists() and "## Head to head" in (out / "report.md").read_text(encoding="utf-8")
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        return
    from hexquest.tournament_charts import CHARTS, make_charts
    assert sorted(make_charts(out)) == sorted(f for f, _ in CHARTS)
    assert "## Charts" in (out / "report.md").read_text(encoding="utf-8")
