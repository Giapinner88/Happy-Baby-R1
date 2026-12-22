"""Stop distance, arrival rule and policy pin of the exported approach task."""
import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
PROFILE = json.loads((ROOT / "assistant/config/approach.json").read_text())


class AssistantApproachTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(APP))
        try:
            from ai_modules.navigation.rolling_approach import RollingApproach
        finally:
            sys.path.remove(str(APP))
        cls.walk = RollingApproach

    def first_step(self, distance, bearing_deg):
        """Show one constant stationary view and return the first state that is not waiting."""
        engine = self.walk(PROFILE["rolling"], PROFILE["planner"]["controller"])
        angle = math.radians(bearing_deg)
        for tick in range(60):
            now = 10 + tick * .05
            result = engine.update({
                "sequence": tick, "local_requested_monotonic_s": now, "capture": {"ok": True},
                "tracker": {"status": "tracked", "target_id": "t"},
                "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": distance},
                "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                        "estimated_point_body_m": [distance * math.cos(angle), distance * math.sin(angle), 0.]},
            }, now, camera_capture_s=now, worker_progress_s=now)
            if result["state"] != "WAITING":
                return result
        return result

    def test_stop_distance_is_one_metre(self):
        self.assertEqual(1.0, PROFILE["planner"]["controller"]["standoff_m"])
        self.assertIn("còn cách vật khoảng 1 m", (ROOT / "assistant/runtime/r1_assistant/voice.py").read_text())

    def test_arrival_needs_the_target_ahead(self):
        for bearing in (0, 7, -7):
            result = self.first_step(1.02, bearing)
            self.assertEqual(("DONE", "estimated_visual_goal"), (result["state"], result["reason"]))
            self.assertEqual({"vx_mps": 0., "wz_radps": 0.}, result["proposal"])

    def test_far_and_misaligned_turns_before_walking(self):
        result = self.first_step(2., 22)
        self.assertEqual("ALIGN", result["state"])
        self.assertEqual(0., result["proposal"]["vx_mps"])
        self.assertEqual("ALIGN", self.first_step(1.02, 22)["state"])

    def test_policy_pin_is_the_selected_walk_policy(self):
        lines = (ROOT / "controller/config/locomotion.yaml").read_text().splitlines()
        selected = next(line.split(":", 1)[1].strip() for line in lines if line.startswith("walk_policy:"))
        for name in ("agent/target_control", "experiments/r1_target_control"):
            self.assertEqual(selected, json.loads((APP / name / "config.json").read_text())["policy_bundle"])


if __name__ == "__main__":
    unittest.main()
