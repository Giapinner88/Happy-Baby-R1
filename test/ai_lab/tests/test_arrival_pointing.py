"""After every arrival the robot points at the object where the final standing look measured it.

The backend tests run the real RobotBackends and the real pointing planner; the walk's rounds and the arm agent are scripted.
The agent tests run the real arm agent and its sender thread against an arm that hangs below its command.
"""
import ast
import asyncio
import fcntl
import importlib.util
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant/app"
TARGET = APP / "experiments/r1_target_control"
URDF = APP / "assets/R1.urdf"
sys.path[:0] = [str(APP), str(ROOT / "assistant/runtime"), str(ROOT / "voice"), str(Path(__file__).resolve().parent)]
from experiments.r1_object_grounding.p6_onboard import local_bridge  # noqa: E402
from hb_voice import sayings  # noqa: E402
from r1_assistant import backends, service, voice as overlay  # noqa: E402
from test_w2_runtime import Scene, go, world  # noqa: E402,F401  (the real Manager.run with a scripted camera and owner)

CONTROL = json.loads((TARGET / "config.json").read_text())
STOPPED = {"stop_acknowledged": True, "release_acknowledged": True}
TASK = {"action": "approach", "query": "quả bóng"}


@pytest.fixture
def geometry(monkeypatch):
    names = ("control", "vision_geometry")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(TARGET))
    import control
    import vision_geometry
    yield control, vision_geometry
    for name in names:
        sys.modules.pop(name, None)


def transform(names, q):
    """pelvis_link -> child of the last joint, through the project's own URDF kinematics (not the code under test)."""
    from teleop.r1.kinematics import joint_transform, load_joint_geometry
    T = np.eye(4)
    for name in names:
        T = T @ joint_transform(load_joint_geometry(name, URDF), q[name])
    return T


# ---------------------------------------------------------------- the assistant
class Robot:
    """The real backend; `end` is how the walk ends, `answers` what the arm agent replies (a value, an exception or a function)."""

    def __init__(self, tmp_path, monkeypatch, **end):
        self.log, self.permits, self.lock = [], None, threading.Lock()
        self.end = dict({"state": "STOPPED", "reason": "estimated_visual_goal", "accepted": True, "motion_requests_sent": 20,
                         "total_commanded_m": .5, "stop": STOPPED}, **end)
        self.look = {"point": [1.0, .05, -.1], "age": .5}
        self.arm = {"q": CONTROL["default_arm_rad"] + [0., 0.], "waist_roll_rad": .04, "waist_yaw_rad": -.08,
                    "moved_since": {"stick": False, "turned_deg": .5}}
        self.answers = {"release": {"status": "released"}, "state": self.arm, "pointing": {"phase": None}, "hold": {"status": None}, "execute_target": {
            "status": "command_completed", "compensation": {"applied": True}, "max_joint_error_deg": 1.5}}
        self.target, self.executing = None, threading.Event()
        profile = {"execute": True, "rolling": {"max_total_commanded_m": 3., "max_duration_s": 95.}, "release_owner_after_stop": True}
        (tmp_path / "approach.json").write_text(json.dumps(profile))
        robot = self

        class Manager:
            def __init__(self, config, admit=None):
                self.cancel = threading.Event()

            def submit(self, payload):
                robot.log.append("walk")
                return 202, {"status": "checking"}

            def snapshot(self):
                look = robot.look and {"point": robot.look["point"], "stamp": time.monotonic() - robot.look["age"]}
                return dict(robot.end, active=False, **({"arrival_look": look} if look else {}))

        def owner_permits():
            robot.log.append("permits")
            if robot.permits:
                raise ValueError(robot.permits)
        monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(Manager=Manager, owner_permits=owner_permits,
                                                                    validate_config=lambda config: None, DEPTH_OK={}))
        monkeypatch.setattr(local_bridge, "call_agent", self.call)
        self.backend = backends.RobotBackends.__new__(backends.RobotBackends)
        self.backend.config = {"mode": "execute", "poll_s": .005, "approach_config": str(tmp_path / "approach.json"), "app_root": str(APP),
                               "search": {"approach_search": False}}
        self.backend.approach = self.backend.search = None
        self.cancel = threading.Event()

    def call(self, payload, port=5572, timeout_s=55):
        method = payload["method"]
        if method != "pointing":
            with self.lock:
                self.log.append(method)
        if method == "execute_target":
            self.target = payload["params"]["target"]
            self.executing.set()
        if method == "state":
            assert abs(payload["params"]["since_s"] - (time.monotonic() - self.look["age"])) < 1
        answer = self.answers[method]
        answer = answer() if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def run(self):
        return self.backend.run(TASK, self.cancel, lambda state: None)


@pytest.fixture
def robot(geometry, tmp_path, monkeypatch):
    return lambda **end: Robot(tmp_path, monkeypatch, **end)


ARRIVED = sayings.FOUND["arrived"]


def not_pointed(result, kind):
    assert result["status"] == "estimated_goal" and result["pointing"]["status"] == kind and result["pointing"]["reason"]
    assert result["pointing_accuracy_verified"] is False and "correction" not in result   # no sentence had promised a pointing yet
    assert result["answer"] == "Tới nơi rồi nè, " + backends.RobotBackends.POINT_ANSWERS[kind]


def test_an_arrival_is_followed_by_pointing_after_the_walk_gave_up_its_owner(robot, geometry):
    robot = robot()
    result = robot.run()
    assert robot.log == ["walk", "permits", "release", "state", "execute_target", "release"]
    assert result["status"] == "estimated_goal" and result["pointing"]["status"] == "pointed"
    assert result["answer"] in ARRIVED and result["pointing_accuracy_verified"] is False
    assert robot.backend.pointing is False
    # The planned finger ray passes through the measured body point, by independent forward kinematics from the pelvis.
    control, _ = geometry
    side, joints = robot.target["selected_arm"], dict(robot.target["joints_rad"], waist_roll_joint=.04, waist_yaw_joint=-.08)
    T = transform(["waist_roll_joint", "waist_yaw_joint"] + ["%s_%s_joint" % (side, part) for part in control.ARM_NAMES], joints)
    axis = T[:3, 0]
    line = np.array(robot.look["point"]) - (T[:3, 3] + CONTROL["ee_offset_m"] * axis)
    assert math.degrees(math.acos(axis @ line / np.linalg.norm(line))) < 1
    control.validate_target(robot.target["joints_rad"], control.limits(URDF, CONTROL))


def test_in_front_of_a_desk_the_robot_says_so_and_tells_the_arm_to_lift_first(robot, geometry):
    """The walk stopped before the desk that carries the object: that is an arrival, and the arm must not sweep into the desk."""
    control, _ = geometry
    for desk in (None, {"word": "desk", "score": .8, "distance_m": .4}):
        made = robot(**({"at_furniture": desk} if desk else {}))
        made.look["point"] = [1.2, .3, -.45]            # low enough to count as an object on the floor without the desk
        result = made.run()
        assert result["status"] == "estimated_goal" and result["pointing"]["status"] == "pointed"
        assert ("cái bàn" in result["answer"]) == bool(desk) and (not desk or result["answer"].endswith("nó đây nè."))
        side, joints = made.target["selected_arm"], dict(made.target["joints_rad"], waist_roll_joint=.04, waist_yaw_joint=-.08)
        assert made.target["at_desk"] == bool(desk)   # the agent chooses the way; the pose is the extended arm in both cases
        assert transform(["waist_roll_joint", "waist_yaw_joint"] + ["%s_%s_joint" % (side, part) for part in control.ARM_NAMES], joints)[0, 3] > .25


def test_the_body_point_reaches_the_arm_frame_through_the_measured_waist(geometry):
    _, vg = geometry
    q = {"waist_roll_joint": .15, "waist_yaw_joint": -.17}
    point = np.array([1.1, -.2, .3])
    expected = np.linalg.inv(transform(list(q), q)) @ [*point, 1.]
    assert vg.body_to_waist(point, q, URDF) == pytest.approx(expected[:3], abs=1e-9)
    assert np.linalg.norm(vg.body_to_waist(point, dict.fromkeys(q, 0.), URDF) - expected[:3]) > .1
    with pytest.raises(ValueError):
        vg.body_to_waist([1., math.nan, 0.], q, URDF)


@pytest.mark.parametrize("end", [{"reason": "too_close"}, {"reason": "leg_limit"}, {"reason": "ValueError('owner ACK rejected: status=16')"},
                                 {"state": "NOT_FOUND", "reason": "grounding not_found"}])
def test_no_arrival_no_pointing(robot, end):
    robot = robot(**end)
    result = robot.run()
    assert robot.log == ["walk"] and "pointing" not in result and result["status"] != "estimated_goal"


@pytest.mark.parametrize("stop", [{"stop_acknowledged": False}, {"stop_acknowledged": True, "release_acknowledged": False},
                                  {"stop_acknowledged": True}, None])
def test_the_arm_stays_down_until_stop_and_release_are_acknowledged(robot, stop):
    robot = robot(stop=stop)
    not_pointed(robot.run(), "arm_refused")
    assert robot.log == ["walk"]


def test_an_arrival_without_a_single_step_still_points(robot):
    robot = robot(stop=None, motion_requests_sent=0)
    assert robot.run()["pointing"]["status"] == "pointed"


@pytest.mark.parametrize("look", [None, {"point": [1., 0., 0.], "age": 6.5}, {"point": [1., 0., 0.], "age": -1.}])
def test_a_missing_or_old_position_is_not_pointed_at(robot, look):
    robot = robot()
    robot.look = look
    not_pointed(robot.run(), "no_position")
    assert "execute_target" not in robot.log


@pytest.mark.parametrize("point", [[-1., .1, 0.], [-.8, -.6, .3]])
def test_out_of_reach_is_still_an_arrival(robot, point):
    robot = robot()
    robot.look["point"] = point
    not_pointed(robot.run(), "out_of_reach")
    assert "execute_target" not in robot.log and robot.backend.pointing is False


def mounted(robot, folder, tilt):
    """The backend with a camera that looks `tilt` deg down. The robot's own vision_config.json says 22 and the repository's says 0."""
    s, c = math.sin(math.radians(tilt)), math.cos(math.radians(tilt))
    vision = dict(json.loads((TARGET / "vision_config.json").read_text()), optical_to_head_rotation=[[0, -s, c], [-1, 0, 0], [0, -c, -s]])
    for name, text in {"experiments/r1_target_control/config.json": json.dumps(CONTROL), "assets/R1.urdf": URDF.read_text(),
                       "experiments/r1_target_control/vision_config.json": json.dumps(vision)}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    robot.backend.config["app_root"] = str(folder)
    return robot


@pytest.mark.parametrize("tilt,point,at_limit", [(0, [1., 0., -.6], True), (22, [.7, 0., -.6], True), (22, [1., 0., -.6], False)])
def test_an_object_on_the_floor_is_pointed_at_with_the_head_at_its_limit(robot, geometry, tmp_path, tilt, point, at_limit):
    control, _ = geometry
    robot = mounted(robot(), tmp_path / "app", tilt)
    robot.look["point"] = point
    assert robot.run()["pointing"]["status"] == "pointed"
    limit = control.limits(URDF, CONTROL)["head_pitch_joint"][1]
    pitch = robot.target["joints_rad"]["head_pitch_joint"]
    assert pitch == pytest.approx(limit) if at_limit else .3 < pitch < limit - .1   # a tilted camera needs less of the head


# ---------------------------------------------------------------- the correction of a sentence that came too early
def missed(robot, action, error=80., phase="moving", cancel=False, replies=True, status="command_completed"):
    """One task whose arm ends `error` deg beside the command. `phase` "moving" lets the sentence out before that is known."""
    said, moving = [], threading.Event()

    def progress(state):
        if "say" in state:
            said.append(state["say"]["answer"])
            moving.set()

    def execute():
        if phase:
            assert moving.wait(3)
        if cancel:
            robot.cancel.set()
        return {"status": status, "max_joint_error_deg": error}
    robot.answers["pointing"], robot.answers["execute_target"] = {"phase": phase}, execute
    robot.backend._search = lambda task, cancel, face_only: {"status": "found", "action": robot.call({"method": "execute_target", "params": {"target": {}}})}
    return said, robot.backend.run(dict(TASK, action=action), robot.cancel, progress)


@pytest.mark.parametrize("action", ["approach", "find_and_point"])
def test_a_sentence_that_promised_a_pointing_is_corrected_when_the_arm_did_not_follow(robot, action):
    said, result = missed(robot(), action)
    assert len(said) == 1 and result["correction"] in sayings.NOT_POINTED


@pytest.mark.parametrize("action", ["approach", "find_and_point"])
@pytest.mark.parametrize("why,case,sentences", [("the pointing worked", {"error": 1.5}, 1), ("nothing was said yet", {"phase": None}, 0),
                                                ("cancelled or replaced", {"cancel": True}, 1)])
def test_there_is_no_correction_when(robot, action, why, case, sentences):
    said, result = missed(robot(), action, **case)
    assert len(said) == sentences and "correction" not in json.dumps(result), why


@pytest.mark.parametrize("action", ["approach", "find_and_point"])
def test_a_pointing_that_broke_off_after_the_sentence_is_corrected(robot, action):
    """"Nó đây nè" had started with the arm, then the waist left its band and nothing took the sentence back (2026-12-24)."""
    robot = robot()
    error = {"status": "failed", "reason": "waist yaw outside -10..+10deg search assumption: measured=10.457deg"}
    said, moving = [], threading.Event()

    def progress(state):
        if "say" in state:
            said.append(state["say"]["answer"])
            moving.set()

    def execute():
        assert moving.wait(3)
        raise RuntimeError(error["reason"])

    def search(task, cancel, face_only):
        try:
            robot.call({"method": "execute_target", "params": {"target": {}}})
        except RuntimeError:
            return dict(error)
    robot.answers["pointing"], robot.answers["execute_target"], robot.backend._search = {"phase": "moving"}, execute, search
    result = robot.backend.run(dict(TASK, action=action), robot.cancel, progress)
    assert len(said) == 1 and result["correction"] in sayings.NOT_POINTED


@pytest.mark.parametrize("action", ["approach", "find_and_point"])
def test_a_held_arm_is_told_in_one_of_many_sentences(robot, action):
    said, result = missed(robot(), action, status="arm_stuck")
    assert len(said) == 1 and result["correction"] in sayings.ARM_STUCK and len(sayings.ARM_STUCK) >= 10


def test_refused_arm_is_still_an_arrival(robot):
    one = robot()
    one.permits = "teleop active"
    not_pointed(one.run(), "arm_refused")
    assert "execute_target" not in one.log
    two = robot()
    two.answers["state"] = ConnectionRefusedError("no agent")
    not_pointed(two.run(), "arm_refused")


@pytest.mark.parametrize("answer", [RuntimeError("object search requires armed R2+A locomotion; release R2+X/Quest"),
                                    {"status": "command_completed", "max_joint_error_deg": 80.}, {"status": "command_completed"}])
def test_a_fault_or_takeover_while_pointing_is_not_a_point(robot, answer):
    robot = robot()
    robot.answers["execute_target"] = answer
    not_pointed(robot.run(), "failed")
    assert robot.log[-1] == "release" and robot.backend.pointing is False


@pytest.mark.parametrize("moved,kind", [({"stick": True, "turned_deg": 0.}, "arm_refused"), ({"stick": False, "turned_deg": -31.}, "no_position"),
                                        ({"stick": False, "turned_deg": None}, "no_position")])
def test_no_pointing_when_the_operator_or_the_body_moved_since_the_look(robot, moved, kind):
    robot = robot()
    robot.arm["moved_since"] = moved
    not_pointed(robot.run(), kind)
    assert "execute_target" not in robot.log


def off_target_deg(control, target, waist_yaw_rad, point):
    """Angle between the planned finger ray and a pelvis_link point, by independent forward kinematics."""
    side, joints = target["selected_arm"], dict(target["joints_rad"], waist_roll_joint=.04, waist_yaw_joint=waist_yaw_rad)
    T = transform(["waist_roll_joint", "waist_yaw_joint"] + ["%s_%s_joint" % (side, part) for part in control.ARM_NAMES], joints)
    line = np.array(point) - (T[:3, 3] + CONTROL["ee_offset_m"] * T[:3, 0])
    return math.degrees(math.acos(T[:3, 0] @ line / np.linalg.norm(line)))


def aside(bearing_deg, z=-.1):
    return [math.cos(math.radians(bearing_deg)), math.sin(math.radians(bearing_deg)), z]


def waist_agent(robot, stops_short_deg=0., body_deg=0., error=None):
    """The arm agent of a controller that turns the waist; the body may answer with a small turn of its own."""
    asked, given = [], robot.call

    def call(payload, port=5572, timeout_s=55):
        if payload["method"] != "move_waist":
            return given(payload, port, timeout_s)
        robot.log.append("move_waist")
        asked.append(payload["params"])
        if error:
            raise RuntimeError(error)
        robot.arm["waist_yaw_rad"] = math.radians(payload["params"]["waist_deg"] - stops_short_deg)
        robot.arm["moved_since"] = {"stick": False, "turned_deg": robot.arm["moved_since"]["turned_deg"] + body_deg}
        return {}
    local_bridge.call_agent = call
    return asked


@pytest.mark.parametrize("bearing", [-100, -60, -35, 25, 60, 100])
def test_an_object_off_to_the_side_after_the_walk_gets_the_waist_and_then_the_arm(robot, geometry, bearing):
    robot = robot()
    robot.look["point"] = aside(bearing)
    asked, said = waist_agent(robot, stops_short_deg=3., body_deg=2.), []
    result = robot.backend.run(TASK, robot.cancel, lambda state: said.append(state["say"]["answer"]) if "say" in state else None)
    assert robot.log == ["walk", "permits", "release", "state", "move_waist", "state", "execute_target", "release"]
    assert result["pointing"]["status"] == "pointed" and said == [result["answer"]] and said[0] in ARRIVED and "correction" not in result
    assert 0 < asked[0]["waist_deg"] / bearing < 1
    assert robot.target["waist_yaw_deg"] == pytest.approx(asked[0]["waist_deg"] - 3)
    # The plan is for the waist as measured, and for the body as it stands now (.5 deg before the turn, 2 deg during it).
    assert off_target_deg(geometry[0], robot.target, robot.arm["waist_yaw_rad"], aside(bearing - 2.5)) < 1


@pytest.mark.parametrize("bearing", [-30, -10, 0, 10, 19])
def test_a_small_offset_needs_no_waist(robot, bearing):
    robot = robot()
    robot.look["point"] = aside(bearing)
    asked = waist_agent(robot)
    assert robot.run()["pointing"]["status"] == "pointed" and not asked and "waist_yaw_deg" not in robot.target


@pytest.mark.parametrize("turned", [-20., -4.5, 4.5, 20.])
def test_a_body_that_turned_after_the_look_is_taken_into_account(robot, geometry, turned):
    robot = robot()
    robot.arm["moved_since"] = {"stick": False, "turned_deg": turned}
    robot.look["point"] = aside(turned)   # now straight ahead
    assert not waist_agent(robot) and robot.run()["pointing"]["status"] == "pointed" and "move_waist" not in robot.log
    assert off_target_deg(geometry[0], robot.target, -.08, aside(0)) < 1


def test_a_controller_without_a_waist_turn_still_lets_the_arm_point(robot, geometry):
    robot = robot()
    robot.look["point"] = aside(-60)
    waist_agent(robot, error="waist did not move: no waist support on port 5574")
    assert robot.run()["pointing"]["status"] == "pointed" and "waist_yaw_deg" not in robot.target
    assert off_target_deg(geometry[0], robot.target, -.08, aside(-60.5)) < 1


@pytest.mark.parametrize("cancel", [False, True])
def test_a_waist_turn_that_ends_early_releases_and_moves_no_arm(robot, cancel):
    robot = robot()
    robot.look["point"] = aside(60)
    waist_agent(robot, error="the operator moved the stick")
    real = local_bridge.call_agent

    def call(payload, port=5572, timeout_s=55):
        if payload["method"] == "move_waist" and cancel:
            robot.cancel.set()
        return real(payload, port, timeout_s)
    local_bridge.call_agent = call
    result = robot.run()
    assert "execute_target" not in robot.log and robot.log[-1] == "release" and robot.backend.pointing is False
    assert result["status"] == ("cancelled" if cancel else "estimated_goal")
    assert ("correction" in result) is not cancel   # the sentence came with the waist


def test_an_agent_that_restarts_during_the_pointing_does_not_block_later_tasks(robot):
    robot = robot()
    real, end = robot.answers["release"], []

    def release():
        if not robot.executing.is_set():
            return real
        end.append(end[0] if end else time.monotonic() + .8)
        return ConnectionRefusedError("restarting") if time.monotonic() < end[0] else real
    robot.answers.update(release=release, execute_target=RuntimeError("agent disconnected"))
    not_pointed(robot.run(), "failed")
    assert len(end) > 2 and robot.backend.pointing is False


@pytest.mark.parametrize("mode,calls", [("execute", ["release"]), ("shadow", [])])
def test_a_starting_assistant_releases_an_arm_left_by_a_dead_one(tmp_path, monkeypatch, mode, calls):
    seen = []

    def call(payload, port=5572, timeout_s=55):
        seen.append(payload["method"])
        raise ConnectionRefusedError("no agent")   # best effort: the assistant starts all the same
    monkeypatch.setattr(local_bridge, "call_agent", call)
    (tmp_path / "approach.json").write_text(json.dumps({"instance_lock": str(tmp_path / "lock")}))
    backends.RobotBackends({"mode": mode, "approach_config": str(tmp_path / "approach.json"), "app_root": str(APP)}).instance.close()
    assert seen == calls


def test_shadow_never_points(robot):
    robot = robot()
    robot.backend.config["mode"] = "shadow"
    path = Path(robot.backend.config["approach_config"])
    path.write_text(json.dumps(dict(json.loads(path.read_text()), execute=False)))
    assert robot.run()["status"] == "shadow" and robot.log == ["walk"]


def test_cancel_releases_the_arm_again_when_the_first_release_came_too_early(robot):
    robot, done = robot(), threading.Event()
    releases = []

    def release():
        if robot.executing.is_set():
            releases.append(1)
            if len(releases) >= 2:   # the first one was overtaken by the start of the motion
                done.set()
        return {"status": "released"}
    robot.answers.update(release=release, execute_target=lambda: done.wait(5) and RuntimeError("target cancelled"))
    results = []
    thread = threading.Thread(target=lambda: results.append(robot.run()))
    thread.start()
    assert robot.executing.wait(5) and robot.backend.pointing is True
    robot.cancel.set()
    assert robot.backend.cancel(TASK) == {"status": "released"}
    thread.join(5)
    assert results[0]["status"] == "cancelled" and results[0]["pointing"]["status"] == "cancelled" and results[0]["answer"] == "Mình dừng rồi."
    assert robot.backend.pointing is False


def test_a_cancel_lets_the_arm_lower_itself_but_not_for_ever(robot):
    robot, done = robot(), threading.Event()
    robot.backend.LOWER_S = .3
    robot.answers.update(lower={"status": "lowering"}, release=lambda: robot.executing.is_set() and done.set() or {"status": "released"},
                         execute_target=lambda: done.wait(5) and RuntimeError("target cancelled"))
    results = []
    thread = threading.Thread(target=lambda: results.append(robot.run()))
    thread.start()
    assert robot.executing.wait(5)
    began = len(robot.log)
    robot.cancel.set()
    assert robot.backend.cancel(TASK) == {"status": "lowering"}
    time.sleep(.15)
    assert set(robot.log[began:]) == {"lower"} and robot.backend.pointing is True
    thread.join(5)
    assert results[0]["status"] == "cancelled" and robot.log[-1] == "release" and robot.backend.pointing is False


def test_an_unconfirmed_release_keeps_the_task_until_recovery_confirms_it(robot, tmp_path):
    robot = robot()
    robot.backend.RELEASE_RETRY_S = .3
    real, broken = robot.answers["release"], threading.Event()
    robot.answers["release"] = lambda: TimeoutError("no reply") if robot.executing.is_set() and not broken.is_set() else real
    status = tmp_path / "status.env"
    status.write_text("high_alive=1\nhigh_teleop=0\nhigh_armed=1\nupdated_monotonic_ms=%d\n" % (time.monotonic() * 1000))
    robot.backend.check_inputs = lambda task, cancel: None
    hub = service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute", "task_timeout_s": 300, "owner_status": str(status)}, robot.backend)
    task_id = hub.submit(dict(TASK, request_id="r1"))[1]["task_id"]
    end = time.monotonic() + 5
    while hub.snapshot(task_id)["status"] != "fault" and time.monotonic() < end:
        time.sleep(.01)
    hub.active["thread"].join(5)
    assert hub.snapshot(task_id)["status"] == "fault" and robot.backend.pointing is True
    hub.cancel(task_id)
    assert hub.active is not None and robot.backend.recover(TASK) is False
    broken.set()
    hub.cancel(task_id)
    assert hub.active is None and robot.backend.pointing is False


# ---------------------------------------------------------------- the position, from the walk
def test_the_walk_hands_over_the_median_body_point_of_its_final_look(world):
    scene, count = Scene(distance=1.0), []

    def shake(frame):  # one wild frame in five must not move the point
        count.append(1)
        if len(count) % 5 == 0:
            frame["body_frame_proposal"]["estimated_point_body_m"][2] = .28
    scene.frame_override = shake
    state = go(world, scene).state
    assert state["reason"] == "estimated_visual_goal" and state["arrival_look"]["point"] == pytest.approx([1.0, 0., .2], abs=1e-6)
    assert 0 <= time.monotonic() - state["arrival_look"]["stamp"] < 6
    assert "arrival_look" not in go(world, Scene(distance=.6)).state


def test_the_shipped_approach_profile_hands_over_the_look_after_a_real_walk(world):
    shipped = json.loads((ROOT / "assistant/config/approach.json").read_text())
    assert world.config["rolling"] == shipped["rolling"] and "visual_segments" not in shipped
    state = go(world, Scene(distance=1.55)).state
    assert state["reason"] == "estimated_visual_goal" and state["motion_requests_sent"] > 0 and state["stop"]["release_acknowledged"] is True
    assert .8 < state["arrival_look"]["point"][0] < 1.2


# ---------------------------------------------------------------- the arm agent
SAG = .06


def agent_module():
    path = APP / "agent/robot_agent.py"
    sys.path[:0] = [str(path.parent)]
    spec = importlib.util.spec_from_file_location("arrival_robot_agent_plain", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def agent(geometry, monkeypatch, tmp_path):
    """The real agent. Its arm follows every packet but hangs SAG below on one joint; `packets` is what it sent to the owner."""
    path = APP / "agent/robot_agent.py"
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("arrival_robot_agent", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    control = geometry[0]
    packets, mode = [], {"error": None, "sag": SAG, "stick": False, "lean": (0., 0., 0.), "sway": 0., "rest_yaw": 0., "wall": None, "lag_s": 0., "gives": 0., "weight": 0.}
    arm = {}   # where the shoulder really is, for an arm that follows late or is held
    index, real = control.JOINTS.index("right_elbow_joint"), module.droop

    class State:
        require_safe_waist = module.RobotState.require_safe_waist

        def __init__(self, interface):
            self.motion = module.Motion()

        def latest(self):
            self.motion.add(time.monotonic(), 0., mode["stick"])
            q = list(packets[-1][1]) if packets and packets[-1][0] else CONTROL["default_arm_rad"] + [0., 0.]
            up = bool(packets and packets[-1][0])
            if up and mode["weight"]:   # the real arm hangs by its weight, more the further it is stretched
                q[5:10] = [a - mode["weight"] * b for a, b in zip(q[5:10], real(URDF, "right", q[5:10]))]
            q[index] -= mode["sag"] + mode["sway"] * math.sin(20 * time.monotonic()) if up else 0.
            if up and mode["wall"] is not None:   # something holds the shoulder: it cannot go further forward
                now = time.monotonic()
                q[index - 3] = max(q[index - 3], mode["wall"] - mode["gives"] * (now - arm.setdefault("met", now) if q[index - 3] < mode["wall"] else 0.))
            if mode["lag_s"]:   # every joint follows the command late, as a real arm does
                now, was = time.monotonic(), arm.get("q", CONTROL["default_arm_rad"])
                part = 1 - math.exp(-(now - arm.get("at", now)) / mode["lag_s"])
                arm.update(at=now, q=[a + (b - a) * part for a, b in zip(was, q)])
                q[:10] = arm["q"]
            roll, yaw, heading = mode["lean"] if up else (0., mode["rest_yaw"], 0.)   # what gives way under the raised arm
            return {"q": q, "waist_yaw_rad": yaw, "waist_roll_rad": roll, "body_heading_deg": math.degrees(heading)}

    class Wire:
        def sendto(self, data, address):
            if len(data) == control.PACKET.size:
                fields = control.PACKET.unpack(data)
                packets.append((fields[2], list(fields[6:]), time.monotonic()))

        def close(self):
            pass

    def permitted(*_, **__):
        if mode["error"]:
            raise RuntimeError(mode["error"])
    monkeypatch.setattr(module, "RobotState", State)
    monkeypatch.setattr(module, "BACK_OUT_SPEED", {})   # as fast as the rest here: this arm sinks for as long as it hangs far below its command
    monkeypatch.setattr(module, "droop", lambda *a: real(*a) if mode["weight"] else [0.] * 5)   # most tests have an arm without weight
    monkeypatch.setattr(module, "require_walk_search_mode", permitted)
    monkeypatch.setattr(module, "runtime_info", lambda root, cfg: {"urdf": str(URDF), "policy_sha256": CONTROL["policy_sha256"]})
    monkeypatch.setattr(module, "open", lambda name, how: open(tmp_path / "sender.lock", how), raising=False)
    monkeypatch.setattr(module, "socket", SimpleNamespace(socket=lambda *_: Wire(), AF_INET=None, SOCK_DGRAM=None))   # only the agent's
    made = module.Agent(SimpleNamespace(runtime_root=str(ROOT), interface="lo", yaw_port=5571))
    made.cfg.update(hold_s=.6, ramp_min_s=.2, arm_ramp_min_s=.2, arm_max_velocity_rad_s=20., arm_return_max_velocity_rad_s=20., arm_max_acceleration_rad_s2=200., max_velocity_rad_s=20.,
                    max_acceleration_rad_s2=200.)
    joints = dict(zip(control.ARM_JOINTS[5:], [-1.1, -.2, 0., .9, 0.]), head_yaw_joint=0., head_pitch_joint=.2)
    made.target = {"joints_rad": joints, "selected_arm": "right", "policy_sha256": CONTROL["policy_sha256"]}
    yield SimpleNamespace(agent=made, packets=packets, mode=mode, elbow=index, module=module)
    made.cancel.set()
    made.thread.join(2)
    fcntl.flock(made.lockfile, fcntl.LOCK_UN)


def test_the_product_sender_corrects_the_hanging_arm_once_and_returns_to_neutral(agent):
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    elbow = [q[agent.elbow] for on, q, _ in agent.packets if on]
    gain = agent.module.SAG_GAIN
    assert reply["status"] == "command_completed" and reply["compensation"]["applied"] is True
    assert max(elbow) == pytest.approx(.9 + gain * SAG, abs=1e-4)
    assert reply["max_joint_error_deg"] == pytest.approx(math.degrees(SAG * (1 - gain)), abs=.05)
    assert [q for on, q, _ in agent.packets if on][-1][:10] == pytest.approx(CONTROL["default_arm_rad"], abs=.05)
    assert agent.packets[-1][0] == 0 and agent.agent.goal is None   # released by the agent itself, without a release request
    steps = [abs(b - a) for a, b in zip(elbow, elbow[1:])]
    assert all(b >= .9 - 1e-4 for b in elbow[elbow.index(max(elbow)) - 5:elbow.index(max(elbow))]) and max(steps) < .1


# target joints and how far the arm of the robot hung below them, 2026-12-23 and 24 (pitch, roll, yaw, elbow, wrist)
HUNG = [("right", [-.86, -.27, -.04, 1.16, 0.], [-5.6, -1.9, -1.1, -1.7, .6]), ("left", [-1.04, .5, .19, .99, 0.], [-6.2, 2.4, 1.7, -2.2, .5]),
        ("right", [-1.05, -.68, -.32, .98, 0.], [-6.2, -3.3, -1.1, -2.3, .5]), ("right", [-.12, -.5, -.33, .41, -.01], [-1.9, -3., -1.7, -2.8, 0.]),
        ("left", [-1.08, .28, .07, .97, 0.], [-6.4, 2.2, .7, -2.4, .5]), ("right", [.12, -.02, .16, .59, -.01], [-.9, .5, .5, -2.3, -.1])]


@pytest.mark.parametrize("side,joints,hung", HUNG)
def test_the_droop_of_the_real_arm_is_predicted(geometry, side, joints, hung):
    module = agent_module()
    ended = [q - math.radians(h) for q, h in zip(joints, hung)]
    assert module.finger_angle_deg(URDF, side, joints, ended) > 3
    aimed = [q + d for q, d in zip(ended, module.droop(URDF, side, joints))]
    assert module.finger_angle_deg(URDF, side, joints, aimed) < 1.6


@pytest.mark.parametrize("weight,second", [(1., False), (.8, False), (1.25, False), (2., True)])
def test_an_arm_with_weight_points_in_one_go(agent, weight, second):
    """It rose, stopped about 7 deg low for a second or two and rose again in 18 of 19 pointings of the robot."""
    agent.mode.update(weight=weight, sag=0.)
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    assert reply["status"] == "command_completed" and reply["compensation"]["applied"] is second
    sent = [q[agent.elbow - 3] for on, q, _ in agent.packets if on]
    first, halts = sent.index(min(sent)), 0
    for a, b, c in zip(sent, sent[1:], sent[2:first + 1]):
        halts += abs(a - b) > 1e-6 and abs(b - c) < 1e-6 and b < 0
    assert halts == second
    if not second:
        assert reply["compensation"].get("finger_off_deg", 0.) <= 3 and reply["max_joint_error_deg"] < 3


def test_the_arm_aims_again_from_the_body_that_leaned_under_it(agent, geometry):
    control, vg = geometry
    arm = agent.agent
    point = [1., -.2, .1]
    start = vg.point_arm(URDF, "right", point, CONTROL)
    arm.target.update(joints_rad={**start["joints_rad"], "head_yaw_joint": 0., "head_pitch_joint": .2}, approximate_target_waist_xyz_m=point)
    agent.mode["lean"] = lean = (.05, .05, .03)
    reply = arm.request("execute_target", {"target": arm.target})
    assert reply["status"] == "command_completed" and reply["compensation"]["applied"] and reply["max_joint_error_deg"] < .1
    names = ["right_%s_joint" % part for part in control.ARM_NAMES]
    held = max((q for on, q, _ in agent.packets if on), key=lambda q: q[agent.elbow])   # with the sag on top of the command
    measured = dict(zip(control.JOINTS, held))
    measured["right_elbow_joint"] -= SAG

    def off(joints):
        """Between the finger and the object, both seen from the room."""
        T = transform(["waist_roll_joint", "waist_yaw_joint"] + names, dict(joints, waist_roll_joint=lean[0], waist_yaw_joint=lean[1]))
        turn = np.eye(4)
        turn[:2, :2] = [[math.cos(lean[2]), -math.sin(lean[2])], [math.sin(lean[2]), math.cos(lean[2])]]
        T = turn @ T
        line = vg.waist_to_body(point, dict.fromkeys(("waist_roll_joint", "waist_yaw_joint"), 0.), URDF) - (T[:3, 3] + CONTROL["ee_offset_m"] * T[:3, 0])
        return math.degrees(math.acos(T[:3, 0] @ line / np.linalg.norm(line)))
    assert off(start["joints_rad"]) > 2 and off(measured) < .5


def test_a_body_that_moved_much_is_no_reason_for_another_pose_of_the_arm(agent):
    arm = agent.agent
    state = {"waist_roll_rad": 0., "waist_yaw_rad": 0., "body_heading_deg": 0.}
    target = dict(arm.target, approximate_target_waist_xyz_m=[1., -.2, .1])
    assert arm.reaim(target, state, dict(state, waist_yaw_rad=1.)) is None
    assert arm.reaim(arm.target, state, state) is None   # an older caller sends no point


@pytest.mark.parametrize("rest,raised,ok", [(9.6, 10.457, True), (10.6, 12., True), (0., 10.6, False), (9.6, 20., False), (15.5, 15.5, False)])
def test_the_waist_may_sway_a_little_outside_its_band_while_the_arm_points(agent, rest, raised, ok):
    arm = agent.agent
    agent.mode.update(rest_yaw=math.radians(rest), lean=(0., math.radians(raised), 0.))
    if ok:
        assert arm.request("execute_target", {"target": arm.target})["status"] == "command_completed"
    else:
        with pytest.raises(ValueError, match="waist yaw outside"):
            arm.request("execute_target", {"target": arm.target})
    assert arm.point_band is None and arm.goal is None   # afterwards the usual band counts again
    with pytest.raises(ValueError, match="waist yaw outside -10"):
        arm.reader.require_safe_waist({"waist_yaw_rad": math.radians(10.457)})


def test_an_arm_that_sways_a_little_is_still_corrected(agent):
    agent.mode["sway"] = .012   # more than the half degree of a quiet arm
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    assert reply["compensation"]["applied"] is True and reply["max_joint_error_deg"] < 1.2


def background(agent):
    errors = []

    def work():
        try:
            agent.agent.request("execute_target", {"target": agent.agent.target})
        except Exception as exc:
            errors.append(str(exc))
    thread = threading.Thread(target=work)
    thread.start()
    end = time.monotonic() + 5
    while not any(on for on, _, _ in agent.packets) and time.monotonic() < end:
        time.sleep(.01)
    time.sleep(.4)
    return thread, errors


@pytest.mark.parametrize("how,message", [("cancel", "target cancelled"), ("takeover", "release R2+X/Quest"), ("stick", "operator moved the stick")])
def test_cancel_and_takeover_stop_the_stream_and_are_an_error(agent, how, message):
    thread, errors = background(agent)
    if how == "cancel":
        assert agent.agent.request("release", {}) == {"status": "released"}
    elif how == "stick":
        agent.mode["stick"] = True
    else:
        agent.mode["error"] = "object search requires armed R2+A locomotion; release R2+X/Quest"
    thread.join(5)
    assert errors and message in errors[0] and agent.agent.goal is None and agent.packets[-1][0] == 0
    sent = len(agent.packets)
    time.sleep(.15)
    assert len(agent.packets) == sent or all(not on for on, _, _ in agent.packets[sent:])


@pytest.mark.parametrize("point,desk,lifted", [([.8, -.1, .08], False, True), ([1.2, -.1, .08], False, False), ([.8, -.1, -.6], False, False),
                                               ([1.2, -.1, .08], True, True), (None, False, False), (None, True, True)])
def test_the_arm_lifts_first_only_near_something_raised_or_at_a_desk(agent, geometry, point, desk, lifted):
    still = {"waist_roll_rad": 0., "waist_yaw_rad": 0.}
    waist = None if point is None else geometry[1].body_to_waist(point, {"waist_roll_joint": 0., "waist_yaw_joint": 0.}, URDF)
    assert (agent.agent.lift(dict(agent.agent.target, approximate_target_waist_xyz_m=waist, at_desk=desk), still) is not None) == lifted


@pytest.mark.parametrize("side", ["left", "right"])
def test_the_lifted_way_has_no_stop_and_no_step_and_keeps_the_limits(geometry, side):
    module, first = agent_module(), 5 if side == "right" else 0
    control = json.loads((APP / "agent/target_control/config.json").read_text())   # the limits of the robot
    start = CONTROL["default_arm_rad"] + [0., 0.]
    via, end = list(start), list(start)
    end[first:first + 5], end[10:] = [-.95, -.2 if first else .2, 0., 1.05, 0.], [.3, .2]
    via[first:first + 5], via[10:] = module.LIFT_RAD[side], end[10:]
    duration, at = module.bend(start, via, end, control)
    assert duration < 2.1 and at(0.) == pytest.approx(start) and at(duration) == pytest.approx(end) and at(99.) == pytest.approx(end)

    def check(way, total):
        h = total / 2000
        speed = np.diff([way(i * h) for i in range(2001)], axis=0) / h
        change = np.diff(speed, axis=0) / h
        assert abs(speed[:, :10]).max() <= 3.01 and abs(change[:, :10]).max() <= 10.1
        assert abs(speed[:, 10:]).max() <= .71 and abs(change[:, 10:]).max() <= 1.45
        assert abs(np.diff(change, axis=0)).max() < .4 and max(abs(speed[0]).max(), abs(speed[-1]).max()) < .02
        return abs(speed).max(axis=1)
    assert check(at, duration)[200:1800].min() > .15   # it never comes to rest on the way
    for reached in (part * duration for part in (.1, .3, .6, .85)):
        back, returning = module.turn_back(at, reached, control)
        assert returning(0.) == pytest.approx(at(reached)) and returning(back) == pytest.approx(start) and back < reached + 2.5
        h = 1e-3
        assert np.subtract(returning(h), returning(0.)) / h == pytest.approx(np.subtract(at(reached + h), at(reached)) / h, abs=.05)
        speeds = np.diff([returning(i * back / 2000) for i in range(2001)], axis=0) / (back / 2000)
        assert abs(speeds[:, :10]).max() <= 3.07 and abs(np.diff(speeds, axis=0)[:, :10]).max() / (back / 2000) <= 10.5
        assert abs(speeds[int(2000 * (back - reached * .8) / back):, :10]).max() <= 2.51   # on the way back


@pytest.mark.parametrize("lifted", [False, True])
def test_the_arm_rises_at_3_and_returns_at_2_5_rad_s_with_and_without_the_lift(agent, lifted):
    limits = json.loads((APP / "agent/target_control/config.json").read_text())
    agent.agent.cfg.update({key: limits[key] for key in limits if key.startswith(("arm_", "max_", "ramp_"))})   # the limits of the robot
    names = list(agent.module.ARM_JOINTS[5:])
    via = dict(zip(names, agent.module.LIFT_RAD["right"])) if lifted else None
    far = dict(zip(names, [-1.7, -.2, 0., .9, 0.]))   # long enough to reach the speed limit

    def peak(goal):
        start, end, _, duration, _, way = goal
        rows = [way(i * duration / 2000) if way else agent.module.interpolate(start, end, i * duration / 2000, duration) for i in range(2001)]
        assert abs(np.diff(rows, n=2, axis=0)[:, :10]).max() / (duration / 2000) ** 2 <= 10.1
        return abs(np.diff(rows, axis=0)[:, :10]).max() / (duration / 2000)
    up = agent.agent.set_joints(far, via=via)
    down = agent.agent.set_joints(dict(zip(agent.module.ARM_JOINTS, CONTROL["default_arm_rad"])), follow=up, via=via, back=True)
    assert 2.4 < peak(up) <= 3.01 and 2.2 < peak(down) <= 2.51
    agent.agent.release()


def slow_desk(agent):
    agent.agent.target["at_desk"] = True
    agent.agent.cfg.update(arm_max_velocity_rad_s=2.6, arm_max_acceleration_rad_s2=12., hold_s=.6)


@pytest.mark.parametrize("desk", [False, True])
def test_a_held_arm_is_never_commanded_far_ahead_and_goes_back(agent, desk):
    if desk:
        slow_desk(agent)
    agent.agent.cfg.update(arm_max_velocity_rad_s=2.6, arm_max_acceleration_rad_s2=12.)
    agent.mode["wall"], shoulder = -.2, agent.elbow - 3
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    held = [q for on, q, _ in agent.packets if on]
    assert reply["status"] == "arm_stuck" and agent.agent.goal is None and agent.agent.pointing is None and agent.agent.guard is None
    assert min(q[shoulder] for q in held) >= -.2 - agent.module.STUCK_RAD - 1e-4 and agent.packets[-1][0] == 0
    assert held[-1][:10] == pytest.approx(CONTROL["default_arm_rad"], abs=.05)
    assert max(abs(b - a) for p, q in zip(held, held[1:]) for a, b in zip(p[:10], q[:10])) < .3


def test_a_free_arm_that_only_follows_late_is_not_called_stuck(agent):
    """At 2.2 rad/s the free arm was more than STUCK_RAD behind for 0.3 s: it went back and the robot said that its arm was caught (2026-12-28)."""
    slow_desk(agent)
    agent.mode.update(lag_s=.2, sag=0.)
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    assert reply["status"] == "command_completed" and reply["max_joint_error_deg"] < 5


def test_an_arm_that_is_pushed_away_slowly_is_still_stuck(agent):
    slow_desk(agent)
    agent.mode.update(wall=-.2, gives=math.radians(4.))
    assert agent.agent.request("execute_target", {"target": agent.agent.target})["status"] == "arm_stuck"


def test_an_arm_that_never_moved_is_not_called_stuck(agent):
    agent.mode["wall"] = CONTROL["default_arm_rad"][5]
    assert agent.agent.request("execute_target", {"target": agent.agent.target})["status"] == "command_completed"


def test_at_a_desk_the_arm_goes_and_returns_over_the_lift(agent):
    slow_desk(agent)
    assert agent.agent.request("execute_target", {"target": agent.agent.target})["status"] == "command_completed"
    elbow = [q[agent.elbow] for on, q, _ in agent.packets if on]
    top = elbow.index(max(elbow))
    assert min(elbow[:top]) < 0 and min(elbow[top:]) < 0 and elbow[-1] == pytest.approx(.87, abs=.02)
    assert max(abs(b - a) for a, b in zip(elbow, elbow[1:])) < .15 and agent.packets[-1][0] == 0


@pytest.mark.parametrize("phase", ["moving", "holding"])
def test_a_cancel_at_a_desk_returns_over_the_lift_before_the_release(agent, phase):
    slow_desk(agent)
    thread, errors = background(agent)
    end = time.monotonic() + 10
    shoulder = agent.elbow - 3
    while time.monotonic() < end and not (agent.agent.pointing["phase"] == "holding" if phase == "holding" else agent.packets[-1][1][shoulder] < -.3):
        time.sleep(.01)
    assert agent.agent.pointing["phase"] == phase and agent.agent.request("lower", {}) == {"status": "lowering"}
    asked = time.monotonic()
    thread.join(10)
    after = [(on, q) for on, q, at in agent.packets if at >= asked]
    held = [q for on, q in after if on]
    assert errors == ["target cancelled"] and agent.agent.goal is None and agent.agent.pointing is None
    assert held[-1][:10] == pytest.approx(CONTROL["default_arm_rad"], abs=.05) and after[-1][0] == 0
    assert min(q[agent.elbow] for q in held) < 0 and max(abs(b - a) for p, q in zip(held, held[1:]) for a, b in zip(p[:10], q[:10])) < .15
    assert agent.agent.request("lower", {}) == {"status": "released"}   # nothing is up any more


@pytest.mark.parametrize("how", ["stick", "release"])
def test_the_stick_and_a_release_still_stop_a_lowering_arm_at_once(agent, how):
    slow_desk(agent)
    thread, errors = background(agent)
    agent.agent.request("lower", {})
    time.sleep(.1)
    if how == "stick":
        agent.mode["stick"] = True
    else:
        agent.agent.request("release", {})
    asked = time.monotonic()
    thread.join(3)
    assert errors and not any(on and at > asked + .12 for on, _, at in agent.packets) and agent.packets[-1][0] == 0


def test_a_cancel_of_a_direct_pointing_releases_at_once(agent):
    thread, errors = background(agent)
    assert agent.agent.request("lower", {}) == {"status": "released"}
    thread.join(5)
    assert errors and agent.agent.goal is None


def test_a_release_between_two_ramps_ends_the_motion(agent):
    goal = agent.agent.set_joints(agent.agent.target["joints_rad"])
    agent.agent.release()
    with pytest.raises(InterruptedError):
        agent.agent.set_joints(agent.agent.target["joints_rad"], follow=goal)
    assert agent.agent.goal is None


def test_an_old_pointing_can_neither_overwrite_nor_release_a_new_goal(agent):
    thread, errors = background(agent)
    agent.agent.request("release", {})
    new = agent.agent.set_joints({"head_yaw_joint": .1})   # at once: the old thread has not noticed the release yet
    thread.join(5)
    assert errors and agent.agent.goal is new and agent.agent.pointing is None
    with pytest.raises(agent.module.Superseded):
        agent.agent.set_joints(agent.agent.target["joints_rad"], follow=(None, None))


def test_the_hold_ends_by_itself_when_nobody_lowers_the_arm(agent, monkeypatch):
    monkeypatch.setattr(agent.module, "HOLD_LIMIT_S", 3.)
    thread, errors = background(agent)
    while agent.agent.request("pointing", {})["phase"] != "holding":
        time.sleep(.01)
    lease = agent.agent.last_rpc
    began = time.monotonic()
    agent.agent.request("hold", {"seconds": 1000})
    thread.join(8)
    assert not thread.is_alive() and errors == [] and 2.9 < time.monotonic() - began < 4.5
    agent.agent.last_rpc = lease
    agent.agent.request("pointing", {}), agent.agent.request("hold", {"seconds": 1})
    assert agent.agent.last_rpc == lease   # watching a pointing never renews the lease of a body turn


def test_the_sticks_are_read_like_the_controller_reads_them():
    module = agent_module()
    packet = lambda lx=0., rx=0., ry=0., ly=0.: list(struct.pack("<2sH5f16x", b"\x55\x51", 0, lx, rx, ry, 0., ly))
    layout = (ROOT / "controller/src/input/GamepadR3.hpp").read_text()
    assert "float lx, rx, ry, L2, ly;" in layout and "std::abs(value) > 0.05f" in layout
    assert not module.stick_moved(packet(.049, -.049, 1., .049)) and not module.stick_moved([0] * 40)   # ry does not walk
    assert all(module.stick_moved(packet(**{axis: value})) for axis in ("lx", "rx", "ly") for value in (.06, -.3, math.nan))


def test_motion_since_a_look():
    motion = agent_module().Motion()
    now = time.monotonic()
    for i in range(40):
        motion.add(now - 2 + i * .05, 10. if i < 20 else 16., i == 10)
    assert motion.since(now - 1.6)["stick"] is True and motion.since(now - 1.)["stick"] is False
    assert motion.since(now - 1.1)["turned_deg"] == pytest.approx(6.) and motion.since(now - 5)["turned_deg"] is None


def test_a_lease_that_expired_during_the_walk_does_not_block_the_pointing(agent):
    agent.agent.last_rpc -= 40
    end = time.monotonic() + 2
    while agent.agent.last_error is None and time.monotonic() < end:
        time.sleep(.01)
    assert agent.agent.last_error
    agent.agent.request("release", {})
    time.sleep(.1)
    assert agent.agent.last_error is None


# ---------------------------------------------------------------- the sentence, while the arm is on the object
class Live:
    """Real voice tool, service, backend and arm agent. Only the walk, the arm and the speaker (its marker file) are scripted."""

    def __init__(self, robot, agent, tmp_path, monkeypatch, action="approach"):
        self.robot, self.agent, self.marker, self.said, self.action = robot, agent, tmp_path / "voice_speaking", [], action
        robot.look["age"] = .3
        time.sleep(.8)   # the agent has watched the body since before the look

        def call(payload, port=5572, timeout_s=55):
            if payload["method"] != "pointing":
                robot.log.append(payload["method"])
            try:
                return agent.agent.request(payload["method"], payload.get("params", {}))
            except agent.module.Superseded as exc:
                raise RuntimeError(str(exc))
            except Exception as exc:
                agent.agent.release()
                raise RuntimeError(str(exc))
        monkeypatch.setattr(local_bridge, "call_agent", call)
        robot.backend.VOICE_MARKER = str(self.marker)
        robot.backend.check_inputs = lambda task, cancel: None
        monkeypatch.setattr(service, "teleop_start_state", lambda path: "off")
        self.hub = service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute", "task_timeout_s": 300}, robot.backend)
        monkeypatch.setattr(overlay, "call", lambda path, payload: self.hub.route(path, json.loads(json.dumps(payload)))[1])

        async def told(result):
            self.said.append((time.monotonic(), result, self.hub.active is not None))
        params = SimpleNamespace(arguments={"query": "quả bóng"}, tool_call_id="r1", result_callback=told)
        self.voice = threading.Thread(target=lambda: asyncio.run(overlay.invoke(params, action)))

    def speak(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.marker.touch()
            time.sleep(.02)
        self.marker.unlink()
        return time.monotonic()

    def finish(self):
        self.voice.join(15)
        end = time.monotonic() + 15
        while self.hub.active and time.monotonic() < end:
            time.sleep(.01)
        assert not self.voice.is_alive() and self.hub.active is None
        return next(reversed(self.hub.results.values()))

    def up_at(self, moment):
        """Is the last command before `moment` the pointing arm?"""
        on, q, _ = [p for p in self.agent.packets if p[2] <= moment][-1]
        return bool(on) and q[self.agent.elbow] == pytest.approx(self.aim(), abs=.1)

    def aim(self):
        elbows = [q[self.agent.elbow] for on, q, _ in self.agent.packets if on]
        return max(elbows, key=lambda q: abs(q - elbows[0]))   # the farthest from where it hung: up, or bent back when the object stands on something


@pytest.fixture
def live(robot, agent, tmp_path, monkeypatch):
    def make(action="approach"):
        made = robot()
        made.look["point"] = [1.0, -.05, -.1]   # to the right: the scripted elbow is the right one
        if action == "find_and_point":
            plan = made.backend._point_plan(made.look["point"], dict(made.arm, waist_roll_rad=0., waist_yaw_rad=0.))

            def search(task, cancel, face_only):
                assert face_only is False
                time.sleep(.3)
                try:
                    return {"status": "found", "action": made.backend._agent("execute_target", 55, target=plan)}
                except RuntimeError as exc:
                    return {"status": "cancelled" if cancel.is_set() else "failed", "answer": str(exc)}
            made.backend._search = search
        return Live(made, agent, tmp_path, monkeypatch, action)
    return make


@pytest.mark.parametrize("action,sentences", [("approach", ARRIVED), ("find_and_point", sayings.FOUND["found"])])
def test_the_sentence_starts_with_the_arm_and_the_arm_waits_for_its_end(live, action, sentences):
    live = live(action)
    live.voice.start()
    live.voice.join(15)
    (told, result, active), = live.said
    sentence = result["answer"]
    assert sentence in sentences and set(result) == {"status", "answer", "task_id"} and active
    assert live.agent.agent.pointing["phase"] == "moving"
    time.sleep(.3)   # the speech service needs a moment
    quiet = live.speak(8.)
    task = live.finish()
    started = next(at for on, _, at in live.agent.packets if on)
    assert abs(started - told) < 1 and not any(on and at <= told and q[live.agent.elbow] == pytest.approx(live.aim(), abs=.1)
                                               for on, q, at in live.agent.packets)   # with the start of the arm, not after its arrival
    assert live.up_at(quiet)                                           # arm on target until the end of the speech, then return
    assert not live.up_at(quiet + 1.) and live.agent.packets[-1][0] == 0
    assert len(live.said) == 1 and task["result"]["answer"] == sentence   # said once, although the task ends with the same answer
    assert "correction" not in task["result"]
    if action == "approach":
        assert task["result"]["pointing"]["speech_heard"] is True and task["result"]["pointing"]["held_s"] > 3.5


@pytest.mark.parametrize("voice", ["silent", "stuck"])
def test_the_arm_comes_down_without_a_voice_and_with_one_that_never_ends(live, voice, monkeypatch):
    live = live()
    monkeypatch.setattr(backends.Narration, "START_S", 2.2)
    monkeypatch.setattr(backends.Narration, "HOLD_S", 4.)
    live.voice.start()
    live.voice.join(15)
    if voice == "stuck":
        live.marker.touch()
        import os
        os.utime(live.marker, (time.time() + 60,) * 2)   # fresh for ever
    pointing = live.finish()["result"]["pointing"]
    assert pointing["status"] == "pointed" and pointing["speech_heard"] is (voice == "stuck")
    low, high = {"silent": (2., 3.3), "stuck": (3.6, 4.6)}[voice]
    assert low < pointing["held_s"] < high and len(live.said) == 1


def test_a_cancel_during_the_sentence_lowers_the_arm_at_once(live):
    live = live()
    live.voice.start()
    live.voice.join(15)
    speaker = threading.Thread(target=live.speak, args=(2.,))
    speaker.start()
    time.sleep(.3)
    began = time.monotonic()
    live.hub.cancel()
    task = live.finish()
    assert time.monotonic() - began < 1 and task["status"] == "cancelled" and task["result"]["answer"] == "Mình dừng rồi."
    assert live.agent.packets[-1][0] == 0 and len(live.said) == 1 and live.robot.backend.pointing is False
    speaker.join()


def test_a_cancel_just_before_the_sentence_is_told_leaves_only_the_stop(live, monkeypatch):
    live = live()
    route = live.hub.route

    def slow(path, payload):   # the voice side asks only after the sentence was handed over and the task was cancelled
        if path.startswith("/status") and live.hub.active and not live.hub.active["cancel"].is_set():
            while "say" not in live.hub.active["task"]:
                time.sleep(.01)
            live.hub.cancel()
        return route(path, payload)
    live.hub.route = slow
    live.voice.start()
    live.finish()
    assert [r["answer"] for _, r, _ in live.said] == ["Mình dừng rồi."]


def test_waiting_for_the_end_of_a_task_also_ends_when_there_is_something_to_say(live):
    live = live()
    live.voice.start()
    while not live.hub.active:
        time.sleep(.01)
    state = live.hub.wait_status(live.hub.active["task"]["task_id"], 20000)
    assert state["active"] and state["say"]["answer"] in ARRIVED
    live.hub.cancel()
    live.finish()


@pytest.mark.parametrize("action", ["approach", "find_and_point"])
def test_an_arm_that_does_not_follow_comes_down_at_once_and_is_corrected(live, action):
    live = live(action)
    live.agent.mode["sag"] = .5   # 29 degrees
    live.voice.start()
    result = live.finish()["result"]
    assert result["correction"] in sayings.ARM_STUCK
    assert len(live.said) == 1 and "chưa được" not in live.said[0][1]["answer"]   # the early sentence; the correction comes after the task
    assert "hold" not in live.robot.log and live.agent.packets[-1][0] == 0   # the arm agent took the arm back itself
    if action == "approach":
        assert result["answer"] == result["correction"]
        assert result["pointing"]["status"] == "stuck"


# ---------------------------------------------------------------- the sentence at the start of a body turn
def turning(live, tmp_path, then):
    """A search that accepts an object and turns to it for .6 s. `then` "found" points, any other status ends the search with it."""
    found, running = live.robot.backend._search, tmp_path / "running"
    running.mkdir()

    def search(task, cancel, face_only):
        if task["query"] != "quả bóng":
            return {"status": "not_found_in_observed_views"}
        live.robot.backend.search = SimpleNamespace(ACTIVE={"output": running, "cancel": running / "cancel"})
        try:
            with (running / "events.jsonl").open("w") as log:
                for state in ("REST_ARMS", "TARGET_NEEDS_STEPS", "TARGET_TURN"):
                    time.sleep(.2)
                    log.write(json.dumps({"round": 1, "state": state}) + "\n")
                    log.flush()
                live.turned_at = time.monotonic()
                if cancel.wait(.6):
                    return {"status": "cancelled", "answer": "Mình dừng rồi."}
        finally:
            live.robot.backend.search.ACTIVE = None
        return found(task, cancel, face_only) if then == "found" else {"status": then, "answer": "Câu của phần tìm."}
    live.robot.backend._search = search
    return live


def says_that_it_turns(live):
    """Runs the voice call to its end: the find is announced at the turn, before the arm gets any command."""
    live.voice.start()
    live.voice.join(15)
    (told, result, active), = live.said
    assert result["answer"] == sayings.TURNING and result["status"] == "found" and active
    assert 0 <= told - live.turned_at < .5 and not any(on for on, _, _ in live.agent.packets)


def test_a_turn_to_the_object_is_announced_and_the_pointing_speaks_when_holding(live, tmp_path):
    live = turning(live("find_and_point"), tmp_path, "found")
    offered, after, progress = [], [], live.robot.backend.run
    live.robot.backend.run = lambda task, cancel, tell, *more: progress(
        task, cancel, lambda state: (
            offered.append(state["say"]["answer"]) if "say" in state else None,
            after.append(state["say_after"]["answer"]) if "say_after" in state else None,
            tell(state)), *more)
    says_that_it_turns(live)
    live.speak(1.)
    result = live.finish()["result"]
    assert result["status"] == "found" and "correction" not in result and any(on for on, _, _ in live.agent.packets)
    assert offered == [sayings.TURNING] and after == [result["answer"]] and len(live.said) == 1
    assert live.hub.snapshot(live.hub.active["task"]["task_id"] if live.hub.active else next(reversed(live.hub.results)))["say_after"]["answer"] == result["answer"]


def test_a_waist_turn_in_search_announces_the_object_only_once(live, tmp_path):
    live = live("find_and_point")
    found, running = live.robot.backend._search, tmp_path / "running"
    running.mkdir()

    def search(task, cancel, face_only):
        live.robot.backend.search = SimpleNamespace(ACTIVE={"output": running, "cancel": running / "cancel"})
        try:
            with (running / "events.jsonl").open("w") as log:
                log.write(json.dumps({"round": 1, "state": "WAIST_TO_TARGET"}) + "\n")
                log.flush()
                time.sleep(.2)
        finally:
            live.robot.backend.search.ACTIVE = None
        return found(task, cancel, face_only)

    live.robot.backend._search = search
    offered, after, progress = [], [], live.robot.backend.run
    live.robot.backend.run = lambda task, cancel, tell, *more: progress(
        task, cancel, lambda state: (
            offered.append(state["say"]["answer"]) if "say" in state else None,
            after.append(state["say_after"]["answer"]) if "say_after" in state else None,
            tell(state)), *more)
    live.voice.start()
    live.voice.join(15)
    live.speak(1.)
    result = live.finish()["result"]
    assert result["status"] == "found" and "correction" not in result
    assert offered == [result["answer"]] and after == [] and len(live.said) == 1
    snap = live.hub.snapshot(next(reversed(live.hub.results)))
    assert "say_after" not in snap and "say_phase" not in snap


def test_service_accepts_say_after_only_after_turning(robot, tmp_path):
    made = robot()
    status = tmp_path / "status.env"
    status.write_text("high_alive=1\nhigh_teleop=0\nhigh_armed=1\nupdated_monotonic_ms=%d\n" % (time.monotonic() * 1000))
    made.backend.check_inputs = lambda task, cancel: None

    def run_case(first_phase, first_text, second_text):
        done = threading.Event()
        def run(task, cancel, progress, *more):
            progress({"phase": first_phase, "say": {"status": "found", "answer": first_text}})
            progress({"phase": "pointing", "say_after": {"status": "found", "answer": second_text}})
            done.wait(2)
            return {"status": "found", "answer": second_text}
        made.backend.run = run
        hub = service.Coordinator({"runs_dir": str(tmp_path / ("runs_" + first_phase + "_" + str(first_text == second_text))),
                                   "mode": "execute", "task_timeout_s": 30, "owner_status": str(status)}, made.backend)
        tid = hub.submit({"action": "find_and_point", "query": "ghế", "request_id": "r1"})[1]["task_id"]
        time.sleep(.15)
        snap = hub.snapshot(tid)
        done.set()
        hub.active["thread"].join(2)
        return snap

    assert "say_after" not in run_case("pointing", "Thấy rồi.", "Thấy rồi.")
    assert "say_after" not in run_case("pointing", "Thấy rồi.", "Ở hướng này.")
    assert "say_after" not in run_case("turning", sayings.TURNING, sayings.TURNING)
    assert run_case("turning", sayings.TURNING, "Ở hướng này.")["say_after"]["answer"] == "Ở hướng này."


@pytest.mark.parametrize("status,text", [("target_lost_after_recenter", backends.AFTER_TURN["target_lost_after_recenter"]),
                                         ("target_unreachable", "Câu của phần tìm."), ("failed", sayings.NOT_POINTED)])
def test_an_object_that_is_not_confirmed_after_the_turn_is_corrected(live, tmp_path, status, text):
    live = turning(live("find_and_point"), tmp_path, status)
    says_that_it_turns(live)
    result = live.finish()["result"]
    assert result["status"] == status and result["correction"] in (text if isinstance(text, tuple) else (text,))
    assert "thấy rồi" not in result["correction"].lower()
    assert len(live.said) == 1 and not any(on for on, _, _ in live.agent.packets)


def test_an_arm_that_does_not_follow_after_the_turn_is_corrected(live, tmp_path):
    live = turning(live("find_and_point"), tmp_path, "found")
    live.agent.mode["sag"] = .5
    says_that_it_turns(live)
    assert live.finish()["result"]["correction"] in sayings.ARM_STUCK


@pytest.mark.parametrize("how", ["replaced", "cancelled"])
def test_a_turn_that_another_order_ends_is_not_corrected(live, tmp_path, how):
    live = turning(live("find_and_point"), tmp_path, "target_lost_after_recenter")
    says_that_it_turns(live)
    first = live.hub.active["task"]["task_id"]
    if how == "replaced":
        code, reply = live.hub.route("/tasks", {"action": "find_and_point", "query": "cái ghế", "request_id": "r2", "replace": True})
        assert code == 202 and reply["replaces"] == first
    else:
        live.hub.cancel()
    end = time.monotonic() + 10
    while (live.hub.active or live.hub.pending) and time.monotonic() < end:
        time.sleep(.01)
    old = live.hub.results[first]
    assert old["status"] == "cancelled" and "correction" not in json.dumps(old) and ("replaced_by" in old) is (how == "replaced")
    assert len(live.said) == 1


def test_without_a_turn_a_search_that_ends_without_a_find_has_no_correction(live):
    live = live("find_and_point")
    live.robot.backend._search = lambda task, cancel, face_only: {"status": "not_found_in_observed_views"}
    live.voice.start()
    result = live.finish()["result"]
    assert "correction" not in result and [r["answer"] for _, r, _ in live.said] == [result["answer"]]


def test_another_sentence_that_still_plays_is_not_taken_for_ours(tmp_path):
    asked, marker = [], tmp_path / "marker"
    marker.touch()
    answers = {"pointing": {"phase": "holding", "max_joint_error_deg": 1.}}
    narration = backends.Narration(lambda method, **p: asked.append((method, p)) or answers.get(method), lambda: asked.append("say"), marker)
    narration.step(), narration.step()
    marker.unlink()
    narration.step(), narration.step()
    assert asked[1:] == [("hold", {"seconds": 10.}), "say"] and not narration.done and not narration.heard
    marker.touch()
    narration.step()
    marker.unlink()
    narration.step()
    assert narration.heard and narration.done and asked[-1] == ("hold", {"seconds": 0})


def test_the_speaking_marker_is_the_one_hb_voice_writes():
    source = (ROOT / "voice/hb_voice/output.py").read_text()
    assert 'speaking_marker_path: str | Path = "%s"' % backends.RobotBackends.VOICE_MARKER in source
    assert float(re.search(r"_marker_refresh_s = ([\d.]+)", source)[1]) < 1.


# ---------------------------------------------------------------- the installed agent and the measured range
def test_the_unit_runs_the_maintained_agent():
    unit = (ROOT / "integration/systemd/r1-p5-agent.service.in").read_text()
    program = re.search(r"^ExecStart=/usr/bin/python3 @HB_ROOT@/(\S+) serve ", unit, re.M)[1]
    assert program == "assistant/app/agent/robot_agent.py" and (ROOT / program).is_file()
    assert "WorkingDirectory=@HB_ROOT@/assistant/app/agent\n" in unit
    assert not list((ROOT / "object_search").rglob("robot_agent.py"))
    for name in json.loads((ROOT / "object_search/manifest.json").read_text())["files_sha256"]:
        assert (ROOT / "object_search" / name).is_file(), name
    installer = (ROOT / "integration/scripts/install_assistant.sh").read_text()
    enable = installer[installer.index("\nenable() {"):installer.index("\ndisable() {")]
    order = [enable.index(step) for step in ("    disarmed\n", "    check\n", "render_agent_unit >", "daemon-reload", "restart r1-p5-agent")]
    assert order == sorted(order)
    for name in ("integration/scripts/install_assistant.sh", "teleop/scripts/install_robot_runtime.sh"):
        assert "object_search/agent" not in (ROOT / name).read_text()


def test_the_installer_checks_what_the_agent_imports(tmp_path):
    installer = (ROOT / "integration/scripts/install_assistant.sh").read_text()
    names = re.search(r"/usr/bin/python3 -c \\\n\s+'import ([^']+)'", installer)[1].split(", ")
    assert names[:2] == ["robot_agent", "vision_geometry"] and "unitree_sdk2py.core.channel" in names
    command = [sys.executable, "-c", "import robot_agent, vision_geometry"]
    assert subprocess.run(command, cwd=APP / "agent", env={"PYTHONDONTWRITEBYTECODE": "1"}).returncode == 0
    (tmp_path / "numpy.py").write_text("raise ImportError('no numpy')")
    assert subprocess.run(command, cwd=APP / "agent", env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(tmp_path)}, stderr=subprocess.DEVNULL).returncode != 0


@pytest.mark.parametrize("name", ["agent/robot_agent.py", "agent/feedback.py", "agent/capture_observation.py", "agent/target_control/control.py",
                                  "agent/target_control/droop.py",
                                  "experiments/r1_target_control/vision_geometry.py"])
def test_the_agent_parses_on_the_python_of_the_robot(name):
    ast.parse((APP / name).read_text(), feature_version=(3, 8))


def test_an_assumed_range_shows_in_the_result_and_in_the_log(robot, tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(APP / "experiments/r1_object_grounding/p4_search"))
    spec = importlib.util.spec_from_file_location("p4_backends", APP / "experiments/r1_object_grounding/p4_search/backends.py")
    p4 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(p4)
    out = tmp_path / "view"
    out.mkdir()
    (out / "pipeline.json").write_text('{"status": "planned"}')
    (out / "target.json").write_text(json.dumps({"observation_id": "o", "range_source": "assumed_not_measured", "range_used_m": 1.5,
                                                 "range_fallback_reason": "floor_unavailable"}))
    pipeline = p4.PipelineBackend(SimpleNamespace(rpc=lambda method, **_: {"status": "command_completed"}), tmp_path)
    pipeline.plans["o"] = out
    robot = robot()
    robot.backend._search = lambda *_, **__: {"status": "found", "action": pipeline.act({"observation_id": "o"})}
    result = robot.backend.run({"action": "find_and_point", "query": "x"}, robot.cancel, lambda state: None)
    assert result["action"]["range_used_m"] == 1.5 and result["range_fallback_reason"] == "floor_unavailable"
    assert "assumed range" in capsys.readouterr().err
