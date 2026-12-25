"""The voice that is made on the robot (truc_ly, be_trai): one voice for everything, pieces without gaps, and marin when it fails.

A made-up process speaks in most tests; the tests with the real models run only where voice/models/nano-vi is.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "integration/tests")]

import numpy as np  # noqa: E402
from pipecat.frames.frames import TTSAudioRawFrame, InterruptionFrame, TTSStoppedFrame  # noqa: E402

from hb_voice import line_switch, lines, own_lines, sayings, settings  # noqa: E402
from hb_voice.app import _create_external_tts  # noqa: E402
from hb_voice.config import VoiceConfig  # noqa: E402
from hb_voice.nano_reader import LONGEST, SHORTEST, NanoReader, cut  # noqa: E402
from hb_voice.nano_voice import FOLDER, PAUSE_S, RATE, READING, STARTS, SUMS, NanoFailed, NanoProcess, Reading, levelled, trimmed  # noqa: E402
from hb_voice.openai_reader import OpenAIReader, OpenAIReaderTTSService  # noqa: E402
from test_voice_reader import KEY  # noqa: E402
from test_voice_reader import ReaderCase as _ReaderCase  # noqa: E402

LONG = ("Mình không thể đưa ra con số chính xác, nhưng một con voi châu Phi lớn nhất có thể nặng tới 6 tấn, "
        "còn một con voi châu Á thì nhẹ hơn một chút, khoảng 4 đến 5 tấn thôi nha bạn.")


def tone(seconds):
    return (np.sin(np.arange(int(seconds * RATE)) / 10) * 8000).astype("<i2").tobytes()


class MadeUp:
    """In place of NanoProcess: 0.1 s of sound for each word."""

    def __init__(self, *, pace=.05, work=.01, fails=None, unready=None):
        self.device, self.pace, self.loaded_s, self.work, self.fails, self.unready = "CPU", pace, .1, work, fails, unready
        self.asked, self.stops, self.closed, self.halt = [], 0, 0, asyncio.Event()

    def start(self): ...

    async def ready(self):
        if self.unready:
            raise NanoFailed(self.unready)

    async def make(self, text, voice, steps=8):
        await self.ready()
        self.asked.append((voice, text))
        if self.fails is not None and len(self.asked) > self.fails:
            raise NanoFailed("no answer for 8 s")
        self.halt.clear()
        try:
            await asyncio.wait_for(self.halt.wait(), min(self.work, .05) if self.work < 9 else self.work)
            return None, self.work
        except TimeoutError:
            return tone(.1 * len(text.split())), self.work

    def stop(self):
        self.stops += 1
        self.halt.set()

    def close(self):
        self.closed += 1


class CutTest(unittest.TestCase):
    def test_a_short_text_stays_whole_and_nothing_is_lost(self):
        self.assertEqual(cut("Tuân lệnh!", 5), ("Tuân lệnh!", ""))
        for most in (1, 25, 60, 200):
            rest, pieces = LONG, []
            while rest:
                piece, rest = cut(rest, most)
                pieces.append(piece)
                self.assertTrue(SHORTEST <= len(piece) <= LONGEST)
            self.assertEqual(" ".join(pieces), LONG)

    def test_it_ends_where_a_speaker_breathes(self):
        self.assertEqual(cut(LONG, 25)[0], "Mình không thể đưa ra con số chính xác,")
        self.assertEqual(cut("Không, còn 3,5 mét nữa là mình tới chỗ bạn đó.", 10)[1], "")      # neither a lone word nor inside a number
        self.assertLessEqual(len(cut("một " * 100, 500)[0]), LONGEST)


class SoundTest(unittest.TestCase):
    def test_reading(self):
        read = Reading({"xyz": "ích y dét"})
        self.assertEqual(read("36 : 4 và 10:3 lúc 15:30, 6÷2, √16 XYZ"), "36 chia 4 và 10 chia 3 lúc 15:30, 6 chia 2, căn bậc hai của 16 ích y dét")
        for text in (*sayings.PREPARED, "Mình là Hạnh Phúc R1 nha.", "Còn 3,5 mét nữa."):
            Reading()(text)

    def test_the_chosen_takes(self):
        takes = json.loads(READING.read_text(encoding="utf-8"))["lan"]
        self.assertEqual(set(takes), set(settings.LOCAL_VOICES))
        self.assertTrue(all(isinstance(take, int) and take > 0 for chosen in takes.values() for take in chosen.values()))

    def test_ends_and_level(self):
        sound = np.concatenate([np.zeros(RATE), np.sin(np.arange(RATE) / 10) * .9, np.zeros(RATE)]).astype(np.float32)
        out = levelled(trimmed(sound))
        self.assertAlmostEqual(len(out) / RATE, 1.08, delta=.02)
        self.assertAlmostEqual(20 * np.log10(np.sqrt((out[RATE // 4:RATE // 2] ** 2).mean())), -20, delta=.5)
        self.assertEqual(len(trimmed(np.zeros(RATE, np.float32))), 0)

    def test_the_files_are_named_with_their_sums_and_no_graph_that_copies_a_voice(self):
        names = [line.split()[1] for line in SUMS.read_text(encoding="utf-8").splitlines() if "nano-vi/" in line]
        self.assertIn("nano-vi/voices.npz", names)
        self.assertIn("nano-vi/sea_g2p_rs.aarch64.so", names)
        self.assertFalse([name for name in names if "encoder" in name and "text_encoder" not in name or "denoiser" in name])


class SettingTest(unittest.TestCase):
    def load(self, **values):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "giong_noi.conf"
            path.write_text(settings.text(values), encoding="utf-8")
            with patch.dict(os.environ, {"OPENAI_API_KEY": KEY, "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0", "HB_VOICE_SETTINGS": str(path), "ELEVENLABS_API_KEY": "k" * 32,
                                         "ELEVENLABS_VOICE_ID": "v" * 20}):
                config = VoiceConfig.load()
                service = _create_external_tts(config)
                return config, service and service.reader

    def test_one_word_chooses_the_reader(self):
        for values, local, voice, kind in (({}, "truc_ly", "marin", NanoReader), ({"giong_doc": "be_trai", "giong_du_phong": "cedar"}, "be_trai", "cedar", NanoReader),
                                           ({"giong_doc": "marin"}, "", "marin", OpenAIReader), ({"giong_doc": "sage"}, "", "sage", OpenAIReader),
                                           ({"giong_doc": "happybaby"}, "", "marin", OpenAIReader)):
            config, reader = self.load(**values)
            self.assertEqual((config.reader_local, config.reader_voice, type(reader)), (local, voice, kind), values)
        self.assertIsNone(self.load(giong_doc="realtime")[1])
        self.assertFalse(self.load(giong_du_phong="khong")[1]._backup)

    def test_the_sound_of_each_voice_and_set_has_its_own_name(self):
        nghe_an = lines.load("nghe_an", sayings.PREPARED)
        paths = {self.load(giong_doc=voice)[1].store_of(found)[1]._path("Tuân lệnh!")
                 for voice in ("truc_ly", "be_trai", "marin") for found in (None, nghe_an)}
        self.assertEqual(len(paths), 6)
        self.assertEqual(self.load()[1].sound_missing(nghe_an), 0)


class NanoReaderTest(_ReaderCase):
    def local(self, nano, **kwargs):
        self.nano = nano
        return NanoReader(local="truc_ly", nano=nano, api_key=KEY, url=self.openai_url, retry_s=.01, **kwargs)

    def store(self, *sentences):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for change in (patch.object(own_lines, "LINES", sentences), patch.dict(os.environ, STATE_DIRECTORY=folder.name), patch.object(own_lines, "FILL_QUIET_S", 0)):
            change.start()
            self.addCleanup(change.stop)

    async def test_reads_everything_without_openai(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp())))
        await self.reply("Xin chào bạn nhỏ. ", "Mình là robot.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual([text for _, text in self.nano.asked], ["Xin chào bạn nhỏ.", "Mình là robot."])
        self.assertEqual("Xin chào bạn nhỏ. Mình là robot.", ear.words)
        self.assertAlmostEqual(7 + 2.5, ear.packets, places=2)       # with the pause between two sentences
        self.assertEqual(([], [], []), (self.openai.asked, self.openai.keys, self.errors))
        self.assertEqual(1, self.logged("GIỌNG ĐANG DÙNG: truc_ly"))

    async def test_a_slow_computer_gets_small_pieces_and_the_words_once(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(pace=.3))))
        await self.reply(LONG)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertGreater(len(self.nano.asked), 1)
        self.assertEqual(" ".join(text for _, text in self.nano.asked), LONG)
        self.assertEqual(LONG, ear.words)

    async def test_interruption_stops_the_work_at_once(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(work=9.))))
        await self.reply("Câu này không ai nghe được nữa.")
        await ear.until(lambda: self.nano.asked)
        await self.worker.queue_frame(InterruptionFrame())
        await ear.until(lambda: self.nano.stops)
        self.nano.work = .01
        await self.reply("Câu mới.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertAlmostEqual(2, ear.packets, places=2)
        self.assertEqual("Câu mới.", ear.words)

    async def test_the_backup_speaks_from_then_on_and_pays_for_nothing_in_advance(self):
        self.store("Tuân lệnh!", "Được luôn!")
        for nano, reason in ((MadeUp(unready="FileNotFoundError: vector_estimator.onnx"), "vector_estimator"), (MadeUp(fails=0), "no answer for 8 s")):
            self.openai.asked.clear()
            tts = OpenAIReaderTTSService(self.local(nano))
            tts.reader.idle = lambda: True
            if reason.startswith("no answer"):
                tts.reader._fill = lambda: asyncio.sleep(0)
            ear = await self.run_pipeline(tts)
            await self.reply("Xin chào bạn nhỏ. ", "Mình là robot.")
            await ear.until(lambda: ear.of(TTSStoppedFrame))
            await asyncio.sleep(1.2)
            self.assertEqual(["Xin chào bạn nhỏ.", "Mình là robot."], self.openai.asked)
            self.assertEqual("Xin chào bạn nhỏ. Mình là robot.", ear.words)
            self.assertEqual(1, sum("GIỌNG ĐANG DÙNG: marin (dự phòng" in line and "KHÔNG phải truc_ly" in line and reason in line for line in self.lines))
            self.assertIn("openai/", tts.reader.lines._voice)

    async def test_the_nghe_an_set_needs_no_sound_with_the_local_voice(self):
        self.store(*sayings.PREPARED)
        reader = self.local(MadeUp())
        found, why = line_switch.usable("nghe_an", reader.sound_missing)
        self.assertEqual(("nghe_an", ""), (found and found.name, why))
        self.addCleanup(lines.use, None)
        lines.use(found)
        await reader.use_lines()
        reader.idle = lambda: False
        ear = await self.run_pipeline(OpenAIReaderTTSService(reader))
        said = found.lines(sayings.PREPARED)[0]
        self.assertTrue(reader.lines.wants(said))
        await self.reply(said)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual((said, [], []), (" ".join(text for _, text in self.nano.asked), self.openai.asked, self.openai.keys))

    async def test_the_backup_keeps_the_set_and_pays_only_for_what_is_said(self):
        self.store(*sayings.PREPARED)
        found = lines.load("nghe_an", sayings.PREPARED)
        self.addCleanup(lines.use, None)
        lines.use(found)
        reader = self.local(MadeUp(unready="no model"))
        reader.idle = lambda: True
        ear = await self.run_pipeline(OpenAIReaderTTSService(reader))
        await ear.until(lambda: reader.local is None)
        await reader.use_lines()     # as after a change of the set
        await asyncio.sleep(1.2)
        self.assertEqual(([], "nghe_an"), (self.openai.asked, lines.active()))
        await ear.until(lambda: self.logged("không làm sẵn"))
        said = found.lines(sayings.PREPARED)[0]
        await self.reply(said)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        await asyncio.sleep(.7)
        self.assertEqual([said], self.openai.asked)
        refused, why = line_switch.usable("nghe_an", reader.sound_missing)       # marin's own rule, and it asks for nothing
        self.assertTrue(refused is None and "thiếu tiếng" in why)
        self.assertEqual([said], self.openai.asked)

    async def test_a_failure_in_the_middle_loses_and_repeats_nothing(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(pace=.3, fails=1))))
        await self.reply(LONG)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual(self.nano.asked[0][1] + " " + self.openai.asked[0], LONG)

    async def both_fail(self, **openai):
        """The local voice fails behind the first piece of LONG, and then something happens to the voice behind it."""
        vars(self.openai).update(openai)
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(pace=.3, fails=1))))
        await self.reply(LONG)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        begin = self.nano.asked[0][1]
        return ear, begin, LONG.removeprefix(begin).strip()

    async def test_the_rest_is_tried_again_when_the_second_voice_loses_its_connection(self):
        ear, _, rest = await self.both_fail(hang_up_on={1, 2})
        self.assertEqual([rest] * 3, self.openai.asked)
        self.assertEqual((LONG, []), (ear.words, self.errors))
        self.assertAlmostEqual(len(LONG.split()), ear.packets, places=2)     # each word sounds once

    async def test_a_rest_that_is_lost_is_reported_once(self):
        ear, begin, rest = await self.both_fail(hang_up_on={1, 2, 3})
        await ear.until(lambda: self.errors)
        self.assertEqual(([rest] * 3, 1), (self.openai.asked, len(self.errors)))
        self.assertAlmostEqual(len(begin.split()), ear.packets, places=2)
        self.assertEqual(LONG, ear.words)        # Pipecat completes the text of a reply at its end, whatever was heard

    async def test_an_interruption_between_two_pieces_writes_down_what_was_spoken(self):
        class Stuck(MadeUp):
            async def make(self, *what):
                self.work = 9. if self.asked else .01
                return await super().make(*what)
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(Stuck(pace=.3))))
        await self.reply(LONG)
        await ear.until(lambda: len(self.nano.asked) == 2 and ear.of(TTSAudioRawFrame))
        await asyncio.sleep(.1)
        await self.worker.queue_frame(InterruptionFrame())
        await ear.until(lambda: self.nano.stops)
        await asyncio.sleep(.1)
        self.assertEqual(self.nano.asked[0][1], ear.words)

    async def test_a_rest_that_has_begun_is_not_begun_again(self):
        ear, begin, rest = await self.both_fail(breaks_off=3)
        self.assertEqual([rest], self.openai.asked)
        self.assertAlmostEqual(len(begin.split()) + 3, ear.packets, places=2)
        self.assertEqual(1, self.logged("lost the end of a sentence"))

    async def test_without_a_backup_a_slow_computer_goes_on_speaking(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(work=5.), backup=False)))
        texts = ["Một hai.", "Ba bốn.", "Năm sáu.", "Bảy tám.", "Chín mười.", "Hết rồi.", "Thật mà."]
        await self.reply(" ".join(texts))
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual((" ".join(texts), 0, [], []), (ear.words, self.nano.closed, self.errors, self.openai.asked))
        self.assertEqual(2, self.logged("quá chậm"))

    async def test_too_slow_three_times_is_a_failure(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(work=5.))))
        await self.reply("Một hai. ", "Ba bốn. ", "Năm sáu. ", "Bảy tám.")
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        self.assertEqual((3, ["Bảy tám."]), (len(self.nano.asked), self.openai.asked))
        self.assertEqual(1, self.logged("quá chậm"))

    async def test_without_a_backup_nobody_else_speaks(self):
        ear = await self.run_pipeline(OpenAIReaderTTSService(self.local(MadeUp(fails=0), backup=False)))
        await self.reply("Xin chào.")
        await ear.until(lambda: self.errors)
        self.nano.fails = None
        await self.reply("Câu sau.")
        await ear.until(lambda: "Câu sau." in ear.words)
        self.assertEqual([], self.openai.asked)

    async def test_prepared_sentences_are_made_while_idle_and_make_way(self):
        self.store("Tuân lệnh!", "Được luôn!")
        reader = self.local(MadeUp())
        idle = [False]
        reader.idle = lambda: idle[0]
        ear = await self.run_pipeline(OpenAIReaderTTSService(reader))
        await asyncio.sleep(1.2)
        self.assertEqual([], self.nano.asked)
        idle[0], self.nano.work = True, 9.
        await ear.until(lambda: self.nano.asked)
        idle[0], self.nano.work = False, .01
        await self.reply("Xin chào.")
        await ear.until(lambda: self.nano.stops)
        await ear.until(lambda: ear.of(TTSStoppedFrame))
        idle[0] = True
        await ear.until(lambda: not reader.lines.missing())
        self.nano.asked.clear()
        await self.reply("Tuân lệnh!")
        await ear.until(lambda: len(ear.of(TTSStoppedFrame)) == 2)
        self.assertEqual([], self.nano.asked + self.openai.asked)

    async def test_nothing_in_advance_while_a_task_runs(self):
        self.store("Tuân lệnh!")

        async def runs():
            return True
        reader = self.local(MadeUp())
        reader.idle = lambda: True
        with patch.object(own_lines, "busy", runs):
            await self.run_pipeline(OpenAIReaderTTSService(reader))
            await asyncio.sleep(1.6)
            self.assertEqual([], self.nano.asked)


class ProcessTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_folder_that_is_not_as_tested_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            nano = NanoProcess(Path(folder) / "nano-vi")
            with self.assertRaisesRegex(NanoFailed, "FileNotFoundError"):
                await nano.ready()
            nano.close()

    async def test_a_voice_that_fails_again_and_again_is_not_loaded_without_an_end(self):
        with tempfile.TemporaryDirectory() as folder:
            nano = NanoProcess(Path(folder) / "nano-vi")
            self.addCleanup(nano.close)
            for _ in range(STARTS):
                with self.assertRaisesRegex(NanoFailed, "FileNotFoundError"):
                    await nano.make("Xin chào.", "truc_ly")
                nano.close()
            for _ in range(5):
                with self.assertRaisesRegex(NanoFailed, f"failed {STARTS} times"):
                    await nano.make("Xin chào.", "truc_ly")
                self.assertIsNone(nano._process)
            nano._began -= PAUSE_S       # later it is tried once more
            with self.assertRaisesRegex(NanoFailed, "FileNotFoundError"):
                await nano.make("Xin chào.", "truc_ly")

    @unittest.skipUnless((FOLDER / "vector_estimator.onnx").exists(), "the models are not on this computer")
    async def test_the_real_voice(self):
        nano = NanoProcess()
        self.addCleanup(nano.close)
        for voice in settings.LOCAL_VOICES:
            sound, _ = await nano.make("Xin chào, mình là Hạnh Phúc R1 nha.", voice)
            self.assertTrue(1.2 < len(sound) / 2 / RATE < 4)
            self.assertEqual(sound, (await nano.make("Xin chào, mình là Hạnh Phúc R1 nha.", voice))[0])
        self.assertEqual(nano._starts, 0)        # it has spoken: a later crash is the first one again
        self.assertEqual((await nano.make("🙂", "truc_ly"))[0], b"")
        long = asyncio.ensure_future(nano.make("một hai ba bốn " * 9, "truc_ly"))
        await asyncio.sleep(.03)
        nano.stop()
        self.assertIsNone((await long)[0])
        given_up = asyncio.ensure_future(nano.make("một hai ba bốn " * 9, "truc_ly"))     # nobody waits for this one
        await asyncio.sleep(.03)
        given_up.cancel()
        self.assertGreater(len((await nano.make("Câu mới đây nha bạn.", "truc_ly"))[0]), RATE)
        nano._process.kill()
        began = time.monotonic()
        with self.assertRaisesRegex(NanoFailed, "ended"):
            await nano.make("Xin chào.", "truc_ly")
        self.assertLess(time.monotonic() - began, 2)


if __name__ == "__main__":
    unittest.main()
