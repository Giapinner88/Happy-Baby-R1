"""KB002 answers a turn, or leaves it to the Realtime model (see turn_wire.py).

It answers all talk: by rules and approved facts, and where those are not enough with the model that talk_models.py
gives it, Qwen or OpenAI. Without that model it says a stock sentence.

The Realtime model writes down what was said and keeps the only path to the tools, with their consent and stop rules. So
it gets the turns that need the camera, the arms or the legs, a stop, somebody who is hurt, and the answer to its own question.
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from pathlib import Path

from loguru import logger

from . import talk_models
from .kb002 import knowledge as kb, router, v3
from .kb002.dispatch import Dispatcher
from .kb002.evidence import Ledger
from .tales import Tales

BUDGET_S = 6.0      # all model steps of one turn, then a stock sentence
CLOUD_TALK_S = 30.0  # a short reply this long after a question of the Realtime model is for that model
EVENTS = Path(__file__).resolve().parents[1] / "config/events"  # approved and running events are used, see docs/voice.md
PROMPT = EVENTS.parent / "prompt.txt"

FACTS = frozenset({"fact", "fact_selected"})
# Reasons of an answer that needs the tools, or that talks about them.
TOOLS = frozenset({"which", "count_clarify", "describe", "look", "look_offer", "front_gate", "past", "no_camera_capture",
                   "no_camera_obs", "no_scene_vision", "photo_cancelled", "gesture", "gesture_capability", "stop"})

_ORDER = re.compile(  # to the robot; one that is no order after all loses nothing by being handed over
    r"^(?:(?:robot|r1|bạn|em|cậu|này|ê|ơi|nào|hãy|giúp|cho|mình|con|cháu|nhờ|muốn|ra|thử|vậy|thế|thì|rồi|à|ừ|còn) )*"
    r"(?:đi|chạy|bước|lùi|tiến|quay|xoay|rẽ|theo(?! (?:bạn|cậu|robot|r1)\b(?! (?:kia|ấy|đó|này)\b))|ngồi|đứng|nằm|nhảy|múa|giơ|cúi|gật|lắc|ôm|bắt tay|cầm|nắm|lấy|mang|đưa|bê|mở|đóng|"
    r"bật|tắt|dẫn|dắt|tìm|kiếm|chỉ|tới|đến|lại|qua|sang|vẫy|chụp|quét|tránh|dọn|nhặt|đẩy|kéo)\b")
_TEACH = re.compile(r"\bchỉ((?: cho| giúp)?(?: (?:mình|em|tôi|con|cháu|tớ))? cách)\b", re.I)    # to explain, not to point
_NO_MORE = re.compile(r"^(?:robot ơi |bạn ơi |à |ừ )?(?:thôi|khỏi|khoan|ngưng|ngừng|dừng|đừng|stop)\b|\b(?:không|đừng|khỏi|thôi)\b.*\bnữa\b")
_STORY = re.compile(r"\b(?:kể|chuyện|truyện|bài thơ|đọc thơ|hát|bài hát|giải thích|hướng dẫn|dịch|tiếng (?:anh|nhật|trung|hàn|pháp|đức|nga|thái))\b")
_ASKS = re.compile(r"\b(?:tại sao|vì sao|sao lại|là gì|là ai|ai là|ở đâu|khi nào|bao giờ|bao nhiêu|mấy|như thế nào|thế nào|nào|gì|đúng không|phải không|có phải)\b|\bcó\b.+\bkhông$")
_EVENT = re.compile(r"\b(?:sự kiện|chương trình|tổ chức|khuyến mãi|giá vé|nhãn hàng)\b")     # not to be looked at
_BLIND = re.compile(r"\b(?:không|chưa)(?: thể| có thể)? (?:nhìn|thấy|xem)\b")  # the robot has a camera, so this is no answer
_ACT = (r"(?:chỉ|gật|lắc|vẫy|giơ|cúi|nhảy|múa|ôm|bắt tay|chụp|lưu|dẫn|đưa|đi|tới|đến|lại gần|quay|mang|lấy|cầm|tìm|xử lý|gọi|bật|tắt|mở|đóng|"
        r"đếm|ghi|thêm|bỏ|sửa|gửi|làm|giữ chỗ)")
# The model may not say that the robot did or will do something: small talk moves nothing.
_CLAIMS = re.compile(rf"\b(?:đã|vừa|sẽ|đang|để mình|để em)\b(?: \w+){{0,3}}? {_ACT}\b|\b(?:mình|em|r1) {_ACT}\b|\b{_ACT}\b(?: \w+){{0,5}} (?:rồi|ngay|liền|đây)\b")
_HARM = re.compile(r"\b(?:ngã|té|đau|máu|bị thương|cấp cứu|cứu|cháy|khói|ngất|điện giật|khó thở|bắt nạt|bị đánh|tự tử|thuốc|co giật|dị ứng)\b")


class HandOver(BaseException):
    """Not an answer for KB002. A BaseException, because the dispatcher turns every Exception into some sentence."""


class _Core(Dispatcher):
    active = False  # an approved event is running
    facts_only = None  # why everything but an event fact is handed over
    asked = None    # the question, until it was tried as talk
    tales = None    # prepared jokes and tales
    place = ""      # where the robot is; only given to the model when that is asked, or it creeps into every answer

    def __init__(self, *args, after_cloud, **kwargs):
        super().__init__(*args, **kwargs)
        self._after_cloud = after_cloud
        self.wiped = False
        hear = self.memory.hear

        def heard(text, version):
            found = hear(text, version)
            self.wiped |= found.clear_history or found.kind in ("forgot", "stopped", "new_person")
            return found
        self.memory.hear = heard

    async def _answer_v3(self, question, offer, reply, **kwargs):
        tale = self.tales.pick(question) if self.tales and v3.safety_hard_check(question) is None else None
        if tale is None:
            return await super()._answer_v3(question, offer, reply, **kwargs)
        reply.why = self.v3_state.last_speech_act = "story"
        return await self._rule(reply, tale)

    async def _say(self, reply, text, told=()):
        why = reply.why
        if self.facts_only and why not in FACTS:
            raise HandOver(self.facts_only)
        guessed = reply.trace.get("llm_calls", 0) > 0
        # "How heavy is an elephant?" and "how many weeks has a year?" are no sums.
        if (why == "math_unknown" or why == "number" and guessed) and self.asked is not None:
            return await self._as_talk(reply)
        if why in TOOLS or why.startswith("identity_") or (why == "correction_ack" and self._after_cloud()):
            raise HandOver(why)
        if why == "memory" and guessed and not self.memory.facts().get("name"):
            raise HandOver(why)     # "I will remember that", but nothing was understood
        if why in ("chat", "riddle") and guessed:
            words = router.normal(text)
            if _BLIND.search(words) or _CLAIMS.search(words):
                logger.info("KB002 drops an answer that claims an act")
                text = v3.safe_chat_fallback("chat", self.v3_state, turn=self.ledger.turn)
        return await super()._say(reply, text, told)

    async def _missing_fact(self, reply):
        """Without a running event "what is on here?" is talk; the setting in prompt.txt may answer it."""
        if self.active or self.asked is None:
            return await super()._missing_fact(reply)
        self.setting = self.place
        return await self._as_talk(reply)

    async def _as_talk(self, reply):
        question, self.asked = self.asked, None
        reply.why = "chat"
        return await self._answer_v3_chat(reply, question)

    async def _count(self, reply, *_, **__):
        raise HandOver("look")

    _describe = _count

    async def _answer_past_observation(self, reply, *_):
        raise HandOver("past look")

    def _tool(self, reply, source, name, *_, **__):
        raise HandOver(name)


def no_model(*_, **__):
    raise RuntimeError("no model")


def setting() -> str:
    """Where the robot is, from the prompt of the Realtime model, so that both know the same."""
    return next((part.strip() for part in PROMPT.read_text(encoding="utf-8").split("\n\n")
                 if part.startswith("Thông tin bối cảnh")), "") + (
        "\nBạn không có thông tin nào khác về sự kiện. Hỏi về khuyến mãi, quà, giá, giờ giấc hay sản phẩm thì nói chưa có "
        "thông tin đó và mời khách hỏi nhân viên. Không đoán.")


class LocalTalk:
    def __init__(self, llm=no_model, *, events: Path = EVENTS, budget_s: float = BUDGET_S, wall_clock=time.time) -> None:
        self._library = kb.Library(events=(events,))
        self._wall_clock = wall_clock
        ledger = Ledger("voice")
        self._knowledge = kb.Knowledge(self._library, ledger, wall_clock)
        self._said: list[str] = []
        self._cloud_asked = False   # the last answer was the Realtime model's and ended in a question
        self._cloud_last = False
        self._cloud_at = 0.0
        self._before = self._question = None

        async def speak(text):
            self._said.append(text)

        self._core = _Core(ledger, self._knowledge, look=None, models={}, speak=speak, tools=("cancel_task", "perform_gesture"),
                           v3_llm=llm, first_piece_s=budget_s, turn_budget_s=budget_s, confirm_s=15.0,
                           after_cloud=lambda: self._cloud_last)
        self._core.place = setting()
        try:
            self._core.tales = Tales()
        except (OSError, ValueError, KeyError, AttributeError) as error:   # the file is meant to be edited; the model tells one then
            logger.error("stories.json cannot be used: {!r}", error)

    def ready(self) -> None:
        """Somebody has spoken, the words come soon."""
        getattr(self._core.v3_llm, "ready", lambda: None)()

    @property
    def events(self) -> tuple[str, ...]:
        now = self._wall_clock()
        return tuple(e.id for e in self._library.events.values() if e.status == "approved" and e.starts <= now < e.ends)

    def _at_once(self, text: str) -> str | None:
        """Why this goes to the Realtime model without asking KB002, or None."""
        text = _TEACH.sub(r"dạy\1", text)
        said = router.normal(text)
        if v3.safety_hard_check(text) is not None:
            return None
        if router.stops(text):
            return "stop"
        group = router.route(text, router.State(), "hybrid").group
        # "Mình có 12 cái kẹo, cho bạn 5 cái, còn mấy cái?" is a sum.
        if group == "action" or group in ("look", "distance") and not _EVENT.search(said) and len(re.findall(r"\d+", said)) < 2:
            return group
        if v3.fast_social_act(text) == "farewell":      # "Thôi mình về đây, tạm biệt!"
            return None
        if _NO_MORE.search(said):
            return "stop"
        if _ORDER.search(said):
            return "action"
        if _HARM.search(said):
            return "harm"
        if (self._cloud_asked and time.monotonic() - self._cloud_at < CLOUD_TALK_S and len(said.split()) <= 6
                and not _ASKS.search(said) and not _STORY.search(said)):
            return "answer to a question"
        return None

    async def answer(self, text: str, over) -> tuple[str | None, str]:
        """(what to say or None, why). `over` is set once the person has really finished; nothing is remembered before."""
        core, self._said = self._core, []
        core.wiped = False
        self._question = text
        self._before = self._snapshot()
        why = self._at_once(text)
        running, said = self.events, router.normal(text)
        # "Gửi xe ở đâu?" sounds like a search, but the event may have the answer.
        core.facts_only = why if running and why in ("look", "action", "distance") and not _ORDER.search(said) else None
        if why is not None and core.facts_only is None:
            return None, why
        if running != self._knowledge.active_event_ids():
            self._knowledge.deactivate()
            self._knowledge.activate(running)
        core.active, core.asked = bool(running), text
        core.setting = core.place if _EVENT.search(said) else ""
        try:
            reply = await core.answer(text, over)
        except HandOver as reason:
            core._cut()
            return None, str(reason)
        if reply.end != "answered" or not self._said:
            return None, reply.end
        self._cloud_asked = self._cloud_last = False
        return " ".join(self._said), reply.why

    @property
    def wiped(self) -> bool:
        """The person asked to be forgotten: the server's conversation has to go as well."""
        return self._core.wiped

    def _snapshot(self):
        return copy.deepcopy((self._core.v3_state, self._core._turns)), self._cloud_asked, self._cloud_last

    def undo(self) -> None:
        """The person went on speaking before they heard the answer: the last question never came."""
        if self._before is not None:
            (self._core.v3_state, self._core._turns), self._cloud_asked, self._cloud_last = self._before
            self._before = self._question = None

    def heard(self, said: str, kept: str) -> None:
        """The answer `said` was cut off, `kept` is what was heard of it."""
        for _, turn in reversed(self._core._turns):
            if turn[-1]["role"] == "assistant" and turn[-1]["content"].endswith(said):
                turn[-1]["content"] = (turn[-1]["content"][:-len(said)] + kept).strip() or "..."
                return

    def note(self, question: str, answer: str) -> None:
        """What the Realtime model answered, so that KB002 knows what was talked about."""
        core = self._core
        if question != self._question:  # KB002 was not asked
            self._question, self._before = question, self._snapshot()
        if core.memory.rest(question) is not None:
            core.memory.hear(question, core.memory.version)
        if core.memory.stopped:
            return
        if core._turns and core._turns[-1][1][0].get("content") == question and len(core._turns[-1][1]) == 2:
            core._turns[-1][1][1]["content"] += " " + answer
        else:
            core._turns = [*core._turns, (frozenset(("local", "cloud")),
                           [{"role": "user", "content": question}, {"role": "assistant", "content": answer}])][-6:]
        self._cloud_at = time.monotonic()
        self._cloud_last, self._cloud_asked = True, answer.rstrip().endswith("?")


def from_env() -> LocalTalk | None:
    """HB_DIALOGUE=kb002 comes from assistant/config/model_routing.json; HB_DIALOGUE=openai in stack.env switches it off."""
    if os.environ.get("HB_DIALOGUE", "openai") != "kb002":
        return None
    try:
        talk = LocalTalk(talk_models.from_env())
    except Exception as error:  # a broken event file must not silence the robot
        logger.error("KB002 did not start, the Realtime model answers everything: {!r}", error)
        return None
    logger.info("KB002 answers with {}; running events: {}", os.environ.get("HB_MODEL_MODE", "openai_only"), list(talk.events) or "none")
    return talk
