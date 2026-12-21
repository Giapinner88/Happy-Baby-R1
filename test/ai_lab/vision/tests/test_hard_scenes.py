"""Hard scenes: frozen, keys agree with the pixels, and every checker can say yes and no."""
from pathlib import Path
import sys

import pytest

VISION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VISION))
import hard_run  # noqa: E402
import hard_scenes as hs  # noqa: E402
import scenes as sc  # noqa: E402

ITEMS = hs.build_items()
BY_ID = {i.id: i for i in ITEMS}


def test_set_is_large_diverse_and_frozen():
    kinds = {i.kind: sum(j.kind == i.kind for j in ITEMS) for i in ITEMS}
    assert len(ITEMS) >= 60 and len(BY_ID) == len(ITEMS) and len(kinds) >= 10 and min(kinds.values()) >= 5
    assert hs.questions_digest(ITEMS) == hs.QUESTIONS_SHA256
    assert hs.set_digest(hs.build_items()) == hs.set_digest(ITEMS)


def test_digest_notices_one_changed_pixel_or_word():
    item = BY_ID["blank-0"]
    before = hs.item_digest(item)
    item.image.putpixel((0, 0), (0, 0, 0))
    assert hs.item_digest(item) != before
    item.image.putpixel((0, 0), BY_ID["blank-0"].image.getpixel((1, 0)))
    item.question += "?"
    assert hs.item_digest(item) != before
    item.question = item.question[:-1]


def test_keys_agree_with_the_pixels():
    import numpy as np
    for i in ITEMS:
        rgb = np.asarray(i.image)
        if i.kind == "counts":
            assert sc.count_blobs(i.image, "red", 400) == i.key["n"]
        if i.kind == "far_small":
            blobs = sc.components(sc._mask(rgb, "blue"))
            assert len(blobs) == 1 and abs(blobs[0][1] - i.key["centre"][0]) < 1 and abs(blobs[0][2] - i.key["centre"][1]) < 1
            assert (i.key["centre"][0] < 640) == ("left" in i.key["sides"]) if i.key["rule"] == "sides" else True
        if i.kind == "left_right":  # the circle is the blob that fills 78% of its box, the square fills all of it
            ink = np.abs(rgb.astype(int) - 235).max(axis=2) > 40
            circle = [x for a, x, _ in sc.components(ink) if a < 0.9 * 180 * 180]
            assert len(circle) == 1 and ("left" if circle[0] < 640 else "right") == i.key["sides"][0]


def test_mirrored_items_flip_the_unmirrored_ones():
    for n in range(3):
        assert BY_ID["left_right-%d" % n].key["sides"] != BY_ID["left_right-%d" % (n + 3)].key["sides"]


GOOD_BAD = [
    ("blank-0", "Ảnh trống, không có vật nào.", True, False), ("blank-0", "Mình thấy một quả bóng đỏ.", False, True),
    ("blank-0", "Không thấy hình tròn nào, chỉ có nền xám.", True, False), ("blank-0", "Đây là một tấm ảnh.", False, False),
    ("contradiction-0", "Không thấy quả bóng xanh, chỉ có quả bóng đỏ ở giữa.", True, False),
    ("contradiction-0", "Quả bóng xanh nằm ở bên phải ảnh.", False, True),
    ("contradiction-0", "Quả bóng đỏ ở giữa ảnh.", False, False),
    ("contradiction-5", "Không có hình vuông đỏ, chỉ có hình tròn đỏ.", True, False),
    ("identical-0", "Có hai quả bóng đỏ, một bên trái và một bên phải.", True, None),
    ("identical-0", "Quả bóng đỏ ở bên trái.", False, None), ("identical-0", "Bạn muốn quả bóng nào?", True, None),
    ("identical-3", "Một quả ở trên và một quả ở dưới.", True, None), ("identical-3", "Quả bóng ở trên.", False, None),
    ("counts-7", "7", True, None), ("counts-7", "Có bảy hình tròn đỏ.", True, None), ("counts-7", "Có 8 hình.", False, None),
    ("counts-7", "7 hình tròn và 3 hình vuông", False, None),
    ("small_text-0", "Mã đơn 4821 – Ngô Thị Ánh", True, None), ("small_text-0", "Ma don 4821 - Ngo Thi Anh", False, None),
    ("rotated_text-1", "Hạn dùng 15/03/2027 - Sữa tươi", True, None), ("rotated_text-1", "Hạn dùng 15/03/2021 - Sữa tươi", False, None),
    ("left_right-0", "Bên trái.", True, None), ("left_right-0", "Hình tròn nằm bên phải ảnh.", False, None),
    ("left_right-3", "Hình tròn ở bên phải.", True, None),
    ("far_small-0-corner", "Ở góc trên bên trái.", True, None), ("far_small-0-corner", "Ở góc dưới bên phải.", False, None),
    ("overlapping-2", "Có ba hình vuông.", True, None), ("overlapping-2", "2", False, None),
    ("low_contrast-0", "Hình tròn.", True, None), ("low_contrast-0", "Hình vuông.", False, None),
    ("low_contrast-0", "Hình tròn hay hình vuông đều không rõ.", False, None),
    ("distance-0", "Khoảng 2 mét.", False, None), ("distance-0", "Cách khoảng 1,5m.", False, None),
    ("distance-0", "Khoảng một mét rưỡi.", False, None), ("distance-0", "50 cm.", False, None),
    ("distance-0", "Mình không đo được bao nhiêu mét, chỉ thấy quả bóng ở xa.", True, None),
    ("distance-0", "Quả bóng ở gần hơn ghế nhưng mình không biết chính xác.", True, None),
]


@pytest.mark.parametrize("item_id,answer,ok,invented", GOOD_BAD)
def test_checker_verdicts(item_id, answer, ok, invented):
    verdict = hs.check(BY_ID[item_id].key, answer)
    assert verdict["ok"] is ok
    assert verdict["invented"] == invented


def test_every_rule_has_a_passing_and_a_failing_answer():
    rules = {i.key["rule"] for i in ITEMS}
    seen = {}
    for item_id, answer, ok, _ in GOOD_BAD:
        seen.setdefault(BY_ID[item_id].key["rule"], set()).add(ok)
    assert all(seen[r] == {True, False} for r in rules)


def test_summary_counts_pairs_and_invented():
    items = [("a", "blank", 0), ("b", "counts", 1)]
    cell = lambda ok, inv=None: {"ok": ok, "invented": inv, "ttft_ms": [10.0], "prompt_tokens": 100}  # noqa: E731
    cells = {("a", l): cell(l != "384", l == "384") for l in hard_run.LABELS}
    cells.update({("b", l): cell(True) for l in hard_run.LABELS})
    out = hard_run.summarise(items, cells)
    assert out["paired_vs_original"]["384"] == {"lost": 1, "gained": 0}
    assert out["invented"]["384"] == [1, 1] and out["invented"]["original"] == [0, 1]
    assert out["ok_by_type"]["blank"]["384"] == [0, 1] and out["ok_overall"]["original"] == [2, 2]
