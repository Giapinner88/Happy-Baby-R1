""""Quay một vòng": the whole body once round on the spot. The arm agent turns it as in the search and judges the end by the measured heading."""
import importlib
import json
import math
from pathlib import Path
import socket
import struct
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
for folder in (APP / "agent", APP / "agent/target_control", ROOT / "assistant/runtime", APP):
    sys.path.insert(0, str(folder))
sys.path.append(str(ROOT / "voice"))
from hb_voice import sayings  # noqa: E402
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="robot_agent needs Linux")
STANDING = [-.1, 0., 0., .3, -.2, 0.] * 2


class Body:
    """Turns as the controller lets it: at the rate of the last packet, for 0.25 s after it."""

    def __init__(self, module):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.setblocking(False)
        self.heading, self.rate, self.heard, self.at = 170., 0., 0., time.monotonic()
        self.stuck, self.dead, self.legs, self.packets = False, False, list(STANDING), 0
        self.motion, self.lock, self.safe = module.Motion(), threading.Lock(), None

    def latest(self):
        if self.dead:
            raise TimeoutError("no fresh LowState")
        with self.lock:
            now = time.monotonic()
            while True:
                try:
                    self.rate, self.heard = math.degrees(struct.unpack("<IIfI", self.sock.recv(100))[2]), now
                    self.packets += 1
                except BlockingIOError:
                    break
            if not self.stuck and now - self.heard < .25:
                self.heading += 6 * self.rate * (now - self.at)      # six times as fast as the robot, so that a test takes 1.5 s
            self.at, half = now, math.radians(self.heading) / 2
            return {"time_s": now, "body_heading_deg": self.heading, "legs": self.legs, "quaternion": [math.cos(half), 0., 0., math.sin(half)],
                    "waist_yaw_deg": 0., "waist_yaw_rad": 0., "waist_speed_deg_s": 0., "q": [0.] * 12}

    def require_safe_waist(self, state, band=None):
        return state


@pytest.fixture
def robot(monkeypatch):
    import robot_agent as m
    body, mode = Body(m), SimpleNamespace(ok=True)

    def require(*a, **k):
        if not mode.ok:
            raise RuntimeError("object search requires armed R2+A or R2+X locomotion")
    monkeypatch.setattr(m, "require_walk_search_mode", require)
    monkeypatch.setattr(m, "CIRCLE_REST_S", .1)
    monkeypatch.setattr(m, "CIRCLE_STUCK_S", .5)
    monkeypatch.setattr(m.Feet, "add", lambda self, legs, quaternion: None)  # the legs of this body do not step
    agent = object.__new__(m.Agent)
    agent.cfg = dict(json.loads((APP / "agent/target_control/config.json").read_text()), udp_port=9)
    agent.a, agent.info = SimpleNamespace(yaw_port=body.sock.getsockname()[1]), {"urdf": str(APP / "assets/R1.urdf")}
    agent.reader, agent.lock, agent.cancel = body, threading.RLock(), threading.Event()
    agent.sock, agent.seq = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0
    agent.goal = agent.body_goal = agent.last_error = agent.enabled_at = agent.pointing = agent.waist_goal = agent.waist_band = None
    agent.stops, agent.last_rpc = 0, time.monotonic()
    agent.thread = threading.Thread(target=agent.loop, daemon=True)
    agent.thread.start()
    yield agent, body, mode, m
    agent.cancel.set()
    agent.thread.join(1)
    agent.sock.close()
    body.sock.close()


def run(agent, side="left", until=lambda state: False, seconds=6.):
    state, end = agent.request("circle", {"side": side}), time.monotonic() + seconds
    while state["phase"] != "ended" and time.monotonic() < end and not until(state):
        time.sleep(.02)
        state = agent.request("circle_state", {})
    return state


def stands(agent, body):
    time.sleep(.3)
    before = body.latest()["body_heading_deg"]
    time.sleep(.15)
    return body.latest()["body_heading_deg"] == before and agent.body_goal is None


@linux
@pytest.mark.parametrize("side, sign", [("left", 1), ("right", -1)])
def test_all_the_way_round(robot, side, sign):
    agent, body, _, _ = robot
    state = run(agent, side)
    assert state["complete"] and state["reason"] is None and abs(state["turned_deg"] - 360) <= 10
    assert sign * (body.heading - 170) == pytest.approx(state["turned_deg"], abs=.2)
    assert stands(agent, body)


@linux
def test_ends_early_without_a_full_circle(robot):
    agent, body, mode, m = robot

    def half(state):
        return state["turned_deg"] > 120

    def check(reason, **more):
        time.sleep(.25)
        state = agent.request("circle_state", {})
        assert state["phase"] == "ended" and not state["complete"] and reason in state["reason"] and state["turned_deg"] < 330, state
        assert stands(agent, body), reason
    run(agent, until=half)
    agent.request("release", {})
    check("stopped")
    run(agent, until=half)
    body.motion.stick_s = time.monotonic()
    time.sleep(.1)
    check("the operator moved the stick")
    run(agent, until=half)
    mode.ok = False                                          # emergency stop, a fall, START or a lost remote: the owner leaves walking
    time.sleep(.1)
    mode.ok = True
    check("requires armed")
    run(agent, until=half)
    agent.circle["feet"].farthest = m.CIRCLE_DRIFT_M + .01
    time.sleep(.1)
    check("left its place by 0.26m")
    run(agent, until=lambda state: state["turned_deg"] > 45)
    time.sleep(1.1)                                          # nobody asks any more: the assistant has died
    check("lease")
    run(agent, until=half)
    body.dead = True
    time.sleep(.1)
    body.dead = False
    check("LowState")


@linux
def test_a_body_that_does_not_turn_is_not_waited_for(robot):
    agent, body, _, _ = robot
    body.stuck = True
    state = run(agent)
    assert not state["complete"] and state["reason"] == "the body does not turn" and state["turned_deg"] == 0 and state["seconds"] < 1.5


@linux
def test_after_a_circle_that_broke_off_the_next_order_works(robot):
    agent, body, _, _ = robot
    run(agent, until=lambda state: state["turned_deg"] > 60)
    body.motion.stick_s = time.monotonic()
    time.sleep(.1)
    agent.request("release", {})
    assert agent.request("state", {}) and run(agent, "right")["complete"]


@linux
def test_no_circle_while_the_arms_are_commanded_or_to_an_unknown_side(robot):
    agent, _, _, _ = robot
    with pytest.raises(ValueError):
        agent.request("circle", {"side": "up"})
    with pytest.raises(ValueError, match="no circle"):
        agent.request("circle_state", {})
    agent.goal = object()
    with pytest.raises(RuntimeError, match="arms"):
        agent.start_circle("left")
    agent.goal = None


@linux
def test_the_legs_tell_where_the_body_is():
    import robot_agent as m
    still = [1., 0., 0., 0.]
    feet = m.Feet(APP / "assets/R1.urdf")
    feet.add(STANDING, still)
    assert feet.farthest == 0.
    lean = [q + (.1 if i % 6 == 0 else -.1 if i % 6 == 4 else 0.) for i, q in enumerate(STANDING)]    # both hips back, the feet stay: the body goes one way
    feet.add(lean, still)
    leg = .05
    assert abs(feet.x) > leg / 2 and abs(feet.y) < .005
    feet.add(STANDING, still)
    assert abs(feet.x) < 1e-9 and feet.farthest > leg / 2


# ---- the assistant ----

@pytest.fixture
def assistant(monkeypatch):
    module = importlib.import_module("r1_assistant.backends")
    robot = module.RobotBackends.__new__(module.RobotBackends)
    robot.config = {"mode": "execute", "poll_s": .01, "app_root": str(APP)}
    robot.asked, robot.states, robot.things = [], [], []
    robot.CIRCLE_REST_S = .15
    robot.FRONT_ROOM_CHECK_ENABLED = True   # off on the robot for now; the check is tested as it is when on

    def agent(method, timeout_s=2, **params):
        robot.asked.append((method, params))
        if method == "release":
            return {"status": "released"}
        value = robot.states.pop(0) if len(robot.states) > 1 else robot.states[0]
        if isinstance(value, Exception):
            raise value
        return value
    robot._agent = agent
    monkeypatch.setitem(sys.modules, "watcher", SimpleNamespace(front=lambda **_: robot.things))
    monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(owner_permits=lambda: None))
    robot.go = lambda side="left", cancel=None: robot.run({"action": "circle", "query": side}, cancel or threading.Event(), lambda _: None)
    return robot


def state(turned, phase="turning", reason=None):
    return {"phase": phase, "reason": reason, "turned_deg": turned, "drift_m": .05, "farthest_m": .1, "seconds": 3.,
            "complete": phase == "ended" and reason is None and abs(turned - 360) <= 10}


def test_done_is_said_only_after_a_measured_circle(assistant):
    from r1_assistant import circle_lines
    assistant.known = ("ghế", {"heading_deg": 57., "elevation_deg": 0.}, time.monotonic(), None)
    assistant.states = [state(0), state(200), state(357, "ended")]
    result = assistant.go("right")
    assert result["status"] == "completed" and result["answer"] in sayings.CIRCLE_DONE
    assert ("circle", {"side": "right"}) in assistant.asked and assistant.asked[0][0] == assistant.asked[-1][0] == "release"
    assert assistant._known_target({"query": "ghế"})["heading_deg"] == 57.          # the same direction as before the circle
    for turned, reason in ((340, None), (180, "the operator moved the stick"), (0, "the body does not turn"), (100, "the robot left its place by 0.30m")):
        assistant.states = [state(turned, "ended", reason)]
        result = assistant.go()
        assert result["status"] == "failed" and result["answer"] not in sayings.CIRCLE_DONE and result["turned_deg"] == turned
    assert "nửa vòng" in sayings.CIRCLE_PART[0].format(part=circle_lines.part(180))


def test_a_thing_that_is_too_near_stops_it_before_it_begins(assistant):
    from r1_assistant import circle_lines
    assistant.states = [state(357, "ended")]
    assistant.things = [{"word": "box", "distance_m": .5}]
    result = assistant.go()
    assert result["status"] == "no_room" and result["answer"] in sayings.CIRCLE_NO_ROOM and assistant.asked == []
    assistant.things = [{"word": "box", "distance_m": .59}]
    assert assistant.go()["status"] == "no_room"
    assistant.things = [{"word": "box", "distance_m": .6}]
    assert assistant.go()["status"] == "completed"


def test_without_the_front_check_nothing_near_refuses_the_circle(assistant):
    assistant.FRONT_ROOM_CHECK_ENABLED = False
    assistant.states, assistant.things = [state(357, "ended")], [{"word": "box", "distance_m": .5}]
    assert assistant.go()["status"] == "completed"


def test_the_furniture_of_the_last_walk_counts_while_the_robot_stands_there(assistant, monkeypatch):
    """At a desk the camera sees its foot no longer, and the picture may show nothing."""
    monkeypatch.delenv("HB_SIM_NETNS", raising=False)
    moved, agent = {"stick": False, "turned_deg": 0.}, assistant._agent
    assistant._agent = lambda method, *a, **k: {"moved_since": dict(moved)} if method == "state" else agent(method, *a, **k)
    desk = {"word": "desk", "distance_m": .4, "wide": True}
    assistant._stands_at({"at_furniture": desk})
    assistant.states = [state(357, "ended")]
    assert assistant.go()["status"] == "no_room" and assistant.asked == []
    moved["stick"] = True                                                   # somebody drove it away
    assert assistant.go()["status"] == "completed" and assistant.beside is None


@linux
def test_what_the_real_near_look_says_decides(assistant, monkeypatch, tmp_path):
    """The real rule of the near look, behind the real socket of the watcher: unknown refuses, an empty list is free, low things count."""
    from test_arm_room import CRATE, SIZE, record
    from ai_modules.navigation import arm_room
    sys.path.insert(0, str(APP / "experiments/r1_object_grounding/p4_search"))
    monkeypatch.delitem(sys.modules, "watcher")
    monkeypatch.delenv("HB_SIM_NETNS", raising=False)
    import watcher
    monkeypatch.setattr(watcher, "SOCKET", str(tmp_path / "w.sock"))
    server = watcher.Watcher.__new__(watcher.Watcher)
    server.run, server.front, server.front_lock = lambda: None, None, threading.Lock()
    server.serve(watcher.SOCKET)
    assistant.states = [state(357, "ended")]
    go = assistant.go
    assistant.go = lambda: setattr(assistant, "moved_s", None) or go()     # the pictures here are older than the circle before

    def look(found, times=2):
        server.front.forget()
        for i in range(times):
            server.front.see(record(time.monotonic() - .5 * (times - i)), 0., found, SIZE)
        return watcher._call({"op": "front"}, None, 1.)
    assert watcher._call({"op": "front"}, None, 1.) == {} and assistant.go()["status"] == "cannot_see"      # it did not load
    server.front = arm_room.Front.load(ROOT / "assistant/config/approach.json")
    assert look([], times=1) == {} and assistant.go()["status"] == "cannot_see"                             # one picture
    assert look([]) == {"things": []} and assistant.go()["status"] == "completed"
    thing, = look(CRATE)["things"]
    assert thing["low"] is True
    server.front.things = lambda now: [dict(thing, distance_m=.59)]
    assert assistant.go()["status"] == "no_room"                                                            # the arms pass over it, the feet do not
    server.front.things = lambda now: [dict(thing, distance_m=.61)]
    assert assistant.go()["status"] == "completed"
    server.front.things = lambda now: None
    assert assistant.go()["status"] == "cannot_see"


def test_the_robot_is_asked_before_the_person_is(assistant, monkeypatch):
    """/circle/room says what the turn itself would say, and nothing while a task has the camera."""
    import asyncio
    from r1_assistant import circle_lines, service, voice
    monkeypatch.delenv("HB_SIM_NETNS", raising=False)
    room = SimpleNamespace(lock=threading.Lock(), active=None, backends=assistant)
    ask = lambda: service.Coordinator.route(room, "/circle/room", {})
    assistant.things = None
    assert ask()[1]["status"] == "cannot_see"
    room.active = {"task": {"action": "gesture"}}
    assert ask() == (200, {"status": "ok"})
    room.active, assistant.things = None, [{"word": "box", "distance_m": .5}]
    assert ask()[1]["status"] == "no_room" and assistant.asked == []
    monkeypatch.setattr(voice, "call", lambda path, payload: service.Coordinator.route(room, path, payload)[1])
    said = asyncio.run(voice.circle.refusal())
    assert said["status"] == "no_room" and said["answer"] in sayings.CIRCLE_NO_ROOM and "obstacle" not in said
    assistant.things = []
    assert ask() == (200, {"status": "ok"}) and asyncio.run(voice.circle.refusal()) is None

    def gone(*_):
        raise OSError("nobody")
    monkeypatch.setattr(voice, "call", gone)
    assert asyncio.run(voice.circle.refusal()) is None      # the turn itself asks once more


def test_only_the_simulation_turns_when_nothing_looks_for_near_things(assistant, monkeypatch):
    from r1_assistant import circle_lines
    assistant.states, assistant.things = [state(357, "ended")], None        # a watcher that is off, dead or too old answers {}
    for value in (None, "", "0"):
        monkeypatch.delenv("HB_SIM_NETNS", raising=False)
        if value is not None:
            monkeypatch.setenv("HB_SIM_NETNS", value)
        result = assistant.go()
        assert result["status"] == "cannot_see" and result["answer"] in sayings.CIRCLE_NOT_BEGUN and assistant.asked == []
    monkeypatch.setitem(sys.modules, "watcher", SimpleNamespace(front=None))  # a fault is no look either
    assert assistant.go()["status"] == "cannot_see" and assistant.asked == []
    monkeypatch.setenv("HB_SIM_NETNS", "1")
    assert assistant.go()["status"] == "completed"


def test_the_watcher_of_this_package_and_the_condition(assistant, monkeypatch, tmp_path):
    """A real watcher socket: only an answer with "things" counts, and one that does not know the question closes the line."""
    sys.path.insert(0, str(APP / "experiments/r1_object_grounding/p4_search"))
    monkeypatch.delitem(sys.modules, "watcher")
    import watcher
    monkeypatch.setattr(watcher, "SOCKET", str(tmp_path / "w.sock"))
    assert assistant._seen_near() is None                                   # nobody there
    server = watcher.Watcher.__new__(watcher.Watcher)
    server.run = lambda: None
    server.answer = lambda request: {"entries": []}
    server.serve(watcher.SOCKET)
    assert assistant._seen_near() is None
    server.answer = lambda request: {"things": []} if request == {"op": "front"} else {}
    assert assistant._seen_near() == []


@linux
def test_the_gate_of_the_owner_takes_both_walking_modes_without_the_quest(tmp_path):
    import robot_agent as m
    now, path = time.monotonic(), tmp_path / "status.env"

    def gate(**changes):
        values = {"high_alive": 1, "high_armed": 1, "remote_alive": 1, "high_state": "LOCOMOTION", "high_mode": "walk", "high_teleop": 0,
                  "updated_monotonic_ms": int(now * 1000), **changes}
        path.write_text("".join("%s=%s\n" % item for item in values.items()))
        m.require_walk_search_mode(path, now_s=now)
    gate()
    gate(high_mode="teleop")
    for bad in ({"high_teleop": 1}, {"high_mode": "teleop", "high_teleop": 1}, {"high_state": "IDLE"}, {"high_armed": 0}, {"remote_alive": 0}, {"high_mode": "dance"}):
        with pytest.raises(RuntimeError):
            gate(**bad)


def test_stop_and_lost_agent(assistant):
    from r1_assistant import circle_lines
    cancel = threading.Event()
    threading.Timer(.05, cancel.set).start()
    assistant.states = [state(90)]
    result = assistant.go(cancel=cancel)
    assert result["turned_deg"] == 90 and not result["complete"]
    assert circle_lines.ending(state(357, "ended"), True) in sayings.CIRCLE_DONE       # "dừng" after the last degree: it was a full circle
    assistant.states = [state(90)]
    assert result["status"] == "cancelled" and result["answer"] in sayings.CIRCLE_STOPPED and assistant.asked[-1][0] == "circle_state"
    assert ("release", {}) in assistant.asked
    assistant.states = [state(0), OSError("no agent")]
    result = assistant.go()
    assert result["status"] == "failed" and "no agent" in result["error"]


def test_an_owner_that_does_not_permit_and_a_release_that_is_not_confirmed(assistant, monkeypatch):
    def refused():
        raise ValueError("teleop active")
    monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(owner_permits=refused))
    assert assistant.go()["status"] == "failed" and not [m for m, _ in assistant.asked if m == "circle"]
    monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(owner_permits=lambda: None))
    assistant.RELEASE_RETRY_S, released, calls = 0., assistant._agent, []

    def agent(method, timeout_s=2, **params):
        calls.append(method)
        if method == "release" and calls.count("release") > 1:
            raise OSError("gone")
        return released(method, timeout_s, **params)
    assistant._agent, assistant.states = agent, [state(357, "ended")]
    with pytest.raises(OSError):        # the service then keeps the motion to itself until recover() works
        assistant.go()
    assert assistant.recover({"action": "circle"}) is False


def test_the_service_knows_the_action():
    from r1_assistant import service, voice
    assert service._known_move("circle", "left") and service._known_move("circle", "right") and not service._known_move("circle", "0.50")
    assert service._doing("circle", "left") == "quay một vòng" and "circle" in service.MOVES and sayings.TAKEN["circle"]
