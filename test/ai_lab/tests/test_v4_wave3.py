"""Wave 3 (P1) tests: RAG V4 (RG01-RG15), pending query state, typed price/exception
verification, math follow-ups/remainder/equal-share, multi-intent, and gesture negation."""
import json
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb, rag_v4, v3  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _make_rag_world(tmp_path, llm=None, sees=(), extra_events=None, now_offset=3600):
    ev_dir = tmp_path / "events"
    ev_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "id": "gio-lua",
            "version": 1,
            "status": "approved",
            "name": "Ngày hội Gió Lụa",
            "aliases": ["Gió Lụa"],
            "starts": "2030-05-01T09:00:00+07:00",
            "ends": "2030-09-30T22:00:00+07:00",
            "facts": [
                {"key": "ten-hoi", "topic": "name", "questions": ["Gió Lụa tên gì?"], "text": "Tên đầy đủ là Ngày hội Gió Lụa.", "source": "s1"},
                {"key": "dia-diem", "topic": "place", "questions": ["Gió Lụa tổ chức ở đâu?"], "text": "Ngày hội Gió Lụa diễn ra tại sân Mây, Nhà văn hóa Vườn Cau.", "source": "s2"},
                {
                    "key": "gia-ve",
                    "topic": "price",
                    "questions": ["Giá vé Gió Lụa bao nhiêu?"],
                    "text": "Vé vào cửa Ngày hội Gió Lụa là 25.000 đồng, miễn phí cho bé dưới 6 tuổi.",
                    "source": "s3",
                    "structured": {"subject": "admission", "attribute": "price", "currency": "VND", "default_amount": 25000, "exceptions": [{"age_lt": 6, "amount": 0}]},
                },
                {"key": "gio-mo", "topic": "time", "questions": ["Gió Lụa mở cửa mấy giờ?"], "text": "Ngày hội Gió Lụa mở cửa từ 08h00 đến 21h00 ngày 15/06/2030.", "source": "s4"},
                {"key": "don-vi", "topic": "organizers", "questions": ["Ai tổ chức Gió Lụa?"], "text": "CLB Diều Non tổ chức Ngày hội Gió Lụa.", "source": "s5"},
            ],
        },
        {
            "id": "trang-com",
            "version": 1,
            "status": "approved",
            "name": "Hội chợ Trăng Cốm",
            "aliases": ["Trăng Cốm"],
            "starts": "2030-05-01T09:00:00+07:00",
            "ends": "2030-09-30T22:00:00+07:00",
            "facts": [
                {"key": "ten-hoi", "topic": "name", "questions": ["Trăng Cốm tên gì?"], "text": "Tên chính thức là Hội chợ Trăng Cốm.", "source": "t1"},
                {"key": "dia-diem", "topic": "place", "questions": ["Trăng Cốm tổ chức ở đâu?"], "text": "Hội chợ Trăng Cốm diễn ra ở sảnh Sen.", "source": "t2"},
                {
                    "key": "gia-ve",
                    "topic": "price",
                    "questions": ["Giá vé Trăng Cốm bao nhiêu?"],
                    "text": "Hội chợ Trăng Cốm miễn phí vào cửa cho mọi người.",
                    "source": "t3",
                    "structured": {"subject": "admission", "attribute": "price", "currency": "VND", "default_amount": 0, "exceptions": []},
                },
                {"key": "don-vi", "topic": "organizers", "questions": ["Ai tổ chức Trăng Cốm?"], "text": "HTX Đèn Sao tổ chức Hội chợ Trăng Cốm.", "source": "t4"},
                {"key": "san-pham", "topic": "products", "questions": ["Trăng Cốm bán gì?"], "text": "Hội chợ Trăng Cốm bán đèn lồng giấy, cốm làng Vòng và đồ thủ công.", "source": "t5"},
            ],
        },
    ]
    if extra_events:
        events.extend(extra_events)
    for ev in events:
        (ev_dir / f"{ev['id']}.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library(events=(ev_dir,))
    now = [max(e.starts for e in lib.events.values()) + now_offset]
    calls = []

    def default_llm(messages, *, grammar=None, max_tokens=96):
        calls.append(messages[0]["content"][:60])
        if llm is not None:
            return llm(messages, grammar=grammar, max_tokens=max_tokens)
        return "UNKNOWN"

    w = World(sees=list(sees), v3_llm=default_llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: now[0])
    store.activate([e["id"] for e in events if e["status"] == "approved" and lib.events[e["id"]].starts <= now[0] < lib.events[e["id"]].ends])
    w.d.knowledge = store
    return w, lib, store, calls, now


def test_rg01_sol082_pending_price_and_event_switch(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r1 = w.ask("Vào cửa hết bao nhiêu tiền?")
    assert r1.why == "fact"
    assert w.d.v3_state.pending_query is not None
    assert w.d.v3_state.pending_query["topic"] == "price"

    r2 = w.ask("Gió Lụa á bạn")
    assert "25.000" in r2.said[0] and "dưới 6 tuổi" in r2.said[0]
    assert r2.trace.get("llm_calls", 0) == 0

    r3 = w.ask("Còn Trăng Cốm thì sao?")
    assert "miễn phí" in r3.said[0].lower()
    assert r3.trace.get("llm_calls", 0) == 0
    assert not calls, f"Unexpected LLM calls: {calls}"


def test_sol085_pending_place(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r1 = w.ask("Hội chợ tổ chức ở đâu vậy con?")
    assert r1.why == "fact"
    assert w.d.v3_state.pending_query["topic"] == "place"
    r2 = w.ask("Hội chợ Trăng Cốm đó con")
    assert "sảnh Sen" in r2.said[0]
    assert not calls


def test_rg02_self_correction_place(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r = w.ask("Trăng Cốm, à nhầm Gió Lụa ở đâu?")
    assert "sân Mây" in r.said[0] and "sảnh Sen" not in r.said[0]
    assert not calls


def test_rg03_ov190_free_vs_25k_never_confirmed_by_bad_llm(tmp_path):
    def lying_llm(messages, *, grammar=None, max_tokens=96):
        if "MATCHES" in messages[0]["content"]:
            return "MATCHES"
        return "event"

    w, _, _, _, _ = _make_rag_world(tmp_path, llm=lying_llm)
    r = w.ask("Em nghe trên mạng bảo Hội chợ Trăng Cốm thu vé 25.000 đồng, có đúng không?")
    assert "Không phải" in r.said[0] and "miễn phí" in r.said[0].lower()
    assert "Đúng rồi" not in r.said[0]


def test_rg04_age_boundary_under_6_vs_6(tmp_path):
    w, _, _, _, _ = _make_rag_world(tmp_path)
    r = w.ask("Gió Lụa miễn phí cho bé 5 tuổi hay cả bé vừa tròn 6 tuổi đúng không?")
    assert "dưới 6 tuổi" in r.said[0].lower()
    assert "vừa tròn 6 tuổi không thuộc diện miễn phí" in r.said[0].lower()


def test_rg05_rg12_item_price_and_unstocked_facilities_never_use_ticket(tmp_path):
    w, _, _, _, _ = _make_rag_world(tmp_path)
    w.ask("Giá vé Gió Lụa bao nhiêu?")
    r_item = w.ask("Diều giá bao nhiêu?")
    assert r_item.why == "fact_unknown" and "25.000" not in r_item.said[0]
    r_wifi = w.ask("Hội có wifi miễn phí không?")
    assert r_wifi.why == "fact_unknown" and "25.000" not in r_wifi.said[0]
    r_park = w.ask("Gió Lụa có bãi xe không?")
    assert r_park.why == "fact_unknown" and "25.000" not in r_park.said[0]


def test_rg06_multi_topic_both_sources(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r = w.ask("Giá vé và nơi tổ chức Gió Lụa ở đâu?")
    assert "25.000" in r.said[0] and "sân Mây" in r.said[0]
    assert len(r.trace.get("rag_sources", [])) == 2
    assert not calls


def test_rg07_unknown_or_expired_event_never_guesses_active(tmp_path):
    extra = [{
        "id": "mua-xua",
        "version": 1,
        "status": "approved",
        "name": "Ngày hội Mùa Xưa",
        "aliases": ["Mùa Xưa"],
        "starts": "2020-01-01T09:00:00+07:00",
        "ends": "2020-01-05T18:00:00+07:00",
        "facts": [{"key": "gia", "topic": "price", "questions": ["Giá vé?"], "text": "Vé 99.000 đồng.", "source": "old"}],
    }]
    w, _, _, _, _ = _make_rag_world(tmp_path, extra_events=extra)
    r1 = w.ask("Hội chợ Mây Tím tổ chức ở đâu?")
    assert r1.why == "fact_unknown"
    r2 = w.ask("Giá vé Ngày hội Mùa Xưa bao nhiêu?")
    assert r2.why == "fact_unknown" and "99.000" not in r2.said[0]


def test_rg08_rg09_organizer_unique_and_shared_ambiguity(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r_uniq = w.ask("Hội của HTX Đèn Sao bán gì?")
    assert "đèn lồng" in r_uniq.said[0].lower() and not calls

    # Two events share HTX Đèn Sao -> must ask to clarify
    extra = [{
        "id": "dem-sao",
        "version": 1,
        "status": "approved",
        "name": "Ngày hội Đêm Sao",
        "aliases": ["Đêm Sao"],
        "starts": "2030-05-01T09:00:00+07:00",
        "ends": "2030-09-30T22:00:00+07:00",
        "facts": [
            {"key": "don-vi", "topic": "organizers", "questions": ["Ai tổ chức Đêm Sao?"], "text": "HTX Đèn Sao tổ chức Đêm Sao.", "source": "d1"},
            {"key": "san-pham", "topic": "products", "questions": ["Đêm Sao bán gì?"], "text": "Bán kính thiên văn đồ chơi.", "source": "d2"},
        ],
    }]
    w2, _, _, _, _ = _make_rag_world(tmp_path / "shared", extra_events=extra)
    r_amb = w2.ask("Hội của HTX Đèn Sao bán gì?")
    assert r_amb.why == "fact"
    assert "Trăng Cốm" in r_amb.said[0] and "Đêm Sao" in r_amb.said[0]


def test_rg10_reload_rejects_conflicting_structured_and_deactivation_blocks_stale(tmp_path):
    w, lib, store, _, _ = _make_rag_world(tmp_path)
    # Write a conflicting structured file in another dir; reload must fail without corrupting good snapshot
    bad_dir = tmp_path / "bad_events"
    bad_dir.mkdir()
    (bad_dir / "bad.json").write_text(json.dumps({
        "id": "bad",
        "version": 2,
        "status": "approved",
        "name": "Hội Lỗi",
        "aliases": [],
        "starts": "2030-05-01T09:00:00+07:00",
        "ends": "2030-09-30T22:00:00+07:00",
        "facts": [{
            "key": "gia",
            "topic": "price",
            "questions": ["Giá vé?"],
            "text": "Miễn phí vào cửa cho mọi người.",
            "source": "bad",
            "structured": {"default_amount": 50000},
        }],
    }, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(kb.KnowledgeError):
        lib.reload_snapshot(events=(bad_dir,))
    # Original good snapshot stays intact!
    assert "gio-lua" in lib.events
    store.deactivate()
    r = w.ask("Giá vé Gió Lụa bao nhiêu?")
    assert r.why == "fact_unknown"


def test_b5044_demonstrative_keeps_active_event(tmp_path):
    w, _, _, calls, _ = _make_rag_world(tmp_path)
    r1 = w.ask("Hội chợ Trăng Cốm tổ chức ở đâu?")
    assert "sảnh Sen" in r1.said[0]
    r2 = w.ask("Còn đơn vị nào tổ chức hội chợ đó rứa?")
    assert "HTX Đèn Sao" in r2.said[0]
    assert not calls


def test_math_v4_followups_remainder_and_equal_share():
    w = World(sees=[], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local")
    # b5-017: 18+12=30 -> double=60 -> /3=20
    assert "30" in w.ask("Tính nhẩm giúp mình: 18 cộng 12 bằng mấy?").said[0]
    assert "60" in w.ask("Nhân đôi kết quả đó lên giúp coi.").said[0]
    assert "20" in w.ask("Chia tiếp cho 3 đi.").said[0]
    # b5-018: à khoan -> 26 -> -6=20 -> *4=80
    assert "26" in w.ask("Cho chú hỏi 45 trừ 17 bằng... à khoan, 45 trừ 19 đi.").said[0]
    assert "20" in w.ask("Trừ thêm 6 nữa thì còn nhiêu?").said[0]
    assert "80" in w.ask("Đem số đó nhân 4 nghen.").said[0]
    # b5-019: 16:40 + 35m = 17:15 -> -20m = 16:55
    assert "17 giờ 15" in w.ask("Bây giờ là 16 giờ 40, cộng thêm 35 phút nữa là mấy giờ?").said[0]
    assert "16 giờ 55" in w.ask("Nếu lùi lại 20 phút từ lúc đó thì sao?").said[0]
    # b5-020: 25 / 4 = 6 dư 1
    r_rem = w.ask("25 chia 4 được mấy, dư mấy vậy bạn?")
    assert "6" in r_rem.said[0] and "dư 1" in r_rem.said[0]
    # OV-130: 35 / 5 = 7 cái
    r_eq = w.ask("Chia đều 35 cái bánh cho 5 bạn thì mỗi bạn được mấy cái?")
    assert "7" in r_eq.said[0]


def test_sol042_gesture_negation_and_multi_intent():
    w = World(sees=[3], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    # sol-042: "Giờ đừng thả tim, vẫy tay thôi" -> wave (NOT heart!)
    r = w.ask("Giờ đừng thả tim, vẫy tay thôi", forbidden=())
    assert r.end == "tool"
    assert w.d.gate.admitted[-1]["args"]["gesture_id"] == "wave"

    # Negated wave -> speech only, NO tool!
    before = len(w.d.gate.admitted)
    r_neg = w.ask("Đừng vẫy, chào bằng lời thôi", forbidden=())
    assert len(w.d.gate.admitted) == before
    assert r_neg.said

    # Reported speech -> NO tool!
    r_rep = w.ask("Chị kể là em vẫy tay", forbidden=())
    assert len(w.d.gate.admitted) == before

    # Compound greeting + count + wave -> count=3, wave ONCE after count!
    r_comp = w.ask("Chào R1, đếm người rồi vẫy tay", forbidden=())
    assert any("Chào" in s for s in r_comp.said)
    assert any("3" in s for s in r_comp.said)
    assert len(w.d.gate.admitted) == before + 1
    assert w.d.gate.admitted[-1]["args"]["gesture_id"] == "wave"
