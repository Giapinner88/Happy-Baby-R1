"""Something stands right in front while the robot walks to an object: stop about 20 to 30 cm before it.

Two parts. `watch` runs in a process of its own: it takes the newest camera picture of the walk, asks the YOLO process that is
already there (never the CPU, which is ten times slower) and gives the floor position of everything it knows. `Corridor` is pure: it
remembers these positions, carries them on with the commanded motion and says whether the way of the next step is blocked.

It only ever stops. It starts no motion, steers around nothing and replaces neither the stick nor the emergency stop. Without the YOLO
process, a picture or a pose there is no obstacle, and the walk is what it was before. The depth model plays no part in it.

What it cannot see: a thing that YOLO has no word for or does not recognise (dark things on the dark floor), glass, cables and anything
flat, the edge of a step, and a low thing that is already nearer than 0.6 m when the walk begins: the camera sees the floor only from there.
"""
import collections
import json
import math
import sys
import time

# Metres from the middle of the pelvis. The camera sees the floor ahead from 0.60 m on.
FRONT_M = .12           # to the front of the body and the feet, standing (MuJoCo model; 0.18 in the middle of a step)
GAP_M = .20             # what has to be left at standstill
HALF_WIDTH_M = .32      # half of the way that must be free: 0.26 with the arms, and 0.06 of margin
STANDING_M = .62        # standing: nothing in the way may be nearer than this, or the walk does not begin
STANDOFF_M = 1.         # where the walk to the target ends
KEEP_M = .30            # a thing that the walk would never come nearer to than this is not in the way
SURFACE_BEFORE_M = 1.   # a table or cabinet up to this far in front of the target carries it, or is next to it
CONFIRM = 2             # pictures in a row
MISSES = 4              # pictures in a row without a thing that should be seen: it was taken away
MATCH_M = .35
BLIND_M = .70           # nearer than this the foot of a thing may be below the picture
MAX_RANGE_M = 2.5
PICTURE_AGE_S = .8      # an older picture says nothing new
MIN_SCORE = .25        # on the pictures of 2026-12-24 nothing was wrongly in the way down to 0.25, once the two floor rules below are applied
WIDEST_CUT_M = 1.5      # wider than this without a foot in the picture is the floor itself

SURFACES = {'desk', 'dining table', 'couch', 'bed', 'cabinet', 'wardrobe', 'bookcase', 'bookshelf', 'shelf', 'drawer', 'refrigerator', 'washing machine'}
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


def _overlap(a, b):
    both = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
    areas = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
    return both / max(areas - both, 1e-9)


def things_on_floor(found, size, floor):
    """What `found` [(score, pixel box, word)] says about the floor: near edge and sides in metres in the pelvis frame.

    `floor`(x, y) is the floor point (ahead, left) under a pixel, or None. `cut`: the foot of the thing is below the picture, so it is at
    most that far away."""
    width, height = size
    found = [f for f in found if f[0] >= MIN_SCORE and f[2] not in NOT_IN_THE_WAY]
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
        if cut and word in SURFACES:
            continue   # the empty dark floor itself is called a desk up to 0.74; a real one was seen with its foot before
        y = min(y1, height - 2.)
        inset = .08 * (x1 - x0)
        points = [floor(min(max(x, 1.), width - 2.), y) for x in (x0 + inset, (x0 + x1) / 2, x1 - inset)]
        if None in points or not 0. < points[1][0] <= MAX_RANGE_M:
            continue
        sides = sorted(p[1] for p in points)
        if cut and sides[-1] - sides[0] > WIDEST_CUT_M:
            continue
        things.append({'word': word, 'score': round(float(score), 3), 'near': round(points[1][0], 3), 'right': round(sides[0], 3), 'left': round(sides[-1], 3), 'cut': cut})
    return things


class Corridor:
    """The things on the floor around the way, in a frame that is fixed to the floor since the walk began (acknowledged commands)."""

    def __init__(self):
        self.x = self.y = self.heading = 0.
        self.clock, self.seen_s, self.goal, self.goal_stamp = None, -math.inf, None, None
        self.past = collections.deque(maxlen=200)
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

    def aim(self, stamp, point):
        """Where the target of the walk is, as measured in the picture of `stamp`."""
        if stamp != self.goal_stamp:
            self.goal, self.goal_stamp = self._out(self._at(stamp), point[0], point[1]), stamp

    def see(self, stamp, things, now):
        """What one picture shows. A picture that is too old or out of order changes nothing."""
        if not self.seen_s < stamp <= now + 1e-3 or now - stamp > PICTURE_AGE_S:
            return
        self.seen_s, pose, matched = stamp, self._at(stamp), set()
        for new in things:
            best, off = None, MATCH_M
            for i, old in enumerate(self.things):
                right, left = self._in(pose, old['right']), self._in(pose, old['left'])
                near = (right[0] + left[0]) / 2
                if i in matched or min(left[1], new['left']) < max(right[1], new['right']) - .1:
                    continue
                away = max(0., near - new['near'] - .25) if new['cut'] else abs(near - new['near'])
                if away < off:
                    best, off = i, away
            if best is None:
                self.things.append(dict(word=new['word'], score=new['score'], hits=1, misses=0, right=self._out(pose, new['near'], new['right']),
                                        left=self._out(pose, new['near'], new['left'])))
                matched.add(len(self.things) - 1)
                continue
            old = self.things[best]
            matched.add(best)
            old['hits'], old['misses'] = old['hits'] + 1, 0
            if new['word'] == 'person' or new['score'] > old['score'] and old['word'] != 'person':
                old['word'], old['score'] = new['word'], new['score']
            if not new['cut']:   # cut off below: the last place that was measured is better
                for side in ('right', 'left'):
                    seen = self._out(pose, new['near'], new[side])
                    old[side] = tuple((a + b) / 2 for a, b in zip(old[side], seen))
        for i, old in enumerate(self.things):
            if i in matched:
                continue
            ahead, left = self._in(pose, tuple((a + b) / 2 for a, b in zip(old['right'], old['left'])))
            # A low thing at the feet is out of the picture and still there. A person is tall enough to be seen, so nobody there is gone.
            if old['hits'] < CONFIRM:
                old['misses'] = MISSES   # pictures in a row
            elif ahead > BLIND_M or old['word'] == 'person' and ahead > .2:
                old['misses'] += 1
        self.things = [t for t in self.things if t['misses'] < MISSES and self._in(pose, t['right'])[0] > -.5]

    def ahead(self):
        """The nearest confirmed thing in the way to the target, whatever its distance: {'word', 'distance_m' from the pelvis, ...} or None."""
        if self.goal is None:
            return None
        pose = self.x, self.y, self.heading
        goal = self._in(pose, self.goal)
        target = math.hypot(*goal)
        if target < 1e-3:
            return None
        along, across = (goal[0] / target, goal[1] / target), (-goal[1] / target, goal[0] / target)
        best = None
        for t in self.things:
            if t['hits'] < CONFIRM:
                continue
            ends = [self._in(pose, t[side]) for side in ('right', 'left')]
            line = sorted((p[0] * across[0] + p[1] * across[1], p[0] * along[0] + p[1] * along[1]) for p in ends)
            if line[0][0] > HALF_WIDTH_M or line[1][0] < -HALF_WIDTH_M:
                continue
            distance = min(line[0][1], line[1][1]) if line[1][0] - line[0][0] < 2 * HALF_WIDTH_M else (line[0][1] + line[1][1]) / 2
            left_over = distance - max(0., target - STANDOFF_M)   # its distance when the robot has arrived
            if distance < 0. or left_over >= FRONT_M + KEEP_M or t['word'] in SURFACES and distance >= target - SURFACE_BEFORE_M:
                continue   # behind the robot, or never reached: the target itself, what it stands on and what is next to it
            if best is None or distance < best['distance_m']:
                best = {'word': t['word'], 'score': t['score'], 'distance_m': round(distance, 3), 'gap_m': round(distance - FRONT_M, 3), 'pictures': t['hits']}
        return best

    def blocked(self, speed):
        """What is so near that the robot has to stop now (`speed` > 0) or may not begin to walk, or None."""
        thing, limit = self.ahead(), trigger_m(speed) if speed > 0 else STANDING_M
        return dict(thing, trigger_m=round(limit, 3)) if thing and thing['distance_m'] <= limit else None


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
        pose = self.pose(header, poses)
        image = None if pose is None else cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return None

        def floor(x, y):
            g = ground_plane_distance((x, y), *self.lens, pose['T_body_camera'], imu_quaternion_wxyz=pose.get('imu_quaternion_wxyz'))
            return tuple(g['point_body_m'][:2]) if g['status'] == 'estimated' else None
        return self.detector.everything(image, [MIN_SCORE] * len(self.detector.names)), (image.shape[1], image.shape[0]), floor


def watch(config, frames, poses, seen, cancel, camera=Camera):
    """The process. One picture at a time, always the newest one. Nothing waits for it."""
    import os
    import struct
    os.environ['OPENBLAS_NUM_THREADS'] = os.environ['OMP_NUM_THREADS'] = '1'
    try:
        import cv2
        cv2.setNumThreads(1)
        eyes, last = camera(config), 0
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
                things = things_on_floor(*found)
                seen.publish(json.dumps({'stamp': stamp, 'took_s': round(time.monotonic() - began, 3), 'things': things[:40]}).encode())
    except Exception as error:   # no obstacle stop, and the walk goes on as before
        print('obstacle watch off: %r' % error, file=sys.stderr, flush=True)


class Guard:
    """The watch of one round, for the control loop. No call waits, and none may end a walk with an error."""

    def __init__(self, context, config, frames, poses, cancel):
        from ai_modules.navigation.latest_slot import LatestSlot
        self.seen, self.last, self.corridor, self.report, self.failed = LatestSlot(65536, context), 0, Corridor(), None, False
        self.process = context.Process(target=watch, args=(config, frames, poses, self.seen, cancel), daemon=True)
        self.process.start()

    def check(self, planner, now):
        """What blocks the way of the planner now, or None. Called before every update of the planner."""
        try:
            self.corridor.move(now, planner.held_vx, planner.held_wz)
            value = peek(self.seen, self.last)
            if value is not None:
                self.last, self.report = value[0], json.loads(value[1])
                self.corridor.see(self.report['stamp'], self.report['things'], now)
            look = planner.measurement
            if look:
                self.corridor.aim(look['stamp'], look['point'])
            return self.corridor.blocked(max(planner.held_vx, planner.vx))
        except Exception as error:
            if not self.failed:
                self.failed = True
                print('obstacle check failed: %r' % error, file=sys.stderr, flush=True)
            return None

    def looking(self, now, max_age_s):
        """The watch works: the newest picture that the corridor used is fresh and the check did not fail. Only then may a walk go farther than 3 m.
        A picture that came too late (PICTURE_AGE_S) says nothing about the way, so it does not count here either."""
        return not self.failed and 0 <= now - self.corridor.seen_s <= max_age_s and self.process.is_alive()

    def status(self):
        """For the log of the walk."""
        report = self.report or {}
        return {'watching': self.process.is_alive(), 'picture_s': report.get('stamp'), 'took_s': report.get('took_s'), 'things': report.get('things'),
                'in_the_way': None if self.failed else self.corridor.ahead()}

    def close(self):
        """After the cancel event was set."""
        self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
