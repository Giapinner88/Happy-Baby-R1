"""KB002 V4.5 unit tests for natural, diverse user-pushback / correction recovery."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from hybrid import knowledge as kb, v3
from hybrid.dispatch import Dispatcher
from hybrid.evidence import Evidence, Ledger, Value
from test_evidence_dispatch import FINGERS, PEOPLE, TOOLS


def _make_world(tmpdir: Path, *, sees=(3, 4)):
    ev_dir = tmpdir / "events"
    ev_dir.mkdir(exist_ok=True)
    ev = {
        "id": "hoi-sen",
        "name": "Hội Sen",
        "aliases": ["Sen"],
        "status": "approved",
        "version": 1,
        "starts": "2026-01-01T00:00:00+07:00",
        "ends": "2028-01-01T00:00:00+07:00",
        "facts": [
            {"key": "ve-lon", "topic": "price", "questions": ["vé người lớn"], "text": "Vé người lớn giá 30000 đồng.", "source": "s1"},
            {"key": "ve-nho", "topic": "price", "questions": ["vé trẻ em"], "text": "Trẻ dưới 6 tuổi được miễn vé.", "source": "s2"},
        ],
    }
    (ev_dir / "hoi-sen.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library([ev_dir])
    now_ref = [1000.0]
    sees_q = list(sees)
    look_calls = []
    spoken = []
    ledger = Ledger("pb-test", lambda: now_ref[0])
    store = kb.Knowledge(lib, ledger, lambda: 1_800_000_000.0)
    store.activate(["hoi-sen"])

    async def look(led, unit, grant):
        look_calls.append(unit)
        n = sees_q.pop(0) if sees_q else 2
        link = led.ask("people" if unit == "người" else "fingers", "observation", budget_s=2, grant=grant, frame="f" + grant)
        val = Value(n, unit, PEOPLE if unit == "người" else FINGERS)
        e = Evidence(link, "observation", "ready", "fake", val, now_ref[0], now_ref[0] + 1)
        return e if led.post(e) else None

    async def speak(text):
        spoken.append(text)

    async def empty_stream(messages, tools):
        if False:
            yield ("text", "")

    def llm(messages, *, grammar=None, max_tokens=128):
        if grammar and "F1" in grammar:
            umsg = messages[-1]["content"].lower()
            sys_m = messages[0]["content"]
            if "trẻ em" in umsg or "dưới 6" in umsg:
                for ln in sys_m.splitlines():
                    if ln.startswith("F") and "trẻ" in ln.lower():
                        return ln.split()[0]
            return "F1"
        if grammar and "SUPPORTED" in grammar:
            return "SUPPORTED"
        if grammar and "vision" in grammar:
            if "đếm" in messages[-1]["content"].lower() or "mấy người" in messages[-1]["content"].lower() or "bao nhiêu người" in messages[-1]["content"].lower():
                return "vision"
        if grammar and "count_now" in grammar:
            return "count_now"
        if grammar and "social" in grammar:
            return "social"
        if grammar and "chat" in grammar:
            return "chat"
        return "Chào bạn nhé!"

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
        v3_llm=llm,
    )

    def ask(q: str):
        spoken.clear()
        r = asyncio.run(d.answer(q))
        now_ref[0] += 10
        return r, list(spoken)

    return d, ask, look_calls


class TestV45Pushback(unittest.TestCase):
    def test_detect_bare_pushbacks(self):
        bare = [
            "Sai rồi!",
            "Bạn trả lời sai rồi",
            "Nhầm rồi nha",
            "Không đúng đâu",
            "Chưa đúng",
            "Chưa chuẩn lắm",
            "Ý mình không phải vậy",
            "Đâu có đúng đâu",
            "Lộn rồi bạn ơi",
            "Trật lất rồi",
            "Tính sai rồi",
        ]
        for q in bare:
            ok, tail = v3.split_user_pushback(q)
            self.assertTrue(ok, q)
            self.assertEqual(tail, "", q)

    def test_excludes_user_self_blame(self):
        for q in ("Mình nói sai rồi, ý mình là 5", "À mình nhầm rồi", "Chị hỏi nhầm"):
            ok, _ = v3.split_user_pushback(q)
            self.assertFalse(ok, q)

    def test_diversity_and_escalation_and_reset(self):
        st = v3.DialogueState()
        st.last_speech_act = "chat"
        replies = [v3.natural_pushback_reply(st, t) for t in range(1, 5)]
        self.assertEqual(len(set(replies)), len(replies), replies)
        # Escalates gently on repeated consecutive pushback
        self.assertEqual(st.pushback_streak, 4)
        st.reset()
        self.assertEqual(st.pushback_streak, 0)
        self.assertEqual(st.last_pushback_reply, "")

    def test_context_aware_fact_count_math_elder(self):
        st = v3.DialogueState(user_honorific="cô")
        st.last_speech_act = "fact_lookup"
        r_fact = v3.natural_pushback_reply(st, 1)
        self.assertIn("con", r_fact.lower())
        self.assertIn("cô", r_fact.lower())
        self.assertTrue(any(w in r_fact.lower() for w in ("tra", "kiểm", "đối chiếu", "mục")))

        st.pushback_streak = 0
        st.last_speech_act = "count_now"
        r_cnt = v3.natural_pushback_reply(st, 2)
        self.assertIn("đếm lại", r_cnt.lower())

        st.pushback_streak = 0
        st.last_speech_act = "math"
        r_math = v3.natural_pushback_reply(st, 3)
        self.assertTrue(any(w in r_math.lower() for w in ("số", "phép tính", "bước tính")))

    def test_inline_correction_retries_math_and_count(self):
        with tempfile.TemporaryDirectory() as td:
            d, ask, looks = _make_world(Path(td), sees=(3, 5))
            r1, s1 = ask("10 cộng 2 bằng mấy?")
            self.assertIn("12", " ".join(s1))

            r2, s2 = ask("Sai rồi, 12 cộng 8 cơ mà")
            full2 = " ".join(s2)
            self.assertIn("20", full2)
            self.assertTrue(r2.trace.get("pushback_retry"))

            r3, s3 = ask("Ở đây có bao nhiêu người?")
            self.assertEqual(len(looks), 1)
            self.assertIn("3", " ".join(s3))

            r4, s4 = ask("Không đúng, đếm lại đi")
            self.assertEqual(len(looks), 2)
            self.assertIn("5", " ".join(s4))

    def test_inline_correction_retries_rag_and_bare_pushback_asks_back(self):
        with tempfile.TemporaryDirectory() as td:
            d, ask, _ = _make_world(Path(td))
            r1, s1 = ask("Vé người lớn Hội Sen bao nhiêu?")
            self.assertIn("30000", " ".join(s1))

            # Bare pushback after fact lookup asks back naturally with zero hallucination
            r2, s2 = ask("Sai rồi!")
            self.assertEqual(r2.why, "correction_ack")
            self.assertEqual(r2.trace.get("handler"), "pushback_bare")
            self.assertNotIn("50000", " ".join(s2))

            # Inline pushback with new question answers directly from KB
            r3, s3 = ask("Nhầm rồi, trẻ em dưới 6 tuổi giá vé sao?")
            full3 = " ".join(s3)
            self.assertIn("miễn", full3.lower())


if __name__ == "__main__":
    unittest.main()
