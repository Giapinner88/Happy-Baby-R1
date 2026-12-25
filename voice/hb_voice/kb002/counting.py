"""How many fingers does somebody show, and which number is on that sheet? One picture, on the robot, no network.

A reading is a number, or None with the reason. None is never 0, and two witnesses that disagree give None, never the larger number.

    frame    a JPEG as the camera sends it, or a BGR uint8 array (height, width, 3). It is never written to disk.
    taken    monotonic seconds of the ledger's clock, when the picture was taken
    grant    one grant is one picture

The ledger accepts a count only of a picture that was asked about before it was taken. So whoever captures asks first
(`ledger.ask("camera", "observation", budget_s=..., grant=g, frame=f)`), then captures, then calls `read` with g and f.

`Counter` runs in the calling process. `Worker` runs it in a process of its own, so that a hang cannot stop the caller. The models load on
first use, so numpy, Pillow and onnxruntime are imported only there.
"""
from __future__ import annotations

import io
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .evidence import Evidence, Rejected, Value
from .hand_model import Hand

# "people" is only for the benches (test/ai_lab/hybrid/perception.py), the robot does not count them itself.
UNITS = {"people": ("người", "người trong khung"), "fingers": ("ngón", "ngón đang duỗi"), "number": ("số", "số được giơ lên")}
# Reasons that mean the work failed. Every other reason without a count means the picture does not say.
FAILURES = ("bad_frame", "detector_error", "timeout", "not_ready", "worker_died", "worker_retired")
BUDGET_S = 3.0
LIFETIME_S = 3.0  # how long a count may support a statement about now; a room changes within seconds
HUNG_S = 15.0  # a picture that takes this long has no end
LARGEST = 4096  # longest side of a frame

# Every threshold was chosen on dev pictures (vision_bench.py, hand_bench.py), none on the sealed ones.
HAND_FOUND = .2  # low, because the other thresholds and the mirrored look guard the rest
HAND_WEAK = .4  # below this a hand that only one of the two looks sees is no hand
HAND_SURE = .5  # below this a hand is not counted
HAND_CERTAIN = .85  # from here a hand cannot be left out because the detector knows no person for it
CLOSER = (.7, 1., 1.4)  # how much of a person is looked at: small hands need the small part, stretched arms the large one
TILE = 360  # pixels, the parts in which the whole picture is searched
NEARER = 1.5  # times larger: then the hands of this person are meant and not those behind
LARGE, LARGE_ALONE = 30, 45  # pixels like SMALL: from here two hands, or one alone, need no search through all the parts of the picture
SMALL = 16  # pixels from the wrist to the middle knuckle: below this the hands alone settle nothing
FITS, USUAL = (.07, .35), .14  # a hand against the width of its person. Somebody behind has a box in which the hand of the one in front is too large
TOGETHER = 6  # times the hand: closer than this two hands may be one person's without a look at the people
NUMBER_SURE = .8
STRAIGHT = .72  # cosine between the two halves of a finger
THUMB_OUT = .36  # how far past the index knuckle an extended thumb ends, in palm widths
THUMB_RESTS, THUMB_FREE = .4, .6  # how far the thumb ends from a folded index finger, in palm lengths. Between the two nobody knows
UNSURE = -1  # instead of the count of a hand
# What the detector of people and sheets can settle when the hands alone could not.
ASK_PEOPLE = frozenset({"no_hand", "weak", "small", "who", "many_hands", "maybe_two_people"})


@dataclass(frozen=True)
class Reading:
    count: int | None
    reason: str
    score: float | None = None
    scale: str | None = None
    ms: dict = field(default_factory=dict)  # stage -> milliseconds
    of: str | None = None  # what was read, where the question leaves it open: "fingers" or "number"

    @property
    def state(self):
        if self.count is not None:
            return "ready"
        if self.reason == "cancelled":
            return "cancelled"
        return "failed" if self.reason.split(":")[0] in FAILURES else "unclear"


# --- fingers ----------------------------------------------------------------------------------------------------------

def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _norm(a):
    return math.sqrt(sum(x * x for x in a))


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / max(1e-9, _norm(a) * _norm(b))


def raised(p):
    """Which of thumb, index, middle, ring, little are extended. None for a thumb that may be either."""
    def straight(a, b, c):
        return _cos(_sub(p[b], p[a]), _sub(p[c], p[b])) > STRAIGHT

    # Seen across the palm, from the little finger to the index: a tucked thumb ends before the index knuckle.
    across = _sub(p[5][:2], p[17][:2])
    out = sum(a * b for a, b in zip(_sub(p[4][:2], p[5][:2]), across)) / max(1e-9, _norm(across) ** 2)
    thumb = straight(2, 3, 4) and out > THUMB_OUT
    index, *others = (straight(tip - 3, tip - 2, tip) and _norm(_sub(p[tip], p[0])) > _norm(_sub(p[tip - 2], p[0])) for tip in (8, 12, 16, 20))
    if thumb and not index:
        # A straight thumb also lies along a fist, or its tip meets the index finger in a ring. Then it shows nothing.
        free = min(_norm(_sub(p[4][:2], p[i][:2])) for i in (6, 7, 8)) / max(1e-9, _norm(_sub(p[9][:2], p[0][:2])))
        thumb = None if THUMB_RESTS < free < THUMB_FREE else free >= THUMB_FREE
    return (thumb, index, *others)


def how_many(hand):
    """The extended fingers of a hand, UNSURE, or None without a hand."""
    if hand is None:
        return None
    up = raised(hand.points)
    return UNSURE if None in up else sum(up)


def hand_size(hand):
    """Wrist to the middle knuckle: stays the same whatever the fingers do."""
    return max(1e-9, _norm(_sub(hand.points[9][:2], hand.points[0][:2])))


def _centre(hand):
    return tuple(sum(point[i] for point in hand.points) / len(hand.points) for i in (0, 1))


def distinct(hands):
    """A hand may be reported twice: two centres within half a hand are one hand."""
    kept = []
    for hand in sorted(hands, key=lambda h: (-h.palm, -h.score)):
        if all(_norm(_sub(_centre(hand), _centre(other))) > .5 * min(hand_size(hand), hand_size(other)) for other in kept):
            kept.append(hand)
    return sorted(kept, key=_centre)  # left to right in the picture


def maybe_two_people(a, b):
    """Signs that two hands are not one person's. Geometry only, it cannot prove that they are."""
    small, large = sorted((hand_size(a), hand_size(b)))
    pointing = [_sub(h.points[9][:2], h.points[0][:2]) for h in (a, b)]
    return (a.side == b.side  # nobody has two left hands
            or large > 1.6 * small  # one much nearer than the other
            or _norm(_sub(a.points[0][:2], b.points[0][:2])) > TOGETHER * large  # two people may stand like that
            or _cos(*pointing) < -.5)  # reaching towards or away from each other


def cut_off(hand, size):
    """A fingertip or its last joint outside the picture cannot be seen."""
    width, height = size
    return any(not (-.01 * width <= x <= 1.01 * width and -.01 * height <= y <= 1.01 * height)
               for x, y, _ in (hand.points[i] for i in (3, 4, 7, 8, 11, 12, 15, 16, 19, 20)))


def hangs(hand):
    """An arm that hangs down shows nothing."""
    wrist, middle = hand.points[0], hand.points[9]
    return (middle[1] - wrist[1]) / hand_size(hand) > .5


def _away(point, box):
    """How far a point is from a box, in the unit of both."""
    return math.hypot(max(box.x0 - point[0], point[0] - box.x1, 0), max(box.y0 - point[1], point[1] - box.y1, 0))


def owner(hand, people):
    """Whose hand it is: the person whose box is nearest, if it is near at all and as large as that hand says."""
    middle, near = _centre(hand), []
    for p in people:
        width = max(1, p.x1 - p.x0)
        away, part = _away(middle, p) / width, hand_size(hand) / width
        if away < .6 and FITS[0] <= part <= FITS[1]:
            near.append((away, abs(math.log(part / USUAL)), p))
    return min(near)[2] if near else None


def holds(hand, sheets):
    return any(_away(_centre(hand), sheet) < hand_size(hand) for sheet in sheets)


def shown(hands, people):
    """(the hands that the question is about, None), or (None, why that is not clear)."""
    if not people:  # the size alone says it: the hands of somebody behind are smaller
        up = [hand for hand in distinct(hands) if not hangs(hand)]
        large = max(map(hand_size, up), default=0)
        if not up:
            return None, "no_hand"
        front = [h for h in up if hand_size(h) * NEARER >= large]
        # A small person far away can look like one large hand. Then the real hand lies in it.
        inside = any(_norm(_sub(_centre(h), _centre(f))) < 1.5 * hand_size(f) for h in up for f in front
                     if hand_size(h) * NEARER < large and h.palm > .5 * f.palm)
        return (None, "who") if inside else (front, None)
    by = {}
    for hand in distinct(hands):
        person = owner(hand, people)
        if not hangs(hand) and person is not None:  # a hand of nobody may be the robot's own
            by.setdefault(person, []).append(hand)
    if not by:
        return None, "no_hand"
    mine, *others = sorted(by.values(), key=lambda some: -max(map(hand_size, some)))
    if others and max(map(hand_size, mine)) < NEARER * max(map(hand_size, others[0])):
        return None, "who"
    return mine, None


def judge_shown(pairs, people, sheets, size, front=0):
    """`pairs`: (hand, its count in the picture or None, its count in the mirror image or None). `front`: the size of the largest hand
    that is certain. Much smaller ones are not the answer, even if the detector sees only the people behind."""
    seen = {hand: (one, two) for hand, one, two in pairs if one is not None and two is not None or hand.palm >= HAND_WEAK}
    mine, why = shown(seen, people)
    if why:
        return Reading(None, why)
    if max(map(hand_size, mine)) * NEARER < front:
        return Reading(None, "who")
    if len(mine) > 2:
        return Reading(None, "many_hands")
    if not people and any(hand_size(h) < SMALL for h in mine):
        return Reading(None, "small")
    if any(h.palm < HAND_SURE for h in mine):
        return Reading(None, "weak")
    if len(mine) == 2 and (maybe_two_people(*mine) if owner(mine[0], people) is None else mine[0].side == mine[1].side):
        return Reading(None, "maybe_two_people")
    if any(None in seen[h] or UNSURE in seen[h] or seen[h][0] != seen[h][1] for h in mine):
        return Reading(None, "disagree")
    if any(cut_off(h, size) for h in mine):
        return Reading(None, "hidden")
    if any(holds(h, sheets) for h in mine):
        return Reading(None, "holds_something")
    each = [seen[h][0] for h in mine]
    return Reading(sum(each), "one_hand" if len(each) == 1 else "two_hands:%d+%d" % tuple(each), of="fingers")


def judge_number(lines, fingers, hands, sheets):
    """The number on a sheet, a card or a screen that somebody shows, or else their fingers."""
    from .digits import is_number
    near = [line for line in lines if any(_away(line.middle, s) == 0 for s in sheets)
            or any(_norm(_sub(line.middle, _centre(h))) < 3 * hand_size(h) for h in hands)]
    numbers = [line for line in near if is_number(line)]
    if not numbers and fingers.count and any(holds(h, sheets) for h in hands):
        return Reading(None, "holds_something")
    if not numbers:
        # A hand that holds something with writing on it does not count, and a fist may well hold it.
        return fingers if fingers.count and not near else Reading(None, fingers.reason if fingers.count is None and not near else "no_number")
    if len(numbers) > 1:
        return Reading(None, "many_numbers")
    number = numbers[0]
    if number.score < NUMBER_SURE or len(number.text) > 1 and number.text[0] == "0":
        return Reading(None, "number_unsure")
    if fingers.count is not None and not any(_norm(_sub(number.middle, _centre(h))) < 3 * hand_size(h) for h in hands):
        return Reading(None, "fingers_and_number")
    return Reading(int(number.text), "clear", number.score, "ppocr line", of="number")


# --- the models -------------------------------------------------------------------------------------------------------

def _is_frame(frame):
    if isinstance(frame, (bytes, bytearray)):
        return frame[:2] == b"\xff\xd8"
    shape = getattr(frame, "shape", ())
    return (len(shape) == 3 and shape[2] == 3 and min(shape[:2]) >= 32 and max(shape[:2]) <= LARGEST
            and str(frame.dtype) == "uint8")


def picture(frame):
    """A Pillow RGB picture of a frame."""
    from PIL import Image
    if isinstance(frame, (bytes, bytearray)):
        image = Image.open(io.BytesIO(frame))
        if max(image.size) > LARGEST:
            raise ValueError("too large")
        return image.convert("RGB")
    return Image.fromarray(frame[:, :, ::-1])


def around(person, share):
    """The square around the upper body of a person where a raised hand is."""
    width, height = person.x1 - person.x0, person.y1 - person.y0
    half = share * max(1.3 * width, min(height, 2 * width)) / 2
    x, y = (person.x0 + person.x1) / 2, (person.y0 + person.y1) / 2
    if height > 2 * half:
        y = person.y0 + .9 * half
    return x - half, y - half, x + half, y + half


def tiles(width, height):
    """The whole picture, and overlapping squares of it."""
    def steps(length):
        many = max(1, math.ceil((length - TILE) / (.75 * TILE)) + 1)
        return [i * max(0, length - TILE) / max(1, many - 1) for i in range(many)]
    return [(0, 0, width, height)] + [(x, y, x + TILE, y + TILE) for y in steps(height) for x in steps(width)]


class Counter:
    """The models of one process. Each loads on first use. `hands`, `digits`: the folders of the models. `finder`: people.Finder or None."""

    def __init__(self, hands, digits=None, finder=None, threads=2):
        self.folders = {"hands": hands, "digits": digits}
        self.finder, self.threads = finder, threads
        self._models = {}

    def _model(self, name):
        if name not in self._models:
            from .digits import Reader
            from .hand_model import HandModel
            self._models[name] = {"hands": HandModel, "digits": Reader}[name](self.folders[name], self.threads)
        return self._models[name]

    def load(self):
        """Load everything and run it once, so that the first question pays nothing."""
        import numpy as np
        from PIL import Image
        blank = Image.new("RGB", (1280, 720))
        self.hands(blank)
        palm = np.array([600., 320., 680., 400.] + [640., 400., 640., 360., 640., 320.] + 4 * [640., 360.])  # upright, in the middle
        self._model("hands").landmarks(blank, (1., palm))  # an empty picture has no palm and no text, so the second models would stay cold
        if self.folders["digits"] is not None:
            digits = self._model("digits")
            digits(blank)
            digits.read(blank, (640., 360., 200., 50., 0.))

    def unload(self):
        self._models.clear()

    def hands(self, image):
        """The hands in the whole picture, one look."""
        return self._model("hands")(image, found=.3)

    def find(self, image, ms):
        """(people, sheets), empty when the detector does not answer."""
        try:
            return _timed(ms, "people", self.finder, image)
        except (OSError, ValueError, KeyError) as error:
            ms["no_detector:" + type(error).__name__] = 0.
            return [], []

    def pairs(self, image, regions, twice=True, stop=lambda: False):
        """Every hand with what its fingers say in the picture and in the mirror image. The same model on the mirror image is the second
        witness: fingers that it invented seldom survive it. `twice`: both look for palms, so a palm that one of them misses is still
        looked at. In all the parts of a picture that takes 60 % longer and finds hardly more."""
        from PIL import Image
        palms = self.palms(image, regions, stop)
        if twice:
            width, mirror = image.size[0], image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            palms += [(score, _turned(row, width)) for score, row in
                      self.palms(mirror, [(width - x1, y0, width - x0, y1) for x0, y0, x1, y1 in regions], stop)]
        return self.read_hands(image, palms, stop)

    def palms(self, image, regions, stop=lambda: False):
        return [palm for region in regions if not stop() for palm in self._model("hands").palms(image, HAND_FOUND, region)]

    def read_hands(self, image, palms, stop=lambda: False):
        """What pairs() returns, for palms that are known."""
        if not palms or stop():
            return []
        import numpy as np
        from PIL import Image
        from .hand_model import merged
        model, width = self._model("hands"), image.size[0]
        mirror, out = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT), []
        for score, row in merged(np.array([row for _, row in palms]), np.array([score for score, _ in palms]))[:8]:
            one, two = model.landmarks(image, (score, row)), model.landmarks(mirror, (score, _turned(row, width)))
            if two is not None:
                two = two._replace(points=tuple((width - x, y, z) for x, y, z in two.points), side={"Left": "Right", "Right": "Left"}[two.side])
            if one or two:
                out.append((one or two, how_many(one), how_many(two)))
        return out

    def _near(self, image, ms, stop):
        """(palms in the whole picture, people, sheets, what the hands of the nearest person say or None when that leaves anything open). Few looks:
        the whole picture while the detector looks for people on the GPU, then the surroundings of the nearest one."""
        with ThreadPoolExecutor(1) as beside:
            finding = beside.submit(self.find, image, ms)
            whole = _timed(ms, "whole", self.palms, image, [(0, 0, *image.size)], stop)
            people, sheets = _timed(ms, "people: wait", finding.result)
        if not people:
            return whole, people, sheets, None

        def look():
            palms = whole + self.palms(image, [around(people[0], share) for share in CLOSER], stop)
            pairs = self.read_hands(image, palms, stop)
            return pairs, judge_shown(pairs, people, sheets, image.size)
        pairs, reading = _timed(ms, "near", look)
        if reading.count is None:
            return whole, people, sheets, None
        mine = [hand for hand, one, two in pairs if one is not None and two is not None or hand.palm >= HAND_WEAK]
        mine, _ = shown(mine, people)
        # Both hands of this person count. One alone is only believed when it is so large that the other could not be overlooked beside it.
        least = LARGE if len(mine) == 2 else LARGE_ALONE
        sure = all(hand.palm >= HAND_CERTAIN and hand_size(hand) >= least for hand in mine)
        whose = owner(mine[0], people)
        alone = len(mine) == 2 or all(owner(hand, people) != whose for hand in distinct([hand for hand, *_ in pairs]) if hand not in mine)
        return whole, people, sheets, (reading, pairs) if sure and alone else None

    def _fingers(self, image, ms, stop):
        """(reading, hands, sheets). The nearest person comes first. When that leaves anything open, all the parts of the picture are searched, and
        only when the hands alone leave open what the people can settle, each person is looked at from nearer. Without the detector the search
        through the parts is all there is. Sheets are None when nobody looked for them."""
        whole, people, sheets, near = self._near(image, ms, stop) if self.finder is not None else (None, [], None, None)
        if near is not None:
            reading, pairs = near
            return reading, [hand for hand, *_ in pairs if hand.palm >= HAND_WEAK], sheets

        def look():
            all_, *parts = tiles(*image.size)
            palms = self.palms(image, [all_], stop) if whole is None else whole
            return self.read_hands(image, palms + self.palms(image, parts, stop), stop)
        pairs = _timed(ms, "hands", look)
        reading = judge_shown(pairs, [], [], image.size)
        if reading.reason in ASK_PEOPLE:
            if people:
                alone = [hand for hand, *_ in pairs]
                pairs = _timed(ms, "closer", self.pairs, image, [around(p, share) for p in people for share in CLOSER], True, stop)
                front = max((hand_size(h) for h in alone if h.palm >= HAND_CERTAIN and not hangs(h)), default=0)
                reading = judge_shown(pairs, people, sheets, image.size, front)
        return reading, [hand for hand, *_ in pairs if hand.palm >= HAND_WEAK], sheets

    def count_fingers(self, image, stop=lambda: False):
        ms = {}
        return _with_ms(self._fingers(image, ms, stop)[0], ms)

    def read_number(self, image, stop=lambda: False):
        """"Đây là số mấy?" may be about fingers or about a sheet."""
        ms = {}
        fingers, hands, sheets = self._fingers(image, ms, stop)
        if stop():
            return Reading(None, "cancelled", ms=ms)
        lines = _timed(ms, "digits", self._model("digits"), image)
        reading = judge_number(lines, fingers, hands, sheets or [])
        # The fingers may hold a sheet whose number could not be read, and writing may stand on a sheet that no hand is near.
        if sheets is None and self.finder is not None and (reading.of == "fingers" or lines and reading.count is None):
            reading = judge_number(lines, fingers, hands, self.find(image, ms)[1])
        return _with_ms(reading, ms)

    KINDS = {"fingers": "count_fingers", "number": "read_number"}

    def count(self, kind, frame, stop=lambda: False):
        if not _is_frame(frame):
            return Reading(None, "bad_frame")
        try:
            reading = getattr(self, self.KINDS[kind])(picture(frame), stop)
            return Reading(None, "cancelled", ms=reading.ms) if stop() else reading  # what a stop left unseen is no count
        except Exception as error:  # a broken model must end in evidence, not in a silent turn
            return Reading(None, "detector_error:%s" % type(error).__name__)

    def read(self, ledger, kind, grant, frame_id, frame, taken, *, budget_s=BUDGET_S):
        """One Evidence in the ledger, or None when the ledger refused it. Raises before any work without a right."""
        link = _ask(ledger, kind, grant, frame_id, taken, budget_s)
        reading = self.count(kind, frame, stop=lambda: not _live(ledger, link))
        evidence = _evidence(link, reading, taken)
        return evidence if ledger.post(evidence) else None


def _turned(row, width):
    """A palm in the mirror image."""
    row = row.copy()
    row[0], row[2] = width - row[2], width - row[0]
    row[4::2] = width - row[4::2]
    return row


def _timed(ms, stage, work, *args):
    start = time.perf_counter()
    result = work(*args)
    ms[stage] = 1000 * (time.perf_counter() - start)
    return result


def _with_ms(reading, ms):
    return Reading(reading.count, reading.reason, reading.score, reading.scale, ms, reading.of)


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
    unit, subject = UNITS[reading.of or link.source.split(":")[1]]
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
                                "score": reading.score, "scale": reading.scale, "ms": reading.ms, "of": reading.of}))
        except OSError:
            return  # the parent is gone


@dataclass
class _Sent:
    link: object
    taken: float
    deadline: float  # of this process's monotonic clock, a margin before the ledger's
    number: int  # its name for the worker. The next ledger gives the same names to its requests again
    cancelled: bool = False


class Worker:
    """Perception in a process of its own: started once and reused until it dies or hangs.

    A missed deadline ends the request and not the process: loading the models again would cost most when the computer is busy anyway. What the
    worker still says about it is thrown away. It hangs when it has work and says nothing for `hung_s`.
    No frame is sent twice. A lost request ends in one "failed" evidence, the next request gets a new process.
    `submit` and `collect` never block on the models, so an event loop can keep them; `read` is the two together.
    One worker serves one ledger and is owned by the same thread.
    """

    def __init__(self, command, *, env=None, margin_s=.05, start_limit_s=30.0, hung_s=HUNG_S):
        self.command, self.env = list(command), env
        self.margin_s, self.start_limit_s, self.hung_s = margin_s, start_limit_s, hung_s
        self.process, self.ready, self.starts = None, False, 0
        self._sock, self._buffer = None, bytearray()
        self._heard = 0.0  # when the worker said something last, started, or got work after a rest
        self._pending, self._accepted, self._sent = {}, [], 0  # pending: request -> _Sent
        self.last_ms = {}  # stage -> milliseconds of the last picture, for the log
        self._late = set()  # numbers of the requests that nobody waits for any more and that the worker has not answered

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
        self._sock, self._buffer, self.ready, self._heard = ours, bytearray(), False, time.monotonic()
        self.starts += 1

    @property
    def free(self):
        """The models are loaded and no late picture stands before the next one."""
        return self.ready and not self._late

    def warm(self, timeout_s):
        """Start and wait for the models to load, or for a late picture to end. True when the worker is free."""
        self.start()
        end = time.monotonic() + timeout_s
        while self.process and not self.free and not self._pending and time.monotonic() < end:
            self._drain(None, .02)  # nothing is pending, so there is nothing to post
            self._retire(None)
        return self.free

    def submit(self, ledger, kind, grant, frame_id, frame, taken, *, budget_s=BUDGET_S):
        """Send one frame. Returns the link; the evidence comes out of `collect`."""
        self._drain(ledger, 0)  # notice a worker that died since the last question
        self._expire(ledger)  # and one that hangs, so that this request gets a new process
        self._sent += 1
        asked = time.monotonic()
        link = _ask(ledger, kind, grant, frame_id, taken, budget_s)
        sent = _Sent(link, taken, asked + budget_s - min(self.margin_s, budget_s / 4), self._sent)
        if not _is_frame(frame):
            self._post(ledger, sent, Reading(None, "bad_frame"))
            return link
        try:
            self.start()
            if self.ready and not self._pending and not self._late:
                self._heard = asked
            self._pending[link.request] = sent
            packed = isinstance(frame, (bytes, bytearray))  # a JPEG has its size inside
            header = {"op": "run", "id": sent.number, "kind": kind, "shape": None if packed else list(frame.shape),
                      "left_s": sent.deadline - time.monotonic()}
            self._send(_pack(header, bytes(frame) if packed else frame.tobytes()), sent.deadline)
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
            self._send(_pack({"op": "cancel", "id": sent.number}), time.monotonic() + self.margin_s)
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
            if time.monotonic() < sent.deadline:
                continue
            self._drop(request)
            self._post(ledger, sent, Reading(None, "timeout" if self.ready else "not_ready"))
        self._retire(ledger)

    def _drop(self, request):
        """Nobody waits for it any more. The worker may still be at it."""
        self.cancel(request)
        self._late.add(self._pending.pop(request).number)

    def _retire(self, ledger):
        """The one rule for a process that has to go although it lives."""
        silent = time.monotonic() - self._heard
        if self.process and not self.ready and silent > self.start_limit_s:
            self._lose(ledger, "not_ready")
        elif self.process and (self._pending or self._late) and silent > self.hung_s:
            self._lose(ledger, "worker_retired")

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

    def forget(self):
        """The conversation is over, and its ledger with it. The process and its models stay for the next one."""
        for request in list(self._pending):
            self._drop(request)
        self._accepted.clear()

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
        self._heard = time.monotonic()
        if message["op"] == "ready":
            self.ready = True
            return
        self._late.discard(message["id"])
        self.last_ms = message.get("ms") or {}
        sent = next((sent for sent in self._pending.values() if sent.number == message["id"]), None)
        if sent is None:  # too late, or of an earlier conversation
            return
        del self._pending[sent.link.request]
        reason = message["reason"]
        if reason == "cancelled" and not sent.cancelled:
            reason = "timeout"  # the worker gave up because the time was over
        self._post(ledger, sent, Reading(message["count"], reason, message["score"], message["scale"], message["ms"], message.get("of")))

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
        self._late.clear()
        if self._sock:
            self._sock.close()
            self._sock = None
        if process:
            process.kill()  # no effect on one that already ended
            process.wait()  # reaped, no zombie stays behind


def command(models, words="", threads=2, python=sys.executable):
    """What `Worker` starts. It appends the descriptor of its socket. `models`: the folder that holds hands/ and digits/. `words`: the folder
    with the words of the YOLOE of the robot, empty when there is none."""
    root = str(Path(__file__).resolve().parents[2])
    code = "import sys; sys.path.insert(0, %r); from hb_voice.kb002.counting import main; main(sys.argv[1:])" % root
    return [str(python), "-c", code, str(models), str(words), str(threads)]


def main(argv):
    models, words, threads, fd = argv

    def load():
        import numpy as np
        from ..local_words import check
        from .people import Finder
        for folder in ("hands", "digits"):
            check(Path(models) / folder)
        counter = Counter(Path(models) / "hands", Path(models) / "digits", Finder(words=words) if words else None, int(threads))
        counter.load()

        def run(kind, shape, payload, stop):
            return counter.count(kind, np.frombuffer(payload, np.uint8).reshape(shape) if shape else payload, stop)

        return run

    with socket.socket(fileno=int(fd)) as sock:
        serve(sock, load)
