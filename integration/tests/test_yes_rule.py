"""One place decides whether the person asked for a tool: hb_voice.camera_consent. On 2026-12-24 a second list of yes words in the assistant
did not know "đúng"."""
import asyncio
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytest.importorskip("pipecat")
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "voice")]
from hb_voice.camera_consent import CameraConsent, agrees  # noqa: E402
from r1_assistant import voice  # noqa: E402


@pytest.mark.parametrize("said,yes", [("đúng", True), ("Được.", True), ("phải", True), ("chuẩn", True), ("ừm", True), ("ok em", True),
                                      ("không", False), ("thôi", False), ("à", False), ("ghế", False), ("", False)])
def test_what_is_a_yes(said, yes):
    assert agrees(said) is yes


@pytest.mark.parametrize("tool, words", [("inspect_camera", "bạn thấy gì ở đó"), ("find_and_point", "tìm cái ghế")])
def test_a_tool_runs_once_for_one_request_and_never_past_the_consent(tool, words):
    ran, told = [], []

    async def handler(params):
        ran.append(params.tool_call_id)

    async def result(value, **_):
        told.append(value["status"])

    def params(call):
        return types.SimpleNamespace(function_name=tool, tool_call_id=call, arguments={"query": "ghế"}, llm=None, result_callback=result)

    async def story():
        consent = CameraConsent(wait_s=.05)
        inner = voice.gated(handler)
        await inner(params("past"))
        assert ran == [] and told == ["not_requested"]
        through = consent._gated(inner, tool=tool)
        consent.open_turn()
        consent.observe(words)
        await through(params("one"))
        await through(params("two"))
        assert ran == ["one"] and len(told) == 2
        await inner(params("one"))
        assert ran == ["one"]   # the permission ended with its call
    asyncio.run(story())
