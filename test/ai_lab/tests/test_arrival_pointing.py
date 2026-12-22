"""After every arrival the robot points at the object where the final standing look measured it.

The backend tests run the real RobotBackends and the real pointing planner; the walk's rounds and the arm agent are scripted.
The agent tests run the real arm agent and its sender thread against an arm that hangs below its command.
"""
import fcntl
import importlib.util
import json
import math
from pathlib import Path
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
sys.path[:0] = [str(APP), str(ROOT / "assistant/runtime"), str(Path(__file__).resolve().parent)]
from experiments.r1_object_grounding.p6_onboard import local_bridge  # noqa: E402
from r1_assistant import backends, service  # noqa: E402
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
        self.arm = {"q": CONTROL["default_arm_rad"] + [0., 0.], "waist_roll_rad": .04, "waist_yaw_rad": -.08}
        self.answers = {"release": {"status": "released"}, "state": self.arm, "execute_target": {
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
        with self.lock:
            self.log.append(method)
        if method == "execute_target":
            self.target = payload["params"]["target"]
            self.executing.set()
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


def not_pointed(result, kind):
    assert result["status"] == "estimated_goal" and result["pointing"]["status"] == kind and result["pointing"]["reason"]
    assert result["pointing_accuracy_verified"] is False
    assert result["answer"] == "Tới nơi rồi nè, " + backends.RobotBackends.POINT_ANSWERS[kind]


def test_an_arrival_is_followed_by_pointing_after_the_walk_gave_up_its_owner(robot, geometry):
    robot = robot()
    result = robot.run()
    assert robot.log == ["walk", "permits", "release", "state", "execute_target", "release"]
    assert result["status"] == "estimated_goal" and result["pointing"]["status"] == "pointed"
    assert result["answer"] == "Tới nơi rồi nè, nó đây nè." and result["pointing_accuracy_verified"] is False
    assert robot.backend.pointing is False
    # The planned finger ray passes through the measured body point, by independent forward kinematics from the pelvis.
    control, _ = geometry
    side, joints = robot.target["selected_arm"], dict(robot.target["joints_rad"], waist_roll_joint=.04, waist_yaw_joint=-.08)
    T = transform(["waist_roll_joint", "waist_yaw_joint"] + ["%s_%s_joint" % (side, part) for part in control.ARM_NAMES], joints)
    axis = T[:3, 0]
    line = np.array(robot.look["point"]) - (T[:3, 3] + CONTROL["ee_offset_m"] * axis)
    assert math.degrees(math.acos(axis @ line / np.linalg.norm(line))) < 1
    control.validate_target(robot.target["joints_rad"], control.limits(URDF, CONTROL))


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


def test_an_object_on_the_floor_is_pointed_at_with_the_head_at_its_limit(robot, geometry):
    control, _ = geometry
    robot = robot()
    robot.look["point"] = [1., 0., -.6]
    assert robot.run()["pointing"]["status"] == "pointed"
    assert robot.target["joints_rad"]["head_pitch_joint"] == pytest.approx(control.limits(URDF, CONTROL)["head_pitch_joint"][1])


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


def test_an_unconfirmed_release_keeps_the_task_until_recovery_confirms_it(robot, tmp_path):
    robot = robot()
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


# ---------------------------------------------------------------- the arm agent
SAG = .06


@pytest.fixture
def agent(geometry, monkeypatch, tmp_path):
    """The real agent. Its arm follows every packet but hangs SAG below on one joint; `packets` is what it sent to the owner."""
    path = APP / "agent/robot_agent.py"
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("arrival_robot_agent", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    control = geometry[0]
    packets, mode = [], {"error": None}
    index = control.JOINTS.index("right_elbow_joint")

    class State:
        require_safe_waist = module.RobotState.require_safe_waist

        def __init__(self, interface):
            pass

        def latest(self):
            q = list(packets[-1][1]) if packets and packets[-1][0] else CONTROL["default_arm_rad"] + [0., 0.]
            q[index] -= SAG if packets and packets[-1][0] else 0.
            return {"q": q, "waist_yaw_rad": 0., "waist_roll_rad": 0., "body_heading_deg": 0.}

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
    monkeypatch.setattr(module, "require_walk_search_mode", permitted)
    monkeypatch.setattr(module, "runtime_info", lambda root, cfg: {"urdf": str(URDF), "policy_sha256": CONTROL["policy_sha256"]})
    monkeypatch.setattr(module, "open", lambda name, how: open(tmp_path / "sender.lock", how), raising=False)
    monkeypatch.setattr(module.socket, "socket", lambda *_: Wire())
    made = module.Agent(SimpleNamespace(runtime_root=str(ROOT), interface="lo", yaw_port=5571))
    made.cfg.update(hold_s=.6, ramp_min_s=.2, arm_max_velocity_rad_s=20., arm_max_acceleration_rad_s2=200., max_velocity_rad_s=20.,
                    max_acceleration_rad_s2=200.)
    joints = dict(zip(control.ARM_JOINTS[5:], [-1.1, -.2, 0., .9, 0.]), head_yaw_joint=0., head_pitch_joint=.2)
    made.target = {"joints_rad": joints, "selected_arm": "right", "policy_sha256": CONTROL["policy_sha256"]}
    yield SimpleNamespace(agent=made, packets=packets, mode=mode, elbow=index)
    made.cancel.set()
    made.thread.join(2)
    fcntl.flock(made.lockfile, fcntl.LOCK_UN)


def test_the_product_sender_corrects_the_hanging_arm_once_and_returns_to_neutral(agent):
    reply = agent.agent.request("execute_target", {"target": agent.agent.target})
    elbow = [q[agent.elbow] for on, q, _ in agent.packets if on]
    gain = json.loads((TARGET / "vision_config.json").read_text())["point_compensation_gain"]
    assert reply["status"] == "command_completed" and reply["compensation"]["applied"] is True
    assert max(elbow) == pytest.approx(.9 + gain * SAG, abs=1e-4)
    assert reply["max_joint_error_deg"] == pytest.approx(math.degrees(SAG * (1 - gain)), abs=.05)
    assert agent.packets[-1][1][:10] == pytest.approx(CONTROL["default_arm_rad"], abs=.05)
    steps = [abs(b - a) for a, b in zip(elbow, elbow[1:])]
    assert all(b >= .9 - 1e-4 for b in elbow[elbow.index(max(elbow)) - 5:elbow.index(max(elbow))]) and max(steps) < .1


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


@pytest.mark.parametrize("how,message", [("cancel", "target cancelled"), ("takeover", "release R2+X/Quest")])
def test_cancel_and_takeover_stop_the_stream_and_are_an_error(agent, how, message):
    thread, errors = background(agent)
    if how == "cancel":
        assert agent.agent.request("release", {}) == {"status": "released"}
    else:
        agent.mode["error"] = "object search requires armed R2+A locomotion; release R2+X/Quest"
    thread.join(5)
    assert errors and message in errors[0] and agent.agent.goal is None and agent.packets[-1][0] == 0
    sent = len(agent.packets)
    time.sleep(.15)
    assert len(agent.packets) == sent or all(not on for on, _, _ in agent.packets[sent:])


def test_a_release_between_two_ramps_ends_the_motion(agent):
    agent.agent.set_joints(agent.agent.target["joints_rad"])
    agent.agent.release()
    with pytest.raises(InterruptedError):
        agent.agent.set_joints(agent.agent.target["joints_rad"], follow=True)
    assert agent.agent.goal is None


def test_a_lease_that_expired_during_the_walk_does_not_block_the_pointing(agent):
    agent.agent.last_rpc -= 40
    end = time.monotonic() + 2
    while agent.agent.last_error is None and time.monotonic() < end:
        time.sleep(.01)
    assert agent.agent.last_error
    agent.agent.request("release", {})
    time.sleep(.1)
    assert agent.agent.last_error is None
