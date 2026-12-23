"""Approach profiles baseline / A / B (2026-12-14). Contract and control-logic tests only: no robot timing,
gait response or arrival accuracy is verified here.

Evidence behind the design (run 2026-12-14 11:23, fire extinguisher, 84 s tool call -> answer):
3 rounds x (GPU start 2.7-4 s + seed 1.1-1.5 s + OpenAI grounding 4.3-5.4 s); round 2 spent 8 s on three
in-place ALIGNs (bearing 0.30 -> 0.22 -> 0.16 -> 0.15 rad); round 3 grounded not_found 0.54 m from the object.
"""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
for path in (APP, APP / "experiments/r1_object_grounding/p6_robot_local", ROOT / "assistant/runtime"):
    sys.path.insert(0, str(path))
import runtime  # noqa: E402
from ai_modules.navigation.visual_segments import VisualSegments  # noqa: E402
from r1_assistant import backends  # noqa: E402

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())


def profile(name):
    return runtime.apply_profile(dict(CONFIG, approach_profile=name))


def test_baseline_is_the_unchanged_config():
    merged = profile("baseline")
    assert merged.pop("approach_profile_applied") == "baseline"
    assert merged == dict(CONFIG, approach_profile="baseline")


@pytest.mark.parametrize("name", ["baseline", "A", "B"])
def test_every_profile_validates(name):
    runtime.validate_config(profile(name))


def test_profile_a_keeps_the_walking_unchanged():
    a, base = profile("A"), profile("baseline")
    assert a["fast_startup"] is True and a["visual_segments"]["odom_yaw"] is True
    for key in ("arc_steering", "heading_hold_gain", "odom_align", "look_once_max_m"):
        assert a["visual_segments"].get(key) == base["visual_segments"].get(key)
    for block in ("planner", "gait_approach", "execution"):
        assert a[block] == base[block]


def test_profiles_cannot_touch_permissions_or_speed():
    bad = dict(CONFIG, approach_profile="X",
               approach_profiles={"X": {"gait_approach": {"max_v_mps": 0.5}}})
    with pytest.raises(ValueError, match="may not override"):
        runtime.apply_profile(bad)
    with pytest.raises(ValueError, match="unknown approach_profile"):
        runtime.apply_profile(dict(CONFIG, approach_profile="missing"))


def test_heading_hold_requires_odometry():
    config = profile("B")
    config["visual_segments"]["odom_yaw"] = False
    with pytest.raises(ValueError, match="odom_yaw"):
        runtime.validate_config(config)


def test_long_blind_segments_need_heading_hold():
    segments = dict(profile("A")["visual_segments"], look_once_max_m=0.8)
    with pytest.raises(ValueError, match="look_once_max_m"):
        VisualSegments(segments, CONFIG["planner"]["controller"], CONFIG["gait_approach"])


def test_latest_odom_yaw_takes_the_newest_pose():
    history = [{"odom_sync": {"poses": [{"stamp": 1.0, "yaw_rad": 0.1}, {"stamp": 1.2, "yaw_rad": 0.2}]}},
               {"odom_sync": {"poses": [{"stamp": 1.1, "yaw_rad": 9.0}]}}, {"pose_sync": {}}]
    assert runtime.latest_odom_yaw(json.dumps(history).encode()) == (0.2, 1.2)
    assert runtime.latest_odom_yaw(b"[]") is None and runtime.latest_odom_yaw(b"not json") is None


# --- VisualSegments scenario: the robot stands still, the camera sees the target at (distance, bearing). ---

def segments(name):
    c = profile(name)
    return VisualSegments(c["visual_segments"], c["planner"]["controller"], c["gait_approach"])


def look(now, sequence, distance, bearing):
    point = [distance * math.cos(bearing), distance * math.sin(bearing), 0.0]
    return {"capture": {"ok": True}, "tracker": {"status": "tracked", "target_id": "t"},
            "temporal": {"status": "consistent_window"}, "sequence": sequence, "local_requested_monotonic_s": now,
            "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                    "estimated_point_body_m": point}}


def run_until_moving(seg, distance, bearing, yaw=None, steps=40):
    now, status = 100.0, None
    for i in range(steps):
        if yaw is not None:
            seg.feed_odom(yaw, now)
        status = seg.update(look(now, i + 1, distance, bearing), now)
        if status["phase"] != "ACQUIRE" and status["proposal"]["vx_mps"] + abs(status["proposal"]["wz_radps"]) > 0:
            break
        now += 0.05
    return status, now


def test_baseline_turns_in_place_for_a_0_2_rad_bearing():
    status, _ = run_until_moving(segments("baseline"), 1.5, 0.2)
    assert status["phase"] == "ALIGN" and status["proposal"]["vx_mps"] == 0.0


def test_profile_b_walks_an_arc_instead_of_stopping_to_turn():
    seg = segments("B")
    status, now = run_until_moving(seg, 3.0, 0.2, yaw=0.0)
    assert status["phase"] == "ADVANCE" and status["blind_advance"]
    travel = seg.plan_m + seg.look_once_overhead_m
    assert status["arc_curvature_1pm"] == pytest.approx(
        3.0 * math.sin(0.2) / (travel * (3.0 * math.cos(0.2) - travel / 2)))
    for _ in range(40):  # ramp up with odometry following the plan exactly
        now += 0.05
        seg.feed_odom(seg.segment_yaw0 + seg.arc_kappa * seg.segment_m, now)
        status = seg.update(None, now)
    v, w = status["proposal"]["vx_mps"], status["proposal"]["wz_radps"]
    assert v > 0.1 and w == pytest.approx(v * seg.arc_kappa, abs=0.01)  # turns left toward the target


def test_profile_b_keeps_aligning_in_place_beyond_the_arc_limit():
    status, _ = run_until_moving(segments("B"), 1.5, 0.45, yaw=0.0)
    assert status["phase"] == "ALIGN"


def test_heading_hold_corrects_a_drift_to_the_right():
    seg = segments("B")
    status, now = run_until_moving(seg, 3.0, 0.0, yaw=0.0)  # straight ahead: no arc
    assert status["arc_curvature_1pm"] == 0.0
    for _ in range(30):
        now += 0.05
        seg.feed_odom(-0.1, now)  # the gait turned the body 0.1 rad clockwise
        status = seg.update(None, now)
    assert status["proposal"]["wz_radps"] > 0.05  # counter-clockwise correction


def test_heading_hold_degrades_to_feedforward_without_odometry():
    seg = segments("B")
    status, now = run_until_moving(seg, 3.0, 0.0, yaw=0.0)
    for _ in range(30):
        now += 0.05
        status = seg.update(None, now)  # odometry stops arriving
    assert status["proposal"]["wz_radps"] == 0.0 and status["heading_hold_degraded"]


def test_arc_faces_the_target_at_the_end_of_the_segment():
    # Small-angle kinematics of the planned arc: after `travel` the bearing to the target is ~0.
    seg = segments("B")
    run_until_moving(seg, 3.0, 0.2, yaw=0.0)
    k, travel = seg.arc_kappa, seg.plan_m + seg.look_once_overhead_m
    heading = k * travel
    x, y = math.sin(heading) / k, (1 - math.cos(heading)) / k
    tx, ty = 3.0 * math.cos(0.2), 3.0 * math.sin(0.2)
    assert abs(math.atan2(ty - y, tx - x) - heading) < 0.02


def test_odometry_align_continues_while_the_body_under_rotates():
    seg = segments("B")
    status, now = run_until_moving(seg, 1.5, 0.45, yaw=0.0)
    assert status["phase"] == "ALIGN"
    for _ in range(60):  # the command integral exceeds the target, but odometry shows only ~30 % of it
        now += 0.05
        seg.feed_odom(0.3 * seg.yaw_done, now)
        status = seg.update(None, now)
    assert status["phase"] == "ALIGN" and status["yaw_commanded_rad"] > 0.45
    assert status["align_measured_rad"] == pytest.approx(0.3 * status["yaw_commanded_rad"], abs=0.02)


# --- Round orchestration (backends._approach) with scripted rounds. ---

def orchestrator(tmp_path, name, rounds, standoff=None):
    config = json.loads(json.dumps(dict(CONFIG, approach_profile=name, execute=True)))
    if standoff is not None:
        config["planner"]["controller"]["standoff_m"] = standoff
    config_path = tmp_path / "approach.json"
    config_path.write_text(json.dumps(config))
    robot = object.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "approach_config": str(config_path),
                    "search": {"approach_search": True, "relocate_rounds": 2, "relocate_time_s": 150}}
    scripted = iter(rounds)
    robot._face = lambda task, cancel, progress: {"status": "found"}
    robot._approach_round = lambda task, cancel, progress, config: next(scripted)
    calls = SimpleNamespace(count=0)

    def run():
        return robot._approach({"query": "bình cứu hỏa"}, SimpleNamespace(is_set=lambda: False), lambda _: None)
    return run, calls


DEAD = {"state": "STOPPED", "reason": "estimated_goal_dead_reckoned"}
NOT_FOUND = ({"state": "NOT_FOUND", "reason": "ValueError('grounding not_found')"}, 0.0)


def test_baseline_reports_not_found_at_the_goal(tmp_path):
    # The 2026-12-14 sequence: 1.43 m walked, then the object is below the camera.
    run, _ = orchestrator(tmp_path, "baseline", [(dict(DEAD, remaining_m=1.57), 0.74),
                                                  (dict(DEAD, remaining_m=0.54), 0.69), NOT_FOUND])
    assert run()["status"] == "not_found"


def test_profile_a_skips_the_confirm_round_at_the_standoff(tmp_path):
    standoff = CONFIG["planner"]["controller"]["standoff_m"]
    run, _ = orchestrator(tmp_path, "A", [(dict(DEAD, remaining_m=1.57 + standoff), 0.74),
                                           (dict(DEAD, remaining_m=standoff + 0.05), 0.69)])
    result = run()
    assert result["status"] == "estimated_goal" and result["confirm_skipped"] and result["profile"] == "A"
    assert len(result["approach_rounds"]) == 2


def test_profile_a_counts_a_below_view_not_found_as_arrival_when_stopping_close(tmp_path):
    # Standoff 0.55 m (before 2026-12-14): a stop 0.70 m away is past the skip-confirm limit (0.65 m), and the
    # confirming round finds nothing because the low object is below the image (seen at 0.54 m that day).
    run, _ = orchestrator(tmp_path, "A", [(dict(DEAD, remaining_m=0.70), 0.69), NOT_FOUND], standoff=0.55)
    result = run()
    assert result["status"] == "estimated_goal" and result["target_below_view_assumed"]
    assert result["physical_arrival_verified"] is False


def test_below_view_rule_is_inactive_at_the_current_standoff(tmp_path):
    standoff = CONFIG["planner"]["controller"]["standoff_m"]
    assert standoff > profile("A")["arrival"]["below_view_max_m"]
    # Stopped at standoff + 0.25 m: the object should be in view, so not_found is not called an arrival.
    run, _ = orchestrator(tmp_path, "A", [(dict(DEAD, remaining_m=standoff + 0.25), 0.3), NOT_FOUND,
                                           NOT_FOUND])
    assert run().get("target_below_view_assumed") is None


def test_profile_a_still_reports_not_found_far_from_the_object(tmp_path):
    standoff = CONFIG["planner"]["controller"]["standoff_m"]
    run, _ = orchestrator(tmp_path, "A", [(dict(DEAD, remaining_m=standoff + 1.0), 0.5), NOT_FOUND,
                                           NOT_FOUND])
    assert run()["status"] != "estimated_goal"
