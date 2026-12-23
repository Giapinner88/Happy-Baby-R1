"""Find an object chosen in one standing picture again in the next one, without a model."""
import hashlib
import math
from pathlib import Path

MAX_AGE_S = 30.       # the GPU worker may take 20 s to start; the robot stands still meanwhile, the object may not
WINDOW = .08          # of the image width, each way: about 9 deg, more than a standing robot turns or tilts
CONTEXT = .15         # of the box size, taken around it
MIN_SCORE = .7
MIN_MARGIN = .05      # a second place in the window that fits this nearly as well means it is not known which one it is


def match_seed(target, image_bgr, now_s):
    """target: {'image','image_sha256','bbox' (0..1),'captured_at_s'} of the last look of the search.

    Returns {'decision': 'selected' or 'not_found', 'xyxy', 'score', 'second', 'shift_px', 'reason'}.
    """
    import cv2
    import numpy as np

    def lost(reason, **extra):
        return dict({'decision': 'not_found', 'method': 'search_look_match', 'reason': reason, 'xyxy': None}, **extra)
    age = now_s - target['captured_at_s']
    if not 0 <= age <= MAX_AGE_S:
        return lost('look_too_old', age_s=age)
    data = Path(target['image']).read_bytes()
    if hashlib.sha256(data).hexdigest() != target['image_sha256']:
        raise ValueError('the look of the search is not the picture it was chosen in')
    old = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    new = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    if old is None or old.shape != new.shape:
        return lost('picture_size_differs')
    height, width = old.shape
    x0, y0, x1, y1 = (value * size for value, size in zip(target['bbox'], (width, height) * 2))
    pad_x, pad_y = CONTEXT * (x1 - x0), CONTEXT * (y1 - y0)
    left, top = max(0, int(x0 - pad_x)), max(0, int(y0 - pad_y))
    right, bottom = min(width, math.ceil(x1 + pad_x)), min(height, math.ceil(y1 + pad_y))
    patch, reach = old[top:bottom, left:right], int(WINDOW * width)
    if min(patch.shape) < 8 or patch.std() < 4:
        return lost('object_has_no_texture')
    from_x, from_y = max(0, left - reach), max(0, top - reach)
    scores = cv2.matchTemplate(new[from_y:min(height, bottom + reach), from_x:min(width, right + reach)], patch, cv2.TM_CCOEFF_NORMED)
    scores = np.where(np.isfinite(scores), scores, -1.)
    _, best, _, (px, py) = cv2.minMaxLoc(scores)
    others = scores.copy()   # the same peak reaches about half a box around itself
    half_w, half_h = max(4, (right - left) // 2), max(4, (bottom - top) // 2)
    others[max(0, py - half_h):py + half_h + 1, max(0, px - half_w):px + half_w + 1] = -1.
    second = float(others.max())
    dx, dy = from_x + px - left, from_y + py - top
    seen = {'score': float(best), 'second': second, 'shift_px': [dx, dy], 'age_s': age}
    if best < MIN_SCORE:
        return lost('object_not_there_any_more', **seen)
    if second > best - MIN_MARGIN:
        return lost('two_places_fit', **seen)
    box = [max(0., x0 + dx), max(0., y0 + dy), min(float(width), x1 + dx), min(float(height), y1 + dy)]
    return dict(seen, decision='selected', method='search_look_match', reason=None, xyxy=box)
