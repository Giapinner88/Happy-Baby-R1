"""The assistant refuses a selected object whose label contradicts the request, and an owner that is not armed."""
import importlib.util
import json
from pathlib import Path

import pytest

from test_teleop_start_gate import coordinator, sayings, service, status

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("assistant_grounding", ROOT / "assistant/app/ai_modules/vision/openai_grounding.py")
grounding = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grounding)

SAME = [("bình nước", "chai nước"), ("bóng xanh", "quả bóng xanh lam"), ("bóng xanh", "bóng xanh lá"),
        ("quả bóng cạnh hộp đỏ", "bóng xanh"), ("bóng xanh dương cạnh hộp đỏ", "bóng xanh lam"),
        ("quả bóng đỏ", "quả bóng"), ("bóng đỏ trắng", "bóng trắng"), ("quả bóng màu xanh nước biển", "Quả bóng xanh dương"),
        ("cái ly", "cốc sứ trắng"), ("chai nắp đỏ", "chai nước màu trắng"), ("con gấu mặc áo đỏ", "gấu bông màu trắng"),
        ("quả cam", "quả cam màu vàng"), ("chai nước cam", "chai nhựa màu xanh"), ("chai trà xanh", "chai nước màu nâu"),
        ("quả bóng không phải màu đỏ", "quả bóng xanh dương"), ("bóng bay đỏ", "quả bóng đỏ"), ("hộp sữa", "chai sữa"),
        ("bàn phím", "laptop màu đen"), ("bóng đèn", "đèn bàn"), ("quả bóng đỏ", "bóng cam đậm"), ("áo hồng", "áo màu đỏ nhạt"),
        ("quả bóng đỏ hoặc xanh", "quả bóng xanh lá"), ("quả bóng và cái hộp đỏ", "quả bóng xanh"), ("điều khiển", "remote tivi"),
        ("quả bóng đỏ", "red ball"), ("ba lô xanh đen", "túi xách màu đen"), ("cái hộp bên trái màu đỏ", "hộp xanh"),
        ("quả bo\u0301ng đo\u0309", "quả bóng đỏ")]
DIFFERENT = [("quả bóng xanh dương", "quả bóng đỏ", "colour"), ("bóng xanh lá", "bóng xanh dương", "colour"),
             ("quả bóng màu đỏ", "Quả bóng màu xanh lá cây", "colour"), ("cái ghế đen", "ghế nhựa trắng", "colour"),
             ("quả bóng cam", "quả bóng xanh", "colour"), ("quả bóng", "cái cốc", "kind"), ("bút", "hộp bút", "kind"),
             ("quyển sách đỏ", "cái hộp đỏ", "kind"), ("điện thoại", "máy tính xách tay", "kind"),
             ("quả bóng đỏ", "hộp đỏ cạnh quả bóng", "kind")]
BOX = {"x_min": 100, "y_min": 100, "x_max": 200, "y_max": 200}


def answer(label):
    proposal = {"decision": "selected", "label": label, "bbox": BOX, "clarification": None, "candidates": []}
    return {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps(proposal)}]}]}


@pytest.mark.parametrize("query,label", SAME)
def test_a_possible_match_is_never_refused(query, label):
    assert grounding.label_contradicts(query, label) is None
    assert grounding.extract_proposal(answer(label), query)["decision"] == "selected"


@pytest.mark.parametrize("query,label,why", DIFFERENT)
def test_a_contradiction_becomes_a_question_without_a_target(query, label, why):
    assert grounding.label_contradicts(query, label) == why
    asked = grounding.extract_proposal(answer(label), query)
    assert asked["decision"] == "ask" and asked["bbox"] is None and asked["candidates"] == []
    assert label in asked["clarification"] and query in asked["clarification"]


def test_both_cloud_paths_pass_the_request():
    base = ROOT / "assistant/app/experiments/r1_object_grounding"
    assert "extract_proposal(response,args.query)" in (base / "p2_bbox_baseline/run.py").read_text()
    assert "extract_proposal(query_openai(request,self.config['grounding_timeout_s']),query)" in (
        base / "p6_robot_local/runtime.py").read_text()


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
@pytest.mark.parametrize("flags,code", [({"high_armed": "0"}, "not_armed"), ({"high_armed": "x"}, "teleop_unknown")])
def test_an_owner_that_is_not_armed_is_refused_at_admission(tmp_path, action, flags, code):
    hub = coordinator(tmp_path, status(tmp_path, "0", **flags))
    http, reply = hub.submit({"action": action, "query": "bình nước", "request_id": "r1"})
    assert (http, reply["status"], reply["ok"]) == (409, code, False)
    assert ("bình nước" in reply["answer"] if code == "not_armed" else reply["answer"] in sayings.TROUBLE) and hub.active is None


def test_teleop_is_named_before_the_armed_flag(tmp_path):
    assert service.teleop_start_state(status(tmp_path, "1", high_armed="0")) == "on"


def test_shadow_mode_still_observes_without_an_armed_owner(tmp_path):
    hub = coordinator(tmp_path, status(tmp_path, "0", high_armed="0"))
    hub.config["mode"] = "shadow"
    assert hub.submit({"action": "find_and_point", "query": "bóng", "request_id": "r1"})[0] == 202


def test_gestures_do_not_need_this_gate(tmp_path):
    hub = coordinator(tmp_path, status(tmp_path, "0", high_armed="0"))
    assert hub.submit({"action": "gesture", "gesture_id": "wave", "request_id": "r1"})[1]["status"] == "accepted"
