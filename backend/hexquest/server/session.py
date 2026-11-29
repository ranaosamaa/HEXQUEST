"""
Server-owned matches (proposal sections 9, 11 and 14).

A Match lives on the server, independent of any WebSocket: connections attach to it and detach from
it, and the match keeps running when they drop. One asyncio task (the driver) plays the match turn by
turn; it is the ONLY code that changes game state.

Seats
    Every seat is "human" or "agent". A human seat is owned by a secret seat token handed out in JOINED;
    whoever presents the token (the same client after a reconnect, or another client) controls it.
    The agent object of a seat is kept when a human takes it over, so it keeps its per-match memory
    and can resume after a handback.

Turn handling (driver)
    agent seat                       -> the agent decides (in a worker thread, with a time budget)
    human seat, connected            -> wait for ACTION until the human deadline; on expiry apply Pass
    human seat, disconnected         -> lobby policy: "autopilot" (default Greedy) plays until the human
                                        returns, or "pass" (wait a grace period, then Pass)
    too many missed turns            -> autopilot takes over ("autopilot" policy) or the seat drops out
Seat changes (SEAT_REQUEST) are accepted only at a turn boundary: never for a seat whose agent is
computing right now. Every request is logged with its result.

Durability: an action is written to the database BEFORE it is broadcast. If the write fails the match
stops (fails closed) instead of losing history. A restarted server rebuilds running matches from the
last snapshot plus the action log the first time someone JOINs them.
"""
import asyncio
import hashlib
import logging
import secrets
import time
import uuid
from typing import Awaitable, Callable, Dict, List, Optional

from ..agents import make_agent
from ..agents.greedy import GreedyAgent
from ..engine import (apply_action, drop_player, events_for_round, new_game, observation, legal_actions,
                      scores, winners)
from ..rules import ATTACK, DROP, PASS, RulesConfig
from ..runner import PASS_ACTION, request_action
from ..store import MatchStore, rebuild_state
from . import protocol as P

log = logging.getLogger("hexquest.server")

DEFAULT_AGENTS = ["planner", "greedy", "random", "greedy", "random"]
AGENT_TIME_BUDGET = 5.0
MAX_AGENT_FAILURES = 5
POLICIES = ("autopilot", "pass")

Send = Callable[[dict], Awaitable[None]]


class PersistenceError(RuntimeError):
    pass


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:24]


class Conn:
    """One WebSocket connection. It may control some seats of one match, or only watch."""

    def __init__(self, send: Send, client_id: str = "", display_name: str = ""):
        self.id = uuid.uuid4().hex[:8]
        self._send = send
        self.client_id = client_id
        self.display_name = display_name
        self.match: Optional["Match"] = None
        self.token: Optional[str] = None
        self.alive = True

    async def push(self, msg: dict) -> None:
        if not self.alive:
            return
        try:
            await self._send(msg)
        except Exception:                 # socket already closed: the match must not care
            self.alive = False


class Seat:
    def __init__(self, kind: str, name: str, agent=None, spec: str = ""):
        self.kind = kind                  # "human" | "agent"
        self.name = name
        self.agent = agent                # kept across takeover so it can resume with its memory
        self.spec = spec
        self.token_hash: Optional[str] = None   # owner of a human seat (None = open seat)
        self.client_id = ""
        self.autopilot = None
        self.autopilot_on = False         # engaged after too many missed turns
        self.missed = 0
        self.failures = 0

    def controller_id(self) -> str:
        if self.kind == "agent" and self.agent is not None:
            return self.agent.label
        return f"user:{self.client_id[:12]}" if self.client_id else "user:anonymous"

    def model_version(self) -> str:
        return getattr(self.agent, "model_version", "") if (self.kind == "agent" and self.agent) else ""


ATTACK_PAUSE_FACTOR = 1.0     # extra pause after an attack, as a multiple of the agent delay


class Match:
    def __init__(self, manager: "MatchManager", match_id: str, state, seed: int, seats: List[Seat],
                 settings: dict, store: Optional[MatchStore], agent_delay: float):
        self.manager = manager
        self.match_id = match_id
        self.state = state
        self.seed = seed
        self.seats = seats
        self.settings = settings
        self.store = store
        self.agent_delay = agent_delay
        self.last_was_attack = False          # the previous turn was a fight (clients show dice / captions)
        self.conns: List[Conn] = []
        self.tokens: Dict[str, str] = {}      # token hash -> display name
        self.host_hash: Optional[str] = settings.get("host_hash")
        self.seq = 0
        self.event_id = 0
        self.task: Optional[asyncio.Task] = None
        self.waiting = None                   # (seat, future) while waiting for a human / reconnect
        self.thinking: Optional[int] = None   # seat whose agent is computing right now
        self.mode = ""                        # how the current turn is being played
        self.turn_deadline: Optional[float] = None
        self.seen_requests = set()
        self.status = "running"

        self.policy = settings.get("disconnect_policy", "autopilot")
        self.human_turn_seconds = float(settings.get("human_turn_seconds", 0) or 0)
        self.max_missed = int(settings.get("max_missed_turns", 3) or 3)
        self.grace = float(settings.get("disconnect_grace", 20.0))
        self.assistance = bool(settings.get("assistance", False))
        self.autopilot_spec = settings.get("autopilot", "greedy")
        for i, st in enumerate(self.seats):
            if st.kind == "human":
                st.autopilot = self._new_agent(self.autopilot_spec, i)

    # ------------------------------------------------------------------ helpers

    def _new_agent(self, spec: str, seat: int):
        agent = make_agent(spec, self.seed)
        agent.reset({"seat": seat, "n_players": self.state.n, "seed": self.seed})
        return agent

    @property
    def names(self) -> List[str]:
        return [st.name for st in self.seats]

    def is_host(self, conn: Conn) -> bool:
        return conn.token is not None and _hash_token(conn.token) == self.host_hash

    def seats_of(self, conn: Conn) -> List[int]:
        if conn.token is None:
            return []
        h = _hash_token(conn.token)
        return [i for i, st in enumerate(self.seats) if st.kind == "human" and st.token_hash == h]

    def is_connected(self, seat: int) -> bool:
        h = self.seats[seat].token_hash
        return h is not None and any(c.alive and c.token and _hash_token(c.token) == h for c in self.conns)

    def seat_infos(self) -> List[dict]:
        out = []
        for i, st in enumerate(self.seats):
            out.append({
                "name": st.name, "seat_type": P.SEAT_HUMAN if st.kind == "human" else P.SEAT_AGENT,
                "controller_type": ("autopilot" if st.kind == "human" and (st.autopilot_on or (
                    not self.is_connected(i) and self.policy == "autopilot")) else st.kind),
                "controller_id": st.controller_id(), "agent_spec": st.spec if st.kind == "agent" else "",
                "model_version": st.model_version(), "connected": st.kind == "agent" or self.is_connected(i),
                "missed_turns": st.missed,
            })
        return out

    def _seat_row(self, seat: int) -> dict:
        st = self.seats[seat]
        agent = st.agent if st.kind == "agent" else None
        return {"controller_type": st.kind, "controller_id": st.controller_id(),
                "agent_name": agent.name if agent else "", "agent_version": str(agent.version) if agent else "",
                "model_version": st.model_version(), "assistance": self.assistance and st.kind == "human"}

    def _persist(self, fn, *args, **kw):
        if self.store is None:
            return
        try:
            fn(*args, **kw)
        except Exception as e:            # fail closed: never acknowledge what is not durable
            raise PersistenceError(str(e)) from e

    # ------------------------------------------------------------------ messaging

    def _state_for(self, conn: Conn, kind: str = "STATE") -> dict:
        s = self.state
        mine = self.seats_of(conn)
        acting = self.mode == "human" and not s.done and s.current in mine
        suggestion = None
        if acting and self.assistance:
            try:
                g = GreedyAgent(self.seed)
                suggestion = g.choose(observation(s, s.current), s.current, legal_actions(s, s.current), None)
            except Exception:
                suggestion = None
        remaining = (self.turn_deadline - time.monotonic()) if (self.turn_deadline and self.mode == "human") else 0.0
        return P.state_message(s, self.match_id, self.seat_infos(), mine, acting, remaining,
                               self.human_turn_seconds, self.seq, self.assistance, suggestion, kind)

    async def send_state(self, conn: Conn, kind: str = "STATE") -> None:
        await conn.push(self._state_for(conn, kind))

    async def broadcast_state(self) -> None:
        for c in list(self.conns):
            await self.send_state(c)

    async def broadcast(self, msg: dict) -> None:
        for c in list(self.conns):
            await c.push(msg)

    def wake(self) -> None:
        if self.waiting and not self.waiting[1].done():
            self.waiting[1].set_result(None)

    # ------------------------------------------------------------------ connections

    def issue_token(self, display_name: str) -> str:
        token = secrets.token_urlsafe(18)
        self.tokens[_hash_token(token)] = display_name
        self._save_tokens()
        return token

    def _save_tokens(self) -> None:
        self.settings["token_hashes"] = sorted(self.tokens)
        self.settings["seat_owners"] = [st.token_hash for st in self.seats]
        self.settings["seat_names"] = [st.name for st in self.seats]
        if self.store is not None:
            try:
                self.store.update_settings(self.match_id, self.settings)
            except Exception:
                log.exception("could not save seat tokens")

    async def attach(self, conn: Conn, token: Optional[str] = None, seat: Optional[int] = None,
                     reason: str = "join") -> Optional[str]:
        """Attach a connection. Returns an error code, or None on success."""
        if token:
            if _hash_token(token) not in self.tokens:
                return "bad_token"
            conn.token = token
        else:
            conn.token = self.issue_token(conn.display_name)
            if seat is not None and seat >= 0:
                if not 0 <= seat < len(self.seats):
                    return "bad_seat"
                st = self.seats[seat]
                if st.kind != "human" or st.token_hash is not None:
                    return "seat_taken"
                st.token_hash = _hash_token(conn.token)
                st.client_id = conn.client_id
                if conn.display_name:
                    st.name = conn.display_name
                self._save_tokens()
                if self.store is not None:
                    self._persist(self.store.update_seat, self.match_id, seat, self._seat_row(seat))
        if conn.match is not None and conn.match is not self:
            await conn.match.detach(conn)
        conn.match = self
        if conn not in self.conns:
            self.conns.append(conn)

        mine = self.seats_of(conn)
        await conn.push({"type": "JOINED", "match_id": self.match_id, "token": conn.token, "seats": mine,
                         "host": self.is_host(conn), "spectator": not mine, "event_seq": self.seq,
                         "player_count": self.state.n})
        await self.send_state(conn, "SNAPSHOT")
        for s_ in mine:
            await self._seat_changed(s_, "absent", "human", reason, notify=True)
        if mine and self.waiting and self.waiting[0] in mine:
            self.wake()                    # a disconnected seat's turn is waiting: resume with the human
        return None

    async def detach(self, conn: Conn) -> None:
        mine = self.seats_of(conn)
        if conn in self.conns:
            self.conns.remove(conn)
        conn.match = None
        for s_ in mine:
            if not self.is_connected(s_):
                new = "autopilot" if self.policy == "autopilot" else "absent"
                await self._seat_changed(s_, "human", new, "disconnect", notify=True)
        if self.waiting and self.waiting[0] in mine:
            self.wake()

    async def _seat_changed(self, seat: int, previous: str, new: str, reason: str, notify: bool = True,
                            request_id: str = "") -> None:
        st = self.seats[seat]
        if self.store is not None:
            try:
                self.store.log_seat_change(self.match_id, seat, previous, new, st.controller_id(),
                                           P.turn_id(self.state), reason, True)
            except Exception:
                log.exception("could not log seat change")
        if notify:
            await self.broadcast(P.seat_update_message(
                self.match_id, seat, previous, new, st.controller_id(), st.spec if st.kind == "agent" else "",
                st.model_version(), P.turn_id(self.state), reason, True, "", request_id))

    # ------------------------------------------------------------------ the driver

    def start(self) -> None:
        self.task = asyncio.get_running_loop().create_task(self.run())

    def _mode_for(self, seat: int) -> str:
        st = self.seats[seat]
        if st.kind == "agent":
            return "agent"
        if st.autopilot_on:
            return "autopilot"
        if self.is_connected(seat):
            return "human"
        return "autopilot" if self.policy == "autopilot" else "absent"

    async def run(self) -> None:
        try:
            while not self.state.done:
                seat = self.state.current
                self.mode = self._mode_for(seat)
                self.turn_deadline = (time.monotonic() + self.human_turn_seconds
                                      if self.mode == "human" and self.human_turn_seconds > 0 else None)
                await self.broadcast_state()
                if self.mode == "agent":
                    await self._agent_turn(seat, self.seats[seat].agent, "agent")
                elif self.mode == "autopilot":
                    await self._agent_turn(seat, self.seats[seat].autopilot, "autopilot")
                elif self.mode == "human":
                    await self._human_turn(seat)
                else:
                    await self._absent_turn(seat)
            self.mode = ""
            self._finish("completed")
            await self.broadcast_state()
        except asyncio.CancelledError:
            raise
        except PersistenceError as e:
            log.error("match %s paused: persistence failure: %s", self.match_id, e)
            self.status = "paused"
            await self.broadcast(P.error_message(
                "The server could not save the last action, so the match is paused. No move was lost.",
                "persistence_failure"))
        except Exception:
            log.exception("match %s crashed", self.match_id)
            self.status = "error"
            await self.broadcast(P.error_message("The match stopped because of a server error.", "server_error"))

    def _finish(self, termination: str) -> None:
        self.status = "finished" if termination == "completed" else termination
        if self.store is not None:
            try:
                s = self.state
                self.store.finish_match(self.match_id, s, termination, scores(s), winners(s))
            except Exception:
                log.exception("could not finish match record")
        self.manager.finished(self)

    async def _wait(self, seat: int, timeout: Optional[float]):
        fut = asyncio.get_running_loop().create_future()
        self.waiting = (seat, fut)
        try:
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, max(0.0, timeout))
        except asyncio.TimeoutError:
            return "timeout"
        finally:
            self.waiting = None

    async def _human_turn(self, seat: int) -> None:
        timeout = (self.turn_deadline - time.monotonic()) if self.turn_deadline else None
        res = await self._wait(seat, timeout)
        if res is None:
            return                        # woken: disconnect, seat change or resume -> re-evaluate
        if res == "timeout":
            await self._missed_turn(seat, "timeout")
            return
        action, request_id = res
        self.seats[seat].missed = 0
        await self._apply(seat, action, "human", request_id=request_id)

    async def _absent_turn(self, seat: int) -> None:
        res = await self._wait(seat, self.grace)
        if res == "timeout":
            await self._missed_turn(seat, "disconnected")

    async def _missed_turn(self, seat: int, reason: str) -> None:
        st = self.seats[seat]
        st.missed += 1
        why = "ran out of time" if reason == "timeout" else "is away"
        await self._apply(seat, PASS_ACTION, "human", failure=reason, summary=f"{st.name} {why} - turn passed")
        if st.missed >= self.max_missed and self.state.active[seat] and not self.state.done:
            if self.policy == "autopilot":
                st.autopilot_on = True
                await self._seat_changed(seat, "human", "autopilot", f"{reason}_autopilot")
            else:
                await self._drop(seat, f"{reason}_dropout")
                await self._seat_changed(seat, "human", "empty", "dropout")

    async def _agent_turn(self, seat: int, agent, actor_type: str) -> None:
        if self.agent_delay:
            # A short "thinking" pause so agent turns read naturally; a little longer after a fight so the
            # clients' dice and captions finish before the next move lands.
            extra = ATTACK_PAUSE_FACTOR * self.agent_delay if self.last_was_attack else 0.0
            await asyncio.sleep(self.agent_delay + extra)
        if self._mode_for(seat) != actor_type:     # a seat change landed during the pause
            return
        self.thinking = seat
        try:
            loop = asyncio.get_running_loop()
            # Agents may be CPU-heavy (Planner): keep the event loop responsive.
            action, failure, latency, trace = await loop.run_in_executor(
                None, request_action, agent, self.state, seat, AGENT_TIME_BUDGET)
        finally:
            self.thinking = None
        await self._apply(seat, action, actor_type, agent=agent, failure=failure, latency=latency, trace=trace)
        st = self.seats[seat]
        if failure and actor_type == "agent":
            st.failures += 1
            if st.failures >= MAX_AGENT_FAILURES and self.state.active[seat] and not self.state.done:
                await self._drop(seat, "max_failures")
                await self.broadcast(P.result_message(seat, PASS, True, f"{st.name} was removed (too many failures)",
                                                      actor_type="system", seq=self.seq))

    async def _apply(self, seat: int, action: tuple, actor_type: str, agent=None, failure: Optional[str] = None,
                     latency: float = 0.0, trace: Optional[dict] = None, request_id: str = "",
                     summary: Optional[str] = None) -> None:
        before = self.state
        turn, rnd, active_before = P.turn_id(before), before.round, before.active[:]
        after = before.clone()
        info = apply_action(after, action)
        seq = self.seq + 1
        st = self.seats[seat]
        controller = agent.label if agent is not None else st.controller_id()
        model = getattr(agent, "model_version", "") if agent is not None else ""
        new_round = after.round != rnd and not after.done
        events = events_for_round(after, after.round, active_before) if new_round else []
        if self.store is not None:
            self._persist(self.store.log_action, self.match_id, seq, after, turn, rnd, seat, action, actor_type,
                          controller, model, failure, info, latency, trace or None)
            for ev in events:
                self._persist(self.store.log_event, self.match_id, seq, after.round, ev["kind"], ev)
            if new_round:
                self._persist(self.store.snapshot, self.match_id, seq, after)
        # durable -> now it is the authoritative state and may be announced
        self.state, self.seq = after, seq
        self.last_was_attack = action[0] == ATTACK
        self.manager.counters["actions"] += 1
        res = P.result_for_action(before, st.name, action, info, self.names, actor_type, seq, request_id)
        if summary:
            res["summary"] = summary
        elif failure and actor_type != "human":
            res["summary"] = f"{st.name} failed to decide ({failure}) - turn passed"
        await self.broadcast(res)
        for ev in events:
            self.event_id += 1
            await self.broadcast(P.event_message(after, ev, self.event_id, self.names))
        if agent is not None:
            await self.broadcast(P.decision_message(before, seat, controller, actor_type, model, latency,
                                                    trace or {}, failure, seq))

    async def _drop(self, seat: int, reason: str) -> None:
        after = self.state.clone()
        drop_player(after, seat)
        seq = self.seq + 1
        if self.store is not None:
            self._persist(self.store.log_action, self.match_id, seq, after, P.turn_id(after), after.round, seat,
                          (DROP, -1, -1), "system", "", "", reason)
        self.state, self.seq = after, seq

    # ------------------------------------------------------------------ client requests

    async def handle_action(self, conn: Conn, msg: dict) -> None:
        s = self.state
        mine = self.seats_of(conn)
        rid = str(msg.get("request_id") or "")
        pid = msg.get("player_id") if isinstance(msg.get("player_id"), int) else -1
        reject, action = None, None
        if s.done:
            reject = "match_over"
        elif rid and rid in self.seen_requests:
            reject = "duplicate_request"
        elif msg.get("turn_id") != P.turn_id(s) or msg.get("expected_state_revision") != P.turn_id(s):
            reject = "stale_request"
        elif (pid not in mine or s.current != pid
              or not self.waiting or self.waiting[0] != s.current or self.mode != "human"):
            reject = "not_your_turn"
        elif self.waiting[1].done():
            reject = "turn_closed"            # an action for this turn was just accepted, or time ran out
        else:
            action = P.parse_action(msg, s)
            if action is None or action not in legal_actions(s, s.current):
                reject = "illegal_action"

        if reject:
            if self.store is not None:
                try:
                    self.store.log_rejection(self.match_id, P.turn_id(s), pid, rid, reject, msg)
                except Exception:
                    log.exception("could not log rejection")
            atype = msg.get("action_type") if isinstance(msg.get("action_type"), int) else PASS
            await conn.push(P.result_message(pid, atype, False,
                                             "Rejected: " + reject.replace("_", " "), reject, request_id=rid))
            await self.send_state(conn)          # resync the client with the authoritative state
            return
        if rid:
            self.seen_requests.add(rid)
        self.waiting[1].set_result((action, rid))

    async def handle_seat_request(self, conn: Conn, msg: dict) -> None:
        s = self.state
        rid = str(msg.get("request_id") or "")
        change = str(msg.get("change", "")).lower()
        try:
            seat = int(msg.get("seat", -1))
        except (TypeError, ValueError):
            seat = -1
        err, reason, previous, new = None, change, "", ""
        my_hash = _hash_token(conn.token) if conn.token else None

        if s.done:
            err = "match_over"
        elif change == "spectate":
            for own in self.seats_of(conn):
                await self._handback(own, conn, "spectate", rid)
            await self.broadcast_state()
            return
        elif not 0 <= seat < len(self.seats):
            err = "bad_seat"
        elif not s.active[seat]:
            err = "seat_inactive"
        elif self.thinking == seat:
            err = "mid_turn"                      # a seat never has two controllers in one turn
        else:
            st = self.seats[seat]
            if change == "takeover":
                if st.kind == "agent":
                    if not self.is_host(conn) and self.settings.get("takeover", "host") != "anyone":
                        err = "not_authorised"
                    else:
                        previous, new = "agent", "human"
                        st.kind, st.token_hash, st.client_id = "human", my_hash, conn.client_id
                        st.autopilot_on, st.missed = False, 0
                        if st.autopilot is None:
                            st.autopilot = self._new_agent(self.autopilot_spec, seat)
                elif st.token_hash == my_hash and st.autopilot_on:
                    previous, new, reason = "autopilot", "human", "resume"
                    st.autopilot_on, st.missed = False, 0
                elif st.kind == "human" and st.token_hash is None:
                    previous, new, reason = "open", "human", "join"
                    st.token_hash, st.client_id = my_hash, conn.client_id
                else:
                    err = "seat_taken"
            elif change == "handback":
                if st.kind != "human":
                    err = "seat_not_human"
                elif st.token_hash != my_hash and not self.is_host(conn):
                    err = "not_seat_owner"
                else:
                    await self._handback(seat, conn, "handback", rid)
                    await self.broadcast_state()
                    return
            else:
                err = "unknown_change"

        if err:
            if self.store is not None and 0 <= seat < len(self.seats):
                try:
                    self.store.log_seat_change(self.match_id, seat, "", change, "", P.turn_id(s), err, False)
                except Exception:
                    log.exception("could not log seat request")
            await conn.push(P.seat_update_message(self.match_id, seat, "", change, "", "", "", P.turn_id(s),
                                                  change, False, err, rid))
            return
        self._save_tokens()
        if self.store is not None:
            self._persist(self.store.update_seat, self.match_id, seat, self._seat_row(seat))
        await self._seat_changed(seat, previous, new, reason, request_id=rid)
        if self.waiting and self.waiting[0] == seat:
            self.wake()
        await self.broadcast_state()

    async def _handback(self, seat: int, conn: Conn, reason: str, rid: str) -> None:
        st = self.seats[seat]
        st.kind, st.token_hash, st.autopilot_on, st.missed = "agent", None, False, 0
        if st.agent is None:                       # originally a human seat: the autopilot spec takes it
            st.agent, st.spec = self._new_agent(self.autopilot_spec, seat), self.autopilot_spec
        self._save_tokens()
        if self.store is not None:
            self._persist(self.store.update_seat, self.match_id, seat, self._seat_row(seat))
        await self._seat_changed(seat, "human", "agent", reason, request_id=rid)
        if self.waiting and self.waiting[0] == seat:
            self.wake()

    async def cancel(self, termination: str = "abandoned") -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        if self.status == "running":
            self._finish(termination)


# ---------------------------------------------------------------------------- registry

def _seat_name(kind: str, spec: str, index: int, display_name: str, host: bool) -> str:
    if kind == "human":
        return display_name or ("You" if host else f"Hero {index + 1}")
    return f"{spec.partition(':')[0].title()} {index}"


def parse_seats(start: dict, n: int) -> List[tuple]:
    """[(kind, spec), ...] from START. New form: seats=["human", "agent:planner", "human", ...].
    Legacy form (agents list): seat 0 is the human host, the rest are agents."""
    raw = [str(x) for x in (start.get("seats") or []) if x]
    if raw:
        out = []
        for i in range(n):
            entry = raw[i] if i < len(raw) else "agent:" + DEFAULT_AGENTS[(i - 1) % len(DEFAULT_AGENTS)]
            if entry.startswith("agent:"):
                out.append(("agent", entry[6:] or "greedy"))
            elif entry in ("human", "open"):
                out.append(("human", ""))
            else:
                out.append(("agent", entry))
        return out
    specs = [a for a in (start.get("agents") or []) if a]
    specs = (specs + DEFAULT_AGENTS)[: n - 1] if len(specs) < n - 1 else specs[: n - 1]
    return [("human", "")] + [("agent", sp) for sp in specs]


class MatchManager:
    def __init__(self, store: Optional[MatchStore], agent_delay: float = 1.2):
        self.store = store
        self.agent_delay = agent_delay
        self.matches: Dict[str, Match] = {}
        self.started = time.time()
        self.counters = {"matches_created": 0, "matches_restored": 0, "actions": 0}

    def finished(self, match: Match) -> None:
        pass   # finished matches stay addressable (spectators, late reconnects) until the server restarts

    async def create(self, conn: Conn, start: dict) -> Match:
        n = max(2, min(6, int(start.get("player_count", 3))))
        seed = int(start.get("map_seed", 12345))
        cfg = RulesConfig(board_radius=max(3, min(7, int(start.get("board_radius", 5)))),
                          rounds=max(5, min(100, int(start.get("rounds", 40)))))
        state = new_game(n, seed, cfg)
        match_id = f"m{seed}-{uuid.uuid4().hex[:6]}"
        policy = str(start.get("disconnect_policy", "autopilot")).lower()
        settings = {
            "disconnect_policy": policy if policy in POLICIES else "autopilot",
            "autopilot": str(start.get("autopilot", "greedy") or "greedy"),
            "human_turn_seconds": float(start.get("human_turn_seconds", 0) or 0),
            "max_missed_turns": int(start.get("max_missed_turns", 3) or 3),
            "disconnect_grace": float(start.get("disconnect_grace", 20) or 20),
            "assistance": bool(start.get("assistance", False)),
            "takeover": str(start.get("takeover", "host")),
            "experiment": bool(start.get("experiment", False)),
        }
        if settings["experiment"]:
            settings["assistance"] = False       # assisted games never count as experiments

        kinds = parse_seats(start, n)
        seats = []
        for i, (kind, spec) in enumerate(kinds):
            if kind == "agent":
                agent = make_agent(spec, seed)
                agent.reset({"seat": i, "n_players": n, "seed": seed})
                seats.append(Seat("agent", _seat_name(kind, spec, i, "", False), agent, spec))
            else:
                seats.append(Seat("human", ""))
        settings["seat_specs"] = [f"{k}:{sp}" if k == "agent" else "human" for k, sp in kinds]

        match = Match(self, match_id, state, seed, seats, settings, self.store, self.agent_delay)
        host_token = match.issue_token(conn.display_name)
        match.host_hash = settings["host_hash"] = _hash_token(host_token)
        first_human = next((i for i, (k, _) in enumerate(kinds) if k == "human"), None)
        for i, st in enumerate(seats):
            if st.kind == "human":
                st.name = _seat_name("human", "", i, conn.display_name if i == first_human else "", i == first_human)
        if first_human is not None:
            seats[first_human].token_hash = match.host_hash
            seats[first_human].client_id = conn.client_id
        if self.store is not None:
            if conn.client_id:
                self.store.touch_player(conn.client_id, conn.display_name)
            self.store.create_match(match_id, state, seed, [match._seat_row(i) for i in range(n)],
                                    source="server", settings=settings)
        match._save_tokens()
        self.matches[match_id] = match
        self.counters["matches_created"] += 1
        await match.attach(conn, host_token, reason="join")
        match.start()
        return match

    def restore(self, match_id: str) -> Optional[Match]:
        """Backend restart recovery: rebuild a running match from its snapshot + action log."""
        if self.store is None:
            return None
        rec = self.store.get_match(match_id)
        if rec is None or rec["status"] != "running":
            return None
        state = rebuild_state(self.store, match_id)           # validates every state hash
        settings = rec["settings"]
        seats = []
        names = settings.get("seat_names") or []
        for i, row in enumerate(rec["seats"]):
            spec_entry = (settings.get("seat_specs") or [])[i] if i < len(settings.get("seat_specs") or []) else "human"
            if row["controller_type"] == "agent":
                spec = spec_entry[6:] if spec_entry.startswith("agent:") else (row["agent_name"] or "greedy")
                agent = make_agent(spec, rec["map_seed"])
                agent.reset({"seat": i, "n_players": state.n, "seed": rec["map_seed"]})
                seats.append(Seat("agent", _seat_name("agent", spec, i, "", False), agent, spec))
            else:
                seats.append(Seat("human", names[i] if i < len(names) else f"Hero {i + 1}"))
                seats[-1].client_id = row["controller_id"].replace("user:", "") if row["controller_id"] else ""
        match = Match(self, match_id, state, rec["map_seed"], seats, settings, self.store, self.agent_delay)
        match.tokens = {h: "" for h in settings.get("token_hashes", [])}
        for st, owner in zip(seats, settings.get("seat_owners") or []):
            if st.kind == "human":
                st.token_hash = owner
        actions = self.store.actions(match_id)
        match.seq = actions[-1]["seq"] if actions else 0
        self.matches[match_id] = match
        self.counters["matches_restored"] += 1
        match.start()
        log.info("restored match %s at seq %d", match_id, match.seq)
        return match

    def get(self, match_id: str) -> Optional[Match]:
        return self.matches.get(match_id) or self.restore(match_id)

    async def shutdown(self) -> None:
        """Stop drivers WITHOUT finishing the records: running matches resume after a restart."""
        for m in list(self.matches.values()):
            if m.task and not m.task.done():
                m.task.cancel()
        for m in list(self.matches.values()):
            if m.task:
                try:
                    await m.task
                except (asyncio.CancelledError, Exception):
                    pass
