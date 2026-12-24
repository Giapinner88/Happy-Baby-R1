"""How often the walk runs the depth model: the real perception loop with a stand-in tracker, camera pose and GPU model."""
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
    from ai_modules.vision import camera_frames, rolling_tracker

    def run(frames, floor=True, reseed=True, load=lambda model: model, wait=True, frozen_from=None):
        config = json.loads((BASE / "config/approach.json").read_text())
        config.update(model_dir=str(tmp_path), gpu_warmup_runs=0, parallel_tracking=False, min_depth_interval_s=0.)
        config["range_calibration"] = FLOOR if floor else None
        config["grounding"] = dict(config["grounding"], calibration=str(tmp_path / "camera.npz"))
        np.savez(tmp_path / "camera.npz", camera_matrix=[[300., 0., 320.], [0., 300., 240.], [0., 0., 1.]], dist_coeffs=np.zeros(4))
        np.save(tmp_path / "reference_input.npy", np.zeros(1))
        clock = types.SimpleNamespace(now=10., index=-1)
        monkeypatch.setattr(runtime, "time", types.SimpleNamespace(monotonic=lambda: clock.now, perf_counter=lambda: clock.now))
        for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
            monkeypatch.setenv(key, "1")
        monkeypatch.setattr(runtime, "check_calibration", lambda *_: None)
        image, mask = np.zeros((*SHAPE, 3), np.uint8), np.zeros(SHAPE, bool)
        mask[200:380, 300:340] = True
        monkeypatch.setattr(cv2, "imread", lambda *_: image)
        monkeypatch.setattr(cv2, "imdecode", lambda *_: image)
        inferred = []
        model = types.SimpleNamespace(infer=lambda _: inferred.append(clock.index) or np.full(SHAPE, 2.), close=lambda: None)
        geometry = types.SimpleNamespace(prepare=lambda image: (image, None), rays=np.ones((*SHAPE, 3)),
                                         restore=lambda prediction: (prediction, np.ones(SHAPE, bool)))
        monkeypatch.setitem(sys.modules, "dac_runtime", types.SimpleNamespace(
            Geometry=lambda *_: geometry, TensorRT=lambda *_: load(model), tensorrt=lambda: None))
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

        monkeypatch.setattr(rolling_tracker, "RollingTracker", lambda *_: types.SimpleNamespace(observe=observe))
        monkeypatch.setattr(camera_frames, "CameraFrames", Body)
        monkeypatch.setattr(target_odom, "TargetOdom", lambda *_: types.SimpleNamespace(pinned=None, register=lambda *_: None))
        cancel, events = threading.Event(), []
        cancel.wait = lambda delay: setattr(clock, "now", clock.now + delay)   # the clock of this test stands still otherwise

        def read(previous, timeout):
            for thread in threading.enumerate():
                if wait and thread.name == "depth-model":
                    thread.join(5)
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
        assert not [e for e in events if "error" in e], events[-1]
        assert [e["depth_computed"] for e in events] == [i in inferred for i in range(len(events))]
        assert len(events) == len(frames) or frozen_from is not None
        return events, inferred
    return run


def sources(events):
    return [(e.get("range_calibration") or {}).get("selected_source") for e in events]


def test_walking_uses_the_floor_without_the_depth_model(walk):
    events, inferred = walk([{}] * 12)
    assert inferred == [] and set(sources(events)) == {"ground_plane"}
    assert all(e["depth"]["status"] == "estimated" for e in events)


def test_the_range_is_the_same_with_and_without_the_depth_model(walk):
    without, _ = walk([{}] * 4)
    checked, inferred = walk([{}] * 4, reseed=False)
    assert inferred == [0, 1, 2, 3]
    for a, b in zip(without, checked):
        assert a["depth"]["range_m"] == b["depth"]["range_m"] and a["temporal"]["range_m"] == b["temporal"]["range_m"]
        assert a["point_camera_optical_m"] == b["point_camera_optical_m"] and a["body_frame_proposal"].keys() == b["body_frame_proposal"].keys()


def test_standing_uses_the_floor_alone_too(walk):
    events, inferred = walk([{"standing": True}] * 16)   # 0.2 s apart
    assert inferred == [] and set(sources(events)) == {"ground_plane"}


def test_nothing_waits_for_the_depth_model(walk):
    """While it loads the floor gives the range; a frame without the floor has no range at all, so nothing can walk on it."""
    loaded = threading.Event()
    try:
        events, inferred = walk([{"standing": True}, {"clipped": True}, {}], load=lambda model: loaded.wait(20) and model, wait=False)
    finally:
        loaded.set()
    assert inferred == [] and [e["depth"]["range_m"] is None for e in events] == [False, True, False]
    assert events[1]["depth_model"] == "loading" and events[1]["temporal"]["range_m"] is None and "point_camera_optical_m" not in events[1]


def test_a_frozen_camera_gives_no_second_measurement(walk):
    """What the planner does then: test_a_camera_that_freezes_stops_the_walk_and_never_starts_it_again."""
    events, _ = walk([{"standing": True}] * 8, frozen_from=2)
    assert [e["sequence"] for e in events] == [1, 2, 3]


def test_a_depth_model_that_cannot_load_leaves_the_floor(walk):
    def broken(_):
        raise RuntimeError("TensorRT engine deserialize failed")
    events, inferred = walk([{}, {"clipped": True}, {}], load=broken)
    assert inferred == [] and [e["depth"]["range_m"] is None for e in events] == [False, True, False]
    assert events[1]["depth_model"].startswith("failed") and events[1]["temporal"]["range_m"] is None


def test_depth_model_when_the_floor_gives_no_range(walk):
    events, inferred = walk([{}, {"clipped": True}, {"clipped": True}, {}])
    assert inferred == [1, 2]
    assert sources(events) == ["ground_plane", "dac_raw", "dac_raw", "ground_plane"]
    assert all(e["depth"]["range_m"] for e in events)


def test_no_depth_model_without_a_pose_or_a_target(walk):
    events, inferred = walk([{}, {"pose": None}, {"lost": True}, {}])
    assert inferred == []
    assert [e["temporal"]["range_m"] is None for e in events[1:3]] == [True, True]


@pytest.mark.parametrize("options", [{"floor": False}, {"reseed": False}])
def test_without_floor_range_or_planner_signal_every_frame_has_depth(walk, options):
    assert walk([{}, {"standing": True}, {}], **options)[1] == [0, 1, 2]
