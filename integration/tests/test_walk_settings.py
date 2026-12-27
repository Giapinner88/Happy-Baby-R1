"""A wrong setting of the walk is found when the assistant is installed or started, not by a walk that does not begin (0.6 m, 2026-12-27)."""
import copy
import importlib
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "voice"), str(APP), str(APP / "experiments/r1_object_grounding/p6_robot_local")]
pytest.importorskip("cv2")
from r1_assistant.backends import RobotBackends  # noqa: E402

PROFILE = json.loads((ROOT / "assistant/config/approach.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("standoff, wrong", [(1.0, False), (0.6, True)])
def test_the_service_says_at_its_start_that_no_walk_will_begin(tmp_path, capsys, standoff, wrong):
    profile = copy.deepcopy(PROFILE)
    profile["planner"]["controller"]["standoff_m"] = standoff
    profile["instance_lock"] = str(tmp_path / "lock")
    file = tmp_path / "approach.json"
    file.write_text(json.dumps(profile))
    RobotBackends({"approach_config": str(file), "app_root": str(APP), "mode": "shadow"}).instance.close()
    assert ("NO WALK WILL BEGIN" in capsys.readouterr().err) is wrong


def test_the_distance_is_written_down_once():
    """The setting has to agree with it, validate_config sees to that."""
    found = [path for folder in ("assistant/app/ai_modules", "assistant/runtime") for path in (ROOT / folder).rglob("*.py")
             if re.search(r"^STANDOFF_M\b.*=", path.read_text(encoding="utf-8"), re.M)]
    assert [path.name for path in found] == ["rolling_approach.py"]
    assert PROFILE["planner"]["controller"]["standoff_m"] == importlib.import_module("ai_modules.navigation.rolling_approach").STANDOFF_M
