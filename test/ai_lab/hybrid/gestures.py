"""Recognize explicit Vietnamese gesture requests in a speech transcript."""

from __future__ import annotations

import re
from unicodedata import normalize


AFTER = {
    "wave": "Chào cả nhà nha!",
    "heart": "Tặng bạn một trái tim nè!",
    "handshake": "Rất vui được gặp bạn nha!",
    "cool_pose": "Chụp tấm hình nha!",
    "determined": "Cố lên nào!",
    "give_gift": "Một món quà dành cho bạn nè!",
}
AFTER_SAY = {
    "wave": (
        "Chào cả nhà nha!",
        "Xin chào bạn, vui quá trời luôn!",
        "Chào bạn nhé, hôm nay mình chơi vui nha!",
    ),
    "heart": (
        "Tặng bạn một trái tim nè!",
        "Thả tim cho bạn thật to nha!",
        "Một trái tim xinh gửi tới bạn nè!",
    ),
    "handshake": (
        "Rất vui được gặp bạn nha!",
        "Bắt tay làm quen nào, vui quá!",
        "Chào bạn mới nhé, mình rất vui được gặp bạn!",
    ),
    "cool_pose": (
        "Chụp tấm hình nha!",
        "Một hai ba, cười tươi nào!",
        "Tạo dáng xong rồi, chụp nhanh kẻo hết ngầu nha!",
    ),
    "determined": (
        "Cố lên nào!",
        "Quyết tâm hết mình nha bạn!",
        "Mình làm được mà, cố lên nhé!",
    ),
    "give_gift": (
        "Một món quà dành cho bạn nè!",
        "Tặng bạn món quà nhỏ, mong bạn thích nha!",
        "Mình gửi quà cho bạn nè, vui nhé!",
    ),
}


def after_say(gesture_id: str, turn: int = 0) -> str:
    options = AFTER_SAY.get(gesture_id)
    return options[turn % len(options)] if options else AFTER.get(gesture_id, "")
CHOOSE = "Bạn muốn mình vẫy tay, thả tim hay bắt tay nào?"

_GESTURES = {
    "wave": r"(?:giơ tay )?v[ẫẩ]y (?:v[ẫẩ]y )?(?:(?:cái )?tay|chào)|vay tay(?: chao (?:tui minh|minh|ca nha|moi nguoi|ban|be|em|con|co chu|\w+(?: \w+)?)(?: (?:di|nha|nhe|nao|ne)(?: (?:ban|em|con|nha|nhe|oi|ơi)){0,2})?)?(?=$| (?:chao|chào|di|đi|nha|nhe|nhé|nào|nao|nè|ne)\b)",
    "heart": r"(?:(?:làm|lam) (?:động tác|dong tac) )?(?:thả|tha|bắn|làm) tim|(?:làm|tạo) (?:(?:một|hình|dấu) )?(?:trái|quả) tim(?: bằng tay)?",
    "handshake": r"(?:đưa tay (?:ra )?)?bắt tay",
    "cool_pose": r"(?:khoanh tay )?(?:tạo|làm) (?:một )?dáng(?: (?:(?:thật|thiệt|cực|siêu) )?(?:ngầu|chất(?: chơi)?))?",
    "determined": r"giơ nắm (?:tay|đấm)(?: lên)?(?: quyết tâm)?|(?:thể hiện|làm động tác) quyết tâm|quyết tâm lên|quyết tâm(?= (?:cùng|(?:để )?chụp (?:ảnh|hình))\b)",
    "give_gift": r"(?:đưa (?:hai )?tay )?(?:làm động tác )?(?:gửi tặng|tặng|đưa|trao) (?:(?:một )?(?:món|hộp|phần) )?quà",
    "choose": r"giơ tay(?: lên)?|đọ tay|làm (?:một )?động tác gì(?: đó)?(?= đi\b)",
}
_ACTION = "|".join(f"(?P<{name}>{pattern})" for name, pattern in _GESTURES.items())
_ROBOT = r"rô bốt|robot|bạn"
_ADDRESS = rf"(?:{_ROBOT}|em|con|cháu) ơi"
_CALLOUT = rf"{_ADDRESS}|(?:này|nè) (?:{_ADDRESS})|này|nè|ơi|à thì|một hai ba|1 2 3|ê|cố lên"
_LEAD = rf"{_CALLOUT}|nào"
_INVITE = r"(?:lại đây|cho (?:mình|tôi|tui|tau|con|cháu|em|bé|ông|bà|anh|chị|bác|cô|chú)) (?=bắt tay\b)"
_PREFIX = rf"(?:(?:{_LEAD}) )*(?:(?:{_ROBOT}|mình(?= bắt tay\b)) )?(?:có thể )?(?:{_INVITE})?"
_HEAD = re.compile(rf"{_PREFIX}(?:{_ACTION})\b")
_POLITE = r"được (?:không|hông|hong|hem|chứ|khum)"
_PARTICLE = r"đi|nào|nha|nhé|nhe|nghe|nghen|hen|nè|coi|một cái|một phát|chút|cái|mô|với|thôi"
_END = rf"(?:{_PARTICLE}|{_POLITE})(?: (?:con|em|cháu|ạ|{_ROBOT}|{_PARTICLE}))*"
_RECIPIENT = re.compile(r"\b(?:cho|với|cùng|gửi tặng|gui tang|gởi tới|gửi tới|tặng|gửi|gởi) \w|\b(?:giúp|giùm|dùm|hộ)\b")
_GROUP_RECIPIENT = re.compile(r"\b(cho|với|cùng) mấy (?=(?:đứa|bé|bạn|em|cháu|người|anh|chị|cô|chú)\b)")
_ONLINE = re.compile(r"\b(?:(?:trên|lên|qua) (?:mạng|facebook|tiktok|instagram|zalo)|"
                     r"(?:vào|cho|dưới) (?:(?:cái|một) )?(?:bài (?:viết|đăng)|bình luận|story))\b")
_REFUSAL = r"đừng|chớ|thôi khỏi|khỏi|không cần|không được|chưa cần|thôi(?!\s*$)"
_VETO = re.compile(
    rf"\b(?:{_REFUSAL}|gì|chi|ai|đâu|sao|bao nhiêu|bao lâu|mấy|vậy|hả|à|ư|nhỉ|"
    r"(?:lúc|khi|tay|bên|kiểu|cách|khách|người|món|thế) nào|không|hông|hong|hem|khum|"
    r"đã|đang|sẽ|sắp|chưa|vừa mới|xong|rồi|hồi nãy|lúc nãy|khi nãy|hôm qua|"
    r"ngày mai|ngày kia|tuần sau|lát nữa|chút nữa|tí nữa|"
    r"bảo|dặn|nói rằng|theo lời|kể chuyện|câu chuyện|ví dụ|"
    r"nếu|giả sử|trừ khi|miễn là|thì|là|dừng|ngừng|"
    r"quá|ghê|thật đấy|lắm|đáng sợ|(?:có|bị) đau|có cần|mất phí|gồm|"
    r"(?:và|rồi) (?:mẹ|ba|bố|ông|bà|bé|con|tôi|mình) (?:tự|vỗ tay|cười|làm theo|chạy))\b"
)
_VOICE = re.compile(
    rf"(?:cười|reo vui|chúc mừng|(?:rất )?vui (?:khi )?được gặp (?:bạn|em|con|cả nhà|mọi người)"
    rf"|(?:(?:một hai ba|1 2 3) )?chụp (?:tấm |một tấm )?(?:ảnh|hình)(?: cùng (?:nhau|mình|con|bé|cả nhà))?)(?: {_END})?"
)
_PHRASES = "|".join(_GESTURES.values())
_NEXT = rf"{_PREFIX}(?:{_PHRASES}|{_REFUSAL})|cười|reo vui|chúc mừng"
_SPLIT = re.compile(rf" *(?:(?:,+ *)?\b(và|với|hoặc|hay|rồi|sau đó) +|,+ *)(?=(?:{_NEXT})\b)")
_CORRECTION = re.compile(r"\bà *,? *không\b|,+ *(?:thôi|không) *,+")
_GREETING = re.compile(rf"(?:{_PREFIX})chào (?:em bé|các bé|cả nhà|mọi người|bé|bạn) (?:đi(?: (?:con|em|cháu|{_ADDRESS}|nha|nhé|nào|nè))*|{_POLITE})")
_ACTION_START = re.compile(rf"\b(?:{_PHRASES})\b")
_TRAILING_CUE = re.compile(rf"\b{_END}$")
_DECLINE = re.compile(rf"{_PREFIX}(?:thôi )?(?:{_REFUSAL}) ")


def _gesture(clause: str) -> str | None:
    match = _HEAD.match(clause)
    if not match:
        return "wave" if _GREETING.fullmatch(clause) else None
    gesture = next(name for name in _GESTURES if match[name] is not None)
    prefix = clause[:match.start(gesture)]
    tail = clause[match.end():].strip()
    tail = re.sub(rf" *,+ *(?={_END}$)| *,+ *(?:{_ADDRESS})$", " ", tail).strip()
    cue = _TRAILING_CUE.search(tail)
    modal_question = re.search(r"\b(?:không|hông|hong|hem|khum)$", tail) if "có thể " in prefix else None
    # Only a polite question at the end can exempt its negative word from the veto.
    polite = cue if cue and re.match(_POLITE, cue[0]) else modal_question
    checked = _GROUP_RECIPIENT.sub(r"\1 ", tail[:polite.start()] if polite else tail)
    if _VETO.search(checked) or re.match(r"có\b", tail):
        return None
    if "," in tail or _ACTION_START.search(tail) or re.match(r"(?:ôm|hôn)\b", tail):
        return None
    if gesture == "handshake" and re.match(r"(?:vào|làm (?!quen\b)|làm$|chụp (?:ảnh|hình))\b", tail):
        return None
    if gesture == "heart" and _ONLINE.search(tail):
        return None
    if match[gesture] == "quyết tâm" and not re.fullmatch(
            rf"(?:cùng (?:con|em|cháu|bé|mình|tôi|bạn|cả nhà|mọi người)|(?:để )?chụp (?:ảnh|hình))(?: {_END})?", tail):
        return None
    if gesture == "give_gift" and re.match(r"(?:(?:ra|lại|qua|về|tới|đến) )?đây\b", tail):
        return None
    if re.search(r"(?<!cho )\bmình $", prefix) and not re.search(r"\b(?:nhé|nha|nào|nhe)$", tail):
        return None
    if not tail or modal_question or cue or _RECIPIENT.search(tail) or (gesture == "cool_pose" and re.search(r"\bchụp (?:ảnh|hình)\b", tail)):
        return gesture if len(tail.split()) <= 10 else None
    return None


_CAPABILITY = re.compile(
    rf"(?:(?:{_ROBOT}) )?(?:có thể|có biết|biết) (?:{_ACTION})\b.* (?:không|hông|hong|hem|khum)"
)


def asks_capability(text: str) -> bool:
    """A question about what the robot can do, with no gesture proposal."""
    said = normalize("NFC", text.lower()).strip().rstrip("?.!")
    return bool(_CAPABILITY.fullmatch(" ".join(said.split())))

def read(text: str) -> str | None:
    """Return the requested gesture, a request to choose, or None."""
    if asks_capability(text) or re.search(r'["“”«»]|^\s*\'.*\'\s*$', text):
        return None
    text = re.sub(r"[.!?;]+", ",", normalize("NFC", text.lower()))
    text = re.sub(r"[^\w,]+", " ", text).strip(" ,")
    text = re.sub(rf"(^nào|\b(?:{_CALLOUT})) *,+ *", r"\1 ", text)
    text = re.sub(r"\b(v[ẫẩ]y tay) *,+ *(?=chào\b)", r"\1 ", text)
    for phrase in _CORRECTION.split(text):
        gestures = set()
        declined = False
        parts = _SPLIT.split(phrase) + [None]
        for clause, join in zip(parts[::2], parts[1::2]):
            clause = clause.strip(" ,")
            refusal = _DECLINE.match(clause)
            if refusal and not declined:
                refused = re.sub(r" nữa$", "", clause[refusal.end():])
                # ASR may omit the pause before the replacement request.
                if not _gesture(refused):
                    for action in _ACTION_START.finditer(refused, 1):
                        if _gesture(refused[:action.start()].strip()) and _TRAILING_CUE.search(refused):
                            if replacement := _gesture(refused[action.start():]):
                                gestures.add(replacement)
                                break
                    else:
                        return None
                declined = True
            elif not declined:
                if gesture := _gesture(clause):
                    gestures.add(gesture)
                elif clause and not _VOICE.fullmatch(clause):
                    return None
            declined = declined and join is not None
    return "choose" if len(gestures) > 1 else next(iter(gestures), None)
