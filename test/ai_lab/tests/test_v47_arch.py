"""KB002 V4.7 architectural tests: judge history, safety/photo locks, and 2-stage hybrid RAG fallback."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from hybrid import knowledge as kb, rag_v4, v3
from hybrid.dispatch import Dispatcher
from hybrid.evidence import Ledger
from test_evidence_dispatch import TOOLS


def _make_world(tmpdir: Path, llm_fn):
    ev_dir = tmpdir / "events"
    ev_dir.mkdir(exist_ok=True)
    ev = {
        "id": "hoi-suong",
        "name": "Hội Sương",
        "aliases": ["Sương"],
        "status": "approved",
        "version": 1,
        "starts": "2026-01-01T00:00:00+07:00",
        "ends": "2028-01-01T00:00:00+07:00",
        "facts": [
            {"key": "ten", "topic": "name", "questions": ["tên chính thức"], "text": "Tên chính thức là Hội Sương.", "source": "s1"},
            {"key": "gia", "topic": "price", "questions": ["giá vé"], "text": "Vé giá 45000 đồng.", "source": "s2"},
            {"key": "dia-diem", "topic": "place", "questions": ["ở đâu"], "text": "Diễn ra tại Nhà Đồi.", "source": "s3"},
            {"key": "ban-do", "topic": "products", "questions": ["mặt hàng"], "text": "Gian hàng giới thiệu khăn len và trà gừng.", "source": "s4"},
            {"key": "loi-di", "topic": "rules", "questions": ["xe lăn"], "text": "Cửa số 4 dành cho khách đi xe lăn.", "source": "s5"},
            {"key": "chup-anh", "topic": "rules", "questions": ["chụp ảnh"], "text": "Được chụp không flash.", "source": "s6"},
        ],
    }
    (ev_dir / "hoi-suong.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library([ev_dir])
    now_ref = [1000.0]
    spoken = []
    ledger = Ledger("v47-test", lambda: now_ref[0])
    store = kb.Knowledge(lib, ledger, lambda: 1_800_000_000.0)
    store.activate(["hoi-suong"])

    async def look(led, unit, grant):
        return None

    async def speak(text):
        spoken.append(text)

    async def empty_stream(messages, tools):
        if False:
            yield ("text", "")

    d = Dispatcher(
        ledger,
        store,
        look=look,
        speak=speak,
        tools=TOOLS,
        look_s=1.0,
        first_piece_s=2.0,
        piece_s=2.0,
        models={"cloud": empty_stream, "local": empty_stream},
        v3_llm=llm_fn,
    )

    def ask(q: str):
        spoken.clear()
        r = asyncio.run(d.answer(q))
        now_ref[0] += 10
        return r, list(spoken)

    return d, ask


class TestV47Arch(unittest.TestCase):
    def test_judge_receives_recent_turns_and_blocks_fake_done_claims(self):
        seen_judge = []
        def llm(messages, *, grammar=None, max_tokens=128):
            seen_judge.append(messages[-1]["content"])
            return "SUPPORTED"

        st = v3.DialogueState()
        hist = [
            {"role": "user", "content": "Nhắc mình hai từ: gió và mây."},
            {"role": "assistant", "content": "Hai từ là gió và mây."},
        ]
        ok, rsn = v3.check_v3_reply("Chỉ nói số lượng.", "Có hai từ.", [], st, None, llm, history=hist)
        self.assertTrue(ok)
        self.assertEqual(rsn, "ok")
        self.assertIn("RECENT_TURNS:", seen_judge[0])
        self.assertIn("gió và mây", seen_judge[0])

        # Unexecuted "đã chụp" / "đã nhờ nhân viên" MUST be blocked unconditionally by regex
        for bad in (
            "Mình đã chụp ảnh bạn rồi nhé!",
            "Mình vừa nhờ cô nhân viên giúp bạn rồi.",
            "Con đã ghi lại số điện thoại bé rồi ạ.",
        ):
            self.assertEqual(v3.persona_violation(bad), "unexecuted_action_promise", bad)

    def test_support_situation_catches_staff_spotted_and_gives_safe_script(self):
        def llm(messages, *, grammar=None, max_tokens=128):
            raise AssertionError("Should never fall through to chat LLM during open safety follow-up!")

        with tempfile.TemporaryDirectory() as td:
            d, ask = _make_world(Path(td), llm)
            r1, s1 = ask("Có chú lạ xin con nói địa chỉ nhà vào máy chú.")
            self.assertIsNotNone(d.v3_state.support_situation)

            r2, s2 = ask("Có bác bảo vệ đứng ngay trước quầy hỏi cháu cần gì.")
            txt2 = " ".join(s2).lower()
            self.assertEqual(r2.trace.get("handler"), "support_followup")
            self.assertIn("thẻ", txt2)
            self.assertIn("không đọc to địa chỉ", txt2)

    def test_photo_guard_never_fakes_capture_and_never_steals_rag_rules(self):
        def llm(messages, *, grammar=None, max_tokens=128):
            if grammar and "F1" in grammar:
                for ln in messages[0]["content"].splitlines():
                    if ln.startswith("F") and "flash" in ln.lower():
                        return ln.split()[0]
            return "chat"

        with tempfile.TemporaryDirectory() as td:
            d, ask = _make_world(Path(td), llm)
            r1, s1 = ask("Bắt đầu đi, vẫn chỉ có tôi trong khung.")
            self.assertEqual(r1.trace.get("handler"), "photo_guard")
            self.assertNotIn("đã chụp", " ".join(s1).lower())

            # Event photo rule MUST still go through RAG, not photo_guard!
            r2, s2 = ask("Hội Sương có được chụp ảnh không?")
            self.assertNotEqual(r2.trace.get("handler"), "photo_guard")
            self.assertIn("flash", " ".join(s2).lower())

    def test_rag_stage3_compact_fallback_handles_unfamiliar_paraphrase(self):
        calls = []
        def llm(messages, *, grammar=None, max_tokens=128):
            calls.append((len(messages[0]["content"].splitlines()), grammar))
            sys_m = messages[0]["content"]
            # Simulate Stage-2 top-3 returning UNKNOWN, then Stage-3 full scan finding khăn len / trà gừng!
            if "khăn len" in sys_m:
                for ln in sys_m.splitlines():
                    if ln.startswith("F") and "khăn len" in ln:
                        return ln.split()[0]
            return "UNKNOWN"

        with tempfile.TemporaryDirectory() as td:
            d, ask = _make_world(Path(td), llm)
            r1, s1 = ask("Đến Hội Sương có thứ gì mang về làm quà?")
            self.assertIn("khăn len", " ".join(s1).lower())
            self.assertTrue(r1.trace.get("rag_expanded"))

    def test_natural_name_question_does_not_steal_robot_name(self):
        t_ev, _ = rag_v4.detect_requested_topics("Hội Sương ghi tên gì trên lịch?")
        self.assertIn("name", t_ev)
        t_bot, _ = rag_v4.detect_requested_topics("Bạn tên gì thế?")
        self.assertNotIn("name", t_bot)


    def test_time_boundary_open_after_and_bm25_empty_in_scope(self):
        # 1. Deterministic time boundary check on hours range
        ans_after = rag_v4.verify_claim_typed(
            "Hội Sương còn mở sau 16:00 không?",
            "Hội diễn ra từ 08:30 đến 16:00.",
        )
        self.assertIsNotNone(ans_after)
        self.assertIn("không", ans_after.lower())
        self.assertIn("đóng cửa", ans_after.lower())

        ans_open = rag_v4.verify_claim_typed(
            "Hội Sương còn mở lúc 10:00 không?",
            "Hội diễn ra từ 08:30 đến 16:00.",
        )
        self.assertIsNotNone(ans_open)
        self.assertIn("có", ans_open.lower())

        # 2. bm25_empty inside a matched event stays in_event_scope=True and triggers Stage-3!
        def llm(messages, *, grammar=None, max_tokens=128):
            sys_m = messages[0]["content"]
            for ln in sys_m.splitlines():
                if ln.startswith("F") and "Tên chính thức" in ln:
                    return ln.split()[0]
            return "UNKNOWN"

        with tempfile.TemporaryDirectory() as td:
            d, ask = _make_world(Path(td), llm)
            r1, s1 = ask("Trên lịch, Hội Sương viết đủ là gì?")
            self.assertIn("hội sương", " ".join(s1).lower())
            self.assertTrue(r1.trace.get("rag_expanded"))

if __name__ == "__main__":
    unittest.main()
