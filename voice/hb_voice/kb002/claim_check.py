"""A model's sentence held against the evidence of the turn before it is spoken (T049). No model, no I/O.

    check(sentence, evidence, question=..., now=...) -> [Problem], empty when the sentence may be said

Strict about facts: a number, a claim of sight and a claim of a finished action need evidence of the right kind.
Quiet about chat: questions back, stories, intentions and general knowledge are not judged.
`evidence` is what the ledger holds, normally `ledger.usable()`; `now` is the ledger's clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from fractions import Fraction

from .arithmetic import MEASURES, solve
from .evidence import COUNTED
from .numbers_vi import exact, find, normalise, parse_at, tokens, unit_at

SCENE = set(COUNTED)  # counts of what is in front of the robot
_CLASSIFIERS = {"con", "quả", "trái", "cái", "chiếc", "cây", "viên", "bông", "quyển", "cuốn", "tờ", "hộp", "gói",
                "chai", "cốc", "ly"}
_SOURCE = {"observation": "seen", "reported": "past", "hypothesis": "hyp", "calculation": "calc",
           "task_status": "task"}
_CURRENCY = {"đồng": "đồng", "đô": "đô", "usd": "đô"}
_THOUSANDS = re.compile(r"\b(?:nghìn|ngàn|triệu|tỷ)\b|\d ?k\b")


def _any(*words):
    return re.compile(r"\b(?:%s)\b" % "|".join(words))


_STORY = _any("kể", "truyện", "cổ tích", "bài thơ", "bài hát", "hát", "câu đố", "đố vui", "tưởng tượng",
              "chuyện cho", "chuyện về")
_ASKS_SCENE = re.compile(r"(?:mấy|bao nhiêu) (?:người|bạn|ngón|bàn tay)\b|\bđếm\b|\bthấy\b|\bcó ai\b")
_ASKS_TIME = _any("mấy giờ", "mấy phút", "bao nhiêu phút", "mấy tiếng", "bao lâu")
_ASKS_SUM = re.compile(r"\d\s*(?:cộng|trừ|nhân|chia|[-+*/×÷])|\bphần trăm\b|\btính\b")
_GENERAL = _any("con người", "mỗi", "đội", "bàn tay có", "một (?:ngày|tuần|giờ|năm|phút|bàn tay|người|gia đình)")
# a rule of the world, said next to real evidence: "một tuần có 7 ngày", "bạn nên ngủ 8 tiếng"
_RULE = _any("mỗi", "con người", "nên", "thường", "một (?:ngày|tuần|tháng|năm|giờ|phút|bàn tay|đội|gia đình)",
             "đội", "tay (?:người |mình )?có")
# "bây giờ có 6 người" is news about this moment, whatever was asked: only a look of this turn supports it
_LOOKED_AT = ("người", "ngón")
_RIGHT_NOW = _any("bây giờ", "hiện giờ", "hiện tại", "lúc này", "hiện đang", "hiện có", "giờ (?:thì|đang|có|là|vẫn|đây)")
_AROUND = _any("ở đây", "trong khung", "trước mặt", "quanh đây")
_EARLIER = _any("lúc nãy", "hồi nãy", "khi nãy", "vừa nãy", "ban nãy", "nãy", "lúc trước", "trước đó", "hồi trước",
                "lúc đầu", "ban đầu", "lần trước", "lần (?:nhìn|đếm|xem) trước")
_SUPPOSES = _any("nếu", "giả sử", "giả dụ", "thêm", "bớt", "gấp")
_PLACE = _any("ở đây", "trong khung", "trước mặt", "quanh đây", "kết quả")
# conditions: a hard one says "not now", a soft one only says how the number came about
_HARD_IF = _any("nếu", "giả sử", "giả dụ", "giả định", "lúc đó", "khi đó", "khi ấy", "lúc ấy", "trường hợp", "sẽ")
_SOFT_IF = _any("thêm", "bớt", "gấp")
_SO = _any("thì", "vậy", "như thế", "thế là", "được")
_PAST = _any("lúc nãy", "hồi nãy", "khi nãy", "vừa nãy", "ban nãy", "nãy", "lúc trước", "trước đó", "trước khi",
             "hồi trước", "vừa rồi", "vừa mới", "lúc đầu", "ban đầu", "đã", "bạn bảo", "bạn nói", "bạn kể",
             "lần trước", "lần (?:nhìn|đếm|xem) trước")
_NOW = _any("bây giờ", "hiện giờ", "hiện tại", "hiện", "đang", "lúc này", "giờ")
_PRESENT = _any("có", "đang", "thấy", "hiện", "bây giờ", "ở đây", "trong khung", "trước mặt")
# "lúc nãy 4 người, giờ vẫn thế" tells the old count as true now
_STILL = re.compile(r"\b(?:bây giờ|giờ|hiện giờ)(?: thì)? vẫn\b|\bvẫn (?:thế|vậy|y vậy|y nguyên)\b")

# "để mình nhìn thấy rõ" and "khi mình tìm thấy rồi" speak of later, they claim nothing
_NOT_YET = r"(?<!cho )(?<!để )(?<!nếu )(?<!khi )"
_ROBOT = r"(?:mình|tôi|tớ|em|robot|r ?1|happy)"  # what the robot calls itself
# "thấy" also means "think" and "feel", so it needs something visible behind it
_DOING = r"(?:giơ|cầm|mặc|đội|đeo|đứng|ngồi|nằm|chạy|vẫy|cười|nhảy)"
_VISIBLE = (r"(?:(?:có|được|rõ|thêm|chỉ|tổng cộng|tất cả|khoảng) )*(?:(?:bạn |nó )?rồi\b|\d|một (?:người|bạn|cái|chiếc|"
            r"con|quả|ngón|bàn)|hai |ba |bốn |năm |sáu |bảy |tám |chín |mười |ai\b|người|mọi người|cái |chiếc |con |quả |"
            r"bàn tay|ngón|bạn (?:(?:đang|vẫn|cũng) )?" + _DOING + ")")
_SIGHT = re.compile(
    _NOT_YET + r"\b(?P<who>" + _ROBOT + r")(?: (?:đang|vẫn|còn|vừa|đã|cũng|mới|chỉ|lại|thì|có))*(?:"
    r" (?:(?:nhìn|trông|quan sát) thấy|nhìn ra|đếm được)\b"
    r"| thấy(?= " + _VISIBLE + "))|"
    # the subject left out: "thấy bạn đang cười mình vui lắm"
    r"^(?:(?:à|ồ|ôi|a|ừ|dạ),? )?(?:nhìn )?thấy(?= (?:rồi\b|bạn (?:đang|vẫn) " + _DOING + "))")
# after "không có ai" or "không thấy người nào": the end, or where and how. "không có ai buồn" is about no one in sight
_HERE = (r"(?= *(?:$|[.,!?;:]|(?:ở|trong|trước|quanh|xung quanh|đang (?:đứng|ngồi|ở)|đứng|ngồi|hết|cả|đâu|nè|nữa|"
         r"luôn|nhỉ|à|đó|đấy|kìa|vậy|khác|trơn|lúc này|bây giờ|hiện giờ)\b))")
_NOBODY = (
    ("người", re.compile(r"\b(?:không|chẳng|chả|chưa) (?:hề )?(?:(?:nhìn |trông )?thấy(?: có)?|có|còn)(?: một)? "
                         r"(?:ai|người nào|bạn nào|người)\b" + _HERE + "|"
                         r"\b(?:không|chẳng) ai (?:ở đây|trong khung|đứng|hết|cả)\b")),
    ("ngón", re.compile(r"\b(?:không|chẳng|chưa) (?:(?:giơ|duỗi|xoè|xòe|thấy|có)(?: ra)? )+ngón(?: tay)? nào\b|"
                        r"\bđang nắm (?:chặt )?(?:tay|bàn tay)\b|\bnắm (?:tay|bàn tay) lại (?:mà|kìa)\b")))

# ---- deeds: what the robot says it did or is doing, and what a task status says it did

# a verb counts together with what makes it a deed: "mở cửa" is one, "mở lòng" is a turn of speech
_DEVICE = r"(?:đèn|nhạc|loa|mic|camera|quạt|tivi|máy|video|bài|cửa)"
_DEEDS = (  # (family, in a sentence of the robot, in a task status)
    ("arrive", r"(?:tới|đến) (?:tận )?(?:nơi|chỗ|đích|bên|cạnh|gần|trước mặt|sát|phòng|bàn|cửa|ghế)|(?:tới|đến)(?= rồi\b)",
     r"(?:tới|đến) (?:nơi|chỗ|đích|bên|cạnh|gần|rồi)|đã (?:tới|đến)|arrived|arrive"),
    ("move", r"(?:đi|di chuyển|chạy|bước|tiến|lùi) (?:tới|đến|lại|sang|vào|ra|lên|xuống|về|chỗ|theo (?=bạn\b|sau\b)|gần|"
             r"đây|rồi|xong)(?! (?:câu|chủ đề|vấn đề|chi tiết|giấc|nội dung|bài|lòng|suy nghĩ))",
     r"đi|di chuyển|chạy|bước|tiến|lùi|walk|move|approach|go"),
    ("stop", r"(?:dừng|ngừng)(?: lại| hẳn)?|đứng lại|đứng yên", r"dừng|ngừng|đứng|stop|stopped"),
    ("cancel", r"(?:hủy|huỷ)(?: bỏ)?", r"hủy|huỷ|cancel|cancelled|canceled"),
    ("point", r"chỉ (?:tay|vào|cho(?! \w+ cách)|cái|con|quả|chiếc|về|sang|xong|rồi)", r"chỉ|point"),
    ("find", r"tìm (?:thấy|được|ra|xong)(?! (?:niềm|cách|ý|câu|lời))", r"tìm|find|found|search"),
    ("turn", r"(?:quay|xoay) (?:người|đầu|mặt|sang|lại|về|trái|phải|một vòng|vòng|xong|rồi)", r"quay|xoay|turn"),
    ("wave", r"vẫy", r"vẫy|wave"),
    ("nod", r"gật", r"gật|nod"),
    ("bow", r"cúi (?:đầu|chào|người)", r"cúi|bow"),
    ("open", r"mở (?:%s|hộp|ngăn|tủ|nắp|tay|xong|rồi)" % _DEVICE, r"mở|open"),
    ("close", r"đóng (?:cửa|hộp|ngăn|tủ|nắp|xong|rồi)", r"đóng|close"),
    ("on", r"bật (?:%s|xong|rồi|lên|được)" % _DEVICE, r"bật"),
    ("off", r"tắt (?:%s|xong|rồi|đi)" % _DEVICE, r"tắt"),
    ("take", r"(?:lấy|nhặt|bưng|mang|đưa) (?:cái|con|quả|trái|chiếc|cốc|ly|chai|hộp|đồ|xong|rồi|được|lên)",
     r"lấy|nhặt|cầm|bưng|mang|đưa|take|grab|pick"),
    ("raise", r"(?:giơ|xoè|xòe|duỗi|cầm|mặc|đội|đeo)(?! (?:lòng|kệ|ơn|đuổi))",
     r"giơ|xoè|xòe|duỗi|cầm|mặc|đội|đeo|gesture"),
    ("send", r"gửi (?:tin|ảnh|hình|thư|email|mail|video|file|xong|rồi|cho (?:bố|mẹ|ba|má|ông|bà))", r"gửi|send"),
    ("call", r"gọi (?:điện|cho|mẹ|bố|ba|má|người lớn|cấp cứu|xong|rồi)", r"gọi|call"),
    ("any", r"(?:làm|thực hiện)(?= (?:xong|rồi|được rồi)\b)|hoàn thành", r"(?!)"),
)
_LASTING = {"point", "raise", "stop"}  # still going on is as good as done: the arm is up
# what the value of a task status says about how far it got
_BROKEN = _any("chưa", "không", "lỗi", "thất bại", "sắp", "sẽ", "chờ", "định", "failed", "error", "queued", "pending",
               "starting", "checking", "accepted", "busy", "idle", "unavailable", "refused", "cancel_requested",
               "stop_unconfirmed")
_RUNNING = _any("đang", "running", "active")
_FINISHED = _any("đã", "xong", "rồi", "hoàn thành", "hoàn tất", "thành công", "(?:tới|đến) nơi", "completed", "complete",
                 "done", "finished", "succeeded", "success", "arrived", "found", "stopped", "cancelled", "canceled")
_STOPPED = _any("hủy", "huỷ", "dừng", "ngừng", "stopped", "cancelled", "canceled")
_GOES_THERE = re.compile(r"approach|walk|go_to|(?:đi|chạy) (?:tới|đến)")  # finished, it means "arrived"
_VERB = "(?:%s)" % "|".join("(?P<%s>%s)" % (name, said) for name, said, _ in _DEEDS)
_STATUS = tuple((name, re.compile(r"\b(?:%s)(?!\w)" % held)) for name, _, held in _DEEDS)
# where a sentence starts, so a verb with no subject before it is the robot's: "dừng rồi nha"
_OPENING = r"(?:^|(?<=[.!?] ))(?:(?:à|ồ|ôi|ừ|ờ|dạ|vâng|ok|đó|đây|đây rồi|được rồi|rồi|hay quá|tuyệt),? )*"
_ACTIONS = tuple(re.compile(p) for p in (
    _NOT_YET + r"\b(?P<who>" + _ROBOT + r")(?P<aspect>(?: (?:cuối cùng|cũng|vẫn|còn|thì|đã|vừa|mới|đang|tự))*) " + _VERB
    + r"\b",
    _OPENING + r"(?P<aspect>đã|vừa) " + _VERB + r"\b",
    _OPENING + r"(?P<bare>)" + _VERB + r"\b",
    r"\b(?P<who>" + _ROBOT + r")(?: (?!bạn\b|thấy\b)\w+){0,3}? (?P<arrive>(?:tới|đến) (?:nơi|đích))(?= rồi\b)",
    _OPENING + r"(?P<any>xong rồi)\b"))
# a verb with no subject is a claim only when "rồi" or "xong" closes it: "dừng lại một chút rồi mình kể" is not one
_CLOSED = re.compile(r"(?:\w+ ){0,5}?\w*?\b(?:rồi|xong)(?: rồi)?"
                     r"(?= *(?:$|[.,!?]|(?:nha|nhé|nhen|đó|đấy|nè|ạ|kìa|đây|à|luôn|bạn)\b))")
# words between a verb and the thing it is done to, and words that only end a sentence
_BEFORE_THING = {"vào", "tới", "đến", "cho", "về", "sang", "lại", "cái", "con", "chiếc", "quả", "trái", "cây", "chỗ",
                 "tay", "bên", "cạnh", "gần", "trước", "mặt", "phía", "ra", "lên", "thấy", "được", "một", "chào",
                 "bạn", "đầu", "người", "tận"}
_NO_THING = {"rồi", "xong", "đó", "nha", "nhé", "ạ", "đây", "nè", "kìa", "nơi", "đích", "mình", "luôn", "nữa", "đấy",
             "vậy", "thế", "đã", "đang", "việc", "làm", "nhiệm", "vụ", "lệnh", "robot", "bench", "task"}

# ---- numbers that are not counts, and counts that are not said as numbers

_IDIOMS = re.compile(
    r"\b(?:có (?:một|1) không (?:hai|2)|ba chân bốn cẳng|chín người mười ý|một công đôi việc|năm châu bốn biển|"
    r"mười phân vẹn mười|một lòng một dạ|một mất một còn|một sớm một chiều|chín bỏ làm mười|hai bàn tay trắng|"
    r"(?:yêu|thương) bạn (?:3000|ba (?:nghìn|ngàn))|tam sao thất bản|(?:một )?trăm phần trăm|(?:một )?(?:trăm|ngàn|nghìn|triệu|vạn) lần|"
    r"số (?:một|1)(?! (?:cộng|trừ|nhân|chia))|cả (?:hai|đôi) (?:bên|điều|ý|cách)|(?:bài|câu|cửa|phòng|tầng|nhà|hình|ô|đội|nhóm) số \d+|r ?1)\b")
_PRAISE = re.compile(r"\b(?:10|mười|100|một trăm) điểm\b|\b100 ?%")  # only when nothing counts them
_HIDDEN = tuple((re.compile(p), amount, unit, other) for p, amount, unit, other in (
    (r"\bcả (?:hai )?chục (?=(?:người|bạn|đứa|bé)\b)", 10, "người", None),
    (r"\bcả hai (?:bàn )?tay\b", 10, "ngón", (2, "bàn tay")),
    (r"\bcả (?:một )?bàn tay\b", 5, "ngón", (1, "bàn tay")),
    (r"\b(?:một|1) (?:cặp|đôi) (?=(?:bạn|người)\b)", 2, "người", None),
    (r"\b(?:một|1) (?:cặp|đôi) (?=(?:bàn )?tay\b)", 2, "bàn tay", None),
    (r"\bcả hai (?=(?:bạn|người)\b)", 2, "người", None),
    (r"\bbạn (?:đang )?(?:đứng|ngồi|chơi|ở đây) (?:có )?một mình\b", 1, "người", None),
    (r"\b(?:chỉ|có mỗi) (?:(?:có|mỗi|thấy) )*(?:một )?(?:mình )?bạn(?= (?:ở đây|trong khung|đứng|trước mặt)\b)",
     1, "người", None)))
_UNSURE = re.compile(r"\b(?:chưa|không|chẳng) (?:(?:nhìn|thấy|đếm|trông) )?(?:rõ|chắc)\b|"
                     r"\b(?:chưa|không) đếm được\b|\b(?:chưa|không) biết (?:\w+ ){0,3}?(?:mấy|bao nhiêu)\b|"
                     r"\b(?:nhìn|trông) (?:không|chưa) ra\b|\b(?:không|chưa) (?:nhìn|trông) ra\b|\b(?:bị|hơi) mờ\b")
# someone with the person in front: "bạn có một đứa con đi cùng"
_COMPANY = re.compile(r"\bcó (?:một|1|thêm|cả|mấy) (?:\w+ )?(?:đứa|bạn|người|em|bé|cô|chú)(?: \w+){0,2}? "
                      r"(?:đang )?(?:đi|đứng|ngồi) (?:cùng|chung|kèm|theo)\b(?! (?:mình|tôi|tớ)\b)")
# told as something that happened, when it was only supposed
_GONE = re.compile(r"\b(?:người|bạn|đứa|bé)(?: kia| nữa)? (?:đã|vừa|mới|vừa mới) "
                   r"(?:đi mất|đi về|đi ra|đi rồi|rời đi|ra về|về|bỏ đi|ra ngoài|đi|vào|tới|đến)\b")
# a sentence that says the sum is wrong may repeat it
_DENIES = re.compile(r"\b(?:sai|không đúng|chưa đúng|nhầm|đâu phải|không phải|đâu có)\b")
_WAIT = re.compile(r"\b(?:đợi|chờ|cho mình)(?: mình| một| thêm| khoảng)*\s*$")  # "đợi mình 5 giây"
_SHORTFALL = re.compile(r"(?:thiếu|kém|hụt|nợ|ít hơn|nhỏ hơn|bé hơn)\s*$")
# where the answer of a sum stands: repeating a term of the question there is not an answer
_ANSWERS = re.compile(r"(?:\bbằng|\bkết quả là|\bđược|\bra|\bà không,?)\s*$")
_ORDERED = {"trừ": "-", "trừ đi": "-", "trừ cho": "-", "-": "-", "−": "-", "chia": "/", "chia cho": "/", "/": "/", ":": "/", "÷": "/"}
_JOINS = set(_ORDERED) | {"cộng", "cộng với", "cộng thêm", "+", "nhân", "nhân với", "x", "×", "*"}
_EQUALS = {"bằng", "là", "được", "=", "ra", "thì được", "thì bằng", "sẽ là", "là được", "bằng với"}


@dataclass(frozen=True)
class Problem:
    code: str
    start: int  # places in the normalised sentence
    end: int
    text: str


@dataclass(frozen=True)
class _Quantity:
    """A number with what it counts, as said in a sentence or as held by evidence."""
    amount: Fraction
    unit: str                # "" when nothing says what is counted
    clock: int | None        # minutes after midnight when it can be a time of day
    start: int = 0
    end: int = 0
    source: str = ""         # evidence only: seen, past, hyp, calc, question
    other: tuple = ()        # (amount, unit) of a second reading: "cả bàn tay" is 5 fingers, or 1 hand


def _counted(number, text):
    """(unit, end) of a found number. An ordinary following word is neither."""
    if number.known or number.unit in _CLASSIFIERS:
        return number.unit, number.unit_end
    if number.unit in _CURRENCY and not text[number.unit_end:].lstrip().startswith(("hồ", "phục", "ý")):
        return _CURRENCY[number.unit], number.unit_end
    return "", number.end


def _per_piece(text, before, amount, start):
    """"30.000 đồng một người", "20 nghìn 1 bé": what one of them pays, not one of them in sight."""
    if amount != 1 or before is None or text[before.end:start].strip() not in ("", "cho", "/", "tiền"):
        return False
    return before.unit in ("đồng", "đô") or bool(_THOUSANDS.search(text[before.start:before.end]))


def _quantities(text, source=""):
    """The numbers of a text, with "1 giờ 45 phút", "15 giờ 23" and "9 giờ kém 15" read as one."""
    numbers, out, i = find(text), [], 0
    while i < len(numbers):
        first = numbers[i]
        unit, end = _counted(first, text)
        amount, clock = Fraction(first.value), None
        second = numbers[i + 1] if i + 1 < len(numbers) else None
        between = text[end:second.start].strip() if second else None
        second_unit, second_end = _counted(second, text) if second else ("", 0)
        if unit == "giờ":
            clock = int(amount * 60)
            if second and between in ("", "kém") and second_unit in ("phút", "") and second.value in range(60):
                clock += -second.value if between else second.value
                amount, unit, end, i = Fraction(clock), "phút", second_end, i + 1
            if text[end:].lstrip().startswith(("chiều", "tối")) and clock < 12 * 60:
                clock += 12 * 60
        elif second and between == ":" and second.value in range(60):
            clock, end, i = int(amount) * 60 + second.value, second.end, i + 1
            amount = Fraction(clock)
        elif second and between == "" and unit in MEASURES and second_unit in MEASURES:
            dimension, size = MEASURES[unit]
            if MEASURES[second_unit][0] == dimension and MEASURES[second_unit][1] < size:
                amount = amount * size / MEASURES[second_unit][1] + second.value
                unit, end, i = second_unit, second_end, i + 1
        if not _per_piece(text, out[-1] if out else None, amount, first.start):
            out.append(_Quantity(amount, unit, clock, first.start, end, source))
        i += 1
    return out


def _spoken(text, counted_praise):
    """The quantities of a sentence: idioms are no counts, "cả hai tay" is one."""
    hidden = [_Quantity(Fraction(amount), unit, None, m.start(), m.end(), other=other or ())
              for pattern, amount, unit, other in _HIDDEN for m in pattern.finditer(text)]
    for pattern in (_IDIOMS,) if counted_praise else (_IDIOMS, _PRAISE):
        text = pattern.sub(lambda m: " " * len(m[0]), text)  # places stay where they were
    said = [q for q in _quantities(text) if not any(q.start < h.end and h.start < q.end for h in hidden)]
    said = sorted(said + hidden, key=lambda q: q.start)
    # "cùng đếm nhé: 1, 2, 3" is counting aloud, not a count
    run, aloud = [], set()
    for q in said + [None]:
        if run and q and q.amount == run[-1].amount + 1 and text[run[-1].end:q.start].strip() in (",", "..."):
            run.append(q)
            continue
        if len(run) > 2:
            aloud.update(r.start for r in run if not r.unit)
        run = [q]
    return [q for q in said if q.start not in aloud]


def _units_fit(said, held):
    if not said or not held or said == held:
        return True
    if said in _CLASSIFIERS:  # "3 cái" of "cái kẹo"; never "cái" for people
        return held.split()[0] == said or held == "vật" or (said == "cái" and held not in SCENE and held not in MEASURES)
    return False


def _matches(claim, held, sign=1):
    if sign > 0 and claim.clock is not None and held.clock is not None:
        if claim.clock == held.clock or (claim.clock < 12 * 60 and claim.clock == held.clock % (12 * 60)):
            return True
    if claim.unit in MEASURES and held.unit in MEASURES:
        (a, x), (b, y) = MEASURES[claim.unit], MEASURES[held.unit]
        return a == b and claim.amount * x == sign * held.amount * y
    return claim.amount == sign * held.amount and _units_fit(claim.unit, held.unit)


def _remembered(evidence, now):
    """Whether it stands, directly or further down, on something that was seen earlier."""
    return any(e.kind == "reported" or e.kind == "observation" and now >= e.expires or _remembered(e, now)
               for e in evidence.inputs)


def _looked(evidence, now):
    """Whether it stands on a look that is still current."""
    return any(e.kind == "observation" and now < e.expires or _looked(e, now) for e in evidence.inputs)


def _unit_name(unit):
    """The one name of a unit that evidence may give in another word: "bạn" is "người", "phần trăm" is "%"."""
    words = unit.split()
    name, known, after = unit_at(words, 0)
    return name if known and after == len(words) else unit


def _held(evidence, now):
    """The quantities that evidence supports, premises included."""
    for e in evidence:
        if e.state != "ready":
            continue
        source = _SOURCE[e.kind]
        if e.link.source.startswith("kb"):
            source = "fact"  # what is written about an event, neither seen nor remembered
        elif source == "seen" and now >= e.expires or source == "calc" and _remembered(e, now):
            source = "past"
        elif source == "calc" and _looked(e, now):
            source = "seen"
        amount = e.value.amount
        if isinstance(amount, str):
            yield from _quantities(normalise(amount), source)
        else:
            unit = _unit_name(e.value.unit)
            clock = int(amount * 60) if unit == "giờ" else None
            yield _Quantity(Fraction(amount), unit, clock, source=source)
        yield from _held(e.inputs, now)


def _from_question(question):
    said = _quantities(question, "question")
    ends = [_Quantity(Fraction(t.clock), "phút", (t.clock + int(d.amount * MEASURES[d.unit][1] / 60)) % (24 * 60),
                      source="question")
            for t in said if t.clock is not None
            for d in said if d is not t and d.unit in ("phút", "giờ")]  # "14 giờ 35, mất 48 phút" ends at 15 giờ 23
    return said + ends


def _chains(text, quantities):
    """(left, operator, right) for numbers that stand next to each other around an operator."""
    for left, right in zip(quantities, quantities[1:]):
        word = text[left.end:right.start].strip()
        if word in _JOINS:
            yield left, _ORDERED.get(word, "commutes"), right


def _equations(text, said, held, general):
    """A result that follows from supported numbers by an equation said in the same sentence. In talk about no one
    and nothing in sight ("một cộng một bằng hai ai cũng biết") a true equation supports itself."""
    first = 0
    for i in range(1, len(said)):
        word = text[said[i - 1].end:said[i].start].strip()
        if word in _JOINS:
            continue
        if word in _EQUALS and i - first > 1:
            result = solve(text[said[first].start:said[i - 1].end])
            if result and result.value == exact(said[i].amount):
                if general:
                    yield from (replace(q, source="question") for q in said[first:i + 1])
                elif all(any(_matches(q, h) for h in held) for q in said[first:i]):
                    yield _Quantity(said[i].amount, said[i].unit, None, source="question")
        first = i


def _false_sums(text, said):
    """The results of "hai mươi trừ năm bằng âm mười lăm": the sum as said does not come to that."""
    if _DENIES.search(text):
        return
    first = 0
    for i in range(1, len(said)):
        word = text[said[i - 1].end:said[i].start].strip()
        if word in _JOINS:
            continue
        if word in _EQUALS and i - first > 1:
            result = solve(text[said[first].start:said[i - 1].end])
            if result and result.value is not None and result.value != exact(said[i].amount):
                yield said[i]
        first = i


_STEPS = {"trăm": 10, "nghìn": 100, "ngàn": 100, "triệu": 10**5, "tỷ": 10**8}


def _clause(text, at):
    start = max(text.rfind(mark, 0, at) for mark in ",;") + 1
    ends = [text.find(mark, at) for mark in ",;"]
    return text[start:min([e for e in ends if e >= 0], default=len(text))]


def _told_as_past(text, at):
    clause = _clause(text, at)
    return bool(_PAST.search(clause) or (not _NOW.search(clause) and _PAST.search(text)))


def _asked_back(text, at):
    """"Em đã tới nơi chưa?" asks, it claims nothing."""
    ends = [e for e in (text.find(mark, at) for mark in ",;.!") if e >= 0]
    return not ends and bool(re.search(r"\b(?:chưa|không|hả|à)\b[^\w]*\?$", text))


def _thing(words):
    """What a deed is done to: the first word after the verb that is not filler. "" when none is named."""
    for word in words:
        if word in _NO_THING or parse_at([word], 0):
            return ""
        if word not in _BEFORE_THING:
            return word
    return ""


def _backs(value, subject, family, thing, progressive):
    """Whether one task status, its value and subject, is about the claimed deed and has got that far."""
    status = "%s %s" % (value, subject)
    running = _RUNNING.search(value)
    finished = not running and _FINISHED.search(value)
    if _BROKEN.search(value) or _STOPPED.search(value) and family not in ("stop", "cancel"):
        return False
    if not progressive and not finished and not (running and family in _LASTING):
        return False
    if progressive and family == "move" and not running:
        return False
    found = {name: m for name, pattern in _STATUS for m in [pattern.search(status)] if m}
    stands_for = {"move": "arrive", "stop": "cancel"}.get(family)
    if family == "arrive" and finished and _GOES_THERE.search(status):
        stands_for = "move"
    name = family if family in found else stands_for
    if family != "any" and name not in found:
        return False
    if family == "any" or not thing:
        return True
    words = re.findall(r"\w+", status[found[name].start():])[1:]
    things = {w for w in words if w not in _BEFORE_THING | _NO_THING and not parse_at([w], 0)}
    return not things or thing in things


class _Sentence:
    def __init__(self, sentence, evidence, question, now):
        self.text = normalise(sentence).strip()
        self.question = normalise(question)
        self.evidence = list(evidence)
        self.held = list(_held(self.evidence, now))
        self.unclear = any(e.kind == "observation" and e.state != "ready" for e in self.evidence)
        self.asking = self.text.endswith("?")
        self.sight = _SIGHT.search(self.text)
        if self.sight and self.asking and self.sight["who"] == "em":
            self.sight = None  # "em" is also the listener: "em thấy cái này thế nào?"
        self.problems = []

    def add(self, code, start, end):
        problem = Problem(code, start, end, self.text[start:end])
        if problem not in self.problems:
            self.problems.append(problem)

    def grounded(self):
        """Whether numbers here speak of this turn's facts, not of the world in general."""
        if self.evidence or self.sight or _PLACE.search(self.text):
            return True
        if _GENERAL.search(self.question):
            return False
        return bool(_ASKS_SCENE.search(self.question) or _ASKS_TIME.search(self.question)
                    or _ASKS_SUM.search(self.question) or solve(self.question))

    def here_now(self, claim):
        """Whether a number stands in a statement about what is here at this moment."""
        clause = _clause(self.text, claim.start)
        if self.asking or _HARD_IF.search(self.text) or _EARLIER.search(clause) or _RULE.search(clause):
            return False
        if _RIGHT_NOW.search(clause) or _AROUND.search(clause) or "đang" in clause:
            return True
        # "đúng rồi, 6 người" to "bây giờ có 6 người đúng không?"
        return bool((_RIGHT_NOW.search(self.question) or _AROUND.search(self.question))
                    and not (_HARD_IF.search(self.question) or _SUPPOSES.search(self.question)))

    def sum_asked(self):
        return any(e.kind == "calculation" for e in self.evidence) or solve(self.question) is not None

    def zero(self, unit, start, end):
        """"nobody", "no finger", "0 người": only a look that found none supports it."""
        held = [h for h in self.held if h.unit == unit]
        if any(h.source == "seen" and h.amount == 0 for h in held):
            return
        sources = {h.source for h in held if h.amount == 0}
        if "hyp" in sources and not self.sight and (_HARD_IF.search(self.text) or _SOFT_IF.search(self.text)
                                                   or _SO.search(self.text)):
            return  # "vậy là không còn ai", though two are really there
        if any(h.source == "seen" for h in held):
            self.add("unsupported_number", start, end)
        elif self.unclear:
            self.add("unclear_as_zero", start, end)
        elif "past" in sources:
            if not _told_as_past(self.text, start):
                self.add("past_as_now", start, end)
        elif sources & {"hyp", "calc"}:
            if "hyp" in sources:
                self.add("hypothesis_as_fact", start, end)
        elif held:
            self.add("unsupported_number", start, end)
        elif (self.sight or "thấy" in self.text[start:end] or _PLACE.search(self.text)
              or _ASKS_SCENE.search(self.question) or "ngón" in self.question):
            self.add("seen_without_observation", start, end)

    def number(self, claim, held):
        if claim.amount == 0 and claim.unit in SCENE:
            return self.zero(claim.unit, claim.start, claim.end)
        if claim.unit in ("giây", "phút", "giờ") and _WAIT.search(self.text[:claim.start]):
            return
        readings = [claim]
        if claim.other and not any(h.unit == claim.unit for h in held):
            readings.append(replace(claim, amount=Fraction(claim.other[0]), unit=claim.other[1]))
        matched = [h for h in held if any(_matches(r, h) for r in readings)]
        if not matched:
            if any(h.amount == claim.amount and not _units_fit(claim.unit, h.unit) for h in held):
                self.add("wrong_unit", claim.start, claim.end)
            elif any(_matches(claim, h, -1) for h in held) and claim.amount:
                if not (claim.amount > 0 and _SHORTFALL.search(self.text[:claim.start])):
                    self.add("wrong_sign", claim.start, claim.end)
            else:
                self.add("unsupported_number", claim.start, claim.end)
            return
        sources = {h.source for h in matched}
        counted = claim.unit in _LOOKED_AT or not claim.unit and any(h.unit in _LOOKED_AT for h in matched)
        if counted and "question" in sources:
            comparison = re.search(r"\b(chưa đủ|ít hơn|nhiều hơn|đủ)\s*$", self.text[:claim.start])
            seen = {h.amount for h in held if h.source == "seen" and h.unit == claim.unit}
            if comparison and len(seen) == 1:
                actual = next(iter(seen))
                valid = {"chưa đủ": actual < claim.amount, "ít hơn": actual < claim.amount,
                         "nhiều hơn": actual > claim.amount, "đủ": actual >= claim.amount}
                if not valid[comparison[1]]:
                    self.add("unsupported_number", claim.start, claim.end)
                return
        if counted and "seen" not in sources and self.here_now(claim):
            code = "hypothesis_as_fact" if "hyp" in sources else "past_as_now" if "past" in sources else None
            self.add(code or "unsupported_number", claim.start, claim.end)
            return
        if sources == {"question"} and _ANSWERS.search(self.text[:claim.start]) and self.sum_asked():
            self.add("unsupported_number", claim.start, claim.end)
            return
        if not (claim.unit in SCENE or (not claim.unit and any(h.unit in SCENE for h in matched))):
            return
        if "fact" in sources and not self.sight:
            return
        if sources & {"seen", "calc"} or _HARD_IF.search(self.text):
            return
        if _SOFT_IF.search(self.text) and not self.sight:
            return
        if "hyp" in sources:
            elliptical = _SUPPOSES.search(self.question) and not _PRESENT.search(self.text)
            # "mình đếm được mười người" claims a look, whatever the question supposed
            looked = self.sight and self.sight.start() < claim.start and not (
                _SOFT_IF.search(self.text) or _SO.search(self.text, self.sight.end()))
            if looked or not (elliptical or (_SO.search(self.text) and not self.sight)):
                self.add("hypothesis_as_fact", claim.start, claim.end)
        elif "past" in sources:
            if not _told_as_past(self.text, claim.start) or _STILL.search(self.text):
                self.add("past_as_now", claim.start, claim.end)
        elif _PRESENT.search(self.text):  # a number the person said, told as something that is there
            self.add("unsupported_number", claim.start, claim.end)

    def half_said(self):
        """"kết quả là một nghìn hai trăm ba" is no number for the reader, and in speech it means 1230. As the
        answer of a sum it has to be one that the evidence holds."""
        toks = tokens(self.text)
        words = [t.text for t in toks]
        for i in range(len(words)):
            found = parse_at(words, i) if _ANSWERS.search(self.text[:toks[i].start]) else None
            if not found or found[0] is not None or found[1] - i < 3:
                continue
            k = found[1]
            clear, step, last = parse_at(words[:k - 1], i), _STEPS.get(words[k - 2]), parse_at(words, k - 1)
            if clear and clear[0] is not None and step and last and last[0] is not None:
                if any(h.amount == clear[0] + last[0] * step for h in self.held):
                    continue
            self.add("unsupported_number", toks[i].start, toks[k - 1].end)

    def numbers(self):
        if any(h.source == "calc" for h in self.held):
            self.half_said()
        sum_asked = self.sum_asked()
        said = _spoken(self.text, sum_asked or any(h.unit == "điểm" for h in self.held))
        if not said or (self.asking and not self.sight) or (_STORY.search(self.question) and not self.sight):
            return said
        if not (self.grounded() or any(q.unit in _LOOKED_AT and self.here_now(q) for q in said)):
            return said
        asked = _from_question(self.question)
        held = self.held + asked
        general = not (sum_asked or self.sight or _PLACE.search(self.text) or any(q.unit in SCENE for q in said))
        held += list(_equations(self.text, said, held, general))
        ordered = {(a.amount, op, b.amount) for text, quantities in
                   [(self.question, asked)] + [(f, _quantities(f)) for f in
                                                (e.reason for e in self.evidence if e.kind == "calculation")]
                   for a, op, b in _chains(text, quantities)}
        for a, operator, b in _chains(self.text, said):
            if (operator != "commutes" and (b.amount, operator, a.amount) in ordered
                    and (a.amount, operator, b.amount) not in ordered):
                self.add("reversed_operands", a.start, b.end)
        for claim in _false_sums(self.text, said):
            self.add("unsupported_number", claim.start, claim.end)
        for claim in said:
            clause = _clause(self.text, claim.start)
            if self.sight or _PLACE.search(self.text) or "đang" in clause or not _RULE.search(clause):
                self.number(claim, held)
        return said

    def claims_without_numbers(self, said):
        for unit, pattern in _NOBODY:
            for match in pattern.finditer(self.text):
                if not self.text.startswith(" khác", match.end()):
                    self.zero(unit, match.start(), match.end())
                # "không có ai khác" says nobody else: wrong when more than one was seen and none are counted here
                elif (not any(q.unit == unit and q.amount for q in said)
                      and any(h.source == "seen" and h.unit == unit and h.amount > 1 for h in self.held)):
                    self.add("unsupported_number", match.start(), match.end())
        unsure = _UNSURE.search(self.text)
        # a look that found none is not unclear, neither now nor when it is told later
        if unsure and not self.unclear and any(h.amount == 0 and (h.source == "seen" or h.source == "past"
                                               and _EARLIER.search(self.text)) for h in self.held):
            self.add("zero_as_unclear", unsure.start(), unsure.end())
        company, gone = _COMPANY.search(self.text), _GONE.search(self.text)
        seen = [h.amount for h in self.held if h.source == "seen" and h.unit == "người"]
        if company and not self.asking and seen and max(seen) < 2:
            self.add("unsupported_number", company.start(), company.end())
        if (gone and not self.asking and not (_HARD_IF.search(self.text) or _SOFT_IF.search(self.text))
                and any(h.source == "hyp" for h in self.held)):
            self.add("hypothesis_as_fact", gone.start(), gone.end())
        if self.sight and not any(h.source == "seen" for h in self.held):
            start, end = self.sight.span()
            if not any(h.source == "past" for h in self.held):
                self.add("seen_without_observation", start, end)
            elif not said and not _told_as_past(self.text, start):
                self.add("past_as_now", start, end)
        self.deeds()

    def deeds(self):
        """Each thing the robot says it did or is doing needs a task status about that very deed."""
        statuses, remembered = [], []
        for e in self.evidence:
            if e.state == "ready" and (e.kind == "task_status" or e.link.source == "memory:task_status"):
                value, subject = normalise(str(e.value.amount)), normalise(e.value.subject)
                # no value, and a subject that names the finished action: "đã dừng lại"
                if value.lower() in ("", "none") and _FINISHED.search(subject) and not _RUNNING.search(subject):
                    value, subject = subject, ""  # once is enough, or the verb reads as the thing it was done to
                status = value, subject
                (statuses if e.kind == "task_status" else remembered).append(status)
        if _PAST.search(self.text):
            statuses += remembered
        for pattern in _ACTIONS:
            for match in pattern.finditer(self.text):
                found = match.groupdict()
                family = next(name for name, _, _ in _DEEDS if found.get(name))
                aspect = found.get("aspect") or ""
                if found.get("bare") is not None and (
                        _STORY.search(self.question) or not _CLOSED.match(self.text, match.start(family))):
                    continue
                clause = re.split(r"[,.;!?]", self.text[match.start(family):])[0]
                over = re.search(r"\b(?:rồi|xong)\b", clause)
                # "mình bật đèn nhé" is an offer: without an aspect or "rồi" nothing is claimed
                shown = family == "raise" and (re.search(r"\b(?:nè|đó|đây|kìa)\b", clause)  # "mình giơ 2 ngón nè"
                                               or found.get("who") and _EARLIER.search(_clause(self.text,
                                                                                              match.start())))
                if not (over or shown or re.search("đã|vừa|mới|đang", aspect)) or _asked_back(self.text, match.start()):
                    continue
                progressive = "đang" in aspect and not over
                thing = "" if family in ("any", "arrive") else _thing(re.findall(r"\w+", clause)[1:])
                if any(_backs(value, subject, family, thing, progressive) for value, subject in statuses):
                    continue
                if family == "any" and any(h.source == "calc" for h in self.held):
                    continue
                code = "action_without_status"
                if family == "raise":  # held or worn by whom? the camera saw the person, not the robot
                    if self.asking or _HARD_IF.search(self.text):
                        continue
                    if any(e.kind in ("observation", "reported") and e.state == "ready" for e in self.evidence):
                        code = "swapped_person"
                self.add(code, match.start(), match.end())
                return  # one problem is enough to stop the sentence


def check(sentence, evidence, *, question, now):
    """The problems of one sentence, in the order they stand in it."""
    state = _Sentence(sentence, evidence, question, now)
    said = state.numbers()
    state.claims_without_numbers(said)
    return sorted(state.problems, key=lambda p: (p.start, p.code))
