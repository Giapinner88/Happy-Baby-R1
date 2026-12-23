"""KB002 answers what rules settle and hands everything else over without asking a model."""
import asyncio
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "voice"))
from hb_voice import local_talk  # noqa: E402


def ask(talk, text):
    async def run():
        over = asyncio.Event()
        over.set()
        return await talk.answer(text, over)
    return asyncio.run(run())


class LocalTalkTest(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"HB_DIALOGUE": "kb002", "HB_QWEN_URL": "http://127.0.0.1:9/never"}), \
                patch.object(local_talk, "qwen", side_effect=AssertionError("Qwen is off by default")):
            os.environ.pop("HB_KB002_QWEN", None)
            self.talks = [local_talk.from_env() for _ in range(12)]

    def test_rules_answer(self):
        for text, why in (("Xin chào bạn", "chat"), ("Ba cộng năm bằng mấy?", "sum"), ("Con bị lạc mẹ rồi", "lost_person"),
                          ("Bạn tên là gì?", "identity")):
            said, reason = ask(self.talks.pop(), text)
            self.assertTrue(said, text)
            self.assertEqual(reason, why)

    def test_small_talk_goes_on_at_once(self):
        for text in ("Hôm nay bạn có vui không?", "Bạn thích màu gì nhất?", "Mình hơi buồn một chút", "Hôm nay mình được điểm mười đấy"):
            talk, began = self.talks.pop(), time.monotonic()
            said, reason = ask(talk, text)
            self.assertIsNone(said, text)
            self.assertEqual(reason, "needs a model")
            self.assertLess(time.monotonic() - began, 0.3)

    def test_qwen_can_be_switched_on(self):
        with patch.dict(os.environ, {"HB_DIALOGUE": "kb002", "HB_KB002_QWEN": "1"}), patch.object(local_talk, "qwen") as qwen:
            local_talk.from_env()
        qwen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
