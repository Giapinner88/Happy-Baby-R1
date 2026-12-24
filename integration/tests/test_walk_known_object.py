"""An order to walk to the object that was just found: turn to it and look once, no second search. No robot."""
import importlib
import math
from pathlib import Path
import sys
import threading
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "assistant/runtime"))
from test_waist_scan import CONFIG, Scan  # noqa: E402  (also puts p4_search on the path)
import test_detector_sure as sure  # noqa: E402

GONE = {"decision": "not_found"}
PLACE = {"heading_deg": 57., "elevation_deg": -12.}


def seen(heading, elevation=-12.):
    return {"decision": "selected", "identity_key": "x", "bbox": [.4, .4, .6, .6], "target_heading_deg": heading,
            "target_elevation_deg": elevation}


def search(views, **config):
    from search import Search
    scan = Scan()
    scan.world.scenario["observations"] = views
    engine = Search(scan.world, dict(CONFIG, front_gate=True, face_only=True, **config))
    return engine.run("bình cứu hỏa"), scan.world, [e["state"] for e in engine.events]


def test_a_known_object_is_faced_and_seen_once_without_a_scan():
    result, world, states = search([seen(57.7)], known_target=PLACE)
    assert result["status"] == "found" and result["captures"] == 1
    assert world.log == [("body", 57)] and "SCAN_VIEW" not in states and "KNOWN_TARGET_GONE" not in states
    # the walk starts from the new picture, not from the remembered direction
    assert result["action"]["look"]["target_heading_deg"] == 57.7 and result["action"]["look"]["bbox"] == [.4, .4, .6, .6]


def test_a_known_object_that_was_moved_is_searched_as_usual():
    # two looks at the old place, the front view of the search, then the left view shows it; one last look before the walk
    result, world, states = search([GONE, GONE, GONE, seen(150), seen(150)], known_target=PLACE)
    assert result["status"] == "found" and result["action"]["look"]["target_heading_deg"] == 150
    assert "KNOWN_TARGET_GONE" in states and "SCAN_VIEW" in states and result["captures"] == 5


def test_a_known_object_that_stands_elsewhere_in_the_picture_is_walked_to_without_a_new_search():
    result, world, states = search([seen(80), seen(80)], known_target=PLACE)
    assert result["status"] == "found" and "TARGET_MOVED" in states
    assert "KNOWN_TARGET_GONE" not in states and "SCAN_VIEW" not in states
    assert result["action"]["target_heading_deg"] == result["action"]["look"]["target_heading_deg"] == 80
    assert world.log == [("body", 57), ("body", 80)] and result["captures"] == 2


def test_an_object_that_moves_while_the_robot_turns_to_it_is_followed_once():
    result, world, states = search([seen(30), seen(50), seen(50)])
    assert result["status"] == "found" and result["action"]["look"]["target_heading_deg"] == 50
    assert states.count("TARGET_MOVED") == 1 and "SCAN_VIEW" not in states


def test_a_cancel_during_the_turn_to_a_known_object_ends_it():
    from search import Search
    scan = Scan()
    scan.world.scenario.update(observations=[seen(57)], cancel_at_s=.01)
    result = Search(scan.world, dict(CONFIG, front_gate=True, face_only=True, known_target=PLACE)).run("x")
    assert result["status"] == "cancelled" and result["captures"] == 0


@pytest.mark.parametrize("cut_off", [False, True])
def test_pointing_reports_where_the_object_is_also_when_it_is_cut_off(cut_off):
    from search import Search
    scan = Scan()
    scan.world.scenario["observations"] = [seen(20)]

    def point(observation, limit):
        if cut_off:
            raise InterruptedError("cancelled")   # "đi lại đó đi" while the arm is still up
        return {"status": "pointed"}
    scan.world.act_with_waist = point
    result = Search(scan.world, dict(CONFIG, front_gate=True)).run("x")
    assert result["status"] == ("cancelled" if cut_off else "found")
    assert result["target"] == {"heading_deg": 20, "elevation_deg": -12.}


def with_pictures(scan, waist=0.):
    """Pictures on disk, as on the robot."""
    take = scan.world.capture_view

    def capture_view():
        return dict(take(), capture_dir="/view")
    scan.world.capture_view = capture_view
    return scan


def face(heading):
    from search import Search
    scan = with_pictures(Scan())
    scan.world.scenario["observations"] = [seen(heading), seen(heading)]
    engine = Search(scan.world, dict(CONFIG, front_gate=True, face_only=True))
    return engine.run("bình cứu hỏa"), scan.world, [e["state"] for e in engine.events]


def test_an_object_straight_ahead_needs_no_second_look_before_the_walk():
    result, world, states = face(2)
    assert result["status"] == "found" and result["captures"] == 1 and "ALREADY_FACED" in states and "CONFIRM_FACED" not in states
    look = result["action"]["look"]
    assert look["image"] == "/view/frame.jpg" and look["bbox"] == [.4, .4, .6, .6] and look["target_heading_deg"] == 2


def test_after_a_turn_the_object_is_looked_at_again():
    result, world, states = face(30)
    assert result["status"] == "found" and result["captures"] == 2 and "CONFIRM_FACED" in states and "ALREADY_FACED" not in states


# ---- the same word in the same place needs no second opinion ----

def gate(off, score=.12):
    """YOLO with a low score, `off` deg from the expected direction (None: the box is from the watcher's memory)."""
    asked = []

    def verifier(*, candidates, image_id, turn_id, **_):
        asked.append(1)
        return {"verdict": "reject", "selected_id": None, "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}

    pipeline = sure.fg.FrontGatePipeline({"sure_score": .5, "blur_laplacian_min": 0}, verifier=verifier,
                                         detector=sure.Detector([({"fire extinguisher": score}, sure.LEFT)]))
    picture = sure.np.random.default_rng(0).integers(60, 200, (640, 640, 3), sure.np.uint8)
    place = (lambda found: [{**c, "same_place_deg": off} for c in found]) if off is not None else (lambda found: found)
    return pipeline.evaluate_view(picture, "bình cứu hỏa", image_id="i", turn_id="t", scope="search", candidate_filter=place), asked


@pytest.mark.parametrize("off, score", [(.7, .12), (3.99, .0901), (4.7, .1012)])   # the last two: 24 Dec 2026 00:59, refused twice
def test_the_same_word_in_the_same_place_is_taken_without_the_verifier(off, score):
    found, asked = gate(off, score)
    assert found["decision"] == "selected" and not asked


@pytest.mark.parametrize("off", [sure.fg.SAME_PLACE_DEG + .1, None])
def test_farther_away_or_only_remembered_still_goes_to_the_verifier(off):
    found, asked = gate(off)
    assert found["decision"] == "not_found" and asked


def test_only_a_required_direction_seen_in_this_picture_says_how_near():
    from backends import FrontGatePipelineBackend as Backend
    backend = Backend.__new__(Backend)
    backend.directions = lambda *_: [(57.7, -12.), (70., -12.)]
    boxes = [{"bbox_px": 1}, {"bbox_px": 2}]
    backend.expected = dict(PLACE, tolerance_deg=8, required=True)
    assert backend.near_expected(None, None, None, boxes, True) == [{"bbox_px": 1, "same_place_deg": pytest.approx(.7, abs=.05)}]
    assert backend.near_expected(None, None, None, boxes, False) == [{"bbox_px": 1}]
    backend.expected.update(required=False, chosen=True)      # chosen before: the near one, not its twin; when it moved, any of them
    assert backend.near_expected(None, None, None, boxes, True) == [{"bbox_px": 1, "same_place_deg": pytest.approx(.7, abs=.05)}]
    backend.expected["heading_deg"] = 30.
    assert backend.near_expected(None, None, None, boxes, True) == boxes
    backend.expected.update(heading_deg=57., chosen=False)
    assert backend.near_expected(None, None, None, boxes, True) == [{"bbox_px": 1}]


# ---- the assistant remembers the last find ----

@pytest.fixture
def assistant(monkeypatch):
    module = importlib.import_module("r1_assistant.backends")
    kind = next(v for v in vars(module).values() if isinstance(v, type) and "_known_target" in vars(v))
    backend = kind.__new__(kind)
    clock = [100.]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    backend.config = {"mode": "execute"}
    backend.clock = clock
    return backend


def find(backend, query, status="found", **target):
    backend._find_and_point = lambda *_: {"status": status, "target": dict(PLACE, **target)}
    return backend.run({"action": "find_and_point", "query": query}, threading.Event(), lambda _: None)


@pytest.mark.parametrize("first,then,same", [
    ("bình cứu hỏa", "bình cứu hỏa", True), ("cái ghế bên phải", "ghế", True), ("Cái  Ghế", "ghế ở bên trái", True),
    ("bình cứu hỏa", "cánh cửa", False), ("ghế", "ghế màu đỏ", False)])
def test_the_walk_uses_the_direction_of_the_same_thing_only(assistant, first, then, same):
    assistant._agent = lambda method: {"body_heading_deg": 0.}
    find(assistant, first)
    assert assistant._known_target({"query": then}) == (PLACE if same else None)


@pytest.mark.parametrize("first, at, then, same", [
    ("cái ghế", 5., "cái ghế sau lưng bạn", False), ("cái ghế", 5., "ghế ở đằng sau", False), ("cái ghế", 5., "cái ghế phía sau bạn ấy", False),
    ("cái ghế", 5., "cái ghế bên trái bạn", False), ("cái ghế", 5., "cái ghế bên phải", False), ("cái ghế", 57., "cái ghế bên phải", False),
    ("cái ghế", -57., "cái ghế bên phải bạn", True), ("cái ghế", 170., "cái ghế sau lưng bạn", True),
    ("cái ghế sau lưng bạn", 5., "cái ghế", True), ("cái ghế sau lưng bạn", 5., "cái ghế ở đằng sau", True)])
def test_a_place_in_the_order_means_the_chair_there_and_not_the_remembered_one(assistant, first, at, then, same):
    assistant._agent = lambda method: {"body_heading_deg": 0.}
    find(assistant, first, heading_deg=at)
    assert (assistant._known_target({"query": then}) is not None) is same


def test_without_the_heading_of_the_robot_a_named_side_is_searched(assistant):
    def broken(method):
        raise OSError
    assistant._agent = broken
    find(assistant, "ghế")
    assert assistant._known_target({"query": "ghế bên trái"}) is None


def test_after_the_turn_the_place_is_over(assistant, monkeypatch, tmp_path):
    """The robot faces what was behind it: a second search for "sau lưng" would turn it round again, to the chair that was in front."""
    path = tmp_path / "approach.json"
    path.write_text('{"execute": true, "rolling": {"max_total_commanded_m": 8, "max_duration_s": 100}}')
    assistant.config = {"mode": "execute", "approach_config": str(path), "search": {"approach_search": True, "relocate_rounds": 1}}
    asked = []
    ends = [{"status": "target_lost_after_recenter"}, {"status": "found", "action": {"look": {}}}, {"status": "not_found_in_observed_views"}]
    assistant._face = lambda task, *_: asked.append(task["query"]) or ends[len(asked) - 1]
    assistant._last_heading = lambda state: 170.
    assistant._search_blocked = lambda *_: None
    rounds = []
    assistant._approach_round = lambda task, *_: rounds.append(task["query"]) or ({"state": "NOT_FOUND", "reason": "target_lost"}, .5)
    assistant._approach({"query": "cái ghế sau lưng bạn"}, threading.Event(), lambda _: None)
    assert asked == ["cái ghế sau lưng bạn", "cái ghế", "cái ghế"] and rounds == ["cái ghế"]


def test_a_find_that_the_walk_order_cut_off_is_remembered(assistant):
    find(assistant, "bình cứu hỏa", status="cancelled")
    assert assistant._known_target({"query": "bình cứu hỏa"}) == PLACE


def test_the_memory_is_used_once_and_ends_after_one_minute(assistant):
    find(assistant, "ghế")
    assert assistant._known_target({"query": "ghế"}) == PLACE and assistant._known_target({"query": "ghế"}) is None
    find(assistant, "ghế")
    assistant.clock[0] += assistant.KNOWN_S + 1
    assert assistant._known_target({"query": "ghế"}) is None


def test_a_new_search_forgets_the_old_place(assistant):
    find(assistant, "ghế")
    assistant._find_and_point = lambda *_: {"status": "not_found_in_observed_views"}
    assistant.run({"action": "find_and_point", "query": "ghế"}, threading.Event(), lambda _: None)
    assert assistant._known_target({"query": "ghế"}) is None


@pytest.mark.parametrize("bad", [math.nan, None])
def test_a_direction_that_is_not_a_number_is_not_remembered(assistant, bad):
    find(assistant, "ghế", elevation_deg=bad)
    assert assistant._known_target({"query": "ghế"}) is None


@pytest.mark.parametrize("fits", [True, False])
def test_a_second_search_in_one_order_keeps_the_loaded_depth_model(assistant, monkeypatch, tmp_path, fits):
    path = tmp_path / "approach.json"
    path.write_text("{}")
    assistant.config = {"approach_config": str(path)}
    closed = []
    first = assistant.loaded = types.SimpleNamespace(fits=lambda _: fits, close=lambda: closed.append(1))
    monkeypatch.setitem(sys.modules, "runtime", types.SimpleNamespace(preload=lambda _: "new"))
    assistant._load_model()
    assert (assistant.loaded is first, closed) == ((True, []) if fits else (False, [1]))
