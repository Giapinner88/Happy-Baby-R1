"""Simulated camera/depth stage for the real approach runtime: object pose from MuJoCo, plus error and delay.

It replaces only `Sensor` and `perception` of p6_robot_local/runtime.py. Image tracking, monocular depth
and camera mounting error are NOT simulated; their effect is entered as range bias, noise and delay.
"""
import json
import math
import mmap
import os
import random
import struct
import threading
import time


class Truth:
    """Reader of the state written by the patched simulator bridge."""

    def __init__(self, path=None):
        with open(path or os.environ["HB_SIM_TRUTH"], "rb") as handle:
            self.map = mmap.mmap(handle.fileno(), 4096, access=mmap.ACCESS_READ)

    def read(self):
        for _ in range(1000):
            before = struct.unpack_from("<Q", self.map, 0)[0]
            values = struct.unpack_from("<62d", self.map, 8)
            if before % 2 == 0 and struct.unpack_from("<Q", self.map, 0)[0] == before and before:
                return {"time": values[0], "qpos": values[1:32], "qvel": values[32:62]}
        raise RuntimeError("simulator state unavailable")


def to_body(qpos, point):
    """World point in the pelvis frame (free joint: position + wxyz quaternion)."""
    w, x, y, z = qpos[3:7]
    d = [point[i] - qpos[i] for i in range(3)]
    rows = ((1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)),
            (2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)),
            (2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)))
    return [sum(rows[r][c] * d[r] for r in range(3)) for c in range(3)]


def visible_point(qpos, scenario):
    """Nearest surface point of the cylinder, as a depth median over its mask would roughly give."""
    x, y, z = to_body(qpos, scenario["object"])
    planar = math.hypot(x, y)
    scale = (planar - scenario["radius"]) / planar
    return [x * scale, y * scale, z]


class Fault:
    """Latches a tracker loss when the robot is doing what the fault names.

    The sensor cannot see the controller's phase, so it reads the robot: turning in place (ALIGN), walking (ADVANCE),
    standing again after a walk (RECHECK). The moment is appended to the marks file, once per trial.
    """
    HOLD = {"lost_align": .5, "lost_advance": 1., "lost_recheck": .2}
    WINDOW = {"lost_align": .8, "lost_advance": .8, "lost_recheck": .4}

    def __init__(self, kind, qpos):
        self.kind, self.since, self.start, self.walked, self.history = kind, None, qpos[:2], 0., []

    def fires(self, state, now):
        """Speed and yaw rate over a short window: the gait sways the pelvis too much for an instantaneous reading."""
        q = state["qpos"]
        yaw = math.atan2(2 * (q[3] * q[6] + q[4] * q[5]), 1 - 2 * (q[5] * q[5] + q[6] * q[6]))
        self.history = [h for h in self.history if now - h[0] <= .8] + [(now, q[0], q[1], yaw)]
        self.walked = max(self.walked, math.hypot(q[0] - self.start[0], q[1] - self.start[1]))
        t0, x0, y0, yaw0 = next(h for h in self.history if now - h[0] <= self.WINDOW[self.kind])
        if now - t0 < self.WINDOW[self.kind] * .5:
            return False
        speed, rate = math.hypot(q[0] - x0, q[1] - y0) / (now - t0), math.remainder(yaw - yaw0, 2 * math.pi) / (now - t0)
        if self.kind == "lost_align":
            doing = abs(rate) > .06 and speed < .06
        elif self.kind == "lost_advance":
            doing = speed > .07
        else:
            doing = self.walked > .12 and speed < .02 and abs(rate) < .03
        self.since = (self.since or now) if doing else None
        return self.since is not None and now - self.since >= self.HOLD[self.kind]


def marks(path):
    if not path or not os.path.exists(path):
        return []
    with open(path) as handle:
        return [json.loads(line) for line in handle if line.strip()]


def mark(path, kind, state, **extra):
    """Written by the sensor itself, just before the first frame that carries the loss is published."""
    if path:
        with open(path, "a") as handle:
            handle.write(json.dumps(dict(kind=kind, monotonic_s=time.monotonic(), sim_time=state["time"], pelvis=state["qpos"][:2], **extra)) + "\n")


class Sensor:
    def __init__(self, config, slot, poses, cancel, log, target_ready=None, capture_now=None):
        import cv2
        import numpy as np
        from runtime import pack
        self.error, self.cancel = None, cancel
        jpeg = cv2.imencode(".jpg", np.zeros((48, 64, 3), np.uint8))[1].tobytes()

        def loop():
            sequence = 0
            while not cancel.is_set():
                sequence += 1
                slot.publish(pack({"event": "image", "ok": True, "sequence": sequence,
                                   "local_requested_monotonic_s": time.monotonic()}, jpeg))
                cancel.wait(1 / config["camera_hz"])
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self):
        self.cancel.set()
        self.thread.join(1)


def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None):
    scenario = json.loads(os.environ["HB_SIM_SCENARIO"])
    truth, rng, sequence, began = Truth(), random.Random(scenario["seed"]), 0, time.monotonic()
    ready.set()
    while not cancel.is_set() and seed_box.read(timeout=.1) is None:
        pass
    began = time.monotonic()
    # A fault happens once per trial: the sensor of a later round (a new process, a new seed) starts healthy.
    kind = scenario["fault"] if scenario["fault"] in ("vision_lost", *Fault.HOLD) and not any(
        m["kind"] == scenario["fault"] for m in marks(scenario.get("marks"))) else None
    fault = Fault(kind, truth.read()["qpos"]) if kind in Fault.HOLD else None
    # Model of the real tracker, which latches a loss once the target looks `1/gate` times bigger than at its seed.
    gate, seed_range, lost = scenario.get("gate", 0.), None, False
    while not cancel.is_set():
        started = time.monotonic()
        state = truth.read()
        point = visible_point(state["qpos"], scenario)
        seed_range = seed_range or math.hypot(point[0], point[1])
        if not lost and fault is not None and fault.fires(state, started):
            lost = True
            mark(scenario.get("marks"), kind, state)
        elif not lost and kind == "vision_lost" and started - began > 6:
            lost = True
            mark(scenario.get("marks"), kind, state)
        elif not lost and gate and math.hypot(point[0], point[1]) < gate * seed_range:
            lost = True
            mark(scenario.get("marks"), "gate", state, range_m=math.hypot(point[0], point[1]), seed_range_m=seed_range)
        gain = scenario["range_bias"] * (1 + rng.gauss(0, scenario["range_noise"]))
        turn = rng.gauss(0, math.radians(1))
        x, y = point[0] * gain, point[1] * gain
        point = [x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn), point[2] * gain]
        sequence += 1
        seen = abs(math.atan2(point[1], point[0])) < math.radians(40)
        cancel.wait(scenario["delay_s"])
        event = {"task_id": task_id, "sequence": sequence, "local_requested_monotonic_s": started,
                 "capture": {"ok": True, "event": "image"},
                 "tracker": {"status": "lost_latched" if lost else "tracked" if seen else "searching", "target_id": "sim_object"},
                 "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1,
                              "range_m": math.hypot(point[0], point[1])},
                 "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                         "estimated_point_body_m": point},
                 "target_odom_proposal": {"status": "diagnostic_registered"}}
        if lost:  # as the real tracker reports it: no depth, no body point
            event.update(temporal={"status": "lost_latched", "navigation_ready": False}, body_frame_proposal=None)
        observations.publish(json.dumps(event).encode())
        cancel.wait(max(0., 1 / config["camera_hz"] - (time.monotonic() - started)))


# Capture-stamped path for the rolling approach (--capture-stamps). The legacy `Sensor` and `perception` above are untouched.

DEPTH_MAPS = ("linear", "compressed")
# (true range m, reported range m). Only 1.5 -> 1.3 and 2.0 -> 1.4 were read off a tape; the 1.2 corner and the slope beyond 2.0 are assumed.
COMPRESSED = ((1.2, 1.2), (1.5, 1.3), (2.0, 1.4))
LOSS_MODES = ("none", "weak_recover", "weak_latched", "appearance_mismatch", "gone", "identity_change")
WORKER_FAULTS = ("none", "death", "hang")
# What FeatureTarget reports, frame by frame, once a loss starts. A soft loss goes through `recovering` first.
LOSS_STEPS = {"weak_recover": (("recovering", "insufficient_consistent_features"), ("recovering", "geometry_gate")),
              "weak_latched": (("recovering", "insufficient_consistent_features"), ("recovering", "geometry_gate"), ("lost", "geometry_gate")),
              "appearance_mismatch": (("lost", "appearance_mismatch"),),
              "gone": (("lost", "object_outside_image"),)}


def mapped_range(true_m, depth_map):
    """Range the simulated depth stage reports: the true one, or the compressed far-range map (extended with its last slope)."""
    if depth_map == "linear" or true_m <= COMPRESSED[0][0]:
        return true_m
    for (r0, d0), (r1, d1) in zip(COMPRESSED, COMPRESSED[1:]):
        if true_m <= r1:
            return d0 + (d1 - d0) * (true_m - r0) / (r1 - r0)
    (r0, d0), (r1, d1) = COMPRESSED[-2:]
    return d1 + (d1 - d0) / (r1 - r0) * (true_m - r1)


def forward_progress(qpos, start):
    """True planar distance walked from the pose the trial started at."""
    return math.hypot(qpos[0] - start[0], qpos[1] - start[1])


def measurement(scenario, qpos, rng, depth_map="linear"):
    """Body-frame point the depth stage reports for the object seen from `qpos`: map, then bias and noise, then the camera mounting turn."""
    point = visible_point(qpos, scenario)
    planar = math.hypot(point[0], point[1])
    gain = scenario["range_bias"] * (1 + rng.gauss(0, scenario["range_noise"])) * (mapped_range(planar, depth_map) / planar if planar > 0 else 1.)
    turn = rng.gauss(0, math.radians(1))
    x, y = point[0] * gain, point[1] * gain
    return [x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn), point[2] * gain]


class Silence:
    """One interval in which nothing is published. It starts when the true progress first reaches `after_m` and ends once the
    last publication is `length_s` old, so `length_s` is the longest age the consumer gets to see."""

    def __init__(self, length_s, after_m):
        self.length_s, self.after_m, self.state = length_s, after_m, "waiting"

    def blocks(self, progress_m, now, last_s):
        if not self.length_s or last_s is None:
            return False
        if self.state == "waiting" and progress_m >= self.after_m:
            self.state = "silent"
        if self.state == "silent":
            if now - last_s < self.length_s:
                return True
            self.state = "done"
        return False


RESEED_DWELL_S, RESEED_FRAMES = 1.5, 2


class Stillness:
    """How long the robot has stood still, from the poses of successive frames."""

    def __init__(self, radius_m=.02):
        self.radius, self.anchor = radius_m, None

    def update(self, stamp, x, y):
        if self.anchor is None or math.hypot(x - self.anchor[1], y - self.anchor[2]) > self.radius:
            self.anchor = (stamp, x, y)
        return stamp - self.anchor[0]


class TrackerScript:
    """The tracker verdicts a loss mode asks for. Frames before the loss are tracked; the loss starts at the first frame captured at
    `after_m` of true progress, and a frame that leaves the image counts as a loss of kind `gone`.

    After a soft loss (`weak_latched`) the worker's local reseed is modelled: while reseeding is allowed (the planner stands in its look,
    or the robot has been still for RESEED_DWELL_S) and the object is in view, the first frame is matched and RESEED_FRAMES more confirm
    it; tracked frames follow. Hard losses never reseed."""

    def __init__(self, mode, after_m, target_id="sim_object"):
        self.mode, self.after_m, self.target_id, self.frames, self.confirm = mode, after_m, target_id, None, None

    def update(self, progress_m, seen=True, may_reseed=False):
        """(tracker result, True on the frame that starts the loss) for a frame captured at this progress."""
        began = False
        if self.frames is not None and self.mode == "weak_latched" and self.frames > len(LOSS_STEPS[self.mode]) and seen and may_reseed:
            self.confirm = -1 if self.confirm is None else self.confirm
            self.confirm += 1
            if self.confirm >= RESEED_FRAMES:
                self.frames, self.after_m = None, math.inf
                return {"status": "tracked", "target_id": self.target_id}, False
        if self.frames is None and (self.mode != "none" and progress_m >= self.after_m or not seen):
            self.mode = self.mode if self.mode != "none" and seen else "gone"
            self.frames, began = 0, True
        if self.frames is None:
            return {"status": "tracked", "target_id": self.target_id}, False
        step, self.frames = self.frames, self.frames + 1
        if self.mode == "identity_change":
            return {"status": "tracked", "target_id": self.target_id + "_other"}, began
        steps = LOSS_STEPS[self.mode]
        if step < len(steps):
            status, reason = steps[step]
            track = {"status": status, "reason": reason, "target_id": self.target_id, "navigation_ready": False}
            if status == "recovering":
                track["recovery_attempt"] = step + 1
            elif self.mode == "weak_latched":
                track["recovery_exhausted"] = True
            return track, began
        if self.mode == "weak_recover":
            return {"status": "tracked", "target_id": self.target_id, "recovered_after_frames": len(steps)}, began
        return {"status": "lost_latched", "target_id": self.target_id, "navigation_ready": False}, began

    def probe(self, stamp, seen):
        """What a local template probe finds on a latched frame: the object where it was after a soft loss, nothing after a hard one."""
        found = self.mode == "weak_latched" and seen
        return {"status": "probe", "ok": found, "capture_s": stamp, "source_stamp_s": stamp, "target_id": self.target_id, "origin_reason": LOSS_STEPS[self.mode][-1][1],
                "last_template_score": .9 if found else .2, "seed_template_score": .8 if found else .1, "second_best_score": .3 if found else .1,
                "candidate_bbox_xyxy": [28, 20, 36, 28] if found else None, "ambiguous": False, "navigation_ready": False}


class Jitter:
    """Extra delay before a control send, as a loaded host adds it: most sends are nearly on time, one in five is late by up to `jitter_ms`."""

    def __init__(self, jitter_ms, seed):
        self.limit, self.rng, self.max_s, self.count = jitter_ms / 1000., random.Random(seed), 0., 0

    def next_s(self):
        if self.limit <= 0:
            return 0.
        delay = self.rng.uniform(.5, 1.) * self.limit if self.rng.random() < .2 else self.rng.uniform(0., .25) * self.limit
        self.max_s, self.count = max(self.max_s, delay), self.count + 1
        return delay


def pack(header, jpeg):
    data = json.dumps(header).encode()
    return struct.pack("!I", len(data)) + data + jpeg


def unpack(value):
    size = struct.unpack("!I", value[:4])[0]
    return json.loads(value[4:4 + size]), value[4 + size:]


def black_jpeg():
    import cv2
    import numpy as np
    return cv2.imencode(".jpg", np.zeros((48, 64, 3), np.uint8))[1].tobytes()


def fired_kinds(scenario):
    """Fault marks already written in this trial, by an earlier round."""
    return {m["kind"] for m in marks(scenario.get("marks"))}


def frame_header(sequence, capture_s, state, camera_epoch=0):
    """What the sensor publishes for one frame: the pose at capture travels with the image, and the capture time is when it was requested."""
    return {"event": "image", "ok": True, "sequence": sequence, "local_requested_monotonic_s": capture_s, "local_received_monotonic_s": time.monotonic(),
            "sensor_ok": True, "camera_epoch": camera_epoch, "sim_snapshot": {"time": state["time"], "qpos": list(state["qpos"])}}


def frame_event(header, sequence, dropped, track, point, task_id):
    """Observation for one captured frame. The stamp is the frame's capture time and `point` was computed from its own snapshot, never from a later read."""
    event = {"task_id": task_id, "sequence": sequence, "dropped_input_frames": dropped, "local_requested_monotonic_s": header["local_requested_monotonic_s"],
             "capture": {"ok": True, "event": "image", "sequence": header["sequence"], "camera_epoch": header["camera_epoch"]},
             "tracker": track, "depth": None, "body_frame_proposal": None}
    if track["status"] == "tracked":
        event.update(temporal={"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": math.hypot(point[0], point[1])},
                     body_frame_proposal={"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": point},
                     target_odom_proposal={"status": "diagnostic_registered"})
    else:  # as the real tracker reports it: no depth, no body point
        event["temporal"] = ({"status": "lost_latched", "navigation_ready": False} if track["status"] == "lost_latched"
                             else {"status": track.get("reason", track["status"]), "range_m": None, "samples": 0, "navigation_ready": False})
    return event


class StampedSensor:
    """Camera stand-in that stamps every frame with its own capture time and pose, and can go silent for a while (camera gap)."""

    def __init__(self, config, slot, poses, cancel, log, target_ready=None, capture_now=None):
        self.error, self.cancel, self.lock = None, cancel, threading.Lock()
        self.camera_capture_s = self.last_camera_receive_s = self.last_camera_sequence = None
        self.camera_timeouts = 0
        rolling = capture_now is not None and (config.get("rolling") or {}).get("enabled")
        if rolling:
            from runtime import PRIORITY_CAPTURE_PERIOD_S, wait_capture
        jpeg = black_jpeg()
        scenario = json.loads(os.environ["HB_SIM_SCENARIO"])
        w2 = scenario["w2"]
        # a fault happens once per trial: a later round (a new sensor, the robot already past the trigger) starts healthy
        silence = Silence(0. if "camera_gap" in fired_kinds(scenario) else w2["camera_gap_s"], w2["camera_gap_after_m"])

        def loop():
            try:
                truth, sequence, marked = Truth(), 0, False
                background_at = priority_at = 0.
                first_capture = None
                while not cancel.is_set():
                    if rolling:
                        priority = wait_capture(cancel, capture_now, background_at, priority_at)
                        if cancel.is_set():
                            break
                    capture_s = time.monotonic()
                    state = truth.read()
                    if silence.blocks(forward_progress(state["qpos"], scenario["start"]), capture_s, self.camera_capture_s):
                        if not marked:
                            marked = True
                            mark(scenario.get("marks"), "camera_gap", state, length_s=w2["camera_gap_s"], last_good_capture_s=self.camera_capture_s,
                                 last_good_pelvis=self.last_pelvis)
                        cancel.wait(.01)
                        continue
                    sequence += 1
                    header = frame_header(sequence, capture_s, state)
                    slot.publish(pack(header, jpeg))
                    if rolling:
                        if priority:
                            priority_at = capture_s + PRIORITY_CAPTURE_PERIOD_S
                        background_at = capture_s + 1 / config["camera_hz"]
                        if first_capture is None:
                            first_capture = capture_s
                        if log is not None:
                            log.write(json.dumps(dict(camera_rpc_count=sequence, camera_first_request_s=first_capture,
                                                      camera_requested_s=capture_s, camera_received_s=header["local_received_monotonic_s"],
                                                      priority=priority)) + "\n")
                            log.flush()
                    with self.lock:
                        self.camera_capture_s, self.last_camera_receive_s, self.last_camera_sequence = capture_s, time.monotonic(), sequence
                    self.last_pelvis = state["qpos"][:2]
                    if not rolling:
                        cancel.wait(max(0., 1 / config["camera_hz"] - (time.monotonic() - capture_s)))
            except Exception as exc:
                self.error = repr(exc)
        self.last_pelvis = None
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self):
        self.cancel.set()
        self.thread.join(1)


def perception_stamped(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None, heartbeat=None, reseed=None, capture_now=None):
    """Worker stand-in. It consumes the frames `StampedSensor` published, so every verdict carries its frame's capture time and pose;
    the processing delay is added afterwards. Loss, verdict gap and worker death or hang start at true forward progress.
    `heartbeat` (shared double) is the time of the last pass of the loop, which a hang stops; `reseed` is set while a latched tracker may reseed."""
    scenario = json.loads(os.environ["HB_SIM_SCENARIO"])
    w2, rng = scenario["w2"], random.Random(scenario["seed"])
    fired = fired_kinds(scenario)       # a fault happens once per trial: a later round starts healthy
    script = TrackerScript("none" if any(kind.startswith("loss:") for kind in fired) else w2["loss_mode"], w2["loss_after_m"])
    silence, still = Silence(0. if "verdict_gap" in fired else w2["verdict_gap_s"], w2["verdict_gap_after_m"]), Stillness()
    fault = "none" if fired & {"worker_death", "worker_hang"} else w2["worker_fault"]
    if capture_now is not None:
        from runtime import PRIORITY_CAPTURE_PERIOD_S, after_capture_fence, stale_input
    fence, next_request_at, last_admitted = None, 0., 0
    previous, last_published, last_good, marked, gap_marked = 0, None, {}, False, False
    good = lambda: dict(last_good_capture_s=last_good.get("capture_s"), last_good_pelvis=last_good.get("pelvis"))
    beat = lambda: setattr(heartbeat, "value", time.monotonic()) if heartbeat is not None else None
    ready.set()
    while not cancel.is_set() and seed_box.read(timeout=.1) is None:
        pass
    while not cancel.is_set():
        beat()
        if capture_now is not None and fence is None:
            now = time.monotonic()
            if now < next_request_at:
                cancel.wait(next_request_at - now)
                continue
            fence = now
            next_request_at = now + PRIORITY_CAPTURE_PERIOD_S
            capture_now.set()
        value = frames.read(previous, .1)
        if value is None:
            continue
        sequence, payload = value
        header, _ = unpack(payload)
        previous = sequence
        stamp = header["local_requested_monotonic_s"]
        if capture_now is not None:
            if cancel.is_set():
                break
            if not after_capture_fence(stamp, fence):
                continue
            requested, fence = fence, None
            admitted = time.monotonic()
            if stale_input(stamp, admitted, config["max_input_age_s"]):
                continue
        dropped, last_admitted = max(0, sequence - last_admitted - 1), sequence
        snapshot = header["sim_snapshot"]
        progress = forward_progress(snapshot["qpos"], scenario["start"])
        if fault != "none" and progress >= w2["worker_fault_after_m"]:
            mark(scenario.get("marks"), "worker_" + fault, snapshot, **good())
            if fault == "death":
                os._exit(86)
            cancel.wait(w2["worker_hang_s"])
            fault = "none"
            continue
        point = measurement(scenario, snapshot["qpos"], rng, w2["depth_map"])
        seen = abs(math.atan2(point[1], point[0])) < math.radians(40)
        stood = still.update(header["local_requested_monotonic_s"], *snapshot["qpos"][:2])
        track, _ = script.update(progress, seen, reseed.is_set() if reseed is not None else stood >= RESEED_DWELL_S)
        if track["status"] != "tracked":
            track["evidence"] = script.probe(header["local_requested_monotonic_s"], seen)
        event = frame_event(header, sequence, dropped, track, point, task_id)
        if capture_now is not None:
            event.update(worker_requested_monotonic_s=requested, worker_admitted_monotonic_s=admitted,
                         camera_received_monotonic_s=header["local_received_monotonic_s"],
                         camera_rpc_s=header["local_received_monotonic_s"] - stamp)
        if cancel.wait(scenario["delay_s"]) and capture_now is not None:
            break
        now = time.monotonic()
        if capture_now is not None:
            event["inference_total_s"] = now - admitted
        if silence.blocks(progress, now, last_published):
            if not gap_marked:
                gap_marked = True
                mark(scenario.get("marks"), "verdict_gap", snapshot, length_s=w2["verdict_gap_s"], **good())
            continue
        event.update(local_finished_monotonic_s=now, request_to_publish_s=now - header["local_requested_monotonic_s"])
        if script.frames is not None and not marked:
            marked = True
            mark(scenario.get("marks"), "loss:" + script.mode, snapshot, capture_monotonic_s=header["local_requested_monotonic_s"], progress_m=progress, **good())
        if track["status"] == "tracked" and script.frames is None:
            last_good.update(capture_s=header["local_requested_monotonic_s"], pelvis=snapshot["qpos"][:2])
        last_published = now
        observations.publish(json.dumps(event).encode())
        beat()
