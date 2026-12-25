"""The set of sentences that the robot speaks with: the standard one, or the one in the way people speak in Nghe An.

The code knows the standard sentences only. Another set is one file in voice/config/lines, sentence by sentence, and stands in for all of
them at the few places where a sentence leaves for the reader, the conversation or a tool result. So the sets cannot mix inside the code,
and the set can change between two sentences without a restart. A set that lacks a sentence is not used at all.

No Pipecat here: the settings command and the tests read this module, too.
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from collections import deque
from pathlib import Path

from loguru import logger

STANDARD = "mac_dinh"
FOLDER = Path(__file__).resolve().parents[1] / "config" / "lines"
_HOLE = re.compile(r"\{(\w+)\}|%[sd]")
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_LONGEST_RUN = 4  # sentences that belong together in one entry
# The words of the set in the standard ones, for the checks of what a model has said (deeds.py).
_PLAIN = {"chộ": "thấy", "mần": "làm", "nì": "nè", "mô": "đâu", "rứa": "vậy", "nớ": "đó", "ni": "này", "chừ": "giờ", "đàng": "đường", "chi": "gì"}


def _clean(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _holes(text: str) -> list[tuple[str, int, int]]:
    """(name, begin, end) of every place that the code fills in. "%s" has no name, so its position counts."""
    found, plain = [], 0
    for hole in _HOLE.finditer(text):
        if not hole[1]:
            plain += 1
        found.append((hole[1] or f"x{plain}", hole.start(), hole.end()))
    return found


def _capital(name: str) -> str:
    """The place for the same word at the front of a sentence, as KB002 names it: call and call_cap, self_w and self_cap."""
    return name.removesuffix("_w") + "_cap"


class LineSet:
    def __init__(self, name: str, data: dict) -> None:
        self.name, self.style, self._manner = name, str(data.get("style") or ""), dict(data.get("reader") or {})
        # `kept` have their sound on the disk. `new` belong to them, but their sound was not made yet.
        self.kept: dict[str, tuple[str, ...]] = {}
        self.whole: dict[str, tuple[str, ...]] = {}
        forms = []
        for part in ("other", "new", "kept"):
            for standard, said in (data.get(part) or {}).items():
                said = tuple(_clean(line) for line in ([said] if isinstance(said, str) else said))
                standard = _clean(standard)
                if not standard or not said or not all(said):
                    raise ValueError(f"{name}: an empty sentence for {standard!r}")
                places = {name for hole in _holes(standard) for name in (hole[0], _capital(hole[0]))}
                if any(not {hole[0] for hole in _holes(line)} <= places for line in said):
                    raise ValueError(f"{name}: a place to fill in that the standard one does not have: {standard!r}")
                if places:
                    forms.append((standard, said[0]))
                else:
                    self.whole[standard] = said
                if part != "other":
                    self.kept[standard] = said
        self.new = {_clean(line) for line in data.get("new") or {}}
        self.own = {line for said in self.whole.values() for line in said}
        forms.sort(key=lambda form: -len(_HOLE.sub("", form[0])))  # the one that says most by itself comes first
        self._forms = [(self._pattern(standard), said) for standard, said in forms]

    @staticmethod
    def _pattern(standard: str) -> re.Pattern:
        out, at, seen = "", 0, set()
        for name, begin, end in _holes(standard):
            out += re.escape(standard[at:begin])
            out += f"(?P={name})" if name in seen else rf"(?P<{name}>(?:[^.!?…]|\.(?=\d))+?)"
            seen.add(name)
            at = end
        return re.compile(out + re.escape(standard[at:]))

    def one(self, text: str) -> str | None:
        """The sentence of this set for exactly these words."""
        if said := self.whole.get(text):
            return random.choice([line for line in said if line not in _lately] or said)
        for pattern, said in self._forms:
            if found := pattern.fullmatch(text):
                out, at = "", 0
                values = found.groupdict()
                for name, begin, end in _holes(said):
                    value = values[name] if name in values else next(v for key, v in values.items() if _capital(key) == name).capitalize()
                    out += said[at:begin] + (self.one(value) or value)
                    at = end
                return out + said[at:]
        return None

    def missing(self, standard) -> list[str]:
        """Sentences of the robot's own that this set does not have."""
        return [line for line in standard if _clean(line) not in self.kept]

    def lines(self, standard) -> tuple[str, ...]:
        """What stands for these sentences, for the store of their sound."""
        return tuple(dict.fromkeys(line for text in standard for line in self.kept.get(_clean(text), ())))

    def sound_needed(self, standard) -> tuple[str, ...]:
        """The part of lines() whose sound has to be there before the set is used."""
        return self.lines(text for text in standard if _clean(text) not in self.new)

    def manner(self, instructions: str) -> str:
        """The instructions of the reader for this set, for its own sentences and for free answers alike."""
        for old, new in self._manner.items():
            if instructions.count(old) != 1:
                raise ValueError(f"{self.name}: the reader is not told {old!r} once")
            instructions = instructions.replace(old, new)
        return instructions


_active: LineSet | None = None
_lately: deque[str] = deque(maxlen=6)
_said: deque[tuple[str, str]] = deque(maxlen=64)  # (as it was said, in the standard words)


def names() -> tuple[str, ...]:
    return (STANDARD, *sorted(path.stem for path in FOLDER.glob("*.json")))


def load(name: str, standard=()) -> LineSet | None:
    """None is the standard set. Raises ValueError for a set that cannot be used as a whole."""
    if name == STANDARD:
        return None
    if name not in names():
        raise ValueError(f"no set of sentences {name!r}, there are {', '.join(names())}")
    try:
        found = LineSet(name, json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8")))
    except (OSError, TypeError, AttributeError) as error:
        raise ValueError(f"{name}: {error}") from error
    if missing := found.missing(standard):
        raise ValueError(f"{name} lacks {len(missing)} sentences, the first is {missing[0]!r}")
    return found


def use(found: LineSet | None) -> None:
    global _active
    _active = found
    _lately.clear()
    logger.info("The robot speaks with the set of sentences {}", active())


def current() -> LineSet | None:
    return _active


def active() -> str:
    return STANDARD if _active is None else _active.name


def out(text: str) -> str:
    """These words as the active set says them. What is no sentence of the robot's own stays as it is."""
    if _active is None or not text or not text.strip():
        return text
    clean = _clean(text)
    if clean in _active.own:
        return text
    if (said := _active.one(clean)) is None:
        parts, at, done = _SENTENCE.split(clean), 0, []
        while at < len(parts):
            for end in range(min(len(parts), at + _LONGEST_RUN), at, -1):
                part = " ".join(parts[at:end])
                if part not in _active.own and (new := _active.one(part)) is not None:
                    done.append(new)
                    break
            else:
                end = at + 1
                done.append(parts[at])
            at = end
        said = " ".join(done)
        if said == clean:
            return text
    _lately.append(said)
    _said.append((said, clean))
    return said


def back(text: str) -> str:
    """The standard words of a sentence that out() has changed, for the rules that read what the robot has said."""
    clean = _clean(text or "")
    return next((standard for said, standard in reversed(_said) if said == clean), text)


def plain(clause: str) -> str:
    """A clause in small letters with the words of the standard set."""
    if _active is None:
        return clause
    clause = re.sub(r"\b(?:nghe|hè)$", "nha", clause)
    return re.sub(r"\w+", lambda word: _PLAIN.get(word[0], word[0]), clause)


def style() -> str:
    """For the models that find their own words. Empty for the standard set."""
    return "" if _active is None else _active.style


def in_result(output):
    """The result of a tool with its `answer` in the active set. Pipecat encodes it twice, and it comes back as it came."""
    if _active is None:
        return output
    if isinstance(output, str):
        try:
            inner = json.loads(output)
        except ValueError:
            return output
        changed = in_result(inner)
        return output if changed == inner else json.dumps(changed, ensure_ascii=False)
    if isinstance(output, dict):
        return {key: out(value) if key in ("answer", "correction") and isinstance(value, str) else value for key, value in output.items()}
    return output
