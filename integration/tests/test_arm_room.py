"""No gesture when the arms would hit something in front (2026-12-24: "quyết tâm" at 0.16 m from a desk pushed the robot back 0.39 m)."""
import math
from pathlib import Path
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "integration/tests"), str(ROOT / "assistant/app"),
                str(ROOT / "assistant/app/experiments/r1_object_grounding/p4_search")]
from ai_modules.navigation import arm_room, obstacle_stop  # noqa: E402
from hb_voice import sayings  # noqa: E402
from r1_assistant import backends  # noqa: E402
from test_watcher import eye, linux, wait_for, watcher  # noqa: E402,F401

DESK = {"word": "desk", "score": .8, "votes": {"desk": [2.4, .8]}, "wide": True, "distance_m": .45}
PERSON = {"word": "person", "score": .7, "votes": {"person": [2., .7]}, "wide": False, "distance_m": .5}


@pytest.fixture(autouse=True)
def cut_surfaces_count(monkeypatch):
    """The check of the front and the rule for furniture without its foot are off on the robot for now. They are tested as they are when on."""
    monkeypatch.setattr(obstacle_stop, "IGNORE_CUT_SURFACES", False)


# ---- how much room ----
def test_every_gesture_needs_the_room_of_its_own_arms():
    from r1_assistant.service import GESTURES
    assert set(arm_room.REACH_M) == set(GESTURES)
    at = lambda gesture, distance: arm_room.hit(gesture, [dict(DESK, distance_m=distance)]) is not None
    assert at("determined", .6) and not at("determined", .62) and at("handshake", .5) and not at("handshake", .53)
    assert at("wave", .45) and not at("heart", .45) and at("heart", .3)
    assert at("a new one", .6)   # not measured yet: as the farthest
    assert arm_room.hit("wave", []) is None and arm_room.hit("wave", [dict(DESK, distance_m=.4), PERSON])["word"] == "desk"


# ---- what the camera sees ----
def record(stamp, turned=0.):
    joints = {name: 0. for name in ("waist_roll_joint", "waist_yaw_joint", "head_pitch_joint", "head_yaw_joint")}
    state = lambda at: {"received_monotonic_s": at, "q_rad": joints, "dq_rad_s": joints, "imu_quaternion_wxyz": [math.cos(turned / 2), 0., 0., math.sin(turned / 2)],
                        "imu_gyroscope_rad_s": [0., 0., 0.]}
    return {"rpc_start_monotonic_s": stamp - .01, "rpc_end_monotonic_s": stamp + .01, "rpc_midpoint_proxy_monotonic_s": stamp,
            "state_before_rpc": state(stamp - .02), "state_near_rpc_midpoint_proxy": state(stamp), "state_after_rpc": state(stamp + .02)}


@pytest.fixture
def front():
    return arm_room.Front.load(ROOT / "assistant/config/approach.json")


SIZE = (1280, 720)
TABLE = [(.85, (150, 150, 1130, 719), "desk")]       # its top reaches above the horizon part of the picture, its foot is below it
CRATE = [(.85, (560, 640, 720, 719), "box")]         # low, at the feet
MAN = [(.85, (500, 0, 780, 719), "person")]


def seen(front, found, times=3, now=100., **kw):
    for i in range(times):
        front.see(record(now + .5 * i), 0., found, SIZE, **kw)
    return front.things(now + .5 * times)


def test_a_table_whose_foot_is_below_the_picture_is_in_front_and_a_low_box_is_not(front):
    thing, = seen(front, TABLE)
    assert thing["word"] == "desk" and thing["distance_m"] == arm_room.BELOW_M   # somewhere nearer than 0.58 m
    assert all(arm_room.hit(gesture, [thing]) for gesture in arm_room.REACH_M)   # the heart too: it touched a desk 0.12 m before the body
    front.forget()
    low, = seen(front, CRATE)
    assert low["low"] and not any(arm_room.hit(gesture, [low]) for gesture in arm_room.REACH_M)   # but feet that turn would meet it
    front.forget()
    assert seen(front, MAN)[0]["word"] == "person"


def test_a_measured_place_stays_when_the_foot_leaves_the_picture(front):
    measured, = seen(front, [(.85, (560, 100, 720, 640), "box")])
    assert .7 < measured["distance_m"] < .9
    assert seen(front, [(.85, (560, 100, 720, 719), "box")], now=102.)[0]["distance_m"] == measured["distance_m"]


def man(bottom, half=140):
    return [(.85, (640 - half, 0, 640 + half, bottom), "person")]


def test_a_person_who_comes_so_near_that_the_feet_leave_the_picture_is_near(front):
    """Measured at 1.13 m, then 0.4 m before the robot: the old place stayed for ever and every gesture ran."""
    far, = seen(front, man(562))
    assert 1.1 < far["distance_m"] < 1.16 and not arm_room.hit("wave", [far])
    assert seen(front, man(719, 250), times=1, now=102.)[0]["distance_m"] == far["distance_m"]     # one picture may be wrong
    assert seen(front, man(562), times=1, now=102.5)[0]["distance_m"] == pytest.approx(far["distance_m"], abs=.01)
    near, = seen(front, man(719, 250), times=2, now=103.)
    assert near["distance_m"] == arm_room.BELOW_M and all(arm_room.hit(gesture, [near]) for gesture in arm_room.REACH_M)
    back, = seen(front, man(562), times=5, now=104.)
    assert back["distance_m"] > 1.05


@pytest.mark.parametrize("half", [140, 384, 500, 639])
def test_a_person_is_in_front_however_much_of_the_picture_is_filled(front, half):
    assert [t["distance_m"] for t in seen(front, man(719, half))] == [arm_room.BELOW_M]


def test_one_picture_an_old_one_and_another_place_say_nothing(front):
    assert front.things(100.) is None and seen(front, TABLE, times=1) is None     # not []: that would say that it is free
    front.forget()
    assert seen(front, [], times=2) == [] and front.things(100.5 + arm_room.FRESH_S + .1) is None
    front.forget()
    assert seen(front, TABLE, now=101.) and front.things(102. + arm_room.FRESH_S - .1) and front.things(102. + arm_room.FRESH_S + .1) is None
    front.see(record(110.), 0., TABLE, SIZE, moved_s=109.)    # the stick moved the robot
    assert front.things(110.1) is None
    front.forget()
    assert seen(front, TABLE, now=120.)
    front.see(record(122.), 20., [], SIZE)                    # it has turned
    assert front.things(122.) is None


def test_what_goes_away_leaves_room(front):
    assert seen(front, MAN)
    seen(front, [], times=obstacle_stop.MISSES + 1, now=102.)
    now = 102. + .5 * obstacle_stop.MISSES
    assert not front.things(now) or front.things(now)[0]["distance_m"] < .2


# ---- the watcher hands it over ----
def test_the_watcher_tells_what_is_in_front_and_forgets_it_after_a_walk(eye):   # noqa: F811
    w, state = eye

    class Stub:
        gone = 0

        def see(self, record, heading, found, size, moved_s):
            self.got = found, size

        def things(self, now):
            return [DESK]

        def forget(self):
            self.gone += 1
    assert w.answer({"op": "front"}) == {}     # the look did not load
    w.front = Stub()
    assert w.step() and w.front.got[1] == (128, 72) and w.answer({"op": "front"}) == {"things": [DESK]}
    for doing in ("walk\n", "\n", "approach\n", "\n", "gesture\n", "\n"):
        w.note(doing)
    assert w.front.gone == 2
    w.front.things = lambda now: None          # no two pictures, or an old one
    assert w.answer({"op": "front"}) == {}
    w.front.things = lambda now: []
    assert w.answer({"op": "front"}) == {"things": []}
    w.front.seen_s = 50.
    assert w.answer({"op": "front", "after_s": 50.}) == {} and w.answer({"op": "front", "after_s": 49.9}) == {"things": []}   # it moved since then
    w.front.see = None      # trouble there costs the search nothing
    assert w.step() and w.answer({"op": "recall", "words": {"chair": .1}})["entries"]


@linux
def test_the_question_costs_no_time(eye, tmp_path):   # noqa: F811
    w, _ = eye
    w.front = type("F", (), {"things": lambda self, now: [DESK]})()
    w.run = lambda: None
    w.serve(tmp_path / "s")
    began = time.monotonic()
    assert watcher.front(tmp_path / "s") == [DESK] and time.monotonic() - began < .1
    assert watcher.front(tmp_path / "nobody") is None       # the watcher is dead
    w.front = None                                          # its look did not load
    assert watcher.front(tmp_path / "s") is None


# ---- the assistant ----
class Robot(backends.RobotBackends):
    FRONT_ROOM_CHECK_ENABLED = True

    def __init__(self):
        self.config, self.played, self.moved = {"mode": "execute", "app_root": str(ROOT / "assistant/app")}, [], {"stick": False, "turned_deg": 0.}

    def owner(self, command, request_id=None, gesture_id=None):
        self.played.append(gesture_id)
        return {"ok": True, "status": "accepted"}

    def _agent(self, method, timeout_s=2, **params):
        assert method == "state" and params["since_s"]
        return {"moved_since": self.moved}

    def gesture(self, name="determined"):
        return self.start_gesture({"request_id": "r", "gesture_id": name})


def test_too_near_is_said_and_nothing_moves(monkeypatch):
    robot = Robot()
    for thing, lines in ((DESK, sayings.ROOM_NAMED), (PERSON, sayings.ROOM_PERSON), (dict(DESK, votes={"desk": [1., .4]}), sayings.ROOM_THING),
                         (dict(DESK, votes={"chair": [2., .8]}), sayings.ROOM_THING)):   # a "chair" as wide as a sofa
        monkeypatch.setattr(watcher, "front", lambda **_: [thing])
        reply, again = robot.gesture(), robot.gesture()
        assert reply["ok"] is False and reply["status"] == "no_room" and not robot.played and reply["answer"] != again["answer"]
        assert reply["answer"] in [line.format(it="cái bàn") for line in lines]
    assert robot.gesture("heart")["ok"] and robot.played == ["heart"]     # its hands stay near the body


def test_with_room_the_gesture_runs_and_when_nobody_knows_the_arms_stay_down(monkeypatch):
    robot = Robot()
    for front in ([], [dict(DESK, distance_m=.9)], [dict(DESK, low=True)]):
        monkeypatch.setattr(watcher, "front", lambda **_: front)
        assert robot.gesture()["ok"]
    assert len(robot.played) == 3
    for front in (lambda **_: None, lambda **_: 1 / 0):
        monkeypatch.setattr(watcher, "front", front)
        for name in arm_room.REACH_M:
            assert robot.gesture(name) == {"ok": False, "status": "cannot_see", "answer": sayings.NO_GESTURE}    # it names no thing
    monkeypatch.setattr(watcher, "front", lambda **_: [])
    robot._stands_at({"obstacle": DESK})
    robot._agent = lambda *a, **k: 1 / 0          # nobody can say whether it still stands at the desk
    assert robot.gesture()["status"] == "cannot_see" and len(robot.played) == 3


def test_what_was_seen_before_the_last_walk_ended_does_not_count(monkeypatch):
    asked, robot = [], Robot()
    monkeypatch.setattr(watcher, "front", lambda after_s=None: asked.append(after_s) or [])
    robot.gesture()
    robot.look_ahead, robot._walk = lambda *a, **k: None, lambda *a: {"status": "completed", "obstacle": None}
    began = time.monotonic()
    robot.run({"action": "walk", "query": "forward 0.50"}, threading.Event(), lambda *_: None)
    robot.owner = lambda *a: {"ok": True, "status": "idle"}
    robot.run({"action": "gesture", "query": ""}, threading.Event(), lambda *_: None)
    ended = time.monotonic()
    robot.owner = lambda *a: {"ok": True, "status": "accepted"}
    robot.gesture()
    assert asked[0] is None and began <= asked[1] <= ended and robot.moved_s == asked[1]


# ---- a gesture waits a moment for the camera ----
class Looks:
    """The watcher: after a task it needs two pictures, and it takes none while it is told that a task runs."""

    def __init__(self, hub, sees, needs=2):
        self.hub, self.sees, self.needs, self.pictures, self.over = hub, sees, needs, 0, threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.over.wait(.05):
            self.hub.tick()                       # as the watchdog of cli.serve
            self.pictures += self.hub.camera_task is None

    def front(self, **_):
        return self.sees if self.sees is not None and self.pictures >= self.needs else None


@pytest.fixture
def service_with(tmp_path, monkeypatch):
    from r1_assistant import service
    made = []

    def make(sees, needs=2):
        robot = Robot()
        play = robot.owner
        robot.over = threading.Event()
        robot.owner = lambda command, *a: play(command, *a) if command == "play" else {"ok": True, "status": "idle" if robot.over.is_set() or not robot.played else "playing"}
        robot.config.update(poll_s=.01)
        robot.look_ahead = lambda *a, **k: None
        hub = service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute", "task_timeout_s": 60}, robot)
        look = Looks(hub, sees, needs)
        monkeypatch.setattr(watcher, "front", look.front)
        made.append((robot, look))
        return hub, robot, look
    yield make
    for robot, look in made:
        look.over.set()
        robot.over.set()


def wave(hub, request_id="g1"):
    began = time.monotonic()
    code, reply = hub.submit({"action": "gesture", "gesture_id": "wave", "request_id": request_id})
    return code, reply, time.monotonic() - began


def test_unknown_then_free_then_blocked(service_with):
    from r1_assistant import service
    hub, robot, look = service_with([], needs=6)
    code, reply, took = wave(hub)                                        # nobody knows yet, and the watcher goes on looking meanwhile
    assert (code, reply["status"]) == (202, "accepted") and .15 < took < service.LOOK_S and robot.played == ["wave"]
    assert hub.camera_task == "gesture"                                # now it steps aside
    robot.over.set()
    assert wait_for(lambda: hub.active is None)
    look.sees = [PERSON | {"distance_m": .4}]
    code, reply, took = wave(hub, "g2")
    assert (code, reply["status"]) == (200, "no_room") and reply["answer"] in sayings.ROOM_PERSON and took < .1 and robot.played == ["wave"]
    assert hub.active is None


def test_with_a_broken_camera_the_arms_stay_down_and_the_robot_is_free_again(service_with):
    from r1_assistant import service
    hub, robot, look = service_with(None)
    code, reply, took = wave(hub)
    assert (code, reply["status"], reply["answer"]) == (200, "cannot_see", sayings.NO_GESTURE) and not reply["ok"]
    assert service.LOOK_S <= took < service.LOOK_S + .5 and robot.played == [] and hub.active is None    # the voice waits 3 s for this answer
    assert look.pictures > 10                                            # it was never told to step aside


def test_a_stop_while_it_waits_is_heard_at_once_and_nothing_moves(service_with):
    hub, robot, _ = service_with(None)
    got = []
    thread = threading.Thread(target=lambda: got.append(wave(hub)))
    thread.start()
    assert wait_for(lambda: hub.active is not None)
    time.sleep(.2)
    began = time.monotonic()
    assert hub.cancel()[1]["status"] == "cancel_requested" and time.monotonic() - began < .3
    thread.join(2)
    (code, reply, took), = got
    assert reply["status"] == "cancelled" and took < 1. and hub.active is None and robot.played == []


def test_a_promised_gesture_waits_for_the_first_pictures_after_the_walk(service_with, monkeypatch):
    from r1_assistant import service
    monkeypatch.setattr(service.Coordinator, "_start_refusal", lambda *_: None)
    hub, robot, look = service_with([])
    over = threading.Event()
    robot._walk = lambda *a: over.wait(5) and {"status": "completed", "obstacle": None}
    assert hub.submit({"action": "walk", "query": "forward 0.50", "request_id": "w"})[0] == 202
    reply = wave(hub)[1]
    assert reply["promised"]
    time.sleep(.2)
    look.pictures = 0
    over.set()
    assert wait_for(lambda: robot.played == ["wave"]) and look.pictures >= 2
    assert hub.snapshot(reply["promised"])["status"] == "running"


def test_the_furniture_where_the_walk_ended_is_not_forgotten(monkeypatch):
    monkeypatch.setattr(watcher, "front", lambda **_: [])
    robot = Robot()
    for result in ({"obstacle": DESK}, {"at_furniture": DESK, "obstacle": None}):
        robot._stands_at(result)
        assert robot.gesture()["status"] == "no_room"
    for moved in ({"stick": True, "turned_deg": 0.}, {"stick": False, "turned_deg": 20.}, {"stick": False, "turned_deg": None}):
        robot._stands_at({"obstacle": DESK})
        robot.moved = moved
        assert robot.gesture()["ok"] and robot.beside is None     # it stands somewhere else now, only the camera knows
    robot._stands_at({"obstacle": PERSON})                        # may have gone meanwhile
    assert robot.beside is None


def test_a_new_walk_forgets_the_old_place(monkeypatch):
    robot = Robot()
    robot._stands_at({"obstacle": DESK})
    robot.look_ahead = lambda *a, **k: None
    robot._walk = lambda *a: {"status": "completed", "obstacle": None}
    robot.run({"action": "walk", "query": "backward 0.50"}, threading.Event(), lambda *_: None)
    assert robot.beside is None


def test_the_sentences_ask_for_room_and_promise_nothing():
    lines = (*sayings.ROOM_PERSON, *sayings.ROOM_THING, *sayings.ROOM_NAMED)
    assert len(set(lines)) == 9 and not any(mark in line for line in lines for mark in ("—", "–", ", và", ";"))
    assert not any("mình lùi" in line for line in lines)          # nothing looks behind, so it offers no step back
    assert set(sayings.ROOM_PERSON + sayings.ROOM_THING) <= set(sayings.PREPARED)


def test_footwear_alone_does_not_block_arm_gestures():
    slippers = {"word": "slippers", "score": .446, "votes": {"shoes": [.657, .35], "slippers": [.793, .446], "office chair": [.358, .358]}, "wide": True, "distance_m": .3}
    assert all(arm_room.hit(gesture, [slippers]) is None for gesture in arm_room.REACH_M)
    with_person = dict(slippers, votes={**slippers["votes"], "person": [.4, .4]})
    assert arm_room.hit("heart", [with_person]) is with_person
