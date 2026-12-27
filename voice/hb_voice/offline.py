"""What the robot does with a request for the Realtime model while that cannot be reached, see link.py.

The rules decide as before: this class only stands where the model stands, so its tools pass the same consent, and a stop is carried out
before it is asked. Two things are different because the words were read by the robot alone. It never guesses the thing of an order: one
of the things in the hall is taken, another name is asked back first. And talk goes to KB002 with the model on the robot.
"""

from __future__ import annotations

import asyncio
import json
import os

from loguru import logger

from . import inner_text, movement, sayings, talk_models
from .camera_consent import LOOK_TOOLS, TASK_TOOLS, counted, sequel, thing_for, thing_named
from .hearing import thing_heard

NOT_HEARD = inner_text.NOT_HEARD
LOOK_TOOL, STOP_TOOL, GESTURE_TOOL = "inspect_camera", "cancel_task", "perform_gesture"
PICTURE_S = 15.0
_LOOK = ("Bạn là Hạnh Phúc R1, robot hình người vui tính. Đây là hình từ mắt của bạn ngay lúc này. Trả lời câu hỏi bằng tiếng Việt, một hoặc "
         "hai câu ngắn, xưng {me}, gọi người hỏi là {you}. Chỉ nói điều thấy rõ trong hình, không nhắc tới ảnh, camera hay máy móc.")


def look_at(picture: str, question: str, me: str = "mình", you: str = "bạn", ask=None) -> str:
    """Qwen on the robot reads the picture. Blocking."""
    ask = ask or talk_models.qwen(os.environ.get("HB_QWEN_URL", "http://127.0.0.1:23482/v1/chat/completions"), PICTURE_S)
    return ask([{"role": "system", "content": _LOOK.format(me=me, you=you)}, {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": picture}}, {"type": "text", "text": question or "Bạn đang thấy gì?"}]}], max_tokens=120)


class OfflineAnswers:
    def __init__(self, service, wire, look=look_at) -> None:
        self._service, self._wire, self._look = service, wire, look

    async def __call__(self, request) -> dict:
        turn, order = self._wire.asked_by(request.event_id)
        if turn is not None and turn.listen_in:
            return {}  # only a stop counts there, and TurnWire has read the words already
        if request.result is not None:
            return {"say": await self._told(request)}
        out = await self._decide(turn, order, request.said) if request.said.strip() else {"say": NOT_HEARD}
        logger.info("The robot decides by itself: {}", out.get("call") or "an answer")
        return out

    # ------------------------------------------------------------------ what the person said
    async def _decide(self, turn, order, said: str) -> dict:
        wire, consent = self._wire, self._wire.consent
        if order is not None:
            return self._ordered(order[0], order[1], said)
        if consent is not None and (expected := consent.expected(said)):
            return self._ordered(*expected, said)
        if wire.is_stop(said) or movement.stops(said):  # nobody else can be asked whether something still moves
            return {"call": STOP_TOOL}
        if found := wire.order_in(said):
            return self._ordered(*found, said)
        if wire.needs_look(said):
            return self._ordered(LOOK_TOOL, {}, said)
        text, why = await wire.ask_alone(turn, said)
        if text:
            return {"say": text}
        logger.info("KB002 has no answer: {}", why)
        if why == "stop" and self._service.can_stop():
            return {"call": STOP_TOOL}
        if why in ("look", "describe", "count_clarify", "no_scene_vision"):
            return self._ordered(LOOK_TOOL, {}, said)
        return {"say": NOT_HEARD if why == "sounds like an order" else sayings.pick(sayings.NOT_DONE)}

    def _ordered(self, tool: str, arguments: dict | None, said: str) -> dict:
        if not self._service.has_function(tool):
            return {"say": sayings.pick(sayings.TROUBLE)}
        arguments = dict(arguments or {})
        if tool in LOOK_TOOLS:
            return {"call": tool, "args": arguments}
        if tool not in TASK_TOOLS:
            return {"call": tool, "args": arguments or (movement.order(said) or (tool, {}))[1]}
        if arguments.get("query"):
            return {"call": tool, "args": {"query": arguments["query"]}}
        first = sequel(said)
        words = first[0] if first else counted(said)
        named = thing_for(words, tool)
        thing = thing_named(words) or named and thing_heard(named)
        if thing:
            return {"call": tool, "args": {"query": named if named and thing_named(named) else thing}}
        consent = self._wire.consent
        if named and consent is not None:
            return {"say": consent.ask_back(tool, named)}
        return {"call": tool, "args": {"query": consent.topic if consent is not None and consent.topic else "nó"}}

    # ------------------------------------------------------------------ what a tool has told
    async def _told(self, request) -> str:
        told, call = _read(request.result), request.call or {}
        if call.get("name") == LOOK_TOOL and request.picture and told.get("ok") is not False:
            _, you, me = self._wire.person()
            try:
                text = await asyncio.to_thread(self._look, request.picture, request.said, me, you)
                if text and inner_text.leaked(text) is None:
                    return text
            except Exception as error:
                logger.warning("The picture was not read here: {!r}", error)
            return sayings.pick(sayings.TROUBLE)
        if answer := str(told.get("answer") or "").strip():
            return answer
        if call.get("name") == GESTURE_TOOL and told.get("status") == "accepted":
            return sayings.pick(sayings.WITH_GESTURE.get(_read(call.get("arguments")).get("gesture_id")) or sayings.HURRY)
        if call.get("name") == STOP_TOOL or told.get("status") == "declined":
            return sayings.pick(sayings.IDLE)
        return NOT_HEARD if told.get("ok") is False else ""


def _read(output: object) -> dict:
    """The result of a tool, which Pipecat encodes twice."""
    for _ in range(2):
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except ValueError:
                return {}
    return output if isinstance(output, dict) else {}
