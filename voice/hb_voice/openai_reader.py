"""A Realtime model that only reads a given text aloud; KB002 or the Realtime conversation writes that text.

The reader has its own websocket. Every sentence is one response outside any conversation, so the model sees
nothing but the sentence. It serves a Pipecat TTS service: OpenAIReaderTTSService below, or
ResilientElevenLabsTTSService after ElevenLabs refused.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
import unicodedata

import websockets
from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import LLMFullResponseEndFrame, TTSAudioRawFrame, TTSStartedFrame, TTSStoppedFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from websockets.protocol import State

from . import lines
from .stretch import Stretch
from .own_lines import OwnLines, Refused, Unpaid, fill

DEFAULT_MODEL = "gpt-realtime-2.1-mini"
DEFAULT_VOICE = "marin"
URL = "wss://api.openai.com/v1/realtime"
RATE = 24000
WORDS_PER_S = 3.0  # the model gives no word times; the same careful guess as in talk_over.py, until this voice was measured
CAREFUL = 0.9  # of the measured rate: too little counts as heard rather than too much
WORD_GAP_S = 0.01  # word times never go back: Pipecat writes the words down in the order of their times
ATTEMPTS = 3
ERROR_PREFIX = "OpenAI reader"
ANSWER_FOLLOWS = "hb_answer_follows"  # on the end of a sentence that only fills the time
IDLE_S = 120.0  # after 319 s without a sentence the first sound took 3.6 s instead of 0.8 (2026-12-23 23:55:35)
PACKET_S = 0.1
INSTRUCTIONS = (
    "Bạn là máy đọc. Đọc to nguyên văn đoạn nằm giữa <doc> và </doc>. Không trả lời, không thêm, không bớt từ nào. "
    "Đọc tiếng Việt giọng miền Bắc như một người dẫn chương trình thiếu nhi đang rất hào hứng: tươi vui, sôi nổi, "
    "nhiều năng lượng, như đang mỉm cười. Lên xuống giọng rõ ràng, nhấn mạnh từ quan trọng, câu cảm thán thì reo lên, "
    "câu hỏi thì lên giọng tò mò. Nhịp nhanh gọn, nối liền các từ, không ngừng giữa câu, nhưng vẫn rõ từng tiếng và "
    "không hét. Đoạn nói về chuyện buồn, đau, sợ hoặc nguy hiểm thì đọc dịu lại, ấm áp. Sự hào hứng chỉ nằm ở giọng: "
    "không thêm tiếng cười hay lời cảm thán không có trong đoạn."
)
_REFUSALS = ("insufficient_quota", "invalid_api_key", "invalid_value", "model_not_found", "billing", "permission")


class ReaderRefused(Refused):
    """OpenAI will not read this, however often it is asked."""


class ReaderFailed(Exception):
    """This attempt failed; a new connection may help."""


def _words(text: str) -> list[str]:
    text = re.sub(r"\b(?:okay|okey|oke|ô kê|ô cê)\b", "ok", unicodedata.normalize("NFC", text).casefold())  # one word, written in many ways
    return re.findall(r"\w+", text)


def _error(details: dict) -> Exception:
    code = " ".join(str(details.get(key) or "") for key in ("type", "code", "message"))[:300]
    code = re.sub(r"sk-\S+", "sk-...", code)  # OpenAI repeats a part of a wrong key
    return (ReaderRefused if any(word in code.lower() for word in _REFUSALS) else ReaderFailed)(code)


class _Job:
    def __init__(self, text: str, context_id: str) -> None:
        self.text, self.context_id = text, context_id
        self.response_id: str | None = None
        self.sounded = False  # something of `text` was heard
        self.cancelled_at: float | None = None
        self.odd = b""  # half a sample at the end of a packet
        self.seconds = 0.0  # of its sound
        self.keep: bytearray | None = None  # a sentence of the robot's own: its sound is kept for the next time
        self.silent = False  # only for later, nobody hears it now
        self.stretch: Stretch | None = None

    def go_on(self, rest: str) -> None:
        """What was heard is done with. From here on only the rest counts, and nothing of it has sounded yet."""
        self.text, self.sounded, self.seconds = rest, False, 0.0


class _Turn:
    def __init__(self, started: bool, seconds: float) -> None:
        self.started, self.seconds = started, seconds
        self.jobs: list[_Job] = []
        self.word_at = float("-inf")  # time of the last word so far
        self.closed = False
        self.touched = time.monotonic()


class OpenAIReader:
    """Reads sentences one after the other into the audio contexts of its host, a Pipecat TTS service."""

    OPEN_TURN_S = 30.0  # a reply without its end is given up after this silence

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        voice: str = DEFAULT_VOICE,
        url: str = URL,
        connect_timeout_s: float = 10.0,
        silence_s: float = 8.0,
        retry_s: float = 0.3,
        speed: float = 1.0,
    ) -> None:
        self.speed = speed
        self._api_key, self.model, self.voice, self._url = api_key, model, voice, url
        self._connect_timeout_s, self._silence_s, self._retry_s = connect_timeout_s, silence_s, retry_s
        self._host: TTSService | None = None
        self._socket = None
        self._opened_at = 0.0
        self._connecting = asyncio.Lock()
        self._jobs: asyncio.Queue[_Job] = asyncio.Queue()
        self._current: _Job | None = None
        self._turns: dict[str, _Turn] = {}
        self._tasks: list = []
        self._resampler = create_stream_resampler()
        self.words_per_s = WORDS_PER_S
        self.instructions, self.lines = self.store_of(lines.current())
        self._filling: asyncio.Task | None = None
        self.idle = lambda: False  # whether nobody speaks and nothing runs; without it nothing is read in advance
        self._read_at = float("-inf")  # the last sentence for somebody
        self._spare: OpenAIReader | None = None  # makes sentences in advance

    def attach(self, host: TTSService) -> None:
        self._host = host

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [self._host.create_task(work) for work in (self._work(), self._keep_contexts())]
            self._filling = self._host.create_task(self._fill())

    async def stop(self) -> None:
        tasks, self._tasks, self._filling = [*self._tasks, *filter(None, [self._filling])], [], None
        for task in tasks:
            await self._host.cancel_task(task)
        self._turns.clear()
        await self._hang_up()

    def store_of(self, found: lines.LineSet | None) -> tuple[str, OwnLines]:
        """How this voice reads a set of sentences, and where the sound of that set is."""
        instructions = INSTRUCTIONS if found is None else found.manner(INSTRUCTIONS)
        manner = hashlib.sha256(instructions.encode()).hexdigest()[:12]  # another way of reading is another sound
        return instructions, OwnLines(f"openai/{self.model}/{self.voice}/{manner}", RATE, found=found)

    def sound_missing(self, found: lines.LineSet) -> int:
        return self.store_of(found)[1].sound_missing()

    async def use_lines(self) -> None:
        """The set of sentences is another one now, and nothing is being read. Nothing is read in the old manner after the first step."""
        self.instructions, self.lines = self.store_of(lines.current())
        old, self._socket = self._socket, None
        filling, self._filling = self._filling, None
        if filling is not None:
            await self._host.cancel_task(filling)
        if self._tasks:
            self._filling = self._host.create_task(self._fill())
        if old is not None:
            await old.close()  # _next() takes a new connection, with the new instructions

    # What the host calls

    async def adopt(self, context_id: str, *, started: bool = False, seconds: float = 0.0) -> _Turn:
        """Take over a reply; `started` and `seconds` tell what another voice already did in it."""
        turn = self._turns.get(context_id)
        if turn is None:
            turn = self._turns[context_id] = _Turn(started, seconds)
        if not turn.started:
            turn.started = True
            if not self._host.audio_context_available(context_id):
                await self._host.create_audio_context(context_id)
                await self._host.start_ttfb_metrics()
            await self._host.append_to_audio_context(context_id, TTSStartedFrame(context_id=context_id))
        return turn

    def prepare(self, text: str | None) -> None:
        """This will perhaps be said soon. A voice that costs money makes nothing before it is certain."""

    async def say(self, text: str, context_id: str) -> None:
        turn = await self.adopt(context_id)
        job = _Job(text, context_id)
        self._read_at = time.monotonic()
        if not turn.jobs and (sound := self.lines.get(text)) is not None:
            await self.play(text, context_id, sound)
            return
        turn.jobs.append(job)
        turn.touched = time.monotonic()
        await self._jobs.put(job)

    async def play(self, text: str, context_id: str, sound: bytes) -> None:
        """A sentence that is there already, at RATE. ElevenLabs uses this for its own set."""
        turn = await self.adopt(context_id)
        job = _Job(text, context_id)
        logger.info("Said from the store: {!r}", text)
        for start in range(0, len(sound), size := int(PACKET_S * RATE) * 2):
            await self._sound(job, sound[start:start + size])
        await self._flush(job)
        turn.touched = time.monotonic()

    def let_go(self, context_id: str) -> float | None:
        """ElevenLabs goes on in a reply that began with play(): its seconds so far, None when it is not here."""
        turn = self._turns.pop(context_id, None)
        return None if turn is None else turn.seconds

    async def finish(self, context_id: str | None) -> None:
        """No more text for this reply: end it after the last sentence."""
        turn = self._turns.get(context_id)
        if turn is None:
            return
        turn.closed = True
        if not turn.jobs:
            del self._turns[context_id]
            await self._host.append_to_audio_context(context_id, TTSStoppedFrame(context_id=context_id))
            await self._host.remove_audio_context(context_id)

    async def cancel(self, context_id: str) -> None:
        """Somebody talks over this reply: nothing more of it may be heard."""
        turn = self._turns.pop(context_id, None)
        for job in turn.jobs if turn else ():
            job.cancelled_at = time.monotonic()
            if job is self._current and job.response_id:
                await self._send_cancel(job)

    async def recover(self) -> bool:
        for attempt in range(1, ATTEMPTS + 1):
            try:
                await self._connect()
                return True
            except Exception as error:
                logger.warning("OpenAI reader reconnect attempt={} failed: {}", attempt, error)
                if attempt < ATTEMPTS:
                    await asyncio.sleep(self._retry_s * attempt)
        return False

    # Connection

    def _is_open(self) -> bool:
        return self._socket is not None and self._socket.state is State.OPEN

    async def _connect(self) -> None:
        async with self._connecting:
            if self._is_open():
                return
            self._socket, self._opened_at = await self._open(), time.monotonic()
            logger.info("OpenAI reader is connected: {}/{}", self.model, self.voice)

    async def _open(self):
        socket = await websockets.connect(
            f"{self._url}?model={self.model}",
            additional_headers={"Authorization": f"Bearer {self._api_key}"},
            max_size=None,
            open_timeout=self._connect_timeout_s,
        )
        await socket.send(json.dumps({
            "type": "session.update",
            "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "audio": {"output": {"voice": self.voice, "format": {"type": "audio/pcm", "rate": RATE}}},
                "instructions": self.instructions,
            },
        }))
        return socket

    async def refresh(self) -> None:
        """Somebody is about to speak after a long silence: take a new connection while nobody waits for one. Costs no tokens."""
        if not self._tasks or time.monotonic() - max(self._opened_at, self._read_at) < IDLE_S:
            return
        try:
            socket = await self._open()
        except Exception as error:
            logger.warning("OpenAI reader kept its old connection: {}", error)
            return
        if self._current is None and self._jobs.empty() and self._tasks:
            socket, self._socket, self._opened_at = self._socket, socket, time.monotonic()
            logger.info("OpenAI reader has a new connection after a long silence")
        if socket is not None:
            await socket.close()

    async def _fill(self) -> None:
        """Make the robot's own sentences in advance, once this voice has spoken for somebody."""
        mine = self.lines
        try:
            await fill(mine, self._make, lambda: self.lines is mine and self._read_at > float("-inf") and self.idle() and self._current is None and self._jobs.empty())
        finally:
            spare, self._spare = self._spare, None
            if spare is not None:
                await spare._hang_up()

    async def _make(self, text: str) -> None:
        """On a connection of its own, so a sentence that somebody waits for is never behind it."""
        if self._spare is None:
            self._spare = OpenAIReader(api_key=self._api_key, model=self.model, voice=self.voice, url=self._url,
                                       connect_timeout_s=self._connect_timeout_s, silence_s=self._silence_s)
            self._spare.instructions, self._spare.lines = self.instructions, self.lines
        job = _Job(text, "")
        job.silent = True
        try:
            await self._spare._connect()
        except Exception as error:
            raise Unpaid(f"no connection: {error or type(error).__name__}") from error
        try:
            await self._spare._ask(job)
        except BaseException:
            await self._spare._hang_up()  # what is still under way must not be taken for the next sentence
            raise

    async def _hang_up(self) -> None:
        socket, self._socket = self._socket, None
        if socket is not None:
            try:
                await asyncio.wait_for(socket.close(), 1.0)
            except Exception:
                pass

    async def _next(self) -> _Job:
        """The next sentence; until it comes, the connection is kept open."""
        delay = 1.0
        while True:
            if not self._jobs.empty():
                return self._jobs.get_nowait()
            if not self._is_open():
                try:
                    await self._connect()
                except Exception as error:
                    logger.warning("OpenAI reader is not connected, next try in {:.0f}s: {}", delay, error)
                    try:
                        return await asyncio.wait_for(self._jobs.get(), delay)
                    except TimeoutError:
                        delay = min(delay * 2, 30.0)
                    continue
            job = asyncio.ensure_future(self._jobs.get())
            closed = asyncio.ensure_future(self._socket.wait_closed())
            try:
                await asyncio.wait({job, closed}, return_when=asyncio.FIRST_COMPLETED)
                if job.done():
                    return job.result()
            finally:
                job.cancel()
                closed.cancel()
            if time.monotonic() - self._opened_at > 5.0:
                delay = 1.0
            else:  # accepted and closed at once: do not knock without a pause
                try:
                    return await asyncio.wait_for(self._jobs.get(), delay)
                except TimeoutError:
                    delay = min(delay * 2, 30.0)

    # Reading

    async def _work(self) -> None:
        while True:
            job = await self._next()
            if job.cancelled_at is None:
                self._current = job
                try:
                    await self._read(job)
                finally:
                    self._current = None
            turn = self._turns.get(job.context_id)
            if turn is not None and job in turn.jobs:
                turn.jobs.remove(job)
                turn.touched = time.monotonic()
                if turn.closed:
                    await self.finish(job.context_id)

    async def _read(self, job: _Job) -> None:
        problem: Exception | None = None
        for attempt in range(1, ATTEMPTS + 1):
            try:
                await self._connect()
                if job.cancelled_at is None:
                    await self._ask(job)
                return
            except ReaderRefused as error:
                problem = error
                break
            except Exception as error:
                problem = error
                await self._hang_up()
                if job.cancelled_at is not None:
                    return
                if job.sounded:  # beginning again would repeat words
                    logger.warning("OpenAI reader lost the end of a sentence: {}", error)
                    return
                logger.warning("OpenAI reader attempt={} failed: {}", attempt, error or type(error).__name__)
                if attempt < ATTEMPTS:
                    await asyncio.sleep(self._retry_s * attempt)
        await self._host.push_error(f"{ERROR_PREFIX} could not speak: {problem}", exception=problem)

    async def _ask(self, job: _Job) -> None:
        job.response_id = None
        job.keep = bytearray() if self.lines.wants(job.text) else None
        text = re.sub(r"</?doc>", " ", job.text)
        await self._socket.send(json.dumps({
            "type": "response.create",
            "response": {
                "conversation": "none",
                "input": [{
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"<doc>{text}</doc>"}],
                }],
            },
        }))
        said, last = None, time.monotonic()
        while True:
            try:
                message = await asyncio.wait_for(self._socket.recv(), 0.25)
            except TimeoutError:
                now = time.monotonic()
                if job.cancelled_at is not None and now - job.cancelled_at > 1.0:
                    raise ReaderFailed("the cancelled sentence did not end")
                if now - last > self._silence_s:
                    raise ReaderFailed("no answer")
                continue
            event = json.loads(message)
            kind = event.get("type")
            if kind == "error":
                details = event.get("error") or {}
                if str(details.get("code") or "").startswith("response_cancel"):
                    continue  # the sentence was over before the cancel came
                raise _error(details)
            response = event.get("response") or {}
            if kind == "response.created" and job.response_id is None:
                job.response_id, last = response.get("id"), time.monotonic()
                if job.cancelled_at is not None:
                    await self._send_cancel(job)
                continue
            if (event.get("response_id") or response.get("id")) != job.response_id:
                continue
            last = time.monotonic()
            if kind == "response.output_audio.delta":
                await self._sound(job, base64.b64decode(event["delta"]))
            elif kind == "response.output_audio_transcript.done":
                said = event.get("transcript") or ""
            elif kind == "response.done":
                if job.cancelled_at is not None:
                    return
                if response.get("status") != "completed":
                    details = response.get("status_details") or {}
                    raise _error(details.get("error") or {"code": details.get("reason") or response.get("status")})
                if not job.sounded:
                    raise ReaderFailed("an answer without sound")
                right = said is not None and _words(said) == _words(text)
                if not job.silent:
                    await self._flush(job)
                if job.keep and right and await asyncio.to_thread(self.lines.put, job.text, bytes(job.keep)):
                    logger.info("Kept for the next time: {!r}", job.text)
                if job.silent:
                    if not right:
                        logger.warning("Not kept, the reader said something else: text={!r} said={!r}", job.text, said)
                    return
                if (count := len(job.text.split())) >= 4:
                    measured = min(max(CAREFUL * count / job.seconds, 2.5), 6.0)
                    self.words_per_s += 0.3 * (measured - self.words_per_s)
                if said is not None and not right:
                    logger.warning("OpenAI reader said something else: text={!r} said={!r}", job.text, said)
                return

    async def _send_cancel(self, job: _Job) -> None:
        try:
            await asyncio.wait_for(
                self._socket.send(json.dumps({"type": "response.cancel", "response_id": job.response_id})), 0.5
            )
        except Exception as error:
            logger.debug("OpenAI reader cancel was not sent: {}", error)

    async def _sound(self, job: _Job, pcm: bytes) -> None:
        pcm = job.odd + pcm
        even = len(pcm) & ~1
        pcm, job.odd = pcm[:even], pcm[even:]
        if job.keep is not None:
            job.keep += pcm
        if job.silent:
            job.sounded = job.sounded or bool(pcm)
            return
        if self.speed != 1.0 and pcm:       # behind job.keep: what is kept has the speed of the voice itself
            job.stretch = job.stretch or Stretch(self.speed, RATE)
            pcm = job.stretch.put(pcm)
        await self._out(job, pcm)

    async def _out(self, job: _Job, pcm: bytes) -> None:
        turn = self._turns.get(job.context_id)
        if job.cancelled_at is not None or turn is None or not pcm:
            return
        first, begins = not job.sounded, turn.seconds
        job.sounded = True
        turn.seconds += len(pcm) / 2 / RATE
        job.seconds += len(pcm) / 2 / RATE
        await self._append(job, pcm)
        if first and job.cancelled_at is None:
            # A guess that is too slow puts the last words of one sentence behind the first ones of the next. The sound was
            # always in order, but on 2026-12-24 the transcript was not: "bình cứu hỏa Bạn để thử chỉ. nói rõ hơn vị trí".
            times = []
            for index, word in enumerate(job.text.split()):
                turn.word_at = max(begins + index / self.words_per_s, turn.word_at + WORD_GAP_S)
                times.append((word, turn.word_at))
            await self._host.add_word_timestamps(times, job.context_id)

    async def _append(self, job: _Job, pcm: bytes) -> None:
        rate = self._host.sample_rate
        if rate != RATE:
            pcm = await self._resampler.resample(pcm, RATE, rate)
        if pcm and job.cancelled_at is None:
            await self._host.append_to_audio_context(
                job.context_id, TTSAudioRawFrame(pcm, rate, 1, context_id=job.context_id)
            )

    async def _flush(self, job: _Job) -> None:
        """The stretcher and a resampler hold back the last few milliseconds; push them out."""
        if job.stretch is not None:
            await self._out(job, job.stretch.end())
        if self._host.sample_rate != RATE:
            await self._append(job, bytes(RATE // 10 * 2))

    async def _keep_contexts(self) -> None:
        """Pipecat ends an audio context after 3 s without a frame; a reply that waits for its sound needs longer."""
        while True:
            await asyncio.sleep(1.0)
            for context_id, turn in list(self._turns.items()):
                if turn.jobs or time.monotonic() - turn.touched < self.OPEN_TURN_S:
                    self._host._refresh_audio_context(context_id)
                else:
                    await self.finish(context_id)


class NoGap:
    """Pipecat reads nothing on until the speaker is silent. Behind a sentence that only fills the time the answer would then begin about
    1 s late, so here it is read on as soon as all the sound of that sentence has gone to the speaker, which plays one after the other.
    Not earlier: with two sounds in the making Pipecat loses the end of the second answer and writes its words down twice."""

    _hb_followed = None  # the audio context of such a sentence

    async def process_frame(self, frame, direction):
        if isinstance(frame, LLMFullResponseEndFrame) and frame.metadata.get(ANSWER_FOLLOWS):
            self._hb_followed = self._turn_context_id
        await super().process_frame(frame, direction)

    async def on_audio_context_completed(self, context_id: str):
        await super().on_audio_context_completed(context_id)
        if context_id == self._hb_followed:
            self._hb_followed = None
            await self._maybe_resume_frame_processing()


class OpenAIReaderTTSService(NoGap, TTSService):
    """tts.provider "openai_reader": the same frames as the ElevenLabs service, spoken by the reader."""

    speaker_name = "openai_reader"

    def __init__(self, reader: OpenAIReader, *, latency_tracker=None, **kwargs) -> None:
        super().__init__(
            push_text_frames=False,
            push_stop_frames=False,
            pause_frame_processing=True,
            settings=TTSSettings(model=reader.model, voice=reader.voice, language=None),
            **kwargs,
        )
        self._reader = self.reader = reader
        self._latency_tracker = latency_tracker
        reader.attach(self)

    def can_generate_metrics(self) -> bool:
        return True

    async def start(self, frame):
        await super().start(frame)
        self._reader.start()

    async def stop(self, frame):
        await super().stop(frame)
        await self._reader.stop()

    async def cancel(self, frame):
        await super().cancel(frame)
        await self._reader.stop()

    async def cleanup(self):
        await super().cleanup()
        await self._reader.stop()

    async def run_tts(self, text: str, context_id: str):
        if self._latency_tracker:
            self._latency_tracker.mark("first_tts_text_sent")
        await self._reader.say(text, context_id)
        await self.start_tts_usage_metrics(text)
        yield None

    async def append_to_audio_context(self, context_id, frame):
        if self._latency_tracker and isinstance(frame, TTSAudioRawFrame):
            self._latency_tracker.mark("first_tts_pcm")
        await super().append_to_audio_context(context_id, frame)

    async def on_turn_context_completed(self):
        context_id = self._turn_context_id
        await super().on_turn_context_completed()
        await self._reader.finish(context_id)

    async def on_audio_context_interrupted(self, context_id: str):
        await self._reader.cancel(context_id)
        await super().on_audio_context_interrupted(context_id)

    def should_recover_after_error(self, error_frame) -> bool:
        return True

    def sound_missing(self, found) -> int:
        return self._reader.sound_missing(found)

    async def use_lines(self) -> None:
        await self._reader.use_lines()

    async def recover_connection(self) -> bool:
        return await self._reader.recover()
