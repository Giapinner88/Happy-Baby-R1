"""Whether the words that are known so far are a whole request. Used by turn_taking.py to end a pause sooner, never to let a tool run.

    said_in_full("mười tám nhân mười tám được nhiêu")  -> CLOSED: nothing is missing and nothing usually follows
    said_in_full("mười tám nhân mười tám")             -> MAY_GO_ON: complete, but "... cộng năm" may still come
    said_in_full("mười tám nhân")                      -> None: something is missing, or it cannot be told

Only the last clause counts. What is unclear is None, which costs the person half a second; a wrong CLOSED cuts them off.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from . import camera_consent, movement
from .kb002 import arithmetic, gestures, looking, router, stage2
from .kb002.numbers_vi import parse_at, tokens, unit_at

CLOSED, MAY_GO_ON = "closed", "may_go_on"
MAX_CHARS = 300  # a longer one is a story, and its end is left to the sound

HUM = re.compile(r"\W*(?:(?:ừ|ừm|ờ|ok|okay|oke|dạ|vâng|có|được|rồi)\b\W*)", re.IGNORECASE)  # may also be how a longer sentence begins
_CLAUSE = re.compile(r"[.!?;]+(?=\s|$)")
_MARKS = frozenset(".,!?;:\"'()…“”-")
# Without marks: only the words that the rules below look for. The numbers come from stage2.
_MARKED = {"nhieu": "nhiêu", "may": "mấy", "gi": "gì", "khong": "không", "dau": "đâu", "nao": "nào", "la": "là", "bang": "bằng", "di": "đi",
           "nhe": "nhé", "vay": "vậy", "the": "thế", "chua": "chưa", "tim": "tìm", "chi": "chỉ", "va": "và", "voi": "với", "cai": "cái", "hay": "hãy",
           "toi": "tới", "den": "đến", "cua": "của", "duoc": "được", "cong": "cộng", "tru": "trừ", "nhan": "nhân", "ban": "bạn", "minh": "mình",
           "muon": "muốn", "hoi": "hỏi", "co": "có", "ve": "vẽ", "vao": "vào", "ghe": "ghế", "gio": "giờ", "nguoi": "người", "roi": "rồi", "tai": "tại"}

_CALLS = frozenset("bạn robot em ơi happy".split())
_SOFT = frozenset("nhé nha nhá ạ á nhỉ hả hở hử hen nghen nè vậy thế ta chứ đấy đó luôn ha".split())
_HELP = frozenset("giúp hộ giùm dùm".split())
_ME = frozenset("mình tôi tớ em anh chị cô chú bác con cháu bạn nó tui".split())
# Something has to follow these.
_LEADS_ON = frozenset(
    "và hoặc là thì của vì nếu khi lúc cái con chiếc quả trái quyển cuốn những các như từ ở trong trên dưới bằng nhân cộng trừ chia mũ căn "
    "rất đang sẽ đã muốn cần bị hãy thêm bớt mỗi số phần bên phía chỗ bao nhưng nên do tại bởi cùng về với âm phẩy x + - − * × / ÷ = ^ √ "
    "ờ ừ ừm ờm ơ một".split())
_LEADS_ON_BARE = frozenset("hay mà cho để tới đến lại vào ra à".split())  # with "nha" or "vậy" behind them they are the end
_QUESTION = frozenset("nhiêu mấy gì nào đâu ai sao".split())
_LONG_QUESTION = frozenset("lâu giờ xa".split())  # after "bao"
_OPENS = frozenset(("tại sao", "vì sao", "làm sao", "sao", "ai", "khi nào", "lúc nào", "bao giờ", "làm thế nào", "như thế nào"))
_NOT_MEANT = frozenset("không chẳng chả chưa bất dù".split())  # "không ai ...", "bất cứ cái gì ..." ask nothing
_SUPPOSE = frozenset("nếu giả khi lúc".split())
_POINTS = frozenset("kia này ấy nay ơi".split())  # "mấy cái ghế kia" are some chairs
_ENDS_AFTER = frozenset("rồi đây kia thế vậy đấy".split())  # "đâu rồi"
_COUNTED = frozenset("cái con chiếc quả trái viên lần tuổi tiền bước màu loại món tầng phòng bạn đứa cây hộp".split())
# "Mình đi", "hãy đi", "trừ đi": here "đi" is no "please" at the end.
_GOING = _ME | frozenset("hãy muốn đang sẽ phải cần cứ đã vừa để và rồi cùng trừ bớt lấy không đừng là thì".split())
_DONE_TO = _HELP | frozenset("cho chỉ tìm lại tới đến nhìn theo với kể dẫn đưa bắt gọi chờ đợi".split())
_INTRO = re.compile(
    r"(?:(?:bạn|robot|em|happy) ơi )?(?:(?:à|ờ|ừ|ừm|thế|vậy) )*(?:"
    r"(?:cho )?(?:mình|tôi|tớ|em|con|cháu)?(?: (?:muốn|cần|xin))?(?: được)? ?hỏi(?: (?:bạn|là|này|chút|tí|xíu|nhanh|một chút|một tí|một câu|cái này|với))*"
    r"|(?:mình |tôi )?đố (?:bạn|em)(?: (?:biết|này|nhé|nha|là))*|(?:bạn )?có biết|nghe này|(?:thế )?còn|bây giờ|tiếp theo|câu tiếp theo)")


def _bare(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word.replace("đ", "d")) if not unicodedata.combining(c))


def _words(clause: str) -> list[str]:
    if clause.isascii() and re.search(r"[a-z]{2}", clause):
        clause = " ".join(_MARKED.get(word, word) for word in stage2.normalize_vi_math(clause).split())
    words = [token.text for token in tokens(clause) if token.text not in _MARKS - {"-"}]
    summed = any(word in ("cộng", "trừ", "nhân", "chia") for word in words)
    for at in range(1, len(words)):  # "bằng mái", "bao nhiu": how the end of a question is misheard
        before, bare = words[at - 1], _bare(words[at])
        if _bare(before) == "bao" and bare in ("nhieu", "nhiu", "nheu", "nhiew"):
            words[at - 1:at + 1] = ["bao", "nhiêu"]
        elif bare in ("may", "mai") and at == len(words) - 1 and (before == "bằng" or summed and before in ("ra", "là", "được", "thành")):
            words[at] = "mấy"
    return words


def _is_question(words: list[str], pointed: bool) -> str | None:
    """`words` have no particles at their end. pointed: "đó" stood there, and "cái gì đó" is some thing."""
    last, count = words[-1], len(words)
    if last in ("không", "chưa"):
        before = words[-2] if count > 1 else ""
        if before in ("mà", "thì", "là", "nhưng", "và", "cũng", "vẫn", "nhân", "cộng", "trừ", "chia"):
            return None
        if before in _ME and "có" not in words:  # "mình không | thích", but also "bạn nhớ mình không"
            return MAY_GO_ON if count > 3 else None
        return CLOSED
    asks = [at for at, word in enumerate(words) if word in _QUESTION or word in _LONG_QUESTION and at and words[at - 1] == "bao"]
    if not asks:
        return None
    at = asks[-1]
    begin = at - (words[at - 1] in ("bao", "tại", "vì", "làm", "khi", "lúc", "thế") if at else 0)
    begin -= words[begin] == "thế" and begin > 0
    if at == count - 1:
        if pointed and count > 4:
            return None
        if last in ("mấy", "nhiêu") and words[begin - 1:begin] == ["có"]:
            return None  # "trong phòng có mấy | người"
        front = " ".join(words[begin:])
        return None if front in _OPENS and not set(words[:begin]) - _CALLS - {"thế", "vậy", "à", "ờ", "còn"} else CLOSED
    rest = words[at + 1:]
    if set(rest) <= _ENDS_AFTER:
        return CLOSED
    if set(words[:at]) & _NOT_MEANT or words[0] in _SUPPOSE and words[at] not in ("nào",):
        return None
    if words[at] == "mấy" and (rest[0] not in _COUNTED and not unit_at(rest, 0)[1] or rest[-1] in _POINTS):
        return None
    if " ".join(words[begin:at + 1]) in _OPENS:
        return CLOSED if len(rest) >= 4 else MAY_GO_ON if len(rest) >= (2 if words[at] == "ai" else 3) and rest[-1] not in _ME else None
    if words[at] in ("nào", "đâu"):
        return CLOSED if len(rest) >= 2 else MAY_GO_ON
    return CLOSED


def _is_sum(clause: str, words: list[str]) -> bool:
    """A sum with everything it needs, also behind words that the calculator does not know."""
    found = arithmetic.solve(clause)
    if found is not None:
        return found.missing is None and found.kind in ("expression", "percent", "scale")
    for at in range(1, len(words) - 1):
        if words[at] in ("cộng", "trừ", "nhân", "chia", "+", "-", "x", "*", "/"):
            right = parse_at(words, at + 1 + (words[at + 1] in ("với", "cho", "đi")))
            left = any((found := parse_at(words, k)) and found[1] == at for k in range(max(0, at - 6), at))
            if left and right and right[0] is not None and right[1] == len(words):
                return True
    return False


def _is_order(clause: str) -> bool:
    if gestures.read(clause) or movement.order(clause) or camera_consent.lowers_arm(clause):
        return True
    tool = camera_consent.clear_order(clause)
    return tool is not None and bool(camera_consent._wanted_thing(camera_consent._last_wish(clause), tool) or camera_consent.thing_asked_for(clause))


@lru_cache(maxsize=64)
def moves_robot(text: str) -> bool:
    """The body may move, stop or be told yes or no by these words. In doubt True: that costs a third of a second, a cut order more."""
    clauses = [clause for clause in _CLAUSE.split(camera_consent._normalise(text)) if clause.strip(" ,…")]
    return (router.stops(text) or camera_consent.agrees(text) or camera_consent.is_withdrawal(text) or router.route(text, router.State(), "hybrid").group == "action"
            or any(_is_order(clause) or camera_consent.may_be_order(clause) or camera_consent.perhaps_to(clause)
                   or any(camera_consent.orders(clause, tool) for tool in ("approach_object", "find_and_point")) for clause in clauses))


@lru_cache(maxsize=64)  # asked for again with every 20 ms of a pause
def said_in_full(text: str) -> str | None:
    text = looking.fingers_meant(text)
    if not text or len(text) > MAX_CHARS or text.rstrip().endswith((",", "…", "...", "-")):
        return None
    if camera_consent.agrees(text):
        return None if HUM.fullmatch(text) or text.strip(" .!?").lower() == "đi" else CLOSED
    clauses = [clause.strip() for clause in _CLAUSE.split(camera_consent._normalise(text)) if clause.strip(" ,…")]
    while len(clauses) > 1 and set(_words(clauses[-1])) <= _CALLS | _SOFT:  # "Mấy giờ rồi? Bạn ơi."
        clauses.pop()
    if not clauses:
        return None
    clause = clauses[-1]
    words = _words(clause)
    if not words or _INTRO.fullmatch(" ".join(words)):
        return None
    if words[-1] not in _LEADS_ON and router.stops(clause):
        return CLOSED
    end = len(words)
    while end:  # what only softens the end, or says who is meant
        last, before = words[end - 1], words[end - 2] if end > 1 else ""
        if last in _SOFT or last == "ơi" or last in _CALLS and before in _SOFT | _QUESTION | _HELP | {"không", "chưa", "đi", "rồi", "cảm"}:
            end -= 1
        elif last in _HELP and end > 2 or last in _ME and before in _HELP and end > 3:
            end -= 1
        else:
            break
    soft, words = words[end:], words[:end]
    if not words:
        return None
    last, before = words[-1], words[-2] if len(words) > 1 else ""
    counts = last == "một" and (parse_at(words, len(words) - 2) or before in ("cộng", "trừ", "nhân", "chia", "với", "cho", "mũ"))
    if last == "với" and len(words) > 3 and before not in ("cộng", "nhân", "cùng", "chuyện", "so"):  # "cho mình xem với"
        return CLOSED if {"cho", "giúp", "chờ", "đợi", "cứu"} & set(words) and before not in ("mình", "tôi") else None
    counts = counts or last == "trái" and not parse_at(words, len(words) - 2)  # "quay trái", but "3 trái | cam"
    if last in _LEADS_ON and not counts or last in _LEADS_ON_BARE and not soft:
        return None
    if last == "đi":
        told = len(words) > 2 and before in _ME and words[-3] in _DONE_TO  # "chỉ nó đi", but not "hôm nay mình đi"
        return CLOSED if before and (told or before not in _GOING) else None
    if asked := _is_question(words, soft[:1] == ["đó"]):
        return asked
    if last != "rồi" and _is_sum(clause, words) or _is_order(clause):  # "6 cộng 7 rồi | nhân 2"
        return CLOSED if soft else MAY_GO_ON
    if last == "nó" and before and before not in ("cho", "và", "với", "của"):
        return CLOSED
    if soft and len(words) > 1 and not (len(words) == 2 and words[0] in _SUPPOSE | {"vì", "do", "như", "sau", "trong"}):
        return CLOSED
    return None
