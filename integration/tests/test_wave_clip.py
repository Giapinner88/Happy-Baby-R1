"""The short wave is the long one without some whole swings: same start and end, no joint faster than before."""
import re
import unittest
from pathlib import Path

import numpy as np

CONTROLLER = Path(__file__).resolve().parents[2] / "controller"
CLIPS = CONTROLLER / "policies/gestures"


def load(name):
    clip = np.load(CLIPS / (name + ".npz"))
    return np.hstack([clip["joint_pos"], clip["head_pos"]]).astype(float), float(clip["fps"][0])


def peaks(q, fps, step):
    v = (q[step:] - q[:-step]) * fps / step
    a = (v[step:] - v[:-step]) * fps / step
    return np.abs(v).max(0), np.abs(a).max(0)


class ShortWave(unittest.TestCase):
    def setUp(self):
        slot = re.search(r"^gesture_slot_1:\s*(\S+)", (CONTROLLER / "config/gestures.yaml").read_text(encoding="utf-8"), re.M).group(1)
        (self.new, self.fps), (self.old, old_fps) = load(slot), load("vaytay_2")
        self.assertEqual(self.fps, old_fps)

    def test_length(self):
        self.assertTrue(6. <= len(self.new) / self.fps <= 8., len(self.new) / self.fps)

    def test_same_start_and_end(self):
        np.testing.assert_array_equal(self.new[:150], self.old[:150])
        np.testing.assert_array_equal(self.new[-180:], self.old[-180:])

    def test_no_joint_is_faster_or_accelerates_harder(self):
        for step in (1, 5):
            for new, old in zip(peaks(self.new, self.fps, step), peaks(self.old, self.fps, step)):
                self.assertTrue((new <= old + 1e-3).all(), new - old)


if __name__ == "__main__":
    unittest.main()
