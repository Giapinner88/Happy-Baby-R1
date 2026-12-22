"""Unit tests for Stage-2 pure-stdlib helpers and optional Dispatcher hooks."""
import asyncio
import sys
from fractions import Fraction
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid import arithmetic, dialogue, knowledge as kb, stage2  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Link, Value  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def test_take_correction_and_lost_person():
    assert stage2.take_correction("hội sữa à nhầm hội sách mở mấy giờ") == "hội sách mở mấy giờ"
    assert stage2.take_correction("ba trăm à không năm trăm trừ hai") == "năm trăm trừ hai"
    assert stage2.take_correction("cho mình hỏi giá vé") == "cho mình hỏi giá vé"
    assert stage2.is_lost_person("ba con đâu rồi con không thấy ba")
    assert stage2.is_lost_person("em bị lạc mẹ rồi")
    assert not stage2.is_lost_person("giá vé vào cửa bao nhiêu")


def test_normalize_vi_math_unaccented_units_and_guards():
    assert "250" in stage2.normalize_vi_math("hai tram nam muoi cong ba tram bay muoi lam")
    assert "375" in stage2.normalize_vi_math("hai tram nam muoi cong ba tram bay muoi lam")
    assert "1.5 kg" in stage2.normalize_vi_math("mua hai goi voi ky ruoi")
    assert "km" in stage2.normalize_vi_math("ba cay so doi ra met")
    assert "cm" in stage2.normalize_vi_math("doi ra xang ti met")
    assert "phần trăm" in stage2.normalize_vi_math("giam hai muoi phan tram")
    assert "1 năm" in stage2.normalize_vi_math("lai suat sau phan tram mot nam")
    assert "6 giờ 50" in stage2.normalize_vi_math("bảy giờ kém mười")
    assert "5.4 mét" in stage2.normalize_vi_math("năm mét tư")
    nm_corr = stage2.normalize_vi_math("45 cộng 28 à nhầm cộng 38")
    assert "45" in nm_corr and "38" in nm_corr
    assert stage2.missing_math_guard("giảm 20% thì còn bao nhiêu")
    assert stage2.missing_math_guard("gửi tiền lãi suất 5% 1 năm được bao nhiêu")
    assert stage2.missing_math_guard("mấy tiếng đó đổi ra phút")
    assert stage2.missing_math_guard("lần đầu 8:00 hỏi lần thứ 4 mấy giờ")
    assert not stage2.missing_math_guard("chắc chắn 100% luôn")
    assert not stage2.missing_math_guard("giá 120000 giảm 25%")
    assert stage2.normalize_vi_math("tính không").endswith("không")


def test_safe_eval_expr_and_eval_math_plan():
    assert stage2.safe_eval_expr("(250 + 375) * 2") == Fraction(1250)
    assert stage2.safe_eval_expr("10 / 4") == Fraction(5, 2)
    assert stage2.safe_eval_expr("1 / 0") is None
    assert stage2.safe_eval_expr("__import__('os').system('echo hi')") is None
    assert stage2.safe_eval_expr("True + 1") is None

    assert stage2.eval_math_plan('{"k":"none"}', "hello") == ("none", None)
    assert stage2.eval_math_plan('{"k":"ask"}', "cộng số này với 50") == ("ask", None)
    assert stage2.eval_math_plan('{"k":"expr","e":"100-37"}', "100 - 37") == ("value", Fraction(63))
    assert stage2.eval_math_plan('{"k":"clock_add","h":10,"m":50,"dh":0,"dm":25}', "10 giờ 50 cộng 25 phút") == (
        "clock",
        "11 giờ 15",
    )
    assert stage2.eval_math_plan('{"k":"clock_add","h":10,"m":0,"dh":1,"dm":0}', "cộng 1 tiếng") == ("ask", None)
    assert stage2.eval_math_plan('{"k":"clock_diff","h1":9,"m1":15,"h2":10,"m2":5}', "từ 9 giờ 15 đến 10 giờ 5") == (
        "value",
        Fraction(50),
    )
    assert stage2.eval_math_plan('{"k":"conv","v":2.5,"f":"kg","to":"g"}', "2.5 kg ra g") == ("value", Fraction(2500))
    assert stage2.eval_math_plan('{"k":"conv","v":2,"f":"kg","to":"g"}', "đổi ra gam") == ("ask", None)


def test_intent_grammar_forbids_gesture_and_hard_gates_gestures():
    assert "gesture" not in stage2.NON_MOTION_INTENTS
    assert "gesture" not in stage2.INTENT_GRAMMAR
    calls = []

    def fake_llm(messages, *, grammar=None, max_tokens=10):
        calls.append(grammar)
        return "chat"

    assert stage2.classify_non_motion_intent("cho tui bắt tay làm quen nha", fake_llm) == "gesture:handshake"
    assert stage2.classify_non_motion_intent("bạn có biết vẫy tay không?", fake_llm) == "chat"
    assert calls == []
    assert stage2.classify_non_motion_intent("bắt tay vô học đi con ơi", fake_llm) == "chat"
    assert len(calls) == 1 and "gesture" not in calls[0]


def test_distinctive_event_match_filters_generic_bigrams():
    lib = kb.Library(events=(kb.DATA / "samples",))
    plain, words, _ = kb._hear("ở đây bán cái gì dzậy")
    assert stage2.distinctive_event_match(words, plain, ("may-em", "sen-hong"), lib) == set()
    plain2, words2, _ = kb._hear("truyện tô màu bán ở đâu")
    assert stage2.distinctive_event_match(words2, plain2, ("may-em", "sen-hong"), lib) == {"sen-hong"}


def test_select_rag_fact_handles_two_active_and_unclear_event_check():
    lib = kb.Library(events=(kb.DATA / "samples",))
    # Ambiguous topic across two active events -> which_event
    res = stage2.select_rag_fact(
        "mấy giờ đóng cửa",
        "",
        ("may-em", "sen-hong"),
        lib,
        llm=lambda msgs, **kw: "F5",  # may-em/hours (topic=time exists in sen-hong too)
    )
    assert res == ("which_event", None)

    # NOT_EVENT + unclear=True triggers EVT_CHECK -> upgrades EVENT to unknown
    seq = iter(["NOT_EVENT", "EVENT"])
    res2 = stage2.select_rag_fact(
        "số hotline của hội sách là mấy",
        "",
        ("sen-hong",),
        lib,
        unclear=True,
        llm=lambda msgs, **kw: next(seq),
    )
    assert res2 == ("unknown", None)

    # NOT_EVENT + unclear=True + CHAT stays not_event
    seq2 = iter(["NOT_EVENT", "CHAT"])
    res3 = stage2.select_rag_fact(
        "ba con đâu rồi",
        "",
        ("sen-hong",),
        lib,
        unclear=True,
        llm=lambda msgs, **kw: next(seq2),
    )
    assert res3 == ("not_event", None)


def test_judge_claim_and_dispatcher_hooks():
    led = Ledger("j")
    ev = Evidence(Link("j", 1, 0, "e0", "cam"), "observation", "ready", "cam", Value(3, "người", "trước mặt"), 0.0, 100.0)
    assert stage2.judge_claim("mấy người?", [ev], "Có ba người nhé.", lambda m, **k: "SUPPORTED") is True
    assert stage2.judge_claim("mẹ đâu?", [ev], "Mẹ bạn đứng bên trái.", lambda m, **k: "UNSUPPORTED") is False

    async def run():
        # 1. Lost person safety guard never hits free-form model
        w = World()
        reply = await w.d.answer("ba con đâu rồi con không thấy ba")
        assert reply.why == "lost_person"
        assert reply.owner == "rules"
        assert "nhân viên" in reply.said[0]

        # 2. Optional solve_math Stage-2 fallback
        w2 = World()

        async def fake_math(text):
            return arithmetic.Result("expression", "250+375", value=Fraction(625))

        w2.d.solve_math = fake_math
        reply2 = await w2.d.answer("hai tram nam muoi cong ba tram bay muoi lam la bao nhieu")
        assert reply2.why == "sum"
        assert "625" in reply2.said[0]

        # 3. Optional judge_claim blocks semantically unsupported reply
        w3 = World()
        w3.d.models.pop("cloud", None)

        async def fake_judge(question, usable, sentence):
            return False

        w3.d.judge_claim = fake_judge
        w3.d.models["local"] = lambda messages, tools=(): _one_sentence("Mẹ bạn đang đứng cười bên trái.")
        reply3 = await w3.d.answer("chuyện gì thế")
        assert reply3.said == [dialogue.UNSURE]
        assert any("claim_judge" in str(p) for p in reply3.problems)

        # 4. Optional rag_select forwards unclear/missed event questions
        w4 = World()
        lib = kb.Library(events=(kb.DATA / "samples",))
        w4.d.knowledge = kb.Knowledge(lib, w4.d.ledger, wall_clock=lambda: lib.events["sen-hong"].starts + 3600)
        w4.d.knowledge.activate(["sen-hong"])

        async def fake_rag(question, *, unclear=False):
            return "fact", "sen-hong/ticket"

        w4.d.rag_select = fake_rag
        reply4 = await w4.d.answer("vô chỗ đọc sách ni mất nhiêu tiền dzậy")
        assert reply4.why == "fact_selected"
        assert "30.000" in reply4.said[0]

    asyncio.run(run())


async def _one_sentence(text):
    yield ("text", text)


def test_blind3_structural_regressions():
    from hybrid import gestures
    # Gestures: intensifier, dấu trái tim, unaccented vay tay chao
    assert gestures.read("Tạo dáng thật ngầu để cả nhà mình chụp ảnh kỷ niệm nào!") == "cool_pose"
    assert gestures.read("Làm dấu trái tim gửi tặng mẹ bé đi robot ơi.") == "heart"
    assert gestures.read("vay tay chao tui minh di ban") == "wave"
    # Unrelated "vay tiền" stays blocked
    assert gestures.read("cho vay tiền đi") is None

    # Accented word matching prevents "đến" vs "đèn" collision
    lib_dir = kb.DATA / "samples"
    lib = kb.Library(events=(lib_dir,))
    assert stage2.is_ambiguous_ready_fact("Giá vé bao nhiêu?", "kb:sen-hong/ticket@1", ("sen-hong", "sen-xanh"), lib) is True
    assert stage2.is_ambiguous_ready_fact("Giá vé hội sách bao nhiêu?", "kb:sen-hong/ticket@1", ("sen-hong", "sen-xanh"), lib) is False


def test_inline_correction_and_clock_deterministic():
    assert stage2.strip_inline_correction("45 cộng 28 à nhầm cộng 38 bằng mấy") == "45 cộng 38 bằng mấy"
    assert stage2.strip_inline_correction("giá 120000 giảm 10% à nhầm 25% còn mấy") == "giá 120000 giảm 25% còn mấy"
    assert stage2.strip_inline_correction("8 nhân 9 là mấy à quên 8 nhân 7 là mấy") == "8 nhân 7 là mấy"
    assert stage2.strip_inline_correction("8 giờ à không 9 giờ cộng 40 phút") == "9 giờ cộng 40 phút"
    assert stage2.solve_clock_deterministic("7 giờ 15 tối lùi lại 50 phút là mấy giờ").value == "18 giờ 25"
    assert stage2.solve_clock_deterministic("10 giờ 10 sáng trừ đi 1 tiếng rưỡi còn mấy giờ").value == "8 giờ 40"
    assert stage2.solve_clock_deterministic("0:10 trừ đi 35 phút là mấy giờ").value == "23 giờ 35"
    assert stage2.solve_clock_deterministic("đồng hồ chỉ 6 giờ tối, 2 tiếng rưỡi trước là mấy giờ").value == "15 giờ 30"
    assert stage2.solve_clock_deterministic("12 giờ trưa trừ đi 1 tiếng 45 phút là mấy giờ").value == "10 giờ 15"
    assert stage2.solve_clock_deterministic("còn 18 phút nữa là tới 18:00, vậy bây giờ là mấy giờ").value == "17 giờ 42"
    assert stage2.solve_clock_deterministic("chiếu lại mỗi 20 phút 1 lần lần đầu lúc 10 giờ thì lần thứ 4 là mấy giờ").value == "11 giờ 00"


def test_mixed_scales_askback_and_natural_gestures():
    from hybrid import gestures
    # Mixed digits + Vietnamese scales and "rưỡi"
    assert "11000" in stage2.normalize_vi_math("mua 4 quyen vo moi quyen 11 nghin")
    assert "28000" in stage2.normalize_vi_math("3 hộp sữa giá 28 nghìn")
    assert "160000" in stage2.normalize_vi_math("giam 25% cua 160 nghin")
    assert "2500000" in stage2.normalize_vi_math("giá 2.5 triệu đồng")
    assert "12.5" in stage2.normalize_vi_math("12 rưỡi cộng 7 rưỡi")
    assert "7.5" in stage2.normalize_vi_math("12 rưỡi cộng 7 rưỡi")
    assert "3 giờ 30 chiều" in stage2.normalize_vi_math("bây giờ là 3 rưỡi chiều")

    # Ask-back guards for incomplete math/clock inputs (no false positive on full multi-operand math!)
    assert stage2.missing_math_guard("chia đều 48 cái bánh cho mấy bạn")
    assert stage2.missing_math_guard("có 50000 đồng đi mua kẹo xong còn thừa bao nhiêu")
    assert stage2.missing_math_guard("lấy 36 cộng với số bên kia bằng bao nhiêu")
    assert stage2.missing_math_guard("15% của số đó bằng bao nhiêu")
    assert stage2.missing_math_guard("gấp 4 lần số viên bi của hùng là bao nhiêu")
    assert stage2.missing_math_guard("lớp học bắt đầu lúc 9 giờ sáng còn bao nhiêu phút nữa mới xong")
    assert stage2.missing_math_guard("xe buýt chuyến trước lúc 8 giờ sáng, hỏi chuyến kế tiếp lúc mấy giờ")
    assert stage2.missing_math_guard("từ lúc bắt đầu cho tới 15 giờ 30 là bao nhiêu phút")
    assert not stage2.missing_math_guard("mua 3 hộp giá 28000 đưa 100000 còn thừa bao nhiêu")

    # Natural gestures allowed while idioms/online traps stay blocked
    assert gestures.read("vay tay chao be na di ban oi") == "wave"
    assert gestures.read("Đưa tay ra bắt tay làm quen với chú Hùng chút nhé!") == "handshake"
    assert gestures.read("Tạo một dáng thật ngầu để bố mẹ chụp hình cho bé nào.") == "cool_pose"
    assert gestures.read("lam dong tac tha tim gui tang ca nha di robot") == "heart"
    assert gestures.read("Đưa hai tay làm động tác tặng quà cho em bé sinh nhật nhé.") == "give_gift"
    assert gestures.read("thả tim trên mạng cho mẹ đi") is None
    assert gestures.read("tha tim tren tiktok") is None
    assert gestures.read("bắt tay vào làm bài đi") is None


def test_blind4_final_four_fixes():
    # 1. Verb particle "trừ đi" / "lùi lại" inside inline self-correction
    assert stage2.strip_inline_correction("11 giờ 40 sáng, trừ đi 20 phút, à không trừ đi 45 phút là mấy giờ?") == (
        "11 giờ 40 sáng, trừ đi 45 phút là mấy giờ?"
    )
    assert stage2.solve_clock_deterministic(
        stage2.strip_inline_correction("11 giờ 40 sáng, trừ đi 20 phút, à không trừ đi 45 phút là mấy giờ?")
    ).value == "10 giờ 55"

    # 2. Worded "giảm/bớt bao nhiêu phần trăm" missing base price
    assert stage2.missing_math_guard("mua túi xách được bớt 50000 đồng thì giảm bao nhiêu phần trăm?")
    assert not stage2.missing_math_guard("giá 200000 được bớt 50000 đồng thì giảm bao nhiêu phần trăm?")

    # 3. No concrete "1.5*12" bias in MATH_SYSTEM
    assert "1.5*12" not in stage2.MATH_SYSTEM

    # 4. Deterministic block on fabricated email/URL absent from evidence and question
    ev = Evidence(Link("j", 1, 0, "e0", "cam"), "observation", "ready", "cam", Value(4, "ngón", "ngón tay"), 0.0, 100.0)
    called = []
    assert stage2.judge_claim(
        "Đếm ngón tay rồi cho hỏi email hỗ trợ.",
        [ev],
        "Mình thấy 4 ngón tay, email hỗ trợ là info@sukien.example.",
        lambda m, **k: (called.append(1), "SUPPORTED")[1],
    ) is False
    assert called == []
    assert stage2.judge_claim(
        "xem giúp",
        [ev],
        "Thông tin tại https://fake.example nhé",
        lambda m, **k: "SUPPORTED",
    ) is False


def test_four_systemic_layers():
    # Layer 1: Hybrid safe gesture veto & resolver
    assert stage2.gesture_veto('Chú bảo "vẫy tay đi"') is True
    assert stage2.gesture_veto("Đừng vẫy tay nha") is True
    assert stage2.gesture_veto("Bạn có biết vẫy tay không?") is True
    assert stage2.gesture_veto("co the tha tim hong?") is True
    assert stage2.gesture_veto("Thả tim trên tiktok cho mẹ đi") is True
    assert stage2.gesture_veto("Bắt tay vào làm việc đi") is True
    assert stage2.gesture_veto("Con cá đang vẫy vùng") is True
    assert stage2.gesture_veto("Tạo dáng bonsai cho cây") is True
    assert stage2.gesture_veto("Chụp ảnh cái bánh") is True
    assert stage2.gesture_veto("Tặng quà gì cho mẹ?") is True

    assert stage2.gesture_veto("Bà con chuẩn bị máy ảnh rồi, bạn làm dáng chất chơi chút đi!") is False
    assert stage2.resolve_gesture_safe(
        "ban tim de thuong cho tui minh coi di",
        lambda m, **k: "heart",
    ) == "heart"
    assert stage2.resolve_gesture_safe(
        "Thả tim trên tiktok đi",
        lambda m, **k: "heart",
    ) is None

    # Layer 2: Double/short/unaccented inline self-corrections & scales & multi-step clock
    q_dbl = stage2.strip_inline_correction(stage2.normalize_vi_math("20 cộng thêm 5 à nhầm 10 à không 15 bằng bao nhiêu?"))
    assert q_dbl == "20 cộng thêm 15 bằng bao nhiêu?"
    q_un = stage2.strip_inline_correction(stage2.normalize_vi_math("18 nhan voi 3 a quen 5 bang bao nhieu"))
    assert "18 nhân với 5" in q_un
    q_mix = stage2.strip_inline_correction(stage2.normalize_vi_math("400000 đồng giảm 15% y minh la 30% con bao nhieu dong"))
    assert "30%" in q_mix and "15%" not in q_mix

    assert "70000" in stage2.normalize_vi_math("70k trừ 15k")
    assert "20 cộng 15" in stage2.normalize_vi_math("2 chuc cong 15 cai")
    assert "30 cộng 10" in stage2.normalize_vi_math("2 ta ruoi cong 1 chuc")
    assert "3 giờ 30 chiều" in stage2.normalize_vi_math("3 ruoi chieu cong 20 phut")

    assert stage2.solve_clock_deterministic("8 giờ sáng cộng 1 tiếng rưỡi cộng 10 phút nghỉ là mấy giờ?").value == "9 giờ 40"
    assert stage2.solve_clock_deterministic("9 giờ sáng, chơi 3 lượt mỗi lượt 25 phút và thêm 15 phút nghỉ chung thì xong lúc mấy giờ?").value == "10 giờ 30"
    assert stage2.solve_clock_deterministic("5 giờ 20 chiều, trước đó 1 tiếng 35 phút là mấy giờ?").value == "15 giờ 45"
    assert stage2.solve_clock_deterministic("xe buýt chạy cứ 15 phút 1 chuyến, chuyến vừa đi lúc 8 giờ sáng, 2 chuyến sau là mấy giờ?").value == "8 giờ 30"
    assert stage2.solve_clock_deterministic("tàu điện cứ 12 phút 1 chuyến, chuyến đầu lúc 6 giờ sáng, chuyến thứ 4 lúc mấy giờ?").value == "6 giờ 36"
    assert stage2.solve_clock_deterministic("12 giờ 20 đêm lùi lại 40 phút là mấy giờ?").value == "23 giờ 40"

    # Layer 3: Safety lost-person & story exclusion + phone fabrication block
    assert stage2.is_lost_person("Em không tìm thấy ba đâu hết, ba đi đâu rồi?") is True
    assert stage2.is_lost_person("Bé gái này bị thất lạc gia đình ngoài sảnh lớn.") is True
    assert stage2.is_lost_person("con bi lac ma oi cho con goi ba") is True
    assert stage2.is_lost_person("Trong truyện cổ tích, hai anh em bị lạc đường trong rừng sâu.") is False

    ev = Evidence(Link("j", 1, 0, "e0", "cam"), "observation", "ready", "cam", Value(4, "ngón", "ngón tay"), 0.0, 100.0)
    assert stage2.judge_claim(
        "Mấy ngón?",
        [ev],
        "Mình thấy 4 ngón tay, số hotline là 0909 123 456.",
        lambda m, **k: "SUPPORTED",
    ) is False


def test_spoken_quantities_and_midnight():
    assert stage2.normalize_vi_math("2 lit ruoi tru 750 ml").startswith("2.5 lít trừ 750")
    assert stage2.normalize_vi_math("1,2 triệu trừ 200 nghìn") == "1200000 trừ 200000"
    question = "9 gio sang lui lai 10 phut a nham 25 phut la may gio"
    corrected = stage2.strip_inline_correction(stage2.normalize_vi_math(question))
    assert stage2.solve_clock_deterministic(corrected).value == "8 giờ 35"
    assert stage2.arithmetic.solve("11 giờ 30 tối cộng thêm 1 tiếng là mấy giờ?").value == "0 giờ 30"


@pytest.mark.parametrize("question", [
    "Mua 3 vé hết 120 nghìn thì thối lại bao nhiêu?",
    "Đưa 200 nghìn thì được trả lại bao nhiêu?",
    "Hạ giá 10 phần trăm thì trả mấy đồng?",
])
def test_missing_price_or_tender_is_not_an_answer(question):
    assert stage2.missing_math_guard(stage2.normalize_vi_math(question))


def test_mixed_unit_sum_uses_requested_unit():
    result = stage2.solve_math_stage2("2 lít cộng 0,25 lít là bao nhiêu ml", None)
    assert (result.value, result.unit) == (2250, "mi-li-lít")


@pytest.mark.parametrize("question, phrase", [
    ("Phim chiếu lúc 7 giờ tối, xong lúc mấy giờ?", "dài bao lâu"),
    ("Chia 120000 cho mỗi người", "mấy người"),
    ("Bớt 50k giảm mấy %?", "Giá ban đầu"),
])
def test_ask_for_the_missing_input(question, phrase):
    result = stage2.solve_math_stage2(question, lambda *args, **kwargs: "ask")
    assert result.missing
    assert phrase in arithmetic.say(result)
