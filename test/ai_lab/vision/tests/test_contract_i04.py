"""I04 contract checks: prefetch TTL edges, depth/age/moved-target cases and "the overlay writes nothing under assistant/".

The mutation tests break the product on purpose and require the new cases to notice.
"""
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[4]
LAB = ROOT / "test/ai_lab"
sys.path[:0] = [str(LAB), str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
import replay  # noqa: E402


def case(name):
    return replay.load_case(LAB / "cases" / (name + ".json"))


def status(name, **change):
    return replay.run_case({**case(name), **change})[0]["status"]


def test_ttl_cases_sit_one_tick_either_side_of_the_source_ttl():
    from hb_voice.vision_tools import VisionToolController
    ttl_ms = round(inspect.signature(VisionToolController.__init__).parameters["prefetch_ttl_s"].default * 1000)
    for name, offset in (("PIC04_TTL_MINUS", -125), ("PIC04_TTL_EQUAL", 0), ("PIC04_TTL_PLUS", 125)):
        events = {e["type"]: e["at_ms"] for e in case(name)["events"] if e["type"] in ("transcript_final", "tool_request")}
        assert events["tool_request"] - events["transcript_final"] == ttl_ms + offset


@pytest.mark.parametrize("name", ["PIC04_TTL_MINUS", "PIC04_TTL_EQUAL", "PIC04_TTL_PLUS", "PIC05_PREV_TURN", "DEP02_MISSING",
                                  "DEP02_MISSING_INITIAL", "DEP03_MOVED", "DEP04_AGE_EDGE"])
def test_new_cases_pass_and_are_deterministic(name):
    first, second = replay.run_case(case(name))[0], replay.run_case(case(name))[0]
    assert first["status"] == "PASS" and first["trace_sha256"] == second["trace_sha256"]


def test_mutation_longer_ttl_is_caught_one_tick_past_the_real_one(monkeypatch):
    from hb_voice.vision_tools import VisionToolController
    monkeypatch.setitem(VisionToolController.__init__.__kwdefaults__, "prefetch_ttl_s", 30.0)
    assert status("PIC04_TTL_PLUS") == "FAIL"
    assert status("PIC04_TTL_EQUAL") == "PASS"  # the edge below it still holds


def test_mutation_shorter_ttl_is_caught_at_the_edge(monkeypatch):
    from hb_voice.vision_tools import VisionToolController
    monkeypatch.setitem(VisionToolController.__init__.__kwdefaults__, "prefetch_ttl_s", 14.9)
    assert status("PIC04_TTL_EQUAL") == "FAIL"


def test_mutation_prefetch_surviving_a_new_turn_is_caught(monkeypatch):
    from hb_voice import vision_tools
    monkeypatch.setattr(vision_tools.VisionToolController, "discard_prefetch", lambda self: None)
    result = replay.run_case(case("PIC05_PREV_TURN"))[0]
    assert result["status"] == "FAIL" and result["observed"]["uploaded_frames"] == ["f1"]  # a frame older than the turn


def test_mutations_in_depth_checks_are_caught(monkeypatch):
    assert status("DEP02_MISSING") == "PASS"  # imports the assistant modules
    from ai_modules.navigation import target_odom
    monkeypatch.setattr(target_odom, "range_ready", lambda value: True)
    assert status("DEP02_MISSING") == "FAIL"
    monkeypatch.undo()
    odom = {"max_target_jump_m": 0.5}
    assert status("DEP03_MOVED", odom=odom) == "FAIL"  # a looser jump limit accepts the 0.35 m move
    assert status("DEP04_AGE_EDGE", odom={"max_observation_age_s": 0.7}) == "FAIL"


# ---- the overlay must not write under assistant/ ----

def tree_state(root):
    """Every file, ignored or not: relative path -> (sha256, size, mtime_ns). Directories as well."""
    out = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(folder, name)
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir"
            out[str(path.relative_to(root))] = (digest, stat.st_size, stat.st_mtime_ns)
    return out


def git_view(root):
    return subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--ignored", "--", str(root)],
                          capture_output=True, text=True, check=True).stdout


def changes(before, after):
    return sorted([p for p in after if p not in before] + [p for p in before if p not in after]
                  + [p for p in before if p in after and before[p] != after[p]])


def run_and_diff(root, command, env):
    before, git_before = tree_state(root), git_view(root)
    subprocess.run(command, env=env, check=True, capture_output=True, cwd=str(LAB.parent))
    return changes(before, tree_state(root)), git_view(root) != git_before


def test_overlay_replay_writes_nothing_under_assistant(tmp_path):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, str(LAB / "replay.py"), "--repeat", "1", "--out", str(tmp_path)]
    changed, git_changed = run_and_diff(ROOT / "assistant", command, env)
    assert changed == [] and git_changed is False
    assert json.loads(next(tmp_path.glob("replay.*/summary.json")).read_text())["counts"]["FAIL"] == 0


def test_the_diff_notices_a_new_file_an_edit_and_a_touch(tmp_path):
    root = tmp_path / "assistant"
    root.mkdir()
    (root / "a.txt").write_text("one")
    (root / "b.txt").write_text("two")
    env = {**os.environ}
    script = ("import sys,pathlib,os;r=pathlib.Path(sys.argv[1]);m=sys.argv[2]\n"
              "if m=='new':(r/'c.txt').write_text('x')\n"
              "if m=='edit':(r/'a.txt').write_text('uno')\n"
              "if m=='touch':os.utime(r/'b.txt',ns=(1,1))\n"
              "if m=='bytecode':(r/'__pycache__').mkdir();(r/'__pycache__'/'x.pyc').write_bytes(b'0')\n")
    for mode, expected in (("none", []), ("new", ["c.txt"]), ("edit", ["a.txt"]), ("touch", ["b.txt"]), ("bytecode", ["__pycache__", "__pycache__/x.pyc"])):
        before = tree_state(root)
        subprocess.run([sys.executable, "-c", script, str(root), mode], check=True)
        assert changes(before, tree_state(root)) == expected
        for p in root.glob("*"):  # reset for the next mode
            if p.name not in ("a.txt", "b.txt"):
                subprocess.run(["rm", "-rf", str(p)], check=True)
        (root / "a.txt").write_text("one")
        (root / "b.txt").write_text("two")
