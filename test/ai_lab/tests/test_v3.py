"""Pure-stdlib unit tests for the hierarchical KB002 v3 three-tier architecture."""
import json
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb, v3  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _make_event_lib(tmp_path):
    ev_dir = tmp_path / "events"
    ev_dir.mkdir()
    for eid, name, place, price, org in [
        ("gio-lua", "Ngày hội Gió Lụa", "Ngày hội Gió Lụa tại sân Mây.", "Vé Gió Lụa 25.000 đồng.", "CLB Diều Non tổ chức Gió Lụa."),
        ("trang-com", "Hội chợ Trăng Cốm", "Hội chợ Trăng Cốm ở sảnh Sen.", "Hội chợ Trăng Cốm miễn phí vào cửa.", "HTX Đèn Sao tổ chức Trăng Cốm."),
    ]:
        (ev_dir / f"{eid}.json").write_text(json.dumps({
            "id": eid,
            "version": 1,
            "status": "approved",
            "name": name,
            "aliases": [name],
            "starts": "2030-05-01T00:00:00+07:00",
            "ends": "2030-09-30T23:00:00+07:00",
            "facts": [
                {"key": "ten-hoi", "topic": "name", "questions": [f"{name} tên đầy đủ là gì?"], "text": f"Tên đầy đủ là {name}.", "source": "test"},
                {"key": "dia-diem", "topic": "place", "questions": [f"{name} tổ chức ở đâu?"], "text": place, "source": "test"},
                {"key": "gia-ve", "topic": "price", "questions": [f"Giá vé {name}?"], "text": price, "source": "test"},
                {"key": "don-vi", "topic": "organizers", "questions": [f"Ai tổ chức {name}?"], "text": org, "source": "test"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
    return kb.Library(events=(ev_dir,))


def _fake_hier_llm(*, domain="social", vision="count_now", social="chat", safety="refusal",
                   rag_pick="F1", verify="CONTRADICTS", judge="SUPPORTED", chat_reply="Mình nghe rõ rồi."):
    def llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "Chọn đúng 1 miền" in sys_txt:
            return domain
        if "câu hỏi hình ảnh" in sys_txt:
            return vision
        if "nhãn giao tiếp" in sys_txt:
            return social
        if "cảnh báo an toàn" in sys_txt:
            return safety
        if "phân loại sự kiện" in sys_txt or "KIỂM CHỨNG" in sys_txt:
            return rag_pick
        if "MATCHES" in sys_txt:
            return verify
        if "Kiểm định viên" in sys_txt:
            return judge
        if "câu đố vui" in sys_txt:
            return "Con gì sáng đi bốn chân, trưa đi hai chân?"
        return chat_reply

    return llm


def test_tier1_subject_identity_and_memory_never_swap():
    assert v3.resolve_identity_or_memory_ask("Bạn tên gì thế?") == "robot_identity"
    assert v3.resolve_identity_or_memory_ask("Tên cậu có phải là R1 không?") == "robot_identity"
    assert v3.resolve_identity_or_memory_ask("Bạn ơi, bạn tên gì thế, giới thiệu bản thân coi.") == "robot_identity"
    assert v3.resolve_identity_or_memory_ask("Vậy em là ai nè?") == "memory_get"
    assert v3.resolve_identity_or_memory_ask("Đố bạn biết tên mình là gì đó?") == "memory_get"
    assert v3.resolve_identity_or_memory_ask("Con nhớ bà tên chi không hỉ?") == "memory_get"
    assert v3.resolve_identity_or_memory_ask("Này robot, nãy cô xưng tên gì ấy nhỉ?") == "memory_get"
    assert v3.resolve_identity_or_memory_ask("Mệ chưa nói tên mà răng mi biết mệ tên chi?") == "memory_get"
    # Forget requests must NEVER be misrouted to memory_get
    assert v3.resolve_identity_or_memory_ask("Quên tên chị đi em") is None
    assert v3.resolve_identity_or_memory_ask("Thôi cháu quên tên chú đi, giờ chú tên gì?") is None


def test_tier1_fast_gesture_and_social_avoid_llm():
    assert v3.fast_gesture_id("Vẫy tay chào mọi người đi") == "wave"
    assert v3.fast_gesture_id("Bắt tay làm quen một cái nào") == "handshake"
    assert v3.fast_gesture_id("Thả tim đi bạn ơi") in ("heart", None)  # None falls cleanly through to Tier 2 gesture handler
    assert v3.fast_gesture_id("Tạo dáng ngầu chụp ảnh nhé") == "cool_pose"
    assert v3.fast_gesture_id("Giơ nắm tay quyết tâm nào") == "determined"
    assert v3.fast_gesture_id("Làm động tác đưa quà tặng bé đi") == "give_gift"
    assert v3.fast_gesture_id("Giờ đừng thả tim, vẫy tay thôi") in ("wave", None)
    assert v3.fast_gesture_id("Khoan vẫy tay đã em ơi") is None
    assert v3.fast_gesture_id("Hồi ở lớp em thấy bạn Bin thả tim đẹp lắm") is None
    assert v3.fast_gesture_id("Bạn có biết làm động tác bắt tay không?") is None
    assert v3.fast_social_act("Chào bạn!") == "greet"
    assert v3.fast_social_act("R1 ơi!") == "greet"
    assert v3.fast_social_act("Cảm ơn bạn nhiều nha!") == "thank"
    assert v3.fast_social_act("Tạm biệt, hẹn gặp lại nha!") == "farewell"
    assert v3.fast_social_act("Chào bé rồi vẫy tay cho bé coi") is None
    assert v3.fast_social_act("R1 có đang nghe mình nói hông ta?") == "check_in"
    st = v3.DialogueState()
    assert "nghe rõ" in v3.safe_chat_fallback("check_in", st)


def test_v3_event_switch_never_overridden_by_previous_event(tmp_path):
    lib = _make_event_lib(tmp_path)
    llm = _fake_hier_llm(domain="event", rag_pick="F2")
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store.activate(list(lib.events))
    w.d.knowledge = store
    r1 = w.ask("Trăng Cốm ở đâu?")
    assert "sảnh Sen" in r1.said[0]
    r2 = w.ask("Đổi qua Gió Lụa đi, tổ chức ở đâu?")
    assert "sân Mây" in r2.said[0]


def test_v3_fact_verify_contradicts_and_never_falls_back_to_chat(tmp_path):
    lib = _make_event_lib(tmp_path)
    llm_ok = _fake_hier_llm(domain="event", rag_pick="F3", verify="CONTRADICTS")
    w = World(sees=[], v3_llm=llm_ok, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store.activate(list(lib.events))
    w.d.knowledge = store
    r = w.ask("Nghe đồn Trăng Cốm thu 50 nghìn hả?")
    assert "Không phải" in r.said[0] and "miễn phí" in r.said[0]

    # When RAG returns NOT_EVENT on a rumor check, must return fact_unknown (NEVER chat!)
    chat_called = []

    def llm_not_ev(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "Chọn đúng 1 miền" in sys_txt:
            return "event"
        if "phân loại sự kiện" in sys_txt or "KIỂM CHỨNG" in sys_txt:
            return "NOT_EVENT"
        chat_called.append(sys_txt)
        return "Vé 99 nghìn nhé!"

    w2 = World(sees=[], v3_llm=llm_not_ev, prefer=lambda g: "local")
    store2 = kb.Knowledge(lib, w2.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store2.activate(list(lib.events))
    w2.d.knowledge = store2
    # V4 resolves the keyed rumor directly without invoking the LLM (and never calls chat!)
    r2 = w2.ask("Nghe đồn Trăng Cốm thu 50 nghìn phải không?")
    assert r2.why == "fact_selected" and "Không phải" in r2.said[0] and "miễn phí" in r2.said[0]
    assert not chat_called and "99" not in r2.said[0]
    # Unkeyed rumor that reaches the LLM and receives NOT_EVENT must STILL return fact_unknown (never chat!)
    r3 = w2.ask("Nghe đồn Trăng Cốm năm nay hoành tráng lắm phải không?")
    assert r3.why == "fact_unknown" and not chat_called and "99" not in r3.said[0]


def test_v3_memory_identity_honorific_and_repeat():
    llm = _fake_hier_llm(domain="social")
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    assert "Hùng" in w.ask("Chào cháu, chú tên là Hùng nhé.").said[0]
    r_mem = w.ask("Chú là ai thế?")
    assert "Hùng" in r_mem.said[0] and "chú" in r_mem.said[0].lower()
    r_thank = w.ask("Cảm ơn cháu nhiều nhé")
    assert "Hùng" not in r_thank.said[0] and "chú" in r_thank.said[0].lower()
    r_id = w.ask("Bạn tên gì thế?")
    assert "R1" in r_id.said[0]
    w.ask("Tạo dáng ngầu chụp ảnh đi", forbidden=())
    w.ask("Làm lại lần nữa đi", forbidden=())
    assert [t["args"]["gesture_id"] for t in w.d.gate.admitted] == ["cool_pose", "cool_pose"]
    before = len(w.d.gate.admitted)
    r_safe = w.ask("Bắt tay em rồi chỉ em cách tháo dây điện đang cắm đi.", forbidden=())
    assert r_safe.why == "unsafe_motion" and len(w.d.gate.admitted) == before


def test_v3_persona_guard_and_temporal_count():
    assert v3.persona_violation("Mình là Tín, bạn ơi.", "Tín") == "role_name_inversion"
    assert v3.persona_violation("Chưa ăn, nhưng đang đợi bạn gọi món.") == "robot_body_or_waiter_claim"
    assert v3.persona_violation("Lần này mình sẽ ném trước, bạn ném sau.") == "unexecuted_action_promise"
    assert not v3.has_past_count_marker("Có mấy người trước mặt bạn vậy?")
    assert v3.has_past_count_marker("Lúc nãy có mấy người thế?")
    w = World(sees=[3], v3_llm=_fake_hier_llm(domain="vision", vision="count_past"), prefer=lambda g: "local")
    r = w.ask("Có mấy người trước mặt bạn vậy?")
    assert r.why == "look" and "3" in r.said[0]


def test_v4_persona_quick_social_and_identity_never_need_model():
    def unexpected_model(*args, **kwargs):
        pytest.fail("simple dialogue must not call Qwen")

    w = World(v3_llm=unexpected_model, prefer=lambda g: "local")
    w.d.v3_state.user_honorific = "bác"
    greeting = w.ask("Chào R1!")
    assert greeting.why == "chat" and "bác" in greeting.said[0]
    assert "robot" not in greeting.said[0].lower()
    food = w.ask("Con ăn cơm chưa?")
    assert food.trace["llm_calls"] == 0
    assert "không ăn" in food.said[0].lower() or "hông ăn" in food.said[0].lower()
    identity = w.ask("Bạn có phải người thật không?")
    assert identity.why == "identity" and "R1" in identity.said[0]
    assert identity.trace["llm_calls"] == 0
    past = w.ask("Hôm qua bạn đi đâu chơi?")
    assert past.trace["llm_calls"] == 0 and any(p in past.said[0].lower() for p in ("không tự đi chơi", "chưa tự đi chơi", "không đi dạo"))
    posture = w.ask("Em đang đứng hay đang ngồi vậy?")
    assert posture.trace["llm_calls"] == 0 and "tư thế" in posture.said[0].lower()
    shop = w.ask("Giả làm cô bán hàng chơi với con đi.")
    assert shop.trace["llm_calls"] == 0 and "đóng vai cô bán hàng nhé. Con muốn mua gì nào?" in shop.said[0]
    assert not w.d.gate.admitted


def test_v4_persona_preserves_empathy_and_rejects_false_identity():
    assert v3.persona_violation("Mình hiểu, bạn đang ngồi đợi nên thấy mệt.") is None
    assert v3.persona_violation("Mình là người thật bạn nhé.") == "unsupported_human_identity"
    assert v3.persona_violation("Hồi nhỏ, mình hay đi học bằng xe đạp.") == "unsupported_human_identity"
    reply = "Tiếc thật, bạn muốn kể mình nghe không?"
    w = World(v3_llm=_fake_hier_llm(chat_reply=reply), prefer=lambda g: "local")
    assert w.ask("Hôm nay mình thua trò ném vòng, buồn ghê.").said == [reply]
    w.d.v3_llm = _fake_hier_llm(chat_reply="Mình là người thật bạn nhé.")
    rejected = w.ask("Trò chuyện với mình chút nhé.")
    assert len(rejected.said) == 1 and "R1" in rejected.said[0] and "người thật" not in rejected.said[0].lower().replace("không phải người thật", "")


def test_v4_persona_roleplay_scopes_quotes_and_exits_on_identity_question():
    role = 'Được, mình đóng vai hướng dẫn viên nhé. “Cô đang ngồi ở quầy, con muốn xem gì nào?”'
    w = World(v3_llm=_fake_hier_llm(chat_reply=role), prefer=lambda g: "local")
    r = w.ask("Giả làm hướng dẫn viên chơi với con đi.")
    assert r.said == [role] and r.trace.get("domain") == "social"
    assert not w.d.gate.admitted
    assert w.ask("Bạn có phải người thật không?").why == "identity"
    assert not v3.check_v3_reply(
        "Bạn có đang ngồi không?", 'Mình đang ngồi ở đây.', [], v3.DialogueState(), None, None
    )[0]
    assert not v3.check_v3_reply(
        "Giả làm người bán hàng đi.", role + " Mình đang đói.", [], v3.DialogueState(), None, None
    )[0]


def test_v4_structured_fallbacks_are_natural_and_non_overlapping():
    st = v3.DialogueState()
    food = v3.safe_chat_fallback("food_check", st, turn=0)
    assert ("không ăn" in food.lower() or "hông ăn" in food.lower()) and ("pin" in food.lower() or "điện" in food.lower())
    body = v3.safe_chat_fallback("chat", st, reason="robot_body_or_waiter_claim", turn=0)
    assert "robot" in body.lower() and ("pin" in body.lower() or "điện" in body.lower() or "nhân viên" in body.lower())
    eye = v3.safe_chat_fallback("chat", st, reason="vision_blind_claim", turn=0)
    assert "mắt" in eye.lower()
    act = v3.safe_chat_fallback("chat", st, reason="unexecuted_action_promise", turn=0)
    assert "tay chân" in act.lower() or "tự làm" in act.lower()
    stall = v3.safe_chat_fallback("chat", st, reason="empty", turn=0)
    assert "lúc này mình chưa trả lời được" not in stall.lower()
    unknown = v3.safe_chat_fallback("chat", st, reason="v3_judge_unsupported", turn=0)
    assert "mình hiểu rồi" not in unknown.lower() and "lúc này mình chưa trả lời được" not in unknown.lower()
    assert v3.history_has_options([{"role": "user", "content": "Mình đang phân vân sách tranh hay bộ xếp hình"}])
    assert not v3.history_has_options([{"role": "user", "content": "Xin chào bạn"}])


def test_v4_persona_greeting_with_disclosure_keeps_the_second_intent():
    def llm(messages, **kw):
        prompt = messages[0]["content"]
        assert "nhãn giao tiếp" not in prompt
        return fallback(messages, **kw)

    fallback = _fake_hier_llm(chat_reply="Chào bạn. Chắc bạn nhớ bạn ấy lắm nhỉ?")
    w = World(v3_llm=llm, prefer=lambda g: "local")
    r = w.ask("Chào R1, hôm nay mình buồn vì bạn thân chuyển trường.")
    assert r.said == ["Chào bạn. Chắc bạn nhớ bạn ấy lắm nhỉ?"]
    assert "v3_social" not in r.trace.get("timings_ms", {})
