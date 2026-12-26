"""KB002 answers all talk itself, with the model that `mo_hinh` in giong_noi.conf names. No real model is asked here."""
import asyncio
import http.client
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
from hb_voice import local_talk, settings, talk_models  # noqa: E402
from hb_voice.kb002 import stage2  # noqa: E402


def ask(talk, text):
    async def run():
        over = asyncio.Event()
        over.set()
        return await talk.answer(text, over)
    return asyncio.run(run())


class Model:
    """Chooses "social", "chat" and SUPPORTED, and says `text`."""

    def __init__(self, text="Mình vui lắm, cảm ơn bạn đã hỏi thăm.", domain="social", judge="SUPPORTED"):
        self.text, self.picks, self.asked = text, {"social": domain, "chat": "chat", "SUPPORTED": judge}, []

    def __call__(self, messages, grammar=None, max_tokens=112):
        self.asked.append(messages)
        labels = talk_models.labels(grammar)
        return next(pick for name, pick in self.picks.items() if name in labels) if labels else self.text


class Picks(Model):
    """Chooses `fact` when it is offered."""

    def __init__(self, fact):
        super().__init__(domain="event")
        self.fact = fact

    def __call__(self, messages, grammar=None, max_tokens=112):
        labels = talk_models.labels(grammar)
        if labels and "F1" in labels:
            return next((line.split()[0] for line in messages[0]["content"].splitlines() if line.endswith("]: " + self.fact)), "UNKNOWN")
        return super().__call__(messages, grammar, max_tokens)


class TalkTest(unittest.TestCase):
    def test_rules_need_no_model(self):
        for text, why in (("Xin chào bạn", "chat"), ("Ba cộng năm bằng mấy?", "sum"), ("Con bị lạc mẹ rồi", "lost_person"),
                          ("Bạn tên là gì?", "identity")):
            said, reason = ask(local_talk.LocalTalk(), text)
            self.assertTrue(said, text)
            self.assertEqual(reason, why)

    def test_the_model_talks_inside_kb002(self):
        for text in ("Hôm nay bạn có vui không?", "Thủ đô của nước Pháp là gì?", "Hôm nay mình được điểm mười đấy"):
            model = Model()
            said, _ = ask(local_talk.LocalTalk(model), text)
            self.assertEqual(said, model.text, text)

    def test_the_model_knows_where_the_robot_is(self):
        model = Model("Đây là Tuần lễ tã sữa chuẩn Nhật.", domain="event")
        said, _ = ask(local_talk.LocalTalk(model), "Ở đây đang có sự kiện gì thế?")
        self.assertEqual(said, model.text)
        self.assertTrue(any("Tuần lễ tã sữa chuẩn Nhật" in messages[0]["content"] for messages in model.asked))

    def test_other_talk_is_not_about_the_event(self):
        model = Model()
        ask(local_talk.LocalTalk(model), "Hôm nay bạn có vui không?")
        self.assertFalse(any("Tuần lễ" in messages[0]["content"] for messages in model.asked))

    def test_a_sum_in_words_is_no_order_to_look(self):
        self.assertIsNotNone(ask(local_talk.LocalTalk(Model(domain="math")), "Mình có 12 cái kẹo cho bạn 5 cái còn mấy cái?")[0])

    def test_a_rejected_or_missing_answer_becomes_a_stock_sentence(self):
        unsupported, _ = ask(local_talk.LocalTalk(Model(judge="UNSUPPORTED")), "Vì sao trời có cầu vồng?")
        self.assertTrue(unsupported)
        self.assertNotIn("mình hiểu rồi", unsupported.lower())
        self.assertNotIn("lúc này mình chưa trả lời được", unsupported.lower())

        action_claim, _ = ask(local_talk.LocalTalk(Model("Mình vừa lấy cái cốc cho bạn rồi.")), "Hôm nay bạn có vui không?")
        self.assertNotEqual(action_claim, "Mình vừa lấy cái cốc cho bạn rồi.")
        self.assertIn("chưa", action_claim.lower())

        blind_claim, _ = ask(local_talk.LocalTalk(Model("Mình không có camera nên không nhìn được.")), "Hôm nay bạn có vui không?")
        self.assertIn("mắt", blind_claim.lower())

        stalled, _ = ask(local_talk.LocalTalk(local_talk.no_model), "Hôm nay bạn có vui không?")
        self.assertTrue(stalled)
        self.assertNotIn("lúc này mình chưa trả lời được", stalled.lower())

    def test_a_followup_choice_uses_options_from_the_previous_turn_only_when_present(self):
        model = Model("Nếu bé thích ôm ngủ thì mình chọn mèo bông nha!")
        talk = local_talk.LocalTalk(model)
        first = "Mình định mua mèo bông hay cún bông cho bé."
        ask(talk, first)
        model.picks["chat"] = "clarify_needed"

        self.assertEqual(ask(talk, "Theo bạn nên chọn cái nào?"), (model.text, "chat"))
        self.assertTrue(any(any(m["content"] == first for m in messages[1:-1]) for messages in model.asked))

        # After only a greeting (no options named), clarify_needed must still ask for the choices.
        greet_talk = local_talk.LocalTalk(Model(text="ignored"))
        ask(greet_talk, "Xin chào bạn")
        greet_talk._core.v3_llm.picks["chat"] = "clarify_needed"
        said, why = ask(greet_talk, "Theo bạn nên chọn cái nào?")
        self.assertEqual(why, "clarify_needed")
        self.assertTrue(said.endswith(("?", "!")))

    def test_tools_stay_with_the_realtime_model(self):
        for text in ("Tìm giúp mình cái cốc", "Dừng lại", "Vẫy tay chào đi", "Bạn nhìn thấy gì trước mặt?", "Mình bị ngã đau quá"):
            model = Model()
            self.assertIsNone(ask(local_talk.LocalTalk(model), text)[0], text)
            self.assertEqual(model.asked, [], text)

    def test_an_answer_to_the_realtime_models_question_goes_back_to_it(self):
        talk = local_talk.LocalTalk(Model())
        talk.note("Trước mặt có gì?", "Mình dùng camera để xem nhé?")
        self.assertIsNone(ask(talk, "Có, được chứ")[0])
        self.assertTrue(ask(talk, "Hôm nay bạn có vui không?")[0])

    def test_words_that_only_sound_like_orders(self):
        for text in ("Theo bạn mình nên mua gì tặng con?", "Chỉ mình cách pha sữa đi", "Thôi mình về đây, tạm biệt!"):
            self.assertTrue(ask(local_talk.LocalTalk(Model()), text)[0], text)
        for text in ("Theo mình đi", "Đi theo bạn kia đi", "Theo bạn kia đi", "Chỉ cho mình cái ghế", "Thôi đừng đi nữa, tạm biệt"):
            self.assertIsNone(ask(local_talk.LocalTalk(Model()), text)[0], text)

    def test_questions_that_look_like_orders(self):
        self.assertIn("200", ask(local_talk.LocalTalk(), "2 mét bằng bao nhiêu xăng ti mét?")[0])
        unknown = Model("Mình chưa có thông tin đó, bạn hỏi nhân viên nhé.", domain="gesture")
        for text in ("Sự kiện có tặng quà không?", "Có quà tặng gì không?", "Sự kiện tổ chức ở đâu?", "Gửi xe ở đâu vậy?"):
            unknown.asked = []
            self.assertEqual(ask(local_talk.LocalTalk(unknown), text)[0], unknown.text, text)
            self.assertIn("Bạn không có thông tin nào khác", unknown.asked[0][0]["content"])
        self.assertIn("Magicwave", ask(local_talk.LocalTalk(), "Robot này của ai?")[0])
        self.assertTrue(ask(local_talk.LocalTalk(Model("Con gì kêu meo meo suốt cả ngày thế?", domain="social")), "Ra câu đố về con vật đi")[0])

    def test_what_was_told_is_not_counted_with_the_camera(self):
        for domain in ("vision", "memory", "social"):
            model = Model("Bạn có hai bé.", domain=domain)
            for text in ("Mình có mấy bé bạn nhớ không?", "Mình có mấy con nhỉ?"):
                self.assertEqual(ask(local_talk.LocalTalk(model), text)[0], model.text, (domain, text))

    def test_orders_and_looks_still_go_to_the_tools(self):
        for text in ("Tặng quà cho bé đi", "Bạn tặng quà cho mình được không?", "Trước mặt có mấy người?", "Mình đang giơ mấy ngón tay?",
                     "Bạn thấy mình có mấy cái bút?", "Cái ghế cách bạn mấy mét?", "Cái ghế ở đâu?", "Tìm chỗ gửi xe giúp mình",
                     "Đi tới chỗ tặng quà đi", "Bên cạnh mình có mấy bé?", "Mình có mấy con gấu bông?", "Vẫy tay rồi ra câu đố đi", "Thôi đừng ra câu đố nữa", "Sự kiện này có ai bị ngã không?", "Chụp ảnh check-in cho mình đi"):
            model = Model()
            self.assertIsNone(ask(local_talk.LocalTalk(model), text)[0], text)
            # only which gesture is meant may be asked
            self.assertEqual([m for m in model.asked if m[0]["content"] != stage2.GESTURE_SYSTEM], [], text)

    def test_an_approved_event_answers_with_its_facts(self):
        path = ROOT / "voice/hb_voice/kb002/knowledge/events/demo-ta-sua.json"
        event = dict(json.loads(path.read_text(encoding="utf-8")), status="approved", starts="2000-01-01T00:00:00+07:00", ends="2100-01-01T00:00:00+07:00")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / path.name).write_text(json.dumps(event), encoding="utf-8")
            facts = {fact["key"]: fact["text"] for fact in event["facts"]}
            for text, key in (("Có quà tặng gì không?", "gifts"), ("Sự kiện có tặng quà không?", "gifts"), ("Robot này của ai?", "robot"),
                              ("Có chụp ảnh check-in không?", "activities")):
                said, why = ask(local_talk.LocalTalk(Picks(facts[key]), events=Path(folder)), text)
                self.assertIn(facts[key][:30], said or "", (text, why))
            said, why = ask(local_talk.LocalTalk(Picks("none"), events=Path(folder)), "Gửi xe ở đâu?")
            self.assertEqual((bool(said), why), (True, "fact_unknown"))

    def test_sums_are_said_in_different_ways(self):
        self.assertGreater(len({ask(local_talk.LocalTalk(), "25 cộng 37 bằng mấy?")[0] for _ in range(30)}), 3)
        self.assertIn("100 nghìn đồng", ask(local_talk.LocalTalk(), "20 phần trăm của 500 nghìn là bao nhiêu?")[0])

    def test_a_stray_piece_behind_the_answer_is_dropped(self):
        from hb_voice.kb002.dispatch import _speakable
        self.assertEqual(_speakable("Chắc bạn buồn lắm.ễn"), "Chắc bạn buồn lắm.")
        for text in ("Chắc bạn buồn lắm. Kể nhé", "Khoảng 3.5", "Xem ở meiji.com", "Chắc bạn buồn lắm."):
            self.assertEqual(_speakable(text), text)

    def test_a_question_that_is_no_sum(self):
        model = Model("Một năm có khoảng 52 tuần.", domain="math")
        def answer(messages, grammar=None, max_tokens=112):
            return '{"k":"ask"}' if grammar and talk_models.labels(grammar) is None else model(messages, grammar, max_tokens)
        self.assertEqual(ask(local_talk.LocalTalk(answer), "Một năm có bao nhiêu tuần?")[0], model.text)

    def test_what_was_told_is_looked_up_in_the_talk(self):
        model = Model("Bé ba tuổi rồi.", domain="memory")
        talk = local_talk.LocalTalk(model)
        ask(talk, "Mình tên là Lan")
        self.assertEqual(ask(talk, "Con mình mấy tuổi bạn nhớ không?")[0], model.text)
        self.assertIn("Lan", ask(talk, "Mình tên gì bạn nhớ không?")[0])

    def test_ranges_and_foreign_letters_can_be_spoken(self):
        from hb_voice.kb002.dispatch import _speakable
        self.assertEqual(_speakable("Voi nặng 3–5 tấn."), "Voi nặng 3 đến 5 tấn.")
        self.assertEqual(_speakable("Người Nhật nói “こんにちは” (konnichiwa)."), "Người Nhật nói (konnichiwa).")
        self.assertEqual(_speakable("Gọi 090-123-456."), "Gọi 090-123-456.")

    def test_steps_run_side_by_side_and_nothing_is_asked_twice(self):
        import time
        model = Model()
        def slow(messages, **options):
            time.sleep(0.3)
            return model(messages, **options)
        for name, low, high in (("openai", 0.55, 0.95), ("qwen", 1.15, 9)):
            model.asked = []
            began = time.monotonic()
            said, _ = ask(local_talk.LocalTalk(talk_models.Models((name, slow))), "Thủ đô của nước Pháp là gì?")
            self.assertEqual((said, len(model.asked)), (model.text, 4))
            self.assertTrue(low < time.monotonic() - began < high, (name, time.monotonic() - began))


class Server(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.client_address, self.headers["Authorization"], body))
        status, answer = self.server.reply(body)
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def message(text, status="completed"):
    return 200, {"status": status, "usage": {"input_tokens": 10, "output_tokens": 2}, "output": [
        {"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": text}]}]}


class OpenAITest(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.seen, self.server.daemon_threads = [], True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_address[1]
        self.ask = talk_models.openai("m", "k", connect=lambda _, timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout))

    def test_choices_become_a_strict_schema_and_the_connection_is_kept(self):
        self.server.reply = lambda body: message('{"label": "b"}')
        for _ in range(2):
            self.assertEqual(self.ask([{"role": "user", "content": "x"}], grammar='root ::= "a" | "b"', max_tokens=6), "b")
        (first, key, body), (second, _, _) = self.server.seen
        self.assertEqual((first, key), (second, "Bearer k"))
        self.assertEqual(body["text"]["format"]["schema"]["properties"]["label"]["enum"], ["a", "b"])
        self.assertEqual((body["reasoning"], body["store"]), ({"effort": "none"}, False))
        self.assertEqual(self.ask.usage, {"calls": 2, "input": 20, "output": 4})

    def test_a_slow_call_is_asked_once_more(self):
        import time
        def reply(body):
            if len(self.server.seen) == 1:
                time.sleep(2)
            return message("Chào bạn!")
        self.server.reply = reply
        began = time.monotonic()
        self.assertEqual(self.ask([]), "Chào bạn!")
        self.assertLess(time.monotonic() - began, 1.8)
        self.assertEqual(len(self.server.seen), 2)

    def test_connections_are_opened_before_the_question(self):
        import time
        self.server.reply = lambda body: message("Chào bạn!")
        self.ask.ready()
        time.sleep(0.3)
        self.assertEqual(self.server.seen, [])      # opening asks nothing
        self.assertEqual(self.ask([]), "Chào bạn!")

    def test_a_cut_answer_ends_with_a_whole_sentence(self):
        self.server.reply = lambda body: message("Chào bạn! Hôm nay mình", "incomplete")
        self.assertEqual(self.ask([]), "Chào bạn!")

    def test_an_error_is_an_error(self):
        self.server.reply = lambda body: (429, {"error": {"code": "rate_limit_exceeded"}})
        with self.assertRaisesRegex(RuntimeError, "429 rate_limit_exceeded"):
            self.ask([])

    def test_every_list_grammar_of_kb002_is_understood(self):
        from hb_voice.kb002 import stage2, v3
        for grammar in (v3._DOMAIN_GRAMMAR, v3._SAFETY_SUB_GRAMMAR, v3._VERIFY_GRAMMAR, stage2.GESTURE_GRAMMAR,
                        stage2.CLAIM_JUDGE_GRAMMAR, stage2.build_rag_grammar(["F1", "F2"])):
            self.assertGreater(len(talk_models.labels(grammar)), 1, grammar)
        self.assertIsNone(talk_models.labels(stage2.MATH_GRAMMAR))


class ModeTest(unittest.TestCase):
    def test_four_modes(self):
        def fails(name):
            def ask(messages, **_):
                asked.append(name)
                raise TimeoutError
            return ask
        self.assertEqual(set(talk_models.ORDER), set(settings.SETTINGS["mo_hinh"].allowed))
        for mode, order in talk_models.ORDER.items():
            asked = []
            with patch.dict(os.environ, {"HB_MODEL_MODE": mode}), patch.object(talk_models, "openai", lambda *_: fails("openai")), \
                    patch.object(talk_models, "qwen", lambda *_: fails("qwen")):
                models = talk_models.from_env()
            for _ in range(2):      # the second time both still rest
                with self.assertRaises(TimeoutError):
                    models([])
            self.assertEqual(tuple(asked), order)

    def test_the_backup_answers(self):
        def fails(messages, **_):
            raise ConnectionError
        self.assertEqual(talk_models.Models(("a", fails), ("b", lambda messages, **_: "được"))([]), "được")

    def test_the_config_reaches_the_voice(self):
        with patch.dict(os.environ, {"HB_VOICE_SETTINGS": "/none"}):
            for name in ("HB_MODEL_MODE", "HB_TALK_MODEL", "HB_TALK_EFFORT"):
                os.environ.pop(name, None)
            env = settings.environment()
        self.assertEqual((env["HB_MODEL_MODE"], env["HB_TALK_MODEL"], env["HB_TALK_EFFORT"]), ("qwen_fallback", "gpt-6-luna", "none"))


if __name__ == "__main__":
    unittest.main()
