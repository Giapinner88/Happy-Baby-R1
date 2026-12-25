"""The numbers that are written in a picture: on a sheet, a card, a screen. numpy, Pillow and onnxruntime only.

The two models are PP-OCRv6 small as RapidOCR publishes them (Apache-2.0), see docs/voice.md. The first says where text is, the second reads
one line. RapidOCR itself needs OpenCV, shapely and pyclipper, so the few steps between the models are written here.

The whole picture is read. To read only the sheet that YOLO found was not better: it missed some sheets and invented digits on others.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import NamedTuple

FIND, READ = "PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx"
SHORT = 736  # the shorter side of what the first model sees
INK, LINE = .3, .5  # a point is text, a line is text
GROW = 1.6  # the model marks the middle of a line, this gives the line its height back
SURE = .5  # of the reading
LONGEST = 4  # digits; more is a phone number or a date and no "số mấy"
MOST = 12  # lines that are read, the largest first
HEIGHT, WIDTH = 48, 320  # of a line for the second model


class Line(NamedTuple):
    text: str
    score: float
    middle: tuple  # x, y in the picture
    height: float


def patches(mask):
    """The connected parts of a mask: for each the runs (row, first column, last column) that it is made of."""
    import numpy as np
    padded = np.pad(mask.astype(np.int8), ((0, 0), (1, 1)))
    change = np.diff(padded, axis=1)
    rows, first = np.nonzero(change == 1)
    last = np.nonzero(change == -1)[1] - 1
    runs = list(zip(rows.tolist(), first.tolist(), last.tolist()))
    parent = list(range(len(runs)))

    def root(i):
        while parent[i] != i:
            parent[i] = i = parent[parent[i]]
        return i
    above, here, row = [], [], -1
    for i, (y, a, b) in enumerate(runs):
        if y != row:
            above, here, row = here if y == row + 1 else [], [], y
        for j in above:
            if runs[j][1] <= b + 1 and a <= runs[j][2] + 1:
                parent[root(j)] = root(i)
        here.append(i)
    parts = {}
    for i, run in enumerate(runs):
        parts.setdefault(root(i), []).append(run)
    return list(parts.values())


def tight(runs):
    """The smallest turned box around a part: (middle x, middle y, width, height, angle), the width along the line of text."""
    import numpy as np
    points = np.array([(x, y) for y, a, b in runs for x in (a, b + 1)] + [(x, y + 1) for y, a, b in runs for x in (a, b + 1)], np.float32)
    angles = np.radians(np.arange(-45, 45, 3))
    cos, sin = np.cos(angles), np.sin(angles)
    along, across = points @ np.stack([cos, sin]), points @ np.stack([-sin, cos])
    a0, a1, c0, c1 = along.min(0), along.max(0), across.min(0), across.max(0)
    i = int(np.argmin((a1 - a0) * (c1 - c0)))
    a, c = (a0[i] + a1[i]) / 2, (c0[i] + c1[i]) / 2
    return float(a * cos[i] - c * sin[i]), float(a * sin[i] + c * cos[i]), float(a1[i] - a0[i]), float(c1[i] - c0[i]), float(angles[i])


class Reader:
    def __init__(self, folder, threads=2):
        from .hand_model import session
        self._find, self._read = session(Path(folder) / FIND, threads), session(Path(folder) / READ, threads)
        words = self._read.get_modelmeta().custom_metadata_map["character"].splitlines()
        self._words = ["", *words, " "]

    def places(self, image):
        import numpy as np
        from PIL import Image
        width, height = image.size
        scale = max(1, SHORT / min(width, height))
        w, h = (max(32, round(side * scale / 32) * 32) for side in (width, height))
        x = np.asarray(image.resize((w, h), Image.Resampling.BILINEAR), np.float32).transpose(2, 0, 1)[None] / 127.5 - 1
        ink = self._find.run(None, {"x": x[:, ::-1]})[0][0, 0]  # it learned with blue first
        found = []
        for runs in patches(ink > INK):
            marked = sum(b + 1 - a for _, a, b in runs)
            if sum(float(ink[y, a:b + 1].sum()) for y, a, b in runs) / marked < LINE:
                continue
            cx, cy, along, across, angle = tight(runs)
            if min(along, across) < 3:
                continue
            more = GROW * along * across / (along + across)
            found.append((cx * width / w, cy * height / h, (along + more) * width / w, (across + more) * height / h, angle))
        return sorted(found, key=lambda p: -p[3])[:MOST]

    def read(self, image, place):
        import numpy as np
        from PIL import Image
        cx, cy, along, across, angle = place
        step = across / HEIGHT
        width = max(8, min(4 * WIDTH, math.ceil(along / step)))
        cos, sin = step * math.cos(angle), step * math.sin(angle)
        line = image.transform((width, HEIGHT), Image.Transform.AFFINE, (cos, -sin, cx - cos * width / 2 + sin * HEIGHT / 2,
                                                                         sin, cos, cy - sin * width / 2 - cos * HEIGHT / 2),
                               Image.Resampling.BICUBIC)
        x = np.zeros((1, 3, HEIGHT, max(WIDTH, width)), np.float32)
        x[0, :, :, :width] = np.asarray(line, np.float32).transpose(2, 0, 1)[::-1] / 127.5 - 1
        chances = self._read.run(None, {"x": x})[0][0]
        best = chances.argmax(1)
        keep = (best != 0) & np.concatenate([[True], best[1:] != best[:-1]])
        if not keep.any():
            return Line("", 0., (cx, cy), across)
        return Line("".join(self._words[i] for i in best[keep]).strip(), float(chances.max(1)[keep].mean()), (cx, cy), across)

    def __call__(self, image):
        """Every line of text in a Pillow picture."""
        lines = (self.read(image, place) for place in self.places(image))
        return [line for line in lines if line.text and line.score >= SURE]


def is_number(line):
    return line.text.isascii() and line.text.isdigit() and len(line.text) <= LONGEST
