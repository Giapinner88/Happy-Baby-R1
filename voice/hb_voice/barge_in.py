"""Hear a person who speaks while the robot is talking.

The echo of the robot's own voice is estimated as a level per frequency band: the loudest playback that can still be in
the room times a learned coupling. That needs no exact delay, so small jumps of the speaker buffer do not matter. The
estimate is taken out of the microphone signal, and loudness plus Silero VAD judge what is left.

This works while the person is louder than the echo, as on a microphone worn near the mouth. On the robot body the echo
is louder than the person, so `available` is False there and the microphone stays muted as before.
"""

from __future__ import annotations

from collections import deque

import numpy as np
from loguru import logger

RATE = 16000
FRAME, HOP = 512, 256
BANDS = 20
ECHO_HOPS = 38  # 0.6 s: delay of the speaker (up to 0.4 s) and the room after it
DECAY_DB = 1.0  # per hop; a room loses 60 dB in about 60 hops, so this is slower than most
DELAY_SLACK = 2  # hops the echo may come earlier than measured
SURE_DELAY = 0.35  # correlation of playback and microphone levels
STABLE_HOPS = 120  # 2 s with the same delay, before it is used
START_COUPLING_DB = -8.0  # microphone level relative to the PCM, before anything was measured: careful on purpose
MIN_COUPLING_DB, MAX_COUPLING_DB = -60.0, -4.0
OVER = 2.0  # echo estimates taken out of the cleaned signal
MIN_PEAK = 400  # of 32767, after the echo was removed
SPEECH = 0.1  # low, because the loudness is checked as well
MAYBE = (3, 4)  # windows of 32 ms with speech, among the last so many
PERSON = (6, 9)
PREROLL_S = 0.3
KEEP_S = 12.0
JUMP_S = 0.05  # block times jitter; a larger step means that audio is missing


def _band_matrix() -> np.ndarray:
    edges = np.geomspace(200, 7600, BANDS + 1) / (RATE / FRAME)
    k = np.arange(FRAME // 2 + 1)
    return np.array([(k >= a) & (k < b) for a, b in zip(edges, edges[1:])], float)


class BargeIn:
    def __init__(self, source: str, vad=None) -> None:
        self.available = source == "external"
        self._vad = vad
        self._bands = _band_matrix()
        self._window = np.sqrt(np.hanning(FRAME + 1)[:FRAME])
        self._coupling = np.full((2, BANDS), START_COUPLING_DB)  # without and with a known delay
        self._loud = np.full(BANDS, 1e-3)  # what loud playback means, per band
        self._learned = np.zeros((2, BANDS))
        self._delay, self._stable = 0, 0
        self._smooth, self._noise = np.full(BANDS, 1e-3), np.full(BANDS, 1e-3)
        self._levels = np.zeros((2, BANDS))  # slow mean of the playback and microphone levels in dB
        self._cross = np.zeros(ECHO_HOPS)
        self._power = np.zeros(2)
        lags = np.arange(ECHO_HOPS)
        self._decay = np.array([np.where(lags >= d - DELAY_SLACK, -DECAY_DB * np.maximum(lags - d - DELAY_SLACK, 0), -300.0)
                                for d in range(ECHO_HOPS)])
        self._decay = 10 ** (self._decay / 10)
        self._played = np.zeros(4 * RATE, np.float32)  # ring, indexed by sample number on the monotonic clock
        self._played_to = 0
        if self.available and vad is None:
            try:
                from importlib import resources

                from pipecat.audio.vad.silero import SileroOnnxModel

                self._vad = SileroOnnxModel(str(resources.files("pipecat.audio.vad.data") / "silero_vad.onnx"))
            except Exception as error:
                self._fail(error)
        self.reset()

    def _fail(self, error: Exception) -> None:
        self.available = False
        logger.error("Interrupting the robot is off, the microphone stays muted while it talks: {!r}", error)

    def reset(self) -> None:
        """Forget the speech. The coupling of speaker and microphone is kept."""
        self._next: int | None = None  # sample number of the next microphone sample
        self._rest = np.zeros(0, np.float32)
        self._frame = np.zeros(FRAME, np.float32)
        self._echo = np.full((ECHO_HOPS, BANDS), 1e-6)
        self._overlap = np.zeros(HOP, np.float32)
        self._clean: deque[np.ndarray] = deque(maxlen=int(KEEP_S * RATE / HOP))
        self._hops = 0
        self._seen: deque[bool] = deque(maxlen=PERSON[1])
        self._began = 0  # hop where the speech began
        self._state = "none"
        if self._vad is not None:
            self._vad.reset_states()

    def played(self, pcm16k: bytes, at: float) -> None:
        """PCM that the speaker starts to play at `at` (time.monotonic())."""
        x = np.frombuffer(pcm16k, np.int16).astype(np.float32) / 32768
        size, start = len(self._played), round(at * RATE)
        if abs(start - self._played_to) < JUMP_S * RATE:
            start = self._played_to
        elif start > self._played_to:
            self._played[np.arange(max(self._played_to, start - size), start) % size] = 0
        self._played[np.arange(start, start + len(x))[-size:] % size] = x[-size:]
        self._played_to = start + len(x)

    def _playback(self, start: int) -> np.ndarray:
        index = np.arange(start, start + FRAME)
        known = (index < self._played_to) & (index >= self._played_to - len(self._played))
        return np.where(known, self._played[index % len(self._played)], 0)

    def hear(self, pcm16k: bytes, at: float) -> str:
        """A microphone block that starts at `at`: "none", "maybe" or "person" ("person" stays until reset())."""
        if not self.available:
            return "none"
        try:
            x = np.frombuffer(pcm16k, np.int16).astype(np.float32) / 32768
            start = round(at * RATE)
            if self._next is None or abs(start - self._next) > JUMP_S * RATE:
                self._next, self._rest = start, np.zeros(0, np.float32)
            self._next += len(x)
            x = np.concatenate([self._rest, x])
            first = self._next - len(x)
            count = len(x) // HOP
            for i in range(count):
                self._hop(x[i * HOP:(i + 1) * HOP], first + i * HOP)
            self._rest = x[count * HOP:]
            return self._state
        except Exception as error:
            self._fail(error)
            self._state = "none"
            return "none"

    def _hop(self, x: np.ndarray, at: int) -> None:
        self._frame = np.concatenate([self._frame[HOP:], x])
        spectrum = np.fft.rfft(self._frame * self._window)
        level = self._bands @ (np.abs(spectrum) ** 2) + 1e-9
        playback = np.fft.rfft(self._playback(at + HOP - FRAME) * self._window)
        self._echo = np.roll(self._echo, 1, axis=0)
        self._echo[0] = self._bands @ (np.abs(playback) ** 2) + 1e-6
        loudest = self._loudest(level)
        echoes = loudest * 10 ** (self._coupling / 10)
        echo = echoes[int(self._stable >= STABLE_HOPS)]
        keep = np.sqrt(np.maximum(1 - OVER * echo / level, 0))
        out = np.fft.irfft(spectrum * (keep @ self._bands), FRAME) * self._window
        self._clean.append((self._overlap + out[:HOP]).astype(np.float32))
        self._overlap = out[HOP:]
        self._hops += 1
        if self._hops % 2 == 0:
            self._judge()
        if self._state == "none" and not any(self._seen):
            # Follow the 95 % level of the echo: up fast, down slowly. Bands without playback say nothing.
            above = level - 3 * self._noise > echoes
            step = np.where(above, 1.0, -0.05) * (loudest > 0.03 * self._loud)
            self._learned += step != 0
            # Quick for a second, but only after the first echo had time to arrive.
            step *= np.where(self._learned > ECHO_HOPS, np.maximum(5 * 0.98 ** (self._learned - ECHO_HOPS), 1), 1)
            self._coupling = np.clip(self._coupling + step, MIN_COUPLING_DB, MAX_COUPLING_DB)

    def _loudest(self, level: np.ndarray) -> np.ndarray:
        """Playback power per band that can be in the room now: with any delay, and with the measured one."""
        self._smooth += 0.2 * (level - self._smooth)
        self._noise = np.minimum(self._noise * 1.003, self._smooth)
        self._loud = np.maximum(self._loud * 0.9995, self._echo[0])
        if self._echo.max() > 1e-3:
            played, heard = 10 * np.log10(self._echo), 10 * np.log10(level)
            self._levels += 0.01 * (np.array([played[0], heard]) - self._levels)
            a, b = played - self._levels[0], heard - self._levels[1]
            self._cross += 0.003 * (a @ b - self._cross)
            self._power += 0.003 * (np.array([a[0] @ a[0], b @ b]) - self._power)
            best = int(self._cross.argmax())
            sure = self._cross[best] > SURE_DELAY * np.sqrt(self._power.prod())
            if sure and abs(best - self._delay) <= 1:
                self._stable += 1
            else:
                self._delay, self._stable = best, 0
        return np.array([self._echo.max(axis=0), (self._echo * self._decay[self._delay][:, None]).max(axis=0)])

    def _judge(self) -> None:
        window = np.concatenate([self._clean[-2], self._clean[-1]])
        speech = float(np.asarray(self._vad(window, RATE)).reshape(-1)[0])
        yes = speech >= SPEECH and np.abs(window).max() * 32768 >= MIN_PEAK
        if yes and not any(self._seen):
            self._began = self._hops - 2
        self._seen.append(yes)
        self.speech = speech
        if self._state == "person":
            return
        recent = list(self._seen)
        if sum(recent) >= PERSON[0]:
            self._state = "person"
        elif sum(recent[-MAYBE[1]:]) >= MAYBE[0]:
            self._state = "maybe"
        elif sum(recent[-MAYBE[1]:]) <= 1:
            self._state = "none"

    def take_audio(self) -> bytes:
        """What the person said without the echo (PCM s16le, 16 kHz), from PREROLL_S before its start to the last hear().

        The next microphone block continues it without a gap. The last 32 ms may still contain echo.
        """
        count = min(len(self._clean), self._hops - self._began + round(PREROLL_S * RATE / HOP))
        clean = list(self._clean)[len(self._clean) - count:]
        audio = np.concatenate([*clean, *([self._frame[HOP:]] if self._hops else []), self._rest])
        return (np.clip(audio, -1, 32767 / 32768) * 32768).astype("<i2").tobytes()
