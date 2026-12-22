"""Vietnamese numbers, read and written exactly. Standard library only, no floats.

    read(text)      the whole text is one number, or None
    write(value)    the words for an int or a short decimal
    find(sentence)  every number that really counts something, with its place, sign and unit

What is unclear is refused: a wrong number is worse than no number.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction

DIGIT = {"không": 0, "một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9}
NAMES = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
# The last digit changes its name with its place. "năm" is left out after "mười" and "mươi": there it is "year".
TEEN = {w: v for w, v in DIGIT.items() if w not in ("không", "năm")} | {"tư": 4, "lăm": 5, "nhăm": 5}
AFTER_TENS = TEEN | {"mốt": 1}
SHORT = {"mốt": 1, "tư": 4, "lăm": 5, "nhăm": 5}  # "hai lăm" is 25, but "hai ba" may be "two or three"
AFTER_LINH = {w: v for w, v in DIGIT.items() if v} | {"tư": 4}
MAGNITUDE = {"nghìn": 10**3, "ngàn": 10**3, "triệu": 10**6, "tỷ": 10**9, "tỉ": 10**9}

UNITS = {
    ("người",): "người", ("bạn",): "người", ("đứa",): "người", ("em",): "người", ("bé",): "người", ("em", "bé"): "người",
    ("ngón",): "ngón", ("ngón", "tay"): "ngón", ("bàn", "tay"): "bàn tay", ("vật",): "vật", ("đồ", "vật"): "vật",
    ("giây",): "giây", ("phút",): "phút", ("giờ",): "giờ", ("h",): "giờ", ("tiếng",): "giờ",
    ("tiếng", "đồng", "hồ"): "giờ", ("giờ", "đồng", "hồ"): "giờ",
    ("mét",): "mét", ("m",): "mét", ("xăng-ti-mét",): "xăng-ti-mét", ("xăng", "ti", "mét"): "xăng-ti-mét",
    ("xăng", "ti"): "xăng-ti-mét", ("cm",): "xăng-ti-mét", ("phân",): "xăng-ti-mét",
    ("ki-lô-mét",): "ki-lô-mét", ("ki", "lô", "mét"): "ki-lô-mét", ("km",): "ki-lô-mét", ("cây", "số"): "ki-lô-mét",
    ("gam",): "gam", ("g",): "gam", ("gram",): "gam",
    ("ki-lô-gam",): "ki-lô-gam", ("ki", "lô", "gam"): "ki-lô-gam", ("ki", "lô"): "ki-lô-gam", ("kí", "lô"): "ki-lô-gam",
    ("kg",): "ki-lô-gam", ("kí",): "ki-lô-gam", ("ký",): "ki-lô-gam", ("cân",): "ki-lô-gam",
    ("%",): "%", ("phần", "trăm"): "%",
}

_TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+(?:-[^\W\d_]+)*|\S")
_VN_GROUPS = re.compile(r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?")
_EN_GROUPS = re.compile(r"[1-9]\d{0,2}(?:(?:,\d{3}){2,}(?:\.\d+)?|(?:,\d{3})+\.\d+)")
_DECIMAL = re.compile(r"(\d+)([.,])(\d+)")

# Words around an ambiguous number word that decide whether it counts anything.
_OPERATORS = {"cộng", "trừ", "nhân", "chia", "+", "-", "−", "*", "/", "x", "×", "÷"}
_LINKERS = {"là", "bằng", "được", "còn", "âm", "số", "gấp"}
_AFTER_END = {"", ".", ",", "!", "?", "nhé", "nha", "nè", "đó", "đấy", "thôi", "ạ", "bạn", "nữa"}
_CLASSIFIERS = {"con", "quả", "trái", "cái", "chiếc", "cây", "chú", "cô", "lần", "điều", "ngày", "tuần", "tháng",
                "tuổi", "phần", "chục", "trăm", "mươi", "phẩy", "rưỡi", "viên", "bông", "quyển", "cuốn", "hộp",
                "chai", "cốc", "ly", "món", "đôi"}
_PRONOUN_END = {"nhé", "nha", "ạ", "ơi", "à", "nhỉ", "hả"}  # "7 bạn nhé" speaks to the listener, it counts no friends
_LABEL_BEFORE = {"thứ", "ngày", "tháng", "mùng", "mồng", "lớp"}
_YEAR_BEFORE = {"một", "mỗi", "trong", "hằng", "hàng", "cả", "đầu", "cuối", "giữa", "từ", "mấy", "nhiêu", "nhiều",
                "vài", "tết", "suốt", "hết"}
_YEAR_AFTER = {"nay", "ngoái", "sau", "tới", "trước", "mới", "học", "xưa", "tháng", "đó", "ấy", "này", "kia", "nào",
               "qua", "sinh"}
_NOT_ONE = {"chút", "lát", "lúc", "tí", "xíu", "ít", "vài", "số", "mình", "trong", "loạt", "khi", "hôm", "dạo"}
_COUNTING_BEFORE = {"có", "thấy", "còn", "thêm", "bớt", "chỉ", "được", "đếm"}
_DESCRIBING_AFTER = _AFTER_END | {"đang", "đứng", "ngồi", "trong", "ở"}


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Number:
    value: int | Fraction  # signed
    start: int             # place in the normalised sentence, sign included
    end: int               # end of the number itself
    unit: str              # a unit of UNITS, else the word that follows, else ""
    known: bool            # the unit is one of UNITS
    unit_end: int          # end of the number with its unit


def normalise(text):
    return unicodedata.normalize("NFC", text).lower()


def tokens(text):
    return [Token(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(normalise(text))]


def exact(value):
    """int when whole, Fraction otherwise."""
    value = Fraction(value)
    return value.numerator if value.denominator == 1 else value


def _word(words, i):
    return words[i] if 0 <= i < len(words) else ""


def _digits(text):
    """The value of a figure, or None when two readings are possible ("1,500")."""
    if len(text) > 18:
        return None
    if text.isdecimal():
        return Fraction(int(text))
    if _VN_GROUPS.fullmatch(text):
        return Fraction(text.replace(".", "").replace(",", "."))
    if _EN_GROUPS.fullmatch(text):
        return Fraction(text.replace(",", ""))
    match = _DECIMAL.fullmatch(text)
    if not match:
        return None
    whole, mark, tail = match.groups()
    if mark == "," and len(tail) == 3 and len(whole) <= 3 and whole != "0":
        return None
    return Fraction(whole + "." + tail)


def _tens(words, i):
    a, b = _word(words, i), _word(words, i + 1)
    if a == "mười":
        return (10 + TEEN[b], i + 2) if b in TEEN else (10, i + 1)
    head = DIGIT.get(a, 0)
    if head and b == "chục":
        return head * 10, i + 2
    if head < 2:
        return None
    if b == "mươi":
        c = _word(words, i + 2)
        return (head * 10 + AFTER_TENS[c], i + 3) if c in AFTER_TENS else (head * 10, i + 2)
    return (head * 10 + SHORT[b], i + 2) if b in SHORT else None


def _hundreds(words, i, head):
    """What follows "trăm"."""
    value, a = head * 100, _word(words, i)
    if a == "rưỡi":
        return value + 50, i + 1
    if a in ("linh", "lẻ") and _word(words, i + 1) in AFTER_LINH:
        return value + AFTER_LINH[_word(words, i + 1)], i + 2
    tens = _tens(words, i)
    if tens:
        return value + tens[0], tens[1]
    if (a in DIGIT or a in SHORT) and a != "năm":  # "trăm hai" may be 120 or 102; "trăm năm" is a hundred years
        return None, i + 1
    return value, i


def _group(words, i):
    """A number below a thousand in words."""
    a, b = _word(words, i), _word(words, i + 1)
    if a in DIGIT and b == "trăm":
        return _hundreds(words, i + 2, DIGIT[a])
    if a == "trăm":  # only with something behind it: "trăm rưỡi", "trăm hai mươi"
        found = _hundreds(words, i + 1, 1)
        return found if found[1] > i + 1 else None
    return _tens(words, i) or ((DIGIT[a], i + 1) if a in DIGIT else None)


def _part(words, i):
    a = _word(words, i)
    if not a[:1].isdecimal():
        return _group(words, i)
    value = _digits(a)
    if value is not None and _word(words, i + 1) == "trăm" and value in range(1, 10):
        return _hundreds(words, i + 2, int(value))
    return value, i + 1


def _elided(words, i, end, magnitude):
    """A tail after "nghìn" or "triệu" that may have lost a word: "triệu hai", "triệu năm trăm"."""
    a = _word(words, i)
    if a in ("linh", "lẻ") or (a == "không" and _word(words, i + 1) == "trăm"):
        return False
    if magnitude > 1000:
        return True
    if a[:1].isdecimal():
        return len(a) == 1
    return end - i == 1 or (end - i == 2 and _word(words, i + 1) in SHORT)


def _decimals(words, i, year):
    """The digits after "phẩy" as text, with the index behind them."""
    digits = ""
    while _word(words, i) == "không":
        digits, i = digits + "0", i + 1
    a = _word(words, i)
    found = (int(a), i + 1) if a.isdecimal() and len(a) <= 6 else _group(words, i)
    if not found or found[0] is None:
        return digits, i
    digits, i = digits + (a if a.isdecimal() else str(found[0])), found[1]
    while (a := _word(words, i)) in DIGIT or a == "tư":
        if year and a == "năm" and not digits.endswith("0"):
            break  # "hai phẩy năm năm" is two and a half years
        digits, i = digits + str(DIGIT.get(a, 4)), i + 1
    return digits, i


def parse_at(words, i, *, year=False):
    """The unsigned number that starts at word i: (value, next index). value is None when it is unclear.
    None: no number starts here. `year` treats a trailing "năm" in a decimal as the word for year."""
    a, b = _word(words, i), _word(words, i + 1)
    if a == "một" and b == "nửa":
        return Fraction(1, 2), i + 2
    if a == "nửa":
        return (Fraction(MAGNITUDE[b], 2), i + 2) if b in MAGNITUDE else (Fraction(1, 2), i + 1)
    if a in MAGNITUDE and b == "rưỡi":  # "nghìn rưỡi" is one and a half thousand
        return Fraction(MAGNITUDE[a] * 3, 2), i + 2
    total, last, j = Fraction(0), None, i
    while True:
        if last and _word(words, j) in ("linh", "lẻ") and _word(words, j + 1) in AFTER_LINH:
            part = AFTER_LINH[_word(words, j + 1)], j + 2
        else:
            part = _part(words, j)
        if part is None:
            break
        value, k = part
        if value is None:
            return None, k
        magnitude = MAGNITUDE.get(_word(words, k))
        if magnitude and (last is None or magnitude < last):
            if value >= 1000:
                return None, k + 1
            total, last, j = total + value * magnitude, magnitude, k + 1
            if _word(words, j) == "rưỡi":
                return total + magnitude // 2, j + 1
            continue
        if last and _elided(words, j, k, last):
            return None, k
        total, j = total + value, k
        break
    if j == i:
        return None
    if total.denominator == 1 and _word(words, j) == "phẩy":
        digits, k = _decimals(words, j + 1, year)
        if digits:
            total, j = total + Fraction(int(digits), 10 ** len(digits)), k
            if last is None and _word(words, j) in MAGNITUDE:  # "một phẩy năm triệu"
                total, j = total * MAGNITUDE[_word(words, j)], j + 1
    if _word(words, j) == "phần" and _word(words, j + 1) != "trăm":
        below = (4, j + 2) if _word(words, j + 1) == "tư" else _part(words, j + 1)
        if below and below[0]:
            return total / below[0], below[1]
    return total, j


def unit_at(words, i):
    """(unit, known, next index) for the words that follow a number."""
    for size in (3, 2, 1):
        key = tuple(words[i:i + size])
        if len(key) == size and key in UNITS:
            if key[0] in ("bạn", "em") and _word(words, i + size) in _PRONOUN_END:
                break
            return UNITS[key], True, i + size
    a = _word(words, i)
    return (a if a.isalpha() else ""), False, i


def read(text):
    """The number that `text` is, or None. The text holds nothing but the number."""
    words = [t.text for t in tokens(text)]
    sign = 1
    if words[:1] and words[0] in ("âm", "-", "−"):
        sign, words = -1, words[1:]
    found = parse_at(words, 0)
    if not found or found[0] is None or found[1] != len(words):
        return None
    return exact(sign * found[0])


def _write_group(n, leading):
    hundreds, rest = divmod(n, 100)
    tens, one = divmod(rest, 10)
    words = [NAMES[hundreds], "trăm"] if hundreds or not leading else []
    if tens == 0:
        if one:
            words += ["linh"] * bool(words) + [NAMES[one]]
    elif tens == 1:
        words += ["mười"] + ([{5: "lăm"}.get(one, NAMES[one])] if one else [])
    else:
        words += [NAMES[tens], "mươi"] + ([{1: "mốt", 4: "tư", 5: "lăm"}.get(one, NAMES[one])] if one else [])
    return words


def _write_whole(n):
    if n == 0:
        return "không"
    words = []
    for size, name in ((10**9, "tỷ"), (10**6, "triệu"), (10**3, "nghìn"), (1, "")):
        group = n // size % 1000
        if group:
            words += _write_group(group, not words) + [name] * bool(name)
        elif size == 1000 and words and n % 1000:
            words += ["không", name]  # without it "một triệu năm trăm" reads as 1 500 000
    return " ".join(words)


def write(value):
    """Words for an int or a decimal that ends, below a thousand billions."""
    value = Fraction(value)
    if value < 0:
        return "âm " + write(-value)
    if value >= 10**12:
        raise ValueError("too large")
    whole, rest = divmod(value.numerator, value.denominator)
    if not rest:
        return _write_whole(whole)
    places = next((p for p in range(1, 13) if 10**p % value.denominator == 0), None)
    if places is None:
        raise ValueError("no short decimal")
    digits = str(rest * 10**places // value.denominator).zfill(places)
    bare = digits.lstrip("0")
    zeros = ["không"] * (len(digits) - len(bare))
    tail = [_write_whole(int(bare))] if len(bare) <= 3 else [NAMES[int(d)] for d in bare]
    return " ".join([_write_whole(whole), "phẩy"] + zeros + tail)


def _counts(words, i, j):
    """Whether words i..j are used as a number here, and not as a name, a date or an ordinary word."""
    first, before, after = words[i], _word(words, i - 1), _word(words, j)
    unit, known, k = unit_at(words, j)
    if before in _LABEL_BEFORE or after == "mấy" or (after == "rưỡi" and not known):
        return False
    if after in ("đứa", "bạn") and _word(words, k) == "mình":
        return False  # "hai đứa mình" is the two of us
    if j - i != 1 or first not in DIGIT:
        return True
    if first == "không":
        return before == "số" or (before == "bằng" and after in _AFTER_END)
    if first == "năm":
        return not (before in DIGIT or before[:1].isdecimal() or before in _YEAR_BEFORE or after in _YEAR_AFTER
                    or after[:1].isdecimal())
    if first in ("ba", "chín"):  # also "father" and "cooked"
        return (known or after in _CLASSIFIERS or after in MAGNITUDE or after in _OPERATORS or before in _OPERATORS
                or (before in _LINKERS and after in _AFTER_END))
    if first == "một":  # mostly the article
        if after in _NOT_ONE:
            return False
        if known:
            if before in ("chờ", "đợi") or _word(words, i - 2) in ("chờ", "đợi"):
                return False
            return unit != "người" or before in _COUNTING_BEFORE or _word(words, k) in _DESCRIBING_AFTER
        return (after in _OPERATORS or before in _OPERATORS or after in MAGNITUDE
                or (before in _LINKERS and after in _AFTER_END))
    # "hai ba hôm" means two or three, it is neither
    return not (after in DIGIT and after != "năm") and not (before in DIGIT and before not in ("không", "năm"))


def find(sentence):
    """The numbers that count something, in the order they appear. Places refer to normalise(sentence)."""
    toks = tokens(sentence)
    words = [t.text for t in toks]
    numbers, i = [], 0
    while i < len(words):
        sign, at = 1, i
        if words[i] == "âm":
            sign, i = -1, i + 1
        elif (words[i] in ("-", "−") and _word(words, i + 1)[:1].isdecimal() and toks[i + 1].start == toks[i].end
              and not (i and (words[i - 1][:1].isdecimal() or words[i - 1] == ")"))):
            sign, i = -1, i + 1
        found = parse_at(words, i, year=True)
        if not found:
            i = at + 1
            continue
        value, j = found
        if value is None or not (sign < 0 or _counts(words, i, j)):
            i = j
            continue
        if _word(words, j) == "/" and _word(words, j + 1).isdecimal() and int(words[j + 1]):
            value, j = value / int(words[j + 1]), j + 2
        unit, known, k = unit_at(words, j)
        end = toks[j - 1].end
        if known:
            if _word(words, k) == "rưỡi":
                value, k = value + Fraction(1, 2), k + 1
            unit_end, i = toks[k - 1].end, k
        else:
            unit_end, i = (toks[j].end if unit else end), j
        numbers.append(Number(exact(sign * value), toks[at].start, end, unit, known, unit_end))
    return numbers
