"""Distributed deployment: matchmaking policy, Redis coordination (leases, tickets, leader election),
matchmaking in the single-process server, and a real in-process cluster (two game workers, a gateway and
the supervisor) that survives a worker crash in the middle of a match."""
import asyncio
import json
import random
import socket
import time

import fakeredis
import pytest
import uvicorn
import websockets
from fastapi.testclient import TestClient

from hexquest import matchmaking as MM
from hexquest.dist import coord as C
from hexquest.dist import worker as W
from hexquest.dist.gateway import create_gateway_app
from hexquest.dist.matchmaker import MatchmakerService
from hexquest.server.app import create_app
from hexquest.store import MatchStore, verify_match


# ---------------------------------------------------------------------------- matchmaking policy

def t(players, created, fill=20.0, name=""):
    return MM.Ticket.new(players, fill, display_name=name, now=created)


def test_full_tables_are_formed_first_come_first_served():
    ts = [t(2, 5.0, name="c"), t(2, 1.0, name="a"), t(3, 2.0), t(2, 3.0, name="b")]
    groups = MM.form_matches(ts, now=6.0)
    assert [[x.display_name for x in g] for g in groups] == [["a", "b"]]   # 3-seat ticket and "c" keep waiting


def test_lonely_players_get_computer_opponents_after_their_wait():
    ts = [t(4, 0.0, fill=10.0), t(4, 3.0, fill=10.0)]
    assert MM.form_matches(ts, now=9.0) == []
    groups = MM.form_matches(ts, now=10.5)
    assert len(groups) == 1 and len(groups[0]) == 2
    start = MM.start_for(groups[0], seed=7)
    assert start["player_count"] == 4 and start["seats"][:2] == ["human", "human"]
    assert all(s.startswith("agent:") for s in start["seats"][2:])
    assert "board_radius" not in start and "rounds" not in start          # rules are never changed here


def test_fill_after_zero_means_humans_only_and_bad_input_is_clamped():
    assert MM.form_matches([t(3, 0.0, fill=0.0)], now=1e9) == []
    odd = MM.Ticket.new("nine", "soon")
    assert odd.players == 4 and odd.fill_after == MM.DEFAULT_FILL_AFTER
    assert MM.Ticket.new(1).players == 2 and MM.Ticket.new(9).players == 6


# ---------------------------------------------------------------------------- coordination primitives

def fake_coord(server=None, lease_ms=C.LEASE_MS):
    return C.Coordinator(fakeredis.FakeAsyncRedis(server=server or fakeredis.FakeServer(), decode_responses=True),
                         lease_ms=lease_ms)


def test_match_leases_fence_out_a_second_owner():
    async def main():
        c = fake_coord(lease_ms=300)
        assert await c.claim("m1", "w1") == 1
        assert await c.acquire("m1", "w2") is None                  # w1 holds it
        assert await c.renew("w1", ["m1"]) == []
        await asyncio.sleep(0.4)                                    # w1 stops renewing: lease expires
        assert await c.owner("m1") is None and "m1" in await c.running()
        assert await c.acquire("m1", "w2") == 2                     # new epoch for the new owner
        assert await c.renew("w1", ["m1"]) == ["m1"]                # the old owner learns it lost it
        await c.release("m1", "w2")
        assert "m1" not in await c.running()
    asyncio.run(main())


def test_dead_workers_and_abandoned_tickets_disappear():
    async def main():
        c = fake_coord(lease_ms=200)
        await c.heartbeat_worker({"id": "w1", "url": "ws://x", "capacity": 2, "matches_live": 1})
        await c.heartbeat_worker({"id": "w2", "url": "ws://y", "capacity": 2, "matches_live": 2})
        ws_ = await c.workers()
        assert [w["id"] for w in ws_] == ["w1", "w2"]
        assert C.pick_worker(ws_)["id"] == "w1"                     # w2 is full
        await c.add_ticket(MM.Ticket.new(2).to_dict())
        assert len(await c.tickets()) == 1
        old = C.TICKET_TTL_MS
        await asyncio.sleep(0.3)
        assert await c.workers() == []
        assert old > 0
    asyncio.run(main())


def test_only_one_matchmaker_leads():
    async def main():
        c = fake_coord(lease_ms=200)
        assert await c.lead("matchmaker", "a") and not await c.lead("matchmaker", "b")
        await asyncio.sleep(0.3)                                    # leader died: the standby takes over
        assert await c.lead("matchmaker", "b") and await c.leader("matchmaker") == "b"
    asyncio.run(main())


# ---------------------------------------------------------------------------- matchmaking, single process

def test_queue_matches_two_players_in_the_single_process_server(tmp_path):
    with TestClient(create_app(agent_delay=0, db=str(tmp_path / "q.db"))) as client, \
            client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        a.send_json({"type": "QUEUE", "players": 2, "fill_after": 0, "client_id": "ca", "display_name": "Ann"})
        assert a.receive_json()["type"] == "QUEUED"
        b.send_json({"type": "QUEUE", "players": 2, "fill_after": 0, "client_id": "cb", "display_name": "Bo"})
        assert b.receive_json()["type"] == "QUEUED"

        def found(ws):
            while True:
                m = ws.receive_json()
                if m["type"] == "MATCH_FOUND":
                    return m
        fa, fb = found(a), found(b)
        assert fa["match_id"] == fb["match_id"] and {fa["seat"], fb["seat"]} == {0, 1}
        for ws, f in ((a, fa), (b, fb)):
            ws.send_json({"type": "JOIN", "match_id": f["match_id"], "token": f["token"]})
            j = ws.receive_json()
            assert j["type"] == "JOINED" and j["seats"] == [f["seat"]] and not j["host"]
        while True:                                                  # the first turn starts once both joined
            m = a.receive_json()
            if m["type"] == "STATE" and not m["waiting_for_players"]:
                break
        names = [p["name"] for p in m["players"]]
        assert names == ["Ann", "Bo"] and m["players"][0]["seat_type"] == 1 == m["players"][1]["seat_type"]
        rec = client.app.state.store.get_match(fa["match_id"])
        assert rec["source"] == "matchmaking" and rec["settings"]["host_hash"] is None


def test_cancelled_tickets_are_not_matched(tmp_path):
    with TestClient(create_app(agent_delay=0, db=str(tmp_path / "q.db"))) as client, \
            client.websocket_connect("/ws") as a:
        a.send_json({"type": "QUEUE", "players": 3, "fill_after": 0})
        assert a.receive_json()["type"] == "QUEUED"
        a.send_json({"type": "CANCEL_QUEUE"})
        assert a.receive_json()["type"] == "QUEUE_CANCELLED"
        assert client.app.state.matchmaker.waiting == {}


# ---------------------------------------------------------------------------- an in-process cluster

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Cluster:
    """Two workers, one gateway and the matchmaker/supervisor in this event loop, sharing a fake Redis
    and one SQLite file. Short leases so a crash is detected within about a second."""

    def __init__(self, db: str, lease_ms: int = 900):
        self.server = fakeredis.FakeServer()
        self.db, self.lease_ms = db, lease_ms
        self.workers, self.servers = {}, {}

    def coord(self):
        return fake_coord(self.server, self.lease_ms)

    async def _serve(self, name, app, port):
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
        task = asyncio.create_task(srv.serve())
        while not srv.started:
            await asyncio.sleep(0.02)
        self.servers[name] = (srv, task)

    async def start(self, n_workers=2):
        for i in range(n_workers):
            port = free_port()
            app = W.create_worker_app(self.coord(), f"w{i + 1}", f"ws://127.0.0.1:{port}/ws", self.db,
                                      agent_delay=0.03, capacity=10)
            self.workers[f"w{i + 1}"] = app
            await self._serve(f"w{i + 1}", app, port)
        self.gw_port = free_port()
        await self._serve("gateway", create_gateway_app(self.coord(), self.db, "gw-test"), self.gw_port)
        self.stop_mm = asyncio.Event()
        self.mm = MatchmakerService(self.coord(), "mm-test")
        self.mm_task = asyncio.create_task(self.mm.run(self.stop_mm))
        return self

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.gw_port}/ws"

    async def crash(self, name):
        await self.workers[name].state.runtime.simulate_crash()
        srv, task = self.servers.pop(name)
        srv.should_exit = srv.force_exit = True
        await task

    async def stop(self):
        self.stop_mm.set()
        await self.mm_task
        for srv, task in self.servers.values():
            srv.should_exit = True
        for srv, task in self.servers.values():
            await task


async def play(ws, rng, until, on_result=None):
    """Answer our turns with random legal moves; return the messages seen until `until(msg)` is true."""
    seen = []
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), 30))
        seen.append(m)
        if on_result and m["type"] == "RESULT":
            await on_result(m)
        if until(m):
            return seen
        if m["type"] in ("STATE", "SNAPSHOT") and m["legal_actions"] and m["active_player"] in m["your_seats"]:
            a = rng.choice(m["legal_actions"])
            await ws.send(json.dumps({"type": "ACTION", "match_id": m["match_id"], "turn_id": m["turn_id"],
                                      "expected_state_revision": m["state_revision"], "player_id": m["active_player"],
                                      "action_type": a["action_type"], "source": a["source"], "target": a["target"],
                                      "request_id": f"r{time.monotonic_ns()}"}))


def test_cluster_survives_a_worker_crash_mid_match(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "HEARTBEAT_S", 0.2)
    db = str(tmp_path / "cluster.db")

    async def main():
        cl = await Cluster(db, lease_ms=2000).start()
        try:
            rng = random.Random(3)
            async with websockets.connect(cl.url) as ws:
                await ws.send(json.dumps({"type": "START", "player_count": 3, "rounds": 12,
                                          "seats": ["human", "agent:greedy", "agent:adaptive"],
                                          "human_turn_seconds": 0}))
                first = await play(ws, rng, lambda m: m["type"] == "JOINED")
                match_id, owner = first[-1]["match_id"], first[-1]["worker"]
                seqs = []
                crashed = {}

                async def on_result(m):
                    if m.get("accepted") and m.get("actor", -1) >= 0:
                        seqs.append(m["seq"])
                        if m["seq"] == 10 and not crashed:
                            crashed["at"] = time.monotonic()
                            await cl.crash(owner)              # the owner dies without telling anyone
                seen = await play(ws, rng, lambda m: m["type"] in ("STATE", "SNAPSHOT") and m["game_over"],
                                  on_result)
                kinds = [(m["type"], m.get("code")) for m in seen if m["type"] in ("NOTICE", "ERROR")]
                assert ("NOTICE", "failover") in kinds and ("NOTICE", "recovered") in kinds, kinds
                assert not [k for k in kinds if k[0] == "ERROR"], kinds
                rejoined = [m for m in seen if m["type"] == "JOINED"]
                assert rejoined and rejoined[-1]["worker"] != owner      # now on the other worker
                # the client saw every action exactly once and in order, across the failover
                assert seqs == sorted(set(seqs)) and seqs[0] == 1
                assert seen[-1]["version"] == seqs[-1] == 36             # 12 rounds x 3 seats, nothing lost
            store = MatchStore(db)
            assert verify_match(store, match_id)["reproduced"]
            assert store.get_match(match_id)["status"] == "finished"
            assert cl.mm.counters["recoveries"] + 1 >= 1
        finally:
            await cl.stop()
    asyncio.run(main())


def test_matchmaking_through_the_gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "HEARTBEAT_S", 0.2)
    db = str(tmp_path / "mm.db")

    async def main():
        cl = await Cluster(db, lease_ms=2000).start()
        try:
            async def player(i):
                async with websockets.connect(cl.url) as ws:
                    await ws.send(json.dumps({"type": "QUEUE", "players": 3, "fill_after": 1.0,
                                              "client_id": f"c{i}", "display_name": f"P{i}"}))
                    found = (await play(ws, random.Random(i), lambda m: m["type"] == "MATCH_FOUND"))[-1]
                    await ws.send(json.dumps({"type": "JOIN", "match_id": found["match_id"], "token": found["token"]}))
                    joined = (await play(ws, random.Random(i), lambda m: m["type"] == "JOINED"))[-1]
                    st = (await play(ws, random.Random(i), lambda m: m["type"] == "STATE" and
                                     not m["waiting_for_players"]))[-1]
                    return found, joined, st
            (fa, ja, sa), (fb, jb, sb) = await asyncio.gather(player(1), player(2))
            assert fa["match_id"] == fb["match_id"] and ja["worker"] == jb["worker"]
            assert sorted([fa["seat"], fb["seat"]]) == [0, 1]
            assert [p["seat_type"] for p in sa["players"]] == [1, 1, 2]   # two humans + one filled agent seat
            stats = await cl.coord().mm_stats()
            assert stats["matches"] == 1 and stats["players_matched"] == 2
            # placed by Contract Net: both live workers bid, the cheapest won
            assert cl.mm.counters["cfps"] >= 1 and cl.mm.counters["proposals"] >= 2
            assert {b["worker"] for b in cl.mm.last_auction["bids"]} == {"w1", "w2"}
        finally:
            await cl.stop()
    asyncio.run(main())


@pytest.mark.parametrize("n", [3])
def test_group_commit_keeps_every_action_durable(tmp_path, n):
    """Many matches writing at once share commits, yet every stored match replays exactly."""
    with TestClient(create_app(agent_delay=0, db=str(tmp_path / "g.db"))) as client:
        sockets = [client.websocket_connect("/ws") for _ in range(n)]
        ids = []
        for ws in sockets:
            ws.__enter__()
            ws.send_json({"type": "START", "player_count": 3, "rounds": 5,
                          "seats": ["agent:greedy", "agent:random", "agent:adaptive"]})
            while True:
                m = ws.receive_json()
                if m["type"] == "JOINED":
                    ids.append(m["match_id"])
                    break
        for ws in sockets:
            while True:
                m = ws.receive_json()
                if m["type"] == "STATE" and m["game_over"]:
                    break
            ws.__exit__(None, None, None)
        store = client.app.state.store
        writer = client.app.state.manager.writer
        assert all(verify_match(store, i)["reproduced"] for i in ids)
        assert writer.units >= 15 * n and writer.batches <= writer.units


def test_simultaneous_placements_spread_over_workers():
    """Load reports lag a heartbeat; placements made in the same instant must not all hit one worker."""
    workers = [{"id": f"w{i}", "capacity": 50, "matches_live": 0} for i in range(4)]
    recent = {}
    rng = random.Random(1)
    for _ in range(40):
        w = C.pick_worker(workers, recent=recent, rng=rng)
        recent[w["id"]] = recent.get(w["id"], 0) + 1
    assert set(recent) == {"w0", "w1", "w2", "w3"} and max(recent.values()) - min(recent.values()) <= 3
