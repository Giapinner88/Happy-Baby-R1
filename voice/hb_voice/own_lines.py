"""The robot's own fixed sentences ("Tuân lệnh!") as sound that is ready before it is needed.

The reader needs 0.8 to 1.2 s for the first sound of a sentence. A sentence of this list is made once, stays on the disk and sounds at
once from then on. Only sentences that register() was given are kept, never an answer or what a person said. Each voice has its own set,
and a set is only played while that voice speaks: the OpenAI reader and ElevenLabs would sound like two persons.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import time
from pathlib import Path

from loguru import logger

from . import lines as line_sets
from .kb002.gestures import AFTER_SAY
from .social_gesture import INSTEAD

LEAD_S, TAIL_S = 0.02, 0.15  # silence that stays before and behind the words
LONGEST_S = 10.0  # a fixed sentence takes 1 to 3 s; what is longer went wrong
QUIET = 0.02  # of the loudest sample: silence
WORD_S = 0.08  # nobody says a word faster: a shorter sound lacks some of them
FILL_MOST = 300  # paid calls in advance in one session at the very most, whatever goes wrong; otherwise each sentence once
FILL_FAILURES = 3
FILL_QUIET_S = 4.0  # nobody spoke and nothing ran for this long
FILL_LONGEST_S = 30.0  # for one sentence
TRIES = 3  # paid calls in advance for one sentence that never comes out right, over all sessions

# Said by app.py when the external microphone is not there, or was without any sound for a minute (input.py). The second one has to be
# true for a quiet room as well: this microphone sends no sound at all while nobody speaks.
DEAF = {
    "missing": "Mình chưa thấy micro đâu, bạn cắm lại giúp mình nha.",
    "silent": "Nãy giờ mình không nghe thấy gì, bạn xem micro còn bật không nha.",
}
# Said by turn_wire.py to "dừng" and "hạ tay xuống" while the robot begins to do it: none of them says that it is done.
STOPPING = ("Ừ, mình dừng nha.", "Rồi, mình dừng liền.", "Dạ, mình ngừng ngay.", "Ok, mình dừng đây.", "Mình ngừng liền nha.")
LOWERING = ("Ừ, mình hạ tay đây.", "Rồi, mình bỏ tay xuống nha.", "Ok, mình hạ tay liền.")
IDLE, ARM_DOWN = ("Mình đang đứng yên nè.",), ("Tay mình để xuống sẵn rồi nè.",)
NO_GESTURE = "Mình chưa làm động tác đó được, bạn đợi mình xíu rồi thử lại nha."
# Said by turn_wire.py and camera_consent.py instead of a model's sentence that is not true, see deeds.py.
LAP = ("Chạy vòng quanh thì mình chưa làm được, bạn chỉ mình đi tới một món đồ nha.",
       "Mình chưa đi thành vòng được đâu, còn đi tới cái ghế hay cái bàn thì mình đi được nè.",
       "Vòng quanh thì mình chịu, bạn nói tên món đồ là mình đi tới đó liền.")
NOT_DONE = ("Cái đó mình chưa làm đâu, bạn nói lại giúp mình một lần nha.", "Nãy giờ mình chưa làm gì hết, bạn nói lại việc đó giúp mình nha.",
            "Mình chưa làm được việc đó, bạn nói lại rõ hơn giúp mình nha.", "Khoan, mình vẫn chưa làm mà, bạn nói lại giúp mình nha.")
STILL = ("Mình còn đang làm nè, xong mình báo liền nha.", "Chưa xong đâu, bạn chờ mình chút nha.", "Mình vẫn đang làm dở, đợi mình xíu nha.")
REPEATED = ("Hình như mình chưa hiểu ý bạn, bạn nói cách khác giúp mình nha.", "Mình nói vậy chắc chưa đúng ý bạn, bạn nói rõ thêm chút nha.",
            "Mình nghe chưa ra ý bạn rồi, bạn thử nói ngắn gọn hơn nha.")
CAN = ("Mình đi được mà, bạn cứ nói tên món đồ, như cái ghế, là mình đi tới đó.", "Được chứ, mình biết đi tới đồ vật, tìm đồ rồi chỉ tay cho bạn nè.",
       "Mình đi được, quay được, chỉ tay được luôn, bạn thử bảo mình đi tới cái ghế xem.")
HURRY = ("Ok, mình làm liền nè!", "Rồi, mình làm luôn nha!", "Dạ, làm ngay đây!")
WHICH_SIDE = ("Mình chưa nghe rõ, bạn muốn mình quay sang bên nào?", "Bạn nói giúp mình một hướng nha, trái, phải, ra sau hay nhìn thẳng?",
              "Mình vẫn chưa rõ hướng, bạn chỉ cần nói quay trái hoặc quay phải nha.")  # asked in this order
OURS = (*DEAF.values(), *STOPPING, *LOWERING, *IDLE, *ARM_DOWN, *LAP, *NOT_DONE, *STILL, *REPEATED, *CAN, *HURRY, *WHICH_SIDE,
        NO_GESTURE, *INSTEAD.values(), *(line for lines in AFTER_SAY.values() for line in lines))
LINES: tuple[str, ...] = OURS
order_line = None  # async (tool) -> the confirmation of an order, or None when the order would be refused at once
hurry = None  # async () -> True when a gesture was ended so that the order that waits for it begins
busy = None  # async () -> whether a walk, a search, pointing or a gesture runs


def register(lines, confirm_order=None, begin_now=None, task_runs=None) -> None:
    """Called by the assistant's overlay before the voice starts: hb_voice does not know the assistant."""
    global LINES, order_line, hurry, busy
    LINES = tuple(dict.fromkeys(line.strip() for line in (*lines, *OURS)))
    order_line, hurry, busy = confirm_order, begin_now, task_runs


def begins(clause: str) -> bool:
    """Whether one of the robot's own sentences begins like this, in the standard set or in the one that is spoken."""
    found = line_sets.current()
    return any(line.startswith(clause) for line in (*LINES, *(found.lines(LINES) if found else ())))


_said: list[str] = []


def pick(lines: tuple[str, ...]) -> str:
    """One of them, not one of the last two."""
    line = random.choice([line for line in lines if line not in _said[-min(2, len(lines) - 1):]] or lines)
    _said.append(line)
    del _said[:-2]
    return line


def _state() -> str:
    """The folder of StateDirectory= in the unit (/var/lib/hbnew_voice). Without it only /run/hb may be written, which a boot empties."""
    return os.environ.get("STATE_DIRECTORY", "").split(":")[0]


def _folder() -> Path:
    return Path(_state() or "/run/hb") / "own_lines"


def folder_of(found: line_sets.LineSet | None) -> Path:
    """Each set of sentences has a folder of its own."""
    folder = _folder()
    return folder if found is None else folder.with_name(f"{folder.name}_{found.name}")


def trimmed(pcm: bytes, rate: int) -> bytes:
    import numpy as np  # only here: the sentences alone must not need it

    samples = np.frombuffer(pcm, np.int16)
    loud = np.abs(samples.astype(np.int32))
    heard = np.flatnonzero(loud > max(100, QUIET * loud.max(initial=0)))
    if not len(heard):
        return b""
    return samples[max(0, heard[0] - int(LEAD_S * rate)):heard[-1] + int(TAIL_S * rate)].tobytes()


class OwnLines:
    """PCM16 mono by sentence, for one voice and one set of sentences: `voice` names everything that changes the sound."""

    def __init__(self, voice: str, rate: int, folder: Path | None = None, found: line_sets.LineSet | None = None) -> None:
        self._voice, self._rate, self._folder = voice, rate, folder or folder_of(found)
        self._set = found  # None: the standard one
        self._sounds: dict[str, bytes] = {}
        self._tries: dict[str, int] = {}
        self._on_disk = True

    def _lines(self) -> tuple[str, ...]:
        return LINES if self._set is None else self._set.lines(LINES)

    def sound_missing(self) -> int:
        """How many sentences lack the sound that has to be there before this set is spoken. Without a place to keep it there is none to miss."""
        needed = self._set.sound_needed(LINES) if self._set is not None and _state() else ()
        return sum(self.get(line) is None for line in needed)

    def _path(self, text: str) -> Path:
        return self._folder / (hashlib.sha256(f"{self._voice}\0{self._rate}\0{text}".encode()).hexdigest()[:32] + ".pcm")

    def _fits(self, pcm: bytes) -> bool:
        return 0 < len(pcm) <= LONGEST_S * self._rate * 2 and len(pcm) % 2 == 0

    def get(self, text: str) -> bytes | None:
        text = text.strip()
        if text not in self._lines():
            return None
        if text not in self._sounds:
            try:
                pcm = self._path(text).read_bytes()
            except OSError:
                return None
            if not self._fits(pcm):
                return None
            self._sounds[text] = pcm
        return self._sounds[text]

    def wants(self, text: str) -> bool:
        return text.strip() in self._lines() and self.get(text) is None

    def missing(self) -> list[str]:
        """What is to be made in advance: everything that is not there, as long as it can be kept, because each one is a paid call.
        HB_PREPARE_LINES=none makes nothing in advance, HB_PREPARE_LINES=all also when a boot would lose it again."""
        choice = os.environ.get("HB_PREPARE_LINES", "").strip().lower()
        if choice == "none" or not self._on_disk or choice != "all" and not _state():
            return []
        return [line for line in self._lines() if self.get(line) is None and self._asked(line) < TRIES]

    def _asked(self, text: str) -> int:
        if text not in self._tries:
            try:
                self._tries[text] = int(self._path(text).with_suffix(".tries").read_text())
            except (OSError, ValueError):
                self._tries[text] = 0
        return self._tries[text]

    def asks(self, text: str, count: int = 1) -> bool:
        """Written down before a paid call in advance, so that neither a restart nor a sentence that never comes out right asks
        without an end. False: it cannot be written down, so nothing is made in advance. -1: the call was not paid."""
        self._tries[text] = self._asked(text) + count
        return self._write(self._path(text).with_suffix(".tries"), str(self._tries[text]).encode())

    def _write(self, path: Path, data: bytes) -> bool:
        if not self._on_disk:
            return False
        try:
            path.parent.mkdir(exist_ok=True)
            new = path.with_suffix(".new")
            with new.open("wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())  # the robot is switched off without a shutdown: never a name without its sound
            new.replace(path)
        except OSError as error:
            self._on_disk = False
            logger.warning("The sound of the robot's own sentences stays in memory only, nothing more is made in advance: {}", error)
        return self._on_disk

    def put(self, text: str, pcm: bytes) -> bool:
        text, pcm = text.strip(), trimmed(pcm, self._rate)
        if text not in self._lines() or not self._fits(pcm) or len(pcm) < WORD_S * len(text.split()) * self._rate * 2:
            return False
        self._sounds[text] = pcm
        if self._write(self._path(text), pcm):
            self._path(text).with_suffix(".tries").unlink(missing_ok=True)
        return True


class Unpaid(Exception):
    """The sentence was not made and cost nothing: no connection."""


class Refused(Unpaid):
    """The voice service will not make any sentence, however often it is asked."""


async def fill(lines: OwnLines, make, quiet) -> None:
    """Make what is missing, one sentence at a time and only while `quiet()`, which is False until this voice has spoken for somebody."""
    asked, failures, since = set(), 0, None
    most = min(len(await asyncio.to_thread(lines.missing)), FILL_MOST)  # each sentence is asked for once in a session, and TRIES times over all sessions
    while len(asked) < most and failures < FILL_FAILURES:
        await asyncio.sleep(0.5)
        now = time.monotonic()
        if not quiet():
            since = None
            continue
        since = now if since is None else since
        if now - since < FILL_QUIET_S:
            continue
        text = next((line for line in await asyncio.to_thread(lines.missing) if line not in asked), None)
        if text is None or not await asyncio.to_thread(lines.asks, text):
            break
        asked.add(text)
        try:
            await asyncio.wait_for(make(text), FILL_LONGEST_S)
        except Exception as error:
            if isinstance(error, Unpaid):
                await asyncio.to_thread(lines.asks, text, -1)
            if isinstance(error, Refused):
                logger.warning("No sentences are made in advance, the voice service refuses: {}", error)
                break
            failures += 1
            logger.warning("{!r} was not made in advance: {}", text, error or type(error).__name__)
    logger.info("Sentences in advance: asked={} failures={} still missing={}", len(asked), failures, len(lines.missing()))
