"""Unit tests for V4.12: SEG-016 (playful negated gesture) and SEG-020 (clean honorific switching)."""
import asyncio
from pathlib import Path
import tempfile
import unittest

from hybrid import knowledge as kb, v3
from hybrid.dispatch import Dispatcher
from hybrid.evidence import Ledger
from test_evidence_dispatch import TOOLS


def _make_world():
    now_ref = [1000.0]
    spoken = []
    ledger = Ledger("seg1620", lambda: now_ref[0])
    store = kb.Knowledge(kb.Library(), ledger, lambda: 1_800_000_000.0)

    async def look(led, unit, grant):
        return None

    async def speak(text):
        spoken.append(text)

    async def empty_stream(messages, tools):
        if False:
            yield ("text", "")

    def llm(messages, *, grammar=None, max_tokens=128):
        if grammar and "handshake" in grammar:
            return "handshake"
        if grammar and "gesture" in grammar:
            return "gesture"
        return "chat"

    d = Dispatcher(
        ledger,
        store,
        look=look,
        speak=speak,
        tools=(*TOOLS, "perform_gesture"),
        look_s=1.0,
        first_piece_s=2.0,
        piece_s=2.0,
        models={"cloud": empty_stream, "local": empty_stream},
        v3_llm=llm,
        prefer=lambda g: "local",
    )

    def ask(q: str):
        spoken.clear()
        r = asyncio.run(d.answer(q))
        now_ref[0] += 10
        return r, list(spoken)

    return d, ask


class TestV412Seg016Seg020(unittest.TestCase):
    def test_seg016_playful_negated_gesture_after_action(self):
        d, ask = _make_world()
        # Perform a gesture first
        r1, s1 = ask("Bắt tay với mình nhé")
        self.assertEqual(d.v3_state.last_speech_act, "gesture")
        self.assertTrue(any("bắt tay" in x.lower() for x in s1))

        # Immediately cancel -> warm playful teasing response, clears last_action
        r2, s2 = ask("Đừng bắt tay nữa nha")
        txt2 = " ".join(s2).lower()
        self.assertIsNone(d.v3_state.last_action)
        self.assertTrue(any(w in txt2 for w in ("trêu", "đùa", "chọc", "đổi ý", "vừa mới làm xong")), txt2)

        # Standalone refusal (no recent gesture) stays calm and varied
        outs = [v3.negated_gesture_reply(v3.DialogueState(), False, t) for t in range(5)]
        self.assertEqual(len(set(outs)), 5)

    def test_seg020_consistent_anh_chi_em_and_honorific_switch(self):
        d, ask = _make_world()
        r1, s1 = ask("Chị tên là Hạnh, em nhớ nha")
        t1 = " ".join(s1).lower()
        self.assertEqual(d.v3_state.user_honorific, "chị")
        self.assertEqual(d.v3_state.robot_self(), "em")
        self.assertIn("chị", t1)
        self.assertIn("em", t1)

        r2, s2 = ask("Quên tên chị đi em")
        t2 = " ".join(s2).lower()
        self.assertNotIn("mình", t2, t2)
        self.assertEqual(d.v3_state.user_honorific, "chị")

        r3, s3 = ask("Giờ còn biết chị tên gì không?")
        t3 = " ".join(s3).lower()
        self.assertIn("chị", t3)
        self.assertNotIn("bạn", t3)

        # Explicit switch back to peer
        v3.update_honorific(d.v3_state, "Đừng gọi chị nữa, gọi mình là bạn thôi")
        self.assertIsNone(d.v3_state.user_honorific)
        self.assertEqual(d.v3_state.call_user(), "bạn")
        self.assertEqual(d.v3_state.robot_self(), "mình")

        # Switch to elder honorific
        v3.update_honorific(d.v3_state, "Chú tên là Hùng")
        self.assertEqual(d.v3_state.user_honorific, "chú")
        self.assertEqual(d.v3_state.robot_self(), "con")


if __name__ == "__main__":
    unittest.main()
