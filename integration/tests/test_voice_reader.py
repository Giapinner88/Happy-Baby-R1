"""The OpenAI reader, and the change to it when ElevenLabs refuses. Only local servers; no key, no Internet."""
import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

import websockets
from loguru import logger

HB_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HB_ROOT / "voice"))

from pipecat.frames.frames import (  # noqa: E402
    BotStoppedSpeakingFrame,
    EndFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

from hb_voice.app import _create_external_tts, _openai_session_properties  # noqa: E402
from hb_voice.config import VoiceConfig, VoiceConfigError  # noqa: E402
from hb_voice.openai_reader import OpenAIReader, OpenAIReaderTTSService  # noqa: E402
from hb_voice.tts import ResilientElevenLabsTTSService, _Reply, refusal  # noqa: E402

KEY = "sk-secret-for-this-test"
PACKET = b"\x10\x00" * 2400  # 0.1 s


class FakeOpenAI:
    """Speaks 0.1 s for each word and reports the text it was given."""

    def __init__(self):
        self.asked, self.sessions, self.cancels, self.keys = [], [], [], []
        self.hang_up_on = set()  # numbers of requests answered by closing the connection
        self.breaks_off = None  # the connection is lost after so many packets of the next answer
        self.wrong = False
        self.slow = 0.0
        self.error = None

    async def serve(self, socket):
        self.keys.append(socket.request.headers.get("Authorization"))
        speaking = None
        async for message in socket:
            event = json.loads(message)
            if event["type"] == "session.update":
                self.sessions.append((socket.request.path, event["session"]))
            elif event["type"] == "response.cancel":
                self.cancels.append(event["response_id"])
                if speaking and not speaking.done():
                    speaking.cancel()
                    await self.packet(socket, event["response_id"])  # late sound
                    await self.done(socket, event["response_id"], "cancelled")
            elif event["type"] == "response.create":
                assert event["response"]["conversation"] == "none"
                text = event["response"]["input"][0]["content"][0]["text"]
                self.asked.append(text.removeprefix("<doc>").removesuffix("</doc>"))
                if len(self.asked) in self.hang_up_on:
                    await socket.close(1011, "gone")
                    return
                if self.error:
                    await socket.send(json.dumps({"type": "error", "error": self.error}))
                    continue
                speaking = asyncio.ensure_future(self.speak(socket, f"r{len(self.asked)}", self.asked[-1]))

    async def packet(self, socket, name):
        await socket.send(json.dumps({"type": "response.output_audio.delta", "response_id": name,
                                      "delta": base64.b64encode(PACKET).decode()}))

    async def done(self, socket, name, status):
        await socket.send(json.dumps({"type": "response.done", "response": {"id": name, "status": status}}))

    async def speak(self, socket, name, text):
        await socket.send(json.dumps({"type": "response.created", "response": {"id": name}}))
        for count, _ in enumerate(text.split()):
            if count == self.breaks_off:
                self.breaks_off = None
                await socket.close(1011, "gone")
                return
            await self.packet(socket, name)
            await asyncio.sleep(self.slow)
        await socket.send(json.dumps({"type": "response.output_audio_transcript.done", "response_id": name,
                                      "transcript": "một câu khác" if self.wrong else text.upper()}))
        await self.done(socket, name, "completed")


class FakeElevenLabs:
    """`mode`: ok, http401, close (policy violation at the first text), json (error message), mute (no sound, no error), half, drop."""

    def __init__(self, mode):
        self.mode, self.texts, self.connections = mode, [], 0

    def request(self, connection, request):
        self.connections += 1
        if self.mode == "http401":
            return connection.respond(HTTPStatus.UNAUTHORIZED, '{"detail":{"status":"payment_issue"}}')
        return None

    async def serve(self, socket):
        async for message in socket:
            event = json.loads(message)
            context, text = event.get("context_id"), event.get("text", "").strip()
            if event.get("close_socket"):
                return
            if event.get("close_context"):
                await socket.send(json.dumps({"contextId": context, "isFinal": True}))
            if not text:
                continue
            self.texts.append(text)
            if self.mode == "close":
                await socket.close(1008, "This request exceeds your quota")
                return
            if self.mode == "json":
                await socket.send(json.dumps({"message": "x", "error": "payment_required", "code": 1008}))
                continue
            if self.mode == "mute":
                continue
            if self.mode == "drop" and len(self.texts) == 1:
                await socket.close(1011, "restart")
                return
            spoken = "Xin chào " if self.mode == "half" else text + " "
            await socket.send(json.dumps({
                "contextId": context, "audio": base64.b64encode(PACKET).decode(),
                "alignment": {"chars": list(spoken), "charStartTimesMs": [i * 5 for i in range(len(spoken))],
                              "charDurationsMs": [5] * len(spoken)},
            }))
            if self.mode == "half":
                await socket.close(1008, "quota_exceeded")
                return


class Ear(FrameProcessor):
    def __init__(self):
        super().__init__()
        self.frames = []
        self.changed = asyncio.Event()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        self.frames.append(frame)
        if isinstance(frame, TTSStoppedFrame):  # the speaker does this after the last sound
            await self.push_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
        await self.push_frame(frame, direction)
        self.changed.set()

    def of(self, kind):
        return [frame for frame in self.frames if isinstance(frame, kind)]

    @property
    def words(self):
        return " ".join(frame.text for frame in self.of(TTSTextFrame))

    @property
    def packets(self):
        return sum(len(f.audio) / f.sample_rate / 2 for f in self.of(TTSAudioRawFrame)) / 0.1

    async def until(self, condition, seconds=8):
        async def wait():
            while not condition():
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), 0.05)
                except TimeoutError:
                    pass
        await asyncio.wait_for(wait(), seconds)


class ReaderCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lines = []
        sink = logger.add(lambda line: self.lines.append(str(line)), level="TRACE")
        self.addCleanup(logger.remove, sink)
        self.openai = FakeOpenAI()
        server = await websockets.serve(self.openai.serve, "127.0.0.1", 0)
        self.openai_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        self.addAsyncCleanup(self.close, server)

    async def close(self, server):
        server.close()
        await server.wait_closed()

    def reader(self, **kwargs):
        return OpenAIReader(api_key=KEY, url=self.openai_url, retry_s=0.01, **kwargs)

    async def eleven(self, mode):
        self.labs = FakeElevenLabs(mode)
        server = await websockets.serve(self.labs.serve, "127.0.0.1", 0, process_request=self.labs.request)
        self.labs_server = server
        self.addAsyncCleanup(self.close, server)
        return self.eleven_service(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")

    def eleven_service(self, url):
        return ResilientElevenLabsTTSService(
            api_key="labs-secret", url=url, reader=self.reader(), reconnect_initial_s=0.01,
            settings=ResilientElevenLabsTTSService.Settings(voice="v", model="eleven_flash_v2_5", language="vi"),
        )

    async def run_pipeline(self, tts, *, rate=24000):
        self.ear = Ear()
        self.errors = []
        self.worker = PipelineWorker(Pipeline([tts, self.ear]), params=PipelineParams(audio_out_sample_rate=rate),
                                     idle_timeout_secs=0)

        @self.worker.event_handler("on_pipeline_error")
        async def failed(_, frame):
            self.errors.append(frame)

        runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        await runner.add_workers(self.worker)
        running = asyncio.ensure_future(runner.run())

        async def stop():
            await self.worker.cancel()
            await asyncio.wait_for(running, 10)
            self.assertNotIn(KEY, "".join(self.lines))
        self.addAsyncCleanup(stop)
        self.running = running
        return self.ear

    async def reply(self, *texts):
        await self.worker.queue_frames([LLMFullResponseStartFrame(), *(LLMTextFrame(text) for text in texts),
                                        LLMFullResponseEndFrame()])

    def logged(self, text):
        return sum(text in line for line in self.lines)


class ReaderServiceTest(ReaderCase):
    async def test_reads_sentences_in_order_with_the_frames_of_elevenlabs(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào bạn nhỏ. ", "Mình là robot.")
        await ear.until(lambda: ear.of(TTSStoppedFrame) and ear.of(LLMFullResponseEndFrame))
        self.assertEqual(["Xin chào bạn nhỏ.", "Mình là robot."], self.openai.asked)
        self.assertEqual("Xin chào bạn nhỏ. Mình là robot.", ear.words)
        self.assertEqual((1, 1), (len(ear.of(TTSStartedFrame)), len(ear.of(TTSStoppedFrame))))
        self.assertAlmostEqual(7, ear.packets, places=2)
        times = [frame.pts for frame in ear.of(TTSTextFrame)]
        self.assertTrue(all(times))
        # The transcript is written in the order of these times. A sentence that is read faster than the guess must not mix with the next.
        self.assertEqual(sorted(set(times)), times)
        path, session = self.openai.sessions[0]
        self.assertIn("model=gpt-realtime-2.1-mini", path)
        self.assertEqual("marin", session["audio"]["output"]["voice"])
        self.assertEqual([f"Bearer {KEY}"], self.openai.keys)  # one connection
        self.assertEqual(0, self.logged("said something else"))
        self.assertEqual([], self.errors)

    async def test_second_reply_uses_the_same_connection_and_other_rates_work(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()), rate=16000)
        for count in (1, 2):
            await self.reply("Câu này có đúng sáu từ.")
            await ear.until(lambda: len(ear.of(TTSStoppedFrame)) == count)
        self.assertEqual({16000}, {frame.sample_rate for frame in ear.of(TTSAudioRawFrame)})
        self.assertGreaterEqual(ear.packets, 12)
        self.assertEqual(1, len(self.openai.keys))

    async def test_interruption_cancels_and_drops_late_sound(self):
        self.openai.slow = 0.1
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Một hai ba bốn năm sáu bảy tám chín mười. ", "Câu thứ hai không được nói.")
        await ear.until(lambda: ear.packets >= 2)
        await self.worker.queue_frame(InterruptionFrame())
        await ear.until(lambda: ear.of(InterruptionFrame) and self.openai.cancels)
        heard = ear.packets
        await asyncio.sleep(0.4)
        self.assertEqual(heard, ear.packets)
        self.assertEqual(["r1"], self.openai.cancels)
        self.openai.slow = 0
        await self.reply("Câu mới.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual("Câu mới.", self.openai.asked[-1])
        self.assertEqual(2, len(self.openai.asked))
        self.assertAlmostEqual(heard + 2, ear.packets, places=2)
        self.assertEqual(1, len(self.openai.keys))

    async def test_lost_connection_repeats_the_silent_sentence(self):
        self.openai.hang_up_on = {1}
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["Xin chào."] * 2, self.openai.asked)
        self.assertAlmostEqual(2, ear.packets, places=2)
        self.assertEqual([], self.errors)

    async def test_a_sentence_that_has_begun_is_not_begun_again(self):
        self.openai.breaks_off = 2
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào bạn nhỏ.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual((["Xin chào bạn nhỏ."], []), (self.openai.asked, self.errors))
        self.assertAlmostEqual(2, ear.packets, places=2)
        self.assertEqual(1, self.logged("lost the end of a sentence"))

    async def test_silent_server_keeps_the_reply_open_longer_than_pipecat_waits(self):
        self.openai.speak_now = self.openai.speak

        async def late(*args):
            await asyncio.sleep(3.6)
            await self.openai.speak_now(*args)
        self.openai.speak = late
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertAlmostEqual(2, ear.packets, places=2)

    async def test_refusal_ends_the_reply_and_hides_the_key(self):
        self.openai.error = {"type": "invalid_request_error", "code": "invalid_api_key", "message": f"wrong {KEY}"}
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame) and self.errors)
        self.assertEqual(1, len(self.openai.asked))
        self.assertIn("invalid_api_key", self.errors[0].error)
        self.assertNotIn(KEY, self.errors[0].error)

    async def test_other_words_are_only_logged(self):
        self.openai.wrong = True
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(1, self.logged("said something else"))
        self.assertEqual("Xin chào.", ear.words)
        self.assertEqual([], self.errors)

    async def test_end_of_the_session_finishes_the_sentence(self):
        self.openai.slow = 0.05
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader()))
        await self.reply("Một hai ba bốn.")
        await self.worker.queue_frame(EndFrame())
        await asyncio.wait_for(asyncio.shield(self.running), 8)
        self.assertAlmostEqual(4, ear.packets, places=2)


class ChangeOfVoiceTest(ReaderCase):
    async def test_working_elevenlabs_stays(self):
        tts = await self.eleven("ok")
        ear = await self.run_pipeline(tts)
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertFalse(tts.reading)
        self.assertEqual(([], []), (self.openai.asked, self.errors))

    async def test_refusals_change_the_voice_once_and_lose_nothing(self):
        for mode in ("http401", "close", "json", "mute"):
            with self.subTest(mode=mode):
                self.openai.asked.clear()
                self.lines.clear()
                tts = await self.eleven(mode)
                ear = await self.run_pipeline(tts)
                await self.reply("Xin chào bạn. ", "Mình là robot.")
                await ear.until(lambda: ear.of(TTSStoppedFrame))
                self.assertEqual(["Xin chào bạn.", "Mình là robot."], self.openai.asked)
                self.assertEqual("Xin chào bạn. Mình là robot.", ear.words)
                self.assertEqual((1, 1), (len(ear.of(TTSStartedFrame)), len(ear.of(TTSStoppedFrame))))
                connections = self.labs.connections
                self.labs.mode = "ok"  # paid in the meantime: still no change back
                await self.reply("Câu sau.")
                await ear.until(lambda: len(ear.of(TTSStoppedFrame)) == 2)
                self.assertEqual("Câu sau.", self.openai.asked[-1])
                self.assertEqual(connections, self.labs.connections)
                self.assertEqual(1, self.logged("ElevenLabs is out"))
                self.assertTrue(tts.reading)
                self.assertEqual([], self.errors)

    async def test_the_reader_is_connected_before_it_is_needed(self):
        ear = await self.run_pipeline(await self.eleven("mute"))
        await self.worker.queue_frames([LLMTextFrame("")])
        await ear.until(lambda: self.logged("OpenAI reader is connected"))
        self.assertEqual([], self.openai.asked)
        await self.reply("Xin chào bạn.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["Xin chào bạn."], self.openai.asked)
        self.assertEqual(1, self.logged("OpenAI reader is connected"))

    async def test_a_reply_without_words_is_no_refusal(self):
        tts = await self.eleven("mute")
        ear = await self.run_pipeline(tts)
        await self.reply("...")
        await asyncio.sleep(0.3)
        self.assertFalse(tts.reading)

    async def test_reader_goes_on_where_elevenlabs_stopped(self):
        ear = await self.run_pipeline(await self.eleven("half"))
        await self.reply("Xin chào bạn nhỏ.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["bạn nhỏ."], self.openai.asked)
        self.assertEqual("Xin chào bạn nhỏ.", ear.words)
        self.assertAlmostEqual(3, ear.packets, places=2)

    async def test_interruption_after_the_change(self):
        self.openai.slow = 0.1
        ear = await self.run_pipeline(await self.eleven("http401"))
        await self.reply("Một hai ba bốn năm sáu bảy tám.")
        await ear.until(lambda: ear.packets >= 1)
        await self.worker.queue_frame(InterruptionFrame())
        await ear.until(lambda: self.openai.cancels)
        heard = ear.packets
        await asyncio.sleep(0.4)
        self.assertEqual(heard, ear.packets)

    async def test_short_trouble_asks_elevenlabs_again(self):
        tts = await self.eleven("drop")
        ear = await self.run_pipeline(tts)
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["Xin chào.", "Xin chào."], self.labs.texts)
        self.assertEqual("Xin chào.", ear.words)
        self.assertFalse(tts.reading)

    async def test_out_of_reach_changes_after_the_retries(self):
        server = await websockets.serve(lambda _: None, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        await self.close(server)
        tts = self.eleven_service(f"ws://127.0.0.1:{port}")
        ear = await self.run_pipeline(tts)
        await self.reply("Xin chào.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["Xin chào."], self.openai.asked)
        self.assertEqual(1, self.logged("cannot be reached"))
        self.assertTrue(await tts.recover_connection())

    async def test_gone_in_the_middle_of_a_reply_changes_after_the_retries_of_pipecat(self):
        tts = await self.eleven("drop")

        class GoneAfterFirst(list):
            def append(texts, text):
                super().append(text)
                self.labs_server.close()
        self.labs.texts = GoneAfterFirst()
        with patch("pipecat.services.websocket_service.exponential_backoff_time", return_value=0.01):
            ear = await self.run_pipeline(tts)
            await self.reply("Xin chào.")
            await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(["Xin chào."], self.openai.asked)
        self.assertEqual("Xin chào.", ear.words)
        self.assertEqual(1, self.logged("cannot be reached"))

    def test_only_payment_quota_and_authorisation_refuse(self):
        self.assertEqual("payment_issue", refusal(None, '{"status":"payment_issue"}'))
        self.assertIsNone(refusal(None, "received 1008 (policy violation) input_timeout_exceeded"))
        self.assertIsNone(refusal(OSError("Network is unreachable")))

    def test_the_rest_of_a_reply(self):
        reply = _Reply()
        reply.texts = ["Xin chào bạn.", "Mình là robot."]
        reply.letters = len("Xinchàobạn.Mình")
        self.assertEqual(["là robot."], reply.unspoken())
        self.assertEqual(["robot."], reply.unspoken("là"))
        reply.letters = 1000
        self.assertEqual([], reply.unspoken())


class SwitchTest(unittest.TestCase):
    def load(self, old='provider: "elevenlabs"', new='provider: "openai_reader"', **env):
        text = (HB_ROOT / "voice/config/tuning.yaml").read_text(encoding="utf-8").replace("\ntts:\n", '\ntts:\n  provider: "elevenlabs"\n', 1)
        self.assertEqual(1, text.count(old))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tuning.yaml"
            path.write_text(text.replace(old, new), encoding="utf-8")
            with patch.dict(os.environ, {"OPENAI_API_KEY": KEY, "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0", **env}, clear=True):
                return VoiceConfig.load(path)

    LABS = {"ELEVENLABS_API_KEY": "labs-secret", "ELEVENLABS_VOICE_ID": "v"}

    def test_reader_needs_no_elevenlabs_key_and_realtime_only_writes(self):
        config = self.load()
        self.assertEqual(["text"], _openai_session_properties(config).output_modalities)
        self.assertIsInstance(_create_external_tts(config), OpenAIReaderTTSService)
        self.assertIn("tts=openai_reader/gpt-realtime-2.1-mini/marin", config.safe_summary())
        self.assertNotIn(KEY, config.safe_summary())

    def test_elevenlabs_has_the_reader_behind_it_unless_switched_off(self):
        for backup, voice in (("marin", "marin"), ("cedar", "cedar"), ("khong", None)):
            reader = _create_external_tts(self.load(new='provider: "elevenlabs"', HB_TTS_BACKUP=backup, **self.LABS))._hb_reader
            self.assertEqual(voice, reader and reader.voice)

    def test_voice_is_checked_and_the_assistant_file_wins(self):
        with self.assertRaises(VoiceConfigError):
            self.load(HB_TTS_VOICE="nobody", **self.LABS)
        sys.path.insert(0, str(HB_ROOT / "assistant/runtime"))
        from r1_assistant.profile import load_tts_voice
        source = HB_ROOT / "assistant/config/tts_voice.json"
        raw = load_tts_voice(source)
        self.assertEqual("elevenlabs", raw["provider"])
        raw["provider"], raw["openai_reader"]["voice"] = "openai_reader", "cedar"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tts.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            load_tts_voice(path)
            config = self.load(new='provider: "elevenlabs"', HB_TTS_CONFIG=str(path))
            self.assertEqual(("openai_reader", "cedar"), (config.tts_provider, config.reader_voice))
            raw["openai_reader"]["voice"] = "nobody"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_tts_voice(path)

    def test_one_name_chooses_the_voice(self):
        for name, provider, reader in (("", "elevenlabs", "marin"), ("happybaby", "elevenlabs", "marin"), ("realtime", "openai", "marin"),
                                       ("marin", "openai_reader", "marin"), ("cedar", "openai_reader", "cedar")):
            with self.subTest(name=name):
                config = self.load(new='provider: "elevenlabs"', HB_TTS_VOICE=name, **self.LABS)
                self.assertEqual((provider, reader), (config.tts_provider, config.reader_voice))

    def test_kb002_is_on_for_every_voice_that_reads_a_text(self):
        source = (HB_ROOT / "voice/hb_voice/app.py").read_text(encoding="utf-8")
        gate = source[:source.index("turns.wire.local = local_talk_from_env()")].splitlines()[-2]
        self.assertIn('config.tts_provider != "openai"', gate)


if __name__ == "__main__":
    unittest.main()
