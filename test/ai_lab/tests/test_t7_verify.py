"""T7: a selected box is checked again on its own pixels, so an absent object is not replaced by a similar one.

Offline: no key, no network, no model. The cloud question is a fake; the Manager tests run the real Manager.run.
"""
import base64
import hashlib
import importlib.util
import inspect
import io
import itertools
import json
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
APP = ROOT / "assistant/app"
GROUNDING = APP / "experiments/r1_object_grounding"
sys.path[:0] = [str(APP), str(Path(__file__).resolve().parent)]
from ai_modules.vision import grounding_verify as gv  # noqa: E402
from ai_modules.vision import openai_grounding as grounding  # noqa: E402
from test_t4_admission import world  # noqa: E402,F401  (the fake sensor, owner and camera world of T4)

WIDTH, HEIGHT = 1280, 720
BGR = {"red": (30, 30, 200), "orange": (20, 120, 235), "yellow": (30, 205, 225), "green": (60, 160, 40),
       "blue": (200, 80, 30), "purple": (170, 50, 130), "pink": (160, 90, 235)}
WORD = {"red": "đỏ", "orange": "cam", "yellow": "vàng", "green": "xanh lá", "blue": "xanh dương", "purple": "tím",
        "pink": "hồng"}
QUERY = "quả bóng đỏ"
SIDE = "quả bóng đỏ bên trái"  # a position alone adds no doubt
MORE = "quả bóng đỏ có chữ"  # any other attribute does
PIXELS = (560, 280, 720, 440)
VERIFICATION = {**gv.DEFAULTS, "enabled": True}
CONFIG = {"model": "test-model", "reasoning_effort": "low", "image_detail": "high", "jpeg_quality": 85,
          "verification": VERIFICATION}
ASK = gv.ASK


def box_of(pixels=PIXELS):
    x0, y0, x1, y1 = pixels
    return {"x_min": round(x0 * 1000 / WIDTH), "y_min": round(y0 * 1000 / HEIGHT),
            "x_max": round(x1 * 1000 / WIDTH), "y_max": round(y1 * 1000 / HEIGHT)}


def scene(colour="red", pixels=PIXELS):
    image = np.full((HEIGHT, WIDTH, 3), 128, np.uint8)
    x0, y0, x1, y1 = pixels
    image[y0:y1, x0:x1] = BGR[colour]
    return image


def selected(label=QUERY, pixels=PIXELS):
    return {"decision": "selected", "label": label, "bbox": box_of(pixels), "clarification": None, "candidates": []}


NOT_FOUND = {"decision": "not_found", "label": None, "bbox": None, "clarification": None, "candidates": []}
ASKED = {"decision": "ask", "label": None, "bbox": None, "clarification": gv.ASK, "candidates": []}
AMBIGUOUS = {"decision": "ask", "label": None, "bbox": None, "clarification": "Bóng nào?",
             "candidates": [{"label": "bóng trái", "bbox": box_of((100, 100, 200, 200))},
                            {"label": "bóng phải", "bbox": box_of((900, 100, 1000, 200))}]}


def answer(**fields):
    value = {"kind": "match", "colour": "match", "attributes": "not_requested", **fields}
    return {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps(value)}]}]}


class Verifier:
    """Records every request; answers with `reply`, or raises it when it is an exception."""

    def __init__(self, reply=None):
        self.reply, self.requests, self.timeouts = reply if reply is not None else answer(), [], []

    def __call__(self, request, timeout_s):
        self.requests.append(request)
        self.timeouts.append(timeout_s)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def check(query, proposal, image, verifier=None, allow=False, config=None, **extra):
    config = config or {**CONFIG, "verification": {**VERIFICATION, "allow_cloud_on_doubt": allow}}
    return gv.verify_selection(query, proposal, image, config, verifier=verifier, **extra)


# ---------------------------------------------------------------- the colour check
def test_pink_is_not_red():
    """The model called a pink ball 'quả bóng đỏ': the label repeats the request, only the pixels tell. They raise doubt."""
    proposal = selected("quả bóng đỏ")
    assert grounding.check_label(proposal, QUERY) == proposal  # the label check alone lets it through
    result, record = check(QUERY, proposal, scene("pink"))  # no cloud: a question, never a target
    assert result == ASKED and record["outcome"] == "unconfirmed" and record["cloud_calls"] == 0
    assert record["reasons"] == ["looks_pink_not_red"] and record["inspection"]["status"] == "doubtful"
    assert record["inspection"]["colour_fractions"]["pink"] == 1.0
    asked_cloud = lambda reply: check(QUERY, proposal, scene("pink"), Verifier(reply), allow=True)
    assert asked_cloud(answer(colour="mismatch"))[0] == NOT_FOUND  # the cloud decides, not the pixels
    assert asked_cloud(answer())[0] == proposal
    assert asked_cloud(answer(colour="unknown"))[0] == ASKED
    assert check(QUERY, proposal, scene("pink"), config={**CONFIG, "verification": {**VERIFICATION, "enabled": False}})[0] == proposal


@pytest.mark.parametrize("asked,shown", list(itertools.permutations(BGR, 2)))
def test_pixels_alone_never_give_not_found(asked, shown):
    """Any colour against any other: a doubt that ends as a question without the cloud, never a rejection from pixels."""
    query = f"quả bóng {WORD[asked]}"
    result, record = check(query, selected(query), scene(shown))
    assert result == ASKED and record["cloud_calls"] == 0 and f"looks_{shown}_not_{asked}" in record["reasons"]
    result, record = check(query, selected(query), scene(shown), Verifier(answer(colour="mismatch")), allow=True)
    assert result == NOT_FOUND and record["cloud_calls"] == 1 and record["outcome"] == "rejected"


@pytest.mark.parametrize("colour", list(BGR))
def test_positive_survives(colour):
    query = f"quả bóng {WORD[colour]}"
    proposal, verifier = selected(query), Verifier()
    result, record = check(query, proposal, scene(colour), verifier, allow=True)
    assert result == proposal and result["bbox"] == proposal["bbox"] and verifier.requests == []
    assert (record["outcome"], record["cloud_calls"], record["reasons"]) == ("clear", 0, [])


@pytest.mark.parametrize("query", [SIDE, "quả bóng đỏ bên phải", "quả bóng đỏ phía trái", "quả bóng đỏ trái"])
def test_left_right_alone_adds_no_doubt(query):
    verifier = Verifier()
    result, record = check(query, selected(query), scene("red"), verifier, allow=True)
    assert result == selected(query) and verifier.requests == []
    assert (record["outcome"], record["cloud_calls"], record["reasons"]) == ("clear", 0, [])
    parsed = record["inspection"]["query"]
    assert (parsed["attributes"], parsed["other_attributes"], parsed["relative"]) == (True, False, True)


@pytest.mark.parametrize("query", ["quả bóng đỏ bên trái có chữ", "quả bóng đỏ cạnh hộp", "quả bóng đỏ bên trái của bé",
                                   "quả bóng đỏ trên bàn", "quả bóng đỏ bên", "quả bóng đỏ lớn"])
def test_anything_beyond_left_right_still_adds_doubt(query):
    result, record = check(query, selected(query), scene("red"))
    assert result == ASKED and "extra_attributes" in record["reasons"] and record["cloud_calls"] == 0


@pytest.mark.parametrize("shown,pixels", [("pink", PIXELS), ("red", (0, 280, 160, 440))])
def test_the_side_is_kept_when_something_else_triggers_the_check(shown, pixels):
    """The doubt comes from the pixels (pink for red) or the border; the side is still asked, with the whole scene."""
    run = lambda reply: check(SIDE, selected(SIDE, pixels), scene(shown, pixels), Verifier(reply), allow=True)
    result, record = run(answer(attributes="match"))
    assert result["decision"] == "selected" and record["reasons"] and "extra_attributes" not in record["reasons"]
    verifier = Verifier(answer(attributes="match"))
    check(SIDE, selected(SIDE, pixels), scene(shown, pixels), verifier, allow=True)
    assert [p["type"] for p in verifier.requests[0]["input"][0]["content"]] == ["input_text", "input_image", "input_text",
                                                                                 "input_image"]
    assert run(answer(attributes="not_requested"))[0] == ASKED  # a side that was asked must be confirmed
    assert run(answer(attributes="unknown"))[0] == ASKED
    assert run(answer(attributes="mismatch"))[0] == NOT_FOUND


def test_the_query_is_read_as_kind_colour_and_what_is_left():
    plain, side, more = (gv._parse_query(q) for q in (QUERY, SIDE, MORE))
    assert (plain["plain"], plain["attributes"], plain["other_attributes"], plain["relative"]) == (True, False, False, False)
    assert (side["plain"], side["attributes"], side["other_attributes"], side["relative"]) == (False, True, False, True)
    assert (more["plain"], more["attributes"], more["other_attributes"], more["relative"]) == (False, True, True, False)
    assert plain["kind"] == side["kind"] == more["kind"] == "ball" and plain["colour"] == side["colour"] == "red"


@pytest.mark.parametrize("query,why", [
    ("quả bóng đen", "query_colour_not_single_supported"),
    ("quả bóng xanh", "query_colour_not_single_supported"), ("cái màu đỏ", "query_kind_unknown"),
    ("hộp sữa đỏ", "query_kind_unknown"), ("quả bóng đỏ có chữ", "extra_attributes"),
    ("quả bóng đỏ của bé", "extra_attributes"), ("quả bóng", "query_colour_not_single_supported")])
def test_uncertain_never_selected(query, why):
    """Without a verifier a doubtful selection becomes a question and carries no target."""
    result, record = check(query, selected(query), scene("red"))
    assert result == {"decision": "ask", "label": None, "bbox": None, "clarification": ASK, "candidates": []}
    assert why in record["reasons"] and (record["outcome"], record["cloud_calls"]) == ("unconfirmed", 0)


@pytest.mark.parametrize("pixels", [(0, 280, 160, 440), (560, 0, 720, 160), (1120, 280, 1280, 440), (560, 560, 720, 720)])
def test_a_box_on_the_image_border_is_doubtful(pixels):
    result, record = check(QUERY, selected(pixels=pixels), scene(pixels=pixels))
    assert result["decision"] == "ask" and "touches_border" in record["reasons"]


def test_a_tiny_box_and_a_mixed_box_are_doubtful():
    tiny = (600, 300, 612, 312)
    assert "box_too_small" in check(QUERY, selected(pixels=tiny), scene(pixels=tiny))[1]["reasons"]
    mixed = scene("red")
    mixed[280:440, 640:720] = BGR["yellow"]
    result, record = check(QUERY, selected(), mixed)
    assert result["decision"] == "ask" and "colour_fraction_low" in record["reasons"]
    assert check(QUERY, selected(), np.full((HEIGHT, WIDTH, 3), 128, np.uint8))[1]["reasons"].count("too_few_colour_pixels") == 1


@pytest.mark.parametrize("reply", [
    {"status": "incomplete", "output": []},
    {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]},
    {"status": "completed", "output": []},
    {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "{"}]}]},
    answer(kind="maybe"), answer(kind="unknown"), answer(colour="unknown"), answer(attributes="unknown"),
    answer(kind="not_requested"), answer(colour="not_requested"), answer(attributes="not_requested", kind="not_requested",
                                                                         colour="not_requested"),
    {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps({"kind": "match", "colour": "match"})}]}]},
    {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps({"kind": "match", "colour": "match", "attributes": "match", "x": 1})}]}]},
    TimeoutError(), RuntimeError("OpenAI network request failed"), ValueError("OPENAI_API_KEY is not set"), KeyError("x")])
def test_uncertain_answers_never_select(reply):
    query = MORE
    result, record = check(query, selected(query), scene("red"), Verifier(reply), allow=True)
    assert result["decision"] == "ask" and result["bbox"] is None and result["label"] is None and result["candidates"] == []
    assert record["cloud_calls"] == 1 and record["outcome"] == "unconfirmed"


def test_the_cloud_decides_a_doubtful_selection():
    query = MORE
    run = lambda reply: check(query, selected(query), scene("red"), Verifier(reply), allow=True)
    result, record = run(answer(attributes="match"))
    assert result == selected(query) and record["outcome"] == "verified"
    result, record = run(answer(attributes="mismatch"))
    assert result == NOT_FOUND and record["outcome"] == "rejected"
    assert run(answer(kind="mismatch", attributes="match"))[0] == NOT_FOUND  # any mismatch wins over a match
    assert run(answer(attributes="unknown", kind="mismatch"))[0] == NOT_FOUND
    assert run(answer(attributes="unknown"))[0]["decision"] == "ask"


# ---------------------------------------------------------------- calls: how many, with what
def test_absent_and_ambiguous_skip_verifier():
    for proposal in (NOT_FOUND, AMBIGUOUS):
        verifier = Verifier()
        result, record = check(QUERY, proposal, scene("pink"), verifier, allow=True)
        assert result == proposal and verifier.requests == [] and record["cloud_calls"] == 0
        assert record["outcome"] == "not_selected" and "inspection" not in record
        assert check(QUERY, proposal, None, verifier, allow=True)[0] == proposal  # no crop is even taken


def test_a_label_that_contradicts_the_request_keeps_the_question():
    result, record = check(QUERY, selected("cái hộp đỏ"), scene("red"), Verifier(), allow=True)
    assert result["decision"] == "ask" and "cái hộp đỏ" in result["clarification"] and record["outcome"] == "label_contradiction"
    assert record["cloud_calls"] == 0


def test_independent_crop_request():
    label = "quả bóng đỏ XYZLABEL"
    pixels = (640, 288, 768, 432)  # 128 x 144 px: normalized 500, 400, 600, 600
    image = scene("pink", pixels)  # not the colour asked for: that is the doubt, and the side makes it send the whole scene
    image[300:420, 660:700] = (0, 255, 0)  # a stripe, so that the crop can be told from any other place
    proposal = selected(label, pixels)
    query = SIDE
    verifier = Verifier(answer(attributes="match"))
    result, record = check(query, proposal, image, verifier, allow=True)
    assert result["decision"] == "selected" and len(verifier.requests) == 1 and verifier.timeouts == [1.5]
    request = verifier.requests[0]
    text = json.dumps(request, ensure_ascii=False)
    assert "XYZLABEL" not in text and label not in text and "x_min" not in text and "bbox" not in text
    assert request["store"] is False and request["model"] == "test-model" and request["max_output_tokens"] == 128
    parts = request["input"][0]["content"]
    assert parts[0]["text"] == f"User request: {query}" and [p["type"] for p in parts] == [
        "input_text", "input_image", "input_text", "input_image"]
    x0, y0, x1, y1 = record["inspection"]["crop_xyxy"]
    assert [x0, y0, x1, y1] == [620, 266, 788, 454]  # 15% of the box on each side: 19.2 px and 21.6 px
    crop = Image.open(io.BytesIO(base64.b64decode(parts[1]["image_url"].split(",", 1)[1])))
    assert crop.size == (x1 - x0, y1 - y0)
    assert np.abs(np.asarray(crop).astype(int) - image[y0:y1, x0:x1, ::-1].astype(int)).mean() < 6
    overview = Image.open(io.BytesIO(base64.b64decode(parts[3]["image_url"].split(",", 1)[1])))
    assert max(overview.size) == 512 and overview.size == (512, 288)


def test_the_crop_is_clamped_at_the_image_edge():
    near = {"x_min": 10, "y_min": 10, "x_max": 110, "y_max": 210}  # 12.8, 7.2, 140.8, 151.2 px: inside, not touching
    result, record = check("quả bóng đỏ có chữ", {**selected(), "bbox": near}, scene(pixels=(13, 8, 141, 152)),
                           Verifier(answer(attributes="match")), allow=True)
    assert record["inspection"]["crop_xyxy"][:2] == [0, 0]  # 15% of the box reaches past the corner
    assert "touches_border" not in record["reasons"] and result["decision"] == "selected"


def test_a_request_without_a_relation_sends_no_overview():
    pixels = (600, 300, 640, 340)  # 40 px: under a 64 px minimum, so doubtful, but nothing in the request is relative
    config = {**CONFIG, "verification": {**VERIFICATION, "allow_cloud_on_doubt": True, "min_box_px": 64}}
    verifier = Verifier()
    result, record = check("quả bóng đỏ", selected(pixels=pixels), scene(pixels=pixels), verifier, config=config)
    assert record["reasons"] == ["box_too_small"] and result["decision"] == "selected"
    assert [p["type"] for p in verifier.requests[0]["input"][0]["content"]] == ["input_text", "input_image"]


@pytest.mark.parametrize("name,query,colour,reply,asked", [
    ("clear", QUERY, "red", answer(), 0), ("side", SIDE, "red", answer(), 0), ("colour", QUERY, "pink", answer(), 1),
    ("match", MORE, "red", answer(attributes="match"), 1), ("unknown", MORE, "red", answer(attributes="unknown"), 1),
    ("timeout", MORE, "red", TimeoutError(), 1), ("mismatch", MORE, "red", answer(attributes="mismatch"), 1)])
def test_one_extra_call_max(name, query, colour, reply, asked):
    verifier = Verifier(reply)
    record = check(query, selected(query), scene(colour), verifier, allow=True)[1]
    assert len(verifier.requests) == asked == record["cloud_calls"]


def test_the_cloud_is_never_asked_unless_allowed():
    verifier = Verifier()
    query = MORE
    assert check(query, selected(query), scene("red"), verifier, allow=False)[0]["decision"] == "ask"
    assert verifier.requests == []


def test_offline_never_network(monkeypatch):
    attempts = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: attempts.append(a) or (_ for _ in ()).throw(
        AssertionError("network used")))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-offline")
    for query, colour in ((QUERY, "red"), (QUERY, "pink"), ("quả bóng đỏ bên trái", "red"), ("quả bóng đen", "red")):
        check(query, selected(query), scene(colour), allow=False)
    for proposal in (NOT_FOUND, AMBIGUOUS):
        check(QUERY, proposal, scene("pink"), allow=False)
    gv.build_verify_request(QUERY, b"jpeg", CONFIG)
    assert attempts == []


def test_a_cloud_failure_without_a_key_is_a_question_not_a_crash(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    query = MORE
    result, record = check(query, selected(query), scene("red"), allow=True)
    assert result["decision"] == "ask" and record["cloud"]["error"] == "ValueError" and record["cloud_calls"] == 1


def test_cancel_stops_instead_of_answering():
    class Cancel:
        def __init__(self, at):
            self.at, self.n = at, 0

        def is_set(self):
            self.n += 1
            return self.n >= self.at
    query = MORE
    for at in (1, 2, 3):
        with pytest.raises(ValueError, match="cancelled"):
            check(query, selected(query), scene("red"), Verifier(answer(attributes="match")), allow=True, cancel=Cancel(at))
    assert check(QUERY, NOT_FOUND, None, cancel=Cancel(1))[0] == NOT_FOUND  # nothing to verify, nothing to cancel


# ---------------------------------------------------------------- what must not change
def test_public_signatures_unchanged():
    expected = {"build_request": "(image_png: 'bytes', query: 'str', image_wh: 'tuple', config: 'dict') -> 'dict'",
                "query_openai": "(request: 'dict', timeout_s: 'float') -> 'dict'",
                "extract_proposal": "(response: 'dict', query: 'str') -> 'dict'"}
    assert {name: str(inspect.signature(getattr(grounding, name))) for name in expected} == expected
    assert hashlib.sha256(grounding.INSTRUCTIONS.encode()).hexdigest() == (
        "db7613ddba6d4484d199d70a6e51ee26a5573ab147f6b12df442bfd9dac53c31")
    assert hashlib.sha256(json.dumps(grounding.SCHEMA, sort_keys=True).encode()).hexdigest() == (
        "37d324ab7201382874a6fb3f019de1bf161ab9e91f8964fd5ac8457e3ad07ccb")


def test_the_first_request_does_not_depend_on_the_switch():
    config = {"model": "m", "image_detail": "high", "max_output_tokens": 4096, "reasoning_effort": "low"}
    plain = grounding.build_request(b"\xff\xd8abc", QUERY, (WIDTH, HEIGHT), config)
    for block in (VERIFICATION, gv.DEFAULTS, {**VERIFICATION, "allow_cloud_on_doubt": True}):
        assert grounding.build_request(b"\xff\xd8abc", QUERY, (WIDTH, HEIGHT), {**config, "verification": block}) == plain


def test_switched_off_returns_the_same_proposal():
    for proposal in (selected(), selected("quả bóng hồng"), NOT_FOUND, AMBIGUOUS):
        for config in ({"verification": gv.DEFAULTS}, {}, {"verification": None}):
            result, record = gv.verify_selection(QUERY, proposal, scene("pink"), config)
            assert result == proposal and record["outcome"] == "disabled" and record["cloud_calls"] == 0


def test_the_checked_in_configs_validate_and_stay_off():
    p2 = json.loads((GROUNDING / "p2_bbox_baseline/config.json").read_text())["verification"]
    runtime = json.loads((GROUNDING / "p6_robot_local/config.json").read_text())["grounding"]["verification"]
    for block in (p2, runtime):
        assert gv.validate_config(block) == gv.DEFAULTS and block["enabled"] is False
        assert block["allow_cloud_on_doubt"] is False


@pytest.mark.parametrize("key,bad", [("enabled", 1), ("allow_cloud_on_doubt", "yes"), ("padding_fraction", .31),
                                     ("padding_fraction", -.01), ("min_box_px", 7), ("min_box_px", 65), ("min_box_px", 16.5),
                                     ("min_box_px", True), ("min_colour_fraction", .49), ("min_colour_fraction", .91),
                                     ("timeout_s", .49), ("timeout_s", 2.01), ("timeout_s", float("nan")),
                                     ("max_output_tokens", 63), ("max_output_tokens", 257), ("unknown_key", 1)])
def test_config_ranges(key, bad):
    with pytest.raises(ValueError):
        gv.validate_config({**gv.DEFAULTS, key: bad})
    with pytest.raises(ValueError):
        check(QUERY, selected(), scene(), config={**CONFIG, "verification": {**VERIFICATION, key: bad}})


def test_config_range_edges_are_valid():
    for key, (low, high) in gv._RANGES.items():
        for value in (low, high):
            assert gv.validate_config({key: value})[key] == value


# ---------------------------------------------------------------- the pixel arithmetic
OPENCV = [((30, 30, 200), (0, 217, 200)), ((20, 120, 235), (14, 233, 235)), ((30, 205, 225), (27, 221, 225)),
          ((60, 160, 40), (65, 191, 160)), ((200, 80, 30), (111, 217, 200)), ((170, 50, 130), (140, 180, 170)),
          ((160, 90, 235), (166, 157, 235)), ((255, 255, 255), (0, 0, 255)), ((0, 0, 0), (0, 0, 0)),
          ((255, 0, 0), (120, 255, 255)), ((0, 255, 0), (60, 255, 255)), ((0, 0, 255), (0, 255, 255)),
          ((128, 127, 129), (165, 4, 129)), ((3, 2, 1), (105, 170, 3)), ((10, 200, 10), (60, 242, 200)),
          ((250, 251, 252), (15, 2, 252)), ((87, 13, 222), (169, 240, 222)), ((1, 254, 3), (60, 254, 254))]


def test_hsv_equals_opencv_values():
    """Reference values taken from cv2.cvtColor(..., COLOR_BGR2HSV) (4.5.4); the replica matches all 2^24 colours."""
    h, s, v = gv.bgr_to_hsv(np.array([p for p, _ in OPENCV], np.uint8))
    assert [tuple(x) for x in np.stack([h, s, v], -1).tolist()] == [q for _, q in OPENCV]


def test_hsv_equals_opencv_when_available():
    cv2 = pytest.importorskip("cv2")
    colours = np.random.default_rng(7).integers(0, 256, (4096, 1, 3), dtype=np.uint8)
    h, s, v = gv.bgr_to_hsv(colours)
    assert (np.stack([h, s, v], -1) == cv2.cvtColor(colours, cv2.COLOR_BGR2HSV)).all()


def test_hue_bands_cover_the_circle_without_overlap():
    names = [gv.COLOURS[i] for i in gv._HUE]
    assert len(names) == 180
    for name, low, high in gv._BANDS:
        assert {names[h] for h in range(low, high + 1)} == {name}
    assert sum(high - low + 1 for _, low, high in gv._BANDS) == 180


# ---------------------------------------------------------------- the real Manager.run
QUERY_CHECK = MORE


def drive(world, query, colour, calls, verifier_reply=None, until=None, hook=None):
    """Manager.run with a camera that shows `colour`, a fake first answer and a fake second look; returns (state, seeds)."""
    world.config["grounding"]["verification"] = {**VERIFICATION, "allow_cloud_on_doubt": True}
    world.patch.setattr(sys.modules["cv2"], "imdecode", lambda *_: scene(colour), raising=False)
    manager, seeds = world.manager(), []
    first = {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps(selected(query))}]}]}

    def cloud(request, timeout_s):
        calls.append(request)
        if len(calls) == 1:
            if hook:
                hook(manager)
            return first
        if isinstance(verifier_reply, Exception):
            raise verifier_reply
        return verifier_reply

    def perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, task_id, target_ready=None,
                   *_):
        ready.set()
        while not cancel.is_set():
            if seed_box.read(timeout=.02) is not None and not seeds:  # the slot keeps the last box: count the first sight
                seeds.append(task_id)
    world.patch.setattr(grounding, "query_openai", cloud)
    world.patch.setattr(world.runtime, "perception", perception)
    code, reply = manager.submit({"query": query})
    assert (code, reply["status"]) == (202, "checking")
    end = time.monotonic() + 10
    while manager.active and time.monotonic() < end:
        if until and until(manager, seeds):
            manager.cancel.set()
        time.sleep(.005)
    manager.task_thread.join(5)
    assert not manager.active
    world.camera_is_free()
    return manager.snapshot(), seeds, manager


def test_verifier_timeout_blocks_action(world):
    calls = []
    state, seeds, manager = drive(world, QUERY_CHECK, "red", calls, TimeoutError())
    assert len(calls) == 2 and "grounding ask" in state["reason"]
    assert state["state"] == "NEEDS_CLARIFICATION" and state["answer"] == ASK and state["accepted"] is False
    assert seeds == [] and world.events == [] and state["motion_requests_sent"] == 0 and state["forward_requests_sent"] == 0
    run = next(Path(world.config["runs_dir"]).iterdir())
    record = json.loads((run / "verification.json").read_text())
    assert record["outcome"] == "unconfirmed" and record["cloud"]["error"] == "TimeoutError" and record["cloud_calls"] == 1
    assert json.loads((run / "grounding.json").read_text())["decision"] == "selected"  # the first answer is kept as it was


@pytest.mark.parametrize("reply,state_name", [(answer(colour="mismatch"), "NOT_FOUND"), (answer(colour="unknown"), "NEEDS_CLARIFICATION"),
                                              (TimeoutError(), "NEEDS_CLARIFICATION")])
def test_a_pink_object_never_reaches_the_seed_or_the_owner(world, reply, state_name):
    calls = []
    state, seeds, _ = drive(world, QUERY, "pink", calls, reply)
    assert len(calls) == 2 and state["state"] == state_name  # the pixels only raised the doubt; the second look decided
    assert seeds == [] and world.events == [] and state["accepted"] is False and state["motion_requests_sent"] == 0


@pytest.mark.parametrize("query", [QUERY, SIDE])
def test_a_clear_selection_still_reaches_the_seed(world, query):
    calls = []
    state, seeds, _ = drive(world, query, "red", calls, until=lambda manager, seeds: bool(seeds))
    assert len(calls) == 1 and len(seeds) == 1  # one cloud call only: nothing was doubtful


def test_a_confirmed_doubtful_selection_reaches_the_seed(world):
    calls = []
    reply = answer(attributes="match")
    state, seeds, _ = drive(world, QUERY_CHECK, "red", calls, reply, until=lambda manager, seeds: bool(seeds))
    assert len(calls) == 2 and len(seeds) == 1


def test_a_cancel_during_verification_stops_the_task(world):
    calls = []
    state, seeds, _ = drive(world, QUERY_CHECK, "red", calls, answer(attributes="match"), hook=lambda m: m.cancel.set())
    assert len(calls) == 1 and "cancelled" in state["reason"] and state["answer"] == "Mình dừng rồi."
    assert seeds == [] and world.events == [] and state["accepted"] is False and state["motion_requests_sent"] == 0


def test_the_runtime_config_check_refuses_a_bad_block(world):
    world.runtime.validate_config(json.loads(json.dumps(world.config)))  # the shipped config has no block: valid
    for bad in ({"enabled": "yes"}, {"timeout_s": 5}, {"nope": 1}):
        config = json.loads(json.dumps(world.config))
        config["grounding"]["verification"] = bad
        with pytest.raises(ValueError):
            world.runtime.validate_config(config)
    config["grounding"]["verification"] = dict(VERIFICATION)
    world.runtime.validate_config(config)


# ---------------------------------------------------------------- the cache cannot bypass the check
@pytest.fixture
def p4(monkeypatch):
    path = GROUNDING / "p4_search"
    monkeypatch.syspath_prepend(str(path))
    for name in ("p4_backends_t7", "search"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location("p4_backends_t7", path / "backends.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import search
    yield SimpleNamespace(backends=module, Finished=search.Finished)
    sys.modules.pop("search", None)


class Transport:
    def __init__(self):
        self.calls = []

    def now(self):
        return 101.

    def state(self):
        return {"body_heading_deg": 0.}

    def rpc(self, method, **params):
        self.calls.append(method)
        return {"status": "ok"}


def cached_world(tmp_path, p4, decision, monkeypatch):
    capture = tmp_path / "capture"
    capture.mkdir()
    (capture / "capture.json").write_text(json.dumps({"image_sha256": "abc"}))
    (capture / "frame.jpg").write_bytes(b"jpeg")
    old = tmp_path / "old_bbox"
    old.mkdir()
    block = {**VERIFICATION, "allow_cloud_on_doubt": True}
    (old / "resolved_config.json").write_text(json.dumps({
        "model": "m", "reasoning_effort": "low", "image_detail": "high", "max_output_tokens": 4096, "timeout_s": 90,
        "calibration": "c.npz", "verification": block, "query": QUERY}))
    prior = {"candidates": [{"label": QUERY, "bbox": box_of()}, {"label": "quả bóng", "bbox": box_of((900, 100, 1000, 200))}],
             "capture_dir": str(capture), "bbox_run": str(old), "image_sha256": "abc", "captured_at_s": 100.,
             "pose": {"body_heading_deg": 0.}}
    transport, ran = Transport(), []
    backend = p4.backends.PipelineBackend(transport, tmp_path / "out", [])
    backend.out.mkdir()

    def run(cmd, **kwargs):
        ran.append(cmd)
        if cmd[1].endswith("p2_bbox_baseline/run.py"):  # what the real script writes: the verdict of the second look
            bbox = Path(cmd[cmd.index("--output-dir") + 1])
            bbox.mkdir()
            proposal = {"decision": decision, "label": None, "bbox": None, "clarification": ASK if decision == "ask" else None,
                        "candidates": []}
            (bbox / "result.json").write_text(json.dumps({"decision": decision, "proposal": proposal, "observation_id": "o1"}))
            if decision == "selected":
                (bbox / "result.json").write_text(json.dumps({"decision": "selected", "proposal": selected(), "observation_id": "o1"}))
        return SimpleNamespace(returncode=0 if decision != "selected" or "pipeline.py" not in cmd[1] else 1, stdout="", stderr="")
    monkeypatch.setattr(p4.backends.subprocess, "run", run)
    return backend, prior, transport, ran


@pytest.mark.parametrize("decision,status", [("not_found", "not_found_in_observed_views"), ("ask", "needs_clarification")])
def test_cached_selection_cannot_bypass(tmp_path, p4, monkeypatch, decision, status):
    backend, prior, transport, ran = cached_world(tmp_path, p4, decision, monkeypatch)
    with pytest.raises(p4.Finished) as caught:
        backend.resume_candidate(prior, 0, QUERY)
    assert caught.value.status == status
    assert backend.plans == {} and transport.calls == [] and len(ran) == 1  # no pipeline, no geometry, no execute_target
    assert "geometry.json" not in " ".join(map(str, ran))
    saved = json.loads((backend.out / "cached_bbox_config.json").read_text())
    assert saved["verification"] == {**VERIFICATION, "allow_cloud_on_doubt": True}  # the block is carried into the replay
    assert "--proposal-json" in ran[0] and "--api" not in ran[0]


def test_a_cached_selection_that_stays_selected_goes_on(tmp_path, p4, monkeypatch):
    backend, prior, transport, ran = cached_world(tmp_path, p4, "selected", monkeypatch)
    with pytest.raises(RuntimeError, match="cached target planning failed"):
        backend.resume_candidate(prior, 0, QUERY)
    assert len(ran) == 2 and ran[1][1].endswith("r1_target_control/pipeline.py")


def test_a_cached_config_without_the_block_is_replayed_as_before(tmp_path, p4, monkeypatch):
    backend, prior, _, _ = cached_world(tmp_path, p4, "selected", monkeypatch)
    old = Path(prior["bbox_run"]) / "resolved_config.json"
    config = json.loads(old.read_text())
    del config["verification"]
    old.write_text(json.dumps(config))
    with pytest.raises(RuntimeError):
        backend.resume_candidate(prior, 0, QUERY)
    assert set(json.loads((backend.out / "cached_bbox_config.json").read_text())) == {
        "model", "reasoning_effort", "image_detail", "max_output_tokens", "timeout_s", "calibration"}


def test_the_p01_contract_lines_of_backends_did_not_move():
    lines = (GROUNDING / "p4_search/backends.py").read_text(encoding="utf-8").splitlines()
    assert "result['target_heading_deg']=captured['pose']['body_heading_deg']" in lines[179]
    assert "'range_is_measured':False" in lines[288]
