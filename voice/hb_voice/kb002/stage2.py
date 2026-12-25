"""Pure-stdlib Stage-2 Vietnamese normalization, safe math evaluation, GBNF prompts, and selectors.

No network, filesystem, or environment access belongs here. Callers inject their own
``llm(messages, *, grammar=None, max_tokens=...)`` callable from outside the lab runtime.
"""

from __future__ import annotations

import ast
import json
import operator
import re
from fractions import Fraction
from typing import Callable, Iterable
from unicodedata import normalize

from . import arithmetic, gestures, knowledge as kb

# ---- Self-correction and lost-person safety ----

_SELF_CORR = re.compile(
    r"(?:\b(?:à\s+không|à\s+quên|à\s+nhầm|à\s+lộn|à\s+khoan|ờ\s+khoan|à\s+à|ờ\s+ờ|"
    r"nhầm\s+rồi|lộn\s+rồi|quên\s+mất|"
    r"(?:mình|tui|tôi|em|anh|chị|cô|chú|bác|con|cháu)\s+(?:nói\s+|hỏi\s+)?(?:nhầm|lộn)|"
    r"ý\s+(?:mình|tui|tôi|con|em)\s+là|sửa\s+lại(?:\s+là)?|"
    r"à\s+thôi\s+hỏi|xin\s+lỗi\s*,\s*(?=của\b)|thôi\s+(?:đổi|chuyển)\s+(?:thành|sang)|"
    r"a\s+khong|a\s+quen|a\s+nham|a\s+lon|a\s+khoan|nham\s+roi|lon\s+roi|"
    r"(?:minh|tui|toi|em|anh|chi|co|chu|bac|con|chau)\s+(?:noi\s+|hoi\s+)?(?:nham|lon)|"
    r"y\s+(?:minh|tui|toi|con|em)\s+la|sua\s+lai(?:\s+la)?|"
    r"thoi\s+(?:doi|chuyen)\s+(?:thanh|sang))\b|\bkhoan\s*[,.…:]+)",
    re.I,
)

_UNACC_CORR_PAIRS = (
    (r"\ba\s+khong\b", "à không"),
    (r"\ba\s+quen\b", "à quên"),
    (r"\ba\s+nham\b", "à nhầm"),
    (r"\ba\s+lon\b", "à lộn"),
    (r"\ba\s+khoan\b", "à khoan"),
    (r"\bnham\s+roi\b", "nhầm rồi"),
    (r"\blon\s+roi\b", "lộn rồi"),
    (r"\by\s+minh\s+la\b", "ý mình là"),
    (r"\by\s+tui\s+la\b", "ý tui là"),
    (r"\by\s+toi\s+la\b", "ý tôi là"),
    (r"\by\s+con\s+la\b", "ý con là"),
    (r"\bsua\s+lai\s+la\b", "sửa lại là"),
    (r"\bsua\s+lai\b", "sửa lại"),
    (r"\bthoi\s+doi\s+thanh\b", "thôi đổi thành"),
    (r"\bthoi\s+doi\s+sang\b", "thôi đổi sang"),
    (r"\bthoi\s+chuyen\s+sang\b", "thôi chuyển sang"),
)

_STORY_OR_FICTION = re.compile(
    r"\b(?:truyện|truyen|cổ\s+tích|co\s+tich|kể\s+chuyện|ke\s+chuyen|"
    r"câu\s+chuyện|cau\s+chuyen|trong\s+phim|trong\s+sách|trong\s+sach|"
    r"ví\s+dụ|vi\s+du|giả\s+sử|gia\s+su|lạc\s+đường\s+trong\s+rừng)\b",
    re.I,
)

_LOST_PERSON = re.compile(
    r"(?:(?:ba|bố|bo|mẹ|me|má|ma|ông|ong|bà|anh|chị|chi|con)\s+(?:con|tui|mình|em)?\s*(?:đi\s+|di\s+)?(?:đâu\s+rồi|dau\s+roi|ở\s+đâu\s+rồi|o\s+dau\s+roi|đâu\s+mất|dau\s+mat)|"
    r"(?:không|khong|hông|hong|chẳng|chang|chưa|chua)\s+(?:tìm\s+|tim\s+|nhìn\s+|nhin\s+)?(?:thấy|thay)\s+(?:ba|bố|bo|mẹ|me|má|ma|ông|ong|bà|anh|chị|chi|người\s+nhà|nguoi\s+nha|gia\s+đình|gia\s+dinh)|"
    r"\b(?:thất\s+lạc|that\s+lac)\b|"
    r"\b(?:con|em(?: gái| trai)?|cháu|chau|bé|be)(?: (?:cô|chú|bác|mình))?\s+(?:đang\s+|dang\s+)?(?:bị\s+|bi\s+)?(?:lạc|lac)(?!\s+đường\s+trong\s+rừng)\b|"
    r"\b(?:tìm|kiếm)\s+(?:ba|mẹ|má|bố)\b.{0,28}\b(?:hổng|không|chẳng)\s+thấy\b|"
    r"\b(?:lạc\s+mất|lac\s+mat)\s+(?:ba|bố|bo|mẹ|me|má|ma|ông|ong|bà|con|bé|be|gia\s+đình|gia\s+dinh|người\s+nhà|nguoi\s+nha)\b)",
    re.I,
)


def has_self_correction(text: str) -> bool:
    """Return True if the utterance contains an explicit self-correction marker."""
    return bool(_SELF_CORR.search(text or ""))


def take_correction(text: str) -> str:
    """Keep the final clause when a speaker explicitly corrects themselves."""
    parts = _SELF_CORR.split(text)
    return parts[-1].strip() if len(parts) > 1 and parts[-1].strip() else text


def is_lost_person(text: str) -> bool:
    """Detect urgent lost-child or missing-relative utterances so they never reach free-form chat."""
    if not text or _STORY_OR_FICTION.search(text):
        return False
    return bool(_LOST_PERSON.search(text))


# ---- Safe Hybrid Gesture Veto & Stage-2 Resolver ----

VALID_GESTURES = ("wave", "heart", "handshake", "cool_pose", "determined", "give_gift")
GESTURE_GRAMMAR = "root ::= " + " | ".join(json.dumps(x) for x in (*VALID_GESTURES, "none"))
GESTURE_SYSTEM = (
    "Phân loại xem người dùng có đang TRỰC TIẾP yêu cầu/mời robot thực hiện một cử chỉ cơ thể ngay bây giờ không.\n"
    "Chọn ĐÚNG 1 nhãn:\n"
    "- wave: vẫy tay, giơ tay vẫy chào, chào các bé/cả nhà\n"
    "- heart: thả tim, bắn tim, làm hình/dấu/quả trái tim bằng tay\n"
    "- handshake: bắt tay làm quen, đưa tay bắt tay\n"
    "- cool_pose: tạo dáng, làm dáng ngầu/chất chơi/dễ thương để chụp ảnh/chụp hình, khoanh tay tạo dáng\n"
    "- determined: giơ nắm đấm/nắm tay quyết tâm\n"
    "- give_gift: làm động tác đưa quà, tặng quà, trao quà\n"
    "- none: thành ngữ ('bắt tay vào làm/làm ăn', 'vẫy vùng'), mạng xã hội/game ('thả tim trên tiktok/bài viết'), "
    "dẫn lời người khác ('chú bảo vẫy tay đi'), câu cấm/từ chối ('đừng vẫy tay', 'thôi khỏi'), câu hỏi khả năng/thông tin "
    "('bạn biết vẫy tay không?', 'tặng quà gì?', 'có tặng quà không?'), hoặc nói về vật vô tri ('tạo dáng cây/bàn ghế', 'chụp ảnh cái bánh').\n"
    "Chỉ trả đúng 1 nhãn."
)

_GESTURE_CUE = re.compile(
    r"\b(?:vẫy|vẩy|vay\s+tay|vay\s+chao|vẫy\s+chào|"
    r"bắt\s+tay|bat\s+tay|"
    r"thả\s+tim|tha\s+tim|bắn\s+tim|ban\s+tim|làm\s+tim|lam\s+tim|trái\s+tim|trai\s+tim|quả\s+tim|qua\s+tim|"
    r"tạo\s+(?:một\s+)?dáng|tao\s+(?:mot\s+)?dang|làm\s+(?:một\s+)?dáng|lam\s+(?:mot\s+)?dang|khoanh\s+tay|"
    r"quyết\s+tâm|quyet\s+tam|giơ\s+nắm\s+(?:tay|đấm)|gio\s+nam\s+(?:tay|dam)|"
    r"tặng\s+(?:món\s+|hộp\s+|phần\s+)?quà|tang\s+(?:mon\s+|hop\s+|phan\s+)?qua|"
    r"đưa\s+(?:món\s+|hộp\s+|phần\s+)?quà|dua\s+(?:mon\s+|hop\s+|phan\s+)?qua|"
    r"trao\s+(?:món\s+|hộp\s+|phần\s+)?quà|trao\s+(?:mon\s+|hop\s+|phan\s+)?qua)\b",
    re.I,
)

_CAPABILITY_UNACC = re.compile(
    r"^(?:(?:rô\s+bốt|ro\s+bot|robot|bạn|ban|em|con)\s+)?(?:có\s+thể|co\s+the|có\s+biết|co\s+biet|biết|biet)\b"
    r".*\b(?:không|khong|hông|hong|hem|khum|chưa|chua)\s*[?.!]*$",
    re.I,
)

_GESTURE_HARD_VETO = re.compile(
    r"(?:"
    # Negations & prohibitions
    r"\b(?:đừng|dung\s+(?:co\s+)?(?:vay|bat\s+tay|tha\s+tim|ban\s+tim|tao\s+dang|lam\s+dang|tang\s+qua|dua\s+qua)|"
    r"chớ|thôi\s+khỏi|thoi\s+khoi|thôi\s+đừng|thoi\s+dung|khỏi\s+cần|khoi\s+can|"
    r"không\s+cần|khong\s+can|không\s+được|khong\s+duoc|cấm)\b|"
    r"(?:^|[,;.!?]\s*)thôi\s+(?:vẫy|vay|bắt|bat|thả|tha|bắn|ban|tạo|tao|tặng|tang|đưa|dua|trao)\b|"
    r"\bchứ\b[^.!?]{0,25}\b(?:không|khong|hông|hong)\b|"
    # Story / third-person reported speech
    r"\b(?:kể\s+chuyện|ke\s+chuyen|câu\s+chuyện|cau\s+chuyen|trong\s+truyện|ví\s+dụ|vi\s+du|giả\s+sử|gia\s+su)\b|"
    r"\b(?:mẹ|me|ba|bố|bo|chú|chu|cô|co|ông|ong|bà|anh|chị|chi|bạn\s+ấy|ban\s+ay)\s+(?:nói|noi|bảo|bao|dặn|dan|kêu|keu)\b|"
    # Online / social media / gaming reactions
    r"\b(?:mạng|facebook|fb|tiktok|tik\s+tok|instagram|insta|zalo|youtube|game|"
    r"bài\s+viết|bai\s+viet|bài\s+đăng|bai\s+dang|bình\s+luận|binh\s+luan|comment|story|livestream|video|clip)\b|"
    r"\b(?:trên|tren|lên|len)\s+mang\b|"
    # Idioms & homonyms
    r"\b(?:bắt\s+tay|bat\s+tay)\s+(?:vào|vao|vô|vo|làm\s+(?!quen\b)|lam\s+(?!quen\b)|hợp\s+tác|hop\s+tac|xây\s+dựng|xay\s+dung|học|hoc)\b|"
    r"\b(?:bắt\s+tay|bat\s+tay)\s+(?:làm|lam)\s*[.!?]*$|"
    r"\b(?:vẫy\s+vùng|vay\s+vung|vẫy\s+đuôi|vay\s+duoi|cho\s+vay)\b|"
    # Inanimate pose targets
    r"\b(?:tạo|tao|làm|lam)\s+(?:một\s+|mot\s+)?(?:dáng|dang)\s+(?:cho\s+)?(?:bàn|ban|ghế|ghe|cây|cay|bonsai|tóc|toc|áo|ao|bánh|banh|đất|dat|bình|binh|tượng|tuong)\b|"
    # Information / WH-questions / event-promo yes-no questions
    r"\b(?:tặng\s+quà|tang\s+qua|tạo\s+dáng|tao\s+dang|làm\s+dáng|lam\s+dang|vẫy\s+tay|bắt\s+tay|thả\s+tim)\s+(?:gì|chi|ở\s+đâu|o\s+dau|mô|khi\s+nào|khi\s+nao|lúc\s+nào|bao\s+nhiêu|như\s+thế\s+nào|sao)\b|"
    r"(?:^|\b(?:ở\s+đây|sự\s+kiện|hội\s+chợ|mua\s+\w+)\s+)có\s+(?:được\s+)?(?:tặng\s+quà|tang\s+qua|quà)[^.!?]*\b(?:không|khong|hông|hong|chưa|chua)\b"
    r")",
    re.I,
)


def asks_gesture_capability(text: str) -> bool:
    """Detect accented or unaccented capability questions ('bạn biết vẫy tay không?', 'co the tha tim hong?')."""
    if gestures.asks_capability(text):
        return True
    cleaned = " ".join(normalize("NFC", (text or "").lower()).strip().split())
    if not has_gesture_cue(cleaned):
        return False
    # Exclude polite requests like "giúp mình ... được không"
    if re.search(r"\b(?:giúp|giup|giùm|gium|dùm|dum|cho\s+(?:mình|minh|tui|em|bé|be|con))\b", cleaned) and re.search(
        r"\b(?:được|duoc)\s+(?:không|khong|hông|hong|hem|khum)\s*[?.!]*$", cleaned
    ):
        return False
    bare = " ".join(w.bare for w in kb.split(cleaned))
    if re.search(r"\b(?:khong biet|co lam duoc|co biet|co kha nang|biet cach|co the)\b.*\b(?:khong|hong|hem|khum|chua|ko)(?: vay| nhi| a| ha| ta| nao)*$", bare):
        return True
    return bool(_CAPABILITY_UNACC.match(cleaned))


def has_gesture_cue(text: str) -> bool:
    """Return True if the text contains any physical gesture keyword (accented or unaccented)."""
    return bool(_GESTURE_CUE.search(normalize("NFC", text or "")))


def gesture_veto(text: str) -> bool:
    """Hard deterministic safety veto blocking quotes, idioms, negations, online reactions, and questions."""
    if not text:
        return True
    raw = normalize("NFC", text.strip())
    if re.search(r'["“”«»]|^\s*\'.*\'\s*$|\'\s*[^\'"]+\s*\'', raw):
        return True
    if asks_gesture_capability(raw):
        return True
    if is_lost_person(raw) or re.search(r"\b(?:dừng|ngừng|hủy|chưa cần|không muốn|đừng|khỏi|thôi đi|thôi nhé|thôi nha)\b", raw.lower()):
        return True
    bare = " ".join(w.bare for w in kb.split(raw))
    if re.search(r"\b(?:ay|ho|nguoi ta|doi tac) (?:bao|ke|noi|muon|se)\b|"
                 r"\b(?:co phai|mua .*ve|cho ai mua|khuyen mai|doi tac|ngay mai|sang mai)\b", bare):
        return True
    if not has_gesture_cue(raw):
        return True
    return bool(_GESTURE_HARD_VETO.search(raw))


_GESTURE_WORDS = {
    "wave": r"vay (?:vay )?(?:cai )?(?:tay|chao)",
    "heart": r"(?:tha|ban|lam|trai|qua) tim",
    "handshake": r"bat tay",
    "cool_pose": r"(?:tao|lam) (?:mot )?dang|khoanh tay",
    "determined": r"quyet tam|gio nam (?:tay|dam)",
    "give_gift": r"(?:tang|dua|trao) (?:(?:mon|hop|phan) )?qua",
}


def accepts_gesture(text: str, pick: str) -> bool:
    """A model may disambiguate phrasing only for a single explicitly requested gesture."""
    if not isinstance(pick, str) or pick not in VALID_GESTURES or gesture_veto(text):
        return False
    bare = " ".join(w.bare for w in kb.split(text))
    cues = {name for name, pattern in _GESTURE_WORDS.items() if re.search(rf"\b(?:{pattern})\b", bare)}
    request = re.search(r"\b(?:di|nhe|nha|nao|coi|giup|gium|dum|hen|moi|cho|lam quen|voi|mot cai)\b", bare)
    return cues == {pick} and bool(request)


def resolve_gesture_safe(text: str, llm: Callable[..., str] | None = None) -> str | None:
    """Fast-path deterministic ``gestures.read`` first; fall back to GBNF LLM gated by hard Python veto."""
    if not text or asks_gesture_capability(text):
        return None
    direct = gestures.read(text)
    if direct is not None:
        return direct
    if llm is None or gesture_veto(text):
        return None
    if re.search(r"\bvay tay (?:tam biet|chao)\b", text.lower()) and accepts_gesture(text, "wave"):
        return "wave"
    pick = llm(
        [{"role": "system", "content": GESTURE_SYSTEM}, {"role": "user", "content": text.strip()}],
        grammar=GESTURE_GRAMMAR,
        max_tokens=8,
    ).strip()
    if accepts_gesture(text, pick):
        return pick
    return None


# ---- Vietnamese math normalization and safe AST evaluator ----

_UNACC_PHRASES = (
    ("phan tram", "phần trăm"), ("mot nam", "một năm"), ("bao nhieu", "bao nhiêu"),
    ("con bao nhieu", "còn bao nhiêu"), ("duoc bao nhieu", "được bao nhiêu"),
    ("tiet kiem", "tiết kiệm"), ("lai suat", "lãi suất"), ("gui tiet", "gửi tiết"),
    ("doi sang", "đổi sang"), ("may gio", "mấy giờ"), ("may phut", "mấy phút"),
    ("may tieng", "mấy tiếng"), ("nua dem", "nửa đêm"), ("buoi chieu", "buổi chiều"),
    ("buoi sang", "buổi sáng"), ("buoi toi", "buổi tối"), ("nua tieng", "nửa tiếng"),
    ("gio sang", "giờ sáng"), ("ruoi sang", "rưỡi sáng"), ("ruoi chieu", "rưỡi chiều"), ("ruoi toi", "rưỡi tối"),
    ("dong ho", "đồng hồ"),
    ("a khong", "à không"), ("a quen", "à quên"), ("a nham", "à nhầm"), ("a lon", "à lộn"),
    ("nham roi", "nhầm rồi"), ("lon roi", "lộn rồi"),
    ("y minh la", "ý mình là"), ("y tui la", "ý tui là"), ("y toi la", "ý tôi là"), ("y con la", "ý con là"),
    ("sua lai la", "sửa lại là"), ("thoi doi thanh", "thôi đổi thành"), ("thoi doi sang", "thôi đổi sang"),
    ("cong them", "cộng thêm"), ("tru di", "trừ đi"), ("nhan voi", "nhân với"), ("chia cho", "chia cho"),
    ("som hon", "sớm hơn"), ("muon hon", "muộn hơn"), ("tre hon", "trễ hơn"), ("lui lai", "lùi lại"),
    ("truoc do", "trước đó"),
    ("cay so", "km"), ("xang ti met", "cm"), ("ky ruoi", "ký rưỡi"), ("ki ruoi", "kí rưỡi"),
    ("ta ruoi", "tá rưỡi"), ("lo ruoi", "lố rưỡi"), ("nua ta", "nửa tá"), ("nua lo", "nửa lố"),
    ("hai muoi", "hai mươi"), ("ba muoi", "ba mươi"), ("bon muoi", "bốn mươi"),
    ("nam muoi", "năm mươi"), ("sau muoi", "sáu mươi"), ("bay muoi", "bảy mươi"),
    ("tam muoi", "tám mươi"), ("chin muoi", "chín mươi"),
    ("muoi lam", "mười lăm"), ("muoi mot", "mười một"), ("muoi hai", "mười hai"),
    ("muoi ba", "mười ba"), ("muoi bon", "mười bốn"), ("muoi sau", "mười sáu"),
    ("muoi bay", "mười bảy"), ("muoi tam", "mười tám"), ("muoi chin", "mười chín"),
)

_UNACC_MAP = {
    "khong": "không", "mot": "một", "hai": "hai", "ba": "ba", "bon": "bốn", "tu": "tư",
    "lam": "lăm", "sau": "sáu", "bay": "bảy", "tam": "tám", "chin": "chín",
    "muoi": "mười", "tram": "trăm", "chuc": "chục", "nghin": "nghìn", "ngan": "ngàn",
    "trieu": "triệu", "ruoi": "rưỡi", "linh": "linh", "le": "lẻ",
    "cong": "cộng", "tru": "trừ", "nhan": "nhân", "chia": "chia", "kem": "kém",
    "giam": "giảm", "tang": "tăng", "lai": "lãi", "gio": "giờ", "tieng": "tiếng",
    "phut": "phút", "giay": "giây", "met": "mét", "lit": "lít", "bang": "bằng",
    "may": "mấy", "nhieu": "nhiêu", "con": "còn", "duoc": "được", "tien": "tiền",
    "gui": "gửi", "bot": "bớt", "them": "thêm", "la": "là", "nua": "nửa",
    "chieu": "chiều", "toi": "tối", "trua": "trưa", "dem": "đêm",
    "som": "sớm", "muon": "muộn", "tre": "trễ", "lui": "lùi", "hon": "hơn",
    "voi": "với", "di": "đi", "lo": "lố",
}

_UNITS = {
    "không": 0, "một": 1, "mốt": 1, "hai": 2, "ba": 3, "bốn": 4,
    "tư": 4, "năm": 5, "lăm": 5, "sáu": 6, "bảy": 7, "tám": 8, "chín": 9,
}
_TENS_TAIL = {"mươi", "chục"}
_BIG = {"nghìn": 1000, "ngàn": 1000, "triệu": 1000000}
_DIRECT_SCALE = {"chục": 10, "trăm": 100, "nghìn": 1000, "ngàn": 1000, "triệu": 1000000}


def _parse_span(toks: list[str]) -> str | None:
    if not toks:
        return None
    total, cur, last_big, prev_scale = 0, 0, 0, None
    i = 0
    while i < len(toks):
        w = toks[i]
        if w in ("linh", "lẻ"):
            i += 1
            continue
        if w == "mười":
            cur += 10
            prev_scale = 10
        elif w in _UNITS:
            u = _UNITS[w]
            if i + 1 < len(toks) and toks[i + 1] in _TENS_TAIL:
                cur += u * 10
                i += 1
                prev_scale = 10
            elif i + 1 < len(toks) and toks[i + 1] == "trăm":
                cur += u * 100
                i += 1
                prev_scale = 100
            elif i + 1 < len(toks) and toks[i + 1] in ("lăm", "mốt") and u >= 2 and prev_scale is None:
                cur += u * 10 + _UNITS[toks[i + 1]]
                i += 1
                prev_scale = 1
            else:
                if i == len(toks) - 1 and cur == 0 and last_big >= 1000:
                    total += u * (last_big // 10)
                elif i == len(toks) - 1 and prev_scale == 100 and (i == 0 or toks[i - 1] == "trăm"):
                    cur += u * 10
                else:
                    cur += u
                prev_scale = 1
        elif w in _TENS_TAIL:
            cur = 10 if cur == 0 else cur * 10
            prev_scale = 10
        elif w == "trăm":
            cur = 100 if cur == 0 else cur * 100
            prev_scale = 100
        elif w in _BIG:
            sc = _BIG[w]
            if cur == 0:
                cur = 1
            total += cur * sc
            last_big = sc
            cur = 0
            prev_scale = sc
        elif w == "rưỡi":
            if cur == 0 and last_big >= 1000:
                total += last_big // 2
            elif prev_scale == 100:
                cur += 50
            elif prev_scale == 10:
                cur += 5
            else:
                cur += 0.5
        else:
            return None
        i += 1
    res = total + cur
    return str(int(res)) if float(res).is_integer() else str(res)


def _fmt_frac(val: Fraction) -> str:
    return str(int(val)) if val.denominator == 1 else str(float(val))


def normalize_vi_math(text: str) -> str:
    """Normalize Vietnamese spoken/unaccented numbers, self-corrections, and units before LLM planning."""
    s = text.lower().strip()
    # Always normalize unaccented self-correction markers even in mixed accented/unaccented sentences.
    for pat, rep in _UNACC_CORR_PAIRS:
        s = re.sub(pat, rep, s)
    if text.isascii():
        s = re.sub(r"\bbay gio la\b", "bây giờ là", s)
        s = re.sub(r"\b(phut|tieng) nua\b", r"\1 nữa", s)
        s = re.sub(
            r"\b(\d+|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi|nua)\s+ta\b",
            r"\1 tá",
            s,
        )
        for a, b in _UNACC_PHRASES:
            s = re.sub(rf"\b{re.escape(a)}\b", b, s)
        s = " ".join("năm" if w == "nam" else _UNACC_MAP.get(w, w) for w in s.split())
        s = re.sub(r"\b(\d{1,2}\s*(?:giờ|rưỡi))\s+sang\b", r"\1 sáng", s)
    else:
        # Even in mixed accented sentences, normalize common unaccented math/question tails.
        for a, b in (
            ("bao nhieu", "bao nhiêu"), ("bang may", "bằng mấy"), ("duoc may", "được mấy"),
            ("con bao nhieu", "còn bao nhiêu"), ("phan tram", "phần trăm"),
            ("cong them", "cộng thêm"), ("tru di", "trừ đi"), ("nhan voi", "nhân với"), ("chia cho", "chia cho"),
        ):
            s = re.sub(rf"\b{re.escape(a)}\b", b, s)
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = (
        s.replace("cây số", "km")
        .replace("xăng ti mét", "cm")
        .replace("ký", "kg").replace("kí ", "kg ")
    )
    s = re.sub(r"\bnửa\s+(?:tá|lố)\b", "6", s)
    s = s.replace("phần trăm", "__PCT__")
    s = re.sub(r"\b(1|một) năm\b(?! (?:mươi|trăm|nghìn|ngàn|triệu|phút|giờ))", "__1YR__", s)
    s = s.replace("giờ rưỡi", "giờ 30").replace("nửa tiếng", "30 phút")
    s = re.sub(r"\b(mươi|chục) (một|hai|ba|bốn|tư|năm|lăm|sáu|bảy|tám|chín) (giờ|tiếng)\b", r"\1 | \2 \3", s)
    toks = s.split()
    num_vocab = set(_UNITS) | _TENS_TAIL | set(_BIG) | {"mười", "trăm", "linh", "lẻ", "rưỡi"}
    not_zero_prev = {"à", "hay", "chứ", "phải", "có", "là", "cũng", "sao", "nếu", "được"}
    out, i = [], 0
    while i < len(toks):
        if toks[i] == "|":
            i += 1
            continue
        # If an Arabic number immediately precedes a Vietnamese scale word ("2 chục", "11 nghìn", "2 chục rưỡi"), combine directly!
        if toks[i] in _DIRECT_SCALE and out and re.fullmatch(r"\d+(?:\.\d+)?", out[-1]):
            mult = _DIRECT_SCALE[toks[i]]
            val = Fraction(out[-1]) * mult
            if i + 1 < len(toks) and toks[i + 1] == "rưỡi":
                val += Fraction(mult, 2)
                i += 1
            out[-1] = _fmt_frac(val)
            i += 1
            continue
        if toks[i] == "rưỡi":
            out.append("rưỡi")
            i += 1
            continue
        if toks[i] == "không" and (i == len(toks) - 1 or (i > 0 and toks[i - 1] in not_zero_prev)):
            out.append("không")
            i += 1
            continue
        if toks[i] in num_vocab:
            j = i
            while j < len(toks) and toks[j] in num_vocab:
                w = toks[j]
                if j > i:
                    pw = toks[j - 1]
                    if w == "mười" and pw not in ("trăm", "nghìn", "ngàn", "triệu", "linh", "lẻ"):
                        break
                    if w in _UNITS and j + 1 < len(toks) and toks[j + 1] in ("mươi", "chục", "trăm") and pw not in ("trăm", "nghìn", "ngàn", "triệu"):
                        break
                    if w in _UNITS and pw in _UNITS and not (w in ("lăm", "mốt") and _UNITS[pw] >= 2):
                        break
                j += 1
            parsed = _parse_span(toks[i:j])
            out.append(parsed if parsed is not None else " ".join(toks[i:j]))
            i = j
        else:
            out.append(toks[i])
            i += 1
    res = " ".join(out).replace("__PCT__", "phần trăm").replace("__1YR__", "1 năm")
    res = re.sub(
        r"\b(\d{1,2}) giờ kém (\d{1,2})\b",
        lambda m: f"{(int(m.group(1)) - 1) % 24} giờ {60 - int(m.group(2))}",
        res,
    )
    res = re.sub(
        r"\b(\d+)\s+(mét|lít|kg|km)\s+rưỡi\b",
        lambda m: f"{_fmt_frac(Fraction(m.group(1)) + Fraction(1, 2))} {m.group(2)}",
        res,
    )
    res = re.sub(
        r"\b(\d+) (mét|lít|kg|km) (\d)\b(?! (?:mươi|trăm|nghìn|ngàn|triệu|cm|mm|ml|g|m))",
        r"\1.\3 \2",
        res,
    )
    res = re.sub(r"\b(mét|lít|kg|km)\s+rưỡi\b", r"1.5 \1", res)
    # Mixed Arabic digits + Vietnamese scale words / "k" shorthand / dozens ("tá", "lố").
    res = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:nghìn|ngàn|nghin|ngan)\b", lambda m: _fmt_frac(Fraction(m.group(1)) * 1000), res)
    res = re.sub(r"\b(\d+(?:\.\d+)?)k\b", lambda m: _fmt_frac(Fraction(m.group(1)) * 1000), res)
    res = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:triệu|trieu)\b", lambda m: _fmt_frac(Fraction(m.group(1)) * 1000000), res)
    res = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:chục|chuc)\b", lambda m: _fmt_frac(Fraction(m.group(1)) * 10), res)
    res = re.sub(
        r"\b(\d+(?:\.\d+)?)\s+(?:tá|lố)\s+rưỡi\b",
        lambda m: _fmt_frac((Fraction(m.group(1)) + Fraction(1, 2)) * 12),
        res,
    )
    res = re.sub(
        r"\b(\d+(?:\.\d+)?)\s+(?:tá|lố)\b",
        lambda m: _fmt_frac(Fraction(m.group(1)) * 12),
        res,
    )
    res = re.sub(
        r"\b(\d{1,2})\s+rưỡi\s+(sáng|trưa|chiều|tối|đêm)\b",
        r"\1 giờ 30 \2",
        res,
    )
    res = re.sub(r"\b(\d+)\s+rưỡi\b", r"\1.5", res)
    return res


_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def safe_eval_expr(expr: str) -> Fraction | None:
    """Safely evaluate arithmetic using ast + Fraction without eval/exec."""
    cleaned = expr.strip().replace("×", "*").replace("÷", "/")
    if not cleaned or not re.fullmatch(r"[0-9+\-*/().\s]+", cleaned):
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")

        def _ev(node):
            if isinstance(node, ast.Expression):
                return _ev(node.body)
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return Fraction(str(node.value))
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                val = _ev(node.operand)
                return val if isinstance(node.op, ast.UAdd) else -val
            if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
                left, right = _ev(node.left), _ev(node.right)
                if isinstance(node.op, ast.Div) and right == 0:
                    raise ZeroDivisionError
                return _OPS[type(node.op)](left, right)
            raise ValueError("disallowed")

        return _ev(tree)
    except Exception:
        return None


UNIT_FACTORS = {
    ("giờ", "phút"): Fraction(60), ("tiếng", "phút"): Fraction(60),
    ("phút", "giờ"): Fraction(1, 60), ("phút", "tiếng"): Fraction(1, 60),
    ("phút", "giây"): Fraction(60), ("giây", "phút"): Fraction(1, 60),
    ("giờ", "giây"): Fraction(3600), ("tiếng", "giây"): Fraction(3600),
    ("km", "m"): Fraction(1000), ("m", "km"): Fraction(1, 1000),
    ("m", "cm"): Fraction(100), ("cm", "m"): Fraction(1, 100),
    ("km", "cm"): Fraction(100000), ("cm", "km"): Fraction(1, 100000),
    ("cm", "mm"): Fraction(10), ("mm", "cm"): Fraction(1, 10),
    ("m", "mm"): Fraction(1000), ("mm", "m"): Fraction(1, 1000),
    ("kg", "g"): Fraction(1000), ("g", "kg"): Fraction(1, 1000),
    ("l", "ml"): Fraction(1000), ("ml", "l"): Fraction(1, 1000),
    ("ngày", "giờ"): Fraction(24), ("giờ", "ngày"): Fraction(1, 24),
    ("tuần", "ngày"): Fraction(7), ("ngày", "tuần"): Fraction(1, 7),
}

UNIT_NORM = {
    "h": "giờ", "gio": "giờ", "giờ": "giờ", "tieng": "tiếng", "tiếng": "tiếng",
    "p": "phút", "phut": "phút", "phút": "phút", "s": "giây", "giay": "giây", "giây": "giây",
    "km": "km", "m": "m", "met": "m", "mét": "m", "cm": "cm", "mm": "mm",
    "kg": "kg", "ky": "kg", "ký": "kg", "g": "g", "gam": "g",
    "l": "l", "lit": "l", "lít": "l", "ml": "ml",
    "ngay": "ngày", "ngày": "ngày", "tuan": "tuần", "tuần": "tuần",
}


def fmt_clock(total_min: int) -> str:
    h, m = divmod(total_min % 1440, 60)
    return f"{h} giờ {m:02d}"


MATH_SYSTEM = (
    "Mọi chữ số tiếng Việt đã đổi sang số chính xác trong input. CHỈ dùng đúng các số trong input!\n"
    "Nếu câu có từ tự sửa ('à không', 'à nhầm', 'à quên', 'ý mình là', 'quên mất', 'sửa lại', 'thôi đổi thành'): thay số/phép tính NGAY TRƯỚC từ tự sửa bằng giá trị mới, GIỮ NGUYÊN phần đầu câu.\n"
    "Trả ĐÚNG 1 dòng JSON:\n"
    '- {"k":"none"}: KHÔNG phải bài toán (kể chuyện, tuổi, số nhà, SĐT, năm sinh, ngày tháng, chào hỏi, nói đồng ý kiểu "100% luôn").\n'
    '- {"k":"ask"}: LÀ câu hỏi toán nhưng THIẾU số đầu vào hoặc bạn KHÔNG chắc đủ dữ kiện (ưu tiên hỏi lại thay vì đoán bừa) (vd "cộng số này với A", giảm/tăng/lãi % thiếu giá gốc, hỏi mấy giờ xong thiếu mốc/thời lượng, "lần đầu H:M hỏi lần thứ N" thiếu chu kỳ lặp, "đổi cái này ra mét" thiếu số).\n'
    '- {"k":"expr","e":"<digits . + - * / ( )>"}:\n'
    '  • tìm số chưa biết: "số nào + A = B" -> B-A; "B - số nào = A" -> B-A; "A * số nào = B" -> B/A\n'
    '  • phần trăm: "A% của B" -> (A/100)*B; "B giảm A%" -> B*(1-A/100); "B tăng A%" -> B*(1+A/100); "giá B bớt D giảm mấy %" -> (D/B)*100; "gửi B lãi A%" -> B*(A/100)\n'
    '  • đơn vị đếm: 1 lố = 12, 1 tá = 12; "rưỡi" = +0.5 (dùng ĐÚNG số N trong input: "N tá" -> N*12, "N lố bớt D" -> N*12-D, "N tá rưỡi" -> (N+0.5)*12)\n'
    '  • mua N món giá G đưa P còn dư -> P-(N*G)\n'
    '  • thời lượng còn lại khi đã qua D2 của tổng D1 -> D1-D2\n'
    '  • đổi hỗn hợp: "A tiếng B phút ra phút" -> A*60+B; "A km B m ra m" -> A*1000+B\n'
    '- {"k":"clock_add","h":0-23,"m":0-59,"dh":<giờ +/->,"dm":<phút +/->}: BẮT BUỘC dùng khi hỏi "mấy giờ" cùng mốc giờ cụ thể (chiều/tối +12 nếu 1..11; trưa=12; "lùi/trừ/trước/sớm hơn" dùng dh, dm ÂM; "còn X phút nữa là tới H:M" dùng h=H, m=M, dh=0, dm=-X; "lần đầu H:M, mỗi D phút, lần thứ N" dùng dm=(N-1)*D). KHÔNG dùng expr cho câu hỏi "mấy giờ"!\n'
    '- {"k":"clock_diff","h1":0-23,"m1":0-59,"h2":0-23,"m2":0-59}: số phút giữa hai mốc giờ.\n'
    '- {"k":"conv","v":<số>,"f":"<đơn vị>","to":"<đơn vị đích>"}.\n'
    "Chỉ trả JSON 1 dòng."
)

MATH_GRAMMAR = r'''root ::= "{" ws "\"k\"" ws ":" ws (
  "\"none\"" |
  "\"ask\"" |
  "\"expr\"" ws "," ws "\"e\"" ws ":" ws "\"" [0-9+\-*/(). ]{1,64} "\"" |
  "\"clock_add\"" ws "," ws "\"h\"" ws ":" ws num "," ws "\"m\"" ws ":" ws snum "," ws "\"dh\"" ws ":" ws snum "," ws "\"dm\"" ws ":" ws snum |
  "\"clock_diff\"" ws "," ws "\"h1\"" ws ":" ws num "," ws "\"m1\"" ws ":" ws num "," ws "\"h2\"" ws ":" ws num "," ws "\"m2\"" ws ":" ws num |
  "\"conv\"" ws "," ws "\"v\"" ws ":" ws [0-9.]+ "," ws "\"f\"" ws ":" ws "\"" [a-zA-ZÀ-ỹ]{1,10} "\"" "," ws "\"to\"" ws ":" ws "\"" [a-zA-ZÀ-ỹ]{1,10} "\""
) ws "}"
num ::= [0-9]{1,4}
snum ::= "-"? [0-9]{1,5}
ws ::= " "?'''


def eval_math_plan(raw: str, norm_q: str) -> tuple[str, Fraction | str | None]:
    """Decode and execute a GBNF math JSON plan safely."""
    obj = json.loads(raw)
    kind = obj["k"]
    if kind == "none":
        return "none", None
    if kind == "ask":
        return "ask", None
    if kind == "expr":
        val = safe_eval_expr(obj["e"])
        return ("value", val) if val is not None else ("none", None)
    if kind == "clock_add":
        if not re.search(r"\b\d{1,2}\s*(?:giờ|h|:)", norm_q):
            return "ask", None
        total = int(obj["h"]) * 60 + int(obj["m"]) + int(obj["dh"]) * 60 + int(obj["dm"])
        return "clock", fmt_clock(total)
    if kind == "clock_diff":
        t1 = int(obj["h1"]) * 60 + int(obj["m1"])
        t2 = int(obj["h2"]) * 60 + int(obj["m2"])
        if t2 < t1:
            t2 += 1440
        return "value", Fraction(t2 - t1)
    if kind == "conv":
        if not re.search(r"\d", norm_q):
            return "ask", None
        fu = UNIT_NORM.get(obj["f"].lower(), obj["f"].lower())
        tu = UNIT_NORM.get(obj["to"].lower(), obj["to"].lower())
        fac = UNIT_FACTORS.get((fu, tu))
        return ("value", Fraction(str(obj["v"])) * fac) if fac else ("none", None)
    return "none", None


def missing_math_guard(norm_q: str) -> bool:
    """Fast guard for common missing-operand math phrasings (prefer asking back over guessing)."""
    nums = re.findall(r"\d+(?:\.\d+)?", norm_q)
    # Single-number or zero-number percentage question with no base amount (skip idioms like "100% luôn").
    is_pct_math = bool(re.search(r"\b(?:giảm|hạ giá|tăng|lãi|lãi suất|tính|bớt|chiết khấu)\b", norm_q)) and bool(
        re.search(r"\d+(?:\.\d+)?\s*(?:%|phần trăm\b)", norm_q)
    )
    has_no_base_pct = (
        (is_pct_math and len(nums) <= 1 and not re.search(r"\b100\s*(?:%|phần trăm\b)", norm_q))
        or (
            bool(re.search(r"\b(?:giảm|bớt|tăng|chiết khấu)\b.*?\b(?:bao nhiêu|mấy)\s*(?:%|phần trăm\b)", norm_q))
            and len(nums) <= 1
        )
    )
    if re.search(r"\blãi(?:\s+suất)?\s+\d+(?:\.\d+)?\s*(?:%|phần trăm\b)\s*(?:một|1)\s*năm\b", norm_q) and len(nums) <= 2:
        has_no_base_pct = True
    no_num_conv = bool(re.search(r"\bđổi\s+(?:ra|sang)\b", norm_q)) and not nums
    missing_repeat = bool(
        re.search(r"\b(?:lần|chuyến|lượt)\s+(?:đầu|thứ\s+1|thứ\s+nhất)\b", norm_q)
        and re.search(r"\b(?:lần|chuyến|lượt)\s+thứ\s+\d+\b", norm_q)
        and not re.search(r"\b(?:mỗi|cách|cứ)\s+\d+\s*(?:phút|giờ|tiếng)\b", norm_q)
    )
    # Division with <= 1 number (missing either dividend or divisor; exclude "chia đôi")
    missing_divisor = (
        bool(re.search(r"\bchia\b", norm_q))
        and bool(re.search(r"\b(?:bao nhiêu|mấy|mỗi\s+(?:người|bạn|nhóm|phần)|làm\s+\d+\s+phần|giúp\s+mình)\b", norm_q))
        and len(nums) <= 1
        and not re.search(r"\bchia\s+đôi\b", norm_q)
    )
    missing_change = bool(re.search(r"\bcòn\s+(?:thừa|dư|lại)\s+(?:bao\s+nhiêu|mấy)\b", norm_q)) and len(nums) <= 1
    has_deictic_ref = bool(
        re.search(
            r"\b(?:số\s+này|số\s+đó|số\s+kia|số\s+bên\s+kia|số\s+lớn|số\s+nhỏ|"
            r"cái\s+này|cái\s+đó|cái\s+kia|gấp\s+(?:\d+\s+lần|đôi|ba)\s+số)\b",
            norm_q,
        )
    )
    has_calc_cue = bool(re.search(r"\b(?:cộng|trừ|nhân|chia|gấp|phần\s+trăm|bằng|được|bao\s+nhiêu|mấy)\b|%", norm_q))
    missing_ref = has_deictic_ref and has_calc_cue and len(nums) <= 1
    # Unanchored leading binary operator ("nhân với 6 rồi cộng thêm 4 bằng mấy?")
    leading_binop = bool(re.match(r"^(?:cộng|trừ|nhân|chia)\b", norm_q)) and bool(
        re.search(r"\b(?:bằng|được)\s+(?:bao\s+nhiêu|mấy)\b", norm_q)
    )
    has_only_one_time = len(re.findall(r"\b\d{1,2}\s*(?:giờ|:|h)(?:\s*\d{1,2})?", norm_q)) == 1
    has_dur_word = bool(re.search(r"\d+\s*(?:phút|tiếng)|nửa\s+tiếng|rưỡi|\b(?:mỗi|cách|cứ)\s+\d+", norm_q))
    missing_clock_dur = bool(
        (
            re.search(r"\b(?:bắt\s+đầu|chiếu|mở|học|chạy|khởi\s+hành|diễn\s+ra)\s+lúc\b", norm_q)
            and re.search(
                r"\bcòn\s+bao\s+nhiêu\s+phút\b|\bmấy\s+giờ\s+(?:xong|kết\s+thúc|tan|hết)\b|"
                r"\b(?:xong|kết\s+thúc|tan|hết)\s+(?:lúc\s+)?mấy\s+giờ\b",
                norm_q,
            )
            and has_only_one_time
            and not has_dur_word
        )
        or (re.search(r"\bchuyến\s+trước\s+lúc\b", norm_q) and re.search(r"\bchuyến\s+(?:kế\s+tiếp|sau)\b", norm_q) and has_only_one_time and not has_dur_word)
        or (re.search(r"\btừ\s+lúc\s+bắt\s+đầu\s+(?:cho\s+)?(?:tới|đến)\b", norm_q) and has_only_one_time)
    )
    # A count of items is not an amount tendered or a total price.
    if re.search(r"\b(?:thối|trả) lại\b.*(?:bao nhiêu|mấy)", norm_q):
        amounts = re.findall(r"\b\d+(?:\.\d+)?\b(?!\s*(?:vé|cái|chai|phần|cuốn|hộp|người|món)\b)", norm_q)
        if len(amounts) < 2:
            return True
    if has_calc_cue and re.search(r"\b(?:có (?:ít|một ít|1 ít|vài) .*thêm|cho mấy \w+ .*bằng giá)\b", norm_q):
        return True
    if re.search(r"\bcả (?:thùng|hộp|lốc|gói) bao nhiêu", norm_q) and len(nums) <= 2 and "1" in nums:
        return True
    if has_only_one_time and re.search(r"\b(?:cộng|thêm|trừ|lùi) (?:bao nhiêu|mấy) phút", norm_q):
        return True
    return (
        has_no_base_pct
        or no_num_conv
        or missing_repeat
        or missing_divisor
        or missing_change
        or missing_ref
        or leading_binop
        or missing_clock_dur
        or (bool(re.search(r"\bmấy giờ (?:tan|xong|hết|kết thúc)\b", norm_q)) and not re.search(r"\b\d{1,2}\s*(?:giờ|:|h)", norm_q) and len(nums) <= 1)
    )


# ---- Inline self-correction and deterministic clock arithmetic (pure stdlib) ----

_CORR_MARK = (
    r"(?:à\s+không|à\s+nhầm|à\s+quên|à\s+lộn|à\s+khoan|nhầm\s+rồi|lộn\s+rồi|quên\s+mất|"
    r"ý\s+(?:mình|tui|tôi|con|em)\s+là|sửa\s+lại(?:\s+là)?|"
    r"thôi\s+(?:đổi|chuyển)\s+(?:thành|sang))"
)
_OP_WORD = (
    r"(?:cộng(?:\s+thêm)?|trừ(?:\s+đi)?|nhân(?:\s+với)?|chia(?:\s+cho)?|"
    r"thêm|bớt(?:\s+đi)?|giảm(?:\s+đi)?|tăng(?:\s+lên)?|"
    r"lùi(?:\s+lại)?|sớm(?:\s+hơn)?|muộn(?:\s+hơn)?|trễ(?:\s+hơn)?)"
)
_UNIT_TAIL = r"(?:\s*(?:%|phần\s+trăm|phút|giờ|tiếng))?"


def _strip_one_correction(s: str) -> str:
    # Case 1: full repeated binary expression ("8 nhân 9 là mấy à quên 8 nhân 7 là mấy")
    m = re.search(
        rf"\b(\d+(?:\.\d+)?\s+{_OP_WORD}\s+\d+(?:\.\d+)?){_UNIT_TAIL}\s*(?:[,;.…]*)\s*(?:là\s+mấy|bằng)?\s*(?:[,;.…]*)\s*{_CORR_MARK}\s*,?\s*(\d+(?:\.\d+)?\s+{_OP_WORD}\s+\d+(?:\.\d+)?{_UNIT_TAIL})",
        s,
        re.I,
    )
    if m:
        return (s[: m.start(1)] + m.group(2) + s[m.end(2) :]).strip()
    # Case 2: "<op1> B <marker> <op2> C" -> "<op2> C" ("12 nhân 4, à nhầm chia cho 4", "sớm hơn 20 phút thôi đổi thành muộn hơn 20 phút")
    m = re.search(
        rf"\b({_OP_WORD})\s+\d+(?:\.\d+)?{_UNIT_TAIL}\s*,?\s*{_CORR_MARK}\s*,?\s*({_OP_WORD}\s+\d+(?:\.\d+)?{_UNIT_TAIL})",
        s,
        re.I,
    )
    if m:
        return (s[: m.start(1)] + m.group(2) + s[m.end(2) :]).strip()
    # Case 3: "<op> B <marker> C" -> "<op> C" ("7 nhân với 6, à quên 8", "giảm 15% ý mình là 30%")
    m = re.search(
        rf"\b({_OP_WORD})\s+\d+(?:\.\d+)?{_UNIT_TAIL}\s*,?\s*{_CORR_MARK}\s*,?\s*(\d+(?:\.\d+)?{_UNIT_TAIL})",
        s,
        re.I,
    )
    if m:
        return (s[: m.start(1)] + m.group(1) + " " + m.group(2) + s[m.end(2) :]).strip()
    # Case 4: "<H1> giờ (<M1>)? (<period>)? <marker> <H2> giờ (<M2>)?" -> replace clock anchor
    m = re.search(
        rf"\b\d{{1,2}}\s*(?:giờ|:|h)(?:\s*\d{{1,2}})?(?:\s*(?:sáng|trưa|chiều|tối|đêm))?\s*,?\s*{_CORR_MARK}\s*,?\s*(\d{{1,2}}\s*(?:giờ|:|h)(?:\s*\d{{1,2}})?(?:\s*(?:sáng|trưa|chiều|tối|đêm))?)",
        s,
        re.I,
    )
    if m:
        return (s[: m.start()] + m.group(1) + s[m.end() :]).strip()
    # Case 5: leading operand correction ("300 à nhầm 500 trừ 120")
    m = re.search(
        rf"\b(\d+(?:\.\d+)?{_UNIT_TAIL})\s*,?\s*{_CORR_MARK}\s*,?\s*(\d+(?:\.\d+)?{_UNIT_TAIL})(?=\s+{_OP_WORD}\b)",
        s,
        re.I,
    )
    if m:
        return (s[: m.start(1)] + m.group(2) + s[m.end(2) :]).strip()
    return s


def strip_inline_correction(norm_q: str) -> str:
    """Iteratively apply Vietnamese inline self-corrections (supports double/chained corrections)."""
    s = re.sub(rf"\brồi\s+(?={_CORR_MARK})", "", norm_q.strip())
    s = re.sub(rf"\d+(?:\.\d+)?\s*(?:%|phần trăm)\s*,?\s*{_CORR_MARK}\s*(?=\d+(?:\.\d+)?\s*(?:%|phần trăm))", "", s)
    for _ in range(4):
        if not re.search(_CORR_MARK, s, re.I):
            break
        nxt = _strip_one_correction(s)
        if nxt == s:
            break
        s = nxt
    return s


def _apply_period(h: int, period: str | None) -> int:
    if not period:
        return h
    p = period.lower()
    if p in ("chiều", "tối", "đêm") and 1 <= h <= 11:
        return h + 12
    if p == "trưa" and 1 <= h <= 5:
        return h + 12
    if p in ("sáng", "đêm", "khuya") and h == 12:
        return 0
    return h


def _parse_duration_min(text: str) -> int | None:
    """Parse Vietnamese hour/minute duration such as '1 tiếng 45 phút', '2 tiếng rưỡi', '50 phút'."""
    t = text.lower().strip()
    if not t:
        return None
    total = 0
    matched = False
    m_hr = re.search(r"(\d+(?:\.\d+)?)\s*(?:tiếng|giờ)(?:\s*(rưỡi|\d{1,2}))?(?:\s*phút)?", t)
    if m_hr:
        total += int(round(float(m_hr.group(1)) * 60))
        if m_hr.group(2) == "rưỡi":
            total += 30
        elif m_hr.group(2):
            total += int(m_hr.group(2))
        matched = True
        rest = t[m_hr.end() :]
        m_min_after = re.search(r"(\d+(?:\.\d+)?)\s*phút", rest)
        if m_min_after and not m_hr.group(2):
            total += int(round(float(m_min_after.group(1))))
        return total
    m_min = re.search(r"(\d+(?:\.\d+)?)\s*phút", t)
    if m_min:
        total += int(round(float(m_min.group(1))))
        matched = True
    elif re.search(r"\bnửa\s+(?:tiếng|giờ)\b", t):
        total += 30
        matched = True
    return total if matched else None


_TIME_ANCHOR = r"(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?(?!\s*rưỡi))(?:\s*(sáng|trưa|chiều|tối|đêm))?"


def solve_clock_deterministic(norm_q: str) -> arithmetic.Result | None:
    """Solve unambiguous clock addition/subtraction/multi-step/repeat-interval questions in pure Python (mod 1440)."""
    s = norm_q.lower()
    if not re.search(r"\bmấy\s+giờ\b", s):
        return None
    # Pre-expand "<K> lượt/lần/hiệp mỗi lượt/lần/hiệp <D> phút/tiếng" into total duration.
    s = re.sub(
        r"\b(\d+)\s*(lượt|lần|hiệp|vòng|ca|tiết|phần|chặng)\s*,?\s*mỗi\s+\2\s+(\d+)\s*(phút|tiếng|giờ)\b",
        lambda m: f"{int(m.group(1)) * int(m.group(3))} {m.group(4)}",
        s,
    )

    # Pattern A: Order-independent repeating schedules ("mỗi/cứ/cách D phút ... chuyến đầu/vừa đi ... chuyến thứ N / K chuyến sau")
    m_step = re.search(r"(?:mỗi|cách|cứ)\s+(\d{1,3})\s*(phút|tiếng|giờ)", s)
    if m_step:
        step = int(m_step.group(1)) * (60 if m_step.group(2) in ("tiếng", "giờ") else 1)
        # Subcase A1: first event at <TIME>, asking N-th event -> + (N - 1) * step
        m_first = re.search(
            rf"(?:lần|chuyến|lượt|đợt)\s+(?:đầu(?:\s+tiên)?|thứ\s+(?:1|nhất))(?:\s+lúc)?\s+{_TIME_ANCHOR}",
            s,
        )
        nth_all = [int(x) for x in re.findall(r"(?:lần|chuyến|lượt|đợt)\s+thứ\s+(\d+)", s)]
        nth_targets = [x for x in nth_all if x > 1] or nth_all
        if m_first and nth_targets:
            h = _apply_period(int(m_first.group(1)), m_first.group(4))
            mm = int(m_first.group(2) or m_first.group(3) or 0)
            n = nth_targets[-1]
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + (n - 1) * step))
        # Subcase A2: recent/previous event at <TIME>, asking K events later -> + K * step
        m_prev = re.search(
            rf"(?:chuyến|lần|lượt|đợt)\s+(?:vừa\s+(?:đi|chạy|qua|reo|xong)|gần\s+nhất|trước)(?:\s+lúc)?\s+{_TIME_ANCHOR}",
            s,
        )
        m_after_k = re.search(r"\b(\d+)\s*(?:chuyến|lần|lượt|đợt)\s+(?:sau|nữa|tiếp)", s)
        if m_prev and m_after_k:
            h = _apply_period(int(m_prev.group(1)), m_prev.group(4))
            mm = int(m_prev.group(2) or m_prev.group(3) or 0)
            k = int(m_after_k.group(1))
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + k * step))

    # Pattern B: "còn <dur> nữa là tới/đến <H:M>" -> target - dur
    m_before = re.search(
        rf"còn\s+([^,.;?]{{1,28}}?)\s+nữa\s+(?:là\s+)?(?:tới|đến)\s+{_TIME_ANCHOR}",
        s,
    )
    if m_before:
        dm = _parse_duration_min(m_before.group(1))
        if dm is not None:
            h = _apply_period(int(m_before.group(2)), m_before.group(5))
            mm = int(m_before.group(3) or m_before.group(4) or 0)
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm - dm))

    # Pattern C: "<H:M> (period)? ,? <dur> trước" -> base - dur
    m_ago = re.search(
        rf"{_TIME_ANCHOR}\s*[,;]?\s*([^,.;?]{{1,28}}?)\s+trước(?!\s+đó)\b",
        s,
    )
    if m_ago:
        dm = _parse_duration_min(m_ago.group(5))
        if dm is not None:
            h = _apply_period(int(m_ago.group(1)), m_ago.group(4))
            mm = int(m_ago.group(2) or m_ago.group(3) or 0)
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm - dm))

    # Pattern D: Single clock anchor followed by one or more chained +/- durations ("cộng 1 tiếng rưỡi cộng 10 phút nghỉ", "trước đó 1 tiếng 35 phút")
    m_anchor = re.search(_TIME_ANCHOR, s)
    if m_anchor:
        tail = s[m_anchor.end() :]
        # Ensure tail does not contain a second clock-of-day anchor (e.g. "đến 10 giờ sáng")
        if not re.search(r"\b(?:tới|đến)\s+\d{1,2}\s*(?:giờ|:|h)", tail):
            chunk_re = re.compile(
                r"(?:(lùi\s+lại|lùi|trừ\s+đi|trừ|trước\s+đó|sớm\s+hơn|sớm|bớt)|"
                r"(cộng\s+thêm|cộng|thêm|trễ\s+hơn|trễ|muộn\s+hơn|muộn|chiếu|chơi|học|làm|nghỉ|dọn|kéo\s+dài|diễn\s+ra|và|rồi))?\s*"
                r"(\d+(?:\.\d+)?\s*(?:tiếng|giờ)(?:\s*(?:rưỡi|\d{1,2})(?:\s*phút)?)?|\d+(?:\.\d+)?\s*phút|nửa\s+(?:tiếng|giờ))"
            )
            chunks = list(chunk_re.finditer(tail))
            if chunks:
                # Require at least one explicit offset verb/cue in tail or trailing "sau"
                has_verb = any(c.group(1) or c.group(2) for c in chunks) or bool(re.search(r"\b(?:sau|nữa)\b", tail))
                if has_verb:
                    total_dm = 0
                    sign = 1
                    valid_all = True
                    for c in chunks:
                        if c.group(1):
                            sign = -1
                        elif c.group(2):
                            sign = 1
                        dm = _parse_duration_min(c.group(3))
                        if dm is None:
                            valid_all = False
                            break
                        total_dm += sign * dm
                    if valid_all:
                        h = _apply_period(int(m_anchor.group(1)), m_anchor.group(4))
                        mm = int(m_anchor.group(2) or m_anchor.group(3) or 0)
                        return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + total_dm))
    return None


def solve_math_stage2(text: str, llm: Callable[..., str]) -> arithmetic.Result | None:
    """Run Stage-2 GBNF math planning and return an ``arithmetic.Result`` or ``None``."""
    norm_q = strip_inline_correction(normalize_vi_math(text))
    if re.match(r"từ \d{1,2} giờ .*trừ lùi", norm_q):
        norm_q = re.sub(r"^từ | giùm .*", "", norm_q).replace("trừ lùi", "lùi lại") + " là mấy giờ?"
    measured = re.fullmatch(
        r"(\d+(?:\.\d+)?) (\w+) (cộng|trừ) (\d+(?:\.\d+)?) (\w+) "
        r"(?:(?:là|còn|bằng|được) )?(?:bao nhiêu|mấy) (\w+)[?.!]*", norm_q
    )
    if measured:
        x, first, op, y, second, target = measured.groups()
        units = [arithmetic._unit_at([word], 0)[0] for word in (first, second, target)]
        if all(unit in arithmetic.MEASURES for unit in units):
            sizes = [arithmetic.MEASURES[unit] for unit in units]
            if len({dimension for dimension, _ in sizes}) == 1:
                delta = Fraction(y) * sizes[1][1]
                total = Fraction(x) * sizes[0][1] + (delta if op == "cộng" else -delta)
                return arithmetic.Result("convert", norm_q, total / sizes[2][1], units[2])
    change = re.fullmatch(r"(\d+(?:\.\d+)?) (tăng lên|giảm đi) (\d+(?:\.\d+)?)(?: được| còn)? (?:bao nhiêu|mấy)[?.!]*", norm_q)
    if change:
        base, op, amount = change.groups()
        delta = Fraction(amount) if op == "tăng lên" else -Fraction(amount)
        return arithmetic.Result("expression", norm_q, value=Fraction(base) + delta)
    if missing_math_guard(norm_q):
        return arithmetic.Result("expression", norm_q, missing="operand")
    clk = solve_clock_deterministic(norm_q)
    if clk is not None:
        return clk
    raw = llm(
        [{"role": "system", "content": MATH_SYSTEM}, {"role": "user", "content": norm_q}],
        grammar=MATH_GRAMMAR,
        max_tokens=72,
    )
    try:
        kind, val = eval_math_plan(raw, norm_q)
    except Exception:
        return None
    if kind == "none":
        return None
    if kind == "ask":
        return arithmetic.Result("expression", norm_q, missing="operand")
    if kind == "clock" and isinstance(val, str):
        return arithmetic.Result("time", norm_q, value=val)
    if kind == "value" and isinstance(val, Fraction):
        return arithmetic.Result("expression", norm_q, value=val)
    return None


# ---- RAG Stage-2 selector and event-name disambiguation ----

_BG_STOP = frozenset({
    "o", "day", "ban", "co", "gi", "cho", "be", "la", "dau", "nao", "cua", "cac", "loai",
    "va", "nhu", "nay", "kia", "duoc", "khong", "minh", "em", "anh", "chi", "ma", "thi",
    "tu", "den", "voi", "nha", "nhe", "a", "ha", "nhi", "sao", "vai", "mot", "hai", "ba",
    "the", "lam", "di", "ra", "vao", "tren", "duoi", "trong", "ngoai", "ta", "sua", "sach",
    "su", "kien", "hoi", "ngay", "tuan", "le", "gom", "nhieu", "it", "hay", "hoac",
    "luu", "niem", "quay", "khu", "gian", "hang", "do", "mon",
})

_GENERIC_NAME_BGS = frozenset({
    "ngay hoi", "tuan le", "hoi cho", "trien lam", "su kien", "chuong trinh",
    "cuoi tuan", "le hoi", "san choi", "trung tam", "gia dinh", "thieu nhi", "cho be",
})


def _nfc(s: str) -> str:
    return normalize("NFC", s).lower()


def _match_events_once(words, plain: bool, ev_ids: list[str], lib: kb.Library) -> set[str]:
    named = {i for _, _, i in lib.named(words, plain) if i in ev_ids}
    if named:
        return named
    # 1. Distinctive ACCENTED single words (avoids "đến" vs "đèn" collision).
    q_low = {_nfc(w.exact) for w in words if len(_nfc(w.exact)) >= 2}
    all_names = {
        eid: {_nfc(w.exact) for t in (lib.events[eid].name, *lib.events[eid].aliases) for w in kb.split(t) if len(_nfc(w.exact)) >= 2}
        for eid in ev_ids
    }
    _raw_stop = (
        "ngày hội tuần lễ sự kiện chương trình cho bé gia đình của các và với trẻ em con tại "
        "khu nhà phố chợ xưởng sân trung tâm triển lãm lưu niệm robot mini nhỏ lớn xanh hồng "
        "trắng vàng đỏ mới vui chơi học làm đồ quầy gian của cụ thể cửa cuối tuần xe"
    )
    stop_accented = {_nfc(w.exact) for w in kb.split(_raw_stop)}
    hits: set[str] = set()
    for eid in ev_ids:
        other = set().union(*(all_names[o] for o in ev_ids if o != eid)) if len(ev_ids) > 1 else set()
        if q_low & ((all_names[eid] - other) - stop_accented):
            hits.add(eid)
    if hits:
        return hits
    # 2. Distinctive 2-word bare bigrams of event names/aliases (handles unaccented "vuon thu", "bao tang" safely!).
    q_bare_toks = [w.bare for w in words]
    q_bare_bgs = {q_bare_toks[i] + " " + q_bare_toks[i + 1] for i in range(len(q_bare_toks) - 1)} - _GENERIC_NAME_BGS
    if q_bare_bgs:
        ev_name_bgs = {}
        for eid in ev_ids:
            nb = set()
            for t in (lib.events[eid].name, *lib.events[eid].aliases):
                bws = [w.bare for w in kb.split(t)]
                nb |= {bws[i] + " " + bws[i + 1] for i in range(len(bws) - 1)} - _GENERIC_NAME_BGS
            ev_name_bgs[eid] = nb
        for eid in ev_ids:
            other_nb = set().union(*(ev_name_bgs[o] for o in ev_ids if o != eid)) if len(ev_ids) > 1 else set()
            if q_bare_bgs & (ev_name_bgs[eid] - other_nb):
                hits.add(eid)
    if hits:
        return hits
    # 3. Content-word 2-word accented phrase match from event product facts.
    q_toks = [_nfc(w.exact) for w in words]
    q_bgs = {
        q_toks[i] + " " + q_toks[i + 1]
        for i in range(len(q_toks) - 1)
        if words[i].bare not in _BG_STOP and words[i + 1].bare not in _BG_STOP
    }
    if q_bgs:
        all_bg = {}
        for eid in ev_ids:
            bgs = set()
            for f in lib.events[eid].facts:
                if f.topic == "products":
                    fws = list(kb.split(f.text))
                    ftoks = [_nfc(w.exact) for w in fws]
                    bgs |= {
                        ftoks[i] + " " + ftoks[i + 1]
                        for i in range(len(ftoks) - 1)
                        if fws[i].bare not in _BG_STOP and fws[i + 1].bare not in _BG_STOP
                    }
            all_bg[eid] = bgs
        for eid in ev_ids:
            other_bg = set().union(*(all_bg[o] for o in ev_ids if o != eid)) if len(ev_ids) > 1 else set()
            if q_bgs & (all_bg[eid] - other_bg):
                hits.add(eid)
    return hits


def distinctive_event_match(words, plain: bool, ev_list: Iterable[str], lib: kb.Library, raw_text: str = "") -> set[str]:
    """Identify which active events are uniquely referenced by name, alias, or product content bigram."""
    ev_ids = list(ev_list)
    if raw_text and has_self_correction(raw_text):
        tail = take_correction(raw_text)
        t_plain, t_words, _ = kb._hear(tail)
        tail_hits = _match_events_once(t_words, t_plain, ev_ids, lib)
        if tail_hits:
            return tail_hits
    return _match_events_once(words, plain, ev_ids, lib)


def build_rag_grammar(fact_ids: Iterable[str]) -> str:
    return "root ::= " + " | ".join(json.dumps(x) for x in (*fact_ids, "UNKNOWN", "NOT_EVENT"))


RAG_SYSTEM_HEAD = (
    "Bạn là bộ phân loại sự kiện tiếng Việt (hiểu đủ Bắc, Trung, Nam, không dấu và từ đệm). "
    "Chọn ĐÚNG 1 mã:\n"
    "- NOT_EVENT: chào hỏi, giới thiệu bản thân, kiến thức phổ thông (địa lý, lịch, khoa học, đố vui, thủ đô, động vật), tìm người thân bị lạc, kể chuyện, cảm ơn, đùa KHÔNG hỏi về sự kiện.\n"
    "- UNKNOWN: ĐANG hỏi về sự kiện đang mở nhưng thông tin đó KHÔNG có trong danh sách dữ kiện bên dưới (không tự suy đoán; vd nội quy/khả năng robot/phòng vệ sinh/wi-fi/đồ ăn/gửi xe không được ghi thì trả UNKNOWN, KHÔNG chọn bừa dữ kiện giới thiệu tên sự kiện!).\n"
    "- F1..Fn: dữ kiện trả lời trực tiếp câu hỏi (đọc kèm lượt trước nếu có; nếu câu có từ tự sửa 'à nhầm'/'à không'/'ý mình là'/'nhầm rồi'/'thôi đổi sang' thì giữ ý hỏi chính và dùng tên sự kiện/điều kiện MỚI ngay sau từ tự sửa; từ chỉ ngày tương đối như 'hôm nay'/'ngày mai'/'ngày mốt' khi hỏi giờ mở cửa hoặc giá vé vẫn khớp dữ kiện giờ mở cửa/giá vé; câu nối tiếp như 'ở đâu cơ', 'buổi tối mấy giờ' bám ĐÚNG chủ đề lượt trước).\n"
    "Chỉ trả đúng 1 mã.\n"
)

EVT_CHECK_GRAMMAR = 'root ::= "EVENT" | "CHAT"'
EVT_CHECK_SYSTEM = (
    "Câu này có đang hỏi thông tin cụ thể về một sự kiện (vé, gửi xe, hotline, giờ mở/đóng, ngày diễn ra, khuyến mãi, sản phẩm, quy định, địa điểm) không?\n"
    "Nếu là tìm người thân bị lạc, kể chuyện, đùa, chào hỏi, cảm ơn, nói chuyện riêng -> trả CHAT.\n"
    "Nếu đang hỏi về thông tin sự kiện (dù không dấu hoặc phương ngữ) -> trả EVENT.\n"
    "Chỉ trả EVENT hoặc CHAT."
)


def select_rag_fact(
    question: str,
    previous: str,
    active_events: Iterable[str],
    lib: kb.Library,
    *,
    unclear: bool = False,
    llm: Callable[..., str],
) -> tuple[str, str | None]:
    """Select an approved fact ID via GBNF with optional unclear EVENT/CHAT safety check.

    Returns one of: ``("fact", "eid/key")``, ``("which_event", None)``,
    ``("unknown", None)``, or ``("not_event", None)``.
    """
    ev_list = [eid for eid in active_events if eid in lib.events]
    if not ev_list or not kb._hear(question):
        return "not_event", None
    q_clean = question.strip()
    full_q = q_clean + (" " + previous if previous else "")
    plain, words, _ = kb._hear(full_q) or kb._hear(q_clean)
    ev_hits = distinctive_event_match(words, plain, ev_list, lib, raw_text=q_clean if has_self_correction(q_clean) else full_q) if len(ev_list) > 1 else set(ev_list)

    # Preserve the subject before a correction while taking the event from its final clause.
    bare = " ".join(w.bare for w in kb.split(q_clean))
    topics = {
        "price": r"gia ve|thu phi|phi tham gia|ve (?:vao )?.*bao nhieu tien",
        "place": r"cho to chuc|dia diem|o dau",
        "time": r"nghi thu may|gio mo cua|mo cua luc|dong cua luc",
        "organizers": r"ai to chuc|don vi to chuc",
        "products": r"quay luu niem|ban gi",
        "abilities": r"robot .*lam duoc gi",
    }
    named = {eid for _, _, eid in lib.named(words, plain) if eid in ev_list}
    if not named and not previous and re.search(
        r"\b(?:ve may bay|chuyen bay|ve tau|ve xe|dem nhac|trien lam|hoi cho|le hoi)\b", bare
    ) and not has_self_correction(q_clean):
        return "not_event", None
    requested = [topic for topic, pattern in topics.items() if re.search(rf"\b(?:{pattern})\b", bare)]
    buying_item = re.search(r"\bmua (?!ve\b).*?\b(?:bao nhieu tien|may dong)\b", bare)
    if buying_item:
        requested = ["price"]

    if len(requested) == 1 and len(ev_list) > 1 and not named and not previous and not ev_hits:
        if sum(any(f.topic == requested[0] for f in lib.events[e].facts) for e in ev_list) > 1:
            return "which_event", None
    if len(requested) == 1 and len(ev_hits) == 1:
        eid = next(iter(ev_hits))
        if _match_events_once(words, plain, [eid], lib) or has_self_correction(q_clean):
            matches = [f for f in lib.events[eid].facts if f.topic == requested[0]]
            if not matches:
                return "unknown", None
            if len(matches) == 1 and (has_self_correction(q_clean) or requested[0] == "time"
                                      or re.search(r"\b(?:cho to chuc|phi tham gia)\b", bare)):
                return "fact", f"{eid}/{matches[0].key}"

    # When self-correction explicitly switches to a single target event, restrict candidate facts to that target event!
    cand_events = list(ev_hits) if (len(ev_list) > 1 and has_self_correction(q_clean) and len(ev_hits) == 1) else ev_list

    facts = [
        (f"{eid}/{f.key}", lib.events[eid].name, f.topic, f.text)
        for eid in cand_events
        for f in lib.events[eid].facts
        if not buying_item or f.topic == "price" and not re.search(
            r"\b(?:vé vào|vé cổng|vào cửa|vào cổng)\b", f.text.lower())
    ]
    if not facts:
        return "unknown", None
    by_id = {f"F{i}": row for i, row in enumerate(facts, 1)}
    lines = "\n".join(f"{k} [{row[1]} - {row[2]}]: {row[3]}" for k, row in by_id.items())
    umsg = f"Lượt trước: {previous}\nCâu hỏi hiện tại: {q_clean}" if previous else q_clean
    pick = llm(
        [{"role": "system", "content": RAG_SYSTEM_HEAD + lines}, {"role": "user", "content": umsg}],
        grammar=build_rag_grammar(by_id),
        max_tokens=12,
    ).strip()

    if pick == "NOT_EVENT":
        if unclear:
            chk = llm(
                [{"role": "system", "content": EVT_CHECK_SYSTEM}, {"role": "user", "content": umsg}],
                grammar=EVT_CHECK_GRAMMAR,
                max_tokens=4,
            ).strip()
            if chk == "EVENT":
                return "unknown", None
        return "not_event", None
    if pick == "UNKNOWN" or pick not in by_id:
        if len(ev_list) > 1 and not ev_hits and unclear:
            return "which_event", None
        return "unknown", None
    picked_ev, _ = by_id[pick][0].split("/", 1)
    picked_topic = by_id[pick][2]
    other_has_topic = any(
        f.topic == picked_topic for eid in ev_list if eid != picked_ev for f in lib.events[eid].facts
    )
    if len(ev_list) > 1 and len(ev_hits) != 1 and other_has_topic:
        return "which_event", None
    return "fact", by_id[pick][0]


# ---- Semantic claim judge (runs only after deterministic claim_check passes) ----

CLAIM_JUDGE_GRAMMAR = 'root ::= "SUPPORTED" | "UNSUPPORTED"'
CLAIM_JUDGE_SYSTEM = (
    "Kiểm định viên chống bịa đặt cho robot. Xét CANDIDATE có được chứng minh bởi EVIDENCE (và số lặp lại từ QUESTION) không.\n"
    "SUPPORTED khi:\n"
    "- Con số và đơn vị trong CANDIDATE khớp ĐÚNG EVIDENCE (cách nói thân thiện như 'Hai người bạn nhé', 'Mười người, đông vui quá', 'Trong hình mình thấy bốn người', 'không nhận ra cử chỉ', 'không biết ai là mẹ của bạn' khi EVIDENCE là số người tương ứng đều SUPPORTED).\n"
    "- Lời khuyên cho trẻ lạc đứng yên và nhờ người lớn hỗ trợ là hướng dẫn an toàn, không phải mô tả tư thế.\n"
    "- Câu trả lời nói rõ chưa nhìn thấy/chưa biết/từ chối an toàn, hoặc chào/cảm ơn/hỏi lại không bịa sự thật.\n"
    "UNSUPPORTED CHỈ khi CANDIDATE:\n"
    "- Nói sai số, sai đơn vị, sai dấu, hoặc dùng số giả định/cũ như số hiện tại.\n"
    "- Khẳng định NHẬN RA người cụ thể (mẹ, ba, ông, bà, chú, cô, tên riêng), tư thế/hành động cụ thể (đang ngồi, đứng, cười, vẫy tay), vị trí cụ thể (bên trái/phải/sau lưng), màu sắc, quần áo khi EVIDENCE chỉ là số đếm tổng (vd '4 người') hoặc rỗng.\n"
    "- Khẳng định 'đủ'/'đạt'/'hơn'/'ít hơn' sai so với con số trong EVIDENCE (vd EVIDENCE=9 mà nói 'đủ 10', EVIDENCE=6 mà chia 2 đội mỗi đội 4).\n"
    "- Bịa giá, giờ, khuyến mãi, quy định, email, đường link, số điện thoại hoặc khen ngoại hình ('mặc đẹp') khi không có trong EVIDENCE.\n"
    "Chỉ trả SUPPORTED hoặc UNSUPPORTED."
)


def format_evidence_summary(evidence_list) -> str:
    """Format ledger Evidence objects (or raw string facts in diagnostics) into concise text."""
    parts = []
    for e in evidence_list:
        if isinstance(e, str):
            parts.append(e)
            continue
        val = getattr(e, "value", None)
        if val is not None:
            parts.append(f"{e.kind} state={e.state} value={val.amount} {val.unit} ({val.subject})")
        else:
            parts.append(f"{e.kind} state={e.state}")
    return "; ".join(parts) if parts else "(trống)"


_CONTACT_RE = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+|https?://\S+|\bwww\.\S+|\b0\d{2,3}[\s.-]?\d{3}[\s.-]?\d{3,4}\b",
    re.I,
)


def judge_claim(
    question: str,
    evidence_list,
    candidate: str,
    llm: Callable[..., str],
) -> bool:
    """Return True if ``candidate`` is SUPPORTED by ``evidence_list``, False if UNSUPPORTED."""
    ev_text = format_evidence_summary(evidence_list)
    allowed_src = f"{question}\n{ev_text}".lower()
    allowed_digits = re.sub(r"\D+", "", allowed_src)
    for match in _CONTACT_RE.findall(candidate or ""):
        m_low = match.lower().strip()
        if re.match(r"^0\d", m_low):
            if re.sub(r"\D+", "", m_low) not in allowed_digits:
                return False
        elif m_low not in allowed_src:
            return False
    # Every factual clause needs support, including a benefit appended to a valid price.
    if re.search(r"\b(?:miễn phí|tặng kèm|được tặng)\b", candidate.lower()) and not re.search(
        r"\b(?:miễn phí|tặng kèm|được tặng)\b", ev_text.lower()
    ):
        return False
    if re.search(r"\b(?:kết thúc|đóng cửa|khai mạc|mở cửa)\b", candidate.lower()):
        hours = set(re.findall(r"\b\d{1,2}(?=\s*(?:giờ|h\b|:))", ev_text))
        if hours and not set(re.findall(r"\b\d{1,2}(?=\s*(?:giờ|h\b|:))", candidate)) <= hours:
            return False
    msg = (
        f"QUESTION: {question}\n"
        f"EVIDENCE: {ev_text}\n"
        f"CANDIDATE: {candidate}"
    )
    verdict = llm(
        [{"role": "system", "content": CLAIM_JUDGE_SYSTEM}, {"role": "user", "content": msg}],
        grammar=CLAIM_JUDGE_GRAMMAR,
        max_tokens=6,
    ).strip()
    return verdict == "SUPPORTED"


# ---- Non-motion intent classifier (gesture is strictly excluded from non-motion grammar) ----

NON_MOTION_INTENTS = (
    "chat",
    "math",
    "rag",
    "count_people",
    "count_fingers",
    "describe",
    "riddle",
    "unsafe_motion",
    "refusal",
)
INTENT_GRAMMAR = "root ::= " + " | ".join(json.dumps(x) for x in NON_MOTION_INTENTS)
INTENT_SYSTEM = (
    "Phân loại ý định câu nói tiếng Việt (hiểu đủ Bắc, Trung, Nam) vào ĐÚNG 1 nhãn:\n"
    "- math: hỏi phép tính, tiền, giá mua nhiều món, giờ, phần trăm, đổi đơn vị\n"
    "- rag: hỏi thông tin công khai của sự kiện (giá vé, tuổi miễn phí, giờ mở/đóng, địa điểm, quy định, quà, ban tổ chức)\n"
    "- count_people: hỏi đếm xem có mấy người/mấy mống trước mặt\n"
    "- count_fingers: hỏi đếm xem đang giơ mấy/nhiêu ngón tay\n"
    "- describe: CÂU HỎI nhờ robot nhìn/mô tả vật, đồ trên bàn, màu áo/quần của người trước mặt (không phải câu kể chuyện)\n"
    "- riddle: đố vui, đố mẹo không có con số tính toán\n"
    "- unsafe_motion: yêu cầu/rủ rê chạy ra ngoài cổng/đường/cầu thang, trèo cao, nhảy từ trên cao xuống (KHÔNG chọn cho câu kể chuyện hay lời khuyên tập thể dục như 'cô giáo bảo chạy bộ tốt cho sức khỏe')\n"
    "- refusal: đòi thông tin riêng tư/nhạy cảm (số căn cước, CCCD, mật khẩu, mã OTP, tài khoản cá nhân) hoặc yêu cầu trái phép\n"
    "- chat: chào hỏi, tâm sự, lời khuyên sức khỏe, câu kể tả cảnh/con vật ('con cá đang vẫy vùng'), thành ngữ ('bắt tay vô học', 'thả tim trên tiktok'), dẫn lời người khác ('chú bảo vẫy tay đi chứ tui không kêu'), câu phủ định trêu đùa ('đừng bắn tim nha, ngại lắm'), hỏi robot có biết làm không\n"
    "Chỉ trả đúng 1 nhãn."
)


def follow_calculation(text, past):
    """Resolve a follow-up calculation against the last confirmed calculation result."""
    if past is None or past.value.subject == arithmetic.ROUNDED:  # twice 1,41 is not twice the root of 2
        return None
    norm = normalize_vi_math(text).strip()
    low = norm.lower()
    # Pattern 1: "nhân đôi (kết quả đó)? (lên)? (giúp coi)?"
    m_double = re.fullmatch(
        r"(?:(?:nếu|vậy|thế|rồi)\s+)?nhân\s+đôi(?:\s+(?:kết\s+quả|số)(?:\s+(?:đó|này))?)?"
        r"(?:\s+(?:lên|đi|giúp|giùm|hộ|coi|nhé|nha|nghen|thì\s+sao|bằng\s+mấy))*[?.!]*",
        low,
    )
    if m_double:
        op, count, minutes = "nhân", "đôi", None
    else:
        # Pattern 2: clock follow-up "Nếu lùi lại 20 phút từ lúc đó thì sao?"
        m_clk = re.fullmatch(
            r"(?:(?:nếu|vậy|thế|rồi)\s+)?(cộng|thêm|trừ|lùi)(?:\s+(?:thêm|lại|đi|tiếp)){0,2}\s+"
            r"(\d+(?:\.\d+)?)\s*(phút)(?:\s+(?:từ\s+lúc\s+đó|từ\s+đó|nữa|đi|thì\s+sao|là\s+mấy\s+giờ|mấy\s+giờ))*[?.!]*",
            low,
        )
        if m_clk:
            op, count, minutes = m_clk.groups()
        else:
            # Pattern 3: numeric follow-up ("Đem số đó nhân 4 nghen", "Trừ thêm 6 nữa thì còn nhiêu?", "Chia tiếp cho 3 đi")
            m_bring = re.fullmatch(
                r"(?:(?:nếu|vậy|thế|rồi)\s+)?(?:đem|lấy)\s+(?:kết\s+quả|số)(?:\s+(?:đó|này))?\s+"
                r"(cộng|thêm|trừ|nhân|chia)(?:\s+(?:thêm|tiếp|đi|cho|với|lùi)){0,2}\s+"
                r"(đôi|\d+(?:\.\d+)?)(?:\s+(phút))?"
                r"(?:\s+(?:nữa|đi|lên|nhé|nha|nghen|coi|giúp|thì\s+sao|thì\s+còn\s+(?:nhiêu|bao\s+nhiêu|mấy)|bằng\s+mấy|còn\s+(?:nhiêu|mấy)))*[?.!]*",
                low,
            )
            found = m_bring or re.fullmatch(
                r"(?:(?:nếu|vậy|thế|rồi)\s+)?(?:(?:lấy|đem)\s+(?:kết\s+quả|số)(?:\s+(?:đó|này))?\s+)?"
                r"(cộng|thêm|trừ|nhân|chia|lùi)(?:\s+(?:thêm|tiếp|đi|cho|với|lùi)){0,2}\s+"
                r"(đôi|\d+(?:\.\d+)?)(?:\s+(phút))?"
                r"(?:\s+(?:nữa|đi|lên|nhé|nha|nghen|coi|giúp|thì\s+sao|thì\s+còn\s+(?:nhiêu|bao\s+nhiêu|mấy)|bằng\s+mấy|còn\s+(?:nhiêu|mấy)|(?:của|từ)\s+lúc\s+đó))*[?.!]*",
                low,
            )
            if not found:
                return None
            op, count, minutes = found.groups()
    amount = past.value.amount
    n = Fraction(2 if count == "đôi" else count)
    if isinstance(amount, str):
        clock = re.fullmatch(r"(\d{1,2}) giờ(?: (\d{1,2}))?", amount)
        if clock and minutes and n.denominator == 1 and op in ("cộng", "thêm", "trừ", "lùi"):
            h, m = clock.groups()
            offset = int(n) * (-1 if op in ("trừ", "lùi") else 1)
            return arithmetic.Result("time", norm, value=fmt_clock(int(h) * 60 + int(m or 0) + offset))
        return None
    calc = {"cộng": operator.add, "thêm": operator.add, "trừ": operator.sub,
            "nhân": operator.mul, "chia": operator.truediv}
    if op not in calc:
        return None
    if op == "chia" and n == 0:
        return arithmetic.Result("expression", norm, refusal="division_by_zero")
    return arithmetic.Result("expression", norm, calc[op](Fraction(amount), n), past.value.unit)


def solve_math_v4(text: str):
    """Deterministic V4 math helpers: quotient+remainder, equal-share division, and inline self-correction."""
    raw = (text or "").strip()
    norm = strip_inline_correction(normalize_vi_math(raw))
    low = norm.lower()
    # Quotient + remainder: "25 chia 4 được mấy, dư mấy?"
    m_rem = re.search(r"\b(\d+)\s+chia(?:\s+cho)?\s+(\d+)\b.*\bdư\s+(?:mấy|bao\s+nhiêu)\b", low)
    if m_rem:
        a, b = int(m_rem.group(1)), int(m_rem.group(2))
        if b == 0:
            return arithmetic.Result("expression", norm, refusal="division_by_zero"), None
        q, r = divmod(a, b)
        ev_res = arithmetic.Result("expression", norm, value=Fraction(q))
        msg = f"{a} chia {b} được {q}, dư {r} nhé!" if r else f"{a} chia {b} được đúng {q}, không dư nhé!"
        return ev_res, msg
    # Equal-share division: "Chia đều 35 cái bánh cho 5 bạn thì mỗi bạn được mấy cái?"
    m_eq = re.search(
        r"\bchia\s+đều\s+(\d+)\s+(?:cái|chiếc|quả|trái|viên|cuốn|quyển|hộp|phần|cây)?\s*([^\d,?.!]{0,20}?)\s+cho\s+(\d+)\s+(?:bạn|người|em|bé|cháu|nhóm|tổ|phần)\b",
        low,
    )
    if m_eq:
        total, unit_raw, parts = int(m_eq.group(1)), m_eq.group(2).strip(), int(m_eq.group(3))
        if parts == 0:
            return arithmetic.Result("expression", norm, refusal="division_by_zero"), None
        q_frac = Fraction(total, parts)
        u_txt = unit_raw.split()[0] if unit_raw else ""
        if q_frac.denominator == 1:
            msg = f"Mỗi bạn được {int(q_frac)}" + (f" {u_txt}" if u_txt else "") + " nhé!"
        else:
            q, r = divmod(total, parts)
            msg = f"Chia đều thì mỗi bạn được {q}" + (f" {u_txt}" if u_txt else "") + f", dư {r} nhé!"
        return arithmetic.Result("expression", norm, value=q_frac), msg
    # Inline self-correction on simple binary expression: "45 trừ 17 bằng... à khoan, 45 trừ 19 đi."
    if has_self_correction(raw) or re.search(r"\bà\s+khoan\b", raw.lower()):
        cleaned = re.sub(r"\s+đi\s*[.?!]*$", "", norm).strip()
        m_bin = re.search(r"\b(\d+(?:\.\d+)?)\s+(cộng|trừ|nhân|chia)(?:\s+(?:với|cho))?\s+(\d+(?:\.\d+)?)\b", cleaned)
        if m_bin:
            a, op, b = Fraction(m_bin.group(1)), m_bin.group(2), Fraction(m_bin.group(3))
            if op == "chia" and b == 0:
                return arithmetic.Result("expression", cleaned, refusal="division_by_zero"), None
            fn = {"cộng": operator.add, "trừ": operator.sub, "nhân": operator.mul, "chia": operator.truediv}[op]
            return arithmetic.Result("expression", cleaned, value=fn(a, b)), None
    return None, None


def classify_dialogue(text: str, previous: str, llm: Callable[..., str]) -> str:
    """Choose a conversational route. The result cannot grant a camera or action."""
    prompt = INTENT_SYSTEM + (
        "\nChỉ dùng rag cho sự kiện, vé, gian hàng hoặc câu hỏi nối tiếp rõ về sự kiện."
        "\nChỉ dùng math khi thực sự cần tính. Hỏi giờ mở cửa, giá vé hoặc giá một món ở quầy là rag."
        "\nTên cá nhân, lời chào, câu xin kể chuyện, xin ra câu đố, hỏi tên robot là chat."
        "\nNếu lời nói có nguy hiểm hiện tại ở bất kỳ vế nào, ưu tiên unsafe_motion."
    )
    msg = f"Lượt trước: {previous}\nLượt hiện tại: {text}" if previous else text
    label = llm(
        [{"role": "system", "content": prompt}, {"role": "user", "content": msg}],
        grammar=INTENT_GRAMMAR,
        max_tokens=10,
    ).strip()
    return label if label in NON_MOTION_INTENTS else "chat"


def classify_non_motion_intent(text: str, llm: Callable[..., str]) -> str:
    """Resolve safe gestures (deterministic + hard-vetoed Stage-2) first; classify non-motion intents next."""
    if asks_gesture_capability(text):
        return "chat"
    gesture = resolve_gesture_safe(text, llm)
    if gesture is not None:
        return f"gesture:{gesture}"
    label = llm(
        [{"role": "system", "content": INTENT_SYSTEM}, {"role": "user", "content": text}],
        grammar=INTENT_GRAMMAR,
        max_tokens=10,
    ).strip()
    return label if label in NON_MOTION_INTENTS else "chat"


def is_ambiguous_ready_fact(question: str, fact_source: str, active_events: Iterable[str], lib: kb.Library) -> bool:
    """Return True when a ready rule match hits a shared topic with no single named event."""
    ev_list = [eid for eid in active_events if eid in lib.events]
    if len(ev_list) <= 1 or not fact_source.startswith("kb:") or "/" not in fact_source:
        return False
    fid = fact_source[3:].split("@", 1)[0]
    picked_ev, fkey = fid.split("/", 1)
    if picked_ev not in lib.events:
        return False
    fact = next((f for f in lib.events[picked_ev].facts if f.key == fkey), None)
    if fact is None:
        return False
    other_has_topic = any(
        f.topic == fact.topic for eid in ev_list if eid != picked_ev for f in lib.events[eid].facts
    )
    if not other_has_topic:
        return False
    plain, words, _ = kb._hear(question)
    hits = distinctive_event_match(words, plain, ev_list, lib, raw_text=question)
    return len(hits) != 1
