"""Robot-specific lifecycle fixes for the external streaming TTS service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque

import aiohttp
from loguru import logger
from pipecat.frames.frames import (
    ErrorFrame,
    LLMFullResponseStartFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
)
from pipecat.services.elevenlabs.tts import ELEVENLABS_MULTILINGUAL_MODELS, ElevenLabsTTSService
from pipecat.utils.text.base_text_aggregator import Aggregation, AggregationType
from pipecat.utils.text.simple_text_aggregator import SimpleTextAggregator
from websockets.protocol import State

from .openai_reader import ERROR_PREFIX as READER_ERROR
from .openai_reader import RATE, NoGap, OpenAIReader
from . import lines, own_lines
from .own_lines import OwnLines, Refused, Unpaid, fill

REFUSALS = (
    "payment_issue",
    "payment_required",
    "past_due",
    "quota_exceeded",
    "exceeds your quota",
    "insufficient_credits",
    "invalid_api_key",
    "missing_permissions",
    "needs_authorization",
    "authentication_error",
    "authorization_error",
    "detected_unusual_activity",
)


class ElevenLabsRefused(Exception):
    """ElevenLabs answered that it will not speak for this account."""


def refusal(exception: Exception | None, text: str = "") -> str | None:
    """Why ElevenLabs refuses for payment, quota or authorisation; None for every other trouble."""
    if isinstance(exception, ElevenLabsRefused):
        return str(exception)
    response = getattr(exception, "response", None)
    details = f"{text} {exception or ''} {getattr(response, 'body', None) or ''}".lower()
    for word in REFUSALS:
        if word in details:
            return word
    status = getattr(response, "status_code", None)
    return f"HTTP {status}" if status in (401, 402, 403) else None


def _exhausted(message: str) -> bool:
    message = message.lower()
    return "failed to reconnect after" in message or "times immediately after connecting" in message


class _RefusalTap:
    """ElevenLabs messages, stopped at the one that refuses.

    An account with an unpaid invoice gets no error (seen on 2026-12-23): the reply only ends without any sound.
    """

    def __init__(self, websocket, replies: dict[str, _Reply]) -> None:
        self._websocket, self._replies = websocket, replies

    async def __aiter__(self):
        async for message in self._websocket:
            if '"error"' in message[:2000]:
                event = json.loads(message)
                if not event.get("audio"):
                    reason = refusal(None, json.dumps(event))
                    if reason:
                        raise ElevenLabsRefused(reason)
            if '"isFinal"' in message:
                event = json.loads(message)
                reply = self._replies.get(event.get("contextId"))
                if event.get("isFinal") is True and not event.get("audio") and reply is not None and reply.mute:
                    raise ElevenLabsRefused("a reply without sound")
            yield message


class _Reply:
    """What ElevenLabs was asked to say in one audio context, and how much of it came back."""

    def __init__(self, seconds: float = 0.0) -> None:
        self.texts: list[str] = []
        self.letters = 0
        self.seconds = self.before = seconds  # `before`: of a sentence from the store
        self.started = bool(seconds)
        self.closed = False

    @property
    def mute(self) -> bool:
        return self.seconds == self.before and any(c.isalnum() for text in self.texts for c in text)

    def unspoken(self, partial_word: str = "") -> list[str]:
        left, rest = self.letters + len(partial_word), []
        for text in self.texts:
            words, index = text.split(), 0
            while index < len(words) and left >= len(words[index]):
                left -= len(words[index])
                index += 1
            if index < len(words):
                rest.append(" ".join(words[index:]))
                left = 0
        return rest


class FirstClauseAggregator(SimpleTextAggregator):
    """Release the first clause of a reply early, then whole sentences as usual.

    A comma counts only when a space follows, so "3,5" stays whole, and only after
    a few words, so "Không, ..." is not synthesized as a lone word. One of the
    robot's own sentences stays whole: its sound is there already.
    """

    MIN_WORDS = 3

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._first = True

    def start_reply(self) -> None:
        self._first = True

    async def _check_sentence_with_lookahead(self, char: str) -> Aggregation | None:
        if self._first and char == " " and self._text[-2:-1] in (",", ":"):
            clause = self._text.strip()
            if len(clause.split()) >= self.MIN_WORDS and not own_lines.begins(clause):
                self._first = False
                self._text = ""
                self._needs_lookahead = False
                return Aggregation(text=clause, type=AggregationType.SENTENCE)
        sentence = await super()._check_sentence_with_lookahead(char)
        if sentence:
            self._first = False
        return sentence


class ResilientElevenLabsTTSService(NoGap, ElevenLabsTTSService):
    """Recover the ElevenLabs socket without discarding the OpenAI session.

    Pipecat already retries its receive loop.  If those retries are exhausted it
    emits an error frame; the application can call :meth:`recover_connection`
    for a fresh, bounded reconnect rather than cancelling the whole pipeline.

    ElevenLabs can also deliver audio after an interrupted context was closed.
    Remember those retired IDs and discard their late packets quietly.  They
    must never recreate an old context or leak into the next reply.

    With a ``reader``, the OpenAI reader takes over for the rest of the session
    as soon as ElevenLabs refuses for payment, quota or authorisation, or stays
    out of reach after its retries. Until that is decided the reply is held, so
    the sentence that failed is spoken and not lost.

    The robot's own fixed sentences have a set in this voice, see own_lines.py. It is made and played only after ElevenLabs
    has spoken in this session: with an account that is refused the reader says everything, also the first confirmation.
    """

    speaker_name = "elevenlabs"
    HOLD_S = 20.0  # out of reach for this long while a reply waits: the reader speaks

    def __init__(
        self,
        *args,
        reconnect_attempts: int = 3,
        reconnect_initial_s: float = 0.5,
        latency_tracker=None,
        first_chunk: str = "sentence",
        reader: OpenAIReader | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if first_chunk == "clause":
            self._text_aggregator = FirstClauseAggregator(
                aggregation_type=self._text_aggregation_mode
            )
        self._hb_reconnect_attempts = reconnect_attempts
        self._hb_reconnect_initial_s = reconnect_initial_s
        self._hb_latency_tracker = latency_tracker
        self._hb_reconnect_lock = asyncio.Lock()
        self._hb_retired_contexts: deque[str] = deque(maxlen=64)
        self._hb_reader = self.reader = reader
        self._hb_reading = False  # the reader has taken over; never undone in this session
        self._hb_recovering = False
        self._hb_replies: dict[str, _Reply] = {}
        self._hb_held: dict[str, float] = {}  # context -> since when it waits for a connection
        self._hb_tasks: dict[str, asyncio.Task] = {}
        self._hb_stored: deque[str] = deque(maxlen=64)  # replies from the store: ElevenLabs does not know them
        self._hb_spoke = False  # ElevenLabs has given sound in this session
        self.lines: OwnLines | None = None
        if reader is not None:
            reader.attach(self)
            sound = [self._settings.voice, self._settings.model, self._voice_settings, str(self._settings.language)]
            self._hb_sound = "elevenlabs/" + hashlib.sha256(json.dumps(sound).encode()).hexdigest()
            self.lines = OwnLines(self._hb_sound, RATE, found=lines.current())

    def sound_missing(self, found) -> int:
        return OwnLines(self._hb_sound, RATE, found=found).sound_missing() if self.lines is not None else 0

    async def use_lines(self) -> None:
        if self.lines is not None:
            self.lines = OwnLines(self._hb_sound, RATE, found=lines.current())
        if self.reader is not None:
            await self.reader.use_lines()

    @property
    def reading(self) -> bool:
        return self._hb_reading

    def _retire_context(self, context_id: str | None) -> None:
        if context_id and context_id not in self._hb_retired_contexts:
            self._hb_retired_contexts.append(context_id)

    async def process_frame(self, frame, direction):
        if isinstance(frame, LLMFullResponseStartFrame) and isinstance(
            self._text_aggregator, FirstClauseAggregator
        ):
            self._text_aggregator.start_reply()
        await super().process_frame(frame, direction)

    def should_recover_after_error(self, error_frame) -> bool:
        """Let Pipecat finish its own reconnect before starting another one.

        Pipecat reports an ErrorFrame after *each* failed reconnect attempt.
        Starting our recovery on the first frame closes the socket while its
        receive loop is still retrying, extending the period without speech.
        """
        message = str(getattr(error_frame, "error", ""))
        return _exhausted(message) or not self._reconnect_in_progress

    async def append_to_audio_context(self, context_id, frame):
        if not context_id:
            return
        # ``None`` is Pipecat's internal deletion sentinel. It must still reach
        # the queue or the context task/map would leak during reconnect.
        if context_id in self._hb_retired_contexts and frame is not None:
            return
        if frame is not None and self._hb_latency_tracker:
            self._hb_latency_tracker.mark("first_tts_pcm")
        reply = self._hb_replies.get(context_id)
        if reply is not None and isinstance(frame, TTSAudioRawFrame):
            reply.seconds += len(frame.audio) / 2 / frame.sample_rate
            self._hb_spoke = True
        await super().append_to_audio_context(context_id, frame)

    async def _send_text(self, text: str, context_id: str):
        if self._hb_latency_tracker:
            self._hb_latency_tracker.mark("first_tts_text_sent")
        await super()._send_text(text, context_id)

    async def on_audio_context_interrupted(self, context_id: str):
        self._retire_context(context_id)
        self._hb_forget(context_id)
        if self._hb_reader is not None:
            await self._hb_reader.cancel(context_id)  # also a sentence from the store
        await super().on_audio_context_interrupted(context_id)

    async def on_audio_context_completed(self, context_id: str):
        self._retire_context(context_id)
        self._hb_forget(context_id)
        await super().on_audio_context_completed(context_id)

    # The change to the reader

    def _hb_forget(self, context_id: str) -> None:
        self._hb_replies.pop(context_id, None)
        self._hb_held.pop(context_id, None)

    def _hb_task(self, name: str, work) -> None:
        """Start one task of this name, unless it is running already."""
        task = self._hb_tasks.get(name)
        if task is None or task.done():
            self._hb_tasks[name] = self.create_task(work())

    async def _use_reader(self, reason: str) -> None:
        if self._hb_reader is None or self._hb_reading:
            return
        self._hb_reading = True
        self._disconnecting = True  # ends the retries of Pipecat
        logger.warning(
            "ElevenLabs is out ({}): the OpenAI reader {}/{} speaks for the rest of this session",
            reason, self._hb_reader.model, self._hb_reader.voice,
        )
        websocket, self._websocket = self._websocket, None
        if websocket is not None:
            self._hb_task("close", websocket.close)
        self._hb_reader.start()
        self._hb_held.clear()
        replies, self._hb_replies = self._hb_replies, {}
        for context_id, reply in replies.items():
            await self._hb_reader.adopt(context_id, started=reply.started, seconds=reply.seconds)
            for text in reply.unspoken(self._partial_word):
                await self._hb_reader.say(text, context_id)
            if reply.closed:
                await self._hb_reader.finish(context_id)

    def _hb_hold(self, context_id: str) -> None:
        self._hb_held.setdefault(context_id, time.monotonic())
        self._hb_task("hold", self._hb_keep_held)

    async def _hb_keep_held(self) -> None:
        while self._hb_held and not self._hb_reading:
            if time.monotonic() - min(self._hb_held.values()) > self.HOLD_S:
                await self._use_reader("cannot be reached")
                return
            for context_id in self._hb_held:
                self._refresh_audio_context(context_id)
            await asyncio.sleep(1.0)

    async def _hb_make(self, text: str) -> None:
        """One of the robot's own sentences for the store: a request of its own, nothing of it reaches a reply."""
        body = {"text": text, "model_id": self._settings.model}
        if self._voice_settings:
            body["voice_settings"] = self._voice_settings
        if self._settings.model in ELEVENLABS_MULTILINGUAL_MODELS and self._settings.language:
            body["language_code"] = str(self._settings.language)
        url = f"{self._url.replace('ws', 'http', 1)}/v1/text-to-speech/{self._settings.voice}"
        try:
            async with aiohttp.ClientSession() as session, session.post(
                    url, json=body, params={"output_format": f"pcm_{RATE}"}, headers={"xi-api-key": self._api_key}) as response:
                sound = await response.read()  # raises when it is cut
                if response.status != 200:
                    why = sound[:300].decode("utf-8", "replace")
                    raise (Refused if refusal(None, why) or response.status in (401, 402, 403) else Unpaid)(f"HTTP {response.status} {why}")
        except aiohttp.ClientConnectorError as error:
            raise Unpaid(str(error)) from error
        if await asyncio.to_thread(self.lines.put, text, sound):
            logger.info("Kept for the next time: {!r}", text)
        else:
            logger.warning("Not kept, no whole sentence: {!r}", text)

    async def _hb_say_held(self) -> None:
        """ElevenLabs is back: ask again for what it did not say. The new connection knows no context."""
        held, self._hb_held = list(self._hb_held), {}
        for context_id in held:
            reply = self._hb_replies.get(context_id)
            if reply is None:
                continue
            texts = reply.unspoken(self._partial_word)
            reply.texts, reply.letters = texts, 0
            await self._hb_open(context_id, reply.seconds)
            for text in texts:
                await self._send_text(text, context_id)
            if reply.closed:
                await self._close_context(context_id)

    async def _hb_open(self, context_id: str, seconds: float) -> None:
        """ElevenLabs does not know this reply, of which `seconds` were heard already."""
        self._reset_alignment_state(context_id)
        self._cumulative_time = seconds
        opening = {"text": " ", "context_id": context_id}
        if self._voice_settings:
            opening["voice_settings"] = self._voice_settings
        self._context_init_sent.add(context_id)
        await self._websocket.send(json.dumps(opening))

    async def run_tts(self, text: str, context_id: str):
        if self._hb_reader is None:
            async for frame in super().run_tts(text, context_id):
                yield frame
            return
        if not self._hb_reading and (self._websocket is None or self._websocket.state is State.CLOSED):
            await self._connect()
        if self._hb_reading:
            if self._hb_latency_tracker:
                self._hb_latency_tracker.mark("first_tts_text_sent")
            await self._hb_reader.say(text, context_id)
            yield None
            return
        if self._hb_spoke and context_id not in self._hb_replies and (sound := self.lines.get(text)) is not None:
            if context_id not in self._hb_stored:
                self._hb_stored.append(context_id)
            await self._hb_reader.play(text, context_id, sound)
            yield None
            return
        before = None
        if context_id in self._hb_stored:  # it began with a sentence from the store
            before = self._hb_reader.let_go(context_id)
            self._hb_stored.remove(context_id)
        reply = self._hb_replies.setdefault(context_id, _Reply(before or 0.0))
        reply.texts.append(text)
        if before is not None and self._websocket is not None:
            try:
                await self._hb_open(context_id, before)
            except Exception as error:  # super().run_tts() below notices it as well
                logger.debug("ElevenLabs did not open a reply: {}", error)
        if self._websocket is None:
            if not self.audio_context_available(context_id):
                await self.create_audio_context(context_id)
                await self.start_ttfb_metrics()
                reply.started = True
                yield TTSStartedFrame(context_id=context_id)
            self._hb_hold(context_id)
            self._hb_task("recover", self.recover_connection)
            return
        async for frame in super().run_tts(text, context_id):
            if isinstance(frame, TTSStartedFrame):
                reply.started = True
            elif isinstance(frame, (TTSStoppedFrame, ErrorFrame)):  # the text could not be sent
                if not self._hb_reading:
                    logger.warning("ElevenLabs did not take a sentence; it is kept")
                    self._hb_hold(context_id)
                continue
            yield frame

    async def add_word_timestamps(self, word_times, context_id=None, *args, **kwargs):
        reply = self._hb_replies.get(context_id)
        if reply is not None:
            reply.letters += sum(len(word) for word, _ in word_times)
        await super().add_word_timestamps(word_times, context_id, *args, **kwargs)

    async def on_turn_context_completed(self):
        context_id = self._turn_context_id
        if context_id in self._hb_replies:
            self._hb_replies[context_id].closed = True
        await super().on_turn_context_completed()
        if self._hb_reader is not None:
            await self._hb_reader.finish(context_id)  # does nothing with a reply of ElevenLabs

    async def flush_audio(self, context_id=None):
        if (context_id or self.get_active_audio_context_id()) not in self._hb_stored:
            await super().flush_audio(context_id)

    async def _close_context(self, context_id: str):
        if context_id not in self._hb_stored:
            await super()._close_context(context_id)

    async def remove_active_audio_context(self):
        """Pipecat ends the reply whenever it closes the connection; keep one that has more to say or comes from the store."""
        if self._hb_reading or self._playing_context_id in self._hb_stored:
            return
        if self._hb_reader is not None and (self._hb_recovering or not self._disconnecting):
            for context_id, reply in self._hb_replies.items():
                if not reply.closed or reply.unspoken(self._partial_word):
                    self._hb_hold(context_id)
        if self._playing_context_id not in self._hb_held:
            await super().remove_active_audio_context()

    def _get_websocket(self):
        websocket = super()._get_websocket()
        return websocket if self._hb_reader is None else _RefusalTap(websocket, self._hb_replies)

    async def _connect_websocket(self):
        if self._hb_reading:
            return
        await super()._connect_websocket()
        if self._websocket is not None and self._hb_held:
            await self._hb_say_held()

    async def _hb_shut(self) -> None:
        tasks, self._hb_tasks = self._hb_tasks, {}
        self._hb_held.clear()
        for task in tasks.values():
            if not task.done():
                await self.cancel_task(task)
        if self._hb_reader is not None:
            await self._hb_reader.stop()

    async def start(self, frame):
        await super().start(frame)
        if self._hb_reader is not None:
            self._hb_reader.start()  # connected in advance: the change of voice then costs no time
            self._hb_task("fill", lambda: fill(self.lines, self._hb_make, lambda: self._hb_spoke and not self._hb_reading and self._hb_reader.idle()))

    async def stop(self, frame):
        await super().stop(frame)
        await self._hb_shut()

    async def cancel(self, frame):
        await self._hb_shut()
        await super().cancel(frame)

    async def cleanup(self):
        await self._hb_shut()
        await super().cleanup()

    async def _maybe_try_reconnect(self, error_message, report_error, error=None):
        if self._hb_reader is not None and not self._disconnecting:
            reason = refusal(error, error_message)
            if reason:
                await self._use_reader(reason)
                return False
        return await super()._maybe_try_reconnect(error_message, report_error, error)

    async def push_error_frame(self, error):
        message = str(error.error)
        if self._hb_reader is not None and not message.startswith(READER_ERROR):
            if self._hb_reading:
                logger.debug("ElevenLabs trouble after the change of voice: {}", message)
                return
            reason = refusal(error.exception, message)
            if reason is None and _exhausted(message):
                reason = "cannot be reached"
            if reason:
                await self._use_reader(reason)
                return
        await super().push_error_frame(error)

    async def _update_settings(self, delta):
        """Refuse a runtime change of speaker; other settings may still be tuned."""
        voice = getattr(delta, "voice", None)
        if isinstance(voice, str) and voice != self._settings.voice:
            logger.error("Rejected a TTS settings update that would change the speaker")
            return {}
        return await super()._update_settings(delta)

    async def recover_connection(self) -> bool:
        """Try a fresh WebSocket connection while leaving the pipeline alive."""
        if self._hb_reading:
            return await self._hb_reader.recover()
        waited = self._hb_reconnect_lock.locked()
        async with self._hb_reconnect_lock:
            if waited and self._websocket is not None and self._websocket.state is State.OPEN:
                return True  # somebody else has just done it
            self._hb_recovering = True
            try:
                if await self._hb_reconnect():
                    return True
            finally:
                self._hb_recovering = False
            if self._hb_reader is None:
                return False
            await self._use_reader("cannot be reached")
            return True

    async def _hb_reconnect(self) -> bool:
        delay = self._hb_reconnect_initial_s
        for attempt in range(1, self._hb_reconnect_attempts + 1):
            try:
                # The failed receive loop may leave contexts that can no
                # longer receive a final packet. Retire them before the
                # base disconnect removes its bookkeeping.
                for context_id in tuple(self.get_audio_contexts()):
                    if context_id not in self._hb_replies and context_id not in self._hb_stored:
                        self._retire_context(context_id)
                await self._disconnect()
                await self._connect()
                if self._hb_reading:
                    return True
                if self._websocket is not None:
                    logger.info(
                        "ElevenLabs connection recovered attempt={}", attempt
                    )
                    return True
            except Exception as error:
                logger.warning(
                    "ElevenLabs reconnect attempt={} failed: {}", attempt, error
                )
            if attempt < self._hb_reconnect_attempts:
                await asyncio.sleep(delay)
                delay *= 2
        return False
