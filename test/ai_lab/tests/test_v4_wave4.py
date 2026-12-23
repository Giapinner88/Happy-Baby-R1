"""Wave 4 (P1) tests: natural delta count wording, replay-audit fixes (b5-054/022/056/059,
sol-040/083/100/102), and zero-LLM speed optimizations without dropping verification."""
import json
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import dialogue, knowledge as kb, rag_v4, v3  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _make_world(tmp_path, llm=None):
    ev_dir = tmp_path / "events"
    ev_dir.mkdir(parents=True, exist_ok=True)
    for eid, name, place, price, org, prod in [
        ("gio-lua", "Ngày hội Gió Lụa", "sân Mây", "Vé 25.000 đồng.", "CLB Diều Non tổ chức.", "Bán diều."),
        ("trang-com", "Hội chợ Trăng Cốm", "sảnh Sen", "Hội chợ Trăng Cốm miễn phí vào cửa.", "HTX Đèn Sao tổ chức.", "Bán đèn lồng."),
    ]:
        (ev_dir / f"{eid}.json").write_text(json.dumps({
            "id": eid,
            "version": 1,
            "status": "approved",
            "name": name,
            "aliases": [name],
            "starts": "2030-05-01T09:00:00+07:00",
            "ends": "2030-09-30T22:00:00+07:00",
            "facts": [
                {"key": "place", "topic": "place", "questions": [f"{name} ở đâu?"], "text": f"{name} ở {place}.", "source": "s"},
                {"key": "price", "topic": "price", "questions": [f"Giá vé {name}?"], "text": price, "source": "s"},
                {"key": "org", "topic": "organizers", "questions": [f"Ai tổ chức {name}?"], "text": org, "source": "s"},
                {"key": "prod", "topic": "products", "questions": [f"{name} bán gì?"], "text": prod, "source": "s"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library(events=(ev_dir,))
    now = max(e.starts for e in lib.events.values()) + 3600
    w = World(sees=[], v3_llm=llm or (lambda *a, **kw: "social"), prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: now)
    store.activate(list(lib.events))
    w.d.knowledge = store
    return w


def test_b5054_greeting_with_khach_and_nay_gio_does_not_trigger_past_count():
    assert v3.resolve_observation_query("Chào buổi chiều nha, đứng đón khách nãy giờ có mệt không, đói chưa?", "người", "count_now") is None


def test_sol040_negated_gesture_only_returns_refusal():
    w = World(sees=[], v3_llm=lambda *a, **kw: "event", prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    r = w.ask("Đừng bắt tay nữa nha", forbidden=())
    assert r.why == "refusal"
    assert w.d.gate.admitted == []


def test_sol083_sol100_sol102_unstocked_facilities_never_return_wrong_fact(tmp_path):
    w = _make_world(tmp_path)
    assert w.ask("Trăng Cốm có quầy gửi đồ không?").why == "fact_unknown"
    r_car = w.ask("Trăng Cốm có chỗ đậu ô tô miễn phí chứ?")
    assert r_car.why == "fact_unknown" and "miễn phí vào cửa" not in r_car.said[0].lower()
    r_vol = w.ask("Xin địa chỉ đăng ký tình nguyện viên Trăng Cốm")
    assert r_vol.why == "fact_unknown" and "sảnh Sen" not in r_vol.said[0]


def test_b5022_clock_math_not_hijacked_by_rag(tmp_path):
    w = _make_world(tmp_path)
    r = w.ask("Hội chợ đóng cửa lúc 22 giờ kém 15, tới sớm trước đó 50 phút là mấy giờ nhỉ?")
    assert r.why == "sum" and "20 giờ 55" in r.said[0]


def test_b5056_b5059_non_event_not_turned_into_fact_unknown(tmp_path):
    calls = []

    def llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        calls.append(sys_txt[:25])
        if "Chọn đúng 1 miền" in sys_txt:
            return "event"
        if "phân loại sự kiện" in sys_txt:
            return "NOT_EVENT"
        if "Kiểm định viên" in sys_txt:
            return "SUPPORTED"
        return "Mình hiểu cảm giác của bạn mà, thử thêm lần nữa nhé!"

    w = _make_world(tmp_path, llm=llm)
    r1 = w.ask("Hôm nay con chơi trò ném vòng toàn hụt, buồn quá à.")
    assert r1.why == "chat" and "ban tổ chức" not in r1.said[0].lower()
    r2 = w.ask("Giờ chọn cái nào đây ta? Mình phân vân quá!")
    assert r2.why == "chat" and "ban tổ chức" not in r2.said[0].lower()


def test_natural_count_first_and_delta_wording():
    w = World(sees=[3], v3_llm=lambda *a, **kw: "vision", prefer=lambda g: "local")
    w2 = World(sees=[2], v3_llm=lambda messages, **kw: "count_now" if "hình ảnh" in messages[0]["content"] else "vision", prefer=lambda g: "local")
    r_first = w2.ask("Có mấy người trước mặt?")
    assert "2 người" in r_first.said[0] and "còn" not in r_first.said[0].lower() and "tinh mắt" not in r_first.said[0].lower()

    w3 = World(sees=[3], v3_llm=lambda messages, **kw: "count_now" if "hình ảnh" in messages[0]["content"] else "vision", prefer=lambda g: "local")
    w3.ask("Có mấy người trước mặt?")
    w3.sees = [2]
    r_drop = w3.ask("Còn bây giờ?")
    assert "còn" in r_drop.said[0].lower() and "2 người" in r_drop.said[0].lower()


def test_social_chat_skips_redundant_subclassifier():
    sub_calls = []

    def llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "nhãn giao tiếp" in sys_txt:
            sub_calls.append(1)
            return "chat"
        if "Chọn đúng 1 miền" in sys_txt:
            return "social"
        if "Kiểm định viên" in sys_txt:
            return "SUPPORTED"
        return "Mình hiểu mà, bạn đừng buồn nhé!"

    w = World(sees=[], v3_llm=llm, prefer=lambda g: "local")
    r = w.ask("Hôm nay mình buồn quá vì thi không tốt")
    assert r.why == "chat" and not sub_calls, "Should skip redundant classify_social call on clear chat"


def test_rag_typed_organizer_contradiction():
    msg = rag_v4.verify_claim_typed(
        "Thế ban tổ chức đúng là ai nhỉ, có phải Sở Công Thương không?",
        "Phiên chợ do Câu lạc bộ Làm Vườn Đô Thị Xanh đồng tổ chức.",
    )
    assert msg is not None and msg.startswith("Không phải đâu")
