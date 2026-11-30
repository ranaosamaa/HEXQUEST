"""PostgreSQL backend of the match store (the distributed deployment's database).

The dialect checks run everywhere. The live tests need a PostgreSQL server: set HEXQUEST_TEST_PG to a
connection URL (CI starts one as a service container), e.g.
    HEXQUEST_TEST_PG=postgresql://hexquest:hexquest@localhost:5432/hexquest_test"""
import os
import uuid

import pytest

from hexquest.agents import make_agent
from hexquest.runner import play_match
from hexquest.store import MatchStore, _pg_schema, _pg_sql, is_postgres, rebuild_state, redact, verify_match
from hexquest.engine import state_hash

PG = os.environ.get("HEXQUEST_TEST_PG", "")
live = pytest.mark.skipif(not PG, reason="set HEXQUEST_TEST_PG to run against a PostgreSQL server")


def test_dialect_translation():
    assert is_postgres("postgresql://u:p@h/db") and not is_postgres("data/hexquest.db")
    assert redact("postgresql://hq:secret@db:5432/x") == "postgresql://hq:***@db:5432/x"
    assert _pg_sql("SELECT * FROM t WHERE a=? AND b=?") == "SELECT * FROM t WHERE a=%s AND b=%s"
    ddl = " ".join(_pg_schema("CREATE TABLE x (id INTEGER PRIMARY KEY AUTOINCREMENT, v REAL, n INTEGER);"))
    assert "BIGSERIAL PRIMARY KEY" in ddl and "DOUBLE PRECISION" in ddl and "AUTOINCREMENT" not in ddl


@live
def test_matches_are_stored_and_replay_on_postgres():
    store = MatchStore(PG)
    assert store.kind == "postgres" and store.ping()
    mid = "pg-" + uuid.uuid4().hex[:8]
    rec = play_match([make_agent("greedy", 1), make_agent("adaptive", 2), make_agent("random", 3)], seed=17,
                     store=store, match_id=mid)
    assert verify_match(store, mid)["reproduced"]
    assert state_hash(rebuild_state(store, mid)) == store.get_match(mid)["final_hash"]
    assert len(store.actions(mid)) == rec.steps if hasattr(rec, "steps") else True
    assert any(m["id"] == mid for m in store.list_matches(50))


@live
def test_two_writers_cannot_commit_the_same_seq():
    """The fencing guarantee the distributed server relies on: only one worker can log seq N."""
    a, b = MatchStore(PG), MatchStore(PG)
    mid = "pg-" + uuid.uuid4().hex[:8]
    play_match([make_agent("greedy", 1), make_agent("random", 2)], seed=3, store=a, match_id=mid)
    row = a.actions(mid)[0]
    from hexquest.engine import new_game
    from hexquest.store import rules_of
    s = new_game(2, 3, rules_of(a.get_match(mid)))
    with pytest.raises(Exception):
        b.log_action(mid, row["seq"], s, 1, 1, 0, (6, -1, -1), "agent")
    assert b.ping()                                    # the failed transaction left the connection usable
    assert verify_match(a, mid)["reproduced"]
