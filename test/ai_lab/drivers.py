"""Feed fixture events into the real HB classes and count what reaches each boundary.

The glue in VoiceWorld mirrors closures inside hb_voice.app.run_bot, which cannot be
imported on their own; everything it calls is product code.
"""
import asyncio
from array import array
import base64
import contextlib
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from loguru import logger
from pipecat.clocks.system_clock import SystemClock
from pipecat.frames.frames import (InputAudioRawFrame, InterimTranscriptionFrame, InterruptionFrame, LLMTextFrame,
                                   TranscriptionFrame, TTSAudioRawFrame, UserStartedSpeakingFrame,
                                   UserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.services.openai.realtime import events as rt
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

from hb_voice import approach_tools, config as voice_config, gesture_tools, latency, vision_tools
from hb_voice.app import ServerTurnRealtimeLLMService
from hb_voice.camera_consent import CameraConsent
from hb_voice.gate import GateSnapshot
from hb_voice.input import AlsaMicBridge, RobotMicFallback
from hb_voice.tts import ResilientElevenLabsTTSService
from r1_assistant import service, voice as overlay
from replay import FixtureError
from sandbox import EPOCH_S, Counters, VirtualLoop, sandbox

ROOT = Path(__file__).resolve().parents[2]
SEARCH_DIR = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
APPROVED_VOICE = "approved-voice"
DOWN, UP = FrameDirection.DOWNSTREAM, FrameDirection.UPSTREAM


def _load(name, path):
    spec = importlib.util.spec_from_file_location("hb_replay_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Driver:
    def __init__(self, case, scratch, faults):
        self.case, self.scratch, self.faults = case, scratch, faults
        self.io = Counters()
        self.trace, self.tasks, self.cleanup = [], [], []
        self.observed = {}
        self.loop = None

    def note(self, kind, **data):
        self.trace.append({"t_ms": round((self.loop.time() - EPOCH_S) * 1000, 3), "event": kind, **data})

    async def setup_processor(self, processor):
        manager = TaskManager()
        manager.setup(TaskManagerParams(loop=self.loop))
        await processor.setup(FrameProcessorSetup(clock=SystemClock(), task_manager=manager, pipeline_worker=None))
        return processor

    async def start(self):
        pass

    async def finish(self):
        pass

    def latency_s(self, function, args):
        return 0.001

    async def run(self):
        self.loop = asyncio.get_running_loop()
        await self.start()
        begin = self.loop.time()
        for event in self.case["events"]:
            wait = begin + event["at_ms"] / 1000 - self.loop.time()
            if wait > 0:  # equal timestamps run back to back, without yielding
                await asyncio.sleep(wait)
            handler = getattr(self, "on_" + event["type"], None)
            if handler is None:
                raise FixtureError("driver %s does not support event %s" % (self.case["driver"], event["type"]))
            await handler(event)
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.finish()

    async def on_advance_clock(self, event):
        pass


class FakeBackend:
    """Motion boundary. `run` ends only when the fixture says the task finished."""

    def __init__(self):
        self.runs = self.cancels = 0
        self.release = threading.Event()
        self.result, self.cancel_fails = {}, False

    def start_gesture(self, task):
        return {"ok": True, "status": "accepted"}

    def run(self, task, cancel, progress):
        self.runs += 1
        if not self.release.wait(10):
            raise RuntimeError("fixture never finished the task")
        self.release.clear()
        return {"status": "cancelled" if cancel.is_set() else "completed",
                "stop": {"stop_acknowledged": True, "release_acknowledged": True}, **self.result}

    def cancel(self, task):
        self.cancels += 1
        if self.cancel_fails:
            raise TimeoutError("owner did not acknowledge")
        return {"status": "stop_requested"}

    def recover(self, task):
        return False


class AssistantMixin:
    """Load the assistant overlay as sitecustomize does, then undo it."""

    def install_overlay(self):
        controller = vision_tools.VisionToolController
        saved = [(owner, name, vars(owner)[name]) for owner, name in (
            (controller, "tools"), (controller, "_capture_serialized"),
            (latency.TurnLatencyTracker, "set_transcript"), (vision_tools, "VISION_TOOL_INSTRUCTIONS"),
            (gesture_tools.GestureToolController, "_send_owner_request"), (voice_config.VoiceConfig, "load"),
            (overlay, "call"))]
        flags = ((controller, "_r1_assistant_installed"), (voice_config.VoiceConfig, "_r1_tts_fallback"))

        def undo():
            for owner, name, value in saved:
                setattr(owner, name, value)
            for owner, flag in flags:
                if flag in vars(owner):
                    delattr(owner, flag)
        self.cleanup.append(undo)
        overlay.CONSENT.update(text="", t=0.0, used=True)
        self.owner_status = self.scratch / "status.env"
        self.write_owner(0)
        self.backend = FakeBackend()
        self.coordinator = service.Coordinator(
            {"runs_dir": str(self.scratch / "runs"), "mode": "execute", "owner_status": str(self.owner_status),
             "task_timeout_s": 300, "camera_lease_s": 10, "camera_lock": str(self.scratch / "camera.lock")},
            self.backend)
        self.admitted = []
        overlay.call = self.route
        overlay.install()

    def write_owner(self, teleop):
        self.owner_status.write_text("high_alive=1\nhigh_teleop=%d\nupdated_monotonic_ms=%d\n"
                                     % (teleop, int(self.loop.time() * 1000)))

    def route(self, path, payload):
        """Replaces the localhost HTTP hop only; the real Coordinator decides."""
        code, reply = self.coordinator.route(path, payload)
        if path == "/tasks" and reply.get("status") == "accepted" and not reply.get("duplicate"):
            self.admitted += [payload["request_id"]] * (2 if "duplicate_admission" in self.faults else 1)
        if path in ("/tasks", "/cancel"):
            self.note("coordinator", path=path, code=code, status=reply.get("status"))
        return reply

    def latency_s(self, function, args):
        delays = self.case.get("latency_ms", {})
        return delays.get(args[0], 1) / 1000 if args and isinstance(args[0], str) else 0.001


class VoiceWorld(AssistantMixin, Driver):
    """Transcript/text/tool/PCM events through the LLM guard, vision tool and TTS service."""

    async def start(self):
        self.assistant = self.case.get("mode", "base") == "assistant"
        self.sink, self.spoken, self.results = [], [], []
        self.camera_reads, self.uploads, self.frames, self.pcm_in = 0, [], ["none"], 0
        if self.assistant:
            self.install_overlay()
        self.tracker = latency.TurnLatencyTracker()
        self.llm = ServerTurnRealtimeLLMService(
            api_key="offline", guard_gesture_text=False, latency_tracker=self.tracker,
            settings=OpenAIRealtimeLLMService.Settings(
                model="offline", system_instruction="offline",
                session_properties=rt.SessionProperties(output_modalities=["text"])))
        self.llm.push_frame = self.llm_out
        self.llm.send_client_event = self.client_event
        self.vision = vision_tools.VisionToolController(network_interface="offline", latency_tracker=self.tracker)
        self.vision._capture_frame = self.capture
        self.consent = CameraConsent.for_controller(self.vision)
        self.tools = self.consent.gate(self.vision.tools)
        self.consent.attach(self.llm)
        self.turn_item = None
        self.guard = latency.GestureTurnGuardProcessor(self.llm.set_turn_gesture_guard, self.consent.open_turn)
        self.guard.push_frame = AsyncMock()
        self.tts = await self.setup_processor(ResilientElevenLabsTTSService(
            api_key="offline", reconnect_attempts=3, reconnect_initial_s=0.5,
            settings=ResilientElevenLabsTTSService.Settings(voice=APPROVED_VOICE)))
        self.tts.push_frame = self.tts_out
        self.tts._websocket = SimpleNamespace(send=AsyncMock())
        self.tts._create_audio_context_task()

    async def llm_out(self, frame, direction=DOWN):
        if isinstance(frame, LLMTextFrame):
            self.spoken.append(frame.text)
            self.note("speakable_text", chars=len(frame.text))

    async def client_event(self, event):
        item = getattr(event, "item", None)
        for content in (item.content or []) if item else []:
            if content.type == "input_image":
                payload = base64.b64decode(content.image_url.split(",", 1)[1])
                self.uploads.append(payload[2:-2].decode())
                self.note("image_upload", frame=self.uploads[-1])

    def capture(self):
        self.camera_reads += 1
        frame = self.frames[0] if "stale_frame" in self.faults else self.frames[-1]
        self.note("camera_read", frame=frame)
        return vision_tools.CameraCapture(jpeg=b"\xff\xd8" + frame.encode() + b"\xff\xd9",
                                          elapsed_ms=1.0, sha256="0" * 64)

    async def tts_out(self, frame, direction=DOWN):
        if isinstance(frame, TTSAudioRawFrame):
            self.sink.append(frame.audio.decode().strip("\0"))
            self.note("sink_pcm", marker=self.sink[-1])

    async def on_turn_open(self, event):
        await self.guard.process_frame(UserStartedSpeakingFrame(), DOWN)
        self.tracker.start_turn()
        self.turn_item = "item-%s" % event["turn"]

    async def on_frame(self, event):
        self.frames.append(event["frame_id"])

    async def on_transcript_delta(self, event):
        await self.llm._handle_evt_input_audio_transcription_delta(SimpleNamespace(delta=event["text"]))

    async def on_transcript_final(self, event):
        item = "item-%s" % event["turn"] if "turn" in event else self.turn_item
        await self.llm.handle_evt_input_audio_transcription_completed(
            SimpleNamespace(transcript=event["text"], item_id=item))
        self.tracker.set_transcript(event["text"])

    async def on_text_delta(self, event):
        await self.llm._handle_evt_text_delta(rt.ResponseTextDelta(
            type="response.output_text.delta", event_id="e", response_id=event["response"], item_id="i",
            output_index=0, content_index=0, delta=event["text"]))

    async def on_response_done(self, event):
        output = [rt.ConversationItem(id="t", type="function_call", name=event["tool"], call_id="c",
                                      arguments="{}")] if event.get("tool") else []
        one = rt.TokenDetails(text_tokens=1)
        await self.llm._handle_evt_response_done(rt.ResponseDone(
            type="response.done", event_id="e", response=rt.Response(
                id=event["response"], object="realtime.response", status=event.get("status", "completed"),
                status_details=None, output=output,
                usage=rt.Usage(total_tokens=2, input_tokens=1, output_tokens=1,
                               input_token_details=one, output_token_details=one))))

    async def on_assistant_stopped(self, event):
        self.llm.set_turn_gesture_guard(False)
        self.guard.reset_turn()
        self.vision.discard_prefetch()
        self.consent.note_assistant(event.get("text", ""))

    async def on_tool_request(self, event):
        tool = next(t for t in self.tools if t.name == event["name"])

        async def result(value):
            self.results.append(value.get("status"))
            self.note("tool_result", status=value.get("status"))
        self.tasks.append(asyncio.create_task(tool.handler(SimpleNamespace(
            llm=self.llm, arguments=event.get("arguments", {}), tool_call_id="call", result_callback=result))))

    async def on_tts_open(self, event):
        await self.tts.create_audio_context("ctx-%s" % event["turn"])
        self.tts._turn_context_id = "ctx-%s" % event["turn"]

    async def on_pcm(self, event):
        self.pcm_in += 1
        marker = event["marker"].encode()
        frame = TTSAudioRawFrame(marker + b"\0" * (len(marker) % 2), 24000, 1)
        if "leak_old_pcm" in self.faults:
            await self.tts_out(frame)
        else:
            await self.tts.append_to_audio_context("ctx-%s" % event["turn"], frame)

    async def on_stream_end(self, event):
        if "drop_stream_end" not in self.faults:
            await self.tts.remove_audio_context("ctx-%s" % event["turn"])
            self.observed["streams_ended"] = self.observed.get("streams_ended", 0) + 1

    async def on_interrupt(self, event):
        await self.llm._handle_interruption()
        await self.tts._handle_interruption(InterruptionFrame(), DOWN)

    async def on_tts_disconnect(self, event):
        """Provider socket dies; `failures` reconnects fail before one works."""
        attempts = 0

        async def connect():
            nonlocal attempts
            attempts += 1
            self.tts._websocket = SimpleNamespace(send=AsyncMock()) if attempts > event["failures"] else None
        self.tts._disconnect, self.tts._connect = AsyncMock(), connect
        self.observed["recovered"] = await self.tts.recover_connection()
        self.observed["connect_attempts"] = attempts

    async def finish(self):
        voice = "someone-else" if "swap_speaker" in self.faults else self.tts._settings.voice
        self.observed.update(
            sink_markers=self.sink, stale_drops=self.pcm_in - len(self.sink), spoken="".join(self.spoken),
            camera_reads=self.camera_reads, image_uploads=len(self.uploads), uploaded_frames=self.uploads,
            tool_results=self.results, speaker="approved" if voice == APPROVED_VOICE else voice,
            task_admissions=len(self.admitted) if self.assistant else 0)


class ConfigWorld(Driver):
    """Which voice the runtime would speak with when ElevenLabs credentials are absent."""

    async def on_load_config(self, event):
        env = {"OPENAI_API_KEY": "sk-offline", "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0", **event.get("env", {})}
        with open(os.devnull, "w") as quiet, patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stderr(quiet):
            try:
                config = voice_config.VoiceConfig.load()
            except voice_config.VoiceConfigError as error:
                if "ELEVENLABS_" not in str(error):
                    raise
                speaker = "unavailable"
            else:
                speaker = "approved" if config.tts_provider == "elevenlabs" else config.tts_provider
        self.observed["speaker"] = speaker
        self.note("config", speaker=speaker)


class TaskWorld(AssistantMixin, Driver):
    """Tool calls through the assistant overlay into the real Coordinator."""

    async def start(self):
        self.install_overlay()
        self.calls, self.results, self.states = {}, {}, []
        self.consent, self.gated = None, {}
        if self.case.get("gated"):  # as advertised by the app: consent, then overlay, then coordinator
            vision = vision_tools.VisionToolController(network_interface="offline")
            self.consent = CameraConsent()
            self.gated = {tool.name: tool.handler for tool in self.consent.gate(vision.tools)}

    async def on_turn_open(self, event):
        self.consent.open_turn()

    async def on_transcript_final(self, event):
        self.consent.observe(event["text"])
        overlay.note_transcript(event["text"])

    async def on_cancel_fails(self, event):
        self.backend.cancel_fails = True

    async def on_owner_status(self, event):
        self.write_owner(event["teleop"])

    async def on_tool_request(self, event):
        handler = self.gated.get(event["name"]) or {"approach_object": overlay.approach, "find_and_point": overlay.find,
                   "cancel_task": overlay.cancel}[event["name"]]
        request, name = event["id"], event.get("label", event["id"])

        async def result(value):
            self.results[name] = value.get("status")
            self.note("tool_result", id=name, status=value.get("status"))
        self.calls[name] = asyncio.create_task(handler(SimpleNamespace(
            arguments=event.get("arguments", {}), tool_call_id=request, result_callback=result)))
        self.tasks.append(self.calls[name])

    async def on_tool_cancelled(self, event):
        self.calls[event["id"]].cancel()

    async def on_check_status(self, event):
        self.states.append(self.coordinator.snapshot()["status"])

    async def on_backend_finished(self, event):
        record = self.coordinator.active
        if record is None:
            raise FixtureError("backend_finished without an active task")
        self.backend.result = event.get("result", {})
        self.backend.release.set()
        record["thread"].join(5)
        if "busy_autorun" in self.faults:
            self.route("/tasks", {"action": "find_and_point", "query": "x", "request_id": "ghost"})

    async def finish(self):
        self.observed.update(admitted=list(self.admitted), tool_results=self.results, states=self.states,
                             cancel_rpcs=self.backend.cancels, active=self.coordinator.active is not None)
        if self.coordinator.active is not None:  # never leave a worker thread behind
            self.backend.release.set()
            self.coordinator.active["thread"].join(5)
        self.observed["backend_runs"] = self.backend.runs


class MicWorld(Driver):
    """PCM and button edges through AlsaMicBridge; the capture process is a byte stream."""

    async def start(self):
        self.out, self.spawned, self.boundaries = bytearray(), [], []
        self.gate = SimpleNamespace(add_callback=lambda callback: callback, snapshot=GateSnapshot())
        self.mic = await self.setup_processor(AlsaMicBridge(
            device="plughw:CARD=Audio,DEV=0", sample_rate=48000, gate=self.gate, min_speech_peak=500,
            switch_mode="manual", fallback=RobotMicFallback(
                bridge_path=Path(__file__), network_interface="offline", gain_db=0.0,
                after_failures=3, recover_check_s=20.0)))
        self.mic._alsa_bridge_path = Path(__file__)
        self.mic.push_frame = self.mic_out
        self.mic._start_process = self.spawn
        self.mic.set_turn_commit_barrier(AsyncMock(return_value=True))
        self.mic._pipeline_ready = True
        self.reader = asyncio.create_task(self.mic._read_loop())
        await asyncio.sleep(0)

    async def spawn(self):
        stdout, closed = asyncio.StreamReader(), asyncio.Event()

        async def wait():
            await closed.wait()

        def end():
            process.returncode = 0
            stdout.feed_eof()
            closed.set()
        process = SimpleNamespace(stdout=stdout, pid=0, returncode=None, wait=wait, terminate=end)
        self.mic._process = process
        self.spawned.append(self.mic.active_source)
        self.note("capture_started", source=self.mic.active_source)
        return process

    async def mic_out(self, frame, direction=DOWN):
        if isinstance(frame, InputAudioRawFrame):
            self.out += frame.audio
        elif isinstance(frame, (UserStartedSpeakingFrame, UserStoppedSpeakingFrame)):
            self.boundaries.append("start" if isinstance(frame, UserStartedSpeakingFrame) else "stop")
            self.note("turn_" + self.boundaries[-1])

    async def on_gate(self, event):
        old = self.gate.snapshot
        self.gate.snapshot = GateSnapshot(coordinator_mic=event["ptt"], ptt=event["ptt"],
                                          mic_external=event.get("external", True))
        await self.mic._on_gate_change(old, self.gate.snapshot)

    async def on_audio(self, event):
        rate, peak = self.mic._source_sample_rate, event["peak"]
        samples = array("h", (int(peak * math.sin(2 * math.pi * 200 * i / rate))
                              for i in range(rate * event["ms"] // 1000)))
        self.mic._process.stdout.feed_data(samples.tobytes())

    async def on_mic_drop(self, event):
        self.mic._process.terminate()

    async def finish(self):
        if self.reader.done():
            self.reader.result()  # surface a crash inside the product read loop
        pcm = array("h", bytes(self.out))
        tail = pcm[-2400:]  # the last 100 ms at 24 kHz
        self.observed.update(turn_boundaries=self.boundaries, capture_sources=self.spawned,
                             committed_ms=round(len(pcm) / 24 / 20) * 20,
                             last_word_kept=bool(tail) and max(map(abs, tail)) > 8000)


class PerceptionWorld(Driver):
    """Ambiguous targets and unusable sensor data, before anything can move."""

    async def start(self):
        self.verdicts, self.accepted = [], 0
        self.search = _load("search", SEARCH_DIR / "search.py")
        self.replay = _load("backends", SEARCH_DIR / "backends.py").Replay
        self.config = json.loads((SEARCH_DIR / "config.json").read_text())
        self.gate = _load("execution_gate", ROOT / "assistant/app/ai_modules/navigation/execution_gate.py")

    async def on_search(self, event):
        backend, acts = self.replay({"observations": event["observations"]}), []
        backend.act = lambda observation: acts.append(observation) or {"status": "acted"}
        result = self.search.Search(backend, self.config).run(event["query"])
        self.observed.update(search_status=result["status"], acts=len(acts), stops=backend.stops,
                             candidates=len((result["pending_candidates"] or {}).get("candidates", [])))
        self.note("search", status=result["status"])

    async def on_search_state(self, event):
        backend = self.replay({})
        backend.t = 100.0
        good = backend.state()
        backend.state = lambda: {**good, "time_s": 100.0 + event["offset_s"]}
        self.verdict(event, self.search.Search(backend, self.config).state)

    async def on_motion_proposal(self, event):
        gate = self.gate.ExecutionGate({"max_v_mps": .16, "max_accel_mps2": .1, "max_duration_s": 2.5,
                                        "max_displacement_m": .1, "max_heading_error_rad": .05,
                                        "max_source_age_s": .6, "gait_activation_mps": .15})
        now = self.loop.time()
        status = {"state": "APPROACH", "declared_corridor_confirmed": True, "source_age_s": event.get("age_s", 0.1),
                  "expires_at_local_monotonic_s": now + event.get("expires_in_s", 1.0), "target_id": "a",
                  "pose_xyyaw": [0.0, 0.0, 0.0], "goal_xy_m": [float(event.get("depth_m", 1.0)), 0.0],
                  "proposal": {"vx_mps": 0.16, "wz_radps": 0.0}}
        self.verdict(event, lambda: gate.command(status, now))

    def verdict(self, event, action):
        try:
            action()
        except (ValueError, TimeoutError):
            self.verdicts.append(event["label"] + ":rejected")
        else:
            self.verdicts.append(event["label"] + ":accepted")
            self.accepted += 1
        self.note("verdict", verdict=self.verdicts[-1])

    async def finish(self):
        self.observed.update(verdicts=self.verdicts, accepted=self.accepted)


class DepthWorld(Driver):
    """RangeWindow and TargetOdom from the assistant tree: missing depth, expired observation, moved target."""

    async def start(self):
        app = str(ROOT / "assistant/app")
        sys.path.insert(0, app)
        try:
            from ai_modules.navigation.target_odom import TargetOdom
            from ai_modules.vision.range_window import RangeWindow
        finally:
            sys.path.remove(app)
        self.config = json.loads((ROOT / "assistant/config/approach.json").read_text())
        self.RangeWindow, self.window, self.temporal = RangeWindow, RangeWindow(self.config["temporal"]), {}
        self.odom = TargetOdom({**self.config["odom"], **self.case.get("odom", {})})
        self.verdicts, self.reasons = [], []

    def verdict(self, event, status, reason="-"):
        self.verdicts.append("%s:%s" % (event["label"], status))
        self.reasons.append(reason)
        self.note("verdict", verdict=self.verdicts[-1], reason=reason)

    async def on_depth_sample(self, event):
        """One range reading; now = stamp + age_s, with stamp 0 by default so the age is exact."""
        if event.get("new_window"):
            self.window = self.RangeWindow(self.config["temporal"])
        value = event.get("value")
        stamp = event.get("stamp", 0.0)
        self.temporal = self.window.update(stamp, stamp + event["age_s"], float(value) if isinstance(value, str) else value)
        self.verdict(event, self.temporal["status"])

    async def on_register(self, event):
        odom, stamp = self.config["odom"], event["stamp"]
        poses = [{"frame": odom["odom_frame"], "child_frame": odom["body_frame"], "clock": odom["clock"], "stamp": stamp + d,
                  "x_m": 0.0, "y_m": 0.0, "z_m": 0.0, "yaw_rad": 0.0} for d in (-0.05, 0.05)]
        result = self.odom.register({
            "tracker": {"status": "tracked", "target_id": event.get("target", "a")},
            "temporal": self.temporal if event.get("use_window") else event.get("temporal", {"status": "consistent_window"}),
            "request_to_publish_s": event.get("age_s", 0.1),
            "body_frame_proposal": {"status": "diagnostic_proposal", "frame": odom["body_frame"], "estimated_point_body_m": event["point"]},
            "capture": {"remote_requested_monotonic_s": stamp, "remote_received_monotonic_s": stamp},
            "depth": event.get("depth", {"range_m": 1.0})}, poses)
        self.verdict(event, result["status"], result.get("reason", "-"))

    async def finish(self):
        self.observed.update(verdicts=self.verdicts, reasons=self.reasons,
                             registered=sum(v.endswith(":diagnostic_registered") for v in self.verdicts))


DRIVERS = {"voice": VoiceWorld, "config": ConfigWorld, "task": TaskWorld, "mic": MicWorld,
           "perception": PerceptionWorld, "depth": DepthWorld}


async def _run(driver):
    try:
        await driver.run()
    finally:
        for _ in range(10):  # cancelling one task may start another
            leftovers = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            if not leftovers:
                break
            for task in leftovers:
                task.cancel()
            await asyncio.wait(leftovers, timeout=1)
        else:
            raise RuntimeError("replay leaked tasks: %s" % leftovers)


def execute(case, scratch, faults):
    if case["driver"] not in DRIVERS:
        raise FixtureError("unknown driver " + case["driver"])
    logger.remove()
    if os.environ.get("HB_REPLAY_DEBUG"):
        logger.add(sys.stderr)
    driver = DRIVERS[case["driver"]](case, scratch, faults)
    loop = VirtualLoop()
    environment = {"R1_ASSISTANT_CAMERA_LOCK": str(scratch / "camera.lock")}
    try:
        with sandbox(loop, driver.io, driver.latency_s), patch.dict(os.environ, environment), \
                patch.object(approach_tools, "enabled", lambda: False):
            try:
                loop.run_until_complete(_run(driver))
            finally:
                for undo in reversed(driver.cleanup):
                    undo()
    finally:
        loop.close()
    driver.observed.update(network_calls=driver.io.network_calls, hardware_calls=driver.io.hardware_calls)
    return driver.observed, driver.trace
