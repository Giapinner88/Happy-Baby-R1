"""MediaPipe's two hand models without MediaPipe: 21 points for each hand in a picture. numpy, Pillow and onnxruntime only.

The voice environment of the robot is Python 3.14 on aarch64, and there is no MediaPipe wheel for that. The two files are MediaPipe's own
palm_detection_full.tflite and hand_landmark_full.tflite (Apache-2.0), converted with tf2onnx, see docs/voice.md. What stands between
them in MediaPipe's graph (anchors, overlapping boxes, the turned square around a palm) is written again here, with its numbers.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import NamedTuple

PALM, LANDMARK = "palm_detection_full.onnx", "hand_landmark_full.onnx"
PALM_SIDE, HAND_SIDE = 192, 224  # the square inputs
PRESENT = .5  # below this the second model says that the square holds no hand
SAME_PALM = .3  # overlap from which two boxes are one palm


class Hand(NamedTuple):
    points: tuple  # 21 x (x, y, z) in pixels of the frame, z on the scale of x
    side: str  # "Left" or "Right", as MediaPipe names it
    score: float  # of the side, not of the detection
    palm: float = 1.0  # of the detection


def session(path, threads):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False  # 310 MB instead of 520 MB for all models, and 5 % slower
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # leave idle cores to others
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def anchors():
    """The centre of each of the 2016 boxes, as a share of the input: two for a cell of 8 pixels, six for one of 16."""
    import numpy as np
    out = []
    for cells, each in ((PALM_SIDE // 8, 2), (PALM_SIDE // 16, 6)):
        y, x = np.mgrid[:cells, :cells]
        out.append(np.repeat(np.stack([x.ravel() + .5, y.ravel() + .5], 1) / cells, each, axis=0))
    return np.concatenate(out).astype(np.float32)


def merged(boxes, scores):
    """Overlapping boxes become one, their mean weighted by the score, as MediaPipe does it. Rows of x0, y0, x1, y1 and seven points."""
    import numpy as np
    order, out = np.argsort(-scores), []
    while len(order):
        best = boxes[order[0]]
        rest = boxes[order]
        w = np.minimum(best[2], rest[:, 2]) - np.maximum(best[0], rest[:, 0])
        h = np.minimum(best[3], rest[:, 3]) - np.maximum(best[1], rest[:, 1])
        shared = np.maximum(0, w) * np.maximum(0, h)
        area = (rest[:, 2] - rest[:, 0]) * (rest[:, 3] - rest[:, 1])
        same = shared / np.maximum(1e-9, area + area[0] - shared) > SAME_PALM
        same[0] = True
        weight = scores[order[same]]
        out.append((float(weight[0]), (rest[same] * weight[:, None]).sum(0) / weight.sum()))
        order = order[~same]
    return out


class HandModel:
    def __init__(self, folder, threads=2):
        self._palm = session(Path(folder) / PALM, threads)
        self._hand = session(Path(folder) / LANDMARK, threads)
        self._anchors = anchors()

    def palms(self, image, found, region=None):
        """[(score, row)] in pixels of the picture. `region`: (x0, y0, x1, y1), only this part is looked at."""
        import numpy as np
        from PIL import Image
        x0, y0, x1, y1 = region or (0, 0, *image.size)
        scale = max(x1 - x0, y1 - y0) / PALM_SIDE
        left, top = (x0 + x1) / 2 - scale * PALM_SIDE / 2, (y0 + y1) / 2 - scale * PALM_SIDE / 2
        square = image.transform((PALM_SIDE, PALM_SIDE), Image.Transform.AFFINE, (scale, 0, left, 0, scale, top), Image.Resampling.BILINEAR)
        raw, logits = self._palm.run(None, {"input_1": np.asarray(square, np.float32)[None] / 255})
        scores = 1 / (1 + np.exp(-np.clip(logits[0, :, 0], -100, 100)))
        keep = scores >= found
        raw, centres = raw[0, keep] / PALM_SIDE, self._anchors[keep]
        middle = raw[:, :2] + centres
        points = raw[:, 4:] + np.tile(centres, 7)
        rows = np.concatenate([middle - raw[:, 2:4] / 2, middle + raw[:, 2:4] / 2, points], 1)
        rows = rows * scale * PALM_SIDE + np.tile([left, top], 9)
        return merged(rows, scores[keep])

    def landmarks(self, image, palm):
        """The hand of one palm, or None when there is none after all."""
        import numpy as np
        from PIL import Image
        score, row = palm
        points = row[4:].reshape(7, 2)
        (wx, wy), (mx, my) = points[0], points[2]  # the wrist and the root of the middle finger
        turn = math.pi / 2 - math.atan2(wy - my, mx - wx)
        turn -= 2 * math.pi * math.floor((turn + math.pi) / (2 * math.pi))
        cos, sin = math.cos(turn), math.sin(turn)
        w, h = row[2] - row[0], row[3] - row[1]
        cx, cy = (row[0] + row[2]) / 2 + .5 * h * sin, (row[1] + row[3]) / 2 - .5 * h * cos  # half a palm towards the fingers
        side = 2.6 * max(w, h)
        step = side / HAND_SIDE
        a, b, d, e = step * cos, -step * sin, step * sin, step * cos
        half = HAND_SIDE / 2
        square = image.transform((HAND_SIDE, HAND_SIDE), Image.Transform.AFFINE,
                                 (a, b, cx - (a + b) * half, d, e, cy - (d + e) * half), Image.Resampling.BILINEAR)
        marks, present, left, _ = self._hand.run(None, {"input_1": np.asarray(square, np.float32)[None] / 255})
        if present.item() < PRESENT:
            return None
        marks = marks.reshape(21, 3) / HAND_SIDE
        x, y = (marks[:, 0] - .5) * side, (marks[:, 1] - .5) * side
        z = marks[:, 2] * side / .4  # MediaPipe's normalize_z
        left = left.item()
        found = np.stack([cx + x * cos - y * sin, cy + x * sin + y * cos, z], 1)
        return Hand(tuple(map(tuple, found.tolist())), "Left" if left > .5 else "Right", max(left, 1 - left), score)

    def __call__(self, image, *, found, most=4, region=None):
        """The hands of a Pillow picture, most certain palm first."""
        hands = (self.landmarks(image, palm) for palm in self.palms(image, found, region)[:most])
        return [hand for hand in hands if hand is not None]
