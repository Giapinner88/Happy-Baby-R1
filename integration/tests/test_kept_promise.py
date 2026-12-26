"""On 2026-12-24 the robot said "xong đã nhé, rồi mình tạo dáng ngầu liền" three times and nothing followed. A promise is kept or not made."""
import asyncio
import types

import pytest

from test_replace_task import hub, order, until, Robot  # noqa: F401
from hb_voice import sayings
from r1_assistant import voice


class Arms(Robot):
    """Every task ends when it is told to; the owner refuses a gesture while another one runs."""
    result, refuses = "completed", False

    def start_gesture(self, task):
        if self.refuses or self.running:
            return {"ok": False, "status": "rejected"}
        self.log.append(("gesture", task["gesture_id"]))
        return {"ok": True, "status": "accepted"}

    def run(self, task, cancel, progress, admit=None):
        done = super().run(task, cancel, progress, admit)
        self.over.clear()
        if self.result == "raise":
            raise RuntimeError("gesture status rejected")
        return dict(done, status="cancelled" if cancel.is_set() else self.result)

    def played(self):
        return [name for what, name in self.log if what == "gesture"]


@pytest.fixture
def arms(hub):
    made = hub()
    made.backends = Arms(ending=.02)
    return made


def gesture(hub, name):
    return order(hub, "", "gesture", gesture_id=name)[1]


def running(hub, name):
    until(lambda: hub.active and hub.active["task"]["gesture_id"] == name and hub.backends.running)


def test_the_promised_gesture_follows_by_itself(arms):
    gesture(arms, "determined")
    running(arms, "determined")
    reply = gesture(arms, "cool_pose")
    assert reply["status"] == "busy" and reply["answer"].startswith("Đợi mình") and arms.backends.played() == ["determined"]
    assert arms.snapshot(reply["promised"])["status"] == "waiting"
    arms.backends.over.set()
    running(arms, "cool_pose")
    assert arms.snapshot(reply["promised"])["status"] == "running" and arms.backends.most == 1
    arms.backends.over.set()
    until(lambda: arms.active is None)
    assert arms.backends.played() == ["determined", "cool_pose"]


def test_only_the_newest_wish_counts(arms):
    gesture(arms, "wave")
    running(arms, "wave")
    first, second = gesture(arms, "heart"), gesture(arms, "cool_pose")
    assert arms.snapshot(first["promised"])["status"] == "cancelled" and "tạo dáng" in second["answer"]
    arms.backends.over.set()
    running(arms, "cool_pose")
    assert arms.backends.played() == ["wave", "cool_pose"]


@pytest.mark.parametrize("path", ["/cancel", "/gesture/cancel"])
def test_a_stop_clears_the_promise(arms, path):
    gesture(arms, "wave")
    running(arms, "wave")
    promised = gesture(arms, "heart")["promised"]
    assert arms.route(path, {})[1]["status"] == "cancel_requested"
    until(lambda: arms.active is None)
    until(lambda: arms.snapshot(promised)["status"] == "cancelled")
    assert arms.backends.played() == ["wave"] and arms.promised is None


@pytest.mark.parametrize("action,query", [("find_and_point", "ghế"), ("approach", "ghế"), ("turn", "left"), ("walk", "forward 0.50")])
def test_another_order_clears_it_and_starts_after_the_gesture(arms, action, query):
    gesture(arms, "wave")
    running(arms, "wave")
    promised = gesture(arms, "heart")["promised"]
    code, reply = order(arms, query, action, replace=False)
    assert (code, reply["status"]) == (202, "accepted") and arms.snapshot(promised)["status"] == "cancelled"
    assert not any(what == "cancel" for what, _ in arms.backends.log)  # the gesture is not cut off
    arms.backends.over.set()
    until(lambda: arms.backends.log[-1] == ("start", query))
    assert arms.backends.played() == ["wave"] and arms.backends.most == 1


@pytest.mark.parametrize("end", ["raise", "failed", "cancelled"])
def test_nothing_starts_after_a_fault_or_the_stop_key(arms, end):
    arms.backends.result = end
    gesture(arms, "wave")
    running(arms, "wave")
    promised = gesture(arms, "heart")["promised"]
    arms.backends.over.set()
    until(lambda: arms.snapshot(promised)["status"] == "not_started")
    assert arms.backends.played() == ["wave"] and arms.snapshot(promised)["result"]["answer"]


def test_a_robot_that_may_not_move_says_so(arms):
    gesture(arms, "wave")
    running(arms, "wave")
    promised = gesture(arms, "heart")["promised"]
    arms.backends.refuses = True
    arms.backends.over.set()
    until(lambda: arms.snapshot(promised)["status"] == "rejected")
    assert arms.snapshot(promised)["result"]["answer"] and arms.active is None


def test_a_gesture_after_a_search(arms):
    arms.backends.result = "found"
    order(arms, "ghế")
    until(lambda: arms.backends.running)
    assert gesture(arms, "heart")["promised"]
    arms.backends.over.set()
    running(arms, "heart")


def test_what_is_not_done_later_is_not_promised(arms):
    order(arms, "thùng giấy")
    until(lambda: arms.backends.running)
    assert "liền" not in order(arms, "ghế", replace=False)[1]["answer"] and "liền" not in arms.reserve_camera()[1]["answer"]
    arms.cancel()
    until(lambda: arms.active is None)
    gesture(arms, "wave")
    assert "liền" not in arms.reserve_camera()[1]["answer"]
    assert gesture(arms, "wave")["answer"].endswith("đây nè!") and arms.promised is None


@pytest.mark.parametrize("states,said", [
    (["waiting", "waiting", "running"], sayings.WITH_GESTURE["heart"]),
    (["waiting", "completed"], sayings.WITH_GESTURE["heart"]),
    (["waiting", "not_started"], ("Chưa được.",)), (["waiting", "cancelled"], ())])
def test_its_own_sentence(monkeypatch, states, said):
    monkeypatch.setattr(voice, "AFTER_POLL_S", .01)
    states = list(states)
    monkeypatch.setattr(voice, "call", lambda path, payload: {"task_id": "p", "status": states.pop(0) if len(states) > 1 else states[0],
                                                              "result": {"answer": "Chưa được."}})
    heard, busy = [], [False, None]

    async def remark(text, call_id):
        heard.append(text)
        return busy.pop(0)  # somebody still speaks, then it is said
    params = types.SimpleNamespace(tool_call_id="c", llm=types.SimpleNamespace(remark=remark))
    asyncio.run(voice.follow_promise(types.SimpleNamespace(), params, "p", "heart"))
    if said:
        assert len(heard) == 2 and heard[0] in said and heard[1] == heard[0]
    else:
        assert heard == []


def test_the_chain_from_the_tool_to_the_sentence(monkeypatch, arms):
    """perform_gesture as the model calls it, with the real service behind it."""
    pytest.importorskip("pipecat")
    from pathlib import Path
    from hb_voice import config, gesture_tools, latency, vision_tools
    for owner, names in ((gesture_tools.GestureToolController, ("_send_owner_request", "perform_gesture")), (latency.TurnLatencyTracker, ("set_transcript",)),
                         (vision_tools, ("VISION_TOOL_INSTRUCTIONS",)), (vision_tools.VisionToolController, ("tools", "_capture_serialized"))):
        for name in names:
            monkeypatch.setattr(owner, name, vars(owner)[name])  # what install() replaces is put back for the other tests
    monkeypatch.setattr(vision_tools.VisionToolController, "_r1_assistant_installed", False, raising=False)
    monkeypatch.setattr(config.VoiceConfig, "_r1_tts_fallback", True, raising=False)
    monkeypatch.setattr(voice, "AFTER_POLL_S", .01)
    monkeypatch.setattr(voice, "call", lambda path, payload: arms.route(path, payload)[1])
    voice.install()
    controller = gesture_tools.GestureToolController(mode="execute", socket_path=Path("/nowhere"), timeout_s=1)
    results, heard = [], []

    async def result(value, **_):
        results.append(value)

    async def remark(text, call_id):
        heard.append((text, call_id))
        return True

    async def talk():
        for call_id, name in (("g1", "determined"), ("g2", "cool_pose")):
            await controller.perform_gesture(types.SimpleNamespace(tool_call_id=call_id, result_callback=result, llm=types.SimpleNamespace(remark=remark)), name)
        assert "promised" not in results[1] and results[1]["answer"].endswith("liền nha.") and not heard
        arms.backends.over.set()
        for _ in range(200):
            if heard:
                break
            await asyncio.sleep(.02)
    asyncio.run(talk())
    assert len(heard) == 1 and heard[0][0] in sayings.WITH_GESTURE["cool_pose"] and heard[0][1] == "g2"
    assert arms.backends.played() == ["determined", "cool_pose"]
