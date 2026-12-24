"""A greeting gets a wave and kind words get a heart, without a model.

Not a list of sentences: one cue decides, and the words around it only have to be harmless. A sentence with more in it than that is
left to KB002 and the Realtime model, which know what else was said.
"""

from __future__ import annotations

import re
from unicodedata import normalize

INSTEAD = {"wave": "Chào bạn nha, mình vui lắm!", "heart": "Mình cũng quý bạn lắm nha!"}  # when the arm cannot move now
_YOU = r"(?:bạn|robot|rô bốt|r1|em(?! (?:bé|trai|gái|họ)\b)|cậu)"
_GREETING = re.compile(
    r"\b(?:xin )?chào\b(?! (?:hỏi|hàng|giá|đón|mừng|cờ|thua|tạm biệt)\b)|^(?:hi|hey)\b|\b(?:hello|hê lô|hế lô|hé lô)\b"
    r"|\b(?:vui|mừng|hân hạnh|vinh hạnh|vinh dự|hạnh phúc)(?: \w+){0,3}? (?:gặp|làm quen|quen)\b"
    rf"|\b(?:được )?gặp (?:lại )?{_YOU}(?: \w+){{0,2}}? (?:vui|mừng)\b"
    r"|\blâu (?:quá |rồi |lắm )*(?:không|chưa) (?:được )?gặp\b")
_AFFECTION = re.compile(
    rf"\b(?:yêu|thương|quý|quí|mến|cưng|mê|thích)(?: (?:mến|quý|thương|nhất|lắm))? {_YOU}(?!\w)"
    rf"|\b{_YOU}(?: \w+){{0,3}}? (?:dễ thương|đáng yêu|dễ mến|cute|tuyệt vời|tuyệt quá|giỏi|thông minh|xinh|đẹp)\b"
    r"|\b(?:dễ thương|đáng yêu|cute|giỏi) (?:quá|ghê|lắm|thế)\b|\bi love you\b|\blove you\b")
# What may stand around the cue. Any other word means that the sentence says more.
_HARMLESS = frozenset(
    "bạn robot rô bốt r1 em cậu mình tôi tớ tui con cháu chúng ta bọn anh chị cô chú bác ông bà bé các mọi người cả nhà ơi ạ à ừ dạ alo a lô "
    "nha nhé nhe nè này đi với luôn thật thiệt rất quá lắm ghê nhiều cực kỳ siêu vô cùng là được dc hôm nay buổi sáng trưa chiều tối "
    "cảm ơn cám và cũng thì mà lại xin chào hello hi gặp làm quen vui mừng nhất trên đời thế trông đấy đó".split())
_ABOUT_WORDS = re.compile(r"\b(?:tiếng|nghĩa|dịch|từ|câu|lời|bài|viết|đọc|dạy|bảo|dặn|kể|nói|hỏi|đừng|ví dụ|nếu)\b")  # the greeting is only quoted


def read(text: str) -> tuple[str, bool] | None:
    """(gesture_id, whether nothing else was said), or None."""
    said = " ".join(re.sub(r"[^\w ]+", " ", normalize("NFC", text or "").lower()).split())
    if not said or len(said.split()) > 20:
        return None
    greeting, kind = _GREETING.search(said), _AFFECTION.search(said)
    if kind and _only(said, kind, greeting):
        return "heart", True
    if greeting and not _ABOUT_WORDS.search(said):
        if _only(said, greeting):
            return "wave", True
        if set(said[:greeting.start()].split()) <= _HARMLESS:   # "Chào bạn, hôm nay có gì chơi?"
            return "wave", False
    return None


def _only(said: str, *cues) -> bool:
    for cue in cues:
        if cue:
            said = said.replace(cue[0], " ", 1)
    return set(said.split()) <= _HARMLESS
