"""Tests for Unitree speaker playback lifecycle signaling."""

import asyncio
import sys
import tempfile
import time
import unittest
from array import array
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
from pipecat.frames.frames import InterruptionFrame, OutputAudioRawFrame, TTSStartedFrame, TTSStoppedFrame
from pipecat.processors.frame_processor import FrameDirection

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from hb_voice.gate import GateSnapshot  # noqa: E402
from hb_voice.output import UnitreeSpeakerBridge, mode_cue_pcm  # noqa: E402


class _RecordingGate:
    """Gate stand-in whose release can run a callback, like the real fan-out."""

    def __init__(self):
        self.speaking = None
        self.on_release = None
        self.add_callback = Mock()
        self.snapshot = GateSnapshot(coordinator_speaker=True)

    async def set_voice_speaking(self, speaking: bool) -> None:
        self.speaking = speaking
        if not speaking and self.on_release:
            hook, self.on_release = self.on_release, None
            await hook()


class UnitreeSpeakerBridgeTest(unittest.IsolatedAsyncioTestCase):
    """Validate signals required by streaming TTS services."""

    async def test_tts_stop_does_not_clear_buffered_playback(self):
        """TTS generation can stop before queued robot-speaker PCM is silent."""
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "voice_speaking"
            marker.touch()
            speaker = UnitreeSpeakerBridge(
                bridge_path="/does/not/matter",
                network_interface="eth10",
                response_volume_percent=100,
                response_gain=1.0,
                speaking_marker_path=marker,
            )
            speaker._bot_speaking = True
            speaker.push_frame = AsyncMock()
            speaker.broadcast_frame = AsyncMock()

            await speaker.process_frame(
                TTSStoppedFrame(),
                FrameDirection.DOWNSTREAM,
            )
            self.assertTrue(marker.exists())

    async def test_marker_survives_until_estimated_playback_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "voice_speaking"
            marker.touch()
            speaker = UnitreeSpeakerBridge(
                bridge_path="/does/not/matter",
                network_interface="eth10",
                response_volume_percent=100,
                response_gain=1.0,
                speaking_marker_path=marker,
            )
            speaker._marker_refresh_s = 0.01
            speaker._playback_tail_s = 0.01
            speaker._playback_deadline = time.monotonic() + 0.05

            task = asyncio.create_task(speaker._clear_voice_after_idle())
            await asyncio.sleep(0.02)
            self.assertTrue(marker.exists())
            await task
            self.assertFalse(marker.exists())

    async def test_audio_during_release_keeps_one_owner_of_voice_speaking(self):
        """A late PCM chunk must not leave voice_speaking latched with no owner.

        Releasing the flag takes several awaits and the idle task only frees its
        slot afterwards, so audio landing in that window used to set
        voice_speaking back to True while the task that would clear it was
        already returning.  The gate then muted the microphone forever and the
        robot went deaf until the session restarted.
        """
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "voice_speaking"
            gate = _RecordingGate()
            speaker = UnitreeSpeakerBridge(
                bridge_path="/does/not/matter",
                network_interface="eth10",
                response_volume_percent=100,
                response_gain=1.0,
                gate=gate,
                speaking_marker_path=marker,
            )
            speaker._marker_refresh_s = 0.01
            speaker._playback_tail_s = 0.0
            speaker._bot_speaking = True
            speaker.broadcast_frame = AsyncMock()
            speaker._playback_deadline = time.monotonic()  # queued PCM just ran out

            async def audio_lands_mid_release():
                # Exactly what _write_audio does for a chunk that arrives while
                # the flag is being handed back.
                await speaker._mark_voice_speaking(320)

            gate.on_release = audio_lands_mid_release

            task = asyncio.create_task(speaker._clear_voice_after_idle())
            speaker._voice_idle_task = task
            await asyncio.wait_for(task, timeout=2.0)

            self.assertFalse(gate.speaking)
            self.assertIsNone(speaker._voice_idle_task)
            self.assertFalse(marker.exists())

    def test_pcm_bytes_extend_playback_deadline(self):
        speaker = UnitreeSpeakerBridge(
            bridge_path="/does/not/matter",
            network_interface="eth10",
            response_volume_percent=100,
            response_gain=1.0,
        )
        before = time.monotonic()
        speaker._extend_playback_deadline(32000)  # 1 s of 16-kHz mono s16le PCM
        self.assertGreaterEqual(speaker._playback_deadline, before + 0.99)

    def test_speaking_marker_touch_and_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "voice_speaking"
            speaker = UnitreeSpeakerBridge(
                bridge_path="/does/not/matter",
                network_interface="eth10",
                response_volume_percent=100,
                response_gain=1.0,
                speaking_marker_path=marker,
            )
            speaker._touch_speaking_marker()
            self.assertTrue(marker.exists())
            speaker._clear_speaking_marker()
            self.assertFalse(marker.exists())

    def test_mode_cues_are_local_and_have_distinct_directions(self):
        enabled = mode_cue_pcm(True)
        disabled = mode_cue_pcm(False)
        self.assertEqual(len(enabled), len(disabled))
        self.assertGreater(len(enabled), 0)
        self.assertNotEqual(enabled, disabled)

    async def test_mode_cue_respects_speaker_gate(self):
        gate = Mock()
        gate.add_callback = Mock()
        gate.snapshot = GateSnapshot(coordinator_speaker=True)
        speaker = UnitreeSpeakerBridge(
            bridge_path="/does/not/matter",
            network_interface="eth10",
            response_volume_percent=100,
            response_gain=1.0,
            gate=gate,
        )
        speaker._write_audio = AsyncMock()
        self.assertTrue(await speaker.play_mode_cue(True))
        speaker._write_audio.assert_awaited_once()

        gate.snapshot = GateSnapshot(coordinator_speaker=False)
        self.assertFalse(await speaker.play_mode_cue(False))
        speaker._write_audio.assert_awaited_once()

    async def test_high_level_speaker_reservation_defers_and_resumes_tts(self):
        gate = Mock()
        gate.add_callback = Mock()
        gate.snapshot = GateSnapshot(coordinator_speaker=False)
        speaker = UnitreeSpeakerBridge(
            bridge_path="/does/not/matter",
            network_interface="eth10",
            response_volume_percent=100,
            response_gain=1.0,
            gate=gate,
        )
        frame = OutputAudioRawFrame(audio=b"\x00" * 320, sample_rate=16000, num_channels=1)

        await speaker._write_audio(frame)
        self.assertEqual([frame], list(speaker._deferred_audio))

        speaker._write_audio_locked = AsyncMock()
        gate.snapshot = GateSnapshot(coordinator_speaker=True)
        await speaker._on_gate_change(
            GateSnapshot(coordinator_speaker=False), gate.snapshot
        )

        speaker._write_audio_locked.assert_awaited_once_with(frame)
        self.assertFalse(speaker._deferred_audio)


class PlaybackTest(unittest.IsolatedAsyncioTestCase):
    """What the speaker gets, with a bridge that only notes it. One second of sound has 32000 bytes."""

    async def asyncSetUp(self):
        self.gate = _RecordingGate()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.speaker = UnitreeSpeakerBridge(bridge_path="/none", network_interface="eth10", response_volume_percent=100, response_gain=1.0,
                                            gate=self.gate, speaking_marker_path=Path(folder.name) / "voice_speaking")
        self.speaker.push_frame, self.speaker.broadcast_frame = AsyncMock(), AsyncMock()
        self.tasks, self.written = [], []

        def create_task(work, *_):
            self.tasks.append(asyncio.ensure_future(work))
            return self.tasks[-1]

        async def cancel_task(task):
            task.cancel()
        self.speaker.create_task, self.speaker.cancel_task = create_task, cancel_task
        stdin = Mock(write=lambda audio: self.written.append((time.monotonic(), audio)), drain=AsyncMock())
        self.speaker._ensure_process = AsyncMock(return_value=Mock(stdin=stdin, returncode=None))

        class Same:
            async def resample(self, audio, *_):
                return audio
        self.speaker._resampler = Same()

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def frame(self, frame):
        await self.speaker.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def sound(self, samples):
        await self.frame(OutputAudioRawFrame(audio=np.asarray(samples, np.int16).tobytes(), sample_rate=16000, num_channels=1))

    def holes(self):
        ends, out = None, []
        for at, audio in self.written:
            if ends is not None and at > ends + .02:
                out.append(round(at - ends, 2))
            ends = max(at, ends or 0) + len(audio) / 32000
        return out

    async def test_a_slow_start_of_the_voice_makes_no_hole(self):
        """01:04:20: 0.4 s of sound, then nothing for 0.6 s."""
        began = time.monotonic()
        await self.frame(TTSStartedFrame())
        await self.sound([5000] * 6400)
        await asyncio.sleep(.62)
        await self.sound([5000] * 16000)
        await self.frame(TTSStoppedFrame())
        await asyncio.sleep(.6)
        self.assertEqual(self.holes(), [])
        self.assertLess(self.written[0][0] - began, .4)

    async def test_enough_sound_starts_at_once(self):
        for whole, count in ((False, 14000), (True, 3200)):
            await self.asyncSetUp()
            began = time.monotonic()
            await self.frame(TTSStartedFrame())
            await self.sound([5000] * count)
            if whole:
                await self.frame(TTSStoppedFrame())
            await asyncio.sleep(.1)
            self.assertLess(self.written[0][0] - began, .08)

    async def take(self, seconds):
        old, self.gate.snapshot = self.gate.snapshot, GateSnapshot(coordinator_speaker=False)
        await self.speaker._on_gate_change(old, self.gate.snapshot)
        await asyncio.sleep(seconds)
        old, self.gate.snapshot = self.gate.snapshot, GateSnapshot(coordinator_speaker=True)
        await self.speaker._on_gate_change(old, self.gate.snapshot)

    async def gate_to(self, **values):
        old, self.gate.snapshot = self.gate.snapshot, GateSnapshot(coordinator_speaker=True, **values)
        await self.speaker._on_gate_change(old, self.gate.snapshot)

    def loud(self, since=0):
        return {int(value) for value in np.frombuffer(b"".join(audio for _, audio in self.written[since:]), np.int16)}

    async def answer(self, level, count=16000):
        await self.frame(TTSStartedFrame())
        await self.sound([level] * count)
        await self.frame(TTSStoppedFrame())
        await asyncio.sleep(.1)

    async def test_hands_free_switched_off_by_f1_silences_the_robot(self):
        """2026-12-29 13:15:05: F1 closed only the microphone, and the answer went on for five seconds."""
        await self.gate_to(conv_mode=True, remote_alive=True)
        await self.answer(5000, 64000)
        self.assertEqual(self.loud(), {5000})
        await self.gate_to(remote_alive=True)
        self.assertIs(self.gate.speaking, False)
        self.assertTrue(await self.speaker.play_mode_cue(False))
        before = len(self.written)
        await self.frame(InterruptionFrame())  # comes after the cue was queued
        await self.sound([5000] * 3200)  # the rest of that answer
        await self.answer(6000)  # the result of a search that still ran
        await asyncio.sleep(.8)
        cue = b"".join(audio for _, audio in self.written[before:])
        self.assertEqual(len(cue), len(mode_cue_pcm(False, sample_rate=16000)))
        self.assertFalse({5000, 6000} & self.loud(before))

        await self.frame(TTSStartedFrame())  # still an answer from before the button
        before = len(self.written)
        await self.gate_to(remote_alive=True, ptt=True)
        await self.sound([6000] * 3200)
        await self.gate_to(remote_alive=True)
        await self.answer(7000)
        self.assertEqual(self.loud(before), {7000})
        await self.answer(8000)  # what comes later is heard as before
        await asyncio.sleep(1.2)
        self.assertEqual(self.loud(before), {7000, 8000})

    async def test_hands_free_again_brings_the_voice_back(self):
        await self.gate_to(conv_mode=True, remote_alive=True)
        await self.gate_to(remote_alive=True)
        await self.gate_to(conv_mode=True, remote_alive=True)
        await self.answer(5000)
        self.assertEqual(self.loud(), {5000})

    async def test_a_lost_remote_does_not_cut_the_answer(self):
        await self.gate_to(conv_mode=True, remote_alive=True)
        await self.answer(5000, 32000)
        before = len(self.written)
        await self.gate_to()
        await asyncio.sleep(.5)
        self.assertGreater(len(self.written), before)
        await self.answer(6000)
        self.assertFalse(self.speaker._muted)

    async def test_a_long_reservation_of_the_speaker_does_not_end_the_silence(self):
        await self.gate_to(conv_mode=True, remote_alive=True)
        await self.gate_to(remote_alive=True)
        with patch("hb_voice.output.RESUME_LIMIT_S", .05):
            await self.take(.1)
        await self.sound([5000] * 3200)
        await self.answer(6000)
        self.assertEqual(self.written, [])

    async def test_after_the_battery_warning_it_begins_the_clause_again(self):
        """Clauses of 0.6 s, each with a loudness of its own, with 0.12 s of silence between them."""
        clauses = [[2000 + 1000 * number] * 9600 + [0] * 1920 for number in range(4)]
        await self.frame(TTSStartedFrame())
        await self.sound(sum(clauses, []))
        await self.frame(TTSStoppedFrame())
        await asyncio.sleep(1.1)  # in the second clause
        await self.take(.3)
        before = len(self.written)
        await asyncio.sleep(2.4)
        again = np.frombuffer(b"".join(audio for _, audio in self.written[before - 0:]), np.int16)
        loud = [int(value) for value in again if value]
        self.assertEqual(sorted(set(loud)), [3000, 4000, 5000])
        self.assertEqual([loud.count(value) for value in (3000, 4000, 5000)], [9600] * 3)  # the whole clause, nothing lost or twice

    async def test_after_a_long_time_the_rest_is_dropped(self):
        with patch("hb_voice.output.RESUME_LIMIT_S", .2):
            await self.frame(TTSStartedFrame())
            await self.sound([5000] * 32000)
            await self.frame(TTSStoppedFrame())
            await asyncio.sleep(.3)
            await self.take(.3)
            before = len(self.written)
            await asyncio.sleep(.3)
        self.assertEqual(len(self.written), before)


class UnitreeSpeakerGainTest(unittest.TestCase):
    """Digital gain must never wrap int16, and unity/attenuation stay exact."""

    @staticmethod
    def _run(gain, samples):
        speaker = UnitreeSpeakerBridge(
            bridge_path="/does/not/matter",
            network_interface="eth10",
            response_volume_percent=100,
            response_gain=gain,
        )
        out = array("h")
        out.frombytes(speaker._apply_gain(array("h", samples).tobytes()))
        return list(out)

    def test_unity_and_attenuation_are_unchanged(self):
        samples = [-32768, -1000, 0, 1001, 32767]
        self.assertEqual(self._run(1.0, samples), samples)
        self.assertEqual(self._run(0.5, samples), [-16384, -500, 0, 500, 16383])

    def test_double_gain_is_exact_below_the_knee(self):
        samples = [-11000, -100, 0, 100, 11000]
        self.assertEqual(self._run(2.0, samples), [2 * x for x in samples])

    def test_double_gain_limits_peaks_monotonically_without_wrap(self):
        samples = list(range(-32768, 32768, 7)) + [32767]
        out = self._run(2.0, samples)
        self.assertTrue(all(a <= b for a, b in zip(out, out[1:])))
        self.assertTrue(all(-32767 <= y <= 32767 for y in out))
        # Never quieter than the input, apart from a few LSB right at full scale.
        self.assertTrue(all(abs(y) >= 0.999 * abs(x) - 1 for x, y in zip(samples, out)))
        self.assertGreater(out[-1], 32000)


if __name__ == "__main__":
    unittest.main()
