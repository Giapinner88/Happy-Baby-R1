"""The owner gate that ended an approach in R2+X on 2026-12-24 at 20:26 and 20:28."""
from pathlib import Path
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local")]
import bounded_trial  # noqa: E402

READY = {"high_alive": 1, "high_armed": 1, "remote_alive": 1, "high_state": "LOCOMOTION", "high_mode": "walk", "high_teleop": 0}


def gate(tmp_path, age_ms=0, **changes):
    values = {**READY, "updated_monotonic_ms": int(time.monotonic() * 1000) - age_ms, **changes}
    path = tmp_path / "status.env"
    path.write_text("".join("%s=%s\n" % item for item in values.items() if item[1] is not None))
    bounded_trial.owner_ready(path)


@pytest.mark.parametrize("changes", [{}, {"high_mode": "teleop"}, {"high_teleop": None}])
def test_walking_modes_that_take_a_command(changes, tmp_path):
    gate(tmp_path, **changes)


@pytest.mark.parametrize("changes", [
    {"high_mode": "teleop", "high_teleop": 1}, {"high_mode": "teleop", "high_teleop": None}, {"high_mode": "none"},
    {"high_mode": None}, {"high_armed": 0}, {"high_mode": "teleop", "high_armed": 0}, {"high_state": "STAND_LOCK"},
    {"high_mode": "teleop", "high_state": "STAND_LOCK"}, {"remote_alive": 0}, {"high_alive": 0}, {"age_ms": 400}])
def test_everything_else_stays_closed(changes, tmp_path):
    with pytest.raises(ValueError, match="owner"):
        gate(tmp_path, **changes)
