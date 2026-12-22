"""W2a: RollingApproach, the one-look continuous planner. Eight groups: configuration, five fresh samples, settling,
arrival boundaries, leg limits, braking, moving observations, cancellation and faults; then the 3 m walk arithmetic.

The real class is driven at 20 Hz by a scripted ideal plant: the pelvis does exactly what the owner acknowledged, keeps
that speed for 0.15 s after a zero and then stops in 0.136*(v/0.4)^2 m; a 6 Hz camera sees the true distance times a
bias, and each result reaches the planner 0.15 s after its capture.
"""
import json
import math
from pathlib import Path
import random
import statistics
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app")]
from ai_modules.navigation import rolling_approach as ra  # noqa: E402
from ai_modules.navigation.rolling_approach import RollingApproach, brake_reserve, classify_track  # noqa: E402
from ai_modules.navigation.visual_segments import VisualSegments  # noqa: E402

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())
T0 = 100.
TICK = .05


def make(segments=None, controller=None, **rolling):
    return RollingApproach(dict(CONFIG["rolling"], **rolling), controller or CONFIG["planner"]["controller"],
                           segments or CONFIG["visual_segments"])


def event(stamp, distance, bearing=0., status="tracked", reason=None, target="t", depth=True, capture_ok=True, **tracker):
    point = [distance * math.cos(bearing), distance * math.sin(bearing), .2]
    track = dict(status=status, target_id=target, **tracker)
    if reason:
        track["reason"] = reason
    return {"sequence": 0, "local_requested_monotonic_s": stamp, "capture": {"ok": capture_ok}, "tracker": track,
            "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": distance},
            "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": point} if depth else None}


class Rig:
    """The planner against the ideal plant. auto=True: a 6 Hz camera looks at the true distance times bias.
    auto=False: only the events a test passes in reach the planner (the camera is still reported healthy)."""

    def __init__(self, distance=3., bias=1., auto=True, planner=None, strict=True, result_delay_s=.15, **config):
        self.result_delay_s = result_delay_s
        self.p = planner or make(strict_loss_stop=strict, **config)
        self.d0, self.bias, self.auto = distance, bias, auto
        self.t = T0 - TICK
        self.walked = self.speed = self.cmd = self.v0 = 0.
        self.coast = 0
        self.next_frame, self.captured, self.due = T0 + .03, [], []
        self.ack, self.apv, self.status, self.log, self.n = None, False, None, [], 0

    def physics(self):
        for _ in range(5):
            self.t += .01
            if self.cmd >= self.speed - 1e-12:
                self.speed, self.coast = self.cmd, 0
            else:
                if self.coast == 0:
                    self.v0 = self.speed
                self.coast += 1
                if self.coast > 15:  # 0.15 s of latency, then the measured 0.136 m stop from 0.40 m/s
                    self.speed = max(0., self.speed - self.v0 ** 2 / (2 * .136 * (self.v0 / .4) ** 2) * .01)
            self.walked += self.speed * .01
            while self.auto and self.next_frame <= self.t + 1e-9:
                self.captured.append(self.next_frame)
                self.due.append((self.next_frame, self.next_frame + self.result_delay_s, self.bias * (self.d0 - self.walked)))
                self.next_frame += 1 / 6

    def frame(self, distance, age=.1, **kw):
        return event(self.t + TICK - age, distance, **kw)

    def step(self, ev=None, **over):
        self.physics()
        if ev is None and self.auto:
            ready = [d for d in self.due if d[1] <= self.t + 1e-9]
            self.due = [d for d in self.due if d[1] > self.t + 1e-9]
            ev = event(ready[-1][0], ready[-1][2]) if ready else None
        if self.auto:
            seen = [s for s in self.captured if s + .05 <= self.t + 1e-9]
            camera = seen[-1] if seen else None
        else:
            camera = self.t - .1
        args = dict(camera_capture_s=camera, camera_timeouts=0, worker_progress_s=self.t - .02, ack=self.ack, evidence=None,
                    hard_fault=None, cancelled=False)
        args.update(over)
        status = self.p.update(ev, self.t, args.pop("cancelled"), **args)
        vx = status["proposal"]["vx_mps"]
        if status["state"] in ("APPROACH", "ALIGN") and not self.apv:  # the runtime opens the owner and sends a zero first
            self.apv, self.p.vx, vx = True, 0., 0.
        if status["state"] in ("DONE", "ABORTED"):
            self.cmd = 0.
        elif self.apv:
            if status["send"]:  # a held positive command is not sent: the acknowledged one stays in force
                self.cmd, self.ack = vx, {"vx_mps": vx, "wz_radps": status["proposal"]["wz_radps"],
                                          "received_monotonic_s": self.t + .002}
        self.status = status
        self.log.append(status)
        return status

    def run(self, until, limit_s=60., **over):
        end = self.t + limit_s
        while self.t < end:
            status = self.step(**over)
            if until(status) or status["state"] in ("DONE", "ABORTED"):
                return status
        raise AssertionError("never happened, last %s %s" % (self.status["phase"], self.status["reason"]))

    def idle(self, seconds, track=True, **over):
        """Time passes. While a leg walks, a far tracked frame every 0.15 s keeps it supervised (far can only shorten it)."""
        for _ in range(round(seconds / TICK)):
            alive = track and self.status is not None and self.status["phase"] == "ADVANCE"
            self.step(self.frame(50.) if alive and self.n % 3 == 0 else None, **over)
            self.n += 1
        return self.status

    def wait_dwell(self):
        if self.status is None:
            self.step()
        for _ in range(400):
            if self.status["zero_ack_since_s"] is not None and self.t + TICK - .1 >= self.status["zero_ack_since_s"] + 1.5:
                return
            self.step()
        raise AssertionError("no dwell, last %s %s" % (self.status["phase"], self.status["reason"]))

    def look(self, distances, **kw):
        """Waits out the dwell, then one frame per 0.15 s. Returns the status of the tick that took the last frame."""
        self.wait_dwell()
        for i, distance in enumerate(distances):
            status = self.step(self.frame(distance, **kw))
            if i < len(distances) - 1:
                self.idle(.1)
        return status

    def walk(self, reported=50., **over):
        """Keeps the leg tracked with far readings (they can only shorten it) until it stops."""
        while self.status["phase"] == "ADVANCE":
            self.step(self.frame(reported(self) if callable(reported) else reported) if self.n % 3 == 0 else None, **over)
            self.n += 1
        return self.status

    @property
    def true_distance(self):
        return self.d0 - self.walked


def start(distance=3., **kw):
    """A rig that has made its first look at `distance` and is walking."""
    rig = Rig(distance, auto=False, **kw)
    status = rig.look([distance] * 5)
    assert status["phase"] == "ADVANCE", status
    return rig


# ---------------------------------------------------------------- 1. configuration
LEGACY_KEYS = {"state", "reason", "phase", "proposal", "hardware_authority", "navigation_ready", "physical_arrival_verified",
               "source_age_s", "measurement_stamp_monotonic_s", "target_id", "visual_range_m", "visual_bearing_rad",
               "segment_index", "segment_commanded_m", "total_commanded_m", "capture_epoch", "stationary_verified",
               "position_source"}


def test_checked_in_block_is_disabled_strict_and_minimal():
    block = CONFIG["rolling"]
    assert block == {"enabled": False, "strict_loss_stop": True, "max_v_mps": .40, "max_accel_mps2": .30}
    make()


@pytest.mark.parametrize("key,value", [
    ("enabled", 1), ("enabled", "true"), ("strict_loss_stop", None), ("strict_loss_stop", 0),
    ("max_v_mps", .41), ("max_v_mps", .15), ("max_v_mps", True), ("max_v_mps", "0.4"), ("max_v_mps", float("nan")),
    ("max_v_mps", float("inf")), ("max_v_mps", -.4), ("max_accel_mps2", .31), ("max_accel_mps2", 0),
    ("max_accel_mps2", -.1), ("max_accel_mps2", False), ("max_accel_mps2", float("nan"))])
def test_invalid_rolling_value_is_refused(key, value):
    with pytest.raises(ValueError):
        make(**{key: value})


@pytest.mark.parametrize("v,a", [(.16, .1), (.30, .30), (.40, .30), (.4, .05)])
def test_valid_rolling_envelope_is_accepted(v, a):
    make(max_v_mps=v, max_accel_mps2=a)


def test_unknown_or_missing_key_is_refused():
    with pytest.raises(ValueError):
        make(max_leg_m=2.)
    config = dict(CONFIG["rolling"])
    del config["enabled"]
    with pytest.raises(ValueError):
        RollingApproach(config, CONFIG["planner"]["controller"], CONFIG["visual_segments"])


@pytest.mark.parametrize("controller,segments", [
    (dict(CONFIG["planner"]["controller"], standoff_m=1.2), None),
    (None, dict(CONFIG["visual_segments"], max_total_commanded_m=3.5)),
    (None, dict(CONFIG["visual_segments"], max_total_commanded_m=0)),
    (None, dict(CONFIG["visual_segments"], max_duration_s=float("nan"))),
    (None, {k: v for k, v in CONFIG["visual_segments"].items() if k != "max_duration_s"})])
def test_inherited_t5_budgets_and_standoff_are_checked(controller, segments):
    with pytest.raises(ValueError):
        make(segments=segments, controller=controller)


def test_status_keeps_the_visual_segments_contract():
    legacy = VisualSegments(CONFIG["visual_segments"], CONFIG["planner"]["controller"], CONFIG["gait_approach"]).update(None, T0)
    rolling = make().update(None, T0)
    assert LEGACY_KEYS <= set(legacy) and LEGACY_KEYS <= set(rolling)
    assert rolling["state"] == "WAITING" and rolling["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    assert (rolling["hardware_authority"], rolling["navigation_ready"], rolling["physical_arrival_verified"],
            rolling["stationary_verified"]) == (False, False, False, False)
    planner = make()
    assert planner.look_once is True and planner.max_age == .6 and planner.measurement is None
    planner.vx = .3  # handoff_zero(command, planner) writes these two attributes
    assert planner.update(None, T0)["proposal"]["vx_mps"] == 0.


def test_cap_constants_match_the_decision():
    assert (ra.V_CAP, ra.A_CAP, ra.MAX_LEG_M, ra.MAX_LEGS, ra.DWELL_S, ra.SAMPLES) == (.40, .30, 2., 4, 1.5, 5)
    assert (ra.ARRIVAL_MIN_M, ra.ARRIVAL_MAX_M, ra.STANDOFF_M, ra.WEAK_MAX_M, ra.WEAK_MAX_S) == (.88, 1.08, 1., .4, 1.)
    assert (ra.SEND_MIN_S, ra.ACK_GAP_S, ra.ACK_LATENCY_S, ra.ACK_WINDOW_S) == (.05, .025, .002, .05)
    assert .88 / 1.10 == pytest.approx(.8) and 1.08 / .90 == pytest.approx(1.2)   # the band guarantees 0.80-1.20 m under a +-10 % bias


# ---------------------------------------------------------------- 2. five fresh samples
def test_five_distinct_frames_decide_and_the_median_is_used():
    rig = Rig(auto=False)
    status = rig.look([1.5, 1.6, 1.4, 1.5])
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 4 and status["proposal"]["vx_mps"] == 0.
    rig.idle(.1)
    status = rig.step(rig.frame(1.55))
    assert status["phase"] == "ADVANCE" and status["visual_range_m"] == 1.5 and status["plan_m"] == pytest.approx(.5)


def test_a_frame_older_than_the_previous_one_is_a_fault():
    rig = Rig(auto=False)
    rig.wait_dwell()
    rig.step(rig.frame(2.))
    status = rig.step(rig.frame(2., age=.3))
    assert status["state"] == "ABORTED" and "out of order" in status["reason"]


def test_repeated_event_with_the_same_stamp_is_one_sample():
    rig = Rig(auto=False)
    rig.wait_dwell()
    frame = rig.frame(2.)
    for _ in range(5):
        status = rig.step(frame)
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 1


@pytest.mark.parametrize("bad", [
    dict(status="recovering", reason="forward_flow_failed"), dict(depth=False), dict(capture_ok=False)])
def test_frames_that_are_not_valid_measurements_are_not_counted(bad):
    rig = Rig(auto=False)
    status = rig.look([2.] * 3 + [2.], **bad)
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 0
    status = rig.look([2.] * 4)
    assert status["stationary_samples"] == 4  # four good frames after the bad ones: still short of five


def test_non_finite_point_is_not_a_sample():
    rig = Rig(auto=False)
    rig.wait_dwell()
    bad = rig.frame(2.)
    bad["body_frame_proposal"]["estimated_point_body_m"][0] = float("nan")
    assert rig.step(bad)["stationary_samples"] == 0


def test_stale_frame_is_not_a_sample():
    rig = Rig(auto=False)
    rig.wait_dwell()
    rig.idle(.6)
    assert rig.step(rig.frame(2., age=.65))["stationary_samples"] == 0
    assert rig.step(rig.frame(2., age=.55))["stationary_samples"] == 1


def test_window_longer_than_two_seconds_drops_the_oldest():
    rig = Rig(auto=False)
    rig.wait_dwell()
    for _ in range(4):
        rig.step(rig.frame(2.))
        rig.idle(.6)
    status = rig.status
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 4  # the 2.0 s window never holds five


def test_distance_spread_over_30_cm_waits_for_a_stable_window():
    rig = Rig(auto=False)
    status = rig.look([3., 3., 3., 3., 3.5])
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 1


def test_identity_change_ends_the_round_as_a_loss():
    rig = Rig(auto=False)
    rig.wait_dwell()
    rig.step(rig.frame(2.))
    status = rig.step(rig.frame(2., target="another"))
    assert status["state"] == "ABORTED" and status["reason"].startswith("target_lost")


def test_timeout_never_plans_from_a_short_window():
    rig = Rig(auto=False)
    status = rig.look([2.] * 4)
    status = rig.idle(8.)
    assert status["state"] == "ABORTED" and status["reason"] == "initial visual measurement timeout"
    assert status["segment_index"] == 0 and rig.apv is False


def test_no_frames_at_all_times_out_at_dwell_plus_five_seconds():
    rig = Rig(auto=False)
    status = rig.run(lambda s: False, limit_s=10.)
    assert status["reason"] == "initial visual measurement timeout" and rig.t - T0 == pytest.approx(6.5, abs=.06)


# ---------------------------------------------------------------- 3. settling
def stopped_rig(distance=3.):
    rig = start(distance)
    rig.walk()
    assert rig.status["phase"] == "SETTLE"
    return rig


def test_dwell_is_1_5_s_of_acknowledged_zero_before_any_frame_counts():
    rig = stopped_rig()
    stopped_at = rig.t
    status = rig.run(lambda s: s["phase"] == "LOOK")
    assert status["zero_ack_since_s"] == pytest.approx(stopped_at + .002)
    assert rig.t - status["zero_ack_since_s"] >= 1.5
    assert status["capture_epoch"] == 1
    # a frame captured before the dwell ended is not a sample, whatever its delivery time
    early = rig.step(event(status["zero_ack_since_s"] + 1.2, 2.))
    assert early["stationary_samples"] == 0


def test_frames_during_braking_are_not_used_for_the_next_look():
    rig = stopped_rig()
    for _ in range(200):
        if rig.status["phase"] == "LOOK":
            break
        rig.step(rig.frame(2., age=.05))  # a tracked, valid frame every tick while the pelvis is still stopping
    assert rig.status["phase"] == "LOOK" and rig.status["stationary_samples"] == 0


def test_a_motion_ack_restarts_the_dwell_and_drops_samples():
    rig = Rig(auto=False)
    rig.wait_dwell()
    rig.step(rig.frame(2.))
    status = rig.step(ack={"vx_mps": .05, "wz_radps": 0., "received_monotonic_s": rig.t + .001})
    assert status["zero_ack_since_s"] is None and status["stationary_samples"] == 0
    status = rig.step(ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": rig.t + TICK + .001})
    assert status["zero_ack_since_s"] == pytest.approx(rig.t + .001)
    assert rig.step(rig.frame(2.))["stationary_samples"] == 0  # captured before the new dwell ended


def test_acknowledgements_that_stop_arriving_break_the_dwell():
    rig = stopped_rig()
    rig.run(lambda s: s["zero_ack_since_s"] is not None)
    stale = rig.ack
    rig.ack = None
    status = rig.idle(.4, ack=stale)
    assert status["zero_ack_since_s"] is None and status["phase"] == "SETTLE"


def test_robot_never_commanded_counts_as_stopped_from_the_first_update():
    planner = make()
    assert planner.update(None, T0)["zero_ack_since_s"] == T0
    rig = Rig(auto=False)
    status = rig.look([1.5] * 5)
    assert status["phase"] == "ADVANCE"


def test_settle_times_out_and_is_terminal_when_zero_is_never_acknowledged():
    rig = stopped_rig()
    for _ in range(140):
        status = rig.step(ack={"vx_mps": .1, "wz_radps": 0., "received_monotonic_s": rig.t + .001})
        if status["state"] == "ABORTED":
            break
    assert status["reason"] == "motion_settle_timeout" and status["proposal"]["vx_mps"] == 0.


# ---------------------------------------------------------------- 4. arrival boundaries
@pytest.mark.parametrize("distance,state,reason", [
    (.5, "ABORTED", "too_close"), (.8, "ABORTED", "too_close"), (.8799, "ABORTED", "too_close"), (.88, "DONE", "estimated_visual_goal"),
    (1., "DONE", "estimated_visual_goal"), (1.08, "DONE", "estimated_visual_goal"), (1.0801, "APPROACH", "rolling_advance"),
    (1.11, "APPROACH", "rolling_advance"), (1.2, "APPROACH", "rolling_advance")])
def test_arrival_band_is_inclusive_and_too_close_is_not_arrival(distance, state, reason):
    rig = Rig(auto=False)
    status = rig.look([distance] * 5)
    assert (status["state"], status["reason"]) == (state, reason)
    assert status["physical_arrival_verified"] is False and status["stationary_verified"] is False


@pytest.mark.parametrize("bearing", [-.6, -.2, 0., .3, .6])
def test_arrival_ignores_bearing_inside_the_band(bearing):
    status = Rig(auto=False).look([1.] * 5, bearing=bearing)
    assert status["state"] == "DONE" and status["proposal"]["vx_mps"] == 0.


@pytest.mark.parametrize("bearing,phase,turns", [(0., "ADVANCE", False), (.05, "ADVANCE", False), (-.06, "ADVANCE", True),
                                                 (.30, "ADVANCE", True), (.301, "ALIGN", True), (-.6, "ALIGN", True)])
def test_a_measured_bearing_steers_the_leg_or_turns_in_place(bearing, phase, turns):
    rig = Rig(auto=False)
    status = rig.look([2.5] * 5, bearing=bearing)
    assert status["phase"] == phase
    assert status["state"] == ("ALIGN" if phase == "ALIGN" else "APPROACH")
    for _ in range(20):
        rig.step(rig.frame(2.5, bearing=0.))
    assert any(s["proposal"]["wz_radps"] for s in rig.log) is turns


def test_arrival_is_decided_by_a_stationary_look_only():
    rig = start(2.5)
    while rig.status["phase"] == "ADVANCE":
        status = rig.step(rig.frame(1.0))  # moving readings inside the band
        assert status["state"] != "DONE"
    assert rig.status["phase"] == "SETTLE" and rig.status["stop_reason"] == "early_visual_stop"
    assert rig.status["state"] != "DONE"


# ---------------------------------------------------------------- 5. leg limits
@pytest.mark.parametrize("distance,plan", [(1.081, .10), (1.09, .10), (1.099, .10), (1.10, .10), (1.2, .2)])
def test_no_dead_zone_above_the_band_a_leg_is_at_least_the_smallest_commandable(distance, plan):
    rig = Rig(auto=False)
    status = rig.look([distance] * 5)
    assert status["phase"] == "ADVANCE" and status["plan_m"] == pytest.approx(plan)
    assert ra.MIN_LEG_M > brake_reserve(0.) and distance - status["plan_m"] >= ra.ARRIVAL_MIN_M
    while rig.status["phase"] == "ADVANCE":
        rig.step(rig.frame(distance))
    assert rig.status["state"] != "ABORTED" and any(s["proposal"]["vx_mps"] > 0 for s in rig.log)


@pytest.mark.parametrize("distance,plan", [(1.5, .5), (2., 1.), (2.5, 1.5), (3., 2.), (3.5, 2.), (9., 2.)])
def test_leg_is_distance_minus_standoff_and_never_over_two_metres(distance, plan):
    status = Rig(auto=False).look([distance] * 5)
    assert status["plan_m"] == pytest.approx(plan) and status["segment_index"] == 1


def test_leg_is_limited_by_the_shared_commanded_budget():
    segments = dict(CONFIG["visual_segments"], max_total_commanded_m=.6)
    status = Rig(auto=False, planner=make(segments=segments)).look([3.] * 5)
    assert status["plan_m"] == pytest.approx(.6)
    segments = dict(CONFIG["visual_segments"], max_total_commanded_m=.05)
    status = Rig(auto=False, planner=make(segments=segments)).look([3.] * 5)
    assert status["state"] == "ABORTED" and status["reason"] == "insufficient_motion_budget"


def test_time_and_commanded_budgets_end_the_task():
    segments = dict(CONFIG["visual_segments"], max_duration_s=3.)
    rig = Rig(auto=False, planner=make(segments=segments))
    assert rig.run(lambda s: False, limit_s=10.)["reason"] == "visual segment time budget"
    segments = dict(CONFIG["visual_segments"], max_total_commanded_m=.4)
    rig = Rig(3., planner=make(segments=segments))
    assert rig.run(lambda s: False, limit_s=40.)["reason"] in ("insufficient_motion_budget", "commanded distance budget")
    assert rig.status["total_commanded_m"] <= .4 + 1e-9


def run_legs(distances, final):
    rig = Rig(auto=False)
    status = rig.look([distances[0]] * 5)
    for later in list(distances[1:]) + [final]:
        assert status["phase"] == "ADVANCE", status
        rig.walk()
        status = rig.look([later] * 5)
    return rig, status


def test_fourth_leg_still_requires_a_final_measurement():
    rig, status = run_legs([1.8, 1.6, 1.4, 1.2], 1.)
    assert status["state"] == "DONE" and status["segment_index"] == 4


def test_fifth_leg_is_forbidden_and_the_leg_limit_is_not_success():
    rig, status = run_legs([1.8, 1.6, 1.4, 1.2], 1.15)
    assert status["state"] == "ABORTED" and status["reason"] == "leg_limit" and status["segment_index"] == 4
    assert status["proposal"]["vx_mps"] == 0.


def test_depth_that_does_not_move_aborts_after_two_legs_without_progress():
    rig = Rig(auto=False)
    status = rig.look([3.] * 5)
    for _ in range(2):
        rig.walk()
        assert rig.status["segment_commanded_m"] >= .15
        status = rig.look([3.] * 5)
    assert status["state"] == "ABORTED" and status["reason"] == "depth_no_progress"


def test_leg_time_limit_stops_a_leg_that_makes_no_progress():
    rig = start(3.)
    n = 0
    while rig.status["phase"] == "ADVANCE" and n < 600:  # acknowledgements keep saying the robot stands still
        rig.step(rig.frame(50.) if n % 3 == 0 else None, ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": rig.t + .002})
        n += 1
    assert rig.status["stop_reason"] == "leg_time" and rig.t - T0 >= 20.
    assert max(s["proposal"]["vx_mps"] for s in rig.log) < .02  # and it never ramped on its own


# ---------------------------------------------------------------- 6. braking and the sender slew
def test_brake_reserve_formula():
    assert brake_reserve(0.) == pytest.approx(.05)
    assert brake_reserve(.4) == pytest.approx(.246)
    assert brake_reserve(.2) == pytest.approx(.136 * .25 + .03 + .05)
    assert brake_reserve(9.) == brake_reserve(.4) and brake_reserve(-.4) == brake_reserve(.4)
    assert brake_reserve(.4) - (.136 + .15 * .4) == pytest.approx(.05)  # measured stop + latency + margin


def walked_out(distance):
    rig = start(distance)
    while rig.status["phase"] == "ADVANCE":
        rig.step(rig.frame(50.) if len(rig.log) % 3 == 0 else None)
    return rig


@pytest.mark.parametrize("distance,leg,peak", [(1.10, .10, .17), (1.15, .15, .21), (3., 2., .40)])
def test_the_commanded_area_is_the_leg_triangular_when_short_trapezoidal_when_long(distance, leg, peak):
    rig = walked_out(distance)
    speeds = [s["proposal"]["vx_mps"] for s in rig.log]
    assert rig.status["stop_reason"] == "planned_stop" and rig.status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    assert rig.status["segment_commanded_m"] == pytest.approx(leg, abs=.002)
    assert max(speeds) == pytest.approx(peak, abs=.015)
    drops = [a - b for a, b in zip(speeds, speeds[1:]) if a > b]
    assert max(drops) <= .30 * TICK + .002, "braking is a ramp, not a step from cruise"


def test_sender_slew_is_the_c6_formula_at_nominal_timing():
    rig = start(3.)
    rig.idle(1.)
    ramp = [s["proposal"]["vx_mps"] for s in rig.log[-20:]]
    assert [round(b - a, 9) for a, b in zip(ramp, ramp[1:])] == [.0138] * 19  # 0.30 * (0.050 - 0.002 - 0.002 s)


@pytest.mark.parametrize("seed", range(6))
def test_sender_increment_never_exceeds_the_slew_formula_under_jitter(seed):
    """Random tick spacing, ack latency and lost acknowledgements: every increase over the acknowledged speed is at
    most 0.30 * clamp(now - ack_received - 0.002, 0, 0.050)."""
    rng = random.Random(seed)
    rig = start(3.)
    last = rig.ack
    increases = 0
    for n in range(160):
        rig.t += rng.uniform(-.02, .02)
        arg = last if rng.random() < .2 else rig.ack  # this tick's acknowledgement did not arrive
        status = rig.step(rig.frame(50.) if n % 3 == 0 else None, ack=arg)
        last = arg
        if rig.status["phase"] != "ADVANCE":
            break
        inc = status["proposal"]["vx_mps"] - rig.p.held_vx
        assert inc <= .30 * min(max(rig.t - rig.p.ack_recv - .002, 0.), .05) + 1e-12
        assert status["proposal"]["vx_mps"] <= .40 + 1e-12
        increases += inc > 0
        rig.ack["received_monotonic_s"] = rig.t + rng.uniform(.0005, .01)
    assert increases > 20


def test_effective_acceleration_and_speed_never_pass_the_caps():
    rig = start(3.)
    rig.walk()
    speeds = [s["proposal"]["vx_mps"] for s in rig.log]
    assert max(speeds) <= .40 + 1e-12 and min(speeds) >= 0.
    ups = [b - a for a, b in zip(speeds, speeds[1:]) if b > a]
    assert max(ups) / TICK <= .30 + 1e-9
    assert statistics.mean(ups) / TICK == pytest.approx(.276, abs=.003)


def test_the_profile_solver_matches_its_staircase():
    h, step = .05, .015
    for remaining in (0., .0004, .02, .1, .5):
        x = ra.profile_speed(remaining, step, h, .4)
        area = h * sum(max(x - k * step, 0.) for k in range(60))
        assert area <= remaining + 1e-9 and (x == .4 or area == pytest.approx(remaining, abs=1e-6))
    assert ra.profile_speed(-1., step, h, .4) == 0.


def test_lower_speed_cap_is_obeyed():
    rig = Rig(auto=False, max_v_mps=.2)
    rig.look([3.] * 5)
    rig.walk()
    assert max(s["proposal"]["vx_mps"] for s in rig.log) == pytest.approx(.2)


# ---------------------------------------------------------------- 7. observations while moving
def test_moving_readings_can_only_shorten_a_leg():
    far, near = start(3.), start(3.)
    plan = far.status["plan_m"]
    far.walk(reported=50.)
    near.walk(reported=lambda rig: rig.true_distance)
    assert far.status["plan_m"] == plan and far.status["stop_reason"] == "planned_stop"
    assert far.status["segment_commanded_m"] >= near.status["segment_commanded_m"]
    assert near.status["stop_reason"] == "early_visual_stop"
    assert near.status["segment_commanded_m"] < far.status["segment_commanded_m"]


def test_reading_at_or_below_0_8_stops_at_once_without_three_samples():
    rig = start(3.)
    rig.idle(.5)
    status = rig.step(rig.frame(.8))
    assert status["phase"] == "SETTLE" and status["proposal"]["vx_mps"] == 0. and status["stop_reason"] == "early_visual_stop"


def test_bearing_over_0_30_rad_stops_and_remeasures():
    rig = start(3.)
    rig.idle(.5)
    assert rig.step(rig.frame(2.8, bearing=.29))["phase"] == "ADVANCE"
    status = rig.step(rig.frame(2.8, bearing=.31))
    assert status["phase"] == "SETTLE" and status["stop_reason"] == "bearing_exceeded"


def test_moving_frames_are_compensated_by_the_commanded_motion_since_capture():
    def at_cruise():
        rig = start(3.)
        rig.idle(1.6)
        rig.idle(.4, track=False)
        assert rig.status["proposal"]["vx_mps"] == pytest.approx(.4)
        return rig
    def target(age):
        rig = at_cruise()
        for _ in range(3):
            status = rig.step(rig.frame(1.9, age=age))
        return status["leg_target_m"], status["segment_commanded_m"]
    (old, walked_old), (new, walked_new) = target(.3), target(.05)
    assert walked_old == pytest.approx(walked_new)
    assert new - old == pytest.approx(1.05 * .4 * .25, abs=.02)   # an older 1.9 m has had more commanded motion since


def test_moving_readings_shorten_the_leg_and_the_robot_brakes_into_it():
    rig = start(3.)
    rig.walk(reported=lambda r: r.true_distance - .5)     # the camera says the target is half a metre nearer
    assert rig.status["stop_reason"] == "early_visual_stop" and rig.status["leg_target_m"] < 1.7
    assert rig.status["segment_commanded_m"] == pytest.approx(rig.status["leg_target_m"], abs=.03)


def test_a_passing_short_reading_does_not_cut_the_leg_for_good():
    rig = start(3.)
    rig.idle(1.6)
    for _ in range(2):
        status = rig.step(rig.frame(1.9, age=.05))
    short = status["leg_target_m"]
    for _ in range(3):
        rig.idle(.1, track=False)
        status = rig.step(rig.frame(rig.true_distance, age=.05))
    assert short < 1.5 and status["leg_target_m"] > 1.9 and status["leg_target_m"] <= status["plan_m"]


@pytest.mark.parametrize("distance,bias", [(2.5, 1.1), (2., 1.1)])
def test_positive_depth_bias_triggers_an_early_stop(distance, bias):
    rig = Rig(distance, bias)
    rig.run(lambda s: s["phase"] == "SETTLE")
    first_leg = rig.status
    assert first_leg["stop_reason"] == "early_visual_stop"
    assert first_leg["segment_commanded_m"] < first_leg["plan_m"] - .05 and first_leg["leg_target_m"] < first_leg["plan_m"]
    rig.run(lambda s: False)
    assert rig.status["state"] == "DONE" and rig.true_distance >= .8


def test_negative_depth_bias_requests_another_leg():
    rig = Rig(3., .9)
    rig.run(lambda s: s["phase"] == "SETTLE")
    rig.run(lambda s: False)
    assert rig.status["state"] == "DONE" and rig.status["segment_index"] == 2
    assert .8 <= rig.true_distance <= 1.2


def test_strict_mode_stops_on_the_first_explicit_loss_and_keeps_its_reason():
    rig = start(3.)
    rig.idle(.4)
    status = rig.step(rig.frame(2.9, status="recovering", reason="forward_flow_failed"))
    assert status["phase"] == "SETTLE" and status["proposal"]["vx_mps"] == 0.
    assert status["stop_reason"] == "strict_loss: forward_flow_failed" and status["first_loss_reason"] == "forward_flow_failed"
    status = rig.step(rig.frame(2.9, status="lost_latched"))
    assert status["first_loss_reason"] == "forward_flow_failed"  # the latch has no reason of its own
    status = rig.idle(8.)
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost: forward_flow_failed"


def weak_rig(speed_wait, **config):
    """A non-strict leg, `speed_wait` seconds into the ramp, then an explicit soft loss; returns (rig, last tracked stamp)."""
    rig = start(3., strict=False, **config)
    rig.idle(speed_wait)
    tracked = rig.t + TICK - .1
    rig.step(rig.frame(2.9))
    return rig, tracked


def evidence_for(rig, **kw):
    return dict({"ok": True, "capture_s": rig.t + TICK - .1, "target_id": "t"}, **kw)


def test_weak_cruise_stops_on_the_distance_limit_counted_from_the_last_tracked_capture():
    rig, tracked = weak_rig(1.5)
    status = rig.step(rig.frame(2.5, status="recovering", reason="geometry_gate"), evidence=evidence_for(rig))
    assert status["weak"] and status["phase"] == "ADVANCE"
    v = status["proposal"]["vx_mps"]
    while rig.status["phase"] == "ADVANCE":
        assert rig.status["proposal"]["vx_mps"] <= v + 1e-12  # never faster while weak
        rig.step(evidence=evidence_for(rig))
    assert rig.status["stop_reason"] == "weak_budget"
    commanded = rig.p.total_m - rig.p._total_at(tracked)
    assert 1.05 * commanded + brake_reserve(.4) <= .40 + 1.05 * .4 * TICK + 1e-9


@pytest.mark.parametrize("commanded,ok", [(.100, True), (.1066, True), (.1068, False), (.110, False), (.30, False)])
def test_weak_distance_limit_arithmetic_at_cruise(commanded, ok):
    """1.05 * (commanded since the last tracked capture + 0.4 m/s * 0.10 s guard) + B(0.40) must stay under 0.40 m."""
    planner = make(strict_loss_stop=False)
    planner.history.extend([(T0, 0.), (T0 + .3, commanded)])
    planner.total_m, planner.tracked_capture_s = commanded, T0
    assert planner._weak_ok(.4, None, T0 + .3) is ok


@pytest.mark.parametrize("since,ok", [(.5, True), (.89, True), (.90, False), (.95, False)])
def test_weak_time_limit_is_one_second_from_capture_less_the_prospective_guard(since, ok):
    planner = make(strict_loss_stop=False)
    planner.history.extend([(T0, 0.), (T0 + since, 0.)])
    planner.tracked_capture_s = T0
    assert planner._weak_ok(0., None, T0 + since) is ok


def test_weak_slow_leg_stops_on_the_one_second_limit_counted_from_capture_not_from_the_verdict():
    rig, tracked = weak_rig(.3)
    rig.step(rig.frame(2.9, status="recovering", reason="geometry_gate"), evidence=evidence_for(rig))
    while rig.status["phase"] == "ADVANCE":
        rig.step(evidence=evidence_for(rig))
    assert rig.status["stop_reason"] == "weak_budget"
    assert rig.t - tracked == pytest.approx(.9, abs=.06)  # 1.00 s minus the 0.10 s prospective guard


BAD_EVIDENCE = {
    "missing": lambda rig: None, "not ok": lambda rig: evidence_for(rig, ok=False),
    "stale": lambda rig: evidence_for(rig, capture_s=rig.t - .5), "other target": lambda rig: evidence_for(rig, target_id="other"),
    "ok is not a bool": lambda rig: evidence_for(rig, ok="yes"), "no capture time": lambda rig: {"ok": True}}


@pytest.mark.parametrize("kind", sorted(BAD_EVIDENCE))
def test_continuing_after_an_explicit_loss_needs_fresh_positive_evidence(kind):
    rig, _ = weak_rig(1.)
    status = rig.step(rig.frame(2.5, status="recovering", reason="forward_flow_failed"), evidence=BAD_EVIDENCE[kind](rig))
    assert status["phase"] == "SETTLE" and status["proposal"]["vx_mps"] == 0.
    rig, _ = weak_rig(1.)
    status = rig.step(rig.frame(2.5, status="recovering", reason="forward_flow_failed"), evidence=evidence_for(rig))
    assert status["phase"] == "ADVANCE" and status["proposal"]["vx_mps"] > 0 and status["weak"]


def test_healthy_camera_and_worker_alone_do_not_authorise_continuation_after_a_loss():
    rig, _ = weak_rig(1.)
    status = rig.step(rig.frame(2.5, status="lost", reason="insufficient_consistent_features"))
    assert status["phase"] == "SETTLE" and status["stop_reason"] == "weak_budget"


def test_a_verdict_gap_stops_in_strict_mode_and_is_budgeted_in_non_strict_mode():
    strict = start(3., strict=True)
    strict.idle(1.2, track=False)
    strict.run(lambda s: s["phase"] == "SETTLE", limit_s=2.)
    assert strict.status["stop_reason"] == "strict_loss: verdict_gap"
    assert strict.status["proposal"]["vx_mps"] == strict.status["proposal"]["wz_radps"] == 0.
    loose = start(3., strict=False)
    loose.idle(.9, track=False)
    loose.run(lambda s: s["phase"] == "SETTLE", limit_s=2.)
    assert loose.status["stop_reason"] == "weak_budget"


@pytest.mark.parametrize("reason,verdict", [
    ("forward_flow_failed", "weak"), ("backward_flow_failed", "weak"), ("insufficient_consistent_features", "weak"),
    ("insufficient_features_after_update", "weak"), ("affine_estimation_failed", "weak"), ("geometry_gate", "weak"),
    ("object_outside_image", "gone"), ("appearance_mismatch", "gone"), ("input_quality", "fault"),
    ("stale_or_future", "fault"), ("out_of_order_input", "fault"), ("image_size_changed", "fault"),
    ("never_seen_before", "fault"), (None, "fault")])
def test_reason_mapping_and_unknown_reasons_fail_closed(reason, verdict):
    assert classify_track({"status": "lost", "reason": reason})[0] == verdict


def test_gap_reason_depends_on_order_and_latched_needs_a_first_loss():
    assert classify_track({"status": "lost", "reason": "out_of_order_or_gap", "order_valid": True})[0] == "weak"
    assert classify_track({"status": "lost", "reason": "out_of_order_or_gap", "order_valid": False})[0] == "fault"
    assert classify_track({"status": "lost", "reason": "out_of_order_or_gap"})[0] == "fault"
    assert classify_track({"status": "lost_latched"})[0] == "fault"
    assert classify_track({"status": "lost_latched"}, "forward_flow_failed") == ("weak", "forward_flow_failed")
    assert classify_track({"status": "lost_latched"}, "object_outside_image")[0] == "gone"
    assert classify_track({"status": "recovering", "reason": "forward_flow_failed"})[0] == "weak"
    assert classify_track({"status": "tracked"})[0] == "tracked" and classify_track({"status": "mystery"})[0] == "fault"


@pytest.mark.parametrize("reason", ["object_outside_image", "appearance_mismatch"])
def test_hard_appearance_failure_leaves_the_image_and_identity_change_stop_for_good(reason):
    rig = start(3., strict=False)
    rig.idle(.4)
    status = rig.step(rig.frame(2.9, status="lost", reason=reason), evidence=evidence_for(rig))
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost: " + reason
    rig = start(3., strict=False)
    rig.idle(.4)
    status = rig.step(rig.frame(2.9, target="another"))
    assert status["state"] == "ABORTED" and status["proposal"]["vx_mps"] == 0.


# ---------------------------------------------------------------- 8. cancellation, faults, terminal states
def test_cancel_has_priority_over_a_goal_on_the_same_tick():
    rig = Rig(auto=False)
    rig.look([1.])
    for _ in range(3):
        rig.idle(.1)
        rig.step(rig.frame(1.))
    rig.idle(.1)
    status = rig.step(rig.frame(1.), cancelled=True)
    assert status["state"] == "ABORTED" and status["reason"] == "cancelled"
    rig = Rig(auto=False)
    rig.look([1.] * 4)
    status = rig.step(rig.frame(1.), cancelled=True)
    assert status["state"] == "ABORTED" and status["reason"] == "cancelled"


def test_cancel_while_walking_is_zero_on_that_tick():
    rig = start(3.)
    rig.idle(1.)
    assert rig.status["proposal"]["vx_mps"] > 0
    status = rig.step(cancelled=True)
    assert status["state"] == "ABORTED" and status["proposal"]["vx_mps"] == 0. and status["reason"] == "cancelled"


@pytest.mark.parametrize("over,reason", [
    (dict(hard_fault="sensor: boom"), "rolling_fault: sensor: boom"),
    (dict(worker_progress_s=-1.), "rolling_fault: worker_stalled"),
    (dict(worker_progress_s=None), "rolling_fault: worker_progress_missing"),
    (dict(camera_capture_s=None), "rolling_fault: camera_missing"),
    (dict(camera_timeouts=2), "rolling_fault: camera_rpc_timeouts"),
    (dict(camera_timeouts=-1), "rolling_fault: invalid camera_timeouts"),
    (dict(camera_timeouts=True), "rolling_fault: invalid camera_timeouts"),
    (dict(ack={"vx_mps": .1, "wz_radps": .6, "received_monotonic_s": 1.}), "rolling_fault: invalid ack"),
    (dict(ack={"vx_mps": .1, "wz_radps": float("nan"), "received_monotonic_s": 1.}), "rolling_fault: invalid ack"),
    (dict(ack={"vx_mps": -.1, "wz_radps": 0., "received_monotonic_s": 1.}), "rolling_fault: invalid ack"),
    (dict(ack={"vx_mps": .5, "wz_radps": 0., "received_monotonic_s": 1.}), "rolling_fault: invalid ack"),
    (dict(ack={"vx_mps": float("nan"), "wz_radps": 0., "received_monotonic_s": 1.}), "rolling_fault: invalid ack")])
def test_fault_has_priority_over_the_speed_ramp(over, reason):
    rig = start(3.)
    rig.idle(.8)
    assert rig.status["proposal"]["vx_mps"] > 0
    if "worker_progress_s" in over and over["worker_progress_s"] == -1.:
        over["worker_progress_s"] = rig.t + TICK - .6
    status = rig.step(**over)
    assert status["state"] == "ABORTED" and status["reason"] == reason and status["proposal"]["vx_mps"] == 0.


def test_perception_error_event_is_terminal():
    rig = start(3.)
    status = rig.step({"error": "RuntimeError('inference worker stopped')"})
    assert status["state"] == "ABORTED" and status["reason"].startswith("rolling_fault") and status["proposal"]["vx_mps"] == 0.


@pytest.mark.parametrize("age,expect", [(.29, "ADVANCE"), (.30, "SETTLE"), (.44, "SETTLE"), (.45, "ABORTED")])
def test_camera_age_two_stage_watchdog(age, expect):
    rig = start(3.)
    rig.idle(.8)
    status = rig.step(camera_capture_s=rig.t + TICK - age)
    assert status["phase"] == expect
    if expect == "SETTLE":
        assert status["stop_reason"] == "camera_stale" and status["proposal"]["vx_mps"] == 0.
        # the leg is discarded: no new walking until five new stationary frames
        rig.idle(3.)
        assert rig.status["phase"] in ("SETTLE", "LOOK") and rig.status["proposal"]["vx_mps"] == 0.


def test_stale_camera_while_looking_discards_the_window_and_missing_camera_never_plans():
    rig = Rig(auto=False)
    rig.wait_dwell()
    rig.step(rig.frame(2.))
    status = rig.step(rig.frame(2.), camera_capture_s=rig.t + TICK - .35)
    assert status["phase"] == "LOOK" and status["stationary_samples"] == 0
    rig = Rig(auto=False)
    rig.idle(1.7, camera_capture_s=None)
    for _ in range(5):
        status = rig.step(rig.frame(2.), camera_capture_s=None)
        rig.idle(.1, camera_capture_s=None)
    assert status["phase"] == "LOOK" and status["proposal"]["vx_mps"] == 0. and status["stationary_samples"] == 0


def test_worker_progress_must_exist_before_a_look_can_plan():
    rig = Rig(auto=False)
    rig.idle(1.7, worker_progress_s=None)
    for _ in range(5):
        status = rig.step(rig.frame(2.), worker_progress_s=None)
        rig.idle(.1, worker_progress_s=None)
    assert status["phase"] == "LOOK" and status["segment_index"] == 0 and status["stationary_samples"] == 0


def test_worker_stall_while_stopped_is_terminal_too():
    rig = Rig(auto=False)
    rig.idle(.5)
    status = rig.step(worker_progress_s=rig.t + TICK - .6)
    assert status["state"] == "ABORTED" and status["reason"] == "rolling_fault: worker_stalled"


@pytest.mark.parametrize("make_terminal", ["done", "aborted"])
def test_terminal_is_idempotent(make_terminal):
    rig = Rig(auto=False)
    if make_terminal == "done":
        first = rig.look([1.] * 5)
        assert first["state"] == "DONE"
    else:
        first = rig.step(cancelled=True)
    for i in range(30):
        status = rig.step(rig.frame(3.), cancelled=bool(i % 2))
        assert (status["state"], status["reason"], status["phase"]) == (first["state"], first["reason"], first["phase"])
        assert status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and status["segment_index"] == first["segment_index"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_invalid_control_clock_is_terminal(bad):
    planner = make()
    planner.update(None, T0)
    status = planner.update(None, bad)
    assert status["state"] == "ABORTED" and status["reason"] == "invalid control clock"


def test_clock_going_backwards_or_a_long_gap_is_terminal():
    planner = make()
    planner.update(None, T0)
    assert planner.update(None, T0 - .01)["reason"] == "invalid control clock"
    planner = make()
    planner.update(None, T0)
    assert planner.update(None, T0 + .26)["reason"] == "visual segment control gap"


def test_no_lateral_reverse_or_yaw_command_through_a_straight_walk():
    for strict in (True, False):
        rig = Rig(3., strict=strict)
        rig.run(lambda s: False)
        assert rig.status["state"] == "DONE"
        for status in rig.log:
            assert set(status["proposal"]) == {"vx_mps", "wz_radps"}
            assert status["proposal"]["wz_radps"] == 0. and status["proposal"]["vx_mps"] >= 0.
            assert status["proposal"]["vx_mps"] <= .40


def test_ack_out_of_order_is_a_fault_and_a_repeated_ack_is_not_a_new_command():
    rig = start(3.)
    rig.idle(.5)
    old = dict(rig.ack, received_monotonic_s=rig.ack["received_monotonic_s"] - 1.)
    assert rig.step(ack=old)["reason"] == "rolling_fault: ack out of order"
    rig = start(3.)
    rig.idle(.5)
    same = rig.ack
    rig.step(ack=same)
    before = rig.status["total_commanded_m"]
    rig.step(ack=same)
    assert rig.status["total_commanded_m"] - before == pytest.approx(rig.p.held_vx * TICK, abs=1e-9)


# ---------------------------------------------------------------- ACK-relative sender schedule (F2)
def poll(rig, now, ack=None, **over):
    """One more update of the planner at `now`, outside the Rig's 20 Hz clock."""
    args = dict(camera_capture_s=now - .02, camera_timeouts=0, worker_progress_s=now - .01, ack=ack or rig.ack, evidence=None)
    args.update(over)
    return rig.p.update(None, now, args.pop("cancelled", False), **args)


def test_a_command_of_the_walk_is_due_after_the_ack_and_after_the_last_send():
    rig = start(3.)
    rig.idle(.3)
    last, ack = rig.t, rig.ack
    assert rig.p.last_send == last and ack["received_monotonic_s"] == pytest.approx(last + .002)
    held = poll(rig, last + .010)                                       # 10 ms later: neither 50 ms since the send nor 25 ms since the ack
    assert held["send"] is False and held["send_due_s"] == pytest.approx(last + .05) and held["last_send_s"] == last
    assert held["proposal"]["vx_mps"] == ack["vx_mps"], "a held command keeps the acknowledged speed"
    slow = dict(ack, received_monotonic_s=last + .05)                   # the same command, acknowledged 50 ms after it went out
    held = poll(rig, last + .06, ack=slow)
    assert held["send"] is False and held["send_due_s"] == pytest.approx(last + .075)
    go = poll(rig, last + .075, ack=slow)
    assert go["send"] is True and go["send_due_s"] is None and rig.p.last_send == pytest.approx(last + .075)
    assert go["proposal"]["vx_mps"] == pytest.approx(ack["vx_mps"] + .3 * (.025 - .002))   # 0.0069 m/s, not 0.015


@pytest.mark.parametrize("ack_latency,spacing,step", [(.002, .05, .3 * .046), (.025, .05, .3 * .023), (.05, .075, .3 * .023), (.1, .125, .3 * .023)])
def test_nominal_spacing_and_increment_follow_the_ack_latency(ack_latency, spacing, step):
    rig = start(3.)
    rig.idle(.3)
    last, ack = rig.t, rig.ack
    acked = dict(ack, received_monotonic_s=last + ack_latency)
    now = last + max(.05, ack_latency + .025)
    assert now - last == pytest.approx(spacing)
    status = poll(rig, now, ack=acked)
    assert status["send"] is True and status["proposal"]["vx_mps"] - ack["vx_mps"] == pytest.approx(step, abs=1e-9)


def test_a_stop_is_never_held_whatever_the_due_time():
    for why in ("camera", "fault", "cancel"):
        rig = start(3.)
        rig.idle(.3)
        now = rig.t + .01
        over = {"camera": dict(camera_capture_s=now - .31), "fault": dict(hard_fault="sensor: down"), "cancel": dict(cancelled=True),
                }[why]
        status = poll(rig, now, **over)
        assert status["send"] is True and status["proposal"]["vx_mps"] == 0. and status["phase"] != "ADVANCE", why


def test_nothing_is_held_outside_the_walk():
    rig = Rig(3., auto=False)
    status = rig.step()
    assert status["phase"] == "LOOK" and status["send"] is True
    for _ in range(40):
        assert rig.step()["send"] is True


# ---------------------------------------------------------------- the whole 3 m walk with an ideal plant
def walk_all(distance, bias, **kw):
    rig = Rig(distance, bias, **kw)
    status = rig.run(lambda s: False, limit_s=90.)
    return rig, status


def test_unbiased_three_metre_walk_is_one_leg_inside_the_band_in_under_12_s():
    rig, status = walk_all(3., 1.)
    assert status["state"] == "DONE" and status["reason"] == "estimated_visual_goal"
    assert status["segment_index"] == 1, "one leg is enough: min(3.0 - 1.0, 2.0 m cap) = 2.0 m"
    assert .8 <= rig.true_distance <= 1.2 and rig.true_distance == pytest.approx(1.0, abs=.04)
    assert rig.t - T0 < 12.
    assert status["total_commanded_m"] < 3.0
    print("3 m ideal walk: %.2f s, %.3f m left, commanded %.3f m" % (rig.t - T0, rig.true_distance, status["total_commanded_m"]))


@pytest.mark.parametrize("delay_s", [.15, .25])
def test_three_metre_walk_time_arithmetic(delay_s):
    """1.50 s dwell + ~0.8 s for five frames, the ramp, cruise and braking ramp, then the dwell and five frames again."""
    rig, status = walk_all(3., 1., result_delay_s=delay_s)
    assert status["state"] == "DONE" and rig.t - T0 < 12.
    legs = [s for s in rig.log if s["phase"] == "ADVANCE"]
    walking_s = len(legs) * TICK
    ramp_s = .4 / ((.4 / 29) / TICK)  # 29 ticks of 0.0138 m/s reach 0.40 m/s
    plan = 2.
    brake_s = .4 / .3
    cruise_s = (plan - .5 * .4 * (ramp_s + brake_s)) / .4
    assert walking_s == pytest.approx(ramp_s + cruise_s + brake_s, abs=.3)
    first_look = next(i for i, s in enumerate(rig.log) if s["phase"] == "ADVANCE") * TICK
    last_look = rig.t - T0 - first_look - walking_s
    assert 1.5 < first_look < 3.2 and 1.5 < last_look < 3.8  # dwell plus five frames at 6 Hz plus the 0.15 s result delay


@pytest.mark.parametrize("distance", [2., 2.5, 3.])
@pytest.mark.parametrize("bias", [.9, 1., 1.1])
def test_ideal_plant_never_walks_into_the_target_or_past_the_budgets(distance, bias):
    rig, status = walk_all(distance, bias)
    assert status["state"] == "DONE", (distance, bias, status["reason"])
    assert status["segment_index"] <= 4 and status["total_commanded_m"] <= 3.
    assert rig.true_distance > .6
    print("D=%.1f bias=%.2f legs=%d true_end=%.3f t=%.1f s" % (distance, bias, status["segment_index"], rig.true_distance, rig.t - T0))


# ---------------------------------------------------------------- D36: steering, ALIGN, dual-axis dwell
def turn(rig):
    return sum(s["proposal"]["wz_radps"] for s, after in zip(rig.log, rig.log[1:]) if s["send"]) * TICK


@pytest.mark.parametrize("bearing", [.06, .15, -.15, .29, -.29])
def test_one_yaw_pulse_of_the_measured_bearing_while_walking_slowly(bearing):
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=bearing)
    while rig.status["phase"] == "ADVANCE":
        rig.step(rig.frame(50.) if rig.n % 3 == 0 else None)
        rig.n += 1
    rows = [s["proposal"] for s in rig.log]
    yaw = [r["wz_radps"] for r in rows]
    assert turn(rig) == pytest.approx(bearing, abs=.01) and rig.status["turn_commanded_rad"] == pytest.approx(bearing, abs=.005)
    assert all(w * bearing >= 0 for w in yaw) and max(abs(w) for w in yaw) <= .20 + 1e-12
    assert max(abs(b - a) for a, b in zip(yaw, yaw[1:])) <= .048 + 1e-9, "the receiver's 1 rad/s^2 over the send interval"
    assert all(r["vx_mps"] <= .20 + 1e-12 for r in rows if r["wz_radps"])
    pulse = [i for i, w in enumerate(yaw) if w]
    assert pulse == list(range(pulse[0], pulse[-1] + 1)) and max(r["vx_mps"] for r in rows[pulse[-1]:]) > .3
    assert rig.status["segment_commanded_m"] == pytest.approx(2., abs=.002)


def align_to_the_end(rig):
    while rig.status["phase"] == "ALIGN":
        rig.step(rig.frame(3., bearing=.5) if rig.n % 3 == 0 else None)
        rig.n += 1


def test_a_large_bearing_turns_in_place_settles_and_looks_again_once():
    rig = Rig(auto=False)
    status = rig.look([3.] * 5, bearing=.5)
    assert status["phase"] == "ALIGN" and status["state"] == "ALIGN" and status["segment_index"] == 0
    align_to_the_end(rig)
    assert rig.status["phase"] == "SETTLE" and rig.status["stop_reason"] == "align_done"
    assert turn(rig) == pytest.approx(.5, abs=.01)
    assert max(abs(s["proposal"]["wz_radps"]) for s in rig.log) == pytest.approx(.45) and not any(s["proposal"]["vx_mps"] for s in rig.log)
    assert rig.look([3.] * 5)["phase"] == "ADVANCE"                       # converged: walk
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=.5)
    align_to_the_end(rig)
    status = rig.look([3.] * 5, bearing=.5)
    assert status["state"] == "ABORTED" and status["reason"] == "look_once alignment not converged"


def test_a_leg_too_short_to_hold_the_pulse_turns_in_place_first():
    planner = make()
    assert planner.forward_after_steer_s(.30, .10) < ra.FORWARD_MIN_S <= planner.forward_after_steer_s(.06, .10)
    assert planner.forward_after_steer_s(.30, 2.) > 1.
    assert Rig(auto=False).look([1.10] * 5, bearing=.30)["phase"] == "ALIGN"


def test_a_turn_that_never_finishes_times_out():
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=.5)
    n = 0
    while rig.status["phase"] == "ALIGN" and n < 200:     # the owner keeps acknowledging a standing robot
        rig.step(rig.frame(3., bearing=.5) if n % 3 == 0 else None, ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": rig.t + .002})
        n += 1
    assert rig.status["stop_reason"] == "align_time" and rig.status["phase"] == "SETTLE" and n == pytest.approx(100, abs=2)


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("bearing", [.2, .5])
def test_losing_the_track_while_turning_stops_at_once(strict, bearing):
    rig = Rig(auto=False, strict=strict)
    rig.look([3.] * 5, bearing=bearing)
    for _ in range(8):
        rig.step()
    assert rig.status["proposal"]["wz_radps"] > 0
    status = rig.step(rig.frame(3., status="recovering", reason="forward_flow_failed"), evidence=evidence_for(rig))
    assert status["phase"] == "SETTLE" and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and status["send"] is True
    assert status["stop_reason"] == ("strict_loss" if strict else "steer_loss") + ": forward_flow_failed"


@pytest.mark.parametrize("why", ["camera", "cancel", "fault", "close"])
def test_a_safety_zero_in_a_turn_is_never_held(why):
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=.2)
    for _ in range(8):
        rig.step()
    now = rig.t + .01
    over = {"camera": dict(camera_capture_s=now - .31), "cancel": dict(cancelled=True), "fault": dict(hard_fault="x"), "close": dict()}[why]
    args = dict(camera_capture_s=now - .02, camera_timeouts=0, worker_progress_s=now - .01, ack=rig.ack, evidence=None)
    args.update(over)
    near = event(now - .05, .85, bearing=.1) if why == "close" else None
    status = rig.p.update(near, now, args.pop("cancelled", False), **args)
    assert status["send"] is True and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and status["phase"] not in ra.MOTION


def test_the_dwell_needs_acknowledged_zero_on_both_axes():
    rig = Rig(auto=False)
    rig.wait_dwell()
    status = rig.step(ack={"vx_mps": 0., "wz_radps": .05, "received_monotonic_s": rig.t + .001})
    assert status["zero_ack_since_s"] is None
    status = rig.step(ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": rig.t + TICK + .001})
    assert status["zero_ack_since_s"] == pytest.approx(rig.t + .001)


def test_the_old_command_is_integrated_up_to_the_reply_and_the_new_one_after_it():
    planner = make()
    planner.update(None, T0)
    planner.update(None, T0 + .05, ack={"vx_mps": .2, "wz_radps": .1, "received_monotonic_s": T0 + .03})
    assert planner.total_m == pytest.approx(.2 * .02) and planner.turned == pytest.approx(.1 * .02)
    planner.update(None, T0 + .10, ack={"vx_mps": .1, "wz_radps": 0., "received_monotonic_s": T0 + .09})
    assert planner.total_m == pytest.approx(.2 * .02 + .2 * .04 + .1 * .01) and planner.turned == pytest.approx(.1 * .06)


def test_a_turn_in_place_is_not_counted_as_a_leg_without_progress():
    rig = Rig(auto=False)
    rig.look([3.] * 5)
    rig.walk()
    assert rig.look([3.] * 5, bearing=.5)["phase"] == "ALIGN" and rig.p.no_progress == 1
    align_to_the_end(rig)
    assert rig.look([3.] * 5)["phase"] == "ADVANCE" and rig.p.no_progress == 1
    rig.walk()
    assert rig.look([3.] * 5)["reason"] == "depth_no_progress"
