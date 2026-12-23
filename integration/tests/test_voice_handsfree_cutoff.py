"""F1 switching hands-free off mid-sentence must answer it, not hang (2026-12-08).

On the robot the user's turn stayed open for 70 s: server VAD had sent
speech_started, F1 disabled server VAD and closed the mic, so speech_stopped
never came and Pipecat kept the user "speaking" (tool results held too) until
hands-free was turned back on.  Offline checks of each link of the fix.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from pipecat.frames.frames import UserStoppedSpeakingFrame  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection  # noqa: E402
from pipecat.services.openai.realtime import events  # noqa: E402
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService  # noqa: E402

from hb_voice.app import ServerTurnRealtimeLLMService  # noqa: E402
from hb_voice.input import UnitreeMicBridge  # noqa: E402

APP = (HB_ROOT / "voice" / "hb_voice" / "app.py").read_text(encoding="utf-8")


def realtime(*, turn_detection):
    service = ServerTurnRealtimeLLMService(
        api_key="offline-test-only",
        guard_gesture_text=False,
        settings=OpenAIRealtimeLLMService.Settings(
            model="gpt-realtime-2.1",
            system_instruction="offline test",
            session_properties=events.SessionProperties(
                output_modalities=["text"],
                audio=events.AudioConfiguration(
                    input=events.AudioInput(turn_detection=turn_detection)
                ),
            ),
        ),
    )
    service.push_frame = AsyncMock()
    service.broadcast_frame = AsyncMock()
    service.broadcast_interruption = AsyncMock()
    service.send_client_event = AsyncMock()
    return service


class OpenServerTurnTrackingTest(unittest.IsolatedAsyncioTestCase):
    async def test_speech_started_opens_and_speech_stopped_closes(self):
        service = realtime(turn_detection=None)
        service._truncate_current_audio_response = AsyncMock()
        await service._handle_evt_speech_started(object())
        self.assertTrue(service._open_server_turn)
        await service._handle_evt_speech_stopped(object())
        self.assertFalse(service.take_open_server_turn())

    async def test_take_reports_an_open_turn_once(self):
        service = realtime(turn_detection=None)
        service._truncate_current_audio_response = AsyncMock()
        await service._handle_evt_speech_started(object())
        self.assertTrue(service.take_open_server_turn())
        self.assertFalse(service.take_open_server_turn())


class ManualModeCommitTest(unittest.IsolatedAsyncioTestCase):
    async def test_user_stopped_in_manual_mode_commits_and_asks_for_an_answer(self):
        # The path the fix relies on: in PTT (turn_detection=False) a
        # UserStoppedSpeakingFrame commits the buffered audio and creates a
        # response.  Pinned because a Pipecat upgrade could change it.
        service = realtime(turn_detection=False)
        await service._handle_user_stopped_speaking(UserStoppedSpeakingFrame())
        sent = [type(call.args[0]) for call in service.send_client_event.await_args_list]
        self.assertEqual(
            [events.InputAudioBufferCommitEvent, events.ResponseCreateEvent], sent
        )


class MicBridgeCommitTest(unittest.IsolatedAsyncioTestCase):
    async def test_cut_off_turn_is_closed_like_a_select_release(self):
        bridge = UnitreeMicBridge(bridge_path="/opt/hb/r1_bridge", network_interface="eth10")
        bridge.push_frame = AsyncMock()
        await bridge.commit_interrupted_hands_free_turn()
        frame, direction = bridge.push_frame.await_args.args
        self.assertIsInstance(frame, UserStoppedSpeakingFrame)
        self.assertIs(FrameDirection.DOWNSTREAM, direction)


class SyncConversationModeOrderTest(unittest.TestCase):
    """sync_conversation_mode lives inside run_bot; check its order statically."""

    def body(self):
        return APP.split("async def sync_conversation_mode", 1)[1].split(
            "async def sync_gesture_dev_mode", 1
        )[0]

    def test_open_turn_is_not_cleared_before_commit(self):
        body = self.body()
        self.assertIn("llm.take_open_server_turn()", body)
        self.assertIn("if not requested and not commit_open_turn:", body)

    def test_commit_happens_after_the_session_is_in_manual_mode(self):
        body = self.body()
        settings = body.index("LLMUpdateSettingsFrame")
        mode = body.index("await mic_processor.set_conversation_mode(vad_ready)")
        commit = body.index("await mic_processor.commit_interrupted_hands_free_turn()")
        self.assertLess(settings, commit)
        self.assertLess(mode, commit)


if __name__ == "__main__":
    unittest.main()
