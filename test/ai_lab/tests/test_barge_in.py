"""Interrupting the robot: the detector on simulated echo, and pause and stop with a real process as the bridge."""

import asyncio
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "voice"), str(Path(__file__).parent)]

from echo_sim import Echo  # noqa: E402
from hb_voice.barge_in import PREROLL_S, BargeIn  # noqa: E402
from hb_voice.output import LEAD_S, UnitreeSpeakerBridge  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    InterruptionFrame, LLMFullResponseStartFrame, OutputAudioRawFrame, TTSStartedFrame)
from pipecat.processors.frame_processor import FrameDirection  # noqa: E402

RATE = 16000
BLOCK = 640


class LoudnessVad:
    """Stands in for Silero, which does not take noise for speech."""

    def reset_states(self):
        pass

    def __call__(self, x, rate):
        return [[0.9 if np.sqrt(np.mean(x**2)) > 0.01 else 0.0]]


def voice(seconds, seed, rms=0.05):
    """Noise with syllables: 4 Hz loudness and a colour that changes with every syllable."""
    rng = np.random.default_rng(seed)
    out = []
    while sum(map(len, out)) < seconds * RATE:
        n = int(RATE * rng.uniform(0.15, 0.3))
        spectrum = np.fft.rfft(rng.standard_normal(n))
        f = np.fft.rfftfreq(n, 1 / RATE)
        spectrum *= sum(np.exp(-(((f - c) / 200) ** 2)) for c in rng.uniform(250, 4000, 3))
        x = np.fft.irfft(spectrum, n) * np.sin(np.pi * np.arange(n) / n)
        out.append(x / np.sqrt(np.mean(x**2)) * rms)
    return (np.clip(np.concatenate(out)[: int(seconds * RATE)], -1, 1) * 32767).astype(np.int16)


def listen(barge, robot, mic, echo=None, start=1000.0):
    states = []
    for i in range(0, len(mic) - BLOCK, BLOCK):
        at = start + i / RATE
        ahead = robot[i + RATE // 5 : i + RATE // 5 + BLOCK]
        barge.played(ahead.tobytes(), at + 0.2)
        if echo:
            echo.played(at + 0.2, ahead)
        block = echo.mix(at, mic[i : i + BLOCK]) if echo else mic[i : i + BLOCK]
        states.append(barge.hear(block.tobytes(), at))
    return states


class DetectorTest(unittest.TestCase):
    def setUp(self):
        self.robot = voice(20, 1, rms=0.1)
        self.quiet = (np.random.default_rng(5).standard_normal(len(self.robot)) * 15).astype(np.int16)

    def test_own_voice_is_not_a_person_and_a_person_is(self):
        for level in (-40, -20, -10):
            with self.subTest(echo_db=level):
                barge = BargeIn("external", LoudnessVad())
                mic = self.quiet.copy()
                onset = 15 * RATE
                mic[onset : onset + 2 * RATE] += voice(2, 9)
                states = listen(barge, self.robot, mic, Echo(delay_ms=180, level_db=level))
                self.assertNotIn("person", states[: onset // BLOCK])
                heard = states.index("person") * BLOCK / RATE - 15
                self.assertLess(heard, 0.75)  # the speaker is held long before
                self.assertLess(states.index("maybe") * BLOCK / RATE - 15, 0.25)
                audio = np.frombuffer(barge.take_audio(), np.int16).astype(float)
                # Everything from the first sound to the last block is there, after at least half of the preroll.
                self.assertGreaterEqual(len(audio) / RATE, len(states) * BLOCK / RATE - 15 + PREROLL_S / 2)
                end = len(states) * BLOCK
                back = end - onset  # the samples line up when counted from the end
                likeness = np.corrcoef(audio[-back:][: 2 * RATE], mic[onset : onset + 2 * RATE])[0, 1]
                self.assertGreater(likeness, 0.9)

    def test_short_sound(self):
        """A click, a listener sound, a word like "dừng", and no classifier to tell them apart."""
        def broken_listener(_):
            raise RuntimeError("invalid classifier")

        cases = (
            (0.05, -9, False),
            (0.3, 9, False),
            (0.3, -9, True),
            (0.3, None, True),
            (0.3, float("inf"), True),
            (0.3, broken_listener, True),
        )
        for seconds, score, person in cases:
            with self.subTest(seconds=seconds, score=score):
                listener = score if score is None or callable(score) else lambda x: score
                barge = BargeIn("external", LoudnessVad(), listener)
                mic = self.quiet[: 5 * RATE].copy()
                n = int(seconds * RATE)
                sound = (np.random.default_rng(2).standard_normal(n) * 2000).astype(np.int16)
                onset = 3 * RATE
                if seconds == 0.05:
                    mic[onset : onset + n] += sound
                    self.assertNotIn("person", listen(barge, np.zeros_like(self.robot), mic))
                    barge.reset()
                    mic = self.quiet[: 5 * RATE].copy()
                    onset += 256  # Also exercise a click that crosses three VAD windows.
                mic[onset : onset + n] += sound
                states = listen(barge, np.zeros_like(self.robot), mic)
                self.assertIn("maybe", states)
                self.assertEqual("person" in states, person)
                self.assertTrue(barge.available)
                if person:
                    self.assertLess(states.index("person") * BLOCK / RATE - 3, seconds + 0.25)

    def test_reset_starts_over(self):
        barge = BargeIn("external", LoudnessVad())
        self.assertEqual(listen(barge, np.zeros(RATE * 3, np.int16), voice(1, 3))[-1], "person")
        barge.reset()
        self.assertEqual(barge.hear(bytes(2 * BLOCK), 2000.0), "none")
        self.assertLessEqual(len(barge.take_audio()), 2 * BLOCK + 512)  # at most a hop of silence in front

    def test_gap_during_speech_marks_buffer_incomplete(self):
        barge = BargeIn("external", LoudnessVad())
        self.assertIn(barge.hear(voice(0.5, 3).tobytes(), 1.0), ("maybe", "person"))
        self.assertFalse(barge.incomplete)
        barge.hear(voice(0.1, 4).tobytes(), 1.7)
        self.assertTrue(barge.incomplete)
        barge.reset()
        self.assertFalse(barge.incomplete)

    def test_body_microphone_and_broken_detector_are_unavailable(self):
        self.assertFalse(BargeIn("robot").available)

        class Broken(LoudnessVad):
            def __call__(self, x, rate):
                raise RuntimeError("broken")

        barge = BargeIn("external", Broken())
        self.assertTrue(barge.available)
        self.assertEqual(barge.hear(voice(0.2, 3).tobytes(), 1.0), "none")
        self.assertFalse(barge.available)


BRIDGE = """#!{python}
import os, select, signal, sys, time
stop = []
signal.signal(signal.SIGUSR1, lambda *a: stop.append(1))
print("r1_bridge speaker ready:", file=sys.stderr, flush=True)
log = open({log!r}, "ab", buffering=0)
while True:
    if stop:
        stop.clear()
        while select.select([0], [], [], 0)[0] and os.read(0, 65536):
            pass
        open({log!r} + ".stops", "a").write("x")
        if {ack}:
            print("r1_bridge speaker stopped", file=sys.stderr, flush=True)
    if select.select([0], [], [], 0.01)[0]:
        data = os.read(0, 65536)
        if not data:
            break
        log.write(data)
"""


class SpeakerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.log = Path(self.directory.name) / "log"
        self.speaker = self.make()

    def make(self, ack=True):
        bridge = Path(self.directory.name) / "bridge.py"
        bridge.write_text(BRIDGE.format(python=sys.executable, log=str(self.log), ack=ack))
        bridge.chmod(bridge.stat().st_mode | stat.S_IXUSR)
        speaker = UnitreeSpeakerBridge(
            bridge_path=bridge, network_interface="none", response_volume_percent=100, response_gain=1.0,
            speaking_marker_path=Path(self.directory.name) / "speaking", playback_tail_s=0.05)
        speaker.push_frame = AsyncMock()
        speaker.broadcast_frame = AsyncMock()
        speaker.create_task = lambda coroutine, name=None: asyncio.create_task(coroutine)

        async def cancel(task, timeout=None):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        speaker.cancel_task = cancel
        self.played = []
        speaker.set_played_callback(lambda pcm, at: self.played.append((pcm, at)))
        return speaker

    async def asyncTearDown(self):
        await self.speaker._preempt_process()
        self.directory.cleanup()

    async def send(self, *frames):
        for frame in frames:
            await self.speaker.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def say(self, pcm):
        await self.send(LLMFullResponseStartFrame(), TTSStartedFrame())
        for i in range(0, len(pcm), 700):
            await self.send(OutputAudioRawFrame(audio=pcm[i : i + 700], sample_rate=RATE, num_channels=1))

    def written(self):
        return self.log.read_bytes() if self.log.exists() else b""

    async def until(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), end)
            await asyncio.sleep(0.01)

    async def test_hold_and_resume_keep_every_sample(self):
        pcm = np.random.default_rng(0).integers(-9000, 9000, 2 * RATE, np.int16).tobytes()
        await self.say(pcm)
        for _ in range(3):
            await asyncio.sleep(0.25)
            await self.speaker.hold()
            await asyncio.sleep(LEAD_S + 0.05)
            heard, there = self.speaker.heard_s(), len(self.written())
            await asyncio.sleep(0.2)
            self.assertEqual(there, len(self.written()))
            self.assertEqual(heard, self.speaker.heard_s())
            self.assertAlmostEqual(heard, there / 2 / RATE, delta=0.001)
            self.assertTrue(self.speaker._bot_speaking)
            await self.speaker.resume()
        await self.until(lambda: not self.speaker._bot_speaking)
        self.assertEqual(self.written(), pcm)
        self.assertEqual(b"".join(p for p, _ in self.played), pcm)
        self.assertAlmostEqual(self.speaker.heard_s(), 2.0, delta=0.001)

    async def test_pcm_is_never_far_ahead(self):
        await self.say(bytes(4 * RATE))
        start = time.monotonic()
        while time.monotonic() - start < 1:
            await asyncio.sleep(0.05)
            self.assertLessEqual(self.speaker._playback_deadline - time.monotonic(), LEAD_S + 0.01)

    async def test_stop_is_quick_and_the_next_answer_is_complete(self):
        first, late, second = b"\x01\x01" * 2 * RATE, b"\x02\x02" * RATE, b"\x03\x03" * (RATE // 2)
        await self.say(first)
        await asyncio.sleep(0.5)
        begin = time.monotonic()
        await self.speaker.stop_now()
        self.assertLess(time.monotonic() - begin, 0.05)
        self.assertFalse(self.speaker._bot_speaking)
        heard = self.speaker.heard_s()
        self.assertTrue(0.2 < heard < 0.55, heard)
        await self.send(OutputAudioRawFrame(audio=late, sample_rate=RATE, num_channels=1), InterruptionFrame())
        self.assertEqual(heard, self.speaker.heard_s())
        process = self.speaker._process
        await self.say(second)
        await self.until(lambda: self.speaker._bot_speaking)
        await self.until(lambda: not self.speaker._bot_speaking)
        log = self.written()
        self.assertTrue(log.endswith(second))
        self.assertNotIn(b"\x02\x02", log)
        self.assertLess(len(log) - len(second), len(first) // 2)
        self.assertIs(process, self.speaker._process)
        self.assertEqual(Path(str(self.log) + ".stops").read_text(), "x")

    async def test_bridge_that_does_not_confirm_is_replaced(self):
        await self.speaker._preempt_process()
        self.speaker = self.make(ack=False)
        await self.say(bytes(2 * RATE))
        await asyncio.sleep(0.4)
        process = self.speaker._process
        await self.speaker.stop_now()
        second = b"\x03\x03" * (RATE // 4)
        await self.say(second)
        await self.until(lambda: self.written().endswith(second))
        self.assertIsNot(process, self.speaker._process)

    async def test_several_items_of_one_answer_are_one_count(self):
        await self.say(bytes(RATE))
        await asyncio.sleep(0.2)
        await self.say(bytes(RATE))
        await self.until(lambda: self.speaker._bot_speaking)  # it waits for 0.8 s of sound, at most 0.35 s
        await self.until(lambda: not self.speaker._bot_speaking)
        self.assertAlmostEqual(self.speaker.heard_s(), 1.0, delta=0.001)
        await self.say(bytes(RATE // 2))
        await self.until(lambda: self.speaker._bot_speaking)
        await self.until(lambda: not self.speaker._bot_speaking)
        self.assertAlmostEqual(self.speaker.heard_s(), 0.25, delta=0.001)


if __name__ == "__main__":
    unittest.main()
