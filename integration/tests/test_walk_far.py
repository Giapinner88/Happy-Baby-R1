"""Walks beyond 3 m: only while the obstacle watch looks ahead, never farther than the first look measured, and an honest word when it is not enough."""
import json
import math
from pathlib import Path
import random
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime")]
from ai_modules.navigation import obstacle_stop, rolling_approach as ra  # noqa: E402
from hb_voice import sayings  # noqa: E402
from r1_assistant import far_lines  # noqa: E402

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())
CONFIG["rolling"]["max_total_commanded_m"] = 8.   # the long walk is tested here, whatever approach.json allows at the moment
TICK, DELAY, PERIOD = .05, .2, 1 / 6


def walk(distance, watched=lambda total, now: True, tilt_deg=0., bias_deg=0., moved=lambda total: 0., blocked=lambda left: None, setting=None, used=0., seed=1, stretch=1., legs_used=0, spread=None):
    """The real planner against an ideal robot. The range error is that of the floor: `tilt_deg` per frame, `bias_deg` constant; `stretch`: every range is so many times too long.
    Returns (last status, metres walked, all statuses)."""
    planner = ra.RollingApproach(dict(CONFIG["rolling"], **({"max_total_commanded_m": setting} if setting else {})), CONFIG["planner"]["controller"], legs_used, used_m=used)
    rng, now, gone, ack, due, last, log = random.Random(seed), 100., 0., None, [], -9., []
    while now < 300.:
        now += TICK
        if ack:
            gone += ack["vx_mps"] * TICK
        true = distance + moved(gone) - gone
        if now - last >= PERIOD:
            down = math.atan2(1.15, true) - math.radians(bias_deg + rng.gauss(0, tilt_deg))
            due.append((now, 1.15 / math.tan(max(down, .02)) if tilt_deg or bias_deg else true))
            due[-1] = (now, due[-1][1] * (stretch(gone) if callable(stretch) else stretch))
            last = now
        event = None
        if due and now - due[0][0] >= DELAY:
            stamp, d = due.pop(0)
            event = {"local_requested_monotonic_s": stamp, "capture": {"ok": True}, "tracker": {"status": "tracked", "target_id": "t"},
                     "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": d},
                     "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": [d, 0., -.7], **({"range_spread": spread} if spread else {})}}
        planner.watched, planner.blocked = watched(planner.total_m, now), blocked(true)
        status = planner.update(event, now, camera_capture_s=now - .02, worker_progress_s=now - .01, ack=ack)
        log.append(status)
        if status["state"] in ("DONE", "ABORTED"):
            break
        if status["send"]:
            ack = dict(status["proposal"], received_monotonic_s=now + .005)
    return log[-1], gone, log


def legs(log):
    return log[-1]["segment_index"]


@pytest.mark.parametrize("distance", [2., 4., 4.55, 6., 7.45, 8.])
def test_a_far_object_is_reached_in_one_go_with_the_watch(distance):
    status, gone, log = walk(distance)
    assert status["reason"] == "estimated_visual_goal" and legs(log) == 1 and .9 < distance - gone < ra.ARRIVAL_MAX_M
    assert status["distance_limit_m"] == pytest.approx(max(3., distance), abs=.01)


@pytest.mark.parametrize("distance", [4.55, 7.45])
def test_without_the_watch_the_limit_stays_three_metres(distance):
    status, gone, _ = walk(distance, watched=lambda *_: False)
    assert status["reason"] == "insufficient_motion_budget" and 2.7 < gone <= 3.


@pytest.mark.parametrize("distance", [2., 3.9, 4.55, 7.45])
def test_a_setting_of_three_metres_holds_also_with_the_watch(distance):
    """The setting of the robot: near things are reached as before, and a far one ends inside 3 m with an honest reason."""
    status, gone, _ = walk(distance, setting=3.)
    assert status["distance_limit_m"] == 3. and gone <= 3.
    if distance < 4.:
        assert status["reason"] == "estimated_visual_goal" and .9 < distance - gone < ra.ARRIVAL_MAX_M
    else:
        assert status["reason"] == "insufficient_motion_budget" and gone > 2.7


@pytest.mark.parametrize("distance", [4., 4.55, 5., 5.9])
def test_five_metres_are_enough_for_a_thing_at_five_metres(distance):
    """The setting since 2026-12-24: the robot stops 1 m before the thing, so the way is shorter than the distance."""
    status, gone, log = walk(distance, setting=5.)
    assert status["reason"] == "estimated_visual_goal" and legs(log) == 1 and .9 < distance - gone < ra.ARRIVAL_MAX_M and gone <= 5.


@pytest.mark.parametrize("distance", [6.5, 8.])
def test_beyond_the_setting_the_robot_goes_as_far_as_it_may_and_says_what_is_left(distance):
    status, gone, _ = walk(distance, setting=5.)
    assert status["reason"] == "insufficient_motion_budget" and 4.7 < gone <= 5. and status["distance_limit_m"] == 5.
    said = far_lines.sentence({"last_look": {"point": [distance - gone, 0., -.7]}})
    assert said in sayings.FAR_NEAR or "mét" in said
    status, gone, _ = walk(distance - gone, setting=5.)   # "đi tiếp" is a new task with a new 5 m
    assert status["reason"] == "estimated_visual_goal"


def test_a_watch_that_ends_on_the_way_stops_the_walk_at_once():
    status, gone, log = walk(7.45, watched=lambda total, now: total < 4.)
    assert status["reason"] == "insufficient_motion_budget" and 4. <= gone < 4.1
    stop = next(s for s in log if s["stop_reason"] == "budget_braking")
    assert stop["proposal"] == {"vx_mps": 0., "wz_radps": 0.}


def test_a_short_gap_of_the_watch_costs_one_stop_and_one_leg():
    gap = []

    def watched(total, now):
        if total > 4. and not gap:
            gap.append(now)
        return not gap or now - gap[0] > 1.5
    status, _, log = walk(7.45, watched=watched)
    assert status["reason"] == "estimated_visual_goal" and legs(log) == 2


def test_the_next_round_waits_a_moment_for_the_watch():
    ready = lambda total, now: now > 102.
    status, gone, _ = walk(3.4, watched=ready, used=4.)   # earlier rounds used up the 3 m that need no watch
    assert status["reason"] == "estimated_visual_goal" and gone > 2.3
    status, gone, log = walk(3.4, watched=lambda *_: False, used=4.)
    assert status["reason"] == "insufficient_motion_budget" and gone == 0. and len(log) * TICK < 5.


def test_what_the_watch_could_not_show_yet_is_still_far_enough_away():
    blind = 1.3 * ra.V_CAP * (ra.WATCH_AGE_S + obstacle_stop.PICTURE_AGE_S)   # 30 % more way than commanded, and the picture before the last one
    assert obstacle_stop.MAX_RANGE_M - blind > obstacle_stop.trigger_m(ra.V_CAP)


def test_a_watch_that_starts_a_little_late_does_not_cost_a_stop():
    status, _, log = walk(7.45, watched=lambda total, now: now > 103.)
    assert status["reason"] == "estimated_visual_goal" and legs(log) == 1


@pytest.mark.parametrize("distance,limit", [(1.5, 3.), (2., 3.), (3., 3.), (5., 5.), (12., 8.)])
def test_the_limit_follows_the_first_look(distance, limit):
    status, gone, _ = walk(distance)
    assert status["distance_limit_m"] == pytest.approx(limit, abs=.01) and gone <= limit


def test_an_object_that_runs_away_never_gets_the_long_limit():
    status, gone, _ = walk(2., moved=lambda total: 6. if total > .3 else 0.)
    assert status["state"] == "ABORTED" and gone <= 3.


def test_an_object_that_is_moved_is_followed():
    status, gone, _ = walk(6., moved=lambda total: .8 if total > 2. else 0.)
    assert status["reason"] == "estimated_visual_goal" and .75 < 6.8 - gone < 1.1


def test_what_earlier_rounds_walked_counts():
    status, gone, _ = walk(6., watched=lambda *_: False, used=2.)
    assert status["reason"] == "insufficient_motion_budget" and gone <= 1.
    for wrong in (-1., math.nan, True, None):
        with pytest.raises(ValueError):
            ra.RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"], used_m=wrong)


@pytest.mark.parametrize("tilt,bias", [(.3, 0.), (.5, 0.), (.3, 1.), (.3, -1.)])
@pytest.mark.parametrize("seed", range(4))
def test_the_floor_range_is_rough_far_away_and_the_robot_still_arrives(tilt, bias, seed):
    status, gone, log = walk(7.45, tilt_deg=tilt, bias_deg=bias, seed=seed)
    assert status["reason"] == "estimated_visual_goal" and .8 < 7.45 - gone < 1.2 and legs(log) <= 2


@pytest.mark.parametrize("true,stretch", [(4.6, 2.3), (4.6, 2.), (3., 2.5), (3.5, 1.7), (2.5, 2.3)])
def test_a_range_that_is_too_long_is_found_out_and_the_robot_arrives(true, stretch):
    # 2026-12-24 15:42, a television on a cabinet: 10.57 m at a true 4.6 m, four legs with stale_metric, then "leg_limit" right in front of it.
    status, gone, log = walk(true, stretch=stretch)
    assert status["reason"] == "estimated_visual_goal" and .75 < true - gone < 1.3 and legs(log) <= 3
    assert status["range_factor"] == pytest.approx(stretch, rel=.2) and status["distance_limit_m"] < true + .6
    assert math.hypot(*status["arrival_look"]["point"][:2]) < ra.ARRIVAL_MAX_M


@pytest.mark.parametrize("distance,spread", [(7.45, .5), (6., .35), (7.45, .12)])
def test_a_range_of_unsure_height_gets_the_long_way_only_after_the_walk_has_proven_it(distance, spread):
    status, gone, log = walk(distance, spread=spread)
    first = next(s["distance_limit_m"] for s in log if s["distance_limit_m"])
    assert first == pytest.approx(max(3., distance * (1 - spread)), abs=.01)
    assert status["reason"] == "estimated_visual_goal" and legs(log) <= 2 and .9 < distance - gone < ra.ARRIVAL_MAX_M
    assert status["distance_limit_m"] <= distance + .1


@pytest.mark.parametrize("true", [2.3, 3.4, 4.6, 6.])
@pytest.mark.parametrize("spread,factor", [(.35, .7), (.35, 1.), (.35, 1.3), (.35, 1.5), (.5, .7), (.5, 1.), (.5, 1.3), (.5, 1.5), (.5, 2.), (.5, 2.4)])
def test_a_range_of_unsure_height_never_brings_the_robot_too_near(spread, factor, true):
    """Every range is `factor` times too long. With the wider gate alone 1.5 ended 0.60 m before the thing."""
    status, gone, log = walk(true, stretch=factor, spread=spread)
    assert status["reason"] == "estimated_visual_goal" and legs(log) <= 2 and .69 < true - gone < 1.6


def test_a_floor_range_of_a_raised_thing_does_not_promise_its_whole_length():
    """The TV on a cabinet: 10.57 m read, 4.6 m true (simulation, 2026-12-24 15:42)."""
    status, gone, log = walk(4.6, stretch=10.57 / 4.6, spread=.5)
    first = next(s["distance_limit_m"] for s in log if s["distance_limit_m"])
    assert first <= 10.57 / 2 + .01 and 4.6 - gone > ra.NEAR_ARRIVAL_M and status["distance_limit_m"] < 5.3
    assert status["reason"] == "estimated_visual_goal"


@pytest.mark.parametrize("stretch", [1., 1.15, 1.3])
def test_a_range_that_nearly_fits_is_not_corrected(stretch):
    status, _, log = walk(4., stretch=stretch)
    assert status["reason"] == "estimated_visual_goal" and all(s["range_factor"] == 1. for s in log)


@pytest.mark.parametrize("seed", range(6))
def test_rough_far_ranges_are_not_taken_for_a_factor(seed):
    _, _, log = walk(7.45, tilt_deg=.3, seed=seed)
    assert all(s["range_factor"] == 1. for s in log)


def test_an_object_that_is_moved_nearer_once_is_no_factor():
    status, gone, log = walk(5., moved=lambda total: -1.5 if total > .7 else 0.)
    assert status["reason"] == "estimated_visual_goal" and .75 < 3.5 - gone < 1.1 and all(s["range_factor"] == 1. for s in log)


def test_ranges_that_never_fit_end_the_walk_after_the_second_leg():
    status, _, log = walk(6., stretch=lambda gone: 1. if gone < .3 else 2.2 if gone < .8 else 1. if gone < 1.6 else 2.4)
    assert status["state"] == "ABORTED" and status["reason"] == "range_unsure" and legs(log) == 2


def test_pulling_a_point_in_keeps_the_line_of_sight():
    (x, y, z), (ahead, up) = ra.pull_in([4.0275, .8, -.7], 2.), ra.CAMERA_IN_PELVIS_M
    assert (x - ahead, y, z - up) == pytest.approx((2., .4, (-.7 - up) / 2))


def test_near_the_object_the_range_check_is_as_strict_as_before():
    assert [ra.innovation_max(d) for d in (1., 2., 3., 3.9)] == [ra.INNOVATION_MAX_M] * 4 and .7 < ra.innovation_max(7.) < .8


@pytest.mark.parametrize("left", [6., 4., 2.])
def test_an_obstacle_far_along_the_way_stops_the_long_walk(left):
    status, gone, _ = walk(7.45, blocked=lambda true: {"word": "person", "score": .9} if true < left else None)
    assert status["reason"] == "obstacle_ahead" and gone < 7.45 - left + .1


def test_the_watch_counts_only_with_fresh_pictures():
    guard, alive = object.__new__(obstacle_stop.Guard), [True]
    guard.failed, guard.corridor = False, obstacle_stop.Corridor()
    guard.process = type("P", (), {"is_alive": lambda self: alive[0]})()
    assert not guard.looking(10., 1.)
    guard.corridor.see(8.6, [], 9.5)   # older than PICTURE_AGE_S when it came: the corridor did not use it
    assert not guard.looking(9.5, 1.)
    guard.corridor.see(9.4, [], 9.8)
    assert not guard.looking(10., 1.)   # one picture shows no thing yet, see CONFIRM
    guard.corridor.see(9.5, [], 9.8)
    assert guard.looking(10., 1.) and not guard.looking(10.6, 1.) and not guard.looking(9., 1.)
    guard.failed = True
    assert not guard.looking(10., 1.)
    guard.failed, alive[0] = False, False
    assert not guard.looking(10., 1.)


def test_the_robot_says_what_is_left_and_nothing_about_a_permission():
    said = [far_lines.sentence({"last_look": {"point": [4.99, .3, -.7]}}) for _ in range(40)]
    assert all("bốn mét" in line for line in said) and all(a != b for a, b in zip(said, said[1:])) and len(set(said)) == len(sayings.FAR_LEFT)
    assert far_lines.sentence({"last_look": {"point": [1.5, 0., -.7]}}) in sayings.FAR_NEAR
    for state in ({}, {"last_look": None}, {"last_look": {"point": [40., 0., 0.]}}, {"last_look": {"point": [math.nan, 0., 0.]}}):
        assert far_lines.sentence(state) in sayings.FAR_UNKNOWN
    for line in (*sayings.FAR_LEFT, *sayings.FAR_NEAR, *sayings.FAR_UNKNOWN):
        assert "được phép" not in line and "quãng" not in line
