"""How far a thing is, from one camera picture, whatever it stands on: the floor, a table, a shelf or a wall.

The floor under the lower edge of a box is the range only for a thing on the floor. A keyboard on a desk 0.55 m away got 1.21 m, and the
arm, which starts beside and below the camera, pointed past it (simulation, 2026-12-24). So every distance is weighed with what is known:
- where such a thing usually stands (PLACES) and about how big it is (THINGS), as wide everyday values and not those of one room;
- the furniture in the same picture that its lower edge lies on: its foot on the floor says how far it is.
The answer is the middle of 1/range, because the error of the arm grows with the difference of 1/range.

No model, no picture, no motion, about 1 ms. Python 3.8.
"""
import math

from ai_modules.navigation.obstacle_stop import bare_floor

FLOOR_Z_BODY_M = -.734          # as in range_calibration.py
NEAREST_M, FARTHEST_M = .3, 9.
TOO_NEAR_M = .5                 # over the floor from the camera: the robot would already touch it
SIZE_SPREAD = .35               # log scale: two of three things are within 0.7 and 1.4 times the size below
ON_FLOOR = .8                   # so sure that it stands on the floor: the range is the floor under its foot, as measured
MIDDLE = {'screen': .12, 'wall': .05}      # from the front of a thing to its middle, as a share of its width; else MIDDLE_ELSE
MIDDLE_ELSE, MIDDLE_MOST_M = .4, .28
FLAT = .35                      # lower than this share of its width: a flat thing, and the ray of its middle meets it, not the one of its edge
UNDER_IT = .05, .15             # the floor although furniture is seen there: most things, and those that usually stand on the floor
BARE = 8.                       # the floor is this much more likely when no furniture is seen under the thing
FURNITURE_DEPTH_M = 1.          # a thing stands up to about this far behind the front of its furniture

# What carries it: (name, height above the floor, spread) in metres.
SUPPORTS = (('floor', 0., .02), ('low', .43, .08), ('table', .74, .06), ('shelf', 1., .3), ('wall', 1.6, .35))
# How often a thing of this kind is found on each of them.
PLACES = {'stands': (.96, .01, .01, .01, .01),      # furniture, people, large machines
          'floor': (.74, .07, .10, .07, .02),       # mostly on the floor, sometimes put somewhere
          'table': (.06, .14, .60, .17, .03),       # things one works or eats with
          'screen': (.02, .20, .50, .10, .18),
          'any': (.30, .17, .30, .17, .06),
          'wall': (.01, .02, .05, .17, .75)}
# Furniture that carries things: the share of its surfaces at each of these heights.
CARRIERS = {**dict.fromkeys(('desk', 'dining table'), (0., .2, .75, .05, 0.)), **dict.fromkeys(('podium',), (0., 0., .1, .9, 0.)),
            **dict.fromkeys(('couch', 'bed', 'bench', 'chair', 'stool', 'office chair'), (0., 1., 0., 0., 0.)),
            **dict.fromkeys(('cabinet', 'drawer', 'wardrobe', 'bookcase', 'bookshelf', 'shelf'), (0., .2, .35, .45, 0.)),
            **dict.fromkeys(('refrigerator', 'washing machine', 'oven', 'sink'), (0., 0., .1, .9, 0.))}
CARRIER_SCORE = .3
# Width and height in metres of the kinds of things that the open-vocabulary YOLO knows. A word may stand for two: the lamp on a table and the one
# on the floor.
_THINGS = {
    'stands': 'person .5 1.65, bicycle 1.6 1, car 4 1.5, motorcycle 1.9 1.1, bus 9 3, truck 6 2.8, fire hydrant .3 .8, elephant 3 3, giraffe 2 4.5, zebra 2.2 1.4, stop sign .7 2, parking meter .3 1.4, '
              'bench 1.2 .6, horse 2 1.6, sheep 1.1 .8, cow 2 1.4, chair .6 .9, office chair .65 1, stool .4 .5, couch 1.8 .85, bed 2 .7, dining table 1.4 .75, desk 1.4 .75, '
              'toilet .5 .75, oven .6 .85, refrigerator .7 1.7, washing machine .6 .85, ladder .6 1.6, wardrobe 1.2 2, bookcase .9 1.8, bookshelf .9 1.8, cabinet .9 .9, '
              'shelf .9 1.6, door .9 2, stairs 1.5 1.5, podium .6 1.1, water dispenser .35 1.1, standee .8 1.8, tripod .6 1.3, microphone stand .4 1.5, cart .8 .95, mop .3 1.3, '
              'broom .3 1.3, safety cone .3 .5, drawer .5 .6, trash bin .3 .4, trash bag .45 .5, suitcase .45 .6, rug 1.8 .01, vacuum cleaner .4 .5, surfboard .5 1.9, robot .5 1.2, dog .7 .5, cat .4 .3, banner 1 1.8',
    'floor': 'backpack .35 .45, umbrella .3 .8, sports ball .22 .22, skis .2 1.6, snowboard .3 1.5, baseball bat .1 .8, skateboard .8 .12, '
             'tennis racket .3 .65, potted plant .6 .9, potted plant .9 1.7, lamp .35 1.5, speaker .35 .9, vase .3 .6, cardboard box .45 .35, box .35 .3, fire extinguisher .2 .5, basket .35 .3, '
             'bucket .3 .3, fan .4 1.1, toolbox .45 .25, shoes .28 .12, slippers .27 .08, shopping bag .35 .4, drum .4 .4, guitar .4 1, extension cord .3 .05, '
             'power strip .3 .05, sign .4 .6, flower pot .25 .25, water jug .27 .45',
    'table': 'potted plant .22 .32, lamp .28 .48, fan .3 .45, bottle .08 .25, water bottle .08 .25, wine glass .08 .2, cup .1 .1, paper cup .08 .1, fork .18 .01, knife .22 .01, spoon .18 .01, bowl .16 .07, banana .19 .05, '
             'apple .08 .08, sandwich .14 .06, orange .08 .08, broccoli .15 .12, carrot .17 .03, hot dog .17 .05, pizza .3 .03, donut .1 .04, cake .22 .12, laptop .34 .23, '
             'mouse .11 .04, remote .17 .03, remote control .17 .03, keyboard .42 .03, cell phone .15 .02, microwave .5 .3, toaster .3 .2, book .22 .04, vase .15 .28, '
             'scissors .17 .02, hair drier .22 .2, toothbrush .18 .02, spray bottle .1 .24, thermos .08 .25, thermos flask .14 .32, kettle .22 .23, pot .28 .16, '
             'frying pan .42 .07, cutting board .35 .02, printer .42 .25, projector .3 .11, camera .13 .1, tablet computer .24 .03, calculator .15 .02, headphones .18 .17, '
             'charging cable .2 .02, power bank .14 .03, desk lamp .25 .45, night lamp .18 .3, table lamp .28 .48, flashlight .15 .04, microphone .15 .1, clothes iron .27 .14, '
             'hammer .3 .04, screwdriver .22 .03, pliers .18 .03, roll of tape .1 .05, glasses .14 .04, face mask .17 .03, wallet .11 .03, keys .09 .02, pen .14 .01, '
             'pencil .17 .01, eraser .05 .02, notebook .21 .02, sheet of paper .28 .01, magazine .28 .01, newspaper .36 .01, drink can .066 .12, milk carton .08 .2, '
             'rubik cube .06 .06, candle .07 .14, trophy .15 .3, router .22 .1, tissue box .23 .1, stapler .14 .06, folder .31 .03, paper box .25 .15, gift box .22 .15, '
             'sink .5 .2, name tag .09 .06, power outlet .09 .09',
    'screen': 'tv .85 .5, computer monitor .56 .42, desktop computer .3 .42, speaker .2 .32',
    'any': 'bird .18 .15, bear .3 .35, teddy bear .28 .32, handbag .3 .28, frisbee .25 .03, kite .8 .6, baseball glove .28 .2, tie .1 .5, pillow .45 .3, blanket .6 .2, doll .15 .35, '
           'helmet .28 .24, hat .28 .14, jacket .5 .7, shirt .5 .6, trousers .4 .9, towel .4 .4, lanyard .1 .4, bouquet of flowers .3 .4, paper bag .28 .33, '
           'plastic bag .3 .35, first aid kit .28 .22, electric cable .3 .1, balloon .28 .33, flag .8 .6, airplane .4 .2, train .4 .15, boat .4 .3',
    'wall': 'clock .3 .3, air conditioner .85 .29, curtain 1.3 2, mirror .6 .9, window 1.2 1.2, whiteboard 1.4 .9, painting .7 .55, photo .25 .2, picture frame .4 .4, '
            'certificate .35 .27, projector screen 1.8 1.2, light switch .09 .12, wall socket .09 .09, ceiling fan 1.2 .35, door handle .14 .08, traffic light .3 .8'}
THINGS = {}
for _place, _rows in _THINGS.items():
    for _row in _rows.split(','):
        _name, _w, _h = _row.strip().rsplit(' ', 2)
        THINGS.setdefault(_name, []).append((float(_w), float(_h), _place))


def _rays(points, camera_matrix, dist_coeffs):
    """Unit rays (x right, y down, z ahead) of picture points, None for one that the lens model does not reach."""
    import cv2
    import numpy as np
    flat = cv2.fisheye.undistortPoints(np.asarray(points, float).reshape(-1, 1, 2), np.asarray(camera_matrix, float),
                                       np.asarray(dist_coeffs, float).reshape(4, 1)).reshape(-1, 2)
    if not np.isfinite(flat).all() or np.abs(flat).max() > 10.:
        return None
    rays = np.column_stack([flat, np.ones(len(flat))])
    return rays / np.linalg.norm(rays, axis=1)[:, None]


def carriers_of(box, others):
    """The furniture [(score, pixel box, word)] that the lower edge of this box lies on, the best first."""
    x, y, found = (box[0] + box[2]) / 2, box[3], []
    for score, (x0, y0, x1, y1), word in others:
        if word in CARRIERS and score >= CARRIER_SCORE and x0 < x < x1 and y0 - .02 * (y1 - y0) < y < y1 and (x1 - x0) > 1.2 * (box[2] - box[0]):
            found.append((float(score), (float(x0), float(y0), float(x1), float(y1)), word))
    return sorted(found, reverse=True)


def object_range(word, box, wh, camera_matrix, dist_coeffs, T_body_camera, imu_quaternion_wxyz=(1., 0., 0., 0.), furniture=(),
                 floor_z_body_m=FLOOR_Z_BODY_M):
    """Range of one box in pixels of a picture of size wh. T_body_camera: camera in the pelvis frame. furniture: [(score, pixel box, word)] of the
    same picture (all boxes may be given, only what carries the thing counts).

    None: the word is unknown or the geometry is invalid. Else a dict:
      range_m             from the camera to the middle of the thing, along the ray of the box centre: for pointing
      point_body_m        that point in the pelvis frame
      front_m             the same ray, to the front of the thing
      planar_m            over the floor from the camera to the front of the thing: for a walk; planar_from_body_m from the pelvis
      base_height_m       its lower edge above the floor: 0 on the floor, about 0.75 on a desk
      on                  'floor', 'low', 'table', 'shelf' or 'wall'; p_floor: how likely it is that it stands on the floor
      near_m, far_m       with 80 % the range is between these
      furniture           the word of the furniture under it, or None"""
    import numpy as np
    known = THINGS.get(word)
    x0, y0, x1, y1 = map(float, box)
    if not known or not (x1 > x0 and y1 > y0):
        return None
    w, h = wh
    T, (qw, qx, qy, qz) = np.asarray(T_body_camera, float), (float(v) for v in imu_quaternion_wxyz)
    norm = math.sqrt(qw * qw + qx * qx + qy * qy + qz * qz)
    if not .95 <= norm <= 1.05 or not np.isfinite(T).all():
        return None
    qw, qx, qy, qz = (v / norm for v in (qw, qx, qy, qz))
    up = np.array(_up((qw, qx, qy, qz)))
    eye = float(up @ T[:3, 3]) - floor_z_body_m
    if eye < .3:
        return None
    mid, low = ((x0 + x1) / 2, (y0 + y1) / 2), min(y1, h - 1.)
    # Temporarily skip cut-off carrier boxes (y1 >= h - 4) so bare dark floor misclassified as "desk" never acts as a
    # 0.74 m table under floor objects (which shrunk 2.5 m water jugs down to ~1.0 m).
    carriers = [c for c in carriers_of(box, furniture) if not bare_floor(*c, wh) and c[1][3] < h - 4]
    # YOLO also calls the empty floor a desk, and a near desk hides the foot of what stands behind it: a box without an end at the sides or below
    # says nothing about a thing that often stands on the floor. Half the range would be a false arrival, so the floor stays.
    if any(place == 'floor' for _, _, place in known):
        carriers = [c for c in carriers if c[1][0] > .03 * w or c[1][2] < .97 * w or c[1][3] < h - 2.5]
    rays = _rays([mid, (mid[0], low), (mid[0], y0), (x0, mid[1]), (x1, mid[1]), *((mid[0], min(c[1][3], h - 1.)) for c in carriers)], camera_matrix, dist_coeffs)
    if rays is None:
        return None
    body = rays @ T[:3, :3].T
    climb = body @ up
    slope = climb / np.sqrt(np.maximum(1 - climb ** 2, 1e-6))     # metres up per metre over the floor
    cut_low, cut_side = y1 >= h - 2, x0 <= 2 or x1 >= w - 2

    away = np.geomspace(NEAREST_M, FARTHEST_M, 240)      # over the floor, from the camera
    ranges = away / math.sqrt(max(1 - climb[0] ** 2, 1e-6))
    cdf = np.vectorize(lambda v: .5 * math.erfc(v / math.sqrt(2)))
    tall, wide = (2 * ranges * math.tan(math.acos(min(1., float(rays[a] @ rays[b]))) / 2) for a, b in ((1, 2), (3, 4)))

    def like(seen, usual, spread, whole):     # of a thing that is cut off only a part is seen
        apart = np.log(seen / usual) / spread
        return (1 + apart ** 2 / 3) ** -2 if whole else cdf(apart) + .01     # long tails: YOLO also has the wrong word
    # Furniture under it: nothing on its top is nearer than its foot, nor much farther behind it than it is deep.
    reach, on_it = np.zeros_like(away) + .02, np.zeros(len(SUPPORTS))
    total = sum(c[0] for c in carriers)
    for i, (score, under, name) in enumerate(carriers):
        foot = eye / -slope[5 + i] if slope[5 + i] < -.02 else math.inf
        near = 1. if under[3] >= h - 2 else 1 / (1 + np.exp(-(away - foot) / .06))
        reach = reach + score / total * near / (1 + np.exp((away - foot - FURNITURE_DEPTH_M) / .15))
        on_it = on_it + score / total * np.array(CARRIERS[name])

    def chances(width, height, place):
        """How likely each distance is, for each of SUPPORTS, if the thing is of this size and usually found there."""
        flat, share, held = height < FLAT * width, np.array(PLACES[place]), 1.
        first = np.arange(len(share)) == 0
        if cut_low or cut_side or y0 <= 2:
            size = like(wide, width, SIZE_SPREAD * 1.3, not cut_side)     # its width depends on the side that it shows
            size = size * (1. if flat or cut_low else like(tall, height, SIZE_SPREAD, y0 > 2))
        else:
            size = like(np.hypot(tall, wide), math.hypot(width, height), SIZE_SPREAD, True)
        if carriers and place != 'stands':
            share, held = share * np.where(first, UNDER_IT[place == 'floor'], .05) + share[1:].sum() * on_it * .9, reach
        elif not cut_low:       # YOLO sees most of the furniture that carries something
            share = share * np.where(first, BARE, 1.)
        rows = []
        for i, (_, base, spread) in enumerate(SUPPORTS):
            if flat:
                line, middle, sd = slope[0], base + height / 2, spread
            elif cut_low:       # its foot is below the picture: its upper edge tells
                line, middle, sd = slope[2], base + height, math.hypot(spread, .25 * height)
            else:
                line, middle, sd = slope[1], base, spread
            sd = np.hypot(sd, .012 * away)       # and 0.7 deg of the box and of the camera
            fits = np.exp(-.5 * ((eye + away * line - middle) / sd) ** 2) / sd
            if cut_low:
                fits = fits * cdf((base - (eye + away * slope[1])) / np.hypot(spread, .02 * away))
            rows.append(share[i] * fits * size * (held if i else 1.))
        return np.array(rows)
    usual = away * np.exp(-away / 4.) / (1 + np.exp(-(away - TOO_NEAR_M) / .05))
    kinds = [chances(*kind) * usual for kind in known]
    parts, (width, height, place) = sum(kinds), known[max(range(len(known)), key=lambda i: kinds[i].sum())]
    flat = height < FLAT * width
    total = parts.sum()
    if not math.isfinite(total) or total <= 0:
        return None
    gathered = np.cumsum(parts.sum(axis=0)) / total
    near, value, far = (float(np.interp(p, gathered, ranges)) for p in (.1, .5, .9))
    likely = parts.sum(axis=1) / total
    foot = eye / -float(slope[1]) if slope[1] < -.02 else math.inf
    on = int(np.argmax(likely))
    if likely[0] >= ON_FLOOR and not cut_low and foot < FARTHEST_M:
        value = float(foot) / math.sqrt(max(1 - climb[0] ** 2, 1e-6))
        on = 0
    # The lower edge is the front of the thing and the arm points at its middle. A walk goes by the front.
    front = float(value)
    value = front + (0. if flat else min(MIDDLE_MOST_M, MIDDLE.get(place, MIDDLE_ELSE) * width))
    planar = front * math.sqrt(max(1 - climb[0] ** 2, 0.))
    edge = T[:3, 3] + front * body[0]
    base = 0. if on == 0 else max(0., eye + planar * (slope[0] if flat else slope[1]))
    return {'range_m': float(value), 'front_m': front, 'planar_m': planar, 'planar_from_body_m': float(np.linalg.norm(edge - up * (up @ edge))), 'point_body_m': (T[:3, 3] + value * body[0]).tolist(),
            'base_height_m': float(base), 'on': SUPPORTS[on][0], 'p_floor': float(likely[0]), 'near_m': near, 'far_m': far, 'foot_seen': not cut_low,
            'furniture': carriers[0][2] if carriers else None}


# ---- the walk ----
LEVEL_M = .3                  # a base less than this below the camera: the plane at its height is seen too flat, its size in the picture says more
UNKNOWN_SPREAD, MOST_SPREAD = .35, .5
MAY_BE_FLOOR = .1             # so likely on the floor: the walk keeps the floor range, marked as unsure. A range that is too long is found out on the way
#                               (it shrinks faster than the robot walks); one that is too short ends in a false arrival


def support_of(found, box, camera_matrix, dist_coeffs):
    """What a walk keeps of an object_range() result for its whole way: how high the thing stands, how sure that is, and how big it looked."""
    angle = _angle(box, camera_matrix, dist_coeffs)
    if not found or not angle:
        return None
    return {**{key: found[key] for key in ('base_height_m', 'on', 'p_floor', 'planar_m', 'near_m', 'far_m', 'furniture')},
            'range_front_m': found['front_m'], 'angle_rad': angle}


def _angle(box, camera_matrix, dist_coeffs):
    x0, y0, x1, y1 = map(float, box)
    rays = _rays([((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1), (x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)], camera_matrix, dist_coeffs)
    return None if rays is None else float(math.hypot(*(math.acos(max(-1., min(1., float(rays[a] @ rays[b])))) for a, b in ((0, 1), (2, 3)))))


def _up(quaternion_wxyz):
    """Away from the floor, in the pelvis frame."""
    w, x, y, z = (float(v) for v in quaternion_wxyz)
    return 2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)


class Carried:
    """The floor range of the walk for a thing that may stand on something. The height was found in the search and stays the same on the way.

    spread: how wrong every range may be, as a share of it. 0 for a thing that surely stands on the floor."""

    def __init__(self, support, config, camera_matrix, dist_coeffs):
        self.support, self.config, self.lens = support or {}, config, (camera_matrix, dist_coeffs)
        numbers = [self.support.get(k) for k in ('base_height_m', 'range_front_m', 'near_m', 'far_m', 'angle_rad')]
        known = all(type(v) in (int, float) and math.isfinite(v) for v in numbers) and numbers[1] > 0 and numbers[4] > 0
        floor = self.support.get('p_floor', 1.)
        self.raised = bool(config and known and self.support.get('on') != 'floor' and floor < MAY_BE_FLOOR)
        self.floor_z = (config or {}).get('floor_z_body_m', FLOOR_Z_BODY_M)
        if self.support.get('on') == 'floor' and self.support.get('p_floor', 0.) >= ON_FLOOR:
            self.spread = 0.
        elif known and not self.raised:
            self.spread = MOST_SPREAD
        elif known:
            self.spread = min(MOST_SPREAD, max(numbers[3] / numbers[1] - 1, 1 - numbers[2] / numbers[1], .1))
        else:
            self.spread = UNKNOWN_SPREAD

    def measure(self, estimate, point, pose, track, **options):
        """apply_range_calibration for this thing: (estimate, point in the camera, meta)."""
        from ai_modules.vision.range_calibration import apply_range_calibration
        plane = self.config
        if self.raised and (pose or {}).get('T_body_camera'):
            up = _up(pose.get('imu_quaternion_wxyz') or (1., 0., 0., 0.))
            eye = sum(u * row[3] for u, row in zip(up, pose['T_body_camera'])) - self.floor_z
            if eye - self.support['base_height_m'] < LEVEL_M:
                sized = self._by_size(estimate, track, pose, up)
                if sized:
                    return sized[0], sized[1], {**sized[2], 'floor_more_m': self._more(sized[0], pose, track, options)}
            plane = dict(plane, floor_z_body_m=self.floor_z + min(self.support['base_height_m'], eye - .1))
        estimate, point, meta = apply_range_calibration(estimate, point, pose, track, *self.lens, plane, **options)
        if not self.raised:
            return estimate, point, meta
        return estimate, point, {**meta, 'base_height_m': self.support['base_height_m'], **({} if point is None else {'floor_more_m': self._more(estimate, pose, track, options)})}

    def _more(self, estimate, pose, track, options):
        """How much farther the thing is if it stands on the floor after all. The obstacle stop goes by that."""
        from ai_modules.vision.range_calibration import apply_range_calibration
        floor, point, _ = apply_range_calibration({'status': 'unavailable', 'range_m': None}, None, pose, track, *self.lens, self.config, **options)
        return FARTHEST_M if point is None else max(0., floor['planar_range_m'] - estimate['planar_range_m'])

    def _by_size(self, estimate, track, pose, up):
        box = (track or {}).get('bbox_xyxy_pixels')
        angle = _angle(box, *self.lens) if box and len(box) == 4 else None
        if not angle:
            return None
        value = self.support['range_front_m'] * math.tan(self.support['angle_rad'] / 2) / math.tan(angle / 2)
        ray = [float(v) for v in _rays([((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)], *self.lens)[0]]
        climb = sum(u * sum(a * b for a, b in zip(row[:3], ray)) for u, row in zip(up, pose['T_body_camera']))
        return ({**estimate, 'raw_range_m': estimate.get('range_m'), 'range_m': value, 'planar_range_m': value * math.sqrt(max(0., 1 - climb ** 2)),
                 'range_source': 'size', 'status': 'estimated'}, [v * value for v in ray],
                {'applied': True, 'selected_source': 'size', 'base_height_m': self.support['base_height_m']})
