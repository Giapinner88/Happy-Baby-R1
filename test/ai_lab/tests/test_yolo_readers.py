"""The two programs that read the answer of YOLO, against each other. No model, no camera. Needs OpenCV."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

cv2, image = pytest.importorskip("cv2"), pytest.importorskip("PIL.Image")
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/app"), str(ROOT / "assistant/app/experiments/r1_object_grounding/p4_search")]
import front_gate  # noqa: E402
from hb_voice.kb002.people import Finder  # noqa: E402


@pytest.mark.parametrize("size", [(1280, 720), (640, 480), (480, 640), (641, 359)])
def test_both_readers_of_yolo_find_the_same_boxes(tmp_path, monkeypatch, size):
    """The voice service (Pillow) and the assistant (OpenCV) each prepare the picture and read the answer of the same YOLO process, because they
    are installed apart and share no code. The same person must have the same place and score in both."""
    width, height = size
    (tmp_path / "yoloe.classes.json").write_text(json.dumps(["person", "sign"]))
    picture = cv2.resize(np.random.default_rng(1).integers(0, 255, (9, 16, 3), np.uint8), size, interpolation=cv2.INTER_CUBIC)
    inputs, side = [], max(size)

    def network(x):
        """One person in the middle, one that the edge of the picture cuts off."""
        inputs.append(x)
        logits, boxes = np.full((1, 2, 2), -9, np.float32), np.zeros((1, 2, 4), np.float32)
        logits[0, :, 0] = 2, 1
        for i, (x0, y0, x1, y1) in enumerate(((.3, .2, .6, .9), (.7, .5, 1.1, 1.2))):
            left, top = (side - width) / 2, (side - height) / 2
            x0, x1, y0, y1 = x0 * width + left, x1 * width + left, y0 * height + top, y1 * height + top
            boxes[0, i] = np.array(((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0)) / side
        return logits, boxes
    find = Finder(words=tmp_path)
    find._run = network
    voice = sorted(find(image.fromarray(picture[:, :, ::-1]))[0], key=lambda p: -p.score)
    detector = front_gate.Yolo26Detector(tmp_path / "yoloe.onnx")
    monkeypatch.setattr(detector, "_get_session", lambda: type("Session", (), {"run": lambda self, names, feed: network(feed["pixel_values"])})())
    assistant = detector._boxes(picture, "person", .25)
    assert len(voice) == len(assistant) == 2
    for ours, (score, theirs, *_) in zip(voice, assistant):
        assert ours.score == pytest.approx(score, abs=1e-6) and tuple(ours[1:]) == pytest.approx(theirs, abs=2)
    # The border differs (black here, grey there), the picture itself may not.
    assert inputs[0].shape == inputs[1].shape and inputs[0].dtype == inputs[1].dtype
    a, b = (x[0][:, 640 // 2 - 100:640 // 2 + 100, 640 // 2 - 100:640 // 2 + 100] for x in inputs)
    assert float(np.abs(a - b).mean()) < .02
