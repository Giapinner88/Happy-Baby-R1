"""One turn must be traceable from button release to first PCM, without spoken content."""
import importlib.util
import json
from pathlib import Path
import re
import unittest
from unittest.mock import AsyncMock, patch

from loguru import logger
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

from hb_voice.gesture_response import GestureResponseGuard
from hb_voice.latency import TurnLatencyTracker
from hb_voice.tts import ResilientElevenLabsTTSService

TOOL = Path(__file__).resolve().parents[1] / "tools/analyze_latency.py"
spec = importlib.util.spec_from_file_location("analyze_latency", TOOL)
analyze = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analyze)


def turn(number, ms=None, kind="chat"):
    lines = ["VOICE_LATENCY turn=%d event=turn_stopped" % number]
    if ms is not None:
        lines.append("VOICE_LATENCY turn=%d kind=%s metric=turn_to_first_audio_ms ms=%.1f" % (number, kind, ms))
    return lines


class AnalyzeTest(unittest.TestCase):
    def test_p95_uses_nearest_rank(self):
        self.assertEqual(20, analyze.summarize([float(v) for v in range(1, 22)])["p95_ms"])
        self.assertEqual(19, analyze.summarize([float(v) for v in range(1, 21)])["p95_ms"])
        self.assertEqual(7, analyze.summarize([7.0])["p95_ms"])

    def test_turns_without_audio_are_counted(self):
        result = analyze.analyze(turn(1, 500) + turn(2) + turn(3, 700), minimum=1)
        self.assertEqual({"sessions": 1, "turns": 3, "with_audio": 2, "missing_audio": 1, "duplicates": 0},
                         result["turns"])

    def test_restart_with_the_same_turn_id_is_another_turn(self):
        result = analyze.analyze(turn(1, 500) + turn(1) + turn(2, 900), minimum=1)
        self.assertEqual(2, result["turns"]["sessions"])
        self.assertEqual(3, result["turns"]["turns"])
        self.assertEqual(1, result["turns"]["missing_audio"])

    def test_duplicate_line_is_not_a_second_sample(self):
        lines = turn(1, 500)
        result = analyze.analyze(lines + lines[1:], minimum=1)
        self.assertEqual(1, result["chat"]["count"])
        self.assertEqual(1, result["turns"]["duplicates"])


class _Base:
    async def _handle_evt_text_delta(self, evt):
        pass


class _Guarded(GestureResponseGuard, _Base):
    pass


class TraceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lines = []
        sink = logger.add(lambda message: self.lines.append(message.record["message"]), level="INFO")
        self.addCleanup(logger.remove, sink)
        self.now = 100.0
        clock = patch("hb_voice.latency.time.monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.tracker = TurnLatencyTracker()

    def metrics(self):
        found = (re.search(r"metric=(\w+) ms=([0-9.]+)", line) for line in self.lines)
        return [(m.group(1), float(m.group(2))) for m in found if m]

    def tts(self):
        return ResilientElevenLabsTTSService(
            api_key="test", latency_tracker=self.tracker,
            settings=ResilientElevenLabsTTSService.Settings(voice="voice"))

    async def test_release_to_commit_is_reported_once_per_turn(self):
        self.tracker.note_release()
        self.now += 0.25
        self.tracker.start_turn()
        self.now += 1
        self.tracker.start_turn()  # hands-free turn: no button, so no invented value
        self.assertEqual([("release_to_commit_ms", 250.0)], self.metrics())

    async def test_guard_and_tts_stages_are_ordered_and_hold_no_text(self):
        guard = _Guarded(latency_tracker=self.tracker)
        tts = self.tts()
        self.tracker.start_turn()
        event = type("Delta", (), {"response_id": "r", "delta": "bí mật"})()
        with patch.object(ElevenLabsTTSService, "_send_text", new_callable=AsyncMock), \
                patch.object(ElevenLabsTTSService, "append_to_audio_context", new_callable=AsyncMock):
            self.now += 0.1
            await guard._handle_evt_text_delta(event)
            self.now += 0.1
            await tts._send_text("bí mật", "ctx")
            self.now += 0.1
            await tts.append_to_audio_context("ctx", object())
            await tts.append_to_audio_context("ctx", object())
        self.assertEqual(["first_model_text", "first_text_released", "first_tts_text_sent", "first_tts_pcm"],
                         [name for name, _ in self.metrics()])
        self.assertEqual([100.0, 100.0, 200.0, 300.0], [round(ms, 1) for _, ms in self.metrics()])
        self.assertNotIn("bí mật", json.dumps(self.lines, ensure_ascii=False))

    async def test_held_text_is_not_reported_as_released(self):
        guard = _Guarded(guard_gesture_text=True, latency_tracker=self.tracker)
        self.tracker.start_turn()
        await guard._handle_evt_text_delta(type("Delta", (), {"response_id": "r", "delta": "x"})())
        self.assertEqual(["first_model_text"], [name for name, _ in self.metrics()])

    async def test_late_packet_of_a_retired_context_is_not_first_pcm(self):
        tts = self.tts()
        tts._retire_context("old")
        self.tracker.start_turn()
        with patch.object(ElevenLabsTTSService, "append_to_audio_context", new_callable=AsyncMock):
            await tts.append_to_audio_context("old", object())
            await tts.append_to_audio_context("old", None)
        self.assertEqual([], self.metrics())


if __name__ == "__main__":
    unittest.main()
