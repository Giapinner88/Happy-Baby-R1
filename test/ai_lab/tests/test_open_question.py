"""16:02:21 on 2026-12-24: "sau lưng bạn ấy" was the answer to "đếm xem trong phòng có mấy người". The robot turned and stopped there."""
import asyncio
import json
import re
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipecat.adapters.schemas.function_schema import FunctionSchema  # noqa: E402

from hb_voice.camera_consent import CameraConsent  # noqa: E402

COUNT = "đếm xem trong phòng có mấy người"


class Talk:
    def __init__(self, turned="completed"):
        self.consent, self.ran, self.out, self.turned, self.during = CameraConsent(local_turns=True, wait_s=.1), [], [], turned, None
        self.tools = {t.name: t for t in self.consent.gate([
            FunctionSchema(name=name, description="", properties={}, required=[], handler=self.handler(name))
            for name in ("inspect_camera", "turn_view", "find_and_point", "approach_object")])}

    def handler(self, name):
        async def run(params):
            self.ran.append((name, dict(params.arguments)))
            if name == "turn_view" and self.during:
                self.during()
            await params.result_callback({"status": self.turned if name == "turn_view" else "completed", "answer": "Mình quay rồi nè."})
        return run

    def hear(self, text):
        self.consent.open_turn()
        self.consent.observe(text, text + str(time.monotonic()))

    def call(self, name, **arguments):
        async def keep(value, **_):
            self.out.append(value)
        self.ran.clear()
        asyncio.run(self.tools[name].handler(types.SimpleNamespace(arguments=arguments, result_callback=keep, function_name=name, tool_call_id="c")))
        return self.ran


@pytest.mark.parametrize("said,side", [("sau lưng bạn ấy", "back"), ("ở sau lưng bạn đó", "back"), ("bên trái bạn nè", "left"), ("còn bên phải thì sao", "right"), ("phía sau bạn", "back")])
def test_where_to_look_turns_looks_and_answers_the_question(said, side):
    talk = Talk()
    talk.hear(COUNT)
    assert talk.call("inspect_camera") == [("inspect_camera", {})]
    talk.hear(said)
    assert talk.consent.expected(said) == ("inspect_camera", {})
    turn, look = talk.call("inspect_camera")
    assert turn == ("turn_view", {"side": side}) and look[0] == "inspect_camera" and look[1]["question"] == COUNT
    assert len(talk.out) == 2, "one result for each call of the model"
    talk.hear("bên phải bạn nữa")      # and once more: it is still open
    assert talk.consent.open_question == COUNT


def test_a_model_that_turns_is_told_to_look():
    talk = Talk()
    talk.hear(COUNT)
    talk.hear("sau lưng bạn ấy")
    assert talk.call("turn_view", side="left") == [] and "inspect_camera" in talk.out[-1]["guidance"] and "answer" not in talk.out[-1]


@pytest.mark.parametrize("between", ["tìm cái ghế đi", "đi tới cái bàn", "thôi khỏi", "vẫy tay chào rồi chỉ cái ghế đi"])
def test_a_new_order_ends_the_question(between):
    talk = Talk()
    talk.hear(COUNT)
    talk.hear(between)
    assert talk.consent.open_question is None and talk.consent.expected("sau lưng bạn ấy") != ("inspect_camera", {})


def test_a_minute_later_it_is_forgotten():
    talk = Talk()
    talk.hear(COUNT)
    talk.consent._open = COUNT, time.monotonic() - 61
    talk.hear("sau lưng bạn ấy")
    assert talk.consent.expected("sau lưng bạn ấy") is None


def test_without_a_question_or_with_an_order_to_turn_nothing_changes():
    talk = Talk()
    talk.hear("sau lưng bạn ấy")
    assert talk.consent.expected("sau lưng bạn ấy") is None
    talk.hear(COUNT)
    talk.hear("quay trái đi")
    assert talk.consent.expected("quay trái đi") is None and talk.call("turn_view", side="left") == [("turn_view", {"side": "left"})]


def test_a_search_that_failed_later_comes_first():
    talk = Talk()
    talk.hear(COUNT)
    talk.consent.note_lost("find_and_point", "cái ghế", ordered=True)
    assert talk.consent.expected("bên phải bạn đấy") == ("find_and_point", {"query": "cái ghế bên phải"})


def test_a_turn_that_fails_takes_no_picture():
    talk = Talk("failed")
    talk.hear(COUNT)
    talk.hear("sau lưng bạn ấy")
    assert [name for name, _ in talk.call("inspect_camera")] == ["turn_view"] and talk.out == [{"status": "failed", "answer": "Mình quay rồi nè."}]


def test_somebody_who_speaks_while_it_turns_is_not_photographed():
    talk = Talk()
    talk.hear(COUNT)
    talk.hear("sau lưng bạn ấy")
    talk.during = lambda: talk.hear("thôi dừng lại")
    assert [name for name, _ in talk.call("inspect_camera")] == ["turn_view"]
