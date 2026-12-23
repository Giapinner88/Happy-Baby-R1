"""Hands-free turns must end without the user saying something else (2026-12-14).

On the robot "Bạn hãy tìm và bước tới cái bình cứu hỏa" (11:21:57) was only
answered at 11:23:15, after "Xin chào bạn": OpenAI had sent speech_started,
then the noise gate closed 1.5 s after the last loud chunk and stopped sending
audio, so Semantic VAD never received the silence it ends a turn on.  The fix
sends digital silence after speech while the server turn is open (<= 9 s).
These are offline checks of the gate; the VAD timing itself is OpenAI's.
"""

import struct
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from pipecat.frames.frames import InputAudioRawFrame  # noqa: E402

from hb_voice import input as mic_input  # noqa: E402
from hb_voice.input import HANDS_FREE_HANGOVER_S, HANDS_FREE_SILENCE_TAIL_S, UnitreeMicBridge  # noqa: E402

APP = (HB_ROOT / "voice" / "hb_voice" / "app.py").read_text(encoding="utf-8")


def chunk(peak):
    audio = struct.pack("<h", peak) * 960
    return InputAudioRawFrame(audio=audio, sample_rate=24000, num_channels=1), audio


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SilenceTailTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patcher = patch.object(mic_input.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bridge = UnitreeMicBridge(
            bridge_path="/opt/hb/r1_bridge", network_interface="eth10", min_speech_peak=500
        )
        self.server_open = False
        self.bridge.set_server_turn_probe(lambda: self.server_open)

    def feed(self, peak, advance=0.1):
        self.clock.now += advance
        frame, audio = chunk(peak)
        return self.bridge._hands_free_frames(frame, audio)

    def speak_then_go_quiet(self):
        self.assertEqual(1, len(self.feed(3000)))  # speech passes
        self.server_open = True  # OpenAI: speech_started
        self.clock.now += HANDS_FREE_HANGOVER_S + 0.01  # hangover over

    def test_silence_follows_speech_while_the_server_turn_is_open(self):
        self.speak_then_go_quiet()
        sent = self.feed(5, advance=0.0)  # quiet room / transmitter noise gate
        self.assertEqual(1, len(sent))
        self.assertEqual(bytes(len(sent[0].audio)), sent[0].audio)  # zeros, not the noise

    def test_silence_stops_once_openai_ends_the_turn(self):
        self.speak_then_go_quiet()
        self.assertTrue(self.feed(5, advance=0.0))
        self.server_open = False  # OpenAI: speech_stopped
        self.assertEqual([], self.feed(5))
        self.assertEqual([], self.feed(5))

    def test_silence_is_bounded_even_if_the_turn_never_closes(self):
        self.speak_then_go_quiet()
        self.assertTrue(self.feed(5, advance=0.0))
        self.clock.now += HANDS_FREE_SILENCE_TAIL_S
        self.assertEqual([], self.feed(5))

    def test_noise_without_speech_still_never_reaches_openai(self):
        for _ in range(50):
            self.assertEqual([], self.feed(400))  # under the 500 speech floor

    def test_robot_reply_ends_the_tail(self):
        self.speak_then_go_quiet()
        self.assertTrue(self.feed(5, advance=0.0))
        self.bridge._reset_hands_free_gate()  # mic muted for the robot's reply
        self.assertEqual([], self.feed(5))

    def test_app_wires_the_server_turn_probe(self):
        self.assertIn("mic_processor.set_server_turn_probe(lambda: llm._open_server_turn)", APP)
        self.assertIn("mic_processor.set_hands_free_noise_gate(config.hands_free_noise_gate)", APP)


class ExternalMicUngatedTest(unittest.TestCase):
    """robot_mic mode (default since 2026-12-14): the clean BOYALINK mic is not gated."""

    def bridge(self, source):
        bridge = UnitreeMicBridge(
            bridge_path="/opt/hb/r1_bridge", network_interface="eth10", min_speech_peak=500
        )
        bridge._source_name = source
        bridge.set_hands_free_noise_gate("robot_mic")
        return bridge

    def test_external_mic_streams_everything_including_silence(self):
        bridge = self.bridge(mic_input.ALSA_SOURCE)
        for peak in (0, 5, 400, 3000, 0):
            frame, audio = chunk(peak)
            self.assertEqual([frame], bridge._hands_free_frames(frame, audio))

    def test_robot_mic_noise_is_still_gated(self):
        bridge = self.bridge(mic_input.ROBOT_MIC_SOURCE)
        frame, audio = chunk(400)
        self.assertEqual([], bridge._hands_free_frames(frame, audio))

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bridge(mic_input.ALSA_SOURCE).set_hands_free_noise_gate("sometimes")

    def test_checked_in_tuning_selects_robot_mic_only(self):
        tuning = (HB_ROOT / "voice" / "config" / "tuning.yaml").read_text(encoding="utf-8")
        self.assertIn('hands_free_noise_gate: "robot_mic"', tuning)


if __name__ == "__main__":
    unittest.main()
