"""The walk to a located object is one leg: what the camera loses for a moment while the robot steps does not stop it."""
import json
import math
from pathlib import Path
import sys

import pytest

BASE = Path(__file__).resolve().parents[2] / "assistant"
sys.path.insert(0, str(BASE / "app"))
from ai_modules.navigation import rolling_approach as ra  # noqa: E402

CONFIG = json.loads((BASE / "config/approach.json").read_text())
PERIOD_S, DELAY_S, TICK_S = 1 / 5.3, .17, .05   # as measured on the robot


def walk(distance, frame, limit_s=60., sway=0., creep=0.):
    """The real planner against an ideal robot. frame(n, d) -> 'ok', 'no_pose', 'recovering' or 'lost' for frame n of the walk.
    sway: how far the measured bearing swings with the steps, rad. creep: the robot steps forward this fast while it turns on the spot."""
    planner = ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"])
    now, walked, ack, taken, due, n, log = 100., 0., None, 100.03, [], 0, []
    while now < 100. + limit_s:
        now += TICK_S
        last = ack or {"vx_mps": 0., "wz_radps": 0.}
        walked += (max(last["vx_mps"], creep) if last["vx_mps"] or last["wz_radps"] else 0.) * TICK_S
        while taken <= now:
            moving = bool(log) and log[-1]["phase"] == "ADVANCE"
            n = n + 1 if moving else 0
            due.append((taken, distance - walked, frame(n, distance - walked) if moving else "ok"))
            taken += PERIOD_S
        event = None
        if due and due[0][0] + DELAY_S <= now:
            stamp, d, kind = due.pop(0)
            b = sway * math.sin(2 * math.pi * 1.4 * stamp) if log and log[-1]["phase"] == "ADVANCE" else 0.
            track = {"status": kind if kind in ("recovering", "lost") else "tracked", "target_id": "t"}
            if kind in ("recovering", "lost"):
                track["reason"] = "geometry_gate"
            event = {"local_requested_monotonic_s": stamp, "capture": {"ok": True}, "tracker": track,
                     "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": d},
                     "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                             "estimated_point_body_m": [d * math.cos(b), d * math.sin(b), 0.]} if kind == "ok" else None}
        status = planner.update(event, now, camera_capture_s=taken - PERIOD_S, worker_progress_s=now - .01, ack=ack)
        log.append(dict(status, now=now, distance=distance - walked))
        if status["state"] in ("DONE", "ABORTED"):
            return log
        if status["send"]:
            ack = dict(status["proposal"], received_monotonic_s=now + .002)
    raise AssertionError("no end")


def stops(log):
    return [b["stop_reason"] for a, b in zip(log, log[1:]) if a["phase"] == "ADVANCE" != b["phase"]]


@pytest.mark.parametrize("distance", [1.5, 2.2, 3.])
@pytest.mark.parametrize("kind", ["recovering", "no_pose"])
@pytest.mark.parametrize("bad", [lambda n: n % 5 == 0, lambda n: n % 8 in (0, 1), lambda n: n % 10 in (0, 1, 2)], ids=["one", "two", "three"])
def test_short_gaps_do_not_break_the_walk(distance, kind, bad):
    log = walk(distance, lambda n, d: kind if n and bad(n) else "ok")
    assert log[-1]["state"] == "DONE" and log[-1]["segment_index"] == 1 and len(stops(log)) == 1, stops(log)
    assert ra.MIN_RANGE_M < log[-1]["distance"] <= ra.ARRIVAL_MAX_M


def test_no_acceleration_while_the_tracker_recovers():
    log = walk(3., lambda n, d: "recovering" if n in (4, 5, 6) else "ok")
    held = [(a, b) for a, b in zip(log, log[1:]) if a["weak"] and b["weak"] and b["phase"] == "ADVANCE"]
    assert len(held) >= 5 and all(0 < b["proposal"]["vx_mps"] <= a["proposal"]["vx_mps"] + 1e-9 for a, b in held)


def test_a_recovery_that_never_ends_stops_one_second_after_the_last_tracked_frame():
    log = walk(3., lambda n, d: "recovering" if n >= 5 and d > 1.5 else "ok")
    first = next(i for i, s in enumerate(log) if s["stop_reason"])
    assert log[first]["stop_reason"] == "strict_loss: geometry_gate" and log[first]["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    last_tracked = max(s["now"] for s in log[:first] if not s["weak"]) - DELAY_S
    assert log[first]["now"] - last_tracked <= ra.WALK_TRACK_AGE_S + 2 * PERIOD_S


def test_a_real_loss_still_stops_at_once():
    log = walk(3., lambda n, d: "lost" if n == 6 else "ok")
    first = next(i for i, s in enumerate(log) if s["weak"])
    assert log[first]["phase"] == "SETTLE" and log[first]["proposal"] == {"vx_mps": 0., "wz_radps": 0.}


# ---------------------------------------------------------------- the end of the leg, as on the robot on 2026-12-24
@pytest.mark.parametrize("distance", [1.5, 1.71, 2.2, 3.])
def test_the_leg_ends_with_its_forward_part_and_does_not_turn_on_the_spot(distance):
    log = walk(distance, lambda n, d: "ok", sway=math.radians(8), creep=.13)
    legs = [s for s in log if s["phase"] == "ADVANCE"]
    peak = next(i for i, s in enumerate(legs) if s["proposal"]["vx_mps"] > .1)
    assert all(s["proposal"]["vx_mps"] > 0 for s in legs[peak:])
    assert any(s["proposal"]["wz_radps"] for s in legs), "it still steers while it walks"
    assert log[-1]["state"] == "DONE" and log[-1]["distance"] > .85


def look(distance, bearing=0., walked=False):
    planner = ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"])
    planner.after_leg, planner.prev_look_d = walked, 1.7
    now, status = 100., planner.update(None, 100., worker_progress_s=100.)
    while status["state"] == "WAITING" and now < 110.:
        now += TICK_S
        event = {"local_requested_monotonic_s": now - .02, "capture": {"ok": True}, "tracker": {"status": "tracked", "target_id": "t"},
                 "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": distance},
                 "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                         "estimated_point_body_m": [distance * math.cos(bearing), distance * math.sin(bearing), -.46]}}
        status = planner.update(event, now, camera_capture_s=now - .02, worker_progress_s=now - .01)
    return status


@pytest.mark.parametrize("walked", [True, False])
@pytest.mark.parametrize("distance", [.651, .694, .75])
def test_standing_a_little_too_near_in_front_of_the_object_is_an_arrival(distance, walked):
    status = look(distance, math.radians(4), walked)
    assert (status["state"], status["reason"]) == ("DONE", "estimated_visual_goal") and status["arrival_look"]["point"][2] == -.46
    assert status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and status["segment_index"] == 0


@pytest.mark.parametrize("distance,bearing_deg", [(.649, 0.), (.4, 0.), (.694, 8.1), (.694, -20.)])
def test_nearer_or_off_to_the_side_is_still_too_close(distance, bearing_deg):
    status = look(distance, math.radians(bearing_deg), True)
    assert (status["state"], status["reason"]) == ("ABORTED", "too_close") and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}


def turns(bearings_deg, distance=.95):
    """The standing looks in front of the object, one bearing per look; every turn is played to its end. Returns (turns made, last status)."""
    planner, now, made, status = ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"]), 100., 0, None
    for bearing in map(math.radians, bearings_deg):
        planner.samples = [(now, distance, bearing, [distance * math.cos(bearing), distance * math.sin(bearing), -.46], None)] * 5
        planner.start, planner.tracked_capture_s = planner.start or now, now
        planner._plan(now)
        if planner.terminal:
            break
        assert planner.phase == "ALIGN" and planner.vx == 0.
        made += 1
    return made, planner.terminal


@pytest.mark.parametrize("bearings,made,end", [
    ([11.5, 3.], 1, ("DONE", "estimated_visual_goal")), ([11.5, 8.05, 2.], 2, ("DONE", "estimated_visual_goal")),
    ([11.5, 11.], 1, ("ABORTED", "alignment not converged")), ([11.5, -11.], 1, ("ABORTED", "alignment not converged")),
    ([20., 14., 9.], 2, ("ABORTED", "alignment not converged"))])
def test_a_second_turn_in_place_only_after_one_that_helped(bearings, made, end):
    assert turns(bearings) == (made, end)


def test_too_near_during_a_turn_stops_and_lets_the_standing_look_decide():
    planner = ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"])
    planner.start, planner.tracked_capture_s, planner.samples = 100., 100., [(100., .8, .2, [.78, .16, -.46], None)] * 5
    planner._plan(100.)
    assert planner.phase == "ALIGN" and planner._moving_stop((100.1, .74, .1, None), 100.1) == "too_close"
    planner._stop("too_close", 100.1)
    assert planner.phase == "SETTLE" and planner.terminal is None and (planner.vx, planner.wz) == (0., 0.)
    planner.samples = [(102., .7, .05, [.7, .035, -.46], None)] * 5
    planner._plan(102.)
    assert planner.terminal == ("DONE", "estimated_visual_goal") and (planner.vx, planner.wz) == (0., 0.)


# ---------------------------------------------------------------- the camera pose while stepping
def test_the_configured_waist_limit_covers_stepping_but_the_head_stays_strict():
    body = CONFIG["body"]
    assert body["max_waist_speed_rad_s"] == 1. and body["max_joint_speed_rad_s"] == .2


# ---------------------------------------------------------------- the tracker on an object that changes shape while coming closer
def scene(growth):
    """A tall panel whose upper part leans out more and more, like a door seen from close by."""
    import cv2
    import numpy as np
    rng = np.random.default_rng(3)
    panel = cv2.resize(rng.integers(0, 255, (24, 8), np.uint8), (100, 300), interpolation=cv2.INTER_CUBIC)
    image = cv2.resize(rng.integers(90, 130, (36, 64), np.uint8), (640, 480))
    top, side, foot = 40 * growth, 45 * growth, 5 * growth
    corners = np.float32([[270 - side, 60 - top], [370 + side, 60 - top], [370 + foot, 360 + top], [270 - foot, 360 + top]])
    matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [100, 0], [100, 300], [0, 300]]), corners)
    warped = cv2.warpPerspective(panel, matrix, (640, 480))
    mask = cv2.warpPerspective(np.full_like(panel, 255), matrix, (640, 480))
    return cv2.cvtColor(np.where(mask > 0, warped, image), cv2.COLOR_GRAY2BGR)


def follow(frames, **over):
    pytest.importorskip("cv2")
    from ai_modules.vision.feature_target import FeatureTarget
    tracker = FeatureTarget(dict(CONFIG["tracker"], **over), scene(0.), [270, 60, 370, 360])
    return [tracker.observe(frame, 10. + .19 * i, 10.05 + .19 * i)[0] for i, frame in enumerate(frames, 1)]


def test_the_template_follows_a_slow_change_of_view():
    results = follow([scene(i / 24) for i in range(1, 25)])
    assert [r["status"] for r in results] == ["tracked"] * 24
    assert results[-1]["template_refreshes"] > 8 and results[-1]["seed_template_score"] >= CONFIG["tracker"]["seed_floor_score"]
    slow = follow([scene(i / 24) for i in range(1, 25)], template_refresh_score=.9, template_refresh_frames=3)
    assert min(r.get("template_score") or 0 for r in slow) < min(r["template_score"] for r in results)


@pytest.mark.parametrize("steps", [3, 8, 20])
def test_the_template_does_not_move_to_something_that_covers_the_object(steps):
    """Another texture slides over the panel in `steps` frames and stays there: the target is lost, never exchanged."""
    import numpy as np
    other = np.random.default_rng(9).integers(0, 255, (300, 100, 3), np.uint8)
    frames = []
    for i in range(1, steps + 8):
        image = scene(0.).copy()
        width = min(100, 100 * i // steps)
        image[60:360, 270:270 + width] = other[:, 100 - width:]
        frames.append(image)
    results = follow(frames)
    assert not [r for r in results[steps - 1:] if r["status"] == "tracked"]


@pytest.mark.parametrize("value", [0, 11, True, 1.5])
def test_an_invalid_refresh_interval_is_refused(value):
    with pytest.raises(ValueError):
        follow([], template_refresh_frames=value)


def test_the_refresh_interval_defaults_to_three_frames():
    config = {k: v for k, v in CONFIG["tracker"].items() if k != "template_refresh_frames"}
    pytest.importorskip("cv2")
    from ai_modules.vision.feature_target import FeatureTarget
    assert FeatureTarget(config, scene(0.), [270, 60, 370, 360]).refresh_frames == 3


SLIM_BOX = [301, 199, 339, 300]


def slim(shift, wall=0, blank=False):
    """A slim object in front of a wall; both are inside the box and the wall moves differently."""
    import cv2
    import numpy as np
    image = cv2.resize(np.random.default_rng(5).integers(20, 235, (96, 128), np.uint8), (640, 480), interpolation=cv2.INTER_CUBIC)
    image = np.roll(image, shift + wall, axis=1)
    if not blank:
        item = np.random.default_rng(6).integers(0, 255, (12, 4), np.uint8)
        image[200:300, 304 + shift:336 + shift] = cv2.resize(item, (32, 100), interpolation=cv2.INTER_CUBIC)
    return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)


def follow_slim(frames, **over):
    pytest.importorskip("cv2")
    from ai_modules.vision.feature_target import FeatureTarget
    tracker = FeatureTarget(dict(CONFIG["tracker"], **over), slim(0), SLIM_BOX)
    return [tracker.observe(frame, 10. + .17 * i, 10.05 + .17 * i)[0] for i, frame in enumerate(frames, 1)]


def test_a_wall_that_moves_differently_does_not_lose_a_slim_object():
    frames = [slim(3 * i, wall=8 * i) for i in range(1, 6)]
    old = follow_slim(frames, checked_inlier_ratio=0.)
    assert old[-1]["status"] != "tracked" and old[0]["reason"] == "geometry_gate" and old[0]["inlier_ratio"] < .7
    new = follow_slim(frames)
    assert [r["status"] for r in new] == ["tracked"] * 5 and min(r["inlier_ratio"] for r in new) < .7
    assert all(abs(r["bbox_xyxy_pixels"][0] - SLIM_BOX[0] - 3 * i) <= 4 for i, r in enumerate(new, 1))


@pytest.mark.parametrize("moved", [-42, -34, 34, 42])
def test_a_slim_object_that_moved_more_than_its_half_width_is_found_again_while_standing(moved):
    pytest.importorskip("cv2")
    from ai_modules.vision.rolling_tracker import RollingTracker
    standing = []
    tracker = RollingTracker(CONFIG["tracker"], slim(0), SLIM_BOX, lambda: bool(standing))
    assert tracker.observe(slim(0), 10., 10.05)[0]["status"] == "tracked"
    walking = [tracker.observe(slim(0, blank=True), 10. + .17 * i, 10.05 + .17 * i)[0]["status"] for i in range(1, 6)]
    assert walking[-1].startswith("lost")
    standing.append(True)
    seen = [tracker.observe(slim(moved), 11. + .17 * i, 11.05 + .17 * i)[0] for i in range(4)]
    assert [r["status"] == "tracked" for r in seen] == [False, False, True, True]
    assert abs(seen[-1]["bbox_xyxy_pixels"][0] - SLIM_BOX[0] - moved) <= 4


@pytest.mark.parametrize("track,seconds,reason", [
    ({"status": "lost", "reason": "geometry_gate"}, 2., "target_lost: geometry_gate"),
    ({"status": "tracked", "target_id": "t"}, 5., "initial visual measurement timeout")])
def test_the_standing_look_does_not_wait_its_full_time_for_a_lost_tracker(track, seconds, reason):
    planner = ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"])
    now, status = 100., planner.update(None, 100., worker_progress_s=100.)
    while status["state"] == "WAITING" and now < 110.:
        now += TICK_S
        event = {"local_requested_monotonic_s": now - .02, "capture": {"ok": True}, "tracker": track}   # no range in either case
        status = planner.update(event, now, camera_capture_s=now - .02, worker_progress_s=now - .01)
    assert (status["state"], status["reason"]) == ("ABORTED", reason)
    assert now - 100. == pytest.approx(ra.START_DWELL_S + seconds, abs=2 * TICK_S)


def test_the_object_that_leaves_is_lost_although_the_wall_stays():
    assert not [r for r in follow_slim([slim(0, blank=True)] * 5) if r["status"] == "tracked"]


@pytest.mark.parametrize("over", [{"checked_inlier_ratio": .4}, {"checked_inlier_ratio": True}, {"checked_template_score": .5}])
def test_an_invalid_check_of_the_geometry_is_refused(over):
    with pytest.raises(ValueError):
        follow_slim([], **over)
