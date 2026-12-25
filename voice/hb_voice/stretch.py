"""Speech faster or slower at the same pitch (WSOLA). It works on the sound itself, so it fits every voice and also the sentences that are
kept as sound: another speed never means paying for them again."""

from __future__ import annotations

import numpy as np

SLOWEST, FASTEST = 0.8, 1.25


class Stretch:
    """One sentence, in pieces as they come: put() gives what is ready, end() the rest."""

    def __init__(self, speed: float, rate: int) -> None:
        self.speed = min(max(speed, SLOWEST), FASTEST)
        self._hop = rate * 15 // 1000          # half a window: 15 ms, new sound per step
        self._seek = rate * 8 // 1000          # how far the next piece may lie from its place, to fit the wave before it
        self._fade = (0.5 - 0.5 * np.cos(np.pi * (np.arange(self._hop) + 0.5) / self._hop)).astype(np.float32)
        self._sound = np.zeros(0, np.float32)
        self._gone = 0                         # samples that were dropped in front of _sound
        self._step = 0
        self._tail: np.ndarray | None = None   # how the last piece goes on; the next one is faded into it

    def put(self, pcm: bytes) -> bytes:
        if self.speed == 1.0:
            return pcm
        self._sound = np.concatenate([self._sound, np.frombuffer(pcm, "<i2").astype(np.float32)])
        return self._ready()

    def end(self) -> bytes:
        if self.speed == 1.0:
            return b""
        total = self._gone + len(self._sound)
        self._sound = np.concatenate([self._sound, np.zeros(2 * self._hop + 2 * self._seek, np.float32)])
        out = self._ready(total)
        self.__init__(self.speed, self._hop * 1000 // 15)
        return out

    def _ready(self, total: int | None = None) -> bytes:
        hop, seek, out = self._hop, self._seek, []
        while True:
            place = round(self._step * hop * self.speed)
            if total is not None and place >= total:
                break
            first = max(place - seek, 0) if self._step else 0
            last = place + seek if self._step else 0
            if last + 2 * hop > self._gone + len(self._sound):
                break
            start = first - self._gone
            if self._tail is not None:
                area = self._sound[start:last - self._gone + hop]
                fit = np.correlate(area, self._tail, "valid")
                power = np.cumsum(np.concatenate([[0.0], area.astype(np.float64) ** 2]))
                start += int(np.argmax(fit / np.sqrt(power[hop:] - power[:-hop] + 1e4)))
            piece = self._sound[start:start + 2 * hop]
            out.append(piece[:hop] if self._tail is None else self._tail * (1 - self._fade) + piece[:hop] * self._fade)
            self._tail = piece[hop:].copy()
            self._step += 1
            drop = max(round(self._step * hop * self.speed) - seek, 0) - self._gone
            if drop > 0:
                self._sound, self._gone = self._sound[drop:], self._gone + drop
        return np.clip(np.concatenate(out), -32768, 32767).astype("<i2").tobytes() if out else b""
