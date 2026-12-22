"""Sums that have one reading, worked out exactly. Everything else stays with the language model.

    solve(text, now=None)       -> Result, or None when this is not clearly a sum that is supported
    apply(ledger, base, text)   -> a hypothesis built on one piece of evidence ("nếu thêm 3 người nữa"), or None.
                                   An impossible count comes back with state "failed" and the reason.
    to_evidence(ledger, result) -> the Result in the ledger as a "calculation"
    say(result)                 -> one sentence that never repeats the operands, so it cannot swap them

No eval. A form has to match the whole sentence, so a negation or a second request leaves it to the model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .evidence import COUNTED, Evidence, Value, spoken
from .numbers_vi import exact, parse_at, tokens, unit_at

MAX_CHARS, MAX_OPERANDS, MAX_DEPTH = 160, 6, 3
MAX_VALUE, MAX_DENOMINATOR = 10**12, 10**6
DAY = 24 * 60
SUBJECT = "kết quả phép tính"
LIFETIME_S = 60.0  # the ledger drops it with the turn, long before this

MEASURES = {  # unit: (dimension, size in the base unit of that dimension)
    "giây": ("time", 1), "phút": ("time", 60), "giờ": ("time", 3600),
    "xăng-ti-mét": ("length", Fraction(1, 100)), "mét": ("length", 1), "ki-lô-mét": ("length", 1000),
    "gam": ("mass", 1), "ki-lô-gam": ("mass", 1000),
}
KNOWN = set(MEASURES) | set(COUNTED)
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
    "bao nhiêu là", "mấy là", ",", ".", ":", "!", "?"), True))
_TAILS = _phrases(dict.fromkeys((
    "trả lời nhanh", "trả lời mình", "trả lời đi", "trả lời", "nói nhanh", "nói đi", "nhanh lên", "nhanh nào", "nhanh",
    "được không", "được chứ", "giúp mình", "giúp với", "giúp", "hộ mình", "hộ", "giùm mình", "giùm", "dùm",
    "cho mình biết", "cho mình", "xem nào", "coi nào", "xem", "coi", "nào", "thử", "happy ơi", "happy", "robot ơi",
    "robot", "r 1 ơi", "r 1", "bạn yêu", "bạn có biết không", "có biết không", "là gì", "giúp tớ", "hộ tớ",
    "đố cậu", "bạn ơi", "cậu ơi", "cậu", "bạn biết không", "biết không", "đố bạn", "đố đấy", "bạn", "vậy", "thế",
    "rồi", "nhỉ", "nhé", "nha", "ạ", "đấy", "đó", "hả", "hở", "ơi", "với", "ta", "nè", "?", ".", "!", ",", "="), True))
_PARTICLES = {"vậy", "thế", "nhỉ", "nhé", "nha", "ạ", "đấy", "đó", "hả", "hở", "bạn", "ơi", "với", "đi", "ta", "nè",
              "?", ".", "!", ",", "="}
_LINKERS = {"bằng", "là", "ra", "được", "thành", "còn", "thì", "sẽ", "có", "lại", "xem", "thử", "nghĩa", "="}
_CLOCK = re.compile(r"(\d{1,2}):(\d\d)")


@dataclass(frozen=True)
class Result:
    kind: str                     # expression, percent, scale, change, convert, remaining, duration, time, clock
    form: str                     # normal form, the operands in the order they were said
    value: int | Fraction | str | None = None  # a time of day is text, "15 giờ 23"
    unit: str = ""
    missing: str | None = None    # the one thing to ask back
    refusal: str | None = None    # division_by_zero, mixed_units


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
            name, known, after = unit_at(words[:end], k)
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
    unit, known, k = unit_at(words, i)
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
    if not asked or asked == unit or (asked == "cái" and unit):
        return value, unit
    if asked in MEASURES and unit in MEASURES:
        if MEASURES[asked][0] != MEASURES[unit][0]:
            raise _No("mixed_units")
        return value * MEASURES[unit][1] / MEASURES[asked][1], asked
    raise _No()


def _show(value, unit=""):
    return ("%s %s" % (value, unit)).strip()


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
        composite = _quantity(body, i)
        if composite and len(composite[2]) > 1:
            total, _, parts, i = composite
            value, unit = total / MEASURES[parts[-1][1]][1], parts[-1][1]
        else:
            value, i = _number(body, i)
            value, unit, i = _unit(body, i, value)
        if unit == "%":
            raise _No()
        items.append(("num", -value if negate else value, unit))
    return items


def _combine(left, operator, right):
    (x, u), (y, v) = left, right
    if operator in "+-":
        if u != v:
            if u not in KNOWN or v not in KNOWN:
                raise _No()  # "10 phút cộng 5": five of what?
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
    parts = [_show(exact(x[1]), x[2]) if x[0] == "num" else x[-1] for x in items]
    return " ".join(parts).replace("( ", "(").replace(" )", ")")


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
    pieces = _operands(words[i:], _AND + (same,))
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
    if words[:1] == ["gấp"] and words[2:3] == ["lần"]:  # "gấp 3 lần 7"
        return words[3:] + ["nhân", words[1]]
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
    if not 2 <= operands <= MAX_OPERANDS:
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
    return Result("expression", _form(items), exact(value), unit)


# ---- percent, half and double

def _percent(words):
    body, asked_unit, _, _ = _split(words)
    percent, i = _number(body, 0)
    unit, _, i = unit_at(body, i)
    if unit != "%" or _at(body, i) != "của":
        return None
    base, i = _number(body, i + 1)
    base, unit, i = _unit(body, i, base)
    if i != len(body) or unit == "%" or percent > 1000:
        return None
    value, unit = _convert_to(_bounded(percent * base / 100), unit, asked_unit)
    return Result("percent", "%s%% * %s" % (exact(percent), _show(exact(base), unit)), exact(value), unit)


_SCALES = _phrases({"một nửa": Fraction(1, 2), "nửa": Fraction(1, 2), "gấp đôi": 2, "gấp hai": 2, "gấp 2": 2,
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
    i = 1 if body[:1] == ["số"] else 0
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
    value, unit = _convert_to(_bounded(base * factor), unit, asked_unit)
    return Result("scale", "%s * %s" % (_show(exact(base), unit), factor), exact(value), unit)


# ---- "4 cái kẹo thêm 3 cái"

_PREAMBLES = _phrases(dict.fromkeys(("mình đang có", "bạn đang có", "mình có", "bạn có", "đang có", "có"), True))
_CHANGES = _phrases({"cộng thêm": 1, "thêm": 1, "bớt đi": -1, "bớt": -1, "lấy đi": -1, "bỏ đi": -1, "bỏ ra": -1})
_NOUN_HEADS = {"người", "đứa", "cái", "con", "quả", "trái", "chiếc", "cây", "viên", "bông", "quyển", "cuốn", "tờ",
               "hộp", "gói", "chai", "cốc", "ly", "đồng"}
_NOT_NOUN = {"thêm", "bớt", "cộng", "trừ", "nhân", "chia", "nữa", "thì", "là", "rồi", "đi", "và", "với", "hay",
             "mấy", "bao", "còn", "được", "cho", "của", "ở", "trong", "lên", "xuống", "đến", "tới", "vào", "ra", "về"}


def _noun(words, i):
    """What the number counts: a known unit, or a classifier with up to two words ("cái kẹo")."""
    unit, known, k = unit_at(words, i)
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
    body = body[1:] if body[:1] == ["đổi"] else body
    found = _quantity(body, 0)
    if not found:
        return None
    total, dimension, parts, i = found
    if _at(body, i) in ("ra", "sang", "thành"):
        target, known, i = unit_at(body, i + 1)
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


# ---- clock times and lengths of time

_PERIODS = ("sáng", "trưa", "chiều", "tối", "đêm", "khuya")
_CUES = _phrases({
    **{p: ("ask", "remaining") for p in (
        "còn mấy phút nữa", "còn bao nhiêu phút nữa", "còn mấy phút", "còn bao nhiêu phút", "còn lại mấy phút",
        "còn lại bao nhiêu phút", "còn bao lâu nữa", "còn bao lâu")},
    **{p: ("ask", "remaining", "giờ") for p in ("còn mấy tiếng nữa", "còn mấy tiếng", "mấy tiếng nữa")},
    **{p: ("ask", "remaining") for p in ("bao lâu nữa", "mấy phút nữa", "bao nhiêu phút nữa")},
    **{p: ("ask", "time") for p in ("lúc mấy giờ", "là mấy giờ", "mấy giờ")},
    **{p: ("from_now",) for p in ("từ giờ", "từ bây giờ", "từ nay")},
    **{p: ("ask", "duration", "phút") for p in (
        "là bao lâu", "mất bao lâu", "bao lâu", "là mấy phút", "là bao nhiêu phút", "mấy phút", "bao nhiêu phút")},
    **{p: ("ask", "duration", "giờ") for p in (
        "là mấy tiếng", "mấy tiếng", "bao nhiêu tiếng", "mấy giờ đồng hồ", "bao nhiêu giờ")},
    **{p: ("start",) for p in (
        "bắt đầu từ lúc", "bắt đầu lúc", "bắt đầu từ", "bắt đầu", "khai mạc lúc", "vào học lúc", "xuất phát lúc")},
    **{p: ("lasts",) for p in ("kéo dài", "diễn ra trong", "chạy trong", "làm trong", "học trong", "mất", "dài", "làm")},
    **{p: ("now",) for p in ("bây giờ là", "bây giờ", "hiện giờ là", "hiện tại là", "đang là")},
    **{p: ("nextday",) for p in (
        "ngày hôm sau", "hôm sau", "ngày mai", "mai", "qua đêm", "qua ngày hôm sau", "qua hôm sau", "qua ngày")},
    "lúc": ("at",), "từ": ("from",), "đến": ("to",), "tới": ("to",), "sau": ("after",), "nữa": ("later",),
    "cộng thêm": ("plus",), "thêm": ("plus",), "cộng": ("plus",),
    **{p: () for p in (  # words that change nothing
        "thì", "là", "xong", "kết thúc", "phim", "buổi", "lớp", "học", "trận", "đấu", "tiết", "chương trình",
        "chuyến", "xe", "tàu", "mình", "bạn", "nó", "và", "rồi", "còn", "tính", "hỏi", "vậy", "thế", "nhỉ", "nhé",
        "sẽ", "mới",
        "nha", "ạ", "đó", "đấy", ",", ".", "?", "!")},
})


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
                    and _at(words, found[1]) not in ("giờ", "tiếng")):
                minute, j = int(found[0]) * (-1 if short else 1), found[1] + (_at(words, found[1]) == "phút")
            elif short:
                return None
    period = _at(words, j) if _at(words, j) in _PERIODS else ""
    j += bool(period)
    if _at(words, j) == "nữa":
        return None  # "7 giờ nữa" is a length of time
    return (hour, minute, period), j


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


def _atoms(words):
    atoms, i = [], 0
    while i < len(words):
        cue, after = _match(words, i, _CUES)
        if cue is not None:
            if cue:
                atoms.append(cue)
            i = after
            continue
        counting = atoms and atoms[-1][0] in ("lasts", "plus", "after")
        time = None if counting else _time(words, i)
        if time:
            atoms.append(("time", time[0]))
            i = time[1]
            continue
        length = _quantity(words, i)
        if length and length[1] == "time":
            atoms.append(("length", length[0] / 60))
            i = length[3]
            continue
        value, i = _number(words, i)
        atoms.append(("bare", value))
    return atoms


def _clock_text(minutes):
    hour, minute = divmod(int(minutes) % DAY, 60)
    return "%d giờ %d" % (hour, minute) if minute else "%d giờ" % hour


def _clock(words, now):
    """`now` is the present in minutes after midnight, or None when the caller does not know it."""
    if not any(_match(words, i, _CUES)[0] and _match(words, i, _CUES)[0][0] == "ask" for i in range(len(words))):
        return None
    atoms = _atoms(words)
    asks = [a for a in atoms if a[0] == "ask"]
    if len(asks) != 1:
        return None
    nextday = ("nextday",) in atoms
    times, lengths, bare = [], [], []
    for k, atom in enumerate(atoms):
        before = atoms[k - 1][0] if k else ""
        after = atoms[k + 1][0] if k + 1 < len(atoms) else ""
        if atom[0] == "time":
            role = before if before in ("start", "from", "to") else "start" if after == "start" else \
                "now" if before in ("now", "at") else "plain"
            times.append((role, atom[1]))
        elif atom[0] in ("length", "bare"):
            marked = before in ("lasts", "plus", "after") or after == "later"
            if not marked:
                return None
            (lengths if atom[0] == "length" else bare).append((atom[1], before, after))
    if len(lengths) + len(bare) > 1:
        return None
    asked = asks[0][1]
    if asked == "time":
        return _later(times, lengths, bare, nextday, now)
    unit = asks[0][2] if len(asks[0]) > 2 else "phút"
    said = [t for role, t in times if role == "now"]
    ahead = [t for role, t in times if role == "to"]
    if not ahead and any(a[0] == "ask" and b[0] == "time" for a, b in zip(atoms, atoms[1:])):
        ahead = [t for role, t in times if role == "plain"]  # "còn mấy phút nữa là 9 giờ"
    # "còn bao lâu nữa đến 10 giờ", "từ giờ đến 10 giờ": one clock time ahead and no length
    if (not lengths and not bare and len(ahead) == 1 and len(said) <= 1 and len(times) == len(ahead) + len(said)
            and (asked == "remaining" or ("from_now",) in atoms and len(times) == 1)):
        return _until(ahead[0], said, nextday, unit, now)
    if asked == "remaining":
        return _remaining(times, lengths, bare, nextday, now)
    return _between(times, lengths + bare, nextday, unit)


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


def _remaining(times, lengths, bare, nextday, present):
    start = [t for role, t in times if role in ("start", "from")]
    now = [t for role, t in times if role in ("now", "to")]
    plain = [t for role, t in times if role == "plain"]
    if not start and len(plain) == 1:
        start, plain = plain, []
    if plain or len(start) > 1 or len(now) > 1:
        return None
    missing = [name for name, found in (("start", start), ("duration", lengths or bare), ("now", now)) if not found]
    if bare:
        missing.append("unit")
    if missing == ["now"] and present is not None:
        return _running(start[0], lengths[0][0], present)
    if missing:
        return Result("remaining", "còn lại", missing=missing[0]) if len(missing) == 1 else None
    begin, length, at = _on_clock(start[0]), lengths[0][0], _on_clock(now[0])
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


def _between(times, lengths, nextday, unit):
    if len(times) != 2 or lengths or times[0][0] == "to" or times[1][0] != "to":
        return None
    first, second = times[0][1], times[1][1]
    begin, end = _on_clock(first), _on_clock(second)
    form = "%s -> %s" % (_clock_text(begin), _clock_text(end))
    if not nextday:
        for one, other in ((first, second), (second, first)):
            if one[2] not in ("", "sáng") and not other[2] and other[0] <= 12:
                return Result("duration", form, missing="period")
        if end < begin:
            twelve = not first[2] and not second[2] and max(first[0], second[0]) <= 12
            return Result("duration", form, missing="period" if twelve else "day")
    minutes = end - begin + (DAY if nextday else 0)
    value = Fraction(minutes, 60) if unit == "giờ" else Fraction(minutes)
    return Result("duration", form, exact(value), unit)


def _later(times, lengths, bare, nextday, now):
    if len(times) > 1 or (times and times[0][0] == "to"):
        return None
    if bare:
        return Result("time", "giờ", missing="unit") if times else None
    if not lengths:
        return None
    length, before, after = lengths[0]
    if not times:
        if before == "lasts":
            return Result("time", "+ %s phút" % exact(length), missing="start")
        # "48 phút nữa" counts from the present, which only the caller knows. Passing midnight is then no doubt.
        if after != "later" and before != "after" or length.denominator != 1:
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

def solve(text, now=None):
    """Result for a clear sum or a sum with exactly one thing missing, else None. `now` is (hour, minute)."""
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        return None
    present = None if now is None else now[0] * 60 + now[1]
    words = _trim(_words(text))
    body = _split(words)[0]
    if len(body) == 1 and _CLOCK.fullmatch(body[0]):
        return Result("clock", body[0], missing="time_or_division")
    for form in (lambda w: _clock(w, present), _convert, _percent, _scale, _change, _expression):
        try:
            result = form(words)
        except _No:
            continue
        if result:
            return result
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
}
_REFUSALS = {
    "division_by_zero": "Mình không chia cho 0 được đâu bạn.",
    "mixed_units": "Hai đơn vị này khác loại nên mình không tính chung được đâu bạn.",
}


def _amount(value):
    if value < 0:
        return "âm " + _amount(-value)
    text = spoken(value)
    return text.replace("/", " phần ")


def say(result):
    if result.refusal:
        return _REFUSALS[result.refusal]
    if result.missing:
        return _MISSING[result.missing]
    if result.kind == "time":
        return "Lúc đó là %s nhé." % result.value
    words = _show(_amount(result.value), result.unit)
    if result.kind in ("remaining", "duration") and result.unit == "phút" and result.value > 60:
        hours, minutes = divmod(result.value, 60)
        words += ", tức là %d giờ" % hours + (" %d phút" % minutes if minutes else "")
    if result.kind == "remaining":
        return "Còn %s nữa nhé." % words
    if result.kind == "duration":
        return "Là %s nhé." % words
    return "Kết quả là %s nhé." % words


def to_evidence(ledger, result):
    """Post the Result as this turn's calculation. A missing input or a refusal is posted without a value."""
    amount = result.value
    # -2 người or 3,5 người may be answered, but the ledger refuses it as a memory, so it is not kept
    keep = not (result.unit in COUNTED and amount is not None and (amount < 0 or amount.denominator != 1))
    link = ledger.ask("arithmetic", "calculation", budget_s=1.0, keep=keep)
    if result.value is not None:
        now = ledger.clock()
        evidence = Evidence(link, "calculation", "ready", result.form,
                            Value(result.value, result.unit, SUBJECT), now, now + LIFETIME_S)
    elif result.refusal:
        evidence = Evidence(link, "calculation", "failed", result.refusal)
    else:
        evidence = Evidence(link, "calculation", "unclear", "missing " + result.missing)
    return evidence if ledger.post(evidence) else None


_OPENERS = _phrases(dict.fromkeys(("thế nếu", "vậy nếu", "còn nếu", "rồi nếu", "nếu mà", "nếu", "giả sử mà",
                                   "giả sử", "giả dụ"), True))
_WHO = _phrases(dict.fromkeys(("mình", "bạn", "có"), True))
_VERBS = _phrases({"cộng thêm": 1, "thêm": 1, "cộng": 1, "bớt đi": -1, "bớt": -1, "trừ đi": -1, "trừ": -1,
                   "bỏ đi": -1, "bỏ ra": -1})
_MOVES = _phrases({"đến": 1, "tới": 1, "vào": 1, "đi về": -1, "đi ra": -1, "rời đi": -1, "ra về": -1, "về": -1,
                   "đi": -1, "ra": -1})
_TIMES = _phrases({"chia đôi": Fraction(1, 2), "nhân đôi": 2, "gấp đôi": 2, "gấp hai": 2, "gấp ba": 3, "gấp 2": 2, "gấp 3": 3, "còn lại một nửa": Fraction(1, 2),
                   "giảm một nửa": Fraction(1, 2), "còn một nửa": Fraction(1, 2), "một nửa": Fraction(1, 2)})


def _supposed(words):
    """(operator, number, noun, unit asked for) of a supposition about an earlier number, or None."""
    soft = _PARTICLES - {"đi"}  # "2 bạn đi" says who leaves, "thêm 3 người đi" is a request
    while words and words[-1] in soft:
        words = words[:-1]
    if words[-2:] == ["thế", "nào"]:
        words = words[:-2]
    elif words[-1:] == ["sao"]:
        words = words[:-1]
    body, asked, _, _ = _split(words, soft)
    opener, i = _match(body, 0, _OPENERS)
    while True:
        who, i = _match(body, i, _WHO)
        if not who:
            break
    factor, j = _match(body, i, _TIMES)
    if factor:
        j += body[j:j + 1] == ["lên"]
        return ("*", Fraction(factor), "", asked) if j == len(body) else None
    verb, j = _match(body, i, _VERBS)
    sign = verb
    amount, j = _number(body, j)
    noun, j = _noun(body, j)
    j += body[j:j + 1] == ["nữa"]
    move, k = _match(body, j, _MOVES)
    if move and (sign in (None, move)):
        j = k + (body[k:k + 1] == ["nữa"])
    if not sign:
        sign = move if opener and noun else None  # "nếu 2 bạn về"
    if not sign or j != len(body):
        return None
    if verb and not opener and words[-1] == "đi":
        return None  # "bạn bớt 5 người đi" asks someone to do it
    return ("+" if sign > 0 else "-"), amount, noun, asked


def _impossible(value, unit):
    """Why there can be no such count, or ""."""
    if value < 0 and unit and unit not in MEASURES:  # a number with no unit may go below zero
        return "count_below_zero"
    if value.denominator != 1 and unit in WHOLE:
        return "broken_count"
    return ""


def apply(ledger, base, text):
    """A follow-up about `base`, posted as a hypothesis that stands on it. None when it is not one."""
    if not isinstance(base, Evidence) or base.state != "ready" or type(base.value.amount) not in (int, Fraction):
        return None
    if len(text) > MAX_CHARS:
        return None
    try:
        found = _supposed(_trim(_words(text)))
    except _No:
        return None
    if not found:
        return None
    operator, number, noun, asked = found
    unit = base.value.unit
    if not _same_thing(noun, unit) or not _same_thing(asked, unit):
        return None
    before = Fraction(base.value.amount)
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
