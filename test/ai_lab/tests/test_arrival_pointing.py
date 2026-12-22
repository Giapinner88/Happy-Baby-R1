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


@pytest.mark.parametrize("moved,kind", [({"stick": True, "turned_deg": 0.}, "arm_refused"), ({"stick": False, "turned_deg": -4.5}, "no_position"),
                                        ({"stick": False, "turned_deg": None}, "no_position")])
def test_no_pointing_when_the_operator_or_the_body_moved_since_the_look(robot, moved, kind):
    robot = robot()
    robot.arm["moved_since"] = moved
    not_pointed(robot.run(), kind)
    assert "execute_target" not in robot.log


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
    packets, mode = [], {"error": None, "sag": SAG, "stick": False}
    index = control.JOINTS.index("right_elbow_joint")

    class State:
        require_safe_waist = module.RobotState.require_safe_waist

        def __init__(self, interface):
            self.motion = module.Motion()

        def latest(self):
            self.motion.add(time.monotonic(), 0., mode["stick"])
            q = list(packets[-1][1]) if packets and packets[-1][0] else CONTROL["default_arm_rad"] + [0., 0.]
            q[index] -= mode["sag"] if packets and packets[-1][0] else 0.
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
    monkeypatch.setattr(module, "socket", SimpleNamespace(socket=lambda *_: Wire(), AF_INET=None, SOCK_DGRAM=None))   # only the agent's
    made = module.Agent(SimpleNamespace(runtime_root=str(ROOT), interface="lo", yaw_port=5571))
    made.cfg.update(hold_s=.6, ramp_min_s=.2, arm_max_velocity_rad_s=20., arm_max_acceleration_rad_s2=200., max_velocity_rad_s=20.,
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
    gain = json.loads((TARGET / "vision_config.json").read_text())["point_compensation_gain"]
    assert reply["status"] == "command_completed" and reply["compensation"]["applied"] is True
    assert max(elbow) == pytest.approx(.9 + gain * SAG, abs=1e-4)
    assert reply["max_joint_error_deg"] == pytest.approx(math.degrees(SAG * (1 - gain)), abs=.05)
    assert [q for on, q, _ in agent.packets if on][-1][:10] == pytest.approx(CONTROL["default_arm_rad"], abs=.05)
    assert agent.packets[-1][0] == 0 and agent.agent.goal is None   # released by the agent itself, without a release request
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
        return max(q[self.agent.elbow] for on, q, _ in self.agent.packets if on)


@pytest.fixture(params=["0", "1"], ids=["poll", "wait"])
def live(request, robot, agent, tmp_path, monkeypatch):
    monkeypatch.setenv("R1_ASSISTANT_WAIT_STATUS", request.param)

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


@pytest.mark.parametrize("action,sentence", [("approach", "Tới nơi rồi nè, nó đây nè."), ("find_and_point", "Nó ở đằng kia nè.")])
def test_the_sentence_comes_while_the_arm_is_on_the_object_and_the_arm_waits_for_its_end(live, action, sentence):
    live = live(action)
    live.voice.start()
    live.voice.join(15)
    (told, result, active), = live.said
    assert result["answer"] == sentence and set(result) == {"status", "answer", "task_id"} and active
    assert live.agent.agent.pointing["phase"] == "holding"
    time.sleep(.3)   # the speech service needs a moment
    quiet = live.speak(3.5)
    task = live.finish()
    assert live.up_at(told) and live.up_at(quiet)                      # arm on target, then speech, then return
    assert not live.up_at(quiet + 1.) and live.agent.packets[-1][0] == 0
    assert len(live.said) == 1 and task["result"]["answer"] == sentence   # said once, although the task ends with the same answer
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
    assert state["active"] and state["say"]["answer"] == "Tới nơi rồi nè, nó đây nè."
    live.hub.cancel()
    live.finish()


def test_an_arm_that_does_not_follow_is_told_as_that_at_once(live):
    live = live()
    live.agent.mode["sag"] = .5   # 29 degrees
    live.voice.start()
    pointing = live.finish()["result"]["pointing"]
    assert pointing["reason"] == "the arm did not follow the command" and pointing["max_joint_error_deg"] > 20
    assert [r["answer"] for _, r, _ in live.said] == ["Tới nơi rồi nè, mà mình chỉ tay chưa được."] and "hold" not in live.robot.log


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
                                  "experiments/r1_target_control/vision_geometry.py"])
def test_the_agent_parses_on_the_python_of_the_robot(name):
    ast.parse((APP / name).read_text(), feature_version=(3, 8))


def test_the_pointing_depth_model_is_where_the_installer_puts_it():
    config = json.loads((APP / "experiments/r1_object_grounding/p6_robot_local/config.json").read_text())
    assert config["model_dir"] == json.loads((ROOT / "assistant/config/approach.json").read_text())["model_dir"]
    assert 'MODEL="$APP/models/dac01"' in (ROOT / "integration/scripts/install_assistant.sh").read_text()
    assert config["model_dir"].endswith("/assistant/models/dac01")


def test_an_assumed_range_shows_in_the_result_and_in_the_log(robot, tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(APP / "experiments/r1_object_grounding/p4_search"))
    spec = importlib.util.spec_from_file_location("p4_backends", APP / "experiments/r1_object_grounding/p4_search/backends.py")
    p4 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(p4)
    out = tmp_path / "view"
    out.mkdir()
    (out / "pipeline.json").write_text('{"status": "planned"}')
    (out / "target.json").write_text(json.dumps({"observation_id": "o", "range_source": "assumed_not_measured", "range_used_m": 1.5,
                                                 "range_fallback_reason": "depth_unavailable"}))
    pipeline = p4.PipelineBackend(SimpleNamespace(rpc=lambda method, **_: {"status": "command_completed"}), tmp_path)
    pipeline.plans["o"] = out
    robot = robot()
    robot.backend._search = lambda *_, **__: {"status": "found", "action": pipeline.act({"observation_id": "o"})}
    result = robot.backend.run({"action": "find_and_point", "query": "x"}, robot.cancel, lambda state: None)
    assert result["action"]["range_used_m"] == 1.5 and result["range_fallback_reason"] == "depth_unavailable"
    assert "assumed range" in capsys.readouterr().err
