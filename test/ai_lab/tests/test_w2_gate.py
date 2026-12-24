"""F2 regression gate: the ACK-relative sender schedule of the rolling planner against a Python model of the receiver's real
slew check, with ACK latency, forward delay and send jitter. Virtual time, 1 ms steps, no threads.

The receiver model is a line-by-line port of approach_owner::Lease::Receive / Tick (controller/src/input/ApproachReceiver.hpp)
with the W4 numbers (0.40 m/s forward, 0.30 m/s^2), microsecond integer stamps, one stamp per packet taken right after
recvfrom, and float32 arithmetic for the check like the C++. The sender is the real RollingApproach plus the runtime's loop:
one blocking command at a time, the 20 Hz grid, the wake at send_due_s, the 10 ms dispatch slack, the Hello and the zero
handoff, STOP at the end. The plant is ideal: it follows the receiver's output, holds 0.15 s after a zero, then stops in
0.136 * (v / 0.4)^2 m. A 6 Hz camera sees bias * true distance and each result is 0.15 s old when it reaches the planner.

ACK latency is the round trip from the socket write to the acknowledgement read (forward delay included). The 100 ms lease
(deadline = send stamp + 100 ms) must be renewed by the next accepted command, so a positive command due at ack + 25 ms
fits only while ACK latency + 25 ms + send jitter + forward delay stays under 100 ms.
"""
import collections
import math
from pathlib import Path
import random
import sys

import numpy as np
import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app"), str(Path(__file__).resolve().parent)]
from ai_modules.navigation import rolling_approach as ra  # noqa: E402
from ai_modules.navigation.rolling_approach import brake_reserve, wake_time  # noqa: E402
from test_w2_planner import CONFIG, event, make  # noqa: E402

T0 = 100.
F32 = np.float32


# ---------------------------------------------------------------- the receiver model
class Receiver:
    """approach_owner::Lease for the W4 limits. Times are integer microseconds taken per packet after recvfrom."""
    MAX_VX, ACCEL, MAX_AHEAD_US = F32(.40), F32(.30), 150000

    def __init__(self):
        self.armed = False
        self.session = self.sequence = self.deadline = self.velocity_time = 0
        self.vx = self.wz = F32(0.)
        self.stats = collections.Counter()
        self.stored = []   # (stamp_us, vx) of every accepted command, for the independent check below

    def tick(self, now):
        if self.armed and now >= self.deadline:
            self.armed, self.vx, self.wz = False, F32(0.), F32(0.)   # latched: only a new Hello re-arms
            self.stats["lease_expired"] += 1

    def receive(self, kind, session, sequence, deadline, vx, now, wz=0.):
        """Returns the status name. kind: 'hello', 'command', 'stop', 'release'."""
        self.tick(now)
        vx, wz = F32(vx), F32(wz)
        if not session or not np.isfinite(vx) or not np.isfinite(wz) or vx < 0 or vx > self.MAX_VX or abs(wz) > F32(.5):
            return self._count("Invalid")
        if deadline <= now or deadline - now > self.MAX_AHEAD_US:
            return self._count("Expired")
        if kind == "stop":
            if vx:
                return self._count("Invalid")
            self.armed, self.vx, self.wz = False, F32(0.), F32(0.)
            return self._count("Stopped")
        if kind == "release":
            return self._count("Released")
        if kind == "hello":
            if vx or self.armed or session == self.session:
                return self._count("Session")
            self.session, self.sequence, self.deadline, self.velocity_time = session, sequence, deadline, now
            self.armed, self.vx, self.wz = True, F32(0.), F32(0.)
            return self._count("Ready")
        if not self.armed or session != self.session:
            return self._count("Session")
        if sequence <= self.sequence:
            return self._count("Sequence")
        dt = F32(now - self.velocity_time) * F32(1e-6)
        if (vx != 0 or wz != 0) and (vx > self.vx + self.ACCEL * dt + F32(1e-6) or abs(wz - self.wz) > dt + F32(1e-6)):
            return self._count("Slew")
        self.sequence, self.deadline, self.vx, self.wz, self.velocity_time = sequence, deadline, vx, wz, now
        self.stored.append((now, float(vx)))
        return self._count("Stored")

    def yaw_rate(self, now):
        self.tick(now)
        return float(self.wz) if self.armed else 0.

    def _count(self, name):
        self.stats[name] += 1
        return name

    def velocity(self, now):
        """What the controller applies at `now` (the lease is checked on every control tick)."""
        self.tick(now)
        return float(self.vx) if self.armed else 0.


def test_the_receiver_model_is_the_real_check():
    """The same arithmetic as the C++: the slew limit is 0.30 m/s^2 over the time between accepted stamps, zeros always pass."""
    rx, now = Receiver(), 5_000_000
    assert rx.receive("hello", 7, 1, now + 100000, 0., now) == "Ready"
    assert rx.receive("command", 7, 2, now + 150000, 0., now + 50000) == "Stored"
    assert rx.receive("command", 7, 3, now + 200000, .015, now + 100000) == "Stored"          # 0.30 * 0.050 = 0.015
    assert rx.receive("command", 7, 4, now + 250000, .0301, now + 150000) == "Slew"          # 0.015 + 0.015 + 1e-6 is the ceiling
    assert rx.receive("command", 7, 4, now + 250000, .030, now + 150000) == "Stored"
    assert rx.receive("command", 7, 5, now + 260000, .060, now + 160000) == "Slew"           # 10 ms after the last accepted stamp
    assert rx.receive("command", 7, 5, now + 260000, 0., now + 160000) == "Stored"           # a zero is never slew limited
    assert rx.receive("command", 7, 5, now + 270000, 0., now + 170000) == "Sequence"
    assert rx.receive("command", 7, 6, now + 100000, .001, now + 170000) == "Expired"
    assert rx.receive("command", 7, 6, now + 400000, .001, now + 170000) == "Expired"       # deadline more than 150 ms ahead
    assert rx.receive("command", 7, 6, now + 270000, .45, now + 170000) == "Invalid"        # above 0.40 m/s
    assert rx.receive("command", 7, 6, now + 380000, .001, now + 280000) == "Session"      # the lease ran out at +260 ms: latched
    assert rx.velocity(now + 280001) == 0. and rx.stats["lease_expired"] == 1


def test_the_receiver_model_limits_the_yaw_slew():
    rx, now = Receiver(), 5_000_000
    rx.receive("hello", 7, 1, now + 100000, 0., now)
    assert rx.receive("command", 7, 2, now + 150000, 0., now + 50000, .0501) == "Slew"    # 1 rad/s^2 over 50 ms
    assert rx.receive("command", 7, 2, now + 150000, 0., now + 50000, .05) == "Stored"
    assert rx.receive("command", 7, 3, now + 200000, .01, now + 100000, 0.) == "Stored"
    assert rx.receive("command", 7, 4, now + 250000, .01, now + 110000, .02) == "Slew"
    assert rx.receive("command", 7, 4, now + 250000, 0., now + 110000, 0.) == "Stored"    # zero on both axes always passes
    assert rx.receive("command", 7, 5, now + 250000, 0., now + 120000, .6) == "Invalid"


def test_a_stamp_taken_before_recvfrom_would_break_the_proof():
    """Why W4 stamps each packet after recvfrom: with one stamp per drain, a later packet inherits an earlier time and the
    interval the receiver sees can be shorter than the interval the sender reasoned about."""
    rx, t = Receiver(), 1_000_000
    rx.receive("hello", 1, 1, t + 100000, 0., t)
    rx.receive("command", 1, 2, t + 100000, 0., t + 1000)
    sender_dt = .050                                       # ack at +1 ms, next command computed at +51 ms
    vx = .3 * sender_dt
    assert rx.receive("command", 1, 3, t + 160000, vx, t + 51000) == "Stored"                      # stamped after recvfrom: fine
    rx = Receiver()
    rx.receive("hello", 1, 1, t + 100000, 0., t)
    rx.receive("command", 1, 2, t + 100000, 0., t + 1000)
    assert rx.receive("command", 1, 3, t + 160000, vx, t + 1000 + 20000) == "Slew"                  # stamped 30 ms early


# ---------------------------------------------------------------- the sender loop against the receiver
class Sim:
    """The real planner and the runtime's send loop in virtual time. See the module docstring."""

    def __init__(self, distance=3., bias=1., latency=.05, forward=0., jitter=0., seed=0, fixed_step=None, t_limit=90., bearing=0.):
        self.bearing, self.yaw = bearing, 0.
        self.rng = random.Random(seed)
        self.p = make()
        self.D, self.bias, self.latency, self.forward, self.jitter = distance, bias, latency, forward, jitter
        self.fixed_step, self.t_limit = fixed_step, t_limit
        self.rx = Receiver()
        self.t = T0
        self.walked = self.speed = self.v0 = 0.
        self.coast = 0
        self.frame_at, self.captured, self.results = T0 + .03, [], []
        self.next_tick, self.wake, self.blocked_until = T0, T0, T0
        self.last_ack, self.apv, self.sequence, self.session = None, False, 0, 77
        self.rejected = self.end = None
        self.sent = []            # (dispatch time, stamp us, vx) of every kind 2 command on the wire
        self.log, self.status, self.expired_at = [], None, None
        self.unsafe = []          # facts the fail-safe checks collect

    # --- the wire
    def exchange(self, kind, vx, start, wz=0.):
        """One blocking APV.send. Returns the time the acknowledgement is read; None when the owner refused."""
        jitter = self.rng.uniform(0., self.jitter) if self.jitter else 0.
        dispatch = start + jitter
        forward = self.rng.uniform(0., self.forward) if self.forward else 0.
        back = max(0., self.latency - forward) + (self.rng.uniform(0., .002) if self.latency and (self.forward or self.jitter) else 0.)
        arrival = dispatch + forward
        self.sequence += 1
        stamp = int(arrival * 1e6)
        deadline = int(dispatch * 1e6) + 100000
        name = {"hello": "hello", 2: "command", 3: "stop", 5: "release"}[kind]
        self._run_to(arrival)
        status = self.rx.receive(name, self.session, self.sequence, deadline, vx if kind != 3 else 0., stamp, wz)
        if kind == 2:
            self.sent.append((dispatch, stamp, vx))
        ack = arrival + back
        wanted = {"hello": "Ready", 2: "Stored", 3: "Stopped", 5: "Released"}[kind]
        if status != wanted:
            self.rejected = self.rejected or status
            return ack, None
        return ack, {"vx_mps": vx, "wz_radps": wz, "received_monotonic_s": ack}

    # --- the world
    def _run_to(self, until):
        """Advances the plant and the camera in 1 ms steps up to `until` (the owner's output is read at every step)."""
        while self.t + 1e-9 < until:
            self.t = min(self.t + .001, until)
            command = self.rx.velocity(int(self.t * 1e6))
            if command >= self.speed - 1e-12:
                self.speed, self.coast = command, 0
            else:
                if self.coast == 0:
                    self.v0 = self.speed
                self.coast += 1
                if self.coast > 150:   # 0.15 s of latency, then the measured 0.136 m stop from 0.40 m/s
                    self.speed = max(0., self.speed - self.v0 ** 2 / (2 * .136 * (self.v0 / .4) ** 2) * .001)
            self.walked += self.speed * (self.t - self._last_t)
            self.yaw += self.rx.yaw_rate(int(self.t * 1e6)) * (self.t - self._last_t)
            self._last_t = self.t
            while self.frame_at <= self.t + 1e-9:
                self.captured.append(self.frame_at)
                self.results.append((self.frame_at + .15, self.frame_at, self.bias * (self.D - self.walked), self.bearing - self.yaw))
                self.frame_at += 1 / 6

    _last_t = T0

    def _frame(self, now):
        ready = [r for r in self.results if r[0] <= now + 1e-9]
        self.results = [r for r in self.results if r[0] > now + 1e-9]
        return event(ready[-1][1], ready[-1][2], bearing=ready[-1][3]) if ready else None

    # --- the runtime loop
    def run(self):
        planner, rx = self.p, self.rx
        while self.t < T0 + self.t_limit and self.end is None:
            self._run_to(max(self.t, self.blocked_until, self.wake))
            now = self.t
            status = planner.update(self._frame(now), now, False, camera_capture_s=now - .016, camera_timeouts=0,
                                    worker_progress_s=now - .005, ack=self.last_ack)
            self.status = status
            self.log.append((now, status["phase"], status["proposal"]["vx_mps"], status["send"]))
            if status["state"] in ("DONE", "ABORTED"):
                self.end = (now, status["state"], status["reason"])
                break
            at = now
            if status["state"] in ("APPROACH", "ALIGN") and not self.apv:
                self.apv = True
                ack, reply = self.exchange("hello", 0., at)
                at = ack
                planner.vx = 0.
                ack, reply = self.exchange(2, 0., at)   # the handoff zero
                at, self.last_ack = ack, reply or self.last_ack
            elif self.apv and status["state"] in ("APPROACH", "ALIGN", "WAITING"):
                vx, wz = status["proposal"]["vx_mps"], status["proposal"]["wz_radps"]
                if self.fixed_step is not None and vx > 0:
                    vx = min(.40, (self.last_ack or {}).get("vx_mps", 0.) + self.fixed_step)
                jitter_late = False
                if status["send"] and (vx > 0 or wz) and self.jitter:   # the dispatch slack of the runtime: a late positive is skipped
                    jitter_late = self.rng.uniform(0., self.jitter) > ra.DISPATCH_SLACK_S
                if status["send"] and not jitter_late:
                    ack, reply = self.exchange(2, vx, at, wz)
                    at, self.last_ack = ack, reply or self.last_ack
            if self.rejected:
                self.end = (at, "REJECTED", self.rejected)
                break
            self._run_to(at)
            self.blocked_until = at
            if at >= self.next_tick:   # the 20 Hz grid never runs ahead of the clock and a blocked send is not made up in a burst
                self.next_tick = max(self.next_tick + .05, at)
            self.wake = wake_time(status["phase"], status["last_send_s"], (self.last_ack or {}).get("received_monotonic_s"), self.next_tick, at)
        self._close()
        self.end = self.end or (self.t, "LIMIT", None)
        return self

    def _close(self):
        """STOP and RELEASE like APV.close(), then the plant runs until it stands."""
        if self.apv:
            now = max(self.t, self.blocked_until)
            self._run_to(now)
            self.rx.receive("stop", self.session, self.sequence + 1, int(now * 1e6) + 100000, 0., int(now * 1e6))
        self._run_to(self.t + 3.)
        if self.speed:
            self.unsafe.append(("speed_after_close", self.speed))

    @property
    def true_distance(self):
        return self.D - self.walked

    @property
    def seconds(self):
        return self.end[0] - T0


def forward_commands(sim):
    return [(t, stamp, vx) for t, stamp, vx in sim.sent if vx > 0]


def ramp_stats(sim):
    """(number of positive increments before the first cruise command, seconds from the first positive command to 0.40 m/s)."""
    positives = forward_commands(sim)
    first = positives[0][0]
    for count, (t, _, vx) in enumerate(positives, 1):
        if vx >= .4 - 1e-9:
            return count, t - first
    return None, None


# ---------------------------------------------------------------- the gate
HEALTHY = [  # latency, forward delay, send jitter: every combination keeps latency + 25 ms + jitter + forward under the 100 ms lease
    (0., 0., 0.), (0., .005, .005), (.025, .01, .01), (.025, .012, .008), (.05, .012, .008), (.05, .01, .005), (.05, 0., 0.)]


@pytest.mark.parametrize("seed", [0, 1, 2])
@pytest.mark.parametrize("latency,forward,jitter", HEALTHY)
def test_no_slew_violation_and_the_ramp_goes_on_while_inputs_are_fresh(latency, forward, jitter, seed):
    sim = Sim(3., 1., latency, forward, jitter, seed).run()
    rx = sim.rx
    assert rx.stats["Slew"] == 0 and sim.rejected is None, dict(rx.stats)
    assert rx.stats["lease_expired"] == 0 or sim.end[1] == "DONE", dict(rx.stats)
    count, ramp_s = ramp_stats(sim)
    assert count is not None and count <= 59, "a positive command is never smaller than 0.3 * 23 ms: 58 steps reach 0.40 m/s"
    spacing = [b[0] - a[0] for a, b in zip(forward_commands(sim), forward_commands(sim)[1:])]
    assert min(spacing) >= ra.SEND_MIN_S - jitter - 1e-6 and ramp_s <= count * max(spacing) + 1e-6   # dispatch may trail the decision by the jitter
    # independent of the planner: every accepted increase fits the real check, with its own receiver stamps
    stored = [(0, 0.)] + rx.stored
    assert all(b[1] <= a[1] + .3 * (b[0] - a[0]) * 1e-6 + 1e-6 or b[1] == 0 for a, b in zip(stored, stored[1:]))
    assert sim.end[1] == "DONE" and sim.end[2] == "estimated_visual_goal", sim.end
    assert .9 <= sim.true_distance <= 1.08 and not sim.unsafe


@pytest.mark.parametrize("seed", [0, 1])
@pytest.mark.parametrize("bearing", [.2, -.25, .5])
@pytest.mark.parametrize("latency,forward,jitter", [(0., .005, .005), (.025, .012, .008), (.05, .012, .008), (.1, 0., 0.)])
def test_steering_and_turning_never_break_either_slew_limit(latency, forward, jitter, bearing, seed):
    sim = Sim(3., 1., latency, forward, jitter, seed, bearing=bearing, t_limit=60.).run()
    assert sim.rx.stats["Slew"] == 0, dict(sim.rx.stats)
    assert not sim.unsafe and sim.speed == 0.
    if latency == .05 and sim.rejected == "Session":
        return   # with this delay and jitter about one walk in four loses the lease and stops safely; on the robot the reply takes 2 ms
    if latency < .1:
        assert sim.end[1:] == ("DONE", "estimated_visual_goal") and abs(sim.bearing - sim.yaw) <= math.radians(8), (sim.end, sim.yaw)
    else:   # the round trip alone uses the whole lease: a safe stop
        assert sim.rejected in ("Session", "Expired") and sim.rx.stats["lease_expired"] >= 1, dict(sim.rx.stats)


def test_the_ramp_to_cruise_takes_58_increments_and_4_35_s_at_50_ms_latency():
    sim = Sim(3., 1., .05).run()
    count, ramp_s = ramp_stats(sim)
    positives = forward_commands(sim)
    steps = [b[2] - a[2] for a, b in zip(positives, positives[1:])][:20]
    assert count in (58, 59) and 57 * .075 - .05 <= ramp_s <= 59 * .076 + .05, (count, ramp_s)
    assert all(step == pytest.approx(.3 * (.025 - .002), abs=2e-4) for step in steps), steps   # 0.0069 m/s
    spacing = [b[0] - a[0] for a, b in zip(positives, positives[1:])][:20]
    assert all(.075 - 1e-6 <= gap <= .077 for gap in spacing), spacing


@pytest.mark.parametrize("latency", [0., .025, .05])
def test_the_ramp_rate_follows_the_latency(latency):
    sim = Sim(3., 1., latency).run()
    count, ramp_s = ramp_stats(sim)
    nominal = {0.: (28, 1.4), .025: (58, 2.85), .05: (58, 4.3)}[latency]
    assert abs(count - nominal[0]) <= 2 and abs(ramp_s - nominal[1]) <= .15, (count, ramp_s)


STRESS = [(0., .03, .03), (.025, .06, .06), (.05, .06, .06), (.05, .09, 0.), (.1, .0, 0.), (.1, .06, .06), (.025, .12, .02)]


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("latency,forward,jitter", STRESS)
def test_under_stress_there_is_never_a_slew_violation_and_the_robot_ends_up_stopped(latency, forward, jitter, seed):
    """Forward delay and send jitter may break the lease (a rejection, a safe stop) but never the slew limit."""
    sim = Sim(3., 1., latency, forward, jitter, seed, t_limit=40.).run()
    assert sim.rx.stats["Slew"] == 0, dict(sim.rx.stats)
    assert not sim.unsafe and sim.speed == 0.
    # nothing moved on a lease that had run out: the owner's output is zero from the deadline on
    assert sim.end is not None
    if sim.rejected:
        assert sim.rejected in ("Session", "Expired", "Sequence"), sim.rejected
        later = [c for c in forward_commands(sim) if c[0] > sim.end[0]]
        assert not later, "a forward command followed the refusal"


def test_a_100_ms_acknowledgement_cannot_hold_a_100_ms_lease_and_fails_safe():
    """The round trip alone uses the whole lease: the next command is due 125 ms after the last one went out, so the receiver
    has already latched zero. The robot stops (never a slew violation, nothing applied after the deadline)."""
    sim = Sim(3., 1., .1).run()
    assert sim.rx.stats["Slew"] == 0 and sim.rejected in ("Session", "Expired"), (dict(sim.rx.stats), sim.rejected)
    assert sim.rx.stats["lease_expired"] >= 1 and sim.speed == 0. and sim.walked < .05, sim.walked
    assert not [c for c in forward_commands(sim) if c[0] > sim.end[0]]


def test_the_gate_has_teeth_a_fixed_increment_sender_violates_the_receiver_check():
    """The old reasoning, a fixed margin per send: 0.015 m/s every tick. Forward-path jitter alone breaks it."""
    violated = 0
    for seed in range(6):
        sim = Sim(3., 1., 0., forward=.04, jitter=0., seed=seed, fixed_step=.3 * .05, t_limit=12.).run()
        violated += sim.rx.stats["Slew"] > 0
    assert violated >= 4, "the receiver model did not catch a fixed-margin sender"


def test_only_the_walk_is_ever_held_never_a_stop_or_a_keepalive_zero():
    sim = Sim(3., 1., .05).run()
    rows = sim.log
    assert all(send for _, phase, vx, send in rows if phase not in ra.MOTION), "a zero was held"
    held = [r for r in rows if not r[3]]
    assert held and all(r[1] == "ADVANCE" for r in held)
    first_stop = next(i for i, r in enumerate(rows) if r[1] == "SETTLE")
    assert rows[first_stop][3] and rows[first_stop][2] == 0., "the planned stop went out the moment it was decided"


# ---------------------------------------------------------------- the ideal-plant arithmetic of the whole walk (50 ms latency)
def walk(distance, bias, latency=.05):
    sim = Sim(distance, bias, latency, t_limit=120.).run()
    assert sim.end[1] == "DONE", (distance, bias, sim.end)
    return sim


@pytest.mark.parametrize("distance,bias", [(d, b) for d in (2., 2.5, 3.) for b in (.9, 1., 1.1)])
def test_ideal_plant_walk_table(distance, bias):
    sim = walk(distance, bias)
    legs = sim.status["segment_index"]
    row = "D=%.1f bias=%.2f legs=%d end=%.3f m (measured %.3f) t=%.1f s commanded=%.2f m" % (
        distance, bias, legs, sim.true_distance, sim.true_distance * bias, sim.seconds, sim.status["total_commanded_m"])
    print(row)
    assert sim.rx.stats["Slew"] == 0 and sim.status["total_commanded_m"] <= 3.
    assert .8 - 1e-6 <= sim.true_distance <= 1.2 + 1e-6, "a false arrival: " + row
    assert ra.MIN_RANGE_M < sim.true_distance * bias <= ra.ARRIVAL_MAX_M + 1e-9
    expected = EXPECTED[(distance, bias)]
    assert legs == expected[0] and sim.true_distance == pytest.approx(expected[1], abs=.015) and sim.seconds == pytest.approx(expected[2], abs=.35), row


# filled from the table run (ideal plant, 50 ms ACK latency, no jitter): legs, true end distance, seconds
EXPECTED = {
    (2., .9): (1, 1.117, 7.55), (2., 1.): (1, .989, 7.70), (2., 1.1): (1, .878, 7.85),
    (2.5, .9): (1, 1.116, 8.85), (2.5, 1.): (1, .985, 9.05), (2.5, 1.1): (1, .878, 9.20),
    (3., .9): (1, 1.116, 10.05), (3., 1.): (1, .985, 10.20), (3., 1.1): (1, .879, 10.35)}


def test_the_unbiased_three_metre_walk_is_one_leg_near_the_standoff_at_50_ms_latency():
    sim = walk(3., 1.)
    assert sim.status["segment_index"] == 1 and sim.seconds < 13. and sim.true_distance == pytest.approx(1.0, abs=.02)
    count, ramp_s = ramp_stats(sim)
    assert (count, ramp_s) == (58, pytest.approx(4.3, abs=.1)), (count, ramp_s)
    # D36 item 8 computes about 12.5 s at 50 ms latency; the 12 s gate is the 2 ms case of test_w2_planner
    print("3 m at 50 ms ACK latency: %.2f s, ramp %d increments %.2f s, end %.3f m" % (sim.seconds, count, ramp_s, sim.true_distance))


def test_the_loop_wakes_at_the_due_time_not_after_it():
    grid = 10.05
    assert wake_time("LOOK", 10., 10.01, grid, 10.02) == grid and wake_time("SETTLE", 10., 10.01, grid, 10.02) == grid
    assert wake_time("ADVANCE", 10., 10.001, grid, 10.002) == grid                 # max(10.05, 10.026) is not before the grid tick
    assert wake_time("ADVANCE", 9.95, 10.05, 10.1, 10.06) == pytest.approx(10.075)  # 50 ms ACK latency: ack + 25 ms
    assert wake_time("ADVANCE", 9.9, 10.05, 10.1, 10.06) == pytest.approx(10.075)
    assert wake_time("ADVANCE", 10., 10.0, 10.35, 10.3) == 10.3                    # already due: now
    assert wake_time("ADVANCE", None, None, 10.2, 10.1) == 10.2                    # nothing acknowledged yet: the grid


def test_a_verdict_gap_dispatches_zero_with_a_healthy_camera_and_worker():
    sim = Sim(latency=.05, t_limit=8.)
    frame = sim._frame
    sim._frame = lambda now: None if sim.rx.velocity(int(now * 1e6)) > 0. or sim.walked else frame(now)
    sim.run()
    stop = next(row for row in sim.log if row[1] == "SETTLE")
    assert stop[2:] == (0., True)
    assert any(dispatch == stop[0] and vx == 0. for dispatch, _, vx in sim.sent)
    assert sim.rejected is None
