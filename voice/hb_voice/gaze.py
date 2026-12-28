"""Where the robot turns its head while somebody talks with it: to the face in front of it.

Only while the conversation goes on (manners.py says when), a few times per second: the newest picture of the arm agent, the faces in it, and the
two head angles that point the face of the robot at one of them. run_r1 gets the angles behind the word of manners.py, moves the head smoothly and
drops them for a walk, a search, a pointing or Quest. Without a face the watcher of the YOLO process is asked where a person stands: somebody very
near or turned away has none. Pictures stay in memory. No microphone tells where a voice comes from, so it is the nearest person, not the talking one.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import socket
import time
from pathlib import Path
from typing import NamedTuple

from loguru import logger

AGENT = ("127.0.0.1", 5572)            # robot_agent.py, `glance` moves nothing and renews no lease
SEEN = "/run/hb-approach/seen.sock"    # the watcher of the YOLO process
OWNER_STATUS = Path("/run/hb/status.env")
ASSISTANT = Path(__file__).resolve().parents[2] / "assistant/app"
RATE_HZ = 5.
AFTER_S = 2.             # the look stays this long after the last sound
ANSWER_S = 8.            # and so long at most while an answer is on its way
YAW, PITCH = (-.63, .42), (-.13, .30)   # just inside kHeadYaw*, kHeadPitch* of RobotSpec.hpp; left and down are positive
SAME_RAD = math.radians(15)     # one person from picture to picture
KEEP_S = 1.5             # so long nobody else is looked at when the person is not found
STEADY_RAD = math.radians(3)    # less is not worth a movement
REST_S = .15             # a picture counts once the head has rested so long: picture and pose are not of the same moment
FACE_PX, FACE_M = 24, .16       # smaller faces (beyond about 3 m) belong to people who do not talk with the robot
BODY_SCORE, BODY_AGAIN, BODY_HIGH, BODY_AGE_S = .4, .3, .3, 1.5    # BODY_AGAIN: for one who is being looked at already


class Person(NamedTuple):
    yaw: float       # from the waist, as the head joints count
    pitch: float
    near: float      # the larger, the nearer


class Lens:
    """From a pixel to the head angles that point the face of the robot there. The camera sits in the head and looks 22 degrees down."""

    def __init__(self, folder: Path = ASSISTANT):
        import numpy as np
        with np.load(folder / "data/calibration/r1_camera.npz") as kept:
            (self.fx, _, self.cx), (_, self.fy, self.cy), _ = kept["camera_matrix"].tolist()
            self.k, self.size = kept["dist_coeffs"].ravel().tolist(), kept["image_size_wh"].tolist()
        self.mount = json.loads((folder / "experiments/r1_target_control/vision_config.json").read_text())["optical_to_head_rotation"]

    def angles(self, u: float, v: float, yaw: float, pitch: float) -> tuple[float, float]:
        """u and v as shares of the picture that was taken at these head angles."""
        x, y = (u * self.size[0] - self.cx) / self.fx, (v * self.size[1] - self.cy) / self.fy
        bent = math.hypot(x, y)
        angle = bent
        for _ in range(8):        # the fisheye formula, backwards
            s = angle * angle
            value = angle * (1 + s * (self.k[0] + s * (self.k[1] + s * (self.k[2] + s * self.k[3]))))
            slope = 1 + s * (3 * self.k[0] + s * (5 * self.k[1] + s * (7 * self.k[2] + s * 9 * self.k[3])))
            angle -= (value - bent) / slope
        side = math.sin(angle) / bent if bent > 1e-9 else 1.
        ray = (x * side, y * side, math.cos(angle))
        a, b, c = (sum(m * r for m, r in zip(row, ray)) for row in self.mount)     # head: ahead, left, up
        a, b = math.cos(yaw) * a - math.sin(yaw) * b, math.sin(yaw) * a + math.cos(yaw) * b
        a, c = math.cos(pitch) * a + math.sin(pitch) * c, math.cos(pitch) * c - math.sin(pitch) * a     # the pitch joint carries the yaw joint
        return math.asin(max(-1., min(1., b))), math.atan2(-c, a)


def _ask(connection, request, timeout_s):
    with connection:
        connection.settimeout(timeout_s)
        connection.sendall((json.dumps(request) + "\n").encode())
        with connection.makefile("rb") as stream:
            return json.loads(stream.readline(4_000_000) or b"{}")


def glance() -> dict | None:
    """The newest picture and the pose it was taken in, or None."""
    try:
        seen = _ask(socket.create_connection(AGENT, .5), {"method": "glance"}, 1.).get("result") or {}
    except (OSError, ValueError):
        return None
    return seen if "jpeg" in seen else None


def bodies() -> dict:
    """The people in the newest picture of the watcher."""
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(.2)
        connection.connect(SEEN)
        return _ask(connection, {"op": "people"}, .2)
    except (OSError, ValueError, AttributeError):   # AttributeError: no Unix sockets on Windows
        return {}


def quest(path=OWNER_STATUS) -> bool:
    try:
        return "high_teleop=1" in Path(path).read_text().split()
    except OSError:
        return False


def beside(a: Person, b: Person) -> float:
    return math.hypot(a.yaw - b.yaw, a.pitch - b.pitch)


class Gaze:
    """`aim` holds the angles for run_r1, or None. manners.follow says with `look` whether the conversation goes on."""

    def __init__(self, find, *, held=lambda: False, due=lambda: False, lens=None, glance=glance, bodies=bodies, quest=quest, clock=time.monotonic):
        self._find, self.held, self.due, self._lens = find, held, due, lens     # find(picture) -> faces; held(): a picture is being taken for an answer; due(): an answer is on its way
        self._glance, self._bodies, self._quest, self._clock = glance, bodies, quest, clock
        self.aim: tuple[float, float] | None = None
        self._on, self._person, self._seen_at, self._said = False, None, -math.inf, None
        self._pose, self._rests_since = None, -math.inf
        self._wake = asyncio.Event()

    def look(self, on: bool) -> tuple[float, float] | None:
        if on and not self._on:
            self._wake.set()
        elif not on:
            self._forget()
        self._on = on
        return self.aim

    def _forget(self):
        self.aim, self._person, self._seen_at, self._pose = None, None, -math.inf, None

    async def run(self) -> None:
        try:
            if self._lens is None:
                self._lens = await asyncio.to_thread(Lens)
        except Exception as error:
            logger.warning("The head does not follow people, the lens is unknown: {!r}", error)
            return
        while True:
            if not self._on:
                self._wake.clear()
                await self._wake.wait()
            began = self._clock()
            if not self.held():       # the head stands still for that picture
                try:
                    found = await asyncio.to_thread(self.people)
                    if found is not None and self._on and not self.held():
                        self.choose(*found)
                except Exception as error:   # the conversation goes on without it
                    self._say(f"nobody looked for: {error!r}")
            await asyncio.sleep(max(.02, 1 / RATE_HZ - (self._clock() - began)))

    def rests(self, yaw: float, pitch: float, speed: float = 0.) -> bool:
        """A nod, a shake or the way to a person: what a picture shows then lies elsewhere."""
        now = self._clock()
        if self._pose is None:
            self._pose, self._rests_since = (yaw, pitch), now if speed > .1 else -math.inf
        elif max(abs(yaw - self._pose[0]), abs(pitch - self._pose[1])) > STEADY_RAD:
            self._pose, self._rests_since = (yaw, pitch), now
        return now - self._rests_since >= REST_S

    def people(self) -> tuple[list[Person], list[Person]] | None:
        """By face, and by body for those without one. None when nothing is known: the head turns, or no face is seen and the watcher
        has no new picture, as while Qwen works. That is not the same as nobody."""
        if self._quest():
            return [], []
        faces = []
        seen = self._glance()
        if seen is not None:
            from PIL import Image
            state = seen["record"]["state_near_rpc_midpoint_proxy"]
            pose, speeds = state["q_rad"], state.get("dq_rad_s") or {}
            yaw, pitch = pose["head_yaw_joint"], pose["head_pitch_joint"]
            if not self.rests(yaw, pitch, max(abs(speeds.get(joint, 0.)) for joint in ("head_yaw_joint", "head_pitch_joint"))):
                return None
            picture = Image.open(io.BytesIO(base64.b64decode(seen["jpeg"])))
            whole, _ = picture.size
            picture.draft("RGB", (640, 360))     # half the size at a third of the time, and the finder works on 640 pixels
            wide, high = picture.size
            for face in self._find(picture.convert("RGB")):
                x0, y0, x1, y1 = face.box
                if (x1 - x0) * whole / wide >= FACE_PX:
                    faces.append(Person(*self._lens.angles((x0 + x1) / 2 / wide, (y0 + y1) / 2 / high, yaw, pitch), (x1 - x0) / wide / FACE_M))
        told = self._bodies()
        others = []
        known = told.get("captured_at_s", -math.inf) >= max(self._clock() - BODY_AGE_S, self._rests_since + REST_S)
        if known:
            for score, (x0, y0, x1, y1) in told["people"]:
                if score >= (BODY_SCORE if self._person is None else BODY_AGAIN) and y1 - y0 >= BODY_HIGH:
                    # The head is the top of the box; a box that begins at the edge of the picture goes on above it.
                    top = min(y1, y0 + .12 * (y1 - y0)) if y0 > .02 else 0.
                    others.append(Person(*self._lens.angles((x0 + x1) / 2, top, told["yaw_rad"], told["pitch_rad"]), (x1 - x0) / .45))
        return (faces, others) if faces or known else None

    def choose(self, faces: list[Person], others: list[Person]) -> None:
        now, before = self._clock(), self._person
        found = None
        if before is not None:
            for group in (faces, others):
                near = min(group, key=lambda p: beside(p, before), default=None)
                # Somebody without a face has the height of the box only, so the side decides.
                if near is not None and (beside(near, before) if group is faces else abs(near.yaw - before.yaw)) <= SAME_RAD:
                    found = near
                    break
        if found is None and (before is None or now - self._seen_at > KEEP_S):
            # Near counts, and the middle: somebody who talks with the robot stands before it.
            found = max(faces or others, key=lambda p: p.near * math.cos(min(1.4, abs(p.yaw))), default=None)
        if found is not None:
            self._person, self._seen_at = found, now
            aim = tuple(min(max(value, low), high) for value, (low, high) in zip(found, (YAW, PITCH)))
            if self.aim is None or math.dist(aim, self.aim) > STEADY_RAD:
                self.aim = aim
            self._say("the head follows a person")
        elif self._person is None:
            self._say("nobody to look at")
        # Otherwise the look stays until the conversation pauses: YOLO misses a body without a face now and then, and the head would swing.

    def _say(self, text: str) -> None:
        """One log line per change."""
        if text != self._said:
            self._said = text
            logger.info("Gaze: {}", text)
