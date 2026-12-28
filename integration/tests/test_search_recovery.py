"""An error in a search ends that order. It must not keep the robot busy until the service is started again."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / "assistant/runtime", ROOT / "assistant/app"):
    sys.path.insert(0, str(folder))
from r1_assistant import backends, service  # noqa: E402
from experiments.r1_object_grounding.p5_voice_search import server  # noqa: E402


@pytest.fixture
def robot(tmp_path):
    status = tmp_path / "status.env"
    status.write_text("high_alive=1\nhigh_teleop=0\nhigh_armed=1\nupdated_monotonic_ms=%d\n" % (time.monotonic() * 1000 + 50))
    (tmp_path / "approach.json").write_text(json.dumps({"execute": True, "rolling": {"max_total_commanded_m": 5.}}))
    made = backends.RobotBackends.__new__(backends.RobotBackends)
    made.config = {"mode": "execute", "runs_dir": str(tmp_path / "runs"), "poll_s": .01, "task_timeout_s": 300, "owner_status": str(status),
                   "approach_config": str(tmp_path / "approach.json"), "search": {"approach_search": True}}
    made.search = types.SimpleNamespace(ACTIVE=None)
    made.approach = types.SimpleNamespace(cancel=None, active=True, snapshot=lambda: {"active": True})   # of an earlier order
    made.known, made.log, made.phase, made.up, made.broken = None, [], None, True, True

    def agent(method, timeout_s=2, **params):
        made.log.append(method)
        if not made.up:
            raise ConnectionRefusedError("no agent")
        return {"phase": made.phase} if method == "pointing" else {"status": "lowering" if method == "lower" and made.phase else "released"}

    def search(task, cancel, face_only, current_view_only=False):
        if made.broken:
            raise OSError("no space left")
        return {"status": "not_found_in_observed_views"}
    made._agent, made._search, made._load_model, made.check_inputs, made.free = agent, search, lambda: None, lambda *_: None, lambda task: True
    made.hub = service.Coordinator(made.config, made)
    return made


def fault(robot, action):
    code, reply = robot.hub.submit({"action": action, "query": "cái ghế", "request_id": "first"})
    assert code == 202
    end = time.monotonic() + 5
    while robot.hub.snapshot(reply["task_id"])["status"] != "fault" and time.monotonic() < end:
        time.sleep(.01)
    robot.hub.active["thread"].join(5)
    assert robot.hub.snapshot(reply["task_id"])["status"] == "fault" and robot.hub.active
    return reply["task_id"]


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
def test_stop_frees_the_robot_after_an_error_in_the_search(robot, action):
    task = fault(robot, action)
    robot.hub.cancel()
    assert robot.hub.active is None and robot.log[-1] == "release" and robot.hub.snapshot(task)["status"] == "cancelled"
    assert robot.hub.reserve_camera()[0] == 200


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
def test_a_new_order_frees_it_too(robot, action):
    fault(robot, action)
    robot.broken = False
    code, reply = robot.hub.submit({"action": "find_and_point", "query": "cái bàn", "request_id": "second", "replace": True})
    end = time.monotonic() + 5
    while robot.hub.snapshot(reply["task_id"])["active"] and time.monotonic() < end:
        time.sleep(.01)
    assert code == 202 and robot.hub.snapshot(reply["task_id"])["status"] == "not_found_in_observed_views"


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
@pytest.mark.parametrize("change", [{"up": False}, {"phase": "returning"}, {"search": types.SimpleNamespace(ACTIVE={"process": 1})}])
def test_it_stays_busy_until_the_search_has_ended_and_the_arm_is_free(robot, action, change):
    fault(robot, action)
    kept = {name: getattr(robot, name) for name in change}
    for name, value in change.items():
        setattr(robot, name, value)
    robot.log.clear()
    assert robot.recover({"action": action}) is False and robot.hub.active
    assert "release" not in robot.log or change == {"up": False}   # an arm on its way over the desk is not dropped
    for name, value in kept.items():
        setattr(robot, name, value)
    robot.hub.cancel()
    assert robot.hub.active is None


def test_a_search_that_ignores_every_end_is_killed_with_its_workers(monkeypatch, tmp_path):
    seen = []

    class Hanging:
        pid = 4321

        def __init__(self, *_, **options):
            assert options["start_new_session"] is True

        def communicate(self, timeout):
            seen.append("wait")
            if "killed" not in seen:
                raise subprocess.TimeoutExpired("search", timeout)
            return "", None

        def terminate(self):
            seen.append("terminated")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setattr(server.subprocess, "Popen", Hanging)
    monkeypatch.setattr(server.os, "killpg", lambda pid, sign: seen.append("killed") if (pid, sign) == (4321, signal.SIGKILL) else None)
    result = server.run_search("ghế", adapter_argv="/a", output_root=tmp_path, cancel_event=threading.Event())
    assert seen == ["wait", "wait", "terminated", "wait", "killed", "wait"] and result["status"] != "found" and server.ACTIVE is None
