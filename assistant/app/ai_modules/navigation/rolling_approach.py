"""Rolling approach planner: one walk of up to 3 m (with the obstacle watch up to max_total_commanded_m of approach.json) at up to 0.40 m/s, corrected by the camera while the robot moves.

Pure: no threads, no I/O, no clock reads; time is passed in. Every input that is missing, stale or inconsistent
commands zero. Distances and angles integrated here are acknowledged commands, never measured displacement.
Python never commands lateral or reverse motion.

Flow: LOOK (DWELL_S at acknowledged zero on both axes, START_DWELL_S before the first look of a round, then 5 new distinct frames, median) -> arrival,
or a leg -> ADVANCE -> SETTLE -> LOOK. After a forward leg that had braked before its stop, the frames from EARLY_DWELL_S on may already show an arrival,
never anything else (_early). A leg aims at 1.00 m. While walking, every tracked frame corrects the range (small gain,
outliers above 0.30 m ignored) and the bearing to steer, both referred to the acknowledged travel since its capture.
The robot brakes to a stop at 0.75 m whatever the newest measurements allow, and never plans past the distance budget: 3 m, or with
the obstacle watch looking ahead the distance of the first look, at most max_total_commanded_m. Without a fresh watch picture it stops at 3 m.
Above 0.30 rad, or inside the arrival range with a bearing above 8 deg, it turns in place first (ALIGN, at most
0.45 rad/s and 5 s, then SETTLE and LOOK). A second ALIGN in a row needs a bearing a quarter smaller than before the first; a third aborts.
The leg ends as soon as its forward part is done: a yaw correction left over is not finished on the spot (the legs keep
stepping and the robot drifts forward), the next look turns in place if the bearing needs it.
Arrival is decided only by a stationary look: d <= 1.08 m and a bearing of at most 8 deg. Below 0.75 m nothing moves any
more; down to 0.65 m that is still an arrival (the robot drifted a little too near), nearer or off to the side it is 'too_close'.
Missing frames do not stop the robot: whatever the cause (dropped or late image, camera RPC timeout, slow worker) it keeps
moving until WALK_TRACK_AGE_S after the last tracked capture, then stops and looks again. Meanwhile the range left keeps
shrinking with the acknowledged travel, and it does not accelerate once the measurement is older than MEASUREMENT_MAX_AGE_S.
A frame the tracker is still recovering from ('recovering', at most 3 frames and 0.6 s) counts as a missing frame, and the robot
does not accelerate until a tracked one arrives. A tracker loss, an invalid input or a dead process stops at once. The standing look
after it ends within LOST_LOOK_S if the tracker does not come back, and the assistant searches again.
Something in the way (`blocked`, set by the runtime before every update, see obstacle_stop.py) stops the leg at once, or keeps it from
beginning; the round then ends as 'obstacle_ahead'. Once a round, when the pictures did not show which part of a piece of furniture is in
the way (`unsure`), it first looks again standing ('look_closer'). It never starts a motion and is not looked at while the robot turns in place.
The desk that carries the target (`furniture`, set in the same way) stops the leg too, but there the walk is over: right ahead and at most
FURNITURE_ARRIVAL_MAX_M away the object counts as arrived (`at_furniture`), farther away the round ends as 'obstacle_ahead'.
Without that watch (`unseen`) nobody looks at the way: a leg stops ('watch_lost') and the next look waits up to WATCH_WAIT_S for its
pictures. Without them it may still show an arrival, or end the round as 'watch_off'; it begins no leg.
Commands without motion: a range that hardly shrinks over STUCK_M of commands stops the leg ('no_motion'), and one leg without progress
ends the round as 'depth_no_progress'. The robot then touches something that it does not know, so that is no arrival and the arm stays down.

Frozen input contract of update(event, now, cancelled=False, *, ...). W2b and the simulator build against it.
All stamps are time.monotonic() seconds on the clock of `now`.
  event             Perception observation, or None when there is no new one.
                    Used: error, capture.ok, local_requested_monotonic_s (capture time of the frame), tracker.status
                    ('tracked'|'recovering'|'lost'|'lost_latched'), tracker.reason, tracker.target_id,
                    tracker.first_loss_reason (optional, else remembered here), tracker.order_valid (for
                    out_of_order_or_gap), temporal, body_frame_proposal. Tracked capture time is
                    local_requested_monotonic_s of the newest event whose tracker.status is 'tracked'.
  camera_capture_s  Capture stamp of the newest valid camera image (camera age = now - it). None: no image yet.
                    Walking: only WALK_TRACK_AGE_S counts. Standing: age >= 0.30 s discards the look, >= 0.45 s is a
                    terminal fault, unless the outage began before the stop: then the look and its timeout decide.
  camera_timeouts   Consecutive camera RPC timeouts (int). 2 while standing: terminal fault, with the same exception.
  worker_progress_s Stamp of the last progress of the perception worker. Walking: only WALK_TRACK_AGE_S counts. Standing:
                    older than 0.50 s is a terminal fault, with the same exception. None: nothing may move.
  ack               Newest owner acknowledgement, the dict APV.send returns: vx_mps, wz_radps and
                    received_monotonic_s (taken after the reply arrived). None only before anything was sent;
                    the robot then counts as stopped since the first update (the known stopped state W2b
                    guarantees at task start). In shadow mode W2b must synthesise it from the last proposal.
  hard_fault        None, or a reason string for a sensor error or dead worker: terminal at once.
Output: see _report.
Sender schedule (C6, ACK-relative, ADVANCE and ALIGN). One command is outstanding at a time: the runtime sends the
proposal on every update whose `send` is true, at `now`, and waits for its acknowledgement. A walking command, braking
included, is due no earlier than max(last_send + 0.050, ack_received + 0.025); before that `send` is false, send_due_s is
the due time, the proposal holds the acknowledged speeds and nothing goes out. The runtime wakes at that due time
(wake_time), not only on the 20 Hz grid. At dispatch q = min(0.050, max(0, now - ack_received - 0.002)): the forward speed
rises by at most max_accel * q and the yaw rate changes by at most q rad/s. Causality gives r0 <= ack_received <= now <= r1
for consecutive accepted receiver stamps, so q <= r1 - r0 and the receiver's slew checks cannot fail whatever the forward
delay. With latency = ack_received - last_send and h = max(0.050, latency + 0.025), the speed sent is the largest one whose
braking staircase at max_accel still fits in the distance (or angle) left. A safety stop is never held.
capture_epoch grows when the dwell ends (ask for a fresh capture then). Terminal reasons: DONE
'estimated_visual_goal'; losses 'target_lost: <first reason>', 'visual recheck timeout', 'initial visual measurement
timeout', 'alignment not converged' (the assistant searches again after these); faults 'rolling_fault: <why>'; and
'too_close', 'bearing_exceeded', 'leg_limit', 'range_unsure', 'depth_no_progress', 'insufficient_motion_budget', 'motion_settle_timeout', 'cancelled',
'visual segment time budget', 'commanded distance budget', 'visual segment control gap', 'invalid control clock', 'obstacle_ahead'.
"""
import collections
import math
import statistics
from ai_modules.vision.range_window import range_ready

V_CAP, A_CAP = .40, .30
STANDOFF_M, MIN_RANGE_M, ARRIVAL_MAX_M, FINAL_BEARING_RAD = 1., .75, 1.08, math.radians(8)
NEAR_ARRIVAL_M = .65   # standing between here and MIN_RANGE_M in front of the object is an arrival; it never allows a motion
MAX_TOTAL_M, MAX_DURATION_S = 8., 95.   # the most the setting max_total_commanded_m may allow
NEAR_TOTAL_M = 3.   # what every walk may command. More only while the obstacle watch looks ahead, and never more than the first look measured
WATCH_AGE_S = 2.    # the watch counts as looking while its newest used picture is not older than this. It sees 2.5 m ahead and needs two pictures:
#                     also with 30 % more way than commanded, the robot then still stops before anything that these pictures could not show yet
BUDGET_MARGIN_M = .08   # more than brake_reserve exceeds the planned braking distance at any speed, so the leg ends in a planned stop
SPENT_ARRIVAL_MAX_M = 1.3   # with the distance budget spent, right ahead and this near counts as arrived; no step is added
WATCH_WAIT_S = 4.5   # it has them long before, unless its process starts late or the YOLO process starts again
FURNITURE_BEARING_RAD = .30   # there the waist turns to the object: turning in place moves the robot some centimetres nearer to the desk
FURNITURE_ARRIVAL_MAX_M = 1.8   # standing in front of the furniture that carries the object; the finger shows it from there as after a search
MAX_LEGS, MAX_LEG_S, MIN_LEG_M = 4, 20., .10   # a leg over 3 m gets the time for its length at the steering speed
SAMPLES, WINDOW_S = 5, 2.
DWELL_S, LOOK_TIMEOUT_S, SETTLE_TIMEOUT_S = .8, 5., 5.   # from .8 s after a leg on, five pictures give the range within 2 cm and the bearing within 1.7 deg of a longer wait (56 simulated stops and one real one)
EARLY_DWELL_S, EARLY_SPAN_S = .45, .3   # after a forward leg the body still sways here (up to .9 s on the robot): five pictures over this span see both sides of it
EARLY_STOP_MPS = .15   # and only when the leg had slowed down to this before the stop (planned stops: 0 to .14, stops at speed: .22 and more)
EARLY_RANGE_M, EARLY_BEARING_RAD = .02, math.radians(2)   # how far inside the arrival limits every one of them must lie: the most the sway moved the result
EARLY_SPREAD_M, EARLY_SPREAD_RAD = .06, math.radians(4)   # and how far apart they may lie, the measured turn of the body taken out
PICTURE_LEAD_S = .2   # quick pictures start this long before the first one counts: the slow rhythm of the walk would deliver that one up to .17 s late
START_DWELL_S = .1   # before the first look of a round: no motion owner is open yet and the search has just seen the robot stand still
LOST_LOOK_S = 2.   # of the look timeout, for a tracker that is still lost: a reseed needs 3 frames, a new search is quicker than waiting
MEASUREMENT_MAX_AGE_S = .60   # to accept one measurement, and to accelerate
WALK_TRACK_AGE_S = 1.         # moving blind, for any reason: the only limit on missing frames while walking (D37)
INNOVATION_MAX_M = .30
SPREAD_MAX = .5   # and this share of the range at most, when it is not known how high the target stands: then every range is wrong by the same factor
CAMERA_HEIGHT_M, FLOOR_ERROR_RAD = 1.15, math.radians(1.)   # the floor gives the range: one degree is 0.08 m at 2 m, 0.4 m at 5 m, 0.8 m at 7 m
CAMERA_STALE_S, CAMERA_FAULT_S, CAMERA_TIMEOUTS, WORKER_STALL_S = .30, .45, 2, .50   # standing only
# A range measured on the floor is too long by a constant factor when the object stands on something, and then it also shrinks faster than the robot walks.
CAMERA_IN_PELVIS_M = (.0275, .4205)   # ahead and up
TOO_LONG = 1.5            # shrinking faster than this is no motion of the robot, which goes up to 1.3 times as far as commanded
TOO_LONG_STEADY = 1.3     # and at least this fast in both halves of the way: an object that was moved once is no such range
TOO_LONG_WAY_M = .40      # commanded way that such a verdict needs
PROOF_WAY_M, FITS = 1.5, (.6, TOO_LONG)   # commanded way after which a range of unsure height counts as proven, and how many times as much it may have shrunk
ACK_MAX_AGE_S, ACK_LATENCY_S, ACK_WINDOW_S, TICK_S, MAX_GAP_S = .25, .002, .050, .05, .25
SEND_MIN_S, ACK_GAP_S, SEND_EPS_S, DISPATCH_SLACK_S = .050, .025, 1e-6, .010
TRAVEL_FACTOR = 1.05   # the robot may cover this much more than was commanded
MAX_WALK_BEARING_RAD = .30
NO_PROGRESS_MIN_LEG_M, NO_PROGRESS_MIN_GAIN_M, NO_PROGRESS_MIN_PART = .15, .03, .15   # the depth model alone shows at least a fifth of the way
STUCK_ERRORS = 2.   # times floor_error: with half a degree of noise in every picture the difference of two medians of three stays far below
STUCK_M, STUCK_LAG_S = .25, .8   # the robot follows its commands up to .74 s late (measured 2026-12-24)
YAW_IGNORE_RAD, STEER_MAX_RADPS, ALIGN_MAX_RADPS, ALIGN_TIMEOUT_S, YAW_ACK_MAX_RADPS = .05, .20, .45, 5., .50
MAX_ALIGN, ALIGN_GAIN = 2, .75   # turns in a row, and what the first must leave of the bearing at most for a second
STEER_MAX_MPS, FORWARD_MIN_MPS, FORWARD_MIN_S, RATE_MIN = .20, .05, .10, 1e-6
MOTION = ('ADVANCE', 'ALIGN')
LIMITS = {'max_v_mps': (.15, V_CAP), 'max_accel_mps2': (0., A_CAP),   # config key: (exclusive low, high)
          'max_total_commanded_m': (0., MAX_TOTAL_M), 'max_duration_s': (0., MAX_DURATION_S)}
WEAK_REASONS = {'forward_flow_failed', 'backward_flow_failed', 'insufficient_consistent_features',
                'insufficient_features_after_update', 'affine_estimation_failed', 'geometry_gate', 'not_seen'}
GONE_REASONS = {'object_outside_image', 'appearance_mismatch'}
LOOK_ONCE_STOPS = ('bearing_exceeded', 'look_closer')   # look again once a round, then they end it. Every rolling_fault ends it, the other stops look again ('too_close' in a turn: the look allows no motion there)
STATE = {'LOOK': 'WAITING', 'SETTLE': 'WAITING', 'ADVANCE': 'APPROACH', 'ALIGN': 'ALIGN', 'DONE': 'DONE', 'ABORTED': 'ABORTED'}


def _num(value):
    return type(value) in (int, float) and math.isfinite(value)


def floor_error(distance):
    """What one degree of tilt does to a range that the floor gives."""
    return FLOOR_ERROR_RAD * (distance ** 2 + CAMERA_HEIGHT_M ** 2) / CAMERA_HEIGHT_M


def innovation_max(distance):
    """How far one range may lie from the expected one: 0.30 m, and beyond 4 m what one degree of tilt does to the floor range."""
    return max(INNOVATION_MAX_M, floor_error(distance))


def pull_in(point, factor):
    """The point on the same line of sight from the camera, `factor` times nearer."""
    ahead, up = CAMERA_IN_PELVIS_M
    return [ahead + (point[0] - ahead) / factor, point[1] / factor, up + (point[2] - up) / factor]


def body_yaw(event):
    """Yaw of the body when the picture was taken, from the IMU sample that travels with it, or None. Only differences within one look are used."""
    q = event
    for key in ('capture', 'pose_sync', 'state_near_rpc_midpoint_proxy', 'imu_quaternion_wxyz'):
        q = q.get(key) if isinstance(q, dict) else None
    if not isinstance(q, (list, tuple)) or len(q) != 4 or not all(map(_num, q)):
        return None
    w, x, y, z = q
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def face_last(samples):
    """The samples as seen from the heading of the last one: a body that still sways turns between the pictures. Unchanged when a yaw is missing."""
    if any(s[4] is None for s in samples):
        return samples
    out = []
    for stamp, distance, bearing, (x, y, z), yaw in samples:
        turn = math.remainder(yaw - samples[-1][4], 2 * math.pi)
        c, s = math.cos(turn), math.sin(turn)
        out.append((stamp, distance, bearing + turn, [x * c - y * s, x * s + y * c, z], yaw))
    return out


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
    def __init__(self, config, controller, legs_used=0, used_m=0.):
        if type(config) is not dict or set(config) != set(LIMITS):
            raise ValueError('invalid rolling keys')
        for key, (low, high) in LIMITS.items():
            if not _num(config[key]) or not low < config[key] <= high:
                raise ValueError('invalid rolling ' + key)
        if controller.get('standoff_m') != STANDOFF_M:
            raise ValueError('invalid rolling standoff')
        self.max_v, self.max_a = config['max_v_mps'], config['max_accel_mps2']
        self.steer_v = min(STEER_MAX_MPS, self.max_v)
        self.max_total, self.max_duration = config['max_total_commanded_m'], config['max_duration_s']
        self.phase = 'LOOK'
        self.start = self.last_time = self.phase_start = self.deadline = None
        self.vx = self.wz = self.held_vx = self.held_wz = 0.
        self.latency, self.turned, self.goal, self.leg_m_target = ACK_LATENCY_S, 0., 0., None
        self.stop_v = 0.   # acknowledged forward speed when the last leg was stopped: from a walking speed the body still rolls on
        self.after_leg, self.aligned, self.align_bearing = False, 0, 0.   # turns in place in a row, and the bearing before the last one
        self.total_m = self.leg_m = self.last_leg_m = 0.
        self.history = collections.deque(maxlen=400)   # (time, total_m, turned)
        self.ack_recv = None
        self.zero_since, self.zero_after, self.dwell = None, -math.inf, START_DWELL_S
        self.samples, self.moving = [], collections.deque(maxlen=3)
        self.measurement = self.look = self.prev_look_d = self.identity = self.accepted_window = None
        self.range_spread = 0.   # of the last look: how wrong its range may be, as a share of it
        self.standoff = STANDOFF_M
        self.unproven, self.most_total = False, self.max_total   # the limit was set by a range of unsure height; the setting
        self.last_event_stamp = self.tracked_capture_s = self.first_loss = self.stop_reason = self.terminal = None
        self.looked_once = set()   # LOOK_ONCE_STOPS that this round has had
        self.weak = self.recovering = self.camera_stale = self.camera_seen = self.worker_seen = self.worker_ok = False
        self.camera_age, self.blind_s, self.stopped_at = None, 0., -math.inf
        if type(legs_used) is not int or not 0 <= legs_used <= MAX_LEGS:
            raise ValueError('invalid rolling legs_used')
        if not _num(used_m) or used_m < 0:
            raise ValueError('invalid rolling used_m')
        self.used_m, self.watched, self.limit_m = used_m, False, None   # commanded in earlier rounds; the obstacle watch looks ahead; limit of the whole order
        self.too_long, self.track, self.unsure = 1., collections.deque(maxlen=600), 0   # factor taken off every range; (way, range as measured) since the first look; stops in a row without an explanation
        self.watch_wait = None   # since when a standing look is complete and only the watch is missing
        self.leg_index, self.stuck, self.capture_epoch = legs_used, False, 0  # legs of earlier rounds count too
        self.ranges = collections.deque(maxlen=600)   # (stamp, distance) of every picture of this leg, also of those that the correction ignores
        self.send, self.send_due, self.last_send = True, None, None
        self.plan_m = self.leg_start = self.yaw_goal = None
        self.safe_range = self.metric_stamp = None
        self.extension_locked = False
        self.blocked = self.obstacle = None   # what is in the way now, and what this round stopped for
        self.unseen = self.careful = False   # nobody looks at the way; furniture is near, so slowly
        self.furniture = self.met = self.at_furniture = None   # the desk that carries the target, once it is near, the one a leg stopped for, and the one where this round ended

    # ---- one control tick ----
    def update(self, event, now, cancelled=False, *, camera_capture_s=None, camera_timeouts=0,
               worker_progress_s=None, ack=None, hard_fault=None):
        if not _num(now):
            return self._abort('invalid control clock', self.last_time)
        if self.start is None:
            self.start = self.last_time = self.phase_start = now
            self.zero_since = now
            self.deadline = now + self.dwell + LOOK_TIMEOUT_S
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
            self._advance(sample, now)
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
        self.history.append((at, self.total_m, self.turned))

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
        standing = lambda stamp: not moving and stamp >= self.stopped_at   # an outage that began while walking is no fault: the next look decides
        self.worker_ok = _num(worker_progress_s)
        if self.worker_ok:
            self.worker_seen = True
            if now - worker_progress_s > WORKER_STALL_S and standing(worker_progress_s):
                return 'rolling_fault: worker_stalled'
        elif self.worker_seen or moving:
            return 'rolling_fault: worker_progress_missing'
        if type(camera_timeouts) is not int or camera_timeouts < 0:
            return 'rolling_fault: invalid camera_timeouts'
        if camera_timeouts >= CAMERA_TIMEOUTS and standing(camera_capture_s if _num(camera_capture_s) else now):
            return 'rolling_fault: camera_rpc_timeouts'
        if _num(camera_capture_s):
            self.camera_seen = True
            self.camera_age = now - camera_capture_s
            if self.camera_age < -1e-3 or self.camera_age >= CAMERA_FAULT_S and standing(camera_capture_s):
                return 'rolling_fault: camera_stale'
            self.camera_stale = self.camera_age >= CAMERA_STALE_S
            self.blind_s = max(self.camera_age, now - worker_progress_s if self.worker_ok else 0.)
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
        """(abort reason, sample). A sample is (stamp, distance, bearing, point, body yaw or None) of a fresh valid tracked body-frame look."""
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
            self.recovering = track.get('status') == 'recovering'
            return None, None
        if (event.get('capture') or {}).get('ok') is not True:
            return None, None
        if not isinstance(target, str) or not target:
            return 'rolling_fault: missing visual target identity', None
        self.identity, self.weak, self.recovering, self.first_loss = target, False, False, None
        self.tracked_capture_s = max(stamp, self.tracked_capture_s or stamp)
        body = event.get('body_frame_proposal') or {}
        point = body.get('estimated_point_body_m')
        if self.phase == 'ADVANCE' and stamp >= self.leg_start and isinstance(point, (list, tuple)) and len(point) == 3 \
                and not all(map(_num, point)):
            return 'rolling_fault: invalid metric point', None
        if not (range_ready(event.get('temporal') or {}) and body.get('status') == 'diagnostic_proposal'
                and body.get('frame') == 'pelvis_link' and isinstance(point, (list, tuple)) and len(point) == 3
                and all(_num(v) for v in point)) or not 0 <= now - stamp <= MEASUREMENT_MAX_AGE_S:
            return None, None
        spread, more = body.get('range_spread'), body.get('floor_more_m')
        self.range_spread = min(SPREAD_MAX, max(0., spread)) if _num(spread) else 0.
        far = {'far_m': math.hypot(point[0], point[1]) + (max(0., more) if _num(more) else 0.)} if self.range_spread else {}   # for the obstacle stop
        point = pull_in(point, self.too_long) if self.too_long > 1. else point
        self.measurement = {'stamp': stamp, 'point': list(point), **far}
        return None, (stamp, math.hypot(point[0], point[1]), math.atan2(point[1], point[0]), list(point), body_yaw(event))

    # ---- phases ----
    def _look(self, sample, now):
        if self.camera_stale or not self.worker_ok or self.zero_since is None or self.held_vx != 0 or self.held_wz != 0:
            self.samples = []
        elif sample and sample[0] >= self.zero_since + self._wait():
            self.samples.append(sample)
            while self.samples[-1][0] - self.samples[0][0] > WINDOW_S or \
                    max(s[1] for s in self.samples) - min(s[1] for s in self.samples) > innovation_max(self.samples[-1][1]):
                self.samples.pop(0)
            settled = [s for s in self.samples if s[0] >= self.zero_since + self.dwell]
            if len(settled) >= SAMPLES:
                self.samples = settled[-SAMPLES:]
                if self._wait_for_watch(now):
                    return
                return self._plan(now)
            early = self._early()
            if early:
                self.samples = early
                return self._plan(now, early=True)
        if now >= self.deadline - (LOOK_TIMEOUT_S - LOST_LOOK_S if self.weak and not self.recovering else 0.):
            self._abort('target_lost: ' + self.first_loss if self.first_loss else 'watch_off' if self.unseen else
                        'visual recheck timeout' if self.plan_m is not None else 'initial visual measurement timeout', now)

    def _limit(self):
        """What this round may command by now: beyond NEAR_TOTAL_M only as long as the obstacle watch looks ahead."""
        return self.max_total if self.watched else min(self.max_total, NEAR_TOTAL_M - self.used_m)

    def _wait_for_watch(self, now):
        """Standing where only a walk with the watch may go on: give it WATCH_AGE_S to show a picture before the walk ends here."""
        if self.unseen and statistics.median(s[1] for s in self.samples) > ARRIVAL_MAX_M and now - self.phase_start < WATCH_WAIT_S:
            return True   # no leg begins without it, however short
        spent = self.total_m + BUDGET_MARGIN_M + MIN_LEG_M
        if self.watched or statistics.median(s[1] for s in self.samples) <= SPENT_ARRIVAL_MAX_M or not self._limit() < spent <= self.max_total:
            self.watch_wait = None
            return False
        self.watch_wait = self.watch_wait or now
        return now - self.watch_wait < WATCH_AGE_S

    def _wait(self):
        """Seconds at acknowledged zero before a picture may count: less after a forward leg that had braked before its stop, where the early ones can only show an arrival."""
        return min(EARLY_DWELL_S, self.dwell) if self.after_leg and self.stop_v <= EARLY_STOP_MPS else self.dwell

    def _early(self):
        """The newest pictures when they show an arrival although the body may still sway, else None: at least five over EARLY_SPAN_S, close
        together and every one well inside the arrival limits. Near a limit, for another leg or for a turn the settled pictures decide."""
        for start in range(len(self.samples) - SAMPLES, -1, -1):
            if self.samples[-1][0] - self.samples[start][0] >= EARLY_SPAN_S:
                window = face_last(self.samples[start:])
                distances, bearings = [s[1] for s in window], [s[2] for s in window]
                inside = NEAR_ARRIVAL_M + EARLY_RANGE_M < min(distances) and max(distances) <= ARRIVAL_MAX_M - EARLY_RANGE_M \
                    and max(map(abs, bearings + [s[2] for s in self.samples[start:]])) <= FINAL_BEARING_RAD - EARLY_BEARING_RAD
                close = max(distances) - min(distances) <= EARLY_SPREAD_M and max(bearings) - min(bearings) <= EARLY_SPREAD_RAD
                return self.samples[start:] if inside and close else None
        return None

    def _plan(self, now, early=False):
        """Decide with the median of the pictures. Their median point is what the pointing gets; of early ones only the last three, because the sway fades."""
        looked = face_last(self.samples)
        aim = looked[-3:] if early else looked
        distance = statistics.median(s[1] for s in looked)
        bearing = statistics.median(s[2] for s in looked)
        self.accepted_window = {'capture_s': [s[0] for s in looked], 'decision_s': now, 'early': early}   # diagnostic only, never read by control
        self.measurement = {**(self.measurement or {}), 'stamp': aim[-1][0], 'point': [statistics.median(axis) for axis in zip(*(s[3] for s in aim))]}
        self.track.extend([(self.total_m, distance * self.too_long)] * SAMPLES)
        factor = self._range_factor()
        if factor > 1.:
            self.measurement['point'] = pull_in(self.measurement['point'], factor / self.too_long)
            distance, self.too_long = math.hypot(*self.measurement['point'][:2]), factor
        self.look, self.samples = (distance, bearing), []
        if self.stuck:   # the last leg was stopped because the robot did not move: it touches something, however near the object is
            return self._abort('depth_no_progress', now)
        if self.limit_m is None:   # the first look of the round: the walk ends 1 m before the object, so its distance leaves 1 m of margin
            sure = distance * (1. - self.range_spread)   # of a range that may be too long only the near end allows a long walk
            self.max_total = min(self.max_total, max(NEAR_TOTAL_M - self.used_m, sure))
            self.limit_m, self.unproven = self.used_m + self.max_total, self.range_spread > 0
        elif self.unproven and (factor > 1. or self._range_fits()):   # the walk has shown what the range is worth: now it may go all the way
            self.max_total, self.unproven = max(self.max_total, min(self.most_total, self.total_m + distance)), False
            self.limit_m = self.used_m + self.max_total
        elif factor > 1.:   # the first look promised too much way
            self.max_total = min(self.max_total, self.total_m + distance)
            self.limit_m = self.used_m + self.max_total
        self.unsure = self.unsure + 1 if factor <= 1. and self.stop_reason in ('stale_metric', 'range_too_long') else 0
        if NEAR_ARRIVAL_M < distance <= ARRIVAL_MAX_M and abs(bearing) <= FINAL_BEARING_RAD:
            return self._finish('DONE', 'estimated_visual_goal', now)
        if distance <= MIN_RANGE_M:
            return self._abort('too_close', now)
        if self.after_leg:   # one forward leg ago; a turn in place is not progress and not the lack of it
            self.after_leg = False
            if self.last_leg_m >= max(NO_PROGRESS_MIN_LEG_M, floor_error(distance)) and self.prev_look_d - distance * self.too_long < max(NO_PROGRESS_MIN_GAIN_M, NO_PROGRESS_MIN_PART * self.last_leg_m):
                return self._abort('depth_no_progress', now)
        furniture = self.furniture or self.met   # standing it counts from 0.62 m on, but the leg already stopped for it
        if furniture:   # no step nearer
            if distance > FURNITURE_ARRIVAL_MAX_M:
                return self._abort('obstacle_ahead', now)
            if abs(bearing) <= FURNITURE_BEARING_RAD:
                self.at_furniture = furniture
                return self._finish('DONE', 'estimated_visual_goal', now)
        align = distance <= ARRIVAL_MAX_M or bool(furniture)   # near enough, so only the bearing is wrong: a turn needs no leg and no budget
        if self.leg_index >= MAX_LEGS and not align:
            return self._abort('leg_limit', now)
        if self.unsure >= 2 and not align:   # twice the pictures did not fit the walk, and nothing explains it: no third leg with such a range
            return self._abort('range_unsure', now)
        # A first leg by a range of unsure height ends where also its near end leaves MIN_RANGE_M; the look there knows how it has shrunk.
        self.standoff = STANDOFF_M if self.plan_m is not None else max(STANDOFF_M, MIN_RANGE_M / (1. - self.range_spread))
        plan = min(max(distance - self.standoff, MIN_LEG_M), self._limit() - self.total_m - BUDGET_MARGIN_M)
        if plan < MIN_LEG_M and not align:
            if self.total_m and distance <= SPENT_ARRIVAL_MAX_M and abs(bearing) <= FINAL_BEARING_RAD:
                return self._finish('DONE', 'estimated_visual_goal', now)
            return self._abort('insufficient_motion_budget', now)
        goal = bearing if abs(bearing) > YAW_IGNORE_RAD else 0.
        align = align or abs(goal) > MAX_WALK_BEARING_RAD or goal != 0. and self.forward_after_steer_s(goal, plan) < FORWARD_MIN_S
        if align and (self.aligned >= MAX_ALIGN or self.aligned and abs(bearing) > ALIGN_GAIN * self.align_bearing):
            return self._abort('alignment not converged', now)
        if self.blocked and not align:
            return self._abort('obstacle_ahead', now)
        if self.unseen and not align:
            return self._abort('watch_off', now)
        self.aligned, self.align_bearing = self.aligned + 1 if align else 0, abs(bearing)
        if align:
            self.phase = 'ALIGN'
        else:
            self.leg_index += 1
            self.phase, self.prev_look_d = 'ADVANCE', distance * self.too_long
            self.plan_m = self.leg_m_target = plan
        self.goal, self.turned, self.leg_m, self.leg_start, self.phase_start = goal, 0., 0., now, now
        self.zero_since, self.zero_after, self.stop_reason, self.dwell = None, math.inf, None, DWELL_S
        self.moving.clear()
        self.ranges.clear()
        self.history.clear()
        self.history.append((now, self.total_m, self.turned))
        self.range_at_sample, self.total_at_sample, self.safe_range = distance, self.total_m, distance
        self.metric_stamp, self.extension_locked = self.accepted_window['capture_s'][-1], False
        self.yaw_goal = goal or None
        self._advance(None, now)

    def forward_after_steer_s(self, bearing, leg):
        """Seconds above 0.05 m/s that remain after the yaw pulse, both profiles played at the expected cadence."""
        h, q = cadence(self.latency)
        v = w = gone = turned = seconds = 0.
        for _ in range(2000):
            if bearing:
                w = steer_rate(bearing, turned, w, 0., q, h, STEER_MAX_RADPS)
                if w == 0.:
                    bearing = 0.
            v = profile_speed(leg - gone, self.max_a * h, h, min(self.steer_v if bearing else self.max_v, v + self.max_a * q))
            if v < RATE_MIN and not bearing:
                break
            seconds += h if not bearing and v > FORWARD_MIN_MPS else 0.
            gone, turned = gone + v * h, turned + w * h
        return seconds

    def _settle(self, now):
        if self.zero_since is not None and now - self.zero_since >= self._wait():
            if self.stop_reason == 'obstacle_ahead':
                return self._abort('obstacle_ahead', now)
            self.phase, self.phase_start, self.deadline = 'LOOK', now, now + self.dwell - self._wait() + LOOK_TIMEOUT_S
            self.capture_epoch += 1
        elif now >= self.deadline:
            self._abort('motion_settle_timeout', now)

    def _advance(self, sample, now):
        align = self.phase == 'ALIGN'
        if self.ack_recv is None and now - self.leg_start > ACK_MAX_AGE_S or \
                self.ack_recv is not None and now - self.ack_recv > ACK_MAX_AGE_S:
            return self._stop('ack_stale', now)
        if now - self.leg_start >= (ALIGN_TIMEOUT_S if align else max(MAX_LEG_S, self.leg_m_target / STEER_MAX_MPS + 5.)):
            return self._stop('align_time' if align else 'leg_time', now)
        if self.weak and not self.recovering or self.tracked_capture_s is None or max(self.blind_s, now - self.tracked_capture_s) > WALK_TRACK_AGE_S:
            return self._stop('strict_loss: ' + (self.first_loss or 'verdict_gap'), now)
        early = ('look_closer' if self.blocked.get('unsure') and 'look_closer' not in self.looked_once else 'obstacle_ahead') if self.blocked and not align else 'furniture_ahead' if self.furniture and not align else \
            'watch_lost' if self.unseen and not align else self._moving_stop(sample, now)
        if early:
            return self._stop(early, now)
        if now + SEND_EPS_S < self._due():
            return None   # held; _schedule keeps the acknowledged command
        latency = self.latency
        h = max(SEND_MIN_S, latency + ACK_GAP_S)
        q = 0. if self.ack_recv is None else min(ACK_WINDOW_S, max(now - self.ack_recv - ACK_LATENCY_S, 0.))
        wz = self._yaw_rate(latency, q, h, align)
        if wz == 0. and q > 0:
            self.goal = 0.
        if align:
            self.vx, self.wz = 0., wz
            if not self.goal and wz == 0.:
                return self._stop('align_done', now)
            return None
        top = min(max(self.steer_v, self.held_vx - self.max_a * h) if self.goal or wz or self.careful else self.max_v, self.held_vx + self.max_a * q)
        if self.recovering or now - self.metric_stamp > MEASUREMENT_MAX_AGE_S:
            top = min(top, self.held_vx)   # frames were dropped or not verified: do not accelerate
        vx = profile_speed(self.leg_m_target - self.leg_m - self.held_vx * latency, self.max_a * h, h, top)
        vx = vx if vx >= RATE_MIN else 0.
        if vx == 0. and top > RATE_MIN:   # with or without a yaw correction left
            return self._stop('early_visual_stop' if self.leg_m_target < self.plan_m - .02 else 'planned_stop', now)
        guard = self._forward_guard(vx)
        if guard:
            return self._stop(guard, now)
        self.vx, self.wz = vx, wz

    def _yaw_rate(self, latency, q, h, align):
        if align:
            return steer_rate(self.goal, self.turned, self.held_wz, latency, q, h, ALIGN_MAX_RADPS) if self.goal else 0.
        if self.yaw_goal is None:
            return 0.
        error = self.yaw_goal - self.turned - self.held_wz * latency
        desired = math.copysign(profile_speed(abs(error), q, h, STEER_MAX_RADPS), error)
        rate = max(self.held_wz - q, min(self.held_wz + q, desired))
        if q > 0 and abs(rate) < RATE_MIN:
            self.yaw_goal = None
            return 0.
        return rate

    def _forward_guard(self, vx):
        reserve = brake_reserve(max(self.held_vx, vx))
        if reserve >= self.safe_range - MIN_RANGE_M:
            return 'clearance_braking'
        if reserve >= self._limit() - self.total_m:
            return 'budget_braking'
        return None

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

    def _moving_stop(self, sample, now):
        """Correct range and heading with a frame taken while walking, extend or shorten the leg; a stop reason, or None."""
        if self.phase == 'ALIGN':
            return 'too_close' if sample and sample[1] <= MIN_RANGE_M else None
        if sample and self.metric_stamp < sample[0] < self.leg_start:
            if abs(sample[1] - self.range_at_sample) <= self._innovation_max(self.range_at_sample):
                self.metric_stamp = sample[0]   # taken standing, published after departure: proves freshness, corrects nothing
        elif sample and sample[0] > self.metric_stamp:
            stamp, distance, bearing = sample[:3]
            total, turned = self._at(stamp)
            if not all(map(math.isfinite, (distance, bearing, total, turned))):
                return 'rolling_fault: invalid metric history'
            if abs(bearing) > MAX_WALK_BEARING_RAD:
                return 'bearing_exceeded'
            self.ranges.append((stamp, distance))
            if self._no_motion():
                self.stuck = True
                return 'no_motion'
            self.track.append((total, distance * self.too_long))
            if self._shrinks_too_fast():
                return 'range_too_long'
            predicted = self.range_at_sample - (total - self.total_at_sample)
            error = distance - predicted
            if abs(error) <= self._innovation_max(predicted):   # an outlier is ignored and refreshes nothing: repeated ones end in stale_metric
                self.range_at_sample = predicted + .35 * max(-.12, min(.12, error))
                self.total_at_sample, self.metric_stamp = total, stamp
                self.moving.append((stamp, distance, total, turned + bearing))
        if now - self.metric_stamp > WALK_TRACK_AGE_S:
            return 'stale_metric'
        r_now = self.range_at_sample - (self.total_m - self.total_at_sample)
        self.safe_range = min([r_now] + [d - TRAVEL_FACTOR * (self.total_m - total) for _, d, total, _ in self.moving])
        if self.moving:
            goal = statistics.median(m[3] for m in self.moving)
            if abs(goal - self.turned) > YAW_IGNORE_RAD:
                self.yaw_goal = goal
        remaining = min(r_now - self.standoff, self.safe_range - MIN_RANGE_M, self._limit() - self.total_m - BUDGET_MARGIN_M)
        target = self.leg_m + max(0., remaining)
        self.leg_m_target = min(self.leg_m_target, target) if self.extension_locked else target
        self.extension_locked |= remaining < .05
        return self._forward_guard(self.held_vx)

    def _no_motion(self):
        """The range has hardly shrunk although STUCK_M was commanded, and long enough ago for the robot to have followed. Far away the range
        itself swings by more than that, so there it takes more commanded way: 0.25 m up to 2.6 m, 0.5 m at 4 m, 1.8 m at 7.5 m."""
        if len(self.ranges) < 6:
            return False
        newest = list(self.ranges)[-3:]
        done, now_m = self._at(newest[0][0] - STUCK_LAG_S)[0], statistics.median(r[1] for r in newest)
        way = max(STUCK_M, STUCK_ERRORS * floor_error(now_m))
        old = [r for r in self.ranges if done - self._at(r[0])[0] >= way]
        if len(old) < 3:
            return False
        went = self._at(newest[1][0])[0] - self._at(old[-2][0])[0]
        return statistics.median(r[1] for r in old[-3:]) - now_m < max(.05, NO_PROGRESS_MIN_PART * went)

    def _shrinks_too_fast(self):
        """While walking: the range has lost clearly more than the robot can have walked since the last standing look. A look decides then."""
        newest = list(self.track)[-SAMPLES:]
        start = self.total_m - self.leg_m
        way = statistics.median(t for t, _ in newest) - start
        lost = self.look[0] - statistics.median(d for _, d in newest) / self.too_long
        return newest[0][0] >= start and way >= TOO_LONG_WAY_M / 2 and lost - TOO_LONG * way > max(INNOVATION_MAX_M, innovation_max(self.look[0]) / 2)

    def _range_factor(self):
        """How many times too long the range is, from everything seen since the first look: 1 when it fits the walk or when that is not sure."""
        way = self.total_m
        if way < TOO_LONG_WAY_M:
            return self.too_long
        first, last = (statistics.median(d for t, d in self.track if t == at) for at in (0., way))
        middle = [(t, d) for t, d in self.track if .3 * way <= t <= .7 * way]
        if len(middle) < 3 or first - last < TOO_LONG_STEADY * way + INNOVATION_MAX_M / 2:
            return self.too_long
        t, d = (statistics.median(column) for column in zip(*middle))
        if min((first - d) / t, (d - last) / (way - t)) < TOO_LONG_STEADY or (first - last) / way < (TOO_LONG_STEADY if self.range_spread else TOO_LONG):   # of a thing of unsure height a factor is expected
            return self.too_long
        return (first - last) / way

    def _range_fits(self):
        """Whether the range has shrunk as far as the robot has walked since the first look, over a way that shows it."""
        way = self.total_m
        if way < PROOF_WAY_M:
            return False
        first, last = (statistics.median(d for t, d in self.track if t == at) for at in (0., way))
        return FITS[0] < (first - last) / way < FITS[1]

    def _innovation_max(self, distance):
        return max(innovation_max(distance), self.range_spread * distance)

    def _at(self, stamp):
        """(total_m, turned) commanded at an earlier time of this leg, interpolated."""
        before = None
        for entry in self.history:
            if entry[0] >= stamp:
                if before is None or entry[0] == stamp:
                    return entry[1:]
                part = (stamp - before[0]) / (entry[0] - before[0])
                return tuple(a + (b - a) * part for a, b in zip(before[1:], entry[1:]))
            before = entry
        return before[1:]

    def _stop(self, reason, now):
        """Zero on both axes at once; the leg or the turn is over, only a fresh stationary look can plan another."""
        if reason in self.looked_once or reason.startswith('rolling_fault'):
            self.stop_reason = reason
            return self._abort(reason, now)
        if reason in LOOK_ONCE_STOPS:
            self.looked_once.add(reason)
        if self.phase == 'ADVANCE':
            self.last_leg_m, self.after_leg, self.stop_v = self.leg_m, True, self.held_vx
        if reason == 'obstacle_ahead':
            self.obstacle = self.blocked
        if reason == 'furniture_ahead':
            self.met = self.furniture
        self.vx, self.wz, self.goal, self.stop_reason = 0., 0., 0., reason
        self.phase, self.phase_start, self.deadline = 'SETTLE', now, now + SETTLE_TIMEOUT_S
        self.zero_since, self.zero_after, self.samples, self.stopped_at = None, now, [], now
        self.moving.clear()

    # ---- terminal and report ----
    def _abort(self, reason, now):
        if self.blocked and not self.terminal and reason.startswith(('target_lost', 'visual recheck', 'initial visual')):
            reason = 'obstacle_ahead'   # it stands before the camera and hides the target: no reason to search again
        if reason == 'obstacle_ahead':
            self.obstacle, self.stop_reason = self.obstacle or self.blocked or self.furniture or self.met, reason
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
                'quick_pictures': self.phase == 'LOOK' or self.phase == 'SETTLE' and self.zero_since is not None and now - self.zero_since >= self._wait() - PICTURE_LEAD_S,
                'stationary_verified': False, 'position_source': 'live_camera_body_point',
                'distance_source': 'acknowledged_command_integral_not_measured_steps',
                'arrival_look': self.measurement if self.phase == 'DONE' else None,   # median body point of the final standing look
                'source_age_s': None if stamp is None or now is None else now - stamp,
                'measurement_stamp_monotonic_s': stamp, 'target_id': self.identity,
                'visual_range_m': None if self.look is None else self.look[0],
                'visual_bearing_rad': None if self.look is None else self.look[1],
                'segment_index': self.leg_index, 'segment_commanded_m': self.leg_m, 'total_commanded_m': self.total_m,
                'capture_epoch': self.capture_epoch, 'freshness_limit_s': MEASUREMENT_MAX_AGE_S,
                'plan_m': self.plan_m, 'range_factor': self.too_long, 'distance_limit_m': self.limit_m, 'watched': self.watched, 'leg_target_m': self.leg_m_target, 'turn_commanded_rad': self.turned, 'weak': self.weak, 'first_loss_reason': self.first_loss, 'stop_reason': self.stop_reason, 'obstacle': self.obstacle, 'at_furniture': self.at_furniture,
                'camera_age_s': self.camera_age, 'stationary_samples': len(self.samples), 'accepted_window': self.accepted_window,
                'zero_ack_since_s': self.zero_since, 'send': self.send, 'send_due_s': self.send_due, 'last_send_s': self.last_send, 'brake_reserve_m': brake_reserve(max(self.held_vx, self.vx))}
