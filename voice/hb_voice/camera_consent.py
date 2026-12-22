"""One spoken request unlocks one use of the camera.

The Realtime model decides when to call a tool, so noise, a refusal or an
unrelated sentence can still end in a capture that is uploaded to OpenAI. This
gate sits in front of every camera-backed tool, with or without the assistant
overlay, and reads what the person actually said in the current turn.

Nothing is captured before the model asks for it. An early capture on the words
alone would save time, but no word list knows every way to say no.

The rules are deliberately simple and fail closed: a phrase they do not know
makes the robot ask "do you want me to look?", and a plain "ừ" then unlocks it.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from collections.abc import Callable

from loguru import logger

LOOK_TOOLS = frozenset({"inspect_camera"})
TASK_TOOLS = frozenset({"find_and_point", "approach_object"})

GRANTED, NO_REQUEST, REFUSED, UNCLEAR = "granted", "no_request", "refused", "unclear"

# Object classifiers and holding verbs that make "đó/đấy/đây" point at a thing
# instead of ending a sentence ("bạn làm gì đấy?").
_THING = r"(?:cái|con|người|vật|đồ|quả|trái|bông|chiếc|quyển|cuốn|số|màu|chữ|hình|bạn|bên|đằng|chỗ|phía)"
_ASK = r"(?:gì|nào|mấy|ai|sao|không|chưa|phải|bao nhiêu)"
_VIEW = r"chụp|nhìn|xem|coi|dòm|ngó|ngắm|quay|ghi hình|bật|soi|quan sát|mô tả|miêu tả|theo dõi|tìm|chỉ|camera"
_ACT = (
    rf"(?:{_VIEW}|đọc|trông|ảnh|"
    r"đi|tới|đến|lại gần)"
)

_REFUSAL = re.compile(
    rf"\b(?:đừng|chớ|cấm|khỏi|ngừng|dừng|ngưng|tắt|hủy|huỷ|thôi|từ chối|phản đối)\b(?:\s+\w+){{0,3}}?\s+{_ACT}\b"
    r"|\b(?:đừng|chớ|cấm)(?:\s+(?:nhé|nha|nhá|mà|ạ))*\s*(?:[,.!?…]|$)"
    # "không cần chụp", "không cho quay", but not "không nhìn rõ" or "không biết ...".
    r"|\b(?:không|chẳng|chả|ko)\b(?!\s+(?:biết|hiểu))(?:\s+\w+){0,3}?\s+"
    rf"(?:{_VIEW})\b(?!\s+(?:rõ|ra|thấy))"
    rf"|\b{_ACT}\b[^,.!?…]*\b(?:không được|không cần|không nên|bị cấm)(?:\s+(?:đâu|nhé|nha|ạ))*\s*(?:[,.!…]|$)"
    r"|\b(?:đóng|che|cất|bịt|xóa|xoá)\b(?:\s+\w+){0,2}?\s+(?:camera|máy ảnh|ảnh|hình)\b"
    # "Chụp ảnh à? Không!", but not "Bạn thấy mình không?".
    r"|[,.!?…]\s*(?:không|thôi|bỏ|dẹp|khỏi)(?:\s+(?:đi|nhé|nha|ạ|mà|đâu|cần))*\s*[.!…]*$"
    # An unwilling verb rules the rest of its clause: "không đồng ý cho bạn chụp ảnh".
    r"|\b(?:không|chẳng|chả|ko|chưa)\s+(?:\w+\s+){0,2}?(?:muốn|đồng ý|cho|cho phép|cần|thích|nên|chịu|bằng lòng)\b"
    rf"[^,.!?…]*\b(?:{_VIEW}|đọc|trông|thấy|ảnh|hình)\b"
    r"|\b(?:sao|ai cho|ghét|sợ|ngại)\b(?:\s+\w+){0,4}?\s+(?:chụp|quay)\b"
)

# Parts of a sentence that never ask for a look: a forbidden act the list above does
# not know (up to "nữa" or the next comma), and a question about cameras or pictures as such.
_NOT_ASKED = re.compile(
    r"\b(?:đừng|chớ|cấm)\b(?:(?!\bnữa\b)[^,.!?…])*"
    r"|\b(?:camera|máy ảnh|chụp|chụp ảnh|chụp hình|quan sát|mô tả|miêu tả|ngắm|soi)\s+(?:(?:có\s+)?nghĩa\s+)?là\s+(?:cái\s+|việc\s+)?gì\b"
)

# A negation in a later clause, unless it only says why the person asks ("mình không biết").
_TAKEN_BACK = re.compile(
    r"\b(?:không|chẳng|chả|ko|chưa)\b(?!\s+(?:biết|hiểu|rõ|nhớ|nhìn|thấy|đọc|nhận ra|phải|đoán))"
    r"|\b(?:khỏi|đừng|chớ|cấm|dừng|ngừng|bỏ đi|dẹp|từ chối|miễn|đổi ý)\b"
    r"|^\s*(?:(?:à|mà|ừ|dạ|ờ|vậy)\s+)*thôi\b"  # but "một tấm thôi" means only one
)
# "Nhìn xuống bàn, có cái bút nào không?" only ends in a question tag.
_TAG = re.compile(r"\w+\s+\w+\s+(?:không|chưa)(?:\s+(?:nhỉ|ạ|vậy|thế|hả))*\s*$")
# "tìm hộp xanh, à không, hộp vàng" names another target; "không, cảm ơn" does not.
_CORRECTION = re.compile(r"^\s*(?:à|ấy|ơ|nhầm|ý)\s+không(?:\s+phải)?\s*$")
# Speech has no commas: "chụp ảnh à thôi khỏi".
_ECHO = re.compile(r"(?<=\w)\s+(à|hả|hử)\s+(?=(?:\w+\s+)?(?:không|thôi|khỏi|bỏ|dẹp|đừng)\b)")

_LOOK = re.compile(
    r"\b(?:nhìn|ngắm|quan sát|chụp|soi|mô tả|miêu tả)\b"
    r"|\b(?:bật|mở|dùng|qua|bằng)\s+(?:cái\s+)?camera\b"
    r"|\b(?:dòm|ngó)\b"
    r"|\bcoi\b(?!\s*(?:$|[,.!?…])|\s+(?:chừng|như|phim|tivi|ti vi|hoạt hình|youtube|video|ca nhạc|đá banh|bóng đá))"
    r"|\bxem\b(?!\s+(?:phim|tivi|ti vi|hoạt hình|youtube|video|ca nhạc|bóng đá))"
    rf"|\bthấy\b[^,.!?…]*\b(?:{_ASK}|đâu)\b"
    rf"|\bđây\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b{_THING}(?:\s+\w+){{0,2}}?\s+(?:này|kia|đó|đấy|đây)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b{_THING}(?:\s+\w+)?\s+(?:gì|nào|mấy)\s+(?:đây|này|kia|thế này|vậy)\b"
    rf"|\bai\s+(?:đây|kia)\b"
    rf"|\b(?:cầm|giơ|mặc|đội|đeo|đứng|ngồi)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\bai\b[^,.!?…]*\b(?:cầm|giơ|đứng|ngồi)\b"
    rf"|\b(?:trước mặt|xung quanh|trong phòng)\b[^,.!?…]*\b{_ASK}\b"
    r"|\b(?:mấy|bao nhiêu)\s+(?:ngón|người|bạn|cái|quả|con|đồ vật)\b"
    r"|(?<!thích )\bmàu gì\b"
    # "bức tranh này đẹp không", but not "chuyện này" or "lúc này".
    rf"|(?<!chuyện )(?<!hát )(?<!hôm )(?<!lúc )(?<!giờ )(?<!năm )\b(?:này|kia)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b(?:phía trước|phía sau|bên cạnh|trên bàn|trên tường|trên tay|dưới đất)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b(?:có|những)\s+(?:gì|ai)\b[^,.!?…]*\bđây\b"
    r"|\b(?:mình|con|em|bé|cháu|tớ)\s+(?:đang|là)\b[^,.!?…]*\bhay\b"
    r"|\btả\b[^,.!?…]*\b(?:này|đây|xung quanh)\b"
    r"|\btrông\s+(?:mình|tôi|con|em|bé|cháu|anh|chị|tớ|có)\b"
    r"|\bđọc\b[^,.!?…]*\b(?:này|đây|chữ|dòng|biển)\b"
)

_TASK = re.compile(
    r"\b(?:tìm|kiếm|chỉ|tiến|lại gần|tới gần|đến gần|ở đâu|đâu rồi|đâu nhỉ)\b"
    r"|\b(?:đi|chạy|bước|qua|sang|ra|lại|tới|đến)\s+(?:\w+\s+){0,2}?"
    r"(?:tới|đến|lại|ra|vào|sang|qua|về|chỗ|phía|bên|gần|cái|con|quả|người)\b"
)

# The activity and destination must both occur in the user's request.
_ACTION = {
    "approach_object": r"(?:đi|tiến|bước|chạy)(?:\s+(?:tới|đến|lại gần|về phía|qua chỗ|sang chỗ))|(?:đến|tới|lại) gần",
    "find_and_point": r"tìm(?:\s+kiếm)?|kiếm|chỉ(?:\s+(?:tay vào|cho mình|cho tôi|cho em))?",
}
_REQUEST_PREFIX = r"(?:(?:ơi|này|bạn|robot|ừ|dạ|vâng|hãy|xin|làm ơn|giúp mình|giúp tôi|mình muốn bạn)\s+)*"
_WITHDRAWAL = re.compile(
    r"\b(?:dừng lại|ngừng lại|khoan(?: đã)?|thôi đừng|hủy(?: đi)?|huỷ(?: đi)?|thôi khỏi)\b"
    r"|^(?:(?:à|ừ|dạ|vâng|ờ)\s+)*(?:dừng|ngừng|ngưng|thôi|bỏ đi|dẹp)(?:\s+(?:đi|nhé|nha|ạ))*[.!…]*$"
)

_YES = re.compile(
    r"^(?:dạ\s+|vâng\s+|à\s+)?(?:có|ừ|ừm|ừa|ờ|ok|okay|oke|vâng|dạ|được|đồng ý|rồi|nhất trí|đi)\b"
)
_NO = re.compile(r"\b(?:không|thôi|đừng|chưa|khỏi|đâu)\b")

_OFFER = re.compile(r"\b(?:nhìn|xem|chụp|camera)\b[^.!…]*\?")

_RESULTS = {
    NO_REQUEST: ("not_requested",
                 "Chưa nghe rõ người dùng nói gì nên chưa làm gì. Nói đúng một câu ngắn: "
                 "'Mình chưa nghe rõ, bạn nói lại giúp mình nhé.' Không nhắc tới ảnh hay camera."),
    REFUSED: ("declined",
              "Người dùng không muốn. Đáp lại một câu ngắn, vui vẻ rằng mình sẽ không làm, "
              "rồi trò chuyện tiếp. Không hỏi lại và không gọi lại công cụ."),
    UNCLEAR: ("needs_confirmation",
              "Chưa chắc người dùng muốn vậy. Nếu câu vừa rồi trả lời được mà không cần nhìn thì "
              "trả lời luôn. Nếu cần nhìn, hỏi đúng một câu: 'Bạn muốn mình nhìn thử không?' "
              "rồi chờ; không gọi lại công cụ trong lượt này."),
}


def _normalise(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").lower().split())


def is_refusal(text: str) -> bool:
    return bool(_REFUSAL.search(_normalise(text)))



def is_withdrawal(text: str) -> bool:
    return is_refusal(text) or bool(_WITHDRAWAL.search(_normalise(text)))


def matches_task(text: str, tool: str, query: str) -> bool:
    """Check the transcribed command against the requested physical action and object."""
    text = _normalise(text)
    if is_withdrawal(text) or tool not in _ACTION or not isinstance(query, str):
        return False
    target = re.findall(r"\w+", _normalise(query))
    if target and re.fullmatch(_THING, target[0]):
        target.pop(0)
    if not target or all(re.fullmatch(rf"(?:{_THING}|{_ASK}|này|kia|đó|đấy|đây|ấy)", word) for word in target):
        return False
    prefix = rf"{_REQUEST_PREFIX}(?:{_ACTION[tool]})\s+"
    match = re.match(prefix, text)
    if not match:
        return False
    spoken = re.split(r"[,.!?…]", text[match.end():], maxsplit=1)[0]
    tokens = re.findall(r"\w+", spoken)
    if tokens and re.fullmatch(_THING, tokens[0]):
        tokens.pop(0)
    # The model may omit a classifier, but must preserve target qualifiers.
    while tokens and tokens[-1] in {"đi", "nhé", "nha", "nhá", "ạ", "với", "thử", "được", "không"}:
        tokens.pop()
    for suffix in (["giúp", "mình"], ["giúp", "tôi"], ["giúp", "em"], ["cho", "mình"], ["cho", "tôi"], ["cho", "em"]):
        if tokens[-2:] == suffix:
            tokens = tokens[:-2]
            break
    return tokens == target

def _clauses(text: str) -> list[str]:
    return [c for c in re.split(r"[,.!?…]+", _NOT_ASKED.sub(" ", _ECHO.sub(r" \1, ", text))) if c.strip()]


def _taken_back(clauses: list[str]) -> bool:
    """Whether a negation cancels what was asked, however it is worded."""
    return any(
        _TAKEN_BACK.search(_TAG.sub("", clause)) and not (_CORRECTION.search(clause) and i + 1 < len(clauses))
        for i, clause in enumerate(clauses)
    )


def _asks(pattern: re.Pattern, text: str) -> bool:
    text = _normalise(text)
    if _REFUSAL.search(text):
        return False
    clauses = _clauses(text)
    asking = [i for i, clause in enumerate(clauses) if pattern.search(clause)]
    return bool(asking) and not _taken_back(clauses[asking[-1] + 1:])


def requests_look(text: str) -> bool:
    return _asks(_LOOK, text)


def requests_task(text: str) -> bool:
    return _asks(_TASK, text)


class CameraConsent:
    """Track the current user turn and spend its permission at most once."""

    def __init__(
        self,
        *,
        wait_s: float = 3.0,
        ttl_s: float = 60.0,
        on_grant: Callable[[], object] | None = None,
        on_stop: Callable[[], object] | None = None,
        local_turns: bool = False,
    ) -> None:
        self._wait_s = wait_s
        self._ttl_s = ttl_s
        self._on_grant = on_grant
        self._on_stop = on_stop
        self._local_turns = local_turns
        self._turn = 0
        self._text: str | None = None
        self._heard_at = 0.0
        self._used = False
        self._item: str | None = None
        self._old_items: list[str] = []
        self._reply: str | None = None  # what this turn may answer: "yes" or "any"
        self._next_reply: str | None = None
        self._cut: tuple[str, str] | None = None  # (an interrupted answer, the part of it that was heard)
        self._changed = asyncio.Event()

    @classmethod
    def for_controller(cls, controller, *, local_turns: bool = False) -> CameraConsent:
        return cls(
            on_grant=controller.hold_permit,
            on_stop=controller.stop_captures,
            local_turns=local_turns,
        )

    def attach(self, llm) -> None:
        """Listen to the Realtime service itself.

        Pipecat's user aggregator consumes transcription frames, so a processor
        placed before it never sees them.
        """
        llm.set_transcript_observer(self.observe)

        @llm.event_handler("on_conversation_item_created")
        async def on_conversation_item_created(service, item_id, item):
            if getattr(item, "role", None) == "user" and any(
                content.type == "input_audio" for content in (item.content or [])
            ):
                self.bind_item(item_id)

    def open_turn(self, *, merged: bool = False) -> None:
        """The person started speaking: nothing said before counts any more.

        merged: the same utterance goes on and will be transcribed again as a whole, so what
        it may answer stays.
        """
        self._turn += 1
        if self._item:
            self._old_items = [*self._old_items[-15:], self._item]
        self._item = None
        self._text = None
        self._used = False
        if not merged:
            self._reply, self._next_reply = self._next_reply, None
        self._wake()
        if self._on_stop:
            self._on_stop()

    def revoke(self) -> None:
        """The operator stopped this turn; it may not reach the camera any more."""
        self._used = True
        self._wake()
        if self._on_stop:
            self._on_stop()

    def bind_item(self, item_id: str | None) -> None:
        """Remember which audio item is this turn, so a late transcript is not mixed in."""
        if item_id and self._item is None and item_id not in self._old_items:
            self._item = item_id

    def observe(self, text: str, item_id: str | None = None) -> None:
        """Take one final transcript; partial text may still end in a refusal."""
        if not text.strip():
            return
        if item_id and item_id in self._old_items:
            logger.info("Camera consent ignored a transcript from an earlier turn")
            return
        if self._text is not None and item_id != self._item:
            self.open_turn()
        self._item = item_id or self._item
        self._text = _normalise(text)
        self._heard_at = time.monotonic()
        self._wake()

    def note_assistant(self, text: str) -> None:
        """An offer to look makes a bare "ừ" in the following turn a real answer."""
        if text.strip() and self._cut:
            whole, _ = self._cut
            said = " ".join(re.findall(r"\w+", text.lower()))
            if whole and said and (whole.startswith(said) or said.startswith(whole)):
                self._cut = None
                return  # Playback already decided what was heard; this callback may be late.
        if not _OFFER.search(_normalise(text)):
            return
        if self._text is None:  # the person already started the answering turn
            self._reply = self._reply or "yes"
        else:
            self._next_reply = self._next_reply or "yes"

    def cut_off(self, heard: str | None, whole: str = "") -> None:
        """The robot was interrupted: an offer that nobody heard cannot be accepted. None: it says the rest after all."""
        self._cut = None if heard is None else (" ".join(re.findall(r"\w+", whole.lower())), heard)
        if heard is not None:
            self._next_reply = "yes" if _OFFER.search(_normalise(heard)) else None

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def _judge(self, task: bool, tool: str, query: str) -> str:
        text = self._text or ""
        if is_refusal(text) or (self._local_turns and is_withdrawal(text)):
            return REFUSED
        if task and self._local_turns:
            return GRANTED if matches_task(text, tool, query) else UNCLEAR
        if (requests_task if task else requests_look)(text):
            return GRANTED
        if self._reply and _NO.search(text) and len(text.split()) <= 4:
            return REFUSED
        if _taken_back(_clauses(text)):
            return UNCLEAR
        if self._reply == "any" or (self._reply and _YES.search(text)):
            return GRANTED
        return UNCLEAR

    async def authorize(self, *, task: bool = False, tool: str = "", query: str = "") -> str:
        """Decide one tool call, waiting briefly for a transcript still in flight."""
        turn = self._turn
        deadline = time.monotonic() + self._wait_s
        while self._text is None and not self._used and turn == self._turn:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                break
        if (
            turn != self._turn
            or self._used
            or self._text is None
            or time.monotonic() - self._heard_at > self._ttl_s
        ):
            return NO_REQUEST
        verdict = self._judge(task, tool, query)
        if verdict == GRANTED:
            self._used = True
        return verdict

    def gate(self, tools: list) -> list:
        """Rebuild camera-backed tools so their handler runs only when authorized."""
        from pipecat.adapters.schemas.function_schema import FunctionSchema

        return [
            FunctionSchema(
                name=tool.name,
                description=tool.description,
                properties=tool.properties,
                required=tool.required,
                handler=self._gated(tool.handler, tool=tool.name),
            )
            if tool.name in LOOK_TOOLS | TASK_TOOLS and tool.handler is not None
            else tool
            for tool in tools
        ]

    def _gated(self, handler, *, tool: str):
        task = tool in TASK_TOOLS

        async def run(params) -> None:
            query = params.arguments.get("query", "") if task and self._local_turns else ""
            verdict = await self.authorize(task=task, tool=tool, query=query)
            if verdict != GRANTED:
                logger.info("Camera tool refused: {}", verdict)
                status, guidance = _RESULTS[verdict]
                if task and self._local_turns and verdict == UNCLEAR:
                    guidance = ("Chưa rõ người dùng muốn đi tới hay tìm và chỉ vật nào. "
                                "Hỏi lại thao tác và vật đích, rồi chờ. Không gọi công cụ trong lượt này.")
                # The overlay reads "answer", the base tool reads "guidance".
                await params.result_callback(
                    {"ok": False, "status": status, "guidance": guidance, "answer": guidance}
                )
                return
            if self._on_grant:  # before anything else can wait, such as the overlay's own gate
                self._on_grant()
            if task:
                deliver = params.result_callback

                async def result(value, **kwargs):
                    if isinstance(value, dict) and value.get("status") == "needs_clarification":
                        self._next_reply = "any"
                    await deliver(value, **kwargs)

                params.result_callback = result
            await handler(params)

        return run
