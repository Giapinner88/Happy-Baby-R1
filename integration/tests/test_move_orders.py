""" "Quay trái", "quay phải" with waist and head, "đi tới", "lùi lại" after a yes, and a named side that is looked at first (2026-12-24)."""
import asyncio
import math
from pathlib import Path
import sys
import threading
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
P6 = ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local"
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "voice"), str(ROOT / "integration/tests"), str(P6)]
import straight_walk  # noqa: E402
from hb_voice import sayings, waiting  # noqa: E402
from r1_assistant import backends, service, voice  # noqa: E402
from test_replace_task import hub, order, until  # noqa: E402,F401
from test_waist_scan import Scan  # noqa: E402


# ---- the service ----

@pytest.mark.parametrize("action,query,code", [
    ("turn", "left", 202), ("turn", "right", 202), ("turn", "front", 202), ("turn", "back", 202), ("turn", "up", 400), ("turn", "", 400),
    ("walk", "forward 1.00", 202), ("walk", "backward 0.50", 202), ("walk", "backward", 400), ("walk", "backward nan", 400),
    ("walk", "sideways 0.50", 400), ("walk", "forward 10.00", 400), ("walk", "forward -0.50", 400)])
def test_what_the_service_takes(hub, action, query, code):
    assert order(hub(), query, action)[0] == code


def test_a_move_replaces_a_search_and_the_other_way_round(hub):
    hub = hub()
    order(hub, "ghế")
    until(lambda: hub.backends.running)
    reply = order(hub, "left", "turn")[1]
    assert reply["status"] == "accepted" and "replaces" in reply
    until(lambda: hub.backends.log[-1] == ("start", "left"))
    assert hub.snapshot()["stage"] == "moving"
    order(hub, "bàn")
    until(lambda: hub.backends.log[-1] == ("start", "bàn"))
    assert hub.backends.most == 1


def test_not_while_the_robot_may_not_move(hub, monkeypatch):
    hub = hub()
    monkeypatch.setattr(service, "teleop_start_state", lambda *_: "not_armed")
    code, reply = order(hub, "backward 0.50", "walk")
    assert code == 409 and "lùi lại" in reply["answer"] and not hub.backends.log


# ---- waist and head ----

class Robot(backends.RobotBackends):
    VIEW_S = .2
    RELEASE_RETRY_S = 0.

    def __init__(self, fail=None):
        self.config, self.calls, self.fail = {"mode": "execute", "poll_s": .01}, [], fail

    def _agent(self, method, timeout_s=2, **params):
        self.calls.append((method, params.get("waist_deg"), params.get("head_yaw_deg")))
        if method == "move_waist" and self.fail:
            raise RuntimeError(self.fail) if params["waist_deg"] or "did not move" not in self.fail else AssertionError
        return {"status": "released"}

    def turn(self, side, cancel=None):
        return self.run({"action": "turn", "query": side}, cancel or threading.Event(), lambda *_: None)


def test_a_turn_uses_waist_and_head_and_ends_by_itself():
    robot = Robot()
    assert robot.turn("left")["status"] == "completed"
    assert robot.calls == [("release", None, None), ("move_waist", 45, 20)]
    until(lambda: robot.view is None)
    until(lambda: robot.calls[-1][0] == "release")


def test_once_more_turns_further_and_the_other_side_starts_again():
    robot = Robot()
    for side in ("right", "right", "right", "left"):
        robot.turn(side)
    assert [c[1:] for c in robot.calls if c[0] == "move_waist"] == [(-45, -20), (-85, -35), (-85, -35), (45, 20)]
    robot.turn("front")
    assert robot.calls[-1][0] == "release" and robot.view is None


def test_every_view_is_inside_the_limits_of_the_arm_agent():
    for side, sign in (("left", 1), ("right", -1), ("back", -1)):
        for waist, head in Robot.VIEWS[side]:
            assert 0 < waist * sign <= 95 and 0 < head * sign and -37.2 < head < 25.2


def test_the_waist_is_back_before_anything_else(monkeypatch):
    robot = Robot()
    robot.VIEW_S = 60.
    robot.turn("left")
    seen = []
    monkeypatch.setattr(robot, "_find_and_point", lambda *_: seen.append((robot.view, robot.calls[-1][0])) or {"status": "failed"})
    robot.run({"action": "find_and_point", "query": "ghế"}, threading.Event(), lambda *_: None)
    assert seen == [(None, "release")]


@pytest.mark.parametrize("cancelled,status", [(False, "failed"), (True, "cancelled")])
def test_a_turn_that_fails_lets_go(cancelled, status):
    robot, cancel = Robot("waist turn did not settle"), threading.Event()
    agent = robot._agent

    def then_cancel(method, *a, **k):
        if method == "move_waist" and cancelled:
            cancel.set()
        return agent(method, *a, **k)
    robot._agent = then_cancel
    assert robot.turn("left", cancel)["status"] == status
    assert robot.calls[-1][0] == "release" and robot.view is None


def test_a_waist_that_needs_long_to_come_back_is_waited_for():
    robot = Robot()
    robot.RELEASE_RETRY_S, robot.VIEW_S = 3., 60.
    robot.turn("left")
    agent, late = robot._agent, [2]

    def slow(method, *a, **k):
        if method == "release" and late[0]:
            late[0] -= 1
            raise RuntimeError("waist did not return to centre: measured=31.0deg")
        return agent(method, *a, **k)
    robot._agent = slow
    assert robot.turn("right")["status"] == "completed" and late == [0]
    late[0] = 2
    robot.look_ahead()
    assert robot.view is None and late == [0] and robot.calls[-1][0] == "release"


def test_further_after_the_stick_ended_the_first_look():
    robot = Robot()
    robot.VIEW_S = 60.
    robot.turn("left")
    agent, refused = robot._agent, []

    def after_the_stick(method, *a, **k):
        if method == "move_waist" and not refused:
            refused.append(k["waist_deg"])
            raise RuntimeError("the operator moved the stick")
        return agent(method, *a, **k)
    robot._agent = after_the_stick
    assert robot.turn("left")["status"] == "completed" and refused == [85]
    assert robot.calls[-2:] == [("release", None, None), ("move_waist", 45, 20)] and robot.view == ("left", 0)


# ---- the walk ----

class Owner:
    """The limits of ApproachReceiver.hpp on a clock that only cancel.wait moves."""

    def __init__(self, stop_after=None):
        self.now, self.vx, self.at, self.sent, self.stop_after, self.asked = 0., 0., 0., [], stop_after, False
        self.metres = 0.

    def is_set(self):
        return self.stop_after is not None and self.now >= self.stop_after

    def wait(self, seconds):
        self.metres += self.vx * seconds
        self.now += seconds

    def send(self, kind, vx, wz):
        assert kind == 2 and wz == 0 and -.25 <= vx <= .40
        dt = self.now - self.at
        assert vx <= max(self.vx, 0) + .30 * dt + 1e-6 and vx >= min(self.vx, 0) - .20 * dt - 1e-6
        self.wait(.002)
        self.vx, self.at = vx, self.now - .001
        self.sent.append(vx)
        return {"received_monotonic_s": self.now}


@pytest.mark.parametrize("direction,metres", [("forward", .2), ("forward", .5), ("forward", 1.), ("backward", .2), ("backward", .5)])
def test_a_walk_has_its_commanded_length(direction, metres):
    owner = Owner()
    result = straight_walk.walk(owner, direction, metres, owner, clock=lambda: owner.now)
    sign = 1 if direction == "forward" else -1
    wanted = straight_walk.commanded(direction, metres)
    assert result["complete"] and result["asked_m"] == metres and owner.metres * sign == pytest.approx(wanted, abs=.05)
    assert wanted == metres and straight_walk.EXTRA_MAX_M == 0   # nothing looks behind the robot, and it was never measured backwards
    # A robot that follows perfectly goes no farther than asked: the stop takes 2 ms, and the controller slows down with 1.2 m/s2.
    assert abs(owner.metres) + abs(owner.sent[-1]) * .002 + owner.sent[-1] ** 2 / 2.4 <= metres + .005
    assert all(v * sign >= 0 for v in owner.sent) and max(map(abs, owner.sent)) <= straight_walk.LIMITS[direction]["speed_mps"]
    # It slows down before the end, backward only to the speed at which the policy still moves.
    assert abs(owner.sent[-1]) < max(.08, straight_walk.LEAST_MPS[direction] + .03)


def test_a_cancel_ends_the_walk():
    owner = Owner(stop_after=1.)
    result = straight_walk.walk(owner, "backward", .5, owner, clock=lambda: owner.now)
    assert not result["complete"] and owner.now < 1.06


@pytest.mark.parametrize("direction,metres", [("backward", .51), ("forward", 1.01), ("forward", .1), ("backward", math.nan), ("left", .5)])
def test_no_walk_outside_the_limits(direction, metres):
    with pytest.raises(ValueError):
        straight_walk.walk(None, direction, metres, None)


class Session:
    def __init__(self, error=None, **_):
        self.sequence, self.error = 2, error

    def send(self, kind, vx, wz):
        if self.error:
            raise ValueError(self.error)
        self.sequence += 1
        return {"received_monotonic_s": time.monotonic()}

    def close(self):
        self.sequence += 2
        return {"stop_acknowledged": True, "release_acknowledged": True}


class Way:
    """runtime.WayWatch: `says` are its answers one after the other, the last one stays."""
    made = []

    def __init__(self, config, length_m, cancel):
        self.closed, self.asked = False, 0
        Way.made.append(self)

    def ready(self, timeout_s):
        return self.works

    def check(self, now, speed):
        self.asked += 1
        return self.says[min(self.asked, len(self.says)) - 1]

    def close(self):
        self.closed = True


def forward(monkeypatch, tmp_path, session, permits=lambda: None, says=(None,), works=True):
    Way.made, Way.says, Way.works = [], says, works
    (tmp_path / "approach.json").write_text("{}")
    monkeypatch.setitem(sys.modules, "runtime", types.SimpleNamespace(APV=lambda **k: session, owner_permits=permits, WayWatch=Way))
    monkeypatch.syspath_prepend(str(ROOT / "assistant/app"))
    robot = Robot()
    robot.config["approach_config"] = str(tmp_path / "approach.json")
    return robot


DESK = {"reason": "obstacle_ahead", "obstacle": {"word": "desk", "score": .9, "distance_m": .5}}
UNSEEN = {"reason": "watch_off", "obstacle": None}


@pytest.mark.parametrize("says,works,opened,words", [
    ((DESK,), True, False, "cái bàn"), ((None, None, None, DESK), True, True, "cái bàn"),
    ((None,), False, False, "chưa nhìn được"), ((None, None, None, UNSEEN), True, True, "chưa nhìn được")])
def test_a_walk_ahead_looks_at_the_way(monkeypatch, tmp_path, says, works, opened, words):
    session = Session(None)
    robot = forward(monkeypatch, tmp_path, session, says=says, works=works)
    result = robot.run({"action": "walk", "query": "forward 0.50"}, threading.Event(), lambda *_: None)
    assert result["status"] == "failed" and words in result["answer"] and not result["complete"]
    assert ("stop" in result) is opened and result["commanded_m"] < .05 and Way.made[0].closed


def test_the_length_of_a_walk_ahead_does_not_change_when_the_way_is_free():
    asked, sent = [], []
    for look in (None, lambda now, speed: asked.append(speed)):
        owner = Owner()
        assert straight_walk.walk(owner, "forward", .5, owner, clock=lambda: owner.now, look=look)["complete"]
        sent.append(owner.sent)
    assert sent[0] == sent[1] and max(asked) > .2


def test_a_walk_back_opens_no_camera(monkeypatch, tmp_path):
    robot = forward(monkeypatch, tmp_path, Session(None))
    assert robot.run({"action": "walk", "query": "backward 0.20"}, threading.Event(), lambda *_: None)["status"] == "completed"
    assert not Way.made


@pytest.mark.parametrize("error,permits,status,revoked", [
    (None, True, "completed", None), ("owner ACK rejected: status=11", True, "failed", True), (None, False, "failed", None)])
def test_the_backend_walks_and_always_closes(monkeypatch, tmp_path, error, permits, status, revoked):
    def owner_permits():
        if not permits:
            raise ValueError("teleop active")
    robot = forward(monkeypatch, tmp_path, Session(error), owner_permits)
    robot.known = ("ghế", {}, time.monotonic())
    result = robot.run({"action": "walk", "query": "forward 0.20"}, threading.Event(), lambda *_: None)
    assert (result["status"], result.get("owner_revoked")) == (status, revoked)
    assert robot.calls[0][0] == "release" and robot.known is None
    assert ("stop" in result) is permits and result["answer"]
    assert all(way.closed for way in Way.made)


def test_a_controller_without_backwards_says_so(monkeypatch):
    refused = "owner ACK rejected: status=10 requested=(-0.007000,0.000000)"
    monkeypatch.setitem(sys.modules, "runtime", types.SimpleNamespace(APV=lambda **k: Session(refused), owner_permits=lambda: None))
    monkeypatch.syspath_prepend(str(ROOT / "assistant/app"))
    result = Robot().run({"action": "walk", "query": "backward 0.50"}, threading.Event(), lambda *_: None)
    assert result["status"] == "failed" and "chưa đi lùi được" in result["answer"] and "owner_revoked" not in result


# ---- what is said ----

class Params:
    def __init__(self, **arguments):
        self.arguments, self.tool_call_id, self.said, self.results = arguments, "c%d" % id(self), [], []
        self.llm = types.SimpleNamespace(aside=self.aside, aside_over=self.nothing, aside_unheard=self.nothing,
                                         claim_tool_output=lambda _: None, send_tool_output=self.nothing)

    async def aside(self, text):
        self.said.append(text)

    async def nothing(self, *_):
        pass

    async def result_callback(self, value, **more):
        self.results.append((value, more))


def assistant(monkeypatch, result, calls):
    def call(path, payload):
        calls.append((path, payload))
        if path == "/tasks":
            return {"status": "accepted", "task_id": "t"}
        time.sleep(.02)
        active = sum(p == "/status/wait" for p, _ in calls) < 4
        return {"task_id": "t", "active": active, "status": "running" if active else result["status"], "stage": "moving", "result": result}
    monkeypatch.setattr(voice, "call", call)


def test_a_turn_is_confirmed_and_ends_without_a_word(monkeypatch):
    pytest.importorskip("pipecat")
    calls, params = [], Params(side="left")
    assistant(monkeypatch, {"status": "completed", "answer": "Mình quay rồi nè."}, calls)
    asyncio.run(voice.turn(params))
    assert calls[0][1]["query"] == "left" and calls[0][1]["replace"] is True
    assert len(params.said) == 1 and params.said[0] in sayings.TAKEN["turn"]
    (value, more), = params.results
    assert "answer" not in value and more["properties"].run_llm is False


def test_a_walk_tells_its_end_and_never_that_it_looks_for_something(monkeypatch):
    calls, params = [], Params(direction="backward")
    assistant(monkeypatch, {"status": "completed", "answer": "Xong rồi nè."}, calls)
    asyncio.run(voice.walk(params))
    assert calls[0][1]["action"] == "walk" and calls[0][1]["query"] == "backward 0.50"
    assert len(params.said) == 1 and params.said[0] in sayings.TAKEN["walk"] and params.results[0][0]["answer"] == "Xong rồi nè."


def test_no_sentence_while_it_moves():
    search = waiting.Search(0., "walk")
    search.count, search.taken = 1, True
    assert search.left_s({"stage": "moving"}, 9.) is None


# ---- "bên phải bạn đấy" ----

@pytest.mark.parametrize("query,moves", [
    ("bình cứu hỏa bên phải", [(-60, 0), (-85, -35), (0, 0), (60, 0), (95, 25)]),
    ("bình cứu hỏa bên trái", [(60, 0), (95, 25), (0, 0), (-60, 0), (-85, -35)])])
def test_the_named_side_comes_before_the_front(query, moves):
    scan = Scan()
    from search import Search
    from test_waist_scan import CONFIG
    result = Search(scan.world, dict(CONFIG, front_gate=True)).run(query)
    assert result["status"] == "not_found_in_observed_views" and result["captures"] == 5
    assert [m[1:] for m in scan.world.log if m[0] == "waist"][:5] == moves


def test_a_stuck_waist_still_sees_the_front():
    scan = Scan(stuck_waist=True)
    from search import Search
    from test_waist_scan import CONFIG
    result = Search(scan.world, dict(CONFIG, front_gate=True)).run("bình cứu hỏa bên phải")
    assert result["status"] == "not_found_in_observed_views" and result["captures"] == 3
    assert not any(m[0] == "body" for m in scan.world.log)
