"""The robot's own fixed sentences: ready as sound, said as soon as an order is known, and the start after a long silence.

Only local fake servers; no key, no Internet.
"""
import asyncio
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "integration/tests"), str(ROOT / "voice/tests")]

import numpy as np  # noqa: E402
from aiohttp import web  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    BotStoppedSpeakingFrame, InterruptionFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame, TTSAudioRawFrame,
    TTSStartedFrame, TTSStoppedFrame,
)

from hb_voice import own_lines, sayings, waiting  # noqa: E402
from hb_voice.app import ServerTurnRealtimeLLMService, say_deaf  # noqa: E402
from hb_voice.camera_consent import clear_order  # noqa: E402
from hb_voice.local_talk import LocalTalk  # noqa: E402
from hb_voice.openai_reader import ANSWER_FOLLOWS, OpenAIReaderTTSService  # noqa: E402
from hb_voice.turn_wire import WARM, Turn, TurnWire, _Ask  # noqa: E402
from test_hb_speech_night import Server  # noqa: E402
import test_voice_reader  # noqa: E402
from test_voice_reader import ReaderCase as _ReaderCase  # noqa: E402

LINES = ("Ok, có liền nha!", "Tuân lệnh!", "Được luôn!")
SOUND = (np.sin(np.arange(24000) / 10) * 8000).astype(np.int16).tobytes()


class StoreCase:
    def store(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for change in (patch.object(own_lines, "LINES", LINES), patch.dict(os.environ, STATE_DIRECTORY=folder.name)):
            change.start()
            self.addCleanup(change.stop)


class OwnLinesTest(StoreCase, unittest.TestCase):
    def test_only_its_own_sentences_and_only_the_same_voice(self):
        self.store()
        lines = own_lines.OwnLines("marin", 24000)
        self.assertFalse(lines.put("Mẹ mình tên là Hoa.", SOUND))
        self.assertTrue(lines.put(" Tuân lệnh! ", bytes(24000) + SOUND + bytes(24000)))
        self.assertAlmostEqual(len(lines.get("Tuân lệnh!")) / 48000, 1.17, delta=.02)  # the silence around it is gone
        self.assertEqual(lines.missing(), ["Ok, có liền nha!", "Được luôn!"])
        self.assertIsNotNone(own_lines.OwnLines("marin", 24000).get("Tuân lệnh!"))  # after a restart
        self.assertIsNone(own_lines.OwnLines("cedar", 24000).get("Tuân lệnh!"))
        self.assertEqual(len(list((self.folder / "own_lines").iterdir())), 1)
        for bad in (b"", bytes(48000), SOUND * 11):
            self.assertFalse(lines.put("Được luôn!", bad))

    def test_without_a_folder_it_stays_in_memory_and_nothing_is_made_in_advance(self):
        self.store()
        (self.folder / "own_lines").write_text("a file is in the way")
        lines = own_lines.OwnLines("marin", 24000)
        self.assertTrue(lines.put("Tuân lệnh!", SOUND))
        self.assertIsNotNone(lines.get("Tuân lệnh!"))
        self.assertFalse(lines.asks("Được luôn!"))
        self.assertEqual(lines.missing(), [])

    def test_a_sound_that_is_too_short_for_its_words(self):
        self.store()
        lines = own_lines.OwnLines("marin", 24000)
        self.assertFalse(lines.put("Ok, có liền nha!", SOUND[:9600]))  # 0.2 s for four words
        self.assertTrue(lines.put("Được luôn!", SOUND[:9600]))

    def test_when_sentences_are_made_in_advance(self):
        self.store()
        lines = own_lines.OwnLines("marin", 24000)
        with patch.dict(os.environ, HB_PREPARE_LINES="none"):
            self.assertEqual(lines.missing(), [])
        with patch.dict(os.environ, STATE_DIRECTORY=""), patch.object(own_lines, "_folder", lambda: self.folder):
            volatile = own_lines.OwnLines("marin", 24000)
            self.assertEqual(volatile.missing(), [])  # a boot would lose them, and they would be paid again
            with patch.dict(os.environ, HB_PREPARE_LINES="all"):
                self.assertEqual(volatile.missing(), list(LINES))
        with patch.dict(os.environ, STATE_DIRECTORY=f"{self.folder}:{self.folder}"):
            self.assertEqual(own_lines._folder(), self.folder / "own_lines")

    def test_a_sentence_that_never_comes_out_right_is_not_paid_for_ever(self):
        self.store()
        for _ in range(own_lines.TRIES):
            lines = own_lines.OwnLines("marin", 24000)  # each time after a restart
            self.assertIn("Tuân lệnh!", lines.missing())
            self.assertTrue(lines.asks("Tuân lệnh!"))
        self.assertEqual(own_lines.OwnLines("marin", 24000).missing(), ["Ok, có liền nha!", "Được luôn!"])
        self.assertTrue(own_lines.OwnLines("marin", 24000).wants("Tuân lệnh!"))  # said for somebody it may still be kept
        self.assertEqual(own_lines.OwnLines("cedar", 24000).missing(), list(LINES))


class FillTest(StoreCase, unittest.IsolatedAsyncioTestCase):
    async def fill(self, make, quiet=lambda: True, **limits):
        self.store()
        for name, value in {"FILL_QUIET_S": 0, **limits}.items():
            self.enterContext(patch.object(own_lines, name, value))
        self.asked = []

        async def ask(text):
            self.asked.append(text)
            await make(text)
        self.lines_ = own_lines.OwnLines("marin", 24000)
        await asyncio.wait_for(own_lines.fill(self.lines_, ask, quiet), 10)

    async def keep(self, text):
        self.lines_.put(text, SOUND)

    async def test_each_one_once_and_then_never_again(self):
        await self.fill(self.keep)
        self.assertEqual(self.asked, list(LINES))
        await own_lines.fill(own_lines.OwnLines("marin", 24000), self.fail, lambda: True)

    async def test_a_restart_in_the_middle_pays_nothing_twice(self):
        async def dies(text):
            if text == "Tuân lệnh!":
                raise asyncio.CancelledError
            self.lines_.put(text, SOUND)
        with self.assertRaises(asyncio.CancelledError):
            await self.fill(dies)
        again = own_lines.OwnLines("marin", 24000)
        self.assertEqual((self.asked, again.missing()), (["Ok, có liền nha!", "Tuân lệnh!"], ["Tuân lệnh!", "Được luôn!"]))
        self.assertEqual(again._asked("Tuân lệnh!"), 1)

    async def test_the_end_of_the_money_is_asked_once(self):
        async def refused(text):
            raise own_lines.Refused("insufficient_quota")
        await self.fill(refused)
        self.assertEqual((len(self.asked), self.lines_._asked(LINES[0])), (1, 0))

    async def test_no_connection_costs_no_try(self):
        async def away(text):
            raise own_lines.Unpaid("no connection")
        await self.fill(away, FILL_FAILURES=2)
        self.assertEqual((len(self.asked), self.lines_._asked(LINES[0])), (2, 0))

    async def test_a_limit_whatever_happens(self):
        await self.fill(lambda text: asyncio.sleep(0), FILL_MOST=2)
        self.assertEqual(self.asked, list(LINES[:2]))


class ReadyReaderTest(StoreCase, _ReaderCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store()
        self.enterContext(patch.object(test_voice_reader, "PACKET", b"\x00\x10" * 2400))  # as loud as speech
        self.reader_ = self.reader()

    async def say(self, ear, text):
        count = len(ear.of(TTSStoppedFrame))
        await self.reply(text)
        await ear.until(lambda: len(ear.of(TTSStoppedFrame)) > count)

    async def test_the_second_time_nobody_is_asked(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader_), rate=16000)
        for text in ("Tuân lệnh!", "Tuân lệnh!", "Mình thấy cái ghế rồi.", "Mình thấy cái ghế rồi."):
            await self.say(ear, text)
        self.assertEqual(self.openai.asked, ["Tuân lệnh!", "Mình thấy cái ghế rồi.", "Mình thấy cái ghế rồi."])
        self.assertEqual(ear.words, "Tuân lệnh! Tuân lệnh! Mình thấy cái ghế rồi. Mình thấy cái ghế rồi.")
        self.assertEqual((4, 4), (len(ear.of(TTSStartedFrame)), len(ear.of(TTSStoppedFrame))))
        self.assertEqual({16000}, {frame.sample_rate for frame in ear.of(TTSAudioRawFrame)})
        self.assertEqual(self.errors, [])

    async def test_a_sentence_that_was_read_wrong_or_cut_is_not_kept(self):
        self.openai.wrong = True
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader_))
        await self.say(ear, "Tuân lệnh!")
        self.openai.wrong, self.openai.slow = False, .15
        await self.reply("Ok, có liền nha!")
        await ear.until(lambda: ear.packets >= 3)
        await self.worker.queue_frame(InterruptionFrame())
        await ear.until(lambda: self.openai.cancels)
        await asyncio.sleep(.2)
        self.assertEqual(self.reader_.lines.missing(), list(LINES))

    async def test_an_interruption_ends_a_ready_sentence(self):
        self.reader_.lines.put("Tuân lệnh!", SOUND)
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader_))
        await self.say(ear, "Tuân lệnh!")
        await self.worker.queue_frame(InterruptionFrame())
        await self.say(ear, "Tuân lệnh!")
        self.assertEqual(self.openai.asked, [])

    async def test_elevenlabs_never_plays_the_sound_of_the_reader(self):
        tts = await self.eleven("ok")
        tts.reader.lines.put("Tuân lệnh!", SOUND)
        ear = await self.run_pipeline(tts)
        await self.reply("Tuân lệnh!")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(self.labs.texts, ["Tuân lệnh!"])

    async def test_missing_sentences_are_read_while_nobody_speaks(self):
        self.enterContext(patch.object(own_lines, "FILL_QUIET_S", .1))
        busy = True
        self.reader_.idle = lambda: not busy
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader_))
        await asyncio.sleep(.8)
        busy = False
        await asyncio.sleep(1.3)
        self.assertEqual(self.openai.asked, [])  # this voice has not spoken yet, so nobody uses the robot
        busy = True
        await self.say(ear, "Chào bạn.")
        await asyncio.sleep(1.2)
        self.assertEqual(self.openai.asked, ["Chào bạn."])
        busy, heard = False, ear.packets
        await ear.until(lambda: not self.reader_.lines.missing(), 8)
        await asyncio.sleep(1.2)
        self.assertEqual(self.openai.asked, ["Chào bạn.", *LINES])  # each one once
        self.assertEqual(ear.packets, heard)  # nobody hears them now
        await self.say(ear, "Được luôn!")
        self.assertEqual(len(self.openai.asked), 4)

    async def test_there_is_a_limit_and_an_end_after_failures(self):
        self.enterContext(patch.object(own_lines, "FILL_QUIET_S", 0))
        self.reader_.idle = lambda: True
        self.reader_._host = types.SimpleNamespace()
        for change, error, asked in ((("FILL_MOST", 1), None, 1), (("FILL_FAILURES", 2), {"code": "server_error"}, 2),
                                     (("FILL_FAILURES", 2), {"code": "insufficient_quota"}, 1)):
            with patch.object(own_lines, *change):
                self.openai.asked, self.openai.wrong, self.openai.error = [], True, error  # nothing of it can be kept
                self.reader_._read_at = 0.
                await asyncio.wait_for(self.reader_._fill(), 10)
                self.assertEqual(len(self.openai.asked), asked)

    async def test_a_new_connection_after_a_long_silence(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.reader_))
        await self.say(ear, "Chào bạn.")
        await self.reader_.refresh()
        self.assertEqual(len(self.openai.keys), 1)
        self.reader_._opened_at = self.reader_._read_at = -1000.
        await self.reader_.refresh()
        self.assertEqual((len(self.openai.keys), len(self.openai.asked)), (2, 1))  # and no paid request
        await self.say(ear, "Mình đây.")
        self.assertEqual((len(self.openai.keys), len(self.openai.asked)), (2, 2))
        self.assertEqual(self.errors, [])


class ElevenSetTest(StoreCase, _ReaderCase):
    """The second set, in the voice of ElevenLabs, over a local HTTP server."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store()
        self.enterContext(patch.object(own_lines, "FILL_QUIET_S", 0))
        self.paid, self.status = [], 200

        async def speech(request):
            self.paid.append((await request.json())["text"])
            return web.Response(status=self.status, body=SOUND if self.status == 200 else b'{"detail":{"status":"payment_required"}}')
        app = web.Application()
        app.router.add_post("/v1/text-to-speech/v", speech)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.http = "ws://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]
        self.tts = await self.eleven("ok")
        self.tts.reader.idle = lambda: True
        self.ear_ = await self.run_pipeline(self.tts)
        await self.ear_.until(lambda: self.labs.connections)
        self.tts._url = self.http  # the socket is open already: only the sentences for the store go there

    async def say(self, *texts):
        count = len(self.ear_.of(TTSStoppedFrame))
        await self.reply(*texts)
        await self.ear_.until(lambda: len(self.ear_.of(TTSStoppedFrame)) > count)

    async def test_made_once_and_only_after_this_voice_has_spoken(self):
        await asyncio.sleep(1.2)
        self.assertEqual(self.paid, [])
        await self.say("Chào bạn.")
        await self.ear_.until(lambda: not self.tts.lines.missing(), 8)
        self.assertEqual(self.paid, list(LINES))
        self.assertEqual(self.openai.asked, [])  # none of it by the other voice
        await self.say("Tuân lệnh!")
        self.assertEqual(self.labs.texts, ["Chào bạn."])
        self.assertEqual(self.errors, [])

    async def test_an_empty_account_is_asked_once(self):
        self.status = 402
        await self.say("Chào bạn.")
        await self.ear_.until(lambda: self.paid, 5)
        await asyncio.sleep(1.3)
        self.assertEqual(self.paid, ["Ok, có liền nha!"])

    async def test_a_ready_sentence_and_a_new_one_in_one_reply(self):
        self.enterContext(patch.dict(os.environ, HB_PREPARE_LINES="none"))
        await self.say("Chào bạn.")
        self.tts.lines.put("Tuân lệnh!", SOUND)
        await self.say("Tuân lệnh! ", "Mình thấy cái ghế rồi.")
        self.assertEqual(self.labs.texts, ["Chào bạn.", "Mình thấy cái ghế rồi."])
        self.assertEqual(self.ear_.words, "Chào bạn. Tuân lệnh! Mình thấy cái ghế rồi.")
        self.assertEqual((2, 2), (len(self.ear_.of(TTSStartedFrame)), len(self.ear_.of(TTSStoppedFrame))))
        self.assertEqual((self.errors, list(self.tts._hb_stored)), ([], []))

    async def test_elevenlabs_hears_nothing_of_a_ready_sentence(self):
        """Its answer to a context that it does not know is an error."""
        await self.say("Chào bạn.")
        self.tts.lines.put("Tuân lệnh!", SOUND)
        sent, send = [], self.tts._websocket.send
        self.tts._websocket.send = lambda message: (sent.append(json.loads(message)), send(message))[1]
        await self.say("Tuân lệnh!")
        await self.worker.queue_frame(InterruptionFrame())
        await asyncio.sleep(.2)
        stored = set(self.tts._hb_stored)
        self.assertEqual(len(stored), 1)
        self.assertFalse([event for event in sent if event.get("context_id") in stored])


class Local:
    """KB002 without its models."""
    wiped, named, call = False, None, None

    def __init__(self, reply=None):
        self.reply, self.asked, self.undone = reply, [], 0

    def ready(self):
        pass

    def order(self, text):
        return clear_order(text)

    gesture = staticmethod(LocalTalk.gesture)

    async def answer(self, text, over):
        self.asked.append(text)
        return (None, "action") if clear_order(text) else (self.reply, "rule")

    def note(self, *_):
        pass

    def heard(self, *_):
        pass

    def undo(self):
        self.undone += 1


class EarlyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self, reply=None):
        self.said, self.lines = [], ["Ok, có liền nha!"]
        self.server = Server()
        self.server.say = lambda text: asyncio.sleep(0, self.said.append(text))
        self.wire = TurnWire(self.server)
        self.wire.on, self.wire.local = True, Local(reply)

        async def order_line(tool):
            return self.lines[0] if self.lines else None
        self.wire.order_line = order_line

    async def hear(self, text, **state):
        self.turn = self.wire.current = Turn(text=text, **state)
        self.wire.confirm(self.turn)
        await asyncio.sleep(.02)

    async def test_as_soon_as_the_order_is_known_and_only_once(self):
        await self.hear("tìm cái ghế đi")
        self.assertEqual(self.said, ["Ok, có liền nha!"])
        self.wire._words_known(self.turn)
        await asyncio.sleep(.02)
        self.assertEqual(len(self.said), 1)
        self.wire._asks.append(_Ask(self.turn, "x", ran={"call"}))
        self.assertTrue(self.wire.order_confirmed("call"))

    async def test_not_for_anything_else(self):
        for text in ("à thôi đừng", "tìm cái ghế, à thôi đừng", "thu tay lại đi", "dừng lại", "hôm nay trời đẹp không", ""):
            await self.hear(text)
            self.assertEqual(self.said, [], text)

    async def test_not_when_it_would_be_wrong(self):
        for name, value in (("hearing", True), ("speaking", lambda: True), ("_running", {"c": 0.}), ("may_confirm", lambda: False)):
            await self.asyncSetUp()
            setattr(self.wire, name, value)
            await self.hear("tìm cái ghế đi")
            self.assertEqual(self.said, [], name)
        for state in ("refused", "stopped", "lowered"):
            await self.asyncSetUp()
            await self.hear("tìm cái ghế đi", **{state: True})
            self.assertEqual(self.said, [], state)
        await self.asyncSetUp()
        self.lines = []  # the service would refuse it at once
        await self.hear("tìm cái ghế đi")
        self.assertEqual(self.said, [])

    async def test_an_answer_is_still_owed(self):
        """The confirmation is no answer: when the server failed, the question is asked again, and a sound that was nobody asks the
        order again instead of only saying the rest of the sentence."""
        await self.hear("tìm cái ghế đi")
        self.assertFalse(self.wire.has_answer(self.turn))
        aside = self.wire._asks[-1]
        self.assertFalse(await self.wire.restore(aside))
        await self.wire.ask(self.turn, commit=False)
        self.assertEqual(self.wire._own.response.tool_choice["name"], "find_and_point")

    async def test_after_the_button(self):
        self.wire.on, held = False, True
        self.wire.pressing = lambda: held
        turn = self.wire._pressed = Turn(confirmed=True, final=True, text="tìm cái ghế đi")
        self.wire._words_known(turn)
        await asyncio.sleep(.02)
        self.assertEqual(self.said, [])
        held = False
        self.wire._words_known(turn)
        await asyncio.sleep(.02)
        self.assertEqual(self.said, ["Ok, có liền nha!"])
        self.assertTrue(self.wire.order_confirmed("any call after this press"))

    async def late(self, reply, ran=("perform_gesture",), voiced=""):
        await self.asyncSetUp(reply)
        self.turn = self.wire.current = Turn(confirmed=True, late=True, acted=bool(ran), over=asyncio.Event())
        ask = _Ask(self.turn, "a", response_id="r", done=True, whole=True, ran={"c"} if ran else set(), names={"c": name for name in ran},
                   text=voiced, voiced=bool(voiced))
        self.wire._asks = [ask]
        self.turn.text = "alo bạn nghe rõ không"
        self.wire._words_known(self.turn)
        await asyncio.sleep(.02)
        return "".join(json.loads(m).get("delta", "") for m, _ in self.wire._ready._queue)

    async def test_words_that_come_late_still_get_an_answer(self):
        """2026-12-23 23:36:44: after 4.3 s, when the server had only waved."""
        from pipecat.services.openai.realtime.events import ResponseCreateEvent
        self.assertEqual(await self.late("Mình nghe rõ nè!"), "Mình nghe rõ nè!")
        self.assertFalse(self.wire.admit(ResponseCreateEvent()))  # the result of the wave needs no second sentence
        self.assertTrue(self.wire.admit(ResponseCreateEvent()))
        self.assertEqual(await self.late("Mình nghe rõ nè!", ran=()), "Mình nghe rõ nè!")
        self.assertEqual(await self.late(None), "")
        self.assertEqual(await self.late("Mình nghe rõ nè!", voiced="Chào cả nhà nha!"), "")
        self.assertEqual(await self.late("Mình nghe rõ nè!", ran=("find_and_point",)), "")

    async def test_the_wake_up_is_seen_by_nobody(self):
        sent, seen = [], []
        self.server.send_raw = lambda event: asyncio.sleep(0, sent.append(event))
        await self.wire.warm()
        self.assertEqual((sent[0]["response"]["conversation"], sent[0]["response"]["tools"], sent[0]["response"]["max_output_tokens"]),
                         ("none", [], 16))
        mark = {"hb_voice_request": WARM}

        async def socket():
            for event in ({"type": "response.created", "response": {"id": "w", "metadata": mark}},
                          {"type": "response.output_text.delta", "response_id": "w", "delta": "ok"},
                          {"type": "response.created", "response": {"id": "other"}},
                          {"type": "response.done", "response": {"id": "w", "status": "incomplete", "metadata": mark}},
                          {"type": "error", "error": {"event_id": WARM, "code": "conversation_already_has_active_response"}},
                          {"type": "session.updated"}):
                yield json.dumps(event)
        passed = [json.loads(message) async for message in self.wire.messages(socket(), lambda m: seen.append(json.loads(m)["type"]))]
        self.assertEqual([event["type"] for event in passed], ["session.updated"])  # one that nobody asked for is not passed on either
        self.assertEqual(seen, ["response.created", "session.updated"])
        self.assertEqual(self.wire._warm, set())


class NoGapTest(_ReaderCase):
    """The answer that follows a sentence about thinking. The speaker has not finished that sentence in any of these."""

    async def sounds(self, tts, *, follows):
        ear = await self.run_pipeline(tts)
        push = ear.push_frame

        async def still_playing(frame, *rest):
            if not isinstance(frame, BotStoppedSpeakingFrame):
                await push(frame, *rest)
        ear.push_frame = still_playing
        end = LLMFullResponseEndFrame()
        end.metadata[ANSWER_FOLLOWS] = follows
        await self.worker.queue_frames([LLMFullResponseStartFrame(), LLMTextFrame("Để mình nghĩ nha."), end])
        await self.reply("Có hai con mèo.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        await asyncio.sleep(.6)
        return ear

    async def right_behind(self, tts, asked):
        ear = await self.sounds(tts, follows=True)
        self.assertEqual(asked(), ["Để mình nghĩ nha.", "Có hai con mèo."])
        order = [frame.context_id for frame in ear.frames if isinstance(frame, (TTSStartedFrame, TTSAudioRawFrame, TTSStoppedFrame))]
        self.assertEqual([len(set(order)), sum(a != b for a, b in zip(order, order[1:]))], [2, 1])  # not one into the other
        self.assertEqual(" ".join(ear.words.split()), "Để mình nghĩ nha. Có hai con mèo.")
        self.assertEqual((len(ear.of(LLMFullResponseEndFrame)), self.errors), (2, []))

    async def test_the_reader_reads_it_right_behind(self):
        await self.right_behind(OpenAIReaderTTSService(self.reader()), lambda: self.openai.asked)

    async def test_elevenlabs_reads_it_right_behind(self):
        await self.right_behind(await self.eleven("ok"), lambda: self.labs.texts)

    async def test_any_other_sentence_is_waited_for_as_before(self):
        await self.sounds(OpenAIReaderTTSService(self.reader()), follows=False)
        self.assertEqual(self.openai.asked, ["Để mình nghĩ nha."])


class RegisterTest(unittest.TestCase):
    def test_the_notices_about_the_microphone_stay_in_the_list(self):
        self.assertLessEqual({*sayings.DEAF.values(), *sayings.STOPPING, *sayings.LOWERING}, set(own_lines.LINES))


class DeafNoticeTest(unittest.IsolatedAsyncioTestCase):
    async def test_it_is_said_only_while_nobody_speaks_and_nothing_runs(self):
        for change, idle, said in (({}, True, True), ({}, None, True), ({}, False, False), ({"speaker_allowed": False}, True, False),
                                   ({"voice_speaking": True}, True, False), ({"ptt": True}, True, False)):
            heard = []
            gate = types.SimpleNamespace(snapshot=types.SimpleNamespace(
                **{"speaker_allowed": True, "voice_speaking": False, "ptt": False, **change}))
            turns = None if idle is None else types.SimpleNamespace(wire=types.SimpleNamespace(idle=lambda: idle))
            llm = types.SimpleNamespace(say=lambda text: asyncio.sleep(0, heard.append(text)))
            for kind, line in sayings.DEAF.items():
                self.assertEqual(await say_deaf(kind, llm, gate, turns), said)
                self.assertEqual(heard[-1:], [line] if said else [])


class WakeUpTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_after_a_long_silence_and_once(self):
        done = []
        service = types.SimpleNamespace(
            _waking=None, reader=types.SimpleNamespace(refresh=lambda: asyncio.sleep(0, done.append("reader"))),
            _turns=types.SimpleNamespace(wire=types.SimpleNamespace(
                used_at=0., warm=lambda: asyncio.sleep(0, done.append("server")), local=types.SimpleNamespace(ready=lambda: done.append("kb002")))))
        wake = lambda: ServerTurnRealtimeLLMService.wake_up(service)  # noqa: E731
        with patch("hb_voice.app.time.monotonic", return_value=100.):
            wake()
        self.assertEqual(done, [])
        with patch("hb_voice.app.time.monotonic", return_value=1000.):
            wake()
            wake()
            await service._waking
            wake()
        self.assertEqual(sorted(done), ["kb002", "reader", "server"])



class HonorificAddressTest(StoreCase, unittest.TestCase):
    def test_sayings_address_pairs_and_compound_guards(self):
        self.assertEqual(
            sayings.address("Để mình coi đường trước nha!", "mình", "bạn"),
            "Để mình coi đường trước nha!",
        )
        self.assertEqual(
            sayings.address("Để mình coi đường trước nha!", "em", "anh"),
            "Để em coi đường trước nha!",
        )
        self.assertEqual(
            sayings.address("Rõ rồi bạn ơi! Mình đi liền nha.", "em", "chị"),
            "Rõ rồi chị ơi! Em đi liền nha.",
        )
        self.assertEqual(
            sayings.address("Bạn đợi mình một chút nhé.", "con", "chú"),
            "Chú đợi con một chút nhé.",
        )
        self.assertEqual(
            sayings.address("Ừ, để mình xem!", "em", "anh"),
            "Dạ, để em xem!",
        )
        self.assertEqual(
            sayings.address("Ừ, chờ mình chút nha!", "con", "chú"),
            "Dạ, chờ con chút nha!",
        )
        # Protected compound words must not be rewritten
        self.assertEqual(
            sayings.address("bạn bè và bạn thân, bạn nhỏ", "em", "anh"),
            "bạn bè và bạn thân, bạn nhỏ",
        )
        self.assertEqual(
            sayings.address("Mình tự mình làm một mình cùng chúng mình, còn mình đi trước.", "em", "anh"),
            "Em tự mình làm một mình cùng chúng mình, còn em đi trước.",
        )

    def test_waiting_and_own_lines_recognize_addressed_variants(self):
        thought = next(line for group in sayings.THINKING.values() for line in group if "mình" in line or "bạn" in line)
        addressed = sayings.address(thought, "em", "anh")
        self.assertNotEqual(addressed, thought)
        self.assertTrue(waiting.is_thought(addressed))
        self.assertTrue(waiting.is_thought(" ".join(addressed.split()[:2])))
        self.assertTrue(own_lines.begins("Để em"))

    def test_own_lines_lazily_caches_addressed_variants_without_inflating_missing(self):
        self.store()
        base = ("Để mình coi đường trước nha!", "Ok, có liền nha!")
        with patch.object(own_lines, "LINES", base):
            store = own_lines.OwnLines("marin", 24000)
            self.assertEqual(store.missing(), list(base))
            variant = "Để em coi đường trước nha!"
            self.assertTrue(store.wants(variant))
            self.assertTrue(store.put(variant, SOUND))
            self.assertIsNotNone(store.get(variant))
            self.assertIsNotNone(own_lines.OwnLines("marin", 24000).get(variant))
            self.assertFalse(store.put("Mẹ em tên là Hoa.", SOUND))

    def test_turn_wire_address_and_address_result(self):
        wire = TurnWire(types.SimpleNamespace(can_stop=lambda: False))
        wire.local = types.SimpleNamespace(current_person=lambda: ("anh Khánh", "anh", "em"))
        self.assertEqual(wire._address("Rõ rồi bạn ơi, để mình coi!"), "Rõ rồi anh ơi, để em coi!")
        raw = json.dumps({"status": "ok", "answer": "Bạn đợi mình chút nhé.", "correction": "Ừ, để mình xem!"}, ensure_ascii=False)
        out = json.loads(wire._address_result(raw))
        self.assertEqual(out["answer"], "Anh đợi em chút nhé.")
        self.assertEqual(out["correction"], "Dạ, để em xem!")
        wire.local = types.SimpleNamespace(current_person=lambda: (None, "chị", "em"))
        out_chi = wire._address_result({"status": "ok", "answer": "Mình thấy rồi bạn ơi.", "note": "mình"})
        self.assertEqual(out_chi["answer"], "Em thấy rồi chị ơi.")
        self.assertEqual(out_chi["note"], "mình")

    def test_aside_applies_dialect_before_honorific(self):
        spoken = []
        service = types.SimpleNamespace(
            can_stop=lambda: False,
            say=lambda text, **kw: asyncio.sleep(0, spoken.append(text)),
        )
        wire = TurnWire(service)
        wire.on = True
        wire.current = Turn(confirmed=True, final=True)
        wire.local = types.SimpleNamespace(current_person=lambda: ("anh Khánh", "anh", "em"))
        with patch("hb_voice.turn_wire.lines.out", return_value="Cho mình nhẩm tí nghe bạn.") as mock_out:
            ok = asyncio.run(wire.aside("Để mình tính cẩn thận nhé.", order=wire.current))
        self.assertTrue(ok)
        mock_out.assert_called_once_with("Để mình tính cẩn thận nhé.")
        self.assertEqual(spoken, ["Cho em nhẩm tí nghe anh."])

    def test_read_here_notes_utterance_only_for_real_turn(self):
        noted = []
        wire = TurnWire(types.SimpleNamespace(can_stop=lambda: False))
        wire.local = types.SimpleNamespace(note_utterance=noted.append)
        wire.ears = types.SimpleNamespace(
            read=lambda audio, active, done: done("Em tìm giúp anh cái ghế", 12.0),
            compare=lambda a, b: "same",
        )
        wire._begin_ahead = lambda turn: None
        wire._stop_from_here = lambda turn: False
        wire._later = lambda delay, fn: None

        wire._read_here(Turn(listen_in=False))
        self.assertEqual(noted, ["Em tìm giúp anh cái ghế"])
        wire._read_here(Turn(listen_in=True))
        self.assertEqual(noted, ["Em tìm giúp anh cái ghế"])

del _ReaderCase
if __name__ == "__main__":
    unittest.main()
