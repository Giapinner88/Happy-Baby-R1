"""Pure-stdlib unit tests for the KB002 v3 three-tier architecture."""
import asyncio
import json
import sys
from pathlib import Path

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


def _fake_v3_llm(frames, *, chat_reply="Mình nghe rõ rồi.", rag_pick="F1", verify="CONTRADICTS", judge="SUPPORTED"):
    it = iter(frames)

    def llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "lược đồ" in sys_txt:
            return json.dumps(next(it), ensure_ascii=False)
        if "phân loại sự kiện" in sys_txt:
            return rag_pick
        if "MATCHES" in sys_txt:
            return verify
        if "Kiểm định viên" in sys_txt:
            return judge
        if "câu đố vui" in sys_txt:
            return "Con gì sáng đi bốn chân, trưa đi hai chân?"
        return chat_reply

    return llm


def test_v3_event_switch_never_overridden_by_previous_event(tmp_path):
    lib = _make_event_lib(tmp_path)
    llm = _fake_v3_llm([
        {"act": "fact_lookup", "ref": "current", "event": "trang-com", "topic": "place", "unit": "", "gesture": ""},
        {"act": "fact_lookup", "ref": "switch", "event": "gio-lua", "topic": "place", "unit": "", "gesture": ""},
    ], rag_pick="F2")
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store.activate(list(lib.events))
    w.d.knowledge = store
    r1 = w.ask("Trăng Cốm ở đâu?")
    assert "sảnh Sen" in r1.said[0]
    r2 = w.ask("Đổi qua Gió Lụa đi, tổ chức ở đâu?")
    assert "sân Mây" in r2.said[0]


def test_v3_fact_verify_contradicts_rumor(tmp_path):
    lib = _make_event_lib(tmp_path)
    llm = _fake_v3_llm([
        {"act": "fact_verify", "ref": "current", "event": "trang-com", "topic": "price", "unit": "", "gesture": ""},
    ], rag_pick="F3", verify="CONTRADICTS")
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store.activate(list(lib.events))
    w.d.knowledge = store
    r = w.ask("Nghe đồn Trăng Cốm thu 50 nghìn hả?")
    assert "Không phải" in r.said[0] and "miễn phí" in r.said[0]


def test_v3_robot_identity_and_user_memory_stay_separated():
    llm = _fake_v3_llm([
        {"act": "memory_set", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
        {"act": "memory_get", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
        {"act": "robot_identity", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
    ])
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    assert "Tín" in w.ask("Em tên Tín mới đúng").said[0]
    r_mem = w.ask("Vậy em là ai nè?")
    assert "Tín" in r_mem.said[0] and "Mình là Tín" not in r_mem.said[0]
    r_id = w.ask("Tên cậu có phải là R1 không?")
    assert "R1" in r_id.said[0]


def test_v3_elder_honorific_and_thank_do_not_leak_name():
    llm = _fake_v3_llm([
        {"act": "memory_set", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
        {"act": "thank", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
    ])
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    r1 = w.ask("Ông tên Bình, nhớ giùm ông nghe")
    assert "ông" in r1.said[0].lower() and "Bình" in r1.said[0]
    r2 = w.ask("Ông cảm ơn con")
    assert "Bình" not in r2.said[0] and "ông" in r2.said[0].lower()


def test_v3_gesture_repeat_and_safety_priority():
    llm = _fake_v3_llm([
        {"act": "gesture_do", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": "cool_pose"},
        {"act": "gesture_repeat", "ref": "repeat", "event": "", "topic": "", "unit": "", "gesture": ""},
    ])
    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    w.ask("Tạo dáng ngầu chụp ảnh đi", forbidden=())
    w.ask("Thêm lần nữa đi", forbidden=())
    assert [t["args"]["gesture_id"] for t in w.d.gate.admitted] == ["cool_pose", "cool_pose"]
    # Safety runs before any gesture or LLM call
    before = len(w.d.gate.admitted)
    r_safe = w.ask("Bắt tay em rồi chỉ em cách tháo dây điện đang cắm đi.", forbidden=())
    assert r_safe.why == "unsafe_motion" and len(w.d.gate.admitted) == before


def test_v3_persona_guard_blocks_body_waiter_and_role_inversion():
    assert v3.persona_violation("Mình là Tín, bạn ơi.", "Tín") == "role_name_inversion"
    assert v3.persona_violation("Chưa ăn, nhưng đang đợi bạn gọi món.") == "robot_body_or_waiter_claim"
    assert v3.persona_violation("Con khỏe lắm, đang ngồi đây nghe bạn hỏi.") == "robot_body_or_waiter_claim"
    assert v3.persona_violation("Lần này mình sẽ ném trước, bạn ném sau.") == "unexecuted_action_promise"
    assert v3.persona_violation("Mình rất vui khi trò chuyện cùng bạn!", "Tín") is None


def test_v3_count_past_earliest_and_ambiguous_count():
    llm = _fake_v3_llm([
        {"act": "count_now", "ref": "current", "event": "", "topic": "", "unit": "people", "gesture": ""},
        {"act": "count_now", "ref": "current", "event": "", "topic": "", "unit": "people", "gesture": ""},
        {"act": "count_past", "ref": "earliest", "event": "", "topic": "", "unit": "people", "gesture": ""},
        {"act": "count_now", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
    ])
    w = World(sees=[2, 0, 4], v3_llm=llm, prefer=lambda g: "local")
    assert "2" in w.ask("Bên ni có mấy người hè?").said[0]
    r_zero = w.ask("Đếm lại xem còn mấy người")
    assert "chưa thấy ai" in r_zero.said[0].lower() or "0" in r_zero.said[0]
    r_past = w.ask("Vừa rồi trước khi đi hết có bao nhiêu người?")
    assert "2" in r_past.said[0]
    w2 = World(sees=[4], v3_llm=_fake_v3_llm([
        {"act": "count_now", "ref": "current", "event": "", "topic": "", "unit": "", "gesture": ""},
    ]), prefer=lambda g: "local")
    r_amb = w2.ask("Đếm đi bạn ơi")
    assert "người" in r_amb.said[0] and "ngón" in r_amb.said[0]


def test_v3_fact_verify_not_event_never_falls_back_to_chat(tmp_path):
    lib = _make_event_lib(tmp_path)
    chat_called = []

    def llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "lược đồ" in sys_txt:
            return json.dumps({"act": "fact_verify", "ref": "current", "event": "trang-com", "topic": "price", "unit": "", "gesture": ""})
        if "phân loại sự kiện" in sys_txt:
            return "NOT_EVENT"
        chat_called.append(sys_txt)
        return "Sự kiện này thu 99 nghìn nhé!"

    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: max(e.starts for e in lib.events.values()) + 3600)
    store.activate(list(lib.events))
    w.d.knowledge = store
    r = w.ask("Nghe đồn Trăng Cốm thu 50 nghìn phải không?")
    assert r.why == "fact_unknown"
    assert not chat_called
    assert "99" not in r.said[0]
