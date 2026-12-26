"""A greeting gets a wave and kind words get a heart, without a model.

Not a list of sentences: one cue decides, and the words around it only have to be harmless. A sentence with more in it than that is
left to KB002 and the Realtime model, which know what else was said.
"""

from __future__ import annotations

import re
from unicodedata import normalize

_YOU = r"(?:bạn|robot|rô bốt|r1|em(?! (?:bé|trai|gái|họ)\b)|cậu)"
_GREETING = re.compile(
    r"\b(?:xin )?chào\b(?! (?:hỏi|hàng|giá|đón|mừng|cờ|thua|tạm biệt)\b)|^(?:hi|hey)\b|\b(?:hello|hê lô|hế lô|hé lô)\b"
    r"|\b(?:vui|mừng|hân hạnh|vinh hạnh|vinh dự|hạnh phúc)(?: \w+){0,3}? (?:gặp|làm quen|quen)\b"
    rf"|\b(?:được )?gặp (?:lại )?{_YOU}(?: \w+){{0,2}}? (?:vui|mừng)\b"
    r"|\blâu (?:quá |rồi |lắm )*(?:không|chưa) (?:được )?gặp\b")
_AFFECTION = re.compile(
    rf"\b(?:yêu|thương|quý|quí|mến|cưng|mê|thích)(?: (?:mến|quý|thương|nhất|lắm))? {_YOU}(?!\w)|\bi love you\b|\blove you\b")
_PRAISE = re.compile(r"\b(?:dễ thương|đáng yêu|dễ mến|cute|tuyệt vời|tuyệt(?= quá\b)|giỏi|thông minh|xinh(?: gái)?|đẹp(?: trai| gái)?)\b")
_ALONE = re.compile(r"(?:dễ thương|đáng yêu|cute|giỏi|tuyệt(?: vời)?) (?:quá|ghê|lắm|thế)\b")  # praise without a subject is for the robot
_NOT = frozenset("không chưa chẳng chả đâu hết kém ít bớt đừng hông hổng khỏi".split())
_ROBOT = frozenset(("robot", "bốt", "r1"))
_NAMED = _ROBOT | {"bạn", "em", "cậu"}
# "bạn gái", "em bé", "bạn của mình", "bạn ấy": the word behind says that somebody else is meant, and so does one before, "các bạn", "cô bạn".
_OTHER_BEHIND = frozenset("gái trai bè bé học thân nhỏ họ của mình tôi tớ tui em anh chị ấy ý kia đó nọ nào cùng bên khác".split())
_PERSON = frozenset("con cháu cô chú anh chị ông bà bác bé cậu dì mẹ ba bố các mấy mọi người nhà của tôi mình tớ tui".split())
# What may stand around the cue. Any other word means that the sentence says more.
_HARMLESS = frozenset(
    "bạn robot rô bốt r1 em cậu mình tôi tớ tui con cháu chúng ta bọn anh chị cô chú bác ông bà bé các mọi người cả nhà ơi ạ à ừ ừm ừa ồ ờ ơ ô ê dạ alo a lô "
    "nha nhé nhe nè này nghe nhỉ hề hè đi với luôn thật thiệt rất quá lắm ghê nhiều cực kỳ siêu vô cùng là được dc hôm nay buổi sáng trưa chiều tối "
    "cảm ơn cám và cũng thì mà lại thấy xin chào hello hi gặp làm quen vui mừng nhất trên đời thế trông đấy đó".split())
_ABOUT_WORDS = re.compile(r"\b(?:tiếng|nghĩa|dịch|từ|câu|lời|bài|viết|đọc|dạy|bảo|dặn|kể|nói|hỏi|đừng|ví dụ|nếu)\b")  # the greeting is only quoted


def read(text: str) -> tuple[str, bool] | None:
    """(gesture_id, whether nothing else was said), or None."""
    said = " ".join(re.sub(r"[^\w ]+", " ", normalize("NFC", text or "").lower()).split())
    if not said or len(said.split()) > 20:
        return None
    greeting, kind = _GREETING.search(said), _AFFECTION.search(said)
    kind = [kind] if kind else _praise(said)
    if kind and _only(said, *kind, greeting):
        return "heart", True
    if greeting and not _ABOUT_WORDS.search(said):
        if _only(said, greeting):
            return "wave", True
        if set(said[:greeting.start()].split()) <= _HARMLESS:   # "Chào bạn, hôm nay có gì chơi?"
            return "wave", False
    return None


_SEVERAL = re.compile(r"\b(?:chúng|tụi|bọn|các|cả nhà|cả lớp|mọi người)\b")
_CHILD = re.compile(r"\b(?:con|cháu|bé)\b")


def greets(text: str) -> str:
    """Who greets: a group of sayings.GREETING."""
    said = normalize("NFC", text or "").lower()
    return "several" if _SEVERAL.search(said) else "child" if _CHILD.search(said) else "hello"


def _robot_meant(words: list[str]) -> bool | None:
    """Who the last person in these words is: the robot, somebody else, or None for nobody."""
    if "ơi" in words:
        words = words[len(words) - words[::-1].index("ơi"):]
    at = next((i for i in range(len(words) - 1, -1, -1) if words[i] in _NAMED), None)
    if at is None:
        return False if _PERSON & set(words) else None
    before, behind = words[at - 1] if at else "", words[at + 1] if at + 1 < len(words) else ""
    if words[at] in _ROBOT:     # "chú robot", "robot của mình", but not "robot kia" or "bạn của robot"
        return before != "của" and behind not in ("kia", "ấy", "đó", "nọ", "khác")
    return before not in _PERSON and behind not in _OTHER_BEHIND


def _praise(said: str) -> list[tuple[str]]:
    """What the praise for the robot takes up of these words. Empty when somebody else is praised or something negates it."""
    cues, start = [], 0
    for found in _PRAISE.finditer(said):
        before, behind = said[start:found.start()].split(), said[found.end():].split()
        meant = _robot_meant(before)
        if _NOT & set(before) or meant is False:
            return []
        if meant:
            at = max(i for i, word in enumerate(before) if word in _NAMED)
            if len(before) - at > 4:
                return []
            cues.append((" ".join((*before[at:], found[0])),))
        elif cues or _ALONE.match(said, found.start()):
            if _robot_meant(behind[:behind.index("ơi")] if "ơi" in behind else behind) is False:
                return []
            cues.append((found[0],))
        else:
            return []
        start = found.end()
    return cues


def _only(said: str, *cues) -> bool:
    for cue in cues:
        if cue:
            said = said.replace(cue[0], " ", 1)
    return set(said.split()) <= _HARMLESS
