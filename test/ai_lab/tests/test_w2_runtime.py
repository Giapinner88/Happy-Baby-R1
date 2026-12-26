"""W2b: the rolling planner inside the real Manager.run and the real RobotBackends._approach. Eight groups: the factory,
admission, camera watchdog, worker faults, sticky faults, ACK jitter, takeover, shared budgets and terminal results.

Manager.run, the real RollingApproach, the real handoff and the real control.jsonl run in real time at 20 Hz. Only the
camera (a Sensor with camera_capture_s and camera_timeouts), the perception worker (a thread), the owner socket and the
planner's dwell are replaced. The dwell is 0.25 s instead of 1.5 s so that a walk takes seconds, not tens of seconds;
its arithmetic is tested in test_w2_planner.py. The plant is ideal: the pelvis does exactly what the owner acknowledged
and, after a zero, coasts the measured stop (A8 reserve without its 0.05 m margin).
"""
import json
import math
from pathlib import Path
import random
import sys
import threading
import time
from types import SimpleNamespace

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime"), str(Path(__file__).resolve().parent)]
from ai_modules.navigation import rolling_approach as ra  # noqa: E402
from ai_modules.navigation.rolling_approach import RollingApproach, brake_reserve  # noqa: E402
from hb_voice import sayings  # noqa: E402
from r1_assistant import backends  # noqa: E402
from test_t4_admission import FakeSensor, world  # noqa: E402,F401  (the fake sensor, owner and camera world of T4)
from test_t5_loss import ARRIVED, LOST, Scripted, loop  # noqa: E402,F401  (the scripted rounds of T5)
from test_w2_planner import CONFIG, Rig  # noqa: E402

DWELL, LOOK = .25, 1.
SLEW = CONFIG["rolling"]["max_accel_mps2"] * ra.ACK_WINDOW_S    # the largest step of one sender tick, 0.015 m/s


# ---------------------------------------------------------------- the scene
class Scene:
    """The object stands `distance` ahead. Knobs are plain attributes that a test (or a trigger) changes while the task runs."""

    def __init__(self, distance=1.55, bearing=0., period=.04, turns=False):
        self.turns, self.turn_rate = turns, 0.     # turns: the bearing follows the commanded yaw
        self.distance, self.bearing, self.period = distance, bearing, period
        self.lock = threading.Lock()
        self.walked = self.speed = 0.
        self.since = None
        self.sent, self.frames, self.reseed_log, self.triggers, self.marks = [], [], [], [], {}
        self.depth, self.track = True, {}                     # a body point; tracker overrides
        self.silent = self.frozen = self.blind = False        # no frames; no frames and no heartbeat; camera stops
        self.timeouts, self.dies, self.error, self.send_hook = 0, None, None, None
        self.camera = self.passed = self.frame_override = None

    def position(self, at=None):
        with self.lock:
            return self.walked + (0. if self.since is None else self.speed * ((at or time.monotonic()) - self.since))

    def forward(self):
        return [(t, vx) for t, kind, vx, _ in self.sent if kind == 2 and vx > 0]

    def when(self, predicate, action, name=None):
        self.triggers.append([predicate, action, name, False])

    def until(self, manager):
        cancel = False
        for trigger in self.triggers:
            if not trigger[3] and trigger[0](self):
                trigger[3] = True
                self.marks[trigger[2]] = time.monotonic()
                cancel = bool(trigger[1](self)) or cancel
        return cancel


def install(world, scene):
    class APV:
        def __init__(self, release_after_stop=False):
            self.release_after_stop = release_after_stop
            self.nonzero_sent_count = self.forward_sent_count = self.yaw_sent_count = 0
            world.events.append("apv")

        def send(self, kind, vx=0., wz=0.):
            if scene.send_hook:
                scene.send_hook(kind, vx)
            now = time.monotonic()
            with scene.lock:
                if scene.since is not None:
                    scene.walked += scene.speed * (now - scene.since)
                    scene.bearing -= scene.turn_rate * (now - scene.since) if scene.turns else 0.
                if scene.speed > 0 and vx == 0:   # the latency and the measured stop, then standing
                    scene.walked += brake_reserve(scene.speed) - .05
                scene.since, scene.speed, scene.turn_rate = now, (vx if kind == 2 else 0.), (wz if kind == 2 else 0.)
            scene.sent.append((now, kind, vx, wz))
            self.nonzero_sent_count += kind == 2 and (vx > 0 or wz != 0)
            self.forward_sent_count += kind == 2 and vx > 0
            return {"kind": kind, "vx_mps": vx, "wz_radps": wz, "status": kind, "received_monotonic_s": time.monotonic()}

        def close(self):
            result = {"ack": self.send(3), "stop_acknowledged": True}
            if self.release_after_stop:
                result.update(release_ack=self.send(5), release_acknowledged=True)
            return result

    class Camera(FakeSensor):
        def __init__(self, *args, **kwargs):
            self.camera_capture_s, self.camera_timeouts, self.capture_now = None, 0, args[6]   # Sensor(config, frames, poses, cancel, log, target_ready, capture_now)
            super().__init__(*args, **kwargs)
            scene.camera = self
            threading.Thread(target=self.watch, daemon=True).start()

        def camera_seen(self):       # watch() reports the images of this camera
            pass

        def watch(self):
            while not self.stop.is_set():
                if not scene.blind:
                    self.camera_capture_s = time.monotonic()
                self.camera_timeouts = scene.timeouts
                self.stop.wait(.01)

    def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None,
                   heartbeat=None, reseed=None, capture_now=None, boxes=None):
        scene.passed = (heartbeat is not None, reseed is not None)
        ready.set()
        while not cancel.is_set() and seed_box.read(timeout=.02) is None:
            pass
        sequence = 0
        while not cancel.is_set():
            if scene.dies == "quiet":
                return
            if scene.frozen:
                cancel.wait(.02)
                continue
            if heartbeat is not None:
                heartbeat.value = time.monotonic()
            if reseed is not None:
                scene.reseed_log.append((time.monotonic(), reseed.is_set()))
            if scene.error:
                text, scene.error = scene.error, None
                observations.publish(json.dumps({"task_id": task_id, "error": text}).encode())
                cancel.wait(.15)    # the slot keeps only the newest packet: let the control loop read the report
            elif not scene.silent:
                sequence += 1
                stamp = time.monotonic()
                range_m = scene.distance - scene.position(stamp)
                tracked = scene.track.get("status", "tracked") == "tracked"
                point = [range_m * math.cos(scene.bearing), range_m * math.sin(scene.bearing), .2]
                verdict = dict({"status": "tracked", "target_id": "t"}, **scene.track)
                good = tracked and scene.depth
                scene.frames.append(stamp)
                frame = {
                    "task_id": task_id, "sequence": sequence, "local_requested_monotonic_s": stamp,
                    "local_finished_monotonic_s": stamp,
                    "capture": {"ok": True, "event": "image"}, "tracker": verdict,
                    "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": range_m}
                    if good else {"status": "invalid_depth", "range_m": None},
                    "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": point}
                    if good else None}
                if scene.frame_override:
                    scene.frame_override(frame)
                observations.publish(json.dumps(frame).encode())
            cancel.wait(scene.period)
    world.patch.setattr(world.runtime, "APV", APV)
    world.patch.setattr(world.runtime, "Sensor", Camera)
    world.patch.setattr(world.runtime, "perception", perception)


def go(world, scene, execute=True, admit=None, dwell=DWELL, look=LOOK, settings=None, legs_used=None, until_phase=None):
    """Runs one real task against the scene."""
    world.patch.setattr(ra, "DWELL_S", dwell)
    world.patch.setattr(ra, "START_DWELL_S", dwell)
    world.patch.setattr(ra, "LOOK_TIMEOUT_S", look)
    world.config["rolling"].update(settings or {})
    if legs_used is not None:
        world.config["rolling_legs_used"] = legs_used
    manager = world.manager(execute=execute, admit=admit)
    install(world, scene)
    state = world.run(manager, until=lambda m: scene.until(m) or (until_phase is not None and m.snapshot().get("phase") == until_phase))
    rows = [json.loads(line) for line in (manager.root / state["task_id"] / "control.jsonl").read_text().splitlines()]
    return SimpleNamespace(state=state, rows=rows, scene=scene, manager=manager)


def forward_stops_by(run, mark, within):
    """No forward command went out later than `within` s after the scene event `mark`."""
    late = [t - run.scene.marks[mark] for t, _ in run.scene.forward() if t - run.scene.marks[mark] > within]
    assert not late, "forward commands %s s after %s" % (late, mark)


def stopped_and_released(run):
    stop, kinds = run.state["stop"], [kind for _, kind, _, _ in run.scene.sent]
    assert run.state["state"] == "STOPPED" and stop["stop_acknowledged"] is True and stop["release_acknowledged"] is True
    assert kinds[-2:] == [3, 5] and kinds.count(3) == kinds.count(5) == 1
    assert all(wz == 0 for _, _, _, wz in run.scene.sent), "Python commanded yaw"
    assert run.scene.speed == 0.


def walking(scene, minimum=.1):
    return scene.speed > 0 and scene.position() >= minimum


def ends_with(run, reason):
    assert run.state["reason"] == reason, run.state["reason"]


# ---------------------------------------------------------------- 1. the factory
def test_the_factory_builds_the_only_walk_and_the_manager_walks_with_it(world):
    build, config = world.runtime.build_visual_navigation, json.loads(json.dumps(world.config))
    world.runtime.validate_config(config)
    assert type(build(config)) is RollingApproach
    run = go(world, Scene(distance=1.55))
    ends_with(run, "estimated_visual_goal")
    assert .75 < run.scene.distance - run.scene.position() <= ra.ARRIVAL_MAX_M and run.rows[-1]["segment_index"] == 1
    stopped_and_released(run)
    config["visual_segments"] = {"enabled": True}       # a config of the deleted walk is refused, not silently ignored
    with pytest.raises(ValueError, match="visual_segments was replaced by rolling"):
        build(config)
    del config["visual_segments"], config["rolling"]    # the odometry presets have no rolling block
    assert build(config) is None


@pytest.mark.parametrize("bad", [{"max_v_mps": .5}, {"extra": 1}, {"strict_loss_stop": True}, {"enabled": True}])
def test_a_bad_rolling_block_is_refused(world, bad):
    config = json.loads(json.dumps(world.config))
    config["rolling"] = dict(config["rolling"], **bad)
    with pytest.raises(ValueError, match="rolling"):
        world.runtime.build_visual_navigation(config)
    with pytest.raises(ValueError, match="rolling"):
        world.runtime.validate_config(config)


@pytest.mark.parametrize("change,message", [
    (lambda c: c["tracker"].update(backend="color"), "feature tracker"),
    (lambda c: c.update(release_owner_after_stop=False), "feature tracker and release after stop"),
    (lambda c: c.update(rolling_legs_used=5), "rolling legs_used"),
    (lambda c: c.update(rolling_legs_used=-1), "rolling legs_used"),
    (lambda c: c.update(rolling_legs_used=True), "rolling legs_used")])
def test_the_rolling_planner_requires_what_it_stands_on(world, change, message):
    config = json.loads(json.dumps(world.config))
    world.runtime.validate_config(config)       # as checked in: accepted
    change(config)
    with pytest.raises(ValueError, match=message):
        world.runtime.validate_config(config)


def test_the_manager_and_the_worker_agree_on_the_rolling_arguments(world):
    import inspect
    signature = inspect.signature(world.runtime.perception)
    assert list(signature.parameters)[-5:] == ["target_ready", "heartbeat", "reseed", "capture_now", "boxes"]
    assert signature.parameters["heartbeat"].default is None and signature.parameters["reseed"].default is None
    source = inspect.getsource(world.runtime.perception)
    assert "TargetTracker(config['tracker'],seed_image,box,reseed.is_set" in source and "heartbeat is None" in source
    start = inspect.getsource(world.runtime.Perception.__init__)
    assert "Process(target=perception" in start and "(self.heartbeat,self.reseed,self.capture_now,self.boxes) if rolling else ()" in start


# ---------------------------------------------------------------- 2. admission
def test_a_complete_stationary_look_comes_before_the_owner_socket_and_the_walk(world):
    scene = Scene(distance=1.55)
    run = go(world, scene)
    first = next(row for row in run.rows if row["ack"] is not None)
    assert scene.passed == (True, True) and all(row["navigation_strategy"] == "rolling_approach" for row in run.rows)
    assert world.events == ["owner", "admit", "apv"]
    assert all(row["phase"] == "LOOK" and row["state"] == "WAITING" and row["proposal"]["vx_mps"] == 0. for row in run.rows[:run.rows.index(first)])
    first_send = scene.sent[0][0]
    seen = [t for t in scene.frames if scene.frames[0] + DWELL <= t <= first_send]
    assert len(seen) >= ra.SAMPLES, "the leg was planned from %d frames taken after the dwell" % len(seen)
    assert first["owner_handoff_zero"] is True and first["hardware_command"]["vx_mps"] == 0. and scene.sent[0][2] == 0.
    assert first["phase"] == "ADVANCE" and first["segment_index"] == 1 and first["plan_m"] == pytest.approx(.55, abs=.01)
    assert first["visual_range_m"] == pytest.approx(1.55, abs=.01) and first["ack"]["vx_mps"] == 0.
    assert any(row["capture_epoch"] > 0 for row in run.rows)
    assert not scene.camera.capture_now.is_set(), "rolling Manager queued a worker capture"
    assert min(forward_gaps(scene)) >= ra.SEND_MIN_S - .003, "walking commands closer than 50 ms"


def test_no_garbage_collection_interrupts_the_walk_and_it_is_back_afterwards(world):
    """2026-12-24: one full collection in the control process held a command back until the 0.1 s lease was gone."""
    import gc
    scene, collecting = Scene(distance=1.55), []
    scene.send_hook = lambda kind, vx: collecting.append(gc.isenabled())
    assert gc.isenabled()
    ends_with(go(world, scene), "estimated_visual_goal")
    assert len(collecting) > 20 and not any(collecting) and gc.isenabled()


def test_a_target_already_at_the_stop_distance_is_confirmed_without_moving(world):
    run = go(world, Scene(distance=1.05))
    assert run.state["reason"] == "estimated_visual_goal" and run.state["accepted"] is True
    assert run.state["motion_requests_sent"] == 0 and run.scene.sent == [] and "apv" not in world.events
    assert run.state["physical_arrival_verified"] is False and not run.scene.camera.capture_now.is_set()


def test_a_target_too_close_ends_the_round_without_moving(world):
    run = go(world, Scene(distance=.6))
    ends_with(run, "too_close")
    assert run.state["accepted"] is False and run.scene.sent == [] and world.events == []


def test_a_target_far_off_to_the_side_is_turned_to_once_and_never_walked_to(world):
    run = go(world, Scene(distance=2., bearing=.5))       # this scene never turns, so the second turn in a row ends it
    ends_with(run, "alignment not converged")
    yaw = [wz for _, kind, _, wz in run.scene.sent if kind == 2 and wz]
    assert yaw and 0 < min(yaw) and max(yaw) <= ra.ALIGN_MAX_RADPS and not run.scene.forward()
    assert run.state["yaw_requests_sent"] == 0 or run.state["yaw_requests_sent"] == len(yaw)
    assert run.scene.speed == 0. and run.state["stop"]["release_acknowledged"] is True


def test_a_target_a_little_off_is_steered_to_while_walking(world):
    run = go(world, Scene(distance=1.55, bearing=-.2, turns=True), until_phase="SETTLE")
    sent = [(vx, wz) for _, kind, vx, wz in run.scene.sent if kind == 2]
    assert any(wz < 0 for _, wz in sent) and all(-ra.STEER_MAX_RADPS <= wz <= .01 for _, wz in sent)
    assert any(vx > 0 for vx, _ in sent) and all(vx <= ra.STEER_MAX_MPS + 1e-9 for vx, wz in sent if wz)
    assert abs(run.scene.bearing) <= ra.FINAL_BEARING_RAD


@pytest.mark.parametrize("name,change,reason", [
    ("no depth", lambda s: setattr(s, "depth", False), "initial visual measurement timeout"),
    ("no frames", lambda s: setattr(s, "silent", True), "initial visual measurement timeout"),
    ("no camera image", lambda s: setattr(s, "blind", True), "initial visual measurement timeout"),
    ("lost target", lambda s: s.track.update(status="lost", reason="forward_flow_failed"), "target_lost: forward_flow_failed"),
    # The worker alone reports its progress, so one that never starts gives no look at all; one that stops later is worker_stalled.
    ("worker stuck", lambda s: setattr(s, "frozen", True), "initial visual measurement timeout")])
def test_a_target_that_cannot_be_measured_never_opens_the_owner_socket(world, name, change, reason):
    scene = Scene()
    change(scene)
    run = go(world, scene)
    ends_with(run, reason)
    assert world.events == [] and run.state["accepted"] is False and run.scene.sent == [] and run.state["motion_requests_sent"] == 0
    assert run.state["answer"]


def test_a_refusal_after_the_look_never_opens_the_owner_socket(world):
    run = go(world, Scene(), admit=lambda: False)
    assert world.events == ["owner", "admit"] and run.state["accepted"] is False and run.state["stop"] is None and run.scene.sent == []


def test_a_budget_too_small_for_a_leg_is_a_terminal_result_not_a_walk(world):
    run = go(world, Scene(distance=2.), settings={"max_total_commanded_m": .08})
    ends_with(run, "insufficient_motion_budget")
    assert run.scene.sent == [] and run.state["accepted"] is False


def test_the_legs_of_earlier_rounds_are_already_spent(world):
    run = go(world, Scene(distance=2.), legs_used=4)
    ends_with(run, "leg_limit")
    assert run.scene.sent == [] and run.rows[-1]["segment_index"] == 4 and run.state["accepted"] is False
    world.events.clear()
    with_one_left = go(world, Scene(distance=1.55), legs_used=3)
    ends_with(with_one_left, "estimated_visual_goal")
    assert with_one_left.rows[-1]["segment_index"] == 4


def test_shadow_mode_proposes_the_same_walk_but_sends_nothing(world):
    scene = Scene()
    run = go(world, scene, execute=False, until_phase="SETTLE")
    assert "apv" not in world.events and "owner" not in world.events and run.state["motion_requests_sent"] == 0 and scene.sent == []
    ramp = [row["proposal"]["vx_mps"] for row in run.rows if row["phase"] == "ADVANCE"]
    assert .2 < max(ramp) <= .4 + 1e-9, "shadow mode never ramped: %s" % ramp[-5:]
    assert all(b - a <= SLEW + 1e-9 for a, b in zip(ramp, ramp[1:])), "the shadow slew follows the synthesised acknowledgements"
    assert all(row["ack"] is None and row["hardware_authority"] is False for row in run.rows)


# ---------------------------------------------------------------- 3. camera watchdog
OUTAGES = {"camera dark": dict(blind=True), "rpc timeouts": dict(blind=True, timeouts=5), "worker stuck": dict(frozen=True)}


def outage(name, seconds=math.inf):
    """A walk whose perception fails in this way for `seconds` after 0.1 m."""
    scene, change = Scene(distance=2.4), OUTAGES[name]
    healthy = {key: getattr(scene, key) for key in change}
    apply = lambda values: lambda s: [setattr(s, *item) for item in values.items()] and None
    scene.when(lambda s: walking(s, .1), apply(change), "dark")
    scene.when(lambda s: "dark" in s.marks and time.monotonic() - s.marks["dark"] > seconds, apply(healthy), "back")
    return scene


@pytest.mark.parametrize("name", sorted(OUTAGES))
def test_an_outage_under_the_limit_does_not_stop_the_walk(world, name):
    run = go(world, outage(name, .7), look=3.)
    ends_with(run, "estimated_visual_goal")
    assert "back" in run.scene.marks and max(row["segment_index"] for row in run.rows) == 1
    assert {row["stop_reason"] for row in run.rows if row["phase"] == "SETTLE"} <= {"planned_stop", "early_visual_stop"}
    stopped_and_released(run)


@pytest.mark.parametrize("name", sorted(OUTAGES))
def test_an_outage_over_the_limit_stops_the_walk_which_looks_again_and_goes_on(world, name):
    run = go(world, outage(name, 1.5), look=3.)
    ends_with(run, "estimated_visual_goal")
    between = [t for t, _ in run.scene.forward() if ra.WALK_TRACK_AGE_S + .12 < t - run.scene.marks["dark"] < 1.5]
    assert not between and max(row["segment_index"] for row in run.rows) == 2
    assert "strict_loss: verdict_gap" in {row["stop_reason"] for row in run.rows}
    stopped_and_released(run)


@pytest.mark.parametrize("name", sorted(OUTAGES))
def test_an_outage_that_never_ends_stops_the_walk_and_the_look_times_out(world, name):
    run = go(world, outage(name))
    ends_with(run, "visual recheck timeout")
    forward_stops_by(run, "dark", ra.WALK_TRACK_AGE_S + .12)
    assert max(row["segment_index"] for row in run.rows) == 1 and run.state["accepted"] is True
    stopped_and_released(run)


# ---------------------------------------------------------------- 4. worker faults
def test_a_worker_that_is_alive_but_sends_no_verdict_stops_the_leg_and_the_look_times_out(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .1), lambda s: setattr(s, "silent", True), "mute")
    run = go(world, scene)
    ends_with(run, "visual recheck timeout")           # a T5 loss: the backend searches again
    assert any(str(row["stop_reason"]).startswith("strict_loss: verdict_gap") for row in run.rows)
    forward_stops_by(run, "mute", ra.WALK_TRACK_AGE_S + .2)
    stopped_and_released(run)


@pytest.mark.parametrize("dropped", [1, 2])
def test_dropped_camera_frames_do_not_stop_the_walk(world, dropped):
    """The measured pace: a verdict 0.25 s after its capture, a new capture right after it, a dropped frame costs 1/6 s."""
    scene = Scene(distance=2.4, period=.25)
    gone = []

    def override(frame):
        if walking(scene, .15) and len(gone) < dropped:
            gone.append(frame["sequence"])
            frame.update(tracker=None, body_frame_proposal=None, temporal={"status": "capture_timeout"})
            frame["capture"].update(ok=False, code=3104)

    scene.frame_override = override
    run = go(world, scene, look=3.)
    ends_with(run, "estimated_visual_goal")
    assert len(gone) == dropped and run.rows[-1]["segment_index"] == 1
    assert {row["stop_reason"] for row in run.rows if row["phase"] == "SETTLE"} <= {"planned_stop", "early_visual_stop"}
    stopped_and_released(run)


def test_a_worker_thread_that_died_is_a_fault_at_the_next_tick(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .1), lambda s: setattr(s, "dies", "quiet"), "dead")
    run = go(world, scene)
    ends_with(run, "rolling_fault: inference worker stopped")
    forward_stops_by(run, "dead", .3)
    stopped_and_released(run)


def test_a_worker_error_report_is_a_fault(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .1), lambda s: setattr(s, "error", "RuntimeError('tensorrt')"), "report")
    run = go(world, scene)
    ends_with(run, "rolling_fault: RuntimeError('tensorrt')")
    forward_stops_by(run, "report", .3)
    stopped_and_released(run)


def test_a_sensor_error_is_a_fault(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .1), lambda s: setattr(s.camera, "error", "camera thread died"), "sensor")
    run = go(world, scene)
    ends_with(run, "rolling_fault: sensor: camera thread died")
    forward_stops_by(run, "sensor", .3)
    stopped_and_released(run)


# ---------------------------------------------------------------- 5. sticky faults
FAULTS = {
    "sensor error": lambda rig: rig.step(hard_fault="sensor: camera thread died"),
    "worker error report": lambda rig: rig.step({"error": "RuntimeError('boom')"}),
    "worker progress missing": lambda rig: rig.step(worker_progress_s=None),
    "cancel": lambda rig: rig.step(cancelled=True)}


@pytest.mark.parametrize("moving", [False, True])
@pytest.mark.parametrize("name", sorted(FAULTS))
def test_a_fault_reported_once_keeps_the_planner_stopped(name, moving):
    """The runtime reports a perception or sensor fault once (perception_fault_sent) and a cancel once. The planner must remember."""
    rig = Rig(2.4, auto=False)
    if moving:
        rig.look([2.4] * 5)
        rig.idle(.4)
        assert rig.status["phase"] == "ADVANCE" and rig.status["proposal"]["vx_mps"] > 0
    else:
        rig.step()
    first = FAULTS[name](rig)
    assert first["state"] == "ABORTED" and first["proposal"]["vx_mps"] == 0.
    for _ in range(60):  # everything healthy again, a fresh tracked frame at the true distance every tick
        late = rig.step(rig.frame(2.4 - rig.walked))
        assert (late["state"], late["reason"], late["proposal"]["vx_mps"]) == ("ABORTED", first["reason"], 0.)


def test_a_fault_while_the_robot_stands_still_ends_the_task_and_never_opens_the_owner_socket(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: len(s.frames) >= 4, lambda s: setattr(s.camera, "error", "camera thread died"), "blip")
    scene.when(lambda s: "blip" in s.marks and time.monotonic() - s.marks["blip"] > .1, lambda s: setattr(s.camera, "error", None), "gone")
    run = go(world, scene)
    ends_with(run, "rolling_fault: sensor: camera thread died")
    assert run.scene.sent == [] and world.events == [] and run.state["accepted"] is False


def test_a_fault_that_clears_during_the_leg_still_ends_it(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .1), lambda s: setattr(s.camera, "error", "camera thread died"), "blip")
    scene.when(lambda s: "blip" in s.marks and time.monotonic() - s.marks["blip"] > .1, lambda s: setattr(s.camera, "error", None), "gone")
    run = go(world, scene)
    ends_with(run, "rolling_fault: sensor: camera thread died")
    forward_stops_by(run, "blip", .3)
    stopped_and_released(run)


# ---------------------------------------------------------------- 6. ACK jitter
@pytest.mark.parametrize("seed", [0, 1])
def test_ack_jitter_never_breaks_the_slew_and_the_walk_still_arrives(world, seed):
    rng, scene = random.Random(seed), Scene(distance=1.55)
    scene.send_hook = lambda kind, vx: time.sleep(rng.uniform(0., .03)) if kind == 2 else None
    run = go(world, scene)
    ends_with(run, "estimated_visual_goal")
    speeds = [vx for _, kind, vx, _ in scene.sent if kind == 2]
    assert max(speeds) <= .4 + 1e-9 and all(b - a <= SLEW + 1e-9 for a, b in zip(speeds, speeds[1:])), \
        "a step of %.4f m/s" % max(b - a for a, b in zip(speeds, speeds[1:]))
    assert .8 <= scene.distance - scene.position() <= 1.2
    stopped_and_released(run)


def test_slow_acks_slow_the_ramp_down_instead_of_speeding_it_up(world):
    """The step is limited by the time since the acknowledgement, so a reply that comes late in the period leaves less
    room for the next increment: acceleration can only go down, never above max_accel."""
    scene = Scene(distance=1.4)
    scene.send_hook = lambda kind, vx: time.sleep(.03) if kind == 2 else None      # the reply lands ~20 ms before the next tick
    run = go(world, scene, until_phase="SETTLE")
    speeds = [vx for _, kind, vx, _ in scene.sent if kind == 2]
    steps = [b - a for a, b in zip(speeds, speeds[1:])]
    assert max(speeds) > .15, "the leg never got going"
    assert max(steps) <= SLEW * .75, "a late reply still allowed a full step of %.4f m/s" % max(steps)
    times = [t for t, kind, _, _ in scene.sent if kind == 2]
    ramp = [d / dt for dt, d in ((t2 - t1, b - a) for (t1, t2), (a, b) in zip(zip(times, times[1:]), zip(speeds, speeds[1:]))) if d > 0]
    assert max(ramp) <= CONFIG["rolling"]["max_accel_mps2"] + 1e-6, "the commanded acceleration was %.3f m/s^2" % max(ramp)


def forward_gaps(scene):
    times = [t for t, _ in scene.forward()]
    return [b - a for a, b in zip(times, times[1:])]


def test_the_walk_is_scheduled_by_the_acknowledgement_not_by_the_grid(world):
    """F2: with a 50 ms round trip the next walking command is due 25 ms after the ack, so 75 ms apart, each adding
    0.3 * (25 ms - 2 ms) = 0.0069 m/s. The 20 Hz grid alone would have sent it the moment the ack came back, with no room to grow."""
    scene = Scene(distance=1.4)
    scene.send_hook = lambda kind, vx: time.sleep(.05) if kind == 2 else None
    run = go(world, scene, until_phase="SETTLE")
    speeds = [vx for _, vx in scene.forward()]
    steps = [b - a for a, b in zip(speeds, speeds[1:])]
    gaps = forward_gaps(scene)
    assert len(speeds) > 15 and max(speeds) > .1, "the leg never got going"
    assert .070 <= sorted(gaps)[len(gaps) // 2] <= .095, "median spacing %.3f s" % sorted(gaps)[len(gaps) // 2]
    assert min(gaps) >= .05 - .003 and .006 <= sorted(steps)[len(steps) // 2] <= .0069 + 5e-4, steps[:5]
    assert max(steps) <= SLEW + 1e-9
    held = [row for row in run.rows if row["phase"] == "ADVANCE" and row["send"] is False]
    assert held and all(row["send_due_s"] > 0 and row["ack"] is None for row in held), "ticks before the due time must send nothing"


def test_a_reply_that_takes_a_whole_control_period_still_ramps_at_the_acknowledged_pace(world):
    """Before F2 a reply that took the whole 50 ms left the next update no time to grow and the leg never started; now the next
    command is due 25 ms after the ack, so the ramp goes on, slower, and never above the slew limit."""
    scene = Scene(distance=2.4)
    scene.send_hook = lambda kind, vx: time.sleep(.06) if kind == 2 else None
    scene.when(lambda s: len(s.sent) >= 25, lambda s: True, "enough")
    run = go(world, scene)
    speeds = [vx for _, vx in scene.forward()]
    steps = [b - a for a, b in zip(speeds, speeds[1:])]
    assert len(scene.sent) >= 25 and max(speeds) > .1 and max(steps) <= SLEW + 1e-9
    assert run.state["reason"] == "cancelled" and run.state["stop"]["release_acknowledged"] is True


def test_a_walking_command_whose_inputs_are_older_than_the_dispatch_slack_is_not_sent(world):
    world.patch.setattr(ra, "DISPATCH_SLACK_S", -1.)          # every positive command is "too old" at dispatch
    scene = Scene(distance=2.4)
    scene.when(lambda s: len(s.frames) >= 60, lambda s: True, "enough")
    run = go(world, scene)
    assert scene.forward() == [] and any(row["phase"] == "ADVANCE" and row["proposal"]["vx_mps"] > 0 for row in run.rows)
    assert all(row["send"] is False and row["ack"] is None for row in run.rows if row["phase"] == "ADVANCE" and row["proposal"]["vx_mps"] > 0)
    assert run.state["motion_requests_sent"] == 0 and [kind for _, kind, _, _ in scene.sent][-2:] == [3, 5]


def test_an_acknowledgement_that_takes_longer_than_a_control_gap_ends_the_task(world):
    scene, delayed = Scene(distance=2.4), []

    def slow(kind, vx):
        if kind == 2 and vx > 0 and len(scene.forward()) == 5 and not delayed:
            delayed.append(time.monotonic())
            time.sleep(.3)
    scene.send_hook = slow
    run = go(world, scene)
    ends_with(run, "visual segment control gap")
    assert len(scene.forward()) == 6 and delayed
    stopped_and_released(run)


# ---------------------------------------------------------------- 7. takeover
def test_a_rejected_acknowledgement_stops_everything_and_never_sends_again(world):
    scene = Scene(distance=2.4)

    def reject(kind, vx):
        if kind == 2 and vx > 0 and len(scene.forward()) == 4:
            raise ValueError("owner ACK rejected: status=4 requested=(%.6f,0.000000) echoed=(0.000000,0.000000)" % vx)
    scene.send_hook = reject
    run = go(world, scene)
    assert "owner ACK rejected" in run.state["reason"] and run.state["accepted"] is True
    assert len(scene.forward()) == 4, "the rejected command was not delivered and nothing followed it"
    kinds = [kind for _, kind, _, _ in scene.sent]
    assert kinds[-2:] == [3, 5] and run.state["stop"]["stop_acknowledged"] is True


@pytest.mark.parametrize("when", ["walking", "looking"])
def test_cancel_stops_at_once_and_releases(world, when):
    scene = Scene(distance=2.4)
    scene.when((lambda s: walking(s, .1)) if when == "walking" else (lambda s: len(s.frames) >= 6), lambda s: True, "cancel")
    run = go(world, scene)
    ends_with(run, "cancelled")
    forward_stops_by(run, "cancel", .25)
    if when == "walking":
        stopped_and_released(run)
    else:
        assert run.state["answer"] == "Mình dừng rồi." and run.state["accepted"] is False
        assert scene.sent == [] and world.events == [] and run.state["motion_requests_sent"] == 0


@pytest.mark.parametrize("refusal", ["status=11%s lease=taken", "status=12%s lease=taken", "status=12%s lease=ran_out", "status=12%s", "status=16%s"])
def test_a_refused_command_is_never_retried_and_only_the_status_tells_why(world, loop, refusal):
    reason = "ValueError('owner ACK rejected: %s')" % (refusal % " requested=(0.100000,0.000000) echoed=(0.000000,0.000000)")
    result, searches = loop([dict(LOST, reason=reason, segment_index=1), ARRIVED])
    assert result["status"] == "failed" and result["owner_revoked"] is True and len(Scripted.made) == 1
    assert result["answer"] in sayings.TROUBLE and result["reason"] == reason


# ---------------------------------------------------------------- 8. shared budgets and terminal results
def legs_of_rounds(loop, rounds):
    result, searches = loop(rounds)
    return result, [made.config.get("rolling_legs_used") for made in Scripted.made]


def test_the_leg_count_is_shared_by_all_rounds(world, loop):
    result, seen = legs_of_rounds(loop, [dict(LOST, segment_index=2), dict(LOST, segment_index=3), dict(ARRIVED, segment_index=3)])
    assert seen == [0, 2, 3] and result["status"] == "estimated_goal" and result["legs_used"] == 3
    result, seen = legs_of_rounds(loop, [dict(LOST, segment_index=3), dict(LOST, segment_index=1), ARRIVED])
    assert seen == [0, 3, 3], "a later round never gives legs back"


@pytest.mark.parametrize("reason", sorted(backends.RobotBackends.ROLLING_ENDS))
def test_each_rolling_end_gets_its_own_answer_and_no_new_search(world, loop, reason):
    result, searches = loop([dict(LOST, reason=reason, segment_index=1), ARRIVED])
    assert result["status"] == "failed" and result["answer"] == backends.RobotBackends.ROLLING_ENDS[reason]
    assert searches == [0] and "camera_confirmed" not in result and len(Scripted.made) == 1


@pytest.mark.parametrize("reason", ["rolling_fault: camera_stale", "rolling_fault: worker_stalled", "motion_settle_timeout"])
def test_a_fault_is_a_plain_failure_and_never_a_search_or_an_arrival(world, loop, reason):
    result, searches = loop([dict(LOST, reason=reason, segment_index=1), ARRIVED])
    assert result["status"] == "failed" and result["answer"] not in backends.RobotBackends.ROLLING_ENDS.values()
    assert searches == [0] and "camera_confirmed" not in result and len(Scripted.made) == 1


@pytest.mark.parametrize("reason", ["target_lost: object_outside_image", "visual recheck timeout", "initial visual measurement timeout",
                                    "alignment not converged"])
def test_a_rolling_loss_searches_again_and_the_next_round_keeps_the_legs(world, loop, reason):
    result, seen = legs_of_rounds(loop, [dict(LOST, reason=reason, segment_index=1), dict(ARRIVED, segment_index=2)])
    assert seen == [0, 1] and result["status"] == "estimated_goal" and result["object_moved"] is True


def test_the_planner_counts_earlier_rounds_in_the_leg_limit():
    """The constructor argument the runtime fills from rolling_legs_used (planner side of the shared leg count)."""
    controller = CONFIG["planner"]["controller"]
    for used in (0, 3, 4):
        rig = Rig(2.5, auto=False, planner=RollingApproach(CONFIG["rolling"], controller, legs_used=used))
        status = rig.look([2.5] * 5)
        if used == 4:
            assert (status["state"], status["reason"], status["segment_index"]) == ("ABORTED", "leg_limit", 4)
        else:
            assert status["state"] == "APPROACH" and status["segment_index"] == used + 1
    for bad in (-1, 5, 1.5, True, "2", None):
        with pytest.raises(ValueError):
            RollingApproach(CONFIG["rolling"], controller, legs_used=bad)


# ---------------------------------------------------------------- losses and reseeding through the runtime
def walking_at(scene, t):
    """True when the last command the owner had received at time t was forward."""
    speed = 0.
    for sent, kind, vx, _ in scene.sent:
        if sent > t:
            break
        speed = vx if kind == 2 else 0.
    return speed > 0


def test_the_reseed_flag_is_up_only_while_the_robot_stands_for_a_look(world):
    scene = Scene(distance=2.2)
    run = go(world, scene)
    ends_with(run, "estimated_visual_goal")
    log, first, last = scene.reseed_log, scene.forward()[0][0], scene.forward()[-1][0]
    assert any(flag for t, flag in log if t < first), "a latched tracker could never reseed during the first look"
    moving = [flag for t, flag in log if walking_at(scene, t) and walking_at(scene, t - .12)]
    assert moving and not any(moving), "the reseed flag was up while the robot walked"
    assert any(flag for t, flag in log if t > last + DWELL + .1), "and it must be up again for the look after the leg"


def test_the_first_loss_during_the_leg_stops_it(world):
    scene = Scene(distance=2.4)
    scene.when(lambda s: walking(s, .15), lambda s: s.track.update(status="lost", reason="forward_flow_failed"), "lost")
    run = go(world, scene, look=.6)
    lost = next(row for row in run.rows if row["weak"] is True)
    stop = next(row for row in run.rows if row["stop_reason"])
    assert lost["first_loss_reason"] == "forward_flow_failed" and stop["stop_reason"] == "strict_loss: forward_flow_failed"
    committed = stop["total_commanded_m"] - lost["total_commanded_m"]
    assert committed <= .03, "walked %.3f m on a lost target" % committed
    ends_with(run, "target_lost: forward_flow_failed")
    stopped_and_released(run)


def test_priority_capture_coalesces_and_preserves_background_and_cancel(world, monkeypatch):
    runtime = world.runtime
    clock = SimpleNamespace(now=1.)
    pending, cancel = threading.Event(), threading.Event()
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(cancel, "wait", lambda duration: setattr(clock, "now", clock.now + duration))
    pending.set()
    pending.set()
    assert runtime.wait_capture(cancel, pending, 1.1, 1.2) is False
    assert pending.is_set() and clock.now == pytest.approx(1.1)
    assert runtime.wait_capture(cancel, pending, 1.3, 1.2) is True
    assert not pending.is_set() and clock.now == pytest.approx(1.2)
    pending.set()
    cancel.set()
    assert runtime.wait_capture(cancel, pending, 2., 1.2) is False
    assert pending.is_set()


def test_verdict_age_spans_timeout_and_stale_input(world):
    scene = Scene(distance=1.55, period=.24)
    failures = {2: "stale_input_skipped", 3: "capture_timeout"}

    def override(frame):
        reason = failures.get(frame["sequence"])
        if reason:
            frame.update(tracker=None, body_frame_proposal=None, temporal={"status": reason})
            if reason == "capture_timeout":
                frame["capture"].update(ok=False, code=3104)

    scene.frame_override = override
    run = go(world, scene, execute=False)
    path = run.manager.root / run.state["task_id"] / "observations.jsonl"
    observations = {row["sequence"]: row for row in map(json.loads, path.read_text().splitlines())}
    ages = "capture_to_next_verdict_age_s"
    for sequence, reason in failures.items():
        assert observations[sequence]["temporal"]["status"] == reason
        assert ages not in observations[sequence]
    assert ages not in observations[1]
    age = observations[4]["local_finished_monotonic_s"] - observations[1]["local_requested_monotonic_s"]
    assert age > ra.MEASUREMENT_MAX_AGE_S
    assert observations[4][ages] == pytest.approx(age)


# ---------------------------------------------------------------- the pointing may start while the camera closes
def closing(world, change=lambda scene: None):
    """What the assistant can read at the moment the camera starts to close, and the run."""
    scene, seen = Scene(distance=1.55), {}
    until, close = scene.until, FakeSensor.close

    def poll(manager):
        seen["manager"] = manager
        return until(manager)

    def closes(self):
        if "state" not in seen:
            seen["state"], seen["sent"] = seen["manager"].snapshot(), [kind for _, kind, _, _ in scene.sent]
        return close(self)
    scene.until = poll
    world.patch.setattr(FakeSensor, "close", closes)
    change(scene)
    return go(world, scene), seen


def test_the_arrival_is_known_with_the_legs_released_before_the_camera_closes(world):
    run, seen = closing(world)
    ends_with(run, "estimated_visual_goal")
    state = seen["state"]
    assert state["arrived"] is True and state["active"] is True and seen["sent"][-2:] == [3, 5]
    assert state["reason"] == "estimated_visual_goal" and state["stop"]["stop_acknowledged"] is state["stop"]["release_acknowledged"] is True
    assert state["arrival_look"] == run.state["arrival_look"] and state["motion_requests_sent"] == run.state["motion_requests_sent"] > 0
    assert run.state["active"] is False and "arrived" not in run.state


def test_a_cancelled_walk_never_looks_like_an_arrival(world):
    run, seen = closing(world, lambda scene: scene.when(walking, lambda s: True, "cancel"))
    assert run.state["reason"] == "cancelled" and "arrived" not in seen["state"]
