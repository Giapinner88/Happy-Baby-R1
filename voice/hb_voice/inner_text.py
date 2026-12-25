"""What a tool tells the model, kept apart from what the robot may say.

A tool result has "answer", a sentence that may be spoken as it is, and "guidance", which is for the model alone. On 2026-12-24 the
guidance stood in "answer" and was read out: "Chưa chắc người dùng muốn vậy. Nếu câu vừa rồi trả lời được mà không cần nhìn...".
A model may also read "guidance" aloud. Whichever model it is, its words pass InnerTextFilter before they reach the reader.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import deque

from loguru import logger

from . import lines

SAY_IT = "Nói đúng câu trong answer rồi chờ. Không thêm gì, không gọi công cụ trong lượt này."
NOT_HEARD = "Mình chưa nghe rõ, bạn nói lại giúp mình nhé."
KEEP_S = 120.0  # an instruction is read aloud right after it came, if at all
ONCE_S = 10.0   # one answer: what stands in for it is said once
RUN = 6         # so many words in a row are no accident
_FOR_MODEL = re.compile(r"\b(?:người dùng|công cụ|trong lượt này|trong answer|query)\b")
_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")  # approach_object, needs_confirmation: never a word of a person
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|“[^”]*”")

_told: deque[tuple[float, list[list[str]], str]] = deque(maxlen=8)  # (when, its sentences in words, what may be said instead)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFC", text).lower())


def result(status: str, guidance: str, answer: str | None = None) -> dict:
    """The result of a tool that did nothing. Without `answer` the model finds its own words."""
    return {"ok": False, "status": status, **({"answer": answer} if answer else {}), "guidance": guidance}


def note(output: object) -> None:
    """Every tool result passes here on its way to the model."""
    for _ in range(2):
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except ValueError:
                return
    if not isinstance(output, dict):
        return
    told = " ".join(str(output[key]) for key in ("guidance", "response_guidance") if output.get(key))
    if told:
        # What stands in quotes is a sentence to say.
        parts = [_words(part) for part in _QUOTED.sub(" . ", told).split(".")]
        _told.append((time.monotonic(), [part for part in parts if part], str(output.get("answer") or "")))


def _within(some: list[str], whole: list[str]) -> bool:
    return any(whole[at:at + len(some)] == some for at in range(len(whole) - len(some) + 1))


def leaked(text: str, *, after_one: bool = False) -> str | None:
    """The sentence to say instead when these words are an instruction, else None. `after_one`: the words before them were one."""
    words, now = _words(text), time.monotonic()
    if _NAME.search(text):
        return next((say for at, _, say in reversed(_told) if now - at <= KEEP_S and say), NOT_HEARD)
    if not words:
        return None
    for at, parts, say in reversed(_told):
        if now - at > KEEP_S:
            break
        for part in parts:
            if (_within(words, part) and (after_one or len(words) >= 4 and _FOR_MODEL.search(" ".join(words)))
                    or any(_within(words[i:i + RUN], part) for i in range(len(words) - RUN + 1))):
                return say or NOT_HEARD
    return None


class InnerTextFilter:
    """The last step before the reader. An instruction is dropped; the sentence that belongs to it is said once in its place.
    It has the methods of Pipecat's BaseTextFilter and does not import it: KB002 reads this module too and must start without Pipecat."""

    def __init__(self) -> None:
        self._said, self._at = "", float("-inf")

    async def filter(self, text: str) -> str:
        return lines.out(self._checked(text))  # a model that quotes a sentence of its instructions speaks the active set, too

    def _checked(self, text: str) -> str:
        now = time.monotonic()
        lately = now - self._at <= ONCE_S
        say = leaked(text, after_one=lately)
        if say is None:
            return "" if lately and _words(text) == _words(self._said) else text
        logger.error("An instruction for the model was not said: {!r}", text)
        if lately:
            return ""
        self._said, self._at = say, now
        return say

    async def handle_interruption(self) -> None:
        self._at = float("-inf")

    async def reset_interruption(self) -> None:
        pass

    async def update_settings(self, settings) -> None:
        pass
