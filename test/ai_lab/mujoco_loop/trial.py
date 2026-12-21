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
START, R1_R2, L2_UP, R2_A, L2_B = 0, 0x0011, 0x1020, 0x0110, 0x0220

SCENE = """<mujoco model="hb approach">
  <compiler angle="radian" meshdir="assets"/>
  <include file="unitree_r1/xmls/r1.xml"/>
  <default><geom friction="{mu} 0.005 0.0001" solimp="0.9 0.95 0.001" solref="0.002 1"/></default>
  <worldbody>
    <light pos="0 0 1.5" dir="0 0 -1" directional="true"/>
    <geom name="floor" size="0 0 0.05" type="plane"/>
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
                    "high_state": self.values.get("state", "UNKNOWN"), "high_mode": self.values.get("mode", ""),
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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--sim", type=Path, required=True, help="patched simulator tree (contains unitree_mujoco/)")
    p.add_argument("--controller", type=Path, required=True, help="built run_r1")
    p.add_argument("--project", type=Path, required=True, help="controller project directory for the simulation")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--task", default="approach", choices=["approach", "point"])
    p.add_argument("--point-range", default="assumed", choices=["assumed", "oracle", "noisy"], help="with --task point: range given to the planner")
    p.add_argument("--point-compensation", action="store_true", help="with --task point: one static correction ramp after the hold")
    p.add_argument("--height", type=float, default=.3, help="object centre above the floor")
    p.add_argument("--distance", type=float, default=2.)
    p.add_argument("--bearing-deg", type=float, default=0.)
    p.add_argument("--standoff", type=float, help="override the configured standoff")
    p.add_argument("--range-noise", type=float, default=.03)
    p.add_argument("--range-bias", type=float, default=1.)
    p.add_argument("--delay-s", type=float, default=.25)
    p.add_argument("--friction", type=float, default=.9)
    p.add_argument("--motor-delay-ms", type=int, default=0)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--fault", default="none", choices=["none", "cancel", "stick", "estop", "vision_lost", "runtime_killed",
                                                       "lost_align", "lost_advance", "lost_recheck"])
    p.add_argument("--fault-after-s", type=float, default=8., help="after the first motion command")
    p.add_argument("--steer", default="none", help="experiment while walking straight: bias:RAD_S or imu:GAIN")
    p.add_argument("--loop", action="store_true", help="run the assistant's own approach loop (rounds, budgets, search again) instead of one round")
    p.add_argument("--rounds", type=int, default=2, help="with --loop: how many times it may search again")
    p.add_argument("--search-s", type=float, default=3., help="with --loop: how long the stand-in head scan takes")
    p.add_argument("--gate", type=float, default=0., help="tracker loses the target once its range falls below this fraction of the range at its seed (0 = never)")
    a = p.parse_args()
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
    scene.write_text(SCENE.format(mu=a.friction, r=radius))
    os.environ.update(HB_SIM_REMOTE="/run/hb/remote", HB_SIM_TRUTH="/run/hb/truth", HB_PROJECT_DIR=str(a.project.resolve()),
                      R1_APPROACH_PORT="5573", R1_APPROACH_ALLOW_NONZERO="1", HOME="/run/hb",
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
    children, result = [], {"name": a.out.name, "standoff_override": a.standoff}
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
        tap(R2_A)
        status.wait("LOCOMOTION", 8)
        time.sleep(2)
        truth = Truth()
        # Put the object at the requested range and bearing from where the robot really stands.
        x, y = truth.read()["qpos"][:2]
        w, qx, qy, qz = truth.read()["qpos"][3:7]
        heading = math.atan2(2 * (w * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)) + angle
        centre = x + (a.distance + radius) * math.cos(heading), y + (a.distance + radius) * math.sin(heading)
        place(*centre, a.height)
        scenario = {"object": [*centre, .5 if a.task == "approach" else a.height], "radius": radius, "range_noise": a.range_noise, "range_bias": a.range_bias,
                    "delay_s": a.delay_s, "seed": a.seed, "fault": a.fault, "gate": a.gate, "marks": str(a.out / "marks.jsonl")}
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
            result.update(point(truth, scenario, scene, trace, a.point_range, a.point_compensation))
            stop.set()
            recorder.join()
            result.update(measure(trace, scenario, scene, None, None, time.monotonic()), final_state=status.values.get("state"))
            return
        import runtime
        import sim_sensor
        runtime.perception, runtime.Sensor = sim_sensor.perception, sim_sensor.Sensor
        profile = json.loads((REPO / "assistant/config/approach.json").read_text())
        # Same four switches install_assistant.sh turns on for a run with an operator.
        profile["execute"] = profile["clear_corridor_confirmed"] = True
        profile["planner"]["corridor"]["operator_confirmed"] = True
        profile["gait_approach"]["execute_enabled"] = True
        profile.update(runs_dir=str(a.out / "approach"), active_marker="/run/hb-approach/active", camera_lock="/run/hb-approach/camera.lock")
        if a.standoff:
            profile["planner"]["controller"]["standoff_m"] = a.standoff
        runtime.validate_config(profile)
        result["standoff_m"] = profile["planner"]["controller"]["standoff_m"]
        if a.steer != "none":
            steer(a.steer, truth)
        if a.loop:
            robot, cancel, outcome = backend(runtime, profile, a)
            running, current, limit = outcome["thread"].is_alive, lambda: robot.approach, 200
        else:
            manager = runtime.Manager(profile)
            running, current, limit = lambda: manager.active, lambda: manager, 110
        began = time.monotonic()
        if a.loop:
            outcome["thread"].start()
        else:
            code, reply = manager.submit({"query": "vật thử", "_test_bbox": [10, 10, 20, 20]})
            assert code == 202, reply
        moving = fault_at = None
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
            time.sleep(.01)
        ended = time.monotonic()
        if a.fault == "stick":
            time.sleep(.5)
            remote()
        time.sleep(3)
        sensor_marks = sim_sensor.marks(scenario["marks"])
        fault_at = fault_at or next((m["monotonic_s"] for m in sensor_marks if m["kind"] == a.fault), None)  # the sensor knows when
        if a.loop:
            result.update(outcome.get("state", {}), approach_error=outcome.get("error"), searches=robot.searches)
        else:
            result.update(manager.snapshot())
        result.update(seconds=round(ended - began, 2), fault=a.fault, final_state=status.values.get("state"), marks=sensor_marks)
        stop.set()
        recorder.join()
        result.update(measure(trace, scenario, scene, moving, fault_at, ended), **hold_stats(a.out / "controller.log"))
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


def backend(runtime, profile, a):
    """The assistant's own approach loop (rounds, shared budgets, STOP and RELEASE before searching again).

    Only the head scan and the body turn are a stand-in: the robot already faces the object, so the stand-in waits and says found.
    """
    sys.path.insert(0, str(REPO / "assistant/runtime"))
    from r1_assistant import backends
    path = a.out / "approach_profile.json"
    path.write_text(json.dumps(profile))
    robot = object.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "approach_config": str(path), "poll_s": .05,
                    "search": {"approach_search": True, "relocate_rounds": a.rounds, "relocate_time_s": 150}}
    robot.approach = robot.search = None
    robot.searches, cancel, outcome = [], threading.Event(), {}

    def face(task, cancel, progress):
        last = robot.approach.snapshot() if robot.approach else {}
        robot.searches.append({"monotonic_s": time.monotonic(), "after": last.get("reason"), "stop": last.get("stop")})
        end = time.monotonic() + (a.search_s if len(robot.searches) > 1 else 0)
        while time.monotonic() < end and not cancel.is_set():
            time.sleep(.02)
        return {"status": "cancelled" if cancel.is_set() else "found"}
    robot._face = face
    submit = runtime.Manager.submit  # the assistant sends only the words; the stand-in has no grounding
    runtime.Manager.submit = lambda self, payload: submit(self, dict(payload, _test_bbox=[10, 10, 20, 20]))

    def work():
        try:
            outcome["state"] = robot._approach({"action": "approach", "query": "vật thử"}, cancel, lambda state: None, lambda: not cancel.is_set())
        except BaseException as exc:
            outcome["error"] = repr(exc)
    outcome["thread"] = threading.Thread(target=work, daemon=True)
    return robot, cancel, outcome


def angle_deg(axis, line):
    import numpy as np
    return math.degrees(math.acos(float(np.clip(axis @ line / np.linalg.norm(line), -1, 1))))


def point(truth, scenario, scene, trace, range_mode, compensation):
    """Real pointing planner and UTL1 packets; where the arm really points is read from MuJoCo."""
    import mujoco
    import numpy as np
    sys.path.insert(0, str(REPO / "assistant/app/experiments/r1_target_control"))
    import control
    import vision_geometry
    folder, urdf = REPO / "assistant/app/experiments/r1_target_control", REPO / "assistant/app/assets/R1.urdf"
    config, vision = (json.loads((folder / name).read_text()) for name in ("config.json", "vision_config.json"))
    vision.update(point_use_local_range=range_mode != "assumed", point_compensation_enabled=compensation)
    control.runtime_info(REPO, config)
    model = mujoco.MjModel.from_xml_path(str(scene))
    data = mujoco.MjData(model)
    torso = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "torso_link")
    target = np.array(scenario["object"])

    def state(qpos=None):
        data.qpos[:] = truth.read()["qpos"] if qpos is None else qpos
        mujoco.mj_forward(model, data)
        return {name: float(data.joint(name).qpos[0]) for name in control.ARM_JOINTS}

    def in_torso():
        return data.xmat[torso].reshape(3, 3).T @ (target - data.xpos[torso])
    q = dict(state(), head_yaw_joint=0., head_pitch_joint=0.)  # the simulated robot has no head joints
    seen, taken = in_torso(), time.monotonic()
    torso_at_capture = data.xmat[torso].reshape(3, 3).copy(), data.xpos[torso].copy()
    camera = vision_geometry.camera_pose(urdf, [0., 0.], vision)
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
    plan = vision_geometry.combined_target((ray / ray[2]).tolist(), capture, urdf, config, vision, range_sample=sample)
    ranges = {"point_range": range_mode, "point_compensation": compensation, "true_range_m": round(oracle, 3),
              **{key: plan["details"][key] for key in ("range_source", "range_used_m", "range_fallback_reason")}}
    if plan["status"] != "planned":
        return {"point_status": plan["status"], **ranges}
    side, joints = plan["details"]["selected_arm"], plan["joints_rad"]
    arm = ["%s_%s_joint" % (side, part) for part in control.ARM_NAMES]
    wrist = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, side + "_wrist_roll_link")
    sock, sequence = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0

    def move(end, hold):
        nonlocal sequence
        start = [state().get(name, 0.) for name in control.JOINTS] if sequence == 0 else move.last
        duration, began = control.ramp_duration(start, end, config), time.monotonic()
        while time.monotonic() - began < .4 + duration + hold:
            values = control.interpolate(start, end, max(0, time.monotonic() - began - .4), duration)
            sock.sendto(control.packet(sequence, values, move.on or time.monotonic() - began >= .4), ("127.0.0.1", config["udp_port"]))
            sequence += 1
            time.sleep(1 / config["stream_hz"])
        move.last, move.on, move.ramp_end = end, True, began + .4 + duration
        return duration
    move.on = False

    def errors(actual):
        """All angles use the same wrist axis and fingertip offset; `data` holds the pose under test."""
        origin, axis = control.point_fk(urdf, side, joints, config)
        found, pointing = control.point_fk(urdf, side, actual, config)
        real = data.xmat[wrist].reshape(3, 3)[:, 0]
        return {"ik_at_capture_deg": angle_deg(axis, seen - origin), "ik_in_this_pose_deg": angle_deg(axis, in_torso() - origin),
                "real_deg": angle_deg(real, target - (data.xpos[wrist] + config["ee_offset_m"] * real)),
                "fk_vs_mujoco_deg": angle_deg(pointing, data.xmat[torso].reshape(3, 3).T @ real),
                "joint_error_deg": {name: math.degrees(joints[name] - actual[name]) for name in arm}}

    def window(end):
        """Poses every 20 ms over the last 0.5 s, from the 100 Hz trace."""
        rows, last = [], -math.inf
        for row in trace[-400:]:
            if end - .5 <= row[0] <= end and row[0] - last >= .0195:
                last = row[0]
                rows.append(row[2:33])
        return rows

    def summary(poses):
        rows = []
        for pose in poses:
            actual = state(pose)
            rows.append((actual, errors(actual)))
        joint = {name: [row[1]["joint_error_deg"][name] for row in rows] for name in arm}
        out = {key: round(float(np.mean([row[1][key] for row in rows])), 2) for key in ("ik_at_capture_deg", "ik_in_this_pose_deg", "real_deg", "fk_vs_mujoco_deg")}
        out.update(samples=len(rows), real_max_deg=round(max(row[1]["real_deg"] for row in rows), 2),
                   joint_error_median_deg={name: round(float(np.median(v)), 2) for name, v in joint.items()},
                   joint_span_deg={name: round(float(np.ptp(v)), 2) for name, v in joint.items()})
        return out
    rest = dict(q)
    address, bounds = {name: int(model.joint(name).qposadr[0]) for name in arm}, control.limits(urdf, config)
    duration = move([joints.get(name, rest[name]) for name in control.JOINTS], config["hold_s"])
    # No heavy work before the arm is back: a gap in the UTL1 stream makes the controller drop the arm.
    ramp_row = min(trace[-1000:], key=lambda row: abs(row[0] - move.ramp_end))[2:33]
    held, corrected, extra = window(time.monotonic()), None, {}
    if compensation:
        fix = vision_geometry.compensate_point(joints, [{name: row[address[name]] for name in arm} for row in held], side, bounds, vision)
        extra = {"compensation_applied": fix["applied"], "compensation_reason": fix["reason"], "compensation_s": 0.}
        if fix["applied"]:
            again = time.monotonic()
            move([fix["joints_rad"].get(name, rest[name]) for name in control.JOINTS], 1.)
            corrected = window(time.monotonic())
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
              "capture_arm_deg": {name: round(math.degrees(q[name]), 2) for name in arm}, "ramp_end": errors(state(ramp_row)), "hold": summary(held)}
    if corrected:
        detail["hold_compensated"] = summary(corrected)
    final = errors(state(last))
    turned = torso_at_capture[0].T @ data.xmat[torso].reshape(3, 3)
    detail["torso_turn_since_capture_deg"] = round(math.degrees(math.acos(float(np.clip((np.trace(turned) - 1) / 2, -1, 1)))), 2)
    detail["torso_shift_since_capture_m"] = round(float(np.linalg.norm(data.xpos[torso] - torso_at_capture[1])), 4)
    tracking = max(abs(value) for value in final["joint_error_deg"].values())
    return {"point_status": "pointed", "side": side, **ranges, "plan_error_deg": round(plan["details"]["arm"]["angular_error_deg"], 1),
            "real_pointing_error_deg": round(final["real_deg"], 2), "arm_tracking_error_deg": round(tracking, 2), "ramp_s": round(duration, 1),
            **extra, "point_detail": detail}


def yaw_of(qpos):
    w, x, y, z = qpos[3:7]
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def steer(mode, truth):
    """Add a small yaw command to straight segments; the exported planner itself is not changed."""
    from ai_modules.navigation.visual_segments import VisualSegments
    kind, value = mode.split(":")
    original, held = VisualSegments.update, {"yaw": None}

    def update(self, event, now, cancelled=False):
        status = original(self, event, now, cancelled)
        walking = self.phase in ("ADVANCE", "BRAKE") and self.vx > 0
        if not walking:
            held["yaw"] = None
            return status
        yaw = yaw_of(truth.read()["qpos"])
        held["yaw"] = yaw if held["yaw"] is None else held["yaw"]
        error = math.remainder(held["yaw"] - yaw, 2 * math.pi)
        command = float(value) if kind == "bias" else max(-.2, min(.2, float(value) * error))
        status["proposal"] = dict(status["proposal"], wz_radps=command)
        return status
    VisualSegments.update = update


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
            "heading_max_deg": round(float(np.abs(error).max()), 1), "yaw_rate_reversals": int(np.count_nonzero(np.diff(signs)))}


def hold_stats(log):
    """Sum of the heading-hold summaries the controller prints when APV1 gives the walking command back."""
    totals = {}
    for line in log.read_text(errors="replace").splitlines():
        if "Approach heading hold:" in line:
            for key, value in re.findall(r"(\w+)=([\d.]+)", line):
                totals["hold_" + key] = round(totals.get("hold_" + key, 0) + float(value), 2)
    return totals


def measure(trace, scenario, scene, moving, fault_at, ended):
    """Distances from the simulator's own state, not from what the runtime believes."""
    import mujoco
    import numpy as np
    from sim_sensor import visible_point
    model = mujoco.MjModel.from_xml_path(str(scene))
    data = mujoco.MjData(model)
    data.mocap_pos[0] = scenario["object"] if scenario["object"][2] != .5 else [*scenario["object"][:2], .3]
    target = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "hb_object")
    robot = [g for g in range(model.ngeom) if g != target and model.geom_bodyid[g] and (model.geom_contype[g] or model.geom_conaffinity[g])]
    rows = np.array(trace)
    planar = np.hypot(rows[:, 2] - scenario["object"][0], rows[:, 3] - scenario["object"][1]) - scenario["radius"]

    def gap(row):
        data.qpos[:] = row[2:33]
        mujoco.mj_forward(model, data)
        return min(mujoco.mj_geomDistance(model, data, g, target, 5., None) for g in robot)
    gaps = [gap(row) for row in rows[::10]] + [gap(rows[-1])]
    quat = rows[:, 5:9]
    tilt = np.degrees(np.arccos(np.clip(1 - 2 * (quat[:, 1] ** 2 + quat[:, 2] ** 2), -1, 1)))
    out = {"start_pelvis_to_surface_m": round(float(planar[0]), 3), "stop_pelvis_to_surface_m": round(float(planar[-1]), 3),
           "closest_pelvis_to_surface_m": round(float(planar.min()), 3), "stop_body_gap_m": round(gaps[-1], 3),
           "closest_body_gap_m": round(min(gaps), 3), "contact": bool(min(gaps) <= 0), "max_tilt_deg": round(float(tilt.max()), 1),
           "min_pelvis_height_m": round(float(rows[:, 4].min()), 3), "real_time_factor": round(float((rows[-1, 1] - rows[0, 1]) / (rows[-1, 0] - rows[0, 0])), 3),
           "path_m": round(float(np.linalg.norm(rows[-1, 2:4] - rows[0, 2:4])), 3)}
    x, y = visible_point(rows[-1, 2:33], scenario)[:2]
    out["stop_bearing_deg"] = round(math.degrees(math.atan2(y, x)), 1)
    out["yaw_change_deg"] = round(math.degrees(math.remainder(yaw_of(rows[-1, 2:33]) - yaw_of(rows[0, 2:33]), 2 * math.pi)), 1)
    if moving:
        out.update(drift(rows, scenario, moving, ended))
    speed = np.hypot(rows[:, 33], rows[:, 34])
    slow = np.convolve(speed, np.ones(50) / 50, "same")
    if fault_at:
        index = int(np.searchsorted(rows[:, 0], fault_at))
        later = np.nonzero(slow[index:] < .05)[0]
        out.update(after_fault_travel_m=round(float(np.linalg.norm(rows[-1, 2:4] - rows[index, 2:4])), 3),
                   after_fault_stop_s=round(float(rows[index + later[0], 0] - fault_at), 2) if len(later) else None)
    return out


if __name__ == "__main__":
    main()
