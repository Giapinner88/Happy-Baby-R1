"""The reader whose voice is made on the robot (nano_voice.py). To Pipecat and to the rest of the voice it is the OpenAI reader.

When the local voice does not load, hangs or is too slow, it becomes the OpenAI reader with the voice of giong_du_phong, for the rest of the
session. Without such a voice a slow one goes on, and one that fails is loaded again for the next sentence (nano_voice.STARTS).
The prepared sentences of the two are kept apart by name, so one voice never plays a sentence of the other one."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

from loguru import logger

from . import lines, own_lines
from .nano_voice import STARTING_S, NanoFailed, NanoProcess, per_second, version
from .openai_reader import ERROR_PREFIX, PACKET_S, RATE, OpenAIReader
from .own_lines import OwnLines

FIRST_S = 0.6           # of work before the first sound, as long as the text has a place to breathe there
SIGNS_PER_S = 16        # letters and spaces that are spoken in one second
LONGEST = 140           # signs in one piece: the model has learned sentences of up to 15 s
SHORTEST = 12           # a shorter piece sounds cut off
SENTENCE_GAP_S, CLAUSE_GAP_S = 0.25, 0.12
SLOW_S, SLOW_TIMES = 3.0, 3   # so many pieces one after the other took longer than this and than their own sound
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_PLACE = re.compile(r"(?<=[,;:.!?…])\s+|\s+(?=[-–(])")


def cut(text: str, most: int) -> tuple[str, str]:
    """(the piece that is made next, the rest). It ends where a speaker breathes; `most` signs are wanted, LONGEST is the limit."""
    text = text.strip()
    if len(text) <= min(most, LONGEST):
        return text, ""
    places = [found.start() for found in _PLACE.finditer(text) if found.start() >= SHORTEST and len(text) - found.end() >= SHORTEST]
    fitting = [place for place in places if place <= min(most, LONGEST)]
    if fitting:
        at = fitting[-1]
    elif places and places[0] <= LONGEST:
        at = places[0]
    elif len(text) <= LONGEST:
        return text, ""
    else:
        at = text.rfind(" ", 0, LONGEST)
        at = at if at > 0 else LONGEST
    return text[:at].strip(), text[at:].strip()


@dataclass(eq=False)
class _Ahead:
    """The first piece of a text that may be said soon."""
    piece: str
    work: asyncio.Task  # of NanoProcess.make


class NanoReader(OpenAIReader):
    def __init__(self, *, local: str, backup: bool = True, nano: NanoProcess | None = None, **openai) -> None:
        self.local: str | None = local  # None: the OpenAI voice has taken over
        self._chosen, self._backup, self._nano = local, backup, nano or NanoProcess()
        self._slow = 0
        self._ahead: _Ahead | None = None
        super().__init__(**openai)

    def store_of(self, found: lines.LineSet | None) -> tuple[str, OwnLines]:
        if self.local is None:
            return super().store_of(found)
        return "", OwnLines(f"nano/{self.local}/{version()}", RATE, found=found)

    def sound_missing(self, found: lines.LineSet) -> int:
        """No sentence keeps a set from being used here: what has no sound yet is made when it is said, at no cost. When marin has taken over, its rule holds."""
        return super().sound_missing(found) if self.local is None else 0

    def start(self) -> None:
        if not self._tasks:
            super().start()
            if self.local is not None:
                self._tasks.append(self._host.create_task(self._warm()))

    async def stop(self) -> None:
        await super().stop()
        self._nano.close()

    async def recover(self) -> bool:
        return True if self.local is not None else await super().recover()

    async def refresh(self) -> None:
        if self.local is None:
            await super().refresh()

    async def _warm(self) -> None:
        try:
            await self._nano.ready()
            logger.info("GIỌNG ĐANG DÙNG: {} (đọc trên robot, {}, sẵn sàng sau {:.1f} giây, {:.2f} giây máy cho 1 giây tiếng)",
                        self._chosen, self._nano.device, self._nano.loaded_s, self._nano.pace)
        except NanoFailed as error:
            await self._give_up(error)

    async def _give_up(self, why: Exception | str) -> None:
        if self.local is None:
            return
        self._nano.close()
        if not self._backup:  # nobody else may speak: the next sentence tries it again
            logger.error("GIỌNG ĐANG DÙNG: không có. {} hỏng và giong_du_phong = khong: {}", self._chosen, why)
            return
        self.local = None
        self.prepare(None)
        self.instructions, self.lines = self.store_of(lines.current())
        logger.error("GIỌNG ĐANG DÙNG: {} (dự phòng, OpenAI, tốn phí), KHÔNG phải {}: {}", self.voice, self._chosen, why)
        mine, found = self.lines, lines.current()
        every = own_lines.LINES if found is None else found.lines(own_lines.LINES)
        without = await asyncio.to_thread(lambda: sum(mine.wants(line) for line in every))
        logger.info("Bộ câu {} giữ nguyên. {} câu cố định chưa có tiếng của {}: không làm sẵn, chỉ trả tiền đọc câu nào khi robot nói câu đó.",
                    lines.active(), without, self.voice)

    # Sentences in advance: they cost no money, only work, so the voice need not have spoken before

    async def _fill(self) -> None:
        mine, made = self.lines, 0
        if self.local is None:  # nothing is paid for in advance
            return
        try:
            await self._nano.ready()
            for text in await asyncio.to_thread(mine.missing):
                sound = None
                while sound is None:
                    quiet = 0.0
                    while quiet < own_lines.FILL_QUIET_S * (made == 0) + 0.5:
                        await asyncio.sleep(0.5)
                        free = self.idle() and self._current is None and self._ahead is None and self._jobs.empty() and not (own_lines.busy is not None and await own_lines.busy())
                        quiet = quiet + 0.5 if free else 0.0
                        made = made if free else 0
                        if self.local is None or self.lines is not mine:
                            return
                    sound, _ = await self._whole(text)
                made += await asyncio.to_thread(mine.put, text, sound)
        except NanoFailed as error:
            logger.debug("No sentences in advance: {}", error)
            return
        logger.info("Sentences in advance with {}: still missing={}", self._chosen, len(mine.missing()))

    async def _whole(self, text: str) -> tuple[bytes | None, float]:
        """A sentence of the robot's own in one or more pieces."""
        done, work, rest = b"", 0.0, text
        while rest:
            piece, rest = cut(rest, LONGEST)
            sound, seconds = await self._nano.make(piece, self._chosen)
            if sound is None:
                return None, work
            done += (bytes(int(SENTENCE_GAP_S * RATE) * 2) if done else b"") + sound
            work += seconds
        return done, work

    # Reading

    def prepare(self, text: str | None) -> None:
        """Make the first piece of this text now and keep it for say(). None, or another text: what was made before is not wanted any more."""
        ahead, self._ahead = self._ahead, None
        if ahead is not None:
            if not ahead.work.done():
                self._nano.stop()
            ahead.work.cancel()
        # Never beside a sentence that is being read: the one process would make that wait.
        if not text or not text.strip() or self.local is None or self._current is not None or not self._jobs.empty():
            return
        sentence = _SENTENCE.split(text.strip(), maxsplit=1)[0]
        if self.lines.get(sentence) is not None or self.lines.get(text) is not None:
            return  # its sound is there already
        self._nano.stop()  # a sentence for later makes way
        piece, _ = cut(sentence, self._first_signs(FIRST_S))
        self._ahead = _Ahead(piece, self._host.create_task(self._nano.make(piece, self._chosen)))

    def _first_signs(self, left_s: float) -> int:
        return int((left_s / self._nano.pace - STARTING_S) * SIGNS_PER_S)

    def _made(self, text: str) -> _Ahead | None:
        """What prepare() has made, if this text begins with it. It is good for one time."""
        ahead = self._ahead
        if ahead is None or not (text == ahead.piece or text.startswith(ahead.piece + " ")):
            return None
        self._ahead = None
        return ahead

    async def say(self, text: str, context_id: str) -> None:
        if self._current is None and self.local is not None and (self._ahead is None or not text.strip().startswith(self._ahead.piece)):
            self.prepare(None)
            self._nano.stop()  # a sentence for later makes way
        await super().say(text, context_id)

    async def _next(self):
        return await (self._jobs.get() if self.local is not None else super()._next())

    async def _read(self, job) -> None:
        if self.local is not None:
            job.response_id = self._chosen  # there is something to stop
            try:
                await self._speak(job)
                if self._slow >= SLOW_TIMES:
                    self._slow, why = 0, f"quá chậm, {self._nano.pace:.1f} giây máy cho 1 giây tiếng"
                    if self._backup:
                        await self._give_up(why)
                    else:
                        logger.warning("{} {}. Không có giọng dự phòng nên vẫn đọc tiếp", self._chosen, why)
                return
            except NanoFailed as error:
                await self._give_up(error)
                if self.local is not None:
                    await self._host.push_error(f"{ERROR_PREFIX} could not speak: {error}", exception=error)
                    return
        if job.text and job.cancelled_at is None:
            await super()._read(job)  # what was not spoken yet

    async def _speak(self, job) -> None:
        """Piece by piece. The words of a piece are written down with its first sound, and job.text is what was not spoken yet."""
        whole, own, kept, before, heard = job.text, self.lines.wants(job.text), bytearray(), "", 0.0
        turn = self._turns.get(job.context_id)
        while job.text and job.cancelled_at is None and turn is not None:
            left = getattr(turn, "until", 0.0) - time.monotonic()
            if (ahead := self._made(job.text.strip())) is not None:
                piece, rest = ahead.piece, job.text.strip()[len(ahead.piece):].strip()
                logger.info("The first piece was begun before it was certain, ready={}", ahead.work.done())
                sound, work = await ahead.work
            else:
                piece, rest = cut(job.text, self._first_signs(max(FIRST_S, left - 0.15)))
                sound, work = await self._nano.make(piece, self._chosen)
            if sound is None:
                if job.cancelled_at is None:
                    continue  # the stop was meant for a sentence that was made in advance
                return
            seconds = len(sound) / 2 / RATE
            if seconds:
                self._nano.pace += 0.3 * (max(per_second(work, sound), 0.01) - self._nano.pace)
                self._slow = self._slow + 1 if work > max(SLOW_S, seconds) else 0
                gap = 0.0 if not turn.seconds else CLAUSE_GAP_S if before and before not in ".!?…" else SENTENCE_GAP_S
                silence = bytes(int(gap * RATE) * 2)
                kept += (silence if kept else b"") + sound
                job.text = piece
                await self._packets(job, silence + sound)
            heard, before = heard + job.seconds, piece[-1]
            job.go_on(rest)
        if job.cancelled_at is not None:
            return
        await self._flush(job)
        heard += job.seconds
        if not heard:
            logger.warning("Nothing to pronounce in {!r}", whole)
            return
        if len(whole.split()) >= 4:
            self.words_per_s += 0.3 * (min(max(0.9 * len(whole.split()) / heard, 2.5), 6.0) - self.words_per_s)
        if own and await asyncio.to_thread(self.lines.put, whole, bytes(kept)):
            logger.info("Kept for the next time: {!r}", whole)

    async def _packets(self, job, sound: bytes) -> None:
        for start in range(0, len(sound), size := int(PACKET_S * RATE) * 2):
            await self._sound(job, sound[start:start + size])

    async def _out(self, job, pcm: bytes) -> None:
        await super()._out(job, pcm)
        turn = self._turns.get(job.context_id)
        if turn is not None:  # until when the speaker has something to play
            turn.until = max(time.monotonic(), getattr(turn, "until", 0.0)) + len(pcm) / 2 / RATE

    async def _send_cancel(self, job) -> None:
        if self.local is not None:
            self._nano.stop()
        else:
            await super()._send_cancel(job)
