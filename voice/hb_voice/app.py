"""
Pipeline OpenAI Realtime dành cho ứng dụng giọng nói (voice app) của Robot Hanh Phuc R1 (chế độ headless).
Quản lý luồng âm thanh đầu vào/đầu ra, tích hợp với hệ thống điều khiển của robot.
"""

import asyncio
import base64
import json
import time
import types
from functools import partial

from loguru import logger

from pipecat.observers.loggers.transcription_log_observer import (
    TranscriptionLogObserver,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    AssistantTurnStoppedMessage,
    LLMAssistantAggregator,
    LLMUserAggregator,
    UserTurnMessageAddedMessage,
    UserTurnStoppedMessage,
)
from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    LLMUpdateSettingsFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.openai.realtime.events import (
    AudioConfiguration,
    AudioInput,
    AudioOutput,
    InputAudioBufferAppendEvent,
    InputAudioBufferClearEvent,
    InputAudioNoiseReduction,
    InputAudioTranscription,
    ResponseCancelEvent,
    ResponseCreateEvent,
    SemanticTurnDetection,
    SessionProperties,
    SessionUpdateEvent,
    TokenDetails,
    Usage,
)
from pipecat.services.openai.realtime import llm as realtime_llm
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.transcriptions.language import Language
from pipecat.transports.base_transport import BaseTransport
from pipecat.turns.user_stop import BaseUserTurnStopStrategy
from pipecat.workers.runner import WorkerRunner

from .camera_client import CameraWorkerClient
from .camera_consent import CameraConsent
from .config import VoiceConfig
from . import manners
from .gate import AudioGate, GateSnapshot
from .gesture_tools import GESTURE_TOOL_INSTRUCTIONS, GestureToolController
from .gesture_response import GestureResponseGuard
from .inner_text import InnerTextFilter
from .input import AlsaMicBridge, RobotMicFallback, UnitreeMicBridge
from .hearing import Transcriber
from .faces import Faces, service_memory
from .gaze import Gaze
from .local_look import LocalLook, service_worker
from .local_talk import from_env as local_talk_from_env
from .local_words import LocalWords
from .latency import (
    GestureTurnGuardProcessor,
    TurnLatencyTracker,
)
from . import line_switch, lines, own_lines, sayings, settings, waiting
from .link import PING_S, Link
from .nano_reader import NanoReader
from .offline import OfflineAnswers
from .openai_reader import ANSWER_FOLLOWS, OpenAIReader, OpenAIReaderTTSService
from .output import UnitreeSpeakerBridge
from .resilience import (
    VoiceRuntimeStatus,
    is_realtime_connection_error,
    realtime_service_state,
)
from .tts import ResilientElevenLabsTTSService
from .talk_over import SpokenWords, TalkOver, wanted as talk_over_wanted
from .turn_wire import REQUEST_METADATA, REQUEST_PREFIX
from .turn_taking import TurnTaker, experiment_from_env
from .vision_reply import VisionReplyCoordinator
from .vision_tools import VISION_TOOL_INSTRUCTIONS, VisionToolController


def _openai_session_properties(
    config: VoiceConfig,
    *,
    conversation_mode: bool = False,
    mic_source: str | None = None,
    tools: list | None = None,
) -> SessionProperties:
    """
    Xây dựng cấu hình phiên (SessionProperties) cho OpenAI Realtime, hỗ trợ tổng hợp giọng nói nội bộ hoặc từ bên thứ 3.

    `mic_source` là micro đang được sử dụng ở thời điểm hiện tại, có thể khác với micro mặc định trong cấu hình: 
    chức năng phát hiện giọng nói (turn detection) và giảm ồn (noise reduction) phải bám theo micro dự phòng 
    khi micro ngoài bị mất kết nối.
    """
    live_mic_source = mic_source or config.mic_source
    output_modalities = None
    audio_output = None
    if config.tts_provider != "openai":
        output_modalities = ["text"]
    else:
        audio_output = AudioOutput(
            voice=config.voice,
            speed=config.speed,
        )

    return SessionProperties(
        output_modalities=output_modalities,
        audio=AudioConfiguration(
            input=AudioInput(
                transcription=InputAudioTranscription(
                    language=config.language,
                ),
                turn_detection=(
                    SemanticTurnDetection(
                        eagerness=config.vad_eagerness_for(live_mic_source),
                        create_response=True,
                        interrupt_response=False,
                    )
                    if conversation_mode
                    else False
                ),
                noise_reduction=(
                    InputAudioNoiseReduction(
                        type=config.noise_reduction_for(live_mic_source)
                    )
                    if config.noise_reduction_for(live_mic_source)
                    else None
                ),
            ),
            output=audio_output,
        ),
        tools=tools,
        tool_choice="auto" if tools else None,
        max_output_tokens=config.max_response_tokens,
    )


class _ServerEventTap:
    """Show each raw server message to a callback, then hand it on unchanged.

    Pipecat 1.5 has no handler for `input_audio_buffer.committed`, so the
    only way to see the real commit is on the wire.
    """

    def __init__(self, websocket, observe, wire=None, transcriber=None, again=None, vision_reply=None, link=None):
        self._vision_reply = vision_reply
        self._link = link
        self._websocket = websocket
        self._observe = observe
        self._wire = wire  # local turns: it also holds and drops messages
        self._transcriber, self._again = transcriber, again

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        if self._wire is not None:
            async for message in self._wire.messages(self._read(), self._observe):
                if self._link is not None and (reason := _ends_pipecat(message)):
                    logger.error("The server will not go on: {}", reason)
                    self._link.renew(reason)
                    continue
                yield message
            return
        async for message in self._read():
            self._observe(message)
            yield message

    async def _read(self):
        async for message in self._websocket:
            if self._transcriber is not None:
                message, refused = self._transcriber.read(message)
                if refused:
                    await self._again()
            if message is not None:
                # Observe real replies before TurnWire suppresses or synthesizes events.
                if self._vision_reply is not None:
                    await self._vision_reply.observe_response(message)
                yield message

    def __getattr__(self, name):
        return getattr(self._websocket, name)


def _ends_pipecat(message) -> str | None:
    """Pipecat stops reading at any error but these, and with it the whole voice would end. A new connection is enough."""
    if not isinstance(message, (str, bytes)) or b'"error"' not in (message if isinstance(message, bytes) else message.encode()):
        return None
    event = json.loads(message)
    code = (event.get("error") or {}).get("code") if event.get("type") == "error" else "response_cancel_not_active"
    if code in ("response_cancel_not_active", "conversation_already_has_active_response", "item_retrieve_invalid_item_id"):
        return None
    return f"{code}: {event['error'].get('message')}"


IDLE_S = 120.0  # without a turn for this long, the first answer took 5 to 9 s (2026-12-23): the connections are woken up
FINISH_S = 1.5  # a waiting sentence with less than this left is not cut by the result

_TURN_EVENTS = {
    "input_audio_buffer.speech_stopped": "note_speech_stopped",
    "input_audio_buffer.committed": "note_turn_committed",
}


class ServerTurnRealtimeLLMService(GestureResponseGuard, OpenAIRealtimeLLMService):
    """Realtime service that answers each turn exactly once.

    Every turn already has its request when its first context frame arrives:
    in hands-free mode OpenAI answers the turns it commits, and in push-to-talk
    Pipecat sends `response.create` with the commit.  Pipecat then asks again
    for the first context frame of a session (the initial branch of
    `_handle_context`).  In hands-free that answered the opening question twice
    (2026-08-18), heard as the robot switching voices; in push-to-talk it put a
    second request, plus a text copy of the question, on the wire (2026-12-21).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._transcript_observer = None
        self._input_turn_listener = None
        self.vision_reply = None
        self._tool_responses = None  # call_id -> (function calls in its response, status); None: not tracked
        self._tool_response_waiters = {}
        self._results_only = self._results_sent = False
        self._waking: asyncio.Task | None = None
        self._turns: TurnTaker | None = None  # None: OpenAI's Semantic VAD decides hands-free turns
        self._transcriber = Transcriber()
        self.connection: Link | None = None  # with local turns: OpenAI may come and go behind it

    @property
    def cloud_ready(self) -> bool:
        """Whether OpenAI itself is there. Without it the voice still works, see link.py."""
        return self.connection.online if self.connection is not None else self.realtime_ready

    async def _connect(self):
        if self._turns is None:  # the server decides about the turns, so there is no voice without it
            await super()._connect()
        elif self._websocket is None:
            wire = self._turns.wire

            async def words(audio: bytes) -> str | None:
                return await wire.ears.words(audio) if wire.ears is not None else None

            async def connect():
                return await realtime_llm.websocket_connect(
                    uri=self.base_url, additional_headers={"Authorization": f"Bearer {self.api_key}"},
                    ping_interval=PING_S, ping_timeout=PING_S, close_timeout=1)
            self.connection = self._websocket = Link(connect, words, OfflineAnswers(self, wire))
            self.connection.open()
            self._receive_task = self.create_task(self._receive_task_handler())

    def set_turn_taker(self, turns: TurnTaker, context) -> None:
        """context: the one the aggregators write to; Pipecat itself gets it with the first context frame."""
        self._turns, self._shared_context = turns, context

    # What TurnTaker needs from the service in hands-free mode.
    async def send_turn_audio(self, audio: bytes) -> None:
        for start in range(0, len(audio), 48000):  # one second at a time
            await self.send_client_event(InputAudioBufferAppendEvent(
                audio=base64.b64encode(audio[start:start + 48000]).decode("ascii")))

    async def user_started(self) -> None:
        """The same frames as the server's speech_started. Nothing is truncated: unheard answers are deleted."""
        self.wake_up()
        self._current_assistant_response = None
        self._current_audio_response = None
        await self.broadcast_frame(UserStartedSpeakingFrame)
        await self.broadcast_interruption()

    async def say(self, text: str, *, answer_follows: bool = False) -> None:
        """Speak text of the model again, like an answer. `answer_follows`: the answer is read before the speaker is silent, see NoGap."""
        text = lines.out(text)
        end = LLMFullResponseEndFrame()
        end.metadata[ANSWER_FOLLOWS] = answer_follows
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame(text), end):
            await self.push_frame(frame)

    async def aside(self, text: str) -> bool:
        """Say that a long task still goes on. False: not now."""
        if self._turns is not None:
            return await self._turns.wire.aside(text)
        await self.say(text)
        return True

    async def remark(self, text: str, call_id: str) -> bool | None:
        """Say something about a task whose result was given already, see TurnWire.remark."""
        return None if self._turns is None else await self._turns.wire.remark(text, call_id)

    def order_confirmed(self, call_id: str) -> bool:
        """Whether the person has heard already that the order behind this call is taken."""
        return self._turns is not None and self._turns.wire.order_confirmed(call_id)

    reader = None  # the OpenAIReader of the TTS

    def wake_up(self) -> None:
        """Somebody is about to speak. After a long silence everything that the answer needs is made ready: one tiny response of the
        server that nobody sees, and new connections, which cost nothing."""
        wire = self._turns.wire if self._turns is not None else None
        if wire is None or time.monotonic() - wire.used_at < IDLE_S or self._waking is not None and not self._waking.done():
            return
        logger.info("No turn for {:.0f}s: waking the connections up", time.monotonic() - wire.used_at)
        wire.used_at = time.monotonic()

        async def wake():
            if wire.local is not None:
                wire.local.ready()
            work = [wire.warm()] + ([self.reader.refresh()] if self.reader is not None else [])
            for result in await asyncio.gather(*work, return_exceptions=True):
                if isinstance(result, Exception):
                    logger.warning("Waking up failed: {!r}", result)
        self._waking = asyncio.create_task(wake(), name="hb-wake-up")

    async def send_raw(self, event: dict) -> None:
        await self._ws_send(event)

    async def aside_over(self) -> None:
        """A task has its result. A sentence about looking for it that is nearly over is said to its end: on 2026-12-24 half of the
        searches cut one in the middle, heard as a stutter. A longer rest, or one that nobody heard yet, is dropped."""
        if self._turns is not None and 0 < self.left_to_say() <= FINISH_S:
            return
        if self._turns is not None and self._turns.wire.end_aside():
            logger.info("The result is there: the waiting sentence is cut")
            await self.silence()
            await self.push_frame(InterruptionFrame())  # downstream only: the task and the person's turn are not touched

    async def aside_unheard(self) -> None:
        """The thing was found, or the answer is there, while a sentence that fills the time was still being made: it is not said any more."""
        if self._turns is not None and not self._turns.wire.speaking() and self._turns.wire.end_aside():
            logger.info("The waiting sentence is not needed any more and is dropped before its first sound")
            await self.silence()
            await self.push_frame(InterruptionFrame())

    async def silence(self) -> None:
        """Set to the stop of the speaker."""

    def left_to_say(self) -> float:
        """Set to the seconds of speech that the speaker still has."""
        return 0.0

    async def drop_answer(self) -> None:
        """The answer that is being spoken was wrong: nothing more of it is heard."""
        self._current_assistant_response = self._current_audio_response = None
        await self.silence()
        await self.push_frame(InterruptionFrame())

    _STOP_TOOLS = ("cancel_task", "cancel_gesture")  # with the assistant the first one stops gestures too

    def can_stop(self) -> bool:
        return any(name in self._functions for name in self._STOP_TOOLS)

    async def run_stop_tool(self) -> dict:
        """The same tool the model would call, without the model."""
        return await self._run_tool(next(name for name in self._STOP_TOOLS if name in self._functions), f"hb-lower-{time.monotonic_ns()}", {})

    async def run_gesture_tool(self, call_id: str, gesture_id: str) -> dict:
        """The same: every check of the tool and of the gesture owner still applies."""
        return await self._run_tool("perform_gesture", call_id, {"gesture_id": gesture_id})

    async def run_object_tool(self, name: str, call_id: str, arguments: dict) -> dict:
        return await self._run_tool(name, call_id, arguments)

    async def _run_tool(self, name: str, call_id: str, arguments: dict) -> dict:
        results = []

        async def result(value, **_):
            results.append(value)
        await self._functions[name].handler(types.SimpleNamespace(
            function_name=name, tool_call_id=call_id, arguments=arguments, llm=self, context=None, result_callback=result, local_call=True))
        return results[-1] if results and isinstance(results[-1], dict) else {}

    async def interrupted(self) -> None:
        """The person spoke over the robot and the server decides about turns: no more of this answer."""
        if self._current_assistant_response is not None or self._current_audio_response is not None:
            await super().send_client_event(ResponseCancelEvent())
        await self.broadcast_interruption()

    async def user_stopped(self) -> None:
        await self.start_ttfb_metrics()
        await self.start_processing_metrics()
        await self.broadcast_frame(UserStoppedSpeakingFrame)

    async def send_results(self) -> bool:
        """Send the tool results that came in while the person was speaking; True if there were any.

        Pipecat drops the request for them, and they would stay unsaid until something else happened.
        """
        if self._context is None:
            self._context, self._llm_needs_conversation_setup = self._shared_context, False  # as _handle_context
        self._results_only, self._results_sent = True, False
        try:
            await self._process_completed_function_calls(send_new_results=True)
        finally:
            self._results_only = False
        return self._results_sent

    async def _create_response(self):
        if self._results_only:
            self._results_sent = True
        else:
            await super()._create_response()

    async def send_client_event(self, event):
        if self._turns is not None and not self._turns.wire.admit(event):
            return
        if isinstance(event, ResponseCreateEvent) and (event.event_id or "").startswith(REQUEST_PREFIX):
            payload = event.model_dump(exclude_none=True)
            payload.setdefault("response", {})["metadata"] = {REQUEST_METADATA: event.event_id}
            await self._ws_send(payload)
        elif isinstance(event, SessionUpdateEvent):
            if lines.style() and event.session.instructions:
                event.session.instructions += "\n\n" + lines.style()
            if self._transcriber.on:
                await self._ws_send(self._transcriber.fill(event.model_dump(exclude_none=True)))
            else:
                await super().send_client_event(event)
        else:
            await super().send_client_event(event)

    def _is_turn_detection_disabled(self) -> bool:
        # Pipecat takes "disabled" as "push-to-talk": it would clear the buffer and commit on its own.
        return super()._is_turn_detection_disabled() and not (self._turns and self._turns.wire.on)

    def set_transcript_observer(self, observer) -> None:
        """Receive (text, item_id) of each final transcript before it enters the pipeline."""
        self._transcript_observer = observer

    def set_input_turn_listener(self, listener) -> None:
        """Tell the hands-free mic gate when the server stops listening and commits."""
        self._input_turn_listener = listener

    def _observe_server_message(self, message) -> None:
        listener = self._input_turn_listener
        if listener is None or not isinstance(message, (str, bytes)):
            return
        text = message.decode(errors="replace") if isinstance(message, bytes) else message
        if not any(kind in text for kind in _TURN_EVENTS):
            return
        try:
            kind = json.loads(text).get("type")
        except (ValueError, AttributeError):
            return
        if kind in _TURN_EVENTS:
            getattr(listener, _TURN_EVENTS[kind])()

    async def use_lines(self) -> None:
        """The model learns how the new set of sentences speaks. The conversation and the microphone go on."""
        if self.realtime_ready:
            await self._send_session_update()

    async def _receive_task_handler(self):
        if self._websocket is not None and not isinstance(self._websocket, _ServerEventTap):
            self._websocket = _ServerEventTap(
                self._websocket, self._observe_server_message, self._turns and self._turns.wire,
                self._transcriber, self._send_session_update, self.vision_reply, self.connection)
        await super()._receive_task_handler()

    async def _disconnect(self):
        if self._input_turn_listener is not None:
            self._input_turn_listener.reset_hands_free_gate()
        if self._turns is not None:
            self._turns.disconnected()
        await super()._disconnect()

    async def handle_evt_input_audio_transcription_completed(self, evt):
        if self._transcript_observer:
            self._transcript_observer(evt.transcript, evt.item_id)
        if self._turns is not None:
            wire = self._turns.wire
            if wire.current is not None and wire.current.text == evt.transcript:
                wire.route_object_order(wire.current)
        await super().handle_evt_input_audio_transcription_completed(evt)

    async def _handle_evt_session_updated(self, evt):
        await super()._handle_evt_session_updated(evt)
        if self._service_tools():
            advertised = evt.session.tools or []
            names = [tool.get("name") for tool in advertised if isinstance(tool, dict)]
            logger.info("Realtime session confirmed tools={}", names)
            if "perform_gesture" in self._functions and "perform_gesture" not in names:
                logger.error("Realtime session is missing perform_gesture; voice gestures cannot run")

    # Hooks for VisionReplyCoordinator: Pipecat 1.5 has no public API for these.
    def track_tool_responses(self) -> None:
        if self._tool_responses is None:
            self._tool_responses = {}

    async def wait_tool_response(self, call_id: str, timeout_s: float):
        """(function calls in the response that made call_id, its status) after its response.done, or None."""
        if call_id not in self._tool_responses:
            waiter = self._tool_response_waiters.setdefault(call_id, asyncio.Event())
            try:
                await asyncio.wait_for(waiter.wait(), timeout_s)
            except asyncio.TimeoutError:
                return None
            finally:
                self._tool_response_waiters.pop(call_id, None)
        return self._tool_responses.pop(call_id, None)

    def pending_tool_calls(self) -> int:
        return len(self._pending_function_calls)

    def claim_tool_output(self, call_id: str) -> None:
        """This call's output is sent elsewhere: the context pass must not send it, nor ask for a reply."""
        self._completed_tool_calls.add(call_id)

    @property
    def realtime_ready(self) -> bool:
        return self._websocket is not None and not self._disconnecting and self._api_session_ready

    async def send_tool_output(self, call_id: str, result) -> None:
        # The same bytes the context pass would send: the aggregator's JSON, encoded again by _send_tool_result.
        await self._send_tool_result(call_id, json.dumps(result, ensure_ascii=False))

    async def request_response(self) -> None:
        await self._create_response()

    async def _handle_evt_response_done(self, evt):
        if evt.response.usage is None:
            # Pipecat still needs to close the audio and text frames when usage is absent.
            evt.response.usage = Usage(total_tokens=0, input_tokens=0, output_tokens=0,
                                       input_token_details=TokenDetails(), output_token_details=TokenDetails())
        await super()._handle_evt_response_done(evt)  # first: its end frames must precede the follow-up's start
        if self._tool_responses is not None:
            calls = [item.call_id for item in evt.response.output if item.type == "function_call"]
            for call_id in calls:
                self._tool_responses[call_id] = (len(calls), evt.response.status)
                if call_id in self._tool_response_waiters:
                    self._tool_response_waiters[call_id].set()
            while len(self._tool_responses) > 32:
                self._tool_responses.pop(next(iter(self._tool_responses)))

    async def _handle_context(self, context) -> None:
        if self._context is None:
            # The session starts with an empty context, so the server already holds
            # everything in this one.  Adopting it first makes Pipecat treat it as an
            # update: tool results are still sent and answered, nothing is replayed.
            self._context = context
            self._llm_needs_conversation_setup = False
        await super()._handle_context(context)


def connect_transcripts(llm, user_aggregator, consent, tracker, *, local_turns: bool) -> None:
    """Tell the consent gate and the tracker what the person said.

    Exactly once per utterance, because each transcript unlocks one action. With local turns it comes straight from
    the wire, where only confirmed turns pass: Pipecat writes the user message when the answer starts to speak, so
    an answer that is only a tool call would wait for it in vain.
    """
    if local_turns:
        def observe(text: str, item_id: str) -> None:
            consent.observe(text, item_id)
            tracker.set_transcript(text)

        llm.set_transcript_observer(observe)
        return

    @user_aggregator.event_handler("on_user_turn_message_added")
    async def set_transcript(aggregator, message: UserTurnMessageAddedMessage):
        tracker.set_transcript(message.content)


class ToolResultSafeAssistantAggregator(LLMAssistantAggregator):
    """Keep deferred Realtime tool results queued across transcript updates.

    Pipecat 1.5.x clears its deferred-result flag for every context frame. A
    short assistant transcript emitted before a tool call must not cancel the
    pending tool result that should be sent after audio playback finishes.
    """

    async def push_context_frame(
        self, direction: FrameDirection = FrameDirection.DOWNSTREAM
    ):
        deferred_tool_result = self._push_context_on_bot_stopped_speaking
        await super().push_context_frame(direction)
        if direction is FrameDirection.DOWNSTREAM and deferred_tool_result:
            self._push_context_on_bot_stopped_speaking = True

    async def push_aggregation(self) -> str:
        deferred_tool_result = self._push_context_on_bot_stopped_speaking
        aggregation = await super().push_aggregation()
        if deferred_tool_result:
            self._push_context_on_bot_stopped_speaking = True
        return aggregation


def _create_external_tts(
    config: VoiceConfig, latency_tracker: TurnLatencyTracker | None = None
) -> ResilientElevenLabsTTSService | OpenAIReaderTTSService | None:
    """Khởi tạo giọng đọc nằm ngoài Realtime: ElevenLabs (kèm giọng dự phòng) hoặc OpenAI reader."""
    if config.tts_provider == "openai":
        return None

    kind = partial(NanoReader, local=config.reader_local, backup=config.reader_fallback) if config.reader_local else OpenAIReader
    reader = kind(
        api_key=config.api_key,
        model=config.reader_model,
        voice=config.reader_voice,
        connect_timeout_s=config.connect_timeout_s,
        speed=config.speaking_speed,
    )
    if config.tts_provider == "openai_reader":
        return OpenAIReaderTTSService(reader, latency_tracker=latency_tracker, text_filters=[InnerTextFilter()])

    assert config.elevenlabs_api_key
    assert config.elevenlabs_voice_id
    return ResilientElevenLabsTTSService(
        api_key=config.elevenlabs_api_key,
        reconnect_attempts=3,
        reconnect_initial_s=config.reconnect_initial_s,
        latency_tracker=latency_tracker,
        first_chunk=config.elevenlabs_first_chunk,
        reader=reader if config.reader_fallback else None,
        text_filters=[InnerTextFilter()],
        settings=ResilientElevenLabsTTSService.Settings(
            voice=config.elevenlabs_voice_id,
            model=config.elevenlabs_model,
            language=Language(config.elevenlabs_language),
            stability=config.elevenlabs_stability,
            similarity_boost=config.elevenlabs_similarity_boost,
            speed=config.elevenlabs_speed,
            use_speaker_boost=config.elevenlabs_use_speaker_boost,
        ),
    )


async def say_deaf(kind: str, llm, gate: AudioGate, turns: TurnTaker | None) -> bool:
    """The person at the robot does not read the log: the microphone is missing or silent. False: somebody speaks or something runs."""
    now = gate.snapshot
    if not now.speaker_allowed or now.voice_speaking or now.ptt or turns is not None and not turns.wire.idle():
        return False
    await llm.say(sayings.DEAF[kind])
    return True


async def run_bot(
    transport: BaseTransport,
    config: VoiceConfig,
    runtime_status: VoiceRuntimeStatus,
    attempt: int,
) -> bool:
    logger.info(f"Starting Robot Hanh Phuc R1 voice: {config.safe_summary()}")
    turn_rules, turn_model = experiment_from_env()
    gate = AudioGate(
        config.gate_socket,
        activation_mode=config.activation_mode,
        allow_during_startup=config.allow_during_startup,
        startup_grace_s=config.startup_grace_s,
    )
    await gate.start()

    # Gesture availability is a runtime Dev-state decision from integration,
    # never a boot-time voice setting. This keeps normal conversation free of
    # motor tools until run_r1 owns LOCOMOTION.
    latency_tracker = TurnLatencyTracker()
    gesture_controller = GestureToolController(
        mode="off",
        socket_path=config.gesture_socket,
        timeout_s=config.gesture_timeout_s,
        latency_tracker=latency_tracker,
    )
    if config.gesture_mode != "off":
        logger.warning(
            "gesture_control.mode={} is ignored at startup; Dev locomotion owns gesture availability",
            config.gesture_mode,
        )
    camera_worker = CameraWorkerClient(
        network_interface=config.network_interface,
        camera_python=config.camera_python,
        warm_timeout_ms=config.camera_worker_warm_timeout_ms,
        kill_grace_ms=config.camera_worker_kill_grace_ms,
        frame_max_age_ms=config.camera_worker_frame_max_age_ms,
        rpc_timeout_ms=round(config.camera_timeout_s * 1000),
        max_jpeg_bytes=config.camera_max_jpeg_bytes,
    )
    vision_controller = VisionToolController(
        network_interface=config.network_interface,
        camera_timeout_s=config.camera_timeout_s,
        camera_attempts=config.camera_attempts,
        process_timeout_s=config.camera_process_timeout_s,
        latency_tracker=latency_tracker,
        camera_worker=camera_worker,
    )
    # Every later advertise/bind step uses this gated list, never the raw tools.
    consent = CameraConsent.for_controller(vision_controller, local_turns=turn_rules is not None)
    vision_tools = consent.gate(vision_controller.tools)
    session_tools = list(vision_tools)
    base_system_instruction = config.load_prompt()
    vision_system_instruction = (
        f"{base_system_instruction}\n\n{VISION_TOOL_INSTRUCTIONS}"
    )
    system_instruction = vision_system_instruction

    llm = ServerTurnRealtimeLLMService(
        guard_gesture_text=False,
        latency_tracker=latency_tracker,
        api_key=config.api_key,
        settings=OpenAIRealtimeLLMService.Settings(
            model=config.model,
            system_instruction=system_instruction,
            session_properties=_openai_session_properties(config, tools=session_tools),
        ),
    )
    consent.attach(llm)
    llm.vision_reply = vision_controller.reply = VisionReplyCoordinator(
        llm, timeout_ms=config.camera_reply_timeout_ms, latency_tracker=latency_tracker
    )
    # SessionProperties advertises tools to OpenAI, but Pipecat does not bind
    # their Python handlers until a later tool/context update. Bind the always-on
    # camera handler before the first user turn can call it.
    llm._register_advertised_tool_handlers(session_tools)
    external_tts = _create_external_tts(config, latency_tracker)
    if external_tts:
        line_switch.begin(external_tts.sound_missing)
        await external_tts.use_lines()

    context = LLMContext(tools=session_tools)
    user_aggregator = LLMUserAggregator(
        context,
        _realtime_service_mode=True,
    )
    assistant_aggregator = ToolResultSafeAssistantAggregator(
        context,
        _realtime_service_mode=True,
        _paired_user_aggregator=user_aggregator,
    )

    known = None  # who the robot knows again, the same in every session
    counter = None  # the process that reads fingers and numbers, the same one in every session
    turns: TurnTaker | None = None
    if turn_rules is not None:
        turns = TurnTaker(
            turn_rules,
            llm,
            min_speech_peak=config.min_speech_peak,
            model_path=turn_model,
            on_merge=user_aggregator.reset,  # the first half; the whole utterance is transcribed again
            on_end=latency_tracker.start_turn,
            on_cut=consent.cut_off,
            ears=LocalWords(),
        )
        llm.set_turn_taker(turns, context)
        turns.wire.consent = consent
        if config.tts_provider != "openai":  # the Realtime voice cannot speak a text of somebody else
            turns.wire.local = local_talk_from_env()
            if turns.wire.local is not None:
                turns.wire.local.cloud_there = lambda: llm.connection is None or llm.connection.online
        if turns.wire.local is not None and (counter := service_worker()) is not None:
            turns.wire.local.look = LocalLook(vision_controller, consent, counter)
        if (known := service_memory()) is not None:
            vision_controller.face_memory = known
            if turns.wire.local is not None:
                turns.wire.local.faces = Faces(vision_controller, known)
                vision_controller.on_person_seen = turns.wire.local.note_person
                vision_controller.on_person_absent = turns.wire.local.note_person_absent
                vision_controller.current_person = turns.wire.local.current_person
        logger.info("Hands-free turns are decided on the robot: {} model={}", turn_rules, turn_model or "bundled")
    connect_transcripts(llm, user_aggregator, consent, latency_tracker, local_turns=turns is not None)

    if config.mic_source == "r1_multicast":
        mic_processor = UnitreeMicBridge(
            bridge_path=config.bridge_path,
            network_interface=config.network_interface,
            mic_group_ip=config.mic_group_ip,
            mic_port=config.mic_port,
            mic_payload_mode=config.mic_payload_mode,
            input_gain_db=config.input_gain_db,
            audio_debug=config.audio_debug,
            gate=gate,
            min_speech_peak=config.min_speech_peak,
        )
    else:
        # Unset ALSA_DEVICE means "find the USB capture card at spawn time",
        # which is the normal setup: the card name belongs to the mic model.
        mic_device_label = config.alsa_device or "auto-detected USB capture card"
        mic_fallback = (
            RobotMicFallback(
                bridge_path=config.bridge_path,
                network_interface=config.network_interface,
                gain_db=config.mic_fallback_gain_db,
                after_failures=config.mic_fallback_after_failures,
                recover_check_s=config.mic_fallback_recover_check_s,
                mic_group_ip=config.mic_group_ip,
                mic_port=config.mic_port,
                mic_payload_mode=config.mic_payload_mode,
            )
            if config.mic_fallback_enabled
            else None
        )
        mic_processor = AlsaMicBridge(
            device=config.alsa_device,
            sample_rate=config.alsa_sample_rate,
            gate=gate,
            input_gain_db=config.input_gain_db,
            audio_debug=config.audio_debug,
            min_speech_peak=config.min_speech_peak,
            silence_s=config.mic_silence_s,
            fallback=mic_fallback,
            switch_mode=config.mic_switch_mode,
        )
        if config.conversation_require_external_mic:
            logger.info(
                "Double-F1 hands-free input starts on the PC2 ALSA mic: "
                f"device={mic_device_label} sample_rate={config.alsa_sample_rate}"
            )
        if mic_fallback and config.mic_switch_mode == "manual":
            logger.info(
                "Microphone source switching is MANUAL: press F2 to move between the "
                f"external mic ({mic_device_label}) and the PC1 multicast mic. "
                "Nothing switches on its own - a dead external mic is reported in the "
                "log and stays selected. Hands-free drops to eagerness="
                f"{config.conversation_fallback_vad_eagerness} while the robot mic runs"
            )
        elif mic_fallback:
            logger.info(
                "Robot mic standby is armed: the PC1 multicast mic takes over after "
                f"{mic_fallback.after_failures} failed external-mic starts or "
                f"{config.mic_silence_s:.0f}s of silence, and hands-free drops to "
                f"eagerness={config.conversation_fallback_vad_eagerness} while it runs"
            )
        else:
            logger.warning(
                "Robot mic standby is OFF (input.fallback_to_robot_mic=false): the "
                "external mic is the only input. A dead mic will be reported in the "
                "log but the robot will not hear anything until it is fixed"
            )

    active_mic_source = config.mic_source
    speaker_processor = UnitreeSpeakerBridge(
        bridge_path=config.bridge_path,
        network_interface=config.network_interface,
        response_volume_percent=config.response_volume_percent,
        response_gain=config.response_gain,
        audio_debug=config.audio_debug,
        gate=gate,
        playback_tail_s=config.echo_tail_for(active_mic_source),
        latency_tracker=latency_tracker,
    )
    vad_ready = False
    runtime_status.set_mic_source(active_mic_source)
    realtime_settings_lock = asyncio.Lock()
    gesture_session_enabled = False

    async def sync_conversation_mode(*, force: bool = False) -> bool:
        """
        Đồng bộ chế độ nhận diện giọng nói (VAD) của Realtime với chế độ mới nhất từ hệ thống điều phối (coordinator).

        Bridge micro sẽ giữ trạng thái đóng an toàn (fail-closed) cho luồng âm thanh rảnh tay cho đến khi coroutine này hoàn tất.
        Việc cập nhật cấu hình thông qua LLM frame giúp đồng bộ trạng thái VAD thủ công/server cục bộ của Pipecat với OpenAI.

        `force`: Ép buộc gửi lại cấu hình ngay cả khi chế độ được yêu cầu không thay đổi nhưng nội dung bên trong thay đổi 
        (ví dụ: khi thực hiện chuyển đổi micro).
        """
        nonlocal vad_ready
        async with realtime_settings_lock:
            requested = gate.snapshot.conv_mode
            openai_ready, _ = realtime_service_state(llm)
            if not openai_ready:
                vad_ready = False
                if not requested:
                    await mic_processor.set_conversation_mode(False)
                logger.warning(
                    "Conversation mode requested={} but Realtime is not ready; "
                    "hands-free audio remains closed",
                    requested,
                )
                return False

            try:
                if not requested:
                    await llm.send_client_event(InputAudioBufferClearEvent())
                if requested != vad_ready or force:
                    await llm.process_frame(
                        LLMUpdateSettingsFrame(
                            delta=OpenAIRealtimeLLMService.Settings(
                                session_properties=_openai_session_properties(
                                    config,
                                    conversation_mode=requested and turns is None,
                                    mic_source=active_mic_source,
                                    tools=session_tools,
                                )
                            ),
                            service=llm,
                        ),
                        FrameDirection.DOWNSTREAM,
                    )
                vad_ready = requested
                await mic_processor.set_conversation_mode(vad_ready)
                if vad_ready:
                    llm.wake_up()
                logger.info(
                    "Conversation VAD is now {}",
                    "enabled" if vad_ready else "disabled",
                )
                return True
            except Exception as error:
                vad_ready = False
                try:
                    await llm.send_client_event(InputAudioBufferClearEvent())
                except Exception:
                    pass
                if not requested:
                    # F1 just switched back to PTT.  Even if OpenAI rejects
                    # the settings update, clear the local transition latch;
                    # otherwise every later Select hold stays blocked until a
                    # full voice-service restart.
                    try:
                        await mic_processor.set_conversation_mode(False)
                    except Exception as reset_error:
                        logger.error(
                            "Could not restore local PTT path after F1 disable: {}",
                            reset_error,
                        )
                logger.error(
                    f"Conversation VAD update failed; hands-free audio remains closed: {error}"
                )
                return False

    async def sync_gesture_dev_mode(*, force: bool = False) -> bool:
        """Advertise gesture tools only while run_r1 owns Dev locomotion."""
        nonlocal session_tools, system_instruction, gesture_session_enabled
        async with realtime_settings_lock:
            requested = gate.snapshot.gesture_dev_ready
            if not force and requested == gesture_session_enabled:
                return requested

            if requested:
                gesture_controller.set_mode("execute")
                next_gesture_tools = gesture_controller.tools
                next_tools = [*vision_tools, *next_gesture_tools]
                # Handler registration must precede the remote session update:
                # the first post-Dev turn may call a function immediately.
                llm._register_advertised_tool_handlers(next_tools)
            else:
                await gesture_controller.disable_for_dev_exit()
                next_gesture_tools = []
                next_tools = list(vision_tools)

            session_tools = next_tools
            context.set_tools(next_tools)
            system_instruction = (
                f"{vision_system_instruction}\n\n{GESTURE_TOOL_INSTRUCTIONS}"
                if next_gesture_tools
                else vision_system_instruction
            )
            # Tool availability is session-wide, but text buffering is selected
            # per transcript below. Regular chat must keep streaming in Dev.
            llm.set_turn_gesture_guard(False)
            try:
                await llm.process_frame(
                    LLMUpdateSettingsFrame(
                        delta=OpenAIRealtimeLLMService.Settings(
                            system_instruction=system_instruction,
                            session_properties=_openai_session_properties(
                                config,
                                conversation_mode=gate.snapshot.conv_mode and turns is None,
                                mic_source=active_mic_source,
                                tools=next_tools,
                            ),
                        ),
                        service=llm,
                    ),
                    FrameDirection.DOWNSTREAM,
                )
                # Pipecat does not remove old local function handlers until it
                # receives a tool frame. We update the shared context above and
                # prune explicitly so Dev exit cannot leave a callable handler.
                llm._sync_registered_tool_handlers(next_tools)
            except Exception as error:
                logger.error("Gesture Dev session update failed; disabling tools: {}", error)
                gesture_controller.set_mode("off")
                session_tools = list(vision_tools)
                context.set_tools(vision_tools)
                system_instruction = vision_system_instruction
                llm.set_turn_gesture_guard(False)
                try:
                    await llm.process_frame(
                        LLMUpdateSettingsFrame(
                            delta=OpenAIRealtimeLLMService.Settings(
                                system_instruction=vision_system_instruction,
                                session_properties=_openai_session_properties(
                                    config,
                                    conversation_mode=gate.snapshot.conv_mode and turns is None,
                                    mic_source=active_mic_source,
                                    tools=vision_tools,
                                ),
                            ),
                            service=llm,
                        ),
                        FrameDirection.DOWNSTREAM,
                    )
                except Exception as rollback_error:
                    logger.error("Could not publish gesture disable rollback: {}", rollback_error)
                llm._sync_registered_tool_handlers(vision_tools)
                gesture_session_enabled = False
                return False

            gesture_session_enabled = requested
            logger.info(
                "Gesture tools {} for Dev locomotion: tools={} owner={}",
                "enabled" if requested else "disabled",
                [tool.name for tool in next_gesture_tools],
                config.gesture_socket,
            )
            return requested

    async def on_mic_source_changed(source: str) -> None:
        """Keep the Realtime session honest about which mic is live.

        Hands-free stays available on the robot mic, but that mic sits on the
        robot body where servo and speaker noise are loud, so turn detection
        and noise reduction both move with the source.
        """
        nonlocal active_mic_source
        if source == active_mic_source:
            return
        active_mic_source = source
        runtime_status.set_mic_source(source)
        speaker_processor.set_playback_tail_s(config.echo_tail_for(source))
        logger.warning(
            "Voice input switched to {} (vad_eagerness={}, noise_reduction={})",
            source,
            config.vad_eagerness_for(source),
            config.noise_reduction_for(source),
        )
        if turns is not None:
            turns.worn = source != "r1_multicast"
        if talk_over is not None:
            await talk_over.use(source)
        if vad_ready:
            await sync_conversation_mode(force=True)
        if config.mic_source_cue:
            # One note so the operator knows F2 landed without reading the log.
            await speaker_processor.play_mic_source_cue(source != "r1_multicast")

    if isinstance(mic_processor, AlsaMicBridge):
        mic_processor.set_source_change_callback(on_mic_source_changed)
        if external_tts:  # without it nothing reads a sentence of the robot's own
            mic_processor.set_deaf_callback(lambda kind: say_deaf(kind, llm, gate, turns))
    if turns is not None:
        mic_processor.set_turn_taker(turns)
    spoken_words = SpokenWords(gate, turns.quiet if turns is not None else None)
    talk_over: TalkOver | None = None
    if turns is not None or talk_over_wanted():
        talk_over = TalkOver(speaker_processor, spoken_words)
        mic_processor.set_talk_over(talk_over, llm.interrupted)
        if turns is not None:
            talk_over.floor = turns.floor
            turns.judged = talk_over.judged
            turns.wire.speaking = lambda: gate.snapshot.voice_speaking
            turns.wire.silence_s = lambda: turns._silence_s
            latency_tracker.on_sound = turns.wire.sounds
            turns.wire.pressing = lambda: gate.snapshot.ptt or mic_processor.turn_open
            turns.wire.may_confirm = lambda: talk_over.available and not turns.doubtful
            turns.wire.order_line, turns.wire.hurry = own_lines.order_line, own_lines.hurry
            if external_tts:
                llm.reader = external_tts.reader
                if isinstance(external_tts, OpenAIReaderTTSService):  # beside ElevenLabs the reader only waits in reserve
                    turns.wire.sound_ahead = llm.reader.prepare
                if llm.reader is not None:
                    llm.reader.idle = lambda: turns.wire.idle() and not gate.snapshot.ptt and gate.snapshot.speaker_allowed
            llm.silence = speaker_processor.stop_now
            llm.left_to_say = speaker_processor.left_s

    def select_turn_gesture_guard(gesture_hint: bool) -> None:
        guard_this_turn = (
            gesture_session_enabled
            and config.tts_provider != "openai"
            and gesture_hint
        )
        llm.set_turn_gesture_guard(guard_this_turn)

    gesture_guard_processor = GestureTurnGuardProcessor(
        select_turn_gesture_guard,
        on_turn_open=lambda: consent.open_turn(merged=turns is not None and turns.merged),
    )

    pipeline_steps = [
        transport.input(),
        mic_processor,
        gesture_guard_processor,
        user_aggregator,
        llm,
    ]
    if external_tts:
        pipeline_steps.append(external_tts)
    if turns is not None or talk_over is not None:
        pipeline_steps.append(spoken_words)
    pipeline_steps.extend(
        [
            speaker_processor,
            transport.output(),
            assistant_aggregator,
        ]
    )
    pipeline = Pipeline(pipeline_steps)
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        idle_timeout_secs=0,
        observers=[TranscriptionLogObserver()],
    )

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(worker, frame):
        provider = None
        if is_realtime_connection_error(frame, llm):
            provider = "openai"
        elif external_tts and is_realtime_connection_error(frame, external_tts):
            provider = external_tts.speaker_name
        if provider is None:
            return
        if provider != "openai" and external_tts:
            if not external_tts.should_recover_after_error(frame):
                logger.warning("ElevenLabs is retrying its own connection; waiting")
                return
        runtime_status.update(
            "reconnecting",
            mic_ready=mic_processor.health_ready,
            attempt=attempt,
            reason=f"{provider}_transport_error",
        )
        if provider != "openai" and external_tts:
            logger.warning(
                f"{provider} transport retries were exhausted; reconnecting TTS "
                "without cancelling the OpenAI conversation"
            )
            if await external_tts.recover_connection():
                runtime_status.update(
                    "running",
                    openai_ready=llm.cloud_ready,
                    mic_ready=mic_processor.health_ready,
                    attempt=attempt,
                    reason=f"{provider}_recovered",
                )
                return
        logger.error(
            f"{provider} connection is unusable after recovery; ending this session "
            "so the supervisor can reconnect"
        )
        await worker.cancel(reason=f"{provider}_connection_lost")

    async def drain_audio_before_ptt_commit() -> bool:
        latency_tracker.note_release()
        started_at = time.monotonic()
        drained = await worker.flush_pipeline(timeout=3.0)
        elapsed_ms = (time.monotonic() - started_at) * 1000
        if drained:
            logger.info(f"PTT audio pipeline drained in {elapsed_ms:.0f}ms")
            return True

        logger.error("PTT audio pipeline did not drain within 3s; cancelling the voice session")
        await worker.cancel(reason="ptt_audio_flush_timeout")
        return False

    mic_processor.set_turn_commit_barrier(drain_audio_before_ptt_commit)
    llm.set_input_turn_listener(mic_processor)

    async def drop_uncommitted_turn_audio() -> None:
        """Retract a PTT turn's audio from the Realtime input buffer.

        Audio the microphone already pushed downstream has been appended
        server-side.  Nothing else removes it, so without this a discarded turn
        is silently prepended to whatever is committed next.
        """
        await llm.send_client_event(InputAudioBufferClearEvent())
        logger.info("Discarded PTT turn audio was cleared from the Realtime buffer")

    mic_processor.set_turn_discard_hook(drop_uncommitted_turn_audio)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info("Headless voice transport connected")

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Headless voice transport disconnected")
        await worker.cancel()

    @gate.add_callback
    async def on_high_level_preempt(old: GateSnapshot, new: GateSnapshot):
        if not old.speaker_allowed or new.speaker_allowed:
            return
        logger.warning(
            "High-level reserved the speaker; preserving the voice response for resume"
        )
        if turns is not None and turns.wire.end_aside():  # "đợi mình tí nhé" is of no use some seconds later
            await llm.drop_answer()

    @gate.add_callback
    async def on_button(old: GateSnapshot, new: GateSnapshot):
        if new.ptt and not old.ptt:
            llm.wake_up()

    @gate.add_callback
    async def on_double_tap_interrupt(old: GateSnapshot, new: GateSnapshot):
        # Double-tap Select trên tay cầm -> ngắt NGAY lượt hiện tại (bot im + xoá input),
        # nhưng phiên voice vẫn sống, nói lại được liền. Chỉ kích ở cạnh lên của pulse.
        if not new.interrupt or old.interrupt:
            return
        logger.warning("Double-tap Select: ngắt lượt hiện tại (interrupt)")
        await stop_answer()

    async def stop_answer() -> None:
        """The operator cuts the turn: no answer to it, no order from it. A walk or search that runs already goes on."""
        consent.revoke()
        try:
            if turns is not None:
                await turns.stop()
            await llm.send_client_event(InputAudioBufferClearEvent())
            # Select is the unconditional voice-stop gesture.  A response can
            # still be generating before the speaker bridge marks it as
            # speaking, so do not gate cancellation on that local marker.
            await llm.send_client_event(ResponseCancelEvent())
            await llm.broadcast_interruption()
        except Exception as error:
            logger.warning(f"Interrupt request was not active/connected: {error}")

    @gate.add_callback
    async def on_conversation_gate_change(old: GateSnapshot, new: GateSnapshot):
        if old.conv_mode == new.conv_mode:
            return
        logger.info("Conversation mode requested={}", new.conv_mode)
        if not new.conv_mode and new.remote_alive:  # by the button: the speaker is muted already, see output.py
            await stop_answer()
        applied = await sync_conversation_mode()
        # Âm báo phát theo trạng thái THẬT sau khi đồng bộ, không theo yêu cầu:
        # nếu OpenAI từ chối bật chế độ auto thì người vận hành phải nghe tiếng
        # đi xuống (vẫn đang ở chế độ giữ nút), không phải tiếng đi lên.
        if config.conversation_mode_cue and (turns is None or old.high_alive):
            await speaker_processor.play_mode_cue(applied and new.conv_mode)

    @gate.add_callback
    async def on_gesture_dev_gate_change(old: GateSnapshot, new: GateSnapshot):
        if old.gesture_dev_ready == new.gesture_dev_ready:
            return
        logger.info(
            "Gesture Dev eligibility changed: {} (armed={} state={} remote_alive={})",
            new.gesture_dev_ready,
            new.high_armed,
            new.high_state,
            new.remote_alive,
        )
        await sync_gesture_dev_mode()

    @user_aggregator.event_handler("on_user_turn_stopped")
    async def on_user_turn_stopped(
        aggregator,
        strategy: BaseUserTurnStopStrategy,
        message: UserTurnStoppedMessage,
    ):
        latency_tracker.start_turn()
        logger.info(f"User turn stopped at {message.timestamp}")

    @user_aggregator.event_handler("on_user_turn_message_added")
    async def on_user_turn_message_added(
        aggregator,
        message: UserTurnMessageAddedMessage,
    ):
        guard_this_turn = llm.turn_gesture_guard_enabled
        logger.info(
            "Tool response guard for current turn={} transcript_hint={}",
            guard_this_turn,
            "tool" if guard_this_turn else "chat",
        )
        timestamp = f"[{message.timestamp}] " if message.timestamp else ""
        logger.info(f"Transcript: {timestamp}user: {message.content}")

    @assistant_aggregator.event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(
        aggregator,
        message: AssistantTurnStoppedMessage,
    ):
        llm.set_turn_gesture_guard(False)
        gesture_guard_processor.reset_turn()
        if not waiting.is_thought(message.content or ""):
            consent.note_assistant(message.content or "")
        timestamp = f"[{message.timestamp}] " if message.timestamp else ""
        logger.info(f"Transcript: {timestamp}assistant: {message.content}")

    runner = WorkerRunner(
        handle_sigint=False,
        handle_sigterm=False,
    )
    ever_ready = False

    async def connection_watchdog() -> None:
        nonlocal ever_ready, vad_ready
        started_at = time.monotonic()
        while True:
            openai_ready, receive_stopped = realtime_service_state(llm)
            mic_ready = mic_processor.health_ready
            if receive_stopped:
                runtime_status.update(
                    "reconnecting",
                    mic_ready=mic_ready,
                    attempt=attempt,
                    reason="receive_loop_stopped",
                )
                logger.error("OpenAI Realtime receive loop stopped; reconnecting")
                await worker.cancel(reason="openai_receive_loop_stopped")
                return
            if openai_ready:
                if not ever_ready:
                    logger.info("OpenAI Realtime session is ready" if llm.cloud_ready else "The voice is ready without OpenAI")
                ever_ready = True
                if gate.snapshot.conv_mode and (not vad_ready or (turns is not None and not turns.wire.on)):
                    await sync_conversation_mode()
                if gate.snapshot.gesture_dev_ready != gesture_session_enabled:
                    await sync_gesture_dev_mode()
                runtime_status.update(
                    "ready" if llm.cloud_ready else "ready_offline",
                    openai_ready=llm.cloud_ready,
                    mic_ready=mic_ready,
                    attempt=attempt,
                )
            else:
                vad_ready = False
                runtime_status.update(
                    "connecting",
                    mic_ready=mic_ready,
                    attempt=attempt,
                )
                if time.monotonic() - started_at >= config.connect_timeout_s:
                    runtime_status.update(
                        "reconnecting",
                        mic_ready=mic_ready,
                        attempt=attempt,
                        reason="connect_timeout",
                    )
                    logger.error(
                        "OpenAI Realtime was not ready within "
                        f"{config.connect_timeout_s:.1f}s; reconnecting"
                    )
                    await worker.cancel(reason="openai_connect_timeout")
                    return
            await asyncio.sleep(config.watchdog_interval_s)

    watchdog_task: asyncio.Task | None = None
    camera_warm_task: asyncio.Task | None = None
    face_task: asyncio.Task | None = None
    turn_load_task: asyncio.Task | None = None
    lines_task: asyncio.Task | None = None
    manners_task: asyncio.Task | None = None
    gaze_task: asyncio.Task | None = None

    def nothing_said() -> bool:
        now = gate.snapshot
        return not (now.ptt or now.voice_speaking or now.high_alive and now.high_busy) and (turns is None or turns.wire.idle())

    async def new_loudness() -> None:
        chosen = settings.given()
        await speaker_processor.set_loudness(int(chosen.get("am_luong", config.response_volume_percent)),
                                             config.response_gain)

    async def new_lines() -> None:
        await external_tts.use_lines()
        await llm.use_lines()
    try:
        if turns is not None:
            turns.worn = active_mic_source != "r1_multicast"
            turn_load_task = asyncio.create_task(turns.load(), name="hb-turn-models")
        if talk_over is not None:
            await talk_over.use(active_mic_source)
        if counter is not None:
            await asyncio.to_thread(counter.start)  # only in the first session, or when it died: its models stay loaded
        if known is not None:
            face_task = asyncio.create_task(known.warm(), name="hb-faces")
        # Warm in the background; the Realtime connection does not wait for it.
        camera_warm_task = asyncio.create_task(vision_controller.start_camera_worker(), name="hb-camera-warm")
        await runner.add_workers(worker)
        # A coordinator datagram can arrive before callbacks are registered.
        # Reconcile once after the pipeline is attached.
        await sync_gesture_dev_mode(force=True)
        watchdog_task = asyncio.create_task(connection_watchdog(), name="hb-openai-watchdog")
        lines_task = asyncio.create_task(line_switch.follow(
            idle=nothing_said, busy=own_lines.busy, sound_missing=external_tts.sound_missing if external_tts else None, changed=new_lines,
            take=new_loudness), name="hb-settings")
        gaze = Gaze(known.find if known is not None else lambda picture: [], held=lambda: vision_controller.looking,
                    due=lambda: turns is not None and turns.wire.answer_due())
        manners_task = asyncio.create_task(manners.follow(
            lambda: "" if vision_controller.looking else turns.wire.manner() if turns is not None else "talk" if gate.snapshot.voice_speaking else "",
            busy=own_lines.busy, gaze=gaze),
            name="hb-manners")
        gaze_task = asyncio.create_task(gaze.run(), name="hb-gaze")
        await runner.run()
    finally:
        if gaze_task is not None:
            gaze_task.cancel()
            await asyncio.gather(gaze_task, return_exceptions=True)
        if manners_task is not None:
            manners_task.cancel()
            await asyncio.gather(manners_task, return_exceptions=True)
        if watchdog_task:
            watchdog_task.cancel()
            await asyncio.gather(watchdog_task, return_exceptions=True)
        if lines_task is not None:
            lines_task.cancel()
            await asyncio.gather(lines_task, return_exceptions=True)
        if camera_warm_task is not None:
            camera_warm_task.cancel()
            await asyncio.gather(camera_warm_task, return_exceptions=True)
        if turn_load_task is not None:
            turn_load_task.cancel()
            await asyncio.gather(turn_load_task, return_exceptions=True)
            turns.close()
        if talk_over is not None:
            talk_over.close()
        if face_task is not None:
            face_task.cancel()
            await asyncio.gather(face_task, return_exceptions=True)
        if counter is not None:
            counter.forget()  # the questions of this session, not the models
        await vision_controller.close_camera_worker()
        await gate.stop()
        runtime_status.update(
            "reconnecting",
            attempt=attempt,
        )
    return ever_ready
