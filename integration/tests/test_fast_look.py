"""The standing look at the pace of the camera: the real camera thread, perception loop and planner in real time, with a stand-in camera."""
import hashlib
import importlib
import io
import json
from pathlib import Path
import sys
import threading
import time
import types

import numpy as np
import pytest

BASE = Path(__file__).resolve().parents[2] / "assistant"
APP = BASE / "app"
for folder in (APP, APP / "experiments/r1_object_grounding/p6_robot_local", BASE / "runtime"):
    sys.path.insert(0, str(folder))
runtime = importlib.import_module("runtime")
SHAPE = (480, 640)
C, S = np.cos(np.radians(22)), np.sin(np.radians(22))
MOUNT = [[0., -S, C, 0.], [-1., 0., 0., 0.], [0., -C, -S, .45], [0., 0., 0., 1.]]
ANSWER_S, TIMEOUT_S = .02, .1   # as measured on the robot


class Slot:
    """The newest value only, as LatestSlot."""

    def __init__(self):
        self.number, self.value, self.new = 0, None, threading.Condition()

    def publish(self, value):
        with self.new:
            self.number, self.value = self.number + 1, value
            self.new.notify_all()

    def read(self, previous=0, timeout=0.):
        with self.new:
            self.new.wait_for(lambda: self.number > previous, timeout)
            return (self.number, self.value) if self.number > previous else None


class Camera:
    """Answers one request at a time. `picture(now, last_answer)` -> the name of the picture, or None for a timeout."""

    def __init__(self, picture):
        self.picture, self.packets, self.sequence, self.asked, self.last = picture, [], 0, [], -1.
        self.stdin, self.stdout = self, types.SimpleNamespace(fileno=lambda: 0)

    def write(self, _):
        now = time.monotonic()
        self.asked.append(now)
        name = self.picture(now, self.last)
        self.sequence += 1
        time.sleep(TIMEOUT_S if name is None else ANSWER_S)
        if name is not None:
            self.last = time.monotonic()
        head = {"event": "image", "sequence": self.sequence, "remote_requested_monotonic_s": now, "ok": name is not None,
                "code": 3104 if name is None else 0, "sha256": hashlib.sha256(str(name).encode()).hexdigest()}
        self.packets = [(head, b"" if name is None else b"jpeg"),
                        ({"event": "pose", "sequence": self.sequence, "remote_requested_monotonic_s": now, "pose_sync": True}, b"")]

    def flush(self):
        pass


@pytest.fixture
def look(monkeypatch, tmp_path):
    """look(picture) -> what one standing look of a new round came to."""
    cv2 = pytest.importorskip("cv2")
    from ai_modules.navigation import target_odom
    from ai_modules.navigation.rolling_approach import RollingApproach
    from ai_modules.vision import camera_frames, rolling_tracker

    def run(picture, limit_s=6.):
        config = json.loads((BASE / "config/approach.json").read_text())
        config.update(model_dir=str(tmp_path), gpu_warmup_runs=0, parallel_tracking=False)
        config["range_calibration"] = {"enabled": True, "ground_plane_enabled": True, "object_on_floor": True, "require_mount_verified": False}
        config["grounding"] = dict(config["grounding"], calibration=str(tmp_path / "camera.npz"))
        np.savez(tmp_path / "camera.npz", camera_matrix=[[300., 0., 320.], [0., 300., 240.], [0., 0., 1.]], dist_coeffs=np.zeros(4))
        for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
            monkeypatch.setenv(key, "1")
        image, mask = np.zeros((*SHAPE, 3), np.uint8), np.ones(SHAPE, bool)
        monkeypatch.setattr(runtime, "check_calibration", lambda *_: None)
        monkeypatch.setattr(cv2, "imread", lambda *_: image)
        monkeypatch.setattr(cv2, "imdecode", lambda *_: image)
        monkeypatch.setitem(sys.modules, "dac_runtime", types.SimpleNamespace(
            Geometry=lambda *_: None, TensorRT=lambda *_: types.SimpleNamespace(close=lambda: None), tensorrt=lambda: None))
        observe = lambda *_: ({"status": "tracked", "target_id": "t", "bbox_xyxy_pixels": [300, 200, 340, 330]}, mask)
        pose = {"status": "diagnostic_pose", "T_body_camera": MOUNT, "imu_quaternion_wxyz": [1., 0., 0., 0.]}
        body = types.SimpleNamespace(pose_only=lambda sync: pose if sync else {"status": "unavailable"}, project=lambda point, sync: dict(
            pose, status="diagnostic_proposal", frame="pelvis_link", estimated_point_body_m=(np.array(MOUNT) @ [*point, 1.])[:3].tolist()))
        monkeypatch.setattr(rolling_tracker, "RollingTracker", lambda *_: types.SimpleNamespace(observe=observe))
        monkeypatch.setattr(camera_frames, "CameraFrames", lambda *_: body)
        monkeypatch.setattr(target_odom, "TargetOdom", lambda *_: types.SimpleNamespace(pinned=None, register=lambda *_: None))
        camera = Camera(picture)
        monkeypatch.setattr(runtime, "read_packet", lambda *_: camera.packets.pop(0))
        cancel, standing, wake = threading.Event(), threading.Event(), threading.Event()
        frames, poses, events, heartbeat = Slot(), Slot(), Slot(), types.SimpleNamespace(value=0.)
        sensor = runtime.Sensor.__new__(runtime.Sensor)
        sensor.__dict__.update(child=camera, cancel=cancel, capture_now=wake, standing=standing, config=config, history=[], log=io.StringIO(),
                               target_ready=None, error=None, slot=frames, poses=poses, camera_capture_s=None, camera_timeouts=0)
        planner = RollingApproach(config["rolling"], config["planner"]["controller"])
        standing.set()
        threads = [threading.Thread(target=sensor.loop, daemon=True),
                   threading.Thread(target=runtime.perception, daemon=True, args=(
                       config, frames, poses, events, cancel, tmp_path / "seed.jpg", types.SimpleNamespace(read=lambda timeout: (1, b"[300,200,340,330]")),
                       threading.Event(), "task"), kwargs=dict(heartbeat=heartbeat, reseed=standing, capture_now=wake))]
        for thread in threads:
            thread.start()
        while not heartbeat.value or sensor.camera_capture_s is None and time.monotonic() - heartbeat.value < .05:
            time.sleep(.005)
        previous, seen, worst, began = 0, [], 0, time.monotonic()
        try:
            while time.monotonic() - began < limit_s:
                value, now = events.read(previous), time.monotonic()
                event = None
                if value:
                    previous, event = value[0], json.loads(value[1])
                    assert "error" not in event, event
                    seen.append(event)
                worst = max(worst, sensor.camera_timeouts)
                status = planner.update(event, now, camera_capture_s=sensor.camera_capture_s, camera_timeouts=sensor.camera_timeouts,
                                        worker_progress_s=heartbeat.value)
                if status["phase"] != "LOOK":
                    break
                time.sleep(.05)
        finally:
            cancel.set()
            for thread in threads:
                thread.join(3)
        assert sensor.error is None
        window = (planner.accepted_window or {}).get("capture_s")
        fallback = next((e["capture_fallback"] for e in seen if e.get("capture_fallback")), None)
        return types.SimpleNamespace(status=status, seconds=time.monotonic() - began, window=window, asked=camera.asked, worst=worst,
                                     record=window and runtime.look_record(window, fallback, 1.))
    return run


def test_a_quick_camera_gives_the_look_at_its_own_pace(look):
    count = iter(range(1000))
    result = look(lambda now, last: next(count))
    assert result.status["phase"] in ("ADVANCE", "DONE", "ALIGN") and len(result.window) == 5
    assert result.record["fallback"] is None and result.record["pictures_per_s"] > 9 and result.seconds < 1.


def test_a_camera_of_six_pictures_a_second_still_finishes_the_look(look):
    """The night of 23:33: a request within 0.11 s of the last picture timed out. One timeout, then the old spacing."""
    count = iter(range(1000))
    result = look(lambda now, last: next(count) if now - last > .11 else None)
    assert result.status["phase"] in ("ADVANCE", "DONE", "ALIGN") and len(result.window) == 5, result.status["reason"]
    assert result.worst == 0, "the timeout that the quick request caused does not count as a camera fault"
    assert result.record["fallback"] == "timeout" and 4 < result.record["pictures_per_s"] < 7


def test_a_camera_that_repeats_its_picture_is_asked_at_the_old_pace(look):
    result = look(lambda now, last: int(now * 6))
    assert result.status["phase"] in ("ADVANCE", "DONE", "ALIGN") and len(result.window) == 5
    assert result.record["fallback"] == "same_picture" and all(b - a > .1 for a, b in zip(result.window, result.window[1:]))


@pytest.mark.parametrize("pictures", [0, 3])
def test_a_dead_camera_still_ends_the_look(look, pictures):
    count = iter(range(pictures))
    result = look(lambda now, last: next(count, None))
    assert (result.status["phase"], result.window) == ("ABORTED", None)
    assert result.status["reason"] in ("rolling_fault: camera_rpc_timeouts", "rolling_fault: camera_stale") and result.seconds < 1.2


def test_a_frozen_camera_never_gives_a_look(look):
    result = look(lambda now, last: "the same")
    assert result.window is None and result.status["phase"] == "ABORTED"


def test_walking_keeps_its_rate():
    assert [runtime.capture_period(*args) for args in ((True,), (True, True), (False,), (False, "timeout"))] == [.02, 1 / 6, 1 / 6, 1 / 6]
