"""Where people and sheets of paper are in a picture, by the YOLOE that the assistant service keeps on the GPU of the robot.

It is asked only when the hands alone leave the answer open (counting.py): they are far away or not found, or nobody knows whose they are.
The box of the person says where to look closer, and which hands belong together. A sheet in a hand says that its fingers show no number.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import NamedTuple

SOCKET = "/run/hb-approach/yolo.sock"  # yolo_engine.py serve: a line of JSON, then raw float32, a picture in and two arrays back
SIZE = 640
# Words of assistant/models/yoloe26m/yoloe.classes.json. "cell phone" is left out: YOLOE often takes a raised hand for one.
PERSON = "person"
SHEETS = frozenset({"sheet of paper", "sign", "book", "notebook", "tablet computer", "name tag", "certificate", "whiteboard",
                    "banner", "photo", "picture frame", "calculator"})
CLOTHES = frozenset({"shirt", "jacket"})
FOUND = .25
CROPPED = .1  # somebody near by, cut off by the picture or a table: this is enough where clothes are seen in the same place
SHEET_FOUND = .1  # low, because a sheet only counts next to a hand
SAME, ALIKE = .6, .5  # one person is named more than once: this much of the smaller box is shared, and it is this large against the other.
# Without the second number somebody behind, whose small box lies in the large one, would push out the person in front.
MOST = 3  # people whose hands are looked at, the nearest first


class Box(NamedTuple):
    score: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def area(self):
        return (self.x1 - self.x0) * (self.y1 - self.y0)


def shared(a, b):
    """Shared area as a part of the smaller box."""
    w, h = min(a.x1, b.x1) - max(a.x0, b.x0), min(a.y1, b.y1) - max(a.y0, b.y0)
    small = min(a.area, b.area)
    return max(0, w) * max(0, h) / small if small > 0 else 0


def same(a, b):
    return shared(a, b) >= SAME and min(a.area, b.area) >= ALIKE * max(a.area, b.area)


def wears(person, clothes):
    return any(shared(c, person) > .8 and .2 * person.area < c.area < person.area for c in clothes)


class Finder:
    """picture (Pillow, RGB) -> (people, the largest first, sheets). `words`: the folder with yoloe.classes.json.
    `folder`: read yoloe.onnx there with the CPU, for the benches."""

    def __init__(self, folder=None, *, words=None, threads=4, path=SOCKET):
        self._path, self._run = path, None
        self._names = json.loads((Path(words or folder) / "yoloe.classes.json").read_text(encoding="utf-8"))
        if folder is not None:
            from .hand_model import session
            model = session(Path(folder) / "yoloe.onnx", threads)
            self._run = lambda x: model.run(None, {"pixel_values": x})

    def _ask(self, x):
        """One connection for one picture, because the watcher of the assistant rests as long as somebody is connected."""
        import numpy as np
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(.6)
            sock.connect(self._path)
            with sock.makefile("rb") as stream:
                shapes = json.loads(stream.readline())["shapes"]
                sock.sendall(x.tobytes())
                out = []
                for shape in shapes:
                    size = 4 * int(np.prod(shape))
                    data = stream.read(size)
                    if len(data) != size:
                        raise ConnectionError("the YOLO process closed the connection")
                    out.append(np.frombuffer(data, np.float32).reshape(shape))
        return out

    def __call__(self, image):
        """Raises OSError when the detector is not there."""
        import numpy as np
        from PIL import Image
        width, height = image.size
        scale = max(width, height) / SIZE
        left, top = (width - SIZE * scale) / 2, (height - SIZE * scale) / 2
        square = image.transform((SIZE, SIZE), Image.Transform.AFFINE, (scale, 0, left, 0, scale, top), Image.Resampling.BILINEAR)
        x = np.ascontiguousarray(np.asarray(square, np.float32).transpose(2, 0, 1)[None] / 255)
        logits, boxes = (self._run or self._ask)(x)
        if logits.shape[-1] != len(self._names):
            raise ValueError("the detector has other words")
        scores = 1 / (1 + np.exp(-np.clip(logits[0], -50, 50)))
        kinds, scores = scores.argmax(1), scores.max(1)
        people, sheets, clothes = [], [], []
        for i in np.argsort(-scores):
            name = self._names[kinds[i]]
            into, least = ((people, CROPPED) if name == PERSON else (sheets, SHEET_FOUND) if name in SHEETS
                           else (clothes, FOUND) if name in CLOTHES else (None, 0))
            if into is None or scores[i] < least:
                continue
            cx, cy, w, h = (boxes[0][i] * SIZE * scale).tolist()
            box = Box(float(scores[i]), max(0, cx - w / 2 + left), max(0, cy - h / 2 + top),
                      min(width, cx + w / 2 + left), min(height, cy + h / 2 + top))
            if not any(same(box, other) for other in into):
                into.append(box)
        people = sorted((p for p in people if p.score >= FOUND or wears(p, clothes)), key=lambda p: -p.area)[:MOST]
        # A wall full of pictures and a bookshelf are no sheet that somebody holds.
        return people, [s for s in sheets if s.area < .5 * max((p.area for p in people), default=width * height)]
