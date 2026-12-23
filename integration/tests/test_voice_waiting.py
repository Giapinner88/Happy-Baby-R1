"""Prepared tales, and the sentences while the robot looks for something."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
from hb_voice import local_talk, tales, turn_wire  # noqa: E402
from r1_assistant import voice  # noqa: E402


def ask(talk, text):
    async def run():
        over = asyncio.Event()
        over.set()
        return await talk.answer(text, over)
    return asyncio.run(run())


class TalesTest(unittest.TestCase):
    def test_all_are_told_before_one_comes_again(self):
        box = tales.Tales()
        for question, kind in (("Kể một câu chuyện cười đi", "jokes"), ("Kể cho bé nghe một câu chuyện ngắn đi.", "stories")):
            told = [box.pick(question) for _ in box._all[kind]]
            self.assertEqual(len({text for text in box._all[kind] if any(t.endswith(text) for t in told)}), len(told))

    def test_what_is_a_request(self):
        box = tales.Tales()
        for text in ("Kể chuyện cho con nghe với", "Bạn kể chuyện cho mình nghe được không?", "Robot ơi đọc truyện cổ tích đi",
                     "Chọc mình cười đi", "Kể chuyện về khủng long đi", "Kể nữa đi", "Thêm một chuyện nữa đi"):
            self.assertTrue(box.pick(text), text)
        for text in ("Kể chuyện về tàu vũ trụ đi", "Bạn có biết kể chuyện không?", "Ở đây có giờ kể chuyện không?", "Đừng kể chuyện nữa",
                     "Hôm nay mình có chuyện buồn", "Có chuyện gì thế?", "Kể nữa đi"):
            self.assertIsNone(box.pick(text), text)

    def test_the_topic_is_kept(self):
        self.assertIn("khủng long", tales.Tales().pick("Kể chuyện khủng long đi"))

    def test_kb002_tells_them_without_a_model(self):
        talk = local_talk.LocalTalk()
        first, why = ask(talk, "Kể một câu chuyện cười đi.")
        self.assertEqual(why, "story")
        second, _ = ask(talk, "Kể thêm câu nữa đi")
        self.assertTrue(first and second and first != second)


class WaitingTest(unittest.TestCase):
    def run_task(self, action, seconds, end=None):
        said, results = [], []

        async def aside(text):
            said.append(text)

        async def result(value):
            results.append(value)
        params = types.SimpleNamespace(arguments={"query": "cái ghế đỏ"}, tool_call_id="c", llm=types.SimpleNamespace(aside=aside),
                                       result_callback=result)
        clock = {"left": seconds}

        def call(path, payload):
            import time
            if path == "/tasks":
                return end or {"status": "accepted", "task_id": "t"}
            time.sleep(.05)
            clock["left"] -= .05
            done = clock["left"] <= 0
            return {"task_id": "t", "active": not done, "status": "done" if done else "running", "result": {"status": "found", "answer": "Đây nè."}}
        with patch.object(voice, "call", call), patch.object(voice, "WAITING_AT_S", (.05, .3, .6)):
            asyncio.run(voice.invoke(params, action))
        return said, results

    def test_a_long_search_is_not_silent(self):
        for action in voice.WAITING:
            said, results = self.run_task(action, .8)
            self.assertEqual(len(said), 3)
            self.assertIn("cái ghế đỏ", said[0])
            self.assertEqual(len(set(said)), 3)
            self.assertEqual(results[0]["answer"], "Đây nè.")

    def test_nothing_follows_the_result(self):
        self.assertEqual(len(self.run_task("find_and_point", .15)[0]), 1)

    def test_a_refused_task_is_not_announced(self):
        self.assertEqual(self.run_task("find_and_point", 1, end={"status": "busy", "answer": "Đợi mình xíu."})[0], [])

    def test_no_line_claims_a_result(self):
        for groups in voice.WAITING.values():
            for line in (l for group in groups for l in group):
                self.assertNotRegex(line, r"thấy rồi|đã thấy|tới nơi|đang đi")


class AsideTest(unittest.TestCase):
    def wire(self):
        said = []

        async def say(text):
            said.append(text)
        wire = turn_wire.TurnWire(types.SimpleNamespace(say=say))
        turn = turn_wire.Turn(confirmed=True, final=True)
        wire.current, wire._running = turn, {"call": 0.0}
        wire._asks = [turn_wire._Ask(turn, "a", done=True, text="Câu trước đó.", voiced=True)]
        return wire, said

    def test_a_person_who_cuts_in_cuts_this_sentence(self):
        wire, said = self.wire()
        self.assertTrue(asyncio.run(wire.aside("Để mình tìm nhé.")))
        self.assertEqual(said, ["Để mình tìm nhé."])
        self.assertEqual(wire.saying("Để mình").text, "Để mình tìm nhé.")
        self.assertEqual(wire.saying("").text, "Để mình tìm nhé.")

    def test_it_stays_silent_when_somebody_speaks(self):
        for change in ({"hearing": True}, {"checking": turn_wire.Turn()}, {"current": turn_wire.Turn()}, {"_running": {}}):
            wire, said = self.wire()
            for name, value in change.items():
                setattr(wire, name, value)
            self.assertFalse(asyncio.run(wire.aside("Để mình tìm nhé.")))
            self.assertEqual(said, [])


if __name__ == "__main__":
    unittest.main()
