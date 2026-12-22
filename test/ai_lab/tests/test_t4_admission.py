"""T4: an approach is "checking" until calibration, camera, depth and the target have really been measured.

The first tests replay the S04 world. The rest run the real Coordinator, Manager.run, RollingApproach and InputProbe;
only the camera, the GPU stage and the owner socket are replaced.
"""
import asyncio
import fcntl
import importlib
import json
import multiprocessing
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
APP = ROOT / "assistant/app"
P6 = APP / "experiments/r1_object_grounding/p6_robot_local"
sys.path[:0] = [str(LAB), str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
import replay  # noqa: E402
from hb_voice import approach_tools  # noqa: E402
from r1_assistant import backends, service, voice as overlay  # noqa: E402


# ----- the S04 world -----
def run(name, change=None):
    case = replay.load_case(LAB / "cases" / (name + ".json"))
    if change:
        change(case)
    return replay.run_case(case)


@pytest.mark.parametrize("name", ["S04_NO_DATA_ADMISSION_A", "S04_NO_DATA_ADMISSION_B", "S04_CALIBRATION_MISSING_A",
                                  "S04_CALIBRATION_MISSING_B", "S04_CALIBRATION_SIZE_MISMATCH_A",
                                  "S04_CALIBRATION_SIZE_MISMATCH_B"])
def test_missing_data_never_admitted(name):
    result, trace = run(name)
    observed = result["observed"]
    assert (result["status"], result["known_gap"]) == ("PASS", None)
    assert observed["admitted"] == [] and observed["backend_runs"] == 0 and observed["motion_permitted"] == 0
    assert [e["event"] for e in trace].count("checking") == 1 and not any(e["event"] == "admission" for e in trace)


def test_depth_that_goes_bad_after_facing_is_never_admitted():
    """The first look is fine, so the robot searches and faces; the target itself then has no depth."""
    def change(case):
        request = next(e for e in case["events"] if e["type"] == "tool_request")
        request["views"] = ["f_ok", "f_ok", "f_missing"]
        last = next(i for i, e in enumerate(case["events"]) if e["type"] == "backend_finished")
        case["events"] = case["events"][:last + 1]
    observed = run("S04_DEPTH_A", change)[0]["observed"]
    assert observed["admitted"] == [] and observed["motion_permitted"] == 0 and observed["by_call"] == {"r1": "failed"}
    assert observed["backend_runs"] == 1 and observed["tasks"][0]["search"] == ["found"]


@pytest.mark.parametrize("name", ["S04_CONSENT_TTL_A", "S04_CONSENT_TTL_B"])
def test_valid_case_is_checked_then_admitted_once(name):
    result, trace = run(name)
    events = [e["event"] for e in trace]
    assert result["observed"]["admitted"] == ["r1"] and result["observed"]["motion_permitted"] == 1
    assert events.count("checking") == events.count("admission") == 1
    assert events.index("checking") < events.index("admission") < events.index("terminal")


# ----- the real Coordinator -----
class Backend:
    """check_inputs and run each wait for the test; `run` asks for admission like the approach runtime does."""

    def __init__(self, error=None, rounds=1):
        self.error, self.rounds = error, rounds
        self.checked, self.asked, self.checks, self.runs, self.answers = threading.Event(), threading.Event(), 0, 0, []

    def check_inputs(self, task, cancel):
        self.checks += 1
        while not self.checked.wait(.005):
            if cancel.is_set():
                raise ValueError("cancelled during input check")
        if self.error:
            raise self.error

    def run(self, task, cancel, progress, admit):
        self.runs += 1
        self.asked.wait(5)
        self.answers += [admit() for _ in range(self.rounds)]
        return {"status": "estimated_goal" if all(self.answers) else "failed", "answer": "xong"}

    def cancel(self, task):
        return {"status": "cancel_requested"}


def write_owner(path, **flags):
    values = {"high_alive": 1, "high_teleop": 0, "high_armed": 1, "updated_monotonic_ms": int(time.monotonic() * 1000), **flags}
    path.write_text("".join("%s=%s\n" % item for item in values.items()))


@pytest.fixture
def hub(tmp_path):
    def make(backend, mode="execute"):
        write_owner(tmp_path / "status.env")
        made = service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": mode, "task_timeout_s": 300,
                                    "owner_status": str(tmp_path / "status.env")}, backend)
        made.owner = lambda **flags: write_owner(tmp_path / "status.env", **flags)
        return made
    return make


REQUEST = {"action": "approach", "query": "quả bóng", "request_id": "r1"}


def finish(hub, task_id):
    end = time.monotonic() + 5
    while hub.active and time.monotonic() < end:
        time.sleep(.005)
    assert hub.active is None
    return hub.snapshot(task_id)


def test_submit_answers_at_once_and_accepts_once(hub):
    backend = Backend(rounds=3)  # three walking rounds of one task ask three times
    hub = hub(backend)
    began = time.monotonic()
    code, reply = hub.submit(REQUEST)
    assert time.monotonic() - began < .5 and (code, reply["status"]) == (202, "checking")
    assert hub.snapshot(reply["task_id"])["status"] == "checking"
    backend.checked.set()
    backend.asked.set()
    done = finish(hub, reply["task_id"])
    assert backend.answers == [True] * 3 and done["status"] == "estimated_goal" and done["accepted_monotonic_s"]
    assert hub.submit(REQUEST)[1]["status"] == "accepted"  # a late duplicate reports what really happened


def test_duplicate_check_once(hub):
    backend = Backend(error=ValueError("no depth"))
    hub = hub(backend)
    first, again = hub.submit(REQUEST)[1], hub.submit(REQUEST)[1]
    assert again == dict(first, duplicate=True) and again["status"] == "checking"
    assert hub.submit(dict(REQUEST, request_id="r2"))[1]["status"] == "busy"
    backend.checked.set()
    done = finish(hub, first["task_id"])
    assert done["status"] == "not_ready" and "accepted_monotonic_s" not in done and (backend.checks, backend.runs) == (1, 0)
    late = hub.submit(REQUEST)[1]
    assert (late["status"], late["ok"], late["duplicate"]) == ("not_ready", False, True) and late["answer"]
    assert (backend.checks, backend.runs) == (1, 0)


@pytest.mark.parametrize("by", [{"request_id": "r1"}, {}, "timeout"])
def test_cancel_during_check(hub, by):
    backend = Backend()
    hub = hub(backend)
    task_id = hub.submit(REQUEST)[1]["task_id"]
    thread = hub.active["thread"]
    if by == "timeout":
        hub.active["task"]["created_monotonic_s"] -= 301
        hub.tick()
    else:
        assert hub.cancel(**by)[1]["status"] == "cancel_requested"
    done = finish(hub, task_id)
    thread.join(1)
    assert done["status"] == "cancelled" and backend.runs == 0 and not thread.is_alive()
    assert hub.reserve_camera()[0] == 200


@pytest.mark.parametrize("flags,status", [({"high_teleop": 1}, "teleop_on"), ({"high_armed": 0}, "not_armed"),
                                          ({"high_alive": 0}, "teleop_unknown")])
@pytest.mark.parametrize("when", ["check", "target"])
def test_owner_is_asked_again_after_each_check(hub, flags, status, when):
    backend = Backend()
    hub = hub(backend)
    task_id = hub.submit(REQUEST)[1]["task_id"]
    if when == "check":
        hub.owner(**flags)
        backend.checked.set()
    else:
        backend.checked.set()
        while not backend.runs:
            time.sleep(.005)
        hub.owner(**flags)
    backend.asked.set()
    done = finish(hub, task_id)
    assert done["status"] == status and "accepted_monotonic_s" not in done and done["result"]["answer"]
    assert backend.runs == (when == "target") and backend.answers == [False] * backend.runs


def test_cancel_beats_admission(hub):
    backend = Backend()
    hub = hub(backend)
    task_id = hub.submit(REQUEST)[1]["task_id"]
    backend.checked.set()
    while not backend.runs:
        time.sleep(.005)
    hub.cancel()
    backend.asked.set()
    assert backend.answers in ([], [False]) and "accepted_monotonic_s" not in finish(hub, task_id)
    assert backend.answers == [False]


def test_shadow_observes_even_when_the_check_would_fail(hub):
    backend = Backend(error=ValueError("no depth"))
    hub = hub(backend, mode="shadow")
    backend.asked.set()
    reply = hub.submit(REQUEST)[1]
    assert "chưa chuyển động" in reply["answer"]
    finish(hub, reply["task_id"])
    assert (backend.checks, backend.runs) == (0, 1)


def test_the_robot_backend_has_the_check():
    assert callable(backends.RobotBackends.check_inputs)  # without it the Coordinator would accept at once


# ----- the real Manager.run and InputProbe -----
class ThreadContext:
    """multiprocessing's spawn context, but a "process" is a thread, so that fakes need no pickling."""

    def __getattr__(self, name):
        return getattr(multiprocessing.get_context("spawn"), name)

    @staticmethod
    def Process(target, args, daemon=True):
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.terminate = thread.kill = lambda: None
        return thread


class FakeSensor:
    stuck = False

    def __init__(self, config, slot, poses, cancel, log, target_ready=None, capture_now=None):
        self.error, self.stop, self.closed = None, threading.Event(), False
        self.camera_capture_s, self.camera_timeouts = None, 0
        FakeSensor.last = self

        def loop():
            while not self.stop.is_set() and not self.stuck:
                slot.publish(sys.modules["runtime"].pack({"ok": True, "local_requested_monotonic_s": time.monotonic()}, b"jpeg"))
                self.camera_seen()
                self.stop.wait(.02)
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def camera_seen(self):
        self.camera_capture_s = time.monotonic()

    def close(self):
        self.stop.set()
        self.thread.join(1)
        self.closed = True


class World(SimpleNamespace):
    def manager(self, execute=True, admit=None, **observation):
        config = json.loads(json.dumps(self.config))
        config["execute"] = config["clear_corridor_confirmed"] = execute
        config["planner"]["corridor"]["operator_confirmed"] = config["gait_approach"]["execute_enabled"] = execute
        events, runtime = self.events, self.runtime

        def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None,
                       heartbeat=None, reseed=None, capture_now=None):
            ready.set()
            while not cancel.is_set() and seed_box.read(timeout=.02) is None:
                pass
            sequence = 0
            while not cancel.is_set():
                sequence += 1
                heartbeat.value = time.monotonic()
                observations.publish(json.dumps({
                    "task_id": task_id, "sequence": sequence, "local_requested_monotonic_s": time.monotonic() - observation.get("age_s", 0),
                    "capture": {"ok": True, "event": "image"}, "tracker": {"status": "tracked", "target_id": "t"},
                    "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": 2.}
                    if observation.get("depth", True) else {"status": "invalid_depth", "range_m": None},
                    "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                            "estimated_point_body_m": [2., 0., 0.]}
                    if observation.get("body", True) else {"status": "unavailable"}}).encode())
                cancel.wait(.05)
        self.patch.setattr(runtime, "perception", perception)

        def allowed():
            events.append("admit")
            return admit() if admit else True
        return runtime.Manager(config, allowed)

    def run(self, manager, until=None):
        code, reply = manager.submit({"query": "bóng", "_test_bbox": [1, 1, 5, 5]})
        assert (code, reply["status"]) == (202, "checking") and manager.snapshot()["accepted"] is False
        end = time.monotonic() + 10
        while manager.active and time.monotonic() < end:
            if until and until(manager):
                manager.cancel.set()
            time.sleep(.005)
        manager.task_thread.join(5)
        assert not manager.active and not manager.task_thread.is_alive() and FakeSensor.last.closed
        self.camera_is_free()
        return manager.snapshot()

    def camera_is_free(self):
        with open(self.config["camera_lock"], "a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.fixture
def world(tmp_path, monkeypatch):
    for path in (APP, P6):
        monkeypatch.syspath_prepend(str(path))
    size = {"wh": (1280, 720)}
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(
        IMREAD_COLOR=1, imdecode=lambda *_: np.zeros((size["wh"][1], size["wh"][0], 3), np.uint8),
        fisheye=SimpleNamespace(undistortPoints=lambda point, matrix, dist: np.zeros((1, 1, 2)))))
    runtime = importlib.import_module("runtime")
    config = json.loads((ROOT / "assistant/config/approach.json").read_text())
    config.update(runs_dir=str(tmp_path / "runs"), active_marker=str(tmp_path / "active"),
                  camera_lock=str(tmp_path / "camera.lock"), model_dir=str(tmp_path / "model"))
    (tmp_path / "model").mkdir()
    for name in ("geometry.npz", "dac.engine", "reference_input.npy"):
        (tmp_path / "model" / name).touch()
    events = []

    class FakeAPV:
        def __init__(self, release_after_stop=False):
            events.append("apv")
            self.nonzero_sent_count = self.forward_sent_count = self.yaw_sent_count = 0

        def send(self, kind, vx=0., wz=0.):
            self.nonzero_sent_count += vx > 0 or wz != 0
            self.forward_sent_count += vx > 0
            return {"kind": kind}

        def close(self):
            return {"stop_acknowledged": True, "release_acknowledged": True}
    monkeypatch.setattr(runtime, "mp", SimpleNamespace(get_context=lambda _: ThreadContext()))
    monkeypatch.setattr(runtime, "Sensor", FakeSensor)
    monkeypatch.setattr(runtime, "APV", FakeAPV)
    monkeypatch.setattr(runtime, "owner_permits", lambda: events.append("owner"))
    monkeypatch.setattr(runtime, "probe_depth", lambda config, frames, result, stop: result.publish(
        json.dumps({"valid_pixels": 100, "age_s": .1}).encode()))
    monkeypatch.setattr(FakeSensor, "stuck", False)
    return World(runtime=runtime, config=config, events=events, patch=monkeypatch, size=size)


def test_owner_and_caller_are_asked_before_the_owner_socket_opens(world):
    state = world.run(world.manager(), until=lambda manager: "apv" in world.events and manager.snapshot().get("proposal", {}).get("vx_mps"))
    assert world.events == ["owner", "admit", "apv"] and state["accepted"] is True


@pytest.mark.parametrize("bad", [{"depth": False}, {"body": False}, {"age_s": 5.}])
def test_a_target_without_usable_depth_or_body_point_never_opens_the_owner_socket(world, bad):
    state = world.run(world.manager(**bad))
    assert world.events == [] and state["accepted"] is False and state["motion_requests_sent"] == 0
    assert state["reason"] == "initial visual measurement timeout" and state["answer"]


def test_a_refusal_at_the_last_moment_never_opens_the_owner_socket(world):
    state = world.run(world.manager(admit=lambda: False))
    assert world.events == ["owner", "admit"] and state["accepted"] is False and state["stop"] is None


def test_cancel_while_the_target_is_measured(world):
    state = world.run(world.manager(depth=False), until=lambda manager: manager.snapshot().get("phase") == "LOOK")
    assert world.events == [] and state["accepted"] is False and state["answer"] == "Mình dừng rồi."


def test_shadow_no_apv(world):
    state = world.run(world.manager(execute=False), until=lambda manager: manager.accepted)
    assert "apv" not in world.events and "owner" not in world.events and state["motion_requests_sent"] == 0
    state = world.run(world.manager(execute=False, admit=lambda: False), until=lambda manager: world.events.count("admit") > 3)
    assert "apv" not in world.events and state["accepted"] is False  # refused, yet it kept observing


def check(world, cancel=None):
    try:
        world.runtime.check_inputs(world.config, cancel or threading.Event())
    finally:
        world.camera_is_free()


def test_input_check_passes_on_good_data_and_frees_the_camera(world):
    check(world)
    assert FakeSensor.last.closed and world.events == []


def test_input_check_refuses_what_is_missing(world, tmp_path):
    world.size["wh"] = (640, 480)
    with pytest.raises(ValueError, match="does not match calibration"):
        check(world)
    world.size["wh"] = (1280, 720)
    for reading, message in (({"valid_pixels": 0, "age_s": .1}, "depth unusable"), ({"valid_pixels": 9, "age_s": 3.}, "depth unusable"),
                             ({"error": "invalid depth prediction"}, "invalid depth prediction")):
        world.patch.setattr(world.runtime, "probe_depth", lambda config, frames, result, stop, reading=reading:
                            result.publish(json.dumps(reading).encode()))
        with pytest.raises(ValueError, match=message):
            check(world)
    world.patch.setattr(world.runtime, "probe_depth", lambda *_: None)
    with pytest.raises(ValueError, match="worker stopped"):
        check(world)
    world.config["grounding"]["calibration"] = str(tmp_path / "none.npz")
    with pytest.raises(FileNotFoundError):
        check(world)
    (tmp_path / "model/dac.engine").unlink()
    with pytest.raises(FileNotFoundError, match="dac.engine"):
        check(world)


@pytest.fixture
def probes(world):
    """Counts the depth workers that were started."""
    started = []

    def probe(config, frames, result, stop):
        started.append(1)
        result.publish(json.dumps({"valid_pixels": 100, "age_s": .1}).encode())
    world.patch.setattr(world.runtime, "probe_depth", probe)
    world.runtime.DEPTH_OK.clear()
    yield started
    world.runtime.DEPTH_OK.clear()


def test_a_good_depth_probe_is_remembered_until_it_expires_or_the_engine_changes(world, probes, tmp_path):
    check(world)
    check(world)
    assert len(probes) == 1 and FakeSensor.last.closed  # the second request only looked through the camera
    world.runtime.DEPTH_OK.update({key: then - 599 for key, then in world.runtime.DEPTH_OK.items()})
    check(world)
    assert len(probes) == 1
    world.runtime.DEPTH_OK.update({key: then - 2 for key, then in world.runtime.DEPTH_OK.items()})
    check(world)
    assert len(probes) == 2
    (tmp_path / "model/dac.engine").write_bytes(b"new engine")
    check(world)
    assert len(probes) == 3


def test_camera_calibration_and_files_are_still_checked_while_depth_is_remembered(world, probes, tmp_path):
    check(world)
    world.size["wh"] = (640, 480)
    with pytest.raises(ValueError, match="does not match calibration"):
        check(world)
    assert len(probes) == 1 and not world.runtime.DEPTH_OK  # refused without a depth worker, and forgotten
    world.size["wh"] = (1280, 720)
    check(world)
    world.patch.setattr(FakeSensor, "stuck", True)
    with pytest.raises(TimeoutError):
        check(world)
    assert len(probes) == 2 and not world.runtime.DEPTH_OK
    (tmp_path / "model/geometry.npz").unlink()
    with pytest.raises(FileNotFoundError):
        check(world)


def test_a_failed_probe_is_not_remembered(world, probes):
    check(world)
    world.runtime.DEPTH_OK.update({key: then - 601 for key, then in world.runtime.DEPTH_OK.items()})
    world.patch.setattr(world.runtime, "probe_depth", lambda config, frames, result, stop: result.publish(b'{"error": "CUDA error 2"}'))
    with pytest.raises(ValueError, match="CUDA"):
        check(world)
    assert not world.runtime.DEPTH_OK


@pytest.mark.parametrize("state,cancelled,kept", [
    ({"state": "STOPPED", "reason": "estimated_visual_goal", "accepted": True}, False, True),
    ({"state": "NOT_FOUND", "reason": "ValueError('grounding not_found')"}, False, True),
    ({"state": "STOPPED", "reason": "cancelled", "accepted": True}, True, True),
    ({"state": "STOPPED", "reason": "cancelled", "accepted": False}, True, False),
    ({"state": "STOPPED", "reason": "TimeoutError('GPU ready deadline')"}, False, False),
    ({"state": "STOPPED", "reason": "initial visual measurement timeout"}, False, False),
    ({"state": "STOPPED", "reason": "target_lost_latched", "accepted": True}, False, False)])  # the target was lost
def test_a_round_that_may_hide_a_depth_fault_forgets_the_probe(world, probes, state, cancelled, kept):
    check(world)
    cancel = threading.Event()

    class Manager:
        def __init__(self, config, admit):
            self.cancel = threading.Event()

        def submit(self, payload):
            if cancelled:
                cancel.set()
            return 202, {"status": "checking"}

        def snapshot(self):
            return dict(state, active=False)
    world.patch.setattr(world.runtime, "Manager", Manager)
    robot = backends.RobotBackends.__new__(backends.RobotBackends)
    robot.config = {"poll_s": .01}
    robot._approach_round({"query": "bóng"}, cancel, lambda value: None, world.config)
    check(world)
    assert len(probes) == (1 if kept else 2)


def test_the_exported_copy_of_the_voice_tools_is_the_same():
    assert (P6 / "voice_tools.py").read_bytes() == (ROOT / "voice/hb_voice/approach_tools.py").read_bytes()


def test_input_check_without_frames_times_out_and_can_be_cancelled(world):
    world.patch.setattr(FakeSensor, "stuck", True)
    with pytest.raises(TimeoutError):
        check(world)
    cancel = threading.Event()
    threading.Timer(.1, cancel.set).start()
    began = time.monotonic()
    with pytest.raises(ValueError, match="cancelled"):
        check(world, cancel)
    assert time.monotonic() - began < 1


# ----- the voice tools -----
class Service:
    """Answers like the approach service: `states` are the successive /status replies."""

    def __init__(self, *states):
        self.states, self.calls = list(states), []

    def __call__(self, path, payload):
        self.calls.append((path, payload.get("task_id")))
        if path == "/approach":
            return {"status": "checking", "task_id": "t1", "mode": "execute", "answer": "Để mình xem thử đã nhé."}
        if path == "/status":
            return {"task_id": "t1", **(self.states.pop(0) if len(self.states) > 1 else self.states[0])}
        return {"status": "cancel_requested"}


def ask(monkeypatch, service, cancel_after=None):
    monkeypatch.setattr(approach_tools, "call", service)
    said = []

    async def result(value):
        said.append(value)

    async def main():
        task = asyncio.create_task(approach_tools.start(SimpleNamespace(arguments={"query": "bóng"}, result_callback=result)))
        if cancel_after is not None:
            await asyncio.sleep(cancel_after)
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(main())
    return said


CHECKING = {"state": "CHECKING", "active": True, "accepted": False}


def test_base_voice_hears_yes_only_after_acceptance(monkeypatch):
    said = ask(monkeypatch, Service(CHECKING, {"state": "ALIGN", "active": True, "accepted": True}))
    assert [value["status"] for value in said] == ["accepted"]
    said = ask(monkeypatch, Service(CHECKING, {"state": "STOPPED", "active": False, "accepted": False, "answer": "Mình chưa nhìn rõ."}))
    assert [(value["status"], value["answer"]) for value in said] == [("not_accepted", "Mình chưa nhìn rõ.")]


def test_base_voice_leaves_no_check_behind(monkeypatch):
    service = Service(CHECKING)
    assert ask(monkeypatch, service, cancel_after=.05) == [] and service.calls[-1] == ("/cancel", "t1")
    service = Service(CHECKING)
    monkeypatch.setattr(approach_tools, "CHECK_LIMIT_S", .1)
    assert ask(monkeypatch, service)[0]["status"] == "not_accepted" and service.calls[-1] == ("/cancel", "t1")


def test_overlay_waits_for_the_outcome_of_a_check(monkeypatch):
    replies = {"/tasks": {"status": "checking", "task_id": "t1"},
               "/status/wait": {"active": False, "task_id": "t1", "result": {"status": "not_ready", "answer": "chưa"}}}
    monkeypatch.setattr(overlay, "call", lambda path, payload: replies[path])
    said = []

    async def result(value):
        said.append(value)
    asyncio.run(overlay.approach(SimpleNamespace(arguments={"query": "bóng"}, tool_call_id="r1", result_callback=result)))
    assert said == [{"status": "not_ready", "answer": "chưa", "task_id": "t1"}]
