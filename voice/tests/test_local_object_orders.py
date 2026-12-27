import asyncio
from functools import wraps
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from hb_voice.camera_consent import CameraConsent, authorized_object_call
from hb_voice.turn_wire import Turn, TurnWire, _Ask


def run_async(test):
    @wraps(test)
    def run():
        asyncio.run(test())

    return run


@run_async
async def test_final_order_uses_the_same_gate_and_ignores_a_late_model_call():
    consent = CameraConsent(local_turns=True)
    backend = AsyncMock()

    async def handle(params):
        assert authorized_object_call.get() == params.tool_call_id
        await backend(params.function_name, params.arguments)
        await params.result_callback({"status": "estimated_goal"})

    async def run(name, call_id, arguments):
        async def result(value):
            pass

        await consent._gated(handle, tool=name)(SimpleNamespace(
            function_name=name, tool_call_id=call_id, arguments=arguments, result_callback=result))
        return {"status": "estimated_goal"}

    wire = TurnWire(SimpleNamespace(has_function=lambda _: True, run_object_tool=run))
    wire.on = True
    wire.consent = consent
    wire._start = Mock()
    text = "Đi tới chân máy đi."
    turn = wire.current = Turn(confirmed=True, text=text)
    consent.observe(text, "utterance")

    assert not wire.route_object_order(turn)
    await wire.allow_actions(turn)
    ask = _Ask(turn, "server", whole=True, names={"late": "approach_object"})
    await wire._call(None, ask, "late")
    await asyncio.gather(*wire._object_jobs)

    backend.assert_awaited_once_with("approach_object", {"query": "chân máy", "clear_order": True})
    wire._start.assert_not_called()


@run_async
async def test_ambiguous_direction_asks_for_same_target_even_if_it_was_mentioned():
    consent = CameraConsent(local_turns=True)
    backend = AsyncMock()
    consent.note_assistant("Mình vừa nhìn thấy chân máy.")
    consent.observe("Đi từ chân máy đi.", "unclear")
    answer = AsyncMock()
    handler = consent._gated(backend, tool="approach_object")
    await handler(SimpleNamespace(tool_call_id="model", arguments={"query": "máy"}, result_callback=answer))
    backend.assert_not_awaited()
    assert "đi tới chân máy đúng không" in answer.await_args.args[0]["answer"]
    consent.open_turn()
    consent.observe("Đúng rồi.", "confirmation")
    assert consent.object_order("Đúng rồi.") == ("approach_object", {"query": "chân máy"})
    consent.revoke()
    assert consent.object_order("Đúng rồi.") is None


@pytest.mark.parametrize(("text", "expected"), [
    ("Đi tìm bình cứu hỏa đi.", ("find_and_point", {"query": "bình cứu hỏa"})),
    ("Tìm và đi tới bình cứu hỏa đi.", ("approach_object", {"query": "bình cứu hỏa"})),
    ("Đừng đi tới chân máy.", None),
    ("Đi từ chân máy đi.", None),
    ("Hãy đi lại bình câu hỏi đi.", None),
    ("Bạn hãy tìm ở chỉ ở Bình Cứu Hỏa đi.", None),
    ("Hãy tìm chìa khóa bình nước đi.", None),
    ("Bạn hãy tìm và chỉ vào cái màn hình máy tính đi.", ("find_and_point", {"query": "cái màn hình máy tính"})),
])
def test_object_intent(text, expected):
    consent = CameraConsent(local_turns=True)
    consent.observe(text, "transcript")
    assert consent.object_order(text) == expected
    consent.open_turn()
    assert consent.object_order(text) is None


@run_async
async def test_stop_before_local_submission_leaves_no_pending_order():
    service = SimpleNamespace(has_function=lambda _: True, run_object_tool=AsyncMock())
    wire = TurnWire(service)
    wire.on = True
    wire.consent = CameraConsent(local_turns=True)
    wire._stop_arm = AsyncMock()
    text = "Đi tới chân máy đi."
    move = wire.current = Turn(confirmed=True, final=True, text=text)
    wire.consent.observe(text, "move")
    assert wire.route_object_order(move)
    pending = tuple(wire._object_jobs)

    stop = wire.current = Turn(confirmed=True, text="Dừng lại.")
    wire.consent.open_turn()
    wire.consent.observe(stop.text, "stop")
    await wire._lower(stop)
    await asyncio.gather(*pending, return_exceptions=True)

    service.run_object_tool.assert_not_awaited()
    wire._stop_arm.assert_awaited_once()
    assert not wire._running
