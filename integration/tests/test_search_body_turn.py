"""Search body turn and approach facing (2026-12-14). Simulated robot only, no gait or IMU evidence.

Robot evidence (13:51:29, 13:51:54): facing turns of 7.75 and 7.3 deg "arrived" on a single heading sample
inside the fixed 4.5 deg window (standing sway about +-1.7 deg), the turn was stopped after 0.45 deg and the
search failed with 'body turn did not make sufficient progress'. 4 of 98 voice searches since 2026-12-08.
"""
import json
import math
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
sys.path.insert(0, str(P4))
from search import Search, validate_config  # noqa: E402

CONFIG = json.loads((P4 / "config.json").read_text())


class Robot:
    """Body yaw moves toward the commanded heading at rate_deg_s after a start delay, plus a sway sequence."""
    def __init__(self, heading=87.9, rate_deg_s=8.0, start_delay_s=1.0, sway=()):
        self.t, self.heading, self.goal, self.rate, self.delay = 0.0, heading, None, rate_deg_s, start_delay_s
        self.sway, self.commanded_at, self.stops = list(sway), None, 0

    def now(self):
        return self.t

    def sleep(self, dt):
        if self.goal is not None and self.t - self.commanded_at >= self.delay:
            step = self.rate * dt
            error = self.goal - self.heading
            self.heading += max(-step, min(step, error))
        self.t += dt

    def state(self):
        sway = self.sway.pop(0) if self.sway else 0.0
        return {"head_yaw_deg": 0.0, "body_heading_deg": self.heading + sway, "head_speed_deg_s": 0.0,
                "body_speed_deg_s": 0.0, "waist_yaw_deg": 0.0, "waist_speed_deg_s": 0.0, "time_s": self.t}

    def move_body(self, heading):
        self.goal, self.commanded_at = heading, self.t

    def stop(self):
        self.goal = None;self.stops += 1

    def rest_arms(self):
        pass

    def move_head(self, yaw):
        pass

    def cancelled(self):
        return False


def search(robot, **overrides):
    return Search(robot, dict(CONFIG, face_only=True, **overrides))


def test_one_sway_sample_no_longer_ends_a_small_turn():
    # The 13:51:29 case: 7.75 deg turn, one early sample swings 4 deg toward the goal.
    robot = Robot(heading=87.86, sway=[0.0, 4.0])
    result = search(robot).turn_body(95.61)
    assert abs(result - 95.61) <= 3.9 and robot.stops == 1


def test_old_rule_reproduces_the_failure():
    # Same simulated robot and sway, pre-fix rule: one sample inside 4.5 deg stops the turn.
    robot = Robot(heading=87.86, sway=[0.0, 4.0])
    with pytest.raises(TimeoutError, match="sufficient progress"):
        old_turn(search(robot), 95.61)


def old_turn(s, target):
    """Pre-fix turn_body, kept here to show the failure mode on the same simulated robot."""
    actual = s.state()["body_heading_deg"];command = target
    s.b.move_body(command);began = s.b.now();reached = False
    while s.b.now() - began <= s.c["body_command_timeout_s"]:
        if abs(s.state()["body_heading_deg"] - command) <= 4.5:
            reached = True;break
        s.b.sleep(s.c["poll_s"])
    s.b.stop()
    new = s.settle(0, None)["body_heading_deg"]
    if not reached or abs(new - actual) < 1:
        raise TimeoutError("body turn did not make sufficient progress")


def test_large_turn_still_reaches():
    robot = Robot(heading=0.0, rate_deg_s=30.0)
    result = search(robot).turn_body(180.0)
    assert abs(result - 180.0) <= 4.5


def test_facing_skips_turns_within_tolerance():
    robot = Robot(heading=87.9)
    faced = search(robot).face_target({"observation_id": "o", "target_heading_deg": 95.6})
    assert faced["status"] == "faced" and robot.stops == 0 and math.isclose(faced["residual_deg"], 7.7, abs_tol=1e-6)


def test_facing_turns_beyond_tolerance():
    robot = Robot(heading=80.0, rate_deg_s=20.0)
    faced = search(robot).face_target({"observation_id": "o", "target_heading_deg": 110.0})
    assert robot.stops == 1 and abs(faced["residual_deg"]) <= 4.5


def test_profile_b_arc_covers_the_face_tolerance():
    approach = json.loads((ROOT / "assistant/config/approach.json").read_text())
    assert math.radians(CONFIG["face_tolerance_deg"]) < approach["gait_approach"]["arc_heading_rad"]


@pytest.mark.parametrize("key,value", [("face_tolerance_deg", 20), ("face_tolerance_deg", 0), ("turn_reached_samples", 0)])
def test_invalid_turn_settings(key, value):
    with pytest.raises(ValueError):
        validate_config(dict(CONFIG, **{key: value}))
