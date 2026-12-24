"""Optional monocular range calibration (DAC table) and fisheye ground-plane range.

Disabled by default (config=None leaves runtime behavior unchanged).
Compatible with Python 3.8+ on Jetson Orin NX. Never invents calibration data:
real (dac_m, true_m) points must come from tape-measured captures on the robot.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


DEFAULT_MIN_SLOPE = 0.02
DEFAULT_FLOOR_Z_BODY_M = -0.734  # nominal pelvis_link height in R1 stand keyframe
DEFAULT_MAX_GROUND_RANGE_M = 12.0
DEFAULT_MIN_DOWN_COMPONENT = 0.02
DEFAULT_CROSS_CHECK_DIFF_M = 0.50
DEFAULT_MAX_UNDISTORT_NORM = 10.0  # rejects OpenCV fisheye failure sentinel [-1e6, -1e6]
DEFAULT_MAX_REPROJ_ERR_PX = 2.0


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _safe_float(value: Any) -> Optional[float]:
    return float(value) if _finite(value) else None


def _normalize_points(raw_points: Sequence[Sequence[Any]]) -> List[Tuple[float, float]]:
    if not isinstance(raw_points, (list, tuple)) or len(raw_points) < 2:
        raise ValueError('dac_calib_points requires at least 2 [dac_m, true_m] pairs')
    pts: List[Tuple[float, float]] = []
    for pair in raw_points:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not (_finite(pair[0]) and _finite(pair[1])):
            raise ValueError('invalid dac_calib_points entry')
        x, y = float(pair[0]), float(pair[1])
        if x <= 0.0 or y <= 0.0:
            raise ValueError('dac_calib_points values must be strictly positive')
        pts.append((x, y))
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x1 <= x0:
            raise ValueError('dac_calib_points dac_m must be strictly increasing')
        if y1 < y0:
            raise ValueError('dac_calib_points true_m must be non-decreasing')
    return pts


def _segment_slope(x0: float, y0: float, x1: float, y1: float) -> Optional[float]:
    dy = y1 - y0
    if dy <= 1e-9:
        return None
    slope = (x1 - x0) / dy
    return float(slope) if math.isfinite(slope) else None


def validate_config(cfg: Optional[Dict[str, Any]], root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Validate optional range_calibration config. Returns None when disabled."""
    if cfg is None:
        return None
    if not isinstance(cfg, dict):
        raise ValueError('range_calibration must be a dict')
    enabled = cfg.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('range_calibration.enabled must be boolean')
    if not enabled:
        return None

    out: Dict[str, Any] = {'enabled': True}
    if cfg.get('dac_calib_points') is not None and cfg.get('dac_calib_file') is not None:
        raise ValueError('specify only one of dac_calib_points or dac_calib_file')
    if cfg.get('dac_calib_points') is not None:
        out['dac_calib_points'] = _normalize_points(cfg['dac_calib_points'])
    elif cfg.get('dac_calib_file') is not None:
        raw_file = cfg['dac_calib_file']
        if not isinstance(raw_file, str) or not raw_file.strip():
            raise ValueError('range_calibration.dac_calib_file must be a non-empty string')
        raw_path = Path(raw_file)
        resolved = raw_path if (raw_path.is_absolute() or root is None) else (Path(root) / raw_path)
        if not resolved.is_file():
            raise FileNotFoundError('dac_calib_file not found: ' + str(resolved))
        payload = json.loads(resolved.read_text(encoding='utf-8'))
        pts_src = payload.get('calib_points') if isinstance(payload, dict) else payload
        out['dac_calib_points'] = _normalize_points(pts_src)
        out['dac_calib_file'] = raw_file
    else:
        out['dac_calib_points'] = None

    min_slope = cfg.get('min_slope', DEFAULT_MIN_SLOPE)
    if not _finite(min_slope) or float(min_slope) <= 0.0:
        raise ValueError('invalid range_calibration.min_slope')
    out['min_slope'] = float(min_slope)

    for key, default in (
        ('allow_extrapolation', False),
        ('ground_plane_enabled', False),
        ('require_mount_verified', True),
        ('object_on_floor', False),
    ):
        val = cfg.get(key, default)
        if type(val) is not bool:
            raise ValueError('range_calibration.%s must be boolean' % key)
        out[key] = val

    floor_z = cfg.get('floor_z_body_m', DEFAULT_FLOOR_Z_BODY_M)
    if not _finite(floor_z) or not (-2.5 <= float(floor_z) <= -0.1):
        raise ValueError('invalid range_calibration.floor_z_body_m')
    out['floor_z_body_m'] = float(floor_z)

    max_gp = cfg.get('max_ground_range_m', DEFAULT_MAX_GROUND_RANGE_M)
    if not _finite(max_gp) or float(max_gp) <= 0.5:
        raise ValueError('invalid range_calibration.max_ground_range_m')
    out['max_ground_range_m'] = float(max_gp)

    min_down = cfg.get('min_down_component', DEFAULT_MIN_DOWN_COMPONENT)
    if not _finite(min_down) or not (0.0 < float(min_down) < 1.0):
        raise ValueError('invalid range_calibration.min_down_component')
    out['min_down_component'] = float(min_down)

    cc_diff = cfg.get('cross_check_max_diff_m', DEFAULT_CROSS_CHECK_DIFF_M)
    if not _finite(cc_diff) or float(cc_diff) <= 0.0:
        raise ValueError('invalid range_calibration.cross_check_max_diff_m')
    out['cross_check_max_diff_m'] = float(cc_diff)
    return out


def calibrate_dac_range(
    raw_m: Optional[float],
    points: Optional[Sequence[Sequence[Any]]],
    *,
    min_slope: float = DEFAULT_MIN_SLOPE,
    allow_extrapolation: bool = False,
) -> Dict[str, Any]:
    """Map raw DAC range (m) to calibrated true range (m) via piecewise linear table.

    Consistent saturation policy: whenever local d(dac)/d(true) < min_slope,
    status='saturated' and applied=False so noise-amplified readings never drive motion.
    """
    if not _finite(min_slope) or float(min_slope) <= 0.0:
        raise ValueError('invalid min_slope')
    min_slope_f = float(min_slope)
    safe_raw = _safe_float(raw_m)
    if safe_raw is None or safe_raw <= 0.0:
        return {'status': 'unavailable', 'applied': False, 'raw_range_m': safe_raw,
                'calibrated_range_m': None, 'extrapolated': False, 'saturated': False}
    x = safe_raw
    if not points:
        return {'status': 'passthrough', 'applied': False, 'raw_range_m': x,
                'calibrated_range_m': x, 'extrapolated': False, 'saturated': False}
    pts = _normalize_points(points)
    extrapolated = False
    clamped = False
    slope: Optional[float] = 1.0

    if x < pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
        if allow_extrapolation:
            extrapolated = True
            slope = _segment_slope(x0, y0, x1, y1)
            y = y0 + (x - x0) * (y1 - y0) / (x1 - x0)
        else:
            clamped = True
            slope = x0 / y0
            y = x * (y0 / x0)
    elif x > pts[-1][0]:
        (x0, y0), (x1, y1) = pts[-2], pts[-1]
        if allow_extrapolation:
            extrapolated = True
            slope = _segment_slope(x0, y0, x1, y1)
            y = y1 + (x - x1) * (y1 - y0) / (x1 - x0)
        else:
            clamped = True
            slope = None
            y = y1
    else:
        y = x
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= x <= x1:
                slope = _segment_slope(x0, y0, x1, y1)
                y = y0 + (x - x0) * (y1 - y0) / (x1 - x0)
                break

    if slope is not None and slope < min_slope_f:
        return {'status': 'saturated', 'applied': False, 'raw_range_m': x, 'calibrated_range_m': None,
                'extrapolated': extrapolated, 'clamped': clamped, 'saturated': True, 'local_slope_dac_per_true': slope}
    if not math.isfinite(y) or y <= 0.0:
        return {'status': 'invalid', 'applied': False, 'raw_range_m': x, 'calibrated_range_m': None,
                'extrapolated': extrapolated, 'clamped': clamped, 'saturated': False}
    out: Dict[str, Any] = {'status': 'calibrated', 'applied': True, 'raw_range_m': x,
                           'calibrated_range_m': float(y), 'extrapolated': extrapolated, 'clamped': clamped, 'saturated': False}
    if slope is not None:
        out['local_slope_dac_per_true'] = slope
    return out


def _quat_wxyz_to_rot(q_wxyz: Sequence[float]):
    import numpy as np
    q = np.asarray(q_wxyz, dtype=np.float64)
    if q.shape != (4,) or not np.isfinite(q).all():
        raise ValueError('invalid quaternion')
    n = float(np.linalg.norm(q))
    if not (0.95 <= n <= 1.05):
        raise ValueError('unnormalized quaternion')
    w, x, y, z = q / n
    return np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)],
        [2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)],
        [2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)],
    ], dtype=np.float64)


def _strip_yaw(rot_world_body):
    import numpy as np
    yaw = math.atan2(float(rot_world_body[1, 0]), float(rot_world_body[0, 0]))
    cy, sy = math.cos(-yaw), math.sin(-yaw)
    return np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64) @ rot_world_body


def ground_plane_distance(
    bottom_center_xy: Sequence[float],
    camera_matrix,
    dist_coeffs,
    T_body_camera,
    floor_z_body_m: float = DEFAULT_FLOOR_Z_BODY_M,
    *,
    imu_quaternion_wxyz: Optional[Sequence[float]] = None,
    min_down_component: float = DEFAULT_MIN_DOWN_COMPONENT,
    max_range_m: float = DEFAULT_MAX_GROUND_RANGE_M,
) -> Dict[str, Any]:
    """Intersect a fisheye-undistorted bottom-contact pixel ray with the floor plane."""
    import cv2
    import numpy as np
    try:
        px = np.asarray(bottom_center_xy, dtype=np.float64)
        K = np.asarray(camera_matrix, dtype=np.float64)
        D = np.asarray(dist_coeffs, dtype=np.float64)
        T = np.asarray(T_body_camera, dtype=np.float64)
        if px.shape != (2,) or not np.isfinite(px).all():
            raise ValueError('invalid pixel point')
        if K.shape != (3, 3) or D.size != 4 or not np.isfinite(K).all() or not np.isfinite(D).all():
            raise ValueError('invalid fisheye calibration')
        if float(K[0, 0]) <= 0.0 or float(K[1, 1]) <= 0.0:
            raise ValueError('invalid focal lengths')
        if T.shape != (4, 4) or not np.isfinite(T).all():
            raise ValueError('invalid T_body_camera')
        if not _finite(floor_z_body_m) or not _finite(max_range_m) or max_range_m <= 0:
            raise ValueError('invalid floor/range limits')

        und = cv2.fisheye.undistortPoints(px.reshape(1, 1, 2), K, D.reshape(4, 1)).reshape(2)
        if not np.isfinite(und).all() or float(np.max(np.abs(und))) > DEFAULT_MAX_UNDISTORT_NORM:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'undistort_out_of_bounds'}
        reproj, _ = cv2.fisheye.projectPoints(
            np.array([[[float(und[0]), float(und[1]), 1.0]]], dtype=np.float64),
            np.zeros(3), np.zeros(3), K, D.reshape(4, 1),
        )
        if not np.isfinite(reproj).all() or float(np.linalg.norm(reproj.reshape(2) - px)) > DEFAULT_MAX_REPROJ_ERR_PX:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'undistort_reprojection_failed'}

        ray_cam = np.array([und[0], und[1], 1.0], dtype=np.float64)
        ray_cam_norm = float(np.linalg.norm(ray_cam))
        if not math.isfinite(ray_cam_norm) or ray_cam_norm < 1e-6:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'invalid_optical_ray'}
        ray_cam /= ray_cam_norm
        origin_body = T[:3, 3].copy()
        ray_body = T[:3, :3] @ ray_cam
        ray_body_norm = float(np.linalg.norm(ray_body))
        if not math.isfinite(ray_body_norm) or ray_body_norm < 1e-6:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'invalid_body_ray'}
        ray_body /= ray_body_norm

        if imu_quaternion_wxyz is not None:
            r_tilt = _strip_yaw(_quat_wxyz_to_rot(imu_quaternion_wxyz))
            origin_eval, ray_eval = r_tilt @ origin_body, r_tilt @ ray_body
        else:
            r_tilt = np.eye(3, dtype=np.float64)
            origin_eval, ray_eval = origin_body, ray_body

        if not np.isfinite(ray_eval).all() or not np.isfinite(origin_eval).all():
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'nonfinite_ray'}
        if float(ray_eval[2]) >= -float(min_down_component):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'ray_above_or_near_horizon'}
        height = float(origin_eval[2] - float(floor_z_body_m))
        if height <= 0.05:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'camera_not_above_floor'}
        t = -height / float(ray_eval[2])
        if not math.isfinite(t) or t <= 0.05 or t > float(max_range_m):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'range_out_of_bounds'}
        hit_eval = origin_eval + t * ray_eval
        planar_range = float(math.hypot(hit_eval[0], hit_eval[1]))
        if not math.isfinite(planar_range) or planar_range <= 0.0 or planar_range > float(max_range_m):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'planar_range_out_of_bounds'}
        bearing = float(math.atan2(hit_eval[1], hit_eval[0]))
        hit_body = r_tilt.T @ hit_eval
        return {
            'status': 'estimated', 'source': 'ground_plane', 'range_m': float(t),
            'planar_range_m': planar_range, 'bearing_rad': bearing,
            'point_body_m': [float(v) for v in hit_body.tolist()],
            'point_camera_optical_m': [float(v) for v in (ray_cam * t).tolist()],
        }
    except (ValueError, TypeError, cv2.error) as exc:
        return {'status': 'unavailable', 'source': 'ground_plane', 'reason': str(exc)}


def aim_at_object_center(body_proposal, bbox_xyxy, camera_matrix, dist_coeffs):
    """Raise a floor-contact body point to the height of the box centre, for pointing.

    x and y, which decide the walk, stay those of the floor contact; only z changes. The object is taken as upright
    above its contact point. On any doubt the proposal is returned unchanged (the arm then aims at the contact point).
    """
    import cv2
    import numpy as np
    try:
        contact = np.asarray(body_proposal['estimated_point_body_m'], dtype=np.float64)
        T = np.asarray(body_proposal['T_body_camera'], dtype=np.float64)
        x0, y0, x1, y1 = (float(v) for v in bbox_xyxy)
        px = np.array([[[0.5 * (x0 + x1), 0.5 * (y0 + y1)]]], dtype=np.float64)
        und = cv2.fisheye.undistortPoints(px, np.asarray(camera_matrix, dtype=np.float64),
                                          np.asarray(dist_coeffs, dtype=np.float64).reshape(4, 1)).reshape(2)
        if contact.shape != (3,) or not np.isfinite(contact).all() or not np.isfinite(und).all() \
                or float(np.max(np.abs(und))) > DEFAULT_MAX_UNDISTORT_NORM:
            return body_proposal
        ray = T[:3, :3] @ np.array([und[0], und[1], 1.0])
        scale = float(np.hypot(*(contact[:2] - T[:2, 3]))) / float(np.hypot(*ray[:2]))
        height = float(T[2, 3] + scale * ray[2])
        if not math.isfinite(height) or height < float(contact[2]):
            return body_proposal
    except (KeyError, TypeError, ValueError, ZeroDivisionError, cv2.error):
        return body_proposal
    point = [float(contact[0]), float(contact[1]), height]
    return dict(body_proposal, estimated_point_body_m=point, floor_contact_body_m=contact.tolist(),
                body_range_m=float(np.linalg.norm(point)))


def apply_range_calibration(
    estimate: Dict[str, Any],
    point_cam: Optional[Sequence[float]],
    body_proposal: Optional[Dict[str, Any]],
    track: Optional[Dict[str, Any]],
    camera_matrix,
    dist_coeffs,
    cfg: Optional[Dict[str, Any]],
    *,
    object_on_floor: bool = False,
    image_size_hw: Optional[Tuple[int, int]] = None,
) -> Tuple[Dict[str, Any], Optional[List[float]], Dict[str, Any]]:
    """Apply optional DAC calibration and ground-plane estimation for one observation."""
    if not cfg:
        return estimate, list(point_cam) if point_cam is not None else None, {'applied': False, 'selected_source': 'dac_raw'}

    updated = dict(estimate)
    new_point = list(point_cam) if point_cam is not None else None
    meta: Dict[str, Any] = {'applied': False, 'selected_source': 'dac_raw'}
    raw_m = _safe_float(estimate.get('range_m'))
    cal = calibrate_dac_range(raw_m, cfg.get('dac_calib_points'),
                              min_slope=cfg.get('min_slope', DEFAULT_MIN_SLOPE),
                              allow_extrapolation=cfg.get('allow_extrapolation', False))
    meta['dac_calibration'] = cal

    dac_rejected = cal.get('status') in ('saturated', 'invalid')
    dac_range_m: Optional[float] = cal.get('calibrated_range_m') if cal.get('applied') else (None if dac_rejected else raw_m)
    if dac_rejected:
        updated['raw_range_m'] = raw_m
        updated['range_m'] = None
        updated['status'] = 'unavailable'
        updated['range_source'] = 'dac_' + str(cal['status'])
        new_point = None
        meta['applied'] = False
        meta['rejected'] = True
        meta['selected_source'] = 'dac_' + str(cal['status'])
    elif cal.get('applied') and raw_m is not None and raw_m > 0.0 and dac_range_m is not None:
        scale = float(dac_range_m) / float(raw_m)
        if math.isfinite(scale) and scale > 0.0:
            scaled_point = None
            if new_point is not None:
                cand = [float(v) * scale for v in new_point]
                if all(math.isfinite(v) for v in cand):
                    scaled_point = cand
            if new_point is None or scaled_point is not None:
                updated['raw_range_m'] = raw_m
                updated['range_m'] = float(dac_range_m)
                updated['range_source'] = 'dac_calibrated'
                new_point = scaled_point
                meta['applied'] = True
                meta['selected_source'] = 'dac_calibrated'

    gp_enabled = bool(cfg.get('ground_plane_enabled', False))
    bp_status = (body_proposal or {}).get('status')
    mount_ok = bp_status in ('diagnostic_proposal', 'diagnostic_pose')
    if mount_ok and cfg.get('require_mount_verified', True):
        mount_ok = bool((body_proposal or {}).get('mount_verified', False))
    bbox = (track or {}).get('bbox_xyxy_pixels')
    T_bc = (body_proposal or {}).get('T_body_camera')
    if gp_enabled and object_on_floor and mount_ok and bbox and len(bbox) == 4 and T_bc is not None:
        x0, _, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
        bx = 0.5 * (x0 + x1)
        clipped = False
        if image_size_hw is not None:
            ih, iw = int(image_size_hw[0]), int(image_size_hw[1])
            clipped = y1 >= ih - 2 or y1 < 0 or bx < 0 or bx >= iw
        if clipped:
            meta['ground_plane'] = {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'bbox_bottom_clipped'}
        else:
            gp = ground_plane_distance(
                (bx, y1), camera_matrix, dist_coeffs, T_bc,
                floor_z_body_m=cfg.get('floor_z_body_m', DEFAULT_FLOOR_Z_BODY_M),
                imu_quaternion_wxyz=(body_proposal or {}).get('imu_quaternion_wxyz'),
                min_down_component=cfg.get('min_down_component', DEFAULT_MIN_DOWN_COMPONENT),
                max_range_m=cfg.get('max_ground_range_m', DEFAULT_MAX_GROUND_RANGE_M),
            )
            meta['ground_plane'] = gp
            if gp.get('status') == 'estimated':
                if dac_range_m is not None and _finite(dac_range_m):
                    diff = abs(float(gp['range_m']) - float(dac_range_m))
                    meta['cross_check_diff_m'] = diff
                    meta['cross_check_warning'] = diff > float(cfg.get('cross_check_max_diff_m', DEFAULT_CROSS_CHECK_DIFF_M))
                updated['raw_range_m'] = raw_m
                updated['range_m'] = float(gp['range_m'])
                updated['planar_range_m'] = float(gp['planar_range_m'])
                updated['range_source'] = 'ground_plane'
                updated['status'] = 'estimated'
                new_point = list(gp['point_camera_optical_m'])
                meta['applied'] = True
                meta['selected_source'] = 'ground_plane'
    return updated, new_point, meta
