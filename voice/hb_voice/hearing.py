"""What the server writes down, and what it may have been.

The words come from a separate transcriber, which often misses names of things: "tìm bình cứu hỏa đi" was written down as
"thì mình cứ hỏa đi" on 2026-12-24, and KB002, which sees only the text, chatted about it. Two things help:

  the transcriber gets the names of common things as keywords. They are names only, never an order, so a noise that is
  written down as one of them starts nothing;
  words that sound like an order are handed to the Realtime model, which heard the voice itself.

Sound is compared without tones, because the transcriber keeps the sounds better than the words.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from functools import lru_cache

from loguru import logger

THINGS = ("bình cứu hỏa", "bình nước", "chai nước", "cái ghế", "cái bàn", "cánh cửa", "thùng giấy", "thùng rác", "cái hộp",
          "màn hình", "máy tính", "bàn phím", "điện thoại", "ba lô", "túi xách", "cái quạt", "cái tủ", "cái kệ", "cái cốc",
          "quyển sách", "quả bóng", "gấu bông", "chân máy quay")
KEYWORDS = (*THINGS, "cánh tay")  # "thu tay lại" was written down as "thu dây lại"
MODEL = "gpt-transcribe"  # for committed turns, takes keywords; Pipecat's gpt-realtime-whisper takes none
ECHO = 3  # so many keywords and nothing else: the transcriber repeats its list, nobody said that


# ---------------------------------------------------------------------- the transcriber
class Transcriber:
    """Puts the settings into session.update and goes back to the old transcriber when the server refuses them."""

    def __init__(self) -> None:
        self.on = os.environ.get("HB_TRANSCRIBER", MODEL) == MODEL
        self._sent: str | None = None

    def fill(self, payload: dict) -> dict:
        """payload: a session.update as Pipecat would send it. Pipecat 1.5 has no field for keywords."""
        audio = (payload.get("session") or {}).get("audio") or {}
        old = (audio.get("input") or {}).get("transcription")
        if self.on and old:
            audio["input"]["transcription"] = {"model": MODEL, "languages": [old.get("language") or "vi"], "keywords": list(KEYWORDS)}
            self._sent = payload.get("event_id")
        return payload

    def read(self, message):
        """(the message as Pipecat can read it or None, whether the session has to be set up again)."""
        if not isinstance(message, (str, bytes)):
            return message, False
        text = message.decode(errors="replace") if isinstance(message, bytes) else message
        if not any(name in text for name in ('"session.', '"error"', "input_audio_transcription")):
            return message, False
        try:
            event = json.loads(text)
            kind = event["type"]
        except (ValueError, TypeError, KeyError):
            return message, False
        if kind in ("session.created", "session.updated"):
            heard = ((event.get("session") or {}).get("audio") or {}).get("input") or {}
            if isinstance(heard.get("transcription"), dict):  # Pipecat's class refuses every field it does not know
                heard["transcription"] = {k: v for k, v in heard["transcription"].items() if k in ("model", "language", "prompt")}
                return json.dumps(event), False
        elif kind == "error":
            error = event.get("error") or {}
            ours = self._sent is not None and error.get("event_id") == self._sent
            if self.on and (ours or "input.transcription" in str(error.get("param") or "")):
                return None, self._refused(error)
        elif kind.endswith("input_audio_transcription.failed"):
            if self.on:
                return message, self._refused(event.get("error") or {})
        elif kind.endswith("input_audio_transcription.completed") and only_keywords(event.get("transcript") or ""):
            logger.info("Only keywords were written down, taken as nothing said: {!r}", event["transcript"])
            return json.dumps({**event, "transcript": ""}), False
        return message, False

    def _refused(self, error: dict) -> bool:
        self.on = False
        logger.warning("{} does not work here ({}): the old transcriber writes for this session", MODEL, error.get("message"))
        return True


def only_keywords(text: str) -> bool:
    rest = " ".join(re.findall(r"\w+", unicodedata.normalize("NFC", text).lower()))
    found = 0
    for name in sorted(KEYWORDS, key=len, reverse=True):
        rest, count = re.subn(rf"\b{name}\b", " ", rest)
        found += bool(count)
    return found >= ECHO and not rest.strip()


# ---------------------------------------------------------------------- sound
_ONSETS = {"ngh": "N", "ng": "N", "nh": "J", "ch": "C", "tr": "C", "th": "T", "ph": "f", "kh": "x", "gh": "g", "gi": "z", "qu": "kw",
           "đ": "D", "d": "z", "r": "z", "c": "k", "k": "k", "q": "k", "x": "s"}
_ENDS = {"ng": "N", "nh": "J", "ch": "C", "c": "k"}
_VOWELS = frozenset("aeiou")
# Sounds that are taken for each other: one place in the mouth, or one dialect.
_CLOSE = [(0.5, group) for group in ("tTDC", "mbp", "nlJN", "kgxh", "sCT", "zv", "ao", "ei", "uo", "iu")] + [(0.75, "tDz"), (0.75, "bvf")]
_FAR = 1.5


def _syllable(word: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))
    onset = next((o for o in _ONSETS if plain.startswith(o) and len(plain) > len(o)), "")
    rest = plain[len(onset):]
    end = next((e for e in _ENDS if rest.endswith(e) and len(rest) > len(e)), "")
    return _ONSETS.get(onset, onset) + (rest[:-len(end)] + _ENDS[end] if end else rest).replace("y", "i")


@lru_cache(maxsize=512)
def sound(text: str) -> str:
    return "".join(_syllable(word) for word in re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text).lower()))


def _gap(a: str) -> float:
    return 0.5 if a in _VOWELS else 1.0


@lru_cache(maxsize=2048)
def _swap(a: str, b: str) -> float:
    return 0.0 if a == b else min([cost for cost, group in _CLOSE if a in group and b in group], default=_FAR)


def _distance(target: str, said: str, starts=None) -> float:
    """The cheapest way to hear `target` in one stretch of `said`; it may end anywhere, and begin at `starts` or anywhere."""
    row = [0.0 if starts is None or at in starts else float("inf") for at in range(len(said) + 1)]
    for a in target:
        new = [row[0] + _gap(a)]
        for at, b in enumerate(said, 1):
            new.append(min(row[at] + _gap(a), new[at - 1] + _gap(b), row[at - 1] + _swap(a, b)))
        row = new
    return min(row)


_CALLS = frozenset("ơi này bạn em robot ừ ờ ừm à dạ vâng ok thế thì vậy giờ rồi hãy xin mời giúp mình tôi hộ thử có thể".split())
_SHOW = ("tìm", "tìm cái", "tìm và chỉ vào", "tìm và chỉ vào cái", "chỉ vào", "chỉ vào cái", "kiếm", "kiếm cái")
_WALK = ("đi lại", "đi lại cái", "đi tới", "đi tới cái", "đi đến", "đi đến cái")
_DOWN = tuple(f"{verb} tay {way}" for verb in ("thu", "hạ", "cất", "rút", "buông", "bỏ") for way in ("lại", "xuống"))
SHARE = 0.2       # of the sounds of an order may differ
THING_SHARE = 0.25
DOWN_SHARE = 0.15
_STOP, STOP_SHARE = ("dừng lại", "đứng lại", "dừng", "đứng yên"), 0.2
LONGEST = 14      # words
CLEAR_NAME = 6    # sounds; a shorter name like "bàn" is found in anything: "xin chào bạn" is nearly "chỉ vào bàn"


def _starts(text: str) -> tuple[str, set[int]]:
    """The sound of the text, and where an order may begin in it: at the front or behind words like "ừ bạn hãy"."""
    said, starts = "", {0}
    calling = True
    for word in re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text).lower()):
        said += _syllable(word)
        calling = calling and word in _CALLS
        if calling:
            starts.add(len(said))
    return said, starts


def _bare(thing: str) -> str:
    return re.sub(r"^(?:cái|chiếc|con)\s+", "", " ".join(unicodedata.normalize("NFC", thing).lower().split()))


def sounds_in(thing: object, text: str) -> bool:
    """The name of this thing, more or less, is somewhere in the text."""
    name = sound(_bare(thing)) if isinstance(thing, str) else ""
    return len(name) >= CLEAR_NAME and _distance(name, sound(text)) <= THING_SHARE * len(name)


def _plain_end(name: str) -> str:
    return name[:-1] + "k" if name[-1:] in ("p", "t", "k", "C") else name  # nobody hears whether "rác" or "rap" was said


def thing_heard(words: str, named=()) -> str | None:
    """The thing that these words, and nothing beside them, are the name of: "thùng rap" is "thùng rác". Short names have to be exact."""
    heard = sound(_bare(words))
    best = None
    lately = [n for n in named if isinstance(n, str) and n.strip()]
    for thing in dict.fromkeys((*lately, *THINGS, "ti vi")):
        name = sound(_bare(thing))
        if len(name) < CLEAR_NAME and name != sound("ti vi"):
            if _bare(thing) == _bare(words):  # "từ từ" is no "tủ"
                return thing
            continue
        if abs(len(name) - len(heard)) > 2:
            continue
        a, b = _plain_end(name), _plain_end(heard)
        apart = max(_distance(a, b), _distance(b, a)) - (0.75 if thing in lately else 0.0)
        if apart <= THING_SHARE * len(name) and (best is None or apart < best[0]):
            best = apart, thing
    return best[1] if best else None


def sounds_like_order(text: str, named=()) -> bool:
    """These words may be a misheard order to find a thing or to walk to it. `named`: things that were talked about."""
    if not 2 <= len(text.split()) <= LONGEST:
        return False
    said, starts = _starts(text)
    for thing in dict.fromkeys(map(_bare, (*THINGS, *(n for n in named if isinstance(n, str))))):
        name = sound(thing)
        alone = _distance(name, said)
        if len(name) < CLEAR_NAME or alone > SHARE * (len(name) + 6):
            continue
        for verb in map(sound, (*_SHOW, *_WALK)):
            whole = _distance(verb + name, said, starts)
            # The verb has to be heard too: "bình nước đẹp quá" is only about the thing.
            if whole <= SHARE * len(verb + name) and whole - alone <= sum(map(_gap, verb)) / 2:
                return True
    return False


def sounds_like_stopping(text: str) -> bool:
    """A misheard "dừng lại": "dư này", "đừng like", "đường li". Only to be asked while the body moves: then a stop too many costs little."""
    if not 1 <= len(text.split()) <= 3:
        return False
    said, starts = _starts(text)
    return any(_distance(target, said, starts) <= STOP_SHARE * len(target) for target in map(sound, _STOP))


def sounds_like_lowering(text: str) -> bool:
    """A misheard "thu tay lại". Only to be asked while the arm may be up."""
    if not 2 <= len(text.split()) <= 6:
        return False
    said, starts = _starts(text)
    return any(_distance(target, said, starts) <= DOWN_SHARE * len(target) for target in map(sound, _DOWN))
