"""YOLOE decides alone when it is sure; the verifier only sees the doubtful boxes."""
import json
from pathlib import Path
import sys

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"))
import front_gate as fg  # noqa: E402

NAMES = ("bottle", "fire extinguisher", "chair", "office chair", "door", "tv", "laptop", "ladder", "couch", "stool", "computer monitor", "person")


class Detector(fg.Yolo26Detector):
    """The real code after the network; things: {word: score} and place in pixels of a 640 x 640 picture."""
    open_vocabulary, names, model_path = True, NAMES, "none"

    def __init__(self, things):
        self.things = things

    def _get_session(self):
        scores = np.full((1, 8, len(NAMES)), -9.0, np.float32)
        boxes = np.full((1, 8, 4), .005, np.float32)
        for row, (words, box) in enumerate(self.things):
            boxes[0, row] = np.array(box) / 640      # the network answers in fractions of its input
            for word, score in words.items():
                scores[0, row, NAMES.index(word)] = np.log(score / (1 - score))
        return type("Session", (), {"run": staticmethod(lambda _names, _feed: (scores, boxes))})


def look(things, query, answer="reject", **config):
    asked = []

    def verifier(*, candidates, image_id, turn_id, **_):
        asked.append([c["class_name"] for c in candidates])
        chosen = candidates[0]["candidate_id"] if answer == "selected" else None
        return {"verdict": answer, "selected_id": chosen, "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}

    gate = fg.FrontGatePipeline({"sure_score": .5, "blur_laplacian_min": 0, **config}, detector=Detector(things), verifier=verifier,
                                grounder=lambda *a, **k: pytest.fail("the slow second look"))
    picture = np.random.default_rng(0).integers(60, 200, (640, 640, 3), np.uint8)
    return gate.evaluate_view(picture, query, image_id="i", turn_id="t", scope="search"), asked


LEFT, RIGHT = (150, 300, 60, 200), (500, 300, 60, 200)


def test_a_sure_box_needs_no_verifier():
    # 23 Dec 2026: score 0.67 and 0.55 in a dark room, and Qwen said NO to the small crop both times.
    found, asked = look([({"fire extinguisher": .55, "bottle": .4}, LEFT)], "bình cứu hỏa")
    assert found["decision"] == "selected" and found["verifier_status"] == "skipped" and not found["verifier_called"] and asked == []


@pytest.mark.parametrize("things, query, looks", [
    ([({"fire extinguisher": .45}, LEFT)], "bình cứu hỏa", 2),                    # not sure; narrow, so shown twice
    ([({"bottle": .57, "ladder": .7}, LEFT)], "chai nước", 2),                    # another word fits better
    ([({"bottle": .57, "fire extinguisher": .7}, LEFT)], "chai nước", 1),         # an extinguisher, and no second chance
    ([({"bottle": .73, "fire extinguisher": .33}, LEFT)], "bình nước", 1),        # also when its own word is the weaker one
    ([({"chair": .9}, LEFT)], "ghế màu đỏ", 1),                                   # YOLO knows no colour
    ([({"chair": .9}, LEFT)], "ghế bên phải cái bàn", 1),                         # a place next to another thing
    ([({"chair": .9}, LEFT)], "ghế phía sau cái bàn", 1),
])
def test_the_verifier_decides_the_doubtful_ones(things, query, looks):
    found, asked = look(things, query)
    assert found["decision"] == "not_found" and len(asked) == looks


WIDE = (300, 200, 200, 100)


@pytest.mark.parametrize("things", [
    [({"chair": .88, "laptop": .34, "tv": .13}, LEFT)],      # the back of a monitor, 24 Dec 2026 00:57:53, 00:58:18 and 00:58:49
    [({"chair": .87, "tv": .12}, LEFT)],                     # a weak second word is enough when it is a screen
    [({"chair": .87}, WIDE)],                                # no second word at all, but no chair is twice as wide as tall
])
def test_the_back_of_a_monitor_is_no_sure_chair(things):
    found, asked = look(things, "cái ghế")
    assert found["decision"] == "not_found" and asked == [["chair"]] and found["candidates"][0]["doubt"]


@pytest.mark.parametrize("things, query", [
    ([({"chair": .77, "ladder": .55}, LEFT)], "cái ghế"),                              # a folding chair looks like a ladder too
    ([({"chair": .87, "tv": .04}, LEFT)], "cái ghế"),
    ([({"chair": .6, "laptop": .5}, WIDE), ({"chair": .77}, RIGHT)], "cái ghế"),       # the clear one wins without a question
    ([({"bottle": .7, "fire extinguisher": .3}, LEFT), ({"bottle": .55}, RIGHT)], "bình nước"),   # the real bottle, though it scores less
    ([({"bottle": .9, "fire extinguisher": .1}, LEFT)], "bình nước"),                    # a trace of the other word on a clear bottle
    ([({"fire extinguisher": .6, "bottle": .5}, LEFT)], "bình cứu hỏa"),                 # the extinguisher was asked for
    ([({"tv": .8, "computer monitor": .5, "laptop": .07}, WIDE)], "cái tivi"),          # the most "laptop" on a TV in the stored simulation pictures
    ([({"chair": .9, "couch": .1, "stool": .08}, LEFT)], "cái ghế"),                    # an armchair
    ([({"chair": .6, "couch": .4}, LEFT), ({"chair": .55}, RIGHT)], "cái ghế"),         # the clear chair wins over the sofa without a question
    ([({"tv": .8, "laptop": .7}, LEFT), ({"tv": .55}, RIGHT)], "màn hình"),             # and the TV over the laptop
    ([({"bottle": .8}, WIDE)], "chai nước"),
])
def test_a_clear_object_still_needs_no_verifier(things, query):
    found, asked = look(things, query)
    assert found["decision"] == "selected" and asked == [] and "doubt" not in found["selected_candidate"]


def refuse_first(things, query, **place):
    """The verifier refuses the first crops and accepts every later one; returns the result and how many it was asked."""
    asked = []

    def verifier(*, candidates, image_id, turn_id, **_):
        asked.append(len(candidates))
        chosen = candidates[0]["candidate_id"] if len(asked) > 1 else None
        return {"verdict": "selected" if chosen else "reject", "selected_id": chosen, "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}

    gate = fg.FrontGatePipeline({"sure_score": .5, "blur_laplacian_min": 0}, detector=Detector(things), verifier=verifier)
    picture = np.random.default_rng(0).integers(60, 200, (640, 640, 3), np.uint8)
    return gate.evaluate_view(picture, query, image_id="i", turn_id="t", scope="search",
                              candidate_filter=lambda found: [{**c, **place} for c in found]), asked


NARROW, BROAD = (300, 300, 30, 100), (300, 300, 100, 100)


@pytest.mark.parametrize("score, box, place, seen", [
    (.23, NARROW, {}, True),                        # the extinguisher with the green strap, 24 Dec 2026 00:56:26
    (.09, NARROW, {}, False),
    (.23, BROAD, {}, False),
])
def test_a_refused_box_with_a_reason_is_shown_again_with_more_room(score, box, place, seen):
    found, asked = refuse_first([({"fire extinguisher": score}, box)], "bình cứu hỏa", **place)
    assert (found["decision"] == "selected") is seen and len(asked) == 1 + seen
    assert not seen or found["wider_look"] and found["verifier_status"] == "selected"


def test_what_looks_like_a_screen_gets_no_second_chance():
    # the monitor back again after the turn: YOLO 0.33, 5.7 deg from the first direction, and the verifier was right to refuse it
    found, asked = refuse_first([({"chair": .33, "laptop": .4}, WIDE)], "cái ghế", same_place_deg=5.7)
    assert found["decision"] == "not_found" and asked == [1]


@pytest.mark.parametrize("extra", [{}, {"same_place_deg": 1.}])
def test_what_was_refused_before_is_never_taken_by_yolo_alone(extra):
    gate = fg.FrontGatePipeline({"sure_score": .5}, detector=Detector([]), verifier=None)
    box = {"score": .9, "bbox_px": [10, 10, 90, 90], "bbox_norm_1000": {"x_min": 100, "y_min": 100, "x_max": 900, "y_max": 900}, **extra}
    parsed = fg.parse_query("cái ghế")
    assert gate._sure([box], parsed) is box
    assert gate._sure([{**box, "refused_before": True}], parsed) is None


def test_a_rival_on_another_box_or_with_the_same_noun_does_not_count():
    found, asked = look([({"chair": .6, "office chair": .8}, LEFT), ({"tv": .9}, RIGHT)], "ghế")
    assert found["decision"] == "selected" and asked == []


@pytest.mark.parametrize("query, place", [("cánh cửa bên phải", RIGHT), ("cánh cửa bên trái nhé", LEFT), ("cánh cửa", LEFT),
                                         ("cánh cửa sau lưng", LEFT), ("cánh cửa ở phía sau bạn ấy", LEFT)])
def test_the_named_side_picks_among_the_sure_ones(query, place):
    found, asked = look([({"door": .8}, LEFT), ({"door": .6}, RIGHT)], query)
    x0, _, x1, _ = found["selected_candidate"]["bbox_px"]
    assert abs((x0 + x1) / 2 - place[0]) < 2 and asked == []


@pytest.mark.parametrize("doubt, named", [("fire extinguisher", True), (None, False), ("shape", False), ("tv", False)])
def test_qwen_is_told_that_an_extinguisher_is_no_bottle(monkeypatch, doubt, named):
    # asked only for a bottle, Qwen said yes to 17 of 20 lone extinguishers
    asked = []
    monkeypatch.setattr(fg, "_post_json", lambda _url, body, _timeout: asked.append(body["messages"][0]["content"][-1]["text"]) or {
        "choices": [{"message": {"content": "NO"}}]})
    fg.QwenHttpVerifier("http://unused")(query="bình nước", crop_jpeg=b"", context_jpeg=None, image_id="i", turn_id="t",
                                         candidates=[{"tag": "R1", "candidate_id": "c", **({"doubt": doubt} if doubt else {})}])
    assert ("A fire extinguisher is NOT a bottle" in asked[0]) == named and (" is NOT a " in asked[0]) == named


def test_no_slow_second_look_with_yoloe():
    found, _ = look([], "màn hình bên phải")
    assert found["decision"] == "not_found"


def test_shipped_configuration_and_names():
    config = json.loads((ROOT / "assistant/config/front_gate.json").read_text(encoding="utf-8"))
    assert fg.validate_front_gate_config(config)["sure_score"] == .5
    assert [fg.vocabulary_word(q) for q in ("cánh cửa", "cái cửa màu trắng", "cửa sổ", "bình chữa cháy", "cửa hàng")] == [
        "door", "door", "window", "fire extinguisher", None]
    assert set(fg._PHRASE_TO_ENGLISH.values()) <= set(fg.VOCABULARY)


@pytest.mark.parametrize("query,shown,chosen,questions", [
    ("tìm bàn ăn", {"R2": "dining table"}, "b", 2), ("tìm bàn ăn", {}, None, 2),
    ("tìm bàn ăn", {"R1": "dining table", "R2": "dining table"}, "b", 2),            # both are: the box with the higher score
    ("tìm bàn trà", {"R1": "low coffee table", "R2": "low coffee table dining table"}, "a", 4)])
def test_a_named_kind_of_table_is_asked_box_by_box(monkeypatch, query, shown, chosen, questions):
    import base64
    import cv2
    import numpy as np
    asked = []

    def post(_url, body, _timeout):
        picture, text = body["messages"][0]["content"]
        tile = cv2.imdecode(np.frombuffer(base64.b64decode(picture["image_url"]["url"].split(",")[1]), np.uint8), cv2.IMREAD_COLOR)
        tag = "R1" if tile[200, 128, 0] > 128 else "R2"      # the first box is bright, the second dark
        assert tile.shape[:2] == (256, 256)
        noun = text["text"].split("show a ")[1].split("?")[0]
        asked.append((tag, noun))
        return {"choices": [{"message": {"content": "YES" if noun in shown.get(tag, "") else "NO"}}]}
    monkeypatch.setattr(fg, "_post_json", post)
    image = np.zeros((400, 800, 3), np.uint8)
    image[:, :400] = 255
    boxes = [{"tag": "R1", "candidate_id": "a", "score": .5, "bbox_px": [50, 100, 250, 300]}, {"tag": "R2", "candidate_id": "b", "score": .7, "bbox_px": [500, 100, 700, 300]}]
    reply = fg.QwenHttpVerifier("http://unused")(query=query, crop_jpeg=fg.build_crop_canvas(image, boxes), candidates=boxes, context_jpeg=None, image_id="i", turn_id="t")
    assert reply["selected_id"] == chosen and reply["verdict"] == ("selected" if chosen else "reject") and len(asked) == questions


def test_a_sure_table_is_not_sure_for_a_named_kind():
    assert fg.parse_query("đi tới cái bàn").kind is None and fg.parse_query("cái ghế cạnh bàn ăn").kind is None
    assert fg.parse_query("đi tới bàn ăn").kind == ("dining table", None) and fg.parse_query("bàn trà").kind[1] == "dining table"


# ---- 24 Dec 2026: a sofa and a table with a trash can as a chair, a laptop as a TV ----

def verdict(monkeypatch, things, query, yes=()):
    """The gate with the real Qwen adapter; yes: words of the questions that Qwen answers with YES. Returns the result and the questions."""
    asked = []

    def post(_url, body, _timeout):
        text = body["messages"][0]["content"][-1]["text"]
        asked.append(text)
        return {"choices": [{"message": {"content": ("YES" if any(w in text for w in yes) else "NO") if "main object" in text else "YES R1"}}]}
    monkeypatch.setattr(fg, "_post_json", post)
    gate = fg.FrontGatePipeline({"sure_score": .5, "blur_laplacian_min": 0}, detector=Detector(things), verifier=fg.QwenHttpVerifier("http://unused"))
    picture = np.random.default_rng(0).integers(60, 200, (640, 640, 3), np.uint8)
    return gate.evaluate_view(picture, query, image_id="i", turn_id="t", scope="search"), asked


@pytest.mark.parametrize("words", [
    {"chair": .77, "couch": .33, "stool": .63},      # the sofa, 15:11:38
    {"chair": .82, "stool": .295},                   # the round table with the trash can, 15:16:19
    {"chair": .86, "stool": .605},                   # the same, 15:08:33
    {"chair": .89, "stool": .179},                   # YOLO was surest here
    {"chair": .83, "couch": .409, "stool": .507},
])
def test_a_sofa_or_a_table_is_no_chair(monkeypatch, words):
    found, asked = verdict(monkeypatch, [(words, LEFT)], "cái ghế", yes=["a sofa or a table"])
    assert found["decision"] == "not_found" and found["verifier_status"] == "rejected" and len(asked) == 1


def test_what_is_a_sofa_for_sure_needs_no_question(monkeypatch):
    # Qwen took the crop of this one for a chair (15:16:19)
    found, asked = verdict(monkeypatch, [({"chair": .81, "couch": .742}, LEFT)], "cái ghế")
    assert found["decision"] == "not_found" and asked == []


def test_the_nearest_of_several_sure_chairs():
    near, far, corner = (200, 400, 100, 200), (450, 250, 60, 100), (620, 500, 40, 270)
    found, asked = look([({"chair": .82}, near), ({"chair": .91}, far), ({"chair": .95}, corner)], "cái ghế")
    assert found["selected_candidate"]["score"] == pytest.approx(.82, abs=.01) and asked == []
    found, _ = look([({"bottle": .82}, near), ({"bottle": .91}, far)], "cái chai")       # on a table lower does not mean nearer
    assert found["selected_candidate"]["score"] == pytest.approx(.91, abs=.01)


def test_a_chair_with_a_trace_of_a_stool_costs_one_question(monkeypatch):
    found, asked = verdict(monkeypatch, [({"chair": .84, "stool": .35}, LEFT)], "cái ghế")
    assert found["decision"] == "selected" and found["verifier_called"] and len(asked) == 1
    found, asked = verdict(monkeypatch, [({"chair": .4, "stool": .35}, LEFT)], "cái ghế")       # not sure either way: the usual question too
    assert found["decision"] == "selected" and len(asked) == 2


SCREEN, LAPTOP = (300, 300, 100, 80), (300, 325, 110, 140)      # the whole laptop is 1.9 times as large as its screen


@pytest.mark.parametrize("things", [[({"tv": .81, "laptop": .61}, SCREEN)], [({"tv": .81}, SCREEN), ({"laptop": .61}, LAPTOP)]])
def test_the_screen_of_a_laptop_is_no_tv(monkeypatch, things):
    # 24 Dec 2026 15:34:06, "tìm tivi đi": YOLO alone chose the laptop
    found, asked = verdict(monkeypatch, things, "tivi")
    assert found["decision"] == "not_found" and asked == [] and [c["class_name"] for c in found["lookalikes"]] == ["tv"]
    found, asked = verdict(monkeypatch, things, "màn hình")
    assert found["decision"] == "selected" and found["second_best"] and asked == []
    found, asked = verdict(monkeypatch, things, "máy tính")
    assert found["decision"] == "selected" and "second_best" not in found


@pytest.mark.parametrize("yes, decision", [(["a laptop or a cabinet"], "not_found"), ([], "selected")])
def test_a_trace_of_a_laptop_is_decided_by_the_verifier(monkeypatch, yes, decision):
    found, asked = verdict(monkeypatch, [({"tv": .83, "laptop": .28}, SCREEN)], "tivi", yes=yes)
    assert found["decision"] == decision and len(asked) == 1


def test_a_large_thing_behind_or_below_is_no_rival():
    found, asked = look([({"bottle": .6}, (300, 300, 40, 100)), ({"ladder": .9}, (300, 300, 300, 300))], "chai nước")
    assert found["decision"] == "selected" and asked == []


@pytest.mark.parametrize("query, wearing", [
    ("người mặc áo đen", "black shirt or jacket"), ("đi tới chỗ bạn mặc áo màu xanh dương", "blue shirt or jacket"),
    ("người áo đỏ", "red shirt or jacket"), ("người đang mặc áo khoác", "jacket"), ("cô mặc váy hồng bên trái", "pink dress or skirt"),
    ("người mặc áo trắng quần đen", "white shirt or jacket and black trousers"), ("người đội mũ vàng", "yellow hat"),
    ("chỉ vào người mặc áo cam", "orange shirt or jacket"),
    ("người", None), ("áo đen", None), ("con gấu mặc áo đỏ", None), ("người không mặc áo đen", None), ("cái áo của người đó", None),
    ("ghế đen", None)])
def test_a_person_by_the_clothes(query, wearing):
    parsed = fg.parse_query(query)
    assert parsed.wearing == wearing
    if wearing:
        assert parsed.target_class == "person" and parsed.class_supported and parsed.attributes
        assert fg._english_target_hint(query) == f"person wearing {wearing}"


@pytest.mark.parametrize("query", ["người mặc áo đen", "người mặc áo khoác"])
def test_yolo_finds_the_people_and_the_verifier_picks_one_by_the_clothes(query):
    people = [({"person": .95}, LEFT), ({"person": .9}, RIGHT)]
    found, asked = look(people, query)          # look() fails when Qwen searches the whole picture
    assert found["decision"] == "not_found" and asked == [["person", "person"]]
    found, asked = look(people, query, answer="selected")
    assert found["decision"] == "selected" and found["target_class"] == "person" and found["verifier_called"] and len(asked) == 1


def test_a_person_in_the_same_place_is_still_checked_for_the_clothes():
    gate = fg.FrontGatePipeline({"sure_score": .5}, detector=Detector([]))
    near = [{"score": .9, "same_place_deg": 1.}]
    assert gate._sure(near, fg.parse_query("người mặc áo đen")) is None
    assert gate._sure(near, fg.parse_query("người")) is not None
