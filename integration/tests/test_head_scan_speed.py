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
        def set_joints(self, joints, limits_cfg=None): calls.append((joints, limits_cfg))
    Stub().request("move_head", {"yaw_deg": 25})
    assert calls == [({"head_yaw_joint": math.radians(25)}, agent.head_scan_limits(CONFIG))]
    source = (ROOT / AGENT).read_text()
    assert source.count("head_scan_limits(self.cfg)") == 1
