"""Validate provider selection for the production voice pipeline."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService  # noqa: E402
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService  # noqa: E402

from hb_voice.app import (  # noqa: E402
    ServerTurnRealtimeLLMService,
    _create_external_tts,
    _openai_session_properties,
)
from hb_voice.config import VoiceConfig  # noqa: E402
from hb_voice.gesture_tools import GestureToolController  # noqa: E402
from hb_voice.tts import ResilientElevenLabsTTSService  # noqa: E402


class VoiceTtsPipelineTest(unittest.TestCase):
    """Check native OpenAI and external ElevenLabs synthesis configurations."""

    def test_elevenlabs_uses_text_only_openai_session(self):
        """Route OpenAI text into the configured ElevenLabs cloned voice."""
        tuning = (HB_ROOT / "voice" / "config" / "tuning.yaml").read_text().replace('provider: "openai_reader"', 'provider: "elevenlabs"', 1)
        tuning = tuning.replace('provider: "openai"', 'provider: "elevenlabs"', 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tuning.yaml"
            path.write_text(tuning)
            with patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "sk-test-only",
                    "ELEVENLABS_API_KEY": "elevenlabs-test-only",
                    "ELEVENLABS_VOICE_ID": "voice-test-only",
                    "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0",
                },
                clear=True,
            ):
                config = VoiceConfig.load(path)
            session = _openai_session_properties(config)
            tts = _create_external_tts(config)

        self.assertEqual(["text"], session.output_modalities)
        self.assertIsNone(session.audio.output)
        self.assertIsNotNone(tts)
        self.assertIsInstance(tts, ResilientElevenLabsTTSService)
        self.assertEqual("voice-test-only", tts._settings.voice)
        self.assertEqual("eleven_flash_v2_5", tts._settings.model)
        self.assertEqual("vi", tts._settings.language)

    def test_openai_provider_restores_native_audio(self):
        """Keep a configuration-only rollback path to OpenAI native audio."""
        tuning = (HB_ROOT / "voice" / "config" / "tuning.yaml").read_text().replace('provider: "openai_reader"', 'provider: "elevenlabs"', 1)
        tuning = tuning.replace('provider: "elevenlabs"', 'provider: "openai"', 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tuning.yaml"
            path.write_text(tuning, encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "sk-test-only",
                    "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0",
                },
                clear=True,
            ):
                config = VoiceConfig.load(path)
                session = _openai_session_properties(config)
                tts = _create_external_tts(config)

        self.assertIsNone(session.output_modalities)
        self.assertEqual("sage", session.audio.output.voice)
        self.assertIsNone(tts)

    def test_default_voice_chat_has_no_gesture_tool(self):
        """Default voice keeps normal TTS/chat while leaving motor tools off."""
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-test-only",
                "ELEVENLABS_API_KEY": "elevenlabs-test-only",
                "ELEVENLABS_VOICE_ID": "voice-test-only",
                "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0",
            },
            clear=True,
        ):
            config = VoiceConfig.load()

        controller = GestureToolController(
            mode=config.gesture_mode,
            socket_path=config.gesture_socket,
            timeout_s=config.gesture_timeout_s,
        )
        session = _openai_session_properties(config, tools=controller.tools)

        self.assertEqual("off", config.gesture_mode)
        self.assertEqual([], controller.tools)
        self.assertIsNone(session.tools)
        self.assertIsNone(session.tool_choice)
        self.assertEqual(["text"], session.output_modalities)      # another service speaks


class DuplicateAnswerTest(unittest.IsolatedAsyncioTestCase):
    """One committed turn must produce exactly one request for an answer.

    OpenAI answers hands-free turns itself and Pipecat asks along with the
    push-to-talk commit, so the first context frame of a session must not ask
    again: on 2026-08-18 the opening question was answered twice.
    """

    def _service(self) -> ServerTurnRealtimeLLMService:
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-test-only",
                "ELEVENLABS_API_KEY": "elevenlabs-test-only",
                "ELEVENLABS_VOICE_ID": "voice-test-only",
            },
            clear=True,
        ):
            config = VoiceConfig.load()
        return ServerTurnRealtimeLLMService(
            api_key=config.api_key,
            settings=OpenAIRealtimeLLMService.Settings(
                model=config.model,
                system_instruction="test",
                session_properties=_openai_session_properties(config),
            ),
        )

    async def _sent(self, service, action) -> list[dict]:
        sent = []

        async def record(message):
            sent.append(message)

        service._api_session_ready = True
        with patch.object(service, "_ws_send", record), patch.object(
            service, "push_frame", new_callable=AsyncMock
        ):
            await action()
        return sent

    async def test_first_context_asks_for_nothing_and_replays_nothing(self):
        service = self._service()
        context = LLMContext([{"role": "user", "content": "xin chào"}])
        self.assertEqual([], await self._sent(service, lambda: service._handle_context(context)))
        self.assertIs(context, service._context)

    async def test_push_to_talk_turn_sends_one_commit_and_one_request(self):
        service = self._service()

        async def turn():
            await service._handle_user_stopped_speaking(None)
            await service._handle_context(LLMContext([{"role": "user", "content": "xin chào"}]))

        with patch.object(service, "_is_turn_detection_disabled", return_value=True):
            sent = await self._sent(service, turn)
        self.assertEqual(
            ["input_audio_buffer.commit", "response.create"], [m["type"] for m in sent]
        )

    async def test_tool_result_is_answered_once_without_replaying_the_conversation(self):
        question = {"role": "user", "content": "nhìn xem có gì"}
        call = {
            "role": "assistant",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "look", "arguments": "{}"}}
            ],
        }
        result = {"role": "tool", "tool_call_id": "c1", "content": '{"seen": "cái cốc"}'}
        for earlier in (True, False):  # the result may also be in the very first context
            with self.subTest(question_context_first=earlier):
                service = self._service()

                async def turn():
                    if earlier:
                        await service._handle_context(LLMContext([question]))
                    await service._handle_context(LLMContext([question, call, result]))

                sent = await self._sent(service, turn)
                self.assertEqual(
                    ["conversation.item.create", "response.create"], [m["type"] for m in sent]
                )
                self.assertEqual("function_call_output", sent[0]["item"]["type"])


class ElevenLabsRecoveryTest(unittest.IsolatedAsyncioTestCase):
    def _service(self) -> ResilientElevenLabsTTSService:
        return ResilientElevenLabsTTSService(
            api_key="test",
            settings=ResilientElevenLabsTTSService.Settings(voice="voice"),
            reconnect_attempts=3,
            reconnect_initial_s=0,
        )

    async def test_late_audio_for_interrupted_context_is_discarded(self):
        service = self._service()
        service._retire_context("old-turn")
        with patch.object(
            ElevenLabsTTSService,
            "append_to_audio_context",
            new_callable=AsyncMock,
        ) as append:
            await service.append_to_audio_context("old-turn", object())
            await service.append_to_audio_context("old-turn", None)
            await service.append_to_audio_context("current-turn", object())

        self.assertEqual(2, append.await_count)
        self.assertEqual(("old-turn", None), append.await_args_list[0].args)
        self.assertEqual("current-turn", append.await_args_list[1].args[0])

    async def test_fresh_reconnect_retries_without_replacing_pipeline(self):
        service = self._service()
        service._disconnect = AsyncMock()
        attempts = 0

        async def connect():
            nonlocal attempts
            attempts += 1
            service._websocket = object() if attempts == 3 else None

        service._connect = AsyncMock(side_effect=connect)

        self.assertTrue(await service.recover_connection())
        self.assertEqual(3, attempts)
        self.assertEqual(3, service._disconnect.await_count)

    def test_builtin_reconnect_is_not_interrupted_by_second_recovery(self):
        service = self._service()
        service._reconnect_in_progress = True
        intermediate = Mock(error="reconnection attempt 1 failed: ping timeout")
        exhausted = Mock(error="failed to reconnect after 3 attempts")

        self.assertFalse(service.should_recover_after_error(intermediate))
        self.assertTrue(service.should_recover_after_error(exhausted))

    def test_high_level_preempt_does_not_cancel_generated_response(self):
        app = (HB_ROOT / "voice" / "hb_voice" / "app.py").read_text()
        handler = app.split("async def on_high_level_preempt", 1)[1].split(
            "async def on_double_tap_interrupt", 1
        )[0]
        self.assertIn("preserving the voice response", handler)
        self.assertNotIn("ResponseCancelEvent", handler)
        self.assertNotIn("broadcast_interruption", handler)

if __name__ == "__main__":
    unittest.main()
