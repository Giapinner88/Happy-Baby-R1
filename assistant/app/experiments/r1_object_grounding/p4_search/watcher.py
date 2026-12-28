"""The detector that never stops looking: what the open camera saw, kept in memory for the next search.

It runs as one thread of `yolo_engine.py serve`, so there is one engine and hb_assistant starts and ends it. A few times per
second it asks the arm agent for the newest picture (`glance`), looks for every word at once and remembers word, score, box and
direction. A search asks `recall` before it starts, `follow` while the head and the waist turn, and hands over its own pictures
with `learn` when it is done.

What is remembered is a hint and never a proof: the search takes a new picture and Qwen confirms the object in it.
Pictures are never stored, neither on disk nor here. A search, a walk, a gesture and Qwen go first: the watcher skips its turn.
"""
from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import urllib.request

SOCKET = Path("/run/hb-approach/seen.sock")
OWNER_STATUS = Path("/run/hb/status.env")
AGENT = ("127.0.0.1", 5572)
APP = Path(__file__).resolve().parents[3]
CAPTURE = re.compile(r"/tmp/r1_p4_capture_[a-f0-9]+")
HFOV_DEG = 110.            # the direction of a box orders views of 120 deg and aims a stop of the scan, not the arm
SAME_OBJECT_DEG = 12.
MISSES = 4                 # covering pictures without the object; every tile has its turn within three
MOVING_DEG_S = 10.         # while idle, a picture of a faster turn is not worth a look
SAME_POSE_DEG = 1.5        # head, waist and body: the old box still fits the new picture
PRESENT_S = 5.
FOLLOW_MAX_S = 15.


def apart(a, b):
    return abs((a - b + 180.) % 360. - 180.)


class Memory:
    """Words and directions of the last minutes. A direction holds while the robot turns on the spot, not after a step."""

    def __init__(self, remember_s=120., per_word=4):
        self.remember_s, self.per_word = remember_s, per_word
        self.lock = threading.Lock()
        self.words, self.moved_s = {}, -math.inf

    def forget(self, before_s):
        """The robot may stand somewhere else since then."""
        with self.lock:
            self.moved_s = max(self.moved_s, before_s)
            self._prune(-math.inf)

    def _prune(self, now):
        for word in list(self.words):
            self.words[word] = [e for e in self.words[word] if e["captured_at_s"] > self.moved_s
                                and now - e["captured_at_s"] <= self.remember_s and e["missed"] < MISSES]
            if not self.words[word]:
                del self.words[word]

    def add(self, view, found, sharp=True):
        """One picture. view: captured_at_s, body_deg, waist_deg, head_deg. found: (score, box from 0 to 1, word)."""
        stamp, axis = view["captured_at_s"], view["body_deg"] + view["waist_deg"] + view["head_deg"]
        with self.lock:
            if stamp <= self.moved_s:
                return
            seen = set()
            for score, box, word in sorted(found, key=lambda item: -item[0]):
                heading = axis + (.5 - (box[0] + box[2]) / 2) * HFOV_DEG       # positive is left
                entries = self.words.setdefault(word, [])
                old = next((e for e in entries if apart(e["heading_deg"], heading) <= SAME_OBJECT_DEG), None)
                if old is None:
                    old = {}
                    entries.append(old)
                elif id(old) in seen or old["captured_at_s"] >= stamp:
                    continue            # the best box of this picture, or a newer picture, has it already
                seen.add(id(old))
                old.update(word=word, score=round(float(score), 4), box=[round(float(v), 4) for v in box],
                           heading_deg=heading, missed=0, **view)
                entries.sort(key=lambda e: -e["captured_at_s"])
                del entries[self.per_word:]
            if sharp:                   # a smeared or dark picture does not show that something has gone
                for entries in self.words.values():
                    for e in entries:
                        if id(e) not in seen and e["captured_at_s"] < stamp and apart(e["heading_deg"], axis) < HFOV_DEG / 2 - SAME_OBJECT_DEG:
                            e["missed"] += 1
            self._prune(stamp)

    def recall(self, wanted, now):
        """Newest first. wanted: word -> lowest score."""
        with self.lock:
            self._prune(now)
            found = [{k: v for k, v in e.items() if k != "missed"} for word, floor in wanted.items()
                     for e in self.words.get(word, []) if e["score"] >= floor]
        return sorted(found, key=lambda e: (-e["captured_at_s"], -e["score"]))


def view_of(record, heading_deg=None):
    """The pose in a capture.json record, and how fast the camera turned."""
    state = record["state_near_rpc_midpoint_proxy"]
    q, dq = state["q_rad"], state["dq_rad_s"]
    if heading_deg is None:
        w, x, y, z = state["imu_quaternion_wxyz"]
        heading_deg = math.degrees(math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)))
    speed = math.degrees(max(abs(dq["head_yaw_joint"]), abs(dq.get("head_pitch_joint", 0.)),
                             abs(dq["waist_yaw_joint"]), abs(state["imu_gyroscope_rad_s"][2])))
    view = {"captured_at_s": record["rpc_midpoint_proxy_monotonic_s"], "body_deg": heading_deg,
            "waist_deg": math.degrees(q["waist_yaw_joint"]), "head_deg": math.degrees(q["head_yaw_joint"])}
    if not all(math.isfinite(v) for v in (speed, *view.values())):
        raise ValueError("nonfinite pose")
    return view, speed


def ask_agent(payload, timeout_s=3., address=None):
    with socket.create_connection(address or AGENT, 1.) as connection:
        connection.settimeout(timeout_s)
        connection.sendall((json.dumps(payload) + "\n").encode())
        with connection.makefile("rb") as stream:
            reply = json.loads(stream.readline(4000000))
    if reply.get("error"):
        raise RuntimeError(reply["error"])
    return reply["result"]


def standing(path=OWNER_STATUS):
    """False when somebody else may move the robot: Quest teleop, or a robot that is not armed and can be carried."""
    try:
        values = dict(line.split("=", 1) for line in Path(path).read_text().splitlines() if "=" in line)
    except OSError:
        return False
    return values.get("high_armed") == "1" and values.get("high_teleop") == "0"


def teleop_on(path=OWNER_STATUS):
    """Quest moves the robot. Nobody gives orders then, and the camera and the GPU are for the video of the headset."""
    try:
        return "high_teleop=1" in Path(path).read_text().split()
    except OSError:
        return False


def free_mb():
    try:
        with open("/proc/meminfo") as lines:
            for line in lines:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 1 << 20


class Watcher:
    def __init__(self, detector, config, clients=lambda: 0, ask=ask_agent, standing=standing, free_mb=free_mb, teleop_on=teleop_on):
        from front_gate import watch_floors
        self.detector, self.config, self.clients = detector, config, clients
        self.watch, self.floors = config["watch"], watch_floors(config, detector.names)
        self.ask, self.standing, self.free_mb, self.teleop_on = ask, standing, free_mb, teleop_on
        self.memory = Memory(self.watch["remember_s"])
        self.doing, self.follow_until, self.wake = None, 0., threading.Event()
        self.turn, self.learning, self.said = 0, [], None
        self.counts = {"pictures": 0, "work_s": 0.}
        self.people = {}            # who stands in the newest picture, for the head that follows a person, see hb_voice/gaze.py
        self.front, self.front_lock = None, threading.Lock()   # arm_room.Front: what stands before the robot, for the gestures

    # ---- from the assistant and the searches ----
    def note(self, line):
        """A line of hb_assistant: the action that runs now, or an empty line when it is over."""
        before, self.doing = self.doing, line.strip() or None
        if before in ("approach", "walk"):   # it walked: no direction holds any more, not even that of its own pictures
            self.memory.forget(time.monotonic())
            with self.front_lock:
                if self.front:
                    self.front.forget()
        if before and not self.doing:
            self.wake.set()     # a gesture may wait for the next two pictures

    def answer(self, request):
        now = time.monotonic()
        if request.get("op") == "recall":
            wanted = {str(word): float(floor) for word, floor in request["words"].items()}
            return {"entries": self.memory.recall(wanted, now), "paused": self.paused(), **self.counts}
        if request.get("op") == "front":
            with self.front_lock:
                known = self.front and ("after_s" not in request or self.front.seen_s > float(request["after_s"]))
                things = self.front.things(now) if known else None
            return {} if things is None else {"things": things}   # an empty list says that it is free
        if request.get("op") == "people":
            return self.people
        if request.get("op") == "follow":
            self.follow_until = now + min(FOLLOW_MAX_S, float(request["seconds"]))
            self.wake.set()
            return {"following": self.paused() is None}
        if request.get("op") == "learn":
            folders = [folder for folder in request["captures"][-6:] if CAPTURE.fullmatch(folder)]
            self.learning = (self.learning + folders)[-6:]
            return {"queued": len(folders)}
        raise ValueError("unknown request")

    # ---- the loop ----
    def following(self):
        return time.monotonic() < self.follow_until

    def paused(self):
        if self.free_mb() < self.watch["min_free_mb"]:
            return "low memory"
        if (self.doing or self.clients()) and not self.following():
            return "a task is running"
        return None

    def qwen_works(self):
        try:
            with urllib.request.urlopen(self.config["qwen_url"].split("/v1/")[0] + "/slots", timeout=.3) as reply:
                return any(slot.get("is_processing") for slot in json.loads(reply.read()))
        except Exception:
            return False                # not running, or a build without this page

    def say(self, text):
        """One log line per change, not one per attempt."""
        if text != self.said:
            print("watcher: " + text, file=sys.stderr, flush=True)
            self.said = text

    def look(self, jpeg, view, still=True, all_tiles=False, record=None):
        import cv2
        import numpy as np
        from front_gate import TILES, assess_image_quality
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("invalid picture")
        sharp = still and assess_image_quality(image, self.config)["ok"]
        tiles = range(TILES) if all_tiles else [self.turn % TILES]
        self.turn += 1
        height, width = image.shape[:2]
        found = self.detector.everything(image, self.floors, tiles, stop=self.paused)
        if record is not None:
            pose = record["state_near_rpc_midpoint_proxy"]["q_rad"]
            self.people = {"captured_at_s": view["captured_at_s"], "yaw_rad": pose["head_yaw_joint"], "pitch_rad": pose.get("head_pitch_joint", 0.),
                           "people": [[round(float(score), 3), [round(float(v), 4) for v in (x0 / width, y0 / height, x1 / width, y1 / height)]]
                                      for score, (x0, y0, x1, y1), word in found if word == "person"]}
        if record is not None and self.front and still:
            try:
                from ai_modules.navigation import obstacle_stop
                left_edge = obstacle_stop.left_bezel(image)
                with self.front_lock:
                    extra = {"left_edge": left_edge} if left_edge else {}
                    self.front.see(record, view["body_deg"], found, (width, height), self.memory.moved_s, **extra)
            except Exception as error:   # the memory of the search goes on without it
                self.say("no view of the room for the arms: %r" % error)
        self.memory.add(view, [(score, (x0 / width, y0 / height, x1 / width, y1 / height), word)
                               for score, (x0, y0, x1, y1), word in found], sharp)

    def step(self):
        """One turn. Returns False when there was nothing to do now."""
        following = self.following()
        if self.teleop_on():
            self.memory.forget(time.monotonic())
            self.say("Quest moves the robot, not looking")
            return False
        if self.paused() or not following and self.qwen_works():
            return False
        if not self.standing():
            self.memory.forget(time.monotonic())
        if self.learning and not following:
            folder = Path(self.learning.pop(0))
            view, _ = view_of(json.loads((folder / "capture.json").read_text()))
            self.look((folder / "frame.jpg").read_bytes(), view, all_tiles=True)
            return True
        glance = self.ask({"method": "glance"})
        if glance.get("unavailable") == "the camera is not free":   # the head that follows a person looks, too; the next turn is soon
            return False
        if glance.get("unavailable"):
            raise RuntimeError(glance["unavailable"])
        self.memory.forget(glance["stick_s"])
        view, speed = view_of(glance["record"], glance["body_heading_deg"])
        still = speed <= MOVING_DEG_S
        if still or following:
            self.look(base64.b64decode(glance["jpeg"]), view, still, record=glance["record"])
        return True

    def run(self):
        try:                            # only this thread: the searches are served at normal priority
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        while True:
            began, wait = time.monotonic(), 1. / self.watch["rate_hz"]
            self.wake.clear()
            try:
                if self.step():
                    self.counts["pictures"] += 1
                    self.counts["work_s"] = round(self.counts["work_s"] + time.monotonic() - began, 3)
                    self.say("looking")
            except Exception as error:  # never the end of the engine: look again later
                self.say("nothing seen: %r" % error)
                wait = .1 if self.following() else 5.
            else:
                wait = .01 if self.following() else max(.05, wait - (time.monotonic() - began))
            self.wake.wait(wait)

    def serve(self, path):
        def client(connection):
            with connection:
                try:
                    connection.settimeout(2)
                    with connection.makefile("rb") as stream:
                        request = json.loads(stream.readline(65536))
                    connection.sendall((json.dumps(self.answer(request)) + "\n").encode())
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    pass

        path = Path(path)
        path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen(4)

        def accept():
            while True:
                threading.Thread(target=client, args=(listener.accept()[0],), daemon=True).start()

        for target in (accept, self.run):
            threading.Thread(target=target, daemon=True).start()


def start(session, model_path, config_path, clients, path=None):
    """Called by `yolo_engine.py serve` with its engine. Returns the watcher, or None when it is off or cannot start."""
    try:
        import front_gate
        config = front_gate.validate_front_gate_config(json.loads(Path(config_path).read_text()))
        if not config["watch"]["enabled"]:
            return None
        detector = front_gate.Yolo26Detector(model_path)
        front_gate._SESSION_CACHE[(detector.model_path, "gpu")] = session
        watcher = Watcher(detector, config, clients)
        try:
            sys.path.append(str(APP))
            from ai_modules.navigation.arm_room import Front
            watcher.front = Front.load(Path(config_path).with_name("approach.json"))
        except Exception as error:      # no gesture then, for nobody knows what is in front; the searches lose nothing
            print("no view of the room for the arms: %r" % error, file=sys.stderr, flush=True)
        watcher.serve(path or SOCKET)
        return watcher
    except Exception as error:
        print("the watcher did not start: %r" % error, file=sys.stderr, flush=True)
        return None


# ---- used by a search, which is another process: without a watcher every answer is "nothing" ----
def _call(request, path=None, timeout_s=.5):
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(timeout_s)
            connection.connect(str(path or SOCKET))
            connection.sendall((json.dumps(request) + "\n").encode())
            with connection.makefile("rb") as stream:
                return json.loads(stream.readline())
    except (OSError, ValueError, AttributeError):       # AttributeError: no Unix sockets on Windows
        return {}


def recall(words, path=None):
    """What was seen of these words (word -> lowest score), newest first."""
    return _call({"op": "recall", "words": words}, path).get("entries", []) if words else []


def follow(seconds, path=None):
    """Look as fast as possible for this long although a search runs; 0 ends it."""
    return _call({"op": "follow", "seconds": seconds}, path).get("following", False)


def learn(folders, path=None):
    return _call({"op": "learn", "captures": [str(folder) for folder in folders]}, path).get("queued", 0) if folders else 0


def front(path=None, after_s=None):
    """What stands right before the robot, see arm_room.Front.things. None: nobody knows, also when the watcher does not run.
    `after_s`: what was seen before this moment does not count, the robot has moved since."""
    return _call({"op": "front", **({} if after_s is None else {"after_s": after_s})}, path, .2).get("things")
