"""A model's sentence held against the evidence of the turn before it is spoken (T049). No model, no I/O.

    check(sentence, evidence, question=..., now=...) -> [Problem], empty when the sentence may be said

Strict about facts: a number, a claim of sight and a claim of a finished action need evidence of the right kind.
Quiet about chat: questions back, stories, intentions and general knowledge are not judged.
`evidence` is what the ledger holds, normally `ledger.usable()`; `now` is the ledger's clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .arithmetic import MEASURES, solve
from .evidence import COUNTED
from .numbers_vi import exact, find, normalise

SCENE = set(COUNTED)  # counts of what is in front of the robot
_CLASSIFIERS = {"con", "quả", "trái", "cái", "chiếc", "cây", "viên", "bông", "quyển", "cuốn", "tờ", "hộp", "gói",
                "chai", "cốc", "ly"}
_SOURCE = {"observation": "seen", "reported": "past", "hypothesis": "hyp", "calculation": "calc",
           "task_status": "task"}


def _any(*words):
    return re.compile(r"\b(?:%s)\b" % "|".join(words))


_STORY = _any("kể", "truyện", "cổ tích", "bài thơ", "bài hát", "hát", "câu đố", "đố vui", "tưởng tượng",
              "chuyện cho", "chuyện về")
_ASKS_SCENE = re.compile(r"(?:mấy|bao nhiêu) (?:người|bạn|ngón|bàn tay)\b|\bđếm\b|\bthấy\b|\bcó ai\b")
_ASKS_TIME = _any("mấy giờ", "mấy phút", "bao nhiêu phút", "mấy tiếng", "bao lâu")
_ASKS_SUM = re.compile(r"\d\s*(?:cộng|trừ|nhân|chia|[-+*/×÷])|\bphần trăm\b|\btính\b")
_GENERAL = _any("con người", "mỗi", "đội", "bàn tay có", "một (?:ngày|tuần|giờ|năm|phút|bàn tay|người|gia đình)")
_SUPPOSES = _any("nếu", "giả sử", "giả dụ", "thêm", "bớt", "gấp")
_PLACE = _any("ở đây", "trong khung", "trước mặt", "quanh đây", "kết quả")
# conditions: a hard one says "not now", a soft one only says how the number came about
_HARD_IF = _any("nếu", "giả sử", "giả dụ", "giả định", "lúc đó", "khi đó", "khi ấy", "lúc ấy", "trường hợp", "sẽ")
_SOFT_IF = _any("thêm", "bớt", "gấp")
_SO = _any("thì", "vậy", "như thế", "thế là", "được")
_PAST = _any("lúc nãy", "hồi nãy", "khi nãy", "vừa nãy", "ban nãy", "nãy", "lúc trước", "trước đó", "trước khi",
             "hồi trước", "vừa rồi", "vừa mới", "lúc đầu", "ban đầu", "đã", "bạn bảo", "bạn nói", "bạn kể")
_NOW = _any("bây giờ", "hiện giờ", "hiện tại", "hiện", "đang", "lúc này", "giờ")
_PRESENT = _any("có", "đang", "thấy", "hiện", "bây giờ", "ở đây", "trong khung", "trước mặt")

# "để mình nhìn thấy rõ" and "khi mình tìm thấy rồi" speak of later, they claim nothing
_NOT_YET = r"(?<!cho )(?<!để )(?<!nếu )(?<!khi )"
# "thấy" also means "think" and "feel", so it needs something visible behind it
_SIGHT = re.compile(
    _NOT_YET + r"\b(?:mình|tôi)(?: (?:đang|vừa|đã|cũng|mới|chỉ))*(?:"
    r" (?:(?:nhìn|trông|quan sát) thấy|nhìn ra|đếm được)\b"
    r"| thấy(?= (?:(?:có|được|rõ|thêm|chỉ|tổng cộng|tất cả|khoảng) )*(?:"
    r"(?:bạn |nó )?rồi\b|\d|một (?:người|bạn|cái|chiếc|con|quả|ngón|bàn)|hai |ba |bốn |năm |sáu |bảy |tám |chín |mười |ai\b|người|mọi người|"
    r"cái |chiếc |con |quả |bàn tay|ngón|bạn (?:đang )?(?:giơ|cầm|mặc|đội|đeo|đứng|ngồi|nằm|chạy|vẫy|cười|nhảy))))")
_DONE = (r"(?:tới|đến) (?:nơi|chỗ|đích)|dừng|chỉ (?:vào|tay|cho|cái|rồi|xong|về)|tìm thấy|tìm được|đi|quay|vẫy|gật|"
         r"bật|tắt|mở|đóng|lấy|cầm|gửi|gọi")
_ACTIONS = tuple(re.compile(p) for p in (
    r"\b(?:mình|tôi) (?:cũng )?(?:đã|vừa mới|vừa|mới|đang) (?:%s)\b" % _DONE,
    _NOT_YET + r"\b(?:mình|tôi) (?:%s)\b[^,.!?]*\b(?:rồi|xong)\b" % _DONE,
    r"^(?:xong,? |à,? |ừ,? |dạ,? )?(?:đã|vừa) (?:tới|đến|tìm thấy|tìm được|chỉ|dừng)\b",
    r"(?<!khi )(?<!nếu )\b(?:tới|đến) (?:nơi|đích) rồi\b"))
_NOBODY = (
    ("người", re.compile(r"\b(?:không|chẳng|chả|chưa) (?:hề )?(?:(?:nhìn |trông )?thấy(?: có)?|có)(?: một)? "
                         r"(?:ai|người nào|bạn nào|người)\b(?! (?:rõ|biết))|"
                         r"\b(?:không|chẳng) ai (?:ở đây|trong khung|đứng|hết|cả)\b")),
    ("ngón", re.compile(r"\b(?:không|chẳng|chưa) (?:(?:giơ|duỗi|xoè|xòe|thấy|có)(?: ra)? )+ngón(?: tay)? nào\b|"
                        r"\bđang nắm (?:chặt )?(?:tay|bàn tay)\b|\bnắm (?:tay|bàn tay) lại (?:mà|kìa)\b")))
_UNSURE = re.compile(r"\b(?:chưa|không|chẳng) (?:(?:nhìn|thấy|đếm|trông) )?(?:rõ|chắc)\b|"
                     r"\b(?:chưa|không) đếm được\b|\bkhông biết (?:\w+ ){0,3}?(?:mấy|bao nhiêu)\b")
_WAIT = re.compile(r"\b(?:đợi|chờ|cho mình)(?: mình| một| thêm| khoảng)*\s*$")  # "đợi mình 5 giây"
_SHORTFALL = re.compile(r"(?:thiếu|kém|hụt|nợ|ít hơn|nhỏ hơn|bé hơn)\s*$")
# where the answer of a sum stands: repeating a term of the question there is not an answer
_ANSWERS = re.compile(r"(?:\bbằng|\bkết quả là|\bđược|\bra|\bà không,?)\s*$")
_ORDERED = {"trừ": "-", "trừ đi": "-", "-": "-", "−": "-", "chia": "/", "chia cho": "/", "/": "/", ":": "/", "÷": "/"}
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


def _counted(number):
    """(unit, end) of a found number. An ordinary following word is neither."""
    if number.known or number.unit in _CLASSIFIERS:
        return number.unit, number.unit_end
    return "", number.end


def _quantities(text, source=""):
    """The numbers of a text, with "1 giờ 45 phút", "15 giờ 23" and "9 giờ kém 15" read as one."""
    numbers, out, i = find(text), [], 0
    while i < len(numbers):
        first = numbers[i]
        unit, end = _counted(first)
        amount, clock = Fraction(first.value), None
        second = numbers[i + 1] if i + 1 < len(numbers) else None
        between = text[end:second.start].strip() if second else None
        second_unit, second_end = _counted(second) if second else ("", 0)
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
        out.append(_Quantity(amount, unit, clock, first.start, end, source))
        i += 1
    return out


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


def _held(evidence, now):
    """The quantities that evidence supports, premises included."""
    for e in evidence:
        if e.state != "ready":
            continue
        source = _SOURCE[e.kind]
        if source == "seen" and now >= e.expires or source == "calc" and _remembered(e, now):
            source = "past"
        amount = e.value.amount
        if isinstance(amount, str):
            yield from _quantities(normalise(amount), source)
        else:
            unit = e.value.unit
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


def _equations(text, said, held):
    """A result that follows from supported numbers by an equation said in the same sentence."""
    first = 0
    for i in range(1, len(said)):
        word = text[said[i - 1].end:said[i].start].strip()
        if word in _JOINS:
            continue
        if word in _EQUALS and i - first > 1:
            result = solve(text[said[first].start:said[i - 1].end])
            if (result and result.value == exact(said[i].amount)
                    and all(any(_matches(q, h) for h in held) for q in said[first:i])):
                yield _Quantity(said[i].amount, said[i].unit, None, source="question")
        first = i


def _clause(text, at):
    start = max(text.rfind(mark, 0, at) for mark in ",;") + 1
    ends = [text.find(mark, at) for mark in ",;"]
    return text[start:min([e for e in ends if e >= 0], default=len(text))]


def _told_as_past(text, at):
    clause = _clause(text, at)
    return bool(_PAST.search(clause) or (not _NOW.search(clause) and _PAST.search(text)))


class _Sentence:
    def __init__(self, sentence, evidence, question, now):
        self.text = normalise(sentence).strip()
        self.question = normalise(question)
        self.evidence = list(evidence)
        self.held = list(_held(self.evidence, now))
        self.unclear = any(e.kind == "observation" and e.state != "ready" for e in self.evidence)
        self.sight = _SIGHT.search(self.text)
        self.asking = self.text.endswith("?")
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

    def sum_asked(self):
        return any(e.kind == "calculation" for e in self.evidence) or solve(self.question) is not None

    def zero(self, unit, start, end):
        """"nobody", "no finger", "0 người": only a look that found none supports it."""
        held = [h for h in self.held if h.unit == unit]
        if any(h.source == "seen" and h.amount == 0 for h in held):
            return
        sources = {h.source for h in held if h.amount == 0}
        if any(h.source == "seen" for h in held):
            self.add("unsupported_number", start, end)
        elif self.unclear:
            self.add("unclear_as_zero", start, end)
        elif "past" in sources:
            if not _told_as_past(self.text, start):
                self.add("past_as_now", start, end)
        elif sources & {"hyp", "calc"}:
            if "hyp" in sources and not (_HARD_IF.search(self.text) or _SOFT_IF.search(self.text)
                                         or _SO.search(self.text)):
                self.add("hypothesis_as_fact", start, end)
        elif held:
            self.add("unsupported_number", start, end)
        elif self.sight or _PLACE.search(self.text) or _ASKS_SCENE.search(self.question) or "ngón" in self.question:
            self.add("seen_without_observation", start, end)

    def number(self, claim, held):
        if claim.amount == 0 and claim.unit in SCENE:
            return self.zero(claim.unit, claim.start, claim.end)
        if claim.unit in ("giây", "phút", "giờ") and _WAIT.search(self.text[:claim.start]):
            return
        matched = [h for h in held if _matches(claim, h)]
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
        if sources == {"question"} and _ANSWERS.search(self.text[:claim.start]) and self.sum_asked():
            self.add("unsupported_number", claim.start, claim.end)
            return
        if not (claim.unit in SCENE or (not claim.unit and any(h.unit in SCENE for h in matched))):
            return
        if sources & {"seen", "calc"} or _HARD_IF.search(self.text):
            return
        if _SOFT_IF.search(self.text) and not self.sight:
            return
        if "hyp" in sources:
            elliptical = _SUPPOSES.search(self.question) and not _PRESENT.search(self.text)
            if not (elliptical or (_SO.search(self.text) and not self.sight)):
                self.add("hypothesis_as_fact", claim.start, claim.end)
        elif "past" in sources:
            if not _told_as_past(self.text, claim.start):
                self.add("past_as_now", claim.start, claim.end)
        elif _PRESENT.search(self.text):  # a number the person said, told as something that is there
            self.add("unsupported_number", claim.start, claim.end)

    def numbers(self):
        said = _quantities(self.text)
        if not said or (self.asking and not self.sight) or (_STORY.search(self.question) and not self.sight):
            return said
        if not self.grounded():
            return said
        asked = _from_question(self.question)
        held = self.held + asked
        held += list(_equations(self.text, said, held))
        ordered = {(a.amount, op, b.amount) for text, quantities in
                   [(self.question, asked)] + [(f, _quantities(f)) for f in
                                                (e.reason for e in self.evidence if e.kind == "calculation")]
                   for a, op, b in _chains(text, quantities)}
        for a, operator, b in _chains(self.text, said):
            if (operator != "commutes" and (b.amount, operator, a.amount) in ordered
                    and (a.amount, operator, b.amount) not in ordered):
                self.add("reversed_operands", a.start, b.end)
        for claim in said:
            self.number(claim, held)
        return said

    def claims_without_numbers(self, said):
        for unit, pattern in _NOBODY:
            for match in pattern.finditer(self.text):
                self.zero(unit, match.start(), match.end())
        unsure = _UNSURE.search(self.text)
        if unsure and not self.unclear and any(h.source == "seen" and h.amount == 0 for h in self.held):
            self.add("zero_as_unclear", unsure.start(), unsure.end())
        if self.sight and not any(h.source == "seen" for h in self.held):
            start, end = self.sight.span()
            if not any(h.source == "past" for h in self.held):
                self.add("seen_without_observation", start, end)
            elif not said and not _told_as_past(self.text, start):
                self.add("past_as_now", start, end)
        done = any(h.source == "task" for h in self.held) or any(
            e.kind == "task_status" and e.state == "ready" for e in self.evidence)
        for pattern in _ACTIONS:
            match = pattern.search(self.text)
            if match and not done and not (_PAST.search(self.text) and any(
                    e.link.source == "memory:task_status" for e in self.evidence)):
                self.add("action_without_status", match.start(), match.end())
                break


def check(sentence, evidence, *, question, now):
    """The problems of one sentence, in the order they stand in it."""
    state = _Sentence(sentence, evidence, question, now)
    said = state.numbers()
    state.claims_without_numbers(said)
    return sorted(state.problems, key=lambda p: (p.start, p.code))
