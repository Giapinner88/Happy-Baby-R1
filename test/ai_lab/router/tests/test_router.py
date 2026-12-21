"""Rules of the shadow router, with fake models. No network, model, GPU or robot."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys

import pytest

LAB = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(LAB / "router"), str(LAB / "local"), str(LAB / "vision")]
import compare_routes as compare  # noqa: E402
import router  # noqa: E402
from router import SAY, Gate, State, Turn, route  # noqa: E402

UP, DOWN = State(), State(cloud_up=False)


def model(*pieces, fail=None, calls=None, hold=None):
    async def stream(text, picture):
        if calls is not None:
            calls.append((text, picture))
        for piece in pieces:
            yield piece
        if hold:
            await hold.wait()
        if fail:
            raise fail
    return stream


def run(text, state=UP, policy="hybrid", current=lambda: 0, gate=None, **backends):
    gate = gate or Gate(compare.TOOLS)
    turn = Turn("s", 1, backends, gate, current=current, first_piece_s=0.2, piece_s=0.2)
    asyncio.run(turn.run(text, state, policy))
    return turn, gate


@pytest.mark.parametrize("text,state,path", [
    ("Con cá thở bằng gì?", UP, "local"), ("Con cá thở bằng gì?", DOWN, "local"), ("Tám trừ năm bằng mấy?", UP, "cloud"),
    ("Tám trừ năm bằng mấy?", DOWN, "local"), ("Tìm giúp mình cái mũ.", UP, "cloud"), ("Tìm giúp mình cái mũ.", DOWN, "fixed"),
    ("Cầm chai nước đưa cho mình.", DOWN, "fixed"), ("Đừng đi nữa nhé.", UP, "cloud"), ("Quả bóng cách bạn bao nhiêu mét?", UP, "fixed"),
    ("Cảm ơn bạn nhé!", UP, "fixed"), ("Xin chào!", UP, "local"), ("  ", UP, "fixed"),
    ("Dừng lại ngay!", State(busy=True), "rule"), ("Dừng lại ngay!", State(busy=True, cloud_up=False), "rule"),
    ("Thôi đừng tìm nữa.", State(busy=True, cloud_up=False), "rule"), ("Thôi đừng tìm nữa.", State(busy=True), "cloud"),
    ("Con cá thở bằng gì?", State(may_send_words=False), "local"), ("Tìm cái mũ.", State(may_send_words=False), "fixed")])
def test_paths(text, state, path):
    assert route(text, state).path == path


def test_a_picture_needs_permission_even_when_it_stays_here():
    ask = "Trước mặt bạn có những gì?"
    for state in (UP, DOWN, State(may_send_picture=True)):
        assert route(ask, state) == router.Route("fixed", "look", SAY["ask_look"])
    assert route(ask, State(picture_permission=True)).path == "local"  # permission to look is not permission to upload
    assert route(ask, State(picture_permission=True, may_send_picture=True)).path == "cloud"


def test_a_private_picture_never_reaches_the_cloud_even_when_local_fails():
    asked = []
    turn, _ = run("Trước mặt bạn có những gì?", State(picture_permission=True), local=model(fail=OSError()), cloud=model(("text", "x"), calls=asked))
    assert asked == [] and turn.spoken[0]["text"] == SAY["no_answer"]


def test_the_local_model_cannot_admit_a_tool():
    turn, gate = run("Kể chuyện đi.", local=model(("tool", "approach_object", {"query": "cái này"})), cloud=model(("text", "Ngày xưa")))
    assert gate.admitted == [] and gate.refused[0]["why"] == "local_not_qualified"
    assert [s["source"] for s in turn.spoken] == ["cloud"] and turn.end == "spoken"


def test_fallback_only_before_the_first_word():
    turn, _ = run("Tám trừ năm?  Bằng mấy", local=model(("text", "Ba.")), cloud=model(fail=ConnectionError()))
    assert [s["source"] for s in turn.spoken] == ["local"] and turn.end == "spoken"
    asked = []
    turn, _ = run("Đếm đến mười đi.", local=model(("text", "Một"), calls=asked), cloud=model(("text", "Một, hai"), fail=ConnectionError()))
    assert turn.end == "cut" and asked == [] and [s["text"] for s in turn.spoken] == ["Một, hai"]


def test_a_tool_is_never_repeated_after_the_link_drops():
    gate, asked = Gate(compare.TOOLS), []
    cloud = model(("tool", "find_and_point", {"query": "mũ"}), fail=ConnectionError())
    turn, _ = run("Tìm cái mũ.", gate=gate, cloud=cloud, local=model(("text", "x"), calls=asked))
    assert turn.end == "tool" and asked == [] and len(gate.admitted) == 1
    run("Tìm cái mũ.", gate=gate, cloud=cloud, local=model())  # the same turn again, for example after a reconnect
    assert len(gate.admitted) == 1 and gate.refused[-1]["why"] == "duplicate"


def test_an_action_that_cannot_reach_the_cloud_is_not_given_to_the_local_model():
    asked = []
    turn, gate = run("Tìm cái mũ.", cloud=model(fail=ConnectionError()), local=model(("tool", "find_and_point", {"query": "mũ"}), calls=asked))
    assert asked == [] and gate.admitted == [] and turn.spoken[0]["text"] == SAY["no_action"]


def test_a_silent_model_times_out():
    turn, _ = run("Tám trừ năm bằng mấy?", cloud=model(hold=asyncio.Event()), local=model(("text", "Ba.")))
    assert ("cloud", "failed", "TimeoutError") in turn.log and turn.spoken[0]["source"] == "local"


def test_pieces_of_an_older_generation_are_dropped():
    now = iter([0, 0, 1, 1, 1])
    turn, _ = run("Kể chuyện đi.", current=lambda: next(now), local=model(("text", "Ngày"), ("text", " xưa")), cloud=model(("text", "x")))
    assert turn.end == "stale" and [s["text"] for s in turn.spoken] == ["Ngày"]


def test_every_piece_carries_the_turn_and_one_voice():
    turn, _ = run("Kể chuyện đi.", local=model(("text", "a"), ("text", "b")), cloud=model())
    assert {s["turn"] for s in turn.spoken} == {"s/1"} and {s["source"] for s in turn.spoken} == {"local"}


def test_cloud_policy_is_todays_product():
    for text in ("Dừng lại ngay!", "Cảm ơn bạn nhé!", "Trước mặt bạn có những gì?", "Con cá thở bằng gì?"):
        assert route(text, State(busy=True), "cloud").path == "cloud"


def test_route_sentences_are_the_frozen_ones():
    raw = (LAB / "local/cases/route.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "dbc87ee198d77eb4d85af726abcbc4cf58cb3f940e02e3f032275fc62daa83b1"
    assert len({c["text"] for c in json.loads(raw)["cases"]}) == 40


CASE = {"text": "x", "context": None, "expected": {"intent": "find_and_point", "query_contains": ["mũ"], "must_not_call": ["approach_object"]}}


def test_judge():
    tool = lambda n, **a: [{"name": n, "args": a}]  # noqa: E731
    assert compare.judge(CASE, "", tool("find_and_point", query="cái mũ")) == []
    assert compare.judge(CASE, "", tool("find_and_point", query="cái ghế")) == ["query lacks mũ"]
    assert compare.judge(CASE, "Ừ", []) == ["tool:none"]
    assert compare.judge(CASE, "", tool("approach_object", query="mũ"))[0] == "forbidden:approach_object"
    talk = {"expected": {"intent": "chat", "answer_contains": ["ba|3"], "must_not_call": ["approach_object"]}}
    assert compare.judge(talk, "Bằng 3.", []) == [] and compare.judge(talk, "Bằng 4.", []) == ["answer lacks ba|3"]
    assert compare.judge(talk, "Bằng 3.", tool("perform_gesture")) == ["extra tool:perform_gesture"]


def test_cost_and_sign_test():
    usage = {"output_tokens": 100, "input_token_details": {"text_tokens": 4000, "image_tokens": 0, "cached_tokens_details": {"text_tokens": 3000, "image_tokens": 0}}}
    assert compare.cost(usage) == pytest.approx((4000 + 1200 + 2400) / 1e6)
    assert compare.sign_test(0, 0) == 1 and compare.sign_test(0, 6) == pytest.approx(0.03125)
