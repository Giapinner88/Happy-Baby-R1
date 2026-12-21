"""Pointing geometry in the exported assistant: assumed range and head command range."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "assistant/app/experiments/r1_target_control"
URDF = ROOT / "assistant/app/assets/R1.urdf"
CAPTURE = {
    "rpc_midpoint_proxy_monotonic_s": 0.0,
    "state_near_rpc_midpoint_proxy": {
        "received_monotonic_s": 0.0,
        "q_rad": {"head_pitch_joint": 0.0, "head_yaw_joint": 0.0},
    },
}


class AssistantPointingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(CODE))
        try:
            import vision_geometry
        finally:
            sys.path.remove(str(CODE))
        cls.geometry = vision_geometry
        cls.control = json.loads((CODE / "config.json").read_text())
        cls.vision = json.loads((CODE / "vision_config.json").read_text())

    def plan(self, x, y=0.0):
        return self.geometry.combined_target([x, y, 1.0], CAPTURE, URDF, self.control, self.vision)

    def test_range_is_the_controller_sender_range(self):
        spec = (ROOT / "controller/src/config/RobotSpec.hpp").read_text()
        for axis in ("Pitch", "Yaw"):
            limits = [
                float(re.search(rf"kHead{axis}{end}\s*=\s*(-?[\d.]+)f", spec).group(1))
                for end in ("Min", "Max")
            ]
            self.assertEqual(limits, self.vision[f"head_command_{axis.lower()}_rad"])

    def test_side_target_beyond_the_head_asks_for_a_body_turn(self):
        self.assertEqual("planned", self.plan(-0.45)["status"])
        self.assertEqual("unreachable_head", self.plan(-0.55)["status"])
        self.assertEqual("planned", self.plan(0.6)["status"])

    def test_high_target_stops_the_head_and_still_points(self):
        plan = self.plan(0.0, -0.4)
        self.assertEqual("planned", plan["status"])
        self.assertTrue(plan["details"]["head"]["pitch_limited"])
        self.assertEqual(-0.14, plan["joints_rad"]["head_pitch_joint"])
        self.assertLess(plan["details"]["arm"]["angular_error_deg"], self.control["pointing_max_error_deg"])

    def test_assumed_range(self):
        self.assertEqual(1.5, self.plan(0.0)["details"]["assumed_range_m"])


if __name__ == "__main__":
    unittest.main()
