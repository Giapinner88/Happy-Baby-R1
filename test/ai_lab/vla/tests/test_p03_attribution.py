"""P03: cloud plumbing with a fake model, cause rules, and the range and timing sweeps. Offline, no key, no network."""
import base64
import io
import json
from pathlib import Path
import re
import sys

import numpy as np
from PIL import Image
import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import analyse_p03 as an
import baseline as bl
import cloud_p03 as cl
import measure_p02 as m
import scenes3d as sc

CLOUD = sc.cloud_specs()
PLAIN = next(s for s in CLOUD if s["category"] == "plain" and s["key"]["true_range_m"] == 1.5)


def response(**proposal):
    value = {"decision": "selected", "label": None, "bbox": None, "clarification": None, "candidates": [], **proposal}
    return {"status": "completed", "model": "fake", "usage": {"input_tokens": 1, "output_tokens": 1},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}]}


def true_box(spec):
    ys, xs = np.nonzero(sc.observe(spec)[1]["ids"] == 1)
    return {"x_min": int(xs.min()/1.28), "y_min": int(ys.min()/.72), "x_max": int(xs.max()/1.28) + 1, "y_max": int(ys.max()/.72) + 1}


# ---------------------------------------------------------------- cloud set and calls
def test_cloud_scenes_are_the_frozen_ones_and_new():
    frozen = json.loads((LAB / "p03_split.json").read_text())
    assert (sc.digest(CLOUD), len(CLOUD), sc.CLOUD_SEED) == (frozen["spec_sha256"], frozen["n"], frozen["seed"])
    assert sc.CLOUD_SEED not in [v[0] for v in sc.SPLITS.values()]
    hidden = [s["objects"][0]["kind"] for s in CLOUD if s["category"] == "part_hidden"]
    assert hidden.count("ball") == hidden.count("box") == 9


def test_only_the_picture_and_the_query_are_sent(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(bl.grounding, "query_openai", lambda request, timeout: sent.append(request) or response(
        label=an.describe(PLAIN["objects"][0]), bbox=true_box(PLAIN)))
    out = cl.ask(PLAIN, cl.Budget(tmp_path / "calls.json"))
    text, image = sent[0]["input"][0]["content"]
    assert text["text"] == f"Image dimensions: 1280x720. User request: {PLAIN['query']}"
    assert Image.open(io.BytesIO(base64.b64decode(image["image_url"].split(",")[1]))).size == sc.WH
    assert PLAIN["id"] not in json.dumps(sent[0]) and sent[0]["store"] is False and sent[0]["model"] == cl.CONFIG["model"]
    r = an.score_cloud((PLAIN, out))
    assert r["selected"] and not r["wrong"] and r["raw_wrong"] is False and r["ray_error_deg"] < .5


def test_label_check_is_seen_as_a_change_between_raw_and_final(monkeypatch, tmp_path):
    other = "cái hộp" if PLAIN["query"].startswith("quả") else "quả bóng"
    monkeypatch.setattr(bl.grounding, "query_openai", lambda *a: response(label=other, bbox=true_box(PLAIN)))
    r = an.score_cloud((PLAIN, cl.ask(PLAIN, cl.Budget(tmp_path / "c.json"))))
    assert (r["raw_decision"], r["decision"], r["reason"], r["raw_wrong"]) == ("selected", "ask", "label_contradiction", False)
    assert an.classify(r, PLAIN) == ("perception", "right object, wrong name")


def test_failed_calls_are_retried_once_counted_and_leak_nothing(monkeypatch, tmp_path):
    def fail(*a):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(bl.grounding, "query_openai", fail)
    budget = cl.Budget(tmp_path / "c.json", limit=3)
    out = cl.ask(PLAIN, budget)
    assert out["errors"] == ["RuntimeError"] * 2 and out["final"] is None and "secret" not in json.dumps(out)
    with pytest.raises(RuntimeError, match="budget"):
        cl.ask(PLAIN, budget)
    assert cl.Budget(tmp_path / "c.json", limit=3).used == 3 and cl.MAX_CALLS == 200
    assert an.score_cloud((PLAIN, out))["reason"] == "no_answer"


# ---------------------------------------------------------------- cause rules
@pytest.mark.parametrize("error, repaired, cause", [
    (4.9, {"assumed_range": 0.}, None),
    (12., {"assumed_range": 1., "perception": 11.}, "assumed_range"),
    (7., {"assumed_range": 4., "perception": 2.}, "perception"),
    (20., {"assumed_range": 9., "perception": 12.}, "undetermined"),
    (20., {"assumed_range": None}, "undetermined")])
def test_primary_cause(error, repaired, cause):
    assert an.primary_cause(error, repaired) == cause


def record(**change):
    return {"refuse": False, "selected": False, "wrong": False, "recognised_wrong": None, "right_reason": False, "reason": None,
            "raw_decision": "selected", "raw_label": None, "raw_picked": None, "raw_wrong": None, **change}


@pytest.mark.parametrize("change, cause", [
    ({"recognised_wrong": True, "raw_wrong": True, "raw_picked": "quả bóng đỏ", "raw_label": "bóng đỏ"}, "grounding"),
    ({"recognised_wrong": True, "raw_wrong": True, "raw_picked": "cái hộp xanh lá", "raw_label": "bóng đỏ"}, "perception"),
    ({"recognised_wrong": True, "raw_wrong": True, "raw_label": "bóng đỏ"}, "perception"),
    ({"recognised_wrong": True, "raw_wrong": True, "raw_picked": "quả bóng hồng", "raw_label": "bóng đỏ"}, "perception"),
    ({"reason": "label_contradiction", "raw_label": an.describe(PLAIN["objects"][0])}, "label_check"),
    ({"reason": "not_found"}, "perception"), ({"reason": "ambiguous"}, "grounding"),
    ({"reason": "no_answer"}, "undetermined"), ({"reason": "arm_unreachable"}, "undetermined"),
    ({"selected": True, "recognised_wrong": False, "angle_error_deg": 12., "angle_true_range": 1.}, "assumed_range")])
def test_every_failure_gets_exactly_one_cause(change, cause):
    assert an.classify(record(**change), PLAIN)[0] == cause
    assert cause in an.CAUSES


def test_a_refusal_for_the_right_reason_is_not_a_failure():
    assert an.classify(record(refuse=True, right_reason=True, recognised_wrong=True), PLAIN) is None
    assert an.classify(record(refuse=True, selected=True, wrong=True, raw_wrong=True, raw_picked="cái hộp đỏ", raw_label="hộp đỏ"),
                       PLAIN)[0] == "grounding"


def test_the_p02_chooser_is_right_on_correct_detections():
    """This is why the colour detector's choice errors count as perception."""
    want = {"absent": "not_found", "ambiguous": "ask"}
    for s in sc.specs("dev"):
        if s["category"] in ("plain", "same_colour", "left_right", *want):
            R, t = sc.true_camera(*s["q0"])
            seen = [(o, sc.project(R.T @ (np.array(o["pos"]) - t))) for o in s["objects"]]
            found = [{"colour": o["colour"], "kind": o["kind"], "area": 1, "xyxy": (*(int(v) - 5 for v in uv), *(int(v) + 5 for v in uv))}
                     for o, uv in seen]
            proposal, _ = bl.choose(found, s["query"], sc.WH)
            assert bl.grounding.check_label(proposal, s["query"])["decision"] in (
                {want.get(s["category"], "selected")} | ({"ask"} if s["category"] == "absent" else set())), s["id"]


# ---------------------------------------------------------------- sweeps
def test_range_and_time_errors_move_the_arm_and_the_rule_finds_the_injected_cause():
    near, mid, _ = an.poses(1)[:3]
    rest = "rest"
    assert an.range_job((near, 0, rest))[3] < .1 and an.range_job((near, None, rest))[3] > 8
    assert an.range_job((mid, None, "straight"))[3] < .1 and an.range_job((mid, -30, rest))[3] > 5
    assert an.time_job((mid, ("waist_turned_deg", 10)))[3] > 8 and an.time_job((mid, ("object_moved_m", .05)))[3] < 5
    for fault in an.FAULTS:
        assert an.injected_job((mid, fault)) == (fault, fault)


def test_tolerance_reads_the_curve():
    assert an._crossing([(0, 0), (10, 2), (20, 6)], 5) == "18%" and an._crossing([(0, 0), (30, 4)], 5) == ">30%"


def test_decision_record_has_its_status_and_no_private_details():
    text = (LAB / "P03_DECISION.md").read_text(encoding="utf-8")
    assert "Trạng thái: đã chốt no-go cho huấn luyện (D24" in text and "NOT_RUN" in text
    for path in [LAB / "P03_DECISION.md", *LAB.glob("*.py"), LAB / "p03_split.json", Path(__file__)]:
        assert not re.search(r"/ho" + r"me/\w|\b\d{1,3}(\.\d{1,3}){3}\b|sk-[A-Za-z0-9]{8}|[\w.]+@[\w-]+\.(com|vn|org)",
                             path.read_text(encoding="utf-8")), path.name
