"""The hands-free chain of run_bot around a strict fake Realtime server. No provider, no robot, no clock for silence.

Real: microphone and speaker processors, gate, Realtime service, aggregators, camera consent. Fake: the two audio
processes, the TTS, the server, the turn model and (loudness instead of Silero) the voice detection.

Speech is a constant sample value that stands for one phrase, so the server can write down exactly what it was sent.
Set HB_VOICE_ROOT to run the same rig on another copy of the voice package.
"""
import asyncio
import base64
import gc
import json
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(os.environ.get("HB_VOICE_ROOT") or Path(__file__).resolve().parents[3])
sys.path.insert(0, str(ROOT / "voice"))

import numpy as np  # noqa: E402
from hb_voice.app import ServerTurnRealtimeLLMService, ToolResultSafeAssistantAggregator  # noqa: E402
from hb_voice.camera_consent import CameraConsent  # noqa: E402
from hb_voice.gate import AudioGate  # noqa: E402
from hb_voice.input import UnitreeMicBridge  # noqa: E402
from hb_voice.latency import GestureTurnGuardProcessor  # noqa: E402
from hb_voice.output import UnitreeSpeakerBridge  # noqa: E402
from pipecat.adapters.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame, OutputAudioRawFrame, TTSStartedFrame,
    TTSStoppedFrame, TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.services.openai.realtime import events  # noqa: E402
from pipecat.services.openai.realtime import llm as realtime_llm  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

RATE, CHUNK = 24000, 1024  # 43 ms, as the 4096-byte reads at 48 kHz
CHUNK_S = CHUNK / RATE
USAGE = {"total_tokens": 2, "input_tokens": 1, "output_tokens": 1,
         "input_token_details": {"text_tokens": 1}, "output_token_details": {"text_tokens": 1}}


class Server:
    """One conversation. Everything the client may not do is answered with an error and kept in `errors`."""

    def __init__(self):
        self.script = {}        # what was said -> outputs, each {"say": text} or {"call": name}
        self.items = {}         # id -> (role, text), the conversation in order
        self.sent, self.errors, self.asked = [], [], []
        self.buffer = bytearray()
        self.phrases = {}       # sample value -> (phrase, samples spoken)
        self.active = None
        self.paused = False     # responses are created but say nothing until go()
        self.late = None        # a list: commit reports wait in it until release()
        self.think_s = 0.0      # an answer comes this many seconds of audio after it was asked for
        self.fail_next = []     # "rate_limit", "failed", "busy"
        self.count = 0
        self.queue = asyncio.Queue()
        self.closed = False

    # ---- websocket
    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()

    async def close(self):
        self.closed = True

    def emit(self, kind, **body):
        self.count += 1
        self.queue.put_nowait(json.dumps({"type": kind, "event_id": f"srv_{self.count}", **body}))

    def error(self, code, event_id=None):
        self.errors.append(code)
        self.emit("error", error={"type": "invalid_request_error", "code": code, "message": code, "event_id": event_id})

    async def send(self, text):
        event = json.loads(text)
        self.sent.append(event)
        getattr(self, "on_" + event["type"].replace(".", "_"))(event, event.get("event_id"))

    # ---- client events
    def on_session_update(self, event, _):
        self.emit("session.updated", session=event["session"])

    def on_input_audio_buffer_append(self, event, _):
        self.buffer += base64.b64decode(event["audio"])

    def on_input_audio_buffer_clear(self, event, _):
        self.buffer.clear()
        self.emit("input_audio_buffer.cleared")

    def heard(self, pcm):
        """Phrases in the audio, in order. A phrase of which something is missing or doubled is marked."""
        samples = np.frombuffer(bytes(pcm), np.int16)
        out = []
        for run in np.split(samples, np.flatnonzero(np.diff(samples)) + 1):
            if len(run) and run[0]:
                phrase, length = self.phrases[int(run[0])]
                out.append(phrase if len(run) == length else f"{phrase}[{len(run) / length:.2f}]")
        return " ".join(out)

    def commit(self):
        self.count += 1
        item, text = f"user_{self.count}", self.heard(self.buffer)
        self.buffer.clear()
        self.items[item] = ("user", text)

        def report():
            self.emit("input_audio_buffer.committed", item_id=item, previous_item_id=None)
            self.emit("conversation.item.added", item={
                "id": item, "type": "message", "role": "user", "content": [{"type": "input_audio"}]})
            self.emit("conversation.item.input_audio_transcription.completed", item_id=item, content_index=0,
                      transcript=text)
        if self.late is None:
            report()
        else:
            self.late.append(report)

    def release(self):
        late, self.late = self.late, None
        for report in late:
            report()

    def on_input_audio_buffer_commit(self, event, event_id):
        if len(self.buffer) < RATE * 2 // 10:
            self.error("input_audio_buffer_commit_empty", event_id)
        else:
            self.commit()

    def on_conversation_item_create(self, event, event_id):
        item = event["item"]
        if item["type"] == "function_call_output" and f"call{item['call_id']}" not in self.items:
            self.error("invalid_tool_call_id", event_id)
            return
        self.count += 1
        text = item.get("output") or "".join(part.get("text") or "" for part in item.get("content") or [])
        self.items[item.get("id") or f"made_{self.count}"] = (item.get("role") or item["type"], text)

    def on_conversation_item_delete(self, event, event_id):
        if self.items.pop(event["item_id"], None) is None:
            self.error("item_delete_invalid_item_id", event_id)
        else:
            self.emit("conversation.item.deleted", item_id=event["item_id"])

    def on_response_cancel(self, event, event_id):
        if self.active is None:
            self.error("response_cancel_not_active", event_id)
        else:
            self.finish("cancelled")

    def on_response_create(self, event, event_id):
        failure = self.fail_next.pop(0) if self.fail_next else None
        if failure == "busy" or self.active is not None:
            self.error("conversation_already_has_active_response", event_id)
        elif failure == "rate_limit":
            self.error("rate_limit_exceeded", event_id)
        else:
            assert (event.get("response") or {}).get("output_modalities", ["text"]) == ["text"]  # it goes to the TTS
            response = event.get("response") or {}
            self.respond(failure, response.get("tool_choice") != "none", response.get("metadata"))

    def tick(self, seconds):
        if self.think_s and self.active is not None:
            self.active.waited += seconds
            if self.active.waited >= self.think_s:
                self.go()

    def respond(self, failure=None, tools=True, metadata=None):
        self.count += 1
        conversation = list(self.items.values())
        said = next(text for role, text in reversed(conversation) if role == "user")
        self.asked.append(said)
        outputs = self.script.get(said, [{"say": f"trả lời: {said}"}])
        if conversation[-1][0] == "function_call_output":
            # A stubborn model tries a refused call again.
            outputs = [{"call": "approach_object"}] if tools and "not_requested" in conversation[-1][1] else [
                {"say": "xong việc"}]
        self.active = SimpleNamespace(id=f"resp_{self.count}", outputs=outputs, made=[], failure=failure, waited=0.0, metadata=metadata)
        self.emit("response.created", response=self.response("in_progress"))
        if not self.paused and not self.think_s:
            self.go()

    def response(self, status, usage=None):
        details = {"error": {"message": "rate limit"}} if status == "failed" else None
        return {"id": self.active.id, "object": "realtime.response", "status": status, "status_details": details,
                "output": self.active.made, "usage": usage, "metadata": self.active.metadata}

    def start_outputs(self):
        """The items of the answer exist, nothing in them is finished."""
        for number, output in enumerate(self.active.outputs):
            key = f"{self.active.id}_{number}"
            if "call" in output:
                item = {"id": f"call{key}", "type": "function_call", "name": output["call"], "call_id": key,
                        "arguments": "{}"}
                self.items[item["id"]] = ("call", output["call"])
            else:
                item = {"id": f"msg{key}", "type": "message", "role": "assistant", "content": []}
                self.items[item["id"]] = ("assistant", output["say"])
            self.active.made.append(item)
            self.emit("response.output_item.added", response_id=self.active.id, output_index=number, item=item)
            self.emit("conversation.item.added", item=item)

    def go(self):
        """The paused response says everything and ends."""
        active = self.active
        if active.failure:
            self.finish("failed")
            return
        if not active.made:
            self.start_outputs()
        for number, (item, output) in enumerate(zip(active.made, active.outputs)):
            where = {"response_id": active.id, "item_id": item["id"], "output_index": number}
            if "call" in output:
                self.emit("response.function_call_arguments.done", call_id=item["call_id"], arguments="{}", **where)
            else:
                self.emit("response.output_text.delta", content_index=0, delta=output["say"], **where)
        self.finish("completed", USAGE)

    def finish(self, status, usage=None):
        self.emit("response.done", response=self.response(status, usage))
        self.active = None

    # ---- the server's own turn detection, driven by the story (s0)
    def vad_starts(self):
        self.emit("input_audio_buffer.speech_started", audio_start_ms=0, item_id="next")

    def vad_ends(self):
        self.emit("input_audio_buffer.speech_stopped", audio_end_ms=1, item_id="next")
        self.commit()
        self.respond()

    # ---- what a test looks at
    @property
    def conversation(self):
        return list(self.items.values())

    def sent_kinds(self):
        return [event["type"] for event in self.sent]


class Speech(FrameProcessor):
    """ElevenLabs stand-in: a short sound for each complete answer."""

    def __init__(self):
        super().__init__()
        self.free = asyncio.Event()
        self.free.set()
        self.text, self.got, self.ends, self.sound_s = "", [], [], 0.06

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self.text = ""
        elif isinstance(frame, LLMTextFrame):
            self.got.append(frame.text)
            self.text += frame.text
            return
        elif isinstance(frame, LLMFullResponseEndFrame) and self.text:
            text, self.text = self.text, ""
            await self.free.wait()
            await self.push_frame(TTSStartedFrame())
            sound = OutputAudioRawFrame(bytes(int(16000 * self.sound_s) * 2), 16000, 1)
            sound.metadata["text"] = text
            await self.push_frame(sound)
            await self.push_frame(TTSTextFrame(text, aggregated_by="sentence"))
            await self.push_frame(TTSStoppedFrame())
            while self.ends:
                await self.push_frame(self.ends.pop(0))
        elif isinstance(frame, LLMFullResponseEndFrame):
            self.ends.append(frame)  # like ElevenLabs: the end of an answer without words waits for the next sound
            return
        await self.push_frame(frame, direction)


class Speaker(UnitreeSpeakerBridge):
    def __init__(self, gate, marker):
        super().__init__(bridge_path="unused", network_interface="lo", response_volume_percent=1, response_gain=1.0,
                         gate=gate, playback_tail_s=0.03, speaking_marker_path=marker)
        self.said = []

        async def drain():
            pass
        self._fake = SimpleNamespace(stdin=SimpleNamespace(write=lambda data: None, drain=drain), returncode=0)

    async def _ensure_process(self):
        return self._fake

    async def _write_audio_locked(self, frame):
        if "text" in frame.metadata:
            self.said.append(frame.metadata["text"])
        await super()._write_audio_locked(frame)


class Mic(UnitreeMicBridge):
    def __init__(self, gate):
        super().__init__(bridge_path=__file__, network_interface="lo", source_sample_rate=RATE,
                         target_sample_rate=RATE, gate=gate, min_speech_peak=500)
        self.pipe, self.idle = asyncio.Queue(), asyncio.Event()

    async def _start_process(self):
        async def read(_):
            if self.pipe.empty():
                self.idle.set()
            return await self.pipe.get()

        async def wait():
            return 0
        return SimpleNamespace(stdout=SimpleNamespace(read=read), wait=wait, returncode=0, pid=0)


class Judge:
    threshold, after_s = 0.5, 0.2

    def __init__(self, value=1.0):
        self.value, self.calls = value, 0

    def complete(self, pcm):
        self.calls += 1
        value = self.value(self.calls) if callable(self.value) else self.value
        if isinstance(value, Exception):
            raise value
        return value


class Rig:
    """`await rig.say("..."); await rig.quiet(0.8)`: seconds are seconds of audio."""

    def __init__(self, turns_factory, tmp_path, answers=None, tools=None, tracker=None):
        self.server, self.ran, self.ran_at, self.errors = Server(), [], [], []
        self.gate = AudioGate(tmp_path / "gate.sock")
        self.mic, self.speaker, self.tts = Mic(self.gate), Speaker(self.gate, tmp_path / "speaking"), Speech()
        self.consent = CameraConsent(wait_s=0.3)
        self.answers, self.tool_wait = answers or {}, None

        def tool(name):
            async def handler(params):
                self.ran.append(name)
                self.ran_at.append(self.now)
                if self.tool_wait and not name.startswith("cancel"):
                    await self.tool_wait.wait()
                await params.result_callback(self.answers.get(name, {"ok": True}))
            return FunctionSchema(name=name, description=name, properties={}, required=[], handler=handler)
        self.tools = self.consent.gate(tools or [tool(name) for name in (
            "inspect_camera", "approach_object", "find_and_point", "perform_gesture", "cancel_task", "get_status")])
        self.llm = ServerTurnRealtimeLLMService(
            api_key="offline", guard_gesture_text=False,
            settings=realtime_llm.OpenAIRealtimeLLMService.Settings(
                model="gpt-realtime-2.1", system_instruction="offline",
                session_properties=events.SessionProperties(
                    output_modalities=["text"], tools=self.tools,
                    audio=events.AudioConfiguration(input=events.AudioInput(turn_detection=False)))))
        self.consent.attach(self.llm)
        self.llm._register_advertised_tool_handlers(self.tools)
        self.context = LLMContext(tools=ToolsSchema(standard_tools=self.tools))
        self.user = LLMUserAggregator(self.context, _realtime_service_mode=True)
        self.assistant = ToolResultSafeAssistantAggregator(
            self.context, _realtime_service_mode=True, _paired_user_aggregator=self.user)
        self.turns = turns_factory(self) if turns_factory else None
        self.first_sound = []
        if self.turns:
            from hb_voice.talk_over import SpokenWords
            self.llm.set_turn_taker(self.turns, self.context)
            self.mic.set_turn_taker(self.turns)
            self.first_sound = [SpokenWords(self.gate, self.turns.quiet)]
        self.llm.set_input_turn_listener(self.mic)
        if tracker:
            from hb_voice.app import connect_transcripts
            connect_transcripts(self.llm, self.user, self.consent, tracker, local_turns=self.turns is not None)

        async def drop():
            await self.llm.send_client_event(events.InputAudioBufferClearEvent())
        self.mic.set_turn_discard_hook(drop)
        self.opened, self.unclean, self.spoke = 0, False, False
        speaking = self.gate.set_voice_speaking

        async def noted(on):
            await speaking(on)
            self.spoke = self.spoke or on
        self.gate.set_voice_speaking = noted
        self.chunk_wait_s = 0.002  # CHUNK_S plays in real time, for what the product measures on a clock

        def open_turn():
            self.opened += 1
            if self.turns:
                self.consent.open_turn(merged=self.turns.merged)
            else:
                self.consent.open_turn()
        self.guard = GestureTurnGuardProcessor(lambda hint: None, on_turn_open=open_turn)
        self.said, self.transcripts, self.voices, self.now = self.speaker.said, [], 0, 0.0

        @self.assistant.event_handler("on_assistant_turn_stopped")
        async def stopped(_, message):
            self.consent.note_assistant(message.content or "")

        @self.user.event_handler("on_user_turn_message_added")
        async def added(_, message):
            self.transcripts.append(message.content)

    async def connect(self, **_):
        """What stands for websocket_connect."""
        self.server.emit("session.created", session={})
        return self.server

    @asynccontextmanager
    async def run(self, *, hands_free=True, wait_mode=True):
        worker = PipelineWorker(
            Pipeline([self.mic, self.guard, self.user, self.llm, self.tts, *self.first_sound, self.speaker,
                      self.assistant]),
            params=PipelineParams(), idle_timeout_secs=0)

        @worker.event_handler("on_pipeline_error")
        async def failed(_, frame):
            self.errors.append(frame.error)

        async def flush():
            return await worker.flush_pipeline(timeout=3.0)
        self.mic.set_turn_commit_barrier(flush)
        runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        gc.disable()  # a pause of 0.1 s is two seconds of this story
        with patch.object(realtime_llm, "websocket_connect", self.connect):
            await runner.add_workers(worker)
            task = asyncio.create_task(runner.run())
            try:
                await self.until(lambda: self.llm._api_session_ready)
                await self.set_gate(coordinator_mic=hands_free, coordinator_speaker=True, conv_mode=hands_free)
                if wait_mode:
                    await self.mic.set_conversation_mode(hands_free)
                yield self
                await self.settle(0.02)
            finally:
                await worker.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if self.turns:
                    self.turns.close()
                gc.enable()

    async def set_gate(self, **changes):
        await self.gate._set_snapshot(replace(self.gate.snapshot, **changes))

    @staticmethod
    async def until(check, seconds=3.0):
        for _ in range(int(seconds / 0.002)):
            if check():
                return
            await asyncio.sleep(0.002)
        raise AssertionError("did not happen in time")

    @staticmethod
    async def settle(seconds=0.012):
        await asyncio.sleep(seconds)

    async def play(self, samples):
        """Feed the microphone chunk by chunk; the chain works each one off before the next."""
        for start in range(0, len(samples), CHUNK):
            self.mic.idle.clear()
            self.mic.pipe.put_nowait(samples[start:start + CHUNK].astype("<i2").tobytes())
            await asyncio.wait_for(self.mic.idle.wait(), 3)
            self.server.tick(CHUNK_S)
            self.now += CHUNK_S
            await asyncio.sleep(self.chunk_wait_s)

    async def say(self, phrase, seconds=0.6, level=2000):
        self.voices += 1
        value, samples = level + 10 * self.voices, round(seconds / CHUNK_S) * CHUNK
        self.server.phrases[value] = (phrase, samples)
        await self.play(np.full(samples, value))
        self.spoke = False

    async def click(self):
        """15 ms: loud, but not a word."""
        samples = np.zeros(2 * CHUNK)
        samples[100:460] = 9000
        await self.play(samples)

    async def quiet(self, seconds):
        await self.play(np.zeros(round(seconds / CHUNK_S) * CHUNK))

    async def robot_done(self):
        """The robot has started to talk, has finished, and the echo tail is over. The room is quiet."""
        # `spoke`: its short answer may be over already on a busy machine, before the test comes here.
        await self.until(lambda: self.spoke or self.gate.snapshot.voice_speaking or not self.tts.free.is_set())
        while self.gate.snapshot.voice_speaking:
            await self.quiet(CHUNK_S)
        self.spoke = False
