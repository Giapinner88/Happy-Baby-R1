"""Latency cuts in find/point (2026-12-18); each keeps the computed result unchanged.

Robot evidence before the change: per view 1.55 s target planning (0.67 s of it 305 URDF parses), 0.34 s
PNG save before the OpenAI request, and a fixed 1.0 s rest_arms window (1.4 s of every 'chỉ vào').
On the robot the planned geometry of 6/6 saved views was identical with the cache (1.53 -> 0.95 s).
"""
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/app/experiments/r1_target_control"))
import control  # noqa: E402

URDF = ROOT / "assistant/app/assets/R1.urdf"
HEAD = ["head_pitch_joint", "head_yaw_joint"]


def chain_values(chain):
    return [(xyz.tolist(), R.tolist(), axis.tolist(), lo, hi) for xyz, R, axis, lo, hi in chain]


def test_cached_chain_equals_a_fresh_parse(tmp_path):
    copy = tmp_path / "R1.urdf"
    copy.write_bytes(URDF.read_bytes())
    first = chain_values(control.load_chain(copy, HEAD))
    assert control._urdf_tree(copy) is control._urdf_tree(copy)  # parsed once
    control._URDF_TREES.clear()
    assert chain_values(control.load_chain(copy, HEAD)) == first


def test_a_changed_urdf_is_parsed_again(tmp_path):
    copy = tmp_path / "R1.urdf"
    copy.write_bytes(URDF.read_bytes())
    before = control.load_chain(copy, HEAD)[1][4]
    text = copy.read_text()
    marker = '<joint name="head_yaw_joint"'
    start = text.index(marker)
    limit = text.index("upper=", start)
    end = text.index('"', limit + 7)
    copy.write_text(text[:limit] + 'upper="0.123456' + text[end:])
    assert control.load_chain(copy, HEAD)[1][4] == pytest.approx(0.123456)
    assert before != pytest.approx(0.123456)


def test_png_level_1_keeps_the_pixels():
    from PIL import Image
    import numpy as np
    pixels = np.random.default_rng(0).integers(0, 255, (72, 128, 3), dtype=np.uint8)
    image = Image.fromarray(pixels)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    assert np.array_equal(np.asarray(Image.open(io.BytesIO(buffer.getvalue())).convert("RGB")), pixels)
    source = (ROOT / "assistant/app/experiments/r1_object_grounding/p2_bbox_baseline/run.py").read_text()
    assert "save(out/'frame.png',compress_level=1)" in source
    assert "save(out/'annotated.png',compress_level=1)" in source


CASES = """
import json, robot_agent as r
cfg = {'rest_command_s': 1.0}
rest = [0.35, 0.18, 0, 0.87, 0, 0.35, -0.18, 0, 0.87, 0, 0, 0]
near = [v + 0.03 for v in rest]
far = list(rest); far[3] = 0.2
print(json.dumps([r.rest_window_s(rest, rest, cfg), r.rest_window_s(near, rest, cfg),
                  r.rest_window_s(far, rest, cfg), r.rest_window_s(rest[:-1], rest, cfg),
                  r.rest_window_s([float('nan')] + rest[1:], rest, cfg),
                  r.rest_window_s(rest, rest, {'rest_command_s': 0.1})]))
"""


@pytest.mark.parametrize("agent", ["object_search/agent", "assistant/app/agent"])
def test_rest_window_is_short_only_when_already_at_rest(agent):
    out = subprocess.run([sys.executable, "-c", CASES], cwd=ROOT / agent, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    at_rest, near, far, mismatch, nonfinite, shorter_full = json.loads(out.stdout)
    assert at_rest == [0.2, True] and near == [0.2, True]
    assert far == [1.0, False] and mismatch == [1.0, False] and nonfinite == [1.0, False]
    assert shorter_full == [0.1, True]


def test_both_agent_copies_match():
    a = (ROOT / "object_search/agent/robot_agent.py").read_text()
    assert a == (ROOT / "assistant/app/agent/robot_agent.py").read_text()
