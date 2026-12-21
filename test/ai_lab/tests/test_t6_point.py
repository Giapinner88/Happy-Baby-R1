"""T6: a pointing range is used only when it was measured on the same frame; the static arm correction is bounded.

The oracle and noisy ranges of the MuJoCo loop enter through the same `range_sample` argument tested here.
"""
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "assistant/app/experiments/r1_target_control"
URDF = ROOT / "assistant/app/assets/R1.urdf"
CONTROL = json.loads((TARGET / "config.json").read_text())
SHIPPED = json.loads((TARGET / "vision_config.json").read_text())
VISION = {**SHIPPED, "point_use_local_range": True, "point_compensation_enabled": True}
IMAGE = np.zeros((40, 60, 3), np.uint8)
BOX = [10, 8, 50, 32]


@pytest.fixture
def geometry(monkeypatch):
    names = ("control", "vision_geometry", "point_depth")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(TARGET))
    import control
    import point_depth
    import vision_geometry
    yield control, vision_geometry, point_depth
    for name in names:
        sys.modules.pop(name, None)


def capture(**q):
    return {"rpc_midpoint_proxy_monotonic_s": 50., "image_sha256": "frame",
            "state_near_rpc_midpoint_proxy": {"received_monotonic_s": 50., "q_rad": {"head_pitch_joint": 0., "head_yaw_joint": 0., **q}}}


def sample(**changes):
    return {"source": "local_depth", "kind": "ray_norm", "value_m": 2.5, "valid_fraction": 1.,
            "frame_sha256": "frame", "capture_monotonic_s": 50., **changes}


class Backend:
    kind = "ray_norm"

    def __init__(self, depth, valid=None):
        self.value, self.valid = depth, np.ones(depth.shape, bool) if valid is None else valid

    def depth(self, image):
        return self.value, self.valid


def test_range_is_ray_norm(geometry):
    _, vg, _ = geometry
    vision = {**VISION, "point_range_max_m": 6.}
    use = lambda **k: vg.resolve_point_range([3, 0, 4], capture(), vision, sample(**k))
    assert use(kind="optical_z", value_m=4.) == (pytest.approx(5.), "local_depth", None)
    assert use(kind="ray_norm", value_m=4.) == (4., "local_depth", None)
    plan = vg.combined_target([.1, .2, 1.], capture(), URDF, CONTROL, VISION, range_sample=sample())
    details = plan["details"]
    distance = np.linalg.norm(np.array(details["approximate_target_waist_xyz_m"]) - np.array(details["camera_pose_at_capture"])[:3, 3])
    assert distance == pytest.approx(2.5) and details["range_is_measured"] and details["assumed_range_m"] == 1.5


@pytest.mark.parametrize("bad,reason", [
    (None, "missing_sample"), (sample(error="depth_unavailable"), "depth_unavailable"), (sample(source="oracle"), "unknown_source"),
    (sample(kind="planar"), "unknown_depth_convention"), (sample(frame_sha256="other"), "frame_mismatch"),
    (sample(capture_monotonic_s=50.2), "timestamp_mismatch"), (sample(capture_monotonic_s=math.nan), "timestamp_mismatch"),
    (sample(value_m=math.nan), "invalid_value"), (sample(value_m=math.inf), "invalid_value"), (sample(value_m=-1.), "invalid_value"),
    (sample(value_m=True), "invalid_value"), (sample(value_m=None), "invalid_value"), (sample(valid_fraction=.5), "low_valid_fraction"),
    (sample(value_m=.3), "out_of_range"), (sample(value_m=4.1), "out_of_range")])
def test_invalid_range_fallback(geometry, bad, reason):
    _, vg, _ = geometry
    assert vg.resolve_point_range([0, 0, 1], capture(), VISION, bad) == (1.5, "assumed_not_measured", reason)
    plan = vg.combined_target([0, 0, 1], capture(), URDF, CONTROL, VISION, range_sample=bad)
    before = vg.combined_target([0, 0, 1], capture(), URDF, CONTROL, SHIPPED)
    assert plan["joints_rad"] == before["joints_rad"]
    assert (plan["details"]["range_fallback_reason"], plan["details"]["range_is_measured"]) == (reason, False)


def test_depth_same_frame(geometry):
    _, vg, pd = geometry
    good = pd.measure_range(IMAGE, BOX, capture(), VISION, backend=Backend(np.full((40, 60), 2.)))
    assert vg.resolve_point_range([0, 0, 1], capture(), VISION, good) == (2., "local_depth", None)
    other = {**capture(), "image_sha256": "later frame"}
    assert vg.resolve_point_range([0, 0, 1], other, VISION, good)[2] == "frame_mismatch"
    later = {**capture(), "rpc_midpoint_proxy_monotonic_s": 50.2}
    assert vg.resolve_point_range([0, 0, 1], later, VISION, good)[2] == "timestamp_mismatch"
    wrong = pd.measure_range(IMAGE, BOX, capture(), VISION, backend=Backend(np.full((20, 30), 2.)))
    assert wrong["error"] == "depth_size_mismatch" and wrong["value_m"] is None


def test_depth_uses_the_middle_of_the_box_and_rejects_bad_maps(geometry):
    _, _, pd = geometry
    measure = lambda depth, valid=None, box=BOX: pd.measure_range(IMAGE, box, capture(), VISION, backend=Backend(depth, valid))
    depth = np.full((40, 60), 9.)
    depth[14:26, 20:40] = 2.
    assert measure(depth)["value_m"] == 2.
    holes = np.full((40, 60), 2.)
    holes[14:26, 20:29] = np.nan
    assert measure(holes)["error"] == "low_valid_fraction"
    assert measure(np.full((40, 60), 2.), np.zeros((40, 60), bool))["error"] == "too_few_pixels"
    assert measure(np.full((40, 60), 2.), box=[10, 10, 16, 16])["error"] == "too_few_pixels"
    assert measure(np.where(np.arange(60) % 2, 1., 3.) * np.ones((40, 1)))["error"] == "depth_spread"
    unknown = Backend(depth)
    unknown.kind = None
    assert pd.measure_range(IMAGE, BOX, capture(), VISION, backend=unknown)["error"] == "unknown_depth_convention"


def test_missing_engine_falls_back(geometry, monkeypatch):
    _, vg, pd = geometry
    monkeypatch.setattr(pd, "LOCAL", Path("/nonexistent"))
    failed = pd.measure_range(IMAGE, BOX, capture(), VISION)
    assert vg.resolve_point_range([0, 0, 1], capture(), VISION, failed) == (1.5, "assumed_not_measured", "depth_unavailable")


def test_convention_needs_metadata_of_the_same_geometry(geometry, tmp_path):
    _, _, pd = geometry
    (tmp_path / "geometry.npz").write_bytes(b"grid")
    assert pd.depth_convention(tmp_path) is None
    text = {"geometry_sha256": hashlib.sha256(b"grid").hexdigest(),
            "output": {"name": "range", "units": "unscaled ERP Euclidean range metres; multiply geometry.scale before camera remap"}}
    (tmp_path / "signature.json").write_text(json.dumps(text))
    assert pd.depth_convention(tmp_path) == "ray_norm"
    (tmp_path / "geometry.npz").write_bytes(b"another grid")
    assert pd.depth_convention(tmp_path) is None


@pytest.mark.parametrize("bearing", [-40, 45])
@pytest.mark.parametrize("local,compensate", [(False, False), (True, False), (False, True), (True, True)])
def test_unreachable_stays_rejected(geometry, bearing, local, compensate):
    _, vg, _ = geometry
    camera = vg.camera_pose(URDF, [0., 0.], SHIPPED)
    angle = math.radians(bearing)
    point = np.array([1.56 * math.cos(angle), 1.56 * math.sin(angle), -.25])  # the MuJoCo matrix covers side_r at -35
    ray = camera[:3, :3].T @ (point - camera[:3, 3])
    vision = {**SHIPPED, "point_use_local_range": local, "point_compensation_enabled": compensate}
    plan = vg.combined_target(ray, capture(), URDF, CONTROL, vision, range_sample=sample(value_m=float(np.linalg.norm(ray))))
    assert (plan["status"], plan["joints_rad"]) == ("unreachable_head", None)


def pointed(geometry):
    control, vg, _ = geometry
    plan = vg.combined_target([0, 0, 1], capture(), URDF, CONTROL, VISION, range_sample=sample())
    names = ["right_%s_joint" % part for part in control.ARM_NAMES]
    return control, vg, plan["joints_rad"], names, control.limits(URDF, CONTROL)


def test_compensation_sign_and_limits(geometry):
    control, vg, joints, names, bounds = pointed(geometry)
    sag = np.array([.05, -.05, 0, .3, 0])  # q_ik - q_actual
    rows = [{name: joints[name] - e for name, e in zip(names, sag)}] * 25
    fix = vg.compensate_point(joints, rows, "right", bounds, VISION)
    assert fix["applied"] and fix["capped_joints"] == 1
    assert fix["delta_rad"] == pytest.approx([.04, -.04, 0, .12, 0])
    assert {k for k in joints if fix["joints_rad"][k] != joints[k]} == {names[0], names[1], names[3]}
    high = bounds[names[1]][1]
    near = {**joints, names[1]: high - .01}
    fix = vg.compensate_point(near, [{**{n: near[n] for n in names}, names[1]: high - .11}] * 25, "right", bounds, VISION)
    assert fix["joints_rad"][names[1]] == pytest.approx(high) and fix["limited_joints"] == 1
    control.validate_target(fix["joints_rad"], bounds)


def test_unstable_feedback_skips_compensation(geometry):
    _, vg, joints, names, bounds = pointed(geometry)
    steady = [{name: joints[name] - .1 for name in names} for _ in range(25)]
    reason = lambda rows, vision=VISION: vg.compensate_point(joints, rows, "right", bounds, vision)
    shaky = [{**row, names[0]: row[names[0]] + (i % 2) * math.radians(.6)} for i, row in enumerate(steady)]
    for rows, why in (([], "missing_feedback"), (steady[:5], "missing_feedback"), ([{names[0]: 0.}] * 25, "missing_feedback"),
                      (steady[:-1] + [{**steady[0], names[2]: math.nan}], "missing_feedback"), (shaky, "unstable_feedback"),
                      ([{name: joints[name] - math.radians(.9) for name in names}] * 25, "error_small")):
        assert reason(rows) == {"applied": False, "reason": why, "joints_rad": None}
    assert reason(steady, SHIPPED)["reason"] == "disabled"
    assert reason(steady)["applied"]


# Joint solutions of the planner before T6 (commit 6e8b77f): rays, head at zero, arms at the configured default.
BASELINE = json.loads("""[{"ray": [0, 0, 1], "status": "planned", "joints_rad": {"head_pitch_joint": 0.0, "head_yaw_joint": 0.0, "right_shoulder_pitch_joint": -1.1366341928873553, "right_shoulder_roll_joint": -0.18954249308093837, "right_shoulder_yaw_joint": -0.00624219476576332, "right_elbow_joint": 0.9253303958253247, "right_wrist_roll_joint": 0.0}},
 {"ray": [-0.4, 0.3, 1], "status": "planned", "joints_rad": {"head_pitch_joint": 0.29483560590048785, "head_yaw_joint": 0.3741405561112048, "left_shoulder_pitch_joint": -0.9164576396694922, "left_shoulder_roll_joint": 0.4616787771212096, "left_shoulder_yaw_joint": 0.1381123155716, "left_elbow_joint": 1.1052414878737948, "left_wrist_roll_joint": 0.0}},
 {"ray": [0.3, 0.2, 1], "status": "planned", "joints_rad": {"head_pitch_joint": 0.19885190157407026, "head_yaw_joint": -0.29050223878034837, "right_shoulder_pitch_joint": -0.9825921366771433, "right_shoulder_roll_joint": -0.40031543511474793, "right_shoulder_yaw_joint": -0.12069794298080204, "right_elbow_joint": 1.0491102793024618, "right_wrist_roll_joint": 0.0}},
 {"ray": [0, -0.3, 1], "status": "planned", "joints_rad": {"head_pitch_joint": -0.14, "head_yaw_joint": 0.0, "right_shoulder_pitch_joint": -1.2880442965624255, "right_shoulder_roll_joint": -0.24306359448178183, "right_shoulder_yaw_joint": -0.04902466845093301, "right_elbow_joint": 0.7878197407171486, "right_wrist_roll_joint": 0.0}},
 {"ray": [0.05, 0.6, 1], "status": "planned", "joints_rad": {"head_pitch_joint": 0.5515949859482921, "head_yaw_joint": -0.04467330263017246, "right_shoulder_pitch_joint": -0.8253106289521169, "right_shoulder_roll_joint": -0.10282903693636862, "right_shoulder_yaw_joint": 0.0313825199601789, "right_elbow_joint": 1.1952735978212943, "right_wrist_roll_joint": 0.0}},
 {"ray": [-1, 0.2, 1], "status": "unreachable_head", "joints_rad": null}]""")


def test_disabled_matches_baseline(geometry):
    control, vg, _ = geometry
    assert SHIPPED["point_use_local_range"] is False and SHIPPED["point_compensation_enabled"] is False
    seen = capture(**dict(zip(control.ARM_JOINTS, CONTROL["default_arm_rad"])))
    for row in BASELINE:
        plan = vg.combined_target(row["ray"], seen, URDF, CONTROL, SHIPPED, range_sample=sample())
        assert plan["status"] == row["status"]
        assert (plan["joints_rad"] is None) == (row["joints_rad"] is None)
        for name, value in (row["joints_rad"] or {}).items():
            assert plan["joints_rad"][name] == pytest.approx(value, abs=1e-9)
        assert plan["details"]["range_source"] == "assumed_not_measured"


@pytest.mark.parametrize("key,value", [("point_use_local_range", 1), ("point_range_min_m", .1), ("point_range_max_m", 7.), ("point_range_max_skew_s", 0),
                                       ("point_range_min_valid_fraction", .4), ("point_compensation_gain", 1.1), ("point_compensation_cap_rad", .2),
                                       ("point_compensation_cap_rad", math.nan), ("point_compensation_gain", True)])
def test_config_limits(geometry, key, value):
    _, vg, _ = geometry
    vg.validate_config(SHIPPED)
    with pytest.raises(ValueError):
        vg.validate_config({**SHIPPED, key: value})


def test_matrix_counts_every_trial():
    sys.path.insert(0, str(ROOT / "test/ai_lab/mujoco_loop"))
    import point_matrix
    row = lambda case, **result: {"case": case, "result": {"final_state": "LOCOMOTION", **result}}
    good = [row("mid", point_status="pointed", real_pointing_error_deg=4.), row("side_l", point_status="unreachable_head")]
    assert point_matrix.summarise(good)["passed"]
    assert not point_matrix.summarise(good + [{"case": "far", "result": {"harness_error": "no result.json"}}])["passed"]
    assert not point_matrix.summarise(good + [row("far", point_status="pointed", real_pointing_error_deg=8.1)])["passed"]
    assert not point_matrix.summarise([good[0], row("side_l", point_status="pointed")])["passed"]
