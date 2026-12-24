"""Hear a person who speaks while the robot is talking.

The echo of the robot's own voice is estimated as a level per frequency band: the loudest playback that can still be in
the room times a learned coupling. That needs no exact delay, so small jumps of the speaker buffer do not matter. The
estimate is taken out of the microphone signal, and loudness plus Silero VAD judge what is left.

The speaker is held as soon as speech is suspected. A click can release the hold. Sustained speech and short
speech both stop playback. An explicitly supplied listener classifier can be evaluated offline.
After a stop for which nobody had spoken (judged()) it expects more echo and wants a longer sound, without a hold.

This works while the person is louder than the echo, as on a microphone worn near the mouth. On the robot body the echo
is louder than the person, so `available` is False there and the microphone stays muted as before.
"""

from __future__ import annotations

import os
import struct
from collections import deque
from pathlib import Path

import numpy as np
from loguru import logger

RATE = 16000
FRAME, HOP = 512, 256
BANDS = 20
ECHO_HOPS = 38  # 0.6 s: delay of the speaker (up to 0.4 s) and the room after it
DECAY_DB = 1.0  # per hop; a room loses 60 dB in about 60 hops, so this is slower than most
DELAY_SLACK = 2  # hops the echo may come earlier than measured, or later before it counts as fading
COLD_HOPS = 625  # 10 s of playback of a new process: the measured delay is often too long until then
SURE_DELAY = 0.35  # correlation of playback and microphone levels
STABLE_HOPS = 120  # 2 s with the same delay, before it is used
START_COUPLING_DB = -3.0  # microphone level relative to the PCM, before anything was measured: careful on purpose
MIN_COUPLING_DB, MAX_COUPLING_DB = -60.0, 8.0  # at the old limit of -4 a loud speaker or an echoing room was never learned
WRONG_DB, WRONG_MOST_DB = 6.0, 12.0  # more echo is expected after a stop for which nobody had spoken
WRONG_FADE = 0.1 * HOP / RATE  # dB per hop of playback
WARY_HOPS = 15 * RATE // HOP  # of playback after such a stop: only a longer sound stops the robot, a short one is checked for "dừng"
LONG_WARY = 28  # windows (0.9 s) instead of LONG
OVER = 2.0  # echo estimates taken out of the cleaned signal
MIN_PEAK = 400  # of 32767, after the echo was removed
SPEECH = 0.1  # low, because the loudness is checked as well
MAYBE = (3, 4)  # windows of 32 ms with speech, among the last so many
LONG = 18  # windows since the start (0.58 s): longer than a listener sound
SHORTEST = 4  # windows with speech; less is a click
QUIET = 4  # windows without speech that end a sound
LISTENER = 1.0  # score of the classifier (log odds) above which the robot goes on
PREROLL_S = 0.3
KEEP_S = 12.0
JUMP_S = 0.05  # block times jitter; a larger step means that audio is missing


def _band_matrix() -> np.ndarray:
    edges = np.geomspace(200, 7600, BANDS + 1) / (RATE / FRAME)
    k = np.arange(FRAME // 2 + 1)
    return np.array([(k >= a) & (k < b) for a, b in zip(edges, edges[1:])], float)


class ListenerSound:
    """Score of a short clip: high for "ừ", "vâng", "dạ", "ờ", low for anything else. Three small convolutions."""

    FRAMES, BANDS = 100, 40

    def __init__(self, path: Path) -> None:
        with np.load(path) as data:
            self._w = {name: data[name].astype(np.float32) for name in data.files}
        mel = 700 * (10 ** (np.linspace(*2595 * np.log10(1 + np.array([60, 7600]) / 700), self.BANDS + 2) / 2595) - 1)
        low, mid, high = (mel[i:len(mel) - 2 + i, None] / (RATE / 512) for i in range(3))
        k = np.arange(257)
        self._mel = np.maximum(0, np.minimum((k - low) / (mid - low), (high - k) / (high - mid)))
        self._window = np.hanning(400)

    def features(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, float) / (np.abs(x).max() + 1e-9)
        x = np.pad(x, (0, max(0, 400 - len(x))))
        frames = np.lib.stride_tricks.sliding_window_view(x, 400)[::160][: self.FRAMES] * self._window
        out = np.full((self.FRAMES, self.BANDS), -3.0)
        out[: len(frames)] = np.log10(np.abs(np.fft.rfft(frames, 512)) ** 2 @ self._mel.T + 1e-3)
        return out

    def __call__(self, x: np.ndarray) -> float:
        h = self.features(x)
        used = (h.max(axis=1) > -2.99).mean()
        for i in range(3):
            if i:
                h = h[: len(h) // 2 * 2].reshape(-1, 2, h.shape[1]).max(axis=1)
            near = np.lib.stride_tricks.sliding_window_view(np.pad(h, ((2, 2), (0, 0))), 5, axis=0)
            h = np.maximum(np.einsum("tck,fck->tf", near, self._w[f"w{i}"], optimize=True) + self._w[f"b{i}"], 0)
        return float(np.concatenate([h.max(axis=0), h.mean(axis=0), [used]]) @ self._w["w"] + self._w["b"])


class BargeIn:
    def __init__(self, source: str, vad=None, listener=None) -> None:
        self.available = source == "external"
        self._vad, self._listener = vad, listener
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
        decay = np.array([-DECAY_DB * np.maximum(lags - d - DELAY_SLACK, 0) for d in range(ECHO_HOPS)])
        early = lags < np.arange(ECHO_HOPS)[:, None] - DELAY_SLACK
        self._decay = 10 ** (np.where(early, -300.0, decay) / 10)
        # With a delay that is measured too long, the real echo is too early and was taken for a person: three times in the first
        # 15 s of speech of a new process on 2026-12-24. Later it is left out again, which keeps more of a person's voice.
        self._cold_decay, self._cold = 10 ** (decay / 10), COLD_HOPS
        self._extra_db, self.wary = 0.0, 0
        self._played = np.zeros(4 * RATE, np.float32)  # ring, indexed by sample number on the monotonic clock
        self._played_to = 0
        if self.available and vad is None:
            try:
                from importlib import resources

                from pipecat.audio.vad.silero import SileroOnnxModel

                self._vad = SileroOnnxModel(str(resources.files("pipecat.audio.vad.data") / "silero_vad.onnx"))
            except Exception as error:
                self._fail(error)
        self._record = None
        if self.available and os.environ.get("HB_BARGE_IN_RECORD"):  # raw sound of both sides, to check on a real robot
            try:
                self._record = open(os.environ["HB_BARGE_IN_RECORD"], "ab", buffering=1 << 16)
            except OSError as error:
                logger.error("Cannot record: {!r}", error)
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
        self.incomplete = False
        self._seen: deque[bool] = deque(maxlen=MAYBE[1])
        self._voiced = self._silent = 0  # windows of the current sound
        self._began = 0  # hop where the speech began
        self._state = "none"
        if self._vad is not None:
            self._vad.reset_states()

    def judged(self, person: bool) -> None:
        """What the last "person" was, known from the transcript."""
        if person:
            self.wary = 0
        else:
            self._extra_db, self.wary = min(self._extra_db + WRONG_DB, WRONG_MOST_DB), WARY_HOPS

    def _keep(self, side: bytes, pcm: bytes, at: float) -> None:
        if self._record is not None:
            try:
                self._record.write(side + struct.pack("<dI", at, len(pcm)) + pcm)
            except OSError as error:
                self._record = None
                logger.error("Recording stopped: {!r}", error)

    def played(self, pcm16k: bytes, at: float) -> None:
        """PCM that the speaker starts to play at `at` (time.monotonic())."""
        self._keep(b"P", pcm16k, at)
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
        self._keep(b"M", pcm16k, at)
        try:
            x = np.frombuffer(pcm16k, np.int16).astype(np.float32) / 32768
            start = round(at * RATE)
            if self._next is not None and abs(start - self._next) > JUMP_S * RATE:
                self.incomplete |= self._state != "none" or any(self._seen)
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
            # Quick for a second, but only after the first echo had time to arrive, and only upwards: an estimate that is too
            # low lets the robot's own voice through.
            step *= np.where((step > 0) & (self._learned > ECHO_HOPS), np.maximum(5 * 0.98 ** (self._learned - ECHO_HOPS), 1), 1)
            self._coupling = np.clip(self._coupling + step, MIN_COUPLING_DB, MAX_COUPLING_DB)

    def _loudest(self, level: np.ndarray) -> np.ndarray:
        """Playback power per band that can be in the room now: with any delay, and with the measured one."""
        self._smooth += 0.2 * (level - self._smooth)
        self._noise = np.minimum(self._noise * 1.003, self._smooth)
        self._loud = np.maximum(self._loud * 0.9995, self._echo[0])
        if self._echo.max() > 1e-3:
            self._cold, self.wary = max(self._cold - 1, 0), max(self.wary - 1, 0)
            self._extra_db = max(self._extra_db - WRONG_FADE, 0.0)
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
        decay = self._cold_decay if self._cold else self._decay
        loudest = np.array([self._echo.max(axis=0), (self._echo * decay[self._delay][:, None]).max(axis=0)])
        return loudest * 10 ** (self._extra_db / 10)

    def _judge(self) -> None:
        window = np.concatenate([self._clean[-2], self._clean[-1]])
        speech = float(np.asarray(self._vad(window, RATE)).reshape(-1)[0])
        yes = speech >= SPEECH and np.abs(window).max() * 32768 >= MIN_PEAK
        if self._state == "person":
            return
        if self._state == "none":
            if yes and not any(self._seen):
                self._began, self._voiced = self._hops - 2, 0
            self._seen.append(yes)
            self._voiced += yes
            if sum(self._seen) >= MAYBE[0]:
                self._state, self._silent = "maybe", 0
            return
        self._voiced += yes
        self._silent = 0 if yes else self._silent + 1
        if self._silent >= QUIET:
            self._state = "none" if self.wary or self._voiced < SHORTEST or self._is_listener() else "person"
            self._seen.clear()
        elif (self._hops - self._began) // 2 >= (LONG_WARY if self.wary else LONG):
            self._state = "person"

    def _is_listener(self) -> bool:
        if self._listener is None:
            return False
        hops = min(self._hops - self._began + 2, len(self._clean))
        try:
            self.score = self._listener(np.concatenate(list(self._clean)[-hops:]))
            return np.isfinite(self.score) and self.score > LISTENER
        except Exception as error:
            self._listener = None
            logger.warning("Listener classifier failed; using the stop rule: {!r}", error)
            return False

    def take_audio(self) -> bytes:
        """What the person said without the echo (PCM s16le, 16 kHz), from PREROLL_S before its start to the last hear().

        The next microphone block continues it without a gap. The last 32 ms may still contain echo.
        """
        count = min(len(self._clean), self._hops - self._began + round(PREROLL_S * RATE / HOP))
        clean = list(self._clean)[len(self._clean) - count:]
        audio = np.concatenate([*clean, *([self._frame[HOP:]] if self._hops else []), self._rest])
        return (np.clip(audio, -1, 32767 / 32768) * 32768).astype("<i2").tobytes()
