"""One speed for every voice: the pitch stays, the length follows, and the pieces in which the sound comes do not matter."""
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb_voice.stretch import Stretch  # noqa: E402

RATE = 24000


def tone(seconds=2.0, hertz=200):
    t = np.arange(int(seconds * RATE)) / RATE
    return (8000 * np.sin(2 * np.pi * hertz * t)).astype("<i2").tobytes()


def through(pcm, speed, size):
    stretch = Stretch(speed, RATE)
    return b"".join([stretch.put(pcm[i:i + size]) for i in range(0, len(pcm), size)] + [stretch.end()])


@pytest.mark.parametrize("speed", [0.8, 0.9, 1.1, 1.2])
def test_the_length_follows_and_the_pitch_and_loudness_stay(speed):
    pcm = tone()
    out = np.frombuffer(through(pcm, speed, 9600), "<i2").astype(float)
    assert len(out) == pytest.approx(len(pcm) / 2 / speed, abs=RATE * .04)
    middle = out[RATE // 4:-RATE // 4]
    spectrum = np.abs(np.fft.rfft(middle * np.hanning(len(middle))))
    assert np.argmax(spectrum) * RATE / len(middle) == pytest.approx(200, abs=2)
    assert np.sqrt((middle ** 2).mean()) == pytest.approx(8000 / 2 ** .5, rel=.03)
    assert np.abs(np.diff(middle)).max() < 8000 * 2 * np.pi * 200 / RATE * 1.5      # no clicks where the pieces meet


def test_the_pieces_do_not_matter():
    noise = (np.random.default_rng(1).normal(0, 3000, RATE)).astype("<i2").tobytes()
    assert through(noise, 1.1, 480) == through(noise, 1.1, 9600) == through(noise, 1.1, len(noise))


def test_the_normal_speed_changes_nothing_and_short_sounds_survive():
    assert through(tone(), 1.0, 4800) == tone()
    assert through(b"", 1.2, 2) == b"" and len(through(tone(.01), 1.2, 100)) > 0
