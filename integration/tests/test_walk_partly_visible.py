"""Coming closer, a tall object no longer fits in the picture: the walk goes on with the part that is still visible."""
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'assistant/app'))
from ai_modules.vision.feature_target import FeatureTarget  # noqa: E402
from ai_modules.vision.camera_frames import CameraFrames  # noqa: E402

CONFIG = {'target_id': 't', 'min_features': 8, 'max_features': 100, 'feature_quality': .01, 'feature_distance_px': 3.,
          'lk_window_px': 21, 'lk_levels': 3, 'max_fb_error_px': 1.5, 'ransac_error_px': 3., 'min_inlier_ratio': .7,
          'min_template_score': .65, 'scale_min': .8, 'scale_max': 1.25, 'max_step_px': 60., 'depth_inset_fraction': .2,
          'max_age_s': .3, 'max_gap_s': 1., 'recovery_max_frames': 3, 'recovery_max_s': .6, 'recover_geometry': True,
          'template_refresh_score': .9, 'seed_floor_score': .3}
SCENE = cv2.GaussianBlur(np.random.default_rng(3).integers(0, 255, (720, 1280, 3), np.uint8), (0, 0), 3)
SCENE = cv2.normalize(SCENE, None, 0, 255, cv2.NORM_MINMAX)


def frame(dx=0., dy=0., scale=1., centre=(640, 200)):
    m = np.float32([[scale, 0, centre[0] * (1 - scale) + dx], [0, scale, centre[1] * (1 - scale) + dy]])
    return cv2.warpAffine(SCENE, m, (1280, 720), borderMode=cv2.BORDER_REFLECT)


def follow(box, frames):
    tracker, out = FeatureTarget(CONFIG, frame(), box), []
    for k, image in enumerate(frames, 1):
        out.append(tracker.observe(image, k * .2, k * .2 + .05)[0])
    return out


def test_a_box_at_the_top_edge_may_leave_the_picture_by_some_pixels():
    out = follow((600, 0, 670, 400), [frame(dy=-d) for d in (1, 5, 15, 30)])
    assert [r['status'] for r in out] == ['tracked'] * 4
    x0, y0, x1, y1 = out[-1]['bbox_xyxy_pixels']
    assert y0 == 0 and abs(y1 - 370) <= 3 and .9 < out[-1]['visible_fraction'] < .95


def test_a_door_that_grows_out_of_the_picture_is_followed_and_keeps_its_foot():
    scales = [1.04 ** k for k in range(1, 12)]
    out = follow((560, 0, 720, 420), [frame(scale=s) for s in scales])
    assert all(r['status'] == 'tracked' for r in out)
    assert abs(out[-1]['bbox_xyxy_pixels'][3] - (200 + 220 * scales[-1])) <= 6
    assert out[-1]['visible_fraction'] == pytest.approx(.833, abs=.02)


def test_an_object_that_leaves_sideways_is_lost_in_the_end():
    out = follow((1100, 200, 1200, 400), [frame(dx=20 * k) for k in range(1, 10)])
    assert out[0]['status'] == 'tracked'
    assert out[-1]['status'] != 'tracked'


def test_another_picture_is_still_refused():
    other = cv2.flip(SCENE, 0)
    assert follow((600, 0, 670, 400), [other])[0]['status'] != 'tracked'


@pytest.mark.parametrize('speeds,ok', [({'waist_yaw_joint': .4, 'waist_roll_joint': -.4}, True),
                                       ({'waist_yaw_joint': 1.2}, False), ({'head_pitch_joint': .4}, False)])
def test_the_waist_may_swing_with_the_steps_but_the_neck_must_be_still(speeds, ok):
    import json
    config = json.loads((ROOT / 'assistant/config/approach.json').read_text(encoding='utf-8'))
    body = CameraFrames(config['body'], ROOT / 'assistant/app')
    joints = [j.name for j in body.joints]
    state = {'received_monotonic_s': 1.01, 'q_rad': dict.fromkeys(joints, 0.), 'imu_quaternion_wxyz': [1., 0., 0., 0.],
             'dq_rad_s': {**dict.fromkeys(joints, 0.), **speeds}}
    sync = {'rpc_start_monotonic_s': 1., 'rpc_end_monotonic_s': 1.02, 'state_near_rpc_midpoint_proxy': state,
            'state_before_rpc': dict(state, received_monotonic_s=.999), 'state_after_rpc': dict(state, received_monotonic_s=1.021)}
    assert (body.project([0., 0., 2.], sync)['status'] == 'diagnostic_proposal') is ok
