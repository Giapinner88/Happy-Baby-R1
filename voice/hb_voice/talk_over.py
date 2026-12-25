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

import numpy as np
from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import OutputAudioRawFrame, TTSStartedFrame, TTSTextFrame
from pipecat.processors.frame_processor import FrameProcessor

from . import movement

RATE, SERVER_RATE = 16000, 24000
WORDS_PER_S = 3.0  # only when the TTS gives no word times; slow on purpose, so that too little counts as heard
WORD_ENDS_S = 0.1  # word times start at the first word, the sound a little earlier

# Sounds of a listener. "dừng", "thôi" and "khoan" are just as short and must never be in here.
# One such word is enough here, whatever the sentence means: it only shows that a person has spoken. movement.stops says what is to stop.
_STOP_WORDS = frozenset("dừng ngừng ngưng khoan đừng thôi hủy huỷ".split())
_LISTENING_PHRASES = frozenset({"ừ hử", "ừ hừ", "ừ đúng rồi", "dạ đúng rồi", "đúng rồi"})
_LISTENING = frozenset("ừ ừm ừa ờ ờm à ạ ồ ô dạ vâng ok oke okay uh um hm hmm mm".split())


def wanted() -> bool:
    """HB_BARGE_IN=1, only for the comparison of structures."""
    return os.environ.get("HB_BARGE_IN", "").strip() == "1"


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def is_listening(text: str) -> bool:
    """A person was there, with "ừ" or "vâng", and does not want to stop the robot."""
    said = words(text)
    return bool(said) and (" ".join(said) in _LISTENING_PHRASES or all(word in _LISTENING for word in said))


def nothing_said(text: str, robot: str, heard: str) -> bool:
    """The robot was interrupted by a sound, a sign of listening or its own echo."""
    said = words(text)
    if not said:
        return True
    if set(said) & _STOP_WORDS or movement.stops(text):
        return False
    a_question = heard.rstrip().endswith("?")
    if is_listening(text):
        return not a_question
    played = f" {' '.join(words(heard))} "
    if not a_question and 2 <= len(said) <= 3 and said[-1] in _LISTENING:
        if f" {' '.join(said[:-1])} " in played:
            return True  # a short echo prefix followed by an acknowledgment
    return len(said) >= 3 and f" {' '.join(said)} " in played


@dataclass
class Heard:
    """What the person heard of the sound that was cut off."""

    seconds: float = 0.0
    count: int = 0  # whole words
    start: str = ""  # the first words of this sound, to find the answer it belongs to
    intact: bool = True  # no microphone gap during the interruption


@dataclass
class _Sound:
    at: float  # seconds of speaker audio before it
    first_pts: int | None = None
    words: list = field(default_factory=list)  # (word, its start in seconds, or None)


def loudness(audio: bytes, rate: int) -> float:
    """The peak that a tenth of the 32 ms windows reach: neither a click nor the pauses count."""
    samples = np.abs(np.frombuffer(audio, np.int16).astype(np.int32))
    size = rate * 32 // 1000
    count = len(samples) // size
    return float(np.percentile(samples[:count * size].reshape(count, size).max(1), 90)) if count else 0.0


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
        self._source = None
        self._down = create_stream_resampler(quality="QQ")
        self._state = "none"
        self.floor = lambda: 0.0  # speech with a lower peak comes from somebody else (TurnTaker.floor)
        self.listening = False  # the robot talks and the microphone goes to the detector
        spoken.heard_s = speaker.heard_s
        speaker.set_played_callback(self._played)

    async def use(self, source: str) -> None:
        """Select an external microphone and load its detector off the event loop."""
        if source == self._source:
            return
        await self.mute()
        self._source, self._ear = source, None
        if source not in self._ears:
            ear = None
            if source == "r1_multicast":
                self._unavailable(source, "body microphone")
            else:
                def build():
                    if self._make is not None:
                        return self._make(source)
                    from .barge_in import BargeIn
                    return BargeIn("external")  # BargeIn logs failures it handles internally

                try:
                    ear = await self._run(build)
                    if ear is None:
                        self._unavailable(source, "detector model unavailable")
                except Exception as error:
                    self._unavailable(source, error)
            self._ears[source] = ear
        if self._source == source:
            self._ear = self._ears[source]
            self._forget()

    @property
    def available(self) -> bool:
        return self._ear is not None and self._ear.available

    @staticmethod
    def _unavailable(source, reason) -> None:
        logger.warning("Interruption unavailable through {} ({}); the microphone is muted while the robot talks",
                       source, reason)

    async def mute(self) -> None:
        if self.listening:
            self._forget()
            await self._speaker.resume()

    def _submit(self, action, *args) -> None:
        ear, source = self._ear, self._source
        loop = asyncio.get_running_loop()

        def run():
            try:
                action(*args)
            except Exception as error:
                loop.call_soon_threadsafe(self._broken, ear, source, error)
        self._pool.submit(run)

    def _played(self, pcm: bytes, at: float) -> None:
        if self.available:
            self._submit(self._ear.played, pcm, at)

    def judged(self, person: bool) -> None:
        """Whether somebody had really spoken when the robot was stopped last."""
        if self.available and hasattr(self._ear, "judged"):
            if not person:
                logger.info("Nobody had spoken: more echo is expected, and only a longer sound stops the robot for a while")
            self._submit(self._ear.judged, person)

    def _broken(self, ear, source, error) -> None:
        if self._ears.get(source) is ear:
            self._ears[source] = None
            self._unavailable(source, error)
        if self._ear is ear:
            self._ear = None

    def _forget(self) -> None:
        self.listening = False
        self._ear_reset()

    def _ear_reset(self) -> None:
        self._state, self._low = "none", False
        self._low_s = self._low_quiet_s = 0.0
        self._down = create_stream_resampler(quality="QQ")
        if self.available:
            self._submit(self._ear.reset)

    @property
    def nobody(self) -> bool:
        """Beside the robot's voice no other one is heard, not even a quiet one."""
        return self.available and self._state == "none" and not self._low

    async def hear(self, audio: bytes) -> tuple[str, bytes, Heard | None]:
        """One 24 kHz block while the robot talks: (state, speech at 24 kHz, what was heard).

        "person": the robot is silent now. "gone": it was only "maybe"; the robot goes on, and the speech is what
        made it pause. A short "dừng" can end like this.
        """
        seconds = len(audio) / 2 / SERVER_RATE
        at = time.monotonic() - seconds
        self.listening = True
        before, ear, source = self._state, self._ear, self._source
        try:
            pcm = await self._down.resample(audio, SERVER_RATE, RATE)
            state = await self._run(ear.hear, pcm, at)
            if ear is not self._ear or not self.available:
                await self.mute()
                return "none", b"", None
            if state in ("person", "maybe"):
                speech = await self._run(ear.take_audio)
                if ear is not self._ear or not self.available:
                    await self.mute()
                    return "none", b"", None
                if loudness(speech, RATE) < self.floor():
                    voice = getattr(ear, "speech", None)
                    quiet = voice < 0.1 if voice is not None else loudness(pcm, RATE) < 100
                    self._low = True
                    self._low_s += seconds
                    self._low_quiet_s = self._low_quiet_s + seconds if quiet else 0.0
                    if before == "maybe":
                        await self._speaker.resume()
                    self._state = "none"
                    if self._low_quiet_s >= 0.16 or self._low_s >= 2.5:
                        self._ear_reset()
                        return "gone", await self._up(speech), None
                    return "none", b"", None
                self._low = False
                if state == "person":
                    heard = self._spoken.heard()
                    heard.intact = not getattr(ear, "incomplete", False)
                    await self._speaker.stop_now()
                    self._forget()
                    return "person", await self._up(speech), heard
                if before != "maybe" and not getattr(ear, "wary", 0):
                    await self._speaker.hold()
            elif self._low or before == "maybe":
                speech = await self._run(ear.take_audio)
                await self._speaker.resume()
                self._ear_reset()
                if ear is self._ear and self.available:
                    return "gone", await self._up(speech), None
            self._state = state
            return state, b"", None
        except Exception as error:
            self._broken(ear, source, error)
            await self.mute()
            return "none", b"", None

    async def ended(self) -> bytes:
        """The robot has finished: speech that had just begun, for the open microphone."""
        ear, source = self._ear, self._source
        try:
            speech = await self._run(ear.take_audio) if self.available and (self._state == "maybe" or self._low) else b""
            return await self._up(speech) if ear is self._ear else b""
        except Exception as error:
            self._broken(ear, source, error)
            return b""
        finally:
            await self.mute()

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
        self._ear = None
        self._pool.shutdown(wait=False, cancel_futures=True)
