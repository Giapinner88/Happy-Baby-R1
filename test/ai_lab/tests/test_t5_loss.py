"""T5: when the target is lost the robot stops, is confirmed stopped and released, searches again, and walks only on a fresh look.

The first tests drive the real VisualSegments with a scripted camera. The next one runs the real Manager.run with a
camera that goes blind while the robot walks. The rest run the real RobotBackends._approach loop; only the rounds
(or their camera) and the head scan are scripted.
"""
import json
import math
from pathlib import Path
import sys
import threading
import time

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime"), str(Path(__file__).resolve().parent)]
from ai_modules.navigation.visual_segments import VisualSegments  # noqa: E402
from r1_assistant import backends  # noqa: E402
from test_t4_admission import world  # noqa: E402,F401  (the fake sensor, owner and camera world of T4)

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())
STILL = {"vx_mps": 0., "wz_radps": 0.}


# ----- VisualSegments with a scripted camera -----
class Drive:
    """VisualSegments at 20 Hz. The pelvis walks exactly as commanded, the object stays; a frame arrives every third tick."""

    def __init__(self, distance=2.5, bearing=0.):
        self.vs = VisualSegments(CONFIG["visual_segments"], CONFIG["planner"]["controller"], CONFIG["gait_approach"])
        self.distance, self.bearing, self.walked, self.now, self.ticks, self.log = distance, bearing, 0., 100., 0, []

    def frame(self, status="tracked", target="t", depth=True):
        range_m = self.distance - self.walked
        event = {"sequence": self.ticks, "local_requested_monotonic_s": self.now, "capture": {"ok": True, "event": "image"},
                 "tracker": {"status": status, "target_id": target},
                 "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": range_m}}
        point = [range_m * math.cos(self.bearing), range_m * math.sin(self.bearing), .2]
        event["body_frame_proposal"] = {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": point} if depth else None
        return event

    def step(self, event="frame", **kw):
        self.now += .05
        self.ticks += 1
        if event == "frame":
            event = self.frame(**kw) if self.ticks % 3 == 0 else None
        status = self.vs.update(event, self.now)
        self.walked += status["proposal"]["vx_mps"] * .05
        self.log.append(status)
        return status

    def until(self, wanted, limit=2000, **kw):
        for _ in range(limit):
            status = self.step(**kw)
            if wanted(status) or status["state"] in ("ABORTED", "DONE"):
                return status
        raise AssertionError("never happened, last phase " + self.log[-1]["phase"])


def walking(status):
    return status["phase"] == "ADVANCE" and status["proposal"]["vx_mps"] > .1


LOSSES = ["tracker latched lost", "another target", "worker error", "no tracked frame"]


def lose(drive, how):
    """Feeds the loss. Returns the status of the tick that handled it, and how many ticks that took."""
    if how == "no tracked frame":
        for ticks in range(1, int((drive.vs.expiry_s + drive.vs.config["recheck_timeout_s"]) / .05) + 4):
            status = drive.step(event=None)
            if status["state"] == "ABORTED":
                break
        return status, ticks
    if how == "worker error":
        event = {"error": "RuntimeError('inference worker stopped')"}
    else:
        event = drive.frame(**({"status": "lost_latched"} if how == "tracker latched lost" else {"target": "another"}))
    return drive.step(event=event), 1


@pytest.mark.parametrize("how", LOSSES)
@pytest.mark.parametrize("where", ["ALIGN", "ADVANCE", "BRAKE"])
def test_loss_during_blind_advance(where, how):
    """The segment was planned from one look and takes no new measurement, yet an explicit loss stops it on that tick."""
    drive = Drive(bearing=.35 if where == "ALIGN" else 0.)
    drive.until(lambda status: status["phase"] == where and (where != "ADVANCE" or walking(status)) and status["blind_advance"])
    assert drive.log[-1]["blind_advance"] and (where == "ALIGN" or drive.log[-1]["plan_m"] is not None)
    began = len(drive.log)
    status, ticks = lose(drive, how)
    # Silence ends a walking segment when the expiry runs out; a braking robot is already still, so the silence is caught
    # at the latest by the stationary look that follows (which times out and ends the round the same way).
    silent_brake = where == "BRAKE" and how == "no tracked frame"
    assert status["state"] == "ABORTED"
    assert status["reason"].startswith("target_lost") or (silent_brake and status["reason"] == "visual recheck timeout")
    assert status["proposal"] == STILL and status["plan_m"] is None and status["blind_advance"] is False and status["vision_lost"]
    if how != "no tracked frame":
        assert ticks == 1
    elif not silent_brake:
        assert ticks <= int(drive.vs.expiry_s / .05) + 3
    handled = len(drive.log) - 1
    for _ in range(10):
        drive.step()
    assert all(row["proposal"] == STILL for row in drive.log[handled:]), "a command went out on or after the tick that handled the loss"
    assert all(row["proposal"] == STILL for row in drive.log[began:handled]) or how == "no tracked frame"


def test_loss_is_not_confused_with_a_frame_that_has_not_come_yet():
    drive = Drive()
    drive.until(walking)
    timeout = {"sequence": 1, "capture": {"ok": False, "code": 3104}, "tracker": None, "temporal": {"status": "capture_timeout"},
               "body_frame_proposal": None}
    for _ in range(20):  # a second without any frame
        assert drive.step(event=None)["state"] == "APPROACH"
    assert drive.step(event=drive.frame(depth=False))["state"] == "APPROACH"
    for _ in range(6):  # camera timeouts: a frame, but no verdict on the target
        assert drive.step(event=dict(timeout, local_requested_monotonic_s=drive.now))["state"] == "APPROACH"
    assert drive.step(event=drive.frame(depth=False))["state"] == "APPROACH"
    for _ in range(9):  # the tracker is unsure for a while, then sees the target again
        assert drive.step(event=drive.frame(status="recovering", depth=False))["state"] == "APPROACH"
    assert drive.step(event=drive.frame(depth=False))["state"] == "APPROACH"
    drive.until(lambda row: row["phase"] == "RECHECK")
    assert drive.log[-1]["state"] != "ABORTED" and drive.log[-1]["vision_lost"] is None


def test_a_target_not_tracked_for_too_long_is_lost_even_while_frames_arrive():
    drive = Drive()
    drive.until(walking)
    began = len(drive.log)
    status = drive.until(lambda row: False, status="searching", depth=False)
    assert status["state"] == "ABORTED" and status["reason"].startswith("target_lost: not tracked")
    assert len(drive.log) - began <= int(drive.vs.expiry_s / .05) + 3


@pytest.mark.parametrize("distance", [1.5, 2.5])
@pytest.mark.parametrize("how", ["latched", "no frames"])
def test_loss_at_rest_ends_the_round_and_never_arrives_by_dead_reckoning(distance, how):
    """Before T5 such a loss was followed by more walking, and at the end by `estimated_goal_dead_reckoned`."""
    drive = Drive(distance=distance)
    drive.until(lambda status: status["phase"] == "RECHECK")
    began = len(drive.log)
    if how == "latched":
        status = drive.step(event=drive.frame(status="lost_latched"))
        assert status["reason"] == "target_lost_latched"
    else:
        status = drive.until(lambda row: False, event=None)
        assert status["reason"] == "visual recheck timeout"
    assert status["state"] == "ABORTED" and status["proposal"] == STILL
    assert all(row["proposal"] == STILL and row["state"] != "DONE" for row in drive.log[began:])
    assert not any("dead_reckon" in str(row["reason"]) for row in drive.log)


def test_a_fresh_look_still_ends_the_approach_at_the_stop_distance():
    status = Drive(distance=1.5).until(lambda row: False)
    assert (status["state"], status["reason"], status["vision_lost"]) == ("DONE", "estimated_visual_goal", None)


def test_loss_before_any_look_ends_the_round_too():
    drive = Drive()
    status = drive.step(event=drive.frame(status="lost_latched"))
    assert (status["state"], status["reason"]) == ("ABORTED", "target_lost_latched")


# ----- the real Manager.run: STOP and RELEASE after the loss -----
class Pelvis:
    """The commanded pelvis: the object stands `distance` ahead and the robot walks exactly as told."""

    def __init__(self, distance=2.5, lose_after=None, dies=None):
        self.distance, self.lose_after, self.dies, self.walked, self.lost_at = distance, lose_after, dies, 0., None
        self.sent, self.since, self.last_vx = [], None, 0.


def install(world, pelvis, depth=True):
    """The owner socket and the camera of the world: they walk the pelvis, and the camera sees the object until `lose_after`."""
    class APV:
        def __init__(self, release_after_stop=False):
            self.release_after_stop = release_after_stop
            self.nonzero_sent_count = self.forward_sent_count = self.yaw_sent_count = 0
            world.events.append("apv")

        def send(self, kind, vx=0., wz=0.):
            now = time.monotonic()
            if pelvis.since is not None:
                pelvis.walked += pelvis.last_vx * (now - pelvis.since)
            pelvis.since, pelvis.last_vx = now, vx
            pelvis.sent.append((now, kind, vx))
            self.nonzero_sent_count += kind == 2 and (vx > 0 or wz != 0)
            self.forward_sent_count += kind == 2 and vx > 0
            return {"kind": kind, "vx_mps": vx, "wz_radps": wz, "status": kind, "received_monotonic_s": now}

        def close(self):
            result = {"ack": self.send(3), "stop_acknowledged": True}
            if self.release_after_stop:
                result.update(release_ack=self.send(5), release_acknowledged=True)
            return result
    world.patch.setattr(world.runtime, "APV", APV)

    def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None):
        ready.set()
        while not cancel.is_set() and seed_box.read(timeout=.02) is None:
            pass
        sequence = 0
        while not cancel.is_set():
            sequence += 1
            lost = pelvis.lose_after is not None and pelvis.walked >= pelvis.lose_after
            if lost and pelvis.lost_at is None:
                pelvis.lost_at = time.monotonic()
            if lost and pelvis.dies:
                if pelvis.dies == "sensor":
                    world.runtime.Sensor.last.error = "camera thread died"
                return  # no more frames, and not even a verdict
            range_m = pelvis.distance - pelvis.walked
            observations.publish(json.dumps({
                "task_id": task_id, "sequence": sequence, "local_requested_monotonic_s": time.monotonic(),
                "capture": {"ok": True, "event": "image"}, "tracker": {"status": "lost_latched" if lost else "tracked", "target_id": "t"},
                "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": range_m},
                "body_frame_proposal": None if lost or not depth else {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                                                       "estimated_point_body_m": [range_m, 0., .2]}}).encode())
            cancel.wait(.1)
    world.patch.setattr(world.runtime, "perception", perception)


@pytest.mark.parametrize("how,reason", [("tracker latched lost", "target_lost_latched"),
                                        ("worker", "target_lost: inference worker stopped"),
                                        ("sensor", "target_lost: sensor: camera thread died")])
def test_manager_stops_and_releases_when_the_target_is_lost_while_walking(world, how, reason):
    pelvis = Pelvis(lose_after=.12, dies=how if how != "tracker latched lost" else None)
    manager = world.manager()  # the config switches and the T4 fakes; the owner socket and the camera are replaced next
    install(world, pelvis)
    state = world.run(manager)
    assert state["reason"] == reason and state["accepted"] is True and state["state"] == "STOPPED"
    stop = state["stop"]
    assert stop["stop_acknowledged"] is True and stop["release_acknowledged"] is True
    assert stop["ack"]["received_monotonic_s"] < stop["release_ack"]["received_monotonic_s"]
    kinds = [kind for _, kind, _ in pelvis.sent]
    assert kinds[-2:] == [3, 5] and kinds.count(3) == kinds.count(5) == 1
    assert pelvis.lost_at, "the camera never lost the target"
    late = [t - pelvis.lost_at for t, kind, vx in pelvis.sent if kind == 2 and vx > 0 and t > pelvis.lost_at + .2]
    assert not late, "forward commands %s s after the camera lost the target" % late
    rows = [json.loads(line) for line in (manager.root / state["task_id"] / "control.jsonl").read_text().splitlines()]
    assert str(rows[-1]["reason"]).startswith("target_lost") and rows[-1]["ack"] is None and rows[-1]["proposal"] == STILL
    assert not any(str(row["reason"]).startswith("target_lost") for row in rows[:-1])


# ----- RobotBackends._approach: search again only when it is safe, and walk only on a fresh look -----
STOPPED = {"stop_acknowledged": True, "release_acknowledged": True}
LOST = {"state": "STOPPED", "reason": "target_lost_latched", "accepted": True, "motion_requests_sent": 40, "total_commanded_m": .4, "stop": STOPPED}
ARRIVED = {"state": "STOPPED", "reason": "estimated_visual_goal", "accepted": True, "motion_requests_sent": 20, "total_commanded_m": .3, "stop": STOPPED}


class Scripted:
    """Stands in for Manager: `rounds` are the states that successive rounds end with."""
    rounds, made, hook = [], [], None

    def __init__(self, config, admit=None):
        self.config, self.cancel, self.index = config, threading.Event(), len(Scripted.made)
        Scripted.made.append(self)

    def submit(self, payload):
        return 202, {"status": "checking"}

    def snapshot(self):
        if Scripted.hook:
            Scripted.hook(self.index)
        return dict(Scripted.rounds[self.index], active=False)


SUBMIT = Scripted.submit


def robot_for(world, tmp_path, **search):
    profile = json.loads(json.dumps(world.config))
    profile["execute"] = profile["clear_corridor_confirmed"] = True
    profile["planner"]["corridor"]["operator_confirmed"] = profile["gait_approach"]["execute_enabled"] = True
    (tmp_path / "approach.json").write_text(json.dumps(profile))
    robot = backends.RobotBackends.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "poll_s": .005, "approach_config": str(tmp_path / "approach.json"),
                    "search": dict({"approach_search": True, "relocate_rounds": 2, "relocate_time_s": 150}, **search)}
    robot.approach = robot.search = None
    return robot


@pytest.fixture
def loop(world, tmp_path):
    """run(rounds, ...) is RobotBackends._approach over scripted rounds. Returns (result, searches); `run.log` is the order of events."""
    log = []

    def run(rounds, cancel=None, owner=None, cancel_in_round=None, cancel_in_search=None, **search):
        cancel = cancel or threading.Event()
        Scripted.rounds, Scripted.made = list(rounds), []
        Scripted.hook = (lambda index: cancel.set() if index == cancel_in_round else None) if cancel_in_round is not None else None
        world.patch.setattr(world.runtime, "Manager", Scripted)
        world.patch.setattr(world.runtime, "owner_permits", owner or (lambda: log.append("owner")))
        robot, searches = robot_for(world, tmp_path, **search), []

        def face(task, cancel, progress):
            searches.append(len(Scripted.made))
            log.append("face")
            if len(searches) - 1 == cancel_in_search:
                cancel.set()
            return {"status": "found"}
        robot._face = face
        submit = SUBMIT
        world.patch.setattr(Scripted, "submit", lambda self, payload: log.append("round") or submit(self, payload))
        return robot._approach({"query": "bóng"}, cancel, lambda state: None), searches
    run.log = log
    yield run
    Scripted.hook = None


def test_a_lost_round_searches_again_then_arrives_on_a_camera_confirmation(loop):
    result, searches = loop([LOST, ARRIVED])
    assert loop.log == ["face", "round", "owner", "face", "round"] and searches == [0, 1]
    assert result["status"] == "estimated_goal" and result["camera_confirmed"] is True and result["physical_arrival_verified"] is False
    assert [r["reason"] for r in result["approach_rounds"]] == ["target_lost_latched", "estimated_visual_goal"]


def test_dead_reckoning_is_no_arrival():
    assert not any("dead_reckon" in reason for reason in backends.RobotBackends.CAMERA_GOAL + backends.RobotBackends.LOST_TARGET)


@pytest.mark.parametrize("reason", ["estimated_goal_dead_reckoned", "visual segment time budget", "commanded distance budget"])
def test_other_endings_are_neither_an_arrival_nor_a_search(loop, reason):
    result, searches = loop([dict(LOST, reason=reason), ARRIVED])
    assert result["status"] == "failed" and searches == [0] and "camera_confirmed" not in result


@pytest.mark.parametrize("reason", ["target_lost: not tracked for 1.6 s", "target_lost: target identity changed",
                                    "target_lost: RuntimeError('inference worker stopped')", "visual recheck timeout"])
def test_every_kind_of_loss_searches_again(loop, reason):
    result, searches = loop([dict(LOST, reason=reason), ARRIVED])
    assert searches == [0, 1] and result["camera_confirmed"] is True


@pytest.mark.parametrize("case", ["stick or e-stop", "cancel", "stop not acknowledged", "release not acknowledged",
                                  "stop unknown", "teleop takeover", "owner gate closed"])
def test_no_retry_after_revocation(loop, case):
    """Never search (it turns the robot) after the operator took over, after cancel, or before STOP and RELEASE are confirmed."""
    options = {}
    if case == "stick or e-stop":
        rounds = [dict(LOST, reason="ValueError('owner ACK rejected: status=9 requested=(0.1,0.0) echoed=(0.0,0.0)')")]
    elif case == "cancel":
        rounds, options = [dict(LOST, reason="cancelled")], dict(cancel_in_round=0)
    elif case == "stop not acknowledged":
        rounds = [dict(LOST, stop={"stop_acknowledged": False, "error": "timeout"})]
    elif case == "release not acknowledged":
        rounds = [dict(LOST, stop={"stop_acknowledged": True, "release_acknowledged": False})]
    elif case == "stop unknown":
        rounds = [{key: value for key, value in LOST.items() if key != "stop"}]
    else:
        message = "teleop active" if case == "teleop takeover" else "owner gate"
        rounds, options = [LOST], dict(owner=lambda: (_ for _ in ()).throw(ValueError(message)))
    result, searches = loop(rounds + [ARRIVED], **options)
    assert searches == [0] and len(Scripted.made) == 1, "searched again: %s" % loop.log
    assert result["status"] in ("failed", "cancelled") and "camera_confirmed" not in result
    assert bool(result.get("search_blocked")) == (case in ("stop not acknowledged", "release not acknowledged", "stop unknown",
                                                          "teleop takeover", "owner gate closed"))
    assert result.get("owner_revoked", False) == (case == "stick or e-stop")


def test_a_base_without_a_search_stops_and_says_the_target_is_lost(loop):
    result, searches = loop([LOST, ARRIVED], approach_search=False)
    assert searches == [] and len(Scripted.made) == 1 and result["status"] == "not_found" and "camera_confirmed" not in result
    assert result["approach_rounds"][0]["reason"] == "target_lost_latched"


def test_a_cancel_during_the_search_ends_it(loop):
    result, searches = loop([LOST, ARRIVED])
    assert result["status"] == "estimated_goal"  # the same script without a cancel arrives
    result, searches = loop([LOST, ARRIVED], cancel_in_search=1)
    assert result["status"] == "cancelled" and searches == [0, 1] and len(Scripted.made) == 1


def test_rounds_distance_and_time_stay_shared(loop):
    some = dict(LOST, total_commanded_m=1.2)
    loop([some, ARRIVED])
    first, second = (made.config["visual_segments"] for made in Scripted.made)
    assert first["max_total_commanded_m"] == pytest.approx(CONFIG["visual_segments"]["max_total_commanded_m"])
    assert second["max_total_commanded_m"] == pytest.approx(CONFIG["visual_segments"]["max_total_commanded_m"] - 1.2)
    assert 0 < second["max_duration_s"] <= first["max_duration_s"] == CONFIG["visual_segments"]["max_duration_s"]
    little = dict(LOST, total_commanded_m=.3)
    result, searches = loop([little] * 4 + [ARRIVED])  # relocate_rounds=2: three rounds, then "not found"
    assert result["status"] == "not_found" and searches == [0, 1, 2] and len(Scripted.made) == 3
    result, searches = loop([dict(LOST, total_commanded_m=2.8), ARRIVED])  # .2 m left: not worth another round
    assert result["status"] == "not_found" and searches == [0]
    result, searches = loop([LOST, ARRIVED], relocate_time_s=14.)  # less than a round's worth of the time budget
    assert result["status"] == "not_found" and searches == [0]
    loop([LOST, ARRIVED], relocate_time_s=30.)
    assert Scripted.made[0].config["visual_segments"]["max_duration_s"] <= 30.
    assert Scripted.made[1].config["visual_segments"]["max_duration_s"] <= 30.


@pytest.mark.parametrize("depth", [False, True])
def test_reacquire_requires_fresh_depth(world, tmp_path, depth):
    """After a loss and a search the next round (the real Manager.run) opens the owner socket only with a fresh depth measurement."""
    pelvis, real = Pelvis(), world.runtime.Manager
    world.manager()
    install(world, pelvis, depth=depth)
    Scripted.rounds, Scripted.made, Scripted.hook = [LOST], [], None

    def round_of(config, admit=None):
        if not Scripted.made:
            return Scripted(config, admit)
        manager = real(config, admit)
        submit = manager.submit
        manager.submit = lambda payload: submit(dict(payload, _test_bbox=[1, 1, 5, 5]))  # the stand-in has no grounding
        Scripted.made.append(manager)
        return manager
    world.patch.setattr(world.runtime, "Manager", round_of)
    robot, cancel, answered = robot_for(world, tmp_path, relocate_rounds=1), threading.Event(), []
    robot._face = lambda task, cancel, progress: world.events.append("face") or {"status": "found"}
    admit = lambda: world.events.append("admit") or True  # noqa: E731
    thread = threading.Thread(target=lambda: answered.append(robot._approach({"query": "bóng"}, cancel, lambda state: None, admit)))
    thread.start()
    end = time.monotonic() + 20
    while thread.is_alive() and time.monotonic() < end:
        if any(kind == 2 and vx > 0 for _, kind, vx in pelvis.sent):
            cancel.set()
        time.sleep(.01)
    thread.join(5)
    assert not thread.is_alive() and answered
    if depth:
        assert world.events == ["face", "owner", "face", "owner", "admit", "apv"]
        assert answered[0]["status"] == "cancelled" and any(kind == 2 and vx > 0 for _, kind, vx in pelvis.sent)
    else:
        assert world.events == ["face", "owner", "face"] and pelvis.sent == []
        assert answered[0]["status"] == "not_found" and answered[0]["reason"] == "initial visual measurement timeout"
        assert answered[0]["motion_requests_sent"] == 0
