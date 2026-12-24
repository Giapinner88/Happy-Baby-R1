"""The search turns the head faster; pointing and arm motion keep their limits, and run_r1 stays the outer cap."""
import json
import math
from pathlib import Path
import re

import pytest

from test_teleop_start_gate import ROOT, load_agent

AGENT = "assistant/app/agent/robot_agent.py"
CONFIG = json.loads((ROOT / "assistant/app/agent/target_control/config.json").read_text())


def turn(agent, from_deg, to_deg):
    start, end = [0.] * 12, [0.] * 12
    index = agent.JOINTS.index("head_yaw_joint")
    start[index], end[index] = math.radians(from_deg), math.radians(to_deg)
    return start, end, index


@pytest.mark.parametrize("from_deg,to_deg,before_s,after_s", [(0, 25, 1.34, 1.12), (25, -25, 2.34, 1.64)])
def test_head_turns_are_faster(from_deg, to_deg, before_s, after_s):
    agent = load_agent(AGENT)
    start, end, _ = turn(agent, from_deg, to_deg)
    assert agent.ramp_duration(start, end, CONFIG) == pytest.approx(before_s, abs=.01)
    assert agent.ramp_duration(start, end, agent.head_scan_limits(CONFIG)) == pytest.approx(after_s, abs=.01)


def test_commanded_speed_stays_under_the_controller_limit():
    agent = load_agent(AGENT)
    start, end, index = turn(agent, 25, -25)
    duration = agent.ramp_duration(start, end, agent.head_scan_limits(CONFIG))
    at = [agent.interpolate(start, end, i * .001, duration)[index] for i in range(int(duration * 1000) + 2)]
    peak = max(abs(b - a) / .001 for a, b in zip(at, at[1:]))
    cap = float(re.search(r"^teleop_head_rate_limit_rad_s:\s*([\d.]+)", (ROOT / "controller/config/gestures.yaml").read_text(), re.M)[1])
    assert .95 < peak <= 1.001 < cap


def test_only_move_head_uses_the_scan_limits():
    agent = load_agent(AGENT)
    old = {k: v for k, v in CONFIG.items() if not k.startswith("head_scan_")}
    assert agent.head_scan_limits(old) == old   # a config without the keys keeps the old speed
    calls = []

    class Stub(agent.Agent):
        def __init__(self): self.cfg, self.last_error = CONFIG, None
        def set_joints(self, joints, head_scan=False): calls.append((joints, head_scan))
    Stub().request("move_head", {"yaw_deg": 25})
    assert calls == [({"head_yaw_joint": math.radians(25)}, True)]
    assert (ROOT / AGENT).read_text().count("head_scan=True") == 2   # move_head, and the head of move_waist


def goal_after(monkeypatch, enabled_at, head_scan):
    agent = load_agent(AGENT)
    monkeypatch.setattr(agent, "require_walk_search_mode", lambda *a, **k: None)
    monkeypatch.setattr(agent, "validate_target", lambda *a: None)
    monkeypatch.setattr(agent.time, "monotonic", lambda: 100.)

    class Reader:
        def latest(self): return {"q": [0.] * 12}
        def require_safe_waist(self, state): return state

    class Stub(agent.Agent):
        def __init__(self):
            self.cfg, self.bounds, self.reader, self.enabled_at = CONFIG, None, Reader(), enabled_at
            self.lock = agent.threading.RLock()
    robot = Stub()
    robot.set_joints({"head_yaw_joint": .4}, head_scan=head_scan)
    return robot.goal[2], robot.enabled_at


def test_a_head_turn_starts_at_once_but_never_before_authority(monkeypatch):
    assert goal_after(monkeypatch, 90., True) == (100., 90.)
    assert goal_after(monkeypatch, 100.25, True) == (100.25, 100.25)   # handoff still running
    assert goal_after(monkeypatch, None, True) == (100.4, 100.4)       # first command of this sender


def test_arm_motion_keeps_its_wait(monkeypatch):
    assert goal_after(monkeypatch, 90., False) == (100.4, 90.)
