"""W2a: RollingApproach. Eight groups: configuration, five fresh samples, settling, arrival boundaries, leg limits,
braking, moving observations, cancellation and faults; then whole walks, turns and visual feedback with dropped frames.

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

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())
T0 = 100.
TICK = .05


def make(controller=None, **rolling):
    return RollingApproach(dict(CONFIG["rolling"], **rolling), controller or CONFIG["planner"]["controller"])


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

    def __init__(self, distance=3., bias=1., auto=True, planner=None, result_delay_s=.15, **config):
        self.result_delay_s = result_delay_s
        self.p = planner or make(**config)
        self.d0, self.bias, self.auto = distance, bias, auto
        self.t = T0 - TICK
        self.walked = self.speed = self.cmd = self.v0 = 0.
        self.trail = [(self.t, 0.)]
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
            self.trail.append((self.t, self.walked))
            while self.auto and self.next_frame <= self.t + 1e-9:
                self.captured.append(self.next_frame)
                self.due.append((self.next_frame, self.next_frame + self.result_delay_s, self.bias * (self.d0 - self.walked)))
                self.next_frame += 1 / 6

    def frame(self, distance=None, age=.1, **kw):
        """A frame for the next tick. Without a distance it is the true one at its capture."""
        stamp = self.t + TICK - age
        if distance is None:
            distance = self.d0 - next((w for t, w in reversed(self.trail) if t <= stamp + 1e-9), 0.)
        return event(stamp, distance, **kw)

    def captured_event(self, stamp, distance):
        return event(stamp, distance)

    def step(self, ev=None, **over):
        self.physics()
        if ev is None and self.auto:
            ready = [d for d in self.due if d[1] <= self.t + 1e-9]
            self.due = [d for d in self.due if d[1] > self.t + 1e-9]
            ev = self.captured_event(ready[-1][0], ready[-1][2]) if ready else None
        if self.auto:
            seen = [s for s in self.captured if s + .05 <= self.t + 1e-9]
            camera = seen[-1] if seen else None
        else:
            camera = self.t - .1
        args = dict(camera_capture_s=camera, camera_timeouts=0, worker_progress_s=self.t - .02, ack=self.ack,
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
        """Time passes. While a leg walks, a true tracked frame every 0.15 s keeps it supervised."""
        for _ in range(round(seconds / TICK)):
            alive = track and self.status is not None and self.status["phase"] == "ADVANCE"
            self.step(self.frame() if alive and self.n % 3 == 0 else None, **over)
            self.n += 1
        return self.status

    def wait_dwell(self):
        if self.status is None:
            self.step()
        for _ in range(400):
            if self.status["zero_ack_since_s"] is not None and self.t + TICK - .1 >= self.status["zero_ack_since_s"] + ra.DWELL_S:
                return
            self.step()
        raise AssertionError("no dwell, last %s %s" % (self.status["phase"], self.status["reason"]))

    def look(self, distances, **kw):
        """Waits out the dwell, then one frame per 0.15 s. Returns the status of the tick that took the last frame.
        The target stands where the frames say, so the frames of the walk that follows agree with them."""
        self.wait_dwell()
        self.d0 = statistics.median(distances) + self.walked
        for i, distance in enumerate(distances):
            status = self.step(self.frame(distance, **kw))
            if i < len(distances) - 1:
                self.idle(.1)
        return status

    def walk(self, **over):
        """Keeps the leg tracked with true readings until it stops."""
        while self.status["phase"] == "ADVANCE":
            self.step(self.frame() if self.n % 3 == 0 else None, **over)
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
CONTRACT_KEYS = {"state", "reason", "phase", "proposal", "hardware_authority", "navigation_ready", "physical_arrival_verified",
                 "source_age_s", "measurement_stamp_monotonic_s", "target_id", "visual_range_m", "visual_bearing_rad",
               "segment_index", "segment_commanded_m", "total_commanded_m", "capture_epoch", "stationary_verified",
               "position_source"}


def test_checked_in_block_is_the_walk_at_its_limits():
    limit = CONFIG["rolling"]["max_total_commanded_m"]
    assert ra.NEAR_TOTAL_M <= limit <= ra.MAX_TOTAL_M   # the user sets it in approach.json, the same for the robot and the simulation
    assert CONFIG["rolling"] == {"max_v_mps": .40, "max_accel_mps2": .30, "max_total_commanded_m": limit, "max_duration_s": 95.}
    make()


@pytest.mark.parametrize("key,value", [
    ("max_v_mps", .41), ("max_v_mps", .15), ("max_v_mps", True), ("max_v_mps", "0.4"), ("max_v_mps", float("nan")),
    ("max_v_mps", float("inf")), ("max_v_mps", -.4), ("max_accel_mps2", .31), ("max_accel_mps2", 0),
    ("max_accel_mps2", -.1), ("max_accel_mps2", False), ("max_accel_mps2", float("nan")),
    ("max_total_commanded_m", 8.5), ("max_total_commanded_m", 0), ("max_duration_s", 95.1), ("max_duration_s", float("nan"))])
def test_invalid_rolling_value_is_refused(key, value):
    with pytest.raises(ValueError):
        make(**{key: value})


@pytest.mark.parametrize("v,a", [(.16, .1), (.30, .30), (.40, .30), (.4, .05)])
def test_valid_rolling_envelope_is_accepted(v, a):
    make(max_v_mps=v, max_accel_mps2=a)


@pytest.mark.parametrize("key", ["enabled", "strict_loss_stop", "continuous_visual", "max_leg_m"])
def test_unknown_or_retired_key_is_refused(key):
    with pytest.raises(ValueError):
        make(**{key: True})


@pytest.mark.parametrize("key", sorted(CONFIG["rolling"]))
def test_missing_key_is_refused(key):
    with pytest.raises(ValueError):
        RollingApproach({k: v for k, v in CONFIG["rolling"].items() if k != key}, CONFIG["planner"]["controller"])


def test_standoff_is_checked():
    with pytest.raises(ValueError):
        make(controller=dict(CONFIG["planner"]["controller"], standoff_m=1.2))


def test_status_contract():
    planner = make()
    status = planner.update(None, T0)
    assert CONTRACT_KEYS <= set(status)
    assert status["state"] == "WAITING" and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    assert (status["hardware_authority"], status["navigation_ready"], status["physical_arrival_verified"],
            status["stationary_verified"]) == (False, False, False, False)
    planner = make()
    assert planner.measurement is None
    planner.vx = .3  # handoff_zero(command, planner) writes these two attributes
    assert planner.update(None, T0)["proposal"]["vx_mps"] == 0.


def test_cap_constants_match_the_decision():
    assert (ra.V_CAP, ra.A_CAP, ra.MAX_TOTAL_M, ra.MAX_LEGS, ra.DWELL_S, ra.START_DWELL_S, ra.SAMPLES) == (.40, .30, 8., 4, .8, .1, 5)
    assert (ra.MIN_RANGE_M, ra.ARRIVAL_MAX_M, ra.STANDOFF_M, ra.FINAL_BEARING_RAD) == (.75, 1.08, 1., math.radians(8))
    assert (ra.MEASUREMENT_MAX_AGE_S, ra.WALK_TRACK_AGE_S) == (.60, 1.)
    assert (ra.SEND_MIN_S, ra.ACK_GAP_S, ra.ACK_LATENCY_S, ra.ACK_WINDOW_S) == (.05, .025, .002, .05)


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
    assert status["reason"] == "initial visual measurement timeout" and rig.t - T0 == pytest.approx(ra.START_DWELL_S + 5., abs=.06)


# ---------------------------------------------------------------- 3. settling
def stopped_rig(distance=3.):
    rig = start(distance)
    rig.walk()
    assert rig.status["phase"] == "SETTLE"
    return rig


def test_the_first_look_counts_no_frame_from_before_the_round():
    rig = Rig(3., auto=False)
    rig.step()
    began = rig.t
    for age in (-.5, -.1, 0., ra.START_DWELL_S - .02):   # pictures of the search and of the hand-over, delivered late
        assert rig.step(event(began + age, 3.))["stationary_samples"] == 0
    while rig.t < began + ra.START_DWELL_S:
        rig.step()
    assert rig.step(event(rig.t, 3.))["stationary_samples"] == 1


def test_dwell_is_0_8_s_of_acknowledged_zero_before_any_frame_counts(monkeypatch):
    monkeypatch.setattr(ra, 'EARLY_DWELL_S', ra.DWELL_S)   # the early arrival has its own tests below
    rig = stopped_rig()
    stopped_at = rig.t
    status = rig.run(lambda s: s["phase"] == "LOOK")
    assert status["zero_ack_since_s"] == pytest.approx(stopped_at + .002)
    assert .8 <= rig.t - status["zero_ack_since_s"] < 1.
    assert status["capture_epoch"] == 1
    # a frame captured before the dwell ended is not a sample, whatever its delivery time
    early = rig.step(event(status["zero_ack_since_s"] + .7, 2.))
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
    (.5, "ABORTED", "too_close"), (.65, "ABORTED", "too_close"), (.75, "DONE", "estimated_visual_goal"), (.7501, "DONE", "estimated_visual_goal"),
    (1., "DONE", "estimated_visual_goal"), (1.08, "DONE", "estimated_visual_goal"),
    (1.11, "APPROACH", "rolling_advance"), (1.2, "APPROACH", "rolling_advance")])
def test_arrival_band_and_too_close_is_not_arrival(distance, state, reason):
    rig = Rig(auto=False)
    status = rig.look([distance] * 5)
    assert (status["state"], status["reason"]) == (state, reason)
    assert status["physical_arrival_verified"] is False and status["stationary_verified"] is False


@pytest.mark.parametrize("bearing_deg,phase", [(0, "DONE"), (7.9, "DONE"), (-7.9, "DONE"), (8.1, "ALIGN"), (-8.1, "ALIGN"), (30, "ALIGN")])
def test_arrival_needs_the_bearing_too_else_the_robot_turns_in_place(bearing_deg, phase):
    status = Rig(auto=False).look([1.] * 5, bearing=math.radians(bearing_deg))
    assert status["phase"] == phase and status["proposal"]["vx_mps"] == 0. and status["segment_index"] == 0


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
    rig = start(1.3)
    rig.walk()
    assert rig.true_distance < ra.ARRIVAL_MAX_M and {s["state"] for s in rig.log[-20:]} <= {"APPROACH", "WAITING"}
    assert rig.status["phase"] == "SETTLE" and rig.look([rig.true_distance] * 5)["state"] == "DONE"


# ---------------------------------------------------------------- 5. leg limits
@pytest.mark.parametrize("distance,plan", [(1.081, .10), (1.09, .10), (1.099, .10), (1.10, .10), (1.2, .2)])
def test_no_dead_zone_above_the_band(distance, plan):
    rig = Rig(auto=False)
    status = rig.look([distance] * 5)
    assert status["phase"] == "ADVANCE" and status["plan_m"] == pytest.approx(plan)
    rig.walk()
    assert rig.status["state"] != "ABORTED" and any(s["proposal"]["vx_mps"] > 0 for s in rig.log)


@pytest.mark.parametrize("distance,plan", [(1.5, .5), (2., 1.), (2.5, 1.5), (3., 2.), (3.5, 2.5), (9., 2.92)])
def test_leg_is_distance_minus_standoff_inside_the_budget(distance, plan):
    status = Rig(auto=False).look([distance] * 5)
    assert status["plan_m"] == pytest.approx(plan) and status["segment_index"] == 1


def test_leg_is_limited_by_the_shared_commanded_budget():
    status = Rig(auto=False, max_total_commanded_m=.6).look([3.] * 5)
    assert status["plan_m"] == pytest.approx(.6 - ra.BUDGET_MARGIN_M)
    status = Rig(auto=False, max_total_commanded_m=.05).look([3.] * 5)
    assert status["state"] == "ABORTED" and status["reason"] == "insufficient_motion_budget"


def test_time_and_commanded_budgets_end_the_task():
    rig = Rig(auto=False, max_duration_s=3.)
    assert rig.run(lambda s: False, limit_s=10.)["reason"] == "visual segment time budget"
    rig = Rig(3., max_total_commanded_m=.4)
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


def test_depth_that_does_not_move_aborts_after_one_leg_without_progress():
    """2026-12-24: the robot pushed against a desk for three legs."""
    rig = Rig(auto=False)
    rig.look([3.] * 5)
    rig.walk()
    assert rig.status["segment_commanded_m"] >= .15
    status = rig.look([3.] * 5)
    assert status["state"] == "ABORTED" and status["reason"] == "depth_no_progress"


@pytest.mark.parametrize("scale", [0., .1])
def test_a_range_that_does_not_shrink_ends_the_leg_long_before_its_end(scale):
    rig, n = start(2.5), 0
    while rig.status["phase"] == "ADVANCE" and n < 600:
        rig.step(rig.frame(2.5 - scale * rig.p.leg_m) if n % 3 == 0 else None)
        n += 1
    assert rig.status["stop_reason"] == "no_motion" and rig.status["segment_commanded_m"] < .85   # of 1.5 m: .25 m, and what is commanded in the .8 s of lag
    assert rig.look([2.5 - scale * .8] * 5)["reason"] == "depth_no_progress"   # although it may have come a little nearer before it was held


def test_noise_of_a_far_range_is_no_standstill():
    """Half a degree of tilt in every picture is 0.4 m at 7.45 m. The rule of 0.25 m stopped 9 of 30 such walks for nothing."""
    import random
    for seed in range(30):
        chance, rig, n = random.Random(seed), start(7.45, max_total_commanded_m=8.), 0
        rig.p.watched = True
        while rig.status["phase"] == "ADVANCE" and n < 900:
            true = 7.45 - rig.p.total_m
            rig.step(rig.frame(1.15 / math.tan(math.atan2(1.15, true) + math.radians(chance.gauss(0., .5)))) if n % 3 == 0 else None)
            n += 1
        assert rig.status["stop_reason"] != "no_motion", seed


def test_a_robot_that_was_held_does_not_arrive_although_the_object_is_near():
    """It touches something that the obstacle watch does not know, so the arm stays down."""
    rig, n = start(1.7), 0
    while rig.status["phase"] == "ADVANCE" and n < 600:
        rig.step(rig.frame(1.7) if n % 3 == 0 else None)
        n += 1
    assert rig.status["stop_reason"] == "no_motion"
    assert rig.look([1.05] * 5)["reason"] == "depth_no_progress"


def test_a_robot_that_follows_late_or_a_range_that_reads_short_is_no_standstill():
    for distance in (lambda p: 3. - max(0., p.leg_m - .30), lambda p: 1.6 - .2 * p.leg_m):   # .74 s behind; the compressed depth of 3 m
        rig, n = start(distance(make())), 0
        while rig.status["phase"] == "ADVANCE" and n < 600:
            rig.step(rig.frame(distance(rig.p)) if n % 3 == 0 else None)
            n += 1
        assert rig.status["stop_reason"] != "no_motion"


def test_leg_time_limit_stops_a_leg_that_makes_no_progress():
    rig = start(3.)
    n = 0
    while rig.status["phase"] == "ADVANCE" and n < 600:  # acknowledgements keep saying the robot stands still
        rig.step(rig.frame(3.) if n % 3 == 0 else None, ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": rig.t + .002})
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


@pytest.mark.parametrize("distance,leg,peak", [(1.10, .10, .17), (1.15, .15, .21), (3., 2., .40)])
def test_the_commanded_area_is_the_leg_triangular_when_short_trapezoidal_when_long(distance, leg, peak):
    rig = start(distance)
    rig.walk()
    speeds = [s["proposal"]["vx_mps"] for s in rig.log]
    assert rig.status["stop_reason"] == "planned_stop" and rig.status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    assert rig.status["segment_commanded_m"] == pytest.approx(leg, abs=.02)
    assert max(speeds) == pytest.approx(peak, abs=.015)
    drops = [a - b for a, b in zip(speeds, speeds[1:]) if a > b]
    assert max(drops) <= .045, "braking is a ramp corrected by the frames, not a step from cruise"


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
        status = rig.step(rig.frame() if n % 3 == 0 else None, ack=arg)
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
def bearing_stop(rig):
    rig.idle(.5)
    assert rig.step(rig.frame(bearing=.29))["phase"] == "ADVANCE"
    status = rig.step(rig.frame(bearing=.31))
    assert status["stop_reason"] == "bearing_exceeded" and status["send"] and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    return status


def test_bearing_over_0_30_rad_stops_at_once_and_looks_again_once():
    rig = start(3.)
    assert bearing_stop(rig)["phase"] == "SETTLE"
    begin = len(rig.log)
    rig.idle(3.)   # without a new standing measurement nothing moves
    assert all(s["proposal"] == {"vx_mps": 0., "wz_radps": 0.} for s in rig.log[begin:]) and rig.status["phase"] == "LOOK"
    status = rig.look([rig.true_distance] * 5)
    assert status["phase"] == "ADVANCE" and status["segment_index"] == 2, "one more leg of the same budget"
    assert min(rig.p.accepted_window["capture_s"]) >= rig.log[begin]["zero_ack_since_s"] + ra.DWELL_S - 1e-9
    status = bearing_stop(rig)
    assert (status["phase"], status["reason"]) == ("ABORTED", "bearing_exceeded")


def test_a_target_that_is_really_aside_after_the_stop_is_turned_to_before_any_step():
    rig = start(3.)
    bearing_stop(rig)
    status = rig.look([rig.true_distance] * 5, bearing=.4)
    assert status["phase"] == "ALIGN" and status["proposal"]["vx_mps"] == 0. and status["segment_index"] == 1


def test_the_look_after_a_bearing_stop_gets_no_extra_leg():
    rig = Rig(3., auto=False, planner=RollingApproach(CONFIG["rolling"], CONFIG["planner"]["controller"], ra.MAX_LEGS - 1))
    assert rig.look([3.] * 5)["phase"] == "ADVANCE"
    bearing_stop(rig)
    status = rig.look([rig.true_distance] * 5)
    assert (status["phase"], status["reason"]) == ("ABORTED", "leg_limit")


def test_a_camera_that_freezes_stops_the_walk_and_never_starts_it_again():
    """The perception loop drops a picture that it has already seen, so the planner hears nothing while camera and worker look alive."""
    rig = start(3.)
    rig.idle(.5)
    frozen = rig.t
    while rig.status["phase"] == "ADVANCE":
        rig.step()
        assert rig.t - frozen < ra.WALK_TRACK_AGE_S + .2
    assert rig.status["phase"] == "SETTLE" and rig.status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    log = len(rig.log)
    status = rig.run(lambda s: False)
    assert status["phase"] == "ABORTED" and all(s["proposal"]["vx_mps"] == 0. for s in rig.log[log:])


def test_the_first_explicit_loss_stops_the_walk_and_keeps_its_reason():
    rig = start(3.)
    rig.idle(.4)
    status = rig.step(rig.frame(2.9, status="lost", reason="forward_flow_failed"))
    assert status["phase"] == "SETTLE" and status["proposal"]["vx_mps"] == 0.
    assert status["stop_reason"] == "strict_loss: forward_flow_failed" and status["first_loss_reason"] == "forward_flow_failed"
    status = rig.step(rig.frame(2.9, status="lost_latched"))
    assert status["first_loss_reason"] == "forward_flow_failed"  # the latch has no reason of its own
    status = rig.idle(8.)
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost: forward_flow_failed"


def test_a_recovering_frame_holds_the_speed_and_a_tracked_one_goes_on():
    rig = start(3.)
    rig.idle(.6)
    speed = rig.status["proposal"]["vx_mps"]
    status = rig.step(rig.frame(status="recovering", reason="geometry_gate"))
    assert status["phase"] == "ADVANCE" and status["weak"] and 0 < status["proposal"]["vx_mps"] <= speed
    for _ in range(5):
        held = rig.step()["proposal"]["vx_mps"]
        assert 0 < held <= speed + 1e-9
    status = rig.step(rig.frame())
    assert not status["weak"] and rig.step()["proposal"]["vx_mps"] > held
    rig = start(3.)
    rig.idle(1.2)
    captured = rig.p.tracked_capture_s
    while rig.status["phase"] == "ADVANCE":                              # recovery never renews the track
        rig.step(rig.frame(status="recovering", reason="geometry_gate"))
    assert rig.status["stop_reason"] == "strict_loss: geometry_gate" and rig.t - captured == pytest.approx(1.025, abs=.026)


def test_a_verdict_gap_stops_the_walk_1_s_after_the_last_tracked_capture():
    rig = start(3.)
    rig.idle(1.2)
    captured = rig.p.tracked_capture_s
    rig.run(lambda s: s["phase"] == "SETTLE", limit_s=2.)
    assert rig.status["stop_reason"] == "strict_loss: verdict_gap" and rig.t - captured == pytest.approx(1.025, abs=.026)
    assert rig.status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and rig.status["send"] is True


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
def test_hard_appearance_failure_and_identity_change_stop_for_good(reason):
    rig = start(3.)
    rig.idle(.4)
    status = rig.step(rig.frame(2.9, status="lost", reason=reason))
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost: " + reason
    rig = start(3.)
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
    (dict(worker_progress_s=None), "rolling_fault: worker_progress_missing"),
    (dict(camera_capture_s=None), "rolling_fault: camera_missing"),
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
    status = rig.step(**over)
    assert status["state"] == "ABORTED" and status["reason"] == reason and status["proposal"]["vx_mps"] == 0.


def test_perception_error_event_is_terminal():
    rig = start(3.)
    status = rig.step({"error": "RuntimeError('inference worker stopped')"})
    assert status["state"] == "ABORTED" and status["reason"].startswith("rolling_fault") and status["proposal"]["vx_mps"] == 0.


@pytest.mark.parametrize("age,phase", [(.95, "ADVANCE"), (1.01, "SETTLE")])
@pytest.mark.parametrize("late", ["camera_capture_s", "worker_progress_s"])
def test_a_late_camera_or_worker_stops_the_walk_only_after_the_track_age(late, age, phase):
    rig = start(3.)
    rig.idle(.8)
    status = rig.step(camera_timeouts=9, **{late: rig.t + TICK - age})
    assert status["phase"] == phase and status["send"] and (status["proposal"]["vx_mps"] > 0) == (phase == "ADVANCE")


@pytest.mark.parametrize("late", ["camera", "worker"])
def test_an_outage_that_began_while_walking_is_left_to_the_look_and_its_timeout(late):
    rig = start(3.)
    rig.idle(.8)
    since = rig.t
    dead = dict(camera_capture_s=since, camera_timeouts=9) if late == "camera" else dict(worker_progress_s=since)
    final = rig.run(lambda _: False, **dead)
    assert [row["phase"] for row in rig.log if row["phase"] != "ADVANCE"][-1] == "ABORTED"
    assert {"SETTLE", "LOOK"} <= {row["phase"] for row in rig.log[-150:]} and final["reason"] == "visual recheck timeout"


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


@pytest.mark.parametrize("late,reason", [("worker_progress_s", "worker_stalled"), ("camera_capture_s", "camera_stale"), (None, "camera_rpc_timeouts")])
def test_an_outage_that_begins_while_standing_is_terminal(late, reason):
    rig = Rig(auto=False)
    rig.idle(.5)
    status = rig.step(**({late: rig.t + TICK - .55} if late else {"camera_timeouts": 2}))
    assert status["state"] == "ABORTED" and status["reason"] == "rolling_fault: " + reason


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
    rig = Rig(3.)
    rig.run(lambda s: False)
    assert rig.status["state"] == "DONE"
    for status in rig.log:
        assert set(status["proposal"]) == {"vx_mps", "wz_radps"}
        assert status["proposal"]["wz_radps"] == 0. and 0. <= status["proposal"]["vx_mps"] <= .40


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
    args = dict(camera_capture_s=now - .02, camera_timeouts=0, worker_progress_s=now - .01, ack=ack or rig.ack)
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
        over = {"camera": dict(camera_capture_s=now - 1.01), "fault": dict(hard_fault="sensor: down"), "cancel": dict(cancelled=True),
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
    assert status["segment_index"] == 1, "one leg is enough"
    assert rig.true_distance == pytest.approx(1.0, abs=.04)
    assert rig.t - T0 < 12.
    assert status["total_commanded_m"] < 3.0
    print("3 m ideal walk: %.2f s, %.3f m left, commanded %.3f m" % (rig.t - T0, rig.true_distance, status["total_commanded_m"]))


@pytest.mark.parametrize("delay_s", [.15, .25])
def test_three_metre_walk_time_arithmetic(delay_s):
    """0.10 s dwell + ~0.8 s for five frames, the ramp, cruise and braking ramp, then 1.00 s dwell and five frames again."""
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
    assert .1 < first_look < 1.8 and 1. < last_look < 3.3  # dwell plus five frames at 6 Hz plus the 0.15 s result delay


@pytest.mark.parametrize("distance", [2., 2.5, 3.])
@pytest.mark.parametrize("bias", [.9, 1., 1.1])
def test_ideal_plant_never_walks_into_the_target_or_past_the_budgets(distance, bias):
    rig, status = walk_all(distance, bias)
    assert status["state"] == "DONE", (distance, bias, status["reason"])
    assert status["segment_index"] <= 4 and status["total_commanded_m"] <= 3.
    assert .75 < rig.true_distance <= 1.2
    print("D=%.1f bias=%.2f legs=%d true_end=%.3f t=%.1f s" % (distance, bias, status["segment_index"], rig.true_distance, rig.t - T0))


# ---------------------------------------------------------------- D36: steering, ALIGN, dual-axis dwell
def turn(rig):
    return sum(s["proposal"]["wz_radps"] for s, after in zip(rig.log, rig.log[1:]) if s["send"]) * TICK


@pytest.mark.parametrize("bearing", [.06, .15, -.15, .29, -.29])
def test_one_yaw_pulse_of_the_measured_bearing_while_walking_slowly(bearing):
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=bearing)
    while rig.status["phase"] == "ADVANCE":
        rig.step(rig.frame(bearing=bearing - rig.p.turned) if rig.n % 3 == 0 else None)
        rig.n += 1
    rows = [s["proposal"] for s in rig.log]
    yaw = [r["wz_radps"] for r in rows]
    assert turn(rig) == pytest.approx(bearing, abs=.0101) and rig.status["turn_commanded_rad"] == pytest.approx(bearing, abs=.0101)
    assert all(w * bearing >= 0 for w in yaw) and max(abs(w) for w in yaw) <= .20 + 1e-12
    assert max(abs(b - a) for a, b in zip(yaw, yaw[1:])) <= .048 + 1e-9, "the receiver's 1 rad/s^2 over the send interval"
    assert all(r["vx_mps"] <= .20 + 1e-12 for r in rows if r["wz_radps"])
    pulse = [i for i, w in enumerate(yaw) if w]
    assert pulse == list(range(pulse[0], pulse[-1] + 1)) and max(r["vx_mps"] for r in rows[pulse[-1]:]) > .3
    assert rig.status["segment_commanded_m"] == pytest.approx(2., abs=.02)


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
    assert status["state"] == "ABORTED" and status["reason"] == "alignment not converged"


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


@pytest.mark.parametrize("bearing", [.2, .5])
def test_losing_the_track_while_turning_stops_at_once(bearing):
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=bearing)
    for _ in range(8):
        rig.step()
    assert rig.status["proposal"]["wz_radps"] > 0
    assert rig.step(rig.frame(3., status="recovering", reason="forward_flow_failed"))["proposal"]["wz_radps"] > 0   # one unsure frame
    status = rig.step(rig.frame(3., status="lost", reason="forward_flow_failed"))
    assert status["phase"] == "SETTLE" and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and status["send"] is True
    assert status["stop_reason"] == "strict_loss: forward_flow_failed"


@pytest.mark.parametrize("why", ["camera", "cancel", "fault", "close"])
def test_a_safety_zero_in_a_turn_is_never_held(why):
    rig = Rig(auto=False)
    rig.look([3.] * 5, bearing=.5 if why == "close" else .2)
    for _ in range(8):
        rig.step()
    now = rig.t + .01
    over = {"camera": dict(camera_capture_s=now - 1.01), "cancel": dict(cancelled=True), "fault": dict(hard_fault="x"), "close": dict()}[why]
    args = dict(camera_capture_s=now - .02, camera_timeouts=0, worker_progress_s=now - .01, ack=rig.ack)
    args.update(over)
    near = event(now - .05, .75, bearing=.4) if why == "close" else None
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
    rig.look([3.] * 5, bearing=.5)
    align_to_the_end(rig)
    assert rig.look([3.] * 5)["phase"] == "ADVANCE" and not rig.p.stuck
    rig.walk()
    assert rig.look([3.] * 5)["reason"] == "depth_no_progress"


def test_noise():
    class NoisyRig(Rig):
        def physics(self):
            before = len(self.due)
            super().physics()
            for i in range(before, len(self.due)):
                stamp, ready, distance = self.due[i]
                self.due[i] = stamp, ready, distance * (1 + self.rng.gauss(0, .03))

    stops, times, reasons, yaw_peaks = [], [], {}, []
    single = 0
    for seed in range(2100, 2356):
        rig = NoisyRig()
        rig.rng = random.Random(seed)
        final = rig.run(lambda _: False)
        stop = rig.d0 - rig.walked
        stops.append(stop)
        times.append(rig.t - T0)
        yaw_peaks.append(max(abs(row["proposal"]["wz_radps"]) for row in rig.log))
        single += final["state"] == "DONE" and final["segment_index"] == 1 and .75 <= stop <= 1.20
        reason = final["stop_reason"] or final["reason"]
        reasons[reason] = reasons.get(reason, 0) + 1
    single_stops = sorted(stop for stop in stops if stop <= 1.20)
    print(f"Single-leg stop p05/p95 {single_stops[12]:.4f}/{single_stops[-13]:.4f} m; "
          f"min/max {single_stops[0]:.4f}/{single_stops[-1]:.4f} m")
    print(f"3 m, 256 seeds: single-leg successes {single}; stop min/median/max "
          f"{min(stops):.4f}/{statistics.median(stops):.4f}/{max(stops):.4f} m; "
          f"median time {statistics.median(times):.2f} s; peak yaw {max(yaw_peaks):.4f} rad/s; {reasons}")
    assert min(stops) > .75
    assert single >= .90 * len(stops)


def departed(distance=2.5, captured=T0 - .1):
    """A planner that has just left a look at `distance`, whose last frame was captured at `captured`."""
    p = make()
    p.samples, p.tracked_capture_s = [(captured, distance, 0., [distance, 0., 0.], None)] * 5, captured
    p._plan(T0)
    assert p.phase == "ADVANCE" and p.metric_stamp == captured
    return p


def test_delayed_metric_and_duplicate():
    p = departed()
    p._integrate(.4, .2, .2, T0 + .2)
    p._integrate(.4, .2, .2, T0 + .4)
    frame = (T0 + .25, 2.45, .1, None)
    assert p._moving_stop((T0 - .05, .01, .5, None), T0 + .4) is None
    assert p._moving_stop(frame, T0 + .4) is None
    assert p.total_at_sample == pytest.approx(.10)
    assert p.range_at_sample == pytest.approx(2.4175)
    assert p.yaw_goal == pytest.approx(.15)
    target = p.leg_m_target
    assert p._moving_stop(frame, T0 + .45) is None
    assert p.leg_m_target == target
    assert p._moving_stop((T0 + .45, 2.27, .1, None), T0 + .45) is None
    assert p.leg_m_target < target
    assert p._moving_stop(None, T0 + 1.44) is None and p._moving_stop(None, T0 + 1.46) == "stale_metric"


def test_braking_and_final_replan():
    p = make()
    p.safe_range, p.held_vx = .75 + brake_reserve(.4), .4
    assert p._forward_guard(.2) == "clearance_braking"
    p.safe_range, p.total_m = 2., p.max_total - .1
    assert p._forward_guard(.2) == "budget_braking"
    for distance, bearing, phase in ((.65, 0., "ABORTED"), (.75, .15, "ABORTED"), (.751, 0., "DONE"),
                                     (.94, .15, "ALIGN"), (1.1, 0., "ADVANCE")):
        rig = Rig(auto=False)
        rig.run(lambda s: s["stationary_samples"] == 0 and rig.t > T0 + .2)
        rig.p.leg_index = 1
        rig.p.tracked_capture_s = rig.t
        rig.p.samples = [(rig.t, distance, bearing, [distance * math.cos(bearing), distance * math.sin(bearing), 0.], None)] * 5
        rig.p._plan(rig.t)
        assert rig.p.phase == phase
        assert rig.p.leg_index == (2 if phase == "ADVANCE" else 1)


@pytest.mark.parametrize("bearing_deg", [-10, -5, 5, 10])
def test_off_axis(bearing_deg):
    class TurningRig(Rig):
        def __init__(self):
            super().__init__()
            self.x = self.y = self.yaw = 0.
            b = math.radians(bearing_deg)
            self.target = 3 * math.cos(b), 3 * math.sin(b)
            self.bearings = {}

        def physics(self):
            walked, count = self.walked, len(self.due)
            super().physics()
            self.yaw += (self.ack or {}).get("wz_radps", 0.) * TICK
            self.x += (self.walked - walked) * math.cos(self.yaw)
            self.y += (self.walked - walked) * math.sin(self.yaw)
            dx, dy = self.target[0] - self.x, self.target[1] - self.y
            self.true_bearing = math.atan2(dy, dx) - self.yaw
            for i in range(count, len(self.due)):
                stamp, ready, _ = self.due[i]
                self.due[i] = stamp, ready, math.hypot(dx, dy)
                self.bearings[stamp] = self.true_bearing

        def captured_event(self, stamp, distance):
            return event(stamp, distance, self.bearings.pop(stamp))

    rig = TurningRig()
    final = rig.run(lambda _: False)
    rates = [row["proposal"]["wz_radps"] for row in rig.log if abs(row["proposal"]["wz_radps"]) > .01]
    reversals = sum(a * b < 0 for a, b in zip(rates, rates[1:]))
    print(f"{bearing_deg:+} deg: {math.degrees(rig.true_bearing):+.2f} deg final, {reversals} yaw reversals")
    assert final["state"] == "DONE"
    assert final["segment_index"] == 1
    assert abs(math.degrees(rig.true_bearing)) <= 8


def test_explicit_loss_restarts_only_from_a_fresh_look():
    rig = Rig()
    rig.run(lambda s: s["proposal"]["vx_mps"] > .2)
    rig.due = []
    loss = rig.step(rig.frame(2.5, age=0., status="lost", reason="geometry_gate"))
    assert loss["phase"] == "SETTLE" and loss["stop_reason"] == "strict_loss: geometry_gate"
    assert loss["send"] and loss["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    stopped, begin = rig.t, len(rig.log)
    again = rig.run(lambda s: s["phase"] == "ADVANCE")
    assert {row["phase"] for row in rig.log[begin:-1]} == {"SETTLE", "LOOK"} and again["segment_index"] == 2
    assert all(row["proposal"] == {"vx_mps": 0., "wz_radps": 0.} for row in rig.log[begin:-1])
    assert min(again["accepted_window"]["capture_s"]) >= stopped + ra.DWELL_S
    assert rig.run(lambda _: False)["state"] == "DONE"


class SerialRig(Rig):
    """Rig with yaw and one frame in work at a time: captured 0.02 s before a tick, published `period` later, then the next one.
    alter(n, distance) sees the n-th frame of a leg: a new distance, or None when the frame is dropped. A dropped frame costs no processing:
    the next one is requested 1/6 s later, as in runtime.py."""

    def __init__(self, distance=3., bias=1., planner=None, seed=1, noise=(.03, math.radians(1)), period=.25, drift=0., bearing=0., alter=None):
        super().__init__(distance, bias, planner=planner)
        self.rng, self.noise, self.period, self.drift = random.Random(seed), noise, period, drift
        self.alter = alter or (lambda n, d: d)
        self.x = self.y = self.yaw = 0.
        self.target = distance * math.cos(bearing), distance * math.sin(bearing)
        self.capture_at, self.leg_frames, self.bearings = T0, 0, {}

    def physics(self):
        walked, count = self.walked, len(self.due)
        super().physics()
        del self.due[count:]
        self.yaw += ((self.ack or {}).get("wz_radps", 0.) + self.drift * (self.speed > 0)) * TICK
        self.x += (self.walked - walked) * math.cos(self.yaw)
        self.y += (self.walked - walked) * math.sin(self.yaw)
        dx, dy = self.target[0] - self.x, self.target[1] - self.y
        self.range, self.bearing = math.hypot(dx, dy), math.atan2(dy, dx) - self.yaw
        if self.t >= self.capture_at - 1e-9:
            seen = self.range * self.bias * (1 + self.rng.gauss(0, self.noise[0]))
            bearing = self.bearing + self.rng.gauss(0, self.noise[1])
            self.leg_frames = self.leg_frames + 1 if (self.status or {}).get("phase") == "ADVANCE" else 0
            seen = self.alter(self.leg_frames, seen)
            self.capture_at = self.t + (1 / 6 if seen is None else self.period)
            if seen is not None:
                stamp = self.t - .02
                self.bearings[stamp] = bearing
                self.due.append((stamp, stamp + self.period, seen))

    def captured_event(self, stamp, distance):
        return event(stamp, distance, self.bearings[stamp])

    def stops(self):
        return [b["stop_reason"] for a, b in zip(self.log, self.log[1:]) if a["phase"] == "ADVANCE" != b["phase"]]


def test_serial_perception_walks_in_one_leg():
    single = 0
    for seed in range(40):
        rig = SerialRig(seed=seed)
        final = rig.run(lambda _: False)
        assert final["state"] == "DONE" and .75 < rig.range <= 1.2 and abs(math.degrees(rig.bearing)) <= 8
        single += final["segment_index"] == 1
    assert single >= 36


def test_standing_frame_published_after_departure_only_refreshes_the_metric_age():
    p = departed(captured=T0 - .25)
    p._integrate(0., 0., .2, T0 + .2)
    before = p.range_at_sample, p.total_at_sample, p.yaw_goal
    assert p._moving_stop((T0 - .05, 2.4, .2, None), T0 + .2) is None
    assert p.metric_stamp == T0 - .05 and (p.range_at_sample, p.total_at_sample, p.yaw_goal) == before and not p.moving
    assert p._moving_stop(None, T0 + .94) is None and p._moving_stop(None, T0 + .96) == "stale_metric"


def dropping(first, count, **kw):
    """A walk that loses `count` frames in a row, from the `first` frame of its first leg on."""
    rig = SerialRig(noise=(0., 0.), alter=lambda n, d: None if first <= n < first + count and rig.p.leg_index == 1 else d, **kw)
    return rig


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("first", [3, 6, 12])
def test_one_or_two_dropped_frames_do_not_stop_the_walk(first, count):
    rig = dropping(first, count)
    final = rig.run(lambda _: False)
    assert final["state"] == "DONE" and final["segment_index"] == 1 and len(rig.stops()) == 1, rig.stops()
    assert .75 < rig.range <= 1.2


def test_a_long_run_of_dropped_frames_stops_the_walk_then_it_looks_again():
    rig = dropping(5, 5)
    stop = rig.run(lambda s: s["phase"] == "SETTLE")
    assert stop["stop_reason"] == "strict_loss: verdict_gap" and stop["proposal"] == {"vx_mps": 0., "wz_radps": 0.} and stop["send"]
    assert 1. < rig.t - rig.p.tracked_capture_s <= 1.06
    final = rig.run(lambda _: False)
    assert final["state"] == "DONE" and final["segment_index"] == 2 and .75 < rig.range <= 1.2


def test_the_robot_does_not_accelerate_on_a_measurement_older_than_0_60_s():
    rig = dropping(3, 5)
    old = young = 0
    while rig.status is None or rig.status["phase"] != "SETTLE":
        before = rig.status
        status = rig.step()
        if before and before["phase"] == status["phase"] == "ADVANCE":
            faster = status["proposal"]["vx_mps"] > before["proposal"]["vx_mps"] + 1e-9
            if rig.t - rig.p.metric_stamp > ra.MEASUREMENT_MAX_AGE_S:
                old += 1
                assert not faster and status["proposal"]["vx_mps"] > 0
            else:
                young += faster
    assert old >= 4 and young > 4 and before["proposal"]["vx_mps"] < .4


def test_the_clearance_guard_counts_the_travel_since_an_old_capture():
    """The last frame before a gap says 1.25 m. At 0.4 m/s the guard stops the robot on the travel alone, before the gap limit."""
    p = departed(1.5)
    p._integrate(.4, 0., .1, T0 + .1)
    p.held_vx = .4
    assert p._moving_stop((T0 + .1, 1.25, 0., None), T0 + .1) is None
    now, travelled = T0 + .1, 0.
    while p._moving_stop(None, now) is None:
        assert p.safe_range <= 1.25 - ra.TRAVEL_FACTOR * travelled + 1e-9
        now += .05
        travelled += .4 * .05
        p._integrate(.4, 0., .05, now)
    assert now - (T0 + .1) > ra.MEASUREMENT_MAX_AGE_S and p._moving_stop(None, now) == "clearance_braking"
    assert 1.25 - travelled - ra.MIN_RANGE_M > brake_reserve(.4) - .05 - .4 * .05


def test_single_outlier_is_ignored_and_repeated_ones_go_stale():
    rig = SerialRig(noise=(0., 0.), period=.15, alter=lambda n, d: d - .8 if n == 6 else d)
    final = rig.run(lambda _: False)
    assert final["state"] == "DONE" and final["segment_index"] == 1 and len(rig.stops()) == 1
    rig = SerialRig(noise=(0., 0.), period=.15, alter=lambda n, d: d - .8 if n >= 6 and rig.p.leg_index == 1 else d)
    final = rig.run(lambda _: False)
    assert rig.stops()[0] == "stale_metric" and final["state"] == "DONE" and final["segment_index"] == 2


def test_steering_that_starts_mid_leg_brakes_within_the_acceleration_limit():
    rig = SerialRig(noise=(0., 0.), period=.15)
    rig.run(lambda s: s["proposal"]["vx_mps"] >= .4 - 1e-9)
    rig.yaw -= .12
    begin = len(rig.log) - 1
    final = rig.run(lambda _: False)
    walk = [row["proposal"] for row in rig.log[begin:] if row["phase"] == "ADVANCE"]
    turning = [(a["vx_mps"], b["vx_mps"]) for a, b in zip(walk, walk[1:]) if b["wz_radps"]]
    assert turning and turning[0][0] > .39 and min(b for _, b in turning) < .39
    assert all(a - b <= CONFIG["rolling"]["max_accel_mps2"] * TICK + 1e-9 for a, b in turning)
    assert final["state"] == "DONE" and final["segment_index"] == 1


def test_a_spent_budget_right_in_front_of_the_object_is_an_arrival():
    rig = SerialRig(4.1, noise=(0., 0.), period=.15)
    final = rig.run(lambda _: False)
    assert final["state"] == "DONE" and final["reason"] == "estimated_visual_goal" and final["total_commanded_m"] <= 3.


def test_far_target_ends_in_a_planned_stop_inside_the_budget():
    rig = SerialRig(4.5, noise=(0., 0.), period=.15)
    final = rig.run(lambda _: False)
    assert rig.stops() == ["planned_stop"] and final["reason"] == "insufficient_motion_budget"
    assert 2.85 < final["total_commanded_m"] <= 3.


@pytest.mark.parametrize("reason, phase", [
    ("strict_loss: verdict_gap", "SETTLE"), ("stale_metric", "SETTLE"),
    ("budget_braking", "SETTLE"), ("clearance_braking", "SETTLE"), ("ack_stale", "SETTLE"), ("leg_time", "SETTLE"),
    ("bearing_exceeded", "SETTLE"), ("too_close", "SETTLE"), ("rolling_fault: invalid metric history", "ABORTED")])
def test_only_genuine_faults_end_the_attempt(reason, phase):
    rig = Rig()
    rig.run(lambda s: s["proposal"]["vx_mps"] > .2)
    rig.p._moving_stop = lambda sample, now: reason
    status = rig.step()
    assert status["phase"] == phase and status["stop_reason"] == reason
    assert status["send"] and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}


@pytest.mark.parametrize("over, reason", [
    (dict(cancelled=True), "cancelled"), (dict(ev="other"), "target_lost: target identity changed")])
def test_supervision_faults_end_the_attempt(over, reason):
    rig = Rig()
    rig.run(lambda s: s["proposal"]["vx_mps"] > .2)
    if "ev" in over:
        rig.due, over = [], dict(ev=rig.frame(2.5, age=0., target="other"))
    status = rig.step(**over)
    assert (status["phase"], status["reason"]) == ("ABORTED", reason) and status["proposal"] == {"vx_mps": 0., "wz_radps": 0.}


# ---------------------------------------------------------------- 9. walking blind
class BlindRig(SerialRig):
    """Each gap (commanded metres of the first leg, age_s) hides everything from the planner, camera and worker included, until the last
    tracked capture is age_s old. `margin` is the smallest range left at a forward command, counted from the last measured one."""

    def __init__(self, *gaps, **kw):
        super().__init__(**kw)
        self.gaps, self.seen, self.margin = sorted(gaps), None, math.inf

    def step(self, ev=None, **over):
        p = self.p
        if self.seen is None and self.gaps and p.phase == "ADVANCE" and p.total_m >= self.gaps[0][0]:
            self.seen = p.tracked_capture_s
        if self.seen is not None:
            if self.t + TICK - self.seen < self.gaps[0][1]:
                ev, over = {}, dict(over, camera_capture_s=self.seen, camera_timeouts=9, worker_progress_s=self.seen)
            else:
                self.seen = None
                self.gaps.pop(0)
        status = super().step(ev, **over)
        if status["proposal"]["vx_mps"] > 0 and p.moving:
            _, distance, total, _ = p.moving[-1]
            self.margin = min(self.margin, distance - (p.total_m - total))
        return status


@pytest.mark.parametrize("after", [.3, 1., 1.6])
def test_blind_for_0_95_s_keeps_walking(after):
    rig = BlindRig((after, .95), noise=(0., 0.))
    final = rig.run(lambda _: False)
    assert final["state"] == "DONE" and final["segment_index"] == 1 and len(rig.stops()) == 1 and not rig.gaps
    assert .75 < rig.range <= 1.2


def test_blind_for_1_1_s_stops_looks_again_and_continues():
    rig = BlindRig((.5, 1.1), noise=(0., 0.))
    stop = rig.run(lambda s: s["phase"] == "SETTLE")
    assert stop["stop_reason"] == "strict_loss: verdict_gap" and stop["send"] and stop["proposal"] == {"vx_mps": 0., "wz_radps": 0.}
    assert 1. < rig.t - rig.p.tracked_capture_s <= 1.06
    begin = len(rig.log)
    again = rig.run(lambda s: s["phase"] == "ADVANCE")
    assert {row["phase"] for row in rig.log[begin:-1]} == {"SETTLE", "LOOK"} and again["segment_index"] == 2
    assert rig.run(lambda _: False)["state"] == "DONE" and .75 < rig.range <= 1.2


def test_the_range_left_keeps_shrinking_for_the_whole_blind_time():
    """The shortest of the last measurements stays in force until the limit, also when it is older than the newest one."""
    p = departed(2.)
    p._integrate(.4, 0., .1, T0 + .1)
    assert p._moving_stop((T0 + .1, 1.72, 0., None), T0 + .1) is None
    p._integrate(.4, 0., .25, T0 + .35)
    assert p._moving_stop((T0 + .35, 1.86, 0., None), T0 + .35) is None
    now, before = T0 + .35, p.safe_range
    while now < T0 + 1.3:
        now += .05
        p._integrate(.4, 0., .05, now)
        assert p._moving_stop(None, now) is None
        assert p.safe_range == pytest.approx(before - ra.TRAVEL_FACTOR * .4 * .05)
        before = p.safe_range


def test_blind_near_the_target_brakes_before_0_75_m_of_the_shortest_last_range():
    p = departed(1.7)
    p.held_vx = .4
    p._integrate(.4, 0., .1, T0 + .1)
    assert p._moving_stop((T0 + .1, 1.45, 0., None), T0 + .1) is None
    p._integrate(.4, 0., .25, T0 + .35)
    assert p._moving_stop((T0 + .35, 1.65, 0., None), T0 + .35) is None
    now, why = T0 + .35, None
    while not why:
        now += .05
        p._integrate(.4, 0., .05, now)
        why = p._moving_stop(None, now)
    assert why == "clearance_braking" and now - (T0 + .35) < ra.WALK_TRACK_AGE_S
    assert 1.45 - .4 * (now - T0 - .1) - (brake_reserve(.4) - .05) > ra.MIN_RANGE_M


def test_yaw_while_blind_ends_at_the_measured_bearing():
    rig = BlindRig((0., .95), noise=(0., 0.), bearing=.12)
    rig.run(lambda s: s["phase"] == "ADVANCE")
    goal = rig.p.yaw_goal
    while rig.gaps:
        assert rig.step()["phase"] == "ADVANCE" and rig.p.turned <= goal + 1e-3
    assert rig.p.turned > .5 * goal


def test_blind_walks_with_noise_and_bias_never_pass_a_limit():
    for seed in range(60):
        rng = random.Random(seed)
        rig = BlindRig(*[(rng.uniform(0., 2.), rng.uniform(0., 1.5)) for _ in range(2)], bias=rng.uniform(.9, 1.1), seed=seed)
        ages = []
        while rig.status is None or rig.status["state"] not in ("DONE", "ABORTED"):
            if rig.step()["proposal"]["vx_mps"] > 0:
                ages.append(rig.t - rig.p.tracked_capture_s)
        assert max(ages) <= ra.WALK_TRACK_AGE_S + 1e-9 and rig.margin > ra.MIN_RANGE_M and rig.range > .75, seed


def test_steering_never_raises_the_speed_above_a_low_limit():
    rig = SerialRig(noise=(0., 0.), period=.15, planner=make(max_v_mps=.16, max_accel_mps2=.10))
    rig.run(lambda s: s["proposal"]["vx_mps"] >= .16 - 1e-9)
    rig.yaw -= .12
    begin = len(rig.log)
    final = rig.run(lambda _: False)
    assert any(row["proposal"]["wz_radps"] and row["proposal"]["vx_mps"] for row in rig.log[begin:])
    assert max(row["proposal"]["vx_mps"] for row in rig.log) <= .16 + 1e-9 and final["state"] == "DONE"


# ---------------------------------------------------------------- an arrival seen while the body still sways
def swaying(looks, first=ra.EARLY_DWELL_S, period=.1, stop_v=0., after_leg=True, yaws=None):
    """A planner that has just stopped after a leg and gets `looks` (range, bearing in deg) from `first` s after the acknowledged zero on.
    Returns (planner, seconds from the zero to the decision or None)."""
    p, zero = make(), T0 + 5.
    p.start = p.last_time = T0
    p.phase, p.plan_m, p.after_leg, p.stop_v, p.dwell = "SETTLE", 1., after_leg, stop_v, ra.DWELL_S
    p.zero_since, p.zero_after, p.deadline, p.last_time = zero, zero, zero + ra.SETTLE_TIMEOUT_S, zero
    p.prev_look_d, p.last_leg_m, p.leg_index, p.stopped_at = 2., 1., 1, zero
    now = zero
    frames = [(zero + first + i * period, d, b, None if yaws is None else yaws[i]) for i, (d, b) in enumerate(looks)]
    while now < zero + 9. and p.phase in ("SETTLE", "LOOK"):
        now += .01
        ev = None
        if frames and now >= frames[0][0] + .08:
            stamp, d, b, yaw = frames.pop(0)
            ev = event(stamp, d, math.radians(b))
            if yaw is not None:
                half = math.radians(yaw) / 2
                ev["capture"]["pose_sync"] = {"state_near_rpc_midpoint_proxy": {"imu_quaternion_wxyz": [math.cos(half), 0., 0., math.sin(half)]}}
        status = p.update(ev, now, camera_capture_s=now - .02, worker_progress_s=now, ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": now})
        if p.phase in ra.MOTION:
            assert min(p.accepted_window["capture_s"]) >= zero + ra.DWELL_S, "no motion from pictures of the sway"
    p.last_status = status
    return p, None if p.accepted_window is None else p.accepted_window["decision_s"] - zero




def test_an_arrival_well_inside_is_decided_within_a_second():
    p, took = swaying([(.95, 1.)] * 20)
    assert p.terminal == ("DONE", "estimated_visual_goal") and p.accepted_window["early"] is True and took < 1.
    assert len(p.accepted_window["capture_s"]) == ra.SAMPLES and p.last_status["arrival_look"]["stamp"] == p.accepted_window["capture_s"][-1]


@pytest.mark.parametrize("looks,kind", [
    ([(1.07, 0.)] * 20, "DONE"), ([(.66, 0.)] * 20, "DONE"), ([(.95, 7.)] * 20, "DONE"),   # inside, but near a limit
    ([(.95, 5.)] * 4 + [(.95, 9.5)] * 20, "ALIGN"),            # one side of a sway looks like an arrival, the object is off to the side
    ([(1.05, 0.)] * 4 + [(1.12, 0.)] * 20, "ADVANCE"),         # and here it is another leg away
    ([(.95, -2.5), (.95, 2.5)] * 10, "DONE"), ([(.90, 0.), (.98, 0.)] * 10, "DONE")])   # pictures that do not agree
def test_anything_else_waits_for_the_settled_pictures(looks, kind):
    p, took = swaying(looks)
    assert p.phase == kind and p.accepted_window["early"] is False and took >= ra.DWELL_S + .4
    assert min(p.accepted_window["capture_s"]) >= T0 + 5. + ra.DWELL_S


@pytest.mark.parametrize("case", [dict(after_leg=False), dict(stop_v=.22)])
def test_no_early_arrival_after_a_turn_or_a_stop_at_speed(case):
    p, took = swaying([(.95, 0.)] * 20, **case)
    assert p.terminal[0] == "DONE" and p.accepted_window["early"] is False and took >= ra.DWELL_S + .4


def test_a_fast_camera_still_covers_the_sway():
    p, _ = swaying([(.95, 0.)] * 60, period=.03)
    stamps = p.accepted_window["capture_s"]
    assert p.accepted_window["early"] and len(stamps) > ra.SAMPLES and stamps[-1] - stamps[0] >= ra.EARLY_SPAN_S - 1e-6


def test_the_turn_of_the_swaying_body_is_taken_out_of_the_pictures():
    """The object stands still at a heading of 88 deg while the body turns by 3 deg."""
    yaws = [87., 86., 85., 84.5, 84.] + [84.] * 20
    p, _ = swaying([(.9, 88. - yaw) for yaw in yaws], yaws=yaws)
    x, y, _ = p.last_status["arrival_look"]["point"]
    assert p.accepted_window["early"] and math.degrees(math.atan2(y, x)) == pytest.approx(4., abs=.01) and math.hypot(x, y) == pytest.approx(.9)
    raw, _ = swaying([(.9, 88. - yaw) for yaw in yaws])   # without the pose nothing is corrected, and nothing breaks
    assert raw.terminal[0] == "DONE"


def test_the_time_limits_of_a_look_do_not_move():
    for looks, limit in (([], ra.DWELL_S + ra.LOOK_TIMEOUT_S), ([(.95, 0.)] * 4, ra.DWELL_S + ra.LOOK_TIMEOUT_S)):
        p, _ = swaying(looks)
        assert p.terminal == ("ABORTED", "visual recheck timeout") and p.last_time - (T0 + 5.) == pytest.approx(limit, abs=.03)


def test_quick_pictures_start_before_the_first_one_counts_and_never_while_walking():
    for stop_v, wait in ((0., ra.EARLY_DWELL_S), (.3, ra.DWELL_S)):
        p = make()
        p.start = p.last_time = p.zero_since = T0
        p.phase, p.after_leg, p.stop_v, p.dwell, p.deadline = "SETTLE", True, stop_v, ra.DWELL_S, T0 + 5.
        quick = {}
        for i in range(1, 100):
            now = T0 + i / 100
            quick[i] = p.update(None, now, camera_capture_s=now, worker_progress_s=now, ack={"vx_mps": 0., "wz_radps": 0., "received_monotonic_s": now})["quick_pictures"]
        assert min(i for i in quick if quick[i]) / 100 == pytest.approx(wait - ra.PICTURE_LEAD_S, abs=.011)
    rig = start(3.)
    rig.walk()
    assert not any(s["quick_pictures"] for s in rig.log if s["phase"] == "ADVANCE")


@pytest.mark.parametrize("pose", [None, True, {}, {"state_near_rpc_midpoint_proxy": None}, {"state_near_rpc_midpoint_proxy": {"imu_quaternion_wxyz": [1., 0., 0.]}},
                                  {"state_near_rpc_midpoint_proxy": {"imu_quaternion_wxyz": [math.nan, 0., 0., 1.]}}])
def test_a_missing_or_broken_pose_only_means_no_yaw(pose):
    assert ra.body_yaw({"capture": {"ok": True, "pose_sync": pose}}) is None and ra.body_yaw({}) is None


@pytest.mark.parametrize("factor,spread", [(1.5, .35), (.7, .35), (1.25, .2)])
def test_a_range_that_is_wrong_by_one_factor_does_not_end_the_leg(factor, spread):
    """A TV on a cabinet: every range is too long by the same factor, so it shrinks faster than the robot walks. Each leg ended with
    stale_metric (simulation, 2026-12-24 15:42). With the spread of the range known, the planner follows it."""
    rig = Rig(3.4 / max(factor, 1.), bias=factor)
    plain = rig.captured_event
    rig.captured_event = lambda stamp, distance: (lambda e: e["body_frame_proposal"].update(range_spread=spread) or e)(plain(stamp, distance))
    end = rig.run(lambda s: False)
    assert "stale_metric" not in {s["stop_reason"] for s in rig.log} and end["reason"] == "estimated_visual_goal"
    assert rig.d0 - rig.walked >= ra.MIN_RANGE_M / max(factor, 1.) - .02


def test_the_wider_gate_is_only_for_a_range_of_unsure_height():
    planner = make()
    assert planner._innovation_max(3.) == ra.INNOVATION_MAX_M and planner._innovation_max(6.) == ra.innovation_max(6.)
    planner.range_spread = .2
    assert planner._innovation_max(1.) == ra.INNOVATION_MAX_M and planner._innovation_max(4.) == pytest.approx(.8)
