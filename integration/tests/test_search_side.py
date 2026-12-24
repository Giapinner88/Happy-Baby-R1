"""A named side decides which side the scan looks at first; every view stays in the scan."""
import importlib.util
import json
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[2] / "assistant/app/experiments/r1_object_grounding/p4_search"
spec = importlib.util.spec_from_file_location("p4_search_side", FOLDER / "search.py")
search = importlib.util.module_from_spec(spec)
spec.loader.exec_module(search)
VIEWS = json.loads((FOLDER / "config.json").read_text(encoding="utf-8"))["scan_views_deg"]


@pytest.mark.parametrize("query", ["bình cứu hỏa bên phải", "bình nước ở bên phải bạn ấy", "cánh cửa phía bên phải của robot",
                                   "ghế bên tay phải kia", "the chair on the right", "chair on your right"])
def test_right_first(query):
    assert search.named_side_first(query, VIEWS) == [[-89, -35], [95, 25]]


@pytest.mark.parametrize("query", ["bình cứu hỏa", "bình cứu hỏa bên trái", "ghế bên phải cái bàn", "ghế bên phải bàn", "áo tay phải dài"])
def test_order_of_the_config(query):
    assert search.named_side_first(query, VIEWS) == VIEWS


def test_order_within_a_side_and_head_only_views():
    waist = [[45, 0], [95, 30], [-45, 0], [-85, -30]]
    assert search.named_side_first("ghế bên phải", waist) == [[-45, 0], [-85, -30], [45, 0], [95, 30]]
    assert search.named_side_first("ghế bên phải", [[None, 25], [None, -25]]) == [[None, -25], [None, 25]]


def test_the_scan_uses_it():
    seen = []

    class Scan(search.Search):
        def __init__(self):
            self.c = {"enable_body": True, "scan_views_deg": VIEWS}
        def check(self): pass
        def log(self, *a, **k): pass
        def _front_gate_check(self, query, initial): return {"decision": "not_found"}
        def turn_body(self, target, head=None): seen.append((target, head)); return target
        def capture_staged(self, *a, **k): return None
        def observe(self, *a): return {"decision": "not_found"}

    Scan().gated_scan("bình cứu hỏa bên phải", 10)
    assert seen == [(-79, -35), (105, 25)]


def test_the_waist_scan_uses_it_too():
    waist = json.loads((FOLDER / "config.json").read_text(encoding="utf-8"))["waist_views_deg"]
    assert waist[0][0] > 0
    assert search.named_side_first("bình cứu hỏa bên phải", waist) == [view for view in waist if view[0] < 0] + [view for view in waist if view[0] > 0]
    assert "named_side_first(query,self.c['waist_views_deg'])" in (FOLDER / "search.py").read_text(encoding="utf-8")


# ---- "cái ghế sau lưng bạn", "cái ghế bên trái bạn": never the chair in front, however sure YOLO is of it ----

@pytest.mark.parametrize("query, thing", [
    ("cái ghế sau lưng bạn", "cái ghế"), ("cái ghế ở đằng sau", "cái ghế"), ("Ghế đỏ ở phía sau bạn ấy", "ghế đỏ"), ("cái ghế sau lưng", "cái ghế"),
    ("ghế nằm sau lưng của robot kia", "ghế"), ("cái ghế sau bạn", "cái ghế"), ("bình cứu hỏa ở phía sau lưng bạn nhé", "bình cứu hỏa"),
    ("the chair behind you", "the chair"),
    ("cái ghế", None), ("cái ghế bên trái", None), ("ghế sau cái bàn", None), ("cái ghế đằng sau cái bàn", None), ("cái ghế sau lưng mình", None),
    ("cái ghế phía trước", None), ("sau lưng", None)])
def test_behind_is_read_from_the_order(query, thing):
    assert search.without_behind(query) == thing


@pytest.mark.parametrize("side, yes, no", [(0, (90, 180, 270, -100), (0, 45, -80)), (1, (31, 90, 170), (0, 20, -90)), (-1, (-31, 300, -170), (0, -20, 90))])
def test_where_a_side_is(side, yes, no):
    there = search.in_place(side, 10)
    assert all(there(10 + off) for off in yes) and not any(there(10 + off) for off in no)
