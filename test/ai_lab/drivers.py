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
import random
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
        self.owner_status.write_text("high_alive=1\nhigh_teleop=%d\nhigh_armed=1\nupdated_monotonic_ms=%d\n"
                                     % (teleop, int(self.loop.time() * 1000)))

    def route(self, path, payload):
        """Replaces the localhost HTTP hop only; the real Coordinator decides. Its wait blocks on real time, which stands
        still here: /status/wait answers with the state after 200 ms of virtual time (latency_s) and the voice asks again."""
        if path == "/status/wait":
            path, payload = "/status", {"task_id": payload["task_id"]}
        code, reply = self.coordinator.route(path, payload)
        if path == "/tasks" and reply.get("status") == "accepted" and not reply.get("duplicate"):
            self.admitted += [payload["request_id"]] * (2 if "duplicate_admission" in self.faults else 1)
        if path in ("/tasks", "/cancel"):
            self.note("coordinator", path=path, code=code, status=reply.get("status"))
        return reply

    def latency_s(self, function, args):
        delays = {"/status/wait": 200, **self.case.get("latency_ms", {})}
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
        self.vision._capture_authorized = self.capture
        self.vision.reply = self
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

    # The methods of VisionReplyCoordinator, over the fake client. The real one is tested in test_speed_s3a.py.
    def invalidate_turn(self, turn_id):
        pass

    def cancelled(self, call_id):
        pass

    async def abandon(self, *, call_id, result_callback):
        await result_callback({"ok": False, "status": "turn_over"})

    async def complete_image_call(self, *, turn_id, call_id, permit, image_item, result, result_callback):
        permit.check()
        await self.client_event(SimpleNamespace(item=image_item))
        await result_callback(result)

    def capture(self, *args, **kwargs):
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


# ---------------------------------------------------------------------------------------------------------------
# S04: synthetic vision results composed with tasks, in both assistant modes.
#
# Real code on the path: CameraConsent, the assistant overlay, service.Coordinator and RobotBackends.run/_approach
# (assistant mode), approach_tools and runtime.Manager.submit (base mode with the marker approach), p5 run_search,
# p4 Search, openai_grounding.validate_proposal/pixel_box/optical_ray, RangeWindow, TargetOdom and ExecutionGate.
# Faked boundaries: the p4 CLI process (runs the real Search over synthetic views), runtime.Manager.run (cloud
# grounding, GPU workers and owner ACK; replaced by the same checks fed with synthetic data), the owner release RPC,
# and cv2 when it is not installed. No distance is chosen or asserted: depth values are fixture sensor readings.
# ---------------------------------------------------------------------------------------------------------------
import copy  # noqa: E402
import re  # noqa: E402

APP = ROOT / "assistant/app"
P6_DIR = APP / "experiments/r1_object_grounding/p6_robot_local"
IMAGE_WH = (1280, 720)
_HARD = {}
DISTANCE_TEXT = re.compile(r"\d+([.,]\d+)?\s*(m|cm|mét|met|centimet)\b", re.IGNORECASE)


def _hard_scenes():
    if not _HARD:
        vision = str(ROOT / "test/ai_lab/vision")
        if vision not in sys.path:
            sys.path.insert(0, vision)
        import hard_scenes
        _HARD["items"] = {item.id: item for item in hard_scenes.build_items()}
        _HARD["digest"] = hard_scenes.item_digest
    return _HARD


def _drive(coroutine):
    """Run a DepthWorld/PerceptionWorld handler that never awaits, without an event loop."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    coroutine.close()
    raise RuntimeError("handler awaited; it cannot be driven synchronously")


class FrameBook:
    """Synthetic vision results keyed by frame, each tied to an I04 scene and its answer key."""

    def __init__(self, specs, grounding):
        self.specs, self.grounding, self.digest = specs, grounding, {}
        scenes = _hard_scenes()
        for frame_id, spec in specs.items():
            if spec["scene"] not in scenes["items"]:
                raise FixtureError("frame %s: unknown scene %s" % (frame_id, spec["scene"]))
            item = scenes["items"][spec["scene"]]
            self.digest[frame_id] = scenes["digest"](item)
            for rule in spec["proposals"]:
                self.check(frame_id, spec, item.key, rule)

    def check(self, frame_id, spec, key, rule):
        try:
            proposal = self.grounding.validate_proposal(copy.deepcopy(rule["proposal"]))
        except ValueError as error:
            raise FixtureError("frame %s: real validate_proposal rejects the fixture: %s" % (frame_id, error))
        if spec.get("vlm_error"):
            return  # a deliberately wrong detector output; the scene key is allowed to disagree
        decision, kind = proposal["decision"], key["rule"]
        if decision == "ask" and (kind != "which" or len(proposal["candidates"]) != 2):
            raise FixtureError("frame %s: ask needs a scene with two look-alikes" % frame_id)
        if decision == "not_found" and kind not in ("absent", "empty"):
            raise FixtureError("frame %s: not_found but the scene key says the object is there" % frame_id)
        if decision == "selected":
            if kind in ("absent", "empty"):
                raise FixtureError("frame %s: selected but the scene key says it is absent" % frame_id)
            box = proposal["bbox"]
            side = "left" if (box["x_min"] + box["x_max"]) / 2 < 500 else "right"
            if kind == "sides" and key["sides"] != [side]:
                raise FixtureError("frame %s: box is on the %s, scene key says %s" % (frame_id, side, key["sides"]))
            if rule.get("side") and rule["side"] != side:
                raise FixtureError("frame %s: rule side %s, box on the %s" % (frame_id, rule["side"], side))

    def proposal(self, frame_id, query):
        for rule in self.specs[frame_id]["proposals"]:
            if rule["when"] == "*" or rule["when"] in query.lower():
                return self.grounding.check_label(self.grounding.validate_proposal(copy.deepcopy(rule["proposal"])), query)
        raise FixtureError("frame %s has no proposal for %r" % (frame_id, query))

    def observation(self, frame_id, query):
        """The p4 backend observation a real adapter would build from the grounding proposal."""
        proposal = self.proposal(frame_id, query)
        base = {"frame_id": frame_id, "image_sha256": self.digest[frame_id], "decision": proposal["decision"]}
        if proposal["decision"] == "selected":
            box = proposal["bbox"]
            return {**base, "bbox": [box["x_min"] / 1000, box["y_min"] / 1000, box["x_max"] / 1000, box["y_max"] / 1000],
                    "identity_key": proposal["label"], "target_heading_deg": 0.0}
        if proposal["decision"] == "ask":
            return {**base, "clarification": proposal["clarification"], "candidates": proposal["candidates"]}
        return base


class ViewFeed:
    """Successive camera views one task consumes; the last one repeats."""

    def __init__(self, views):
        self.views, self.consumed, self.lock = list(views), [], threading.Lock()

    def next(self):
        with self.lock:
            view = self.views[min(len(self.consumed), len(self.views) - 1)]
            self.consumed.append(view)
            return view


def _make_view_replay(world, Replay):
    class ViewReplay(Replay):
        """p4 Replay backend whose observations come from the synthetic frame book."""

        def __init__(self, evidence):
            super().__init__({})
            self.captures, self.acts, self.evidence = 0, 0, evidence

        def capture_view(self):
            frame = world.feed.next()
            self.captures += 1
            return {"pose": self.state(), "captured_at_s": self.now(), "image_sha256": world.book.digest[frame],
                    "view": frame, "observation_id": "obs%d" % self.captures}

        def process_view(self, query, captured):
            return {"observation_id": captured["observation_id"], "pose": captured["pose"],
                    "captured_at_s": captured["captured_at_s"], **world.book.observation(captured["view"], query)}

        def observe(self, query):
            return self.process_view(query, self.capture_view())

        def act(self, observation):
            self.acts += 1
            return {"status": "command_completed", "observation_id": observation["observation_id"],
                    "frame_id": observation["frame_id"], "motor_commands_sent": False}
    return ViewReplay


class _SearchProcess:
    """Stands in for the p4 CLI process: the real Search over synthetic views, result.json like run.py writes."""

    def __init__(self, world, command):
        self.world, self.command = world, [str(part) for part in command]

    def option(self, name):
        return self.command[self.command.index(name) + 1]

    def communicate(self, timeout=None):
        out = Path(self.option("--output-dir"))
        out.mkdir(parents=True)
        face = "--face-only" in self.command
        if "--resume-run" in self.command:  # run.py resumes from the cached candidates, then engages
            index = int(self.option("--candidate-index"))
            result = {"status": "found", "reason": None, "observations": 0, "pending_candidates": None, "body_travel_deg": 0,
                      "action": {"status": "faced" if face else "command_completed", "resumed_candidate": index,
                                 "motor_commands_sent": False, "look": None}}  # the synthetic walk grounds its own frame
            self.world.evidence_add({"stage": "resume", "candidate": index})
        else:
            result = self.world.run_search(self.option("--query"), self.command)
        (out / "result.json").write_text(json.dumps(result, ensure_ascii=False))
        return "", None


def _robot_backends(world):
    from r1_assistant.backends import RobotBackends

    class VisionRobotBackends(RobotBackends):
        """The real RobotBackends; only the file lock and the cancel RPC failure injection differ."""

        def __init__(self):
            self.config, self.approach, self.search = world.backend_config, None, None
            self.runs, self.cancels, self.cancel_fails = 0, 0, False

        def run(self, task, cancel, progress, admit=None):
            self.runs += 1

            def admitted():
                before = task["status"]
                allowed = admit()
                if (before, task["status"]) == ("checking", "running"):
                    world.accepted.append(task["request_id"])
                return allowed
            try:
                result = super().run(task, cancel, progress, admitted)
            finally:
                world.parked.set()  # the loop thread continues only once this worker holds still
            world.released.wait(10)  # no-op for an approach: the Manager boundary already waited
            return result

        def cancel(self, task):
            self.cancels += 1
            if self.cancel_fails:
                raise TimeoutError("owner did not acknowledge")
            return super().cancel(task)
    return VisionRobotBackends()


class _SyntheticProbe:
    """Stands in for runtime.InputProbe (the camera): the frame current at task time."""

    def __init__(self, world):
        world.check = {"stage": "check", "frame": world.feed.views[0], "calibration": None}

    def image_wh(self):
        return IMAGE_WH

    def close(self):
        pass


class VisionTaskWorld(VoiceWorld):
    """Look, speech, tool call, admission and terminal state with one frame/turn/task/owner chain per task."""

    def note(self, kind, **data):
        data.setdefault("turn", getattr(self, "turn_no", 0))
        data.setdefault("frame", self.frames[-1] if getattr(self, "frames", None) else "none")
        super().note(kind, **data)

    # ----- setup -----
    def patch(self, owner, name, value):
        patcher = patch.object(owner, name, value)
        patcher.start()
        self.cleanup.append(patcher.stop)

    def use_path(self, *paths):
        for path in paths:
            sys.path.insert(0, str(path))
            self.cleanup.append(lambda path=path: sys.path.remove(str(path)))

    def write_calibration(self, kind):
        import numpy as np
        path = self.scratch / "calibration.npz"
        if kind == "missing":
            return path
        matrix = np.array([[500.0, 0, 640], [0, 500.0, 360], [0, 0, 1]])
        if kind == "nan":
            matrix[0, 0] = float("nan")
        size = [640, 480] if kind == "size_mismatch" else list(IMAGE_WH)
        np.savez(path, image_size_wh=np.array(size), camera_matrix=matrix, dist_coeffs=np.zeros(5), camera_model="pinhole")
        return path

    def install_cv2_stub(self):
        if importlib.util.find_spec("cv2") is not None:
            return
        import numpy as np

        def undistort(point, matrix, dist):  # pinhole, no distortion: only the dependency is faked
            u, v = point.reshape(2)
            return np.array([[[(u - matrix[0, 2]) / matrix[0, 0], (v - matrix[1, 2]) / matrix[1, 1]]]])
        sys.modules["cv2"] = SimpleNamespace(undistortPoints=undistort)
        self.cleanup.append(lambda: sys.modules.pop("cv2", None))

    async def start(self):
        self.assistant = self.case.get("mode", "base") == "assistant"
        self.turn_no, self.feed, self.pending_views = 0, None, None
        self.released, self.parked, self.lock = threading.Event(), threading.Event(), threading.Lock()
        self.evidence, self.calls, self.by_call, self.history = {}, [], {}, {}
        self.ordinals, self.task_info, self.answers = {}, {}, []
        self.acts, self.permitted, self.release_calls, self.base_admitted = 0, 0, 0, []
        self.current_request, self.task_request = None, None
        self.changed_over = threading.Event()  # a replaced task has ended and the new one takes over
        self.accepted, self.refused, self.refused_worker, self.check = [], 0, None, {}
        self.states, self.terminals, self.orphans = [], {}, 0
        environment = patch.dict(os.environ, {"OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY") or "sk-offline"})
        environment.start()
        self.cleanup.append(environment.stop)
        self.use_path(APP, P6_DIR)
        self.install_cv2_stub()
        self.grounding = _load("grounding", APP / "ai_modules/vision/openai_grounding.py")
        self.book = FrameBook(self.case["frames"], self.grounding)
        self.calibration = self.write_calibration(self.case.get("calibration", "present"))
        self.runtime = importlib.import_module("runtime")
        self.server = importlib.import_module("experiments.r1_object_grounding.p5_voice_search.server")
        bridge = importlib.import_module("experiments.r1_object_grounding.p6_onboard.local_bridge")
        self.search_module = _load("search", SEARCH_DIR / "search.py")
        self.Replay = _load("backends", SEARCH_DIR / "backends.py").Replay
        self.search_config = json.loads((SEARCH_DIR / "config.json").read_text())
        self.depth = DepthWorld(self.case, self.scratch, self.faults)
        _drive(self.depth.start())
        self.perception = PerceptionWorld(self.case, self.scratch, self.faults)
        _drive(self.perception.start())
        self.depth.loop = self.perception.loop = self.loop
        self.approach_config = self.write_approach_config()

        def popen(command, **_):
            return _SearchProcess(self, command)
        self.server.PENDING = None
        self.cleanup.append(lambda: setattr(self.server, "PENDING", None))
        self.patch(self.server, "subprocess", SimpleNamespace(
            Popen=popen, TimeoutExpired=TimeoutError, PIPE=-1, STDOUT=-2, DEVNULL=-3))
        self.patch(bridge, "call_agent", self.owner_release)
        self.patch(self.runtime, "mp", SimpleNamespace(
            get_context=lambda _name: SimpleNamespace(Event=threading.Event)))
        world = self
        self.patch(self.runtime, "InputProbe", lambda config, cancel: _SyntheticProbe(world))
        self.patch(self.runtime, "owner_permits", lambda: None)  # reads /run/hb; the assistant asks its own status file
        self.patch(importlib.import_module("ai_modules.vision.openai_grounding"), "optical_ray",
                   lambda *args: world.grounding.optical_ray(*args))
        self.patch(self.runtime.Manager, "run", lambda manager, task_id, query, payload, loaded=None: world.manager_run(manager, task_id, query, payload))
        self.patch(self.runtime, "preload", lambda config: None)  # no perception process: Manager.run above is synthetic
        if self.assistant:  # the waiting sentence is picked at random: the same one in every run of a case
            said = importlib.import_module("r1_assistant.voice")
            self.patch(said, "random", random.Random(self.case["seed"]))
            self.patch(sys.modules["r1_assistant.trouble"], "random", random.Random(self.case["seed"]))
            self.patch(said, "_said_last", [])
        if not self.assistant and self.case.get("marker", True):  # base mode with the marker approach tools
            self.patch(approach_tools, "enabled", lambda: True)
            self.patch(approach_tools, "call", self.base_call)
            claim, lock = approach_tools.claim_camera, str(self.scratch / "approach.camera.lock")
            self.patch(approach_tools, "claim_camera", lambda path=lock: claim(lock))  # same lock file as the Manager
        await super().start()
        if self.assistant:
            self.backend_config = self.robot_config()
            self.backend = _robot_backends(self)
            self.backend.free = self.freed(self.backend.free)
            self.coordinator.backends = self.backend
            self.patch(self.coordinator, "_check", self.checked(self.coordinator._check))
        else:
            self.manager = self.runtime.Manager(self.approach_config)

    def freed(self, free):
        """A replacing order starts here: the old task has ended and the robot is free. What follows belongs to the new one."""
        def wrapped(task):
            ok, waiting = free(task), self.coordinator.pending
            if ok and waiting is not None:
                self.begin_task(waiting["task"]["request_id"])
                self.changed_over.set()
            return ok
        return wrapped

    def checked(self, check):
        def run(record):
            refusal = check(record)
            if refusal:  # the task ends by itself: no robot boundary to wait at
                why = refusal.get("reason", refusal["status"])
                self.evidence_add({**self.check, "calibration": self.check.get("calibration") or why.split("(")[0], "why": why})
                self.refused_worker = record["thread"]
                self.parked.set()
            return refusal
        return run

    def owner_release(self, payload, **_):
        self.release_calls += 1
        return {"status": "released"}

    def write_approach_config(self):
        config = json.loads((ROOT / "assistant/config/approach.json").read_text())
        config.update(execute=True, runs_dir=str(self.scratch / "approach_runs"), active_marker=str(self.scratch / "approach.active"),
                      camera_lock=str(self.scratch / "approach.camera.lock"), instance_lock=str(self.scratch / "approach.instance.lock"))
        config["grounding"]["calibration"] = str(self.calibration)
        config["model_dir"] = str(self.scratch / "model")
        (self.scratch / "model").mkdir()
        for name in ("geometry.npz", "dac.engine", "reference_input.npy"):
            (self.scratch / "model" / name).touch()  # only their presence is checked before the (faked) GPU stage
        path = self.scratch / "approach.json"
        path.write_text(json.dumps(config))
        self.approach_config_path = path
        return config

    def robot_config(self):
        search = json.loads((ROOT / "assistant/config/robot.json").read_text())["search"]
        search.update(adapter_argv=str(self.scratch / "adapter_argv.json"), bbox_config=str(self.scratch / "bbox.json"),
                      vision_config=str(self.scratch / "vision.json"))
        return {"mode": "execute", "approach_config": str(self.approach_config_path), "poll_s": 0.01,
                "camera_lock": str(self.scratch / "search.camera.lock"), "hb_root": str(self.scratch),
                "runs_dir": str(self.scratch / "runs"), "search_python": sys.executable, "search": search}

    # ----- evidence and the synthetic boundaries -----
    def evidence_add(self, entry):
        with self.lock:
            self.evidence.setdefault(self.task_request, []).append(entry)

    def begin_task(self, request):
        self.feed, self.task_request = ViewFeed(self.pending_views or [self.frames[-1]]), request
        self.refused_worker = None
        self.released.clear()
        self.parked.clear()

    def await_parked(self):
        """Virtual time must not advance while a worker is still computing: wait until it holds at the boundary."""
        if not self.parked.wait(10):
            raise RuntimeError("task worker never reached the robot boundary")

    def run_search(self, query, command):
        """What run.py does for one query: real Search over the synthetic views."""
        config = copy.deepcopy(self.search_config)
        if "--body-turns" in command:
            config["body_offsets_deg"] = config["body_offsets_deg"][:int(command[command.index("--body-turns") + 1])]
        if "--body-step-deg" in command:
            step = float(command[command.index("--body-step-deg") + 1])
            config["body_offsets_deg"] = [step * (i + 1) for i in range(len(config["body_offsets_deg"]))]
        config["face_only"] = "--face-only" in command
        if "--batch-head-capture" in command:
            config["batch_head_capture"] = True
        config["early_select_stop"] = False  # which view is skipped would depend on thread timing
        decisions = []
        backend = _make_view_replay(self, self.Replay)(decisions)

        def emit(event):
            if event.get("state") == "OBSERVATION":
                observation = event["observation"]
                decisions.append("%s:%s" % (observation["frame_id"], observation["decision"]))
        before = len(self.feed.consumed)
        result = self.search_module.Search(backend, config, emit).run(query)
        with self.lock:
            self.acts += backend.acts
        self.evidence_add({"stage": "search", "face": config["face_only"], "views": self.feed.consumed[before:],
                           "decisions": decisions, "status": result["status"], "acts": backend.acts})
        return result

    def manager_run(self, manager, task_id, query, payload):
        """runtime.Manager.run without cloud grounding, GPU workers or the owner: the same checks on synthetic data."""
        entry = {"stage": "ground", "frame": None, "calibration": None, "depth": [], "gate": None}
        reason, answer, state = "task_timeout", None, "STOPPED"
        try:
            if "target" in payload:  # runtime.py finds the object of the search again by its picture; here the whole order names it
                query = self.coordinator.active["task"]["query"]
            frame = self.feed.next()
            entry["frame"] = frame
            proposal = self.book.proposal(frame, query)
            entry["decision"] = proposal["decision"]
            if proposal["decision"] != "selected":
                state = "NEEDS_CLARIFICATION" if proposal["decision"] == "ask" else "NOT_FOUND"
                answer = proposal.get("clarification") or "Chưa tìm thấy mục tiêu rõ ràng trong ảnh hiện tại."
                raise ValueError("grounding " + proposal["decision"])
            box = self.grounding.pixel_box(proposal["bbox"], *IMAGE_WH)
            try:
                ray = self.grounding.optical_ray(box["center_uv"], IMAGE_WH, self.calibration)
            except Exception as error:
                entry["calibration"] = type(error).__name__
                raise
            entry["calibration"] = "ok"
            entry["ray_depth_m"] = ray["depth_m"]
            spec = self.case["frames"][frame]["depth"]
            depth = self.depth
            depth.odom = type(depth.odom)(dict(depth.odom.config))
            depth.verdicts, depth.reasons = [], []
            _drive(depth.on_depth_sample({"label": "range", "stamp": 10.0, "age_s": spec["age_s"], "value": spec["value"],
                                          "new_window": True}))
            _drive(depth.on_register({"label": "pin", "stamp": 10.0, "use_window": True, "age_s": spec["age_s"],
                                      "point": self.case["frames"][frame]["point"]}))
            entry["depth"] = list(depth.verdicts)
            if not depth.verdicts[-1].endswith(":diagnostic_registered"):
                entry["why"] = "depth unusable: " + depth.reasons[-1]
                raise ValueError(entry["why"])
            perception = self.perception
            perception.verdicts, perception.accepted = [], 0
            value = spec["value"]
            _drive(perception.on_motion_proposal({"label": "gate", "age_s": spec["age_s"], "depth_m": float(value)}))
            entry["gate"] = perception.verdicts[-1].split(":")[1]
            if perception.accepted != 1:
                entry["why"] = "execution gate rejected the proposal"
                raise ValueError(entry["why"])
            manager.accept(10.0, self.case["frames"][frame]["point"], 10.0 + spec["age_s"], depth.config["temporal"]["max_age_s"])
            state, reason = "DONE", "estimated_visual_goal"
            with self.lock:
                self.permitted += 1
        except Exception as error:
            reason = repr(error)
        entry["state"], entry["reason_type"] = state, reason.split("(")[0]
        self.evidence_add(entry)
        self.parked.set()
        self.released.wait(10)
        with manager.lock:
            manager.status = {"state": state, "task_id": task_id, "reason": reason, "mode": "execute", "answer": answer,
                              "motion_requests_sent": 0, "motion_requests_acknowledged": 0}
            manager.active = False
            manager.marker.unlink(missing_ok=True)
            manager.camera_lease.close()

    def base_call(self, path, payload):
        """Replaces the localhost HTTP hop to the approach service (port 5594) with its handler lines."""
        if path == "/approach":
            if not self.manager.active:
                self.begin_task(self.current_request)
            owner = self.owner_label()
            code, reply = self.manager.submit({"query": payload.get("query", "")})
            if reply.get("status") in ("accepted", "checking"):
                self.await_parked()
                task = "task-%d" % (len(self.ordinals) + 1)
                self.ordinals[reply["task_id"]] = task
                self.task_info[task] = {"request": self.current_request, "turn": self.turn_no, "frame": self.frames[-1],
                                        "owner": owner, "task_id": reply["task_id"]}
                self.note("checking", request=self.current_request, task=task, owner=owner)
                if reply["status"] == "accepted" or self.manager.accepted:
                    self.base_admitted.append(self.current_request)
                    self.note("admission", request=self.current_request, task=task, owner=owner, path="/approach")
            else:
                self.note("not_admitted", request=self.current_request, status=reply.get("status"), owner=owner)
            return reply
        if path == "/status":
            return self.manager.snapshot()
        if path == "/cancel":
            if self.manager.cancel and payload.get("task_id") in (None, self.manager.snapshot().get("task_id")):
                self.manager.cancel.set()
            return {"status": "cancel_requested", "answer": "Đã yêu cầu dừng; chờ xác nhận từ robot."}
        return {"status": "unknown_endpoint"}

    def owner_label(self):
        active = self.coordinator.active if self.assistant else None
        if not self.assistant:
            active = {"task": {"task_id": self.manager.snapshot().get("task_id")}} if self.manager.active else None
        teleop = service.teleop_start_state(self.owner_status, now_s=self.loop.time()) if self.assistant else "not_checked"
        task = "none"
        if active:
            task = self.ordinals.get(active["task"].get("task_id"), active["task"].get("action", "reserved"))
        return "teleop:%s|task:%s" % (teleop, task)

    def route(self, path, payload):
        if path == "/tasks" and self.coordinator.active is None:
            self.begin_task(payload.get("request_id"))
        owner = self.owner_label()
        reply = super().route(path, payload)
        if path == "/tasks":
            if reply.get("status") in ("accepted", "checking") and not reply.get("duplicate"):
                if not reply.get("replaces"):  # that one starts when the event backend_finished ends the old task
                    self.await_parked()
                task = "task-%d" % (len(self.ordinals) + 1)
                self.ordinals[reply["task_id"]] = task
                self.task_info[task] = {"request": payload["request_id"], "turn": self.turn_no, "frame": self.frames[-1],
                                        "owner": owner, "task_id": reply["task_id"]}
                if reply["status"] == "checking":
                    self.note("checking", request=payload["request_id"], task=task, owner=owner)
                    self.admitted += self.accepted
                if reply["status"] == "accepted" or self.accepted:
                    self.note("admission", request=payload["request_id"], task=task, owner=owner)
                self.accepted = []
                if self.refused_worker:
                    self.refused_worker.join(10)
                    self.refused += 1
                    self.ended(task)
            else:
                self.note("not_admitted", request=payload.get("request_id"), status=reply.get("status"), owner=owner,
                          duplicate=bool(reply.get("duplicate")))
        return reply

    # ----- events -----
    async def on_turn_open(self, event):
        self.turn_no = event["turn"]
        await super().on_turn_open(event)
        self.note("turn_open")

    async def on_frame(self, event):
        await super().on_frame(event)
        self.note("frame", frame=event["frame_id"], scene=self.case["frames"][event["frame_id"]]["scene"])

    async def on_owner_status(self, event):
        stamp = int(self.loop.time() * 1000) - event.get("age_ms", 0)
        self.owner_status.write_text("high_alive=%d\nhigh_teleop=%d\nhigh_armed=%d\nupdated_monotonic_ms=%d\n"
                                     % (event.get("alive", 1), event["teleop"], event.get("armed", 1), stamp))
        self.note("owner_status", teleop=event["teleop"], alive=event.get("alive", 1), armed=event.get("armed", 1),
                  age_ms=event.get("age_ms", 0))

    async def on_cancel_fails(self, event):
        self.backend.cancel_fails = True

    async def on_tool_request(self, event):
        name, request = event["name"], event.get("id", "call")
        label = event.get("label", request)
        self.pending_views, self.current_request = event.get("views"), request
        if event.get("bypass_consent"):  # straight at the overlay, as TaskWorld does
            handler = {"approach_object": overlay.approach, "find_and_point": overlay.find, "cancel_task": overlay.cancel}[name]
        else:
            handler = next(tool for tool in self.tools if tool.name == name).handler
        record = {"label": label, "tool": name, "turn": self.turn_no, "frame": self.frames[-1], "request": request,
                  "owner": self.owner_label(), "status": None}
        self.calls.append(record)

        async def result(value, **_):
            record["status"] = value.get("status") or value.get("state")
            self.by_call[label] = record["status"]
            if isinstance(value.get("answer"), str):
                self.answers.append(value["answer"])
            self.note("tool_result", id=label, status=record["status"])
        self.note("tool_request", id=label, tool=name, request=request)
        self.tasks.append(asyncio.create_task(handler(SimpleNamespace(
            llm=self.llm, arguments=event.get("arguments", {}), tool_call_id=request, result_callback=result))))

    def task_status(self, task):
        if self.assistant:
            return self.coordinator.snapshot(self.task_info[task]["task_id"])["status"]
        return self.manager.snapshot()["state"]

    async def on_status_of(self, event):
        task = self.task_of(event["label"])
        if task is None:  # a broken product may never have admitted it; report that instead of crashing
            self.history.setdefault("unadmitted:" + event["label"], []).append("unknown_task")
            self.note("status_of", task=None, status="unknown_task", label=event["label"])
            return
        status = self.task_status(task)
        self.history.setdefault(task, []).append(status)
        self.note("status_of", task=task, status=status)

    def task_of(self, label):
        request = next((call["request"] for call in self.calls if call["label"] == label), None)
        return next((task for task, info in self.task_info.items() if info["request"] == request), None)

    async def on_check_status(self, event):
        self.states.append(self.coordinator.snapshot()["status"] if self.assistant else self.manager.snapshot()["state"])

    async def on_late_cancel(self, event):
        task = self.task_of(event["label"])
        reply = self.route("/cancel", {"task_id": self.task_info[task]["task_id"] if task else "none"})
        self.note("late_cancel", task=task, status=reply.get("status"))

    def orphan_finish(self):
        """The script ends a task the product never admitted: report it, so the case fails on what differs."""
        if self.refused:  # the task existed, but the check before any movement already ended it
            self.refused -= 1
            return self.note("backend_finished_after_refusal")
        self.orphans += 1
        self.note("backend_finished_without_task")

    async def on_backend_finished(self, event):
        """The robot side ends the task; join the worker so the terminal state is final before the next event."""
        if self.assistant:
            record = self.coordinator.active
            if record is None or record["thread"] is None:
                return self.orphan_finish()
            task, waiting = self.ordinals[record["task"]["task_id"]], self.coordinator.pending
            self.changed_over.clear()
            self.released.set()
            record["thread"].join(10)
            alive = record["thread"].is_alive()
            if waiting is not None and not alive:
                if not self.changed_over.wait(10):
                    raise RuntimeError("the new task did not follow the replaced one")
                self.await_parked()
        else:
            if not self.manager.active:
                return self.orphan_finish()
            task = self.ordinals[self.manager.snapshot()["task_id"]]
            self.released.set()
            self.manager.task_thread.join(10)
            alive = self.manager.task_thread.is_alive()
        if alive:
            raise RuntimeError("task worker did not finish")
        self.ended(task)

    def ended(self, task):
        status = self.task_status(task)
        self.terminals[task] = status  # the base service keeps one global status, so read it now, not at the end
        self.history.setdefault(task, []).append(status)
        self.note("terminal", task=task, status=status, owner=self.owner_label())

    async def finish(self):
        self.released.set()
        if self.assistant:
            record = self.coordinator.active
            if record is not None and record["thread"] is not None:
                record["thread"].join(10)
        elif getattr(self.manager, "task_thread", None):
            self.manager.task_thread.join(10)
        await super().finish()
        tasks, rays = [], []
        for task, info in self.task_info.items():
            stages = self.evidence.get(info["request"], [])
            search = [s for s in stages if s["stage"] == "search"]
            ground = [s for s in stages if s["stage"] == "ground"]
            rays += [s["ray_depth_m"] for s in ground if "ray_depth_m" in s]
            last = ground[-1] if ground else next((s for s in stages if s["stage"] == "check"), {})
            tasks.append({"task": task, "request": info["request"], "turn": info["turn"], "frame": info["frame"],
                          "owner": info["owner"], "terminal": self.terminals.get(task) or self.task_status(task),
                          "views": [view for stage in stages for view in (stage.get("views") or ([stage["frame"]] if stage.get("frame") else []))],
                          "acts": sum(s["acts"] for s in search), "search": [s["status"] for s in search],
                          "ground": [s["state"] for s in ground], "calibration": last.get("calibration"),
                          "depth": last.get("depth", []), "gate": last.get("gate"), "why": last.get("why")})
            if self.assistant:
                result = self.coordinator.snapshot(info["task_id"]).get("result") or {}
                if isinstance(result.get("answer"), str):
                    self.answers.append(result["answer"])
        stable = all(len({s for s in states if s not in ("running", "starting", "checking", "CHECKING")}) <= 1
                     for states in self.history.values())
        self.observed.update(
            admitted=list(self.admitted) if self.assistant else list(self.base_admitted),
            by_call=self.by_call, calls=[{k: v for k, v in call.items() if k != "request"} for call in self.calls],
            tasks=tasks, history=self.history, terminal_stable=stable, acts=self.acts, motion_permitted=self.permitted,
            backend_runs=self.backend.runs if self.assistant else len(self.base_admitted),
            release_rpcs=self.release_calls, states=self.states, orphan_finishes=self.orphans, cancel_rpcs=self.backend.cancels if self.assistant else 0, ray_depth_exposed=sum(depth is not None for depth in rays),
            distance_claims=sum(bool(DISTANCE_TEXT.search(answer)) for answer in self.answers),
            frame_digests={frame: digest[:12] for frame, digest in self.book.digest.items()})


DRIVERS = {"voice": VoiceWorld, "config": ConfigWorld, "task": TaskWorld, "mic": MicWorld,
           "perception": PerceptionWorld, "depth": DepthWorld, "vision_task": VisionTaskWorld}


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
