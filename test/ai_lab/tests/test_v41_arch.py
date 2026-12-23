"""V4.1 architectural regression tests:
- Sol review #10: multi_direct per-fact verification & dropped-fact reporting
- Sol review #11: unified turn deadline budget covering classify_safety, classify_social, check_v3_reply + llm_attempts/timeouts
- Sol review #13: unified past-observation logic across Tier-1 and Tier-3 vision fallback
- Sol review #14: strict separation of pending_query vs last_topic (no bleed into explicit new topic; which_event overwrites pending)
- Root cause A: true Unicode uppercase VI_UPPER (fixes Vietnamese lowercase accented false proper-noun hits)
- Root cause A: BM25 cross-check prevents generic 'place'/'time' from overriding higher-scoring sub-entity facts
- Root cause E: event capacity phrasing ('người thứ mấy', 'đủ một buổi') and 'ai đứng ra tổ chức'
"""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb, rag_v4, v3  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _make_rich_event_world(tmp_path, llm=None, *, active_only=None, turn_budget_s=None):
    ev_dir = tmp_path / "events"
    ev_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "id": "hoi-may-xanh",
            "version": 1,
            "status": "approved",
            "name": "Hội Mây Xanh",
            "aliases": ["Mây Xanh"],
            "starts": "2030-05-01T09:00:00+07:00",
            "ends": "2030-09-30T22:00:00+07:00",
            "facts": [
                {"key": "dia-chi", "topic": "place", "questions": ["Hội Mây Xanh ở đâu?"], "text": "Hội diễn ra tại Sân Gió, số 10 đường Tre.", "source": "s1"},
                {"key": "gia-ve", "topic": "price", "questions": ["Giá vé Hội Mây Xanh?"], "text": "Vé vào cửa Hội Mây Xanh là 30.000 đồng.", "source": "s2", "structured": {"default_amount": 30000}},
                {"key": "gio-mo", "topic": "time", "questions": ["Mở cửa mấy giờ?"], "text": "Mở cửa từ 08:00 đến 18:00.", "source": "s3"},
                {"key": "ban-to-chuc", "topic": "organizers", "questions": ["Ai tổ chức Hội Mây Xanh?"], "text": "HTX Tre Xanh tổ chức Hội Mây Xanh.", "source": "s4"},
                {"key": "ca-tre-em", "topic": "rules", "questions": ["Bé đi lạc báo chỗ nào?"], "text": "Bàn thông tin cạnh cổng B hỗ trợ trẻ đi lạc và gọi nhân viên.", "source": "s5"},
                {"key": "can-chup-anh", "topic": "rules", "questions": ["Chụp ảnh chỗ nào được?"], "text": "Khách chụp ảnh tại góc đèn cạnh cổng B và cần hỏi phép người trong hình.", "source": "s6"},
                {"key": "hoat-dong", "topic": "programme", "questions": ["Buổi làm thử lúc mấy giờ?"], "text": "Buổi làm thử xếp diều bắt đầu lúc 10:00 tại quầy số 4.", "source": "s7"},
                {"key": "suc-chua", "topic": "rules", "questions": ["Mỗi buổi nhận tối đa bao nhiêu người?"], "text": "Mỗi buổi xếp diều nhận tối đa 15 người.", "source": "s8"},
            ],
        },
        {
            "id": "hoi-nang-vang",
            "version": 1,
            "status": "approved",
            "name": "Hội Nắng Vàng",
            "aliases": ["Nắng Vàng"],
            "starts": "2030-05-01T09:00:00+07:00",
            "ends": "2030-09-30T22:00:00+07:00",
            "facts": [
                {"key": "dia-chi", "topic": "place", "questions": ["Hội Nắng Vàng ở đâu?"], "text": "Hội diễn ra tại Sảnh Nắng.", "source": "n1"},
                {"key": "gia-ve", "topic": "price", "questions": ["Giá vé Hội Nắng Vàng?"], "text": "Hội Nắng Vàng miễn phí vào cửa.", "source": "n2", "structured": {"default_amount": 0}},
                {"key": "gio-mo", "topic": "time", "questions": ["Mở cửa mấy giờ?"], "text": "Mở cửa từ 09:00 đến 20:00.", "source": "n3"},
            ],
        },
    ]
    for ev in events:
        if active_only is not None and ev["id"] not in active_only:
            continue
        (ev_dir / f"{ev['id']}.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library(events=(ev_dir,))
    now = max(e.starts for e in lib.events.values()) + 3600
    w = World(sees=[], v3_llm=llm or (lambda *a, **kw: "UNKNOWN"), prefer=lambda g: "local")
    if turn_budget_s is not None:
        w.d.turn_budget_s = turn_budget_s
    store = kb.Knowledge(lib, w.ledger, lambda: now)
    store.activate(list(lib.events))
    w.d.knowledge = store
    return w, lib, store


def test_unicode_lowercase_accented_never_treated_as_proper_noun(tmp_path):
    """Sole-event lookup must NOT fail with unknown_proper_name on lowercase Vietnamese words ('đã qua', 'danh sách đồ')."""
    w, lib, store = _make_rich_event_world(tmp_path, active_only={"hoi-may-xanh"})
    res = rag_v4.retrieve_candidates(
        lib.rag_index,
        "Em ghi thêm danh sách đồ đã qua chọn ở giờ mở cửa nhé",
        store.active_event_ids(),
    )
    assert res.reason != "unknown_proper_name"


def test_bm25_prevents_generic_place_overriding_specific_policy_fact(tmp_path):
    """Generic 'ở đâu'/'chỗ nào'/'mấy giờ' must NOT force venue address when a sub-entity fact scores clearly higher."""
    w, lib, store = _make_rich_event_world(tmp_path)
    # Use a novel phrasing NOT in any hard-coded keyword list (e.g. 'bàn thông tin' / 'xếp diều')
    res1 = rag_v4.retrieve_candidates(
        lib.rag_index,
        "Ở Hội Mây Xanh bàn thông tin trẻ lạc nằm chỗ nào?",
        store.active_event_ids(),
        active_event_id="hoi-may-xanh",
    )
    got1 = {f.key for _, f in res1.facts}
    assert "ca-tre-em" in got1 and res1.reason != "typed_topic_direct"

    res2 = rag_v4.retrieve_candidates(
        lib.rag_index,
        "Buổi xếp diều bắt đầu lúc mấy giờ ở quầy nào?",
        store.active_event_ids(),
        active_event_id="hoi-may-xanh",
    )
    got2 = {f.key for _, f in res2.facts}
    assert "hoat-dong" in got2


def test_organizer_dung_ra_to_chuc_detected(tmp_path):
    w, _, _ = _make_rich_event_world(tmp_path)
    rep = w.ask("Ai đứng ra tổ chức Hội Mây Xanh vậy bạn?")
    assert "HTX Tre Xanh" in rep.said[0]
    assert rep.trace.get("llm_calls", 0) == 0


def test_review10_multi_direct_verifies_claims_and_reports_dropped_fact(tmp_path):
    w, lib, store = _make_rich_event_world(tmp_path)
    orig_post = store.post_fact_key

    def drop_place(fid, **kw):
        if fid.endswith("/dia-chi"):
            return None
        return orig_post(fid, **kw)

    store.post_fact_key = drop_place
    rep = w.ask("Hội Mây Xanh giá vé 50.000 đồng và tổ chức ở đâu, đúng không?")
    said = rep.said[0].lower()
    # Must verify the surviving price claim (50k vs 30k -> Không phải) AND explicitly report dropped missing part!
    assert "không phải" in said and "30.000" in said
    assert "chưa" in said or "còn lại" in said
    assert rep.why == "fact_selected"
    assert len(rep.trace.get("rag_sources", [])) == 1


def test_review11_unified_turn_budget_caps_social_safety_and_check(tmp_path):
    attempts = []

    def slow_llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        attempts.append(sys_txt[:25])
        if "Chọn đúng 1 miền" in sys_txt:
            return "social"
        time.sleep(0.35)
        return "chat"

    async def run():
        w = World(sees=[], v3_llm=slow_llm, prefer=lambda g: "local")
        w.d.turn_budget_s = 0.12
        t0 = time.monotonic()
        rep = await w.d.answer("Chuyện gì vui thế này bạn ơi?")
        elapsed = time.monotonic() - t0
        assert elapsed < 0.30, f"Turn budget violated: {elapsed:.3f}s"
        assert rep.trace.get("llm_attempts", 0) >= 2
        assert rep.trace.get("llm_timeouts", 0) >= 1
        assert rep.said

    asyncio.run(run())


def test_review13_past_previous_consistent_across_tier1_and_tier3_vision():
    def vision_past_llm(messages, *, grammar=None, max_tokens=96):
        s = messages[0]["content"]
        if "Chọn đúng 1 miền" in s:
            return "vision"
        if "câu hỏi hình ảnh" in s:
            return "count_past"
        return "count_now"

    w1 = World(sees=[3], v3_llm=vision_past_llm, prefer=lambda g: "local")
    w1.ask("Có mấy người trước mặt?")
    r_tier1 = w1.ask("Lần trước đếm mấy người?")

    w2 = World(sees=[3], v3_llm=vision_past_llm, prefer=lambda g: "local")
    w2.ask("Có mấy người trước mặt?")
    # Force Tier-3 vision count_past path (no count verb keyword)
    r_tier3 = w2.ask("Lần trước kết quả thế nào?")

    assert r_tier1.why == r_tier3.why == "past"
    assert "3" in r_tier1.said[0] and "3" in r_tier3.said[0]
    assert "mới đếm một lần" in r_tier1.said[0].lower()
    assert "mới đếm một lần" in r_tier3.said[0].lower()
    assert r_tier3.trace.get("camera_calls", 0) == 0


def test_review14_new_topic_does_not_inherit_last_topic_and_which_event_overwrites_pending(tmp_path):
    w, lib, store = _make_rich_event_world(tmp_path)
    seen_pending = []
    orig_ret = rag_v4.retrieve_candidates

    def spy_ret(*args, **kwargs):
        seen_pending.append(kwargs.get("pending"))
        return orig_ret(*args, **kwargs)

    rag_v4.retrieve_candidates = spy_ret
    try:
        # Establish active_event_id + last_topic='price'
        w.ask("Giá vé Hội Nắng Vàng?")
        assert w.d.v3_state.last_topic == "price"
        seen_pending.clear()
        # Explicit new attribute ('gửi xe ở đâu') must NOT receive stale pending='price'!
        w.ask("Còn Hội Mây Xanh gửi xe ở đâu?")
        assert seen_pending and seen_pending[0] is None, f"Stale pending leaked: {seen_pending}"

        # Stale pending_query must be replaced when a new which_event fires
        w.d.v3_state.active_event_id = None
        w.d.v3_state.pending_query = {"topic": "price", "subject": "admission", "attribute": "price"}
        w.ask("Mở cửa mấy giờ?")
        assert w.d.v3_state.pending_query is not None and w.d.v3_state.pending_query.get("topic") == "time"
    finally:
        rag_v4.retrieve_candidates = orig_ret
