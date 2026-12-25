"""Sums that have one reading, worked out exactly. Everything else stays with the language model.

    solve(text, now=None)       -> Result, or None when this is not clearly a sum that is supported
    apply(ledger, base, text)   -> a hypothesis built on one piece of evidence ("nếu 3 người đi về"), or None.
                                   An impossible count comes back with state "failed" and the reason.
    change(text)                -> the change that apply() reads in the text, as the person said it, or None
    to_evidence(ledger, result) -> the Result in the ledger as a "calculation"
    say(result)                 -> one sentence that never repeats the operands, so it cannot swap them
    sentences(result)           -> all the forms that say() chooses from, for a caller with its own way of choosing

No eval. A form has to match the whole sentence, so a negation or a second request leaves it to the model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from fractions import Fraction

from .evidence import COUNTED, Evidence, Value, spoken
from .numbers_vi import exact, parse_at, tokens, unit_at

MAX_CHARS, MAX_OPERANDS, MAX_DEPTH = 160, 6, 3
MAX_VALUE, MAX_DENOMINATOR = 10**12, 10**6
DAY = 24 * 60
MAX_POWER = 40
SUBJECT = "kết quả phép tính"
ROUNDED = "kết quả đã làm tròn"  # may be told again, but nothing is worked out from it
LIFETIME_S = 60.0  # the ledger drops it with the turn, long before this

MEASURES = {  # unit: (dimension, size in the base unit of that dimension)
    "giây": ("time", 1), "phút": ("time", 60), "giờ": ("time", 3600), "ngày": ("time", 86400),
    "tuần": ("time", 7 * 86400),
    "mi-li-mét": ("length", Fraction(1, 1000)), "xăng-ti-mét": ("length", Fraction(1, 100)),
    "đề-xi-mét": ("length", Fraction(1, 10)), "mét": ("length", 1), "ki-lô-mét": ("length", 1000),
    "gam": ("mass", 1), "lạng": ("mass", 100), "ki-lô-gam": ("mass", 1000), "yến": ("mass", 10**4),
    "tạ": ("mass", 10**5), "tấn": ("mass", 10**6),
    "mi-li-lít": ("volume", 1), "lít": ("volume", 1000),
}
MONEY = ("đồng", "đô")
KNOWN = set(MEASURES) | set(COUNTED) | set(MONEY)
WHOLE = ("người", "ngón", "bàn tay")  # half of one of these does not exist


def _phrases(table):
    """{"a b": value} as (words, value), longest first."""
    return sorted(((tuple(k.split()), v) for k, v in table.items()), key=lambda p: -len(p[0]))


def _match(words, i, table):
    for phrase, value in table:
        if tuple(words[i:i + len(phrase)]) == phrase:
            return value, i + len(phrase)
    return None, i


def _at(words, i):
    return words[i] if 0 <= i < len(words) else ""


_OPERATORS = _phrases({"cộng thêm": "+", "cộng với": "+", "cộng": "+", "+": "+", "trừ đi": "-", "trừ": "-", "-": "-",
                       "−": "-", "nhân với": "*", "nhân": "*", "x": "*", "×": "*", "*": "*", "chia cho": "/", "chia": "/",
                       "/": "/", "÷": "/", ":": "/"})
_BRACKETS = _phrases({"mở ngoặc": "(", "(": "(", "đóng ngoặc": ")", ")": ")"})
_LEADS = _phrases(dict.fromkeys((  # calls, hesitations and ways of asking, none of which changes a sum
    "bạn ơi", "robot ơi", "happy ơi", "r 1 ơi", "cậu ơi", "bạn", "robot", "happy", "r 1", "ơi", "này", "nè", "ê", "alo",
    "ờ", "ờm", "à", "ừ", "ừm", "thôi", "thế còn", "thế thì", "vậy thì", "thế", "vậy", "rồi", "còn", "mà", "giờ thì",
    "cho mình hỏi", "cho hỏi", "mình hỏi", "hỏi nhanh", "hỏi này", "đố bạn biết", "đố bạn", "đố nhé", "đố",
    "thử tính", "tính giúp mình", "tính hộ mình", "tính cho mình", "tính giúp", "tính hộ", "tính xem", "tính",
    "giúp mình", "giúp", "hộ mình", "làm ơn", "nhờ bạn", "thử", "xem", "bạn cho mình biết", "cho mình biết",
    "bạn biết", "biết", "bé ơi", "bé", "cậu", "tớ", "mình", "nhẩm", "hỏi khó", "hỏi", "đoán", "hộ", "giùm", "câu này",
    "cho tớ hỏi", "cho tôi hỏi", "kết quả của phép tính", "kết quả phép tính", "kết quả của", "đáp án của", "phép tính",
    "bao nhiêu là", "mấy là", ",", ".", ":", "!", "?",
    # "con ơi tính hộ bà": who calls and who is helped. "ba" is left out, it is also 3
    *(kin + " ơi" for kin in ("con", "bà", "ông", "cô", "chú", "bác", "mẹ", "ba", "bố", "anh", "chị", "cháu", "em")),
    *("%s %s %s" % (verb, helper, kin) for verb in ("tính", "làm") for helper in ("hộ", "giúp", "giùm", "dùm", "cho")
      for kin in ("bà", "ông", "con", "cô", "chú", "bác", "mẹ", "anh", "chị", "em", "cháu", "tui", "tôi", "tớ"))),
    True))
_TAILS = _phrases(dict.fromkeys((
    "trả lời nhanh", "trả lời mình", "trả lời đi", "trả lời", "nói nhanh", "nói đi", "nhanh lên", "nhanh nào", "nhanh",
    "được không", "được chứ", "giúp mình", "giúp với", "giúp", "hộ mình", "hộ", "giùm mình", "giùm", "dùm",
    "cho mình biết", "cho mình", "xem nào", "coi nào", "xem", "coi", "nào", "thử", "happy ơi", "happy", "robot ơi",
    "robot", "r 1 ơi", "r 1", "bạn yêu", "bạn có biết không", "có biết không", "là gì", "giúp tớ", "hộ tớ",
    "đố cậu", "bạn ơi", "cậu ơi", "cậu", "bạn biết không", "biết không", "đố bạn", "đố đấy", "bạn", "vậy", "thế",
    "rồi", "nhỉ", "nhé", "nha", "ạ", "á", "đấy", "đó", "hả", "hở", "ơi", "với", "ta", "nè", "?", ".", "!", ",",
    "="), True))
_PARTICLES = {"vậy", "thế", "nhỉ", "nhé", "nha", "ạ", "á", "đấy", "đó", "hả", "hở", "bạn", "ơi", "với", "đi", "ta",
              "nè", "?", ".", "!", ",", "="}
_LINKERS = {"bằng", "là", "ra", "được", "thành", "còn", "thì", "sẽ", "có", "lại", "xem", "thử", "nghĩa", "="}
_CLOCK = re.compile(r"(\d{1,2}):(\d\d)")
# spoken units that only a sum needs, numbers_vi has the rest
_MORE_UNITS = _phrases({
    "mi li lít": "mi-li-lít", "mi-li-lít": "mi-li-lít", "ml": "mi-li-lít", "lít": "lít", "mi li mét": "mi-li-mét",
    "mi-li-mét": "mi-li-mét", "mm": "mi-li-mét", "đề xi mét": "đề-xi-mét", "đề-xi-mét": "đề-xi-mét",
    "dm": "đề-xi-mét", "lạng": "lạng", "yến": "yến", "tạ": "tạ", "tấn": "tấn", "ngày": "ngày", "tuần": "tuần",
    "đồng": "đồng", "đô la": "đô", "đô": "đô",
})
# the person's own word is said back: "4500 gam là mấy ký" is answered in "ký"
_KEEP = {"ký": "ki-lô-gam", "kí": "ki-lô-gam", "cân": "ki-lô-gam", "phân": "xăng-ti-mét", "bạn": "người",
         "đứa": "người", "em": "người", "bé": "người"}
# typed without marks: "6 nhan 7 bang may"
_UNMARKED = {"cong": "cộng", "tru": "trừ", "nhan": "nhân", "chia": "chia", "bang": "bằng", "may": "mấy", "la": "là",
             "bao": "bao", "nhieu": "nhiêu", "binh": "bình", "lap": "lập", "phuong": "phương", "can": "căn", "bac": "bậc", "cua": "của",
             "mu": "mũ", "hai": "hai", "ba": "ba"}


def _unit_at(words, i):
    """unit_at of numbers_vi with the units above. "đồng hồ" is a clock, not money."""
    unit, after = _match(words, i, _MORE_UNITS)
    if unit and not (words[i] == "đồng" and _at(words, after) in ("hồ", "phục", "ý")):
        return unit, True, after
    return unit_at(words, i)


def _spoken_form(words):
    """The words with marks put back and "là ra nhiêu" written out."""
    if (set(words) & _UNMARKED.keys() - {"chia", "bao", "hai", "ba"}
            and all(w.isdecimal() or w in _UNMARKED or w in ("+", "=", "?") for w in words)):
        words = [_UNMARKED.get(w, w) for w in words]
    out = []
    for word in words:
        if word == "nhiêu" and out[-1:] != ["bao"]:
            out.append("bao")
        out.append(word)
    return out


@dataclass(frozen=True)
class Result:
    kind: str                     # expression, percent, scale, change, convert, remaining, duration, time, clock
    form: str                     # normal form, the operands in the order they were said
    value: int | Fraction | str | None = None  # a time of day is text, "15 giờ 23"
    unit: str = ""
    missing: str | None = None    # the one thing to ask back
    refusal: str | None = None    # division_by_zero, mixed_units
    about: bool = False           # rounded, "căn bậc hai của 2": say() says so


class _No(Exception):
    """Not a supported sum (no argument), or one that is refused with a reason."""

    def __init__(self, refusal=None):
        self.refusal = refusal


def _words(text):
    """Words of the sentence, with "12:30" kept together when it is written like a time."""
    toks, words, i = tokens(text), [], 0
    while i < len(toks):
        three = toks[i:i + 3]
        if (len(three) == 3 and three[1].text == ":" and three[0].end == three[1].start
                and three[1].end == three[2].start and three[0].text.isdecimal() and int(three[0].text) <= 23
                and len(three[2].text) == 2 and three[2].text.isdecimal() and int(three[2].text) < 60):
            words.append("%s:%s" % (three[0].text, three[2].text))
            i += 3
        else:
            words.append(toks[i].text)
            i += 1
    return words


def _trim(words):
    """Drop calls, hesitations and requests at both ends."""
    i = 0
    # "còn mấy phút", "còn lại một nửa": here "còn" is part of the question
    while not (_at(words, i) == "còn" and _at(words, i + 1) in ("mấy", "bao", "lại")):
        found, after = _match(words, i, _LEADS)
        if not found:
            break
        i = after
    words = words[i:]
    end = len(words)
    while end:
        for phrase, _ in _TAILS:
            start = end - len(phrase)
            # "3 bạn" counts friends, it does not call the listener
            if start >= 0 and tuple(words[start:end]) == phrase and not (phrase == ("bạn",) and parse_at(words, start - 1)):
                end = start
                break
        else:
            break
    return words[:end]


def _strip(words, soft=_PARTICLES):
    """Drop what only links or softens at the end."""
    end = len(words)
    while end:
        if words[end - 2:end] in (["tất", "cả"], ["tổng", "cộng"], ["kết", "quả"], ["đáp", "án"]):
            end -= 2
        # "3 bạn" counts friends, it does not call the listener
        elif words[end - 1] in soft | _LINKERS and not (words[end - 1] == "bạn" and parse_at(words, end - 2)):
            end -= 1
        else:
            break
    return words[:end]


def _split(words, soft=_PARTICLES):
    """(body, unit asked for, whether an amount was asked for, whether a linking word led to the question)."""
    end = len(words)
    while end and words[end - 1] in soft:
        end -= 1
    for size in range(4):  # words of the unit that is asked for
        k = end - size
        if _at(words, k - 1) == "mấy":
            start = k - 1
        elif k >= 2 and words[k - 2:k] == ["bao", "nhiêu"]:
            start = k - 2
        else:
            continue
        unit = ""
        if size:
            name, known, after = _unit_at(words[:end], k)
            unit = name if known and after == end else " ".join(words[k:end])
        return _strip(words[:start], soft), unit, True, _at(words, start - 1) in _LINKERS
    return _strip(words, soft), "", False, False


def _bounded(value):
    if abs(value) > MAX_VALUE or value.denominator > MAX_DENOMINATOR:
        raise _No()
    return value


def _number(words, i):
    """(value, next index) of a number that is clear, else not a sum."""
    found = parse_at(words, i)
    if not found or found[0] is None:
        raise _No()
    return _bounded(found[0]), found[1]


def _unit(words, i, value):
    """(value, unit, next index) for a number whose unit, if known, starts at i. "2 mét rưỡi" adds the half."""
    unit, known, k = _unit_at(words, i)
    if not known:
        return value, "", i
    if _at(words, k) == "rưỡi":
        value, k = value + Fraction(1, 2), k + 1
    return value, unit, k


def _quantity(words, i):
    """One or more "number unit" of one dimension, large first: "1 giờ 20 phút". (total, dimension, parts, next)."""
    total, dimension, size, parts = Fraction(0), None, None, []
    while True:
        found = parse_at(words, i)
        if not found and not parts:  # "mét rưỡi" is one and a half
            unit, known, k = _unit_at(words, i)
            found = (Fraction(1), i) if known and unit in MEASURES and _at(words, k) == "rưỡi" else None
        if not found or found[0] is None:
            break
        value, unit, k = _unit(words, found[1], found[0])
        if unit not in MEASURES or (parts and (MEASURES[unit][0] != dimension or MEASURES[unit][1] >= size)):
            break
        dimension, size = MEASURES[unit]
        total, i = total + _bounded(value) * size, k
        parts.append((value, unit))
    return (total, dimension, parts, i) if parts else None


def _convert_to(value, unit, asked):
    """The result in the unit that was asked for."""
    if not asked or asked == unit or (asked == "cái" and unit) or (asked in _KEEP and _KEEP[asked] == unit):
        return value, unit
    if asked == "tiền" and unit in (*MONEY, ""):
        return value, unit or "đồng"
    if asked in MEASURES and unit in MEASURES:
        if MEASURES[asked][0] != MEASURES[unit][0]:
            raise _No("mixed_units")
        return value * MEASURES[unit][1] / MEASURES[asked][1], asked
    raise _No()


def _show(value, unit=""):
    return ("%s %s" % (value, unit)).strip()


# ---- powers and roots

_SQUARES = _phrases({"bình phương": 2, "²": 2, "lập phương": 3, "³": 3})
_POWERS = _phrases(dict.fromkeys(("lũy thừa bậc", "luỹ thừa bậc", "lũy thừa", "luỹ thừa", "mũ", "^"), True))
_ROOTS = _phrases({
    **{"căn bậc %s" % said: degree for degree, names in {2: "hai 2", 3: "ba 3", 4: "bốn tư 4", 5: "năm 5"}.items() for said in names.split()},
    "căn hai của": 2, "căn 2 của": 2, "căn ba của": 3, "căn 3 của": 3, "căn": 2, "√": 2})


def _raised(base, power):
    if not (0 <= power <= MAX_POWER and power.denominator == 1) or not (base or power):
        raise _No()
    value = Fraction(1)
    for _ in range(int(power)):
        value = _bounded(value * base)
    return value


def _whole_root(n, degree):
    """The largest whole number whose power is not above n."""
    low, high = 0, 1 << (n.bit_length() // degree + 1)
    while low < high - 1:
        middle = (low + high) // 2
        low, high = (middle, high) if middle ** degree <= n else (low, middle)
    return low


def _root(value, degree):
    """(root, whether it is rounded to two decimals)."""
    above, below = (_whole_root(n, degree) for n in (value.numerator, value.denominator))
    if above ** degree == value.numerator and below ** degree == value.denominator:
        return Fraction(above, below), False
    halves = _whole_root(value.numerator * 200 ** degree // value.denominator, degree)
    if halves < 20:  # two decimals say nothing about 0,0044
        raise _No()
    return Fraction((halves + 1) // 2, 100), True


def _powered(body, i):
    """(value, reach, form, next index) of one number with a root or a power, or None. reach: "ahead" when the words may take in what
    follows ("căn của 9 cộng 16"), "behind" when they may take in what was said before ("3 cộng 4 bình phương"), "between" for both
    ("2 mũ 3 cộng 1"), "about" when rounded."""
    degree, at = _match(body, i, _ROOTS)
    power, at = (None, at) if degree else _match(body, i, _SQUARES)
    prefix = bool(degree or power)
    if prefix:
        at += _at(body, at) == "của"
        at += _at(body, at) == "số"
    elif not parse_at(body, i):
        return None
    base, end = _number(body, at)
    after, k = _match(body, end, _SQUARES)
    reach = "ahead" if prefix else "behind" if after else "between"
    if not after:
        named, k = _match(body, end, _POWERS)
        if named:
            after, k = _number(body, k)
    if not prefix and after is None:
        return None
    if prefix and after is not None or "phần" in body[at:end]:
        raise _No()  # "căn của 3 bình phương", "2 phần 3 bình phương"
    end = end if prefix else k
    if _match(body, end, _SQUARES)[0] or _match(body, end, _POWERS)[0] or _unit_at(body, end)[1]:
        raise _No()
    if degree:
        value, rounded = _root(base, degree)
        return value, "about" if rounded else reach, "căn%s(%s)" % ("" if degree == 2 else " bậc %d" % degree, exact(base)), end
    power = Fraction(power or after)
    return _raised(base, power), reach, "%s^%s" % (exact(base), exact(power)), end


def _one_reading(items):
    """Whether it is clear what each root and power belongs to. A bracket closes what is inside it."""
    levels = [[]]
    for item in items:
        if item[0] == "(":
            levels.append([])
        elif item[0] == ")" and len(levels) > 1:
            if not _clear(levels.pop()):
                return False
            levels[-1].append("")
        elif item[0] == "num":
            levels[-1].append(item[3])
    return all(map(_clear, levels))


def _clear(reaches):
    if "about" in reaches and len(reaches) > 1:
        return False
    powers = {"behind", "between"}
    for k, reach in enumerate(reaches):
        before, after = set(reaches[:k]), set(reaches[k + 1:])
        if reach == "ahead" and after - {"ahead"} or reach in powers and before - powers or reach == "between" and after - powers:
            return False
    return True


# ---- expressions

def _items(body):
    items, i = [], 0
    while i < len(body):
        operand_next = not items or items[-1][0] in ("op", "(")
        operator, after = _match(body, i, _OPERATORS)
        negate = operand_next and (body[i] == "âm" or operator == "-")
        if negate:
            i += 1
        elif operator:
            items.append(("op", operator))
            i = after
            continue
        else:
            bracket, after = _match(body, i, _BRACKETS)
            if bracket:
                items.append((bracket,))
                i = after
                continue
        powered = _powered(body, i)
        if powered:
            if negate:
                raise _No()  # "âm 3 bình phương" is 9 or -9
            value, reach, form, i = powered
            items.append(("num", value, "", reach, form))
            continue
        if operand_next and items and items[-1][0] == "op" and _at(body, i) == "tư":  # "một trăm chia tư"
            items.append(("num", Fraction(4), "", "", "4"))
            i += 1
            continue
        composite = _quantity(body, i)
        if composite and len(composite[2]) > 1:
            total, _, parts, i = composite
            value, unit = total / MEASURES[parts[-1][1]][1], parts[-1][1]
        else:
            value, i = _number(body, i)
            value, unit, i = _unit(body, i, value)
            if not unit:
                noun, j = _noun(body, i)  # "3 hộp cộng 4 hộp"
                if noun:
                    unit, i = noun, j
        if unit == "%":
            raise _No()
        value = -value if negate else value
        items.append(("num", value, unit, "", _show(exact(value), unit)))
    return items


def _combine(left, operator, right):
    (x, u), (y, v) = left, right
    if operator in "+-":
        if u != v:
            if u not in KNOWN or v not in KNOWN:
                if u and v and {u, v} & {"người", "ngón"}:
                    raise _No("mixed_units")  # people and apples do not add up
                raise _No()  # "10 phút cộng 5": five of what? "quả táo" and "quả cam" may well be one kind
            if u not in MEASURES or v not in MEASURES or MEASURES[u][0] != MEASURES[v][0]:
                raise _No("mixed_units")
            small = min(u, v, key=lambda name: MEASURES[name][1])
            x, y = x * MEASURES[u][1] / MEASURES[small][1], y * MEASURES[v][1] / MEASURES[small][1]
            u = small
        return _bounded(x + y if operator == "+" else x - y), u
    if operator == "*":
        if u and v:
            raise _No()
        return _bounded(x * y), u or v
    if v:
        raise _No()
    if y == 0:
        raise _No("division_by_zero")
    return _bounded(x / y), u


def _sum(items, i, depth, level=0):
    """Precedence by level: 0 adds and takes away, 1 multiplies and divides, 2 is one operand."""
    if level == 2:
        kind = items[i][0] if i < len(items) else ""
        if kind == "num":
            return (items[i][1], items[i][2]), i + 1
        if kind == "(" and depth < MAX_DEPTH:
            value, i = _sum(items, i + 1, depth + 1)
            if i < len(items) and items[i][0] == ")":
                return value, i + 1
        raise _No()
    signs = ("+", "-") if level == 0 else ("*", "/")
    value, i = _sum(items, i, depth, level + 1)
    while i < len(items) and items[i][0] == "op" and items[i][1] in signs:
        right, after = _sum(items, i + 1, depth, level + 1)
        value, i = _combine(value, items[i][1], right), after
    return value, i


def _form(items):
    return " ".join(x[-1] for x in items).replace("( ", "(").replace(" )", ")")


# ---- spoken frames, rewritten into the "A cộng B" that the grammar reads

_NOUNS = {"tổng": "+", "hiệu": "-", "tích": "*", "thương": "/"}  # "tổng của 5 và 7"
_DIVIDE = _phrases(dict.fromkeys(("chia đều cho", "chia đều làm", "chia đều thành", "chia đều", "chia làm",
                                  "chia thành"), True))
_SHARES = _phrases(dict.fromkeys(("thì mỗi phần", "mỗi phần", "phần bằng nhau", "phần"), True))
_THEN = _phrases(dict.fromkeys(("xong rồi", "xong", "rồi đem", "rồi lại", "rồi", "sau đó"), True))
_TOGETHER = (  # "5 và 7 cộng lại": _split has already taken "lại" away
    (("cộng", "với", "nhau"), "+"), (("cộng", "vào"), "+"), (("cộng",), "+"), (("gộp",), "+"), (("tổng",), "+"),
    (("nhân", "với", "nhau"), "*"), (("nhân",), "*"))
_AND = (",", "và", "với")
# (verb, word between the numbers, ends in "lần", operator). "tăng 2 lên 5" says where it goes, so it is not here.
_SCHOOL = (("gấp", "lên", True, "*"), ("tăng", "lên", True, "*"), ("giảm", "đi", True, "/"),
           ("tăng", "thêm", False, "+"), ("giảm", "đi", False, "-"))


def _operands(words, marks):
    """The pieces of a list, or None when a piece is empty or is a sum of its own."""
    pieces = [[]]
    for word in words:
        if word in marks:
            pieces.append([])
        else:
            pieces[-1].append(word)
    pieces = [p[1:] if p[:1] == ["số"] else p for p in pieces]
    if any(not p or any(_match(p, k, _OPERATORS)[0] for k in range(len(p))) for p in pieces):
        return None
    return pieces


def _joined(pieces, sign):
    words = list(pieces[0])
    for piece in pieces[1:]:
        words += [sign] + piece
    return words


def _around(words, marks):
    """(before, after) the first of the marks, or None."""
    for k, word in enumerate(words):
        if word in marks and 0 < k < len(words) - 1:
            return words[:k], words[k + 1:]
    return None


def _plain_division(words):
    """"chia 20 làm 4 phần bằng nhau" and "36 chia đôi" as plain divisions."""
    out, i = [], 0
    while i < len(words):
        found, after = _match(words, i, _DIVIDE)
        if found:
            out.append("chia")
            i = after
            continue
        halved = words[i] == "đôi" and (out[-1:] in (["chia"], ["nhân"]) or out[-1:] == ["làm"] and "chia" in out)
        out.append("2" if halved else words[i])
        i += 1
    while "chia" in out:  # "... 4 phần thì mỗi phần": what is left over after the number of shares
        for phrase, _ in _SHARES:
            if tuple(out[-len(phrase):]) == phrase:
                out = out[:-len(phrase)]
                break
        else:
            break
    return out


def _named(words):
    """"tổng của hai số 5 và 7" """
    sign, i = _NOUNS[words[0]], 1
    i += words[i:i + 1] == ["số"]
    i += words[i:i + 1] in (["của"], ["giữa"])
    count, found = None, parse_at(words, i)
    if found and _at(words, found[1]) == "số":
        count, i = found[0], found[1] + 1
    if words[i:i + 2] == ["các", "số"]:
        i += 2
    same = {"+": "cộng", "-": "trừ", "*": "nhân", "/": "chia"}[sign]
    listed = []
    for word in words[i:]:
        if listed and word.isdecimal() and listed[-1].isdecimal():
            listed.append(",")  # "125 375" were two numbers in a row
        listed.append(word)
    pieces = _operands(listed, _AND + (same,))
    if not pieces or len(pieces) < 2 or (sign in "-/" and len(pieces) != 2) or (count and count != len(pieces)):
        return None
    return _joined(pieces, sign)


def _ordered(words):
    """A frame that starts with its verb: "cộng 12 với 30", "trừ 5 khỏi 20", "gấp 5 lên 3 lần"."""
    verb, rest = words[0], words[1:]
    if verb in ("lấy", "đem"):
        taken = _around([w for w in rest if w != "ra"], ("khỏi", "từ"))
        return taken[1] + ["-"] + taken[0] if taken else _reframe(rest)
    if verb in ("trừ", "bớt"):
        taken, away = _around(rest, ("khỏi", "từ")), _around(rest, ("đi",))
        if taken:
            return taken[1] + ["-"] + taken[0]
        return away[0] + ["-"] + away[1] if away else None
    if verb in ("cộng", "nhân"):
        pieces = _operands(rest, _AND + (verb,))
        if pieces and len(pieces) > 1:
            return _joined(pieces, verb)
        if verb == "nhân" and rest[:1] == ["2"]:  # "nhân đôi 25 lên"
            return [w for w in rest[1:] if w != "lên"] + ["nhân", "2"]
        return None
    if verb == "chia":
        pieces = _operands(rest, ("cho", "chia", "làm", "thành"))
        if pieces and len(pieces) == 2:
            return _joined(pieces, "chia")
        return rest[1:] + ["chia", "2"] if rest[:1] == ["2"] else None
    times = rest[-1:] == ["lần"]
    for name, mark, counted, sign in _SCHOOL:
        parts = _around(rest[:-1] if times else rest, (mark,))
        if verb == name and times == counted and parts:
            return parts[0] + [sign] + parts[1]
    return None


def _steps(words):
    """"A cộng B rồi nhân 2" is worked in the order it is said, so what came before stands in brackets."""
    pieces, i = [[]], 0
    while i < len(words):
        found, after = _match(words, i, _THEN)
        if found:
            pieces.append([])
            i = after
        else:
            pieces[-1].append(words[i])
            i += 1
    if len(pieces) == 1:
        return None
    done = _reframe(pieces[0])
    for piece in pieces[1:]:
        piece = [{"thêm": "cộng", "bớt": "trừ"}.get(w, w) for w in piece]
        sign, after = _match(piece, 0, _OPERATORS)
        operand = piece[after:]
        if not sign or not _operands(operand, ()):
            raise _No()
        done = ["(", *done, ")", sign, *operand]
    return done


def _reframe(words):
    """The words as "A operator B", or the words unchanged when no frame fits."""
    words = _plain_division(words)
    if words[-1:] == ["nữa"] and parse_at(words, len(words) - 2):
        words = words[:-1]
    if not words:
        return words
    stepped = _steps(words)
    if stepped:
        return stepped
    if words[:1] == ["gấp"] and words[2:3] == ["lần"]:  # "gấp 3 lần 7", "gấp ba lần của 7"
        return words[3 + (words[3:4] == ["của"]):] + ["nhân", words[1]]
    if words[-1:] == ["lần"] and words[-3:-2] == ["gấp"]:  # "7 gấp 3 lần"
        return words[:-3] + ["nhân", words[-2]]
    if words[0] in _NOUNS:
        return _named(words) or words
    for ending, sign in _TOGETHER:
        if tuple(words[-len(ending):]) == ending:
            pieces = _operands(words[:-len(ending)], _AND)
            if pieces and len(pieces) > 1:
                return _joined(pieces, sign)
    return _ordered(words) or words


def _expression(words):
    body, asked_unit, asked, linked = _split(words)
    body = _reframe(body)
    items = _items(body)
    operands = sum(x[0] == "num" for x in items)
    if items and items[-1][0] == "op":
        if operands >= MAX_OPERANDS or (asked and not linked):
            raise _No()  # "cộng mấy" asks for a term, it is not a cut off sum
        try:
            complete = _sum(items[:-1], 0, 0)[1] == len(items) - 1
        except _No:
            complete = False
        return Result("expression", _form(items), missing="operand") if complete else None
    powered = any(x[0] == "num" and x[3] for x in items)
    if not (1 if powered else 2) <= operands <= MAX_OPERANDS or powered and not _one_reading(items):
        return None
    try:
        (value, unit), end = _sum(items, 0, 0)
        if end != len(items):
            return None
        value, unit = _convert_to(value, unit, asked_unit)
    except _No as refused:
        if refused.refusal:
            return Result("expression", _form(items), refusal=refused.refusal)
        return None
    return Result("expression", _form(items), exact(value), unit, about=any(x[0] == "num" and x[3] == "about" for x in items))


# ---- percent, half and double

def _percent(words):
    body, asked_unit, _, _ = _split(words)
    percent, i = _number(body, 0)
    unit, _, i = _unit_at(body, i)
    if unit != "%" or _at(body, i) != "của":
        return None
    base, i = _number(body, i + 1)
    base, unit, i = _unit(body, i, base)
    if i != len(body) or unit == "%" or percent > 1000:
        return None
    unit = _likely_money(words, 0, len(words), unit, base)
    value, unit = _convert_to(_bounded(percent * base / 100), unit, asked_unit)
    return Result("percent", "%s%% * %s" % (exact(percent), _show(exact(base), unit)), exact(value), unit)


def _share_of(words):
    """"20 là bao nhiêu phần trăm của 80"."""
    words = _strip(words)
    part, unit, i = _priced(words, 0)
    i += _at(words, i) == "là"
    if words[i:i + 2] == ["bao", "nhiêu"]:
        i += 2
    elif _at(words, i) == "mấy":
        i += 1
    else:
        return None
    mark, _, i = _unit_at(words, i)
    if mark != "%" or _at(words, i) != "của":
        return None
    whole, other, i = _priced(words, i + 1)
    if i != len(words) or unit == "%" or unit and other and unit != other:
        return None
    form = "%s / %s" % (exact(part), exact(whole))
    if not whole:
        return Result("percent", form, refusal="division_by_zero")
    value = _bounded(part * 100 / whole)
    if 10**6 % value.denominator:  # "33,333..." is for the model to put into words
        return None
    return Result("percent", form, exact(value), "phần trăm")


_SCALES = _phrases({"một nửa": Fraction(1, 2), "nửa": Fraction(1, 2), "gấp đôi": 2, "nhân đôi": 2, "gấp hai": 2, "gấp 2": 2,
                    "gấp ba": 3, "gấp 3": 3})


def _part(words, i):
    """"một phần ba của": (the fraction, next index), or (None, i)."""
    found = parse_at(words, i)
    if found and found[0] is not None and "phần" in words[i:found[1]] and _at(words, found[1]) == "của":
        return found[0], found[1]
    return None, i


def _scale(words):
    body, asked_unit, _, _ = _split(words)
    if body[-1:] == ["lên"]:
        body = body[:-1]
    i = first = 1 if body[:1] == ["số"] else 0
    factor, j = _match(body, i, _SCALES)
    if not factor:
        factor, j = _part(body, i)
    if factor:
        j += body[j:j + 1] == ["của"]
        j += body[j:j + 1] == ["số"]
        base, j = _number(body, j)
        base, unit, j = _unit(body, j, base)
    else:
        base, j = _number(body, i)
        base, unit, j = _unit(body, j, base)
        factor, j = _match(body, j, _SCALES)
        if not factor or factor < 1:
            return None
    if j != len(body) or unit == "%":
        return None
    unit = _likely_money(body, first, len(body), unit, base)
    value, unit = _convert_to(_bounded(base * factor), unit, asked_unit)
    return Result("scale", "%s * %s" % (_show(exact(base), unit), factor), exact(value), unit)


# ---- "4 cái kẹo thêm 3 cái"

_PREAMBLES = _phrases(dict.fromkeys(("mình đang có", "bạn đang có", "mình có", "bạn có", "đang có", "có"), True))
_CHANGES = _phrases({"cộng thêm": 1, "thêm": 1, "bớt đi": -1, "bớt": -1, "lấy đi": -1, "bỏ đi": -1, "bỏ ra": -1})
_NOUN_HEADS = {"người", "đứa", "cái", "con", "quả", "trái", "chiếc", "cây", "viên", "bông", "quyển", "cuốn", "tờ",
               "hộp", "gói", "chai", "cốc", "ly", "đồng"}
_NOT_NOUN = {"thêm", "bớt", "cộng", "trừ", "nhân", "chia", "nữa", "thì", "là", "rồi", "đi", "và", "với", "hay",
             "mấy", "bao", "còn", "được", "cho", "của", "ở", "trong", "lên", "xuống", "đến", "tới", "vào", "ra", "về",
             "bằng", "lại", "mỗi", "hết", "vô"}


def _noun(words, i):
    """What the number counts: a known unit, or a classifier with up to two words ("cái kẹo")."""
    unit, known, k = _unit_at(words, i)
    if known:
        return ("" if unit == "%" else unit), k
    if _at(words, i) not in _NOUN_HEADS:
        return "", i
    k = i + 1
    while k < min(i + 3, len(words)) and words[k] not in _NOT_NOUN and words[k].isalpha() and not parse_at(words, k):
        k += 1
    return " ".join(words[i:k]), k


def _same_thing(noun, unit):
    """"cái" after "cái kẹo" counts the same thing."""
    return not noun or noun == unit or unit.startswith(noun + " ") or (noun == "cái" and unit == "vật")


def _change(words):
    body, asked_unit, asked, _ = _split(words)
    if asked and body[:1] == ["lấy"]:  # without the question "lấy 2 cái thêm 3 cái" asks for things
        body = body[1:]
    _, i = _match(body, 0, _PREAMBLES)
    i += body[i:i + 1] == ["số"]
    value, i = _number(body, i)
    unit, i = _noun(body, i)
    form, operands = [_show(exact(value), unit)], 1
    while operands < MAX_OPERANDS:
        i += body[i:i + 1] == ["rồi"]
        sign, after = _match(body, i, _CHANGES)
        if not sign:
            break
        amount, i = _number(body, after)
        noun, i = _noun(body, i)
        unit = unit or noun
        if not _same_thing(noun, unit):
            return None
        i += body[i:i + 1] == ["nữa"]
        value, operands = _bounded(value + sign * amount), operands + 1
        form += ["+" if sign > 0 else "-", str(exact(amount))]
    if operands < 2 or i != len(body):
        return None
    unit = unit or asked_unit
    if not _same_thing(asked_unit, unit):
        return None
    return Result("change", " ".join(form), exact(value), unit)


# ---- conversions

def _convert(words):
    body, target, asked, _ = _split(words)
    if body[:1] == ["đổi"]:
        body, asked = body[1:], True
        while body[:1] and body[0] in ("giùm", "giúp", "hộ", "dùm", "cho", "mình"):
            body = body[1:]
    found = _quantity(body, 0)
    if not found:
        return None
    total, dimension, parts, i = found
    i += _at(body, i) == "đổi"
    if _at(body, i) in ("ra", "sang", "thành") and i + 1 < len(body):
        target, known, i = _unit_at(body, i + 1)
        if not known:
            return None
    if i != len(body):
        return None
    form = " ".join(_show(exact(v), u) for v, u in parts)
    if not target:
        return Result("convert", form, missing="unit") if asked else None
    if target not in MEASURES:
        return None
    form += " -> " + target
    if MEASURES[target][0] != dimension:
        return Result("convert", form, refusal="mixed_units")
    return Result("convert", form, exact(_bounded(total / MEASURES[target][1])), target)


# ---- word problems: a price, a change of price, what is left, equal shares

_ASKING = {"mấy", "nhiêu"}
_NEGATIONS = {"không", "đừng", "chưa", "chẳng", "khỏi", "nếu"}
_THOUSANDS = {"nghìn", "ngàn", "triệu", "tỷ", "tỉ"}
_ABOUT_MONEY = {"giá", "tiền", "mua", "bán", "trả", "vé", "lương", "tiêu"}
_PRICE_TAIL = {"thì", "hết", "trả", "tốn", "mất", "là", "còn", "lại", "thành", "phải", "tổng", "cộng", "tất", "cả",
               "bao", "nhiêu", "mấy", "tiền", "giá", "vậy", "ta", "đó", ","}


def _money(words, i, j, unit):
    """With no unit, thousands and millions are a price where the frame is about one."""
    return unit or ("đồng" if _THOUSANDS & set(words[i:j]) else "")


def _likely_money(words, i, j, unit, amount):
    """The same for a sum that may be about plain numbers: only with a word about money, or from 10 to 999 nghìn,
    which is how a price is said. "hai nghìn" and "một triệu" alone stay numbers."""
    if unit:
        return unit
    priced = {"nghìn", "ngàn"} & set(words[i:j]) and 10_000 <= amount < 1_000_000
    return _money(words, i, j, "") if priced or _ABOUT_MONEY & set(words) else ""


def _priced(words, i):
    """(value, unit, next index) of a number with what it counts."""
    value, j = _number(words, i)
    value, unit, k = _unit(words, j, value)
    if not unit:
        unit, k = _noun(words, j)
        if not unit:
            unit, k = _money(words, i, j, ""), j
    return value, unit, k


def _plain(words, limit=5):
    """Whether these words may stand beside a word problem: few, no negation and no number of their own."""
    # "ba" in front is the father who buys
    return (len(words) <= limit and not _NEGATIONS & set(words)
            and not any(parse_at(words, k) for k in range(words[:1] == ["ba"], len(words))))


def _asked_for(asked, unit):
    """Whether the thing asked for is the thing counted."""
    return (not asked or asked == unit or unit.startswith(asked + " ") or _KEEP.get(asked) == unit
            or unit in MONEY and asked == "tiền")


def _count_of(words, lo, hi, noun):
    """(how many, where it is said) of "N noun" between lo and hi."""
    for j in range(lo, hi):
        found = parse_at(words, j)
        if found and found[0] is not None and _at(words, found[1]) == noun:
            return found[0], j
    return None, None


def _bill(words):
    """(total, unit, next index) of a number of things at one price each, else None.
    "2 bịch tã mỗi bịch 199 nghìn" and "vé 30 nghìn một người nhà mình 5 người"."""
    for m in range(len(words) - 1):
        noun = words[m + 1]
        if words[m] not in ("mỗi", "một"):
            continue
        if words[m] == "mỗi" and parse_at(words, m + 2):  # the price is behind, the count in front
            price, unit, end = _priced(words, m + 2)
            count, k = _count_of(words, 0, m, noun)
            if count is None:
                continue
            head, between = words[:k], words[parse_at(words, k)[1] + 1:m]
        else:  # the price is in front, the count behind
            for k in range(max(0, m - 8), m):
                if parse_at(words[:m], k):  # cut off here, "30 nghìn một" would read as a number
                    price, unit, after = _priced(words[:m], k)
                    if after == m:
                        break
            else:
                continue
            count, c = _count_of(words, m + 2, len(words), noun)
            if count is None:
                continue
            head, between, end = words[:k], words[m + 2:c], parse_at(words, c)[1] + 1
        if unit in MONEY and count > 0 and _plain(head) and _plain(between, 3):
            return _bounded(count * price), unit, end
    return None


def _prices(words):
    billed = _bill(words)
    if not billed:
        return None
    total, unit, end = billed
    tail = set(words[end:])
    if tail - _PRICE_TAIL or not tail & _ASKING:
        return None
    return Result("price", " ".join(words[:end]), exact(total), unit)


_CHANGE_BY = _phrases({"được giảm giá": -1, "giảm giá": -1, "được giảm": -1, "giảm": -1, "bớt": -1,
                       "tăng giá thêm": 1, "tăng giá": 1, "tăng thêm": 1, "tăng lên": 1, "tăng": 1})


def _price_change(words):
    """"cuốn sách 80 nghìn giảm 20 phần trăm còn bao nhiêu"."""
    for k in range(len(words)):
        sign, i = _match(words, k, _CHANGE_BY)
        found = parse_at(words, i) if sign else None
        if found and found[0] is not None and unit_at(words, found[1])[0] == "%":
            break
    else:
        return None
    percent, i = _number(words, i)
    tail = set(words[unit_at(words, i)[2]:])
    head = words[:k - 1] if words[k - 1:k] in (["được"], ["thì"]) else words[:k]
    if tail - _PRICE_TAIL or not tail & _ASKING or percent > (100 if sign < 0 else 1000):
        return None
    form = "%s%s%%" % ("+" if sign > 0 else "-", exact(percent))
    numbers = [j for j in range(len(head)) if parse_at(head, j)]
    if not numbers:  # "giảm giá 25 phần trăm còn bao nhiêu": of what price?
        said = not head or "giá" in words
        return Result("price", form, missing="price") if said and _plain(head) else None
    billed = _bill(head)
    if billed and billed[2] == len(head):
        before, unit = billed[0], billed[1]
    else:
        before, unit, end = _priced(head, numbers[0])
        if end != len(head) or unit == "%" or not _plain(head[:numbers[0]]):
            return None
    value = _bounded(before * (100 + sign * percent) / 100)
    return Result("price", "%s %s" % (_show(exact(before), unit), form), exact(value), unit)


_SPENDS = _phrases(dict.fromkeys((
    "mua hết", "mua", "tiêu hết", "tiêu", "xài hết", "xài", "dùng hết", "dùng", "trả", "cho đi", "cho", "ăn hết", "ăn",
    "bán được", "bán", "mất", "nghỉ", "vắng"), True))


def _left_over(words):
    """"chị có 500 nghìn mua hết 199 nghìn còn lại bao nhiêu"."""
    if "có" not in words:
        return None
    c = words.index("có")
    if not _plain(words[:c], 3):
        return None
    before, unit, i = _priced(words, c + 1)
    while _at(words, i) in ("hôm", "nay", "qua", "rồi", "mà", "thì", "đã", ","):
        i += 1
    spent, i = _match(words, i, _SPENDS)
    if not spent:
        return None
    amount, other, i = _priced(words, i)
    i += _at(words, i) in ("rồi", "thì", ",")
    if _at(words, i) != "còn":
        return None
    i += 1
    i += _at(words, i) == "lại"
    if _at(words, i) == "mấy":
        i += 1
    elif words[i:i + 2] == ["bao", "nhiêu"]:
        i += 2
    else:
        return None
    # "có 500 nghìn tiêu 200" could be 200 đồng or 200 nghìn
    if unit == "%" or other != unit and (other or unit in MONEY) or not _asked_for(" ".join(words[i:]), unit):
        return None
    if amount > before:
        return None
    form = "%s - %s" % (_show(exact(before), unit), exact(amount))
    return Result("left", form, exact(before - amount), unit)


def _share_out(words):
    """"12 cái bánh chia đều cho 4 đứa mỗi đứa mấy cái": an answer only when it comes out even."""
    amount, unit, i = _priced(words, 0)
    if words[i:i + 1] != ["chia"]:
        return None
    i += 1 + (_at(words, i + 1) == "đều")
    if _at(words, i) != "cho":
        return None
    shares, person, i = _priced(words, i + 1)
    while _at(words, i) in ("thì", "nhau", ","):
        i += 1
    if _at(words, i) != "mỗi" or not person:
        return None
    each, i = _noun(words, i + 1)
    i += _at(words, i) == "được"
    if _at(words, i) == "mấy":
        i += 1
    elif words[i:i + 2] == ["bao", "nhiêu"]:
        i += 2
    else:
        return None
    asked = " ".join(words[i:])
    if each != person or not _asked_for(asked, unit) or shares <= 0 or (amount / shares).denominator != 1:
        return None
    named = asked if asked and unit.startswith(asked + " ") else unit
    return Result("share", "%s / %s" % (_show(exact(amount), unit), exact(shares)), exact(amount / shares), named)


def _no_base(words):
    """A step with no number to start from: "cộng thêm 25 nữa là bao nhiêu", "cái số đó gấp 4 lần"."""
    body, _, asked, _ = _split(words)
    if not asked:
        return None
    body = body[1:] if body[:1] == ["cái"] else body
    pointed = body[:2] in (["số", "đó"], ["số", "đấy"], ["số", "ấy"], ["số", "này"])
    body = body[2:] if pointed else body
    while body[-1:] in (["nữa"], ["lên"]):
        body = body[:-1]
    if pointed and body[:1] == ["gấp"] and body[2:] == ["lần"] and parse_at(body, 1):
        return Result("expression", " ".join(body), missing="base")
    sign, i = _match(body, 0, _OPERATORS)
    if not sign:
        return None
    found = parse_at(body, i)
    if not found or found[0] is None or found[1] != len(body):
        return None
    return Result("expression", " ".join(body), missing="base")


# ---- clock times and lengths of time
#
# A sentence is read into the times it names, each with its part (start, end, now, appointment, arrival), the lengths,
# the breaks and what is asked. The answer is computed from those, and a piece that is missing is asked for.

_PERIODS = ("sáng", "trưa", "chiều", "tối", "đêm", "khuya")
_CUES = _phrases({
    **dict.fromkeys(("còn mấy phút nữa", "còn bao nhiêu phút nữa", "còn mấy phút", "còn bao nhiêu phút",
                     "còn lại mấy phút", "còn lại bao nhiêu phút", "còn bao lâu nữa", "còn bao lâu", "bao lâu nữa",
                     "mấy phút nữa", "bao nhiêu phút nữa"), ("ask", "remaining")),
    **dict.fromkeys(("còn mấy tiếng nữa", "còn mấy tiếng", "mấy tiếng nữa"), ("ask", "remaining", "giờ")),
    **dict.fromkeys(("trễ mấy phút", "trễ bao nhiêu phút", "trễ bao lâu", "muộn mấy phút", "muộn bao nhiêu phút",
                     "muộn bao lâu"), ("ask", "late")),
    **dict.fromkeys(("lúc mấy giờ", "là mấy giờ", "mấy giờ"), ("ask", "time")),
    **dict.fromkeys(("là bao lâu", "mất bao lâu", "bao lâu", "là mấy phút", "là bao nhiêu phút", "mấy phút",
                     "bao nhiêu phút"), ("ask", "duration")),
    **dict.fromkeys(("là mấy tiếng", "mấy tiếng", "bao nhiêu tiếng", "mấy giờ đồng hồ", "bao nhiêu giờ"),
                    ("ask", "duration", "giờ")),
    **dict.fromkeys(("tính bằng phút", "tính theo phút"), ("in", "phút")),
    **dict.fromkeys(("tính bằng giờ", "tính bằng tiếng", "tính theo giờ", "tính theo tiếng"), ("in", "giờ")),
    **dict.fromkeys(("từ giờ", "từ bây giờ", "từ nay"), ("from_now",)),
    # the part of the time behind the cue
    **dict.fromkeys(("bắt đầu từ lúc", "bắt đầu lúc", "bắt đầu từ", "bắt đầu", "khai mạc lúc", "vào học lúc",
                     "vào lớp lúc", "vô lớp lúc", "vào hội lúc", "vô hội lúc", "xuất phát lúc", "chạy lúc",
                     "gửi xe lúc", "chiếu từ", "từ lúc", "từ"), ("start",)),
    **dict.fromkeys(("đến lúc", "tới lúc", "đến", "tới", "ra lúc", "kết thúc lúc", "tan lúc", "xong lúc"), ("end",)),
    **dict.fromkeys(("bây giờ là", "bây giờ", "hiện giờ là", "hiện tại là", "hiện giờ", "hiện tại", "đang là",
                     "giờ là", "giờ thì", "giờ"), ("now",)),
    **dict.fromkeys(("hẹn lúc", "hẹn"), ("appoint",)),
    "lúc": ("at",),
    # the part of the time in front of the cue: "tám giờ vào học"
    "vào học": ("starts",),
    **dict.fromkeys(("ra chơi", "tan học", "tan", "kết thúc", "xong"), ("ends",)),
    **dict.fromkeys(("mới tới nơi", "mới đến nơi", "mới tới", "mới đến", "mới vào", "mới có mặt"), ("arrives",)),
    # what a length is: a break, something that makes "1 giờ" a length, or something that only says it is one
    **dict.fromkeys(("nghỉ giữa hiệp", "nghỉ giữa giờ", "nghỉ giữa chừng", "nghỉ giải lao", "nghỉ giữa", "nghỉ"),
                    ("break",)),
    **dict.fromkeys(("kéo dài", "diễn ra trong", "chạy trong", "làm trong", "học trong", "ăn trong", "mất", "dài",
                     "làm"), ("lasts",)),
    **dict.fromkeys(("học", "đá", "thi", "cần", "chiếu", "trong"), ("does",)),
    **dict.fromkeys(("ngày hôm sau", "hôm sau", "ngày mai", "mai", "qua đêm", "qua ngày hôm sau", "qua hôm sau",
                     "qua ngày"), ("nextday",)),
    "sau": ("after",), "nữa": ("later",), "cộng thêm": ("plus",), "thêm": ("plus",), "cộng": ("plus",),
    **dict.fromkeys((  # words that change nothing
        "thì", "là", "phim", "buổi", "lớp", "trận", "đấu", "tiết", "chương trình", "chuyến", "xe", "tàu", "mình",
        "bạn", "nó", "và", "rồi", "còn", "tính", "hỏi", "vậy", "thế", "nhỉ", "nhé", "sẽ", "mới", "nha", "ạ", "đó",
        "đấy", ",", ".", "?", "!"), ()),
})
# with one of these among the other words the sentence says more than the times do
_SPOILERS = {"không", "đừng", "chưa", "chẳng", "khỏi", "nhắc", "mỗi", "mấy", "nhiêu", "bớt", "trừ", "nhân", "chia",
             "gấp"}


def _time(words, i):
    """((hour, minute, period), next index) of a time of day."""
    clock = _CLOCK.fullmatch(_at(words, i))
    if clock:
        hour, minute, j = int(clock[1]), int(clock[2]), i + 1
    else:
        found = parse_at(words, i)
        if not found or found[0] is None or found[0].denominator != 1 or found[0] > 24:
            return None
        hour, minute, j = int(found[0]), 0, found[1]
        if _at(words, j) not in ("giờ", "h") or _at(words, j + 1) == "đồng":
            return None
        j += 1
        short = _at(words, j) == "kém"
        if _at(words, j) == "rưỡi":
            minute, j = 30, j + 1
        else:
            found = parse_at(words, j + short)
            if (found and found[0] is not None and found[0].denominator == 1 and found[0] < 60
                    and _at(words, found[1]) != "tiếng"
                    and (_at(words, found[1]) != "giờ" or _time_follows(words, found[1] + 1))):
                minute, j = int(found[0]) * (-1 if short else 1), found[1] + (_at(words, found[1]) == "phút")
            elif short:
                return None
    period = _at(words, j) if _at(words, j) in _PERIODS else ""
    j += bool(period)
    if _at(words, j) == "nữa":
        return None  # "7 giờ nữa" is a length of time
    return (hour, minute, period), j


def _time_follows(words, i):
    """"8 giờ 37 giờ 11 giờ 2": the second "giờ" means "now", so 37 is still the minute of the first time."""
    found = parse_at(words, i + (_at(words, i) in ("là", "thì")))
    return bool(found) and _at(words, found[1]) in ("giờ", "h")


def _on_clock(time):
    """Minutes after midnight."""
    hour, minute, period = time
    if period in ("tối", "đêm", "khuya") and hour == 12 or period == "sáng" and hour == 12:
        hour = 0
    elif period in ("chiều", "tối") and hour < 12 or period == "trưa" and hour < 5:
        hour += 12
    elif period in ("đêm", "khuya") and 6 <= hour < 12:
        hour += 12
    return hour * 60 + minute


def _near(time, other):
    """`time` on the clock. Said without morning or evening next to a time that has it, it is the nearer of the two
    readings: after "2 giờ chiều", "3 giờ" is 15:00."""
    at = _on_clock(time)
    if time[2] or not 1 <= time[0] <= 12 or not (other[2] or other[0] > 12):
        return at
    return min((at, at + 12 * 60), key=lambda t: abs(t - _on_clock(other)))


def _atoms(words):
    """Cues, times, lengths and bare numbers in the order they are said; any other word stays as ("word", w)."""
    atoms, i = [], 0
    while i < len(words):
        cue, after = _match(words, i, _CUES)
        if cue is not None:
            if words[i] in ("từ", "đến", "tới") and after == i + 1 < len(words) and not parse_at(words, after):
                atoms.append(("place",))  # "từ nhà tới trường"
            if cue:
                atoms.append(cue)
            i = after
            continue
        before = atoms[-1][0] if atoms else ""
        time = None if before in ("lasts", "plus", "after", "break") else _time(words, i)
        if time:
            atoms.append(("time", time[0]))
            i = time[1]
            continue
        length = _quantity(words, i)
        if length and length[1] == "time":
            atoms.append(("length", length[0] / 60))
            i = length[3]
            continue
        found = parse_at(words, i)
        # "ba" is also father, "chín" cooked and "một" an article
        if not found or (words[i] in ("ba", "chín", "năm", "một") and found[1] == i + 1
                         and before not in ("lasts", "does", "plus", "after", "break")):
            atoms.append(("word", words[i]))
            i += 1
            continue
        value, i = _number(words, i)
        atoms.append(("bare", value))
    return atoms


def _parts(atoms):
    """(times with their part, lengths, breaks, bare numbers). The last three hold (value, marked, cue before)."""
    times, lengths, breaks, bare = [], [], [], []
    for k, atom in enumerate(atoms):
        before = atoms[k - 1][0] if k else ""
        after = atoms[k + 1][0] if k + 1 < len(atoms) else ""
        if atom[0] == "time":
            part = (before if before in ("start", "end", "now", "appoint")
                    else "start" if after in ("start", "starts") else "end" if after == "ends"
                    else "arrive" if after == "arrives" else "at" if before == "at" else "plain")
            times.append((part, atom[1]))
        elif atom[0] in ("length", "bare"):
            marked = before in ("lasts", "does", "plus", "after", "break") or after == "later"
            found = bare if atom[0] == "bare" else breaks if before == "break" else lengths
            found.append((atom[1], marked, before))
    return times, lengths, breaks, bare


_SHIFTS = {"ca", "tiết", "hiệp", "lượt", "vòng", "suất", "buổi", "trận", "chặng", "bài"}
_SHIFT_TAIL = {"thì", "là", "từ", "đầu", "đến", "cuối", "mất", "hết", "tổng", "cộng", "tất", "cả", "mấy", "bao",
               "nhiêu", "lâu", "phút", "tiếng", "vậy", "ta"}


def _shifts(words):
    """"ba ca mỗi ca 40 phút giữa hai ca nghỉ 10 phút": N equal lengths with one break between each two."""
    if "mỗi" not in words:
        return None
    m = words.index("mỗi")
    noun = _at(words, m + 1)
    if noun not in _SHIFTS or _at(words, m - 1) != noun:
        return None
    count = next((f[0] for j in range(max(0, m - 7), m - 1) for f in [parse_at(words, j)]
                  if f and f[1] == m - 1), None)
    length = _quantity(words, m + 2)
    if count is None or count.denominator != 1 or count < 1 or not length or length[1] != "time":
        return None
    total, i = count * length[0] / 60, length[3]
    form = "%s * %s phút" % (count, exact(length[0] / 60))
    if _at(words, i) == "giữa":
        i += 1
        i += _at(words, i) in ("hai", "2", "các")
        i += _at(words, i) == noun
        pause = _quantity(words, i + 1) if _at(words, i) == "nghỉ" else None
        if not pause or pause[1] != "time":
            return None
        total += (count - 1) * pause[0] / 60
        form += " + %s * %s phút" % (count - 1, exact(pause[0] / 60))
        i = pause[3]
    tail = set(words[i:])
    if tail - _SHIFT_TAIL or not tail & {"mấy", "nhiêu", "lâu"}:
        return None
    unit = "giờ" if "tiếng" in tail else "phút"
    return Result("duration", form, exact(_bounded(total / 60 if unit == "giờ" else total)), unit)


def _clock_text(minutes):
    hour, minute = divmod(int(minutes) % DAY, 60)
    return "%d giờ %d" % (hour, minute) if minute else "%d giờ" % hour


def _clock(words, now):
    """`now` is the present in minutes after midnight, or None when the caller does not know it."""
    shifts = _shifts(words)
    if shifts:
        return shifts
    if not any(cue and cue[0] == "ask" for cue, _ in (_match(words, i, _CUES) for i in range(len(words)))):
        return None
    if "giờ mấy" in " ".join(words):
        return None  # "đến 8 giờ mấy phút mới về": some minutes past 8, nothing is asked
    atoms = _atoms(words)
    asks = [a for a in atoms if a[0] == "ask"]
    if len(asks) != 1:
        return None
    asked = asks[0][1]
    times, lengths, breaks, bare = _parts(atoms)
    other = [a[1] for a in atoms if a[0] == "word"]
    nextday = ("nextday",) in atoms
    if asked == "time":  # "mấy giờ" is small talk too often, so every word must be understood
        if other or breaks or len(lengths) + len(bare) > 1 or not all(x[1] for x in lengths + bare):
            return None
        explicit_add = ("plus",) in atoms and bool(times and times[0][1][2])
        return _later(times, lengths, bare, nextday or explicit_add, now)
    if (_SPOILERS & set(other) or ("plus",) in atoms or ("later",) in atoms or not all(x[1] for x in bare)
            or atoms.count(("place",)) > 1 or len(lengths) + len(bare) > 1):  # the question is about a journey
        return None
    unit = asks[0][2] if len(asks[0]) > 2 else next((a[1] for a in atoms if a[0] == "in"), "phút")
    if asked == "late":
        return _late(times, lengths + bare + breaks, now)
    said = [t for part, t in times if part in ("now", "at")]
    ahead = [t for part, t in times if part == "end"]
    if not ahead and any(a[0] == "ask" and b[0] == "time" for a, b in zip(atoms, atoms[1:])):
        ahead = [t for part, t in times if part == "plain"]  # "còn mấy phút nữa là 9 giờ"
    # "còn bao lâu nữa đến 10 giờ", "từ giờ đến 10 giờ": one clock time ahead and no length
    if (not lengths and not bare and not breaks and not other and len(ahead) == 1 and len(said) <= 1
            and len(times) == len(ahead) + len(said)
            and (asked == "remaining" or ("from_now",) in atoms and len(times) == 1)):
        return _until(ahead[0], said, nextday, unit, now)
    pause = sum((x[0] for x in breaks), Fraction(0))
    if asked == "remaining":
        lasting = any(x[2] in ("lasts", "does") for x in lengths)
        return _remaining(times, lengths, bare, pause, lasting, nextday, now)
    if lengths or bare:
        return None  # "90 phút là mấy tiếng" is a conversion
    return _duration(times, pause, "đã" in other, nextday, unit, now)


def _until(target, said, nextday, unit, now):
    """Time left to a clock time, from the present that is said or that the caller knows."""
    end = _on_clock(target)
    form = "đến %s" % _clock_text(end)
    if not said and now is None:
        return Result("remaining", form, missing="now")
    at = _on_clock(said[0]) if said else now
    half_day = not target[2] and target[0] <= 12  # "10 giờ" is the next time a clock face shows it
    vague = bool(said) and not said[0][2] and said[0][0] <= 12
    if nextday and half_day or target[2] and vague:
        return Result("remaining", form, missing="period")
    if nextday:
        left = end + DAY - at
    elif half_day:
        left = (end - at) % (12 * 60)
    elif end >= at:
        left = end - at
    else:
        return Result("remaining", form, missing="day")
    if unit == "giờ" and left % 60 == 0:
        return Result("remaining", form, left // 60, "giờ")
    return Result("remaining", form, left, "phút")


def _running(start, length, at):
    """Time left of something that started at a said time, seen from the caller's present."""
    begin = _on_clock(start)
    turns = (0, -DAY) if start[2] or start[0] > 12 else (0, -DAY, 12 * 60, -12 * 60)
    running = [begin + t for t in turns if begin + t <= at <= begin + t + length]
    if len(running) != 1:
        return None
    form = "%s + %s phút - %s" % (_clock_text(running[0]), exact(length), _clock_text(at))
    return Result("remaining", form, exact(running[0] + length - at), "phút")


def _remaining(times, lengths, bare, pause, lasting, nextday, present):
    by = {part: [t for p, t in times if p == part] for part in ("start", "now", "at", "end", "plain")}
    if sum(map(len, by.values())) != len(times):
        return None
    start, plain = by["start"], by["plain"]
    now = by["now"] + by["at"] + by["end"]  # "đến 12 giờ còn mấy phút" with a length: it is then 12
    if not start and len(plain) == 1:
        start, plain = plain, []
    if plain or len(start) > 1 or len(now) > 1:
        return None
    if not lengths and not bare:
        if not (start and now):
            return None  # two things are missing
        begin, at = _on_clock(start[0]), _near(now[0], start[0])
        if 0 < begin - at <= 6 * 60:  # it has not started, the question is about the start
            return Result("remaining", "đến %s" % _clock_text(begin), begin - at, "phút")
        return Result("remaining", "còn lại", missing="duration") if at >= begin else None
    missing = [name for name, found in (("start", start), ("now", now)) if not found]
    if bare:
        missing.append("unit")
    if missing == ["now"] and present is not None:
        return _running(start[0], lengths[0][0] + pause, present)
    if missing:
        if len(missing) == 1:
            return Result("remaining", "còn lại", missing=missing[0])
        # only a length is known: the start is what to ask for first
        return Result("remaining", "còn lại", missing="start") if lasting and missing == ["start", "now"] else None
    begin, length, at = _on_clock(start[0]), lengths[0][0] + pause, _near(now[0], start[0])
    form = "%s + %s phút - %s" % (_clock_text(begin), exact(length), _clock_text(at))
    if begin + length >= DAY and not nextday:
        return Result("remaining", form, missing="day")
    if at < begin:
        if nextday:
            at += DAY
        elif begin - at > 6 * 60 and not now[0][2]:
            return Result("remaining", form, missing="period")  # "lúc 1 giờ" after 12:50 is 13:00
    left = begin + length - at
    return Result("remaining", form, exact(left), "phút") if left >= 0 else None


def _duration(times, pause, elapsed, nextday, unit, now):
    """From one time to another, less the breaks. `elapsed`: "đã ... bao lâu" counts up to the present."""
    if len(times) == 1:
        part, first = times[0]
        if part != "start" or not elapsed:
            return None
        if now is None:
            return Result("duration", "từ %s" % _clock_text(_on_clock(first)), missing="now")
        begin = _on_clock(first)
        minutes = (now - begin) % (DAY if first[2] or first[0] > 12 else 12 * 60)
        form = "%s -> %s" % (_clock_text(begin), _clock_text(now))
    elif len(times) == 2:
        (one, first), (two, second) = times
        if one not in ("start", "at", "plain") or not (two in ("end", "now") or one == "start" and two != "start"):
            return None
        begin, end = _on_clock(first), _on_clock(second)
        form = "%s -> %s" % (_clock_text(begin), _clock_text(end))
        minutes = end - begin
        if nextday:
            minutes += DAY
        else:
            for marked, unmarked in ((first, second), (second, first)):
                if marked[2] not in ("", "sáng") and not unmarked[2] and unmarked[0] <= 12:
                    return Result("duration", form, missing="period")
            if minutes < 0:
                # from an evening hour to a morning hour is one night; anything else could be read two ways
                if begin >= 18 * 60 and second[0] <= 12:
                    minutes += DAY
                else:
                    twelve = not first[2] and not second[2] and max(first[0], second[0]) <= 12
                    return Result("duration", form, missing="period" if twelve else "day")
    else:
        return None
    if pause:
        if pause >= minutes:
            return None
        minutes -= pause
        form += " - %s phút" % exact(pause)
    value = Fraction(minutes, 60) if unit == "giờ" else Fraction(minutes)
    return Result("duration", form, exact(value), unit)


def _late(times, lengths, now):
    """"hẹn 9 giờ rưỡi mà 10 giờ 5 mới tới"."""
    due = [t for part, t in times if part == "appoint"]
    came = [t for part, t in times if part != "appoint"]
    if lengths or len(due) != 1 or len(came) > 1:
        return None
    if not came and now is None:
        return Result("duration", "trễ", missing="now")
    begin = _on_clock(due[0])
    end = _near(came[0], due[0]) if came else now
    if not 0 < end - begin <= 6 * 60:
        return None
    return Result("duration", "%s -> %s" % (_clock_text(begin), _clock_text(end)), end - begin, "phút")


def _later(times, lengths, bare, nextday, now):
    if len(times) > 1 or (times and times[0][0] == "end"):
        return None
    if bare:
        return Result("time", "giờ", missing="unit") if times else None
    if not lengths:
        return None
    length, _, before = lengths[0]
    if not times:
        if before == "lasts":
            return Result("time", "+ %s phút" % exact(length), missing="start")
        # "48 phút nữa" counts from the present, which only the caller knows. Passing midnight is then no doubt.
        if length.denominator != 1:
            return None
        if now is None:
            return Result("time", "bây giờ + %s phút" % exact(length), missing="now")
        return Result("time", "%s + %s phút" % (_clock_text(now), exact(length)), _clock_text(now + length))
    begin = _on_clock(times[0][1])
    form = "%s + %s phút" % (_clock_text(begin), exact(length))
    if begin + length >= DAY and not nextday:
        return Result("time", form, missing="day")
    if length.denominator != 1:
        return None
    return Result("time", form, _clock_text(begin + length))


# ---- the public functions

def _as_said(result, words):
    """The unit in the word the person used, the one asked for before the ones counted."""
    if result.value is None or result.unit not in _KEEP.values():
        return result
    said = result.unit
    for k in range(1, len(words)):
        unit, known, _ = _unit_at(words, k)
        counted = words[k - 1] in _ASKING or any(f and f[1] == k for f in
                                                 (parse_at(words, j) for j in range(max(0, k - 6), k)))
        if known and unit == result.unit and counted:
            said = words[k] if words[k] in _KEEP else result.unit
    return replace(result, unit=said)


def solve(text, now=None):
    """Result for a clear sum or a sum with exactly one thing missing, else None. `now` is (hour, minute)."""
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        return None
    present = None if now is None else now[0] * 60 + now[1]
    words = _spoken_form(_trim(_words(text)))
    body = _split(words)[0]
    if len(body) == 1 and _CLOCK.fullmatch(body[0]):
        return Result("clock", body[0], missing="time_or_division")
    for form in (lambda w: _clock(w, present), _convert, _percent, _share_of, _price_change, _prices, _left_over,
                 _share_out, _scale, _change, _expression, _no_base):
        try:
            result = form(words)
        except _No:
            continue
        if result:
            return _as_said(result, words)
    return None


_MISSING = {
    "operand": "Bạn muốn tính tiếp với số nào nhỉ?",
    "start": "Việc đó bắt đầu lúc mấy giờ vậy bạn?",
    "duration": "Việc đó kéo dài bao lâu vậy bạn?",
    "now": "Bây giờ là mấy giờ rồi bạn?",
    "unit": "Bạn muốn tính theo đơn vị nào nhỉ?",
    "day": "Ý bạn là qua sang ngày hôm sau đúng không?",
    "period": "Bạn đang nói giờ buổi sáng hay buổi chiều nhỉ?",
    "time_or_division": "Bạn đang nói về giờ hay muốn mình tính phép chia?",
    "base": "Bạn muốn tính tiếp từ số nào nhỉ?",
    "price": "Giá ban đầu là bao nhiêu vậy bạn?",
}
_REFUSALS = {
    "division_by_zero": "Mình không chia cho 0 được đâu bạn.",
    "mixed_units": "Hai đơn vị này khác loại nên mình không tính chung được đâu bạn.",
}


def _round_sum(value, unit):
    """'100 nghìn đồng' instead of '100000 đồng', or None. A round amount only, so nothing is lost."""
    if unit not in ("đồng", "") or value < 10000 or value >= 10 ** 9 or value % 1000:
        return None
    millions, thousands = divmod(int(value) // 1000, 1000)
    parts = ["%d triệu" % millions] * bool(millions) + ["%d nghìn" % thousands] * bool(thousands)
    return _show(" ".join(parts), unit)


def _amount(value):
    if value < 0:
        return "âm " + _amount(-value)
    text = spoken(value)
    return text.replace("/", " phần ")


_TIME_SAY = (
    "À, lúc đó sẽ là %s đó bạn.",
    "Dễ quá nhỉ, tới lúc đó là %s nha!",
    "Tính trong chớp mắt luôn, rơi vào %s nè. Bạn thấy mình siêu hông?",
    "Xem nào, đồng hồ chỉ %s đó bạn!",
    "Xong ngay, đúng %s nha bạn! Có cần mình tính tiếp hông?",
    "Ùi câu này dễ ợt, tới lúc đó là %s liền nè!",
)
_REMAIN_SAY = (
    "Vậy là còn %s nữa thôi nha.",
    "Tính ra còn %s nữa đó bạn.",
    "Mình nhẩm thấy còn %s nữa nè.",
    "Còn chừng %s nữa là tới rồi đó.",
    "Đếm lại thì còn %s nữa thôi bạn ơi.",
    "Còn %s nữa nha bạn.",
    "Để mình coi, còn %s nữa đó.",
)
_DURATION_SAY = (
    "Khoảng đó mất %s nha bạn.",
    "Tính ra là %s đó.",
    "Vậy là hết khoảng %s nè.",
    "Từ lúc đó tới giờ là tròn %s nha.",
    "Tổng cộng hết %s đó bạn.",
    "Để mình tính nè, %s nha.",
)
_RESULT_SAY = (  # the result comes first: the voice makes the first piece alone, and whoever asked waits for the number
    "Ra %s luôn nè, dễ quá nhỉ!",
    "Đúng %s đó bạn! Tính trong chớp mắt, bạn thấy mình siêu hông?",
    "Bằng %s nha, câu này dễ ợt!",
    "Ồ, %s đó bạn, mình nhẩm nhanh ghê chưa?",
    "Đáp án là %s nhé! Đố tiếp đi nào!",
    "Chuẩn %s luôn đó, mình tính nhanh như chớp!",
    "Ra %s liền nè. Thấy mình giỏi hông?",
    "Mình nhẩm ra là %s nha, bạn thử kiểm tra xem đúng hông!",
    "Kết quả là %s đó bạn ơi!",
    "À, ra %s nè, câu này làm khó mình chưa nổi đâu!",
    "Bằng %s nha bạn.",
    "Là %s đó, câu này mình thuộc lòng luôn!",
    "Là %s nè, mình nhẩm xong rồi!",
    "%s nha, bạn đố câu khó hơn đi!",
    "Mình ra %s, bạn có ra giống mình không?",
    "Có ngay, %s nha bạn!",
)
_ABOUT_SAY = (  # none of them says that it is exact
    "Khoảng %s thôi nha, số này lẻ lắm.",
    "Khoảng %s đó bạn, phía sau còn lẻ dài lắm.",
    "Mình nhẩm ra chừng %s nha, nó không tròn đâu.",
    "Cỡ %s đó bạn, mình làm tròn cho dễ nhớ nha.",
)


def _ask_operand(form):
    """Ask for the relevant input when the planner reports an incomplete calculation."""
    if re.search(r"phần trăm|%", form) and re.search(r"giảm|bớt|hạ giá|chiết khấu", form):
        if not re.search(r"\d", form):
            return "Giá ban đầu và giá sau khi giảm là bao nhiêu vậy bạn?"
        return _MISSING["price"]
    if "chia" in form and "người" in form and re.search(r"\d", form):
        return "Bạn muốn chia đều cho mấy người?"
    if "phim" in form and "giờ" in form and not re.search(r"phút|tiếng", form):
        return "Bộ phim dài bao lâu vậy bạn?"
    if re.search(r"(?:thối|trả) lại|trả tiền.*còn lại", form):
        return "Bạn đưa bao nhiêu tiền và cần trả bao nhiêu vậy?"
    return _MISSING["operand"]


def sentences(result):
    """The forms for this result, each with one place for the amount. Empty for a question back and a refusal, which have one wording."""
    if result.refusal or result.missing:
        return ()
    if result.about:
        return _ABOUT_SAY
    return {"time": _TIME_SAY, "remaining": _REMAIN_SAY, "duration": _DURATION_SAY}.get(result.kind, _RESULT_SAY)


_PLAIN_SAY = {"time": "Lúc đó là %s nhé.", "remaining": "Còn %s nữa nhé.", "duration": "Là %s nhé."}


def say(result, turn=None, choose=None):
    """choose: takes the forms and returns one, for example sayings.pick. Otherwise `turn` counts through them."""
    if result.refusal:
        return _REFUSALS[result.refusal]
    if result.missing == "operand":
        return _ask_operand(result.form)
    if result.missing:
        return _MISSING[result.missing]
    if result.kind == "time":
        words = result.value
    else:
        words = _round_sum(result.value, result.unit) or _show(_amount(result.value), result.unit)
    if result.kind in ("remaining", "duration") and result.unit == "phút" and result.value > 60:
        hours, minutes = divmod(result.value, 60)
        words += ", tức là %d giờ" % hours + (" %d phút" % minutes if minutes else "")
    forms = sentences(result)
    if choose is not None:
        form = choose(forms)
    elif turn is not None:
        form = forms[turn % len(forms)]
    else:
        form = "Khoảng %s nhé." if result.about else _PLAIN_SAY.get(result.kind, "Kết quả là %s nhé.")
    said = form % words
    return said[0].upper() + said[1:]


def to_evidence(ledger, result):
    """Post the Result as this turn's calculation. A missing input or a refusal is posted without a value."""
    amount, unit = result.value, _KEEP.get(result.unit, result.unit)  # the ledger keeps one name for each unit
    # -2 người or 3,5 người may be answered, but the ledger refuses it as a memory, so it is not kept
    keep = not (unit in COUNTED and amount is not None and (amount < 0 or amount.denominator != 1))
    link = ledger.ask("arithmetic", "calculation", budget_s=1.0, keep=keep)
    if result.value is not None:
        now = ledger.clock()
        evidence = Evidence(link, "calculation", "ready", result.form,
                            Value(result.value, unit, ROUNDED if result.about else SUBJECT), now, now + LIFETIME_S)
    elif result.refusal:
        evidence = Evidence(link, "calculation", "failed", result.refusal)
    else:
        evidence = Evidence(link, "calculation", "unclear", "missing " + result.missing)
    return evidence if ledger.post(evidence) else None


# ---- "nếu 3 người đi về thì còn mấy": a change to a count that is already known

_OPENERS = _phrases(dict.fromkeys(("thế nếu", "vậy nếu", "còn nếu", "rồi nếu", "nếu mà", "nếu như", "nếu",
                                   "giả sử mà", "giả sử", "giả dụ"), True))
_WHO = _phrases(dict.fromkeys(("mình", "bạn", "có"), True))
_PEOPLE = _phrases(dict.fromkeys((
    "người", "bạn", "đứa", "em bé", "em", "bé", "khách", "chú", "cô", "bác", "ông", "bà", "anh", "chị", "cháu",
    "thầy", "nhóc", "thằng", "phụ huynh", "học sinh", "nhân viên"), True))
_OF_PEOPLE = {"bà", "ông", "nội", "ngoại", "chú", "chị", "em", "bạn", "bè", "bé", "lớn", "nhỏ", "trai", "gái",
              "khách", "bảo", "vệ", "giáo", "chủ", "mới"}  # "ông bà nội", "chú bảo vệ"
_GROUPS = {"đoàn", "nhóm", "tốp"}
# a verb in front of the number: (direction, the only thing it can count, "nữa" must follow)
_DOES = _phrases({
    **dict.fromkeys(("cộng thêm", "thêm", "cộng"), (1, "", False)),
    **dict.fromkeys(("giơ thêm", "xòe thêm", "xoè thêm", "duỗi thêm", "mở thêm", "bật thêm"), (1, "ngón", False)),
    **dict.fromkeys(("giơ", "xòe", "xoè", "duỗi"), (1, "ngón", True)),
    **dict.fromkeys(("dẫn thêm", "rủ thêm", "mời thêm", "đưa thêm", "dắt thêm"), (1, "người", False)),
    **dict.fromkeys(("bớt đi", "bớt", "trừ đi", "trừ", "lấy đi", "bỏ đi", "bỏ ra", "bỏ"), (-1, "", False)),
    **dict.fromkeys(("cụp", "gập", "gấp", "co", "hạ"), (-1, "ngón", False)),
})
_AFTER_VERB = {1: {"nữa", "vào", "vô", "tới", "đến", "lên", "luôn", "vậy"},
               -1: {"nữa", "đi", "ra", "lại", "xuống", "vào", "luôn", "vậy"}}
# a verb behind the thing: people who come or go, fingers that fold
_MOVES = _phrases({
    **dict.fromkeys(("đi vào", "đi vô", "chạy vào", "chạy vô", "chạy tới", "đi tới", "đi đến", "chạy đến", "ghé vào",
                     "ghé", "vào", "vô", "tới", "đến", "tham gia", "nhập hội", "giơ thêm", "xòe thêm",
                     "xoè thêm"), 1),
    **dict.fromkeys(("đi về", "đi ra", "đi mất", "đi khỏi", "đi rồi", "rời đi", "rời khỏi", "ra về", "bỏ về",
                     "bỏ đi", "chạy đi", "chạy mất", "biến mất", "cụp xuống", "cụp lại", "gập xuống", "gập lại",
                     "cụp", "gập", "về", "đi", "ra", "nghỉ"), -1),
})
_WHERE = {"phòng", "lớp", "nhà", "đây", "ngoài", "chung", "cùng", "khỏi", "hội", "ra", "vào", "xuống", "lại",
          "trước", "sớm", "nữa", "thêm", "luôn"}
_BRINGS = _phrases(dict.fromkeys((
    "dẫn thêm", "dẫn theo", "rủ thêm", "rủ theo", "mời thêm", "dắt thêm", "dắt theo", "đưa thêm", "đưa theo",
    "kéo thêm", "kéo theo", "chở thêm", "thêm"), True))
_TIMES = _phrases({"chia đôi": Fraction(1, 2), "nhân đôi": 2, "gấp đôi": 2, "gấp hai": 2, "gấp ba": 3, "gấp 2": 2,
                   "gấp 3": 3, "còn lại một nửa": Fraction(1, 2), "giảm một nửa": Fraction(1, 2),
                   "còn một nửa": Fraction(1, 2), "một nửa": Fraction(1, 2)})
# "tay kia cũng giơ y vậy": the other hand does the same, so the fingers double
_OTHER_HAND = re.compile(r"(?:bàn )?tay (?:kia|còn lại|bên kia)(?P<also> cũng)?(?: (?:giơ|xòe|xoè|làm))?"
                         r"(?P<like>(?: (?:y chang|y như|giống|như|y))?(?: (?:vậy|thế))?)(?: (?:luôn|nữa))?(?= |$)")
# what may follow the change: the question, never another verb
_QUESTION = {"thì", "là", "còn", "lại", "được", "thành", "tổng", "cộng", "tất", "cả", "số", "mấy", "bao", "nhiêu", "sao",
             "thế", "nào", "ra", "có", "sẽ", "bằng", "nữa", "vậy", "nhỉ", "nhé", "nha", "ạ", "đó", "đấy", "hả", "hở",
             "ta", "nè", "ơi", "với", "?", ".", "!", ",", "="}
_ASKS = {"mấy", "nhiêu", "sao", "nào"}


@dataclass(frozen=True)
class _Change:
    operator: str   # "+", "-", "*", or "hands" for the other hand doing the same
    amount: Fraction
    noun: str       # what is counted, "" when not said
    asked: tuple    # what the question names
    words: tuple    # the change as said


def _counted_thing(words, i):
    """(noun, next index) of what a change counts. People of every kind are "người"."""
    found, j = _match(words, i, _PEOPLE)
    if not found:
        return _noun(words, i)
    while _at(words, j) in _OF_PEOPLE:
        j += 1
    return "người", j


def _each(words, i):
    """"mỗi người dẫn thêm một người": (what everyone becomes, next index), or None."""
    if _at(words, i) != "mỗi":
        return None
    who, j = _counted_thing(words, i + 1)
    brings, j = _match(words, j, _BRINGS)
    if who != "người" or not brings:
        return None
    amount, j = _number(words, j)
    noun, j = _counted_thing(words, j)
    if noun != "người":
        return None
    j += _at(words, j) in ("nữa", "vào", "tới", "đến", "theo")
    return 1 + amount, j


def _verb_first(words, i):
    """"bỏ hai chú bảo vệ ra": (operator, number, noun, next index, plain sum verb), or None."""
    found, j = _match(words, i, _DOES)
    if not found or not parse_at(words, j):
        return None
    sign, only, more = found
    verb = " ".join(words[i:j])
    amount, j = _number(words, j)
    noun, j = _counted_thing(words, j)
    if only and noun and noun != only or verb == "gấp" and noun != "ngón":  # "gấp 2" alone doubles
        return None
    if more and _at(words, j) not in ("nữa", "thêm"):
        return None
    while _at(words, j) in _AFTER_VERB[sign]:
        j += 1
    move, k = _match(words, j, _MOVES)
    if move == sign:
        j = k + (_at(words, k) == "nữa")
    plain = verb in ("cộng thêm", "thêm", "cộng", "bớt đi", "bớt", "trừ đi", "trừ", "bỏ đi", "bỏ ra")
    return "+" if sign > 0 else "-", amount, noun or only, j, plain


def _thing_first(words, i, opened):
    """"3 người đi về": (operator, number, noun, next index), or None."""
    if _at(words, i) == "một" and _at(words, i + 1) in _GROUPS:
        i += 1
    i += _at(words, i) in _GROUPS and bool(parse_at(words, i + 1))
    if not parse_at(words, i):
        return None
    amount, j = _number(words, i)
    noun, j = _counted_thing(words, j)
    if not noun:
        return None
    j += _at(words, j) in ("đó", "ấy", "này", "kia")
    more = _at(words, j) == "nữa"
    j += more
    sign, k = _match(words, j, _MOVES)
    if sign:
        j = k
        while _at(words, j) in _WHERE:
            j += 1
    elif more and opened:  # "nếu 2 người nữa"
        sign = 1
    else:
        return None
    return "+" if sign > 0 else "-", amount, noun, j


def _question(words):
    """The nouns that what follows a change asks about, or None when it is not only a question."""
    nouns, i = [], 0
    while i < len(words):
        if words[i] in _QUESTION:
            i += 1
            continue
        noun, i = _counted_thing(words, i)
        if not noun:
            return None
        nouns.append(noun)
    return tuple(nouns)


def _supposed(words):
    """The _Change that the words are, or None."""
    opener, start = _match(words, 0, _OPENERS)
    opened, i = bool(opener), start
    while True:
        who, after = _match(words, i, _WHO)
        if not who:
            break
        i = after
    hand = _OTHER_HAND.match(" ".join(words[i:]))
    factor, j = _match(words, i, _TIMES)
    each = _each(words, i)
    verb = _verb_first(words, i)
    plain = False
    if hand and (hand["also"] or hand["like"]):
        operator, amount, noun, end = "hands", Fraction(2), "ngón", i + len(hand[0].split())
    elif verb:  # before the multiples: "gấp hai ngón lại" folds two fingers
        operator, amount, noun, end, plain = verb
    elif factor:
        operator, amount, noun, end = "*", Fraction(factor), "", j + (_at(words, j) == "lên")
    elif each:
        operator, amount, noun, end = "*", each[0], "người", each[1]
    else:
        found = _thing_first(words, i, opened)
        if not found:
            return None
        operator, amount, noun, end = found
    asked = _question(words[end:])
    if asked is None or noun and not all(_same_thing(a, noun) or a == "cái" for a in asked):
        return None
    if not opened:
        if (plain or factor) and words[-1] == "đi":
            return None  # "bạn bớt 5 người đi" asks someone to do it
        if not (plain or factor) and not _ASKS & set(words[end:]):
            return None  # "cụp hai ngón xuống" is a request, with a question behind it a supposition
    return _Change(operator, amount, noun, asked, tuple(words[start:end]))


def _impossible(value, unit):
    """Why there can be no such count, or ""."""
    if value < 0 and unit and unit not in MEASURES:  # a number with no unit may go below zero
        return "count_below_zero"
    if value.denominator != 1 and unit in WHOLE:
        return "broken_count"
    return ""


def _read_change(text):
    if len(text) > MAX_CHARS:
        return None
    try:
        return _supposed(_trim(_words(text)))
    except _No:
        return None


def change(text):
    """The change as the person said it, without "nếu", "giả sử" or "rồi" in front and without the question behind,
    for "Nếu từ 4 người mà <change> thì có 6 người". None when apply() would not read the text."""
    found = _read_change(text) if isinstance(text, str) else None
    return " ".join(found.words) if found else None


def apply(ledger, base, text):
    """A follow-up about `base`, posted as a hypothesis that stands on it. None when it is not one."""
    if not isinstance(base, Evidence) or base.state != "ready" or type(base.value.amount) not in (int, Fraction):
        return None
    found = _read_change(text)
    if not found:
        return None
    unit = base.value.unit
    if not all(_same_thing(noun, unit) for noun in (found.noun, *found.asked)):
        return None
    before, operator, number = Fraction(base.value.amount), found.operator, found.amount
    if operator == "hands":
        if before > 5:  # more than one hand is up already
            return None
        operator = "*"
    value = before * number if operator == "*" else before + number if operator == "+" else before - number
    if abs(value) > MAX_VALUE or value.denominator > MAX_DENOMINATOR:
        return None
    reason = _impossible(value, unit)
    link = ledger.ask("arithmetic", "hypothesis", budget_s=1.0)
    if reason:  # posted all the same, so that the dialogue can say it cannot be done
        evidence = Evidence(link, "hypothesis", "failed", reason, inputs=(base,))
    else:
        now = ledger.clock()
        evidence = Evidence(link, "hypothesis", "ready",
                            "%s %s %s" % (base.value.amount, operator, exact(number)),
                            Value(exact(value), unit, base.value.subject), now, now + LIFETIME_S, inputs=(base,))
    return evidence if ledger.post(evidence) else None
