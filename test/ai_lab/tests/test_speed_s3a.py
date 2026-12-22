"""S3a: camera.direct_tool_reply sends image, tool output and response.create back to back, once.

A real Pipecat 1.5 pipeline (user aggregator, ServerTurnRealtimeLLMService, ToolResultSafeAssistantAggregator) runs the
real VisionToolController. Only the Realtime websocket is a double: it records every client event and replays scripted
server events through Pipecat's own receive loop. No provider, no camera."""
import asyncio
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[3]
if "hb_voice" not in sys.modules:  # a golden run may have imported an older hb_voice first
    sys.path[:0] = [str(ROOT / "voice")]
from loguru import logger  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InterruptionFrame, LLMContextFrame)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator  # noqa: E402
from pipecat.services.openai.realtime import events as rt  # noqa: E402
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

from hb_voice import vision_tools  # noqa: E402
from hb_voice.app import ServerTurnRealtimeLLMService, ToolResultSafeAssistantAggregator  # noqa: E402

JPEG = b"\xff\xd8" + bytes(range(256)) * 4 + b"\xff\xd9"
TUNING = ROOT / "voice" / "config" / "tuning.yaml"
# sha256 of the normalized client events of `legacy_turn` run on 4ffe84f (before S3a), switch absent.
LEGACY_WIRE_SHA256 = "38b264294487b4bc7f637a3f5b90a4aa679bdf2593cdae31e2004dc5a1f115c4"


class FakeRealtime:
    """The websocket: `sent` gets (perf_counter, event dict); `serve` feeds the receive loop."""

    def __init__(self):
        self.sent, self.inbox, self.on_send = [], asyncio.Queue(), None

    async def send(self, text):
        event = json.loads(text)
        self.sent.append((time.perf_counter(), event))
        if self.on_send:
            self.on_send(event)

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self.inbox.get()
        if message is None:
            raise StopAsyncIteration
        return message

    async def close(self):
        self.inbox.put_nowait(None)

    def serve(self, **event):
        event.setdefault("event_id", "evt_%d" % self.inbox.qsize())
        self.inbox.put_nowait(json.dumps(event))

    def kinds(self):
        return [kind(event) for _, event in self.sent]

    def at(self, name):
        return [t for t, event in self.sent if kind(event) == name]


def kind(event):
    item = event.get("item") or {}
    return item.get("type", event["type"]) if event["type"] == "conversation.item.create" else event["type"]


def tool_call(call_id, name="inspect_camera"):
    return {"id": "fc_" + call_id, "type": "function_call", "call_id": call_id, "name": name, "arguments": "{}"}


def usage():
    one = {"text_tokens": 1}
    return {"total_tokens": 2, "input_tokens": 1, "output_tokens": 1,
            "input_token_details": one, "output_token_details": one}


class World:
    def __init__(self, direct, timeout_ms=2000):
        self.direct, self.timeout_ms = direct, timeout_ms

    async def __aenter__(self):
        logger.remove()
        self.ws = ws = FakeRealtime()
        self.llm = llm = ServerTurnRealtimeLLMService(
            api_key="offline", guard_gesture_text=False,
            settings=OpenAIRealtimeLLMService.Settings(
                model="offline", system_instruction="offline",
                session_properties=rt.SessionProperties(output_modalities=["text"])))

        async def connect():
            llm._websocket, llm._api_session_ready = ws, True
            llm._receive_task = llm.create_task(llm._receive_task_handler())
        llm._connect = connect
        self.vision = vision_tools.VisionToolController(network_interface="offline")
        self.vision._capture_frame = self.capture
        if self.direct:
            from hb_voice.vision_reply import VisionReplyCoordinator
            self.vision.reply = VisionReplyCoordinator(llm, timeout_ms=self.timeout_ms)
        llm.register_function("inspect_camera", self.vision.inspect_camera)

        async def other(params):
            await params.result_callback({"ok": True})
        llm.register_function("other_tool", other)
        self.context = LLMContext()
        llm._context, llm._llm_needs_conversation_setup = self.context, False  # as ServerTurn adopts it
        user = LLMUserAggregator(self.context, _realtime_service_mode=True)
        self.assistant = ToolResultSafeAssistantAggregator(
            self.context, _realtime_service_mode=True, _paired_user_aggregator=user)
        self.worker = PipelineWorker(Pipeline([user, llm, self.assistant]), idle_timeout_secs=0)
        self.runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        await self.runner.add_workers(self.worker)
        self.running = asyncio.create_task(self.runner.run())
        for _ in range(200):
            if llm._websocket is ws:
                break
            await asyncio.sleep(0.005)
        return self

    async def __aexit__(self, *exc):
        await self.worker.cancel()
        await self.running

    def capture(self):
        return vision_tools.CameraCapture(jpeg=JPEG, elapsed_ms=1.0, sha256=hashlib.sha256(JPEG).hexdigest())

    def ask(self, *calls, status="completed", done=True, response="resp_1"):
        """Response 1: the given tool calls, then (unless done=False) its response.done."""
        for index, call in enumerate(calls):
            self.ws.serve(type="conversation.item.added", item=call)
            self.ws.serve(type="response.function_call_arguments.done", response_id=response, item_id=call["id"],
                          output_index=index, call_id=call["call_id"], arguments="{}")
        if done:
            self.finish(*calls, status=status, response=response)

    def finish(self, *calls, status="completed", response="resp_1"):
        self.ws.serve(type="response.done", response={
            "id": response, "object": "realtime.response", "status": status, "status_details": None,
            "output": list(calls), "usage": usage()})

    async def settle(self, until=None, timeout=1.5, quiet=0.15):
        """Wait for `until(ws)` (or timeout), then for `quiet` seconds without a new client event."""
        end = time.monotonic() + timeout
        while until and not until(self.ws) and time.monotonic() < end:
            await asyncio.sleep(0.005)
        count = -1
        while count != len(self.ws.sent) and time.monotonic() < end + quiet:
            count = len(self.ws.sent)
            await asyncio.sleep(quiet)

    async def push_context(self):
        """A late context frame, as a transcript or the next user turn would bring."""
        await self.worker.queue_frame(LLMContextFrame(self.context))


def answered(ws):
    return "response.create" in ws.kinds()


def normalized(ws):
    """Client events with their random ids taken out, as bytes."""
    out = []
    for _, event in ws.sent:
        event = dict(event, event_id="E")
        if "item" in event:
            event["item"] = dict(event["item"], id="I")
        out.append(json.dumps(event, sort_keys=True, ensure_ascii=False))
    return "\n".join(out).encode()


async def legacy_turn(direct=False):
    async with World(direct) as world:
        world.ask(tool_call("call_1"))
        await world.settle(answered)
        await world.push_context()
        await world.settle()
        return world.ws


def run(coroutine):
    return asyncio.run(coroutine)


# --- wire sequence ----------------------------------------------------------------------------------------------------

def test_switch_off_wire_is_byte_identical_to_before():
    ws = run(legacy_turn(direct=False))
    assert ws.kinds() == ["message", "function_call_output", "response.create"]
    assert hashlib.sha256(normalized(ws)).hexdigest() == LEGACY_WIRE_SHA256


def test_single_followup_wire_sequence():
    ws = run(legacy_turn(direct=True))
    assert ws.kinds() == ["message", "function_call_output", "response.create"]
    image, output, _ = (event for _, event in ws.sent)
    assert image["item"]["content"][0]["type"] == "input_image" and image["item"]["role"] == "user"
    assert output["item"]["call_id"] == "call_1"
    assert json.loads(json.loads(output["item"]["output"]))["status"] == "image_attached"
    assert "base64" not in output["item"]["output"]
    # The same bytes as the old path, in the same order: only the moment changes.
    assert normalized(ws) == normalized(run(legacy_turn(direct=False)))


def test_no_duplicate_after_context_update():
    async def body():
        async with World(direct=True) as world:
            world.ask(tool_call("call_1"))
            await world.settle(answered)
            for _ in range(3):
                await world.push_context()
            await world.worker.queue_frame(BotStartedSpeakingFrame())
            await world.worker.queue_frame(BotStoppedSpeakingFrame())
            await world.settle()
            assert world.vision.reply.stages["call_1"].value == "done"
            return world.ws.kinds()
    assert run(body()) == ["message", "function_call_output", "response.create"]


async def delayed_turn(direct, delay_s=0.5):
    """The bot is speaking when the tool finishes and stops `delay_s` later: the old path waits for it."""
    async with World(direct) as world:
        await world.worker.queue_frame(BotStartedSpeakingFrame())
        await asyncio.sleep(0.05)
        world.ask(tool_call("call_1"))
        await world.settle(lambda ws: "message" in ws.kinds(), quiet=0.0)
        await asyncio.sleep(delay_s)
        await world.worker.queue_frame(BotStoppedSpeakingFrame())
        await world.settle(answered)
        ws = world.ws
        assert ws.kinds() == ["message", "function_call_output", "response.create"]
        return (ws.at("response.create")[0] - ws.at("message")[0]) * 1000.0


def test_no_wait_for_bot_stopped():
    legacy = run(delayed_turn(direct=False))
    direct = run(delayed_turn(direct=True))
    print("S3A image_to_response_create_ms legacy=%.1f direct=%.1f" % (legacy, direct))
    assert legacy >= 450.0 and direct < 50.0 and legacy - direct >= 350.0


def test_image_to_response_create_p95_under_50_ms():
    async def body():
        gaps = []
        for _ in range(20):
            async with World(direct=True) as world:
                world.ask(tool_call("call_1"))
                await world.settle(answered, quiet=0.0)
                gaps.append((world.ws.at("response.create")[0] - world.ws.at("message")[0]) * 1000.0)
        return sorted(gaps)
    gaps = run(body())
    print("S3A direct gap ms p50=%.2f p95=%.2f n=%d" % (gaps[len(gaps) // 2], gaps[18], len(gaps)))
    assert gaps[18] < 50.0


# --- cancelled, superseded or broken turns ----------------------------------------------------------------------------

def test_cancel_between_image_and_output():
    async def body():
        async with World(direct=True) as world:
            world.ws.on_send = lambda event: kind(event) == "message" and world.vision.stop_captures()
            world.ask(tool_call("call_1"))
            await world.settle(lambda ws: len(ws.sent) >= 2)
            await world.push_context()
            await world.settle()
            image_id = world.ws.sent[0][1]["item"]["id"]
            assert world.vision.reply.stages["call_1"].value == "aborted"
            assert [e.get("item_id") for _, e in world.ws.sent[1:]] == [image_id]
            return world.ws.kinds()
    assert run(body()) == ["message", "conversation.item.delete"]


def test_disconnect_after_output():
    async def body():
        async with World(direct=True) as world:
            def drop(event):
                if kind(event) == "function_call_output":
                    world.llm._websocket, world.llm._api_session_ready = None, False
            world.ws.on_send = drop
            world.ask(tool_call("call_1"))
            await world.settle(lambda ws: len(ws.sent) >= 2)
            assert world.vision.reply.stages["call_1"].value == "aborted"
            world.llm._websocket, world.llm._api_session_ready = world.ws, True  # a later turn on a live socket
            await world.push_context()
            await world.settle()
            return world.ws.kinds()
    assert run(body()) == ["message", "function_call_output"]


@pytest.mark.parametrize("how", ["superseded", "cancelled_response"])
def test_turn_over_before_the_image_sends_nothing(how):
    async def body():
        async with World(direct=True) as world:
            world.ask(tool_call("call_1"), done=False)
            await asyncio.sleep(0.1)  # the capture is done; the coordinator waits for response 1 to end
            if how == "superseded":
                world.vision.stop_captures()
            world.finish(tool_call("call_1"), status="cancelled" if how == "cancelled_response" else "completed")
            await world.settle(timeout=0.5)
            await world.push_context()
            await world.settle()
            assert world.vision.reply.stages["call_1"].value == "aborted"
            return world.ws.kinds()
    assert run(body()) == []


def test_turn_over_during_capture_gets_no_reply():
    async def body():
        async with World(direct=True) as world:
            world.vision._capture_frame = lambda: (world.vision.stop_captures(), world.capture())[1]
            world.ask(tool_call("call_1"))
            await world.settle(timeout=0.5)
            await world.push_context()
            await world.settle()
            return world.ws.kinds()
    assert run(body()) == []


def turn_wire(ws):
    """What the turn put into the conversation; an interruption's own buffer events are left out."""
    return [k for k in ws.kinds() if k in ("message", "function_call_output", "response.create",
                                           "conversation.item.delete")]


@pytest.mark.parametrize("when", ["during_capture", "waiting_for_response_done"])
def test_interrupted_call_gets_no_reply(when):
    """Barge-in cancels the handler; Pipecat's later "CANCELLED" output and its response.create must not follow."""
    async def body():
        async with World(direct=True) as world:
            release = threading.Event()
            if when == "during_capture":
                world.vision._capture_frame = lambda: (release.wait(2), world.capture())[1]
            world.ask(tool_call("call_1"), done=False)
            await asyncio.sleep(0.1)
            await world.worker.queue_frame(InterruptionFrame())
            await asyncio.sleep(0.1)
            release.set()
            world.finish(tool_call("call_1"), status="cancelled")
            await world.settle(timeout=0.5)
            await world.push_context()
            await world.settle()
            assert world.vision.reply.stages["call_1"].value == "aborted"
            return turn_wire(world.ws)
    assert run(body()) == []


def test_cancel_inside_the_image_send_deletes_the_image():
    async def body():
        async with World(direct=True) as world:
            send = world.ws.send

            async def stuck(text):
                await send(text)
                if kind(json.loads(text)) == "message":
                    await asyncio.sleep(5)
            world.ws.send = stuck
            world.ask(tool_call("call_1"))
            await world.settle(lambda ws: "message" in ws.kinds(), quiet=0.0)
            await world.worker.queue_frame(InterruptionFrame())
            await world.settle(lambda ws: "conversation.item.delete" in ws.kinds())
            await world.push_context()
            await world.settle()
            return turn_wire(world.ws)
    assert run(body()) == ["message", "conversation.item.delete"]


def test_camera_error_after_the_turn_is_over_gets_no_reply():
    async def body():
        async with World(direct=True) as world:
            def broken():
                world.vision.stop_captures()
                raise RuntimeError("no frame")
            world.vision._capture_frame = broken
            world.ask(tool_call("call_1"))
            await world.settle(timeout=0.5)
            await world.push_context()
            await world.settle()
            return world.ws.kinds()
    assert run(body()) == []


def test_response_done_is_fully_handled_before_the_follow_up():
    async def body():
        async with World(direct=True) as world:
            order = []
            push = world.llm.push_frame

            async def slow(frame, *args, **kwargs):
                name = type(frame).__name__
                if name == "LLMFullResponseEndFrame":
                    await asyncio.sleep(0.05)
                if name in ("LLMFullResponseStartFrame", "LLMFullResponseEndFrame"):
                    order.append(name[15:-5])
                await push(frame, *args, **kwargs)
            world.llm.push_frame = slow
            world.ask(tool_call("call_1"))
            await world.settle(answered)
            return order
    assert run(body()) == ["End", "Start"]


# --- cases left to the old path ---------------------------------------------------------------------------------------

def test_multitool_uses_legacy():
    async def body(direct):
        async with World(direct) as world:
            world.ask(tool_call("call_1"), tool_call("call_2", "other_tool"))
            await world.settle(answered)
            await world.push_context()
            await world.settle()
            if direct:
                assert world.vision.reply.stages["call_1"].value == "legacy"
            return sorted(world.ws.kinds()), world.ws.kinds().count("response.create")
    # Pipecat runs each call as its own batch, so the old path asks twice here (found in S3a); it stays as it was.
    expected = (sorted(["function_call_output", "response.create"] * 2 + ["message"]), 2)
    assert run(body(True)) == run(body(False)) == expected


def test_no_response_done_in_time_uses_legacy():
    async def body():
        async with World(direct=True, timeout_ms=250) as world:
            world.ask(tool_call("call_1"), done=False)
            await world.settle(answered)
            assert world.vision.reply.stages["call_1"].value == "legacy"
            return world.ws.kinds()
    assert run(body()) == ["message", "function_call_output", "response.create"]


def test_camera_error_uses_the_old_error_callback():
    async def body(direct):
        async with World(direct) as world:
            def broken():
                raise RuntimeError("no frame")
            world.vision._capture_frame = broken
            world.ask(tool_call("call_1"))
            await world.settle(answered)
            return normalized(world.ws)
    assert run(body(True)) == run(body(False))


@pytest.mark.parametrize("hands_free", [False, True])
def test_first_turn_ptt_and_handsfree(hands_free):
    """The first context frame of a session is adopted without a request, with or without the switch."""
    async def body(direct):
        async with World(direct) as world:
            world.llm._context = None
            props = world.llm._settings.session_properties
            props.audio = rt.AudioConfiguration(input=rt.AudioInput(
                turn_detection=rt.SemanticTurnDetection(create_response=True) if hands_free else False))
            await world.push_context()
            await world.settle()
            assert world.llm._context is world.context
            world.ask(tool_call("call_1"))
            await world.settle(answered)
            return normalized(world.ws)
    off, on = run(body(False)), run(body(True))
    assert on == off and off.count(b"response.create") == 1


# --- configuration ----------------------------------------------------------------------------------------------------

def load(tmp_path, extra=""):
    from hb_voice.config import VoiceConfig
    text = TUNING.read_text().replace("  prefetch_ttl_s: 15.0\n", "  prefetch_ttl_s: 15.0\n" + extra, 1)
    path = tmp_path / "tuning.yaml"
    path.write_text(text)
    env = {"OPENAI_API_KEY": "sk-test-only", "ELEVENLABS_API_KEY": "x", "ELEVENLABS_VOICE_ID": "y",
           "UNITREE_NETWORK_INTERFACE": "eth10", "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0", "ALSA_SAMPLE_RATE": "48000"}
    with patch.dict(os.environ, env, clear=True):
        return VoiceConfig.load(path)


def test_switch_is_off_by_default(tmp_path):
    config = load(tmp_path)
    assert (config.camera_direct_tool_reply, config.camera_reply_timeout_ms) == (False, 2000)
    on = load(tmp_path, "  direct_tool_reply: true\n  reply_timeout_ms: 250\n")
    assert (on.camera_direct_tool_reply, on.camera_reply_timeout_ms) == (True, 250)


@pytest.mark.parametrize("key, value", [
    ("direct_tool_reply", '"false"'), ("direct_tool_reply", "1"), ("direct_tool_reply", "null"),
    ("reply_timeout_ms", "249"), ("reply_timeout_ms", "5001"), ("reply_timeout_ms", "2000.0"),
    ("reply_timeout_ms", '"2000"'), ("reply_timeout_ms", "true")])
def test_bad_settings_are_refused(tmp_path, key, value):
    from hb_voice.config import VoiceConfigError
    with pytest.raises(VoiceConfigError, match=key):
        load(tmp_path, "  %s: %s\n" % (key, value))
