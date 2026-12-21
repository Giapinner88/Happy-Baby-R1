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
    while not cancel.is_set():
        started = time.monotonic()
        point = visible_point(truth.read()["qpos"], scenario)
        gain = scenario["range_bias"] * (1 + rng.gauss(0, scenario["range_noise"]))
        turn = rng.gauss(0, math.radians(1))
        x, y = point[0] * gain, point[1] * gain
        point = [x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn), point[2] * gain]
        sequence += 1
        seen = abs(math.atan2(point[1], point[0])) < math.radians(40)
        lost = scenario["fault"] == "vision_lost" and started - began > 6
        cancel.wait(scenario["delay_s"])
        observations.publish(json.dumps({
            "task_id": task_id, "sequence": sequence, "local_requested_monotonic_s": started,
            "capture": {"ok": True, "event": "image"},
            "tracker": {"status": "lost_latched" if lost else "tracked" if seen else "searching", "target_id": "sim_object"},
            "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1,
                         "range_m": math.hypot(point[0], point[1])},
            "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                    "estimated_point_body_m": point},
            "target_odom_proposal": {"status": "diagnostic_registered"}}).encode())
        cancel.wait(max(0., 1 / config["camera_hz"] - (time.monotonic() - started)))
