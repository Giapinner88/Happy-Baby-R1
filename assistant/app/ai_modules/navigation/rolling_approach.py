"""Rolling approach planner: one stationary look plans a whole leg of up to 2 m at up to 0.40 m/s.

Pure: no threads, no I/O, no clock reads; time is passed in. Every input that is missing, stale or inconsistent
commands zero. Distances and angles integrated here are acknowledged commands, never measured displacement.
update() returns the VisualSegments status contract, so runtime.py can pick either planner through one factory.
Python never commands lateral or reverse motion.

Flow: LOOK (1.50 s at acknowledged zero on both axes, then 5 new distinct frames, median) -> arrival, or a leg plan ->
ADVANCE (accelerate, cruise and brake so that the commanded area equals the leg) -> SETTLE -> LOOK.
A measured bearing above 0.05 rad is turned by one yaw pulse of that size during the leg, with vx <= 0.20 m/s while it
lasts. Above 0.30 rad, or when the leg is too short to hold the pulse, the robot turns in place first (ALIGN, at most
0.45 rad/s and 5 s, then SETTLE and LOOK); two ALIGN in a row abort. Frames taken while moving may only shorten a leg.
Arrival is decided only by a stationary look, 0.88 <= d <= 1.08 m whatever the bearing (the standoff stays 1.00 m; with
a uniform depth bias of +-10 % that band guarantees a true distance of 0.80 to 1.20 m).

Frozen input contract of update(event, now, cancelled=False, *, ...). W2b and the simulator build against it.
All stamps are time.monotonic() seconds on the clock of `now`.
  event             Perception observation as VisualSegments.update takes it, or None when there is no new one.
                    Used: error, capture.ok, local_requested_monotonic_s (capture time of the frame), tracker.status
                    ('tracked'|'recovering'|'lost'|'lost_latched'), tracker.reason, tracker.target_id,
                    tracker.first_loss_reason (optional, else remembered here), tracker.order_valid (for
                    out_of_order_or_gap), temporal, body_frame_proposal. Tracked capture time is
                    local_requested_monotonic_s of the newest event whose tracker.status is 'tracked'.
  camera_capture_s  Capture stamp of the newest valid camera image (camera age = now - it). None: no image yet.
                    Age >= 0.30 s: zero and discard the leg or the look; >= 0.45 s: terminal fault.
  camera_timeouts   Consecutive camera RPC timeouts (int). 2: terminal fault.
  worker_progress_s Stamp of the last progress of the perception worker. Older than 0.50 s: terminal fault.
                    None: nothing may move.
  ack               Newest owner acknowledgement, the dict APV.send returns: vx_mps, wz_radps and
                    received_monotonic_s (taken after the reply arrived). None only before anything was sent;
                    the robot then counts as stopped since the first update (the known stopped state W2b
                    guarantees at task start). In shadow mode W2b must synthesise it from the last proposal.
  evidence          Newest local template match record {'ok': bool, 'capture_s': float, 'target_id': optional},
                    ok only for a fresh, unique match. Needed to continue past an explicit loss when
                    strict_loss_stop is false; never refreshes the tracking budget.
  hard_fault        None, or a reason string for a sensor error or dead worker: terminal at once.
Output: the VisualSegments status plus weak, first_loss_reason, stop_reason, plan_m, camera_age_s, zero_ack_since_s,
send, send_due_s and last_send_s.
Sender schedule (C6, ACK-relative, ADVANCE and ALIGN). One command is outstanding at a time: the runtime sends the
proposal on every update whose `send` is true, at `now`, and waits for its acknowledgement. A walking command, braking
included, is due no earlier than max(last_send + 0.050, ack_received + 0.025); before that `send` is false, send_due_s is
the due time, the proposal holds the acknowledged speeds and nothing goes out. The runtime wakes at that due time
(wake_time), not only on the 20 Hz grid. At dispatch q = min(0.050, max(0, now - ack_received - 0.002)): the forward speed
rises by at most max_accel * q and the yaw rate changes by at most q rad/s. Causality gives r0 <= ack_received <= now <= r1
for consecutive accepted receiver stamps, so q <= r1 - r0 and the receiver's slew checks cannot fail whatever the forward
delay. With latency = ack_received - last_send and h = max(0.050, latency + 0.025), the speed sent is the largest one whose
braking staircase at max_accel still fits in the distance (or angle) left. A safety stop is never held.
capture_epoch grows when the 1.50 s dwell ends (ask for a fresh capture then). Terminal reasons: DONE
'estimated_visual_goal'; losses 'target_lost: <first reason>', 'visual recheck timeout', 'initial visual measurement
timeout', 'look_once alignment not converged' (all already T5 losses); faults 'rolling_fault: <why>'; and
'too_close', 'leg_limit', 'depth_no_progress', 'insufficient_motion_budget', 'motion_settle_timeout', 'cancelled',
'visual segment time budget', 'commanded distance budget', 'visual segment control gap', 'invalid control clock'.
"""
import collections
import math
import statistics
from ai_modules.vision.range_window import range_ready

V_CAP, A_CAP = .40, .30
STANDOFF_M, ARRIVAL_MIN_M, ARRIVAL_MAX_M = 1., .88, 1.08
MAX_LEG_M, MAX_LEGS, MAX_LEG_S, MIN_LEG_M = 2., 4, 20., .10
SAMPLES, WINDOW_S, WINDOW_SPAN_M = 5, 2., .30
DWELL_S, LOOK_TIMEOUT_S, SETTLE_TIMEOUT_S = 1.5, 5., 5.
MEASUREMENT_MAX_AGE_S = .60
CAMERA_STALE_S, CAMERA_FAULT_S, CAMERA_TIMEOUTS, WORKER_STALL_S = .30, .45, 2, .50
ACK_MAX_AGE_S, ACK_LATENCY_S, ACK_WINDOW_S, TICK_S, MAX_GAP_S = .25, .002, .050, .05, .25
SEND_MIN_S, ACK_GAP_S, SEND_EPS_S, DISPATCH_SLACK_S = .050, .025, 1e-6, .010
WEAK_MAX_M, WEAK_MAX_S, WEAK_FACTOR, GUARD_S, EVIDENCE_MAX_AGE_S = .40, 1., 1.05, .10, .30
MAX_WALK_BEARING_RAD = .30
NO_PROGRESS_MIN_LEG_M, NO_PROGRESS_MIN_GAIN_M = .15, .03
YAW_IGNORE_RAD, STEER_MAX_RADPS, ALIGN_MAX_RADPS, ALIGN_TIMEOUT_S, YAW_ACK_MAX_RADPS = .05, .20, .45, 5., .50
STEER_MAX_MPS, FORWARD_MIN_MPS, FORWARD_MIN_S, RATE_MIN = .20, .05, .10, 1e-6
MOTION = ('ADVANCE', 'ALIGN')
KEYS = {'enabled', 'strict_loss_stop', 'max_v_mps', 'max_accel_mps2'}
WEAK_REASONS = {'forward_flow_failed', 'backward_flow_failed', 'insufficient_consistent_features',
                'insufficient_features_after_update', 'affine_estimation_failed', 'geometry_gate'}
GONE_REASONS = {'object_outside_image', 'appearance_mismatch'}
STATE = {'LOOK': 'WAITING', 'SETTLE': 'WAITING', 'ADVANCE': 'APPROACH', 'ALIGN': 'ALIGN', 'DONE': 'DONE', 'ABORTED': 'ABORTED'}


def _num(value):
    return type(value) in (int, float) and math.isfinite(value)


def brake_reserve(speed):
    """Offline braking reserve B(v) in metres: measured stop, 0.15 s of latency, 0.05 m margin. 0.246 m at 0.40 m/s."""
    v = min(abs(speed), V_CAP)
    return .136 * (v / V_CAP) ** 2 + .15 * v + .05


def _area(speed, step, h):
    """h * sum(max(speed - k * step, 0)): what is still commanded when this speed goes out now and then brakes by `step`."""
    total = 0.
    while speed > 0:
        if step <= 0:
            return math.inf
        total, speed = total + speed, speed - step
    return h * total


def profile_speed(remaining, step, h, top):
    """The largest speed up to `top` whose braking staircase fits in `remaining` (32 bisections)."""
    remaining = max(0., remaining)
    if _area(top, step, h) <= remaining:
        return top
    low, high = 0., top
    for _ in range(32):
        middle = (low + high) / 2
        low, high = (middle, high) if _area(middle, step, h) <= remaining else (low, middle)
    return low


def steer_rate(bearing, turned, ack_wz, latency, q, h, cap):
    """Next yaw rate of one pulse of `bearing` rad, `turned` rad of it already commanded. Never changes by more than q."""
    sign = math.copysign(1., bearing)
    top = min(cap, abs(ack_wz) + q)
    rate = max(0., abs(ack_wz) - q, profile_speed(abs(bearing) - sign * (turned + ack_wz * latency), q, h, top))
    return sign * rate if rate >= RATE_MIN else 0.


def cadence(latency):
    """(h, q) expected for an acknowledgement latency: the send spacing and the slew time of one command."""
    h = max(SEND_MIN_S, latency + ACK_GAP_S)
    return h, min(ACK_WINDOW_S, max(0., h - latency - ACK_LATENCY_S))


def wake_time(phase, last_send, ack_recv, next_tick, now):
    """When the control loop should run again. Normally the next 20 Hz tick; while the robot walks or turns, also the moment the next
    positive command is due, max(last_send + 50 ms, ack + 25 ms), if that comes sooner (status: phase, last_send_s)."""
    if phase not in MOTION:
        return next_tick
    if ack_recv is None:
        return next_tick
    due = max(-math.inf if last_send is None else last_send + SEND_MIN_S, ack_recv + ACK_GAP_S)
    return min(next_tick, max(due, now))


def classify_track(track, first_loss=None):
    """('tracked'|'weak'|'gone'|'fault', reason) for one tracker result. Anything unknown fails closed as a fault."""
    status, reason = track.get('status'), track.get('reason')
    if status == 'tracked':
        return 'tracked', 'tracked'
    if status == 'lost_latched':
        reason = first_loss  # the latch carries no reason of its own
        if reason is None:
            return 'fault', 'lost_latched without a first loss reason'
    elif status not in ('recovering', 'lost'):
        return 'fault', 'unknown tracker status %r' % (status,)
    if reason in WEAK_REASONS:
        return 'weak', reason
    if reason == 'out_of_order_or_gap':
        return ('weak' if track.get('order_valid') is True else 'fault'), reason
    if reason in GONE_REASONS:
        return 'gone', reason
    return 'fault', str(reason)


class RollingApproach:
    look_once = True  # perception faults reach update() as events instead of raising in the runtime loop
    rolling = True    # the runtime passes the supervision inputs of the contract above only to this planner

    def __init__(self, config, controller, segments, legs_used=0):
        if type(config) is not dict or set(config) != KEYS:
            raise ValueError('invalid rolling keys')
        for key in ('enabled', 'strict_loss_stop'):
            if type(config[key]) is not bool:
                raise ValueError('invalid rolling ' + key)
        for key, low, high in (('max_v_mps', .15, V_CAP), ('max_accel_mps2', 0., A_CAP)):
            if not _num(config[key]) or not low < config[key] <= high:
                raise ValueError('invalid rolling ' + key)
        if controller.get('standoff_m') != STANDOFF_M:
            raise ValueError('invalid rolling standoff')
        for key, cap in (('max_total_commanded_m', 3.), ('max_duration_s', 120.)):
            if not _num(segments.get(key)) or not 0 < segments[key] <= cap:
                raise ValueError('invalid rolling budget ' + key)
        self.strict, self.max_v, self.max_a = config['strict_loss_stop'], config['max_v_mps'], config['max_accel_mps2']
        self.max_total, self.max_duration, self.max_age = segments['max_total_commanded_m'], segments['max_duration_s'], MEASUREMENT_MAX_AGE_S
        self.phase = 'LOOK'
        self.start = self.last_time = self.phase_start = self.deadline = None
        self.vx = self.wz = self.held_vx = self.held_wz = 0.
        self.latency, self.turned, self.goal, self.leg_m_target = ACK_LATENCY_S, 0., 0., None
        self.after_leg = self.aligned = False
        self.total_m = self.leg_m = self.last_leg_m = 0.
        self.history = collections.deque(maxlen=400)
        self.ack_recv = None
        self.zero_since, self.zero_after = None, -math.inf
        self.samples, self.moving = [], collections.deque(maxlen=3)
        self.measurement = self.look = self.prev_look_d = self.identity = self.accepted_window = None
        self.last_event_stamp = self.tracked_capture_s = self.first_loss = self.stop_reason = self.terminal = None
        self.weak = self.camera_stale = self.camera_seen = self.worker_seen = self.worker_ok = False
        self.camera_age = None
        if type(legs_used) is not int or not 0 <= legs_used <= MAX_LEGS:
            raise ValueError('invalid rolling legs_used')
        self.leg_index, self.no_progress, self.capture_epoch = legs_used, 0, 0  # legs of earlier rounds count too
        self.send, self.send_due, self.last_send = True, None, None
        self.plan_m = self.leg_start = None

    # ---- one control tick ----
    def update(self, event, now, cancelled=False, *, camera_capture_s=None, camera_timeouts=0,
               worker_progress_s=None, ack=None, evidence=None, hard_fault=None):
        if not _num(now):
            return self._abort('invalid control clock', self.last_time)
        if self.start is None:
            self.start = self.last_time = self.phase_start = now
            self.zero_since = now
            self.deadline = now + DWELL_S + LOOK_TIMEOUT_S
        if self.terminal:
            return self._report(now)
        dt = now - self.last_time
        if not 0 <= dt <= MAX_GAP_S:
            return self._abort('invalid control clock' if dt < 0 else 'visual segment control gap', now)
        before, last, previous = (self.held_vx, self.held_wz), self.last_time, self.ack_recv
        self.last_time = now
        fault = self._take_ack(ack, now)
        split = now if self.ack_recv == previous else min(now, max(last, self.ack_recv))   # the old command held until the reply
        self._integrate(before[0], before[1], split - last, split)
        if split < now:
            self._integrate(self.held_vx, self.held_wz, now - split, now)
        why = ('cancelled' if cancelled else None) or ('rolling_fault: %s' % (hard_fault,) if hard_fault else None) or fault \
            or self._health(now, camera_capture_s, camera_timeouts, worker_progress_s) or self._budget(now)
        sample = None
        if not why and event:
            why, sample = self._observe(event, now)
        if why:
            return self._abort(why, now)
        if self.phase in MOTION:
            self._advance(sample, evidence, now)
        elif self.phase == 'SETTLE':
            self._settle(now)
        if self.phase == 'LOOK' and not self.terminal:
            self._look(sample, now)
        if self.terminal or self.phase not in MOTION:
            self.vx = self.wz = 0.
        self._schedule(now)
        return self._report(now)

    def _integrate(self, vx, wz, dt, at):
        step = vx * dt
        self.total_m, self.leg_m, self.turned = self.total_m + step, self.leg_m + step, self.turned + wz * dt
        self.history.append((at, self.total_m))

    # ---- inputs ----
    def _take_ack(self, ack, now):
        if ack is None:
            return None
        vx, wz, recv = ack.get('vx_mps'), ack.get('wz_radps'), ack.get('received_monotonic_s')
        if not (_num(vx) and _num(wz) and _num(recv)) or not 0 <= vx <= self.max_v + 1e-6 or not abs(wz) <= YAW_ACK_MAX_RADPS + 1e-6 or recv > now + 1e-3:
            return 'rolling_fault: invalid ack'
        if self.ack_recv is not None:
            if recv < self.ack_recv:
                return 'rolling_fault: ack out of order'
            if recv == self.ack_recv:
                return None
        if self.last_send is not None and 0 <= recv - self.last_send <= ACK_MAX_AGE_S:
            self.latency = recv - self.last_send
        self.ack_recv, self.held_vx, self.held_wz = recv, float(vx), float(wz)
        if vx != 0 or wz != 0:
            self.zero_since = None
            self.samples = []
        elif self.zero_since is None and recv > self.zero_after:
            self.zero_since = recv
        return None

    def _health(self, now, camera_capture_s, camera_timeouts, worker_progress_s):
        moving = self.phase in MOTION
        self.worker_ok = _num(worker_progress_s)
        if self.worker_ok:
            self.worker_seen = True
            if now - worker_progress_s > WORKER_STALL_S:
                return 'rolling_fault: worker_stalled'
        elif self.worker_seen or moving:
            return 'rolling_fault: worker_progress_missing'
        if type(camera_timeouts) is not int or camera_timeouts < 0:
            return 'rolling_fault: invalid camera_timeouts'
        if camera_timeouts >= CAMERA_TIMEOUTS:
            return 'rolling_fault: camera_rpc_timeouts'
        if _num(camera_capture_s):
            self.camera_seen = True
            self.camera_age = now - camera_capture_s
            if self.camera_age < -1e-3 or self.camera_age >= CAMERA_FAULT_S:
                return 'rolling_fault: camera_stale'
            self.camera_stale = self.camera_age >= CAMERA_STALE_S
        else:
            self.camera_age, self.camera_stale = None, True
            if self.camera_seen or moving:
                return 'rolling_fault: camera_missing'
        if self.ack_recv is not None and now - self.ack_recv > ACK_MAX_AGE_S and not moving:
            self.zero_since, self.zero_after, self.samples = None, now, []  # acknowledged zero must be continuous
        return None

    def _budget(self, now):
        if now - self.start >= self.max_duration:
            return 'visual segment time budget'
        if self.total_m >= self.max_total:
            return 'commanded distance budget'
        return None

    def _observe(self, event, now):
        """(abort reason, sample). A sample is (stamp, distance, bearing, point) of a fresh valid tracked body-frame look."""
        if event.get('error'):
            return 'rolling_fault: %s' % (event['error'],), None
        track = event.get('tracker')
        if not track:
            return None, None
        stamp = event.get('local_requested_monotonic_s')
        if not _num(stamp) or stamp > now + 1e-3:
            return 'rolling_fault: invalid visual stamp', None
        if self.last_event_stamp is not None:
            if stamp < self.last_event_stamp:
                return 'rolling_fault: out of order visual frame', None
            if stamp == self.last_event_stamp:
                return None, None
        target = track.get('target_id')
        if self.identity is not None and target not in (None, self.identity):
            return 'target_lost: target identity changed', None
        verdict, reason = classify_track(track, self.first_loss or track.get('first_loss_reason'))
        self.last_event_stamp = stamp
        if verdict == 'fault':
            return 'rolling_fault: ' + reason, None
        if verdict == 'gone':
            return 'target_lost: ' + reason, None
        if verdict == 'weak':
            self.weak, self.first_loss = True, self.first_loss or reason
            return None, None
        if (event.get('capture') or {}).get('ok') is not True:
            return None, None
        if not isinstance(target, str) or not target:
            return 'rolling_fault: missing visual target identity', None
        self.identity, self.weak, self.first_loss = target, False, None
        self.tracked_capture_s = max(stamp, self.tracked_capture_s or stamp)
        body = event.get('body_frame_proposal') or {}
        point = body.get('estimated_point_body_m')
        if not (range_ready(event.get('temporal') or {}) and body.get('status') == 'diagnostic_proposal'
                and body.get('frame') == 'pelvis_link' and isinstance(point, (list, tuple)) and len(point) == 3
                and all(_num(v) for v in point)) or not 0 <= now - stamp <= MEASUREMENT_MAX_AGE_S:
            return None, None
        self.measurement = {'stamp': stamp, 'point': list(point)}
        return None, (stamp, math.hypot(point[0], point[1]), math.atan2(point[1], point[0]), list(point))

    # ---- phases ----
    def _look(self, sample, now):
        if self.camera_stale or not self.worker_ok or self.zero_since is None or self.held_vx != 0 or self.held_wz != 0:
            self.samples = []
        elif sample and sample[0] >= self.zero_since + DWELL_S:
            self.samples.append(sample)
            while self.samples[-1][0] - self.samples[0][0] > WINDOW_S or \
                    max(s[1] for s in self.samples) - min(s[1] for s in self.samples) > WINDOW_SPAN_M:
                self.samples.pop(0)
            if len(self.samples) == SAMPLES:
                return self._plan(now)
        if now >= self.deadline:
            self._abort('target_lost: ' + self.first_loss if self.first_loss else
                        'visual recheck timeout' if self.plan_m is not None else 'initial visual measurement timeout', now)

    def _plan(self, now):
        distance = statistics.median(s[1] for s in self.samples)
        bearing = statistics.median(s[2] for s in self.samples)
        self.accepted_window = {'capture_s': [s[0] for s in self.samples], 'decision_s': now}   # diagnostic only, never read by control
        self.measurement = {'stamp': self.samples[-1][0], 'point': [statistics.median(axis) for axis in zip(*(s[3] for s in self.samples))]}
        self.look, self.samples = (distance, bearing), []
        if ARRIVAL_MIN_M <= distance <= ARRIVAL_MAX_M:
            return self._finish('DONE', 'estimated_visual_goal', now)
        if distance < ARRIVAL_MIN_M:
            return self._abort('too_close', now)
        if self.after_leg:   # one forward leg ago; a turn in place is not progress and not the lack of it
            if self.last_leg_m >= NO_PROGRESS_MIN_LEG_M and self.prev_look_d - distance < NO_PROGRESS_MIN_GAIN_M:
                self.no_progress += 1
            else:
                self.no_progress = 0
            self.after_leg = False
        if self.no_progress >= 2:
            return self._abort('depth_no_progress', now)
        if self.leg_index >= MAX_LEGS:
            return self._abort('leg_limit', now)
        if distance - MIN_LEG_M < ARRIVAL_MIN_M:
            return self._abort('too_close', now)  # even the smallest commandable leg would end below the band
        plan = min(MAX_LEG_M, max(distance - STANDOFF_M, MIN_LEG_M), self.max_total - self.total_m)
        if plan < MIN_LEG_M:
            return self._abort('insufficient_motion_budget', now)
        goal = bearing if abs(bearing) > YAW_IGNORE_RAD else 0.
        align = abs(goal) > MAX_WALK_BEARING_RAD or goal != 0. and self.forward_after_steer_s(goal, plan) < FORWARD_MIN_S
        if align and self.aligned:
            return self._abort('look_once alignment not converged', now)
        self.aligned = align
        if align:
            self.phase = 'ALIGN'
        else:
            self.leg_index += 1
            self.phase, self.prev_look_d = 'ADVANCE', distance
            self.plan_m = self.leg_m_target = plan
        self.goal, self.turned, self.leg_m, self.leg_start, self.phase_start = goal, 0., 0., now, now
        self.zero_since, self.zero_after, self.stop_reason = None, math.inf, None
        self.moving.clear()
        self._advance(None, None, now)

    def forward_after_steer_s(self, bearing, leg):
        """Seconds above 0.05 m/s that remain after the yaw pulse, both profiles played at the expected cadence."""
        h, q = cadence(self.latency)
        v = w = gone = turned = seconds = 0.
        for _ in range(2000):
            if bearing:
                w = steer_rate(bearing, turned, w, 0., q, h, STEER_MAX_RADPS)
                if w == 0.:
                    bearing = 0.
            v = profile_speed(leg - gone, self.max_a * h, h, min(STEER_MAX_MPS if bearing else self.max_v, v + self.max_a * q))
            if v < RATE_MIN and not bearing:
                break
            seconds += h if not bearing and v > FORWARD_MIN_MPS else 0.
            gone, turned = gone + v * h, turned + w * h
        return seconds

    def _settle(self, now):
        if self.zero_since is not None and now - self.zero_since >= DWELL_S:
            self.phase, self.phase_start, self.deadline = 'LOOK', now, now + LOOK_TIMEOUT_S
            self.capture_epoch += 1
        elif now >= self.deadline:
            self._abort('motion_settle_timeout', now)

    def _advance(self, sample, evidence, now):
        align, speed = self.phase == 'ALIGN', max(self.held_vx, self.vx)
        steering = align or self.goal != 0. or self.held_wz != 0.
        if self.camera_stale:
            return self._stop('camera_stale', now)
        if self.ack_recv is None and now - self.leg_start > ACK_MAX_AGE_S or \
                self.ack_recv is not None and now - self.ack_recv > ACK_MAX_AGE_S:
            return self._stop('ack_stale', now)
        if now - self.leg_start >= (ALIGN_TIMEOUT_S if align else MAX_LEG_S):
            return self._stop('align_time' if align else 'leg_time', now)
        gap = self.tracked_capture_s is None or now - self.tracked_capture_s > MEASUREMENT_MAX_AGE_S
        hold = self.weak or gap
        if hold:
            if self.strict or steering:   # a turn is never continued on a track that is not there
                return self._stop('%s: %s' % ('strict_loss' if self.strict else 'steer_loss', self.first_loss or 'verdict_gap'), now)
            if not self._weak_ok(speed, evidence, now):
                return self._stop('weak_budget', now)
        early = self._moving_stop(sample, now)
        if early:
            return self._stop(early, now)
        if now + SEND_EPS_S < self._due():
            return None   # held; _schedule keeps the acknowledged command
        latency = self.latency
        h = max(SEND_MIN_S, latency + ACK_GAP_S)
        q = 0. if self.ack_recv is None else min(ACK_WINDOW_S, max(now - self.ack_recv - ACK_LATENCY_S, 0.))
        wz = 0.
        if self.goal:
            wz = steer_rate(self.goal, self.turned, self.held_wz, latency, q, h, ALIGN_MAX_RADPS if align else STEER_MAX_RADPS)
            if wz == 0. and q > 0:
                self.goal = 0.
        if align:
            self.vx, self.wz = 0., wz
            if not self.goal and wz == 0.:
                return self._stop('align_done', now)
            return None
        top = min(STEER_MAX_MPS if self.goal else self.max_v, self.held_vx + self.max_a * q)
        if hold:
            top = min(top, self.held_vx)  # no acceleration while weak
        vx = profile_speed(self.leg_m_target - self.leg_m - self.held_vx * latency, self.max_a * h, h, top)
        vx = vx if vx >= RATE_MIN else 0.
        if vx == 0. and wz == 0. and top > RATE_MIN:
            return self._stop('early_visual_stop' if self.leg_m_target < self.plan_m - .02 else 'planned_stop', now)
        self.vx, self.wz = vx, wz

    def _due(self):
        """C6: max(last_send + 50 ms, ack + 25 ms); at once while nothing has been acknowledged."""
        if self.ack_recv is None:
            return -math.inf
        return max(-math.inf if self.last_send is None else self.last_send + SEND_MIN_S, self.ack_recv + ACK_GAP_S)

    def _schedule(self, now):
        """A walking or turning command waits until it is due. A stop, a fault and every other phase go at once."""
        self.send, self.send_due = True, None
        if self.phase in MOTION and not self.terminal:   # a stop leaves ADVANCE and ALIGN, so it is never held
            due = self._due()
            if now + SEND_EPS_S < due:
                self.send, self.send_due, self.vx, self.wz = False, due, self.held_vx, self.held_wz
        if self.send:
            self.last_send = now

    def _weak_ok(self, speed, evidence, now):
        """Continuation after a loss or a verdict gap: limits counted from the last tracked capture, plus fresh evidence."""
        if self.tracked_capture_s is None:
            return False
        at_capture = self._total_at(self.tracked_capture_s)
        if at_capture is None or now - self.tracked_capture_s + GUARD_S >= WEAK_MAX_S:
            return False
        if WEAK_FACTOR * (self.total_m - at_capture + speed * GUARD_S) + brake_reserve(speed) >= WEAK_MAX_M:
            return False
        if self.first_loss is None:
            return True
        return isinstance(evidence, dict) and evidence.get('ok') is True and _num(evidence.get('capture_s')) \
            and 0 <= now - evidence['capture_s'] <= EVIDENCE_MAX_AGE_S and evidence.get('target_id') in (None, self.identity)

    def _moving_stop(self, sample, now):
        """Frames taken while moving: a stop reason at once, else they may only shorten the leg."""
        if sample:
            at_capture = self._total_at(sample[0])
            if at_capture is not None:
                self.moving.append((sample[0], sample[1], sample[2], at_capture))
        near = [(s, d - WEAK_FACTOR * (self.total_m - at), b) for s, d, b, at in self.moving
                if 0 <= now - s <= MEASUREMENT_MAX_AGE_S]
        if not near:
            return None
        if self.phase == 'ADVANCE' and abs(near[-1][2]) > MAX_WALK_BEARING_RAD:
            return 'bearing_exceeded'
        if near[-1][1] <= ARRIVAL_MIN_M:
            return 'early_visual_stop'
        if self.phase == 'ADVANCE':
            seen = statistics.median(n[1] for n in near)
            # The newest median, never a running minimum: at 3 % range noise the minimum of many medians cuts every far leg short.
            self.leg_m_target = min(self.plan_m, max(MIN_LEG_M, self.leg_m + seen - STANDOFF_M))
        return None

    def _total_at(self, stamp):
        """Acknowledged command integral at an earlier time, or None when the history does not reach back that far."""
        if stamp >= self.history[-1][0]:
            return self.total_m
        if stamp < self.history[0][0]:
            return None
        before = None
        for t, total in self.history:
            if t >= stamp:
                if before is None or t == stamp:
                    return total
                return before[1] + (total - before[1]) * (stamp - before[0]) / (t - before[0])
            before = (t, total)
        return None

    def _stop(self, reason, now):
        """Zero on both axes at once; the leg or the turn is over, only a fresh stationary look can plan another."""
        if self.phase == 'ADVANCE':
            self.last_leg_m, self.after_leg = self.leg_m, True
        self.vx, self.wz, self.goal, self.stop_reason = 0., 0., 0., reason
        self.phase, self.phase_start, self.deadline = 'SETTLE', now, now + SETTLE_TIMEOUT_S
        self.zero_since, self.zero_after, self.samples = None, now, []
        self.moving.clear()

    # ---- terminal and report ----
    def _abort(self, reason, now):
        return self._finish('ABORTED', reason, now)

    def _finish(self, phase, reason, now):
        if not self.terminal:
            self.terminal, self.phase, self.vx, self.wz = (phase, reason), phase, 0., 0.
            self.send, self.send_due = True, None
        return self._report(now)

    def _report(self, now):
        state, reason = self.terminal or (STATE[self.phase], 'rolling_' + self.phase.lower())
        stamp = (self.measurement or {}).get('stamp')
        return {'state': state, 'reason': reason, 'phase': self.phase, 'proposal': {'vx_mps': self.vx, 'wz_radps': self.wz},
                'hardware_authority': False, 'navigation_ready': False, 'physical_arrival_verified': False,
                'stationary_verified': False, 'position_source': 'live_camera_body_point',
                'distance_source': 'acknowledged_command_integral_not_measured_steps',
                'arrival_look': self.measurement if self.phase == 'DONE' else None,   # median body point of the final standing look
                'source_age_s': None if stamp is None or now is None else now - stamp,
                'measurement_stamp_monotonic_s': stamp, 'target_id': self.identity,
                'visual_range_m': None if self.look is None else self.look[0],
                'visual_bearing_rad': None if self.look is None else self.look[1],
                'segment_index': self.leg_index, 'segment_commanded_m': self.leg_m, 'total_commanded_m': self.total_m,
                'capture_epoch': self.capture_epoch, 'freshness_limit_s': MEASUREMENT_MAX_AGE_S, 'look_once': True,
                'plan_m': self.plan_m, 'leg_target_m': self.leg_m_target, 'turn_commanded_rad': self.turned, 'weak': self.weak, 'first_loss_reason': self.first_loss, 'stop_reason': self.stop_reason,
                'strict_loss_stop': self.strict, 'camera_age_s': self.camera_age, 'stationary_samples': len(self.samples), 'accepted_window': self.accepted_window,
                'zero_ack_since_s': self.zero_since, 'send': self.send, 'send_due_s': self.send_due, 'last_send_s': self.last_send, 'brake_reserve_m': brake_reserve(max(self.held_vx, self.vx))}
