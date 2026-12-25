"""One closed-loop approach trial: real run_r1 + real approach runtime + MuJoCo. Start it with run.sh only.

run.sh puts every process in a private network namespace that has nothing but loopback, so no packet can
reach a robot. Output: one JSON line, plus logs and the pose trace in --out.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
P6 = REPO / "assistant/app/experiments/r1_object_grounding/p6_robot_local"
POINTING, URDF = REPO / "assistant/app/experiments/r1_target_control", REPO / "assistant/app/assets/R1.urdf"
sys.path.insert(0, str(HERE))
import sim_sensor
START, R1_R2, L2_UP, R2_A, L2_B, R2_X = 0x0004, 0x0011, 0x1020, 0x0110, 0x0220, 0x0410
POINTING_FAULT_S = 4.
SPEECH_DELAY_S, SPEECH_S, SPEECH_TAIL_S = 1.5, 2., .6  # stand-in for hb_voice: assumed times, the tail is its playback_tail_s

SCENE = """<mujoco model="hb approach">
  <compiler angle="radian" meshdir="assets"/>
  <include file="unitree_r1/xmls/r1.xml"/>
  <default><geom friction="{mu} 0.005 0.0001" solimp="0.9 0.95 0.001" solref="0.002 1"/></default>
  <worldbody>
    <light pos="0 0 1.5" dir="0 0 -1" directional="true"/>
    <geom name="floor" size="0 0 0.05" type="plane"/>
    {way}
    <body name="hb_object" mocap="true" pos="6 0 0.3"><geom name="hb_object" type="cylinder" size="{r} 0.3" rgba="1 0 0 1"/></body>
  </worldbody>
  <keyframe><key name="stand" qpos="0 0 0.734 1 0 0 0 -0.1 0 0 0.3 -0.2 0 -0.1 0 0 0.3 -0.2 0 0 0
     0.35 0.18 0 0.87 0 0.35 -0.18 0 0.87 0"/></keyframe>
</mujoco>"""


class Status:
    """Stand-in for the integration daemon: controller heartbeat -> /run/hb/status.env."""

    def __init__(self):
        self.values = {}
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind("/run/hb/integration.sock")
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        path = Path("/run/hb/status.env")
        while True:
            message = self.sock.recv(1024).decode()
            fields = dict(item.split("=", 1) for item in message.split() if "=" in item)
            self.values.update(fields)
            text = {"high_alive": 1, "high_armed": self.values.get("armed", 0), "remote_alive": 1,
                    "high_state": self.values.get("state", "UNKNOWN"), "high_mode": self.values.get("mode", ""), "high_teleop": self.values.get("teleop", 0),
                    "updated_monotonic_ms": int(time.monotonic() * 1000)}
            temp = path.with_suffix(".tmp")
            temp.write_text("".join("%s=%s\n" % item for item in text.items()))
            temp.replace(path)

    def wait(self, prefix, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.values.get("state", "").startswith(prefix):
                return
            time.sleep(.02)
        raise TimeoutError("controller state %r, expected %s" % (self.values, prefix))


HOIST = [1]


def remote(buttons=0, ly=0.):
    """R3 packet, plus one byte that holds the pelvis while arming (the hoist of the real procedure)."""
    with Path(os.environ["HB_SIM_REMOTE"]).open("r+b") as handle:
        handle.write(struct.pack("<2sH5f16xB", b"\x55\x51", buttons, 0, 0, 0, 0, ly, HOIST[0]))


def place(x, y, z=.3):
    with Path(os.environ["HB_SIM_REMOTE"]).open("r+b") as handle:
        handle.seek(48)
        handle.write(struct.pack("<3d", x, y, z))


def tap(buttons, seconds=.3):
    remote(buttons)
    time.sleep(seconds)
    remote()


def parser():
    p = argparse.ArgumentParser()
    p.add_argument("--sim", type=Path, required=True, help="patched simulator tree (contains unitree_mujoco/)")
    p.add_argument("--controller", type=Path, required=True, help="built run_r1")
    p.add_argument("--project", type=Path, required=True, help="controller project directory for the simulation")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--task", default="approach", choices=["approach", "point", "walk", "arrived", "halt", "circle", "gesture"],
                   help="arrived: the pointing that follows an arrival, with the object at --bearing-deg instead of ahead")
    p.add_argument("--turn-deg", type=float, default=0., help="with --task arrived: the body turns by this much after the last look")
    p.add_argument("--real-look", action="store_true", help="with --task circle: the near space comes from pictures and the detector, not from the scene")
    p.add_argument("--side", default="left", choices=["left", "right"], help="with --task circle")
    p.add_argument("--gesture", default="determined", help="with --task gesture: which one, as the voice asks the service; --blind: without a look at the room for the arms")
    p.add_argument("--walk", default="backward 0.50", help="with --task walk: direction and metres, as the voice asks the service")
    p.add_argument("--point-range", default="assumed", choices=["assumed", "oracle", "noisy"], help="with --task point: range given to the planner")
    p.add_argument("--pointing-fault", default="none", choices=["none", "cancel", "takeover", "stick", "estop"],
                   help="with --loop: what happens %.1f s into the pointing that follows an arrival (takeover is the START button)" % POINTING_FAULT_S)
    p.add_argument("--height", type=float, default=.3, help="object centre above the floor (an approach at the default .3 is seen at .5, the upper part of the object)")
    p.add_argument("--distance", type=float, default=2.)
    p.add_argument("--bearing-deg", type=float, default=0.)
    p.add_argument("--range-noise", type=float, default=.03)
    p.add_argument("--bearing-noise-deg", type=float, default=1., help="a standing robot measured about 0.1, and 0.002 for --range-noise")
    p.add_argument("--range-bias", type=float, default=1.)
    p.add_argument("--delay-s", type=float, default=.25)
    p.add_argument("--friction", type=float, default=.9)
    p.add_argument("--motor-delay-ms", type=int, default=0)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--fault", default="none", choices=["none", "cancel", "stick", "estop", "runtime_killed", "start"])
    p.add_argument("--fault-after-s", type=float, default=8., help="after the first motion command")
    p.add_argument("--mode", default="walk", choices=["walk", "teleop"], help="R2+A or R2+X")
    p.add_argument("--loop", action="store_true", help="run the assistant's own approach loop (rounds, budgets, search again) instead of one round")
    p.add_argument("--rounds", type=int, default=2, help="with --loop: how many times it may search again")
    p.add_argument("--search-s", type=float, default=3., help="with --loop: how long the stand-in head scan takes")
    p.add_argument("--drop-frames", type=int, default=0, choices=[0, 1, 2], help="in every twelve captures, this many in a row give no verdict")
    p.add_argument("--total-m", type=float, help="distance setting (unset keeps the profile)")
    p.add_argument("--as-floor", type=float, default=0., help="height of the desk whose target is measured with the floor range, as if it stood on the floor")
    p.add_argument("--floor-noise-deg", type=float, default=0., help="tilt error of single frames, which the floor range turns into metres")
    p.add_argument("--floor-bias-deg", type=float, default=0., help="constant tilt error of the camera, positive reads far")
    p.add_argument("--speed-mps", type=float, help="cruise speed limit (unset keeps the profile)")
    p.add_argument("--accel-mps2", type=float, help="acceleration limit (unset keeps the profile)")
    p.add_argument("--loss-mode", default="none", choices=sim_sensor.LOSS_MODES, help="tracker loss: weak_recover and weak_latched are soft (geometry), appearance_mismatch, gone and identity_change are hard")
    p.add_argument("--loss-after-m", type=float, default=.2, help="true forward progress at which the loss starts")
    p.add_argument("--verdict-gap-s", type=float, default=0., help="no tracker verdict for this long (frames and worker heartbeat go on)")
    p.add_argument("--verdict-gap-after-m", type=float, default=.3)
    p.add_argument("--camera-gap-s", type=float, default=0., help="no camera frame until the last one is this old; inf: the camera process dies")
    p.add_argument("--camera-gap-after-m", type=float, default=.3)
    p.add_argument("--worker-fault", default="none", choices=sim_sensor.WORKER_FAULTS, help="perception process dies, or hangs for --worker-hang-s")
    p.add_argument("--worker-fault-after-m", type=float, default=.3)
    p.add_argument("--worker-hang-s", type=float, default=30.)
    p.add_argument("--depth-map", default="linear", choices=sim_sensor.DEPTH_MAPS, help="compressed: far range reads short (1.5 m as 1.3, 2.0 m as 1.4)")
    p.add_argument("--control-jitter-ms", type=float, default=0., help="host jitter: one control send in five is late by up to this long")
    p.add_argument("--way", action="append", default=[], help="a thing in the way, KIND:AHEAD:LEFT[:AFTER[:TURN]], see sim_obstacles.py; may be given several times")
    p.add_argument("--target", default="extinguisher", help="with --way or --watch: what the target looks like, see sim_obstacles.TARGETS")
    p.add_argument("--watch", action="store_true", help="the obstacle watch looks at drawn pictures with YOLO, also when nothing is in the way")
    p.add_argument("--blind", action="store_true", help="with --way: the obstacle watch works but knows nothing it sees")
    p.add_argument("--watch-fault", default="none", choices=["none", "dies", "hangs", "restarts"], help="the obstacle watch fails after --watch-fault-after-m")
    p.add_argument("--watch-fault-after-m", type=float, default=.3)
    p.add_argument("--dark", action="store_true", help="with --way or --watch: black floor and wall, little light")
    p.add_argument("--save-pictures", action="store_true", help="with --way or --watch: keep the pictures in --out")
    p.add_argument("--limit-s", type=float, help="stop waiting for the approach after this long (default 200 with --loop, 110 otherwise)")
    return p


def straight(a, truth, status):
    """A walk of the assistant's own "walk" action. The arm agent is a stand-in: it only has to let go."""
    import runtime  # noqa: F401  the backend imports it by this name
    sys.path.insert(0, str(REPO / "assistant/runtime"))
    from r1_assistant.backends import RobotBackends

    class Robot(RobotBackends):
        def __init__(self):
            self.config = {"mode": "execute", "poll_s": .05, "approach_config": str(a.out / "approach_profile.json")}

        def _agent(self, method, timeout_s=2, **params):
            return {"status": "released"}
    cancel, out = threading.Event(), {}
    before = truth.read()
    thread = threading.Thread(target=lambda: out.update(Robot().run({"action": "walk", "query": a.walk.replace("_", " ")}, cancel, lambda *_: None)))
    began = time.monotonic()
    thread.start()
    fault_pose = stopped_s = None
    tilt = 0.
    while time.monotonic() - began < 20 and (thread.is_alive() or time.monotonic() - ended < 3):
        if thread.is_alive():
            ended = time.monotonic()
        state = truth.read()
        w, x, y, z = state["qpos"][3:7]
        tilt = max(tilt, math.degrees(math.acos(max(-1., min(1., 1 - 2 * (x * x + y * y))))))
        if fault_pose is None and a.fault != "none" and time.monotonic() - began > a.fault_after_s:
            fault_pose = state["qpos"][:2]
            if a.fault == "cancel":
                cancel.set()
            elif a.fault == "stick":
                remote(ly=.3)
            elif a.fault == "runtime_killed":
                runtime.APV.send = lambda self, *_: (_ for _ in ()).throw(ValueError("simulated process death"))
        time.sleep(.01)
    after = truth.read()
    if a.fault == "stick":
        remote()

    def yaw(q):
        return math.atan2(2 * (q[3] * q[6] + q[4] * q[5]), 1 - 2 * (q[5] ** 2 + q[6] ** 2))
    heading = yaw(before["qpos"])
    dx, dy = (after["qpos"][i] - before["qpos"][i] for i in (0, 1))
    result = dict(out, walked_m=round(dx * math.cos(heading) + dy * math.sin(heading), 3), sideways_m=round(-dx * math.sin(heading) + dy * math.cos(heading), 3),
                  turned_deg=round(math.degrees(math.remainder(yaw(after["qpos"]) - heading, 2 * math.pi)), 2), max_tilt_deg=round(tilt, 2),
                  final_state=status.values.get("state"))
    if fault_pose:
        result["after_fault_m"] = round(math.dist(fault_pose, after["qpos"][:2]), 3)
    return result


def near_look(truth):
    """What the watcher's own look at the near space says from where the robot stands: rendered pictures, the real detector, the real rule."""
    import sim_obstacles
    from ai_modules.navigation import arm_room, obstacle_stop
    profile = json.loads((REPO / "assistant/config/approach.json").read_text())
    front, eye = arm_room.Front(profile["body"], None, REPO / "assistant/app"), sim_obstacles.SimCamera(None)
    for _ in range(3):
        found, size, floor, *_ = eye.look({"sim_snapshot": {"qpos": truth.read()["qpos"]}}, None, None)
        front.seen_s = time.monotonic()
        front.corridor.move(front.seen_s, 0., 0.)
        front.corridor.see(front.seen_s, obstacle_stop.things_on_floor(found, size, floor), front.seen_s)
    return front.things(time.monotonic())


def circle(a, truth, scene, trace, way):
    """The assistant's own "circle" action with its own arm agent. The watcher is a stand-in: it reports a thing in front that is as near as in the scene."""
    import sim_obstacles
    import runtime  # noqa: F401  the backend imports it by this name
    sys.path.insert(0, str(REPO / "assistant/runtime"))
    arm = ArmAgent(truth, scene)
    from r1_assistant.backends import RobotBackends
    import types

    class Robot(RobotBackends):
        def __init__(self):
            self.config = {"mode": "execute", "poll_s": .05, "app_root": str(REPO / "assistant/app")}
    q = truth.read()["qpos"]

    def front():
        out = []
        for t in way:
            x, y, _ = sim_sensor.to_body(q, [t["x"], t["y"], q[2]])
            if x > 0 and abs(math.atan2(y, x)) < math.radians(55):
                out.append({"word": t["kind"], "score": .9, "distance_m": round(math.hypot(x, y) - sim_obstacles.size(t["kind"])[0] / 2, 3)})
        return out
    near = near_look(truth) if a.real_look else front()
    sys.modules["watcher"] = types.SimpleNamespace(_call=lambda request, *_: {} if near is None else {"things": near})
    robot, cancel, out, over = Robot(), threading.Event(), {}, threading.Event()
    call = arm.call

    def fragile(payload, port=5572, timeout_s=55):
        if over.is_set():   # as if the assistant had died: nobody asks the agent any more
            time.sleep(60)
        return call(payload, port, timeout_s)
    robot._agent = lambda method, timeout_s=2, **params: fragile({"method": method, "params": params})
    thread = threading.Thread(target=lambda: out.update(robot.run({"action": "circle", "query": a.side}, cancel, lambda *_: None)), daemon=True)
    began, fault_at, ended = time.monotonic(), None, None
    thread.start()
    while time.monotonic() - began < 45 and (ended is None or time.monotonic() - ended < 3):
        now = time.monotonic()
        if ended is None and (not thread.is_alive() or fault_at and a.fault == "runtime_killed" and now - fault_at > 3):
            ended = now
        if fault_at is None and a.fault != "none" and now - began > a.fault_after_s:
            fault_at = now
            if a.fault == "cancel":
                cancel.set()
                robot.cancel({"action": "circle"})
            elif a.fault == "stick":
                remote(ly=.3)
            elif a.fault == "estop":
                remote(L2_B)
            elif a.fault == "start":    # the Quest takes over, which only R2+X allows
                tap(START)
            else:
                over.set()
        if fault_at and a.fault == "stick" and now - fault_at > .4:
            remote()
        time.sleep(.01)
    import mujoco
    import numpy as np
    model = mujoco.MjModel.from_xml_path(str(scene))
    data, rows = mujoco.MjData(model), np.array([r for r in trace if r[0] >= began])
    feet = {model.body(s + "_ankle_roll_link").id for s in ("left", "right")}
    touched, reach = set(), 0.
    pelvis = model.body("pelvis").id
    robot_geoms = [g for g in range(model.ngeom) if model.body_rootid[model.geom_bodyid[g]] == pelvis and model.geom_contype[g]]
    for row in rows[::5]:
        data.qpos[:] = row[2:33]
        mujoco.mj_forward(model, data)
        for c in data.contact[:data.ncon]:
            bodies = [int(model.geom_bodyid[g]) for g in (c.geom1, c.geom2)]
            if any(model.body_rootid[b] != pelvis and b not in feet for b in bodies) and not set(bodies) & feet and c.dist < 0:
                touched.add(tuple(sorted(model.body(b).name for b in bodies)))
        reach = max(reach, max(float(np.linalg.norm(data.geom_xpos[g][:2] - rows[0, 2:4])) + float(min(model.geom_rbound[g], .08)) for g in robot_geoms))
    yaw = np.degrees(np.unwrap([yaw_of(r) for r in rows[:, 2:33]]))
    moved = np.linalg.norm(rows[:, 2:4] - rows[0, 2:4], axis=1)
    after = rows[rows[:, 0] >= fault_at] if fault_at else rows[:0]
    result = dict(out, near=near, side=a.side, true_turned_deg=round(float(yaw[-1] - yaw[0]), 1), true_drift_m=round(float(moved[-1]), 3), true_farthest_m=round(float(moved.max()), 3),
                  max_tilt_deg=pose_extrema(rows)[0], lowest_pelvis_m=pose_extrema(rows)[1], contacts=sorted(touched), reach_m=round(reach, 3),
                  action_s=round((ended or time.monotonic()) - began, 2))
    if fault_at:
        at = np.degrees(np.unwrap([yaw_of(r) for r in after[:, 2:33]]))
        speed = np.abs(np.gradient(at, after[:, 0]))
        slow = np.convolve(speed, np.ones(20) / 20, "same") > 5
        result.update(turned_after_fault_deg=round(float(at[-1] - at[0]), 1), still_after_fault_s=round(float(after[np.nonzero(slow)[0][-1], 0] - fault_at), 2) if slow.any() else 0.)
    if way:
        result["way"] = sim_obstacles.clearance(scene, rows.tolist(), len(way))
    return result


def gesture(a, truth, trace):
    """The assistant's own start of a gesture, with what the camera sees from where the robot stands. The watcher itself is a stand-in."""
    import numpy as np
    import sim_obstacles
    sys.path[:0] = [str(REPO / "assistant/runtime"), str(REPO / "assistant/app/experiments/r1_object_grounding/p4_search")]
    from r1_assistant.backends import RobotBackends
    robot = object.__new__(RobotBackends)
    robot.config = {"mode": "execute", "poll_s": .05, "gesture_socket": "/run/hb/gesture_owner.sock", "app_root": str(REPO / "assistant/app")}
    things = []
    import watcher
    if not a.blind:
        things = near_look(truth)
    watcher.front = lambda: things
    before, began = truth.read()["qpos"], time.monotonic()
    reply = robot.start_gesture({"request_id": "trial", "gesture_id": a.gesture})
    asked = time.monotonic() - began
    time.sleep(.5)
    while reply.get("ok") and time.monotonic() - began < 40 and robot.owner("status")["status"] != "idle":
        time.sleep(.05)
    time.sleep(1.)
    after = truth.read()["qpos"]
    rows = [row for row in trace if row[0] >= began]
    return {"reply": reply, "asked_s": round(asked, 3), "seconds": round(time.monotonic() - began, 1), "things": things,
            "moved_m": round(math.dist(before[:2], after[:2]), 3), "farthest_m": round(max(math.dist(before[:2], row[2:4]) for row in rows), 3),
            "turned_deg": round(math.degrees(math.remainder(yaw_of(after) - yaw_of(before), 2 * math.pi)), 1), "max_tilt_deg": pose_extrema(np.array(rows))[0]}


def halt(a, truth, trace):
    """Walks at --speed-mps and then commands zero at once, as a stop of the planner does: how far the robot still goes."""
    import runtime
    apv, v, target = runtime.APV(release_after_stop=True), 0., a.speed_mps or .4
    apv.send(2, 0., 0.)
    began = time.monotonic()
    while time.monotonic() - began < target / .3 + 2.:
        time.sleep(.05)
        v = min(target, v + .3 * .045)
        apv.send(2, v, 0.)
    stopped, state = time.monotonic(), truth.read()
    while time.monotonic() - stopped < 3.:
        apv.send(2, 0., 0.)
        time.sleep(.05)
    apv.close()
    q, end = state["qpos"], truth.read()["qpos"]
    heading, rows = yaw_of(q), [r for r in trace if stopped - 1. <= r[0]]
    along = lambda p: (p[0] - q[0]) * math.cos(heading) + (p[1] - q[1]) * math.sin(heading)
    tilt = lambda r: math.degrees(math.acos(max(-1., min(1., 1 - 2 * (r[6] ** 2 + r[7] ** 2)))))
    walking, after = [r for r in rows if r[0] < stopped], [r for r in rows if r[0] >= stopped]
    return {"speed_mps": target, "true_speed_mps": round((along(q) - along(walking[0][2:])) / (stopped - walking[0][0]), 3),
            "stop_travel_m": round(max(along(r[2:]) for r in after), 3), "end_travel_m": round(along(end), 3),
            "sideways_m": round(-(end[0] - q[0]) * math.sin(heading) + (end[1] - q[1]) * math.cos(heading), 3),
            "still_after_s": round(next((r[0] for r in reversed(after) if along(end) - along(r[2:]) > .02), stopped) - stopped, 2),
            "tilt_walking_deg": round(max(map(tilt, walking)), 2), "tilt_after_deg": round(max(map(tilt, after)), 2), "lowest_pelvis_m": round(min(r[4] for r in after), 3)}


def arrived(a, truth, scene, trace, scenario):
    """The assistant's own pointing after an arrival, given the true position of the object, wherever it is."""
    import numpy as np
    import runtime  # noqa: F401  the backend imports it by this name
    arm = ArmAgent(truth, scene)
    robot, cancel, _ = backend(runtime, json.loads((REPO / "assistant/config/approach.json").read_text()), a, arm.speak)
    meter = PointingMeter(scene, trace, scenario["object"])
    meter.state(truth.read()["qpos"])
    pelvis = meter.body("pelvis")
    look = {"point": (meter.data.xmat[pelvis].reshape(3, 3).T @ (meter.target - meter.data.xpos[pelvis])).tolist(), "stamp": time.monotonic()}
    if a.turn_deg:
        time.sleep(.3)
        agent = arm.agent
        goal = agent.reader.latest()["body_heading_deg"] + a.turn_deg
        agent.request("move_body", {"heading_deg": goal})
        end = time.monotonic() + 4
        while abs(agent.reader.latest()["body_heading_deg"] - goal) > 2 and time.monotonic() < end:
            agent.request("state", {})
            time.sleep(.05)
        agent.request("stop_body", {})
        time.sleep(1.)
    first, before = time.monotonic(), truth.read()["qpos"]
    result = robot._point({"arrival_look": look}, cancel, arm.speak, {"status": "estimated_goal", "answer": "thử"})
    took = time.monotonic() - first
    time.sleep(2)
    rows = np.array(trace)
    rows = rows[rows[:, 0] >= first]
    waist = meter.model.joint("waist_yaw_joint").qposadr[0]
    turns = np.degrees(rows[:, 2 + waist])
    out = {"pointing": result, "took_s": round(took, 1), "waist_peak_deg": round(float(turns[np.abs(turns).argmax()]), 1), "waist_end_deg": round(float(turns[-1]), 1),
           "body_turned_before_deg": round(math.degrees(math.remainder(yaw_of(before) - yaw_of(trace[0][2:33]), 2 * math.pi)), 1)}
    if arm.target is not None and arm.releases:
        out.update(arm.measure(scene, trace, scenario["object"], scenario["object"], result["status"] == "pointed"))
    out.update(max_tilt_deg=pose_extrema(rows)[0])
    return out


def main():
    a = parser().parse_args()
    a.out = a.out.resolve()
    a.out.mkdir(parents=True)
    if sorted(os.listdir("/sys/class/net")) != ["lo"] and "HB_SIM_NETNS" not in os.environ:
        raise SystemExit("start this through run.sh (private network namespace)")
    links = subprocess.run(["ip", "-br", "link"], capture_output=True, text=True).stdout.split("\n")
    if [line.split()[0] for line in links if line] != ["lo"]:
        raise SystemExit("refusing to run: a network interface other than lo is present")

    radius, angle = .06, math.radians(a.bearing_deg)
    robots = a.sim / "unitree_mujoco/unitree_robots/r1"
    # The pid repeats across the private pid namespaces of run.sh, so the full output path keeps parallel scenes apart.
    scene = robots / ("hb_%s_%s_%d.xml" % (a.out.name, hashlib.sha256(str(a.out).encode()).hexdigest()[:10], os.getpid()))
    import sim_obstacles
    way = [sim_obstacles.parse(text) for text in a.way]
    scene.write_text(SCENE.format(mu=a.friction, r=radius, way=sim_obstacles.physics_xml(way)))
    os.environ.update(HB_SIM_REMOTE="/run/hb/remote", HB_SIM_TRUTH="/run/hb/truth", HB_PROJECT_DIR=str(a.project.resolve()),
                      R1_APPROACH_PORT="5573", P4_WAIST_PORT="5574", P4_YAW_PORT="5571", R1_APPROACH_ALLOW_NONZERO="1", HOME="/run/hb",
                      LP_NUM_THREADS="1", OMP_NUM_THREADS="1")
    Path("/run/hb/remote").write_bytes(bytes(72))
    Path("/run/hb/truth").write_bytes(bytes(4096))
    remote()
    place(6, 0)
    status = Status()
    simulate = a.sim / "unitree_mujoco/simulate"
    config = (simulate / "config.yaml").read_text().replace("sim2real_delay_ms: 0", "sim2real_delay_ms: %d" % a.motor_delay_ms)
    sysroot = (a.sim / "third_party/sysroot/usr").resolve()
    graphics = dict(os.environ, PATH=str(sysroot / "bin") + ":" + os.environ["PATH"], CUDA_VISIBLE_DEVICES="",
                    LIBGL_ALWAYS_SOFTWARE="1", LD_LIBRARY_PATH=str(sysroot / "lib/x86_64-linux-gnu"))
    run = a.out / "run/build"
    run.mkdir(parents=True)
    (run.parent / "config.yaml").write_text(config)
    children, result = [], {"name": a.out.name}
    sys.path[:0] = [str(HERE), str(P6), str(REPO / "assistant/app")]
    from sim_sensor import Truth, visible_point
    trace, stop = [], threading.Event()
    try:
        children.append(subprocess.Popen(
            ["xvfb-run", "-a", "-s", "-screen 0 320x240x24", str((simulate / "build/unitree_mujoco").resolve()),
             "-i", "0", "-n", "lo", "-r", "r1", "-s", str(scene.resolve())],
            env=graphics, cwd=run, stdout=(a.out / "sim.log").open("w"), stderr=subprocess.STDOUT, start_new_session=True))
        time.sleep(3)
        children.append(subprocess.Popen([str(a.controller.resolve()), "lo"], cwd=a.out, stdout=(a.out / "controller.log").open("w"),
                                         stderr=subprocess.STDOUT, start_new_session=True))
        status.wait("DISARMED", 25)
        for attempt in range(4):  # the controller wants a neutral, healthy remote before it accepts R1+R2
            time.sleep(1.5)
            remote(R1_R2)
            try:
                status.wait("IDLE", 5)
                break
            except TimeoutError:
                remote()
                if attempt == 3:
                    raise
        remote()
        time.sleep(.5)
        tap(L2_UP)
        status.wait("STAND_LOCK", 12)
        time.sleep(1)
        HOIST[0] = 0
        remote()
        time.sleep(1)
        tap(R2_A if a.mode == "walk" else R2_X)
        status.wait("LOCOMOTION", 8)
        time.sleep(2)
        truth = Truth()
        # Put the object at the requested range and bearing from where the robot really stands.
        x, y = truth.read()["qpos"][:2]
        w, qx, qy, qz = truth.read()["qpos"][3:7]
        heading = math.atan2(2 * (w * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)) + angle
        centre = x + (a.distance + radius) * math.cos(heading), y + (a.distance + radius) * math.sin(heading)
        place(*centre, a.height)
        scenario = {"object": [*centre, .5 if a.task == "approach" and a.height == .3 else a.height], "radius": radius, "range_noise": a.range_noise, "bearing_noise_deg": a.bearing_noise_deg, "range_bias": a.range_bias,
                    "delay_s": a.delay_s, "seed": a.seed, "marks": str(a.out / "marks.jsonl")}
        if a.task in ("approach", "walk", "gesture") or a.real_look:
            if way or a.watch:
                scenario["way"] = dict(things=way, dark=a.dark, look=a.target, height=a.height, save=str(a.out / "pictures") if a.save_pictures else None)
                (a.out / "pictures").mkdir()
            scenario.update(start=[x, y], blind=a.blind, watch_fault=a.watch_fault, watch_fault_after_m=a.watch_fault_after_m, w2=dict(drop_frames=a.drop_frames,
                loss_mode=a.loss_mode, loss_after_m=a.loss_after_m, verdict_gap_s=a.verdict_gap_s, verdict_gap_after_m=a.verdict_gap_after_m,
                camera_gap_s=a.camera_gap_s, camera_gap_after_m=a.camera_gap_after_m, depth_map=a.depth_map, floor_deg=[a.floor_noise_deg, a.floor_bias_deg], as_floor=a.as_floor,
                worker_fault=a.worker_fault, worker_fault_after_m=a.worker_fault_after_m, worker_hang_s=a.worker_hang_s))
        os.environ["HB_SIM_SCENARIO"] = json.dumps(scenario)
        time.sleep(.2)

        def record():
            while not stop.is_set():
                state = truth.read()
                trace.append([time.monotonic(), state["time"], *state["qpos"], *state["qvel"][:6]])
                stop.wait(.01)
        recorder = threading.Thread(target=record, daemon=True)
        recorder.start()

        if a.task == "point":
            result.update(point(truth, scenario, scene, trace, a.point_range))
            stop.set()
            recorder.join()
            result.update(measure(trace, scenario, scene, None, None, time.monotonic()), final_state=status.values.get("state"))
            return
        if a.task == "arrived":
            result.update(arrived(a, truth, scene, trace, scenario), final_state=status.values.get("state"))
            stop.set()
            recorder.join()
            return
        if a.task == "gesture":
            result.update(gesture(a, truth, trace), final_state=status.values.get("state"))
            stop.set()
            recorder.join()
            if way:
                result["way"] = sim_obstacles.clearance(scene, trace, len(way))
            return
        if a.task == "halt":
            result.update(halt(a, truth, trace), final_state=status.values.get("state"))
            stop.set()
            recorder.join()
            return
        if a.task == "circle":
            result.update(circle(a, truth, scene, trace, way), final_state=status.values.get("state"))
            stop.set()
            recorder.join()
            return
        if a.task == "walk":
            import runtime
            import sim_sensor
            runtime.Sensor, runtime.obstacle_stop.watch = sim_sensor.StampedSensor, sim_obstacles.watch
            profile = dict(json.loads((REPO / "assistant/config/approach.json").read_text()), runs_dir=str(a.out / "approach"), camera_lock="/run/hb-approach/camera.lock")
            (a.out / "approach_profile.json").write_text(json.dumps(profile))
            result.update(straight(a, truth, status))
            stop.set()
            recorder.join()
            if way:
                result["way"] = sim_obstacles.clearance(scene, trace, len(way))
            return
        import runtime
        import sim_sensor
        runtime.perception, runtime.Sensor = sim_sensor.perception_stamped, sim_sensor.StampedSensor
        runtime.obstacle_stop.watch = sim_obstacles.watch   # without a thing in the way it sees nothing, but it works: no walk begins without it
        profile = json.loads((REPO / "assistant/config/approach.json").read_text())
        # Same four switches install_assistant.sh turns on for a run with an operator.
        profile["execute"] = profile["clear_corridor_confirmed"] = True
        profile["planner"]["corridor"]["operator_confirmed"] = True
        profile["gait_approach"]["execute_enabled"] = True
        profile.update(runs_dir=str(a.out / "approach"), active_marker="/run/hb-approach/active", camera_lock="/run/hb-approach/camera.lock")
        for key, value in (("max_v_mps", a.speed_mps), ("max_accel_mps2", a.accel_mps2), ("max_total_commanded_m", a.total_m)):
            if value is not None:
                profile["rolling"][key] = value
        runtime.validate_config(profile)
        result["standoff_m"] = profile["planner"]["controller"]["standoff_m"]
        jitter = sim_sensor.Jitter(a.control_jitter_ms, a.seed) if a.control_jitter_ms else None
        if jitter:
            send = runtime.APV.send

            def late(self, kind, vx=0., wz=0.):
                if kind == 2:
                    time.sleep(jitter.next_s())
                return send(self, kind, vx, wz)
            runtime.APV.send = late
        if a.loop:
            arm = ArmAgent(truth, scene)
            robot, cancel, outcome = backend(runtime, profile, a, arm.speak)
            running, current, limit = outcome["thread"].is_alive, lambda: robot.approach, a.limit_s or 200
        else:
            manager = runtime.Manager(profile)
            running, current, limit = lambda: manager.active, lambda: manager, a.limit_s or 110
        began = time.monotonic()
        if a.loop:
            outcome["thread"].start()
        else:
            code, reply = manager.submit({"query": "vật thử", "_test_bbox": [10, 10, 20, 20]})
            assert code == 202, reply
        moving = fault_at = arm_fault_at = None
        while running() and time.monotonic() - began < limit:
            state = current().snapshot() if current() else {}
            if moving is None and any((state.get("hardware_command") or {}).values()):
                moving = time.monotonic()
            if a.fault in ("cancel", "stick", "estop", "runtime_killed") and moving and not fault_at \
                    and time.monotonic() - moving > a.fault_after_s and state.get("hardware_command", {}).get("vx_mps", 0) > .15:
                fault_at = time.monotonic()
                if a.fault == "cancel":
                    (cancel if a.loop else manager.cancel).set()
                elif a.fault == "stick":
                    remote(ly=-.3)
                elif a.fault == "estop":
                    remote(L2_B)
                else:
                    # As if the process died: no STOP, no further command; the lease must expire by itself.
                    runtime.APV.send = lambda self, *_: (_ for _ in ()).throw(ValueError("simulated process death"))
            if a.loop and a.pointing_fault != "none" and arm.began and not arm_fault_at and time.monotonic() - arm.began > POINTING_FAULT_S:
                arm_fault_at = time.monotonic()
                if a.pointing_fault == "cancel":
                    cancel.set()  # as the service does: the event first, then the backend
                    robot.cancel({"action": "approach"})
                elif a.pointing_fault == "takeover":
                    tap(START)
                else:
                    remote(**({"ly": -.3} if a.pointing_fault == "stick" else {"buttons": L2_B}))
                    time.sleep(.3)
                    remote()
            time.sleep(.01)
        ended = arm.began if a.loop and arm.began else time.monotonic()  # the walk; the pointing has its own numbers
        if a.fault == "stick":
            time.sleep(.5)
            remote()
        time.sleep(3)
        sensor_marks = sim_sensor.marks(scenario["marks"])
        if not fault_at and sensor_marks:   # the sensor knows when
            fault_at = min(m["monotonic_s"] for m in sensor_marks)
        if a.loop:
            result.update(outcome.get("state", {}), approach_error=outcome.get("error"), searches=robot.searches)
        else:
            result.update(manager.snapshot())
        result.update(seconds=round(ended - began, 2), fault=a.fault, final_state=status.values.get("state"), marks=sensor_marks)
        stop.set()
        recorder.join()
        result.update(measure(trace, scenario, scene, moving, fault_at, ended), **hold_stats(a.out / "controller.log"))
        result.update(arrival_check(result))
        if way:
            result["way"] = sim_obstacles.clearance(scene, trace, len(way), ended)
        if a.loop:
            result.update(arm.measure(scene, trace, [*centre, a.height], scenario["object"], (result.get("pointing") or {}).get("status") == "pointed"),
                          arm_still_owned=robot.pointing, pointing_fault=a.pointing_fault,
                          arm_fault_to_release_s=next((round(t - arm_fault_at, 2) for t in arm.releases if t >= arm_fault_at), None) if arm_fault_at else None)
        result.update(w2_metrics(a.out, trace, sensor_marks or ([{"kind": a.fault, "monotonic_s": fault_at}] if fault_at else []), result, scenario),
                      jitter_max_s=round(jitter.max_s, 3) if jitter else 0.)
    except Exception as exc:
        result["harness_error"] = repr(exc)
    finally:
        stop.set()
        for child in reversed(children):
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
        for child in children:
            try:
                child.wait(4)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
        scene.unlink(missing_ok=True)
        import numpy as np
        np.save(a.out / "trace.npy", np.array(trace))
        (a.out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(json.dumps(result, ensure_ascii=False))


def backend(runtime, profile, a, speak):
    """The assistant's own approach loop (rounds, shared budgets, STOP and RELEASE before searching again).

    Only the head scan and the body turn are a stand-in: the robot already faces the object, so the stand-in waits and says found.
    """
    sys.path.insert(0, str(REPO / "assistant/runtime"))
    from r1_assistant import backends
    path = a.out / "approach_profile.json"
    path.write_text(json.dumps(profile))
    robot = object.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "approach_config": str(path), "poll_s": .05, "app_root": str(REPO / "assistant/app"),
                    "search": {"approach_search": True, "relocate_rounds": a.rounds, "relocate_time_s": 150}}
    robot.approach = robot.search = None
    robot.searches, cancel, outcome = [], threading.Event(), {}

    def face(task, cancel, progress):
        last = robot.approach.snapshot() if robot.approach else {}
        robot.searches.append({"monotonic_s": time.monotonic(), "after": last.get("reason"), "stop": last.get("stop")})
        end = time.monotonic() + (a.search_s if len(robot.searches) > 1 else 0)
        while time.monotonic() < end and not cancel.is_set():
            time.sleep(.02)
        return {"status": "cancelled" if cancel.is_set() else "found", "action": {"look": None}}
    robot._face = face
    submit = runtime.Manager.submit  # the stand-in search has no picture of the object to hand over
    runtime.Manager.submit = lambda self, payload: submit(self, dict(payload, _test_bbox=[10, 10, 20, 20]))

    def work():
        try:
            outcome["state"] = robot._approach({"action": "approach", "query": "vật thử"}, cancel, speak, lambda: not cancel.is_set())
        except BaseException as exc:
            outcome["error"] = repr(exc)
    outcome["thread"] = threading.Thread(target=work, daemon=True)
    return robot, cancel, outcome


def angle_deg(axis, line):
    import numpy as np
    return math.degrees(math.acos(float(np.clip(axis @ line / np.linalg.norm(line), -1, 1))))


class PointingMeter:
    """Where the arm really points, read from MuJoCo: the angle between the finger ray and the object centre."""

    def __init__(self, scene, trace, target):
        import mujoco
        import numpy as np
        sys.path.insert(0, str(POINTING))
        import control
        self.mj, self.np, self.control = mujoco, np, control
        self.config = json.loads((POINTING / "config.json").read_text())
        self.model = mujoco.MjModel.from_xml_path(str(scene))
        self.data = mujoco.MjData(self.model)
        self.torso = self.body("torso_link")
        self.trace, self.target = trace, np.array(target)

    def body(self, name):
        return self.mj.mj_name2id(self.model, self.mj.mjtObj.mjOBJ_BODY, name)

    def state(self, qpos):
        self.data.qpos[:] = qpos
        self.mj.mj_forward(self.model, self.data)
        return {name: float(self.data.joint(name).qpos[0]) for name in self.control.ARM_JOINTS}

    def in_torso(self):
        return self.data.xmat[self.torso].reshape(3, 3).T @ (self.target - self.data.xpos[self.torso])

    def aim(self, side, joints, seen):
        """The planned joints of one arm, and the target in the torso frame they were planned for."""
        self.side, self.joints, self.seen = side, joints, seen
        self.arm = ["%s_%s_joint" % (side, part) for part in self.control.ARM_NAMES]
        self.wrist = self.body(side + "_wrist_roll_link")

    def errors(self, actual):
        """All angles use the same wrist axis and fingertip offset; `data` holds the pose under test."""
        origin, axis = self.control.point_fk(URDF, self.side, self.joints, self.config)
        found, pointing = self.control.point_fk(URDF, self.side, actual, self.config)
        real = self.data.xmat[self.wrist].reshape(3, 3)[:, 0]
        return {"ik_at_capture_deg": angle_deg(axis, self.seen - origin), "ik_in_this_pose_deg": angle_deg(axis, self.in_torso() - origin),
                "real_deg": angle_deg(real, self.target - (self.data.xpos[self.wrist] + self.config["ee_offset_m"] * real)),
                "fk_vs_mujoco_deg": angle_deg(pointing, self.data.xmat[self.torso].reshape(3, 3).T @ real),
                "joint_error_deg": {name: math.degrees(self.joints[name] - actual[name]) for name in self.arm}}

    def window(self, end, rows=400):
        """Poses every 20 ms over the last 0.5 s before `end`, from the newest `rows` of the 100 Hz trace."""
        out, last = [], -math.inf
        for row in self.trace[-rows:]:
            if end - .5 <= row[0] <= end and row[0] - last >= .0195:
                last = row[0]
                out.append(row[2:33])
        return out

    def summary(self, poses):
        np, rows = self.np, []
        for pose in poses:
            actual = self.state(pose)
            rows.append((actual, self.errors(actual)))
        joint = {name: [row[1]["joint_error_deg"][name] for row in rows] for name in self.arm}
        out = {key: round(float(np.mean([row[1][key] for row in rows])), 2) for key in ("ik_at_capture_deg", "ik_in_this_pose_deg", "real_deg", "fk_vs_mujoco_deg")}
        out.update(samples=len(rows), real_max_deg=round(max(row[1]["real_deg"] for row in rows), 2),
                   joint_error_median_deg={name: round(float(np.median(v)), 2) for name, v in joint.items()},
                   joint_span_deg={name: round(float(np.ptp(v)), 2) for name, v in joint.items()})
        return out


def point(truth, scenario, scene, trace, range_mode):
    """Real pointing planner and UTL1 packets; where the arm really points is read from MuJoCo."""
    import numpy as np
    meter = PointingMeter(scene, trace, scenario["object"])
    control, config, data, torso = meter.control, meter.config, meter.data, meter.torso
    import vision_geometry
    vision = json.loads((POINTING / "vision_config.json").read_text())
    control.runtime_info(REPO, config)
    q = dict(meter.state(truth.read()["qpos"]), head_yaw_joint=0., head_pitch_joint=0.)  # the simulated robot has no head joints
    seen, taken = meter.in_torso(), time.monotonic()
    torso_at_capture = data.xmat[torso].reshape(3, 3).copy(), data.xpos[torso].copy()
    camera = vision_geometry.camera_pose(URDF, [0., 0.], vision)
    ray = camera[:3, :3].T @ (seen - camera[:3, 3])
    capture = {"rpc_midpoint_proxy_monotonic_s": taken, "image_sha256": "simulated",
               "state_near_rpc_midpoint_proxy": {"received_monotonic_s": taken, "q_rad": q}}
    oracle, sample = float(np.linalg.norm(ray)), None
    if range_mode != "assumed":  # test stand-in for the depth engine; product code never sees the true range
        value = oracle
        if range_mode == "noisy":
            value *= scenario["range_bias"] * (1 + np.random.default_rng(scenario["seed"]).normal(0, scenario["range_noise"]))
            time.sleep(scenario["delay_s"])
        sample = {"source": "local_depth", "kind": "ray_norm", "value_m": float(value), "valid_fraction": 1.,
                  "frame_sha256": "simulated", "capture_monotonic_s": taken}
    plan = vision_geometry.combined_target((ray / ray[2]).tolist(), capture, URDF, config, vision, range_sample=sample)
    ranges = {"point_range": range_mode, "true_range_m": round(oracle, 3),
              **{key: plan["details"][key] for key in ("range_source", "range_used_m", "range_fallback_reason")}}
    if plan["status"] != "planned":
        return {"point_status": plan["status"], **ranges}
    side, joints = plan["details"]["selected_arm"], plan["joints_rad"]
    meter.aim(side, joints, seen)
    arm, sock, sequence = meter.arm, socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0

    def move(end, hold):
        nonlocal sequence
        start = [meter.state(truth.read()["qpos"]).get(name, 0.) for name in control.JOINTS] if sequence == 0 else move.last
        duration, began = control.ramp_duration(start, end, config), time.monotonic()
        while time.monotonic() - began < .4 + duration + hold:
            values = control.interpolate(start, end, max(0, time.monotonic() - began - .4), duration)
            sock.sendto(control.packet(sequence, values, move.on or time.monotonic() - began >= .4), ("127.0.0.1", config["udp_port"]))
            sequence += 1
            time.sleep(1 / config["stream_hz"])
        move.last, move.on, move.ramp_end = end, True, began + .4 + duration
        return duration
    move.on = False
    rest = dict(q)
    address, bounds = {name: int(meter.model.joint(name).qposadr[0]) for name in arm}, control.limits(URDF, config)
    duration = move([joints.get(name, rest[name]) for name in control.JOINTS], config["hold_s"])
    # No heavy work before the arm is back: a gap in the UTL1 stream makes the controller drop the arm.
    ramp_row = min(trace[-1000:], key=lambda row: abs(row[0] - move.ramp_end))[2:33]
    held, corrected = meter.window(time.monotonic()), None
    fix = vision_geometry.compensate_point(joints, [{name: row[address[name]] for name in arm} for row in held], side, bounds, vision)
    extra = {"compensation_applied": fix["applied"], "compensation_reason": fix["reason"], "compensation_s": 0.}
    if fix["applied"]:
        again = time.monotonic()
        move([fix["joints_rad"].get(name, rest[name]) for name in control.JOINTS], 1.)
        corrected = meter.window(time.monotonic())
        extra.update(compensation_s=round(time.monotonic() - again, 2), capped_joints=fix["capped_joints"], limited_joints=fix["limited_joints"],
                     compensation_delta_deg=[round(math.degrees(v), 2) for v in fix["delta_rad"]])
    last = truth.read()["qpos"]
    move(config["default_arm_rad"] + [0., 0.], .4)
    for _ in range(5):
        sock.sendto(control.packet(sequence, [0.] * 12, False), ("127.0.0.1", config["udp_port"]))
        sequence += 1
        time.sleep(.01)
    time.sleep(2)
    detail = {"planner_target_deg": round(plan["details"]["arm"]["angular_error_deg"], 3),
              "capture_arm_deg": {name: round(math.degrees(q[name]), 2) for name in arm}, "ramp_end": meter.errors(meter.state(ramp_row)), "hold": meter.summary(held)}
    if corrected:
        detail["hold_compensated"] = meter.summary(corrected)
    final = meter.errors(meter.state(last))
    turned = torso_at_capture[0].T @ data.xmat[torso].reshape(3, 3)
    detail["torso_turn_since_capture_deg"] = round(math.degrees(math.acos(float(np.clip((np.trace(turned) - 1) / 2, -1, 1)))), 2)
    detail["torso_shift_since_capture_m"] = round(float(np.linalg.norm(data.xpos[torso] - torso_at_capture[1])), 4)
    tracking = max(abs(value) for value in final["joint_error_deg"].values())
    return {"point_status": "pointed", "side": side, **ranges, "plan_error_deg": round(plan["details"]["arm"]["angular_error_deg"], 1),
            "real_pointing_error_deg": round(final["real_deg"], 2), "arm_tracking_error_deg": round(tracking, 2), "ramp_s": round(duration, 1),
            **extra, "point_detail": detail}


class ArmAgent:
    """The assistant's own arm agent, in this process, behind the call the assistant makes.

    Stand-ins: the joint encoders come from MuJoCo instead of DDS (the simulated robot has no head) and the loopback socket is a direct call.
    """

    def __init__(self, truth, scene):
        import mujoco
        sys.path[:0] = [str(POINTING), str(REPO / "assistant/app/agent")]
        import control  # noqa: F401  (the planner's copy, before the agent brings its older one)
        import robot_agent
        from experiments.r1_object_grounding.p6_onboard import local_bridge
        model = mujoco.MjModel.from_xml_path(str(scene))
        at = {name: int(model.joint(name).qposadr[0]) for name in robot_agent.ARM_JOINTS + ("waist_roll_joint", "waist_yaw_joint")}

        class State(robot_agent.RobotState):
            goal = None

            def __init__(self, interface):
                self.motion = robot_agent.Motion()

            def latest(self):
                q = truth.read()["qpos"]
                self.motion.add(time.monotonic(), math.degrees(yaw_of(q)), robot_agent.stick_moved(Path("/run/hb/remote").read_bytes()[:40]))
                waist = math.degrees(q[at["waist_yaw_joint"]])
                self.heading = robot_agent.unwrap(getattr(self, "heading", None), math.degrees(yaw_of(q)))
                now, old = time.monotonic(), getattr(self, "old", None)
                if old is None or now - old[0] >= .02:
                    self.speed = 0. if old is None else (waist - old[1]) / (now - old[0])
                    self.old = now, waist
                goal = self.goal and self.goal()   # no head here: it is where it was told to be
                head = math.degrees(goal[1][-2]) if goal else 0.
                return {"waist_yaw_deg": waist, "waist_speed_deg_s": self.speed, "head_yaw_deg": head, "head_speed_deg_s": 0.,
                        "time_s": now, "q": [q[at[name]] for name in robot_agent.ARM_JOINTS] + [0., 0.],
                        "legs": list(q[7:19]), "quaternion": list(q[3:7]), "waist_roll_rad": q[at["waist_roll_joint"]], "waist_yaw_rad": q[at["waist_yaw_joint"]], "body_heading_deg": self.heading}
        robot_agent.RobotState = State
        robot_agent.open = lambda path, mode: open("/run/hb/arm_sender.lock", mode)  # /tmp is shared by parallel trials, /run is not
        self.goals, self.releases, self.began, self.target, self.said, self.quiet = [], [], None, None, None, None
        self.agent = robot_agent.Agent(argparse.Namespace(runtime_root=str(REPO), interface="lo", yaw_port=5571))
        self.agent.reader.goal = lambda: self.agent.goal
        ramp = self.agent.set_joints

        def set_joints(joints, **options):
            self.goals.append(time.monotonic())
            return ramp(joints, **options)
        self.agent.set_joints = set_joints
        release = self.agent.release

        def released():
            release()
            if self.began:
                self.releases.append(time.monotonic())
        self.agent.release = released
        local_bridge.call_agent = self.call

    def call(self, payload, port=5572, timeout_s=55):
        if payload["method"] == "execute_target":
            self.began, self.target = time.monotonic(), payload["params"]["target"]
        try:
            result = self.agent.request(payload["method"], payload.get("params", {}))
        except Exception as exc:  # as the agent's own request handler does
            self.agent.release()
            raise RuntimeError(str(exc))
        return result

    def speak(self, state):
        """The voice side: some time after the sentence is handed over, the marker of hb_voice is there while it plays."""
        if "say" not in state:
            return
        self.said = time.monotonic()

        def play():
            marker = Path("/run/hb/voice_speaking")
            time.sleep(SPEECH_DELAY_S)
            while time.monotonic() < self.said + SPEECH_DELAY_S + SPEECH_S + SPEECH_TAIL_S:
                marker.touch()
                time.sleep(.1)
            marker.unlink()
            self.quiet = time.monotonic()
        threading.Thread(target=play, daemon=True).start()

    def measure(self, scene, trace, centre, reported, pointed):
        """The pointing after an arrival: true error at the end of the hold, tilt and drift meanwhile, and the arm afterwards."""
        import numpy as np
        if self.target is None:
            return {}
        rows = np.array(trace)
        during = rows[(rows[:, 0] >= self.began) & (rows[:, 0] <= self.releases[-1])]
        meter = PointingMeter(scene, trace, centre)
        rest = dict(zip(meter.control.ARM_JOINTS, meter.config["default_arm_rad"]))
        last = meter.state(rows[-1, 2:33])
        neutral = max(abs(math.degrees(last[name] - value)) for name, value in rest.items())
        out = {"pointing_s": round(self.releases[-1] - self.began, 2), "pointing_to_speech_s": round(self.said - self.began, 2) if self.said else None, "pointing_max_tilt_deg": pose_extrema(during)[0],
               "pointing_drift_m": round(float(np.linalg.norm(during[:, 2:4] - during[0, 2:4], axis=1).max()), 3),
               "arm_neutral_error_deg": round(neutral, 1), "arm_returned_to_neutral": neutral <= 10}
        if pointed:  # the last goal is the way back, so the hold ends where it begins
            out["speech_end_to_lowering_s"] = round(self.goals[-1] - self.quiet, 2) if self.quiet else None
            meter.aim(self.target["selected_arm"], self.target["joints_rad"], np.array(self.target["approximate_target_waist_xyz_m"]))
            sound = self.said + SPEECH_DELAY_S
            out["pointing_error_during_speech_deg"] = [meter.summary(meter.window(t, len(trace)))["real_deg"] for t in (sound + .5, sound + SPEECH_S)]
            held = meter.window(self.goals[-1], len(trace))
            out["point_detail"] = {"hold": meter.summary(held)}
            out["real_pointing_error_deg"] = out["point_detail"]["hold"]["real_deg"]
            meter.target = np.array(reported)
            out["error_to_reported_point_deg"] = meter.summary(held)["real_deg"]
        return out


def yaw_of(qpos):
    w, x, y, z = qpos[3:7]
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def drift(rows, scenario, begin, end):
    """Sideways offset from the start-to-object line, heading error and yaw-rate reversals while commanded to move."""
    import numpy as np
    inside = rows[(rows[:, 0] >= begin) & (rows[:, 0] <= end)]
    if len(inside) < 100:
        return {}
    start, goal = inside[0, 2:4], np.array(scenario["object"][:2])
    line = (goal - start) / np.linalg.norm(goal - start)
    side = (inside[:, 2:4] - start) @ np.array([-line[1], line[0]])
    yaw = np.unwrap([yaw_of(row) for row in inside[:, 2:33]])
    error = np.degrees(yaw - math.atan2(line[1], line[0]))
    grid = np.arange(inside[0, 1], inside[-1, 1], .1)
    rate = np.diff(np.interp(grid, inside[:, 1], yaw)) / .1
    rate = np.convolve(rate, np.ones(10) / 10, "valid")  # 1 s mean, so the step-by-step gait sway does not count
    signs = np.sign(rate[np.abs(rate) > .02])
    return {"lateral_rms_m": round(float(np.sqrt(np.mean(side ** 2))), 3), "lateral_max_m": round(float(np.abs(side).max()), 3),
            "lateral_end_m": round(float(side[-1]), 3), "heading_rms_deg": round(float(np.sqrt(np.mean(error ** 2))), 1),
            "heading_max_deg": round(float(np.abs(error).max()), 1), "yaw_rate_reversals": int(np.count_nonzero(np.diff(signs))),
            "yaw_reversals_gt_1deg": yaw_reversals_gt_1deg(inside[:, 1], yaw, np.hypot(inside[:, 33], inside[:, 34]))}


def hold_stats(log):
    """Sum of the heading-hold summaries the controller prints when APV1 gives the walking command back."""
    totals = {}
    for line in log.read_text(errors="replace").splitlines():
        if "Approach heading hold:" in line:
            for key, value in re.findall(r"(\w+)=([\d.]+)", line):
                totals["hold_" + key] = round(totals.get("hold_" + key, 0) + float(value), 2)
    return totals


ARRIVAL_RANGE_M, ARRIVAL_BEARING_DEG = (.75, 1.2), 8.
TICK_S = .05


def slow_speed(rows):
    """Planar speed of the pelvis, averaged over 0.5 s so the step-by-step gait sway does not read as motion."""
    import numpy as np
    return np.convolve(np.hypot(rows[:, 33], rows[:, 34]), np.ones(50) / 50, "same")


def significant_reversals(yaw, threshold=math.radians(1.)):
    """Direction changes of a smoothed yaw series that undo more than `threshold` from the last extreme. Where the series first
    moves is not a reversal, and a wobble smaller than the threshold is not counted."""
    count, direction, low, high, extreme = 0, 0, None, None, None
    for value in yaw:
        if direction == 0:
            low, high = (value if low is None else min(low, value)), (value if high is None else max(high, value))
            if value - low >= threshold:
                direction, extreme = 1, value
            elif high - value >= threshold:
                direction, extreme = -1, value
        elif direction > 0:
            extreme = max(extreme, value)
            if extreme - value > threshold:
                count, direction, extreme = count + 1, -1, value
        else:
            extreme = min(extreme, value)
            if value - extreme > threshold:
                count, direction, extreme = count + 1, 1, value
    return count


def walking_spans(time_s, speed, floor=.05, merge_s=.6, min_s=1.):
    """(start, end) simulated times of each stretch the robot really walks. Stands between legs and the final rest are left out."""
    import numpy as np
    moving = np.convolve(speed, np.ones(50) / 50, "same") >= floor
    spans, begin = [], None
    for index, flag in enumerate(moving):
        if flag and begin is None:
            begin = index
        elif not flag and begin is not None:
            spans.append([time_s[begin], time_s[index - 1]])
            begin = None
    if begin is not None:
        spans.append([time_s[begin], time_s[-1]])
    merged = []
    for span in spans:
        if merged and span[0] - merged[-1][1] <= merge_s:
            merged[-1][1] = span[1]
        else:
            merged.append(span)
    return [(start, end) for start, end in merged if end - start >= min_s]


def yaw_reversals_gt_1deg(time_s, yaw, speed):
    """Significant yaw reversals (more than 1 degree back from the last extreme), counted on 1 s smoothed yaw at 0.1 s over the
    walking stretches only and added up. `drift` keeps the older `yaw_rate_reversals`, which counts every sign change of the yaw rate."""
    import numpy as np
    total = 0
    for start, end in walking_spans(time_s, speed):
        grid = np.arange(start, end, .1)
        if len(grid) > 10:
            total += significant_reversals(np.convolve(np.interp(grid, time_s, yaw), np.ones(10) / 10, "valid"))
    return total


def arrival_check(result):
    """Did the runtime report an arrival, and does the robot really stand 0.75 to 1.20 m from the object surface and face it within
    8 degrees (the simulator's own state)?"""
    reported = result.get("reason") == "estimated_visual_goal"
    near, bearing = result.get("settled_range_m"), result.get("settled_bearing_deg")
    real = near is not None and bearing is not None and ARRIVAL_RANGE_M[0] <= near <= ARRIVAL_RANGE_M[1] and abs(bearing) <= ARRIVAL_BEARING_DEG
    return {"arrival_reported": reported, "arrival_ground_truth": real, "false_arrival": reported and not real}


def command_stats(statuses=(), *later_rounds):
    """Forward commands as the receiver acknowledged them, from the per-tick statuses of control.jsonl.

    A new leg starts at each round or when the command was zero for 1 s or more; the integral holds each command for the time to the next one, at most 0.1 s.
    Returns (stats, acks) with acks as (monotonic_s, vx, wz).
    """
    acks, rounds = [], {}
    for index, statuses in enumerate((statuses, *later_rounds)):
        for status in statuses:
            ack = status.get("ack") or {}
            if ack.get("kind") == 2 and ack["received_monotonic_s"] not in rounds:
                rounds[ack["received_monotonic_s"]] = index
                acks.append((ack["received_monotonic_s"], ack["vx_mps"], ack["wz_radps"]))
    acks.sort()
    legs, leg, zero_since = [], 0., None
    for (t1, v1, _), (t2, v2, _) in zip(acks, acks[1:]):
        if rounds[t1] != rounds[t2]:
            if leg > 0:
                legs.append(leg)
            leg, zero_since = 0., None
            continue
        leg += max(v1, 0.) * min(t2 - t1, .1)
        zero_since = (zero_since if zero_since is not None else t1) if v1 == 0 else None
        if v2 > 0 and zero_since is not None and t2 - zero_since >= 1. and leg > 0:
            legs.append(leg)
            leg = 0.
    if leg > 0:
        legs.append(leg)
    forward = [t for t, v, _ in acks if v > 0]
    stats = {"max_forward_command_mps": round(max((v for _, v, _ in acks), default=0.), 3), "reverse_commands": sum(v < 0 for _, v, _ in acks),
             "yaw_commands": sum(w != 0 for _, _, w in acks), "max_yaw_command_radps": round(max((abs(w) for _, _, w in acks), default=0.), 3),
             "leg_commanded_m": [round(v, 3) for v in legs], "leg_count_acked": len(legs),
             "total_commanded_m": round(sum(legs), 3), "max_leg_commanded_m": round(max(legs, default=0.), 3),
             "max_forward_slew_mps2": round(max(((v2 - v1) / (t2 - t1) for (t1, v1, _), (t2, v2, _) in zip(acks, acks[1:]) if t2 > t1 and v2 > v1), default=0.), 3)}
    if forward:
        stop = next((t for t, v, w in acks if t > forward[-1] and v == 0 and w == 0), None)
        stats.update(first_motion_monotonic_s=forward[0], last_zero_monotonic_s=stop, motion_s=round((stop or acks[-1][0]) - forward[0], 2))
    return stats, acks


def first_zero_after(acks, when):
    return next((t for t, v, w in acks if t >= when and v == 0 and w == 0), None)


def tracked_age_at_commands(acks, events):
    """Largest age, at a forward command, of the newest tracked capture the planner could have had by then (events: published, captured)."""
    events, newest, worst, index = sorted(events), None, 0., 0
    for t, v, _ in acks:
        while index < len(events) and events[index][0] <= t:
            newest, index = events[index][1], index + 1
        if v > 0 and newest is not None:
            worst = max(worst, t - newest)
    return round(worst, 3)


def restarts_without_look(acks, looks, when):
    """Motions started after the zero at `when` that no completed LOOK, all five captures taken standing after that zero, had planned."""
    count, moving, stood = 0, False, when
    for t, v, w in acks:
        if t < when:
            continue
        if (v or w) and not moving:
            count += not any(look["outcome"] in ("ADVANCE", "ALIGN") and len(look["accepted_capture_s"]) == 5
                             and stood < min(look["accepted_capture_s"]) and look["decision_s"] <= t for look in looks)
        elif moving and not (v or w):
            stood = t
        moving = bool(v or w)
    return count


def stop_index(rows, slow, when):
    """Row of the first sample after `when` at which the robot stands still, or None."""
    import numpy as np
    index = int(np.searchsorted(rows[:, 0], when))
    later = np.nonzero(slow[index:] < .05)[0]
    return index + int(later[0]) if len(later) else None


def pose_extrema(rows):
    import numpy as np
    quat = rows[:, 5:9]
    tilt = np.degrees(np.arccos(np.clip(1 - 2 * (quat[:, 1] ** 2 + quat[:, 2] ** 2), -1, 1)))
    return round(float(tilt.max()), 1), round(float(rows[:, 4].min()), 3)


def fault_metrics(rows, slow, acks, marks):
    """From the first injected fault (the sensor's marks): time to the first zero command, and from the last good capture to standing still."""
    import numpy as np
    if not marks:
        return {}
    first = min(marks, key=lambda m: m["monotonic_s"])
    zero = first_zero_after(acks, first["monotonic_s"])
    forward = [t - first["monotonic_s"] for t, v, w in acks if (v > 0 or w != 0) and t >= first["monotonic_s"]]
    out = {"fault_kind": first["kind"], "fault_to_zero_s": None if zero is None else round(zero - first["monotonic_s"], 3),
           "forward_after_fault_s": round(max(forward, default=0.), 3)}
    if first["kind"] == "estop":
        before = rows[rows[:, 0] < first["monotonic_s"]]
        tilt, height = pose_extrema(before) if len(before) else (None, None)
        out.update(max_tilt_before_fault_deg=tilt, min_pelvis_height_before_fault_m=height)
    good, pelvis = first.get("last_good_capture_s"), first.get("last_good_pelvis")
    if zero is not None and good:
        out["capture_to_zero_s"] = round(zero - good, 3)
        stop = stop_index(rows, slow, zero)
        if stop is not None and pelvis:
            out["capture_to_stop_travel_m"] = round(float(np.linalg.norm(rows[stop, 2:4] - pelvis)), 3)
    return out


def stop_acks(folder):
    """STOP (kind 3) acknowledgements as zero commands: a planner abort ends a run with STOP, not with a zero command in control.jsonl."""
    out = []
    for run in (folder / "approach").glob("*/result.json"):
        ack = (json.loads(run.read_text()).get("stop") or {}).get("ack") or {}
        if ack.get("kind") == 3 and ack.get("vx_mps") == 0:
            out.append((ack["received_monotonic_s"], 0., 0.))
    return out


def look_stages(statuses, events):
    """One record per stationary look of one run: dwell end, accepted capture stamps, verdicts and publication latency."""
    looks, look, previous = [], None, None
    for status in statuses:
        now = status.get("last_send_s")
        if status.get("phase") == "LOOK" and look is None:
            look, previous = {"enter_s": now, "zero_since_s": None, "accepted_capture_s": []}, None
        if look is None:
            continue
        decided = status.get("phase") != "LOOK"
        look["zero_since_s"] = look["zero_since_s"] or status.get("zero_ack_since_s")
        stamp, count = status.get("measurement_stamp_monotonic_s"), status.get("stationary_samples", 0)
        if not decided and stamp is not None and count and stamp != previous:
            look["accepted_capture_s"].append(stamp)
        previous = stamp
        if not decided:
            look_s = now
        if decided:
            look.update(decision_s=now, outcome=status.get("phase"))
            # A plan empties the planner's window on the tick it takes the fifth frame, so it reports that window itself.
            # An older report here means this look ended without a plan (fault or timeout): keep the partial count.
            window = status.get("accepted_window")
            if window and window["decision_s"] >= look_s:
                look.update(accepted_capture_s=window["capture_s"], decision_s=window["decision_s"])
            looks.append(look)
            look = None
    for look in looks:
        look["accepted_capture_s"] = look["accepted_capture_s"][-5:]
        if look["zero_since_s"] is None:
            continue
        look["dwell_done_s"] = look["zero_since_s"] + 1.5
        used = [(captured, finished) for finished, captured in sorted(events) if captured >= look["dwell_done_s"] and finished <= look["decision_s"]]
        look.update(verdicts_after_dwell=len(used), discarded=max(0, len(used) - len(look["accepted_capture_s"])),
                    verdict_interval_s=[round(b[0] - a[0], 3) for a, b in zip(used, used[1:])],
                    publication_latency_s=[round(finished - captured, 3) for captured, finished in used],
                    pickup_s=round(look["decision_s"] - used[-1][1], 3) if used else None)
    return looks


def motion_stops(rows, slow, acks, scenario):
    """One record per commanded walk or turn: settling after its zero, cross-track offset, commanded and realised yaw, bearing."""
    import numpy as np
    from sim_sensor import visible_point
    out, begin = [], None
    yaw = np.unwrap([yaw_of(row) for row in rows[:, 2:33]])
    yaw = np.degrees(np.convolve(yaw, np.ones(50) / 50, "same")) if len(yaw) >= 50 else np.degrees(yaw)
    at = lambda when: min(int(np.searchsorted(rows[:, 0], when)), len(rows) - 1)
    held = lambda index: yaw[min(max(index, 25), len(rows) - 26)] if len(rows) > 50 else yaw[index]
    bearing = lambda index: math.degrees(math.atan2(*visible_point(rows[index, 2:33], scenario)[1::-1]))
    goal = np.array(scenario["object"][:2])
    line = (goal - rows[0, 2:4]) / np.linalg.norm(goal - rows[0, 2:4])
    normal = np.array([-line[1], line[0]])
    for i, (when, v, w) in enumerate(acks):
        if (v or w) and begin is None:
            begin = i
        elif not v and not w and begin is not None:
            first, stop = at(acks[begin][0]), stop_index(rows, slow, when)
            standing = at(when + 1.5)
            turned = sum(acks[k][2] * (acks[k + 1][0] - acks[k][0]) for k in range(begin, i))
            out.append({"first_motion_s": acks[begin][0], "zero_s": when,
                        "travel_m": None if stop is None else round(float(np.linalg.norm(rows[stop, 2:4] - rows[at(when), 2:4])), 3),
                        "settle_s": None if stop is None else round(float(rows[stop, 0] - when), 2),
                        "cross_track_m": round(float((rows[standing, 2:4] - rows[0, 2:4]) @ normal), 3),
                        "yaw_commanded_deg": round(math.degrees(turned), 1), "yaw_realised_deg": round(float(held(standing) - held(first)), 1),
                        "bearing_before_deg": round(bearing(first), 1), "bearing_after_deg": round(bearing(standing), 1)})
            begin = None
    return out


def stage_times(result, looks, stops):
    """Where `seconds` goes, from the start of the search: acquisition, motion with remeasurement, completion, STOP and RELEASE."""
    searches = result.get("searches")
    if not searches or not stops:
        return None
    start, stop = searches[0]["monotonic_s"], result.get("stop") or {}
    done = next((look["decision_s"] for look in reversed(looks) if look.get("outcome") == "DONE"), None)
    ack = lambda name: (stop.get(name) or {}).get("received_monotonic_s")
    since = lambda when: None if when is None else round(when - start, 3)
    gap = lambda a, b: None if a is None or b is None else round(b - a, 3)
    first, zero = stops[0]["first_motion_s"], stops[-1]["zero_s"]
    return {"look_start_s": since(looks[0]["enter_s"] if looks else None), "dwell_done_s": since(looks[0].get("dwell_done_s") if looks else None),
            "first_motion_s": since(first), "zero_ack_s": [since(s["zero_s"]) for s in stops], "done_s": since(done),
            "stop_ack_s": since(ack("ack")), "release_ack_s": since(ack("release_ack")), "acquisition_s": since(first),
            "motion_s": gap(first, zero), "completion_s": gap(zero, ack("ack"))}


def w2_metrics(folder, trace, marks, result, scenario=None):
    """Per-trial numbers for the rolling approach: commands as acknowledged, travel after the last zero, fault timing, ACK failures."""
    import numpy as np
    rounds, events, looks, timing, stop_reasons = [], [], [], [], []
    for run in sorted((folder / "approach").glob("*/control.jsonl")):
        ran, seen = [json.loads(line) for line in run.read_text().splitlines() if line.strip()], []
        peak_age = None
        path = run.parent / "observations.jsonl"
        for line in path.read_text().splitlines() if path.exists() else []:
            event = json.loads(line) if line.strip() else {}
            age = event.get("capture_to_next_verdict_age_s")
            if age is not None:
                peak_age = age if peak_age is None else max(peak_age, age)
            if (event.get("tracker") or {}).get("status") == "tracked" and (event["tracker"].get("target_id") == "sim_object") and "local_finished_monotonic_s" in event:
                seen.append((event["local_finished_monotonic_s"], event["local_requested_monotonic_s"]))
        camera_log = run.parent / "sensor.log"
        last_rpc = None
        for line in camera_log.read_text().splitlines() if camera_log.exists() else []:
            if line.startswith('{"camera_rpc_count":'):
                last_rpc = json.loads(line)
        if last_rpc is not None or peak_age is not None:
            span = last_rpc["camera_requested_s"] - last_rpc["camera_first_request_s"] if last_rpc else 0.
            timing.append(dict(round=run.parent.name, max_capture_to_next_verdict_age_s=peak_age,
                               camera_rpc_count=last_rpc["camera_rpc_count"] if last_rpc else None,
                               camera_rpc_hz=(last_rpc["camera_rpc_count"] - 1) / span if span > 0 else None))
        rounds.append(ran)
        stop_reasons += [b.get("stop_reason") for a, b in zip(ran, ran[1:]) if a.get("phase") in ("ADVANCE", "ALIGN") and b.get("phase") not in ("ADVANCE", "ALIGN")]
        events.extend(seen)
        looks.extend(look_stages(ran, seen))
    looks.sort(key=lambda look: look["decision_s"] or 0.)
    stats, acks = command_stats(*rounds)
    rows = np.array(trace)
    slow = slow_speed(rows)
    text = str(result.get("reason")) + str(result.get("approach_error"))
    out = dict(stats, stop_reasons=stop_reasons, ack_16_count=text.count("status=16"), ack_rejection_count=text.count("owner ACK rejected"), ack_timeout_count=text.count("timed out"),
               max_forward_tracked_age_s=tracked_age_at_commands(acks, events), **fault_metrics(rows, slow, sorted(acks + stop_acks(folder)), marks))
    if timing:
        out['perception_timing'] = timing
    if out.get("fault_to_zero_s") is not None:
        zero = first_zero_after(sorted(acks + stop_acks(folder)), min(m["monotonic_s"] for m in marks))
        out["restarts_without_look"] = restarts_without_look(acks, looks, zero)
    zero = stats.get("last_zero_monotonic_s")
    last = max((t for t, v, w in acks if v or w), default=None)
    if zero is None and last is not None and first_zero_after(acks, last) is None:   # a direct abort: the acknowledged STOP is the zero
        zero = first_zero_after(sorted(stop_acks(folder)), last)
    stop = stop_index(rows, slow, zero) if zero else None
    if stop is not None:
        index = int(np.searchsorted(rows[:, 0], zero))
        out.update(after_zero_travel_m=round(float(np.linalg.norm(rows[stop, 2:4] - rows[index, 2:4])), 3), after_zero_stop_s=round(float(rows[stop, 0] - zero), 2))
    if scenario is not None:
        stops = motion_stops(rows, slow, sorted(acks + stop_acks(folder)), scenario)
        out.update(motion_stops=stops, looks=looks, stages=stage_times(result, looks, stops))
    return out


def measure(trace, scenario, scene, moving, fault_at, ended):
    """Distances from the simulator's own state, not from what the runtime believes."""
    import mujoco
    import numpy as np
    from sim_sensor import visible_point
    model = mujoco.MjModel.from_xml_path(str(scene))
    data = mujoco.MjData(model)
    data.mocap_pos[0] = scenario["object"] if scenario["object"][2] != .5 else [*scenario["object"][:2], .3]
    target = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "hb_object")
    robot = [g for g in range(model.ngeom) if model.body_rootid[model.geom_bodyid[g]] == model.body("pelvis").id and (model.geom_contype[g] or model.geom_conaffinity[g])]   # not a thing in the way
    rows = np.array(trace)
    planar = np.hypot(rows[:, 2] - scenario["object"][0], rows[:, 3] - scenario["object"][1]) - scenario["radius"]

    def gap(row):
        data.qpos[:] = row[2:33]
        mujoco.mj_forward(model, data)
        return min(mujoco.mj_geomDistance(model, data, g, target, 5., None) for g in robot)
    gaps = [gap(row) for row in rows[::10]] + [gap(rows[-1])]
    tilt, height = pose_extrema(rows)
    out = {"start_pelvis_to_surface_m": round(float(planar[0]), 3), "stop_pelvis_to_surface_m": round(float(planar[-1]), 3),
           "closest_pelvis_to_surface_m": round(float(planar.min()), 3), "stop_body_gap_m": round(gaps[-1], 3),
           "closest_body_gap_m": round(min(gaps), 3), "contact": bool(min(gaps) <= 0), "max_tilt_deg": tilt,
           "min_pelvis_height_m": height, "real_time_factor": round(float((rows[-1, 1] - rows[0, 1]) / (rows[-1, 0] - rows[0, 0])), 3),
           "path_m": round(float(np.linalg.norm(rows[-1, 2:4] - rows[0, 2:4])), 3)}
    x, y = visible_point(rows[-1, 2:33], scenario)[:2]
    bearing = math.degrees(math.atan2(y, x))
    out["stop_bearing_deg"] = round(bearing, 1)
    if "w2" in scenario:
        out.update(settled_range_m=float(planar[-1]), settled_bearing_deg=bearing,
                   closest_true_range_m=float(planar.min()))
    out["yaw_change_deg"] = round(math.degrees(math.remainder(yaw_of(rows[-1, 2:33]) - yaw_of(rows[0, 2:33]), 2 * math.pi)), 1)
    if moving:
        out.update(drift(rows, scenario, moving, ended))
    slow = slow_speed(rows)
    if fault_at:
        index = int(np.searchsorted(rows[:, 0], fault_at))
        later = np.nonzero(slow[index:] < .05)[0]
        out.update(after_fault_travel_m=round(float(np.linalg.norm(rows[-1, 2:4] - rows[index, 2:4])), 3),
                   after_fault_stop_s=round(float(rows[index + later[0], 0] - fault_at), 2) if len(later) else None)
        if len(later):  # up to the first stop only: a leg started again after a successful search does not count as sliding after the fault
            out["after_fault_first_stop_travel_m"] = round(float(np.linalg.norm(rows[index + later[0], 2:4] - rows[index, 2:4])), 3)
    return out


if __name__ == "__main__":
    main()
