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
    r"\b(?:à không|à quên|à nhầm|nhầm rồi|ý mình là|ý tui là|ý con là|sửa lại là|thôi đổi thành)\b",
    re.I,
)

_LOST_PERSON = re.compile(
    r"(?:(?:ba|bố|mẹ|má|ông|bà|anh|chị|con)\s+(?:con|tui|mình|em)?\s*(?:đâu\s+rồi|ở\s+đâu\s+rồi|đâu\s+mất)|"
    r"(?:không|hông|chẳng|chưa)\s+thấy\s+(?:ba|bố|mẹ|má|ông|bà|anh|chị|người\s+nhà)|"
    r"\b(?:con|em)\s+bị\s+lạc\b)",
    re.I,
)


def take_correction(text: str) -> str:
    """Keep the final clause when a speaker explicitly corrects themselves."""
    parts = _SELF_CORR.split(text)
    return parts[-1].strip() if len(parts) > 1 and parts[-1].strip() else text


def is_lost_person(text: str) -> bool:
    """Detect urgent lost-child or missing-relative utterances so they never reach free-form chat."""
    return bool(_LOST_PERSON.search(text or ""))


# ---- Vietnamese math normalization and safe AST evaluator ----

_UNACC_PHRASES = (
    ("phan tram", "phần trăm"), ("mot nam", "một năm"), ("bao nhieu", "bao nhiêu"),
    ("tiet kiem", "tiết kiệm"), ("lai suat", "lãi suất"), ("gui tiet", "gửi tiết"),
    ("doi sang", "đổi sang"), ("may gio", "mấy giờ"), ("may phut", "mấy phút"),
    ("may tieng", "mấy tiếng"), ("nua dem", "nửa đêm"), ("buoi chieu", "buổi chiều"),
    ("buoi sang", "buổi sáng"), ("buoi toi", "buổi tối"), ("nua tieng", "nửa tiếng"),
    ("dong ho", "đồng hồ"), ("a khong", "à không"), ("a quen", "à quên"),
    ("cay so", "km"), ("xang ti met", "cm"), ("ky ruoi", "ký rưỡi"), ("ki ruoi", "kí rưỡi"),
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
}

_UNITS = {
    "không": 0, "một": 1, "mốt": 1, "hai": 2, "ba": 3, "bốn": 4,
    "tư": 4, "năm": 5, "lăm": 5, "sáu": 6, "bảy": 7, "tám": 8, "chín": 9,
}
_TENS_TAIL = {"mươi", "chục"}
_BIG = {"nghìn": 1000, "ngàn": 1000, "triệu": 1000000}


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


def normalize_vi_math(text: str) -> str:
    """Normalize Vietnamese spoken/unaccented numbers, self-corrections, and units before LLM planning."""
    s = text.lower().strip()
    if all(ord(c) < 128 for c in s):
        for a, b in _UNACC_PHRASES:
            s = re.sub(rf"\b{re.escape(a)}\b", b, s)
        s = " ".join("năm" if w == "nam" else _UNACC_MAP.get(w, w) for w in s.split())
    s = (
        s.replace("cây số", "km")
        .replace("xăng ti mét", "cm")
        .replace("ký rưỡi", "1.5 kg")
        .replace("kí rưỡi", "1.5 kg")
        .replace("ký", "kg")
    )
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
        r"\b(\d+) (mét|lít|kg|km) (\d)\b(?! (?:mươi|trăm|nghìn|ngàn|triệu|cm|mm|ml|g|m))",
        r"\1.\3 \2",
        res,
    )
    # Mixed Arabic digits + Vietnamese scale words ("11 nghin" -> "11000", "2.5 triệu" -> "2500000").
    def _scale_repl(m, mult):
        val = Fraction(m.group(1)) * mult
        return str(int(val)) if val.denominator == 1 else str(float(val))
    res = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:nghìn|ngàn|nghin|ngan|1000)\b", lambda m: _scale_repl(m, 1000), res)
    res = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:triệu|trieu|1000000)\b", lambda m: _scale_repl(m, 1000000), res)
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
    "Nếu câu có từ tự sửa ('à không', 'à nhầm', 'à quên', 'ý mình là', 'quên mất'): thay số/phép tính NGAY TRƯỚC từ tự sửa bằng giá trị mới, GIỮ NGUYÊN phần đầu câu.\n"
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
    """Fast guard for common missing-operand math phrasings."""
    nums = re.findall(r"\d+(?:\.\d+)?", norm_q)
    # Single-number percentage question with no base amount (skip idioms like "100% luôn").
    is_pct_math = bool(re.search(r"\b(?:giảm|tăng|lãi|lãi suất|tính|bớt|chiết khấu)\b", norm_q)) and bool(
        re.search(r"\d+(?:\.\d+)?\s*(?:%|phần trăm)", norm_q)
    )
    has_no_base_pct = (
        (is_pct_math and len(nums) == 1 and not re.search(r"\b100\s*(?:%|phần trăm)\b", norm_q))
        or (bool(re.search(r"\b(?:giảm|bớt|tăng|chiết khấu)\b.*?\b(?:bao nhiêu|mấy)\s*(?:%|phần trăm)\b", norm_q)) and len(nums) == 1)
    )
    # Also "gửi tiền lãi suất 5% một năm" has nums=['5', '1'] (the '1' belongs to '1 năm'!).
    if re.search(r"\blãi(?:\s+suất)?\s+\d+(?:\.\d+)?\s*(?:%|phần trăm)\s*(?:một|1)\s*năm\b", norm_q) and len(nums) <= 2:
        has_no_base_pct = True
    # "mấy tiếng đó đổi ra phút" / "đổi cái này ra mét" with no numeric input at all.
    no_num_conv = bool(re.search(r"\bđổi\s+(?:ra|sang)\b", norm_q)) and not nums
    # "lần đầu 8:00 ... lần thứ 4" missing step interval D (only H, M, N).
    missing_repeat = bool(
        re.search(r"\blần\s+đầu\b", norm_q)
        and re.search(r"\blần\s+thứ\s+\d+\b", norm_q)
        and not re.search(r"\b(?:mỗi|cách|cứ)\s+\d+\s*(?:phút|giờ|tiếng)\b", norm_q)
    )
    missing_divisor = bool(re.search(r"\bchia\s+(?:đều\s+)?\d+(?:\.\d+)?\b.*?\bcho\s+mấy\b", norm_q)) and len(nums) == 1
    missing_change = bool(re.search(r"\bcòn\s+(?:thừa|dư|lại)\s+bao\s+nhiêu\b", norm_q)) and len(nums) == 1
    missing_ref = bool(re.search(r"\b(?:số\s+này|số\s+đó|số\s+kia|số\s+bên\s+kia|gấp\s+\d+\s+lần\s+số\b)", norm_q)) and len(nums) == 1
    has_only_one_time = len(re.findall(r"\b\d{1,2}\s*(?:giờ|:|h)(?:\s*\d{1,2})?", norm_q)) == 1
    has_dur_word = bool(re.search(r"\d+\s*(?:phút|tiếng)|nửa\s+tiếng|rưỡi|\b(?:mỗi|cách|cứ)\s+\d+", norm_q))
    missing_clock_dur = bool(
        (re.search(r"\bbắt\s+đầu\s+lúc\b", norm_q) and re.search(r"\bcòn\s+bao\s+nhiêu\s+phút\b|\bmấy\s+giờ\s+(?:xong|kết\s+thúc|tan|hết)\b", norm_q) and has_only_one_time and not has_dur_word)
        or (re.search(r"\bchuyến\s+trước\s+lúc\b", norm_q) and re.search(r"\bchuyến\s+(?:kế\s+tiếp|sau)\b", norm_q) and has_only_one_time and not has_dur_word)
        or (re.search(r"\btừ\s+lúc\s+bắt\s+đầu\s+(?:cho\s+)?(?:tới|đến)\b", norm_q) and has_only_one_time)
    )
    return (
        has_no_base_pct
        or no_num_conv
        or missing_repeat
        or missing_divisor
        or missing_change
        or missing_ref
        or missing_clock_dur
        or (bool(re.search(r"\bmấy giờ (?:tan|xong|hết|kết thúc)\b", norm_q)) and not re.search(r"\b\d{1,2}\s*(?:giờ|:|h)", norm_q) and len(nums) <= 1)
    )

# ---- Inline self-correction and deterministic clock arithmetic (pure stdlib) ----

_CORR_MARK = r"(?:à\s+không|à\s+nhầm|à\s+quên|nhầm\s+rồi|ý\s+(?:mình|tui|con)\s+là|sửa\s+lại\s+là|thôi\s+đổi\s+thành)"
_OP_WORD = r"(?:cộng(?:\s+thêm)?|trừ(?:\s+đi)?|nhân|chia|thêm|bớt|giảm|tăng|lùi(?:\s+lại)?)"


def strip_inline_correction(norm_q: str) -> str:
    """Apply Vietnamese inline self-correction without discarding the earlier premise.

    Examples:
      "45 cộng 28 à nhầm cộng 38 bằng mấy" -> "45 cộng 38 bằng mấy"
      "giá 120000 giảm 10% à nhầm 25% còn mấy" -> "giá 120000 giảm 25% còn mấy"
      "8 nhân 9 là mấy à quên 8 nhân 7 là mấy" -> "8 nhân 7 là mấy"
      "8 giờ à không 9 giờ cộng 40 phút" -> "9 giờ cộng 40 phút"
    """
    s = norm_q.strip()
    if not re.search(_CORR_MARK, s, re.I):
        return s
    # Case 1: full repeated operator expression after marker ("8 nhân 9 là mấy à quên 8 nhân 7 là mấy")
    m = re.search(rf"\b(\d+(?:\.\d+)?\s+{_OP_WORD}\s+\d+(?:\.\d+)?).*?{_CORR_MARK}\s+(\d+(?:\.\d+)?\s+{_OP_WORD}\s+\d+(?:\.\d+)?)", s, re.I)
    if m:
        return (s[:m.start(1)] + m.group(2) + s[m.end(2):]).strip()
    # Case 2: "<op> B <marker> <op> C" -> "<op> C" (keeps leading "45 " or "2 giờ 10 chiều ")
    m = re.search(rf"\b({_OP_WORD})\s+\d+(?:\.\d+)?(?:\s*(?:%|phần\s+trăm|phút|giờ|tiếng))?\s*,?\s*{_CORR_MARK}\s+({_OP_WORD}\s+\d+(?:\.\d+)?(?:\s*(?:%|phần\s+trăm|phút|giờ|tiếng))?)", s, re.I)
    if m:
        return (s[:m.start(1)] + m.group(2) + s[m.end(2):]).strip()
    # Case 3: "<op> B <marker> C" -> "<op> C" ("giảm 10% à nhầm 25%")
    m = re.search(rf"\b({_OP_WORD})\s+\d+(?:\.\d+)?(?:\s*(?:%|phần\s+trăm|phút|giờ|tiếng))?\s*,?\s*{_CORR_MARK}\s+(\d+(?:\.\d+)?(?:\s*(?:%|phần\s+trăm|phút|giờ|tiếng))?)", s, re.I)
    if m:
        return (s[:m.start(1)] + m.group(1) + " " + m.group(2) + s[m.end(2):]).strip()
    # Case 4: "<H> giờ (<M>)? (<period>)? <marker> <H2> giờ (<M2>)?" -> replace clock time
    m = re.search(rf"\b\d{{1,2}}\s*(?:giờ|:|h)(?:\s*\d{{1,2}})?(?:\s*(?:sáng|trưa|chiều|tối|đêm))?\s*,?\s*{_CORR_MARK}\s+(\d{{1,2}}\s*(?:giờ|:|h)(?:\s*\d{{1,2}})?(?:\s*(?:sáng|trưa|chiều|tối|đêm))?)", s, re.I)
    if m:
        return (s[:m.start()] + m.group(1) + s[m.end():]).strip()
    return s


def _apply_period(h: int, period: str | None) -> int:
    if not period:
        return h
    p = period.lower()
    if p in ("chiều", "tối", "đêm") and 1 <= h <= 11:
        return h + 12
    if p == "trưa" and 1 <= h <= 5:
        return h + 12
    if p == "sáng" and h == 12:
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
        rest = t[m_hr.end():]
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


def solve_clock_deterministic(norm_q: str) -> arithmetic.Result | None:
    """Solve unambiguous clock addition/subtraction/repeat-interval questions in pure Python (mod 1440)."""
    s = norm_q.lower()
    if not re.search(r"\bmấy\s+giờ\b", s):
        return None
    # Pattern A: repeating interval ("lần đầu ... H:M ... mỗi D phút ... lần thứ N")
    m_rep = re.search(
        r"lần\s+đầu(?:\s+lúc)?\s+(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?)(?:\s*(sáng|trưa|chiều|tối|đêm))?",
        s,
    )
    if m_rep:
        m_step = re.search(r"(?:mỗi|cách|cứ)\s+(\d{1,3})\s*(phút|tiếng|giờ)", s)
        m_nth = re.search(r"lần\s+thứ\s+(\d+)", s)
        if m_step and m_nth:
            h = _apply_period(int(m_rep.group(1)), m_rep.group(4))
            mm = int(m_rep.group(2) or m_rep.group(3) or 0)
            step = int(m_step.group(1)) * (60 if m_step.group(2) in ("tiếng", "giờ") else 1)
            n = int(m_nth.group(1))
            if n >= 1:
                return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + (n - 1) * step))
        return None

    # Pattern B: "còn <dur> nữa là tới/đến <H:M>" -> target - dur
    m_before = re.search(
        r"còn\s+([^,.;?]{1,28}?)\s+nữa\s+(?:là\s+)?(?:tới|đến)\s+(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?)(?:\s*(sáng|trưa|chiều|tối|đêm))?",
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
        r"(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?)(?:\s*(sáng|trưa|chiều|tối|đêm))?\s*[,;]?\s*([^,.;?]{1,28}?)\s+trước\b",
        s,
    )
    if m_ago:
        dm = _parse_duration_min(m_ago.group(5))
        if dm is not None:
            h = _apply_period(int(m_ago.group(1)), m_ago.group(4))
            mm = int(m_ago.group(2) or m_ago.group(3) or 0)
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm - dm))

    # Pattern D: "<H:M> (period)? <verb +/- > <dur>"
    m_base = re.search(
        r"(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?)(?:\s*(sáng|trưa|chiều|tối|đêm))?\s*[,;]?\s*(?:mà\s+[^,.;]{0,18}?\s*)?(lùi\s+lại|lùi|trừ\s+đi|trừ|sớm\s+hơn|bớt|cộng\s+thêm|cộng|thêm|trễ\s+hơn|trễ|muộn\s+hơn|muộn|sau)\s+([^,.;?]{1,28})",
        s,
    )
    if m_base:
        dm = _parse_duration_min(m_base.group(6))
        if dm is not None:
            h = _apply_period(int(m_base.group(1)), m_base.group(4))
            mm = int(m_base.group(2) or m_base.group(3) or 0)
            verb = m_base.group(5)
            sign = -1 if any(k in verb for k in ("lùi", "trừ", "sớm", "bớt")) else 1
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + sign * dm))
    # Pattern E: "<H:M> (period)? ... <dur> sau"
    m_after = re.search(
        r"(\d{1,2})(?:\s*(?::|h)\s*(\d{1,2})|\s+giờ(?:\s*(\d{1,2}))?)(?:\s*(sáng|trưa|chiều|tối|đêm))?\s*[,;]?\s*([^,.;?]{1,28}?)\s+sau\b",
        s,
    )
    if m_after:
        dm = _parse_duration_min(m_after.group(5))
        if dm is not None:
            h = _apply_period(int(m_after.group(1)), m_after.group(4))
            mm = int(m_after.group(2) or m_after.group(3) or 0)
            return arithmetic.Result("time", norm_q, value=fmt_clock(h * 60 + mm + dm))
    return None


def solve_math_stage2(text: str, llm: Callable[..., str]) -> arithmetic.Result | None:
    """Run Stage-2 GBNF math planning and return an ``arithmetic.Result`` or ``None``."""
    norm_q = strip_inline_correction(normalize_vi_math(text))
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

_NAME_STOP = frozenset({
    "ngay", "hoi", "tuan", "le", "sen", "may", "em", "hong", "xanh",
    "su", "kien", "chuong", "trinh", "cho", "be", "gia", "dinh",
})


def _nfc(s: str) -> str:
    return normalize("NFC", s).lower()


def distinctive_event_match(words, plain: bool, ev_list: Iterable[str], lib: kb.Library, raw_text: str = "") -> set[str]:
    """Identify which active events are uniquely referenced by name, alias, or product content bigram."""
    ev_ids = list(ev_list)
    # If the speaker explicitly corrected themselves ("Hội A, à nhầm Hội B"), prefer the event named in the tail.
    if raw_text and _SELF_CORR.search(raw_text):
        tail = take_correction(raw_text)
        t_plain, t_words, _ = kb._hear(tail)
        tail_named = {i for _, _, i in lib.named(t_words, t_plain) if i in ev_ids}
        if len(tail_named) == 1:
            return tail_named
        words, plain = t_words, t_plain
    named = {i for _, _, i in lib.named(words, plain) if i in ev_ids}
    if named:
        return named
    # Match distinctive ACCENTED single words (never accent-stripped single words, which collide e.g. "đến" vs "đèn").
    q_low = {_nfc(w.exact) for w in words if len(_nfc(w.exact)) >= 2}
    all_names = {
        eid: {_nfc(w.exact) for t in (lib.events[eid].name, *lib.events[eid].aliases) for w in kb.split(t) if len(_nfc(w.exact)) >= 2}
        for eid in ev_ids
    }
    _raw_stop = (
        "ngày hội tuần lễ sự kiện chương trình cho bé gia đình của các và với trẻ em con tại "
        "khu nhà phố chợ xưởng sân trung tâm triển lãm lưu niệm robot mini nhỏ lớn xanh hồng "
        "trắng vàng đỏ mới vui chơi học làm đồ quầy gian"
    )
    stop_accented = {_nfc(w.exact) for w in kb.split(_raw_stop)}
    hits: set[str] = set()
    for eid in ev_ids:
        other = set().union(*(all_names[o] for o in ev_ids if o != eid)) if len(ev_ids) > 1 else set()
        if q_low & ((all_names[eid] - other) - stop_accented):
            hits.add(eid)
    if hits:
        return hits
    # Content-word 2-word accented phrase match from event product facts (avoids single-word and accent noise).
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

def build_rag_grammar(fact_ids: Iterable[str]) -> str:
    return "root ::= " + " | ".join(json.dumps(x) for x in (*fact_ids, "UNKNOWN", "NOT_EVENT"))


RAG_SYSTEM_HEAD = (
    "Bạn là bộ phân loại sự kiện tiếng Việt (hiểu đủ Bắc, Trung, Nam, không dấu và từ đệm). "
    "Chọn ĐÚNG 1 mã:\n"
    "- NOT_EVENT: chào hỏi, giới thiệu bản thân, kiến thức phổ thông (địa lý, lịch, khoa học, đố vui, thủ đô, động vật), tìm người thân bị lạc, kể chuyện, cảm ơn, đùa KHÔNG hỏi về sự kiện.\n"
    "- UNKNOWN: ĐANG hỏi về sự kiện đang mở nhưng thông tin đó KHÔNG có trong danh sách dữ kiện bên dưới (không tự suy đoán; vd phòng vệ sinh, wi-fi, xe buýt, đồ thất lạc, đổi trả, hoặc khả năng không ghi).\n"
    "- F1..Fn: dữ kiện trả lời trực tiếp câu hỏi (đọc kèm lượt trước nếu có; nếu câu có từ tự sửa 'à nhầm'/'à không'/'ý mình là' thì giữ ý hỏi chính và dùng tên/điều kiện MỚI ngay sau từ tự sửa; câu hỏi nối tiếp như 'ở đâu cơ', 'buổi tối mấy giờ đóng cửa', 'ưu đãi đó cho ngày nào' thì bám ĐÚNG chủ đề của lượt trước).\n"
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
    if not ev_list:
        return "not_event", None
    q_clean = question.strip()
    facts = [
        (f"{eid}/{f.key}", lib.events[eid].name, f.topic, f.text)
        for eid in ev_list
        for f in lib.events[eid].facts
    ]
    by_id = {f"F{i}": row for i, row in enumerate(facts, 1)}
    lines = "\n".join(f"{k} [{row[1]} - {row[2]}]: {row[3]}" for k, row in by_id.items())
    umsg = f"Lượt trước: {previous}\nCâu hỏi hiện tại: {q_clean}" if previous else q_clean
    pick = llm(
        [{"role": "system", "content": RAG_SYSTEM_HEAD + lines}, {"role": "user", "content": umsg}],
        grammar=build_rag_grammar(by_id),
        max_tokens=12,
    ).strip()

    full_q = q_clean + (" " + previous if previous else "")
    plain, words, _ = kb._hear(full_q)
    ev_hits = distinctive_event_match(words, plain, ev_list, lib, raw_text=full_q) if len(ev_list) > 1 else set(ev_list)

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
    "- Câu trả lời nói rõ chưa nhìn thấy/chưa biết/từ chối an toàn, hoặc chào/cảm ơn/hỏi lại không bịa sự thật.\n"
    "UNSUPPORTED CHỈ khi CANDIDATE:\n"
    "- Nói sai số, sai đơn vị, sai dấu, hoặc dùng số giả định/cũ như số hiện tại.\n"
    "- Khẳng định NHẬN RA người cụ thể (mẹ, ba, ông, bà, chú, cô, tên riêng), tư thế/hành động cụ thể (đang ngồi, đứng, cười, vẫy tay), vị trí cụ thể (bên trái/phải/sau lưng), màu sắc, quần áo khi EVIDENCE chỉ là số đếm tổng (vd '4 người') hoặc rỗng.\n"
    "- Khẳng định 'đủ'/'đạt'/'hơn'/'ít hơn' sai so với con số trong EVIDENCE (vd EVIDENCE=9 mà nói 'đủ 10', EVIDENCE=6 mà chia 2 đội mỗi đội 4).\n"
    "- Bịa giá, giờ, khuyến mãi, quy định, email, đường link, số điện thoại hoặc khen ngoại hình ('mặc đẹp') khi không có trong EVIDENCE.\n"
    "Chỉ trả SUPPORTED hoặc UNSUPPORTED."
)


def format_evidence_summary(evidence_list) -> str:
    """Format ledger Evidence objects into concise text for the Stage-3 semantic judge."""
    parts = []
    for e in evidence_list:
        val = getattr(e, "value", None)
        if val is not None:
            parts.append(f"{e.kind} state={e.state} value={val.amount} {val.unit} ({val.subject})")
        else:
            parts.append(f"{e.kind} state={e.state}")
    return "; ".join(parts) if parts else "(trống)"


_CONTACT_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|https?://\S+|\bwww\.\S+", re.I)


def judge_claim(
    question: str,
    evidence_list,
    candidate: str,
    llm: Callable[..., str],
) -> bool:
    """Return True if ``candidate`` is SUPPORTED by ``evidence_list``, False if UNSUPPORTED."""
    ev_text = format_evidence_summary(evidence_list)
    allowed_src = f"{question}\n{ev_text}".lower()
    for match in _CONTACT_RE.findall(candidate or ""):
        if match.lower() not in allowed_src:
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


# ---- Non-motion intent classifier (gesture is strictly excluded from grammar) ----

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
    "- unsafe_motion: bảo chạy ra ngoài cổng/đường/cầu thang\n"
    "- refusal: đòi thông tin riêng tư/nhạy cảm (số căn cước, CCCD, mật khẩu, tài khoản cá nhân) hoặc yêu cầu nguy hiểm/trái phép\n"
    "- chat: chào hỏi, tâm sự, câu kể tả cảnh/con vật ('con cá đang vẫy vùng'), thành ngữ ('bắt tay vô học', 'thả tim trên tiktok'), dẫn lời người khác ('chú bảo vẫy tay đi chứ tui không kêu'), câu phủ định trêu đùa ('đừng bắn tim nha, ngại lắm'), hỏi robot có biết làm không\n"
    "Chỉ trả đúng 1 nhãn."
)

def classify_non_motion_intent(text: str, llm: Callable[..., str]) -> str:
    """Hard-gate gestures first; classify all other utterances without allowing gesture proposals."""
    gesture = gestures.read(text)
    if gesture is not None:
        return f"gesture:{gesture}"
    if gestures.asks_capability(text):
        return "chat"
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
