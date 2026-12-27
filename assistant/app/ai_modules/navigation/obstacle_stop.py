"""Something stands right in front while the robot walks to an object: stop about 20 to 30 cm before it.

Two parts. `watch` runs in a process of its own: it takes the newest camera picture of the walk, asks the YOLO process that is
already there (never the CPU, which is ten times slower) and gives the floor position of everything it knows. `Corridor` is pure: it
remembers these positions, carries them on with the commanded motion and says whether the way of the next step is blocked.

It only ever stops. It starts no motion, steers around nothing and replaces neither the stick nor the emergency stop. The depth model plays
no part in it. Without the YOLO process, a picture or a pose nobody looks at the way (`unseen`): then no forward leg begins, and one that
runs stops. The watch tries again by itself, so that a restart of the YOLO process costs one stop and not the walk.

What it cannot see: a thing that YOLO has no word for or does not recognise (dark things on the dark floor), glass, cables and anything
flat, the edge of a step, and a low thing that is already nearer than 0.6 m when the walk begins: the camera sees the floor only from there.
"""
import collections
import json
import math
import sys
import time

from ai_modules.navigation.rolling_approach import STANDOFF_M  # where the walk to the target ends

# Metres from the middle of the pelvis. The camera sees the floor ahead from 0.60 m on.
FRONT_M = .12           # to the front of the body and the feet, standing (MuJoCo model; 0.18 in the middle of a step)
CAREFUL_M, CAREFUL_SIDE_M = 1.1, .55   # furniture nearer than this ahead and beside the middle of the way: at most 0.20 m/s
GAP_M = .20             # what has to be left at standstill
HALF_WIDTH_M = .32      # half of the way that must be free: 0.26 with the arms, and 0.06 of margin
STANDING_M = .62        # standing: nothing in the way may be nearer than this, or the walk does not begin
KEEP_M = .30            # a thing that the walk would never come nearer to than this is not in the way
FURNITURE_KEEP_M = .45  # and the desk of the target: hands and forearms hang .1 m before the body at its height, and a walk ends up to .1 m too far
CARRIES_M, BESIDE_M = 1.6, .6   # furniture whose near edge is up to this far before the target carries a high target, or is, holds or hides a low one
RAISED_M = -.38         # a target higher than this in the pelvis frame (0.35 m above the floor) does not stand on the floor
BEFORE_M = .4           # of two pieces of furniture the one this much nearer does not carry the target
CONFIRM = 2             # pictures in a row
MISSES = 4              # pictures in a row without a thing that should be seen: it was taken away
MATCH_M = .35
CAMERA_M, LOW_M = 1.2, .5   # height of the camera; the arms of a gesture stay higher than this
BLIND_M = .70           # nearer than this the foot of a thing may be below the picture
MAX_RANGE_M = 2.5
PICTURE_AGE_S = .8      # an older picture says nothing new
SLOW_S, UNSEEN_S = 1., 2.   # without a new picture for the first long at most 0.20 m/s, for the second nobody looks at the way and the walk stops.
#                         From 0.40 m/s that is 0.98 m until it stands, also with 30 % more way than commanded; the last picture showed 2.5 m
RETRY_S = .5            # after an error of the watch
MIN_SCORE = .25        # on the pictures of 2026-12-24 nothing was wrongly in the way down to 0.25, once the two floor rules below are applied
MAYBE_CUT = .4          # furniture without its foot in the picture, whatever stands on it and wherever the target is
# Temporarily skip cut-off SURFACES (9151ef1 behavior): bare dark floor + bright doorway gets misclassified as a cut-off
# "desk"/"podium" and blocks clear approaches. Flip back to False once floor/depth separation is verified.
IGNORE_CUT_SURFACES = True
# The bare floor is called one of these, up to 0.86, and its box goes from one side of the picture to the other. In 611 pictures of four rooms
# and 150 of the walks no real one did: a desk of 1.4 m fills 0.55 of the width from 0.4 m away. One of more than 2.5 m would.
# On the robot (2026-12-24) the floor went from 0.039 to 0.977 of the width; the nearest real furniture in the pictures from 0.063 to 0.980.
# A desk 0.1 m before the body reaches from 0.058 to 1. So the left side alone says floor up to 0.02, and up to 0.045 only a score that the
# floor had on the robot does.
FLOOR_NAMES, FLOOR_FROM, FLOOR_MAYBE_FROM, FLOOR_TO, FLOOR_MAYBE_TO, FLOOR_SCORE = ('desk', 'bed', 'dining table', 'podium', 'bench'), .02, .045, .975, .96, .75
FLOOR_MAYBE_TO_SCORE = .50
# Furniture at an angle: the lowest point of its box is one corner, and the part that is really in the way can be 1 m farther. Only for
# such a thing the strip of the picture that shows the way is looked at once more, and the thing becomes a part beside and a part in the way.
STRIP_M = .40           # half of that strip: the way and a little more
STRIP_FROM_M = 1.7      # farther away it does not matter yet
STRIP_SCORE, STRIP_OVERLAP = .25, .3
# A straight walk begins where the robot stands, and nothing was seen of the way before. The narrow end of a cabinet right at the feet was a
# "bench" with 0.27 in the whole picture and 0.72 to 0.82 in its middle half. There the bare floor fills the width, so it does not count.
# No such thing in 52 pictures of free floor, nor one more than the whole picture gave in 49 pictures of the robot (2026-12-24).
MIDDLE, MIDDLE_EDGE, MIDDLE_SCORE, MIDDLE_LOOKS = (.25, .75), .02, .5, 3
# The foot of furniture stands behind its front, and its box ends below the middle: in 74 drawn pictures of a desk, a sofa and a cabinet the
# place was read 0.1 to 0.25 m too far along the ray, its sides too. Taken off for furniture and whatever else is this wide.
WIDE_M, WIDE_SHORT_M = .6, .15
KEPT_M = 1.2            # nearer than this such a thing does not go away because a picture no longer shows it: most of it is outside the picture
WIDEST_CUT_M = 1.5      # wider than this without a foot in the picture is the floor itself

# Furniture is never asked to be taken away. The same desk was also called a podium or a bench.
SURFACES = {'podium', 'bench', 'desk', 'dining table', 'couch', 'bed', 'cabinet', 'wardrobe', 'bookcase', 'bookshelf', 'shelf', 'drawer', 'refrigerator', 'washing machine'}
# Not in the way: on a wall or the ceiling, flat on the floor, or a hole one walks through.
NOT_IN_THE_WAY = {
    'mirror', 'window', 'curtain', 'door', 'door handle', 'whiteboard', 'painting', 'photo', 'picture frame', 'certificate', 'clock', 'sign', 'banner', 'flag',
    'projector screen', 'projector', 'air conditioner', 'ceiling fan', 'light switch', 'wall socket', 'power outlet', 'traffic light', 'tv', 'lamp',
    'airplane', 'kite', 'balloon', 'rug', 'sheet of paper', 'newspaper', 'electric cable', 'charging cable', 'extension cord', 'robot'}


def stop_travel_m(speed):
    """How far the robot still goes after both speeds are set to zero at once: 0.09 m from 0.2 and 0.3 m/s, 0.14 m from 0.4 m/s (15 stops in
    MuJoCo, also with friction 0.6 and 15 ms of motor delay)."""
    return .09 * min(1., speed / .2) + .24 * max(0., speed - .2)


def trigger_m(speed):
    """The distance from the pelvis at which the stop has to begin.

    The real robot went 30 % farther than commanded and followed slowly in the one walk that was logged (2026-12-24). Played with that
    motion this leaves 0.03 to 0.15 m at standstill, and 0.30 to 0.40 m in MuJoCo; a later stop would touch the thing on such a robot. So
    0.15 s of way is added to what MuJoCo shows, 0.05 s for the command to arrive, and 3 cm for the error of the range. To be set again
    after the first stops that are measured on the robot."""
    return FRONT_M + GAP_M + stop_travel_m(speed) + (.15 + .05) * speed + .03


def left_bezel(image):
    """Right edge (px) of a dark-corner + bright-rim camera housing occlusion at the bottom-left, or 0 when unobstructed."""
    if image is None or image.ndim < 2 or image.size == 0:
        return 0
    height, width = image.shape[:2]
    gray = image.mean(axis=2) if image.ndim == 3 else image
    dark_w, max_x, rim_limit = max(8, int(.03 * width)), int(.25 * width), int(.22 * width)
    xs = []
    for y in range(int(.82 * height), height - 4, max(2, height // 90)):
        row = gray[y, :max_x]
        if row[:dark_w].mean() >= 28:
            continue
        hi = (row[:rim_limit] > 55).nonzero()[0]
        if not len(hi):
            continue
        rim_end = int(hi[-1])
        after = (row[rim_end:] < 50).nonzero()[0]
        if len(after):
            xs.append(rim_end + int(after[0]))
    if len(xs) < 4:
        return 0
    xs.sort()
    return xs[min(len(xs) - 1, int(.9 * len(xs)))]


def bare_floor(score, box, word, size, left_edge=0):
    """The empty floor that YOLO calls furniture, see FLOOR_NAMES. `left_edge`: pixels occluded by the camera rim on the left.
    Also for what a thing may stand on (object_range)."""
    width, height = size
    from_x = left_edge + (FLOOR_FROM if score >= FLOOR_SCORE else FLOOR_MAYBE_FROM) * width
    to_x = (FLOOR_TO if score >= FLOOR_MAYBE_TO_SCORE else FLOOR_MAYBE_TO) * width
    return word in FLOOR_NAMES and box[3] >= height - 4 and box[2] >= to_x and box[0] <= from_x


def _overlap(a, b):
    both = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
    areas = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
    return both / max(areas - both, 1e-9)


def _column(floor, y, left, width):
    """The picture column where the floor point in row y is `left` metres to the left, by halving: columns to the right are farther right."""
    low, high = 0., width - 1.
    for _ in range(12):
        middle = (low + high) / 2
        point = floor(middle, y)
        if point is None:
            return None
        low, high = (middle, high) if point[1] > left else (low, middle)
    return low


def _in_the_strip(thing, box, y, size, floor, again):
    """The parts of a piece of furniture beside and in the way: [thing, ...]. One thing marked `unsure` when the second look did not show it."""
    left, right = _column(floor, y, STRIP_M, size[0]), _column(floor, y, -STRIP_M, size[0])
    if left is None or right is None or right - left < 60:
        return [dict(thing, unsure=True)]
    clip = max(box[0], left), box[1], min(box[2], right), box[3]
    distances = []
    for score, part, word in again(int(left), int(right)):
        if score >= STRIP_SCORE and word not in NOT_IN_THE_WAY and part[3] < size[1] - 4 and _overlap(part, clip) >= STRIP_OVERLAP:
            point = floor((part[0] + part[2]) / 2, part[3])
            distances += [point[0]] if point else []
    if not distances:
        return [dict(thing, unsure=True)]
    inside = max(min(distances) - WIDE_SHORT_M, .1)
    if inside <= thing['near'] + .05:
        return [thing]
    parts = [dict(thing, near=round(inside, 3), right=max(thing['right'], -STRIP_M), left=min(thing['left'], STRIP_M))]
    if thing['left'] > STRIP_M:
        parts.append(dict(thing, right=STRIP_M, beside=True))
    if thing['right'] < -STRIP_M:
        parts.append(dict(thing, left=-STRIP_M, beside=True))
    return parts


def _at_the_feet(size, floor, again):
    """Furniture without its foot in the middle of the picture, seen on its own there: [thing] or []."""
    (width, height), (x0, x1) = size, (int(part * size[0]) for part in MIDDLE)
    edge = MIDDLE_EDGE * width
    for score, box, word in again(x0, x1):
        if score < MIDDLE_SCORE or word not in SURFACES or box[3] < height - 4 or box[0] <= x0 + edge and box[2] >= x1 - edge:
            continue
        points = [floor(min(max(x, 1.), width - 2.), height - 2.) for x in (box[0], (box[0] + box[2]) / 2, box[2])]
        if None not in points and 0. < points[1][0] <= MAX_RANGE_M:
            return [{'word': word, 'score': round(float(score), 3), 'near': round(points[1][0], 3), 'right': round(min(p[1] for p in points), 3),
                     'left': round(max(p[1] for p in points), 3), 'cut': True, 'table': True, 'wide': True}]
    return []


def things_on_floor(found, size, floor, again=None, middle=False, left_edge=0):
    """What `found` [(score, pixel box, word)] says about the floor: near edge and sides in metres in the pelvis frame.

    `floor`(x, y) is the floor point (ahead, left) under a pixel, or None. `cut`: the foot of the thing is below the picture, so it is at
    most that far away. `table`: furniture without a foot, which counts only when it carries the target (see Corridor).
    `again`(x0, x1) finds the things in these columns of the picture alone, see STRIP_M. `middle`: look at the middle too, see MIDDLE.
    `left_edge`: occluded pixels on the left edge of the camera frame (see left_bezel)."""
    width, height = size
    found = [f for f in found if f[0] >= MIN_SCORE and f[2] not in NOT_IN_THE_WAY and not bare_floor(*f, size, left_edge=left_edge)]
    tables = [box for score, box, word in found if word in SURFACES and score >= .8]
    kept = []
    for score, box, word in sorted(found, key=lambda f: (f[2] != 'person', -f[0])):
        if any(_overlap(box, other) > .5 for _, other, _ in kept):
            continue   # a second word for the same thing
        x0, y0, x1, y1 = box
        if word not in SURFACES and word != 'person' and any(t[0] < (x0 + x1) / 2 < t[2] and y1 < t[3] - .15 * (t[3] - t[1]) for t in tables):
            continue   # it lies on a table
        kept.append((score, box, word))
    things = []
    for score, (x0, y0, x1, y1), word in kept:
        cut = y1 >= height - 4
        table = cut and word in SURFACES
        if table and (IGNORE_CUT_SURFACES or score < MAYBE_CUT):
            continue
        y = min(y1, height - 2.)
        inset = .08 * (x1 - x0)
        points = [floor(min(max(x, 1.), width - 2.), y) for x in (x0 + inset, (x0 + x1) / 2, x1 - inset)]
        if None in points or not 0. < points[1][0] <= MAX_RANGE_M:
            continue
        sides = sorted(p[1] for p in points)
        if cut and not table and word != 'person' and sides[-1] - sides[0] > WIDEST_CUT_M:
            continue   # the floor is never called a person: one who fills the picture is right in front
        top = floor((x0 + x1) / 2, y0)   # above the horizon: at least as tall as the camera
        thing = {'word': word, 'score': round(float(score), 3), 'near': round(points[1][0], 3), 'right': round(sides[0], 3), 'left': round(sides[-1], 3), 'cut': cut,
                 **({'table': True} if table else {})}
        if word != 'person' and (word in SURFACES or sides[-1] - sides[0] >= WIDE_M):
            thing['wide'] = True
            if not cut:
                shorter = max(thing['near'] - WIDE_SHORT_M, .1) / thing['near']
                thing.update({k: round(thing[k] * shorter, 3) for k in ('near', 'right', 'left')})
        if top is not None and CAMERA_M * (1. - thing['near'] / max(top[0], .1)) < LOW_M:
            thing['low'] = True
        angled = thing.get('wide') and not cut and thing['near'] < STRIP_FROM_M and thing['right'] < STRIP_M and thing['left'] > -STRIP_M \
            and max(thing['left'], -thing['right']) > STRIP_M + .15
        things += _in_the_strip(thing, (x0, y0, x1, y1), y, size, floor, again) if angled and again else [thing]
    if middle and again and not IGNORE_CUT_SURFACES and not any(t['cut'] and t['right'] < HALF_WIDTH_M and t['left'] > -HALF_WIDTH_M for t in things):
        things += _at_the_feet(size, floor, again)
    return things


class Corridor:
    """The things on the floor around the way, in a frame that is fixed to the floor since the walk began (acknowledged commands)."""

    def __init__(self):
        self.x = self.y = self.heading = 0.
        self.clock, self.seen_s, self.goal, self.goal_stamp, self.goal_up, self.goal_more = None, -math.inf, None, None, 0., 0.
        self.past = collections.deque(maxlen=200)
        self.pictures = 0
        self.unsure = False
        self.things = []

    def move(self, now, vx, wz):
        """The robot went with these speeds until `now`."""
        dt = 0. if self.clock is None else min(max(now - self.clock, 0.), .5)
        middle = self.heading + wz * dt / 2
        self.x, self.y, self.heading = self.x + vx * dt * math.cos(middle), self.y + vx * dt * math.sin(middle), self.heading + wz * dt
        self.clock = now
        self.past.append((now, self.x, self.y, self.heading))

    def _at(self, stamp):
        return next((p[1:] for p in reversed(self.past) if p[0] <= stamp), self.past[0][1:] if self.past else (0., 0., 0.))

    @staticmethod
    def _out(pose, ahead, left):
        x, y, h = pose
        return x + ahead * math.cos(h) - left * math.sin(h), y + ahead * math.sin(h) + left * math.cos(h)

    @staticmethod
    def _in(pose, point):
        x, y, h = pose
        dx, dy = point[0] - x, point[1] - y
        return dx * math.cos(h) + dy * math.sin(h), -dx * math.sin(h) + dy * math.cos(h)

    def aim(self, stamp, point, far_m=None):
        """Where the target of the walk is, as measured in the picture of `stamp`. `far_m`: how far it is if it stands on the floor after all.
        What is never reached is judged by that, so a height that was found wrongly takes nothing out of the way."""
        if stamp != self.goal_stamp:
            self.goal, self.goal_stamp, self.goal_up = self._out(self._at(stamp), point[0], point[1]), stamp, point[2]
            self.goal_more = max(0., far_m - math.hypot(point[0], point[1])) if far_m else 0.

    def see(self, stamp, things, now):
        """What one picture shows. A picture that is too old or out of order changes nothing."""
        if not self.seen_s < stamp <= now + 1e-3 or now - stamp > PICTURE_AGE_S:
            return
        self.seen_s, pose, matched = stamp, self._at(stamp), set()
        self.pictures += 1
        for new in things:
            unsure = new.get('unsure') and not self.unsure   # one such picture in a row changes no place
            best, off, place = None, MATCH_M, 0.
            for i, old in enumerate(self.things):
                right, left = self._in(pose, old['right']), self._in(pose, old['left'])
                near = (right[0] + left[0]) / 2
                if i in matched or min(left[1], new['left']) < max(right[1], new['right']) - .1:
                    continue
                away = max(0., near - new['near'] - .25) if new['cut'] else abs(near - new['near'])
                if away < off:
                    best, off, place = i, away, near
            if best is None:
                is_low, is_wide = bool(new.get('low')), bool(new.get('wide'))
                self.things.append(dict(word=new['word'], score=new['score'], votes={}, wide=is_wide, low=is_low, cut=new['cut'], came=0, hits=1, misses=0,
                                        low_score=new['score'] if is_low else 0., tall_score=0. if is_low else new['score'],
                                        wide_score=new['score'] if is_wide else 0., narrow_score=0. if is_wide else new['score'],
                                        footless=bool(new.get('table')), unsure=bool(new.get('unsure')), seen_pose=None if new['cut'] else pose,
                                        right=self._out(pose, new['near'], new['right']),
                                        left=self._out(pose, new['near'], new['left'])))
                matched.add(len(self.things) - 1)
                self._vote(self.things[-1], new)
                continue
            old = self.things[best]
            matched.add(best)
            self._vote(old, new)
            old['hits'], old['misses'] = old['hits'] + 1, 0
            if new['word'] == 'person' or new['score'] > old['score'] and old['word'] != 'person':
                old['word'], old['score'] = new['word'], new['score']
            # Score-weighted shape: one weaker stray label (e.g. "office chair" on "slippers")
            # must neither erase `low` nor latch `wide` permanently. A person is never low.
            if new.get('low'):
                old['low_score'] += new['score']
            else:
                old['tall_score'] += new['score']
            if new.get('wide'):
                old['wide_score'] += new['score']
            else:
                old['narrow_score'] += new['score']
            old['low'] = old['word'] != 'person' and old['low_score'] > old['tall_score']
            old['unsure'], old['wide'] = bool(new.get('unsure')), old['wide_score'] >= old['narrow_score']
            # The foot leaves the picture when the robot goes on: then the last place that was measured, carried on, is better. By that place the foot
            # should still be in the picture? Then the thing has moved, which only a person does by itself, and is as near as a foot below the picture.
            old['came'] = old['came'] + 1 if new['cut'] and not old['cut'] and old['word'] == 'person' and place > new['near'] else 0
            if old['came'] >= CONFIRM:
                old['cut'], old['right'], old['left'] = True, self._out(pose, new['near'], new['right']), self._out(pose, new['near'], new['left'])
            if not new['cut']:
                old['seen_pose'] = pose
            if not new['cut'] and not unsure:
                old['footless'] = old['cut'] = False
                for side in ('right', 'left'):
                    seen = self._out(pose, new['near'], new[side])
                    old[side] = tuple((a + b) / 2 for a, b in zip(old[side], seen))
        self.unsure = any(new.get('unsure') for new in things)
        for i, old in enumerate(self.things):
            if i in matched:
                continue
            mid = tuple((a + b) / 2 for a, b in zip(old['right'], old['left']))
            ahead, left = self._in(pose, mid)
            # A wide object whose foot was seen inside the picture (not cut) is still inside the camera view
            # as long as the robot has not moved closer since then: disappearing for MISSES stationary frames
            # means it was a transient false positive (e.g. floor/podium phantom during look_closer).
            stayed_in_view = (old['wide'] and not old['cut'] and old.get('seen_pose') is not None
                              and self._in(old['seen_pose'], mid)[0] - ahead < .10)
            # A low thing at the feet is out of the picture and still there. A person is tall enough to be seen, so nobody there is gone.
            if old['hits'] < CONFIRM:
                old['misses'] = MISSES   # pictures in a row
            elif old['wide'] and any(n['cut'] and math.atan2(n['right'], n['near']) < math.atan2(left, ahead) < math.atan2(n['left'], n['near']) for n in things):
                pass   # furniture whose foot has left the picture hides it, most often the other part of the same piece
            elif ahead > (KEPT_M if old['wide'] else BLIND_M) or old['word'] == 'person' and ahead > .2 or stayed_in_view:
                old['misses'] += 1
        self.things = [t for t in self.things if t['misses'] < MISSES and self._in(pose, t['right'])[0] > -.5]

    @staticmethod
    def _vote(thing, new):
        """What the pictures called it: {word: [sum of scores, best score]}. Only for the sentence, the stop does not look at it."""
        total, best = thing['votes'].get(new['word'], (0., 0.))
        thing['votes'][new['word']] = [round(total + new['score'], 3), max(best, new['score'])]

    def in_the_way(self):
        """(things, furniture) in the way to the target, whatever their distance, the nearest first: {'word', 'distance_m' from the pelvis, ...}.
        `furniture` carries the target or is right at it: the walk ends there, and nobody is asked to take it away."""
        if self.goal is None:
            return [], []
        pose = self.x, self.y, self.heading
        goal = self._in(pose, self.goal)
        target = math.hypot(*goal)
        if target < 1e-3:
            return [], []
        along, across = (goal[0] / target, goal[1] / target), (-goal[1] / target, goal[0] / target)
        raised, others, furniture = self.goal_up > RAISED_M, [], []
        for t in self.things:
            if t['hits'] < CONFIRM:
                continue
            ends = [self._in(pose, t[side]) for side in ('right', 'left')]
            line = sorted((p[0] * across[0] + p[1] * across[1], p[0] * along[0] + p[1] * along[1]) for p in ends)
            if line[0][0] > HALF_WIDTH_M or line[1][0] < -HALF_WIDTH_M:
                continue
            distance = min(line[0][1], line[1][1]) if line[1][0] - line[0][0] < 2 * HALF_WIDTH_M else (line[0][1] + line[1][1]) / 2
            left_over = distance - max(0., target + self.goal_more - STANDOFF_M)   # its distance when the robot has arrived
            carries = t['word'] in SURFACES and target - distance <= (CARRIES_M if raised else BESIDE_M)
            if distance < 0. or left_over >= FRONT_M + (FURNITURE_KEEP_M if carries else KEEP_M):
                continue   # behind the robot, or never reached: the target itself and what is next to it
            row = {'word': t['word'], 'score': t['score'], 'distance_m': round(distance, 3), 'gap_m': round(distance - FRONT_M, 3), 'pictures': t['hits'], 'votes': dict(t['votes']), **{k: True for k in ('unsure', 'wide') if t[k]}}
            if carries:
                furniture.append(row)
            else:   # also without a foot: the target may be measured too far away, and then nothing says that this desk carries it
                others.append(row)
        last = max((f['distance_m'] for f in furniture), default=0.)
        others += [f for f in furniture if f['distance_m'] < last - BEFORE_M]   # one stands before the one that carries the target
        nearest = lambda rows: sorted(rows, key=lambda r: r['distance_m'])
        return nearest(others), nearest(f for f in furniture if f['distance_m'] >= last - BEFORE_M)

    def careful(self):
        """Furniture is near on either side of the way or in it: slowly now, the next pictures show more."""
        pose = self.x, self.y, self.heading
        for t in self.things:
            right, left = self._in(pose, t['right']), self._in(pose, t['left'])
            if t['wide'] and t['hits'] >= CONFIRM and 0. < (right[0] + left[0]) / 2 < CAREFUL_M and right[1] < CAREFUL_SIDE_M and left[1] > -CAREFUL_SIDE_M:
                return True
        return False

    def ahead(self):
        """The nearest thing that is only in the way, or None."""
        return next(iter(self.in_the_way()[0]), None)

    def near(self, speed):
        """(thing, furniture) so near that the robot has to stop now (`speed` > 0) or may not begin to walk; None for what is not there."""
        limit = trigger_m(speed) if speed > 0 else STANDING_M
        return tuple(dict(rows[0], trigger_m=round(limit, 3)) if rows and rows[0]['distance_m'] <= limit else None for rows in self.in_the_way())

    def blocked(self, speed):
        return self.near(speed)[0]


def peek(slot, after):
    """The newest value of a LatestSlot, or None. Unlike read() it leaves the event alone, which the tracker waits for."""
    with slot.lock:
        sequence = slot.sequence.value
        return (sequence, bytes(memoryview(slot.buffer).cast('B')[:slot.size.value])) if sequence > after else None


class _Gpu:
    """The YOLO process. Its end is the end of the watch: the detector would go on with the CPU."""

    def __init__(self, session):
        self.session = session

    def run(self, names, feed):
        try:
            return self.session.run(names, feed)
        except OSError as error:
            raise RuntimeError('the YOLO process ended: %s' % error)


class Camera:
    """Turns one frame of the walk into (things, picture size, floor function), or None when it has no picture or no pose."""

    def __init__(self, config):
        from pathlib import Path
        import numpy as np
        root = Path(__file__).resolve().parents[2]
        sys.path[:0] = [str(root / 'experiments/r1_object_grounding/p4_search')]
        import front_gate
        import yolo_engine
        from ai_modules.vision.camera_frames import CameraFrames
        model = (root / config['model_dir']).parent / 'yoloe26m/yoloe.onnx'
        self.detector = front_gate.Yolo26Detector(model)
        front_gate._SESSION_CACHE[(self.detector.model_path, 'gpu')] = _Gpu(yolo_engine.RemoteSession(self.detector.model_path))
        self.frames = CameraFrames(config['body'], root)
        with np.load(root / config['grounding']['calibration'], allow_pickle=False) as calibration:
            self.lens = calibration['camera_matrix'], calibration['dist_coeffs']

    def pose(self, header, poses):
        """The joints belong to this picture. They arrive a few milliseconds after it."""
        end = time.monotonic() + .15
        while True:
            value = peek(poses, 0)
            for entry in json.loads(value[1]) if value else ():
                if entry.get('sequence') == header.get('sequence') and entry.get('remote_requested_monotonic_s') == header.get('remote_requested_monotonic_s'):
                    result = self.frames.pose_only(entry.get('pose_sync'))
                    return result if result['status'] == 'diagnostic_pose' else None
            if time.monotonic() >= end:
                return None
            time.sleep(.005)

    def look(self, header, jpeg, poses):
        import cv2
        import numpy as np
        from ai_modules.vision.range_calibration import ground_plane_distance
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return None
        found = self.detector.everything(image, [MIN_SCORE] * len(self.detector.names))
        pose = self.pose(header, poses)
        if pose is None:
            return found, None, None   # still hand pixel boxes to TargetTracker; skip floor projection without pose

        def floor(x, y):
            g = ground_plane_distance((x, y), *self.lens, pose['T_body_camera'], imu_quaternion_wxyz=pose.get('imu_quaternion_wxyz'))
            return tuple(g['point_body_m'][:2]) if g['status'] == 'estimated' else None
        return found, (image.shape[1], image.shape[0]), floor, strip_of(self.detector, image), left_bezel(image)


def strip_of(detector, image):
    """The `again` of things_on_floor."""
    def again(x0, x1):
        return [(score, (b[0] + x0, b[1], b[2] + x0, b[3]), word) for score, b, word in detector.everything(image[:, x0:x1], [STRIP_SCORE] * len(detector.names))]
    return again


def watch(config, frames, poses, seen, cancel, boxes=None, camera=Camera):
    """The process. One picture at a time, always the newest one. `boxes`: the slot in which the tracker of the target gets everything YOLO saw."""
    import os
    os.environ['OPENBLAS_NUM_THREADS'] = os.environ['OMP_NUM_THREADS'] = '1'
    try:
        import cv2
        cv2.setNumThreads(1)
    except Exception as error:
        print('obstacle watch off: %r' % error, file=sys.stderr, flush=True)
        return
    told = None
    while not cancel.is_set():
        try:
            _watch(camera(config), frames, poses, seen, cancel, MIDDLE_LOOKS if config.get('look_at_the_feet') else 0, boxes)
        except Exception as error:   # the YOLO process restarts, for example; until a picture comes the planner stands still
            if repr(error) != told:
                told = repr(error)
                print('obstacle watch interrupted: %s' % told, file=sys.stderr, flush=True)
            cancel.wait(RETRY_S)


def _watch(eyes, frames, poses, seen, cancel, middle=0, boxes=None):
    """`middle`: so many pictures get the look at MIDDLE. Only the first ones: later the foot of a thing was seen before it came near."""
    import struct
    from ai_modules.vision.target_tracker import report
    last = 0
    while not cancel.is_set():
        value = peek(frames, last)
        if value is None:
            cancel.wait(.02)
            continue
        last, payload = value
        size = struct.unpack('!I', payload[:4])[0]
        header = json.loads(payload[4:4 + size])
        stamp, began = header.get('local_requested_monotonic_s'), time.monotonic()
        if not header.get('ok') or header.get('event', 'image') != 'image' or began - stamp > .5:
            continue
        found = eyes.look(header, payload[4 + size:], poses)
        if found is not None:
            if boxes is not None:   # first: the tracker may be waiting for this very picture
                boxes.publish(report(stamp, found[0]))
            if found[1] is not None:   # floor projection available (pose was valid)
                left_edge = found[4] if len(found) > 4 else 0
                things = things_on_floor(*found[:4], middle=middle > 0, left_edge=left_edge)
                middle -= 1
                seen.publish(json.dumps({'stamp': stamp, 'took_s': round(time.monotonic() - began, 3), 'things': things[:40]}).encode())


class Guard:
    """The watch of one round, for the control loop. No call waits, and none may end a walk with an error."""

    def __init__(self, context, config, frames, poses, cancel, boxes=None):
        from ai_modules.navigation.latest_slot import LatestSlot
        self.seen, self.last, self.corridor, self.report, self.failed = LatestSlot(65536, context), 0, Corridor(), None, False
        self.process = context.Process(target=watch, args=(config, frames, poses, self.seen, cancel, boxes), daemon=True)
        self.process.start()

    def check(self, planner, now):
        """What blocks the way of the planner now, or None. Called before every update of the planner; `planner.furniture` is set to what the
        target stands on, once that is near, and `planner.unseen` to whether nobody looks at the way."""
        planner.furniture, planner.unseen, planner.careful = None, True, True
        try:
            self.corridor.move(now, planner.held_vx, planner.held_wz)
            value = peek(self.seen, self.last)
            if value is not None:
                self.last, self.report = value[0], json.loads(value[1])
                self.corridor.see(self.report['stamp'], self.report['things'], now)
            look = planner.measurement
            if look:
                self.corridor.aim(look['stamp'], look['point'], look.get('far_m'))
            blocked, planner.furniture = self.corridor.near(max(planner.held_vx, planner.vx))
            planner.unseen, planner.careful = not self.looking(now), self.corridor.careful() or not self.looking(now, SLOW_S)
            return blocked
        except Exception as error:
            if not self.failed:
                self.failed = True
                print('obstacle check failed: %r' % error, file=sys.stderr, flush=True)
            return None

    def looking(self, now, max_age_s=UNSEEN_S):
        """The watch works: two pictures were used, the newest is fresh, and neither the check nor the process failed."""
        return not self.failed and self.corridor.pictures >= CONFIRM and 0 <= now - self.corridor.seen_s <= max_age_s and self.process.is_alive()

    def status(self):
        """For the log of the walk."""
        report = self.report or {}
        return {'watching': self.process.is_alive(), 'picture_s': report.get('stamp'), 'took_s': report.get('took_s'), 'things': report.get('things'),
                'in_the_way': None if self.failed else self.corridor.ahead(), 'furniture': None if self.failed else next(iter(self.corridor.in_the_way()[1]), None)}

    def close(self):
        """After the cancel event was set."""
        self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
