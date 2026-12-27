"""Where the walk takes its ranges from: the real perception loop with a stand-in tracker and camera pose. Only the floor gives one."""
import importlib
import json
from pathlib import Path
import sys
import threading
import types

import numpy as np
import pytest

BASE = Path(__file__).resolve().parents[2] / "assistant"
APP = BASE / "app"
for folder in (APP, APP / "experiments/r1_object_grounding/p6_robot_local", BASE / "runtime"):
    sys.path.insert(0, str(folder))
runtime = importlib.import_module("runtime")
FLOOR = {"enabled": True, "ground_plane_enabled": True, "object_on_floor": True, "require_mount_verified": False}
SHAPE = (480, 640)
# The camera looks forward (optical z = body x) and 22 deg down, 0.45 m above the pelvis.
C, S = np.cos(np.radians(22)), np.sin(np.radians(22))
MOUNT = [[0., -S, C, 0.], [-1., 0., 0., 0.], [0., -C, -S, .45], [0., 0., 0., 1.]]


@pytest.fixture
def walk(monkeypatch, tmp_path):
    """walk(frames, floor) -> the published events; a frame is dict(standing, clipped, pose, lost)."""
    cv2 = pytest.importorskip("cv2")
    from ai_modules.navigation import target_odom
    from ai_modules.vision import camera_frames, target_tracker

    def run(frames, floor=True, reseed=True, frozen_from=None, error=False):
        config = json.loads((BASE / "config/approach.json").read_text())
        config.update(model_dir=str(tmp_path), gpu_warmup_runs=1)
        config["range_calibration"] = FLOOR if floor else None
        config["grounding"] = dict(config["grounding"], calibration=str(tmp_path / "camera.npz"))
        np.savez(tmp_path / "camera.npz", camera_matrix=[[300., 0., 320.], [0., 300., 240.], [0., 0., 1.]], dist_coeffs=np.zeros(4))
        clock = types.SimpleNamespace(now=10., index=-1)
        monkeypatch.setattr(runtime, "time", types.SimpleNamespace(monotonic=lambda: clock.now, perf_counter=lambda: clock.now))
        for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
            monkeypatch.setenv(key, "1")
        monkeypatch.setattr(runtime, "check_calibration", lambda *_: None)
        image, mask = np.zeros((*SHAPE, 3), np.uint8), np.zeros(SHAPE, bool)
        mask[200:380, 300:340] = True
        monkeypatch.setattr(cv2, "imread", lambda *_: image)
        monkeypatch.setattr("ai_modules.vision.jpeg_inspector.clean_imdecode", lambda *_: None if frames[clock.index].get("corrupt") else image)
        monkeypatch.setitem(sys.modules, "dac_runtime", None)   # an import of the depth model fails the test
        still = threading.Event()

        def observe(*_):
            frame = frames[clock.index]
            if frame.get("lost"):
                return {"status": "lost", "reason": "few_points"}, None
            bottom = 479 if frame.get("clipped") else 380
            return {"status": "tracked", "target_id": "t", "bbox_xyxy_pixels": [300, 200, 340, bottom]}, mask

        class Body:
            def __init__(self, *_): pass
            def pose_only(self, sync):
                return ({"status": "diagnostic_pose", "T_body_camera": MOUNT, "imu_quaternion_wxyz": [1., 0., 0., 0.]} if sync
                        else {"status": "unavailable"})
            def project(self, point, sync):
                return dict(self.pose_only(sync), estimated_point_body_m=point)

        monkeypatch.setattr(target_tracker, "TargetTracker", lambda *_: types.SimpleNamespace(observe=observe))
        monkeypatch.setattr(camera_frames, "CameraFrames", Body)
        monkeypatch.setattr(target_odom, "TargetOdom", lambda *_: types.SimpleNamespace(pinned=None, register=lambda *_: None))
        cancel, events = threading.Event(), []
        cancel.wait = lambda delay: setattr(clock, "now", clock.now + delay)   # the clock of this test stands still otherwise

        def read(previous, timeout):
            clock.index += 1
            if clock.index == len(frames):
                cancel.set()
                return None
            clock.now = 10. + .2 * clock.index
            (still.set if frames[clock.index].get("standing") else still.clear)()
            return clock.index + 1, runtime.pack({"event": "image", "ok": True, "sequence": clock.index,
                "remote_requested_monotonic_s": clock.now, "local_requested_monotonic_s": clock.now,
                "sha256": str(clock.index if frozen_from is None else min(clock.index, frozen_from))}, b"jpeg")

        def poses():
            return 1, json.dumps([{"sequence": clock.index, "remote_requested_monotonic_s": clock.now,
                                   "pose_sync": frames[clock.index].get("pose", True)}]).encode()

        def publish(value):
            events.append(json.loads(value))
            if "error" in events[-1] or len(events) == len(frames):
                cancel.set()

        runtime.perception(config, types.SimpleNamespace(read=read), types.SimpleNamespace(read=poses),
                           types.SimpleNamespace(publish=publish), cancel, tmp_path / "seed.jpg",
                           types.SimpleNamespace(read=lambda timeout: (1, b"[300,200,340,380]")), threading.Event(), "task",
                           heartbeat=types.SimpleNamespace(value=0.), reseed=still if reseed else None,
                           capture_now=None if frozen_from is None else threading.Event())
        if error:
            return events
        assert not [e for e in events if "error" in e], events[-1]
        assert len(events) == len(frames) or frozen_from is not None
        return events
    return run


def test_corrupt_frame_skips_tracker_and_next_frame_recovers(walk):
    events = walk([{}, {"corrupt": True}, {}])
    assert events[1]["temporal"] == {"status": "corrupt_jpeg_skipped", "navigation_ready": False}
    assert events[1]["tracker"] is None and events[1]["depth"] is None
    assert events[2]["tracker"]["status"] == "tracked"


def sources(events):
    return [(e.get("range_calibration") or {}).get("selected_source") for e in events]


@pytest.mark.parametrize("options", [{}, {"reseed": False}])
@pytest.mark.parametrize("standing", [False, True])
def test_the_floor_gives_every_range(walk, options, standing):
    events = walk([{"standing": standing}] * 12, **options)
    assert set(sources(events)) == {"ground_plane"} and all(e["depth"]["status"] == "estimated" for e in events)
    assert all(e["temporal"]["range_m"] == e["depth"]["range_m"] and e["body_frame_proposal"] for e in events)


def test_a_frame_without_the_floor_has_no_range(walk):
    """So nothing can walk on it: see Manager.accept."""
    events = walk([{"standing": True}, {"clipped": True}, {"pose": None}, {"lost": True}, {}])
    assert [e["temporal"]["range_m"] is None for e in events] == [False, True, True, True, False]
    assert sources(events) == ["ground_plane", "none", "none", None, "ground_plane"]
    assert not any("point_camera_optical_m" in e for e in events[1:4])


def test_a_frozen_camera_gives_no_second_measurement(walk):
    """What the planner does then: test_a_camera_that_freezes_stops_the_walk_and_never_starts_it_again."""
    events = walk([{"standing": True}] * 8, frozen_from=2)
    assert [e["sequence"] for e in events] == [1, 2, 3]


def test_without_the_floor_in_the_configuration_nothing_begins(walk):
    events = walk([{}], floor=False, error=True)
    assert len(events) == 1 and "no range source" in events[0]["error"]
