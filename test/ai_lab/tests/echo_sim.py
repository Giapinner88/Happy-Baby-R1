"""Simulated way from the robot speaker to its microphone. Every number here is assumed; none comes from the real robot."""

import numpy as np


def room(rate: int = 16000, rt60_s: float = 0.35, direct: float = 0.5, seed: int = 0) -> np.ndarray:
    """Impulse response of unit energy: small loudspeaker (no bass), direct sound and a decaying room.

    `direct` is the share of the energy in the direct sound.
    """
    rng = np.random.default_rng(seed)
    n = int(rate * rt60_s)
    tail = rng.standard_normal(n) * 10 ** (-3 * np.arange(n) / n)
    tail[: int(0.002 * rate)] = 0
    ir = tail * np.sqrt((1 - direct) / np.sum(tail**2))
    ir[0] = np.sqrt(direct)
    spectrum = np.fft.rfft(ir, 2 * n)
    f = np.fft.rfftfreq(2 * n, 1 / rate)
    spectrum *= (f / 250) ** 2 / np.sqrt(1 + (f / 250) ** 4)
    ir = np.fft.irfft(spectrum)[:n]
    return ir / np.sqrt(np.sum(ir**2))


class Echo:
    """played(t, pcm) for what the speaker gets, mix(t, mic_pcm) -> pcm for what the microphone delivers.

    Mono int16 (array or bytes) in blocks of any size; t in seconds on one clock, for the first sample of the block.
    level_db: echo level relative to the played PCM. delay_ms: all of the way, on top of the room response.
    drift_ms: the delay swings by this much either way over drift_period_s. drive: >0 adds speaker distortion.
    """

    KEEP_S = 6

    def __init__(self, rate=16000, delay_ms=150, level_db=-30.0, ir=None, *, drift_ms=0.0, drift_period_s=60.0,
                 drive=0.0):
        self.rate, self.delay_s, self.gain, self.drive = rate, delay_ms / 1000, 10 ** (level_db / 20), drive
        self.drift_s, self.period_s = drift_ms / 1000, drift_period_s
        self.ir = room(rate) if ir is None else np.asarray(ir, float)
        self.size = self.KEEP_S * rate
        self.echo, self.origin = np.zeros(self.size), None  # origin: sample number of echo[0]

    @staticmethod
    def _samples(pcm):
        return np.frombuffer(pcm, np.int16) if isinstance(pcm, (bytes, bytearray)) else np.asarray(pcm)

    def _shift(self, last: int) -> None:
        move = last - (self.origin + self.size)
        if move > 0:
            keep = self.echo[move:].copy()
            self.echo[:] = 0
            self.echo[: len(keep)] = keep
            self.origin += move

    def played(self, t: float, pcm) -> None:
        x = self._samples(pcm).astype(float) / 32768
        if self.drive > 0:
            x = np.tanh(self.drive * x) / self.drive
        y = np.fft.irfft(np.fft.rfft(x, n := len(x) + len(self.ir)) * np.fft.rfft(self.ir, n), n)
        start = round(t * self.rate)
        if self.origin is None:
            self.origin = start - self.rate
        self._shift(start + n)
        at = start - self.origin
        if at >= 0:
            self.echo[at : at + n] += y * self.gain

    def mix(self, t: float, mic_pcm) -> np.ndarray:
        mic = self._samples(mic_pcm).astype(float)
        if self.origin is not None:
            now = t + np.arange(len(mic)) / self.rate
            delay = self.delay_s + self.drift_s * np.sin(2 * np.pi * now / self.period_s)
            mic = mic + 32768 * np.interp((now - delay) * self.rate - self.origin, np.arange(self.size), self.echo, 0, 0)
        return np.clip(np.round(mic), -32768, 32767).astype(np.int16)
