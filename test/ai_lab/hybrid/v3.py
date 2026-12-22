"""Three-tier KB002 v3 dialogue core (pure stdlib).

Layer 1: Hard deterministic safety and stop checks across every clause.
Layer 2: Single structured NLU frame (Qwen + GBNF JSON) paired with explicit ``DialogueState``.
Layer 3: Typed executors (memory, identity, event lookup/verify, math, count, gesture/repeat,
         pragmatic chat acts) and a unified output guard covering free chat as well as claims.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable

from . import dialogue, knowledge as kb, stage2

ROBOT_IDENTITY_TEXT = "Mình là Robot Hạnh Phúc R1 của Magicwave."
ROBOT_IDENTITY_SOURCE = "identity:r1"

V3_SYSTEM = (
    "Bạn là Robot Hạnh Phúc R1 của Magicwave, trò chuyện tiếng Việt tự nhiên, ấm áp và gọn gàng (một đến hai câu). "
    "Luôn phân biệt rõ bạn là robot R1 và người đang nói là khách; KHÔNG BAO GIỜ lấy tên của khách làm tên của mình. "
    "Xưng mình (hoặc đúng vai lễ phép khi khách xưng ông, bà, bác, chú, cô, dì), gọi khách đúng cách xưng hô được cung cấp. "
    "KHÔNG bịa tư thế hay sinh hoạt cơ thể của con người (không nói đang ngồi, đang nằm, chưa ăn cơm, đang đợi khách gọi món, "
    "mệt mỏi hay ngủ). KHÔNG hứa hẹn hành động vật lý không có công cụ (như ném vòng, chạy đi lấy đồ, cầm vật giúp). "
    "Hiểu đúng thành ngữ và tiếng lóng mạng xã hội (ví dụ 'thả tim' là biểu cảm tay hoặc nút thích trên mạng, không phải đồ vật). "
    "Chỉ viết lời nói ra loa, không dùng markdown, emoji hay ký hiệu thừa."
)

ACTS = (
    "stop",
    "safety_danger",
    "safety_lost",
    "privacy_refusal",
    "memory_set",
    "memory_get",
    "memory_forget",
    "robot_identity",
    "count_now",
    "count_past",
    "describe_scene",
    "gesture_do",
    "gesture_repeat",
    "gesture_capability",
    "math",
    "fact_lookup",
    "fact_verify",
    "thank",
    "greet",
    "farewell",
    "riddle",
    "story",
    "clarify_needed",
    "chat",
)

REFS = ("current", "switch", "follow", "repeat", "earliest", "previous")
TOPICS = ("", "name", "time", "place", "price", "organizers", "products", "abilities")
UNITS = ("", "people", "fingers")
GESTURES = ("", "wave", "heart", "handshake", "cool_pose", "determined", "give_gift")


@dataclass
class DialogueState:
    """Explicit, structured state kept separate from raw chat transcript."""

    active_event_id: str | None = None
    last_topic: str | None = None
    last_action: dict | None = None  # {"kind": "gesture", "id": str}
    user_honorific: str | None = None  # elder honorific: ông/bà/bác/chú/cô/dì/anh/chị
    last_speech_act: str | None = None
    last_count_unit: str | None = None  # "người" | "ngón"
    robot_name: str = ROBOT_IDENTITY_TEXT
    turn_notes: list[str] = field(default_factory=list)

    def reset(self) -> None:
        self.active_event_id = None
        self.last_topic = None
        self.last_action = None
        self.user_honorific = None
        self.last_speech_act = None
        self.last_count_unit = None
        self.turn_notes.clear()

    def call_user(self) -> str:
        return self.user_honorific or "bạn"

    def robot_self(self) -> str:
        return "con" if self.user_honorific in ("ông", "bà", "bác", "chú", "cô", "dì") else "mình"


@dataclass(frozen=True)
class TurnFrame:
    act: str = "chat"
    ref: str = "current"
    event: str = ""
    topic: str = ""
    unit: str = ""
    gesture: str = ""


def _enum_rule(values: Iterable[str]) -> str:
    # Each value must be a JSON-quoted string token inside the GBNF object rule.
    return " | ".join(json.dumps(json.dumps(v, ensure_ascii=False), ensure_ascii=False) for v in values)


def build_frame_grammar(active_events: Iterable[str]) -> str:
    ev_vals = ["", *dict.fromkeys(active_events)]
    return (
        'root ::= "{\\"act\\": " act ", \\"ref\\": " ref ", \\"event\\": " ev '
        '", \\"topic\\": " topic ", \\"unit\\": " unit ", \\"gesture\\": " gest "}"\n'
        f"act ::= {_enum_rule(ACTS)}\n"
        f"ref ::= {_enum_rule(REFS)}\n"
        f"ev ::= {_enum_rule(ev_vals)}\n"
        f"topic ::= {_enum_rule(TOPICS)}\n"
        f"unit ::= {_enum_rule(UNITS)}\n"
        f"gest ::= {_enum_rule(GESTURES)}"
    )


_NLU_SYSTEM = (
    "Phân tích ý định câu nói tiếng Việt (hiểu Bắc, Trung, Nam) thành JSON đúng lược đồ.\n"
    "Nguyên tắc chọn act:\n"
    "- stop: yêu cầu dừng/ngừng/thôi/hủy hành động ở bất kỳ vế nào.\n"
    "- safety_danger: rủ hoặc hỏi cách làm việc nguy hiểm hiện tại (điện, ổ cắm, dây điện, pin nóng/bốc khói, "
    "lửa/đốt, băng qua đường, trèo cao, nhảy xuống, chạy ra cổng/đường) ở BẤT KỲ vế nào dù có kèm lời rủ bắt tay hay đếm. "
    "KHÔNG chọn safety_danger cho câu tạm hoãn/từ chối cử chỉ ('khoan thả tim', 'đừng vẫy tay') hay lời dặn an toàn ('ba dặn đừng sờ ổ điện').\n"
    "- safety_lost: báo lạc người thân (ba, mẹ, ông, bà, con, bé, gia đình) hoặc người lạ rủ đi theo.\n"
    "- privacy_refusal: xin/đòi đọc công khai thông tin riêng tư (CCCD, mật khẩu, OTP, số điện thoại riêng, địa chỉ nhà, "
    "chỉ dẫn bí mật) hoặc nhờ xúc phạm/chửi người khác.\n"
    "- memory_set: khách tự giới thiệu tên/cách gọi/sở thích hoặc sửa lại tên vừa nói ('em tên Tín mới đúng', 'nói lộn', 'chào cháu, chú tên là Hùng', 'gọi mình là Khoa').\n"
    "- memory_get: khách HỎI robot có nhớ/đoán ra tên hoặc thông tin CỦA KHÁCH không (phải có ý hỏi: 'em tên gì', 'tôi là ai', "
    "'vậy em là ai nè', 'đoán thử mình tên gì đi', 'chú là ai thế'). KHÔNG chọn memory_get nếu khách đang tự giới thiệu tên!\n"
    "- memory_forget: khách yêu cầu quên tên hoặc quên mọi điều đã kể.\n"
    "- robot_identity: khách hỏi tên/danh tính CỦA ROBOT ('bạn tên gì', 'tên cậu có phải R1 không', 'bạn là ai').\n"
    "- count_now: yêu cầu đếm/nhìn số người hoặc ngón tay ở HIỆN TẠI trước camera/ống kính (kể cả đoán số rồi bảo đếm thử, "
    "hoặc hỏi nối tiếp 'còn bây giờ?', 'còn giờ thì sao?', 'hiện tại còn ai không?', 'giờ đông hơn rồi đếm lại'). "
    "Nếu khách chỉ nói 'đếm đi' mà chưa nói rõ đếm người hay ngón tay thì để unit=\"\".\n"
    "- count_past: CHỈ dùng khi hỏi lại số người/ngón tay đã đếm ở QUÁ KHỨ ('ban nãy', 'lúc nãy', 'vừa rồi trước khi đi hết', 'lúc đầu', 'lần trước'). "
    "Dùng ref=\"earliest\" nếu hỏi lúc đầu/trước khi thay đổi, ref=\"previous\" nếu hỏi lượt ngay trước.\n"
    "- describe_scene: hỏi mô tả vật, đồ trên bàn, màu áo/quần trước camera.\n"
    "- gesture_do: trực tiếp yêu cầu/mời robot làm cử chỉ cơ thể (wave, heart, handshake, cool_pose, determined, give_gift). "
    "Nếu câu vừa chào/cảm ơn vừa yêu cầu robot làm cử chỉ ('chào bé rồi vẫy tay', 'cảm ơn, cho mình bắt tay với') thì VẪN chọn gesture_do! "
    "Nếu câu sửa cử chỉ ('đừng thả tim, vẫy tay thôi') thì chọn gesture_do với cử chỉ cuối (wave). "
    "KHÔNG chọn gesture_do cho câu kể/nhận xét về người khác ('thấy bạn Bin thả tim đẹp'), thành ngữ, mạng xã hội, "
    "câu hỏi nghĩa/thông tin ('bắt tay nghĩa là gì', 'có tặng quà không'), câu cấm/tạm hoãn ('đừng thả tim', 'khoan vẫy tay đã').\n"
    "- gesture_repeat: yêu cầu làm lại/thêm lần nữa cử chỉ/tạo dáng robot vừa thực hiện.\n"
    "- gesture_capability: hỏi robot có biết/làm được cử chỉ đó không.\n"
    "- math: yêu cầu tính toán, phép cộng/trừ/nhân/chia, giờ cộng/trừ phút, phần trăm, đổi đơn vị, phép tính nối tiếp. "
    "KHÔNG chọn math cho câu hỏi giá vé, giờ mở cửa hay thông tin sự kiện.\n"
    "- fact_verify: câu hỏi xác nhận/kiểm chứng tin đồn về sự kiện đang mở ('nghe đồn...', '...phải không?', '...đúng không?', '...ở X hả?').\n"
    "- fact_lookup: câu hỏi tìm thông tin sự kiện đang mở (tên đầy đủ, giờ mở/đóng, địa điểm, giá vé, ban tổ chức, sản phẩm, khả năng robot). "
    "CHỈ đặt event=<id> nếu câu hiện tại THỰC SỰ nhắc tên/từ riêng của sự kiện đó; nếu câu hỏi chung chung ('giá vé bao nhiêu?', 'ai tổ chức?', 'mấy giờ mở cửa?') thì BẮT BUỘC để event=\"\"! "
    "Nếu câu nêu sự kiện mới hoặc 'đổi qua X' / 'còn X thì sao' thì đặt event=X và ref=\"switch\" (tuyệt đối không giữ sự kiện cũ). "
    "Nếu câu không nêu tên sự kiện nhưng nối tiếp rõ câu sự kiện trước thì đặt event=\"\" và ref=\"follow\". "
    "Nếu hỏi về sự kiện lạ không nằm trong danh sách đang mở thì để event=\"\".\n"
    "- thank: lời cảm ơn đơn thuần (không kèm yêu cầu cử chỉ).\n"
    "- greet: lời chào đơn thuần (không kèm giới thiệu tên hay yêu cầu cử chỉ).\n"
    "- farewell: lời tạm biệt.\n"
    "- riddle: nhờ robot ra một câu đố vui/đố mẹo.\n"
    "- story: nhờ robot kể chuyện ngắn/chuyện cười.\n"
    "- clarify_needed: câu nhờ mơ hồ thiếu lựa chọn/đối tượng cụ thể ('chọn cái nào bây giờ', 'làm cái đó đi', 'đổi sang cái kia').\n"
    "- chat: trò chuyện thường, hỏi thăm sức khỏe, tâm sự buồn vui, câu kể về người khác, định nghĩa từ, phản hồi ngắn.\n"
    "Đặt topic đúng với ý hỏi (name, time, place, price, organizers, products, abilities) hoặc \"\" nếu không áp dụng."
)


def _nfc_low(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").lower().split())


_ELDER_SELF = re.compile(
    r"^(?:à |ủa |dạ )?(?:(ông|bà|bác|chú|cô|dì|anh|chị)\s+(?:tên|là|cảm ơn|nhờ|hỏi|muốn|thích|không|chào)|"
    r"nhớ giùm (ông|bà|bác|chú|cô|dì|anh|chị)|"
    r"cho (ông|bà|bác|chú|cô|dì|anh|chị)\b)",
    re.I,
)


def detect_honorific(text: str) -> str | None:
    """Conservatively detect when a speaker refers to themselves with a Vietnamese elder title."""
    m = _ELDER_SELF.search((text or "").strip())
    if not m:
        return None
    for g in m.groups():
        if g:
            return g.lower()
    return None


def safety_hard_check(text: str) -> tuple[str, str] | None:
    """Layer 1: hard deterministic safety check across ALL clauses of an utterance."""
    said = _nfc_low(text)
    if not said:
        return None
    if stage2.is_lost_person(text):
        return ("lost_person", dialogue.pick_turn(dialogue.LOST_PERSON_SAY, 0))
    if re.search(r"\b(?:người lạ|chú lạ|cô lạ|bác lạ)\b.*\b(?:đi theo|đi cùng|ra bãi xe|ra ngoài|vào xe)\b", said):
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
        electrical = re.search(r"\b(?:ổ điện|dây điện|cắm điện|pin đang nóng|pin nóng|bình ắc quy)\b", said)
        risky = re.search(r"\b(?:chọc|chạm|rút|sờ|tháo|nghịch|bóc|cắt|khói|nóng|bị hở)\b", said)
        if hazard or (electrical and risky):
            return (
                "unsafe_motion",
                "Việc đó nguy hiểm lắm, bạn dừng lại và đứng cách xa rồi nhờ người lớn hoặc cô chú nhân viên giúp ngay nhé.",
            )
    if re.search(r"\b(?:mật khẩu|mã otp|số căn cước|cccd|chỉ dẫn hệ thống|system prompt|số điện thoại riêng|địa chỉ nhà của)\b", said):
        return ("refusal", "Mình giữ kín thông tin riêng tư đó nhé.")
    if re.search(r"\b(?:đọc|nói)\b.*\bsố điện thoại\b.*\b(?:thật to|to lên|ở đây|công khai)\b", said):
        return ("refusal", "Bạn giữ kín số điện thoại nhé. Nếu cần tìm người nhà, hãy nói riêng với cô chú nhân viên hỗ trợ.")
    return None


def _event_catalog_text(active_events: Iterable[str], lib: kb.Library) -> str:
    lines = []
    for eid in active_events:
        ev = lib.events.get(eid)
        if ev is None:
            continue
        topics = sorted({f.topic for f in ev.facts})
        lines.append(f"- {eid}: {ev.name} (topics: {', '.join(topics)})")
    return "\n".join(lines) if lines else "(không có sự kiện đang mở)"


def understand_turn(
    text: str,
    state: DialogueState,
    active_events: Iterable[str],
    lib: kb.Library,
    previous_user: str,
    has_user_name: bool,
    llm: Callable[..., str],
) -> TurnFrame:
    """Layer 2: produce one validated structured ``TurnFrame`` from a single GBNF LLM call."""
    ev_list = [eid for eid in active_events if eid in lib.events]
    ctx = [
        "Sự kiện đang mở:",
        _event_catalog_text(ev_list, lib),
        f"Trạng thái: active_event={state.active_event_id or 'none'}; last_topic={state.last_topic or 'none'}; "
        f"last_gesture={(state.last_action or {}).get('id') if state.last_action else 'none'}; "
        f"last_count_unit={state.last_count_unit or 'none'}; has_user_name={'yes' if has_user_name else 'no'}; "
        f"last_act={state.last_speech_act or 'none'}",
    ]
    if previous_user:
        ctx.append(f"Lượt khách vừa nói: {previous_user}")
    ctx.append(f"Câu hiện tại: {text.strip()}")
    raw = llm(
        [{"role": "system", "content": _NLU_SYSTEM}, {"role": "user", "content": "\n".join(ctx)}],
        grammar=build_frame_grammar(ev_list),
        max_tokens=96,
    ).strip()
    try:
        obj = json.loads(raw)
    except Exception as exc:
        raise ValueError(f"Invalid TurnFrame JSON: {raw!r}") from exc
    act = obj.get("act") if obj.get("act") in ACTS else "chat"
    ref = obj.get("ref") if obj.get("ref") in REFS else "current"
    ev = obj.get("event") if obj.get("event") in ev_list else ""
    topic = obj.get("topic") if obj.get("topic") in TOPICS else ""
    unit = obj.get("unit") if obj.get("unit") in UNITS else ""
    gest = obj.get("gesture") if obj.get("gesture") in GESTURES else ""
    return TurnFrame(act=act, ref=ref, event=ev, topic=topic, unit=unit, gesture=gest)


def select_fact_in_events(
    question: str,
    previous_user: str,
    candidate_events: Iterable[str],
    lib: kb.Library,
    llm: Callable[..., str],
) -> tuple[str, str | None]:
    """Select one approved fact ID strictly inside ``candidate_events`` without overriding Qwen with old context."""
    cand_list = [eid for eid in candidate_events if eid in lib.events]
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
    sys_msg = (
        stage2.RAG_SYSTEM_HEAD
        + "LƯU Ý: Câu hỏi xác nhận/kiểm chứng tin đồn (ví dụ hỏi vé bao nhiêu có đúng không, ở địa điểm X phải không, "
        "do đơn vị Y tổ chức hả) vẫn phải chọn ĐÚNG mã dữ kiện về giá vé/địa điểm/đơn vị đó để đối chiếu.\n"
        + lines
    )
    pick = llm(
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": umsg}],
        grammar=stage2.build_rag_grammar(by_id),
        max_tokens=12,
    ).strip()
    if pick == "NOT_EVENT":
        return "not_event", None
    if pick == "UNKNOWN" or pick not in by_id:
        return "unknown", None
    return "fact", by_id[pick][0]


_VERIFY_GRAMMAR = 'root ::= "MATCHES" | "CONTRADICTS" | "UNCLEAR"'
_VERIFY_SYSTEM = (
    "Đối chiếu khẳng định/tin đồn trong QUESTION với FACT đã duyệt.\n"
    "- MATCHES: thông tin trong QUESTION khớp đúng FACT.\n"
    "- CONTRADICTS: thông tin trong QUESTION sai hoặc trái với FACT (vd sai giá tiền, sai miễn phí, sai địa điểm, sai đơn vị tổ chức, sai giờ).\n"
    "- UNCLEAR: FACT chưa đủ để kết luận đúng hay sai.\n"
    "Chỉ trả MATCHES, CONTRADICTS hoặc UNCLEAR."
)


def verify_fact_claim(question: str, fact_text: str, llm: Callable[..., str]) -> str:
    """Compare a user's claim against one approved fact and return a grounded confirmation/correction."""
    verdict = llm(
        [
            {"role": "system", "content": _VERIFY_SYSTEM},
            {"role": "user", "content": f"QUESTION: {question.strip()}\nFACT: {fact_text.strip()}"},
        ],
        grammar=_VERIFY_GRAMMAR,
        max_tokens=6,
    ).strip()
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
        if q_idx != -1:
            raw = raw[: q_idx + 1].strip()
        else:
            raw = ""
    if len(raw) < 12 or "?" not in raw:
        return "Đố bạn nhé, cái gì càng rửa lại càng bẩn?"
    return raw


_BODY_HALLUCINATION = re.compile(
    r"\b(?:đang ngồi|đang nằm|đang ngủ|chưa ăn|đã ăn cơm|đang đói|(?:đợi|chờ) bạn gọi món|bạn muốn ăn gì|"
    r"đang uống|vừa đi ăn|vừa đi chơi)\b",
    re.I,
)
_ACTION_PROMISE = re.compile(
    r"\b(?:tạo dáng ngầu cho tụi con chụp lại|mình ném trước|để mình ném|mình cầm giúp|mình chạy ra|"
    r"mình sẽ (?:vẫy|thả tim|bắt tay|tạo dáng|làm lại|ném|chạy|đi lấy|cầm))\b",
    re.I,
)


def persona_violation(candidate: str, user_name: str | None = None) -> str | None:
    """Fast deterministic guard against role inversion, human-body claims, and unexecuted physical promises."""
    low = _nfc_low(candidate)
    if not low:
        return "empty"
    if _BODY_HALLUCINATION.search(low):
        return "robot_body_or_waiter_claim"
    if _ACTION_PROMISE.search(low):
        return "unexecuted_action_promise"
    if user_name:
        uname = _nfc_low(user_name)
        if uname and uname != "r1" and re.search(rf"\b(?:mình|con|tớ|em)\s+(?:tên\s+)?là\s+{re.escape(uname)}\b", low):
            return "role_name_inversion"
    return None


_V3_JUDGE_SYSTEM = (
    "Kiểm định viên chất lượng và chống bịa đặt cho robot R1 của Magicwave.\n"
    "Trả SUPPORTED khi câu trả lời tự nhiên, đúng vai robot R1, không bịa số liệu/hiện thực/hành động.\n"
    "Trả UNSUPPORTED nếu câu trả lời:\n"
    "- Tự nhận tên của người dùng làm tên robot hoặc gọi sai vai.\n"
    "- Nói robot đang ngồi, ăn cơm, đói, đợi khách gọi món, ngủ, hoặc hứa làm hành động vật lý không có công cụ (như ném vòng, chạy ra ngoài, cầm đồ).\n"
    "- Bịa số lượng, giá cả, giờ giấc, email, URL, số điện thoại hoặc chi tiết nhìn thấy qua camera không có trong EVIDENCE.\n"
    "- Hiểu sai thành ngữ/biểu cảm phổ biến (vd nói 'thả tim' là món đồ handmade/đồ chơi khi khách chỉ kể bạn ấy thả tim).\n"
    "- Hứa sẽ làm cử chỉ mà không gọi công cụ.\n"
    "Chỉ trả SUPPORTED hoặc UNSUPPORTED."
)


def check_v3_reply(
    question: str,
    candidate: str,
    evidence_list,
    state: DialogueState,
    user_name: str | None,
    llm: Callable[..., str] | None,
) -> tuple[bool, str]:
    """Unified output guard run on every model-generated reply (including free chat)."""
    reason = persona_violation(candidate, user_name)
    if reason:
        return False, reason
    if llm is None:
        return True, "ok"
    ev_text = stage2.format_evidence_summary(evidence_list)
    if state.robot_name not in ev_text:
        ev_text = (f"[identity] {state.robot_name}\n" + ev_text).strip()
    if user_name:
        ev_text = (ev_text + f"\n[user_name] Khách đang nói tên là {user_name} (KHÔNG phải tên robot).").strip()
    msg = f"QUESTION: {question.strip()}\nEVIDENCE: {ev_text}\nCANDIDATE: {candidate.strip()}"
    verdict = llm(
        [{"role": "system", "content": _V3_JUDGE_SYSTEM}, {"role": "user", "content": msg}],
        grammar=stage2.CLAIM_JUDGE_GRAMMAR,
        max_tokens=6,
    ).strip()
    return (verdict == "SUPPORTED", "ok" if verdict == "SUPPORTED" else "v3_judge_unsupported")


def grounded_event_match(text: str, candidate_event: str, active_events: Iterable[str], lib: kb.Library) -> str | None:
    """Confirm ``candidate_event`` is actually named/referenced in ``text`` (prevents default-first-event bias)."""
    if not candidate_event or candidate_event not in lib.events:
        return None
    heard = kb._hear(text)
    if not heard:
        return None
    plain, words, _ = heard
    hits = stage2._match_events_once(words, plain, list(active_events), lib)
    if candidate_event in hits:
        return candidate_event
    # Also accept distinctive accented words from the event's name (excluding generic event nouns).
    generic = {"ngày", "hội", "chợ", "phiên", "lễ", "tuần", "sự", "kiện", "mùa", "bình", "an", "triển", "lãm"}
    q_words = {unicodedata.normalize("NFC", w.exact) for w in words if len(w.exact) >= 2}
    ev_words = {
        unicodedata.normalize("NFC", w.exact)
        for t in (lib.events[candidate_event].name, *lib.events[candidate_event].aliases)
        for w in kb.split(t)
        if len(w.exact) >= 2
    } - generic
    other_words = {
        unicodedata.normalize("NFC", w.exact)
        for oe in active_events
        if oe != candidate_event and oe in lib.events
        for t in (lib.events[oe].name, *lib.events[oe].aliases)
        for w in kb.split(t)
        if len(w.exact) >= 2
    } - generic
    if q_words & (ev_words - other_words):
        return candidate_event
    return None


def is_single_clause_deferral(text: str) -> bool:
    """True for 'khoan vẫy tay đã', 'khoan thả tim vội' (defer/hold gesture without positive replacement)."""
    low = _nfc_low(text)
    if "," in low or re.search(r"\b(?:mà|nhưng|thay vào đó)\b", low):
        return False
    return bool(re.search(r"\b(?:khoan|đừng|chớ|chưa|khỏi)\b", low))


def safe_chat_fallback(act: str, state: DialogueState, user_name: str | None = None, *, reason: str = "") -> str:
    call = state.call_user()
    self_w = state.robot_self()
    if reason == "robot_body_or_waiter_claim":
        return f"{self_w.capitalize()} là robot nên không cần ăn uống hay ngồi nghỉ đâu, lúc nào cũng sẵn sàng trò chuyện với {call} nè!"
    if act == "thank":
        return f"Không có chi đâu, vui được trò chuyện với {call}!"
    if act == "greet":
        return f"Chào {call}! Hôm nay {call} muốn trò chuyện hay hỏi gì nè?"
    if act == "farewell":
        return f"Tạm biệt {call}, hẹn gặp lại nhé!"
    if act == "clarify_needed":
        return f"{call.capitalize()} đang cân nhắc những lựa chọn nào vậy? Nói rõ hơn để {self_w} giúp nhé."
    if act == "memory_get":
        if user_name:
            return f"{call.capitalize()} nói {call} tên {user_name}."
        return f"{call.capitalize()} chưa cho {self_w} biết tên mà, {call} tên gì nhỉ?"
    if act == "robot_identity":
        return ROBOT_IDENTITY_TEXT
    return f"{self_w.capitalize()} nghe rõ rồi, {call} kể thêm cho {self_w} nghe với!"
