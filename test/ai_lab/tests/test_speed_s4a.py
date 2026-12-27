"""S4a: /status/wait ends as soon as a task ends, faults, is cancelled or is unknown; the voice loop has no other way to follow a task."""
import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "assistant" / "runtime"))
from hb_voice import sayings  # noqa: E402
from r1_assistant import service, voice  # noqa: E402


class Backend(object):
    """run() blocks until `release` is set or the task is cancelled; `outcome` is what it then returns or raises."""

    def __init__(self):
        self.release, self.outcome, self.recovered = threading.Event(), {"status": "completed", "answer": "xong"}, True

    def run(self, task, cancel, progress):
        while not (self.release.is_set() or cancel.is_set()):
            time.sleep(0.002)
        if isinstance(self.outcome, Exception) and not cancel.is_set():
            raise self.outcome
        return {"status": "cancelled"} if cancel.is_set() else self.outcome

    def cancel(self, task):
        return {"status": "cancel_requested"}

    def recover(self, task):
        return self.recovered


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "teleop_start_state", lambda *args, **kwargs: "off")
    backend = Backend()
    config = {"runs_dir": str(tmp_path / "runs"), "mode": "execute", "host": "127.0.0.1", "port": 0,
              "task_timeout_s": 300, "camera_lock": str(tmp_path / "camera.lock"), "camera_lease_s": 30}
    coordinator = service.Coordinator(config, backend)
    yield coordinator, backend
    backend.release.set()
    time.sleep(0.05)


def start(coordinator, request_id="r1"):
    code, reply = coordinator.submit({"action": "find_and_point", "query": "cốc", "request_id": request_id})
    assert code == 202
    return reply["task_id"]


def waiter(coordinator, task_id, wait_ms):
    """Runs wait_status on a thread; .join() gives (snapshot, seconds)."""
    box = {}

    def target():
        begin = time.monotonic()
        box["snapshot"] = coordinator.wait_status(task_id, wait_ms)
        box["seconds"] = time.monotonic() - begin
    thread = threading.Thread(target=target)
    thread.start()

    def join(timeout=5):
        thread.join(timeout)
        assert not thread.is_alive()
        return box["snapshot"], box["seconds"]
    return join


def finished(coordinator, task_id):
    end = time.monotonic() + 5
    while coordinator.snapshot(task_id).get("active"):
        assert time.monotonic() < end
        time.sleep(0.002)


def test_finish_before_wait(world):
    coordinator, backend = world
    task_id = start(coordinator)
    backend.release.set()
    finished(coordinator, task_id)
    begin = time.monotonic()
    snapshot = coordinator.wait_status(task_id, 1500)
    assert time.monotonic() - begin < 0.05
    assert snapshot["active"] is False and snapshot["status"] == "completed"
    assert snapshot == coordinator.snapshot(task_id)


def test_finish_during_wait(world):
    coordinator, backend = world
    task_id = start(coordinator)
    join = waiter(coordinator, task_id, 1500)
    time.sleep(0.1)
    backend.release.set()
    snapshot, seconds = join()
    assert snapshot["active"] is False and snapshot["status"] == "completed"
    assert 0.1 <= seconds < 0.5


def test_wait_times_out_with_a_running_snapshot(world):
    coordinator, _ = world
    task_id = start(coordinator)
    snapshot, seconds = waiter(coordinator, task_id, 100)()
    assert snapshot["active"] is True and snapshot["status"] == "running"
    assert 0.09 <= seconds < 0.5


def test_fault_ends_the_wait_while_the_task_stays_active(world):
    coordinator, backend = world
    backend.outcome = RuntimeError("boom")
    task_id = start(coordinator)
    join = waiter(coordinator, task_id, 1500)
    time.sleep(0.05)
    backend.release.set()
    snapshot, seconds = join()
    assert snapshot["status"] == "fault" and snapshot["active"] is True and seconds < 0.5


def test_cancel_while_waiting(world):
    coordinator, _ = world
    task_id = start(coordinator)
    join = waiter(coordinator, task_id, 1500)
    time.sleep(0.05)
    begin = time.monotonic()
    code, reply = coordinator.cancel(task_id)
    assert code == 200 and reply["status"] == "cancel_requested" and time.monotonic() - begin < 0.2
    snapshot, seconds = join()
    assert snapshot["active"] is False and snapshot["status"] == "cancelled" and seconds < 0.5


def test_unknown_task_returns_immediately(world):
    coordinator, _ = world
    begin = time.monotonic()
    code, reply = coordinator.route("/status/wait", {"task_id": "nope", "wait_ms": 1500})
    assert code == 200 and time.monotonic() - begin < 0.05
    assert reply["status"] == "unknown_task" and reply["ok"] is False


def test_wait_does_not_block_camera_or_cancel(world):
    coordinator, _ = world
    task_id = start(coordinator)
    join = waiter(coordinator, task_id, 1500)
    time.sleep(0.05)
    assert coordinator.lock.acquire(timeout=0.05)  # not held while waiting
    coordinator.lock.release()
    begin = time.monotonic()
    code, reply = coordinator.route("/camera/acquire", {})
    assert code == 409 and reply["status"] == "busy"
    assert coordinator.snapshot(task_id)["active"] is True
    assert coordinator.route("/cancel", {"task_id": task_id})[0] == 200
    assert time.monotonic() - begin < 0.3
    assert join()[0]["status"] == "cancelled"


def test_camera_reservation_release_ends_a_wait(world):
    coordinator, _ = world
    code, reply = coordinator.route("/camera/acquire", {})
    assert code == 200
    join = waiter(coordinator, reply["task_id"], 1500)
    time.sleep(0.05)
    assert coordinator.route("/camera/release", {"task_id": reply["task_id"]})[0] == 200
    snapshot, seconds = join()
    assert snapshot["status"] == "completed" and snapshot["active"] is False and seconds < 0.5


@pytest.mark.parametrize("payload", [
    {"task_id": "x", "wait_ms": 49}, {"task_id": "x", "wait_ms": 1501}, {"task_id": "x", "wait_ms": "100"},
    {"task_id": "x", "wait_ms": 100.5}, {"task_id": "x", "wait_ms": True}, {"task_id": "x"},
    {"task_id": 7, "wait_ms": 100}, {"task_id": "", "wait_ms": 100}, {"wait_ms": 100}])
def test_wait_arguments_are_checked(world, payload):
    coordinator, _ = world
    begin = time.monotonic()
    assert coordinator.route("/status/wait", payload) == (400, {"status": "invalid_request"})
    assert time.monotonic() - begin < 0.05


@pytest.mark.parametrize("wait_ms", [50, 1500])
def test_wait_bounds_are_accepted(world, wait_ms):
    coordinator, _ = world
    assert coordinator.route("/status/wait", {"task_id": "nope", "wait_ms": wait_ms})[0] == 200


class Params(object):
    def __init__(self):
        self.arguments, self.tool_call_id, self.results = {"query": "cốc"}, "call-1", []

    async def result_callback(self, value):
        self.results.append(value)


def serve(monkeypatch, replies):
    """voice.call stand-in: replies[path] is a list of replies (the last repeats) or a function(payload)."""
    log = []

    def call(path, payload):
        log.append((path, payload))
        reply = replies[path]
        if callable(reply):
            return reply(payload)
        return reply.pop(0) if len(reply) > 1 else reply[0]
    monkeypatch.setattr(voice, "call", call)
    return log


RUNNING = {"status": "running", "active": True, "task_id": "t"}
DONE = {"status": "completed", "active": False, "task_id": "t", "result": {"status": "completed", "answer": "xong"}}
ADMIT = {"status": "accepted", "task_id": "t"}


def test_voice_waits_and_reports_the_result(monkeypatch):
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": [RUNNING, DONE]})
    params = Params()
    begin = time.monotonic()
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert time.monotonic() - begin < 0.15  # no sleep between the two waits
    assert [path for path, _ in log] == ["/tasks", "/status/wait", "/status/wait"]
    assert log[1][1] == {"task_id": "t", "wait_ms": 1000, "stage": "looking"}
    assert params.results == [{"status": "completed", "answer": "xong", "task_id": "t"}]


@pytest.mark.parametrize("reply", [{"status": "unavailable"}, {"status": "invalid_request"},
                                   {"status": "completed", "active": False, "task_id": "another"}, {}])
def test_a_reply_that_is_not_about_the_task_cancels_it_after_the_retries(monkeypatch, reply):
    monkeypatch.setattr(voice, "STATUS_RETRY_S", 0.2)
    monkeypatch.setattr(voice, "STATUS_RETRY_PAUSE_S", 0.05)
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": [RUNNING, reply], "/cancel": [{"status": "cancel_requested"}]})
    params = Params()
    asyncio.run(voice.invoke(params, "find_and_point"))
    paths = [path for path, _ in log]
    assert paths[0] == "/tasks" and paths[-1] == "/cancel" and set(paths[1:-1]) == {"/status/wait"} and 4 <= len(paths[1:-1]) <= 6
    assert log[-1][1] == {"request_id": "call-1"}  # it may still be moving
    assert [result["status"] for result in params.results] == ["unavailable"]


def test_a_task_the_service_does_not_know_is_reported_as_it_is(monkeypatch):
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": [{"status": "unknown_task", "task_id": "t", "ok": False}]})
    params = Params()
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert len(log) == 2 and params.results[0]["status"] == "unknown_task"


@pytest.mark.parametrize("failures", [1, 6])
def test_a_short_loss_of_status_does_not_cancel_the_task(monkeypatch, failures):
    """Six failures in a row last 1.5 s. The next loss gets the full time again."""
    seen = []

    def flaky(payload):
        seen.append(payload["task_id"])
        if len(seen) in (failures + 1, 2 * failures + 2):
            return RUNNING if len(seen) == failures + 1 else DONE
        raise OSError("gone")
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": flaky})
    params = Params()
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert params.results == [{"status": "completed", "answer": "xong", "task_id": "t"}]
    assert set(seen) == {"t"} and [path for path, _ in log].count("/tasks") == 1


def test_a_user_cancel_during_the_retries_is_immediate(monkeypatch):
    def lost(payload):
        raise OSError("gone")
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": lost, "/cancel": [{"status": "cancel_requested"}]})
    monkeypatch.setattr(voice, "STATUS_RETRY_PAUSE_S", 2.0)

    async def main():
        params = Params()
        task = asyncio.create_task(voice.invoke(params, "find_and_point"))
        await asyncio.sleep(0.2)
        assert log[-1][0] == "/status/wait" and not task.done()
        begin = time.monotonic()
        task.cancel()
        await asyncio.wait({task})
        assert task.cancelled() and time.monotonic() - begin < 0.2 and params.results == []
    asyncio.run(main())
    assert log[-1] == ("/cancel", {"request_id": "call-1"})


def test_lost_contact_still_cancels_by_request_id(monkeypatch):
    monkeypatch.setattr(voice, "STATUS_RETRY_S", 0.2)
    monkeypatch.setattr(voice, "STATUS_RETRY_PAUSE_S", 0.05)
    def lost(payload):
        raise OSError("gone")
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": lost, "/cancel": [{"status": "cancel_requested"}]})
    params = Params()
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert log[-1] == ("/cancel", {"request_id": "call-1"})
    assert params.results[0]["status"] == "unavailable"


def test_total_limit_is_kept(monkeypatch):
    monkeypatch.setattr(voice, "TASK_LIMIT_S", 0.3)
    log = serve(monkeypatch, {"/tasks": [ADMIT], "/status/wait": lambda payload: (time.sleep(payload["wait_ms"] / 1000), RUNNING)[1],
                              "/cancel": [{"status": "cancel_requested"}]})
    params = Params()
    begin = time.monotonic()
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert 0.3 <= time.monotonic() - begin < 0.6
    assert log[-1] == ("/cancel", {"task_id": "t"}) and params.results[0]["status"] == "cancel_requested"
    assert all(50 <= payload["wait_ms"] <= 1000 for path, payload in log if path == "/status/wait")


def test_an_old_service_without_status_wait_is_cancelled_at_once(world, monkeypatch):
    """hb_assistant still runs the code from before /status/wait: the task must not go on unwatched."""
    coordinator, backend = world
    route, seen = coordinator.route, []

    def old_route(path, payload):
        seen.append(path)
        return route("/no/such/path" if path == "/status/wait" else path, payload)
    monkeypatch.setattr(coordinator, "route", old_route)
    server = service.make_server(coordinator)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("R1_ASSISTANT_PORT", str(server.server_address[1]))
        params, begin = Params(), time.monotonic()
        asyncio.run(voice.invoke(params, "find_and_point"))
        assert time.monotonic() - begin < 1 and params.results[0]["status"] == "unavailable"
        assert seen == ["/tasks", "/status/wait", "/cancel"]
        end = time.monotonic() + 2
        while coordinator.route("/status", {})[1].get("active") and time.monotonic() < end:
            time.sleep(0.01)
        assert not coordinator.route("/status", {})[1].get("active")
    finally:
        server.shutdown()
        server.server_close()


def test_a_task_that_the_voice_has_left_is_stopped(world, monkeypatch):
    """The process of the voice died during a walk: nobody can say "dừng lại" any more. A lost network is no such case."""
    monkeypatch.setattr(service, "FOLLOW_S", 0.1)
    coordinator, _ = world
    task_id = start(coordinator)
    time.sleep(0.15)
    coordinator.tick()
    assert coordinator.snapshot(task_id)["status"] == "running"  # nobody has followed it yet: an order from the command line
    for _ in range(4):
        coordinator.wait_status(task_id, 50)
        coordinator.tick()
    assert not coordinator.active["cancel"].is_set()
    time.sleep(0.15)
    coordinator.tick()
    assert coordinator.active is None or coordinator.active["cancel"].is_set()


def test_a_task_that_has_had_its_say_goes_on_alone(world, monkeypatch):
    monkeypatch.setattr(service, "FOLLOW_S", 0.05)
    coordinator, _ = world
    task_id = start(coordinator)
    with coordinator.lock:
        coordinator.active["task"]["say"] = {"answer": "Đây nè!"}
    assert "say" in coordinator.wait_status(task_id, 50)
    time.sleep(0.1)
    coordinator.tick()
    assert not coordinator.active["cancel"].is_set()


def test_http_round_trip_through_the_real_server(world, monkeypatch):
    coordinator, backend = world
    server = service.make_server(coordinator)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("R1_ASSISTANT_PORT", str(server.server_address[1]))
        params = Params()
        threading.Timer(0.2, backend.release.set).start()
        asyncio.run(voice.invoke(params, "find_and_point"))
        assert params.results[0]["status"] == "completed"
        assert voice.call("/status/wait", {"task_id": "nope", "wait_ms": 50})["status"] == "unknown_task"
        assert voice.call("/status/wait", {"task_id": "nope", "wait_ms": 5})["status"] == "invalid_request"
    finally:
        server.shutdown()
        server.server_close()


STOPPING = {"status": "cancel_requested", "task_id": "t", "stop": {"status": "cancel_requested"}, "answer": sayings.STOPPING[0]}


@pytest.mark.parametrize("asked,states,status,answer", [
    (STOPPING, [RUNNING, RUNNING, {"status": "cancelled", "active": False, "task_id": "t"}], "cancelled", sayings.STOPPED),
    (STOPPING, [RUNNING, {"status": "fault", "active": True, "task_id": "t"}], "stop_unconfirmed", None),
    (dict(STOPPING, stop={"status": "stop_unconfirmed"}), [RUNNING], "stop_unconfirmed", None),
    (dict(STOPPING, stop={"status": "stop_unconfirmed"}), [RUNNING, DONE], "cancelled", sayings.STOPPED),
    (STOPPING, [RUNNING], "cancel_requested", sayings.STOPPING),
    ({"status": "idle", "active": False}, [], "idle", None)])
def test_a_stop_is_told_only_when_the_task_is_over(monkeypatch, asked, states, status, answer):
    monkeypatch.setattr(voice, "STOP_WAIT_S", .3)
    monkeypatch.setattr(voice, "STOP_POLL_S", .02)
    serve(monkeypatch, {"/cancel": [asked], "/status": states})
    params = Params()
    asyncio.run(voice.cancel(params))
    said, = params.results
    assert said["status"] == status and (answer is None or said["answer"] in answer)
    assert status == "cancelled" or "dừng rồi" not in said.get("answer", "")
    assert status != "stop_unconfirmed" or said["answer"] == sayings.NOT_STOPPED


def test_the_stop_of_a_real_task_waits_for_its_end(world, monkeypatch):
    coordinator, _ = world
    task_id = start(coordinator)
    monkeypatch.setattr(voice, "call", lambda path, payload: coordinator.route(path, payload)[1])
    params = Params()
    asyncio.run(voice.cancel(params))
    said, = params.results
    assert said.pop("answer") in sayings.STOPPED and said == {"status": "cancelled", "task_id": task_id}
    assert coordinator.active is None
