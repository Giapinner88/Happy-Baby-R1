"""A new order in the last second of a walk or while the arm points: the arm comes down the safe way and the order starts at once.
On 2026-12-24 at 16:37:41 such an order was lost; the service was not the cause, see also test/ai_lab/tests/test_said_and_done.py."""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "assistant/runtime"))
from r1_assistant import service  # noqa: E402


class Robot:
    """`log` has what the body did, in order."""

    def __init__(self):
        self.log, self.arrive, self.moving = [], threading.Event(), False
        self.lower_s = 0.2

    def run(self, task, cancel, progress, admit=None):
        name = task["query"]
        assert not self.moving, "two tasks at once"
        self.moving = True
        self.log.append("begin " + name)
        while not self.arrive.wait(.01) and not cancel.is_set():
            pass
        if not cancel.is_set():
            progress({"say": {"status": "estimated_goal", "answer": "Tới nơi rồi nè."}})
            self.log.append("arm up")
            cancel.wait(5)
            time.sleep(self.lower_s)
            self.log.append("arm down")
        self.moving = False
        return {"status": "cancelled" if cancel.is_set() else "estimated_goal", "answer": "Mình dừng rồi.", "stop": {"stop_acknowledged": True, "release_acknowledged": True}}

    def gesture(self, task, cancel, progress):
        return self.run(task, cancel, progress)

    def free(self, task):
        return not self.moving

    def cancel(self, task):
        return {"status": "cancel_requested"}

    def recover(self, task):
        return True


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "teleop_start_state", lambda *_: "off")
    robot = Robot()
    made = service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute", "task_timeout_s": 300}, robot)
    made.robot = robot
    yield made
    made.cancel()


def until(check, seconds=5.):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(.01)
    raise AssertionError("did not happen")


def walk(hub, thing, number):
    code, reply = hub.submit({"action": "approach", "query": thing, "request_id": number, "replace": True})
    assert code == 202, reply
    return reply["task_id"]


@pytest.mark.parametrize("moment", ["last second", "pointing"])
def test_a_new_order_ends_the_pointing_and_starts(hub, moment):
    log = hub.robot.log
    box = walk(hub, "thùng giấy", "1")
    until(lambda: log == ["begin thùng giấy"])
    if moment == "pointing":
        hub.robot.arrive.set()
        until(lambda: "arm up" in log)
    chair = walk(hub, "cái ghế", "2")
    if moment == "last second":
        hub.robot.arrive.set()
    until(lambda: "begin cái ghế" in log)
    before = log[:log.index("begin cái ghế")]
    assert before.count("arm up") == before.count("arm down") == (moment == "pointing" or "arm up" in before)
    assert hub.snapshot(box)["replaced_by"] == chair  # the old task says nothing more
    assert hub.snapshot(chair)["active"] and hub.snapshot(chair)["task_id"] == chair


def test_the_gesture_ends_and_what_waited_begins(hub, monkeypatch):
    """"Không cần vậy nữa, quay luôn": as safe as "dừng lại", but the promised turn stays."""
    log = hub.robot.log
    cancelled = []
    wave = {"task": {"task_id": "wave", "action": "gesture", "gesture_id": "wave", "status": "running", "query": "", "created_monotonic_s": time.monotonic()},
            "cancel": threading.Event(), "thread": None}
    assert hub.route("/hurry", {})[1]["status"] == "idle"
    hub.active, hub.results["wave"] = wave, wave["task"]
    assert hub.route("/hurry", {})[1]["status"] == "idle" and not wave["cancel"].is_set()  # nothing waits for it: it goes on
    monkeypatch.setattr(hub.backends, "recover", lambda task: cancelled.append(task["task_id"]) or True)
    code, reply = hub.submit({"action": "turn", "query": "left", "request_id": "2", "replace": True})
    assert code == 202 and hub.pending["after"] and not log
    assert hub.route("/hurry", {})[1]["status"] == "hurried"
    until(lambda: log == ["begin left"], 3.)
    assert cancelled == ["wave"] and wave["cancel"].is_set() and hub.pending is None
