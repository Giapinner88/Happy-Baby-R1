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


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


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
        raw_path = Path(str(cfg['dac_calib_file']))
        resolved = raw_path if (raw_path.is_absolute() or root is None) else (Path(root) / raw_path)
        if not resolved.is_file():
            if root is not None:
                raise FileNotFoundError('dac_calib_file not found: ' + str(resolved))
            out['dac_calib_file'] = str(raw_path)
        else:
            payload = json.loads(resolved.read_text())
            pts_src = payload.get('calib_points') if isinstance(payload, dict) else payload
            out['dac_calib_points'] = _normalize_points(pts_src)
            out['dac_calib_file'] = str(cfg['dac_calib_file'])
    else:
        out['dac_calib_points'] = None

    min_slope = cfg.get('min_slope', DEFAULT_MIN_SLOPE)
    if not _finite(min_slope) or float(min_slope) <= 0.0:
        raise ValueError('invalid range_calibration.min_slope')
    out['min_slope'] = float(min_slope)

    allow_extrap = cfg.get('allow_extrapolation', False)
    if type(allow_extrap) is not bool:
        raise ValueError('range_calibration.allow_extrapolation must be boolean')
    out['allow_extrapolation'] = allow_extrap

    gp_enabled = cfg.get('ground_plane_enabled', False)
    if type(gp_enabled) is not bool:
        raise ValueError('range_calibration.ground_plane_enabled must be boolean')
    out['ground_plane_enabled'] = gp_enabled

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

    require_mv = cfg.get('require_mount_verified', True)
    if type(require_mv) is not bool:
        raise ValueError('range_calibration.require_mount_verified must be boolean')
    out['require_mount_verified'] = require_mv

    obj_floor = cfg.get('object_on_floor', False)
    if type(obj_floor) is not bool:
        raise ValueError('range_calibration.object_on_floor must be boolean')
    out['object_on_floor'] = obj_floor
    return out


def calibrate_dac_range(
    raw_m: Optional[float],
    points: Optional[Sequence[Sequence[Any]]],
    *,
    min_slope: float = DEFAULT_MIN_SLOPE,
    allow_extrapolation: bool = False,
) -> Dict[str, Any]:
    """Map raw DAC range (m) to calibrated true range (m) via piecewise linear table."""
    if raw_m is None or not _finite(raw_m) or float(raw_m) <= 0.0:
        return {
            'status': 'unavailable',
            'applied': False,
            'raw_range_m': raw_m,
            'calibrated_range_m': None,
            'extrapolated': False,
            'saturated': False,
        }
    x = float(raw_m)
    if not points:
        return {
            'status': 'passthrough',
            'applied': False,
            'raw_range_m': x,
            'calibrated_range_m': x,
            'extrapolated': False,
            'saturated': False,
        }
    pts = _normalize_points(points)
    extrapolated = False
    if x <= pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
        extrapolated = x < x0
        if allow_extrapolation or x == x0:
            y = y0 + (x - x0) * (y1 - y0) / (x1 - x0)
        else:
            # Below lowest measured point: preserve local scale ratio safely.
            y = x * (y0 / x0)
        slope = (x1 - x0) / max(y1 - y0, 1e-9)
    elif x >= pts[-1][0]:
        (x0, y0), (x1, y1) = pts[-2], pts[-1]
        extrapolated = x > x1
        slope = (x1 - x0) / max(y1 - y0, 1e-9)
        if allow_extrapolation or x == x1:
            if slope < min_slope:
                return {
                    'status': 'saturated',
                    'applied': False,
                    'raw_range_m': x,
                    'calibrated_range_m': y1,
                    'extrapolated': extrapolated,
                    'saturated': True,
                    'local_slope_dac_per_true': slope,
                }
            y = y1 + (x - x1) * (y1 - y0) / (x1 - x0)
        else:
            y = y1
    else:
        y = x
        slope = 1.0
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= x <= x1:
                slope = (x1 - x0) / max(y1 - y0, 1e-9)
                y = y0 + (x - x0) * (y1 - y0) / (x1 - x0)
                break
    saturated = slope < min_slope
    if y <= 0.0 or not math.isfinite(y):
        return {
            'status': 'invalid',
            'applied': False,
            'raw_range_m': x,
            'calibrated_range_m': None,
            'extrapolated': extrapolated,
            'saturated': saturated,
        }
    return {
        'status': 'saturated' if saturated else 'calibrated',
        'applied': True,
        'raw_range_m': x,
        'calibrated_range_m': float(y),
        'extrapolated': extrapolated,
        'saturated': saturated,
        'local_slope_dac_per_true': float(slope),
    }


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
    """Keep only pitch/roll tilt relative to gravity (yaw=0)."""
    import numpy as np

    yaw = math.atan2(float(rot_world_body[1, 0]), float(rot_world_body[0, 0]))
    cy, sy = math.cos(-yaw), math.sin(-yaw)
    rz = np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    return rz @ rot_world_body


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
    """Intersect a fisheye-undistorted bottom-contact pixel ray with the floor plane.

    Returns a dict with status='estimated' (or 'unavailable' + reason), planar_range_m,
    range_m (3D from camera origin), bearing_rad, and point_body_m in the pelvis frame.
    """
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
        if T.shape != (4, 4) or not np.isfinite(T).all():
            raise ValueError('invalid T_body_camera')
        if not _finite(floor_z_body_m) or not _finite(max_range_m) or max_range_m <= 0:
            raise ValueError('invalid floor/range limits')

        und = cv2.fisheye.undistortPoints(px.reshape(1, 1, 2), K, D.reshape(4, 1)).reshape(2)
        ray_cam = np.array([und[0], und[1], 1.0], dtype=np.float64)
        ray_cam /= np.linalg.norm(ray_cam)

        origin_body = T[:3, 3].copy()
        ray_body = T[:3, :3] @ ray_cam
        ray_body /= np.linalg.norm(ray_body)

        if imu_quaternion_wxyz is not None:
            r_tilt = _strip_yaw(_quat_wxyz_to_rot(imu_quaternion_wxyz))
            origin_eval = r_tilt @ origin_body
            ray_eval = r_tilt @ ray_body
        else:
            r_tilt = np.eye(3, dtype=np.float64)
            origin_eval = origin_body
            ray_eval = ray_body

        if ray_eval[2] >= -float(min_down_component):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'ray_above_or_near_horizon'}
        height = float(origin_eval[2] - float(floor_z_body_m))
        if height <= 0.05:
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'camera_not_above_floor'}

        t = -height / float(ray_eval[2])
        if not math.isfinite(t) or t <= 0.05 or t > float(max_range_m):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'range_out_of_bounds'}

        hit_eval = origin_eval + t * ray_eval
        planar_range = float(math.hypot(hit_eval[0], hit_eval[1]))
        if planar_range > float(max_range_m):
            return {'status': 'unavailable', 'source': 'ground_plane', 'reason': 'planar_range_out_of_bounds'}
        bearing = float(math.atan2(hit_eval[1], hit_eval[0]))
        hit_body = r_tilt.T @ hit_eval
        return {
            'status': 'estimated',
            'source': 'ground_plane',
            'range_m': float(t),
            'planar_range_m': planar_range,
            'bearing_rad': bearing,
            'point_body_m': hit_body.tolist(),
            'point_camera_optical_m': (ray_cam * t).tolist(),
        }
    except (ValueError, TypeError) as exc:
        return {'status': 'unavailable', 'source': 'ground_plane', 'reason': str(exc)}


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
) -> Tuple[Dict[str, Any], Optional[List[float]], Dict[str, Any]]:
    """Apply optional DAC calibration and ground-plane estimation for one observation.

    Returns (updated_estimate, updated_point_cam, diagnostic_metadata).
    """
    if not cfg:
        return estimate, list(point_cam) if point_cam is not None else None, {'applied': False, 'selected_source': 'dac_raw'}

    updated = dict(estimate)
    new_point = list(point_cam) if point_cam is not None else None
    meta: Dict[str, Any] = {'applied': False, 'selected_source': 'dac_raw'}

    raw_m = estimate.get('range_m')
    cal = calibrate_dac_range(
        raw_m,
        cfg.get('dac_calib_points'),
        min_slope=cfg.get('min_slope', DEFAULT_MIN_SLOPE),
        allow_extrapolation=cfg.get('allow_extrapolation', False),
    )
    meta['dac_calibration'] = cal

    dac_range_m = cal.get('calibrated_range_m') if cal.get('applied') else raw_m
    if cal.get('applied') and raw_m and raw_m > 0 and dac_range_m is not None:
        scale = float(dac_range_m) / float(raw_m)
        updated['raw_range_m'] = float(raw_m)
        updated['range_m'] = float(dac_range_m)
        if new_point is not None:
            new_point = [float(v) * scale for v in new_point]
        meta['applied'] = True
        meta['selected_source'] = 'dac_calibrated'

    gp_enabled = bool(cfg.get('ground_plane_enabled', False))
    mount_ok = True
    if cfg.get('require_mount_verified', True):
        mount_ok = bool((body_proposal or {}).get('mount_verified', False))
    bbox = (track or {}).get('bbox_xyxy_pixels')
    T_bc = (body_proposal or {}).get('T_body_camera')
    if gp_enabled and object_on_floor and mount_ok and bbox and len(bbox) == 4 and T_bc is not None:
        x0, _, x1, y1 = bbox
        gp = ground_plane_distance(
            (0.5 * (float(x0) + float(x1)), float(y1)),
            camera_matrix,
            dist_coeffs,
            T_bc,
            floor_z_body_m=cfg.get('floor_z_body_m', DEFAULT_FLOOR_Z_BODY_M),
            imu_quaternion_wxyz=(body_proposal or {}).get('imu_quaternion_wxyz'),
            min_down_component=cfg.get('min_down_component', DEFAULT_MIN_DOWN_COMPONENT),
            max_range_m=cfg.get('max_ground_range_m', DEFAULT_MAX_GROUND_RANGE_M),
        )
        meta['ground_plane'] = gp
        if gp.get('status') == 'estimated':
            if dac_range_m is not None and _finite(dac_range_m):
                diff = abs(float(gp['planar_range_m']) - float(dac_range_m))
                meta['cross_check_diff_m'] = diff
                meta['cross_check_warning'] = diff > float(cfg.get('cross_check_max_diff_m', DEFAULT_CROSS_CHECK_DIFF_M))
            updated['raw_range_m'] = raw_m
            updated['range_m'] = float(gp['planar_range_m'])
            updated['status'] = 'estimated'
            new_point = list(gp['point_camera_optical_m'])
            meta['applied'] = True
            meta['selected_source'] = 'ground_plane'
    return updated, new_point, meta
