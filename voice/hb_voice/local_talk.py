"""KB002 answers a turn, or leaves it to the Realtime model (see turn_wire.py).

It answers all talk: by rules and approved facts, and where those are not enough with the model that talk_models.py
gives it, Qwen or OpenAI. Without that model it says a stock sentence.

The Realtime model writes down what was said and keeps the only path to the tools, with their consent and stop rules. So
it gets the turns that need the camera, the arms or the legs, a stop, somebody who is hurt, and the answer to its own question.
"""

from __future__ import annotations

import asyncio
import copy
import os
import re
import time
from pathlib import Path

from loguru import logger

from . import deeds, lines, movement, sayings, social_gesture, talk_models
from .camera_consent import _OFFER, about_bodies, agrees, clear_order, may_be_order, perhaps_to
from .kb002 import arithmetic, knowledge as kb, looking, numbers_vi, person_identity, router, stage2, v3
from .kb002.dispatch import Dispatcher
from .kb002.evidence import Ledger
from .tales import Tales

BUDGET_S = 6.0      # all model steps of one turn, then a stock sentence
GESTURE_TOOL = "perform_gesture"
LOOKUP_S = 1.4      # > manners.STILL_MAX_S (0.85 s) + camera/ONNX (~0.25 s); most passes while words arrive
GESTURE_S = 1.5     # for the model to say which gesture is meant
CLOUD_TALK_S = 30.0  # a short reply this long after a question of the Realtime model is for that model
EVENTS = Path(__file__).resolve().parents[1] / "config/events"  # approved and running events are used, see docs/voice.md
PROMPT = EVENTS.parent / "prompt.txt"

FACTS = frozenset({"fact", "fact_selected"})
# Reasons of an answer that needs the tools, or that talks about them.
TOOLS = frozenset({"which", "count_clarify", "describe", "look", "look_offer", "front_gate", "past", "no_camera_capture",
                   "no_camera_obs", "no_scene_vision", "photo_cancelled", "gesture", "gesture_capability", "stop"})

COUNTABLE = (None, "look", "answer to a question", "sounds like an order")  # of _at_once(): a count needs no tool then

_ORDER = re.compile(  # to the robot; one that is no order after all loses nothing by being handed over
    r"^(?:(?:robot|r1|bạn|em|cậu|này|ê|ơi|nào|hãy|giúp|cho|mình|con|cháu|nhờ|muốn|ra|thử|vậy|thế|thì|rồi|à|ừ|còn) )*"
    r"(?:đi|chạy|bước|lùi|tiến|quay|xoay|rẽ|theo(?! (?:bạn|cậu|robot|r1)\b(?! (?:kia|ấy|đó|này)\b))|ngồi|đứng|nằm|nhảy|múa|giơ|cúi|gật|lắc|ôm|bắt tay|cầm|nắm|lấy|mang|đưa|bê|mở|đóng|"
    r"bật|tắt|dẫn|dắt|tìm|kiếm|chỉ|tới|đến|lại|qua|sang|vẫy|chụp|quét|tránh|dọn|nhặt|đẩy|kéo)\b")
_ARMS = re.compile(r"\b(?:tay|tim|dáng|kiểu|quà|quyết tâm|cố lên|vẫy|nắm đấm|chào)\b")   # may be a gesture: worth asking the model
_REMARK = re.compile(r"\b(?:ai|vừa|đã|đang|hồi nãy|bảo|dặn|kể|đừng|khỏi|thích|đẹp|giỏi|sao|gì)\b|\b(?:à|hả|thế|vậy|rồi)$")   # about a gesture, not a wish for one
_GREET = re.compile(r"\bchào (?!(?:bạn|robot|r1|em|cậu)\b).*\b(?:đi|nào|cái|giúp|giùm)\b")    # "chào khách đi": to somebody else
_TEACH = re.compile(r"\bchỉ((?: cho| giúp)?(?: (?:mình|em|tôi|con|cháu|tớ))? cách)\b", re.I)    # to explain, not to point
# Also what takes back a wish of the talk: it only decides that the Realtime model answers, so it is broader than movement.stops.
_NO_MORE = re.compile(r"^(?:robot ơi |bạn ơi |à |ừ )?(?:thôi|khỏi|khoan|ngưng|ngừng|dừng|đừng|hủy|huỷ|stop)\b|\b(?:không|đừng|khỏi|thôi)\b.*\bnữa\b")
_STORY = re.compile(r"\b(?:kể|chuyện|truyện|bài thơ|đọc thơ|hát|bài hát|giải thích|hướng dẫn|dịch|tiếng (?:anh|nhật|trung|hàn|pháp|đức|nga|thái))\b")
_ASKS = re.compile(r"\b(?:tại sao|vì sao|sao lại|là gì|là ai|ai là|ở đâu|khi nào|bao giờ|bao nhiêu|mấy|như thế nào|thế nào|nào|gì|đúng không|phải không|có phải)\b|\bcó\b.+\bkhông$")
_EVENT = re.compile(r"\b(?:sự kiện|chương trình|tổ chức|khuyến mãi|giá vé|nhãn hàng)\b")     # not to be looked at
# What visitors ask about the place. "Tặng quà cho bé đi" and "Bạn tặng quà cho mình được không?" are for the arms.
_AT_EVENT = re.compile(r"\b(?:sự kiện|chương trình|tổ chức|khuyến mãi|giảm giá|giá vé|nhãn hàng|gian hàng|quà tặng|tặng quà|nhận quà|phát quà|"
                       r"check in|gửi xe|giữ xe|đậu xe|bãi xe|wifi|nhà vệ sinh)\b")
_IS_ASKED = re.compile(r"\bcó\b.+\bkhông(?: (?:ạ|bạn|nhỉ|thế|vậy|robot|ơi|em|hả|nè|nhé))*$|\b(?:ở đâu|chỗ nào|khi nào|bao giờ|mấy giờ|bao nhiêu|là gì|gì|ai|nào)\b")
_NOT_ASKED = re.compile(r"\b(?:mua|nên|tìm|dẫn|đưa)\b|\b(?:bạn|cậu|robot|r1) (?!ơi|cho)(?:\w+ )?(?:có(?! biết)|tặng|phát|chụp)\b")
_OWNER = re.compile(r"\b(?:robot|bạn|em robot|chú robot)(?: \w+){0,2} (?:của|thuộc)(?: \w+){0,2} (?:ai|nào|gì)\b")
# About the family and things of the person, so it is in the talk and not before the camera.
_TOLD = re.compile(r"\b(?:mình|em|con|cháu|tôi|tớ|anh|chị) (?:có|được) (?:mấy|bao nhiêu) (?:(?:đứa|người|bạn) )?"
                   r"(?:(?:bé|nhóc|cháu|em|anh|chị|con)(?= (?:trai|gái|nhỏ|em|nhỉ|rồi|vậy|thế|ạ|hả|bạn|không|nhớ)\b|$)|.*\bnhớ\b)"
                   r"|\b(?:mình|em|con|cháu|tôi|tớ|anh|chị) (?:vừa |đã |mới )?(?:kể|nói|bảo)\b.*\bnhớ\b|\bnhớ\b.*\b(?:mình|em|con|cháu|tôi|tớ|anh|chị) (?:vừa |đã |mới )?(?:kể|nói|bảo)\b")
_SEEN = re.compile(r"\b(?:thấy|nhìn|đếm|giơ|cầm|trước|trên|dưới|trong|bên|cạnh|sau lưng|quanh|gần|phía|chỗ|đây|kia|tay|đang)\b")
_SHOWN = re.compile(r"\b(?:giơ|thấy|nhìn|hay)\b")   # numbers beside these are guesses about what is there
_RIDDLE = re.compile(r"\b(?:ra|cho|đọc|đố|nghĩ|kể|thêm)\b.*\bcâu đố\b|\bcâu đố\b.*\b(?:đi|nữa|nhé|nha)$")
_BLIND = re.compile(r"\b(?:không|chưa)(?: thể| có thể)? (?:nhìn|thấy|xem)\b|\bkhông có (?:hình ảnh|ảnh(?! hưởng)|camera)\b")  # the robot has a camera, so this is no answer
_ACT = (r"(?:chỉ|gật|lắc|vẫy|giơ|cúi|nhảy|múa|ôm|bắt tay|chụp|lưu|dẫn|đưa|đi|tới|đến|lại gần|quay|mang|lấy|cầm|tìm|xử lý|gọi|bật|tắt|mở|đóng|"
        r"đếm|ghi|thêm|bỏ|sửa|gửi|làm|giữ chỗ)")
# The model may not say that the robot did or will do something: small talk moves nothing.
_CLAIMS = re.compile(rf"\b(?:đã|vừa|sẽ|đang|để mình|để em)\b(?: \w+){{0,3}}? {_ACT}\b|\b(?:mình|em|r1) {_ACT}\b|\b{_ACT}\b(?: \w+){{0,5}} (?:rồi|ngay|liền|đây)\b")
_HARM = re.compile(r"\b(?:ngã|té|đau|máu|bị thương|cấp cứu|cứu|cháy|khói|ngất|điện giật|khó thở|bắt nạt|bị đánh|tự tử|thuốc|co giật|dị ứng)\b")

VARIED = "Đừng mở đầu giống những câu trả lời vừa rồi của bạn."


def about_event(said: str) -> bool:
    return bool(_AT_EVENT.search(said) and _IS_ASKED.search(said) and not _NOT_ASKED.search(said) and not _ORDER.search(said))


def about_person(said: str) -> bool:
    return bool(_TOLD.search(said) and not _SEEN.search(said) and not _ORDER.search(said))


def is_sum(text: str) -> bool:
    """Its own numbers are enough: "2 mét bằng bao nhiêu xăng ti mét?" is not to be measured."""
    if not re.search(r"\b(?:bằng|đổi|là|ra)\b", router.normal(text)):
        return False
    result = stage2.solve_math_v4(text)[0] or arithmetic.solve(text)
    return result is not None and result.missing is None and result.value is not None


class HandOver(BaseException):
    """Not an answer for KB002. A BaseException, because the dispatcher turns every Exception into some sentence."""

    call = None     # (tool, arguments), when KB002 has understood which gesture is wanted


class _Core(Dispatcher):
    active = False  # an approved event is running
    facts_only = None  # why everything but an event fact is handed over
    asked = None    # the question, until it was tried as talk
    tales = None    # prepared jokes and tales
    ahead = False   # the words are not certain yet, see LocalTalk.prepare
    ready = None    # (text) -> the text as it is said, when only the end of the turn is missing, see TurnWire._sound_ahead
    watch = None    # (step) when a model is asked, (step, ms, the models) when it has answered, see TurnWire._model_step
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

    def _needs_model(self):
        """A model is only asked about words that are certain."""
        if self.ahead:
            raise HandOver("a model")

    def _ask_ahead(self, question):
        self._needs_model()
        super()._ask_ahead(question)

    async def _call_llm(self, reply, fn, *args, step="llm", **kwargs):
        self._needs_model()
        watch, models = self.watch or (lambda *_: None), []
        if self.v3_llm is not no_model:
            watch(step)
        token, began = talk_models.answered.set(models), time.monotonic()
        try:
            answer = await super()._call_llm(reply, fn, *args, step=step, **kwargs)
        except Exception:
            watch(step, (time.monotonic() - began) * 1000, [*models, "failed"])
            raise
        finally:
            talk_models.answered.reset(token)
        watch(step, (time.monotonic() - began) * 1000, models)
        return answer

    async def _answer_v3(self, question, offer, reply, **kwargs):
        safe = v3.safety_hard_check(question) is None
        if safe and (unit := self.shown(question)):
            reply.trace.update({"llm_calls": 0, "llm_attempts": 0, "llm_timeouts": 0, "handler": "shown"})
            self.v3_state.last_speech_act = "count_now"
            return await self._count(reply, unit, router.normal(question))
        tale = self.tales.pick(question) if self.tales and safe else None
        said = router.normal(question)
        if tale is None and safe and (owner := _OWNER.search(said)) and not self.active:
            reply.why = self.v3_state.last_speech_act = "identity"
            return await self._rule(reply, v3.safe_chat_fallback("robot_identity", self.v3_state, question=question))
        if tale is None and safe and (about_event(said) or owner):
            reply.why = "fact"
            reply.trace.update({"llm_calls": 0, "llm_attempts": 0, "llm_timeouts": 0})
            self._turn_deadline = asyncio.get_running_loop().time() + self.turn_budget_s
            v3.update_honorific(self.v3_state, question)
            if not self.active:
                return await self._missing_fact(reply)
            before = next((m["content"] for m in reversed(self.history) if m["role"] == "user"), "")
            running = self.knowledge.active_event_ids()
            if len(running) == 1:       # or "Có quà tặng gì không?" is taken for small talk, not for a question about this event
                self.v3_state.active_event_id = next(iter(running))
            return await self._answer_v3_event(reply, question, before, running)
        if tale is None:
            return await super()._answer_v3(question, offer, reply, **kwargs)
        reply.why = self.v3_state.last_speech_act = "story"
        return await self._rule(reply, tale)

    async def _say(self, reply, text, told=()):
        why = reply.why
        if self.facts_only and why not in FACTS:
            raise HandOver(self.facts_only)
        guessed = reply.trace.get("llm_calls", 0) > 0
        if why == "look" and told:
            return await self._tell(reply, text, told)    # it has looked itself
        if why in TOOLS and self._is_told():
            return await self._as_talk(reply)
        # "How heavy is an elephant?" and "how many weeks has a year?" are no sums.
        if (why == "math_unknown" or why == "number" and guessed) and self.asked is not None:
            return await self._as_talk(reply)
        if why in TOOLS or why.startswith("identity_") and self.person_store is None or (why == "correction_ack" and self._after_cloud()):
            raise HandOver(why)
        if why == "memory" and guessed and not self.memory.facts().get("name"):
            raise HandOver(why)     # "I will remember that", but nothing was understood
        if why in ("chat", "riddle") and guessed:
            words = router.normal(text)
            if _BLIND.search(words) or _CLAIMS.search(words) or deeds.denies(text):
                logger.info("KB002 drops an answer that claims an act")
                if _BLIND.search(words):
                    text = v3.safe_chat_fallback("chat", self.v3_state, reason="vision_blind_claim", turn=self.ledger.turn)
                elif deeds.denies(text):
                    return await self._tell(reply, sayings.pick(sayings.CAN), told)
                else:
                    text = v3.safe_chat_fallback("chat", self.v3_state, reason="unexecuted_action_promise", turn=self.ledger.turn)
        return await self._tell(reply, text, told)

    async def _tell(self, reply, text, told):
        return await super()._say(reply, self.sound_ahead(text) if not reply.said else text, told)

    def sound_ahead(self, text):
        return text if self.ready is None else self.ready(text)

    def _greet_unknown(self, question):
        return v3.safe_chat_fallback("greet", self.v3_state, turn=self.ledger.turn, question=question)

    def _has_chat_llm(self) -> bool:
        return self.v3_llm is not None and self.v3_llm is not no_model

    def _chat_messages(self, question, **kwargs):
        """What the body can do, for whichever model talks: on 2026-12-24 one said "mình không thể đi đâu vì mình là robot"."""
        first, *rest = super()._chat_messages(question, **kwargs)
        return [{**first, "content": f"{first['content']}\n{VARIED}\n{deeds.ABILITIES}\n{lines.style()}".rstrip()}, *rest]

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

    def _is_told(self):
        return self.asked is not None and (about_person(router.normal(self.asked)) or about_bodies(self.asked))

    def shown(self, text):
        """What these words want to have looked at, when the robot can judge that itself: "ngón", "số" or None."""
        text = looking.fingers_meant(text)
        said = router.normal(text)
        if self.look is None or about_person(said) or about_bodies(text):
            return None
        asked = self._counts(said)
        state = self.v3_state
        again = None if asked else v3.resolve_observation_query(text, state.last_count_unit, state.last_speech_act)  # "còn bây giờ?"
        unit = asked.unit if asked and asked.when == "now" else again["unit"] if again and again["op"] == "now" else None
        return unit if unit in self.look.UNITS else None

    async def _count(self, reply, unit, said=""):
        if self._is_told():
            return await self._as_talk(reply)
        if self.look is None or unit not in self.look.UNITS:
            raise HandOver("look")
        return await super()._count(reply, unit, said)

    async def _describe(self, reply, *_):
        if self._is_told():
            return await self._as_talk(reply)
        raise HandOver("look")

    async def _answer_past_observation(self, reply, *_):
        if self._is_told():
            return await self._as_talk(reply)
        raise HandOver("past look")

    def _tool(self, reply, source, name, arguments=None, *_, **__):
        over = HandOver(name)
        if name == GESTURE_TOOL and arguments:
            over.call = name, dict(arguments)
        raise over


def no_model(*_, **__):
    raise RuntimeError("no model")


def setting() -> str:
    """Where the robot is, from the prompt of the Realtime model, so that both know the same."""
    return next((part.strip() for part in PROMPT.read_text(encoding="utf-8").split("\n\n")
                 if part.startswith("Thông tin bối cảnh")), "") + (
        "\nBạn không có thông tin nào khác về sự kiện. Hỏi về khuyến mãi, quà, giá, giờ giấc hay sản phẩm thì nói chưa có "
        "thông tin đó và mời khách hỏi nhân viên. Không đoán.")


def _moves(text: str) -> bool:
    """A greeting with an order for the body behind it."""
    rest = re.split(r"[,.!;:]\s*", text.strip(), maxsplit=1)[-1]
    return any(movement.turn_side(part) or movement.walk_order(part) or movement.cannot(part) or perhaps_to(part) or clear_order(part)
               for part in (text, rest))


class LocalTalk:
    named: tuple[str, ...] = ()  # things that the tools were asked for lately
    _faces = None
    call = None  # (tool, arguments) of the last turn that was handed over, when it is known beyond doubt

    def __init__(self, llm=no_model, *, events: Path = EVENTS, budget_s: float = BUDGET_S, wall_clock=time.time) -> None:
        self._library = kb.Library(events=(events,))
        self._wall_clock = wall_clock
        ledger = Ledger("voice")
        self._knowledge = kb.Knowledge(self._library, ledger, wall_clock)
        self._said: list[str] = []
        self._cloud_asked = False   # the last answer was the Realtime model's and ended in a question
        self._cloud_last = False
        self._cloud_at = 0.0
        self._offered_look_at = 0.0
        self._before = self._question = None

        async def speak(text):
            self._said.append(text)

        self._core = _Core(ledger, self._knowledge, look=None, models={}, speak=speak, tools=("cancel_task", "perform_gesture"),
                           v3_llm=llm, first_piece_s=budget_s, turn_budget_s=budget_s, look_s=budget_s, confirm_s=15.0,
                           after_cloud=lambda: self._cloud_last)
        self._core.place = setting()
        try:
            self._core.tales = Tales()
        except (OSError, ValueError, KeyError, AttributeError) as error:   # the file is meant to be edited; the model tells one then
            logger.error("stories.json cannot be used: {!r}", error)

    def ready(self) -> None:
        """Somebody has spoken, the words come soon."""
        getattr(self._core.v3_llm, "ready", lambda: None)()

    def _set_cloud(self, there) -> None:
        if hasattr(self._core.v3_llm, "cloud_there"):
            self._core.v3_llm.cloud_there = there
    cloud_there = property(None, _set_cloud)  # () -> whether a model outside the robot can be reached

    @property
    def events(self) -> tuple[str, ...]:
        now = self._wall_clock()
        return tuple(e.id for e in self._library.events.values() if e.status == "approved" and e.starts <= now < e.ends)

    def order(self, text: str) -> str | None:
        """The tool that these words order beyond doubt, if they are left to the tools at all."""
        return clear_order(text) if self._at_once(text) == "action" else None

    @staticmethod
    def gesture(text: str) -> tuple[str, dict] | None:
        """The gesture that these words ask for beyond doubt. The Realtime model guessed it anew from the sound and sometimes only talked."""
        gesture_id = None if clear_order(text) else v3.fast_gesture_id(text)
        return (GESTURE_TOOL, {"gesture_id": gesture_id}) if gesture_id else None

    def quick_gesture(self, text: str, *, social: bool = True) -> tuple[str, tuple[str, ...], tuple[str, ...] | None] | None:
        """(gesture_id, one of these to say with it, one of these when it cannot run) by rule alone. No sentences: the words also need an answer, the gesture goes beside it.
        social: a greeting and kind words count as well, not only a request for a gesture."""
        if v3.safety_hard_check(text) is not None or _HARM.search(router.normal(text)):
            return None
        core = self._core
        if core._may_ask_face(text) or core.v3_state.pending_enrollment and person_identity.introduces(text):
            return None     # no arm in the picture that comes next
        if call := self.gesture(text):
            gesture_id, alone, instead = call[1]["gesture_id"], True, None
            said = sayings.WITH_GESTURE[gesture_id]
        elif social and self._at_once(text) in (None, "answer to a question", "sounds like an order") and (found := social_gesture.read(text)):
            gesture_id, alone = found
            said = instead = sayings.GREETING[social_gesture.greets(text)]
            if gesture_id != "wave":
                said, instead = sayings.WITH_GESTURE[gesture_id], sayings.INSTEAD[gesture_id]
            if alone and gesture_id == "wave" and self._may_know(text):
                alone = False   # KB002 answers, perhaps with a name
            if not alone and _moves(text):
                return None     # "Chào bạn, quay sang trái đi": the arm stays down while it turns or walks
        else:
            return None
        return gesture_id, said if alone else (), instead

    def did(self, gesture_id: str) -> None:
        """This gesture ran without KB002: "làm lại đi" means it."""
        self._core.v3_state.last_action = {"kind": "gesture", "id": gesture_id}

    @property
    def look(self):
        """LocalLook, or None: then every picture goes to the model."""
        return self._core.look

    @look.setter
    def look(self, look) -> None:
        self._core.look = look

    @property
    def faces(self):
        """faces.Faces, or None: then nobody is known again."""
        return self._faces

    @faces.setter
    def faces(self, faces) -> None:
        core, self._faces = self._core, faces
        core.face_capture, core.person_store = (faces.capture, faces.store) if faces else (None, None)
        core.body_memory = getattr(faces, "body_memory", None) if faces else None
        core.face_lookup_timeout_s = LOOKUP_S

    def _may_know(self, text: str) -> bool:
        store = self._core.person_store
        return store is not None and v3.fast_social_act(text) == "greet" and self._at_once(text) is None and store.has_active_profiles()

    def _about_face(self, text: str) -> bool:
        """To be remembered or known again, or the answer to the robot's question about that."""
        core = self._core
        if core.person_store is None:
            return False
        intent, told = person_identity.classify_identity_intent(text)
        if intent or core._may_ask_face(text):
            return True
        pending = core.v3_state.pending_enrollment
        return pending is not None and bool(told.get("name") or person_identity.is_confirm_yes(text, pending["name"]) or person_identity.is_confirm_no(text)
                                            or pending["step"] == "await_name" and len(text.split()) <= 4)

    def only_talk(self, text: str) -> bool:
        """"Alo, nghe rõ không?" wants an answer. The Realtime model has waved a second time to it (2026-12-24). So do
        "bạn tên gì?", "bạn làm được gì?", and face recognition questions/greetings (only KB002 reads people.json)."""
        return (
            v3.fast_social_act(text) == "check_in"
            or v3.asks_about_robot(text) is not None
            or self._about_face(text)
            or self._may_know(text)
            or self._core.shown(text) is not None and self._at_once(text) in COUNTABLE
        )

    def needs_look(self, text: str) -> bool:
        """Only a picture answers it."""
        return self._at_once(text) == "look"

    def is_talk(self, text: str) -> bool:
        """KB002 answers it itself, without the tools."""
        return self._at_once(text) is None

    def note_person(self, match) -> None:
        """Sync a person recognised by inspect_camera into KB002 session state."""
        self._core.sync_external_person(match)

    def note_person_absent(self, sample, match) -> None:
        """Notify KB002 when inspect_camera saw nobody or a different stranger."""
        self._core.note_person_not_seen(sample, match)

    def note_utterance(self, text: str) -> None:
        """Update session honorific as soon as the user's words are known, even for tool orders."""
        if text:
            v3.update_honorific(self._core.v3_state, text)

    def current_person(self) -> tuple[str | None, str, str]:
        """Return (linked_call_name, call_user, robot_self) for Realtime vision addressing."""
        self._core._expire_stale_person(touch=False)
        st = self._core.v3_state
        linked = st.person_link["call_name"] if st.person_link else None
        return linked, st.call_user(), st.robot_self()

    def thinks(self, text: str, step: str = "") -> str | None:
        """The kind of a sentence that fills the time until a model has its answer to these words ("maths" or "talk"), None for no sentence.
        `step`: what KB002 asks its model. Only what is not small: "ừ" and "mệt quá" would get a longer sentence than they are."""
        said, why = router.normal(text), self._at_once(text)
        if (why not in (None, "answer to a question") and not self._core.facts_only or step == "v3_gesture"
                or v3.safety_hard_check(text) is not None or _HARM.search(said) or v3.fast_social_act(text)
                or v3.asks_about_robot(text) is not None or self._about_face(text)
                or person_identity.classify_identity_intent(text)[0] is not None
                or re.search(r"\bgiới thiệu\b.*\b(?:bản thân|về (?:bạn|mình|robot|r1))\b", said)):
            return None
        numbers = len(numbers_vi.find(text))
        if step == "solve_math" or numbers > 1 and router.route(text, router.State(), "hybrid").group in ("number", "look", "distance"):
            return "maths"
        # Extended pure greetings ("Xin chào robot nhé", "Xin chào bạn robot ơi") never need a thinking filler.
        if (re.match(r"^(?:(?:ồ|ờ|ơ|ừ|à|ô|ê|này|ơi|dạ) )*(?:xin chào|chào|hello|hi)\b", said)
                and not _ASKS.search(said) and not _STORY.search(said) and not about_event(said)
                and numbers == 0 and len(said.split()) <= 7):
            return None
        return "talk" if _ASKS.search(said) or _STORY.search(said) or len(said.split()) > 3 else None

    def _at_once(self, text: str) -> str | None:
        """Why this goes to the Realtime model without asking KB002, or None."""
        text = _TEACH.sub(r"dạy\1", looking.fingers_meant(text))
        said = router.normal(text)
        if v3.safety_hard_check(text) is not None:
            return None
        if router.stops(text):
            return "stop"
        if self._about_face(text) and not _HARM.search(said):
            return None
        if v3.asks_about_robot(text):
            return None
        said = re.sub(r"\b(?:cứu (?:hỏa|hoả)|chữa cháy)\b", "đỏ", said)   # an extinguisher is a thing, no call for help
        if clear_order(text) and not _HARM.search(said):
            return "action"
        group = router.route(text, router.State(), "hybrid").group
        if not _NO_MORE.search(said) and (about_event(said) or about_person(said) or _OWNER.search(said) or _RIDDLE.search(said) and not re.search(r"\b(?:rồi|và|xong)\b", said)
                                          or group == "distance" and is_sum(text)):
            return "harm" if _HARM.search(said) else None
        # "Mình có mười hai cái kẹo, cho bạn 5 cái, còn mấy cái?" is a sum, "mình đang giơ 2 ngón hay 3 ngón?" is not.
        told = max(len(re.findall(r"\d+", said)), len(numbers_vi.find(text)))
        if group == "action" or group in ("look", "distance") and not _EVENT.search(said) and (told < 2 or _SHOWN.search(said)):
            return group
        if v3.fast_social_act(text) == "farewell":      # "Thôi mình về đây, tạm biệt!"
            return None
        if _NO_MORE.search(said):
            return "stop"
        if _ORDER.search(said):
            return "action"
        if _HARM.search(said):
            return "harm"
        if (self._offered_look_at and time.monotonic() - self._offered_look_at < CLOUD_TALK_S
                and agrees(text) and not _ASKS.search(said) and not _STORY.search(said)):
            return "look"
        if (self._cloud_asked and time.monotonic() - self._cloud_at < CLOUD_TALK_S and len(said.split()) <= 6
                and not _ASKS.search(said) and not _STORY.search(said)):
            return "answer to a question"
        if not _STORY.search(said) and may_be_order(text, self.named):
            return "sounds like an order"  # the Realtime model heard the voice, KB002 only sees the words
        return None

    async def prepare(self, text: str, over) -> tuple[str | None, str]:
        """Like answer(), with words that the server has not confirmed: `over` is set once it has. Asks no model; "a model": answer() has to."""
        return await self.answer(text, over, ahead=True)

    async def answer_alone(self, text: str, over) -> tuple[str | None, str]:
        """Like answer(), when there is no Realtime model that could take what is left to it: only orders, looks and stops are handed back."""
        return await self.answer(text, over, alone=True)

    async def answer(self, text: str, over, *, ahead: bool = False, alone: bool = False) -> tuple[str | None, str]:
        """(what to say or None, why). `over` is set once the person has really finished; nothing is remembered before."""
        text = looking.fingers_meant(text)
        core, self._said, self.call = self._core, [], None
        core.wiped, core.ahead, core.enrolled, core.met = False, ahead, None, None
        self._question = text
        self._before = self._snapshot()
        why = self._at_once(text)
        if alone and why in ("answer to a question", "harm"):
            why = None
        if not ahead:
            self._offered_look_at = 0.0
        if why in COUNTABLE and core.shown(text):
            why = None
        running, said = self.events, router.normal(text)
        # "Gửi xe ở đâu?" sounds like a search, but the event may have the answer.
        core.facts_only = why if running and why in ("look", "action", "distance") and not _ORDER.search(said) else None
        if ahead and (why is not None and core.facts_only is None or _GREET.search(said)):
            return None, "a model"  # perhaps a gesture in other words
        if why is not None and core.facts_only is None:
            core.v3_state.pending_enrollment = None  # a later "ừ" is not for that question any more
            self._known(await self._which_gesture(text) if why in ("action", "look", "sounds like an order") and _ARMS.search(said) else None)
            return None, why
        if why is None and _GREET.search(said) and not self._about_face(text) and (call := await self._which_gesture(text)):
            self._known(call)
            return None, "gesture"
        if running != self._knowledge.active_event_ids():
            self._knowledge.deactivate()
            self._knowledge.activate(running)
        core.active, core.asked = bool(running), text
        core.setting = core.place if _EVENT.search(said) or about_event(said) else ""
        try:
            reply = await core.answer(text, over)
        except HandOver as reason:
            core._cut()
            self._known(reason.call)
            return None, str(reason)
        if reply.end != "answered" or not self._said:
            return None, reply.end
        self._cloud_asked = self._cloud_last = False
        answer_text = " ".join(self._said)
        if not ahead and _OFFER.search(lines.back(answer_text).lower()):
            self._offered_look_at = time.monotonic()
        return answer_text, reply.why

    async def _which_gesture(self, text: str) -> tuple[str, dict] | None:
        """In whatever words: the rules first, then the model of KB002. None: no gesture, or not certain; the Realtime model decides then."""
        call = self.gesture(text)
        if self._core.ahead:
            return call
        if call or clear_order(text) or self._core.v3_llm is no_model or _REMARK.search(router.normal(text)):
            return call
        try:
            picked = await asyncio.wait_for(asyncio.to_thread(v3.resolve_gesture_v3, text, self._core.v3_llm), GESTURE_S)
        except Exception as error:      # also too slow
            logger.info("KB002 does not know which gesture: {!r}", error)
            return None
        return (GESTURE_TOOL, {"gesture_id": picked}) if picked else None

    def _known(self, call: tuple[str, dict] | None) -> None:
        self.call = call
        if call:    # for "làm lại đi"
            self._core.v3_state.last_action = {"kind": "gesture", "id": call[1]["gesture_id"]}

    @property
    def wiped(self) -> bool:
        """The person asked to be forgotten: the server's conversation has to go as well."""
        return self._core.wiped

    @property
    def watch(self):
        return self._core.watch

    @watch.setter
    def watch(self, told) -> None:
        self._core.watch = told

    @property
    def sound_ahead(self):
        return self._core.ready

    @sound_ahead.setter
    def sound_ahead(self, ready) -> None:
        self._core.ready = ready

    def _snapshot(self):
        core = self._core
        return copy.deepcopy((core.v3_state, core._turns, core._unit, core._offer, core._unseen)), self._cloud_asked, self._cloud_last, self._offered_look_at

    def undo(self) -> None:
        """The person went on speaking before they heard the answer: the last question never came."""
        if self._before is not None:
            core = self._core
            (core.v3_state, core._turns, core._unit, core._offer, core._unseen), self._cloud_asked, self._cloud_last, self._offered_look_at = self._before
            self._before = self._question = None
            if pending := core.v3_state.pending_enrollment:
                pending["turn"] = core.ledger.turn  # the question of the robot is the last thing that was said again
            if core.enrolled:   # "ừ ... à thôi": nobody has heard that the face is kept, and it is not
                if core.body_memory is not None:
                    core.body_memory.forget(core.enrolled)
                core.person_store.delete_profile(core.enrolled, verified=True)
                core.enrolled = None
            elif core.met:      # the greeting was not heard, and the next one still says that it was a long time
                core.person_store.set_met(*core.met)
            core.met = None

    def unanswered(self, question: str) -> None:
        """The person spoke on before there was an answer: what comes next may belong to this."""
        self._core._turns = [*self._core._turns, (frozenset(("local", "cloud")), [
            {"role": "user", "content": question}, {"role": "assistant", "content": "..."}])][-6:]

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
            core.v3_state.pending_enrollment, core.enrolled, core.met = None, None, None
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
    """HB_DIALOGUE is tro_chuyen in giong_noi.conf; openai switches KB002 off."""
    if os.environ.get("HB_DIALOGUE", "openai") != "kb002":
        return None
    try:
        talk = LocalTalk(talk_models.from_env())
    except Exception as error:  # a broken event file must not silence the robot
        logger.error("KB002 did not start, the Realtime model answers everything: {!r}", error)
        return None
    logger.info("KB002 answers with {}; running events: {}", os.environ.get("HB_MODEL_MODE", "openai_only"), list(talk.events) or "none")
    return talk
