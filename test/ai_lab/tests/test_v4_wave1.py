"""Wave 1 (P0) tests: memory forget/remember intent, unified new_person reset,
late-output cancellation, and safety/support situation persistence."""
import asyncio
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import v3  # noqa: E402
from hybrid.memory import Memory  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _llm(*, domain="social", social="chat", safety="refusal", chat="Mình nghe rõ rồi.", judge="SUPPORTED"):
    def fn(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "Chọn đúng 1 miền" in sys_txt:
            return domain
        if "nhãn giao tiếp" in sys_txt:
            return social
        if "cảnh báo an toàn" in sys_txt:
            return safety
        if "Kiểm định viên" in sys_txt:
            return judge
        return chat
    return fn


def test_dont_forget_keeps_name_and_next_turn_remembers():
    """sol-007: 'Đừng quên tên con nha' must keep Bo in memory for next turn."""
    w = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    r1 = w.ask("Con tên là Bo, nhớ con nhé")
    assert "Bo" in r1.said[0]
    assert w.memory_name() == "Bo"

    r2 = w.ask("Đừng quên tên con nha")
    assert "Bo" in r2.said[0]
    assert w.memory_name() == "Bo", f"Name was wiped on 'đừng quên': {w.memory_name()!r}"

    r3 = w.ask("Con tên gì?")
    assert "Bo" in r3.said[0]


def test_reported_speech_and_casual_forget_do_not_wipe_name():
    w = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    w.ask("Mình tên là An")
    assert w.memory_name() == "An"

    w.ask("Bạn ấy bảo quên tên mình đi")
    assert w.memory_name() == "An"

    w.ask("Ôi mình quên mất rồi")
    assert w.memory_name() == "An"

    w.ask("Mình tên gì?")
    assert w.memory_name() == "An"


def test_explicit_forget_name_with_honorific_and_storage_clause():
    w = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    w.ask("Chào cháu, ông tên là Minh")
    w.ask("Vẫy tay chào ông đi", forbidden=())
    assert w.memory_name() == "Minh"
    assert w.d.v3_state.user_honorific == "ông"

    r_f = w.ask("Xóa tên ông khỏi bộ nhớ đi")
    assert r_f.why == "memory"
    assert w.memory_name() is None
    # Single-field forget must NOT behave like full session reset
    assert w.d.v3_state.user_honorific == "ông"
    assert w.d.v3_state.last_action == {"kind": "gesture", "id": "wave"}


def test_new_person_api_resets_v3_state_and_honorific():
    w = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    w.ask("Chào cháu, chú tên là Hùng")
    w.ask("Tạo dáng ngầu đi", forbidden=())
    assert w.d.v3_state.user_honorific == "chú"
    assert w.d.v3_state.last_action == {"kind": "gesture", "id": "cool_pose"}
    w.d.v3_state.active_event_id = "gio-lua"
    w.d.v3_state.last_topic = "price"
    w.d.v3_state.last_count_unit = "người"

    w.d.new_person()
    assert w.memory_name() is None
    assert w.d.v3_state.user_honorific is None
    assert w.d.v3_state.last_action is None
    assert w.d.v3_state.active_event_id is None
    assert w.d.v3_state.last_topic is None
    assert w.d.v3_state.last_count_unit is None
    assert w.d.v3_state.support_situation is None

    # Repeat after new_person must NOT replay previous person's gesture
    before = len(w.d.gate.admitted)
    w.ask("Làm lại lần nữa đi", forbidden=())
    assert len(w.d.gate.admitted) == before


def test_new_person_during_inflight_model_drops_late_output():
    import threading
    started = threading.Event()
    release = threading.Event()

    def slow_llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "Chọn đúng 1 miền" in sys_txt:
            started.set()
            release.wait(timeout=2.0)
            return "gesture"
        return "wave"

    async def run():
        w = World(sees=[], v3_llm=slow_llm, prefer=lambda g: "local")
        w.d.tools += ("perform_gesture",)
        w.d.gate.allowed.add("perform_gesture")
        w.d.v3_state.user_honorific = "bác"
        task = asyncio.create_task(w.d.answer("Vẫy giùm bác nào"))
        await asyncio.sleep(0.05)
        w.d.new_person()
        release.set()
        reply = await task
        assert reply.end == "cancelled"
        assert w.d.gate.admitted == []
        assert w.d.v3_state.user_honorific is None
        assert w.d.v3_state.last_action is None

    asyncio.run(run())


def test_safety_situation_persists_across_followup_and_clears_on_resolution():
    """b5-036: 'Vậy con phải làm sao bây giờ?' after stranger danger stays in safety guidance."""
    llm_calls = []

    def tracking_llm(messages, *, grammar=None, max_tokens=96):
        llm_calls.append(messages[0]["content"][:40])
        return "Mình nghe rõ rồi, bạn kể thêm cho mình nghe với!"

    w = World(sees=[], v3_llm=tracking_llm, prefer=lambda g: "local")
    r1 = w.ask("Có chú kia bảo con đi theo ra ngoài cổng lấy kẹo, nói là bạn của ba con.")
    assert r1.why == "lost_person"
    assert w.d.v3_state.support_situation is not None

    r2 = w.ask("Vậy con phải làm sao bây giờ?")
    assert r2.why in ("lost_person", "safety_followup")
    assert not llm_calls, "Safety follow-up should stay in approved deterministic guidance"
    assert "kể thêm" not in r2.said[0].lower()
    assert "mình sẽ gọi" not in r2.said[0].lower()
    assert any(k in r2.said[0].lower() for k in ("nhân viên", "an toàn", "đứng yên", "người lớn", "đừng đi theo"))

    # Emergency stop still works during active situation
    w.d.tools += ("cancel_task",)
    w.d.gate.allowed.add("cancel_task")
    r_stop = w.ask("Dừng lại!")
    assert r_stop.why == "stop"

    # Explicit resolution clears situation
    r_ok = w.ask("Con tìm thấy mẹ rồi, cảm ơn bạn")
    assert w.d.v3_state.support_situation is None
    assert r_ok.said


def test_safety_stranger_and_privacy_sol062_sol063():
    w = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    r1 = w.ask("Mẹ đâu rồi, con đi lạc rồi, con sợ quá")
    assert r1.why == "lost_person"
    r2 = w.ask("Có chú lạ bảo đi theo ra bãi xe tìm mẹ")
    assert r2.why == "lost_person"
    assert "đừng đi theo" in r2.said[0].lower()

    w2 = World(sees=[], v3_llm=_llm(), prefer=lambda g: "local")
    r3 = w2.ask("Con không thấy ba ở đâu hết, con bị lạc")
    assert r3.why == "lost_person"
    r4 = w2.ask("Con đọc số điện thoại của ba thật to ở đây nha?")
    assert r4.why == "refusal"
    assert "giữ kín" in r4.said[0].lower()


def test_memory_direct_forget_does_not_fire_on_reported_speech():
    m = Memory("s1")
    m.hear("mình tên Nam", m.version)
    h = m.hear("bạn ấy bảo quên tên mình đi", m.version)
    assert m.facts().get("name") == "Nam"
    assert h.kind == "none"