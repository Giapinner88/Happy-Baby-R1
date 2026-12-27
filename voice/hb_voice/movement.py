"""Orders to move the robot itself: "quay trái", "nhìn thẳng", "đi tới nửa mét", "lùi lại".

turn_view moves only the head and the waist, so clear words are enough. walk_straight and turn_circle ("quay một vòng") take steps with
nothing to walk to, so the robot always asks first and only a yes to that very question starts it (see CameraConsent).

The words come from a transcriber that misses some, so an order is not a list of sentences: it has a word for the movement and
one for the direction, by their sound too, and nothing else that means something. "Quay phim" and "lùi lịch lại" have more.

stops() is the one rule for "stop what you are doing", whatever the body does and whoever wrote the words down.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from . import sayings
from .hearing import sound

MOVE_TOOLS = frozenset({"turn_view", "walk_straight", "turn_circle"})
DEFAULT_M, STEP_M = 0.5, 0.3
LIMITS_M = {"forward": (0.2, 1.0), "backward": (0.2, 0.5)}
ANSWER_S = 20.0  # a yes later than this after the question is about something else

_NUMBERS = {word: value for value, word in enumerate("không một hai ba bốn năm sáu bảy tám chín mười".split())} | {"nửa": 0.5, "lăm": 5, "tư": 4}
_UNITS = {"mét": 1.0, "mết": 1.0, "met": 1.0, "m": 1.0, "bước": STEP_M, "phân": 0.01, "cm": 0.01, "xăng": 0.01, "xen": 0.01, "centimet": 0.01, "tấc": 0.1}
_AMOUNT = re.compile(rf"(?:\b(\d+(?:[.,]\d+)?)\s*|\b(?:({'|'.join(_NUMBERS)})\s+(?:(mươi)\s+(?:({'|'.join(_NUMBERS)})\s+)?)?))"
                     rf"({'|'.join(_UNITS)})\b(?:\s+ti(?:\s+m[eéế]t)?\b)?(\s+rưỡi\b)?")
_SOME = re.compile(r"\b(?:vài|dăm)\s+bước\b|\b(?:một|1)?\s*(?:chút|tí|xíu|ít|đoạn)(?:\s+(?:xíu|tẹo|nữa|thôi))?\b")

# "Quay sang trái được không?" is an order all the same.
_POLITE = re.compile(r"\s+(?:có\s+)?được\s+(?:không|hông|chứ)(?:\s+(?:bạn|em|robot|ạ|vậy|nhỉ))*\s*$")
_CAN_YOU = re.compile(r"^((?:\w+\s+){0,3}có\s+thể\s+.*?)\s+(?:không|hông)(?:\s+(?:bạn|em|robot|ạ|vậy|nhỉ))*\s*$")
_NO_ORDER = re.compile(r"\b(?:nếu|hôm qua|hôm trước|lúc|hồi|khi|vừa|đã|từng|kể|nên|tại sao|vì sao|sao|gì|ai|mấy|bao nhiêu|đâu|chưa|không|chẳng|đừng|"
                       r"chớ|cấm|khỏi|thôi|khoan|dừng|ngừng|hay)\b|\bnào\s+(?!nhé|nha|bạn|em|robot|đi)\w")
_SOMEBODY = re.compile(  # "mình đi lùi thì ngã", but "cho mình", "giúp mình" and "mình muốn bạn"
    r"(?<!cho )(?<!giúp )(?<!hộ )(?<!với )\b(?:mình|tôi|tớ|tao|con|bé|mẹ|bố|ba|nó|họ|xe|người ta|anh ấy|chị ấy)\s+"
    r"(?:(?:sẽ|đang|phải|mới|cũng|thường|bị|tự|toàn)\s+)*(?:quay|xoay|ngoảnh|nhìn|ngó|rẽ|đi|bước|tiến|lùi|lui|chạy)\b")

_FILL = frozenset("ơi này bạn em robot r1 ừ ờ ừm à ạ dạ vâng ok okay thế thì vậy giờ bây rồi hãy xin mời làm ơn giúp hộ cho với mình tôi tớ thử có thể muốn "
                  "đi nhé nha nhá nào nè đấy đó luôn ngay liền nữa thêm khoảng chừng tầm coi xem cái nhanh chậm nhẹ một tiếp".split())
_TURNS = frozenset("quay xoay ngoảnh ngoái nghiêng rẽ quẹo nhìn ngó hướng liếc".split())
_WAY = frozenset("sang qua về bên phía hướng tay đầu người mặt mắt cổ eo thân hông hẳn hết ra nhẹ thử giúp mình cho em".split())
_THINGS = frozenset("mình tôi tớ tao anh chị cô chú bác cái con chiếc người bàn ghế tủ cửa tường kệ máy".split())  # their side, not the robot's
_AHEAD = frozenset("thẳng giữa trước".split())
_AHEAD_FILL = _FILL | _AHEAD | frozenset("lại về phía đằng mặt ra vào đầu người như cũ bình thường vị trí ban chỗ đây hướng tới".split())
_BACK_FILL = _FILL | frozenset("lùi xuống lại về ra sau phía đằng giật bước chân xa".split())
_AHEAD_WORDS = _FILL | frozenset("bước tiến tới lên thẳng trước phía về đằng ra chạy nhích chân mặt".split())

_YES = frozenset("ừ ừm ừa ờ ok okay oke yes được vâng dạ rồi trống đi đồng nhất chuẩn đúng cứ toàn sẵn".split())
_YES_FILL = _YES | frozenset("an sàng ý trí à ạ nhé nha nhá nào nè bạn em robot ơi luôn ngay phía đằng hết đó đấy mà hãy bước về khoảng".split())
_YES_WAY = {"forward": frozenset("tới tiến lên thẳng trước mặt".split()), "backward": frozenset("lùi lại sau lưng".split())}
_NO = re.compile(r"\b(?:không|chưa|thôi|khoan|đừng|chớ|dừng|ngừng|ngưng|đợi|chờ|từ từ|khỏi|hủy|huỷ|đâu|vướng|cẩn thận)\b")
_NOTHING_THERE = re.compile(r"\b(?:không|chẳng|chả)\s+(?:có|còn|vướng|bị vướng)\s+(?:(?:vật|cái|thứ|người|vướng)\s+)?(?:gì|ai|người nào)(?:\s+(?:cả|hết|đâu|nữa|sau|trước))*\b(?!\s+(?:đó|đấy|ấy|kìa|kia|đang|đứng|ngồi|ở))")

# ---------------------------------------------------------------------- "stop what you are doing"
# The one rule for it, for every task of the body. Four neighbours mean something else on purpose: camera_consent.lowers_arm (only the arm),
# stops_talk (only the talk), camera_consent.is_withdrawal (takes back what has not begun, so it may be broader) and _NO (the answer to a question).
_HALT = r"(?:dừng|ngừng|ngưng|stop|đứng(?=\s+(?:lại|yên|im|khựng)\b))"
_HALTS = re.compile(rf"\b{_HALT}\b")
# What may stand right behind "dừng": nothing, a soft ending, the body, or why. "Dừng xe", "ngừng mưa" and "dừng kể" are about something else.
_AFTER_HALT = re.compile(rf"^(?:{_HALT}|lại|yên|im|khựng|ngay|liền|luôn|lập|mau|gấp|đi|nào|nhé|nha|nhá|nè|ạ|đã|thôi|đó|đấy|đây|hè|nghe|cái|hết|hẳn|bạn|em|robot|r1|ơi|cho|giúp|giùm|hộ|với|"
                         r"ở|tại|trước|sau|cạnh|gần|bên|sát|chỗ|cách|tay|chân|bước|chạy|tiến|lùi|quay|xoay|di|tìm|kiếm|chỉ|vẫy|làm|mọi|tất|việc|nhiệm|lệnh|có|coi|kẻo|nguy|không|đừng|rồi|chưa|à|hả)\b")
_HERE = r"(?:ngay\s+)?(?:(?:tại|ở)\s+)?(?:ngay\s+)?(?:(?:chỗ|cái)\s+)?(?:đó|đây|đấy|này|khi|đã|đi|nha|nhé|nào|ngay|quá|chỗ(?!\s+(?:cái|chiếc|con)))\b"
# "Dừng ở cái bàn" says where to go.
_HALT_THERE = re.compile(rf"^(?:(?:lại|yên|im|ngay)\s+)*(?:ở|tại|trước|sau|cạnh|gần|bên|sát|chỗ|cách)\s+(?!{_HERE})\w")
_TOO_NEAR = re.compile(r"\b(?:quá|kìa|rồi)\b")
_ASKED = re.compile(r"(?:^|\s)(?:chưa|không|hông|à|hả|hở|gì|ở\s+đâu|lúc nào|khi nào|bao giờ|thế nào|đúng không|phải không)(?:\s+(?:vậy|thế|bạn|em|robot|nhỉ|ạ|ơi|ta|đó|đấy))*$|^(?:lại\s+)?là\b")
_CAPABILITY_STOP = re.compile(r"\bcó\s+(?:dừng|ngừng|ngưng|stop|đứng\s+(?:lại|yên|im))\s+(?:lại\s+)?được\s+(?:không|hông)(?:\s+(?:bạn|em|robot|r1|ạ|vậy|nhỉ|ơi))*\s*$")
_HAS_STOPPED = re.compile(r"^(?:(?:lại|yên|im)\s+)*rồi(?:\s+(?:nè|nha|nhé|đó|đấy|mà|ạ|kìa|bạn|em|robot))*$")
_HEAR_ME = re.compile(r"\s+(?:có\s+)?nghe(?:\s+(?:rõ|thấy|lời))?\s+(?:không|chưa|hông)(?:\s+(?:bạn|em|robot|hả|vậy))*$")  # an order, and an angry one
_WHENEVER = r"nếu|hễ|(?<!trước )khi|lúc(?! này)|mỗi lần"
_TOLD_OF = re.compile(rf"\b(?:{_WHENEVER}|giả sử|hồi|hôm qua|hôm trước|hôm nọ|ngày xưa|kể|sao|làm thế nào|bao giờ|nghĩa là|gì)\b|\b(?:nó|họ|ấy|ta|giáo|ai)\s+(?:bảo|nói|kêu|dặn)\b")
_ONLY_WHEN = re.compile(rf"\b(?:{_WHENEVER}|thì sao|là sao|bao lâu|hay\s+(?:là\s+)?(?:đi|chạy))\b")
_KEEP_ON = re.compile(r"\b(?:đừng|chớ|chưa|chẳng|cấm|khỏi|khoan hãy|không\s+(?:cần|phải|được|bảo|nói|kêu|muốn|cho|nên|có|thể))\s+(?:\w+\s+){0,2}$|(?<=\w )(?<!không )không\s+(?:\w+\s+)?$")
_FOR_ME = re.compile(r"\b(?:cho|giúp|giùm|hộ|với|dùm)\s+(?:mình|tôi|tớ|em|con|anh|chị|cô|chú)\b")
_NEW_THOUGHT = re.compile(r".*\b(?:thôi|khoan|à|ừ|ơi|nha|nhé|nào|đi|rồi|ok|được|không|nữa|bảo|nói|kêu|muốn|cần|phải|nhưng|mà|giúp|nhờ|cho)\b")
_SOMETHING_ELSE = re.compile(r"\b(?:con|chiếc|cái|chú|cô|anh|chị|ông|bà|bác|thầy|mẹ|bố|ba|má|bé|nó|họ|ai|xe|tàu|người|trời|đồng hồ|máy|nhạc|mình|tôi|tớ|tao|chúng|tụi|bọn|nên|vẫn|"
                             r"đã|vừa|đang|sẽ|từng|để|cách|nút|đèn|biển|trạm|điểm|chữ|từ|tiếng|bài|bạn hay)\b")
_THEN_HALT = re.compile(r"^(?!.*\b(?:gần|sắp|có người|đụng|vướng)\b).*(?:\d|\b(?:cộng|trừ|nhân|chia|thêm|đếm|đi|chạy|bước|tiến|lùi|quay|xoay|tìm|chỉ|tới|đến)\b).*(?<!quá )(?<!đủ )(?<!nơi )(?<!gần )(?<!lắm )(?<!được )(?<!xong )(?<!tới )(?<!đến )(?<!đây )"
                        r"\b(?:rồi|xong|sau đó|và)\s+(?:\w+\s+)?$|(?<!thế )(?<!vậy )(?<!thôi )(?<=\w )thì\s+(?:\w+\s+){0,2}$")

_DO = r"(?:đi|chạy|tiến|lùi|lui|bước|quay|xoay|di chuyển|nhúc nhích|cử động|lại|tới|đến|qua|sang|tìm|kiếm|chỉ|vẫy|giơ|nhảy|múa|làm)"
_WAY_ON = r"(?:tiếp|tới|lại|đến|lên|xuống|ra|vào|qua|sang|gần|lùi|đi|về|sau|trước|phía|trái|phải|kiếm|tay|vòng|vậy|thế)"
_A_THING = r"(?:(?:cái|chiếc|con|quả|chỗ)\s+\w+(?:\s+(?!nữa\b)\w+){0,3}|đó|đấy|đây|nó|mình|tôi|em)"
_SOFT_END = r"(?:\s+(?:đi|nhé|nha|nhá|nào|nè|mà|bạn|em|robot|ơi|ạ|đâu|thôi|với|đó|đấy|vội))*"
_DO_NOT = re.compile(
    rf"\b(?:đừng|chớ|khỏi|không)\s+(?:(?:có|cần|phải|được)\s+)*{_DO}(?:\s+{_WAY_ON})*(?:\s+{_A_THING})?\s+nữa\b"  # "không đi học nữa" has a word more
    rf"|\b(?:đừng|chớ)\s+(?:có\s+)?{_DO}(?:\s+{_WAY_ON})*(?:\s+{_A_THING})?{_SOFT_END}$"
    rf"|^(?:(?:thôi|à|ừ|ê|bạn|em|robot|ơi)\s+)*(?:không|khỏi)\s+(?:cần\s+|phải\s+)?{_DO}(?:\s+{_WAY_ON})*{_SOFT_END}$")

# "Đừng vẫy, chào bằng lời thôi" chooses between two things, and the second one is wanted.
_NOT_THAT, _BUT_THIS = re.compile(r"\b(?:đừng|chớ)\b(?!.*\bnữa\b)"), re.compile(r"^(?!(?:đi|vậy|thế|được|đủ rồi) thôi$)\w+ .*\bthôi$")

# Words that say it only when nothing else is said: "chậm thôi", "thôi kể chuyện khác đi" and "đi thôi" do not.
_LEAVE_IT = re.compile(r"^(?:thôi|khoan|đừng|đủ rồi|hủy|huỷ|bỏ đi|dẹp|(?:từ từ|đợi|chờ)(?:\s+(?:chút|tí|xíu))?\s+đã)\b")
_LEAVE_IT_FILL = frozenset("từ thôi khoan đừng đủ rồi hủy huỷ bỏ dẹp đi đã không khỏi cần nữa được làm lệnh tác vụ việc nhiệm cái này tìm kiếm đó đấy vậy luôn đợi chờ chút tí xíu mà à ạ hè nghe ừ ờ nha nhé nhá nào nè đâu hết "
                           "bạn em robot r1 ơi mình tôi giúp cho với ngay".split())
_CALLS = re.compile(r"^(?:(?:à|ừ|ừm|ờ|ê|này|dạ|ok|bạn|em|robot|r1|ơi|mà|nhưng|được rồi|không)\s+)+(?=\w)")
# "Khoan, có người!" says why. The robot begins sentences of its own with "khoan", and it must not stop itself with them.
_WAIT = re.compile(rf"^khoan(?:\s+(?:khoan|đã|đi|nha|nhé))*\s+(?:có(?!\s+(?:vật|chuyện|phải|gì|câu|một|điều)\b)|coi chừng|cẩn thận|nguy|chờ(?!\s+(?:mình|tôi|em)\s+hỏi\b)|đợi|vướng|đụng|kẻo|bạn|robot|để (?:mình|tôi)(?!\s+(?:hỏi|kể|nói|nhờ|xem)\b)|{_DO}|hãy(?!\s+{_HALT}))\b")
_GO_ON = re.compile(r"\bđi (?:đi|tiếp)\b|^thôi mình đi$|\bbỏ đi\s+(?:ở\s+)?đâu\b")

_TALK = r"(?:nói|kể|hát|đọc|trả lời|giải thích|cười|hỏi)"
_STOP_TALK = re.compile(rf"\b(?:dừng|ngừng|ngưng|stop)\s+(?:lại\s+)?(?:việc\s+)?{_TALK}\b|\b(?:đừng|khỏi|không)\s+(?:có\s+|cần\s+)?{_TALK}\b.*\bnữa\b|^(?:bạn |robot |thôi )*im (?:đi|lặng|nào|ngay)\b")
_BREAKS = re.compile(r"[!?…;:]+|[.,](?!\d)|\s+-\s+")

_ASK = {
    "forward": ("Mình đi tới {far} nha, phía trước trống rồi chứ bạn?", "Mình tiến lên {far} nhé, trước mặt mình trống chưa bạn?",
                "Mình đi thẳng {far} nhé, đằng trước trống rồi phải không bạn?"),
    "backward": ("Mình lùi {far} nhé, phía sau trống chưa bạn?", "Mình lùi lại {far} nha, sau lưng mình trống rồi chứ bạn?",
                 "Để mình lùi {far} nhé, đằng sau trống rồi phải không bạn?")}  # a yes must always mean: go

_ASK_CIRCLE = ("Mình quay một vòng nha, xung quanh trống rồi chứ bạn?", "Mình xoay một vòng tại chỗ nhé, quanh mình trống chưa bạn?",
               "Để mình quay một vòng, hai bên với sau lưng mình trống rồi phải không bạn?")  # nothing looks beside and behind it


def _normal(text: str) -> str:
    said = " ".join(unicodedata.normalize("NFC", text or "").lower().split())
    said = _POLITE.sub("", re.sub(r"[!?…]+|[.,](?!\d)", " ", said).rstrip())
    asked = _CAN_YOU.match(said)
    return " ".join((asked[1] if asked else said).split())


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


_SOUNDS = {sound(word): word for word in ("lùi", "tiến", "thẳng", "quay", "xoay", "trái", "phải")} | {"tieN": "tiến"}


def _meant(word: str, known: frozenset) -> str:
    """"Quai chái" is written down for "quay trái": a word that means nothing here counts by its sound."""
    return word if word in known else _SOUNDS.get(sound(word), word)


def _no_order(said: str) -> bool:
    return bool(_NO_ORDER.search(said) or _SOMEBODY.search(said))


_CIRCLE = re.compile(
    r"\b(?:quay|xoay|lượn|đảo)\b(?:\s+(?!tay\b)\w+){0,4}?\s+(?:vòng(?!\s+tay)|360)\b"
    r"|\b(?:xem|nhìn|ngó|coi|quan\s+sát)\b(?:\s+(?:xung\s+quanh|quanh\s+đây|quanh\s+phòng|thử|giúp|mình))*\s+(?:một|1)\s+vòng(?!\s+tay)\b"
    r"|^(?:\w+\s+)?vòng\s+tròn(?:\s+(?:đi|nha|nhé|nào|bạn|em|robot|ơi))*$"
)
_LAP = re.compile(r"\b(?:đi|chạy|bước|dạo|lượn|di chuyển)\b(?:\s+(?!qua\b|lại\b)\w+){0,3}?\s+(?:vòng\s+(?:quanh|tròn)|(?:một|1|vài|hai|2|mấy)\s+vòng)\b")


def cannot(text: str) -> str | None:
    """"lap" when the robot is told to go in a circle: it has no way to do that."""
    said = _normal(text)
    return "lap" if _LAP.search(said) and not _no_order(said) else None


# "Quay một vòng tìm cái ghế" is a search, "quay một vòng quanh cái bàn" a lap, "quay phim một vòng" is about something else.
_OTHER_CIRCLE = re.compile(r"\b(?:phim|video|clip|tìm|kiếm|chỉ|(?<!xung )quanh (?!đi|nha|nhé|nào|xem|đây|mình|chỗ|bạn)\w+|tay|đầu|số|xe|bánh|tiền|vốn|thưởng|thi|loại)\b")


def circle_order(text: str) -> str | None:
    """"left" or "right" when the robot is told to turn all the way round where it stands; left when no side is named."""
    said = _normal(text)
    if _no_order(said) or _LAP.search(said) or not _CIRCLE.search(said) or _OTHER_CIRCLE.search(said):
        return None
    return "right" if re.search(r"\b(?:bên|phía|sang|tay|hướng|chiều|qua|về)\s+(?:tay\s+)?phải\b|\b(?:quay|xoay|vòng)\s+phải\b", said) else "left"


_ONE_AFTER = re.compile(r"\b(?:rồi|xong|sau đó|tiếp theo)\b")
_NEXT_TURN = re.compile(rf"[,.!?;…]+|\s+(?=(?:{'|'.join(sorted(_TURNS))})\b)")


def turn_side(text: str, *, clear: bool = True) -> str | None:
    """"left", "right" or "front" when the robot is told to turn or look there. Not `clear`: other words may stand beside it.
    "Quay trái, quay trái" is one order, and of "quay trái, nhìn thẳng" the last one counts."""
    said = " ".join(unicodedata.normalize("NFC", text or "").lower().split())
    if _CIRCLE.search(_normal(text)) or _LAP.search(_normal(text)):
        return None
    parts = [part for part in _NEXT_TURN.split(said) if part.strip()]
    if len(parts) > 1 and not _no_order(_normal(text)) and not _ONE_AFTER.search(said):
        sides = [_turn_side(part) for part in parts if not set(_words(part)) <= _FILL]
        if len(sides) > 1 and all(sides):
            return sides[-1]
    return _turn_side(text, clear=clear)


_LOOK_BACK = re.compile(r"\b(?:quay|xoay|ngoảnh|ngoái|nhìn|ngó)\s+(?:\w+\s+)?(?:lại|sau|lui)\b.*\b(?:nhìn|tìm|xem|coi|kiếm|ngó|dòm)\b|"
                        r"\b(?:nhìn|tìm|xem|coi|kiếm|ngó|dòm)\b.*\b(?:đằng|phía|ra|bên)\s+sau\b")


def looks_back(text: str) -> bool:
    """"Quay lại mà nhìn" while a thing is looked for: it is behind the robot."""
    said = _normal(text)
    return bool(_LOOK_BACK.search(said)) and not _no_order(said) and not set(_words(said)) & _AHEAD


_HURRY = re.compile(r"\b(?:quay|xoay|đi|làm|tìm|chỉ|bắt đầu|nhìn)\b(?:\s+\w+){0,3}?\s+(?:luôn|liền|ngay)\b")
_NO_WAITING = re.compile(r"\b(?:không|khỏi|thôi)\s+(?:cần\s+)?(?:phải\s+)?(?:chờ|đợi|vậy|vẫy|chào|làm vậy|thế)\b")


def hurries(text: str) -> bool:
    """"Không cần vậy nữa, quay luôn": what was promised for later is wanted now."""
    said = _normal(text)
    return len(said.split()) <= 12 and bool(_HURRY.search(said) or _NO_WAITING.search(said) and not re.search(r"\b(?:quay|đi|tìm|chỉ)\s+nữa\b", said))


def _turn_side(text: str, *, clear: bool = True) -> str | None:
    said = _normal(text)
    if _no_order(said) or _CIRCLE.search(said) or _LAP.search(said):
        return None
    raw = _words(_SOME.sub(" ", said))
    words = [_meant(word, _FILL | _TURNS | _WAY | _THINGS) for word in raw]
    for at, word in enumerate(words):
        if word not in _TURNS:
            continue
        side = at + 1
        while side < len(words) and words[side] in _WAY:
            side += 1
        if side < len(words) and words[side] in ("trái", "phải"):
            after = [w for w in words[side + 1:] if w not in ("của", "phía", "bên")]
            if after and after[0] in _THINGS and after[1:2] not in ([], ["đi"], ["nào"], ["nha"], ["nhé"], ["xem"], ["coi"]):
                return None
            if after and after[0] in _THINGS - {"cái"}:
                return None
            rest = set(words[:at] + words[side + 1:]) - _FILL - {"của", "phía", "bên"}
            if rest and (clear or words != raw):  # a word that was guessed by its sound needs a sentence without others
                return None
            return "left" if words[side] == "trái" else "right"
    turned = {"quay", "xoay", "ngoảnh"} & set(words)
    if (turned and ("lại" in words or _AHEAD & set(words)) or {"nhìn", "ngó", "hướng"} & set(words) and _AHEAD & set(words)) and (
            set(words) <= _AHEAD_FILL | _TURNS):
        return "front"
    return None


def metres_in(text: str) -> float | None:
    found = _AMOUNT.search(_normal(text))
    if not found:
        return None
    digits, word, tens, ones, unit, half = found.groups()
    number = float(digits.replace(",", ".")) if digits else _NUMBERS[word] * (10 if tens else 1) + (_NUMBERS[ones] if ones else 0)
    return (number + (0.5 if half else 0)) * _UNITS[unit]


def clamped(direction: str, metres: object) -> float:
    low, high = LIMITS_M[direction]
    try:
        value = float(metres)
    except (TypeError, ValueError):
        value = DEFAULT_M
    if not 0 < value < 100:  # also NaN
        value = DEFAULT_M
    return round(min(max(value, low), high), 2)


def walk_order(text: str) -> tuple[str, float | None] | None:
    """(direction, metres or None) when the robot is told to walk forward or backward without a thing to walk to."""
    said = _normal(text)
    if _no_order(said) or _CIRCLE.search(said) or _LAP.search(said):
        return None
    metres = metres_in(said)
    raw = _words(_SOME.sub(" ", _AMOUNT.sub(" ", said)))
    words = {_meant(word, _BACK_FILL | _AHEAD_WORDS) for word in raw}
    if "lùi" in words or "lui" in words:
        return ("backward", metres) if words <= _BACK_FILL else None
    if not words <= _AHEAD_WORDS:
        return None
    steps = words & {"đi", "bước", "tiến", "chạy", "nhích"}
    ahead = words & {"tới", "lên", "thẳng", "tiến"} or "trước" in words and words & {"phía", "đằng", "về", "mặt", "ra"}
    return ("forward", metres) if steps and (ahead or metres is not None) or "tới" in words and metres is not None else None


_TO_IT_WORDS = (_FILL | {"tới", "đến", "lại", "ra", "qua", "sang", "chỗ", "kia"}) - {"nữa", "thêm", "tiếp", "một"}
_COME_HERE = re.compile(r"\b(?:tới|đến|lại|ra|qua|sang)\s+(?:chỗ\s+)?(?:mình|tôi|tớ|em|bạn|đi\s+đi)\b(?!\s+ơi)|\b(?:tới|đến|đó|đấy)\s+(?:\w+\s+)?rồi\b")


def to_it(text: str) -> bool:
    """"Đi tới đi", "tới đó đi", "lại đó đi": no distance, no direction and no thing. Means the thing that was just found, if there is one."""
    said = _normal(text)
    words = set(_words(said))
    if _no_order(said) or _SOME.search(said) or _COME_HERE.search(said) or not words <= _TO_IT_WORDS:
        return False
    there = words & {"đó", "đấy", "nó", "kia"}
    return bool(words & {"tới", "đến"} and (there or "đi" in words) or words & {"lại", "ra", "qua", "sang"} and there)


def order(text: str) -> tuple[str, dict] | None:
    """(tool, arguments) that these words order beyond doubt."""
    if side := circle_order(text):
        return "turn_circle", {"direction": side}
    if side := turn_side(text):
        return "turn_view", {"side": side}
    if walk := walk_order(text):
        direction, metres = walk
        return "walk_straight", {"direction": direction, **({} if metres is None else {"distance_m": clamped(direction, metres)})}
    return None


def _halts(said: str) -> bool:
    """One part of a sentence tells the robot to stand still. Its words may come without a comma, so what stands around the word decides."""
    said = _HEAR_ME.sub("", said)
    for halt in _HALTS.finditer(said):
        before, after = _FOR_ME.sub(" ", said[:halt.start()]), said[halt.end():].strip()
        if _KEEP_ON.search(before) or _TOLD_OF.search(before) or _ONLY_WHEN.search(after) or _THEN_HALT.search(before) or _SOMETHING_ELSE.search(_NEW_THOUGHT.sub("", before)):
            continue
        if after and not _AFTER_HALT.search(after) or _ASKED.search(after) or _HAS_STOPPED.search(after) or _STOP_TALK.search(said[halt.start():]):
            continue
        if _HALT_THERE.search(after) and not _TOO_NEAR.search(after):
            continue
        return True
    found = _DO_NOT.search(said)
    return bool(found) and not (_TOLD_OF.search(said[:found.start()]) or _ONLY_WHEN.search(said[found.end():]) or _ASKED.search(said[found.end():])
                                or not found[0].startswith(("đừng", "chớ")) and _SOMETHING_ELSE.search(_NEW_THOUGHT.sub("", _FOR_ME.sub(" ", said[:found.start()]))))


def stops(text: str) -> bool:
    """The words tell the robot to stop what its body does. Whether it does anything is for the caller, see CameraConsent.stops_body.

    By their meaning: a question whether it stops, a story about stopping, "đừng dừng" and a new place to stop at are no such order. A doubtful
    sentence is left to the model."""
    raw_clauses = [" ".join(unicodedata.normalize("NFC", clause).lower().split()) for clause in _BREAKS.split(text or "")]
    if raw_clauses and all(not c or _CAPABILITY_STOP.search(c) for c in raw_clauses) and any(_CAPABILITY_STOP.search(c) for c in raw_clauses):
        return False
    parts = [part for part in (_normal(clause) for clause in _BREAKS.split(text or "")) if part]
    if any(_halts(part) and not (_NOT_THAT.search(part) and any(_BUT_THIS.search(rest) for rest in parts[number:])) for number, part in enumerate(parts, 1)):
        return True
    said = _CALLS.sub("", " ".join(parts))
    return bool(_WAIT.search(said) or _LEAVE_IT.search(said) and not _GO_ON.search(said) and set(_words(said)) <= _LEAVE_IT_FILL)


def stops_talk(text: str) -> bool:
    """"Ngưng nói đi", "im lặng nào": the talk is to end, and the body may go on."""
    return any(_STOP_TALK.search(_normal(clause)) for clause in _BREAKS.split(text or ""))


def far(metres: float) -> str:
    return {0.5: "nửa mét", 1.0: "một mét"}.get(metres, f"{round(metres * 100)} phân")


@dataclass
class Walk:
    """A walk that the robot has asked about."""

    tool = "walk_straight"
    direction: str
    metres: float
    turn: int  # the turn of the person that wanted it
    at: float  # when it was asked, later when the question was heard
    question: str = ""
    heard: bool = False
    answer: int | None = None  # the next turn of the person that had words

    def __post_init__(self) -> None:
        self.question = self.question or sayings.pick(_ASK[self.direction]).format(far=far(self.metres))

    @property
    def arguments(self) -> dict:
        return {"direction": self.direction, "distance_m": self.metres}

    def is_asked_in(self, said: str) -> bool:
        """Whether the person heard this question: the direction, and no other distance than the one that is kept."""
        said = _normal(said)
        words, metres = set(_words(said)), metres_in(said)
        way = {"lùi", "lui"} if self.direction == "backward" else {"tới", "tiến", "thẳng"}
        return bool(words & way) and (metres is None or abs(metres - self.metres) < 0.01) and not (
            metres is None and "trống" not in words)

    def agreed(self, text: str) -> bool:
        said = re.sub(r"\bđi thôi\b", "đi", _normal(_NOTHING_THERE.sub("trống", unicodedata.normalize("NFC", text or "").lower())))
        metres = metres_in(said)
        words = set(_words(_AMOUNT.sub(" ", said)))
        if _NO.search(said) or metres is not None and abs(metres - self.metres) > 0.01:
            return False
        way = _YES_WAY[self.direction]
        return bool(words & (_YES | (way - {"lại", "mặt", "lưng", "sau", "trước"}))) and words <= _YES_FILL | way


class Circle(Walk):
    """A full circle on the spot that the robot has asked about. `direction`: left or right."""

    tool = "turn_circle"

    def __post_init__(self) -> None:
        self.question = self.question or sayings.pick(_ASK_CIRCLE)

    @property
    def arguments(self) -> dict:
        return {"direction": self.direction}

    def is_asked_in(self, said: str) -> bool:
        return "vòng" in _words(_normal(said))

    def agreed(self, text: str) -> bool:
        said = _normal(_NOTHING_THERE.sub("trống", unicodedata.normalize("NFC", text or "").lower()))
        words = set(_words(said))
        way = {"quay", "xoay", "vòng", "tròn", "quanh", "xung", "tại", "chỗ", "một", "cả"}
        return not _NO.search(said) and bool(words & (_YES | {"quay", "xoay"})) and words <= _YES_FILL | way


def says_no(text: str) -> bool:
    return bool(_NO.search(_normal(text)))
