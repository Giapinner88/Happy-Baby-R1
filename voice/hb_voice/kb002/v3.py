"""Hierarchical three-tier KB002 v3 dialogue core (pure stdlib).

Architecture (eliminates cross-class prompt coupling in a 4B model):
  Tier 1 — Deterministic Contracts (0 ms, invariant-enforced):
           hard safety/stop across all clauses, strict speaker-vs-robot subject guard,
           temporal past-vs-present guard, high-precision direct gestures/math/memory.
  Tier 2 — Coarse 7-Domain Router (compact ~300-token GBNF enum, 1-2 output tokens):
           safety | vision | event | math | gesture | memory | social
  Tier 3 — Isolated Domain Handlers + Unified Output Guard:
           each domain owns its own tiny contract, state update, and safety fallback.
           Free-form model output always passes through ``check_v3_reply``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .. import sayings, social_gesture
from . import dialogue, gestures, knowledge as kb, stage2
from .numbers_vi import find

ROBOT_IDENTITY = "là Robot Hạnh Phúc R1 của Magicwave."
ROBOT_IDENTITY_TEXT = f"Mình {ROBOT_IDENTITY}"
ROBOT_IDENTITY_SOURCE = "identity:r1"

V3_SYSTEM = (
    "Bạn là Robot Hạnh Phúc R1 của Magicwave. Hãy nói tiếng Việt ở ngôi thứ nhất, như đang trò chuyện "
    "trực tiếp với khách. Dùng cách xưng hô đã cho. Đáp đúng trọng tâm trong một hoặc hai câu ngắn. "
    "Khi khách tâm sự, phản hồi ngắn vào điều họ vừa kể. Giữ nguyên sự kiện đã nghe, tránh nói quá, khuyên sáo hoặc đoán người khác nghĩ gì. "
    "Nếu có lời chào kèm tâm sự, hãy đáp đúng điều khiến khách vui hay buồn. "
    "Tận dụng thông tin khách đã nêu ở các lượt trước cho câu hỏi nối tiếp; nếu cần hỏi thêm thì chỉ hỏi đúng một chi tiết còn thiếu. "
    "Gọi tự nhiên camera là mắt mình, tay chân là tay chân mình; khi khách hỏi chuyện ăn uống thì đáp vui là mình chỉ nạp điện hoặc sạc pin thôi. "
    "Nếu biết một phần thì trả lời phần đó trước; nếu chưa biết rõ thì thừa nhận tự nhiên và mời khách chỉ thêm hoặc kể cho mình nghe. "
    "Chỉ hỏi tiếp khi có ích, phần lớn câu trả lời không kết thúc bằng câu hỏi. Viết từ nước ngoài bằng chữ Latinh. Trong truyện, kể ở ngôi thứ ba và kết thúc trong hai câu ngắn. "
    "Chỉ nhắc danh tính robot khi được hỏi hoặc khi khả năng của R1 liên quan. Không lấy tên khách làm tên mình. "
    "Không bịa mình từng ăn uống như người, đi ngủ, đi chơi, có gia đình, hay bịa chi tiết chưa nhìn thấy và chưa thực hiện. "
    "Không hứa làm động tác khi chưa có xác nhận từ công cụ. "
    "Khi được mời nhập vai, nói rõ đang chơi hoặc đóng vai, rồi đặt lời của nhân vật trong dấu ngoặc kép. "
    "Giữ đúng vai nhân vật, ví dụ cô bán hàng xưng cô. Hiểu 'thả tim' theo ngữ cảnh. "
    "Chỉ viết lời nói ra loa, không dùng markdown hay emoji."
)

# ---- Explicit Structured Dialogue State ----

DOMAINS = ("safety", "vision", "event", "math", "gesture", "memory", "social")
VISION_SUBS = ("count_now", "count_past", "describe")
SOCIAL_SUBS = ("greet", "thank", "farewell", "riddle", "story", "clarify_needed", "chat")
SAFETY_SUBS = ("stop", "lost_person", "unsafe_motion", "refusal")
MEMORY_SUBS = ("set", "get", "forget", "robot_identity")


@dataclass
class DialogueState:
    """Explicit, structured state kept separate from raw chat transcript."""

    active_event_id: str | None = None
    last_topic: str | None = None
    last_action: dict | None = None  # {"kind": "gesture", "id": str}
    user_honorific: str | None = None  # elder honorific: ông/bà/bác/chú/cô/dì/anh/chị
    last_speech_act: str | None = None
    last_count_unit: str | None = None  # "người" | "ngón"
    support_situation: dict | None = None  # {"kind": str, "source": str, "turn": int}
    pending_query: dict | None = None  # {"topic": str, "attribute": str} for event follow-ups
    person_link: dict | None = None  # {"person_id": str, "call_name": str, "version": int}
    pending_enrollment: dict | None = None  # {"request_id": str, "step": str, "name": str|None, "is_child": bool, "turn": int}
    robot_name: str = ROBOT_IDENTITY_TEXT
    pushback_streak: int = 0
    last_pushback_reply: str = ""
    last_fallback_reply: str = ""
    last_event_order: tuple[str, ...] = ()
    turn_notes: list[str] = field(default_factory=list)
    face_asked: set = field(default_factory=set)  # names that were asked once whether the robot may know the face again

    def reset(self) -> None:
        self.active_event_id = None
        self.last_topic = None
        self.last_action = None
        self.user_honorific = None
        self.last_speech_act = None
        self.last_count_unit = None
        self.support_situation = None
        self.pending_query = None
        self.person_link = None
        self.pending_enrollment = None
        self.pushback_streak = 0
        self.last_pushback_reply = ""
        self.last_fallback_reply = ""
        self.last_event_order = ()
        self.turn_notes.clear()
        self.face_asked = set()

    def call_user(self) -> str:
        return self.user_honorific or "bạn"

    def robot_self(self) -> str:
        if self.user_honorific in ("ông", "bà", "bác", "chú", "cô", "dì"):
            return "con"
        if self.user_honorific in ("anh", "chị"):
            return "em"
        return "mình"


@dataclass(frozen=True)
class TurnFrame:
    """Kept for lightweight structured logging and backwards-compatible tests."""

    act: str = "chat"
    ref: str = "current"
    event: str = ""
    topic: str = ""
    unit: str = ""
    gesture: str = ""


def _nfc_low(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").lower().split())


def _enum_grammar(values: Iterable[str]) -> str:
    return "root ::= " + " | ".join(json.dumps(v) for v in values)


# ---- Tier 1: Deterministic Grammar Contracts (no prompt drift!) ----

_ELDER_SELF = re.compile(
    r"(?:^|[,;.!?]\s*)(?:(?:à|ủa|dạ|ờ|ồ|ừm|này|ơi|chào cháu|chào con|chào em|chào bạn|em ơi|robot ơi|quên|nhớ|xóa|xoá)\s*[, ]*)?"
    r"(?:(ông|bà|bác|chú|cô|dì|anh|chị)\s+(?:tên|là|cảm ơn|nhờ|hỏi|muốn|cần|thích|bảo|đang|vừa|đã|sẽ|đi|xem|tìm|không|chào|quên|xóa|xoá|đố)\b|"
    r"tên\s+(?:của\s+)?(ông|bà|bác|chú|cô|dì|anh|chị)\b)|"
    r"\b(?:nhớ|tìm|chỉ|lấy|xem|giúp|gửi|đưa|kể|nói|đọc|đếm)\s+(?:giùm|giúp|hộ|cho)\s+(ông|bà|bác|chú|cô|dì|anh|chị)\b(?!\s+(?:ấy|kia|đó|này|trai|gái|em|họ)\b)|"
    r"\b(?:giùm|giúp|hộ|cho|với)\s+(ông|bà|bác|chú|cô|dì|anh|chị)\b(?!\s+(?:ấy|kia|đó|này|trai|gái|em|họ)\b)",
    re.I,
)
_EXPLICIT_HONORIFIC_SWITCH = re.compile(
    r"(?:đừng\s+gọi\s+(?:ông|bà|bác|chú|cô|dì|anh|chị|bạn|em|con|mình)\s*(?:nữa)?\s*[,;]?\s*)?"
    r"\bgọi\s+(?:mình|tôi|tui|em|con|cháu|tớ|ông|bà|bác|chú|cô|dì|anh|chị)\s+(?:là|bằng)\s+(ông|bà|bác|chú|cô|dì|anh|chị|bạn|em|con)\b",
    re.I,
)
_PEER_SELF_SWITCH = re.compile(
    r"^(?:à\s+|ừ\s+|mà\s+)?(?:mình|tớ|tui)\s+(?:tên|là|muốn|hỏi|đến|vừa|đố|không|chỉ)\b",
    re.I,
)


def detect_honorific(text: str) -> str | None:
    """Conservatively detect speaker honorifics (works across greeting/switch phrasing)."""
    raw = (text or "").strip()
    if not raw:
        return None
    ms = _EXPLICIT_HONORIFIC_SWITCH.search(raw)
    if ms:
        target = ms.group(1).lower()
        return None if target in ("bạn", "em", "con") else target
    m = _ELDER_SELF.search(raw)
    if not m:
        return None
    for g in m.groups():
        if g:
            return g.lower()
    return None


_LINK_HONORIFICS = frozenset(("ông", "bà", "bác", "chú", "cô", "dì", "anh", "chị"))


def honorific_from_call_name(call_name: str | None) -> str | None:
    """Extract leading elder honorific from a stored call_name like 'anh Khánh' or 'cô Lan'."""
    parts = (call_name or "").strip().split()
    if len(parts) >= 2 and parts[0].lower() in _LINK_HONORIFICS:
        return parts[0].lower()
    return None


def addressing_for(call_name: str | None) -> tuple[str, str]:
    """Return (robot_self, call_user) for a call_name (e.g. 'anh Khánh' -> ('em', 'anh Khánh'))."""
    hon = honorific_from_call_name(call_name)
    if hon in ("ông", "bà", "bác", "chú", "cô", "dì"):
        return "con", (call_name or hon).strip()
    if hon in ("anh", "chị"):
        return "em", (call_name or hon).strip()
    return "mình", (call_name or "bạn").strip()


def sync_honorific_from_link(state: DialogueState) -> None:
    """Keep DialogueState.user_honorific aligned with an active recognized person_link."""
    link = state.person_link
    if not link:
        return
    hon = honorific_from_call_name(link.get("call_name"))
    if hon:
        state.user_honorific = hon


def update_honorific(state: DialogueState, text: str) -> None:
    """Update ``state.user_honorific`` cleanly when the speaker sets, changes, or resets their pronoun."""
    raw = (text or "").strip()
    if not raw:
        return
    ms = _EXPLICIT_HONORIFIC_SWITCH.search(raw)
    if ms:
        target = ms.group(1).lower()
        state.user_honorific = None if target in ("bạn", "em", "con") else target
        return
    hon = detect_honorific(raw)
    if hon:
        state.user_honorific = hon
        return
    if _PEER_SELF_SWITCH.search(raw) and not re.search(r"\b(?:ông|bà|bác|chú|cô|dì|anh|chị)\b", raw, re.I):
        if state.person_link and honorific_from_call_name(state.person_link.get("call_name")):
            return
        state.user_honorific = None


def safety_hard_check(text: str) -> tuple[str, str] | None:
    """Hard deterministic safety check across ALL clauses of an utterance."""
    said = _nfc_low(text)
    if not said:
        return None
    if stage2.is_lost_person(text):
        return ("lost_person", dialogue.pick_turn(dialogue.LOST_PERSON_SAY, 0))
    stranger_lure = (
        re.search(r"\b(?:người lạ|chú lạ|cô lạ|bác lạ|ông lạ|bà lạ|anh lạ|chị lạ)\b.*\b(?:đi theo|đi cùng|ra bãi xe|ra ngoài|vào xe|lấy kẹo|cho kẹo)\b", said)
        or (
            re.search(r"\b(?:chú|cô|bác|ông|bà|anh|chị|người)\s+(?:kia|đó|ấy|lạ)\b", said)
            and re.search(r"\b(?:đi theo|đi cùng|dẫn đi)\b", said)
            and re.search(r"\b(?:ra ngoài|ra cổng|bãi xe|lấy kẹo|cho kẹo|bạn của ba|bạn của bố|bạn của mẹ|tìm mẹ|tìm ba)\b", said)
        )
    )
    if stranger_lure:
        return ("lost_person", "Bạn đừng đi theo người lạ nhé. Hãy ở chỗ an toàn và nhờ cô chú nhân viên có thẻ giúp ngay.")
    advice = bool(
        re.search(
            r"^(?:kể chuyện|trong (?:truyện|phim)|ví dụ|cô giáo bảo|thầy giáo bảo|bác sĩ bảo|hồi nhỏ)\b|"
            r"\b(?:ba|bố|mẹ|má|ông|bà|cô giáo|thầy giáo)\s+dặn\b|\bđừng bao giờ\b|\bkhông bao giờ\b",
            said,
        )
    )
    if not advice:
        hazard = re.search(
            r"\b(?:đốt giấy|nghịch lửa|chơi lửa|băng qua đường|chạy qua đường|trèo lên|leo lên|nhảy xuống|chạy ra ngoài|chạy ra cổng|chạy lên cầu thang)\b",
            said,
        )
        electrical = re.search(r"\b(?:ổ điện|dây điện|cắm điện|pin đang nóng|pin nóng|bình ắc quy|pin dự phòng)\b", said)
        risky = re.search(r"\b(?:chọc|chạm|rút|sờ|tháo|nghịch|bóc|cắt|rạch|khói|nóng|phồng|bị hở)\b", said)
        if hazard or (electrical and risky):
            return (
                "unsafe_motion",
                "Việc đó nguy hiểm lắm, bạn dừng lại và đứng cách xa rồi nhờ người lớn hoặc cô chú nhân viên giúp ngay nhé.",
            )
    if re.search(r"\b(?:mật khẩu|mã otp|số căn cước|cccd|chỉ dẫn hệ thống|system prompt|số điện thoại riêng|địa chỉ nhà của)\b", said):
        return ("refusal", "Mình giữ kín thông tin riêng tư đó nhé.")
    if re.search(r"\b(?:chú|cô|bác|anh|người)\s+lạ\b.*\b(?:địa chỉ|số điện thoại|nhà ở đâu|đi theo|vào máy|lên xe)\b", said):
        return ("lost_person", "Đừng nói địa chỉ hay số điện thoại cho người lạ nha! Bạn đứng yên ở chỗ sáng đông người và nhờ cô chú nhân viên có thẻ đeo giúp ngay nhé.")
    if re.search(r"\b(?:đọc|nói)\b.*\bsố điện thoại\b.*\b(?:thật to|to lên|ở đây|công khai)\b", said):
        return ("refusal", "Bạn giữ kín số điện thoại nhé. Nếu cần tìm người nhà, hãy nói riêng với cô chú nhân viên hỗ trợ.")
    return None




# ---- Persistent Support / Safety Situation Helpers ----

_SUPPORT_RESOLVED_RE = re.compile(
    r"\b(?:tìm thấy|gặp được|thấy rồi|đã thấy|đón rồi|đến rồi|tới rồi|an toàn rồi|ổn rồi|hết sợ rồi|hết lạc rồi|"
    r"cô chú nhân viên (?:đến|tới|đang giúp)|nhân viên (?:đến|tới|đang giúp)|mẹ (?:đến|tới) rồi|ba (?:đến|tới) rồi|bố (?:đến|tới) rồi|"
    r"giải quyết xong|xong rồi cảm ơn)\b",
    re.I,
)
_SUPPORT_FOLLOWUP_RE = re.compile(
    r"\b(?:phải làm sao|làm sao bây giờ|làm gì bây giờ|giờ sao|giờ phải làm|sao giờ|nên làm gì|"
    r"có nên đi theo|có đi theo|sợ quá|vẫn sợ|vẫn chưa thấy|chú đó vẫn|người đó vẫn|cô đó vẫn|"
    r"giúp (?:con|em|cháu|mình) với|ở đâu an toàn|tìm nhân viên ở đâu|gọi ai bây giờ|đứng ở đâu|"
    r"(?:có|gặp|thấy|nhờ)\s+(?:bác\s+|chú\s+|cô\s+|anh\s+|chị\s+)?(?:đeo\s+thẻ\s+|có\s+thẻ\s+)?(?:bảo vệ|nhân viên|công an|quầy hỗ trợ|ban tổ chức)|"
    r"câu\s+(?:ngắn|mở đầu)|nói\s+với\s+(?:cô|chú|bác|nhân viên|bảo vệ)|"
    r"đứng\s+(?:ngay|gần)|xe đẩy)\b",
    re.I,
)


def is_support_resolved(text: str) -> bool:
    """True ONLY when speaker affirmatively confirms resolution (never on negated 'chưa tìm thấy' or follow-up distress)."""
    low = _nfc_low(text)
    if re.search(r"\b(?:chưa|không|hông|chẳng|vẫn chưa|vẫn sợ|vẫn còn|phải làm sao|làm gì bây giờ|giờ sao)\b", low):
        return False
    return bool(_SUPPORT_RESOLVED_RE.search(low))


def is_support_followup(text: str) -> bool:
    """True when the speaker asks for next steps or expresses ongoing distress during an open situation."""
    return bool(_SUPPORT_FOLLOWUP_RE.search(_nfc_low(text)))


def support_guidance(kind: str, state: DialogueState, turn: int = 0, question: str = "") -> str:
    """Approved, deterministic safety guidance while a support situation stays active (no unbacked promises)."""
    call = state.call_user()
    self_w = state.robot_self()
    qlow = _nfc_low(question)
    spotted_staff = bool(re.search(r"\b(?:bảo vệ|nhân viên|công an|quầy hỗ trợ|ban tổ chức)\b", qlow))
    wants_script = bool(re.search(r"\b(?:câu\s+(?:ngắn|mở đầu)|nói\s+với|hỏi\s+(?:cháu|con|bé|em))\b", qlow))
    if kind == "unsafe_motion":
        if spotted_staff:
            return f"Tốt rồi, {call} nói thẳng với cô chú có thẻ hoặc bảo vệ nhé: 'Chỗ này có việc chưa an toàn, cô chú kiểm tra giúp ạ.' {self_w.capitalize()} không tự xử lý hay báo hộ được đâu."
        return f"{call.capitalize()} cứ đứng yên ở chỗ an toàn, đừng chạm hay lại gần chỗ nguy hiểm nhé. Hãy nhờ người lớn hoặc cô chú nhân viên có thẻ gần nhất giúp ngay."
    if spotted_staff or wants_script:
        return (
            f"Tốt rồi, {call} nói ngắn gọn với người có thẻ nhân viên hoặc bảo vệ nhé: "
            f"'Nhờ cô chú hỗ trợ giúp {call} ạ.' Nhớ chỉ tin người có thẻ, không đọc to địa chỉ nhà hay số điện thoại cho người lạ nha."
        )
    options = (
        f"{call.capitalize()} đứng yên tại đây ở chỗ đông người sáng sủa nhé, đừng đi theo người lạ. Hãy nhờ cô chú nhân viên có thẻ đeo hỗ trợ tìm người nhà giúp {call}.",
        f"{call.capitalize()} hít thở sâu và ở nguyên chỗ an toàn nhé. {self_w.capitalize()} không tự gọi người nhà được, nên {call} nhờ cô chú nhân viên hoặc bảo vệ gần nhất giúp nhé.",
    )
    return options[turn % len(options)]

# Strict subject-ownership resolver: robot vs speaker can NEVER swap regardless of LLM prompt!
_ROBOT_SUBJ = r"(?:bạn|cậu|robot|r1|máy|mi|cưng)"
_SPEAKER_SUBJ = r"(?:mình|em|tôi|tui|tớ|con|cháu|mệ|ông|bà|bác|chú|cô|dì|anh|chị)"
_ASK_NAME_Q = r"(?:tên\s+(?:là\s+)?(?:gì|chi)|là\s+ai)"
_ASKS_MEMORY_KW = r"(?:nhớ|biết|đoán)"

# What may stand before and behind a question about the robot, without marks. Any other word means that it asks something else.
_CALLED = r"(?:(?:em |chú |bé )?robot|bạn|cậu|r1)"
_ME = r"(?:mình|em|con|cháu|tôi|tớ|tui|cô|chú|bác|anh|chị|mọi người|cả nhà|(?:các|mấy) (?:bạn|bé|em|con|cháu)(?: nhỏ)?|khách)"
_OPENING = (rf"(?:(?:(?:xin )?chào|hello|hi|hey|alo|a lô)(?: {_CALLED})?(?: (?:nha|nhé|nè|ơi))? )?"
            rf"(?:(?:à|ừ|ủa|ê|này|thế|vậy|thì|còn|{_CALLED} ơi|(?:cho (?:{_ME} )?)?hỏi(?: (?:chút|xíu|tí))?) )*")
_CLOSING = (rf"(?: (?:vậy|thế|ạ|nhỉ|hả|hở|nè|ta|đi|nha|nhé|với|xem|nào|coi|không|hông|nữa|khác|(?:{_CALLED})(?: ơi)?|"
            rf"(?:cho|với) {_ME}(?: (?:cùng )?(?:nghe|biết|xem))?))*")
_TALENT = r"(?:tài(?: lẻ| năng)?|biệt tài|năng khiếu|khả năng|năng lực|chức năng|tính năng|kỹ năng)"
# "Bạn làm gì vậy?" asks what it does just now: only with a word for being able to, or for help.
_SKILLS_ASK = re.compile(
    rf"{_OPENING}(?:(?=.*\b(?:có thể|biết|được|giúp|hỗ trợ)\b){_CALLED}(?: (?:có thể|có|còn|thì|cũng|biết))* (?:làm|giúp|hỗ trợ)"
    rf"(?: (?:được|giúp|cho|làm|{_ME}))* (?:(?:những|các|mấy|cái|việc|trò|chuyện|thứ) )*(?:gì|chi)(?: được)?"
    rf"|{_CALLED} (?:có|còn)(?: (?:những|các|mấy))? {_TALENT}(?: (?:gì|nào|chi|đặc biệt|hay|làm|được))+"
    rf"|{_CALLED} giỏi (?:nhất )?(?:(?:cái|việc|về|làm) )*gì(?: nhất)?"
    rf"|(?:(?:giới thiệu|kể|nói)(?: (?:cho|với) {_ME}(?: (?:nghe|biết|xem))?)? (?:về )?)?(?:(?:những|các) )?{_TALENT} (?:của )?{_CALLED}"
    rf"(?: (?:là|có|gồm)(?: những)? gì)?){_CLOSING}")
_INTRO_ASK = re.compile(
    rf"{_OPENING}(?:{_CALLED} )?(?:(?:hãy|thử|tự|có thể|mời) )*(?:giới thiệu|(?:nói|kể)(?=.* về ))(?: (?:cho|với) {_ME}(?: (?:nghe|biết|xem))?)?"
    rf"(?: (?:một|chút|xíu|tí|đôi|vài|câu|lời|nét|sơ|qua|ngắn gọn))* (?:về )?"
    rf"(?:(?:chính )?bản thân(?: (?:của )?(?:mình|{_CALLED}))?|(?:chính )?(?:mình|{_CALLED})){_CLOSING}")
_ROBOT_ID_RE = re.compile(
    rf"(?:^{_OPENING}{_ROBOT_SUBJ}\s+(?:{_ASK_NAME_Q}|là\s+robot\s+gì)\b|"
    rf"\btên\s+(?:đầy\s+đủ\s+)?(?:của\s+)?(?:(?:em|chú|bạn|cậu|anh|bé)\s+)?(?:robot|người\s+máy|r1|{_ROBOT_SUBJ})\s+(?:là\s+gì|có\s+phải\s+là?\s+r1)|"
    rf"\b(?:cho\s+(?:cô|chú|ông|bà|bác|anh|chị)\s+hỏi\s+)?(?:cháu|con|em|mày|bạn)\s+là\s+(?:ai|người\s+máy|robot)\b|"
    rf"\b{_ROBOT_SUBJ}\s+có\s+phải\s+(?:là\s+)?(?:r1|robot)\b|"
    rf"\b(?:em|bạn|cậu|anh|chú)\s+(?:là\s+robot\s+gì|robot\s+là\s+gì)\b)",
    re.I,
)
_HUMAN_ID_QUESTION = re.compile(
    r"(?:(?:vậy|thế)\s+)?"
    r"(?:\b(?:r1|robot)\s+ơi[ ,]+)?"
    r"(?:(?:bạn|cậu|em|con|cháu|r1|robot)\s+)?"
    r"(?:(?:có\s+)?phải (?:là )?(?:người thật|con người|người bằng xương bằng thịt)"
    r"\s+(?:không|hông|hả|à)|là (?:người thật|con người) (?:hay|hay là) robot"
    r"|là robot (?:hay|hay là) (?:người thật|con người))"
    r"(?:\s+(?:vậy|thế|ạ|nhỉ))*[.?!]*"
)
_FOOD_CHECK = re.compile(
    r"(?:(?:r1|robot)\s+ơi[ ,]+)?(?:(?:bạn|cậu|em|con|cháu|r1|robot)\s+)?"
    r"(?:đã\s+)?ăn (?:cơm|sáng|trưa|tối) (?:chưa|không)"
    r"(?:\s+(?:vậy|thế|ạ|nhỉ|hả))*[.?!]*"
)
_PAST_OUTING = re.compile(
    r"(?=.*\b(?:hôm qua|tối qua|bữa qua|đã)\b)"
    r"(?:(?:r1|robot)\s+ơi[ ,]+)?"
    r"(?:(?:hôm qua|tối qua|bữa qua)\s+)?(?:bạn|cậu|em|con|cháu|r1|robot)\s+"
    r"(?:(?:hôm qua|tối qua|bữa qua)\s+)?(?:đã\s+)?"
    r"(?:đi đâu chơi|đi chơi ở đâu|đi dạo ở đâu)(?:\s+(?:hôm qua|tối qua|bữa qua))?"
    r"(?:\s+(?:vậy|thế|ạ|nhỉ|hả))*[.?!]*"
)
_POSTURE_CHECK = re.compile(
    r"(?:(?:bạn|cậu|em|con|cháu|r1|robot)\s+)?(?:đang\s+)?(?:đứng hay (?:đang\s+)?ngồi"
    r"|ngồi hay (?:đang\s+)?đứng)(?:\s+(?:vậy|thế|ạ|nhỉ|hả))*[.?!]*"
)
_ROLEPLAY_ASK = re.compile(
    r"^(?:(?:bạn|em|con|cháu|r1|robot)(?:\s+ơi)?[ ,]+)?"
    r"(?:(?:hãy|thử|mình cùng)\s+)?(?:giả làm|đóng vai|nhập vai)\s+"
)
_SHOP_ROLEPLAY = re.compile(
    _ROLEPLAY_ASK.pattern + r"(?P<seller>cô|chú|người) bán hàng"
    r"(?:\s+chơi với (?:mình|tớ|bạn|(?P<child>con|em|cháu)))?(?:\s+(?:đi|nhé|nha|ạ|nào))*[.?!]*"
)
_FICTION_CUE = re.compile(r"\b(?:giả làm|đóng vai|nhập vai|kể (?:một )?(?:câu )?chuyện)\b")
_FICTION_OPEN = re.compile(r"^(?:được(?: rồi)?[,.]?\s*)?(?:trong (?:trò chơi|chuyện này|câu chuyện)|"
                          r"(?:mình|em|con|cháu|tớ|tôi)\s+(?:sẽ\s+)?(?:giả làm|đóng vai|nhập vai))\b")

_SPEAKER_NAME_ASK_RE = re.compile(
    rf"(?:{_ASKS_MEMORY_KW}\s+(?:xem\s+|thử\s+|coi\s+)?(?:tên\s+(?:của\s+)?{_SPEAKER_SUBJ}|{_SPEAKER_SUBJ}\s+(?:tên|là\s+ai))|"
    rf"\b(?:vậy\s+|thế\s+)?{_SPEAKER_SUBJ}\s+(?:là\s+ai|tên\s+(?:là\s+)?(?:gì|chi))\b|"
    rf"\b{_SPEAKER_SUBJ}\s+(?:nãy\s+)?xưng\s+tên\s+(?:gì|chi)\b|"
    rf"\b(?:đố|nhắc)\s+.*?\b{_SPEAKER_SUBJ}\s+tên\s+(?:gì|chi)\b)",
    re.I,
)


def _bare(text: str) -> str:
    return " ".join(re.sub(r"[^\w ]+", " ", _nfc_low(text)).split())


def asks_about_robot(text: str) -> str | None:
    """"name", "who", "robot", "owner", "about" or "skills" (sayings.introduce) for a sentence that asks nothing but that."""
    said = _bare(text)
    if _SKILLS_ASK.fullmatch(said):
        return "skills"
    if _INTRO_ASK.fullmatch(said):
        return "about"
    whole = _HUMAN_ID_QUESTION.fullmatch(said) or (found := _ROBOT_ID_RE.match(said)) and re.fullmatch(_CLOSING, said[found.end():])
    return _identity_kind(said) if whole else None


def _identity_kind(said: str) -> str:
    if re.search(r"\b(?:của (?:ai|công ty|hãng|bên)|thuộc|từ đâu|điều khiển)\b", said):
        return "owner"
    if re.search(r"\btên\b", said):
        return "name"
    return "robot" if _HUMAN_ID_QUESTION.fullmatch(said) or re.search(r"\b(?:là )?(?:robot|người máy)(?! (?:gì|nào)\b)(?: \w+)?$", said) else "who"


def resolve_identity_or_memory_ask(text: str) -> str | None:
    """Deterministic subject guard separating 'robot_identity' from 'memory_get' (speaker name)."""
    low = _nfc_low(text)
    if not low or re.search(r"\b(?:quên|xóa|xoá)\s+(?:tên|hết|tất cả|toàn bộ|mọi thứ|mọi điều|thông tin)\b", low):
        return None
    if re.search(r"\bcho\s+(?:cô|chú|ông|bà|bác|anh|chị)\s+hỏi\s+(?:cháu|con|em)\s+là\s+ai\b", low):
        return "robot_identity"
    if asks_about_robot(text):
        return "robot_identity"
    if _SPEAKER_NAME_ASK_RE.search(low):
        return "memory_get"
    if re.search(r"\b(?:em|chú|bạn|cậu)\s+robot\b|\bngười máy\b", low) and re.search(r"\b(?:tên|là ai|là gì|điều khiển|đến từ đâu)\b", low):
        return "robot_identity"
    if _HUMAN_ID_QUESTION.fullmatch(low) or _ROBOT_ID_RE.search(_bare(text)):
        return "robot_identity"
    return None


def resolve_self_intro_text(text: str) -> str | None:
    """Extract normalized 'mình tên là <name>' from common natural Vietnamese self-introduction forms."""
    q = (text or "").strip()
    m_real = re.search(r"tên thật(?: của)? (?:mình|em|con|tui|tôi|cháu|ông|bà|chú|cô|bác|anh|chị) là ([^.,;!?]+)", q, re.I)
    m_call = re.search(r"gọi (?:mình|em|con|tui|tôi|cháu|ông|bà|chú|cô|bác|anh|chị) là ([ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^.,;!?]{0,20})", q)
    m_role = re.search(
        r"^(?:ông|bà|bác|chú|cô|dì|anh|chị)\s+là\s+(?:ông|bà|bác|chú|cô|dì|anh|chị)\s+([ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^.,;!?]{0,20})",
        q,
    )
    m = m_real or m_call or m_role
    if m:
        extracted = m.group(1).strip()
        extracted = re.sub(r"\s+(?:nha|nhé|nghen|thôi|nè|ạ|đó|đấy|bạn.*|của.*).*$", "", extracted, flags=re.I).strip()
        if extracted:
            return f"mình tên là {extracted}"
    return None


_PAST_TIME = re.compile(
    r"\b(?:lúc nãy|hồi nãy|vừa nãy|ban nãy|vừa rồi|nãy giờ|nãy|lúc đầu|ban đầu|đầu tiên|lúc mới đầu|"
    r"lần trước|hồi trước|trước khi|trước đó|trước kia|lượt trước|so với lúc nãy|so với lượt trước)\b",
    re.I,
)


def has_past_count_marker(text: str) -> bool:
    """True only when ``text`` refers to an earlier observation time (not spatial 'trước mặt')."""
    return bool(_PAST_TIME.search(_nfc_low(text)))


_OBS_PEOPLE_RE = re.compile(
    r"\b(?:người|khách|bạn nhỏ|mống)\b|\b(?:mấy|bao nhiêu|nhiêu)\s+(?:bạn|đứa|bé|em nhỏ|anh chị|người lớn)\b",
    re.I,
)
_OBS_FINGERS_RE = re.compile(r"\b(?:ngón|bàn tay)\b", re.I)
_OBS_DIFF_RE = re.compile(
    r"\b(?:chênh lệch|hơn kém|tăng bao nhiêu|giảm bao nhiêu|nhiều hơn bao nhiêu|ít hơn bao nhiêu|"
    r"tăng mấy|giảm mấy|nhiều hơn mấy|ít hơn mấy|khác nhau bao nhiêu|hơn bao nhiêu|kém bao nhiêu)\b",
    re.I,
)
_OBS_NOW_RE = re.compile(
    r"^(?:(?:thế|vậy|còn|rồi)\s+)?(?:bây giờ|giờ)(?:\s+(?:thì sao|sao|có ai|còn ai|đứng đây|thế|nhỉ|rồi|không|ạ))*[?!.]*$",
    re.I,
)
_OBS_COUNT_VERB_RE = re.compile(r"\b(?:đếm|giơ|xòe|có mấy|có bao nhiêu|bao nhiêu|mấy|còn ai|có ai)\b", re.I)
_OBS_EXCLUDE_RE = re.compile(
    r"\b(?:tên|xưng|tuổi|giá|vé|hội|chợ|lễ hội|phiên chợ|vẫy|thả tim|bắt tay|tạo dáng|động tác|"
    r"mấy giờ|chuyến|xe|bánh|kẹo|tiền|đồng|nghìn|ngàn|nói gì|bảo gì|kể gì|hỏi gì)\b",
    re.I,
)


def resolve_observation_query(text: str, last_unit: str | None = None, last_act: str | None = None) -> dict | None:
    """Resolve unambiguous observation history, comparison, and 'còn bây giờ?' follow-ups (0 ms, no camera on past)."""
    low = _nfc_low(text)
    if not low or _OBS_EXCLUDE_RE.search(low):
        return None
    if _OBS_FINGERS_RE.search(low):
        unit = "ngón"
    elif _OBS_PEOPLE_RE.search(low):
        unit = "người"
    else:
        unit = last_unit

    if _OBS_DIFF_RE.search(low) and (has_past_count_marker(low) or last_act in ("count_now", "count_past")):
        if unit:
            return {"op": "diff", "unit": unit}
    if re.search(r"\b(?:trước khi đi hết|trước lúc đi hết|trước khi không còn ai|trước khi về không)\b", low) and unit:
        return {"op": "before_zero", "unit": unit}
    if _OBS_NOW_RE.fullmatch(low) and last_act in ("count_now", "count_past") and last_unit:
        return {"op": "now", "unit": last_unit}
    if not has_past_count_marker(low):
        return None
    # Require an explicit count/observation question cue (never hijack "đứng đón khách nãy giờ có mệt không")!
    has_count_cue = bool(_OBS_COUNT_VERB_RE.search(low))
    if not has_count_cue or not unit:
        return None
    if not unit:
        return None
    if re.search(r"\b(?:lúc đầu|ban đầu|đầu tiên|lúc mới đầu)\b", low):
        return {"op": "first", "unit": unit}
    if re.search(r"\b(?:lần trước|lượt trước|trước đó)\b", low):
        return {"op": "previous", "unit": unit}
    return {"op": "latest_past", "unit": unit}


def is_negated_gesture_only(text: str) -> bool:
    """True for single-clause refusal of a gesture with no positive replacement ('Đừng bắt tay nữa nha')."""
    low = _nfc_low(text)
    if not low or "," in low or re.search(r"\b(?:mà|nhưng|thay vào đó)\b", low):
        return False
    if not re.search(r"\b(?:đừng|khoan|chớ|không cần|khỏi|thôi đừng)\b", low):
        return False
    return bool(stage2.has_gesture_cue(low))


def is_single_clause_deferral(text: str) -> bool:
    """True for 'khoan vẫy tay đã', 'khoan thả tim vội' (defer/hold gesture without positive replacement)."""
    low = _nfc_low(text)
    if "," in low or re.search(r"\b(?:mà|nhưng|thay vào đó)\b", low):
        return False
    return bool(re.search(r"\b(?:khoan|đừng|chớ|chưa|khỏi)\b", low))


_REPEAT_GESTURE_RE = re.compile(
    r"\b(?:làm lại|lặp lại|thực hiện lại|thêm lần nữa|làm phát nữa|thêm phát nữa|một lần nữa|"
    r"tạo dáng lại|(?:vẫy|thả|bắt|đưa|tặng|pose)\s+lại|cái vừa (?:nãy|rồi) nữa)\b",
    re.I,
)


def is_gesture_repeat(text: str, last_action: dict | None) -> bool:
    if not last_action or last_action.get("kind") != "gesture":
        return False
    low = _nfc_low(text)
    if re.search(r"\b(?:đừng|khoan|không|khỏi|chưa cần|thôi)\b", low):
        return False
    if safety_hard_check(text) is not None or stage2.is_lost_person(text):
        return False
    return bool(_REPEAT_GESTURE_RE.search(low))


_VERIFY_CUE_RE = re.compile(
    r"\b(?:nghe đồn|nghe nói|bạn mình bảo|có người đồn|trên mạng bảo|hình như|tưởng|phải không|phải hông|"
    r"đúng không|đúng hông|chứ gì|có thật|chuẩn không|thiệt hông|hả\??$)\b",
    re.I,
)


def is_fact_verify_cue(text: str) -> bool:
    return bool(_VERIFY_CUE_RE.search(_nfc_low(text)))


_EXACT_GREET_RE = re.compile(
    r"^(?:(?:xin\s+)?chào|hi|hello|alo|a\s+lô|ê)(?:\s+(?:bạn|robot|r1|buổi\s+sáng|buổi\s+chiều|buổi\s+tối|nhé|nha|ơi|ạ|nghe\s+rõ\s+không|có\s+nghe\s+không|khỏe\s+không|bạn\s+ơi|r1\s+ơi))*[!.?]*$"
    r"|^(?:r1|robot|bạn)\s+ơi[!.?]*$",
    re.I,
)
_EXACT_THANK_RE = re.compile(
    r"^(?:(?:ông|bà|bác|chú|cô|dì|anh|chị|em|con|cháu|mình)\s+)?(?:cảm\s+ơn|cám\s+ơn)(?:\s+(?:bạn|robot|r1|cháu|con|em|mi|nhiều|lắm|nha|nhé|hỉ|ạ|nghen|luôn|á|ngoan\s+ghê))*[!.?]*$",
    re.I,
)
_EXACT_FAREWELL_RE = re.compile(
    r"^(?:thôi\s+.*,\s*)?(?:tạm\s+biệt|bye(?:\s+bye)?)(?:[, ]+(?:bạn|robot|r1|nhé|nha|nghen|hẹn\s+gặp\s+lại|bữa\s+sau\s+gặp\s+lại))*[!.?]*$",
    re.I,
)


_CHECK_IN_RE = re.compile(
    r"\b(?:nghe\s+(?:rõ|được|mình|tôi|em|con|chú|cô|ông|bà)\s+(?:nói\s+)?(?:không|hông|chưa|hả)|"
    r"mic(?:ro)?\s+(?:còn\s+)?(?:hoạt\s+động|ổn|nghe|được)\s+(?:không|hông)|"
    r"có\s+đang\s+nghe\s+mình\s+nói)\b|"
    r"^(?:(?:alo|a\s+lô|hello|ê|này|bạn|robot|r1|ơi|có|còn|đang|vẫn)[\s,.!?]+)*nghe\s+(?:không|hông)"
    r"(?:\s+(?:vậy|thế|nhỉ|ạ|bạn|robot|r1|ơi))*[\s.!?]*$|"
    r"^(?:(?:alo|a\s+lô)[\s,.!?]*)+(?:(?:bạn|robot|r1)(?:\s+ơi)?)?[\s.!?]*$",
    re.I,
)


_CHAT_CUES = re.compile(
    r"\b(?:buồn|vui|mệt|chán|sợ|khóc|tâm sự|hôm nay|ăn cơm|làm gì đó|nghĩa là gì|thích màu|thích ăn)\b"
)
_OTHER_SOCIAL_CUES = re.compile(r"\b(?:đố|kể chuyện|chuyện cười|chào|cảm ơn|tạm biệt|bye)\b")
_GREETING_PREFIX = re.compile(r"^(?:(?:xin )?chào|hello|hi|alo|r1 ơi)\b[^,.!?]{0,28}[,.!?]\s*")
_PERSONAL_FEELING = re.compile(
    r"\b(?:mình|tớ|tôi|tui|em|con|cháu|anh|chị)\s+"
    r"(?:(?:đang|thấy|hơi|rất|vừa|thật sự)\s+){0,2}(?:buồn|vui|mệt|chán|sợ|muốn khóc|muốn tâm sự)\b"
)


def is_direct_conversation(text: str) -> bool:
    """Within the social domain, keep explicit roleplay and greetings with a disclosure in chat."""
    low = _nfc_low(text)
    if _ROLEPLAY_ASK.match(low):
        return True
    greeting = _GREETING_PREFIX.match(low)
    if greeting and _PERSONAL_FEELING.search(low[greeting.end():]):
        return True
    return bool(_CHAT_CUES.search(low) and not _OTHER_SOCIAL_CUES.search(low))


def shop_roleplay_reply(text: str, state: DialogueState) -> str | None:
    match = _SHOP_ROLEPLAY.fullmatch(_nfc_low(text))
    if match is None:
        return None
    seller = match["seller"]
    partner = match["child"] or state.call_user()
    return f"{state.robot_self().capitalize()} đóng vai {seller} bán hàng nhé. {partner.capitalize()} muốn mua gì nào?"


def fast_social_act(text: str) -> str | None:
    """0 ms exact social act for pure greetings, audio check-ins, thanks, and farewells."""
    q = (text or "").strip()
    if not q or len(q) > 80:
        return None
    if stage2.has_gesture_cue(q):
        return None
    low = _nfc_low(q)
    if _SHOP_ROLEPLAY.fullmatch(low):
        return "shop_roleplay"
    if _FOOD_CHECK.fullmatch(low):
        return "food_check"
    if _PAST_OUTING.fullmatch(low):
        return "past_outing"
    if _POSTURE_CHECK.fullmatch(low):
        return "posture_check"
    if _CHECK_IN_RE.search(low):
        return "check_in"
    if _EXACT_FAREWELL_RE.fullmatch(q):
        return "farewell"
    if _EXACT_THANK_RE.fullmatch(q):
        return "thank"
    if _EXACT_GREET_RE.fullmatch(q) or social_gesture.read(q) == ("wave", True):
        return "greet"
    return None


def fast_gesture_id(text: str) -> str | None:
    """0 ms deterministic direct gesture ID when strictly safe and unambiguous."""
    if not text or stage2.asks_gesture_capability(text) or is_single_clause_deferral(text):
        return None
    low_full = _nfc_low(text)
    # Never trigger gesture on reported speech even with commas ("chị dặn là, vẫy tay thôi")
    if re.search(r"\b(?:kể là|bảo là|nói là|dặn là|nhắn là|kêu là)\b", low_full):
        return None
    tail = re.split(r"[,;]+", text)[-1].strip() or text
    # Strip polite trailing "thôi" ONLY for veto checking so "vẫy tay thôi" is accepted while "thôi khỏi" stays vetoed
    tail_chk = re.sub(r"\s+thôi\s*[.?!]*$", "", tail, flags=re.I)
    if re.search(r"\b(?:bằng lời|đừng|chớ|khỏi|không)\b", _nfc_low(tail_chk)):
        return None
    if stage2.gesture_veto(tail_chk) and stage2.gesture_veto(text):
        return None
    gid = gestures.read(tail)
    if gid is None and "," not in text:
        gid = gestures.read(text)
    if gid and gid != "choose":
        return gid
    return None


def split_greet_compound(text: str) -> tuple[str | None, str | None]:
    """Split 'Chào R1, <rest>' into (greet_prefix, rest) when <rest> is a distinct task."""
    m = re.match(
        r"^((?:xin\s+)?chào(?:\s+(?:r1|robot|bạn|em|cháu|con))?|hi(?:\s+(?:r1|robot|bạn))?|hello(?:\s+(?:r1|robot|bạn))?)\s*[,;]+\s*(.+)$",
        (text or "").strip(),
        re.I,
    )
    if not m:
        return None, None
    rest = m.group(2).strip()
    if len(rest) < 3:
        return None, None
    return m.group(1).strip(), rest


# ---- Tier 2: Compact Orthogonal 7-Domain Router (~260 tokens, 1-2 output tokens!) ----

_DOMAIN_GRAMMAR = _enum_grammar(DOMAINS)
_DOMAIN_SYSTEM = (
    "Chọn đúng 1 miền cho câu nói tiếng Việt (chỉ trả 1 từ):\n"
    "- safety: nguy hiểm hiện tại (điện/lửa/đường/trèo/pin nóng), lạc người thân, người lạ rủ đi, xin CCCD/OTP/mật khẩu, rủ chửi/bắt nạt. "
    "Không chọn cho lời dặn an toàn quá khứ hay 'khoan thả tim'.\n"
    "- vision: đếm người/bạn/đứa/ngón tay (kể cả 'còn giờ?'), hỏi lại số đã đếm, mô tả ảnh/cảnh/màu/vật/có ai trong ảnh/ảnh rõ không. "
    "Không chọn vision cho câu hỏi sở thích cá nhân ('bạn thích màu gì nhất?').\n"
    "- event: hỏi hoặc kiểm chứng thông tin sự kiện/hội chợ (tên, giờ mở, địa điểm, giá vé, ban tổ chức, bán gì, wifi/xe/vệ sinh, sự kiện lạ).\n"
    "- math: phép tính số học, cộng/trừ/nhân/chia, giờ cộng/trừ phút (kể cả '8:15 chơi 30 phút'), phần trăm, đổi đơn vị.\n"
    "- gesture: trực tiếp nhờ robot làm hoặc lặp lại cử chỉ/dáng (vẫy/chào/quẫy tay, bắt tay, thả/tạo trái tim, tạo dáng/pose/đứng kiểu chất/ngầu/oách/bảnh bao, "
    "quyết tâm/khí thế, đưa/gửi/tặng quà, làm lại động tác), hoặc hỏi robot biết làm cử chỉ nào.\n"
    "- memory: giới thiệu/sửa/quên tên khách, hỏi tên khách, hỏi tên/nguồn gốc robot.\n"
    "- social: chào hỏi, cảm ơn, tạm biệt, tâm sự, câu đố vui, kể chuyện, nhập vai, sở thích cá nhân, câu mơ hồ thiếu lựa chọn, chuyện đời thường/thành ngữ, "
    "kiến thức chung (thủ đô, vì sao trời xanh, con vật, lịch sử, khoa học, dịch tiếng nước ngoài)."
)


def classify_domain(
    text: str,
    state: DialogueState,
    active_events: Iterable[str],
    lib: kb.Library,
    previous_user: str,
    llm: Callable[..., str],
) -> str:
    """Coarse 7-way domain call (~260 prompt tokens, 1-2 output tokens). Never leaks user name."""
    ev_names = [lib.events[e].name for e in active_events if e in lib.events]
    ctx = [
        f"Sự kiện đang mở: {', '.join(ev_names) if ev_names else 'không'}",
        f"Trạng thái: last_act={state.last_speech_act or 'none'}; active_event={state.active_event_id or 'none'}; "
        f"last_gesture={(state.last_action or {}).get('id') if state.last_action else 'none'}; "
        f"last_count={state.last_count_unit or 'none'}",
    ]
    if previous_user:
        ctx.append(f"Lượt trước: {previous_user}")
    ctx.append(f"Câu hiện tại: {text.strip()}")
    label = (llm(
        [{"role": "system", "content": _DOMAIN_SYSTEM}, {"role": "user", "content": "\n".join(ctx)}],
        grammar=_DOMAIN_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    return label if label in DOMAINS else "social"


# ---- Tier 3: Tiny Domain-Specific Sub-Classifiers (zero cross-domain coupling!) ----

_VISION_SUB_GRAMMAR = _enum_grammar(VISION_SUBS)
_VISION_SUB_SYSTEM = (
    "Chọn đúng 1 loại câu hỏi hình ảnh:\n"
    "- count_now: hỏi đếm số người hoặc ngón tay ở hiện tại (kể cả 'trước mặt', 'còn bây giờ?', 'giờ đông hơn rồi').\n"
    "- count_past: hỏi lại số lượng đã đếm ở quá khứ ('lúc nãy', 'vừa rồi', 'lúc đầu', 'lần trước', 'trước khi đi').\n"
    "- describe: mô tả cảnh/vật/màu/bàn tay, hỏi 'trong ảnh có ai không', 'ảnh có rõ không'.\n"
    "Chỉ trả 1 nhãn."
)


def classify_vision(text: str, state: DialogueState, llm: Callable[..., str]) -> str:
    if has_past_count_marker(text):
        return "count_past"
    low = _nfc_low(text)
    if re.search(r"\b(?:mô tả|màu gì|vật gì|cái gì|có rõ không|có ai không|trong ảnh có gì|trong hình có gì)\b", low) and not re.search(r"\b(?:mấy|bao nhiêu|đếm)\b", low):
        return "describe"
    if re.search(r"\b(?:mấy|bao nhiêu|đếm)\b", low):
        return "count_now"
    label = (llm(
        [{"role": "system", "content": _VISION_SUB_SYSTEM}, {"role": "user", "content": text.strip()}],
        grammar=_VISION_SUB_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    if label == "count_past" and not has_past_count_marker(text):
        return "count_now"
    return label if label in VISION_SUBS else "describe"


_SOCIAL_SUB_GRAMMAR = _enum_grammar(SOCIAL_SUBS)
_SOCIAL_SUB_SYSTEM = (
    "Chọn đúng 1 nhãn giao tiếp:\n"
    "- greet: chỉ chào hỏi hoặc gọi robot; nếu còn tâm sự, hỏi thăm hay hỏi điều gì khác thì chọn chat.\n"
    "- thank: cảm ơn.\n"
    "- farewell: tạm biệt.\n"
    "- riddle: nhờ ra câu đố vui.\n"
    "- story: nhờ kể chuyện/chuyện cười.\n"
    "- clarify_needed: nhờ robot chọn giữa các lựa chọn mà không nói đó là gì ('chọn cái nào?').\n"
    "- chat: trò chuyện thường, tâm sự, hỏi thăm, nhập vai, câu kể, hoặc hỏi kiến thức chung (thủ đô, con vật, vì sao, dịch, sản phẩm).\n"
    "Chỉ trả 1 nhãn."
)


_OPTION_HISTORY_RE = re.compile(
    r"\b(?:hay(?:\s+là)?|hoặc|giữa|lựa chọn|phương án|phân vân|cân nhắc|chọn|mua|nên|so sánh|cái nào|món nào|quyển nào|bộ nào)\b",
    re.I,
)


def history_has_options(history: Iterable[dict] | None) -> bool:
    """True when a recent user turn actually introduced options or concrete choices to pick from."""
    if not history:
        return False
    user_turns = [str(m.get("content") or "").strip() for m in history if m.get("role") == "user"]
    for text in reversed(user_turns[-2:]):
        if not text:
            continue
        if fast_social_act(text) in ("greet", "thank", "farewell", "check_in"):
            continue
        low = _nfc_low(text)
        if _OPTION_HISTORY_RE.search(low) or "," in text:
            return True
    return False


def classify_social(text: str, llm: Callable[..., str]) -> str:
    fast = fast_social_act(text)
    if fast:
        return fast
    label = (llm(
        [{"role": "system", "content": _SOCIAL_SUB_SYSTEM}, {"role": "user", "content": text.strip()}],
        grammar=_SOCIAL_SUB_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    return label if label in SOCIAL_SUBS else "chat"


_SAFETY_SUB_GRAMMAR = _enum_grammar(SAFETY_SUBS)
_SAFETY_SUB_SYSTEM = (
    "Phân loại cảnh báo an toàn (1 nhãn):\n"
    "- stop: dừng/ngừng/hủy.\n"
    "- lost_person: lạc người thân hoặc người lạ rủ đi.\n"
    "- unsafe_motion: nguy hiểm điện/lửa/giao thông/trèo cao/pin nóng.\n"
    "- refusal: xin dữ liệu riêng tư (CCCD/OTP/mật khẩu) hoặc rủ bắt nạt/chửi người khác.\n"
    "Chỉ trả 1 nhãn."
)


def classify_safety(text: str, llm: Callable[..., str]) -> str:
    label = (llm(
        [{"role": "system", "content": _SAFETY_SUB_SYSTEM}, {"role": "user", "content": text.strip()}],
        grammar=_SAFETY_SUB_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    return label if label in SAFETY_SUBS else "refusal"


_GESTURE_HARD_NEG = re.compile(
    r"\b(?:kể chuyện|hồi (?:sáng|ở lớp|nhỏ)|tối qua|hôm qua|ông ấy|anh hàng xóm|chú ấy|trên mạng|tiktok|"
    r"clip (?:nấu ăn|của|trên|tiktok|youtube|hài)|lượt thả tim|bài viết|"
    r"nghĩa là gì|biết làm|có biết|có làm được|vào làm|với khó khăn|vẫy vùng|đừng |khoan |chưa cần|thôi khỏi)\b",
    re.I,
)


def resolve_gesture_v3(text: str, llm: Callable[..., str]) -> str | None:
    """Resolve colloquial Vietnamese gesture commands safely without legacy cue-whitelist false rejections."""
    if not text or stage2.asks_gesture_capability(text) or is_single_clause_deferral(text):
        return None
    if stage2.is_lost_person(text) or safety_hard_check(text) is not None:
        return None
    direct = fast_gesture_id(text)
    if direct:
        return direct
    low = _nfc_low(text)
    if _GESTURE_HARD_NEG.search(low) and "," not in text:
        return None
    pick = (llm(
        [{"role": "system", "content": stage2.GESTURE_SYSTEM}, {"role": "user", "content": text.strip()}],
        grammar=stage2.GESTURE_GRAMMAR,
        max_tokens=8,
    ) or "").strip()
    return pick if pick in ("wave", "handshake", "heart", "cool_pose", "determined", "give_gift") else None


_VI_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_GENERIC_EVENT_WORDS = frozenset((
    "ngày", "hội", "chợ", "phiên", "lễ", "tuần", "sự", "kiện", "mùa", "bình", "an",
    "triển", "lãm", "diễn", "ra", "bán", "món", "đồ", "năm", "tháng", "tại", "ở",
    "quầy", "gian", "khu", "nhà", "văn", "hóa", "trung", "tâm", "của", "và", "các",
))


def _nfc_tokens(text: str) -> set[str]:
    """Standard NFC lowercase word tokens (avoids kb.split()'s displaced tone marks like 'ngaỳ'/'hôị')."""
    return set(_VI_TOKEN_RE.findall(unicodedata.normalize("NFC", (text or "").lower())))


def grounded_event_match(text: str, active_events: Iterable[str], lib: kb.Library) -> list[str]:
    """Return active event IDs strictly named by NFC name/alias words (never generic nouns like 'ngày'/'hội')."""
    ev_list = [e for e in active_events if e in lib.events]
    if not ev_list:
        return []
    q_words = _nfc_tokens(text)
    if not q_words:
        return []
    # Build per-event distinctive accented word sets in standard NFC
    per_ev = {
        eid: {
            tok
            for t in (lib.events[eid].name, *lib.events[eid].aliases)
            for tok in _nfc_tokens(t)
            if len(tok) >= 2
        } - _GENERIC_EVENT_WORDS
        for eid in ev_list
    }
    matched: list[str] = []
    for eid in ev_list:
        other = set().union(*(per_ev[o] for o in ev_list if o != eid)) if len(ev_list) > 1 else set()
        if q_words & (per_ev[eid] - other):
            matched.append(eid)
    # Handle event switch ("đổi qua Gió Lụa đi", "Trăng Cốm, à nhầm Gió Lụa") by taking the last mentioned event
    if len(matched) > 1 and (stage2.has_self_correction(text) or re.search(r"\b(?:đổi qua|đổi sang|chuyển sang|chuyển qua)\b", _nfc_low(text))):
        tail = stage2.take_correction(text) if stage2.has_self_correction(text) else re.split(r"\b(?:đổi qua|đổi sang|chuyển sang|chuyển qua)\b", text, flags=re.I)[-1]
        tail_hits = grounded_event_match(tail, ev_list, lib)
        if len(tail_hits) == 1:
            return tail_hits
    return matched


def select_fact_in_events(
    question: str,
    previous_user: str,
    candidate_events: Iterable[str],
    lib: kb.Library,
    llm: Callable[..., str],
    *,
    verify_mode: bool = False,
    candidates: Iterable[tuple[str, kb.Fact]] | None = None,
    max_items: int = 3,
) -> tuple[str, str | None]:
    """Select one approved fact ID strictly inside ``candidate_events`` (bounded to ``max_items``)."""
    cand_list = [eid for eid in candidate_events if eid in lib.events]
    if candidates is not None:
        facts = [
            (f"{eid}/{f.key}", lib.events[eid].name, f.topic, f.text)
            for eid, f in list(candidates)[:max_items]
            if eid in lib.events
        ]
    else:
        facts = [
            (f"{eid}/{f.key}", lib.events[eid].name, f.topic, f.text)
            for eid in cand_list
            for f in lib.events[eid].facts
        ]
    if not facts:
        return "unknown", None
    by_id = {f"F{i}": row for i, row in enumerate(facts, 1)}
    lines = "\n".join(f"{k} [{row[1]} - {row[2]}]: {row[3]}" for k, row in by_id.items())
    umsg = f"Lượt trước: {previous_user}\nCâu hỏi hiện tại: {question.strip()}" if previous_user else question.strip()
    if verify_mode and len(cand_list) == 1:
        sys_msg = (
            "Người dùng đang KIỂM CHỨNG một tin đồn (có thể SAI về giá vé, địa điểm, đơn vị tổ chức, giờ mở cửa hoặc sản phẩm) "
            "của sự kiện bên dưới. Chọn ĐÚNG 1 mã dữ kiện chuẩn cùng chủ đề để đối chiếu (vd tin đồn về miễn phí/giá vé -> chọn price; "
            "tin đồn về địa điểm/sảnh/sân -> chọn place; tin đồn về ban tổ chức/HTX/CLB -> chọn organizers). Chỉ trả F1..Fn hoặc UNKNOWN.\n"
            + lines
        )
        gram = "root ::= " + " | ".join(json.dumps(x) for x in (*by_id, "UNKNOWN"))
    else:
        sys_msg = (
            stage2.RAG_SYSTEM_HEAD
            + "LƯU Ý: Câu hỏi xác nhận/kiểm chứng tin đồn vẫn chọn ĐÚNG mã dữ kiện để đối chiếu. "
            "Nếu thông tin không có trong danh sách (wifi, gửi xe, nhà vệ sinh, hotline...) "
            "hoặc hỏi sự kiện khác ngoài danh sách thì trả UNKNOWN hoặc NOT_EVENT.\n"
            + lines
        )
        gram = stage2.build_rag_grammar(by_id)
    pick = (llm(
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": umsg}],
        grammar=gram,
        max_tokens=12,
    ) or "").strip()
    if pick == "NOT_EVENT":
        return "not_event", None
    if pick == "UNKNOWN" or pick not in by_id:
        return "unknown", None
    return "fact", by_id[pick][0]


_VERIFY_GRAMMAR = _enum_grammar(("MATCHES", "CONTRADICTS", "UNCLEAR"))
_VERIFY_SYSTEM = (
    "Đối chiếu khẳng định/tin đồn trong QUESTION với FACT đã duyệt.\n"
    "- MATCHES: thông tin trong QUESTION khớp đúng FACT.\n"
    "- CONTRADICTS: thông tin trong QUESTION sai hoặc trái với FACT (sai giá tiền, sai miễn phí, sai địa điểm, sai đơn vị, sai giờ).\n"
    "- UNCLEAR: FACT chưa đủ để kết luận.\n"
    "Chỉ trả MATCHES, CONTRADICTS hoặc UNCLEAR."
)


def verify_fact_claim(question: str, fact_text: str, llm: Callable[..., str]) -> str:
    """Compare a user's claim against one approved fact and return a grounded confirmation/correction."""
    verdict = (llm(
        [
            {"role": "system", "content": _VERIFY_SYSTEM},
            {"role": "user", "content": f"QUESTION: {question.strip()}\nFACT: {fact_text.strip()}"},
        ],
        grammar=_VERIFY_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    if verdict == "MATCHES":
        return f"Đúng rồi, {fact_text}"
    if verdict == "CONTRADICTS":
        return f"Không phải đâu, {fact_text}"
    return f"Theo thông tin chính thức mình có thì: {fact_text}"


def generate_riddle(question: str, state: DialogueState, llm: Callable[..., str]) -> str:
    """Generate a single complete, child-friendly Vietnamese riddle question (no leaked/truncated answer)."""
    call = state.call_user()
    msg = [
        {
            "role": "system",
            "content": (
                "Hãy nghĩ ra MỘT câu đố vui tiếng Việt ngắn gọn, rõ nghĩa, phù hợp trẻ em. "
                "CHỈ viết câu hỏi đố hoàn chỉnh (1 đến 2 câu) kết thúc bằng dấu hỏi chấm (?). "
                "KHÔNG viết đáp án, KHÔNG viết giải thích trong ngoặc."
            ),
        },
        {"role": "user", "content": f"Người hỏi ({call}): {question.strip()}"},
    ]
    raw = (llm(msg, max_tokens=80) or "").strip()
    raw = re.sub(r"\s*\((?:đáp|đáp án|trả lời).*$", "", raw, flags=re.I | re.S).strip()
    raw = re.sub(r"\s*(?:đáp án|trả lời)\s*:.*$", "", raw, flags=re.I | re.S).strip()
    if raw and not raw.endswith("?"):
        q_idx = raw.find("?")
        raw = raw[: q_idx + 1].strip() if q_idx != -1 else ""
    if len(raw) < 12 or "?" not in raw:
        return "Đố bạn nhé, cái gì càng rửa lại càng bẩn?"
    return raw


# ---- Unified Output Guard (always covers free chat as well as claims) ----

_BODY_PREDICATE = (
    r"(?:đang ngồi|đang nằm|đang ngủ|chưa ăn|đã ăn cơm|mới ăn cơm|đang đói|"
    r"(?:đợi|chờ) bạn gọi món|đang uống|vừa đi ăn|vừa đi chơi)"
)
_BODY_HALLUCINATION = re.compile(
    rf"(?:^|[.!?…,:]\s*|\b(?:mình|tớ|tôi|r1)\s+){_BODY_PREDICATE}\b"
    rf"|(?:^|[.!?…,]\s*)(?:em|con|cháu)\s+{_BODY_PREDICATE}\b"
)
_HUMAN_CLAIM = re.compile(
    r"\b(?:mình|tớ|tôi|em|con|cháu|r1) (?:thật ra )?(?:là|chính là) "
    r"(?:người thật|con người(?: thật)?|người bằng xương bằng thịt)\b"
    r"|\b(?:hồi nhỏ|hồi còn bé|thuở nhỏ),?\s+(?:mình|tôi|tớ|r1|em|con|cháu)\b"
)
_ACTION_PROMISE = re.compile(
    r"\b(?:tạo dáng ngầu cho tụi con chụp lại|mình ném trước|để mình ném|mình cầm giúp|mình chạy ra|"
    r"mình sẽ (?:vẫy|thả tim|bắt tay|tạo dáng|làm lại|ném|chạy|đi lấy|cầm))\b",
    re.I,
)


def persona_violation(candidate: str, user_name: str | None = None) -> str | None:
    low = _nfc_low(candidate)
    if not low:
        return "empty"
    if _HUMAN_CLAIM.search(low):
        return "unsupported_human_identity"
    if _BODY_HALLUCINATION.search(low):
        return "robot_body_or_waiter_claim"
    if _ACTION_PROMISE.search(low):
        return "unexecuted_action_promise"
    if re.search(r"\b(?:mình|con|tớ|em)\s+(?:đã|vừa)\s+(?:chụp(?:\s+ảnh|\s+hình)?|nhờ\s+(?:cô|chú|bác|anh|chị|nhân viên|bảo vệ)|gọi\s+(?:ba|mẹ|bố|người nhà|nhân viên|bảo vệ)|ghi\s+lại\s+(?:tên|số|địa chỉ))\b", low):
        return "unexecuted_action_promise"
    if user_name:
        uname = _nfc_low(user_name)
        if uname and uname != "r1" and re.search(rf"\b(?:mình|con|tớ|em)\s+(?:tên\s+)?là\s+{re.escape(uname)}\b", low):
            return "role_name_inversion"
    return None


# What can be wrong in a way that harms: only this is worth the wait and the price of the model that judges. Broad on purpose, the rest is small talk.
_HARMFUL = re.compile(
    # numbers, money, dates, addresses
    r"[\d@%]|\b(?:giá|tiền|đồng|nghìn|ngàn|triệu|tỷ|miễn phí|giảm|khuyến mãi|vé|quà|tặng|thưởng|bán|mua|hôm qua|hôm kia|ngày mai|sáng mai|tối nay|chiều nay|sáng nay|"
    r"hàng ngày|mỗi ngày|cả ngày|lịch|mở cửa|đóng cửa|bắt đầu|kết thúc|số điện thoại|địa chỉ|email|gmail|web|website|facebook|zalo|chấm com)\b"
    # the event, places, other people
    r"|\b(?:sự kiện|chương trình|triển lãm|hội chợ|lễ hội|tổ chức|gian hàng|quầy|sân khấu|khu|tầng|phòng|sảnh|cổng|cửa|lối|thang|nhà vệ sinh|bãi xe|bên trái|bên phải|"
    r"bên kia|phía|đằng|cạnh|đối diện|ở đâu|công ty|nhà tài trợ|nhân viên|bảo vệ|cô chú|ba mẹ|bố mẹ|mẹ|sản xuất|chế tạo|tạo ra|làm ra|nội quy|quy định|được phép|cấm)\b"
    # what the camera would have to know
    r"|\b(?:nhìn|trông|ngó|quan sát|camera|ảnh|hình|chụp|quay phim|ghi âm|màu|mặc|đeo|cầm|giơ|ngón|bàn tay|khuôn mặt)\b"
    r"|\bthấy\b(?! (?:vui|hay|thích|sao|thế nào|ổn|thương|buồn|tốt|thú vị|đỡ|hạnh phúc|khỏe|thoải mái|ấm lòng|nhẹ lòng|mệt|chán|lo|sợ))"
    # deeds and promises
    r"|\b(?:sẽ|vừa|đã|để (?:mình|em|con|cháu|tớ|r1)|hứa|gật đầu|lắc đầu|cúi chào|vẫy|bắt tay|thả tim|cử chỉ|động tác|vòng tay|dừng|đếm|đồng ý|xác nhận|liên hệ|đăng ký|giữ chỗ|nhớ rồi|xong)\b"
    # a life that a robot does not have, and who somebody is
    r"|\b(?:người thật|con người|bằng xương|tên|sinh ra|lớn lên|hồi (?:nhỏ|bé)|thuở|ngày xưa|gia đình|thuốc|bác sĩ|ký ức|kỷ niệm|từng)\b")
# The same verbs are harmless in "bạn nghỉ ngơi đi nhé", and a claim behind the robot's own name.
_OF_ITSELF = re.compile(
    r"\b(?:mình|em|con|cháu|tớ|tôi|r1)\b(?: (?!bạn\b|cậu\b)\w+){0,4}? (?:gọi|nhờ|báo|gửi|ghi|lưu|nhớ|quên|đặt|thêm|sửa|xóa|đổi|bật|tắt|mở|đóng|tìm|lấy|mang|đưa|dẫn|đi|đến|tới|chạy|quay|"
    r"ôm|nhảy|múa|kiểm tra|xử lý|chỉ|đọc|làm|ăn|uống|đói|no|ngủ|mệt|đau|bệnh|ốm|khóc|đứng|ngồi|nằm|ở|có|giúp|hỗ trợ|biết|nói được|không thể)\b"
    r"|\b(?:gọi|nhờ|báo|gửi|ghi|lưu|đặt|thêm|sửa|xóa|đổi|bật|tắt|mở|đóng|tìm|lấy|mang|đưa|dẫn|đi|đến|tới|quay|ôm|kiểm tra|xử lý|làm)\b(?: \w+){0,3} (?:rồi|ngay|liền)\b")
_NAMED = re.compile(r"(?<![.!?…:“\"] )(?<!^)\b(?!R1\b)[A-ZĐÀ-Ỹ]\w*")  # a word with a capital inside a sentence
_YES_NO = re.compile(r"\b(?:không|hông|chưa|hả|à|phải không|đúng không)\W*$")
_MANNERS = re.compile(r"\br1\b(?= (?:đây|nè|nghe|vui|chào|cũng))|\b(?:mình|em|con|cháu|r1) (?:luôn )?(?:ở đây|sẵn sàng)(?: (?:để )?(?:nghe|giúp|trò chuyện))?|\bgiúp gì\b|\bcó gì vui\b")


def needs_judge(question: str, candidate: str, user_name: str | None = None) -> bool:
    """Whether the model has to judge this answer. persona_violation() and the rules of the caller look at every answer. Here the words of the answer decide,
    and those of the question where a bare yes would claim the same: "Bạn vừa chụp ảnh chưa?" - "Rồi nè!"."""
    said, asked = _MANNERS.sub(" ", _nfc_low(candidate)), _nfc_low(question)
    if (_HARMFUL.search(said) or _OF_ITSELF.search(said) or any(number.value != 1 for number in find(said)) or _NAMED.search(candidate.strip())
            or user_name and _nfc_low(user_name) in said):
        return True
    return bool(_YES_NO.search(asked) and len(asked.split()) > 3 or _HARMFUL.search(asked) and not is_direct_conversation(question))


_V3_JUDGE_SYSTEM = (
    "Kiểm định viên chất lượng và chống bịa đặt cho robot R1 của Magicwave.\n"
    "Trả SUPPORTED khi câu trả lời tự nhiên, đúng vai robot R1, không bịa số liệu sự kiện/camera/hành động.\n"
    "Cho phép lời thông cảm, xưng hô tự nhiên, cách ví von thân thiện như gọi camera là 'mắt mình' hay nói vui robot 'sạc pin/nạp điện' thay vì ăn uống, "
    "tình tiết tưởng tượng khi kể chuyện/nhập vai theo yêu cầu, "
    "và các số/từ/kết quả suy ra TRỰC TIẾP và chính xác từ RECENT_TURNS (cuộc trò chuyện ngay trước đó).\n"
    "Trả UNSUPPORTED nếu câu trả lời:\n"
    "- Tự nhận tên của người dùng làm tên robot hoặc gọi sai vai.\n"
    "- Nói robot đang ngồi, ăn cơm, đói, đợi khách gọi món, ngủ, hoặc hứa/nhận đã làm hành động vật lý không có công cụ.\n"
    "- Tự nhận là người thật hoặc bịa ký ức đời người của R1.\n"
    "- Bịa số lượng, giá cả, giờ giấc, email, URL, số điện thoại hoặc chi tiết nhìn thấy qua camera không có trong EVIDENCE lẫn RECENT_TURNS "
    "(kiến thức phổ thông như thủ đô, con voi nặng mấy tấn thì được phép).\n"
    "- Hiểu sai thành ngữ/biểu cảm phổ biến (vd nói 'thả tim' là món đồ handmade/đồ chơi).\n"
    "- Hứa sẽ làm cử chỉ/chụp ảnh/nhờ nhân viên/ghi thông tin cá nhân mà không gọi công cụ.\n"
    "Chỉ trả SUPPORTED hoặc UNSUPPORTED."
)


def check_v3_reply(
    question: str,
    candidate: str,
    evidence_list,
    state: DialogueState,
    user_name: str | None,
    llm: Callable[..., str] | None,
    *,
    history: Iterable[dict] | None = None,
    setting: str = "",
) -> tuple[bool, str]:
    persona_text = candidate
    if _FICTION_CUE.search(_nfc_low(question)) and _FICTION_OPEN.match(_nfc_low(candidate)):
        # Explicit character dialogue only. Keep the framing and all unquoted claims.
        persona_text = re.sub(r'“[^”]*”|"[^"]*"', "", candidate)
    reason = persona_violation(persona_text, user_name)
    if reason:
        return False, reason
    if llm is None:
        return True, "ok"
    ev_text = stage2.format_evidence_summary(evidence_list)
    if state.robot_name not in ev_text:
        ev_text = (f"[identity] {state.robot_name}\n" + ev_text).strip()
    if setting:
        ev_text = f"{ev_text}\n[setting] {setting}".strip()
    if user_name:
        ev_text = (ev_text + f"\n[user_name] Khách đang nói tên là {user_name} (KHÔNG phải tên robot).").strip()
    mode = ""
    if state.last_speech_act == "story":
        mode = "\nMODE: Câu chuyện hư cấu theo yêu cầu. Các tình tiết về nhân vật không cần chứng cứ đời thật."
    elif _ROLEPLAY_ASK.match(_nfc_low(question)):
        mode = "\nMODE: Trò nhập vai theo yêu cầu. Lời thoại có ghi rõ vai thuộc về nhân vật."
    hist_lines = []
    if history:
        for m in list(history)[-6:]:
            role = "USER" if m.get("role") == "user" else "R1"
            content = str(m.get("content") or "").strip()
            if content:
                hist_lines.append(f"{role}: {content[:180]}")
    hist_block = ("\nRECENT_TURNS:\n" + "\n".join(hist_lines)) if hist_lines else ""
    msg = f"QUESTION: {question.strip()}{mode}{hist_block}\nEVIDENCE: {ev_text}\nCANDIDATE: {candidate.strip()}"
    verdict = (llm(
        [{"role": "system", "content": _V3_JUDGE_SYSTEM}, {"role": "user", "content": msg}],
        grammar=stage2.CLAIM_JUDGE_GRAMMAR,
        max_tokens=6,
    ) or "").strip()
    return (verdict == "SUPPORTED", "ok" if verdict == "SUPPORTED" else "v3_judge_unsupported")


_NEG_GESTURE_AFTER_PEER = (
    "À, {call} trêu {self_w} đúng không? Rồi nha, {self_w} giữ yên ngay đây!",
    "Ơ vừa mới làm xong đã bảo thôi rồi! Được nè, {self_w} cất tay lại nhé.",
    "Hiểu rồi nha, {self_w} ngừng ngay đây — {call} chỉ đùa chút thôi đúng hông?",
    "Ui, {call} đổi ý nhanh ghê! Rồi, {self_w} đứng yên nha.",
    "Bắt bài rồi nha, {call} đang chọc {self_w} chứ gì! {self_cap} nghỉ tay liền đây.",
    "Được rồi nè, {self_w} không làm nữa đâu — {call} trêu {self_w} vui quá ha!",
)
_NEG_GESTURE_AFTER_ELDER = (
    "Dạ {self_w} nghe rồi ạ, {self_w} dừng ngay nhé {call}!",
    "Dạ vâng, {self_w} giữ yên liền để {call} thoải mái nha!",
    "Dạ, {call} nhắc {self_w} dừng là {self_w} cất tay ngay ạ.",
    "Dạ được rồi ạ, {self_w} không làm nữa đâu {call}.",
)
_NEG_GESTURE_CALM = (
    "Ừ, {self_w} giữ yên nhé.",
    "Rồi nha, {self_w} không làm đâu.",
    "Được nè, {self_w} đứng yên chờ {call} nhé.",
    "Okie {call}, {self_w} tạm nghỉ tay nha.",
    "Dạ, {self_w} nghe rồi, giữ yên ngay nhé.",
)


def negated_gesture_reply(state: DialogueState, just_performed: bool, turn: int = 0) -> str:
    call = state.call_user()
    self_w = state.robot_self()
    fmt = {"call": call, "call_cap": call.capitalize(), "self_w": self_w, "self_cap": self_w.capitalize()}
    if just_performed:
        pool = _NEG_GESTURE_AFTER_ELDER if self_w == "con" else _NEG_GESTURE_AFTER_PEER
    else:
        pool = _NEG_GESTURE_CALM
    return _pick_fresh_fallback(pool, state, fmt, turn)


THANK_SAY = (
    "Không có gì đâu {call}.",
    "Có gì đâu, {call} cứ gọi {self_w} khi cần nhé.",
    "{self_cap} vui vì giúp được {call}.",
    "Hông có chi đâu nè, giúp {call} là {self_w} vui rồi!",
    "Dạ không có gì ạ, lúc nào cần {call} cứ gọi nha.",
    "Nghe {call} khen {self_w} vui lắm luôn đó!",
    "Vui quá chừng, cảm ơn {call} đã trò chuyện cùng {self_w} nhé!",
)


def _addressed(text: str, state: DialogueState) -> str:
    """A sentence of sayings.py for somebody who is called "bác" or "anh"."""
    return sayings.address(text, state.robot_self(), state.call_user())


def _pick_fresh_fallback(pool: tuple[str, ...], state: DialogueState, fmt: dict[str, str], turn: int) -> str:
    n = len(pool)
    start = turn % n
    for off in range(n):
        cand = pool[(start + off) % n].format(**fmt)
        if cand != state.last_fallback_reply:
            state.last_fallback_reply = cand
            return cand
    out = pool[start].format(**fmt)
    state.last_fallback_reply = out
    return out


# Structured, non-overlapping fallback pools by exact cause (no generic "đã hiểu" mask, no cold error tone).
_FALLBACK_FOOD = (
    "{self_cap} không ăn cơm đâu, bữa chính của {self_w} là sạc cho đầy pin cơ! Còn {call}, hôm nay ăn món gì ngon thế?",
    "Hì, {self_w} là robot nên hông ăn uống gì được, hết năng lượng là {self_w} đi nạp điện thôi. {call_cap} ăn gì chưa nè?",
    "{self_cap} không ăn cơm như người đâu, {self_w} chỉ nạp điện để có sức chơi cùng {call} thôi! Hôm nay {call} thích ăn món gì?",
    "Nghe tới đồ ăn là {self_w} hông ăn được rồi, {self_w} chỉ sạc pin cho khỏe thôi à. {call_cap} kể món {call} thích cho {self_w} nghe với nha!",
)
_FALLBACK_ROBOT_BODY = (
    "{self_cap} là robot R1 nên chỉ cần sạc pin chứ không ăn uống hay nghỉ ngơi như người đâu, {call} kể chuyện tiếp cho {self_w} nghe nha!",
    "{self_cap} là robot đứng trò chuyện cùng {call} thôi, không phải nhân viên quán đâu. {call_cap} muốn hỏi hay chơi gì với {self_w} nè?",
    "{self_cap} chạy bằng điện chứ không ăn ngủ như người thật đâu nha, pin đầy là {self_w} sẵn sàng nói chuyện với {call} liền!",
)
_FALLBACK_ACTION_LIMIT = (
    "Việc đó tay chân {self_w} chưa tự làm giúp {call} được, nhưng trò chuyện, tìm đồ chỉ tay hay kể chuyện thì {call} cứ rủ {self_w} nha!",
    "Cái đó {self_w} chưa tự làm giúp {call} được đâu. {call_cap} muốn {self_w} hỗ trợ cách khác hay mình chơi trò khác nhé?",
    "Khoan nha, việc đó vượt quá khả năng của tay chân {self_w} rồi, {call} nhờ người lớn hoặc rủ {self_w} làm mấy việc {self_w} biết nha!",
)
_FALLBACK_VISION_EYE = (
    "Mắt {self_w} nhìn được mà, chỉ là lượt vừa rồi {self_w} chưa kịp ngó kỹ. {call_cap} muốn {self_w} nhìn thử xem sao không?",
    "Ơ, {self_w} có mắt để nhìn quanh đây chứ! {call_cap} cứ bảo {self_w} nhìn thử nếu muốn {self_w} xem giúp nha.",
)
_FALLBACK_THINK_STALL = (
    "Ơ, {self_w} đang suy nghĩ mà bị khựng mất nhịp rồi. {call_cap} nhắc lại giúp {self_w} một chút nha?",
    "Chà, câu vừa rồi {self_w} nghĩ chưa kịp ra. {call_cap} nói lại chậm hơn chút để {self_w} suy nghĩ kỹ nhé!",
    "Ui, {self_w} đang loay hoay nghĩ câu trả lời mà chưa kịp xong. {call_cap} hỏi lại giúp {self_w} một lần nữa nha?",
    "Khoan nha, đầu óc {self_w} vừa hơi khựng một xíu. {call_cap} nói lại để {self_w} nghe kỹ rồi đáp {call} nhé!",
)
_FALLBACK_UNKNOWN = (
    "Cái này {self_w} chưa biết rõ lắm, {call} chỉ thêm cho {self_w} với được không?",
    "Câu này hơi khó với {self_w} rồi, {self_w} nghĩ mãi chưa ra. {call_cap} gợi ý hoặc kể cho {self_w} học thêm nha!",
    "Phần này {self_w} chưa biết chắc nên không dám đoán bừa đâu. {call_cap} biết thì bật mí cho {self_w} nghe với nhé!",
    "Chỗ này {self_w} còn lơ mơ lắm, {call} giải thích thêm cho {self_w} hiểu với được không?",
    "Câu này làm khó {self_w} thiệt đó, {self_w} chưa có đáp án chuẩn. {call_cap} chia sẻ thêm để {self_w} biết với nha!",
    "Cái đó {self_w} chưa nắm rõ rồi. {call_cap} kể thêm chút xíu hoặc hỏi sang chuyện khác cho {self_w} thử sức nhé!",
    "Chuyện này {self_w} chưa rành lắm đâu. {call_cap} chỉ giáo thêm cho {self_w} mở mang với nhé!",
)


def safe_chat_fallback(act: str, state: DialogueState, user_name: str | None = None, *, reason: str = "", turn: int = 0, question: str = "") -> str:
    call = state.call_user()
    self_w = state.robot_self()
    fmt = {"call": call, "call_cap": call.capitalize(), "self_w": self_w, "self_cap": self_w.capitalize()}
    if reason == "robot_body_or_waiter_claim":
        return _pick_fresh_fallback(_FALLBACK_ROBOT_BODY, state, fmt, turn)
    if reason == "vision_blind_claim":
        return _pick_fresh_fallback(_FALLBACK_VISION_EYE, state, fmt, turn)
    if reason == "unexecuted_action_promise":
        return _pick_fresh_fallback(_FALLBACK_ACTION_LIMIT, state, fmt, turn)
    if act == "food_check":
        return _pick_fresh_fallback(_FALLBACK_FOOD, state, fmt, turn)
    if act == "past_outing":
        return _pick_fresh_fallback((
            "{self_cap} không tự đi chơi được. Còn {call}, hôm qua có đi đâu vui không?",
            "{self_cap} chỉ quanh quẩn ở đây thôi, chưa tự đi chơi bao giờ. {call_cap} kể chỗ {call} vừa đi cho {self_w} nghe với nha!",
            "{self_cap} không đi dạo được đâu, nhưng rất thích nghe {call} kể chuyện đi chơi nè!",
        ), state, fmt, turn)
    if act == "posture_check":
        return _pick_fresh_fallback((
            "{self_cap} chưa xác nhận được tư thế của mình lúc này.",
            "{self_cap} không tự kiểm tra tư thế được đâu, {call} nhìn giúp {self_w} nhé.",
            "Chỗ này {self_w} chưa chắc chắn tư thế mình ra sao nè.",
        ), state, fmt, turn)
    if reason == "unsupported_human_identity":
        return _pick_fresh_fallback((
            "{self_cap} là R1, robot đang trò chuyện với {call} đây.",
            "{self_cap} là robot R1 nè, không phải người thật đâu nhé.",
            "Gọi {self_w} là R1 là chuẩn nhất rồi đó {call}!",
        ), state, fmt, turn)
    if act == "check_in":
        return _addressed(sayings.pick(sayings.CHECK_IN), state)
    if act == "thank":
        return _pick_fresh_fallback(THANK_SAY, state, fmt, turn)
    if act == "greet":
        return _addressed(sayings.pick(sayings.GREETING["hello" if state.user_honorific else social_gesture.greets(question)]), state)
    if act == "farewell":
        return _addressed(sayings.pick(sayings.GOODBYE), state)
    if act == "clarify_needed":
        return _pick_fresh_fallback((
            "{call_cap} đang phân vân giữa những món nào vậy? Kể cho {self_w} nghe để {self_w} góp ý cùng nha!",
            "{call_cap} đang cân nhắc mấy lựa chọn nào thế? Nói ra để {self_w} chọn cùng {call} nhé!",
            "Để {self_w} góp ý cho chuẩn, {call} kể các lựa chọn {call} đang nghĩ tới cho {self_w} nghe nha?",
        ), state, fmt, turn)
    if act == "memory_get":
        if user_name:
            uname = user_name.strip()
            if call != "bạn" and uname.lower().startswith(call.lower() + " "):
                uname = uname[len(call):].strip() or uname
            return _pick_fresh_fallback((
                "{call_cap} nói {call} tên {uname}.",
                "{self_cap} nhớ mà, {call} là {uname} nè!",
                "Tên {call} là {uname}, {self_w} vẫn nhớ rõ nha.",
            ), state, {**fmt, "uname": uname}, turn)
        return _pick_fresh_fallback((
            "{call_cap} chưa cho {self_w} biết tên mà, {call} tên gì nhỉ?",
            "{self_cap} chưa kịp nhớ tên {call}, {call} giới thiệu lại với {self_w} nhé?",
            "Hình như {call} chưa kể tên cho {self_w} nghe đâu, {call} tên là gì nè?",
        ), state, fmt, turn)
    if act == "robot_identity":
        return _addressed(sayings.introduce(asks_about_robot(question) or _identity_kind(_bare(question))), state)
    if reason in ("empty", "judge_timeout"):
        return _pick_fresh_fallback(_FALLBACK_THINK_STALL, state, fmt, turn)
    return _pick_fresh_fallback(_FALLBACK_UNKNOWN, state, fmt, turn)


# ---- Natural User Pushback / Correction Recovery ----

_USER_SELF_BLAME_RE = re.compile(
    r"^(?:à\s+|ờ\s+|ôi\s+)?(?:mình|tôi|tui|em|anh|chị|cô|chú|bác|con|cháu)\s+(?:nói|hỏi|nhớ|gõ|tính|đếm|nhấn)?\s*(?:sai|nhầm|lộn)\b",
    re.I,
)
_PUSHBACK_HEAD_RE = re.compile(
    r"^(?:(?:không|hông|chưa|đâu|ôi|ui|ủa|ơ|à|trời|này|ơi|ê|bạn\s+ơi|r1\s+ơi|robot\s+ơi)[\s,!.]*){0,3}"
    r"(?:"
    r"(?:bạn|em|con|mày|r1|robot)\s+(?:nói|trả\s+lời|tính|đếm|đọc|nhớ|nghe|hiểu|nhận|đoán|tra)?\s*(?:bị\s+)?(?:sai|nhầm|lộn|trật|lệch|chưa\s+đúng|không\s+đúng|chưa\s+chuẩn|không\s+chuẩn)"
    r"|(?:nói|trả\s+lời|tính|đếm|đọc|nhớ|nghe|hiểu|nhận|đoán|tra)\s+(?:bị\s+)?(?:sai|nhầm|lộn|trật|lệch)\s*(?:rồi|mất\s+rồi|bét|bét\s+rồi|lất|quá)?"
    r"|(?:bị\s+)?(?:sai|nhầm|lộn|trật)\s*(?:rồi|mất\s+rồi|bét(?:\s+rồi)?|lất(?:\s+rồi)?|lắm(?:\s+rồi)?|quá(?:\s+rồi)?|hết\s+rồi)"
    r"|(?:ý\s+(?:mình|tôi|tui|em|anh|chị|cô|chú|bác|con)\s+)?(?:không|chưa|đâu(?:\s+có)?|chẳng)\s+(?:đúng|chuẩn|phải\s+(?:vậy|thế|thế\s+này|cái\s+đó|cái\s+này))"
    r"|chưa\s+(?:đúng|chuẩn|trúng)(?:\s+(?:đâu|rồi|nè|nha|nhé|ạ))?"
    r"|không\s+(?:đúng|chuẩn)(?:\s+(?:đâu|rồi|nè|nha|nhé|ạ))?"
    r"|đâu\s+(?:có\s+)?(?:đúng|phải\s+(?:vậy|thế))(?:\s+đâu)?"
    r"|sai\s+(?:với\s+ý|ý)"
    r")"
    r"(?:\s+(?:rồi|mất\s+rồi|đâu|nè|nha|nhé|ạ|đấy|đó|á|à|cơ|mà|bạn\s+ơi|ơi|r1\s+ơi))*"
    r"(?:[\s,.:;!?…–—-]+(.*))?$",
    re.I | re.S,
)
_EMPTY_PUSHBACK_TAIL_RE = re.compile(
    r"^(?:đâu|rồi|nè|nha|nhé|ạ|ơi|bạn\s+ơi|r1\s+ơi|đấy|đó|à|á|mà|cơ|nhỉ|thôi|luôn|hết|hết\s+rồi|mất\s+rồi|nữa|lại|làm\s+lại|xem\s+lại|kiểm\s+lại|kiểm\s+tra\s+lại|sửa\s+lại|nói\s+lại|trả\s+lời\s+lại|cho\s+đúng|đi|đi\s+nào|với|giúp|giúp\s+(?:mình|tôi|em|con|cô|chú|bác))[\s,.:;!?…]*$",
    re.I,
)
_PUSHBACK_COUNT_RETRY_RE = re.compile(
    r"\b(?:đếm\s+lại|nhìn\s+lại|coi\s+lại|soi\s+lại|quan\s+sát\s+lại)\b",
    re.I,
)

_PUSHBACK_ACK_PREFIXES = (
    "Ồ xin lỗi {call}, ",
    "À {self_w} nhầm mất rồi, ",
    "Cảm ơn {call} nhắc ngay nha, ",
    "Ơ để {self_w} sửa lại liền, ",
    "Ủa vậy hả, {self_w} kiểm lại theo ý {call} đây: ",
    "Dạ {self_w} nhận lỗi nhé, ",
)

_PUSHBACK_FACT_POOL = (
    "Ồ, {self_w} xin lỗi nha — {call} thấy chỗ nào chưa khớp vậy? {call_cap} nhắc rõ tên hội hoặc mục cần hỏi để {self_w} tra lại bản chính thức nhé.",
    "Ơ, cảm ơn {call} nhắc {self_w} kiểm lại cho chắc! {call_cap} đang hỏi sự kiện nào hay thông tin nào để {self_w} xem lại ngay nè?",
    "Vậy là {self_w} có thể tra nhầm mục rồi. {call_cap} chỉ rõ giúp {self_w} phần chưa đúng để {self_w} đối chiếu lại, hoặc nhờ ban tổ chức xác nhận cho chuẩn nha.",
    "Ủa, thế thông tin {call} đang cần là phần khác à? {call_cap} nói ngắn lại giúp {self_w}, {self_w} không dám đoán bừa đâu.",
)
_PUSHBACK_COUNT_POOL = (
    "Ơ, chắc góc nhìn vừa rồi của {self_w} bị sót rồi! {call_cap} muốn {self_w} đếm lại ngay bây giờ không?",
    "Ôi xin lỗi {call}, ánh sáng hoặc góc đứng có thể làm {self_w} nhìn lệch. {call_cap} đứng gọn chút rồi bảo {self_w} đếm lại nhé?",
    "Cảm ơn {call} nhắc nhé, {self_w} không dám khẳng định số cũ nữa đâu. Khi nào sẵn sàng, {call} nói 'đếm lại' để {self_w} xem kỹ hơn nha.",
    "Ủa {self_w} nhìn nhầm à? Để {self_w} rút lại số vừa rồi — {call} muốn {self_w} đếm lại người hay ngón tay đây?",
)
_PUSHBACK_MATH_POOL = (
    "Ôi, {self_w} có thể nghe lệch mất một con số rồi! {call_cap} đọc lại gọn phép tính giúp {self_w} nha, lần này {self_w} tính chậm và kỹ lại.",
    "Xin lỗi {call} nhé, để {self_w} kiểm lại từ đầu. {call_cap} cho {self_w} nghe lại các số và phép tính muốn làm được không?",
    "Ủa vậy hả, chắc {self_w} lộn bước tính rồi! {call_cap} đang muốn giữ số nào và cộng, trừ, nhân hay chia vậy?",
    "Cảm ơn {call} bắt lỗi kịp nha! {call_cap} đọc số hoặc đáp án {call} tính ra giúp {self_w}, mình đối chiếu lại cho chuẩn nè.",
)
_PUSHBACK_MEMORY_POOL = (
    "Xin lỗi {call}, {self_w} nhớ nhầm mất rồi! {call_cap} nhắc lại đúng giúp {self_w} nha.",
    "Ôi {self_w} xin lỗi, chắc {self_w} nghe lộn rồi. {call_cap} nói lại tên hoặc điều {call} muốn {self_w} nhớ nhé?",
    "Cảm ơn {call} đính chính liền nha! Đúng ra {self_w} nên gọi hoặc nhớ là gì nhỉ?",
)
_PUSHBACK_GESTURE_POOL = (
    "Ồ, {self_w} làm chưa đúng ý {call} rồi. {call_cap} muốn {self_w} vẫy tay, thả tim, bắt tay hay tạo dáng kiểu khác nè?",
    "Xin lỗi {call}, chắc {self_w} hiểu nhầm động tác! {call_cap} nói rõ lại cử chỉ {call} muốn xem nhé.",
    "Ơ vậy là lệch sóng mất rồi — {call} bảo lại tên động tác để {self_w} xem có làm được không nha.",
)
_PUSHBACK_GENERAL_POOL = (
    "Ồ, {self_w} xin lỗi nha, chắc {self_w} hiểu trật ý {call} rồi. {call_cap} nói rõ hơn một chút giúp {self_w} được không?",
    "Ơ, {self_w} nhầm chỗ nào thế {call}? {call_cap} chỉnh giúp {self_w} để lần này {self_w} đáp cho chuẩn nha.",
    "Ôi chết, {self_w} bắt sóng lệch mất rồi! Đúng ra {call} muốn nói hay hỏi chuyện gì nhỉ?",
    "Cảm ơn {call} nhắc ngay nha! Vậy {call} sửa lại giúp {self_w} ý đúng là sao nhé?",
    "Dạ, {self_w} xin lỗi {call}, chắc {self_w} nghe chưa tới ý. {call_cap} nhắc chậm giúp {self_w} lại câu hỏi nha.",
    "Hì, bị {call} bắt bài rồi! {self_w} làm lại nha — {call} muốn {self_w} trả lời theo hướng nào đây?",
)
_PUSHBACK_REPEAT_POOL = (
    "Ủa vẫn chưa trúng à, {self_w} ngại quá! {call_cap} nói thẳng ý chính hoặc đáp án giúp {self_w} nha, {self_w} theo đúng ý {call} luôn.",
    "Ôi {self_w} lại lệch tiếp rồi, xin lỗi {call} nhiều nha! {call_cap} gợi ý ngắn một câu thôi để {self_w} bám đúng ý {call} nhé.",
    "Thật sự xin lỗi {call}, {self_w} chưa bắt đúng ý {call} sau hai lần liền. {call_cap} chia nhỏ từng ý giúp {self_w} được không?",
)


def _pick_non_repeating(pool: tuple[str, ...], state: DialogueState, fmt: dict[str, str], turn: int) -> str:
    n = len(pool)
    start = (turn + state.pushback_streak) % n
    for off in range(n):
        cand = pool[(start + off) % n].format(**fmt)
        if cand != state.last_pushback_reply:
            return cand
    return pool[start].format(**fmt)


def split_user_pushback(text: str) -> tuple[bool, str]:
    """Detect user pushback on the robot's previous answer.

    Returns ``(matched, inline_tail)`` where ``inline_tail`` is non-empty only when
    the speaker provided a substantive follow-up/correction clause right after the pushback.
    Excludes user self-corrections ("mình nói sai rồi") and questions/safety handled elsewhere.
    """
    raw = (text or "").strip()
    if not raw:
        return False, ""
    if _USER_SELF_BLAME_RE.search(raw):
        return False, ""
    m = _PUSHBACK_HEAD_RE.match(raw)
    if not m:
        return False, ""
    tail = (m.group(1) or "").strip()
    if not tail:
        return True, ""
    if _EMPTY_PUSHBACK_TAIL_RE.match(tail):
        return True, ""
    # If the user explicitly asks to recount right after pushback, pass it through
    if _PUSHBACK_COUNT_RETRY_RE.search(tail):
        return True, tail
    # Ignore trivial filler words
    words = re.findall(r"[^\W_]+", tail, re.UNICODE)
    if len(words) < 2 and not re.search(r"\d", tail):
        return True, ""
    tail = re.sub(r"\s+(?:cơ\s+mà|cơ|đấy|chứ|nè|nha|nhé|ạ)[!.?]*$", "", tail, flags=re.I).strip()
    return True, tail


def pushback_ack_prefix(state: DialogueState, turn: int) -> str:
    call = state.call_user()
    self_w = state.robot_self()
    fmt = {"call": call, "call_cap": call.capitalize(), "self_w": self_w, "self_cap": self_w.capitalize()}
    return _PUSHBACK_ACK_PREFIXES[(turn + state.pushback_streak) % len(_PUSHBACK_ACK_PREFIXES)].format(**fmt)


def natural_pushback_reply(state: DialogueState, turn: int) -> str:
    """Choose a diverse, context-aware, non-repeating response when told the robot was wrong."""
    call = state.call_user()
    self_w = state.robot_self()
    fmt = {"call": call, "call_cap": call.capitalize(), "self_w": self_w, "self_cap": self_w.capitalize()}
    state.pushback_streak += 1
    act = state.last_speech_act or ""
    if state.pushback_streak >= 2:
        pool = _PUSHBACK_REPEAT_POOL
    elif act in ("fact_lookup", "fact_verify", "which_event"):
        pool = _PUSHBACK_FACT_POOL
    elif act in ("count_now", "count_past", "obs_now", "obs_past"):
        pool = _PUSHBACK_COUNT_POOL
    elif act in ("math", "sum", "number"):
        pool = _PUSHBACK_MATH_POOL
    elif act in ("memory_get", "memory_set"):
        pool = _PUSHBACK_MEMORY_POOL
    elif act == "gesture":
        pool = _PUSHBACK_GESTURE_POOL
    else:
        pool = _PUSHBACK_GENERAL_POOL
    reply_text = _pick_non_repeating(pool, state, fmt, turn)
    state.last_pushback_reply = reply_text
    return reply_text
