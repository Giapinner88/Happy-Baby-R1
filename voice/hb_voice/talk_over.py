"""Speak while the robot speaks: connects the detector (barge_in), the speaker and the words that were heard.

"maybe" pauses the robot, "none" lets it go on without a gap in its words, "person" stops it. The caller gets the
person's audio from before the first sound, together with what the robot had said until then.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import OutputAudioRawFrame, TTSStartedFrame, TTSTextFrame
from pipecat.processors.frame_processor import FrameProcessor

RATE, SERVER_RATE = 16000, 24000
WORDS_PER_S = 3.0  # only when the TTS gives no word times; slow on purpose, so that too little counts as heard
WORD_ENDS_S = 0.1  # word times start at the first word, the sound a little earlier

# Sounds of a listener. "dừng", "thôi" and "khoan" are just as short and must never be in here.
_LISTENING = frozenset("ừ ừm ừa ờ ờm à ạ ồ ô dạ vâng ok oke okay uh um hm hmm mm".split())


def wanted() -> bool:
    """HB_BARGE_IN=1, only for the comparison of structures."""
    return os.environ.get("HB_BARGE_IN", "").strip() == "1"


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def nothing_said(text: str, robot: str, heard: str) -> bool:
    """The robot was interrupted by a sound, a sign of listening or its own echo."""
    said = words(text)
    if not said:
        return True
    if all(word in _LISTENING for word in said):
        return not heard.rstrip().endswith("?")  # otherwise it is an answer
    return len(said) >= 3 and f" {' '.join(said)} " in f" {' '.join(words(robot))} "


@dataclass
class Heard:
    """What the person heard of the sound that was cut off."""

    seconds: float = 0.0
    count: int = 0  # whole words
    start: str = ""  # the first words of this sound, to find the answer it belongs to


@dataclass
class _Sound:
    at: float  # seconds of speaker audio before it
    first_pts: int | None = None
    words: list = field(default_factory=list)  # (word, its start in seconds, or None)


class SpokenWords(FrameProcessor):
    """In front of the speaker: delays the first sound while a word may be starting, and notes when each word comes."""

    def __init__(self, gate, quiet=None) -> None:
        super().__init__()
        self._gate, self._quiet = gate, quiet
        self.heard_s = lambda: 0.0  # of the speaker
        self._total_s = 0.0
        self._sounds: list[_Sound] = []

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, OutputAudioRawFrame):
            if self._quiet and not self._gate.snapshot.voice_speaking:
                await self._quiet()
            self._total_s += len(frame.audio) / 2 / frame.num_channels / frame.sample_rate
        elif isinstance(frame, TTSStartedFrame):
            if not self._sounds or not self._gate.snapshot.voice_speaking or self.heard_s() >= self._total_s - 0.02:
                self._total_s, self._sounds = 0.0, []  # the speaker counts from zero again
            self._sounds.append(_Sound(self._total_s))
        elif isinstance(frame, TTSTextFrame) and self._sounds:
            sound = self._sounds[-1]
            if frame.pts and sound.first_pts is None:
                sound.first_pts = frame.pts
            at = (frame.pts - sound.first_pts) / 1e9 if frame.pts else None
            sound.words += [(word, at) for word in frame.text.split()]
        await self.push_frame(frame, direction)

    def heard(self) -> Heard:
        seconds = self.heard_s()
        sound = next((s for s in reversed(self._sounds) if s.at <= seconds and s.words), None)
        if sound is None:
            return Heard(seconds)
        inside = seconds - sound.at
        if sound.words[-1][1] is None:
            count = min(len(sound.words), int(inside * WORDS_PER_S))
        else:
            # A word was heard when the next one has begun.
            count = sum(1 for _, at in sound.words[1:] if at + WORD_ENDS_S <= inside)
            if sound is self._sounds[-1] and seconds >= self._total_s - 0.05:
                count = len(sound.words)
        return Heard(seconds, count, " ".join(word for word, _ in sound.words[:4]))


class TalkOver:
    def __init__(self, speaker, spoken: SpokenWords, *, make=None) -> None:
        self._speaker, self._spoken, self._make = speaker, spoken, make
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="hb-barge-in")
        self._ears: dict = {}  # microphone -> BargeIn; it keeps what it learned about the echo
        self._ear = None
        self._down = create_stream_resampler(quality="QQ")
        self._state = "none"
        self.listening = False  # the robot talks and the microphone goes to the detector
        spoken.heard_s = speaker.heard_s
        speaker.set_played_callback(self._played)

    async def use(self, source: str) -> None:
        """The microphone that is live now. Loads the model outside the event loop."""
        def build():
            if self._make is not None:
                return self._make(source)
            from .barge_in import BargeIn
            return BargeIn("robot" if source == "r1_multicast" else "external")
        if source not in self._ears:
            try:
                self._ears[source] = await asyncio.get_running_loop().run_in_executor(self._pool, build)
            except Exception as error:
                logger.error("Nobody can interrupt the robot, the detector did not load: {!r}", error)
                self._ears[source] = None
        self._ear = self._ears[source]
        self._forget()

    @property
    def available(self) -> bool:
        return self._ear is not None and self._ear.available

    def _played(self, pcm: bytes, at: float) -> None:
        if self.available:
            self._pool.submit(self._ear.played, pcm, at)

    def _forget(self) -> None:
        self._state, self.listening = "none", False
        self._down = create_stream_resampler(quality="QQ")
        if self._ear is not None:
            self._pool.submit(self._ear.reset)

    async def hear(self, audio: bytes) -> tuple[str, bytes, Heard | None]:
        """One 24 kHz block while the robot talks: (state, speech at 24 kHz, what was heard).

        "person": the robot is silent now. "gone": it was only "maybe"; the robot goes on, and the speech is what
        made it pause. A short "dừng" can end like this.
        """
        at = time.monotonic() - len(audio) / 2 / SERVER_RATE
        self.listening = True
        pcm = await self._down.resample(audio, SERVER_RATE, RATE)
        before = self._state
        try:
            self._state = await self._run(self._ear.hear, pcm, at)
            if self._state == "person":
                speech, heard = await self._run(self._ear.take_audio), self._spoken.heard()
                await self._speaker.stop_now()
                self._forget()
                return "person", await self._up(speech), heard
            if self._state == "maybe":
                if before != "maybe":
                    await self._speaker.hold()
            elif before == "maybe":
                speech = await self._run(self._ear.take_audio)
                await self._speaker.resume()
                return "gone", await self._up(speech), None
            return self._state, b"", None
        except Exception as error:
            logger.error("The detector failed, the microphone is muted while the robot talks: {!r}", error)
            self._ears = {source: None for source in self._ears}
            self._ear, self._state = None, "none"
            await self._speaker.resume()
            return "none", b"", None

    async def ended(self) -> bytes:
        """The robot has finished: speech that had just begun, for the open microphone."""
        speech = await self._run(self._ear.take_audio) if self.available and self._state == "maybe" else b""
        self._forget()
        return await self._up(speech)

    async def _run(self, action, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, action, *args)

    @staticmethod
    async def _up(speech: bytes) -> bytes:
        if not speech:
            return b""
        size = len(speech) // 2 * SERVER_RATE // RATE * 2
        up = create_stream_resampler(quality="QQ")
        audio = await up.resample(speech, RATE, SERVER_RATE) + await up.resample(bytes(RATE // 5), RATE, SERVER_RATE)
        return audio[:size]

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
