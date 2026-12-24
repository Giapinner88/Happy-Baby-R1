import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import turn_report  # noqa: E402


def line(clock, message):
    return f"x bash[1]: 2026-01-05 {clock} | INFO     | hb_voice.fake:f:1 - {message}\n"


def mark(clock, turn, metric):
    return line(clock, f"VOICE_LATENCY turn={turn} kind=chat metric={metric} ms=1.0")


def ended(clock, turn, silence="1.00"):
    return [line(clock, f"Turn ended after {silence}s of silence, complete=0.5"),
            line(clock, f"VOICE_LATENCY turn={turn} event=turn_stopped")]


def heard(clock, utc, role, text):
    return line(clock, f"Transcript: [2026-01-05T{utc}+00:00] {role}: {text}")


LOG = [
    *ended("10:00:01.000", 1),
    mark("10:00:02.000", 1, "turn_to_first_audio_ms"),
    # prepared during the silence of the next turn, printed before its "Turn ended"
    line("10:00:09.800", "KB002 hands over after 800ms: action"),
    *ended("10:00:10.000", 2),
    line("10:00:10.500", "Calling function [find_and_point:call_1] with arguments {'query': 'quả bóng'}"),
    mark("10:00:12.000", 2, "turn_to_first_audio_ms"),
    heard("10:00:12.100", "03:00:10.010", "user", "tìm quả bóng"),
    line("10:00:30.000", "Sending tool result to OpenAI Realtime for tool_call_id=call_1"),
    heard("10:00:35.000", "03:00:11.000", "assistant", "Để mình tìm."),
    heard("10:00:36.000", "03:00:31.000", "assistant", "Mình chưa thấy."),
    *ended("10:01:00.000", 3),
    line("10:01:00.500", "The person went on: answer withdrawn, confirmed=True"),
    *ended("10:01:05.000", 4),
    heard("10:01:06.000", "03:01:00.010", "user", "kể chuyện đi"),
]


class TurnReportTest(unittest.TestCase):
    def test_preparation_and_merged_turns(self):
        turns, _ = turn_report.parse(LOG)
        self.assertEqual(len(turns), 3)
        first, second, third = turns
        self.assertIsNone(first["kb"])
        self.assertEqual(second["kb"]["seconds"], 0.8)
        self.assertEqual(second["user"], "tìm quả bóng")
        self.assertEqual(turn_report.span(second["spoke"], second["audio"]), "3.00")
        self.assertEqual(turn_report.span(second["spoke"], second["answer"][0]), "22.00")
        self.assertEqual(third["user"], "kể chuyện đi")
        self.assertIsNotNone(third["merged"])
        self.assertIsNone(third["audio"])
        text = turn_report.report(LOG)
        self.assertIn("chuẩn bị trong lúc chờ: KB002 (không cộng) | 0.80", text)
        self.assertIn(turn_report.NA, text)

    def test_search_run_table(self):
        events = [(0.0, "REST_ARMS", {}), (0.5, "CAPTURED_VIEW", {"head_yaw_deg": 0}),
                  (1.5, "OBSERVATION", {"observation": {
                      "decision": "not_found", "gate_status": "no_candidate", "verifier_status": "skipped",
                      "class_supported": True, "target_class": "laptop", "detector_ms": 200, "verifier_ms": 0, "image_sha256": "a"}}),
                  (1.6, "SCAN_VIEW", {}), (1.7, "BODY_TURN_COMMAND", {}), (3.7, "SETTLE_SAMPLE", {}),
                  (4.2, "BODY_TURN_RESULT", {}), (4.5, "CAPTURED_VIEW", {"head_yaw_deg": 40}),
                  (6.5, "OBSERVATION", {"observation": {"decision": "selected", "class_supported": True, "target_class": None,
                                                        "detector_ms": 1500, "image_sha256": "b"}})]
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "20260105T030011000000Z_voice"
            run.mkdir()
            (run / "events.jsonl").write_text(
                "".join(json.dumps(dict(data, time_s=t, state=s)) + "\n" for t, s, data in events), encoding="utf-8")
            (run / "resolved_config.json").write_text(json.dumps({"query": "quả bóng"}), encoding="utf-8")
            text = turn_report.report(LOG, tmp)
        self.assertIn("| 1 (đầu 0°) | không quay | chưa có mốc | 0.50 (gồm ổn định) | YOLO 0.20 | bỏ qua | 1.00 |", text)
        self.assertIn("| 2 (đầu 40°) | 2.00 | 0.50 | 0.30 | Qwen 1.50 | chưa có mốc | 2.00 | selected |", text)


if __name__ == "__main__":
    unittest.main()
