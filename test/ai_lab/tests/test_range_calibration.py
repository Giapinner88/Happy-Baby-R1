"""Unit tests for DAC range calibration and fisheye ground-plane estimation."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / 'assistant/app'
P6 = APP / 'experiments/r1_object_grounding/p6_robot_local'
CALIB = APP / 'data/calibration/r1_camera.npz'
for p in (APP, P6):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ai_modules.vision.range_calibration import (  # noqa: E402
    apply_range_calibration,
    calibrate_dac_range,
    ground_plane_distance,
    validate_config,
)


def _r1_calib():
    with np.load(CALIB, allow_pickle=False) as z:
        return z['camera_matrix'], z['dist_coeffs']


def _nominal_T(cam_height_m=1.10, pitch_down_deg=0.0):
    r_base = np.array([[0., 0., 1.], [-1., 0., 0.], [0., -1., 0.]], dtype=np.float64)
    p = math.radians(pitch_down_deg)
    r_pitch = np.array([
        [math.cos(p), 0., math.sin(p)],
        [0., 1., 0.],
        [-math.sin(p), 0., math.cos(p)],
    ], dtype=np.float64)
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = r_pitch @ r_base
    T[:3, 3] = [0., 0., cam_height_m - 0.734]
    return T


def _project_floor_point(x_body, y_body, T_bc, K, D, floor_z=-0.734):
    import cv2
    p_body = np.array([x_body, y_body, floor_z], dtype=np.float64)
    p_cam = T_bc[:3, :3].T @ (p_body - T_bc[:3, 3])
    assert p_cam[2] > 0
    pix, _ = cv2.fisheye.projectPoints(p_cam.reshape(1, 1, 3), np.zeros(3), np.zeros(3), K, D)
    return pix.reshape(2)


def test_dac_calibration_piecewise_and_passthrough():
    pts = [(1.2, 1.2), (1.3, 1.5), (1.4, 2.0), (1.6, 3.0)]
    p0 = calibrate_dac_range(2.5, None)
    assert p0['status'] == 'passthrough' and p0['calibrated_range_m'] == 2.5 and not p0['applied']
    p1 = calibrate_dac_range(1.25, pts)
    assert p1['status'] == 'calibrated' and p1['applied'] and math.isclose(p1['calibrated_range_m'], 1.35, abs_tol=1e-6)
    p2 = calibrate_dac_range(1.50, pts)
    assert p2['status'] == 'calibrated' and math.isclose(p2['calibrated_range_m'], 2.50, abs_tol=1e-6)
    lo = calibrate_dac_range(0.8, pts, allow_extrapolation=False)
    assert lo['applied'] and lo['clamped'] and not lo['extrapolated'] and math.isclose(lo['calibrated_range_m'], 0.8, abs_tol=1e-6)
    hi = calibrate_dac_range(2.0, pts, allow_extrapolation=False)
    assert hi['applied'] and hi['clamped'] and not hi['extrapolated'] and math.isclose(hi['calibrated_range_m'], 3.0, abs_tol=1e-6)
    hi_ex = calibrate_dac_range(1.8, pts, allow_extrapolation=True)
    assert hi_ex['applied'] and hi_ex['extrapolated'] and math.isclose(hi_ex['calibrated_range_m'], 4.0, abs_tol=1e-6)


def test_dac_calibration_saturation_consistent_and_nonfinite_safe():
    pts = [(1.2, 1.2), (1.4, 2.0), (1.405, 3.0)]
    for x in (1.402, 1.405, 1.45):
        res = calibrate_dac_range(x, pts, min_slope=0.02, allow_extrapolation=True)
        assert res['saturated'] is True and res['status'] == 'saturated' and res['applied'] is False
    for bad in (float('nan'), float('inf'), -float('inf'), True, None):
        r = calibrate_dac_range(bad, pts)
        assert r['status'] == 'unavailable' and r['raw_range_m'] is None and r['applied'] is False
    r_neg = calibrate_dac_range(-1.0, pts)
    assert r_neg['status'] == 'unavailable' and r_neg['raw_range_m'] == -1.0 and r_neg['applied'] is False
    u, pt, meta = apply_range_calibration(
        {'status': 'estimated', 'range_m': 1e-320}, [0., 0., 1e-320], None, None, None, None,
        validate_config({'dac_calib_points': [[1.2, 200.0], [1.4, 205.0]], 'allow_extrapolation': True}))
    assert meta['applied'] is False and all(math.isfinite(v) for v in pt)
    with pytest.raises(ValueError):
        calibrate_dac_range(1.5, pts, min_slope=float('nan'))


def test_validate_config_and_file_loading(tmp_path):
    assert validate_config(None) is None
    assert validate_config({'enabled': False, 'dac_calib_points': 'ignored'}) is None
    f = tmp_path / 'calib.json'
    f.write_text(json.dumps({'calib_points': [[1.2, 1.2], [1.3, 1.5], [1.4, 2.0]]}), encoding='utf-8')
    cfg = validate_config({'dac_calib_file': str(f), 'ground_plane_enabled': True, 'object_on_floor': True}, root=tmp_path)
    assert cfg['dac_calib_points'] == [(1.2, 1.2), (1.3, 1.5), (1.4, 2.0)]
    for bad in (
        {'dac_calib_file': str(tmp_path / 'missing.json')},
    ):
        with pytest.raises(FileNotFoundError):
            validate_config(bad)
    for bad in (
        {'dac_calib_file': ''},
        {'dac_calib_file': 123},
        {'dac_calib_points': [(1.4, 2.0), (1.3, 1.5)]},
        {'dac_calib_points': [(1.2, 2.0), (1.4, 1.5)]},
        {'dac_calib_points': [(1.2, 1.2)], 'dac_calib_file': str(f)},
        {'object_on_floor': 'yes'},
    ):
        with pytest.raises(ValueError):
            validate_config(bad)


@pytest.mark.parametrize('dist_m,bearing_deg,pitch_deg', [
    (1.0, 0.0, 0.0), (1.5, 0.0, 0.0), (2.0, 0.0, 0.0), (3.0, 0.0, 0.0),
    (5.0, 0.0, 0.0), (3.0, 15.0, 0.0), (3.0, -25.0, 0.0), (2.5, 10.0, 12.0),
])
def test_ground_plane_distance_exact_with_r1_fisheye(dist_m, bearing_deg, pitch_deg):
    pytest.importorskip('cv2')
    K, D = _r1_calib()
    T = _nominal_T(cam_height_m=1.10, pitch_down_deg=pitch_deg)
    ang = math.radians(bearing_deg)
    px = _project_floor_point(dist_m * math.cos(ang), dist_m * math.sin(ang), T, K, D)
    res = ground_plane_distance(px, K, D, T, floor_z_body_m=-0.734)
    assert res['status'] == 'estimated'
    assert abs(res['planar_range_m'] - dist_m) < 0.01
    assert abs(math.degrees(res['bearing_rad']) - bearing_deg) < 0.15


def test_ground_plane_rejects_fisheye_corner_sentinel_and_horizon():
    pytest.importorskip('cv2')
    K, D = _r1_calib()
    T = _nominal_T(cam_height_m=1.10, pitch_down_deg=0.0)
    for bad_px in ((0.0, 0.0), (0.0, 719.0), (20.0, 719.0)):
        assert ground_plane_distance(bad_px, K, D, T, floor_z_body_m=-0.734)['status'] == 'unavailable'
    res_h = ground_plane_distance((657.0, 200.0), K, D, T, floor_z_body_m=-0.734)
    assert res_h['status'] == 'unavailable' and res_h['reason'] == 'ray_above_or_near_horizon'


def test_ground_plane_with_imu_tilt_compensation():
    cv2 = pytest.importorskip('cv2')
    K, D = _r1_calib()
    T_level = _nominal_T(cam_height_m=1.10, pitch_down_deg=0.0)
    tilt = math.radians(6.0)
    r_tilt = np.array([[math.cos(tilt), 0., math.sin(tilt)], [0., 1., 0.], [-math.sin(tilt), 0., math.cos(tilt)]])
    p_body = r_tilt.T @ np.array([3.0, 0.0, -0.734])
    p_cam = T_level[:3, :3].T @ (p_body - T_level[:3, 3])
    px, _ = cv2.fisheye.projectPoints(p_cam.reshape(1, 1, 3), np.zeros(3), np.zeros(3), K, D)
    q_wxyz = [math.cos(tilt / 2.0), 0.0, math.sin(tilt / 2.0), 0.0]
    no_imu = ground_plane_distance(px.reshape(2), K, D, T_level, floor_z_body_m=-0.734)
    with_imu = ground_plane_distance(px.reshape(2), K, D, T_level, floor_z_body_m=-0.734, imu_quaternion_wxyz=q_wxyz)
    assert with_imu['status'] == 'estimated' and abs(with_imu['planar_range_m'] - 3.0) < 0.01
    assert abs(no_imu['planar_range_m'] - 3.0) > 0.40


def test_apply_range_calibration_guards_mount_and_bottom_clipping():
    pytest.importorskip('cv2')
    K, D = _r1_calib()
    T = _nominal_T(cam_height_m=1.10, pitch_down_deg=0.0)
    px = _project_floor_point(3.0, 0.0, T, K, D)
    track = {'bbox_xyxy_pixels': [px[0] - 20.0, px[1] - 100.0, px[0] + 20.0, px[1]]}
    est = {'status': 'estimated', 'range_m': 1.60}
    pt = [0.0, 0.0, 1.60]
    cfg = validate_config({
        'dac_calib_points': [[1.2, 1.2], [1.4, 2.0], [1.6, 3.0]],
        'ground_plane_enabled': True, 'object_on_floor': True, 'require_mount_verified': True,
    })
    bp_unv = {'status': 'diagnostic_proposal', 'T_body_camera': T.tolist(), 'mount_verified': False}
    u1, p1, m1 = apply_range_calibration(est, pt, bp_unv, track, K, D, cfg, object_on_floor=True, image_size_hw=(720, 1280))
    assert m1['selected_source'] == 'dac_calibrated' and math.isclose(u1['range_m'], 3.0, abs_tol=1e-6) and math.isclose(p1[2], 3.0, abs_tol=1e-6)

    bp_ver = {'status': 'diagnostic_proposal', 'T_body_camera': T.tolist(), 'mount_verified': True}
    clipped = {'bbox_xyxy_pixels': [px[0] - 20.0, 500.0, px[0] + 20.0, 719.0]}
    _, _, m_clip = apply_range_calibration(est, pt, bp_ver, clipped, K, D, cfg, object_on_floor=True, image_size_hw=(720, 1280))
    assert m_clip['selected_source'] == 'dac_calibrated' and m_clip['ground_plane']['reason'] == 'bbox_bottom_clipped'

    u2, _, m2 = apply_range_calibration(est, pt, bp_ver, track, K, D, cfg, object_on_floor=True, image_size_hw=(720, 1280))
    assert m2['selected_source'] == 'ground_plane' and abs(u2['planar_range_m'] - 3.0) < 0.01
    assert u2['range_source'] == 'ground_plane' and m2['cross_check_warning'] is False

    u3, p3, m3 = apply_range_calibration(est, pt, bp_ver, track, K, D, None, object_on_floor=True)
    assert m3['applied'] is False and u3['range_m'] == 1.60 and p3 == pt


def test_runtime_validate_config_accepts_and_rejects_range_calibration():
    import runtime
    cfg = json.loads((ROOT / 'assistant/config/approach.json').read_text())
    runtime.validate_config(cfg)
    cfg['range_calibration'] = {'enabled': True, 'dac_calib_points': [[1.2, 1.2], [1.4, 2.0]], 'ground_plane_enabled': False}
    runtime.validate_config(cfg)
    cfg['range_calibration']['dac_calib_points'] = [[1.5, 2.0], [1.2, 1.2]]
    with pytest.raises(ValueError):
        runtime.validate_config(cfg)


def test_apply_range_calibration_blocks_saturated_dac_unless_ground_plane_ok():
    pytest.importorskip('cv2')
    K, D = _r1_calib()
    T = _nominal_T(cam_height_m=1.10, pitch_down_deg=0.0)
    px = _project_floor_point(3.0, 0.0, T, K, D)
    track = {'bbox_xyxy_pixels': [px[0] - 20.0, px[1] - 100.0, px[0] + 20.0, px[1]]}
    est = {'status': 'estimated', 'range_m': 1.402}
    pt = [0.0, 0.0, 1.402]
    cfg_no_gp = validate_config({
        'dac_calib_points': [[1.2, 1.2], [1.4, 2.0], [1.405, 3.0]],
        'min_slope': 0.02,
        'ground_plane_enabled': False,
    })
    u_sat, p_sat, m_sat = apply_range_calibration(est, pt, None, track, K, D, cfg_no_gp)
    assert m_sat['applied'] is False and m_sat['rejected'] is True and m_sat['selected_source'] == 'dac_saturated'
    assert u_sat['status'] == 'unavailable' and u_sat['range_m'] is None and u_sat['raw_range_m'] == 1.402
    assert p_sat is None

    cfg_gp = validate_config({
        'dac_calib_points': [[1.2, 1.2], [1.4, 2.0], [1.405, 3.0]],
        'min_slope': 0.02,
        'ground_plane_enabled': True,
        'object_on_floor': True,
        'require_mount_verified': True,
    })
    bp_ver = {'status': 'diagnostic_proposal', 'T_body_camera': T.tolist(), 'mount_verified': True}
    u_gp, p_gp, m_gp = apply_range_calibration(est, pt, bp_ver, track, K, D, cfg_gp, object_on_floor=True, image_size_hw=(720, 1280))
    assert m_gp['selected_source'] == 'ground_plane' and u_gp['status'] == 'estimated'
    assert p_gp is not None and 'cross_check_diff_m' not in m_gp
