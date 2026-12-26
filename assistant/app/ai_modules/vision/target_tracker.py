"""The one place that says where the object of a walk is: YOLO says which thing it is, the points on it carry it between two answers.

Points alone compare every picture with an older one, and coming closer the same object looks different: 16 of the 41 walks up to 2026-12-26
stopped for that, while YOLO, which looks at the same pictures for the obstacle stop, still had a box on the object. Here every answer of
YOLO that fits gives the points a new start, so they never have to bridge more than the pictures that YOLO missed.

Things of the same name beside it are remembered too: when YOLO misses the object and has a box for its neighbour, nothing is taken.

A box fits by its place and size. Its word only has to be one that YOLO used for this object before: an extinguisher is also called
a bottle, a carton a stool. An object that YOLO has no box for is followed by its points alone, with the rules of RollingTracker.
"""
import collections
import json
import math
import time

from ai_modules.vision.rolling_tracker import RollingTracker, iou

HISTORY = 6             # pictures kept: an answer of YOLO comes 0.1 to 0.2 s after its picture
WAIT_S = .16            # for the answer to this very picture, only when the points have lost the object (robot: 0.09 s, 0.14 s in the worst tenth)
HOLD_S = .6             # neither a box nor points for this long: lost. The walk stops, and goes on if the object is seen again while it stands
SHIFT_PX, SHIFT_PART = 60., .35   # how far the middle may be from the last place: the camera sways up to 59 px between two pictures
SHIFT_MOST_PX = 120.    # after a longer gap
SIZE_STEP = 1.6         # and how many times as large or small
CLEAR = 1.5             # a second box that fits must be this many times as far away, or nobody knows which one it is
LAYOUT_PX = 25.         # object and neighbour moved alike, up to this: the same two things after a sway of the camera
SAME_THING = .5         # overlap of a box with the place of the points
INSIDE, PART = .8, .5   # or it lies in that place, stands on the same foot and is at least half as wide and high: the first box had wall in it
FOOT = .15
WORD_SHARE = .1         # a word counts for the object from this share of its most frequent word


class Answers:
    """What YOLO saw, from the slot that the obstacle watch fills. One picture may never be answered: the watch takes only the newest."""

    def __init__(self, slot):
        self.slot, self.last = slot, 0

    def read(self, timeout=0.):
        value = self.slot.read(self.last, timeout)
        if value is None:
            return None
        self.last, data = value
        return json.loads(data)


def report(stamp, found):
    """One answer for the slot: `found` is [(score, pixel box, word)] of the detector."""
    return json.dumps({"stamp": stamp, "boxes": [[round(float(score), 3), [round(float(v), 1) for v in box], word] for score, box, word in found]}).encode()


def things(boxes):
    """[(box, {word: score})]: YOLO gives one thing several words, each with nearly the same box."""
    out = []
    for score, box, word in sorted(boxes, key=lambda item: -item[0]):
        same = next((t for t in out if iou(t[0], box) > .8), None)
        if same is None:
            out.append((tuple(box), {word: score}))
        else:
            same[1].setdefault(word, score)
    return out


def covers(place, box):
    """Whether `box` is the thing in `place`, both in the same picture."""
    if iou(place, box) >= SAME_THING:
        return True
    width, height = place[2] - place[0], place[3] - place[1]
    inner = max(0., min(place[2], box[2]) - max(place[0], box[0])) * max(0., min(place[3], box[3]) - max(place[1], box[1]))
    return (inner >= INSIDE * (box[2] - box[0]) * (box[3] - box[1]) and abs(place[3] - box[3]) <= FOOT * height
            and box[2] - box[0] >= PART * width and box[3] - box[1] >= PART * height)


def distance(place, box):
    """How far `box` is from `place`, by its foot and its size, in pixels."""
    side = [math.sqrt(max(1., (b[2] - b[0]) * (b[3] - b[1]))) for b in (place, box)]
    return (math.hypot((place[0] + place[2] - box[0] - box[2]) / 2, place[3] - box[3]) + abs(side[1] - side[0])), max(side) / min(side)


class TargetTracker:
    """observe() has the signature and the result of RollingTracker. `source`: points or yolo, where the box of this picture is from."""

    def __init__(self, config, reference, box, allow_reseed=None, answers=None, make=None, clock=time.monotonic, touch=None):
        self.points = RollingTracker(config, reference, box, allow_reseed, make)
        self.config, self.answers, self.clock, self.touch = dict(config), answers, clock, touch
        self.pictures = collections.deque(maxlen=HISTORY)   # [stamp, image, box or None]
        self.words, self.neighbours = {}, []   # neighbours: the last boxes of other things with a word of the object
        self.place, self.place_s = tuple(map(float, box)), None   # the last box, and when
        self.confirmed_s = None

    def known(self):
        """The words of this object. Empty: YOLO has not had a box for it yet."""
        most = max(self.words.values(), default=0.)
        return {word for word, votes in self.words.items() if votes >= WORD_SHARE * most}

    def pick(self, answer, place, sure, gap_s=0.):
        """The box of the object in this answer, or None. `sure`: `place` is where the points have it in this very picture."""
        seen = things(answer["boxes"])
        if sure:
            # The points hold it. A box beside it is another thing, also when it has the same name: a second chair.
            return max((t for t in seen if covers(place, t[0])), key=lambda t: iou(place, t[0]), default=None)
        words = self.known()
        reach = min(SHIFT_MOST_PX, SHIFT_PX * max(1., gap_s * 6)) + SHIFT_PART * math.sqrt((place[2] - place[0]) * (place[3] - place[1]))
        near = []
        for thing in seen:
            away, ratio = distance(place, thing[0])
            if words & set(thing[1]) and away <= reach and ratio <= SIZE_STEP and self.not_a_neighbour(thing[0], place, away, seen, words):
                near.append((away, thing))
        near.sort(key=lambda item: item[0])
        if not near or len(near) > 1 and near[1][0] < max(CLEAR * near[0][0], near[0][0] + 20.):
            return None
        return near[0][1]

    def not_a_neighbour(self, box, place, away, seen, words=None):
        """`box` is clearly nearer to the object than to every thing beside it, or a same-kind thing beside it moved the same way."""
        if all(CLEAR * away <= distance(n, box)[0] for n in self.neighbours):
            return True
        dx, dy = (box[0] + box[2] - place[0] - place[2]) / 2, box[3] - place[3]
        moved = [(n[0] + dx, n[1] + dy, n[2] + dx, n[3] + dy) for n in self.neighbours]
        same = [t[0] for t in seen if t[0] != box and (not words or (words & set(t[1])))]
        # A matched companion must sit at the shifted neighbour position AND not simply be another old neighbour sitting unmoved.
        return any(
            (d := distance(m, b)[0]) <= LAYOUT_PX and all(d + 10. < distance(old_n, b)[0] for old_n in self.neighbours)
            for m in moved for b in same
        )

    def look_around(self, answer, thing):
        """Where the things beside the object are now. `thing`: the object in this answer, or None."""
        words = self.known()
        same = [t[0] for t in things(answer["boxes"]) if words & set(t[1])]
        if thing is not None:
            self.neighbours = [b for b in same if iou(b, thing[0]) <= SAME_THING and not covers(thing[0], b)]
            return
        for i, old in enumerate(self.neighbours):
            near = min(same, key=lambda b: distance(old, b)[0], default=None)
            if near is not None and distance(old, near)[0] <= SHIFT_PX:
                self.neighbours[i] = near

    def learn(self, thing):
        for word, score in thing[1].items():
            self.words[word] = self.words.get(word, 0.) + score

    def restart(self, image, box):
        """New points on the object as YOLO sees it. False: too little to hold on to."""
        height, width = image.shape[:2]
        x0, y0, x1, y1 = max(0, round(box[0])), max(0, round(box[1])), min(width, round(box[2])), min(height, round(box[3]))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        try:
            return self.points.make(self.config, image, (x0, y0, x1, y1))
        except ValueError:
            return None

    def _confirm(self, answer):
        """An answer to one of the last pictures: the points start again there and follow the pictures since. (result, mask) for the newest, or None."""
        at = next((i for i, p in enumerate(self.pictures) if p[0] == answer["stamp"]), None)
        if at is None:
            return None
        stamp, image, box = self.pictures[at]
        # If optical flow failed right on the very first picture after seed.jpg, still allow YOLO to seed words
        # when a box tightly covers the initial seed box.
        seed_boot = box is None and not self.words and self.place_s is None and at == 0
        place = box or self.place
        thing = self.pick(answer, place, box is not None or seed_boot, 0. if self.place_s is None else abs(stamp - self.place_s))
        if thing is not None and (box is not None or seed_boot):
            self.learn(thing)   # only from a picture in which the points hold the object or frame 1 tightly matches seed
        self.look_around(answer, thing)
        if thing is None:
            return None
        self.confirmed_s = stamp
        self.pictures[at][2] = thing[0]
        tracker = self.restart(image, thing[0])
        later = list(self.pictures)[at + 1:]
        if not later:   # the newest picture itself
            self._take(tracker, image, thing[0], stamp)
            return self._from_box(thing[0], image.shape[:2]), self._mask(thing[0], image.shape[:2])
        if tracker is None:
            return None
        result = mask = None
        for picture in later:
            result, mask = tracker.observe(picture[1], picture[0], picture[0])
            if result["status"] != "tracked":
                return None
            picture[2] = tuple(map(float, result["bbox_xyxy_pixels"]))
        self._take(tracker, later[-1][1], later[-1][2], later[-1][0])
        return dict(result, source="points"), mask

    def _take(self, tracker, image, box, stamp):
        self.place, self.place_s = tuple(box), stamp
        if tracker is not None:
            self.points.adopt(tracker, image, box)

    def _from_box(self, box, shape):
        height, width = shape
        shown = [max(0, round(box[0])), max(0, round(box[1])), min(width, round(box[2])), min(height, round(box[3]))]
        return {"status": "tracked", "target_id": self.config["target_id"], "bbox_xyxy_pixels": shown, "visible_fraction": None,
                "mask_kind": "bbox_interior_proxy_not_segmentation", "identity_basis": "yolo_box_at_the_expected_place",
                "navigation_ready": False, "source": "yolo"}

    def _mask(self, box, shape):
        import numpy as np
        inset = self.config["depth_inset_fraction"]
        dx, dy = inset * (box[2] - box[0]), inset * (box[3] - box[1])
        mask = np.zeros(shape, bool)
        mask[max(0, int(box[1] + dy)):max(0, int(box[3] - dy)), max(0, int(box[0] + dx)):max(0, int(box[2] - dx))] = True
        return mask

    def observe(self, image, stamp, now, quality_ok=True):
        track, mask = self.points.observe(image, stamp, now, quality_ok)
        if self.answers is None or track.get("order_valid") is False or track.get("reason") in ("stale_or_future", "input_quality"):
            return track, mask
        held = track["status"] == "tracked"
        box = tuple(map(float, track["bbox_xyxy_pixels"])) if held else None
        self.pictures.append([stamp, image, box])
        if held:
            self.place, self.place_s = box, stamp
        answer = self.answers.read()
        found = self._confirm(answer) if answer else None
        if not held and found is None and (self.words or (self.place_s is None and len(self.pictures) == 1)):   # this picture is worth waiting for
            end = self.clock() + WAIT_S
            while found is None and (left := end - self.clock()) > 0:
                if self.touch is not None:
                    self.touch()
                answer = self.answers.read(left)
                if answer is None:
                    break
                found = self._confirm(answer)
                if answer["stamp"] >= stamp:
                    break
        extra = {"yolo_words": sorted(self.known()), "yolo_age_s": None if self.confirmed_s is None else stamp - self.confirmed_s}
        if found is not None:
            return dict(found[0], **extra), found[1]
        if held or not self.words:
            return dict(track, **extra), mask
        # Known to YOLO, and neither has it in this picture. Never latched: the next answer that fits brings it back.
        waited = math.inf if self.place_s is None else stamp - self.place_s
        return dict(track, status="recovering" if waited <= HOLD_S else "lost", reason="not_seen", first_loss_reason="not_seen",
                    points_reason=track.get("first_loss_reason") or track.get("reason"), **extra), None
