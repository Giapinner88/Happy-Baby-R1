"""The range used for pointing, in the search environment: no tensorrt on the path, so no depth model."""
import hashlib
import importlib.util
import json
import math
import sys
import types
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
CODE = APP / "experiments/r1_target_control"
DAC = APP / "experiments/r1_object_grounding/p6_robot_local/dac_runtime.py"
URDF = APP / "assets/R1.urdf"
CALIBRATION = APP / "data/calibration/r1_camera.npz"
FLOOR = -0.734
WH = (1280, 720)
TILT = math.radians(22)


@pytest.fixture
def code(monkeypatch):
    monkeypatch.setitem(sys.modules, "tensorrt", None)      # import tensorrt fails, as in object_search/.venv
    for path in (APP, CODE):
        monkeypatch.syspath_prepend(str(path))
    import point_depth
    import view_core
    import vision_geometry
    vision = json.loads((CODE / "vision_config.json").read_text())
    vision["optical_to_head_rotation"] = [[0, -math.sin(TILT), math.cos(TILT)], [-1, 0, 0],
                                          [0, -math.cos(TILT), -math.sin(TILT)]]
    return types.SimpleNamespace(depth=point_depth, view=view_core, geometry=vision_geometry, vision=vision,
                                 control=json.loads((CODE / "config.json").read_text()))


def body_camera(code, q):
    chain = code.geometry.load_chain(URDF, ["waist_roll_joint", "waist_yaw_joint"])
    return code.geometry.chain_fk(chain, [q["waist_roll_joint"], q["waist_yaw_joint"]]) @ code.geometry.camera_pose(
        URDF, [q["head_pitch_joint"], q["head_yaw_joint"]], code.vision)


def pixel(code, q, point):
    T = body_camera(code, q)
    seen = T[:3, :3].T @ (np.asarray(point, float) - T[:3, 3])
    assert seen[2] > 0
    with np.load(CALIBRATION) as cal:
        uv, _ = cv2.fisheye.projectPoints(seen.reshape(1, 1, 3), np.zeros(3), np.zeros(3), cal["camera_matrix"], cal["dist_coeffs"])
    return uv.reshape(2)


def scene(code, tmp_path, x, y=0.0, height=0.5, base=FLOOR, waist=0.0, bottom=None):
    """A capture and a box of an upright object at (x, y) of the pelvis, planned as the search plans it."""
    names = [n for n in code.geometry.limits(URDF, code.control)]
    q = {name: 0.0 for name in names}
    q.update(waist_roll_joint=0.0, waist_yaw_joint=math.radians(waist), head_pitch_joint=0.0, head_yaw_joint=0.0)
    foot, top = pixel(code, q, [x, y, base]), pixel(code, q, [x, y, base + height])
    box = [foot[0] - 20, top[1], foot[0] + 20, foot[1] if bottom is None else bottom]
    frame = tmp_path / "frame.jpg"
    cv2.imwrite(str(frame), np.full((WH[1], WH[0], 3), 90, np.uint8))
    capture = {"image_sha256": hashlib.sha256(frame.read_bytes()).hexdigest(), "rpc_midpoint_proxy_monotonic_s": 5.0,
               "state_near_rpc_midpoint_proxy": {"received_monotonic_s": 5.0, "q_rad": q, "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]}}
    return frame, capture, box, q


def plan(code, tmp_path, frame, capture, box, expect="planned"):
    out = tmp_path / "view"
    out.mkdir()
    proposal = {"decision": "selected", "label": "x", "clarification": None, "candidates": [],
                "bbox": {k: int(round(v * 1000 / WH[i % 2])) for i, (k, v) in enumerate(zip(("x_min", "y_min", "x_max", "y_max"), box))}}
    (tmp_path / "proposal.json").write_text(json.dumps(proposal))
    config = json.loads((APP / "experiments/r1_object_grounding/p2_bbox_baseline/config.json").read_text())
    config["calibration"] = str(CALIBRATION)
    (tmp_path / "bbox.json").write_text(json.dumps(config))
    code.view.run_bbox(image=frame, query="x", config=tmp_path / "bbox.json", output_dir=out / "bbox", proposal_json=tmp_path / "proposal.json")
    info = {"urdf": URDF, "policy_sha256": "0"}
    summary = code.view.plan_view(out, out / "bbox", capture, frame, "x", None, code.vision, code.control, info)
    detail = json.loads((out / "geometry.json").read_text())["details"]
    assert summary["status"] == expect, summary
    return detail


def aim_off_deg(detail, target_waist):
    """Angle between the arm as commanded and the object."""
    arm = detail["arm"]
    way = np.asarray(target_waist) - arm["pointing_origin_m"]
    return math.degrees(math.acos(min(1.0, float(np.dot(way / np.linalg.norm(way), arm["pointing_axis_xyz"])))))


@pytest.mark.parametrize("x", [1.0, 2.0, 2.7, 3.5])
def test_the_arm_aims_at_an_object_on_the_floor_without_the_depth_model(code, tmp_path, x):
    frame, capture, box, q = scene(code, tmp_path, x)
    detail = plan(code, tmp_path, frame, capture, box)
    assert detail["range_source"] == "ground_plane" and detail["range_is_measured"] and detail["range_fallback_reason"] is None
    centre = code.geometry.body_to_waist([x, 0.0, FLOOR + 0.25], q, URDF)
    assert aim_off_deg(detail, centre) < 2.0


def test_the_turned_waist_changes_nothing(code, tmp_path):
    frame, capture, box, q = scene(code, tmp_path, 0.2, 2.0, waist=85)
    sample = code.depth.floor_range(box, WH, capture, URDF, code.vision, CALIBRATION)
    T = body_camera(code, q)
    assert sample["source"] == "ground_plane"
    assert sample["value_m"] == pytest.approx(np.linalg.norm(np.array([0.2, 2.0, FLOOR + 0.25]) - T[:3, 3]), abs=0.05)


@pytest.mark.parametrize("x,height,base,bottom", [(5.0, 2.0, FLOOR, None), (5.0, 1.0, 0.1, None), (3.0, 0.5, 0.8, None), (1.6, 0.3, 0.0, None)])
def test_a_far_or_hidden_foot_gives_a_limit_and_the_arm_still_aims_well(code, tmp_path, x, height, base, bottom):
    frame, capture, box, q = scene(code, tmp_path, x, height=height, base=base, bottom=bottom)
    detail = plan(code, tmp_path, frame, capture, box)
    assert detail["range_source"] == "ground_plane_limit"
    assert detail["range_used_m"] == pytest.approx(2 / (1 / 1.5 + 1 / code.vision["point_range_max_m"]))
    assert not detail["range_is_measured"] and detail["range_fallback_reason"] == "foot_not_seen_or_far"
    centre = code.geometry.body_to_waist([x, 0.0, base + height / 2], q, URDF)
    assert aim_off_deg(detail, centre) < 7.0      # the assumed 1.5 m is up to 9 deg off here


def test_a_foot_below_the_picture_is_nearer_than_the_floor_there(code, tmp_path):
    frame, capture, box, _ = scene(code, tmp_path, 1.3)
    box[3] = WH[1]
    sample = code.depth.floor_range(box, WH, capture, URDF, code.vision, CALIBRATION)
    assert sample["source"] == "ground_plane_limit" and sample["value_m"] == sample["limit_m"] < 1.5


def test_without_the_floor_the_depth_model_and_then_the_assumption(code, tmp_path, monkeypatch):
    frame, capture, box, _ = scene(code, tmp_path, 2.0)
    capture["state_near_rpc_midpoint_proxy"]["imu_quaternion_wxyz"] = [0.0, 0.0, 0.0, 0.0]
    assert code.depth.floor_range(box, WH, capture, URDF, code.vision, CALIBRATION) is None
    detail = plan(code, tmp_path, frame, capture, box)
    assert (detail["range_source"], detail["range_used_m"]) == ("assumed_not_measured", 1.5)
    (tmp_path / "again").mkdir()
    monkeypatch.setattr(code.view, "measure_range", lambda image, box, capture, config: {
        "source": "local_depth", "kind": "ray_norm", "value_m": 2.2, "valid_fraction": 1.0, "capture_monotonic_s": 5.0})
    detail = plan(code, tmp_path / "again", frame, capture, box)
    assert (detail["range_source"], detail["range_used_m"]) == ("local_depth", 2.2)


def test_the_depth_engine_finds_the_jetpack_package_outside_the_environment(tmp_path, monkeypatch):
    fake = tmp_path / "tensorrt.py"
    fake.write_text("NAME = 'jetpack'\n")
    monkeypatch.delitem(sys.modules, "tensorrt", raising=False)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "dist-packages" not in p])
    if importlib.util.find_spec("tensorrt"):
        pytest.skip("this environment has tensorrt")
    real = importlib.util.spec_from_file_location
    monkeypatch.setattr(importlib.util, "spec_from_file_location",
                        lambda name, location, **kw: real(name, str(fake) if name == "tensorrt" else location, **kw))
    spec = real("dac_runtime_test", DAC)
    dac = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dac)
    try:
        assert dac.tensorrt().NAME == "jetpack"
    finally:
        sys.modules.pop("tensorrt", None)
