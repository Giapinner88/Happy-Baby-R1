"""ElevenLabs stalls must not hold tool results or keep a dead socket (2026-12-08).

Offline: the ElevenLabs websocket is a fake that accepts sends and never answers,
which is what the robot saw during Wi-Fi loss (no audio, no isFinal).  The frames
run through Pipecat's real TTS queueing, pause and timeout machinery.
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from pipecat.frames.frames import (  # noqa: E402
    DataFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.tests.utils import run_test  # noqa: E402
from websockets.protocol import State  # noqa: E402

from hb_voice import tts as tts_module  # noqa: E402
from hb_voice.tts import ResilientElevenLabsTTSService  # noqa: E402


class ToolResultStandIn(DataFrame):
    """A downstream frame queued behind the reply, like FunctionCallResultFrame."""


class SilentSocket:
    """Accepts every send, never delivers a message."""

    state = State.OPEN

    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(json.loads(message))


class StallingElevenLabs(ResilientElevenLabsTTSService):
    def __init__(self, **kwargs):
        super().__init__(
            api_key="offline-test-only",
            settings=ResilientElevenLabsTTSService.Settings(voice="voice"),
            stop_frame_timeout_s=0.3,
            **kwargs,
        )
        self.recover_connection = AsyncMock(return_value=True)

    async def _connect(self):
        self._websocket = SilentSocket()

    async def _disconnect(self):
        self._websocket = None


def reply(text="Mình sẽ tìm người mặc áo đỏ nhé. "):
    return [LLMFullResponseStartFrame(), LLMTextFrame(text), LLMFullResponseEndFrame()]


class StalledReplyTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_result_is_not_held_behind_a_reply_that_never_played(self):
        service = StallingElevenLabs()
        down, _ = await asyncio.wait_for(
            run_test(service, frames_to_send=[*reply(), ToolResultStandIn()]),
            timeout=5.0,
        )
        self.assertIn(ToolResultStandIn, [type(frame) for frame in down])
        service.recover_connection.assert_awaited_once()

    async def test_stall_reconnect_is_rate_limited(self):
        service = StallingElevenLabs()
        await asyncio.wait_for(
            run_test(
                service,
                frames_to_send=[*reply(), *reply("Câu thứ hai nè. "), ToolResultStandIn()],
            ),
            timeout=5.0,
        )
        # Two stalled replies within STALL_RECOVERY_MIN_INTERVAL_S: one reconnect.
        service.recover_connection.assert_awaited_once()


class StallClassificationTest(unittest.IsolatedAsyncioTestCase):
    def service(self):
        service = StallingElevenLabs()
        service._maybe_resume_frame_processing = AsyncMock()
        service._schedule_stall_recovery = unittest.mock.Mock()
        return service

    async def completed(self, service, context_id):
        # Bypass the base bookkeeping that needs a running pipeline.
        with unittest.mock.patch.object(
            tts_module.ElevenLabsTTSService, "on_audio_context_completed", AsyncMock()
        ):
            await service.on_audio_context_completed(context_id)

    async def test_normal_reply_with_final_message_is_not_a_stall(self):
        service = self.service()
        service._hb_turn_closed.add("ctx")
        with unittest.mock.patch.object(
            tts_module.ElevenLabsTTSService, "append_to_audio_context", AsyncMock()
        ):
            await service.append_to_audio_context(
                "ctx", TTSAudioRawFrame(b"\0\0", 24000, 1, context_id="ctx")
            )
            await service.append_to_audio_context("ctx", TTSStoppedFrame(context_id="ctx"))
            await service.append_to_audio_context("ctx", None)
        await self.completed(service, "ctx")
        service._maybe_resume_frame_processing.assert_not_awaited()
        service._schedule_stall_recovery.assert_not_called()

    async def test_partial_audio_then_silence_reconnects_without_forcing_resume(self):
        # Audio played, so BotStoppedSpeakingFrame resumes processing on its own.
        service = self.service()
        service._hb_turn_closed.add("ctx")
        with unittest.mock.patch.object(
            tts_module.ElevenLabsTTSService, "append_to_audio_context", AsyncMock()
        ):
            await service.append_to_audio_context(
                "ctx", TTSAudioRawFrame(b"\0\0", 24000, 1, context_id="ctx")
            )
        await self.completed(service, "ctx")
        service._maybe_resume_frame_processing.assert_not_awaited()
        service._schedule_stall_recovery.assert_called_once()

    async def test_reply_dropped_by_a_reconnect_resumes_without_another_reconnect(self):
        # The text went out while recover_connection tore the socket down; the
        # teardown removes the context with the isFinal sentinel and no audio.
        service = self.service()
        service._hb_turn_closed.add("ctx")
        with unittest.mock.patch.object(
            tts_module.ElevenLabsTTSService, "append_to_audio_context", AsyncMock()
        ):
            await service.append_to_audio_context("ctx", None)
        await self.completed(service, "ctx")
        service._maybe_resume_frame_processing.assert_awaited_once()
        service._schedule_stall_recovery.assert_not_called()

    async def test_context_still_waiting_for_text_is_not_a_stall(self):
        service = self.service()
        await self.completed(service, "ctx")
        service._maybe_resume_frame_processing.assert_not_awaited()
        service._schedule_stall_recovery.assert_not_called()

    async def test_interrupted_context_leaves_no_state_behind(self):
        service = self.service()
        service._hb_turn_closed.add("ctx")
        service._hb_audio_chunks["ctx"] = 3
        with unittest.mock.patch.object(
            tts_module.ElevenLabsTTSService, "on_audio_context_interrupted", AsyncMock()
        ):
            await service.on_audio_context_interrupted("ctx")
        self.assertEqual({}, service._hb_audio_chunks)
        self.assertEqual(set(), service._hb_turn_closed)


if __name__ == "__main__":
    unittest.main()
