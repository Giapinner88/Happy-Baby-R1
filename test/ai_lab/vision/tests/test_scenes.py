"""Scenes are deterministic, their keys are right, and the checks can fail."""
import io
import json
from pathlib import Path
import sys

import pytest
from PIL import Image

VISION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VISION))
import bench  # noqa: E402
import scenes as sc  # noqa: E402

SCENES = sc.build_scenes()
ANSWERED = [n for n, s in SCENES.items() if s.key["kind"] != "payload_only"]


def decode(jpeg):
    return Image.open(io.BytesIO(jpeg)).convert("RGB")


def test_generation_is_byte_identical():
    again = sc.build_scenes()
    assert {n: s.jpeg() for n, s in SCENES.items()} == {n: s.jpeg() for n, s in again.items()}


def test_keys_are_valid_json_with_the_expected_answers():
    for scene in SCENES.values():
        key = json.loads(scene.key_json())
        assert key["scene"] == scene.name and key["size"] == list(scene.image.size)
    assert json.loads(SCENES["counts"].key_json())["counts"] == {"yellow": 7, "green": 3}
    assert json.loads(SCENES["two_identical"].key_json())["counts"] == {"red": 2}
    assert [c["colour"] for c in SCENES["colour_cards"].key["cards_left_to_right"]][:2] == ["red", "blue"]


def test_write_scenes_to_a_directory(tmp_path):
    paths = sc.write_scenes(tmp_path)
    assert len(paths) == 2 * len(SCENES)
    assert (tmp_path / "blank.jpg").read_bytes().startswith(b"\xff\xd8")


def test_missing_vietnamese_font_fails_clearly(monkeypatch):
    monkeypatch.setattr(sc, "FONT_CANDIDATES", ("/nonexistent/none.ttf",))
    monkeypatch.delenv("HB_VISION_FONT", raising=False)
    with pytest.raises(sc.FontMissingError, match="Vietnamese"):
        sc.build_scenes()


def test_font_without_vietnamese_glyphs_is_refused(monkeypatch):
    foreign = next((p for p in ("/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf", "/usr/share/fonts/truetype/kacst-one/KacstOne.ttf") if Path(p).is_file()), None)
    if foreign is None:
        pytest.skip("no font without Vietnamese glyphs on this host")
    monkeypatch.setattr(sc, "FONT_CANDIDATES", (foreign,))
    with pytest.raises(sc.FontMissingError):
        sc.find_font()


@pytest.mark.parametrize("name", ANSWERED)
def test_each_scene_passes_its_own_key_at_original_size(name):
    result = sc.check_scene(SCENES[name], decode(SCENES[name].jpeg()))
    assert result["ok"], result


def test_checks_can_fail_bgr_mirror_rotation_and_miscount():
    cards = SCENES["colour_cards"]
    bgr = Image.merge("RGB", cards.image.split()[::-1])
    assert not sc.check_scene(cards, bgr)["ok"]
    lr = SCENES["mirror_lr"]
    assert not sc.check_scene(lr, lr.image.transpose(Image.Transpose.FLIP_LEFT_RIGHT))["ok"]
    up = SCENES["orient_upright"]
    assert not sc.check_scene(up, up.image.transpose(Image.Transpose.ROTATE_270))["ok"]
    two = SCENES["two_identical"]
    one_gone = two.image.copy()
    one_gone.paste(sc.BG, (830, 285, 981, 436))
    assert not sc.check_scene(two, one_gone)["ok"]
    assert not sc.check_scene(SCENES["far_small"], SCENES["blank"].image)["ok"]
    assert SCENES["blank"].key["counts"] == {"red": 0, "green": 0, "blue": 0, "yellow": 0}


def test_rotated_scene_has_swapped_dimensions():
    assert SCENES["orient_rot90cw"].image.size == (sc.H, sc.W)


def test_resize_never_upscales_and_keeps_small_input_untouched():
    small = sc.to_jpeg(Image.new("RGB", (320, 240), (10, 20, 30)))
    for edge in bench.EDGES:
        assert bench.resize_long_edge(small, edge) == small
    portrait = SCENES["orient_rot90cw"].jpeg()
    assert max(decode(bench.resize_long_edge(portrait, 640)).size) == 640
    assert bench.resize_long_edge(portrait, None) == portrait


@pytest.mark.parametrize("edge", [384, 640, 960])
@pytest.mark.parametrize("name", ANSWERED)
def test_resize_keeps_colour_orientation_count_and_position(name, edge):
    resized = decode(bench.resize_long_edge(SCENES[name].jpeg(), edge))
    assert max(resized.size) == edge
    assert resized.size[0] / resized.size[1] == pytest.approx(SCENES[name].image.size[0] / SCENES[name].image.size[1], abs=0.02)
    assert sc.check_scene(SCENES[name], resized)["ok"]


def test_small_text_and_far_object_shrink_with_the_edge():
    heights = [sc.ink_height_px(decode(bench.resize_long_edge(SCENES["text_small"].jpeg(), e))) for e in (960, 640, 384)]
    assert heights[0] > heights[1] > heights[2] >= 1
    areas = [sc.far_small_area(decode(bench.resize_long_edge(SCENES["far_small"].jpeg(), e))) for e in (960, 640, 384)]
    assert areas[0] > areas[1] > areas[2] >= 4
