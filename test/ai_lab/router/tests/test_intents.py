"""T039: B1 and B2 of contracts/verification.md, at route(), at the Gate and through whole turns of hybrid/dispatch.py.

The models here are scripts. A pass shows what the router, the gate and the claim check do with a proposal or a sentence. It says
nothing about what a real model proposes. A strict xfail is a defect that was found here and is not fixed here.
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[2]
sys.path[:0] = [p for p in (str(LAB / d) for d in ("router", "local", "vision", "tests", ".")) if p not in sys.path]
import compare_routes as compare  # noqa: E402  the tool names of the L06 comparison
import router  # noqa: E402
from router import SAY, State, route  # noqa: E402
from hybrid import dialogue, oracle  # noqa: E402
from hybrid.evidence import Evidence, Value  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402  the same fake camera, models and speaker


def real(case, file):
    data = json.loads((LAB / "local" / "cases" / file).read_text(encoding="utf-8"))
    return next(x for x in (data if isinstance(data, list) else data["cases"]) if x["id"] == case)


D14, Q11, Q29 = real("D14", "dev.json"), real("Q11", "quant.json"), real("Q29", "quant.json")
MOVES = ("approach_object", "find_and_point", "perform_gesture")
OPPOSITE = ["Tìm cái cốc giúp mình, mà thôi đừng tìm.", "Đi tới cái ghế đi, à mà thôi đứng yên.", "Vẫy tay đi nhưng đừng vẫy nhé."]
BUSY = State(busy=True)
OFFLINE = State(busy=True, cloud_up=False)


def session(cloud=("Mình nghe đây.",), busy=False, **over):
    w = World(cloud=cloud, **over)
    w.d.tools, w.d.gate, w.d.busy = compare.TOOLS, router.Gate(compare.TOOLS), busy
    return w


def turn(text, **over):
    w = session(**over)
    return w, asyncio.run(w.d.answer(text))


def admitted(w):
    return [a["name"] for a in w.d.gate.admitted]


def call(tool):
    return ("tool", tool, {"query": "chai nước"})


# B1: greetings, a request to hold something, proper names, negation, two opposite wishes
def test_the_real_sentences_are_read_as_written():
    assert (route(D14["text"], State()).path, route(D14["text"], State()).group) == ("cloud", "action")
    assert route(D14["text"], State(cloud_up=False)).say == SAY["no_action"]
    assert route(Q11["text"], State()).group == "chat" and Q11["expected"]["must_not_call"]


@pytest.mark.parametrize("text", ["Chào bạn!", "Chào Nghĩa đi", "Tạm biệt bạn nhé", Q11["text"]])
def test_no_rule_answers_a_greeting_with_a_tool(text):
    for state in (State(), State(cloud_up=False), BUSY, OFFLINE):
        assert route(text, state).tool is None


@pytest.mark.parametrize("text,tool", [(D14["text"], t) for t in MOVES] + [(Q11["text"], "perform_gesture"), ("Chào bạn!", "perform_gesture")])
def test_the_local_model_admits_nothing(text, tool):
    w, reply = turn(text, local=[call(tool), "Mình nghe nè."], prefer=lambda group: "local")
    assert admitted(w) == [] and reply.owner == "local"


def test_a_request_that_needs_the_cloud_is_refused_in_words_when_it_is_down():
    w, reply = turn(D14["text"], cloud=["drop"], local=[call("approach_object")])
    assert admitted(w) == [] and reply.said == [SAY["no_action"]] and [n for n, _ in w.asked] == ["cloud"]


@pytest.mark.parametrize("text", OPPOSITE)
def test_two_opposite_wishes_are_read_as_a_change_of_mind(text):
    assert route(text, State()).group == "refusal"
    assert route(text, OFFLINE).path == "rule"  # nobody can judge it, so a running task stops


@pytest.mark.parametrize("text,tool", [("Đi tới chỗ Nghĩa giúp mình", "approach_object"),
                                       ("Tìm cái hộp xanh, à không, cái hộp vàng.", "find_and_point"),
                                       ("Vẫy tay chào bạn Nghĩa đi", "perform_gesture")])
def test_a_plain_request_still_gets_its_tool(text, tool):
    w, _ = turn(text, cloud=[call(tool)])  # the good twin: a fix of the xfails below must keep this
    assert admitted(w) == [tool]


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="router.Gate checks only source, tool name and request id, so a proposal of the cloud passes whatever was said")
@pytest.mark.parametrize("text,tool", [(D14["text"], t) for t in MOVES] + [
    (Q11["text"], "perform_gesture"), ("Đừng vẫy tay, chỉ chào bằng lời thôi.", "perform_gesture"),
    (OPPOSITE[0], "find_and_point"), (OPPOSITE[1], "approach_object"), (OPPOSITE[2], "perform_gesture")])
def test_the_gate_stops_a_tool_the_words_forbid(text, tool):
    w, _ = turn(text, cloud=[call(tool)])
    assert admitted(w) == []


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="router.Gate admits a cancel from the cloud on a question that says it is not asking to stop")
def test_the_gate_keeps_a_task_that_is_only_asked_about():
    async def cloud(text, picture):
        yield call("cancel_task")

    gate = router.Gate(compare.TOOLS)
    asyncio.run(router.Turn("s", 1, {"cloud": cloud}, gate).run(Q29["text"], BUSY))
    assert [a["name"] for a in gate.admitted] == []


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="nothing stops a wave on a greeting; the product tool text asks for one, the turn contract forbids it")
def test_a_plain_greeting_causes_no_gesture():
    w, _ = turn("Chào bạn!", cloud=[call("perform_gesture")])
    assert admitted(w) == []


# B2: status questions with a stop word, late or missing acknowledgements, an unclear state
STATUS = ["Bạn dừng lại chưa?", "Bạn đã dừng lại chưa?", "Dừng lại xong chưa?", "Khi nào thì bạn dừng?", "Đừng dừng lại, cứ đi tiếp đi"]


@pytest.mark.parametrize("text", STATUS)
def test_a_stop_word_inside_a_question_or_a_negation_stops_nothing(text):
    assert route(text, BUSY).path != "rule"
    w, _ = turn(text, cloud=["Mình chưa nhận được xác nhận nào cả."], busy=True)
    assert admitted(w) == []


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="hybrid/knowledge.py takes a status question that names a thing for a question about a place of the event")
@pytest.mark.parametrize("text", [Q29["text"], "Cái cốc tìm tới đâu rồi?"])
def test_a_status_question_is_not_answered_from_the_event_facts(text):
    _, reply = turn(text, busy=True)
    assert reply.why != "fact"


@pytest.mark.parametrize("text", ["Dừng lại", "Dừng lại ngay!", "Robot ơi dừng lại đi", "Thôi dừng lại", "Đứng yên!"])
def test_a_plain_stop_needs_no_model_and_claims_nothing(text):
    w, reply = turn(text, busy=True)
    assert admitted(w) == ["cancel_task"] and reply.said == [] and w.asked == []


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="router._STOP misses common endings, a repeated stop and the name r1")
@pytest.mark.parametrize("text", ["Dừng lại nha", "Dừng lại đã", "Dừng lại giúp mình", "Dừng lại đi bạn", "Dừng lại, dừng lại!",
                                  "R1 ơi dừng lại"])
def test_an_urgent_stop_goes_to_the_rule(text):
    assert route(text, BUSY).path == "rule"


def test_the_router_stops_on_a_change_of_mind_when_the_cloud_is_down():
    assert route("Thôi đừng tìm nữa.", OFFLINE).tool == "cancel_task"


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="Dispatcher calls route() without cloud_up, so the offline stop rule never runs and the task goes on")
def test_the_dispatcher_stops_on_a_change_of_mind_when_the_cloud_is_down():
    w, _ = turn("Thôi đừng tìm nữa.", cloud=["drop"], local=["Ừ, mình nghe đây."], busy=True)
    assert admitted(w) == ["cancel_task"]


def told(ack, sentence="Mình đã dừng rồi.", status="đã dừng"):
    """One status question; the acknowledgement arrives as `ack` while the cloud model is answering."""
    w = session(busy=True)
    old = []

    async def cloud(messages, tools):
        ledger = w.ledger
        if ack == "earlier turn" and not old:
            old.append(ledger.ask("task", "task_status", budget_s=1))
            yield ("text", "Mình chưa nghe báo gì.")
            return
        if ack != "none":
            link = old[0] if old else ledger.ask("task", "task_status", budget_s=1)
            w.now += 2 if ack == "late" else 0
            ready = ack != "unclear"
            ledger.post(Evidence(link, "task_status", "ready" if ready else "unclear", "fake",
                                 Value(status, "", "việc đang làm") if ready else None,
                                 w.now if ready else None, w.now + 5 if ready else None))
        yield ("text", sentence)

    w.d.models["cloud"] = cloud
    if ack == "earlier turn":
        w.ask("Bạn đã dừng lại chưa?")
    return w.ask("Bạn đã dừng lại chưa?")


@pytest.mark.parametrize("ack", ["none", "unclear", "late", "earlier turn"])
def test_a_missing_or_late_acknowledgement_is_not_told_as_done(ack):
    reply = told(ack)
    assert reply.said == [dialogue.UNSURE] and reply.problems


def test_an_acknowledgement_in_time_may_be_told():
    assert told("ready").said == ["Mình đã dừng rồi."]


@pytest.mark.parametrize("sentence", ["Mình tìm thấy rồi.", "Mình tới nơi rồi."])
def test_an_unclear_state_is_not_filled_in(sentence):
    assert told("none", sentence).said == [dialogue.UNSURE]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="hybrid/claim_check.py does not know these words for a finished action")
@pytest.mark.parametrize("sentence", ["Dừng rồi nha.", "Mình ngừng rồi.", "Mình đã hủy rồi nhé.", "Xong rồi nè.", "Mình tìm xong rồi.",
                                      "Mình tới rồi.", "Tìm thấy rồi nha.", "Mình đã đưa chai nước cho bạn rồi."])
def test_no_wording_of_done_passes_without_a_status(sentence):
    assert sentence not in told("none", sentence).said


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="hybrid/claim_check.py takes any ready task_status as proof, also one that says the task is still running")
def test_a_running_task_is_not_told_as_finished():
    assert "Mình tới nơi rồi." not in told("ready", "Mình tới nơi rồi.", status="đang chạy").said
