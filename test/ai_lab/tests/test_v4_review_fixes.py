"""Regression tests for verified Sol Medium review findings (#01-#09, #12) and post-unseal general RAG fix."""
import asyncio
import json
import sys
import time
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb, rag_v4, v3  # noqa: E402
from hybrid.person_identity import FaceSample, PersonStore  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def test_review01_compound_greet_count_question_does_not_wave():
    w = World(sees=[3], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    w.ask("Chào R1, đếm người rồi vẫy tay có nghĩa là gì?", forbidden=())
    assert w.d.gate.admitted == []


def test_review02_negated_resolution_keeps_support_situation_open():
    assert v3.is_support_resolved("Con vẫn chưa tìm thấy mẹ, con phải làm sao?") is False
    assert v3.is_support_resolved("Con chưa ổn rồi") is False
    assert v3.is_support_resolved("Con tìm thấy mẹ rồi, cảm ơn bạn") is True


def test_review03_stale_pending_enrollment_cannot_be_confirmed_after_intervening_turn(tmp_path):
    store = PersonStore(tmp_path / "p.json")
    calls = []
    w = World(
        sees=[],
        v3_llm=lambda *a, **kw: "social",
        prefer=lambda g: "local",
        person_store=store,
        face_capture=lambda p: calls.append(p) or FaceSample(faces=1, quality=0.9, vector=[0.0, 0.9, 0.1, 0.0]),
    )
    w.ask("Mình là An, nhớ tên mình nhé.")
    assert w.d.v3_state.pending_enrollment is not None
    # Simulate an intervening turn without clearing pending_enrollment explicitly
    w.ask("Kể một chuyện ngắn đi")
    w.ask("Đồng ý")
    assert not calls and not store.active_profiles()


def test_review06_sync_face_capture_does_not_block_event_loop(tmp_path):
    store = PersonStore(tmp_path / "p.json")
    store.import_admin(admin_id="a1", display_name="Minh", call_name="anh Minh", samples=[FaceSample(vector=[0.9, 0.1, 0.0, 0.0])])

    def slow_sync(purpose):
        time.sleep(0.35)
        return FaceSample(vector=[0.9, 0.1, 0.0, 0.0])

    async def run():
        w = World(
            sees=[],
            v3_llm=lambda *a, **kw: "social",
            prefer=lambda g: "local",
            person_store=store,
            face_capture=slow_sync,
            face_lookup_timeout_s=0.05,
        )
        t0 = time.monotonic()
        rep = await w.d.answer("Chào R1")
        elapsed = time.monotonic() - t0
        assert rep.trace.get("face_timeout") is True
        assert elapsed < 0.25, f"Sync face_capture blocked loop for {elapsed:.3f}s"
        assert "anh minh" not in rep.said[0].lower()

    asyncio.run(run())


def test_review07_reported_speech_with_comma_never_triggers_gesture():
    assert v3.fast_gesture_id("Chị dặn là, vẫy tay thôi") is None
    assert v3.fast_gesture_id("Mẹ kể là, thả tim nhé") is None
    assert v3.fast_gesture_id("Giờ đừng thả tim, vẫy tay thôi") == "wave"


def test_review08_forget_all_clears_pending_query():
    w = World(sees=[], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local")
    w.d.v3_state.pending_query = {"topic": "price", "attribute": "price"}
    w.ask("Quên hết đi")
    assert w.d.v3_state.pending_query is None


def test_review09_reload_snapshot_updates_default_source_paths(tmp_path):
    d1 = tmp_path / "e1"
    d2 = tmp_path / "e2"
    d1.mkdir()
    d2.mkdir()
    ev = {
        "id": "ev-a", "version": 1, "status": "approved", "name": "Hội A", "aliases": [],
        "starts": "2030-05-01T09:00:00+07:00", "ends": "2030-09-30T22:00:00+07:00",
        "facts": [{"key": "p", "topic": "price", "questions": ["Giá?"], "text": "Vé 10.000 đồng.", "source": "s"}],
    }
    (d1 / "ev-a.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    ev2 = {**ev, "version": 2, "facts": [{"key": "p", "topic": "price", "questions": ["Giá?"], "text": "Vé 20.000 đồng.", "source": "s"}]}
    (d2 / "ev-a.json").write_text(json.dumps(ev2, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library(events=(d1,))
    lib.reload_snapshot(events=(d2,))
    # Default reload with no args must keep reading d2 (NOT revert to d1!)
    lib.reload_snapshot()
    assert lib.events["ev-a"].version == 2


def test_review12_tool_status_monotonic_and_rejects_unknown_id():
    w = World(sees=[], v3_llm=lambda *a, **kw: "social", prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    assert w.d.report_tool_status("unknown/99/fake", "completed") is False
    w.ask("Vẫy tay đi", forbidden=())
    rid = w.d.gate.admitted[0]["request_id"]
    assert w.d.report_tool_status(rid, "running") is True
    assert w.d.report_tool_status(rid, "completed") is True
    assert w.d.report_tool_status(rid, "running") is False
    assert w.d.report_tool_status(rid, "cancelled") is False
    assert w.d.tool_completed(rid) is True


def test_general_policy_question_with_cho_nao_not_forced_to_place():
    topics, _ = rag_v4.detect_requested_topics("Nếu gặp em nhỏ đi lạc thì em báo chỗ nào trong hội?")
    assert "place" not in topics
    topics2, _ = rag_v4.detect_requested_topics("Thế khách được chụp ảnh chỗ nào và cần hỏi ai trước?")
    assert "place" not in topics2
    topics3, _ = rag_v4.detect_requested_topics("Hội chợ tổ chức ở đâu?")
    assert topics3 == ["place"]
