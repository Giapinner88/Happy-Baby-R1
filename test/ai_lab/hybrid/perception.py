"""Counting people and extended fingers on one frame (T034, T035). Offline, CPU only, no camera, no network.

A reading is a count, or None with the reason to ask again. None is never 0, and two witnesses that disagree give None,
never the larger number. Models load on first use, so cv2, onnxruntime and mediapipe are imported only there.

    frame    a BGR uint8 array (height, width, 3), as OpenCV reads it. It is never written to disk.
    taken    monotonic seconds of the ledger's clock, when the frame was captured
    grant    one grant is one frame

The ledger accepts a count only of a picture that was asked about before it was taken. So whoever captures asks first
(`ledger.ask("camera", "observation", budget_s=..., grant=g, frame=f)`), then captures, then calls `read` with g and f.

`Perception` runs in the calling process. `Worker` runs it in a process of its own, so that a hang cannot stop the caller.
"""
from __future__ import annotations

import json
import math
import queue
import select
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .evidence import Evidence, Rejected, Value

UNITS = {"people": ("người", "người trong khung"), "fingers": ("ngón", "ngón đang duỗi")}
# Reasons that mean the work failed. Every other reason without a count means the picture does not say.
FAILURES = ("bad_frame", "detector_error", "timeout", "not_ready", "worker_died", "worker_retired")
BUDGET_S = 3.0
LIFETIME_S = 3.0  # how long a count may support a statement about now; a room changes within seconds
SIZE = 640  # input of both YOLO models
LARGEST = 4096  # longest side of a frame

# Every threshold was chosen on the dev pictures (vision_bench.py), none on the sealed ones.
PERSON_FLOOR = .05  # below this a detection is not even looked at
PERSON_DOUBT = .2
PERSON_KEEP = .25  # low, because every doubtful box then needs a second witness
POSE_KEEP = .35
KEYPOINT_SEEN = .5
HEAD_AND_SHOULDERS = range(7)  # nose, eyes, ears, shoulders in the COCO order
HAND_COVERS = .3  # a "person" that is this much one hand is that hand
CLOSE_UP = .35  # a box this large in the picture may be a near hand or leg and not a person
HAND_FOUND = .3  # lower than MediaPipe's .5: it finds more of the small hands, the mirrored look guards the rest
STRAIGHT = .72  # cosine between the two halves of a finger
THUMB_OUT = .36  # how far past the index knuckle an extended thumb ends, in palm widths


@dataclass(frozen=True)
class Reading:
    count: int | None
    reason: str
    score: float | None = None
    scale: str | None = None
    ms: dict = field(default_factory=dict)  # stage -> milliseconds

    @property
    def state(self):
        if self.count is not None:
            return "ready"
        if self.reason == "cancelled":
            return "cancelled"
        return "failed" if self.reason.split(":")[0] in FAILURES else "unclear"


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


class Hand(NamedTuple):
    points: tuple  # 21 x (x, y, z) in pixels of the frame, z on the scale of x
    side: str  # "Left" or "Right", as MediaPipe names it
    score: float  # of the side, not of the detection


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


# --- fingers ----------------------------------------------------------------------------------------------------------

def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _norm(a):
    return math.sqrt(sum(x * x for x in a))


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / max(1e-9, _norm(a) * _norm(b))


def raised(p):
    """Which of thumb, index, middle, ring, little are extended."""
    def straight(a, b, c):
        return _cos(_sub(p[b], p[a]), _sub(p[c], p[b])) > STRAIGHT

    # Seen across the palm, from the little finger to the index: a tucked thumb ends before the index knuckle.
    across = _sub(p[5][:2], p[17][:2])
    out = sum(a * b for a, b in zip(_sub(p[4][:2], p[5][:2]), across)) / max(1e-9, _norm(across) ** 2)
    thumb = straight(2, 3, 4) and out > THUMB_OUT
    return (thumb, *(straight(tip - 3, tip - 2, tip) and _norm(_sub(p[tip], p[0])) > _norm(_sub(p[tip - 2], p[0]))
                     for tip in (8, 12, 16, 20)))


def hand_size(hand):
    """Wrist to the middle knuckle: stays the same whatever the fingers do."""
    return max(1e-9, _norm(_sub(hand.points[9][:2], hand.points[0][:2])))


def _centre(hand):
    return tuple(sum(point[i] for point in hand.points) / len(hand.points) for i in (0, 1))


def distinct(hands):
    """MediaPipe may report one hand twice: two centres within half a hand are one hand."""
    kept = []
    for hand in sorted(hands, key=lambda h: -h.score):
        if all(_norm(_sub(_centre(hand), _centre(other))) > .5 * min(hand_size(hand), hand_size(other)) for other in kept):
            kept.append(hand)
    return sorted(kept, key=_centre)  # left to right in the picture


def maybe_two_people(a, b):
    """Signs that two hands are not one person's. Geometry only, it cannot prove that they are."""
    small, large = sorted((hand_size(a), hand_size(b)))
    pointing = [_sub(h.points[9][:2], h.points[0][:2]) for h in (a, b)]
    return (a.side == b.side  # nobody has two left hands
            or large > 1.6 * small  # one much nearer than the other
            or _norm(_sub(a.points[0][:2], b.points[0][:2])) > 8 * large  # further apart than one person reaches
            or _cos(*pointing) < -.5)  # reaching towards or away from each other


def cut_off(hand, size):
    """A fingertip or its last joint outside the picture cannot be seen."""
    width, height = size
    return any(not (-.01 * width <= x <= 1.01 * width and -.01 * height <= y <= 1.01 * height)
               for x, y, _ in (hand.points[i] for i in (3, 4, 7, 8, 11, 12, 15, 16, 19, 20)))


def judge_hands(hands, size):
    hands = distinct(hands)
    if not hands:
        return Reading(None, "no_hand")
    if len(hands) > 2:
        return Reading(None, "many_hands")
    if len(hands) == 2 and maybe_two_people(*hands):
        return Reading(None, "maybe_two_people")
    if any(cut_off(h, size) for h in hands):
        return Reading(None, "hidden")
    each = [sum(raised(h.points)) for h in hands]
    return Reading(sum(each), "clear" if len(each) == 1 else "two_hands:%d+%d" % tuple(each))


def agree_fingers(seen, mirrored):
    """The same model on the mirrored frame is the second witness: fingers it invented seldom survive the mirror."""
    if seen.count is None or mirrored.count == seen.count:
        return seen
    return Reading(None, "disagree")


# --- the models -------------------------------------------------------------------------------------------------------

def _is_frame(frame):
    shape = getattr(frame, "shape", ())
    return (len(shape) == 3 and shape[2] == 3 and min(shape[:2]) >= 32 and max(shape[:2]) <= LARGEST
            and str(frame.dtype) == "uint8")


class Perception:
    """The models of one process. Each loads on first use."""

    def __init__(self, yolo, pose, threads=2):
        self.paths = {"yolo": str(yolo), "pose": str(pose)}
        self.threads = threads
        self._models = {}

    def _session(self, name):
        if name not in self._models:
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # leave idle cores to others
            self._models[name] = ort.InferenceSession(self.paths[name], options, providers=["CPUExecutionProvider"])
        return self._models[name]

    def _hands_model(self):
        if "hands" not in self._models:
            import mediapipe as mp
            # four, so that a third hand is seen and not silently left out
            self._models["hands"] = mp.solutions.hands.Hands(static_image_mode=True, max_num_hands=4,
                                                             model_complexity=1, min_detection_confidence=HAND_FOUND)
        return self._models["hands"]

    def load(self):
        """Load everything and run it once, so that the first question pays nothing."""
        import numpy as np
        blank = np.zeros((480, 640, 3), np.uint8)
        tensor, size, place = self.prepare(blank)
        self.boxes(tensor, size, place)
        self.poses(tensor, size, place)
        self.hands(blank)

    def unload(self):
        hands = self._models.pop("hands", None)
        if hands:
            hands.close()
        self._models.clear()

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

    def hands(self, frame):
        model = self._hands_model()
        result = model.process(frame[:, :, ::-1].copy())  # RGB
        height, width = frame.shape[:2]
        return [Hand(tuple((m.x * width, m.y * height, m.z * width) for m in marks.landmark),
                     side.classification[0].label, side.classification[0].score)
                for marks, side in zip(result.multi_hand_landmarks or (), result.multi_handedness or ())]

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
            if only_a_hand(boxes, _timed(ms, "hands", self.hands, frame)):
                reading = Reading(None, "only_a_hand")
        return _with_ms(reading, ms)

    def count_fingers(self, frame, stop=lambda: False):
        ms = {}
        size = (frame.shape[1], frame.shape[0])
        reading = judge_hands(_timed(ms, "hands", self.hands, frame), size)
        if reading.count is not None:
            if stop():
                return Reading(None, "cancelled", ms=ms)
            reading = agree_fingers(reading, judge_hands(_timed(ms, "mirrored", self.hands, frame[:, ::-1]), size))
        return _with_ms(reading, ms)

    def count(self, kind, frame, stop=lambda: False):
        if not _is_frame(frame):
            return Reading(None, "bad_frame")
        try:
            return {"people": self.count_people, "fingers": self.count_fingers}[kind](frame, stop)
        except Exception as error:  # a broken model must end in evidence, not in a silent turn
            return Reading(None, "detector_error:%s" % type(error).__name__)

    def read(self, ledger, kind, grant, frame_id, frame, taken, *, budget_s=BUDGET_S):
        """One Evidence in the ledger, or None when the ledger refused it. Raises before any work without a right."""
        link = _ask(ledger, kind, grant, frame_id, taken, budget_s)
        reading = self.count(kind, frame, stop=lambda: not _live(ledger, link))
        evidence = _evidence(link, reading, taken)
        return evidence if ledger.post(evidence) else None


def _timed(ms, stage, work, *args):
    start = time.perf_counter()
    result = work(*args)
    ms[stage] = 1000 * (time.perf_counter() - start)
    return result


def _with_ms(reading, ms):
    return Reading(reading.count, reading.reason, reading.score, reading.scale, ms)


def _ask(ledger, kind, grant, frame_id, taken, budget_s):
    if kind not in UNITS:
        raise Rejected("kind")
    if not grant or not frame_id:  # the ledger allows work without a picture, a picture needs a grant
        raise Rejected("grant")
    if type(taken) not in (int, float) or not math.isfinite(taken):
        raise Rejected("time")
    return ledger.ask("vision:" + kind, "observation", budget_s=budget_s, grant=grant, frame=frame_id)


def _live(ledger, link):
    return ledger.allows(link.grant, "process") and (ledger.turn, ledger.revision) == (link.turn, link.revision)


def _evidence(link, reading, taken):
    unit, subject = UNITS[link.source.split(":")[1]]
    value = None if reading.count is None else Value(reading.count, unit, subject)
    return Evidence(link, "observation", reading.state, reading.reason, value, taken, taken + LIFETIME_S,
                    reading.score, reading.scale)


# --- the worker process -----------------------------------------------------------------------------------------------
# A packet is two 4-byte big-endian lengths, a JSON header and the raw bytes of a frame. Only a socket, never a file.

HEAD = struct.Struct(">II")
MAX_HEADER, MAX_PAYLOAD = 65536, LARGEST * LARGEST * 3


def _pack(header, payload=b""):
    body = json.dumps(header).encode("utf-8")
    return HEAD.pack(len(body), len(payload)) + body + payload


def _unpack(buffer):
    """The first whole packet of `buffer`, which loses it: (header, payload), or None."""
    if len(buffer) < HEAD.size:
        return None
    head, size = HEAD.unpack_from(buffer)
    if head > MAX_HEADER or size > MAX_PAYLOAD:
        raise ValueError("packet too long")
    end = HEAD.size + head + size
    if len(buffer) < end:
        return None
    header = json.loads(bytes(buffer[HEAD.size:HEAD.size + head]))
    payload = bytes(buffer[HEAD.size + head:end])
    del buffer[:end]
    return header, payload


def serve(sock, load):
    """The worker side. `load()` returns `run(kind, shape, payload, stop) -> Reading`. One frame at a time, in order."""
    jobs, cancels = queue.Queue(), {}  # cancels: request -> Event, for what is queued or in work

    def listen():  # apart from the work, so that a cancel arrives while a model runs and a send never blocks the parent
        buffer = bytearray()
        try:
            while chunk := sock.recv(1 << 20):
                buffer += chunk
                while packet := _unpack(buffer):
                    header, payload = packet
                    if header["op"] == "run":
                        cancels[header["id"]] = threading.Event()
                        jobs.put((header, payload, time.monotonic() + header["left_s"], cancels[header["id"]]))
                    elif header["id"] in cancels:
                        cancels[header["id"]].set()
        except (OSError, ValueError):
            pass
        jobs.put(None)  # the parent is gone or speaks nonsense

    threading.Thread(target=listen, daemon=True).start()
    run = load()
    sock.sendall(_pack({"op": "ready"}))
    while (job := jobs.get()) is not None:
        header, payload, deadline, cancelled = job
        request = header["id"]

        def stop():
            return cancelled.is_set() or time.monotonic() >= deadline

        if stop():
            reading = Reading(None, "cancelled")
        else:
            try:
                reading = run(header["kind"], header["shape"], payload, stop)
            except Exception as error:
                reading = Reading(None, "detector_error:%s" % type(error).__name__)
        del payload, job
        cancels.pop(request, None)
        try:
            sock.sendall(_pack({"op": "done", "id": request, "count": reading.count, "reason": reading.reason,
                                "score": reading.score, "scale": reading.scale, "ms": reading.ms}))
        except OSError:
            return  # the parent is gone


@dataclass
class _Sent:
    link: object
    taken: float
    deadline: float  # of this process's monotonic clock, a margin before the ledger's
    warm: bool = False  # the worker had said it was ready when the frame left
    cancelled: bool = False


class Worker:
    """Perception in a process of its own: started once and reused until it dies or misses a deadline.

    No frame is sent twice. A lost request ends in one "failed" evidence, the next request gets a new process.
    `submit` and `collect` never block on the models, so an event loop can keep them; `read` is the two together.
    One worker serves one ledger and is owned by the same thread.
    """

    def __init__(self, command, *, env=None, margin_s=.05, start_limit_s=30.0):
        self.command, self.env = list(command), env
        self.margin_s, self.start_limit_s = margin_s, start_limit_s
        self.process, self.ready, self.starts = None, False, 0
        self._sock, self._buffer, self._started = None, bytearray(), 0.0
        self._pending, self._accepted = {}, []  # pending: request -> _Sent, in the order of the work

    def start(self):
        """Start the process if none is running. Call it at the start of a session, so that it is warm."""
        if self.process is not None:
            return
        ours, theirs = socket.socketpair()
        try:
            with theirs:
                self.process = subprocess.Popen(self.command + [str(theirs.fileno())], pass_fds=[theirs.fileno()],
                                                env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        except OSError:
            ours.close()
            raise
        self._sock, self._buffer, self.ready, self._started = ours, bytearray(), False, time.monotonic()
        self.starts += 1

    def warm(self, timeout_s):
        """Start and wait for the models to load. True when the worker is ready."""
        self.start()
        end = time.monotonic() + timeout_s
        while self.process and not self.ready and not self._pending and time.monotonic() < end:
            self._drain(None, .02)  # nothing is pending before the first question, so there is nothing to post
        return self.ready

    def submit(self, ledger, kind, grant, frame_id, frame, taken, *, budget_s=BUDGET_S):
        """Send one frame. Returns the link; the evidence comes out of `collect`."""
        self._drain(ledger, 0)  # notice a worker that died since the last question
        self._expire(ledger)  # and one that hangs, so that this request gets a new process
        asked = time.monotonic()
        link = _ask(ledger, kind, grant, frame_id, taken, budget_s)
        sent = _Sent(link, taken, asked + budget_s - min(self.margin_s, budget_s / 4))
        if not _is_frame(frame):
            self._post(ledger, sent, Reading(None, "bad_frame"))
            return link
        try:
            self.start()
            sent.warm = self.ready
            self._pending[link.request] = sent
            header = {"op": "run", "id": link.request, "kind": kind, "shape": list(frame.shape),
                      "left_s": sent.deadline - time.monotonic()}
            self._send(_pack(header, frame.tobytes()), sent.deadline)
        except OSError:  # also the send that a dead or stuck worker does not take in time
            self._pending[link.request] = sent
            self._lose(ledger, "worker_died")
        return link

    def waits_for(self, request):
        return request in self._pending

    def cancel(self, request):
        """Stop the work on one request. A result that still comes is the ledger's to judge."""
        sent = self._pending.get(request)
        if sent is None or sent.cancelled:
            return
        sent.cancelled = True
        try:
            self._send(_pack({"op": "cancel", "id": request}), time.monotonic() + self.margin_s)
        except OSError:
            pass  # the next collect sees the dead worker

    def collect(self, ledger, wait_s=0.0):
        """Post what the worker answered and fail what is overdue. Returns the evidence the ledger accepted."""
        self._drain(ledger, wait_s)
        self._expire(ledger)
        accepted, self._accepted = self._accepted, []
        return accepted

    def _expire(self, ledger):
        for request, sent in list(self._pending.items()):
            if request not in self._pending or time.monotonic() < sent.deadline:
                continue
            # the frame in work, on a warm worker, and no answer: it hangs
            hung = sent.warm and self.ready and request == next(iter(self._pending))
            self.cancel(request)
            del self._pending[request]
            self._post(ledger, sent, Reading(None, "timeout" if self.ready else "not_ready"))
            if hung:
                self._lose(ledger, "worker_retired")
        if self.process and not self.ready and time.monotonic() - self._started > self.start_limit_s:
            self._lose(ledger, "not_ready")

    def read(self, ledger, kind, grant, frame_id, frame, taken, *, budget_s=BUDGET_S):
        """One Evidence in the ledger within the budget, or None when the ledger refused it or the turn moved on."""
        link = self.submit(ledger, kind, grant, frame_id, frame, taken, budget_s=budget_s)
        held = []
        while True:
            held += self.collect(ledger, 0 if link.request not in self._pending else .02)
            mine = next((e for e in held if e.link.request == link.request), None)
            if mine or link.request not in self._pending:
                break
            if not _live(ledger, link):
                self.cancel(link.request)
                break
        self._accepted += [e for e in held if e is not mine]  # answers to other requests stay for their `collect`
        return mine

    def close(self):
        self._stop()
        self._pending.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _send(self, data, deadline):
        self._sock.settimeout(max(.001, deadline - time.monotonic()))
        self._sock.sendall(data)

    def _drain(self, ledger, wait_s):
        if self._sock is None:
            return
        if self._accepted:
            wait_s = 0
        if self._pending:
            wait_s = min(wait_s, max(0.0, min(s.deadline for s in self._pending.values()) - time.monotonic()))
        dead, heard = False, False
        try:
            while select.select([self._sock], [], [], 0 if heard else wait_s)[0]:
                self._sock.settimeout(1)
                chunk = self._sock.recv(1 << 16)
                if not chunk:
                    dead = True
                    break
                self._buffer += chunk
                while packet := _unpack(self._buffer):
                    heard = True
                    self._hear(ledger, packet[0])
        except (OSError, ValueError, KeyError, TypeError):
            dead = True
        if dead:
            self._lose(ledger, "worker_died")

    def _hear(self, ledger, message):
        if message["op"] == "ready":
            self.ready = True
            return
        sent = self._pending.pop(message["id"], None)
        if sent is None:
            return
        reason = message["reason"]
        if reason == "cancelled" and not sent.cancelled:
            reason = "timeout"  # the worker gave up because the time was over
        self._post(ledger, sent, Reading(message["count"], reason, message["score"], message["scale"], message["ms"]))

    def _post(self, ledger, sent, reading):
        # Real results go to the ledger even when late, it refuses and records them. A failure nobody waits for does not.
        if reading.state != "ready" and not _live(ledger, sent.link):
            return
        evidence = _evidence(sent.link, reading, sent.taken)
        if ledger.post(evidence):
            self._accepted.append(evidence)

    def _lose(self, ledger, reason):
        self._stop()
        lost, self._pending = list(self._pending.values()), {}
        for sent in lost:
            self._post(ledger, sent, Reading(None, reason))

    def _stop(self):
        process, self.process, self.ready = self.process, None, False
        if self._sock:
            self._sock.close()
            self._sock = None
        if process:
            process.kill()  # no effect on one that already ended
            process.wait()  # reaped, no zombie stays behind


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
