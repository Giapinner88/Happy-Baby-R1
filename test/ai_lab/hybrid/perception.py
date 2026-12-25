"""Counting people on one frame (T034, T035), for the benches. Offline, CPU only, no camera, no network. The robot does not count people
itself: that needs a pose model and a second detector, which it does not have.

Everything that people and fingers share, and the fingers themselves, is product code: voice/hb_voice/kb002/counting.py.
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import NamedTuple

from .counting import *  # noqa: F401,F403  the benches and tests know it all as hybrid.perception
from .counting import Counter, Reading, _is_frame, _pack, _timed, _unpack, _with_ms, picture, serve  # noqa: F401
from .people import Finder

SIZE = 640  # input of both YOLO models
PERSON_FLOOR = .05  # below this a detection is not even looked at
PERSON_DOUBT = .2
PERSON_KEEP = .25  # low, because every doubtful box then needs a second witness
POSE_KEEP = .35
KEYPOINT_SEEN = .5
HEAD_AND_SHOULDERS = range(7)  # nose, eyes, ears, shoulders in the COCO order
HAND_COVERS = .3  # a "person" that is this much one hand is that hand
CLOSE_UP = .35  # a box this large in the picture may be a near hand or leg and not a person


class Box(NamedTuple):
    score: float
    x0: float
    y0: float
    x1: float
    y1: float


class Pose(NamedTuple):
    score: float
    box: tuple  # x0, y0, x1, y1
    points: tuple  # 17 x (x, y, confidence 0..1)


# --- people -----------------------------------------------------------------------------------------------------------

def fit(width, height):
    """Where a frame goes in the square input when it keeps its shape: (width, height, left, top)."""
    scale = min(SIZE / width, SIZE / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    return w, h, (SIZE - w) // 2, (SIZE - h) // 2


def place_back(x, y, size, place):
    """A point of the input, as a share of the square, back to pixels of the frame."""
    (width, height), (w, h, left, top) = size, place
    return ((x * SIZE - left) * width / w, (y * SIZE - top) * height / h)


def person_boxes(logits, boxes, size, place):
    """Detector output (300x80 logits, 300x4 centre boxes) to the persons it proposes."""
    import numpy as np
    prob = 1 / (1 + np.exp(-np.clip(logits[:, 0], -50, 50)))
    found = []
    for i in np.flatnonzero((logits.argmax(axis=1) == 0) & (prob >= PERSON_FLOOR)):
        cx, cy, w, h = (float(v) for v in boxes[i])
        found.append(Box(float(prob[i]), *place_back(cx - w / 2, cy - h / 2, size, place),
                         *place_back(cx + w / 2, cy + h / 2, size, place)))
    return sorted(found, reverse=True)


def person_poses(rows, size, place):
    """Pose output (300x57: box, score, class, 17 x (x, y, confidence)) to the persons it proposes."""
    found = []
    for row in rows[rows[:, 4] >= PERSON_FLOOR].tolist():
        # this export divides the keypoint confidence by the input size together with x and y
        points = tuple((*place_back(row[i], row[i + 1], size, place), min(1.0, max(0.0, row[i + 2] * SIZE)))
                       for i in range(6, 57, 3))
        box = (*place_back(row[0], row[1], size, place), *place_back(row[2], row[3], size, place))
        found.append(Pose(float(row[4]), box, points))
    return sorted(found, key=lambda p: -p.score)


def shows_head_or_shoulder(pose):
    return any(pose.points[i][2] >= KEYPOINT_SEEN for i in HEAD_AND_SHOULDERS)


def _overlap(a, b):
    """Shared area as a part of the smaller box."""
    w = min(a.x1, b.x1) - max(a.x0, b.x0)
    h = min(a.y1, b.y1) - max(a.y0, b.y0)
    small = min((a.x1 - a.x0) * (a.y1 - a.y0), (b.x1 - b.x0) * (b.y1 - b.y0))
    return max(0, w) * max(0, h) / small if small > 0 else 0


def doubt(boxes, size):
    """Why the detector alone is not enough, or None."""
    counted = [b for b in boxes if b.score >= PERSON_KEEP]
    if any(PERSON_DOUBT <= b.score < PERSON_KEEP for b in boxes):
        return "near_threshold"
    if any(_overlap(a, b) > .5 for i, a in enumerate(counted) for b in counted[:i]):
        return "overlap"
    if len(counted) <= 1:  # one box may be a loose hand, none may be a person it missed
        return "few"
    if any((b.x1 - b.x0) * (b.y1 - b.y0) > CLOSE_UP * size[0] * size[1] for b in counted):
        return "close_up"
    return None


def only_a_hand(boxes, hands, keep=PERSON_KEEP):
    """A hand with nobody counted, or one "person" that is mostly that hand. Somebody may be there, so no number."""
    counted = [b for b in boxes if b.score >= keep]
    if len(counted) != 1:
        return not counted and bool(hands)
    (_, x0, y0, x1, y1), area = counted[0], (counted[0].x1 - counted[0].x0) * (counted[0].y1 - counted[0].y0)
    for hand in hands:
        xs, ys = [p[0] for p in hand.points], [p[1] for p in hand.points]
        shared = max(0, min(x1, max(xs)) - max(x0, min(xs))) * max(0, min(y1, max(ys)) - max(y0, min(ys)))
        if area > 0 and shared >= HAND_COVERS * area:
            return True
    return False


def judge_people(boxes, poses=None, *, keep=PERSON_KEEP):
    """One detector, or two witnesses of the same frame when `poses` is given."""
    counted = [b for b in boxes if b.score >= keep]
    score = min((b.score for b in counted), default=None)
    scale = "yolo26n person, weakest counted box" if counted else None
    if poses is None:
        if any(PERSON_DOUBT <= b.score < keep for b in boxes):
            return Reading(None, "near_threshold")
        return Reading(len(counted), "clear", score, scale)
    seen = [p for p in poses if p.score >= POSE_KEEP]
    if len(seen) != len(counted):
        return Reading(None, "disagree")
    if not all(shows_head_or_shoulder(p) for p in seen):
        return Reading(None, "no_head_or_shoulder")  # a loose hand or a leg is no person to count
    return Reading(len(counted), "clear", score, scale)


# --- the models -------------------------------------------------------------------------------------------------------

class Perception(Counter):
    """`yolo` and `pose` count people. The hand models lie beside `pose`, and the YOLOE of the robot too if fingers are to be counted as there."""

    def __init__(self, yolo, pose, threads=2):
        folder = Path(pose).parent
        super().__init__(folder, finder=Finder(folder, threads=threads) if (folder / "yoloe.onnx").exists() else None, threads=threads)
        self.paths = {"yolo": str(yolo), "pose": str(pose)}

    def _session(self, name):
        if name not in self._models:
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # leave idle cores to others
            self._models[name] = ort.InferenceSession(self.paths[name], options, providers=["CPUExecutionProvider"])
        return self._models[name]

    def load(self):
        import numpy as np
        blank = np.zeros((480, 640, 3), np.uint8)
        tensor, size, place = self.prepare(blank)
        self.boxes(tensor, size, place)
        self.poses(tensor, size, place)
        super().load()

    def prepare(self, frame):
        """(input tensor, frame size, place in the square). The frame keeps its shape, the rest is grey."""
        import cv2
        import numpy as np
        height, width = frame.shape[:2]
        w, h, left, top = place = fit(width, height)
        square = np.full((SIZE, SIZE, 3), 114, np.uint8)
        square[top:top + h, left:left + w] = cv2.resize(frame, (w, h), interpolation=cv2.INTER_LINEAR)
        tensor = square[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        return tensor, (width, height), place

    def boxes(self, tensor, size, place):
        logits, boxes = self._session("yolo").run(None, {"pixel_values": tensor})
        return person_boxes(logits[0], boxes[0], size, place)

    def poses(self, tensor, size, place):
        return person_poses(self._session("pose").run(None, {"pixel_values": tensor})[0][0], size, place)

    def count_people(self, frame, stop=lambda: False):
        """The detector alone when it is sure of two or more people of ordinary size. Otherwise pose looks at the same
        frame, and for a count of 0 or 1 also the hand model, so that a loose hand is neither a person nor an empty room."""
        ms = {}
        tensor, size, place = _timed(ms, "prepare", self.prepare, frame)
        boxes = _timed(ms, "detect", self.boxes, tensor, size, place)
        if not doubt(boxes, size):
            return _with_ms(judge_people(boxes), ms)
        if stop():
            return Reading(None, "cancelled", ms=ms)
        reading = judge_people(boxes, _timed(ms, "pose", self.poses, tensor, size, place))
        if reading.count is not None and reading.count <= 1:
            if stop():
                return Reading(None, "cancelled", ms=ms)
            if only_a_hand(boxes, _timed(ms, "hands", self.hands, picture(frame))):
                reading = Reading(None, "only_a_hand")
        return _with_ms(reading, ms)

    def count(self, kind, frame, stop=lambda: False):
        if kind != "people":
            return super().count(kind, frame, stop)
        if not _is_frame(frame):
            return Reading(None, "bad_frame")
        try:
            return self.count_people(frame, stop)
        except Exception as error:
            return Reading(None, "detector_error:%s" % type(error).__name__)


def command(yolo, pose, threads=2, python=sys.executable):
    """What `Worker` starts. It appends the descriptor of its socket. `python` is the one that has cv2 and the models' packages."""
    root = str(Path(__file__).resolve().parents[1])
    code = "import sys; sys.path.insert(0, %r); from hybrid.perception import main; main(sys.argv[1:])" % root
    return [str(python), "-c", code, str(yolo), str(pose), str(threads)]


def main(argv):
    yolo, pose, threads, fd = argv

    def load():
        import cv2
        import numpy as np
        cv2.setNumThreads(1)  # this process is ours, onnxruntime has its own threads
        models = Perception(yolo, pose, int(threads))
        models.load()

        def run(kind, shape, payload, stop):
            return models.count(kind, np.frombuffer(payload, np.uint8).reshape(shape), stop)

        return run

    with socket.socket(fileno=int(fd)) as sock:
        serve(sock, load)
