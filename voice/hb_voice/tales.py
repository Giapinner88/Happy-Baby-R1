"""Jokes and short tales of voice/config/stories.json, told word for word. None comes twice before all of them were told."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from .kb002.router import normal

PATH = Path(__file__).resolve().parents[1] / "config/stories.json"
OPENERS = ("Nghe nè.", "Mình kể nhé.", "Có chuyện này hay lắm.", "")

_JOKE = re.compile(r"\b(?:(?:chuyện|truyện|câu) (?:cười|hài|tiếu lâm|vui)|chọc (?:mình|em|con|cháu|bé|tụi mình) cười)\b")
_TALE = re.compile(r"\b(?:chuyện|truyện|cổ tích)\b")
_TELL = re.compile(r"\b(?:kể|đọc|nghe|chọc|xin)\b")
_MORE = re.compile(r"^(?:(?:bạn|robot|r1|ơi) )*(?:kể )?(?:(?:cho|mình|em|bé|con|nghe|thêm|tiếp|một|câu|chuyện|truyện) )*(?:nữa|khác|thêm|tiếp)(?: (?:đi|nhé|nha|nào|bạn|ơi))*$")
# What a plain request is made of. A word that is not here is what the tale has to be about.
_PLAIN = frozenset("""kể đọc nghe chọc xin cho mình em con cháu bé tụi các bạn robot r1 ơi hãy giúp với một câu mẩu chuyện truyện cười hài tiếu lâm vui
cổ tích ngắn hay nào đó đi nhé nha nào ạ à được không muốn nữa thêm khác tiếp trẻ nhỏ thiếu nhi thật bất kỳ chúng thì giờ bây rồi về nhà tôi tớ
vậy thế này nè""".split())
_ABILITY = re.compile(r"\b(?:biết|thích|hay)\b.*\bkhông$|\b(?:đừng|thôi|khỏi)\b|\bgiờ kể\b")


class Tales:
    def __init__(self, path: Path = PATH, rng=random) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self._all = {kind: [text.strip() for text in data[kind] if text.strip()] for kind in ("jokes", "stories")}
        self._left = {kind: [] for kind in self._all}
        self._rng, self._last = rng, None

    def pick(self, question: str) -> str | None:
        """A tale for this request, or None: then the model tells one, or it is no request at all."""
        said = normal(question)
        last, self._last = self._last, None
        kind = "jokes" if _JOKE.search(said) else "stories" if _TALE.search(said) else None
        if last and _MORE.fullmatch(said):
            kind, about = kind or last, []
        elif kind is None or not _TELL.search(said) or _ABILITY.search(said):
            return None
        else:
            about = [word for word in said.split() if word not in _PLAIN]
            if about[:1] == ["về"]:
                about = about[1:]
        text = self._take(kind, about)
        if text is not None:
            self._last = kind
            text = f"{self._rng.choice(OPENERS)} {text}".strip()
        return text

    def _take(self, kind: str, about: list[str]) -> str | None:
        if not self._left[kind]:
            self._left[kind] = self._rng.sample(self._all[kind], len(self._all[kind]))
        wanted = f" {' '.join(about)} " if about else " "
        found = next((text for text in self._left[kind] if wanted in f" {normal(text)} "), None)
        if found is not None:
            self._left[kind].remove(found)
        return found
