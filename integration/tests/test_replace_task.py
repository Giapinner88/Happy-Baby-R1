"""A clear new order replaces the running search or walk; the arm comes down on the words alone (robot log of 2026-12-23)."""
import asyncio
import json
from pathlib import Path
import sys
import threading
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "voice"), str(ROOT / "integration/tests")]
from hb_voice import own_lines  # noqa: E402
from r1_assistant import service, voice  # noqa: E402
from test_teleop_start_gate import status  # noqa: E402


class Robot:
    """Each task runs until it is cancelled, and then needs `ending` seconds to lower the arm."""

    def __init__(self, ending=.1, busy_after=0):
        self.ending, self.busy_after, self.running, self.most, self.log = ending, busy_after, 0, 0, []
        self.over = threading.Event()

    def run(self, task, cancel, progress, admit=None):
        self.running += 1
        self.most = max(self.most, self.running)
        self.log.append(("start", task["query"]))
        while not cancel.wait(.01) and not self.over.is_set():
            pass
        time.sleep(self.ending)
        self.running -= 1
        self.log.append(("end", task["query"]))
        return {"status": "cancelled" if cancel.is_set() else "found", "answer": "Mình dừng rồi."}

    def cancel(self, task):
        self.log.append(("cancel", task["query"]))
        return {"status": "cancel_requested"}

    def recover(self, task):
        return True

    def free(self, task):
        self.busy_after -= 1
        if self.busy_after >= 0:
            raise RuntimeError("arm release not confirmed")
        return True

    def start_gesture(self, task):
        return {"ok": True, "status": "accepted"}


@pytest.fixture
def hub(tmp_path):
    made = []

    def make(**robot):
        made.append(service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute",
                                         "owner_status": str(status(tmp_path, "0"))}, Robot(**robot)))
        return made[-1]
    yield make
    for coordinator in made:
        coordinator.cancel()
        coordinator.backends.over.set()


def order(hub, query, action="find_and_point", replace=True, **more):
    order.number += 1
    return hub.submit({"action": action, "query": query, "request_id": "r%d" % order.number, "replace": replace, **more})


order.number = 0


def until(check, limit=3.):
    end = time.monotonic() + limit
    while not check() and time.monotonic() < end:
        time.sleep(.01)
    assert check()


@pytest.mark.parametrize("first,second", [("find_and_point", "find_and_point"), ("approach", "find_and_point"), ("find_and_point", "approach")])
def test_the_chair_follows_the_box(hub, first, second):
    hub = hub(ending=.2)
    old = order(hub, "thùng giấy", first)[1]["task_id"]
    until(lambda: hub.backends.running)
    began = time.monotonic()
    code, reply = order(hub, "ghế", second)
    assert (code, reply["status"], reply["replaces"]) == (202, "accepted", old) and time.monotonic() - began < .15
    assert hub.snapshot(reply["task_id"])["active"] is True
    until(lambda: ("start", "ghế") in hub.backends.log)
    assert hub.backends.log == [("start", "thùng giấy"), ("cancel", "thùng giấy"), ("end", "thùng giấy"), ("start", "ghế")]
    assert hub.backends.most == 1 and hub.active["task"]["task_id"] == reply["task_id"]
    assert hub.snapshot(old)["replaced_by"] == reply["task_id"]


def test_it_waits_until_the_arm_is_free(hub):
    hub = hub(busy_after=2)
    order(hub, "thùng giấy")
    task = order(hub, "ghế")[1]["task_id"]
    until(lambda: hub.active and hub.active["task"]["task_id"] == task)
    assert hub.backends.busy_after < 0


@pytest.mark.parametrize("robot", [{"ending": 1.}, {"busy_after": 1000}])
def test_an_old_task_that_does_not_end_blocks_the_new_one(hub, monkeypatch, robot):
    monkeypatch.setattr(service, "REPLACE_S", .4)
    hub = hub(**robot)
    order(hub, "thùng giấy")
    until(lambda: hub.backends.running)
    task = order(hub, "ghế")[1]["task_id"]
    state = hub.wait_status(task, 3000)
    assert (state["status"], state["active"]) == ("not_stopped", False)
    assert "ghế" in state["result"]["answer"] and "?" not in state["result"]["answer"]
    time.sleep(1.)
    assert ("start", "ghế") not in hub.backends.log and hub.pending is None


@pytest.mark.parametrize("query", ["ghế", "cái ghế", "Ghế"])
def test_the_same_order_does_not_restart(hub, query):
    hub = hub()
    order(hub, "ghế")
    code, reply = order(hub, query)
    assert (code, reply["status"]) == (409, "busy") and ("cancel", "ghế") not in hub.backends.log


def test_the_same_order_while_it_waits(hub):
    hub = hub(ending=.3)
    order(hub, "thùng giấy")
    task = order(hub, "ghế")[1]["task_id"]
    assert order(hub, "cái ghế")[1]["status"] == "busy" and hub.pending["task"]["task_id"] == task


def test_only_the_last_of_three_starts(hub):
    hub = hub(ending=.3)
    order(hub, "thùng giấy")
    until(lambda: hub.backends.running)
    second = order(hub, "ghế")[1]["task_id"]
    order(hub, "bàn")
    until(lambda: ("start", "bàn") in hub.backends.log)
    assert ("start", "ghế") not in hub.backends.log and hub.backends.most == 1
    assert hub.snapshot(second)["status"] == "cancelled"


@pytest.mark.parametrize("by_request", [False, True])
def test_a_stop_while_waiting(hub, by_request):
    hub = hub(ending=.3)
    order(hub, "thùng giấy")
    until(lambda: hub.backends.running)
    task = order(hub, "ghế")[1]["task_id"]
    assert hub.cancel(request_id="r%d" % order.number if by_request else None)[1]["status"] == "cancel_requested"
    until(lambda: hub.active is None)
    time.sleep(.3)
    assert ("start", "ghế") not in hub.backends.log and hub.snapshot(task)["status"] == "cancelled"


def test_what_does_not_replace(hub):
    hub = hub()
    order(hub, "thùng giấy")
    assert order(hub, "ghế", replace=False)[1]["status"] == "busy"  # only mentioned
    assert order(hub, "", "gesture", gesture_id=sorted(service.GESTURES)[0])[1]["status"] == "busy"
    assert hub.reserve_camera()[1]["status"] == "busy"
    hub.cancel()
    until(lambda: hub.active is None)
    hub.reserve_camera()
    assert order(hub, "ghế")[1]["status"] == "busy"


def test_the_old_call_ends_without_a_word(monkeypatch):
    pytest.importorskip("pipecat")
    monkeypatch.setattr(voice, "call", lambda path, payload: {"status": "accepted", "task_id": "t"} if path == "/tasks" else
                        {"task_id": "t", "active": False, "status": "cancelled", "replaced_by": "n", "result": {"answer": "Mình dừng rồi."}})
    sent, results = [], []

    async def output(call_id, value):
        sent.append((call_id, value["status"]))

    async def result(value, properties=None):
        results.append((value["status"], properties.run_llm))
    llm = types.SimpleNamespace(send_tool_output=output, claim_tool_output=lambda call_id: sent.append(call_id))
    asyncio.run(voice.invoke(types.SimpleNamespace(arguments={"query": "thùng giấy"}, tool_call_id="c", llm=llm, result_callback=result), "find_and_point"))
    assert (sent, results) == (["c", ("c", "replaced")], [("replaced", False)])


def test_the_change_is_not_announced(monkeypatch):
    said, asked = [], []

    def call(path, payload):
        asked.append(payload)
        if path == "/tasks":
            return {"status": "accepted", "task_id": "t", "replaces": "o"}
        time.sleep(.1)
        return {"task_id": "t", "active": False, "status": "found", "result": {"status": "found", "answer": "Đây nè."}}

    async def aside(text):
        said.append(text)

    async def result(value, **_):
        pass
    monkeypatch.setattr(voice, "call", call)
    asyncio.run(voice.invoke(types.SimpleNamespace(arguments={"query": "ghế", "clear_order": True}, tool_call_id="c",
                                                   llm=types.SimpleNamespace(aside=aside), result_callback=result), "find_and_point"))
    assert len(said) == 1 and said[0] in voice.TAKEN["find_and_point"] and asked[0]["replace"] is True  # confirmed like any order


@pytest.mark.parametrize("text,query,clear", [
    ("hãy tìm và chỉ vào cái ghế đi", "ghế", True), ("rồi các bạn hãy tìm và chỉ vào cái ghế đi.", "ghế", True),
    ("cái ghế kia kìa", "ghế", False), ("đừng tìm cái ghế", "ghế", None), ("thôi", "ghế", None)])
def test_which_words_may_replace(text, query, clear):
    pytest.importorskip("loguru")
    from hb_voice.camera_consent import CameraConsent
    got = []

    async def handler(params):
        got.append(params.arguments["clear_order"])

    async def run():
        consent = CameraConsent(local_turns=True)
        consent.observe(text, "i")

        async def result(value, **_):
            pass
        await consent._gated(handler, tool="find_and_point")(types.SimpleNamespace(arguments={"query": query}, result_callback=result))
    asyncio.run(run())
    assert got == ([] if clear is None else [clear])


LOWER = ["thu tay lại đi", "thu tay lại đi.", "thu tay lại", "hạ tay xuống", "bỏ tay xuống", "cất tay đi", "Thôi hạ tay xuống đi",
         "bạn hạ tay xuống giúp mình", "để tay xuống đi", "thu cái tay lại", "hạ tay xuống được không"]
KEEP = ["đừng hạ tay xuống", "đừng có thu tay lại", "chưa hạ tay xuống", "mình hạ tay xuống rồi", "sao bạn hạ tay xuống?", "vẫy tay đi",
        "giơ tay lên", "hãy tìm và chỉ vào cái ghế đi", "bỏ tay vào túi", "bắt tay đi", "đưa tay lên"]


@pytest.mark.parametrize("text", LOWER + KEEP)
def test_which_words_lower_the_arm(text):
    pytest.importorskip("loguru")
    from hb_voice.camera_consent import lowers_arm
    assert lowers_arm(text) is (text in LOWER)


def heard(text, *, on=True, listen_in=False, tool_ran=None, reply=None, said=""):
    """One transcript on the wire while a gesture runs. Returns what happened."""
    pytest.importorskip("pipecat")
    from hb_voice.turn_wire import Turn, TurnWire, _Ask, _Commit
    seen = types.SimpleNamespace(stops=0, sent=[], dropped=0, spoken=[])

    async def nothing(*_):
        pass

    async def send(event):
        if wire.admit(event):
            seen.sent.append(type(event).__name__)

    async def stop():
        seen.stops += 1
        return reply or {"status": "cancel_requested", "stop": {"status": "cancelled"}}

    async def drop():
        seen.dropped += 1
    llm = types.SimpleNamespace(send_client_event=send, can_stop=lambda: True, run_stop_tool=stop, drop_answer=drop, _pending_function_calls={},
                                send_turn_audio=nothing)
    wire = TurnWire(llm)

    async def run():
        wire.on = on
        turn = Turn(confirmed=True, final=True, listen_in=listen_in)
        wire.current = Turn(confirmed=True, final=True) if listen_in else turn
        wire._commits = [_Commit(turn, "e", item_id="i")]
        ask = _Ask(turn, "a", response_id="r", items={"m": None}, text=said, voiced=bool(said), done=bool(said), whole=bool(said))
        if tool_ran:
            ask.names, ask.ran = {"c": tool_ran}, {"c"}
        wire._asks = [ask]
        await wire._receive(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "i", "transcript": text}))
        await asyncio.gather(*wire._stops)
        await wire.answer_results()  # the stopped task has its result, and Pipecat asks for an answer to it
        while not wire._ready.empty():
            event = json.loads(wire._ready.get_nowait()[0])
            if event["type"] == "response.output_text.delta":
                seen.spoken.append(event["delta"])
        seen.turn = turn
    asyncio.run(run())
    return seen


@pytest.mark.parametrize("text", LOWER[:6])
def test_the_arm_is_stopped_without_the_model(text):
    seen = heard(text)
    assert (seen.stops, len(seen.spoken)) == (1, 1) and seen.spoken[0] in own_lines.LOWERING
    assert "ResponseCreateEvent" not in seen.sent and seen.turn.refused


def test_a_wrong_answer_is_cut():
    assert heard("thu tay lại đi.", said="Mình đang vẫy tay đây nè!").dropped == 1


def test_what_it_says_is_true():
    assert heard("hạ tay xuống", reply={"status": "idle"}).spoken == ["Tay mình để xuống sẵn rồi nè."]
    for reply in ({"status": "stop_unconfirmed"}, {"status": "cancel_requested", "stop": {"status": "stop_unconfirmed"}}):
        assert "chưa chắc đã dừng" in heard("hạ tay xuống", reply=reply).spoken[0]


def test_the_model_is_not_repeated_and_other_words_do_nothing():
    assert heard("hạ tay xuống", tool_ran="cancel_task").stops == 0
    assert heard("hạ tay xuống rồi tìm cái ghế đi", tool_ran="find_and_point").stops == 0
    seen = heard("hạ tay xuống rồi tìm cái ghế đi")
    assert (seen.stops, seen.spoken, seen.turn.refused) == (1, [], False)
    assert heard("đừng hạ tay xuống").stops == 0


def test_a_short_sound_beside_the_robots_sentence():
    seen = heard("hạ tay xuống", listen_in=True)
    assert (seen.stops, seen.spoken) == (1, [])


def test_the_service_runs_the_existing_tool():
    pytest.importorskip("pipecat")
    from hb_voice.app import ServerTurnRealtimeLLMService as Service
    calls = []

    async def handler(params):
        calls.append((params.function_name, params.arguments))
        assert params.tool_call_id.replace("-", "").isalnum()
        await params.result_callback({"status": "idle"})
    llm = Service.__new__(Service)
    llm._functions = {name: types.SimpleNamespace(handler=handler) for name in ("cancel_gesture", "cancel_task")}
    assert llm.can_stop() and asyncio.run(llm.run_stop_tool()) == {"status": "idle"} and calls == [("cancel_task", {})]
