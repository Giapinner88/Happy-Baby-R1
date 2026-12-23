"""find_and_point speaks while the arm points, not after it has retracted.

Timing basis (2026-12-08, 4 successful runs): LOOK_AND_POINT -> STOP 7.7-8.1 s (~2.5 s ramp, 2.4 s
hold, ~2.5 s retract); tool result -> first audio 0.87-0.96 s. Announcing 1.4 s after the point event
lands the voice near arm arrival. These tests check the decision logic, not the robot timing.
"""
import asyncio
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/runtime"))
from r1_assistant import backends, service, voice  # noqa: E402


def test_announces_only_after_point_event_persists():
    a = backends.PointAnnouncer(1.4)
    states = ["REST_ARMS", "HEAD_SCAN", "OBSERVATION", "LOOK_AND_POINT"]
    assert not a.update(states, 10.0)
    assert not a.update(states, 11.3)
    assert a.update(states, 11.4)
    assert not a.update(states, 12.0)  # at most once


def test_error_after_point_event_cancels_announcement():
    a = backends.PointAnnouncer(1.4)
    assert not a.update(["LOOK_AND_POINT"], 0.0)
    assert not a.update(["LOOK_AND_POINT", "TARGET_OUTSIDE_HEAD_RANGE"], 0.3)
    assert not a.update(["LOOK_AND_POINT", "TARGET_OUTSIDE_HEAD_RANGE"], 5.0)
    # Recentered and pointing again: a fresh 1.4 s wait from when it is seen.
    again = ["LOOK_AND_POINT", "TARGET_OUTSIDE_HEAD_RANGE", "TARGET_RECENTER", "FAST_RECENTER_POINT"]
    assert not a.update(again, 6.0)
    assert not a.update(again, 7.3)
    assert a.update(again, 7.4)


def test_stop_before_delay_never_announces():
    a = backends.PointAnnouncer(1.4)
    assert not a.update(["LOOK_AND_POINT"], 0.0)
    assert not a.update(["LOOK_AND_POINT", "STOP"], 0.5)
    assert not a.update(["LOOK_AND_POINT", "STOP"], 9.0)


def test_partial_last_line_is_ignored(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"state":"HEAD_SCAN"}\n{"state":"LOOK_AND_POI')
    assert backends.read_event_states(path) == ["HEAD_SCAN"]
    assert backends.read_event_states(tmp_path / "missing.jsonl") == []


def fake_backend(tmp_path, script, status="found", delay=0.1):
    """RobotBackends whose search writes `script` [(sleep_s, state)] to events.jsonl."""
    b = object.__new__(backends.RobotBackends)
    b.config = {"mode": "execute", "search": {"point_announce_delay_s": delay}}
    b.approach = None
    module = SimpleNamespace(ACTIVE=None)
    b.search = module

    def search(task, cancel, face_only, in_place=False):
        out = tmp_path / "run"
        out.mkdir()
        module.ACTIVE = {"output": out}
        with (out / "events.jsonl").open("w") as log:
            for pause, state in script:
                time.sleep(pause)
                log.write(json.dumps({"state": state}) + "\n")
                log.flush()
        module.ACTIVE = None
        return {"status": status}

    b._search = search
    return b


def run_find(b):
    seen = []
    began = time.monotonic()
    result = b.run({"action": "find_and_point", "query": "bình"}, threading.Event(),
                   lambda value: seen.append((time.monotonic() - began, value)))
    return result, seen


def test_backend_publishes_early_answer_while_pointing(tmp_path):
    b = fake_backend(tmp_path, [(0, "OBSERVATION"), (0.05, "LOOK_AND_POINT"), (0.6, "STOP")])
    result, seen = run_find(b)
    assert len(seen) == 1
    at, value = seen[0]
    assert value == {"phase": "pointing", "early_answer": {"status": "found", "answer": "Nó ở đằng kia nè."}}
    assert 0.1 <= at < 0.6  # after the delay, before STOP (arm still out)
    assert result["status"] == "found" and result["early_answer_sent"] is True
    assert "early_answer_contradicted" not in result


def test_backend_stays_silent_when_point_fails_fast(tmp_path):
    b = fake_backend(tmp_path, [(0, "LOOK_AND_POINT"), (0.02, "TARGET_OUTSIDE_HEAD_RANGE"), (0.3, "STOP")],
                     status="target_unreachable")
    result, seen = run_find(b)
    assert seen == [] and "early_answer_sent" not in result


def test_backend_marks_contradiction_if_failure_follows_announcement(tmp_path):
    b = fake_backend(tmp_path, [(0, "LOOK_AND_POINT"), (0.4, "STOP")], status="failed")
    result, seen = run_find(b)
    assert len(seen) == 1 and result["early_answer_contradicted"] is True


def test_busy_reply_while_arm_returns():
    task = {"action": "find_and_point", "query": "bình nước", "progress": {"phase": "pointing"}}
    assert service.busy_answer(task, "find_and_point", "bình nước") == "Mình đang chỉ bình nước đây nè!"
    assert service.busy_answer(task, "approach", "cái ghế") == \
        "Đợi mình chỉ bình nước xong đã nhé, rồi mình đi tới cái ghế liền."
    searching = {"action": "find_and_point", "query": "bình nước"}
    assert service.busy_answer(searching, "find_and_point", "bình nước") == "Mình đang tìm bình nước đây nè!"


def test_voice_speaks_early_answer_without_waiting_for_retract(monkeypatch):
    statuses = iter([{"active": True, "status": "running"},
                     {"active": True, "status": "running",
                      "progress": {"phase": "pointing",
                                   "early_answer": {"status": "found", "answer": "Nó ở đằng kia nè."}}}])
    calls = []

    def call(path, payload):
        calls.append(path)
        if path == "/tasks":
            return {"status": "accepted", "task_id": "t1"}
        return next(statuses)

    monkeypatch.setattr(voice, "call", call)
    spoken = []

    async def result_callback(value):
        spoken.append(value)

    params = SimpleNamespace(arguments={"query": "bình"}, tool_call_id="c1", result_callback=result_callback)
    asyncio.run(voice.invoke(params, "find_and_point"))
    assert spoken == [{"status": "found", "answer": "Nó ở đằng kia nè.", "task_id": "t1"}]
    assert calls == ["/tasks", "/status", "/status"]  # no /cancel: the task finishes on its own
