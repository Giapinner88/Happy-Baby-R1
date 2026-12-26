"""T5: when the target is lost the robot stops, is confirmed stopped and released, searches again, and walks only on a fresh look.

The first tests drive the real RollingApproach with a scripted camera. The next one runs the real Manager.run with a
camera that goes blind while the robot walks. The rest run the real RobotBackends._approach loop; only the rounds
(or their camera) and the head scan are scripted.
"""
import json
from pathlib import Path
import sys
import threading
import time

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime"), str(Path(__file__).resolve().parent)]
from r1_assistant import backends  # noqa: E402
from test_t4_admission import world  # noqa: E402,F401  (the fake sensor, owner and camera world of T4)
from test_w2_planner import Rig  # noqa: E402

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())
STILL = {"vx_mps": 0., "wz_radps": 0.}


# ----- RollingApproach with a scripted camera -----
LOSSES = ["tracker latched lost", "another target", "worker error", "no tracked frame"]


def lose(rig, how):
    """Feeds the loss once and then nothing. Returns the status of the tick that handled it."""
    if how == "no tracked frame":
        return rig.step()
    if how == "worker error":
        return rig.step({"error": "RuntimeError('inference worker stopped')"})
    return rig.step(rig.frame(**({"status": "lost_latched", "reason": "forward_flow_failed"} if how == "tracker latched lost" else {"target": "another"})))


@pytest.mark.parametrize("how", LOSSES)
@pytest.mark.parametrize("where", ["LOOK", "ALIGN", "ADVANCE", "SETTLE"])
def test_a_loss_in_any_phase_stops_the_robot_and_never_becomes_an_arrival(where, how):
    rig = Rig(2.5 if where != "LOOK" else 1.05, auto=False)
    rig.wait_dwell()
    for _ in range(4 if where == "LOOK" else 5):       # LOOK: one frame short of an arrival
        rig.idle(.1)
        rig.step(rig.frame(rig.d0, bearing=.5 if where == "ALIGN" else 0.))
    if where in ("ADVANCE", "SETTLE"):
        rig.idle(.8)
    if where == "ALIGN":
        rig.idle(.3)
    if where == "SETTLE":
        rig.run(lambda s: s["phase"] == "SETTLE")
    assert rig.status["phase"] == where
    began = len(rig.log)
    status = lose(rig, how)
    if how in ("another target", "worker error"):
        assert status["state"] == "ABORTED"
    end = rig.run(lambda s: False)         # no tracked frame ever again
    assert end["state"] == "ABORTED" and end["proposal"] == STILL
    after = rig.log[began:]
    assert all(row["state"] != "DONE" for row in after)
    if how == "no tracked frame" and where in ("ALIGN", "ADVANCE"):    # silence: the gap limit
        moving = [row for row in after if row["proposal"] != STILL]
        assert len(moving) <= 1. / .05 + 1 and after[len(moving)]["stop_reason"] == "strict_loss: verdict_gap"
    else:
        assert all(row["proposal"] == STILL for row in after), "a command went out on or after the tick that handled the loss"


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

    def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None,
                   heartbeat=None, reseed=None, capture_now=None, boxes=None):
        ready.set()
        while not cancel.is_set() and seed_box.read(timeout=.02) is None:
            pass
        sequence = 0
        while not cancel.is_set():
            sequence += 1
            heartbeat.value = time.monotonic()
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
                "capture": {"ok": True, "event": "image"}, "tracker": {"status": "lost_latched", "first_loss_reason": "forward_flow_failed", "target_id": "t"} if lost else {"status": "tracked", "target_id": "t"},
                "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": range_m},
                "body_frame_proposal": None if lost or not depth else {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                                                       "estimated_point_body_m": [range_m, 0., .2]}}).encode())
            cancel.wait(.1)
    world.patch.setattr(world.runtime, "perception", perception)


@pytest.mark.parametrize("how,reason", [("tracker latched lost", "target_lost: forward_flow_failed"),
                                        ("worker", "rolling_fault: inference worker stopped"),
                                        ("sensor", "rolling_fault: sensor: camera thread died")])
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
    assert rows[-1]["reason"] == reason and rows[-1]["ack"] is None and rows[-1]["proposal"] == STILL
    assert not any(row["reason"] == reason for row in rows[:-1])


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
            return {"status": "found", "action": {"look": {}}}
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


@pytest.mark.parametrize("reason", ["insufficient_motion_budget", "commanded distance budget", "leg_limit", "visual segment time budget"])
def test_a_walk_that_is_not_enough_says_what_is_left(loop, reason):
    result, searches = loop([dict(LOST, reason=reason, last_look={"stamp": 1., "point": [4., .1, -.7]}), ARRIVED])
    assert result["status"] == "failed" and searches == [0] and "ba mét" in result["answer"] and "được phép" not in result["answer"]


def test_a_range_that_is_not_sure_is_not_said(loop):
    result, _ = loop([dict(LOST, reason="range_unsure", last_look={"stamp": 1., "point": [4., .1, -.7]}), ARRIVED])
    assert result["status"] == "failed" and "mét" not in result["answer"] and "được phép" not in result["answer"]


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
    first, second = (made.config["rolling"] for made in Scripted.made)
    assert first["max_total_commanded_m"] == pytest.approx(CONFIG["rolling"]["max_total_commanded_m"])
    assert second["max_total_commanded_m"] == pytest.approx(CONFIG["rolling"]["max_total_commanded_m"] - 1.2)
    assert 0 < second["max_duration_s"] <= first["max_duration_s"] == CONFIG["rolling"]["max_duration_s"]
    little = dict(LOST, total_commanded_m=.3)
    result, searches = loop([little] * 4 + [ARRIVED])  # relocate_rounds=2: three rounds, then "not found"
    assert result["status"] == "not_found" and searches == [0, 1, 2] and len(Scripted.made) == 3
    for spent in (dict(LOST, total_commanded_m=CONFIG["rolling"]["max_total_commanded_m"] - .2),  # .2 m left: not worth another round
                  dict(LOST, total_commanded_m=2.8, distance_limit_m=3.)):  # nor when the first look measured a near object
        result, searches = loop([spent, ARRIVED])
        assert result["status"] == "not_found" and searches == [0]
    loop([dict(LOST, total_commanded_m=1.2, distance_limit_m=5.), ARRIVED])
    second = Scripted.made[1].config
    assert second["rolling"]["max_total_commanded_m"] == pytest.approx(min(5., CONFIG["rolling"]["max_total_commanded_m"]) - 1.2) and second["rolling_used_m"] == pytest.approx(1.2)
    result, searches = loop([LOST, ARRIVED], relocate_time_s=14.)  # less than a round's worth of the time budget
    assert result["status"] == "not_found" and searches == [0]
    loop([LOST, ARRIVED], relocate_time_s=30.)
    assert Scripted.made[0].config["rolling"]["max_duration_s"] <= 30.
    assert Scripted.made[1].config["rolling"]["max_duration_s"] <= 30.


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
    robot._face = lambda task, cancel, progress: world.events.append("face") or {"status": "found", "action": {"look": {}}}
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
