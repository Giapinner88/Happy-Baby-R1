"""KB002 answers a turn on the robot, or leaves it to the Realtime model (see turn_wire.py).

It answers what rules or approved facts settle: greetings, danger, lost children, sums, the name of the person, event
facts. Everything else is handed over at once: whatever needs the camera, the arms or the legs, stories, questions about
the world, free small talk, and every case where KB002 is unsure.

Qwen can write small talk too (HB_KB002_QWEN=1), but not on the Orin NX: such an answer took 2.8 to 3.5 s there, and with
BUDGET_S none of five came in time, so each only delayed the Realtime model by 1.6 s.

The Realtime model keeps the only path to the tools, with their consent and stop rules.
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from loguru import logger

from .kb002 import knowledge as kb, router, v3
from .kb002.dispatch import Dispatcher
from .kb002.evidence import Ledger

BUDGET_S = 1.6      # all model steps of one turn; a slower answer is not worth waiting for
SLOW_TURNS = 2      # so many in a row without an answer in time ...
CLOUD_TALK_S = 30.0  # small talk goes on with the Realtime model this long after its last answer
REST_S = 60.0       # ... and only the rules are asked for this long
EVENTS = Path(__file__).resolve().parents[1] / "config/events"  # approved and running events are used, see docs/voice.md

# What KB002 may say itself, by the reason it gives for the answer.
RULED = frozenset({"lost_person", "unsafe_motion", "support_resolved", "refusal", "memory", "identity",
                   "sum", "number", "suppose"})
FACTS = frozenset({"fact", "fact_selected"})
TALK = frozenset({"chat", "riddle", "thanks", "correction_ack"})

_ORDER = re.compile(  # to the robot; one that is no order after all loses nothing by being handed over
    r"^(?:(?:robot|r1|bạn|em|cậu|này|ê|ơi|nào|hãy|giúp|cho|mình|con|cháu|nhờ|muốn|ra|thử|vậy|thế|thì|rồi|à|ừ|còn) )*"
    r"(?:đi|chạy|bước|lùi|tiến|quay|xoay|rẽ|theo|ngồi|đứng|nằm|nhảy|múa|giơ|cúi|gật|lắc|ôm|bắt tay|cầm|nắm|lấy|mang|đưa|bê|mở|đóng|"
    r"bật|tắt|dẫn|dắt|tìm|kiếm|chỉ|tới|đến|lại|qua|sang|vẫy|chụp|quét|tránh|dọn|nhặt|đẩy|kéo)\b")
_NO_MORE = re.compile(r"^(?:robot ơi |bạn ơi |à |ừ )?(?:thôi|khỏi|khoan|ngưng|ngừng|dừng|đừng|stop)\b|\b(?:không|đừng|khỏi|thôi)\b.*\bnữa\b")
_STORY = re.compile(r"\b(?:kể|chuyện|truyện|bài thơ|đọc thơ|hát|bài hát|giải thích|hướng dẫn|dịch|tiếng (?:anh|nhật|trung|hàn|pháp|đức|nga|thái))\b")
_ASKS = re.compile(r"\b(?:tại sao|vì sao|sao lại|là gì|là ai|ai là|ở đâu|khi nào|bao giờ|bao nhiêu|mấy|như thế nào|thế nào|nào|gì|đúng không|phải không|có phải)\b")
_ABOUT_US = re.compile(r"\b(?:bạn|robot|r1|mình|tớ|cậu|em|con|cháu|anh|chị|chúng ta)\b")
_ASKS_IF_KNOWN = re.compile(r"\b(?:bạn|robot|em|cậu|r1) (?:có )?biết\b|\bcho (?:mình|em|con|cháu|tớ|anh|chị|cô|chú|tôi) hỏi\b|\bđố (?:bạn|em|robot)\b")
_BLIND = re.compile(r"\b(?:không|chưa)(?: thể| có thể)? (?:nhìn|thấy|xem)\b")  # the robot has a camera, so this is no answer
_ACT = (r"(?:chỉ|gật|lắc|vẫy|giơ|cúi|nhảy|múa|ôm|bắt tay|chụp|lưu|dẫn|đưa|đi|tới|đến|lại gần|quay|mang|lấy|cầm|tìm|xử lý|gọi|bật|tắt|mở|đóng|"
        r"đếm|ghi|thêm|bỏ|sửa|gửi|làm|giữ chỗ)")
# Qwen may not say that the robot did or will do something: small talk moves nothing.
_CLAIMS = re.compile(rf"\b(?:đã|vừa|sẽ|đang|để mình|để em)\b(?: \w+){{0,3}}? {_ACT}\b|\b(?:mình|em|r1) {_ACT}\b|\b{_ACT}\b(?: \w+){{0,5}} (?:rồi|ngay|liền|đây)\b")
_HARM = re.compile(r"\b(?:ngã|té|đau|máu|bị thương|cấp cứu|cứu|cháy|khói|ngất|điện giật|khó thở|bắt nạt|bị đánh|tự tử|thuốc|co giật|dị ứng)\b")
_YES_NO = re.compile(r"^(?:dạ |à )?(?:có|không|ừ|ừm|ờ|ok|okay|vâng|dạ|được|đúng|phải|rồi|thôi|khỏi|muốn|thích)\b")


class HandOver(BaseException):
    """Not an answer for KB002. A BaseException, because the dispatcher turns every Exception into some sentence."""


class _Core(Dispatcher):
    active = False  # an approved event is running
    facts_only = None  # why everything but an event fact is handed over

    def __init__(self, *args, after_cloud, **kwargs):
        super().__init__(*args, **kwargs)
        self._after_cloud = after_cloud
        self.slow, self.resting_until, self.wiped = 0, 0.0, False
        hear = self.memory.hear

        def heard(text, version):
            found = hear(text, version)
            self.wiped |= found.clear_history or found.kind in ("forgot", "stopped", "new_person")
            return found
        self.memory.hear = heard

    async def _call_llm(self, reply, fn, *args, **kwargs):
        if self.v3_llm is no_model:
            raise HandOver("needs a model")
        if time.monotonic() < self.resting_until:
            raise HandOver("resting")
        try:
            out = await super()._call_llm(reply, fn, *args, **kwargs)
        except Exception as error:
            self.slow += 1
            if self.slow >= SLOW_TURNS:
                self.slow, self.resting_until = 0, time.monotonic() + REST_S
                logger.warning("KB002: Qwen did not answer in time, only rules for {:.0f}s", REST_S)
            raise HandOver(type(error).__name__) from None
        self.slow = 0
        return out

    async def _say(self, reply, text, told=()):
        why = reply.why
        if self.facts_only and why not in FACTS:
            raise HandOver(self.facts_only)
        guessed = reply.trace.get("llm_calls", 0) > 0  # Qwen chose the subject: good enough for talk, not for these
        allowed = (why in RULED and not guessed) or why in FACTS or (why in TALK and not self._after_cloud(why, guessed)) or (why == "fact_unknown" and self.active)
        if why in TALK and guessed:
            words = router.normal(text)
            if _BLIND.search(words) or _CLAIMS.search(words):
                raise HandOver("claims an act")
        if not allowed or (reply.trace.get("handler") == "memory_get" and not self.memory.facts().get("name")):
            raise HandOver(why)
        return await super()._say(reply, text, told)

    def _unsure(self, reply, reason):
        raise HandOver(f"unsure: {reason}")

    async def _count(self, reply, *_, **__):
        raise HandOver("look")

    _describe = _count

    async def _answer_past_observation(self, reply, *_):
        raise HandOver("past look")

    def _tool(self, reply, source, name, *_, **__):
        raise HandOver(name)


def no_model(*_, **__):
    """In place of Qwen: the core still takes the path for a model, and _call_llm hands over where it would ask it."""
    raise HandOver("needs a model")


def qwen(url: str, timeout_s: float = 3.0):
    def ask(messages, *, grammar=None, max_tokens=112):
        body = {"messages": messages, "temperature": 0, "seed": 42, "max_tokens": max_tokens, "cache_prompt": True}
        if grammar:
            body["grammar"] = grammar
        request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return json.load(response)["choices"][0]["message"]["content"].strip()
    return ask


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
                           after_cloud=self._belongs_to_cloud)

    @property
    def events(self) -> tuple[str, ...]:
        now = self._wall_clock()
        return tuple(e.id for e in self._library.events.values() if e.status == "approved" and e.starts <= now < e.ends)

    def _belongs_to_cloud(self, why: str, guessed: bool) -> bool:
        """Small talk that goes on after what the Realtime model has just said. Greetings and thanks need no context."""
        if why == "correction_ack":
            return self._cloud_last
        return self._cloud_last and (guessed or self._cloud_asked) and time.monotonic() - self._cloud_at < CLOUD_TALK_S

    def _at_once(self, text: str) -> str | None:
        """Why this goes to the Realtime model without asking KB002, or None."""
        said = router.normal(text)
        if v3.safety_hard_check(text) is not None:
            return None
        if router.stops(text):
            return "stop"
        group = router.route(text, router.State(), "hybrid").group
        if group in ("look", "action", "distance"):
            return group
        if _NO_MORE.search(said):
            return "stop"
        if _ORDER.search(said):
            return "action"
        if _HARM.search(said):
            return "harm"
        if self._cloud_asked and _YES_NO.search(said):
            return "answer to a question"
        if _STORY.search(said):
            return "story"
        return None

    @staticmethod
    def _about_the_world(text: str) -> bool:
        said = router.normal(text)
        return bool(_ASKS_IF_KNOWN.search(said) or (_ASKS.search(said) and not _ABOUT_US.search(said)))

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
        core.active = bool(running)
        try:
            reply = await core.answer(text, over)
        except HandOver as reason:
            core._cut()
            return None, str(reason)
        if reply.end != "answered" or not self._said:
            return None, reply.end
        if reply.owner == "local" and self._about_the_world(text):
            self.undo()
            return None, "world"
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
        talk = LocalTalk(qwen(os.environ.get("HB_QWEN_URL", "http://127.0.0.1:23482/v1/chat/completions"))
                         if os.environ.get("HB_KB002_QWEN") == "1" else no_model)
    except Exception as error:  # a broken event file must not silence the robot
        logger.error("KB002 did not start, the Realtime model answers everything: {!r}", error)
        return None
    logger.info("KB002 answers first; running events: {}", list(talk.events) or "none")
    return talk
