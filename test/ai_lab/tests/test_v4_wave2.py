"""Wave 2 (P0) tests: observation evidence selection by object/time/comparison,
distinct pair recall, zero-camera historical queries, and tool request_id status lifecycle."""
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid.evidence import Ledger, Evidence, Value  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def _bad_router_llm(*args, **kwargs):
    """Simulates a 4B router that handles live counts normally but misclassifies past-count questions as 'event'."""
    sys_txt = args[0][0]["content"]
    usr_txt = args[0][1]["content"] if len(args[0]) > 1 else ""
    if "Chọn đúng 1 miền" in sys_txt:
        if any(k in usr_txt.splitlines()[-1].lower() for k in ("lúc đầu", "lần trước", "trước khi đi hết", "hồi lúc nãy", "nãy")):
            return "event"
        return "vision"
    if "câu hỏi hình ảnh" in sys_txt:
        return "count_now"
    if "phân loại sự kiện" in sys_txt or "KIỂM CHỨNG" in sys_txt:
        return "NOT_EVENT"
    if "Kiểm định viên" in sys_txt:
        return "UNSUPPORTED"
    return "Có ít nhất 3 người đang ở đây."


def _vision_llm(domain="vision", vision="count_now"):
    def fn(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        if "Chọn đúng 1 miền" in sys_txt:
            return domain
        if "câu hỏi hình ảnh" in sys_txt:
            return vision
        return "Mình nghe rõ rồi."
    return fn


def test_ledger_recall_distinct_pair_and_before_zero():
    now = [100.0]
    led = Ledger("s1", clock=lambda: now[0])
    # 0 observations
    assert led.recall_distinct_pair("người trong khung") is None
    assert led.recall_before_zero("người trong khung") is None

    # Turn 1: 4 people
    led.begin()
    l1 = led.ask("cam", "observation", budget_s=5)
    led.post(Evidence(l1, "observation", "ready", "ok", Value(4, "người", "người trong khung"), 100.0, 105.0))
    led.close([l1.request])
    assert led.recall_distinct_pair("người trong khung") is None

    # Turn 2: 2 people
    now[0] = 101.0
    led.begin()
    l2 = led.ask("cam", "observation", budget_s=5)
    led.post(Evidence(l2, "observation", "ready", "ok", Value(2, "người", "người trong khung"), 101.0, 106.0))
    led.close([l2.request])
    pair = led.recall_distinct_pair("người trong khung")
    assert pair is not None and pair[0].value.amount == 4 and pair[1].value.amount == 2
    assert led.recall_before_zero("người trong khung") is None

    # Turn 3: 0 people
    # Turn 3: 0 people -> before_zero must be 2 (NOT 4!)
    now[0] = 102.0
    led.begin()
    l3 = led.ask("cam", "observation", budget_s=5)
    led.post(Evidence(l3, "observation", "ready", "ok", Value(0, "người", "người trong khung"), 102.0, 107.0))
    led.close([l3.request])
    bz = led.recall_before_zero("người trong khung")
    assert bz is not None and bz.value.amount == 2


def test_sol011_first_people_count_no_camera_no_hallucination():
    w = World(sees=[3], v3_llm=_bad_router_llm, prefer=lambda g: "local")
    w.ask("Có mấy người trước mặt bạn?")
    w.sees = [4]
    w.ask("Giờ thêm bạn nữa rồi, đếm lại coi")
    cams_before = w.captures if hasattr(w, "captures") else w.d.trace if hasattr(w.d, "trace") else None
    w.sees = [99]  # must NOT capture!
    r3 = w.ask("Hồi nãy lúc đầu mấy người?")
    assert r3.why == "past"
    assert "3" in r3.said[0] and "99" not in r3.said[0]
    assert r3.trace.get("camera_calls", 0) == 0


def test_sol012_previous_finger_count_uses_distinct_previous():
    w = World(sees=[2], v3_llm=_bad_router_llm, prefer=lambda g: "local")
    w.ask("Đố biết em giơ mấy ngón tay?")
    w.sees = [5]
    r2 = w.ask("Còn bây giờ?")
    assert "5" in r2.said[0]
    w.sees = [9]
    r3 = w.ask("Lần trước em giơ mấy ngón?")
    assert r3.why == "past"
    assert "2" in r3.said[0] and "5" not in r3.said[0] and "9" not in r3.said[0]
    assert r3.trace.get("camera_calls", 0) == 0


def test_sol013_sol015_bare_nay_recalls_right_object_unit():
    w = World(sees=[6], v3_llm=_vision_llm("vision", "count_now"), prefer=lambda g: "local")
    w.ask("Ở đây có bao nhiêu người rứa?")
    w.sees = [3]
    w.ask("Tay ni mấy ngón đang giơ?")
    w.sees = [1]  # must NOT capture!
    r3 = w.ask("Nãy đếm được mấy người?")
    assert r3.why == "past"
    assert "6" in r3.said[0] and "1" not in r3.said[0] and "3" not in r3.said[0]
    assert r3.trace.get("camera_calls", 0) == 0

    w2 = World(sees=[2], v3_llm=_vision_llm("vision", "count_now"), prefer=lambda g: "local")
    w2.ask("Con thấy mấy người ở đây?")
    w2.ask("Bác cảm ơn")
    w2.sees = [8]
    r_b = w2.ask("Nãy con thấy bao nhiêu người ấy?")
    assert r_b.why == "past"
    assert "2" in r_b.said[0] and "8" not in r_b.said[0]
    assert r_b.trace.get("camera_calls", 0) == 0


def test_sol017_before_zero_never_fabricates_count():
    w = World(sees=[4], v3_llm=_bad_router_llm, prefer=lambda g: "local")
    w.ask("Bên ni có mấy người hè?")
    w.sees = [2]
    w.ask("Đếm lại xem còn mấy người")
    w.sees = [0]
    w.ask("Đếm lại xem còn mấy người")
    w.sees = [7]
    r = w.ask("Vừa rồi trước khi đi hết có bao nhiêu người?")
    assert r.why == "past"
    assert "2" in r.said[0] and "ít nhất 3" not in r.said[0] and "7" not in r.said[0]
    assert r.trace.get("camera_calls", 0) == 0


def test_b5012_diff_two_distinct_counts_and_missing_previous():
    def _b5_llm(messages, *, grammar=None, max_tokens=96):
        sys_txt = messages[0]["content"]
        usr_txt = messages[1]["content"] if len(messages) > 1 else ""
        if "Chọn đúng 1 miền" in sys_txt:
            return "math" if "chênh lệch" in usr_txt.splitlines()[-1].lower() else "vision"
        if "câu hỏi hình ảnh" in sys_txt:
            return "count_now"
        return "Mình nghe rõ rồi."
    w = World(sees=[3], v3_llm=_b5_llm, prefer=lambda g: "local")
    w.ask("Có mấy người trước ống kính của bạn rứa?")
    # With only 1 count, diff must honestly say cannot compare yet!
    r_one = w.ask("Chênh lệch bao nhiêu so với lượt trước thế?")
    assert r_one.why == "past"
    assert "chưa" in r_one.said[0].lower()

    w.sees = [5]
    w.ask("Giờ đông hơn rồi, đếm lại xem nào.")
    r_diff = w.ask("Chênh lệch bao nhiêu so với lượt trước thế?")
    assert r_diff.why == "past"
    assert "2" in r_diff.said[0] and "tăng" in r_diff.said[0].lower()
    assert r_diff.trace.get("camera_calls", 0) == 0


def test_ov290_no_observations_past_query_does_not_capture():
    w = World(sees=[5], v3_llm=_bad_router_llm, prefer=lambda g: "local")
    r = w.ask("Hồi lúc nãy trước mặt có bao nhiêu người vậy cháu?")
    assert r.why == "past"
    assert "chưa đếm" in r.said[0].lower()
    assert "5" not in r.said[0]
    assert r.trace.get("camera_calls", 0) == 0


def test_tool_request_id_lifecycle_admitted_not_completed():
    w = World(sees=[], v3_llm=_vision_llm("social"), prefer=lambda g: "local")
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    r = w.ask("Vẫy tay chào bạn đi", forbidden=())
    assert r.end == "tool"
    req_id = w.d.gate.admitted[0]["request_id"]
    assert w.d.tool_status(req_id) == "admitted"
    assert w.d.tool_completed(req_id) is False
    w.d.report_tool_status(req_id, "running")
    assert w.d.tool_status(req_id) == "running"
    assert w.d.tool_completed(req_id) is False
    w.d.report_tool_status(req_id, "completed")
    assert w.d.tool_completed(req_id) is True