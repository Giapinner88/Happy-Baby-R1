"""Local evidence for the rolling approach, around an unchanged FeatureTarget.

FeatureTarget still latches on a loss. This wrapper only adds what the planner needs on top of it: the first loss
reason (a latch carries none), frame-order diagnostics, and one bounded local template matcher used twice. After a
loss it is a probe (positive evidence that the same object is still where it was, which never renews tracking), and
while the robot stands still it is the first step of a reseed. No cloud call: a reseed that fails leaves the latch in
place and the round ends through the existing recovery.
"""
import math

SCALES = (.9, 1., 1.1, 1.2, 1.3)
ROI_EXPAND = .5        # of the box size, on each side
MIN_SCORE, RESEED_SCORE = .65, .75
MIN_SEED, MIN_STD, MIN_MARGIN = .30, 2., .10
RESEED_FRAMES = 2      # tracked frames by the new tracker before it replaces the latched one
MIN_SIDE_PX = 8


def iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def judge(match, reseed=False):
    """(ok, ambiguous) for one match. All four must hold: score, seed score, texture, a distinct runner-up 0.10 behind."""
    if not match:
        return False, False
    second = match['second']
    margin = match['score'] - (-1. if second is None else second)
    ambiguous = margin < MIN_MARGIN - 1e-9   # 0.90 - 0.80 is 0.0999999999999999 in floating point
    ok = (match['score'] >= (RESEED_SCORE if reseed else MIN_SCORE) and match['seed_score'] is not None
          and match['seed_score'] >= MIN_SEED and match['std'] >= MIN_STD and not ambiguous)
    return ok, ambiguous


def match_template(gray, template, box, seed):
    """Best normalised correlation of `template` near `box` at five scales, with the best distinct runner-up and the
    correlation of the matched patch with the original seed. None when nothing fits."""
    import cv2
    import numpy as np
    height, width = gray.shape[:2]
    x0, y0, x1, y1 = box
    rx0, ry0 = max(0, int(x0 - ROI_EXPAND * (x1 - x0))), max(0, int(y0 - ROI_EXPAND * (y1 - y0)))
    rx1, ry1 = min(width, int(math.ceil(x1 + ROI_EXPAND * (x1 - x0)))), min(height, int(math.ceil(y1 + ROI_EXPAND * (y1 - y0))))
    roi = gray[ry0:ry1, rx0:rx1]
    found = []
    for scale in SCALES:
        tw, th = int(round(template.shape[1] * scale)), int(round(template.shape[0] * scale))
        if min(tw, th) < MIN_SIDE_PX or tw > roi.shape[1] or th > roi.shape[0]:
            continue
        shape = cv2.resize(template, (tw, th), interpolation=cv2.INTER_LINEAR if scale >= 1 else cv2.INTER_AREA)
        if shape.std() < MIN_STD:
            continue
        result = np.nan_to_num(cv2.matchTemplate(roi, shape, cv2.TM_CCOEFF_NORMED), nan=-1., posinf=-1., neginf=-1.)
        for _ in range(2):  # the peak, then the best peak away from it
            _, score, _, (lx, ly) = cv2.minMaxLoc(result)
            found.append((float(score), (rx0 + lx, ry0 + ly, rx0 + lx + tw, ry0 + ly + th)))
            result[max(0, ly - th // 2):ly + th // 2 + 1, max(0, lx - tw // 2):lx + tw // 2 + 1] = -1.
    if not found:
        return None
    found.sort(key=lambda item: -item[0])
    score, box = found[0]
    runner = next((item[0] for item in found[1:] if iou(box, item[1]) <= .5), None)
    patch = gray[box[1]:box[3], box[0]:box[2]]
    seed_score = float(cv2.matchTemplate(cv2.resize(patch, (seed.shape[1], seed.shape[0])), seed, cv2.TM_CCOEFF_NORMED)[0, 0])
    return {'score': score, 'box': box, 'second': runner, 'seed_score': seed_score if math.isfinite(seed_score) else None,
            'std': float(patch.std())}


class RollingTracker:
    """observe() has FeatureTarget's signature and result; non-tracked results gain first_loss_reason, order_valid, gap_s
    and an `evidence` record {'ok', 'capture_s', 'target_id', 'score', 'seed_score', 'second', 'ambiguous'}."""

    def __init__(self, config, reference, box, allow_reseed=None, make=None):
        if make is None:
            from ai_modules.vision.feature_target import FeatureTarget as make
        self.config, self.make, self.allow_reseed = dict(config), make, allow_reseed
        self.tracker = make(config, reference, box)
        x0, y0, x1, y1 = map(int, box)
        self.seed = self.gray(reference)[y0:y1, x0:x1].copy()
        self.verified = None                # (gray crop, box) of the last tracked frame
        self.first_loss = self.last_stamp = self.candidate = None
        self.confirmed = 0

    @staticmethod
    def gray(image):
        import cv2
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    def observe(self, image, stamp, now, quality_ok=True):
        order_valid = self.last_stamp is None or (math.isfinite(stamp) and stamp > self.last_stamp)
        gap = None if self.last_stamp is None else stamp - self.last_stamp
        if order_valid and math.isfinite(stamp):
            self.last_stamp = stamp
        track, mask = self.tracker.observe(image, stamp, now, quality_ok)
        if track['status'] == 'tracked':
            self.first_loss, self.candidate, self.confirmed = None, None, 0
            self.verify(image, track)
            return track, mask
        reason = track.get('reason')
        if reason and self.first_loss is None:
            self.first_loss = reason
        track = dict(track, first_loss_reason=self.first_loss, order_valid=order_valid, gap_s=gap)
        if self.verified is None or not (order_valid and math.isfinite(stamp)):
            return track, None
        found = match_template(self.gray(image), self.verified[0], self.verified[1], self.seed)
        ok, ambiguous = judge(found)
        track['evidence'] = {'ok': ok, 'capture_s': stamp, 'target_id': self.config['target_id'], 'ambiguous': ambiguous,
                             'score': None if not found else found['score'], 'seed_score': None if not found else found['seed_score'],
                             'second': None if not found else found['second']}
        if track['status'] != 'recovering':
            return self._reseed(track, found, image, stamp, now, quality_ok)
        return track, None

    def verify(self, image, track):
        """The last verified appearance, taken while the tracker says 'tracked': a crop of this frame, nothing mutable."""
        x0, y0, x1, y1 = track['bbox_xyxy_pixels']
        self.verified = (self.gray(image)[y0:y1, x0:x1].copy(), (x0, y0, x1, y1))

    def _reseed(self, track, found, image, stamp, now, quality_ok):
        """Latched: while the robot stands still, a match of at least 0.75 starts a new tracker, which must track two
        more frames before it replaces the latched one. The probe itself never renews tracking."""
        if self.candidate is not None:
            result, mask = self.candidate.observe(image, stamp, now, quality_ok)
            if result['status'] != 'tracked':
                self.candidate, self.confirmed = None, 0
                return track, None
            self.confirmed += 1
            if self.confirmed < RESEED_FRAMES:
                return track, None
            self.tracker, self.candidate, self.confirmed, self.first_loss = self.candidate, None, 0, None
            self.verify(image, result)
            return dict(result, reseeded=True), mask
        if self.allow_reseed is not None and self.allow_reseed() and judge(found, reseed=True)[0]:
            try:
                self.candidate, self.confirmed = self.make(self.config, image, found['box']), 0
            except ValueError:
                self.candidate = None   # nothing to track at that place
        return track, None
