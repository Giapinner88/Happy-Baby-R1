"""Reuse P4/P6 and native gesture protocols. Never publish DDS motor commands."""
import importlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import uuid

from hb_voice import sayings

from . import circle_lines, far_lines, way_lines


NEAR_M, FAR_M = 1.3, 3.


def _distance(detail, sample=None):
    """"near", "far", or None when that is not known. Only a range that rests on the floor counts: the depth model read 1.1 to 1.6 m for
    things at 1.3 to 6.5 m, and "ground_plane_limit" is a limit. The floor range of a thing on a table is too long, never too short:
    "near" stays true, "far" does not (a table at 0.25 m, a TV at 4.6 m read as 10.57 m). So "far" needs the range sample of
    object_range.py, which weighs what the thing stands on; its samples carry "thing"."""
    metres, source = (detail or {}).get("range_used_m"), (detail or {}).get("range_source")
    if source not in ("ground_plane", "support_plane") or not isinstance(metres, (int, float)) or not math.isfinite(metres):
        return None
    if metres <= NEAR_M:
        return "near"
    return "far" if metres >= FAR_M and isinstance((sample or {}).get("thing"), dict) else None


def _search_answer(task, status, distance=None):
    """Pick a stable line so the pointing narration and the final status agree."""
    if status == "found" and distance is not None:
        status = "found_" + distance
    key = (task["request_id"], status) if task.get("request_id") else None
    return sayings.pick(sayings.FOUND[status], key)


# What to say instead when the task ended like this after TURNING; the answers of the last three come from the search itself.
AFTER_TURN = {"target_lost_after_recenter": "Ơ, quay lại thì mình chưa thấy rõ nó nữa, bạn chỉ lại giúp mình nhé.",
              "target_unreachable": None, "needs_clarification": None, "needs_body_turn": None}


class Narration:
    """Says one sentence as soon as the arm starts towards the object, and keeps the arm there until the sentence is over.

    The arm needs 3 to 5 s to get there. Waiting for that looked like a robot that points and says nothing (2026-12-23).
    A sentence that is over before the arm arrives changes nothing: the agent holds every target for its own `hold_s`.

    step() is called every poll while the arm agent executes a target. hb_voice touches `marker` every 0.25 s while the speaker
    plays and removes it 0.6 s after the last sound, so its end is the end of the sentence. The arm agent lowers the arm by
    itself at the end of the hold, so a dead voice process or a dead assistant cannot leave it up.
    """
    HOLD_S = 10.   # the longest hold asked from the agent, counted from the moment the sentence is handed over
    # Without a sound by then nothing will be said. Text reached the speech service 0.8 to 1.5 s after a turn (FIX_PLAN.md, P50 and
    # P95, push to talk); the speech service and the speaker were never timed, so this leaves them more than twice that.
    START_S = 5.
    MAX_JOINT_ERROR_DEG = 20.  # arm sag is below 8 deg per joint; beyond this the owner did not let the arm follow

    def __init__(self, agent, say, marker, on_point=None):
        self.agent, self.say, self.marker, self.on_point = agent, say, Path(marker), on_point
        self.stage = None      # None -> "turning" -> "pointing" (or None -> "pointing"): at most one final sentence
        self.since = None      # when the current sentence got the speaker
        self.earlier = False   # whether another sentence was already playing when the current one was handed over
        self.refused = None    # joint error of an arm that did not follow
        self.done = self.heard = self.arrived = self.turned = False

    def _announce(self, stage, say):
        """Move speech state forward and start tracking playback of THIS sentence only."""
        self.stage = stage
        self.earlier = self.speaking()  # another sentence is still playing: ours comes after it
        self.heard = False              # never reuse heard=True from an earlier utterance such as TURNING
        self.since = time.monotonic()
        say()

    def turning(self, say, *, final=False):
        """The object was accepted and a waist or body turn begins: `say` replaces the sentence at the start of the arm.
        final=False means `say` is only the preliminary TURNING notice, so `on_point` speaks the found sentence at hold.
        final=True means `say` already is the found/arrived sentence, so `on_point` must never fire after it."""
        if self.stage is None:
            self.turned = True
            self._announce("pointing" if final else "turning", say)

    def correction(self, error_deg=None, ended=None):
        """{"correction": ...} for the result when the sentence promised a pointing that did not come, else {}.
        The sentence is already the answer of the call, so whoever spoke it says this once the task has ended.
        `ended` is the result of a search, None for a pointing after a walk that failed."""
        error = error_deg if self.refused is None else self.refused
        if self.stage is None:
            return {}
        if ((ended or {}).get("action") or {}).get("status") == "arm_stuck":
            return {"correction": sayings.pick(sayings.ARM_STUCK)}
        if error is not None and not error <= self.MAX_JOINT_ERROR_DEG:
            return {"correction": sayings.pick(sayings.NOT_POINTED)}
        status = (ended or {}).get("status")
        if status not in ("found", "cancelled"):
            return {"correction": self.turned and (AFTER_TURN.get(status) or status in AFTER_TURN and ended.get("answer")) or sayings.pick(sayings.NOT_POINTED)}
        return {}

    def speaking(self):
        try:
            return time.time() - os.stat(self.marker).st_mtime < 1.
        except OSError:
            return False

    def step(self):
        if self.done:
            return
        try:
            if not self.arrived:
                arm = self.agent("pointing")
                phase = arm.get("phase")
                if self.stage is None and phase not in ("moving", "holding"):
                    return
                if phase == "holding":
                    if not arm["max_joint_error_deg"] <= self.MAX_JOINT_ERROR_DEG:
                        self.refused, self.done = arm["max_joint_error_deg"], True
                        self.agent("release")
                        return
                    self.arrived = True
                    self.agent("hold", seconds=self.HOLD_S)
                    if self.stage == "turning" and self.on_point is not None:
                        self._announce("pointing", self.on_point)
                        return
                if self.stage is None:
                    self._announce("pointing", self.say)
                    return
            speaking = self.speaking()
            if self.earlier:
                self.earlier = speaking
                if not speaking:
                    self.since = time.monotonic()  # START_S counts from when the speaker is free for this sentence
            elif speaking:
                self.heard = True
            elif self.arrived and (self.heard or time.monotonic() - self.since > self.START_S):
                self.agent("hold", seconds=0)
                self.done = True
        except (OSError, RuntimeError, ValueError):
            pass  # the agent is gone or restarting: the motion itself reports it


class RobotBackends:
    def __init__(self, config):
        self.config = config
        self.approach = None
        self.search = None
        profile = json.loads(Path(config["approach_config"]).read_text())
        # Manager is reused directly, so retain the same process lock as its CLI.
        self.instance = open(profile["instance_lock"], "a")
        fcntl.flock(self.instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        app = Path(config["app_root"])
        for path in (app, app / "experiments/r1_object_grounding/p6_robot_local"):
            sys.path.insert(0, str(path))
        try:
            importlib.import_module("runtime").validate_config(profile)
        except Exception as exc:  # the rest of the robot works without a walk, but nobody should find out only from a walk that does not begin
            print("r1_assistant: NO WALK WILL BEGIN, %s is wrong: %r" % (config["approach_config"], exc), file=sys.stderr, flush=True)
        if config["mode"] == "execute":
            try:
                self._agent("release")  # an arm that a previous, dead assistant left pointing
            except Exception:
                pass  # no agent, or it restarts: then nothing commands the arm
            try:
                module = importlib.import_module("runtime")
                module.SPARE.keep(module.sensor_command(profile))  # the walk finds its camera open
            except Exception as exc:
                print("r1_assistant: no spare camera: %r" % exc, file=sys.stderr, flush=True)

    def owner(self, command, request_id=None, gesture_id=None):
        request_id = request_id or uuid.uuid4().hex
        payload = {"v": 1, "request_id": request_id, "command": command,
                   "gesture_id": gesture_id, "source": "voice"}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1.5)
            connection.connect(self.config["gesture_socket"])
            connection.sendall(json.dumps(payload).encode() + b"\n")
            with connection.makefile("rb") as reader:
                raw = reader.readline(65537)
        if len(raw) > 65536 or not raw.endswith(b"\n"):
            raise ValueError("invalid gesture reply size")
        result = json.loads(raw)
        if (not isinstance(result, dict) or type(result.get("ok")) is not bool
                or not isinstance(result.get("status"), str)
                or result.get("request_id", request_id) != request_id):
            raise ValueError("invalid gesture owner reply")
        return result

    # Temporarily disable camera-based front-room refusal for gestures and 360-degree circles (pre-2026-12-25 behavior).
    # Verbal confirmation before circling still runs in hb_voice. Flip back to True once arm_room is redesigned.
    FRONT_ROOM_CHECK_ENABLED = False

    def start_gesture(self, task):
        if self.config["mode"] == "shadow":
            return {"ok": True, "status": "shadow", "executed": False}
        if self.FRONT_ROOM_CHECK_ENABLED:
            things = self._seen_near()
            if things is None:
                return {"ok": False, "status": "cannot_see", "answer": sayings.NO_GESTURE}
            from ai_modules.navigation import arm_room
            thing = arm_room.hit(task["gesture_id"], things)
            if thing:
                return {"ok": False, "status": "no_room", "answer": way_lines.room(thing), "obstacle": thing}
        self.look_ahead(wait=False)
        return self.owner("play", task["request_id"], task["gesture_id"])

    moved_s = None  # when the last task that may move the robot ended: older pictures show another place
    beside = None   # (furniture, time): what the last walk stopped at. The camera sees its foot no longer.

    def _still_beside(self, turned_deg):
        """[the furniture at which the last walk ended] while the robot has not moved since, else []."""
        beside = self.beside
        if not beside:
            return []
        moved = self._agent("state", since_s=beside[1])["moved_since"]
        if moved["stick"] or moved["turned_deg"] is None or abs(moved["turned_deg"]) > turned_deg:
            self.beside = None
            return []
        return [beside[0]]

    def _stands_at(self, result):
        """Remembers the furniture at which a walk ended. Other things and people may be gone when a gesture is asked for: the camera knows."""
        thing = result.get("at_furniture") or result.get("obstacle")
        self.beside = (thing, time.monotonic()) if thing and thing.get("wide") else None
        return result

    def check_inputs(self, task, cancel):
        """Read-only: raises when model files, camera or calibration cannot support an approach. Nothing moves."""
        config = json.loads(Path(self.config["approach_config"]).read_text())
        if config["execute"] != (self.config["mode"] == "execute"):
            raise ValueError("assistant/approach mode mismatch")
        importlib.import_module("runtime").check_inputs(config, cancel)

    def run(self, task, cancel, progress, admit=None):
        try:
            return self._run(task, cancel, progress, admit)
        finally:
            if task["action"] != "gesture":
                self.moved_s = time.monotonic()

    def _run(self, task, cancel, progress, admit):
        action = task["action"]
        if self.config["mode"] == "shadow" and action != "approach":
            return {"status": "shadow", "executed": False,
                    "answer": "Bây giờ mình chỉ nhìn thôi, chưa làm động tác được nha."}
        if action == "gesture":
            while True:
                state = self.owner("status")
                progress(state)
                if state.get("ok") is not True:
                    raise RuntimeError("gesture status rejected")
                if state["status"] == "idle":
                    return {"status": "cancelled" if cancel.is_set() else "completed",
                            "owner": state, "answer": "Mình làm xong rồi nè."}
                cancel.wait(self.config["poll_s"]) if not cancel.is_set() else time.sleep(self.config["poll_s"])
        if action == "turn":
            return self._turn(task, cancel)
        self.look_ahead()
        if action == "walk":
            self.beside = None
            return self._stands_at(self._walk(task, cancel, progress))
        if action == "circle":
            return self._circle(task, cancel, progress)
        if action == "find_and_point":
            self.known = None
            result = self._find_and_point(task, cancel, progress)
            self._remember(task, result)
            if result.get("status") == "found":
                result["answer"] = result.pop("said", None) or _search_answer(task, "found", _distance(result.get("action")))
                result["pointing_accuracy_verified"] = False
                reason = (result.get("action") or {}).get("range_fallback_reason")
                if reason:
                    result["range_fallback_reason"] = reason
                    print("r1_assistant: pointed with the assumed range, not a measured one: %s" % reason, file=sys.stderr, flush=True)
            elif result.get("status") == "not_found_in_observed_views" and not result.get("similar"):
                result["answer"] = _search_answer(task, "not_found_in_observed_views")
            return result
        if action == "approach":
            try:
                self.beside = None
                return self._stands_at(self._approach(task, cancel, progress, admit))
            finally:
                self._drop_loaded()  # not found or cancelled: the round that would have used it never came
        raise ValueError("unknown action")

    # "Quay trái", "quay phải": waist and head only, never a step. (waist, head) in degrees, left is positive. The same order once more,
    # while it still looks there, turns further. The head reaches less far to the left than to the right.
    VIEWS = {"left": ((45, 20), (85, 25)), "right": ((-45, -20), (-85, -35)),
             "back": ((-85, -35),)}  # over the right shoulder, as far as it goes: a part of what is behind
    VIEW_S = 20.    # then it looks ahead again by itself; the arm agent lets go after 35 s without a word from us
    view = None     # (side, how far) while the waist is turned by such an order
    view_lock = threading.RLock()

    def look_ahead(self, wait=True):
        """Ends the look to a side: the waist goes back to the centre before anything else moves."""
        def back():
            with self.view_lock:
                if self.view is not None:
                    self.view = None
                    self._release_arm(self.RELEASE_RETRY_S)  # from 85 deg the waist needs longer than one answer of the agent
        if wait:
            back()
        elif self.view is not None:
            threading.Thread(target=back, daemon=True).start()

    def _turn(self, task, cancel):
        side = task["query"]
        with self.view_lock:
            before, self.view = self.view, None
        try:
            if side == "front" or before is None or before[0] != side:
                self._release_arm(self.RELEASE_RETRY_S)  # to the other side it goes through the centre anyway; also clears an old fault
            if side == "front":
                return {"status": "completed", "answer": "Mình nhìn thẳng lại rồi nè."}
            far = min(before[1] + 1, len(self.VIEWS[side]) - 1) if before and before[0] == side else 0
            waist, head = self.VIEWS[side][far]
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            head_only = False
            try:
                try:
                    self._agent("move_waist", 12, waist_deg=waist, head_yaw_deg=head)
                except RuntimeError as exc:
                    if not far or cancel.is_set() or "waist did not move" in str(exc):
                        raise
                    self._release_arm(self.RELEASE_RETRY_S)  # the stick had ended the first look meanwhile: begin again
                    far, (waist, head) = 0, self.VIEWS[side][0]
                    self._agent("move_waist", 12, waist_deg=waist, head_yaw_deg=head)
            except RuntimeError as exc:
                if "waist did not move" not in str(exc) or cancel.is_set():
                    raise
                head_only = True
                self._agent("move_waist", 12, waist_deg=0, head_yaw_deg=head)
        except Exception as exc:
            self._release_arm(self.RELEASE_RETRY_S)
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            return {"status": "failed", "reason": repr(exc), "answer": sayings.pick(sayings.TROUBLE)}
        if cancel.is_set():  # the cancel came before the goal was there
            self._release_arm(self.RELEASE_RETRY_S)
            return {"status": "cancelled", "answer": "Mình dừng rồi."}
        mine = self.view = (side, far)
        timer = threading.Timer(self.VIEW_S, self._view_over, (mine,))
        timer.daemon = True
        timer.start()
        return {"status": "completed", "waist_deg": 0 if head_only else waist, "head_yaw_deg": head, "answer": "Mình quay rồi nè."}

    def _view_over(self, mine):
        with self.view_lock:
            if self.view is mine:
                self.view = None
                try:
                    self._release_arm(self.RELEASE_RETRY_S)
                except Exception as exc:
                    print("r1_assistant: look to the side: %r" % exc, file=sys.stderr, flush=True)

    def _walk(self, task, cancel, progress):
        """A short straight walk that the person confirmed. Forward it needs the obstacle watch; backward nothing looks at the way."""
        from experiments.r1_object_grounding.p6_robot_local import straight_walk
        direction, _, metres = task["query"].partition(" ")
        module = importlib.import_module("runtime")
        apv, way, self.known = None, None, None  # the direction of the last object is another one after the walk
        try:
            straight_walk.check(direction, float(metres))
            self._release_arm()  # arms and waist are the gait's own while it steps
            module.owner_permits()
            stopped = None
            if direction == "forward":
                way = module.WayWatch(json.loads(Path(self.config["approach_config"]).read_text()), float(metres), cancel)
                stopped = way.check(time.monotonic(), 0.) if way.ready(self.WATCH_START_S) else {"reason": "watch_off", "obstacle": None}
                module.owner_permits()  # the camera needed its time
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            if stopped:
                result = dict(stopped, commanded_m=0., complete=False)
            else:
                apv = module.APV(release_after_stop=True)
                progress({"phase": "walking"})
                result = straight_walk.walk(apv, direction, float(metres), cancel, **({"look": way.check} if way else {}))
            answer = way_lines.sentence(result.get("obstacle")) if result.get("reason") == "obstacle_ahead" else self.ROLLING_ENDS.get(result.get("reason"))
            result.update(status="completed" if result["complete"] else "failed",
                          answer="Xong rồi nè." if result["complete"] else answer or sayings.pick(sayings.TROUBLE))
        except Exception as exc:
            result = {"status": "failed", "reason": repr(exc), "answer": sayings.pick(sayings.TROUBLE)}
            if "owner ACK rejected: status=10 " in str(exc):  # a controller without the backward limit
                result.update(answer="Mình chưa đi lùi được, nên mình đứng yên nhé.")
            elif "owner ACK rejected" in str(exc):
                result.update(owner_revoked=True)  # the reason tells why, see runtime.lost_lease
            if apv is None and getattr(exc, "apv_cleanup", None):
                result["stop"] = exc.apv_cleanup
        finally:
            try:
                if apv is not None:
                    stop = apv.close()
            finally:
                if way is not None:
                    way.close()
        if apv is not None:
            result.update(stop=stop, motion_requests_sent=apv.sequence)
        if cancel.is_set():
            result.update(status="cancelled", answer="Mình dừng rồi.")
        return result

    WATCH_START_S = 6.   # the camera and the watch start here, without a search before them that hides their time
    TURN_ROOM_M = .60   # from the middle of the pelvis: what a turning robot may touch, low things too: the feet meet them. See circle_refusal

    def _seen_near(self):
        """What stands before the robot, for a gesture and for a circle: an empty list says that it is free. None: nobody knows, for the watcher
        is off or dead, has no two fresh pictures of this place, or a check failed. It takes no picture and waits for none.
        The camera sees the front only, never what is beside or behind the robot: that is why the person is asked before a circle."""
        try:
            for path in (Path(self.config["app_root"]), Path(self.config["app_root"]) / "experiments/r1_object_grounding/p4_search"):
                if str(path) not in sys.path:
                    sys.path.append(str(path))
            import watcher
            from ai_modules.navigation import arm_room
            things = watcher.front(after_s=self.moved_s)
            return things if things is None else [*things, *self._still_beside(arm_room.TURNED_DEG)]
        except Exception as exc:
            print("r1_assistant: what is in front: %r" % exc, file=sys.stderr, flush=True)
            return None

    def circle_refusal(self):
        """Why the robot cannot turn all the way round where it stands, or None. Asked twice: before the robot asks the person, and before it turns."""
        if self.config["mode"] == "shadow" or not self.FRONT_ROOM_CHECK_ENABLED:
            return None
        things = self._seen_near()
        if things is None and os.environ.get("HB_SIM_NETNS") != "1":  # only the simulation, which sets this, may turn without that look
            return {"status": "cannot_see", "answer": sayings.pick(sayings.CIRCLE_NOT_BEGUN)}
        thing = min((t for t in things or () if t["distance_m"] < self.TURN_ROOM_M), key=lambda t: t["distance_m"], default=None)
        if thing:
            print("r1_assistant: circle refused (no_room): %s" % json.dumps(thing, ensure_ascii=False), file=sys.stderr, flush=True)
            return {"status": "no_room", "obstacle": thing, "answer": sayings.pick(sayings.CIRCLE_NO_ROOM)}
        return None

    def _circle(self, task, cancel, progress):
        """All the way round on the spot, after a yes of the person. The arm agent turns the body, as for the search, and measures it."""
        refusal, result = self.circle_refusal(), {}
        if refusal:
            return refusal
        try:
            self._release_arm(self.RELEASE_RETRY_S)  # arms and waist are the gait's own while it steps
            importlib.import_module("runtime").owner_permits()
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            progress({"phase": "circling"})
            result = self._agent("circle", 6, side=task["query"])
            while result["phase"] != "ended" and not cancel.is_set():
                cancel.wait(.1)
                result = self._agent("circle_state")
        except Exception as exc:
            result = {**result, "complete": False, "error": repr(exc)}
        finally:
            self._release_arm(self.RELEASE_RETRY_S)  # raises when nobody confirms that the yaw is given back: then it is a fault, see recover()
        end = time.monotonic() + self.CIRCLE_REST_S
        while result.get("phase", "ended") != "ended" and time.monotonic() < end:  # stopped on the way: how far it came is known when it stands
            time.sleep(.1)
            try:
                result = {**self._agent("circle_state"), **({"error": result["error"]} if "error" in result else {})}
            except Exception:
                break
        stopped = cancel.is_set() and not result.get("complete")
        status = "completed" if result.get("complete") else "cancelled" if stopped else "failed"
        return {**result, "status": status, "answer": circle_lines.ending(result, stopped)}

    CIRCLE_REST_S = 2.5   # longest wait for the measurement after a stop, the agent needs 1 s
    KNOWN_S = 60.   # a walk to the object that was just found starts without a search
    known = None     # (words, direction, time) of the object of the last find

    # Where the thing is, seen from the robot. "Bên phải cái bàn" and "sau lưng mình" are no such place.
    _PLACE = re.compile(r"(?:\s+(?:nằm|ở|phía|đằng|bên|tay|tít))*\s+(?:(?<=bên\s)(?P<right>phải)|(?<=bên\s)(?P<left>trái)|(?<=phía\s)(?:(?P<right2>phải)|(?P<left2>trái))"
                        r"|(?<=tay\s)(?:(?P<right3>phải)|(?P<left3>trái))|sau\s+lưng|(?<=(?:phía|đằng)\s)sau|(?<=bên\s)sau|sau(?=\s+(?:bạn|robot|em)\b))"
                        r"(?:\s+(?:của\s+)?(?:bạn|robot|em))?(?:\s+(?:đấy|ấy|đó|kia|này|nhé|nha|đi|với|giúp|ạ))*[\s.!?,]*$", re.IGNORECASE)

    @classmethod
    def _bare(cls, query):
        """The thing without the place, which is over once the robot has turned to it."""
        return cls._PLACE.sub("", query)

    @classmethod
    def _side(cls, query):
        """"left", "right", "behind" or None."""
        place = cls._PLACE.search(query)
        if place is None:
            return None
        return next((name.rstrip("23") for name, word in place.groupdict().items() if word), "behind")

    @classmethod
    def _words(cls, query):
        """The thing, without a leading "cái" and without the side."""
        return re.sub(r"^(?:cái|chiếc|con|quả)\s+", "", cls._bare(" ".join(query.lower().split())))

    def _remember(self, task, result):
        target = result.get("target") or {}  # also there when the pointing was cut off by the order to walk
        if all(isinstance(target.get(key), (int, float)) and math.isfinite(target[key]) for key in ("heading_deg", "elevation_deg")):
            self.known = (self._words(task["query"]), target, time.monotonic(), self._side(task["query"]))

    def _known_target(self, task):
        """The direction of the object that was just found, for one walk. The walk still sees it in a new picture first."""
        known, self.known = self.known, None
        if known and time.monotonic() - known[2] <= self.KNOWN_S and known[0] == self._words(task["query"]):
            side = self._side(task["query"])
            if side in (None, known[3]) or self._lies(known[1]["heading_deg"], side):
                return known[1]
        return None

    def _lies(self, heading, side):
        """Whether the found object is on that side of the robot now. "Đi tới cái ghế sau lưng bạn" after the one in front was found means another one."""
        try:
            off = (heading - self._agent("state")["body_heading_deg"] + 180) % 360 - 180
        except Exception:
            return False  # then the search looks there itself
        return abs(off) >= 90 if side == "behind" else off * (1 if side == "left" else -1) >= 30

    # Reasons a round can end with; see RollingApproach. Any reason starting with "target_lost" is a loss too.
    CAMERA_GOAL = ("estimated_visual_goal", "goal_reached_kinematic")
    LOST_TARGET = ("alignment not converged", "initial visual measurement timeout", "visual recheck timeout")
    MIN_ROUND_S = 15.  # a new round needs this much of the shared time budget to be worth starting
    # Ends of a rolling round that are neither arrival nor loss. Anything else, a fault included, gets the generic failure.
    ROLLING_ENDS = {
        "too_close": "Mình đứng hơi gần vật rồi mà không đi lùi được nên dừng ở đây.",
        "depth_no_progress": "Mình đi mà thấy vật không gần thêm, nên mình dừng lại, bạn kiểm tra giúp mình nhé.",
        "watch_off": "Mình chưa nhìn được lối đi phía trước nên mình đứng đây cho an toàn nha.",
    }
    # Stopped before the object, which is still there: said with what is left, and "đi tiếp đi" goes on without a search.
    NOT_YET = ("insufficient_motion_budget", "commanded distance budget", "leg_limit", "range_unsure", "visual segment time budget")

    def _search_blocked(self, state, config):
        """Why the robot may not look around again after a lost-target round, or None. Search moves it, so ask first."""
        stop = state.get("stop") or {}
        if (stop or state.get("motion_requests_sent", 0)) and stop.get("stop_acknowledged") is not True:
            return "stop not acknowledged"
        if config.get("release_owner_after_stop") and stop and stop.get("release_acknowledged") is not True:
            return "release not acknowledged"
        try:
            importlib.import_module("runtime").owner_permits()
        except Exception as exc:
            return "owner does not permit: %s" % exc
        return None

    def _last_heading(self, state):
        """Heading of the last measured position of a lost object, so that the next search tries that one before its twins. None: unknown."""
        look = state.get("last_look")
        try:
            arm = self._agent("state", since_s=look["stamp"])
            return arm["body_heading_deg"] - arm["moved_since"]["turned_deg"] + math.degrees(math.atan2(look["point"][1], look["point"][0]))
        except Exception:
            return None  # only a preference: the search still looks everywhere

    CAMERA_IN_PELVIS_M = (.0275, .4205)  # ahead and up, head straight ahead: the search measures the elevation from the camera

    def _remember_way(self, task, state):
        """The robot stopped because something was in the way. "Đi tiếp đi" within KNOWN_S walks to the very same object without a search."""
        heading, point = self._last_heading(state), (state.get("last_look") or {}).get("point")
        if heading is not None and point:
            (ahead, up), away = self.CAMERA_IN_PELVIS_M, math.hypot(point[0], point[1])
            self.known = (self._words(task["query"]), {"heading_deg": heading, "elevation_deg": math.degrees(math.atan2(point[2] - up, max(away - ahead, .1)))},
                          time.monotonic(), None)

    loaded = None  # the perception process of the next round, while its depth model loads during the search

    def _load_model(self):
        """Never a reason to fail: without it the round loads the model itself, after the search."""
        try:
            config = json.loads(Path(self.config["approach_config"]).read_text())
            if self.loaded is not None and self.loaded.fits(config):
                return  # a second search in the same order; loading again cost 3 s of GPU just before the first step
            self._drop_loaded()
            self.loaded = importlib.import_module("runtime").preload(config)
        except Exception as exc:
            print("r1_assistant: depth model not preloaded: %r" % exc, file=sys.stderr, flush=True)

    def _drop_loaded(self):
        loaded, self.loaded = self.loaded, None
        if loaded is not None:
            loaded.close()

    def _face(self, task, cancel, progress):
        """P4 search in face-only mode, then release the search owner so approach can take the APV."""
        self._load_model()
        faced = self._search(task, cancel, face_only=True)
        progress({"phase": "search", "search": faced})
        if faced.get("status") == "found":
            try:
                from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
                call_agent({"method": "release"}, timeout_s=2)
            except Exception as exc:
                faced["release_error"] = str(exc)
        return faced

    def _approach_round(self, task, cancel, progress, config, admit=None):
        module = importlib.import_module("runtime")
        module.validate_config(config)
        self.approach = module.Manager(config, admit)
        if cancel.is_set():
            return {"status": "cancelled", "active": False}, 0.
        self.approach.loaded, self.loaded = self.loaded, None  # the manager owns it now
        code, admitted = self.approach.submit({"query": task["query"], **({"target": task["target"]} if "target" in task else {})})
        if code != 202:
            return dict(admitted, active=False), 0.
        used, legs, limit, self.asked_way = 0., 0, None, None
        while True:
            if cancel.is_set():
                self.approach.cancel.set()
            state = self.approach.snapshot()
            if isinstance(state.get("total_commanded_m"), (int, float)):
                used = max(used, float(state["total_commanded_m"]))
            if type(state.get("segment_index")) is int:
                legs = max(legs, state["segment_index"])
            limit = state.get("distance_limit_m") or limit
            if self.asked_way is None and not cancel.is_set() and "obstacle_ahead" in (state.get("stop_reason"), state.get("reason")):
                # Said while the robot comes to rest, not when the task has closed the camera and the depth model seconds later.
                self.asked_way = way_lines.sentence(state.get("obstacle"), task.get("query") or "")
                state = dict(state, say={"status": "blocked", "answer": self.asked_way})
            progress(state)
            if not state["active"] or state.get("arrived"):  # arrived: it stands and has let go of the legs, only the camera still closes
                return dict(state, legs_used=legs, distance_limit_m=limit), used
            time.sleep(self.config["poll_s"])

    CLOSE_TIMEOUT_S = 10.  # the depth worker is asked, terminated and killed within about 3 s

    def _closed(self):
        """The final report of the round, once its camera and depth worker are gone: only then may another task start."""
        end = time.monotonic() + self.CLOSE_TIMEOUT_S
        while self.approach.snapshot()["active"] and time.monotonic() < end:
            time.sleep(.02)
        state = self.approach.snapshot()
        if state["active"]:
            raise RuntimeError("the camera of the walk did not close")
        return state

    def _approach(self, task, cancel, progress, admit=None):
        """Find + face, then walk; if the object is gone or moved when a round ends, look for it again and re-approach.

        A round that ends by camera (estimated_visual_goal) is final. A round that loses the target stops at once (STOP and
        RELEASE acknowledged, owner still permitting), then triggers a new find + face (head scan / 180 deg turn) and a new
        round, whose fresh grounding and depth either confirm the goal without moving or walk to the object's new place.
        Bounded by relocate_rounds, the shared commanded-distance budget and relocate_time_s (shared by all rounds).
        """
        self.approach = None  # the walk of an earlier order says nothing about this one, see recover()
        settings = self.config.get("search", {})
        execute = self.config["mode"] == "execute"
        config = json.loads(Path(self.config["approach_config"]).read_text())
        if config["execute"] != execute:
            raise ValueError("assistant/approach mode mismatch")
        search = execute and settings.get("approach_search", False)
        moved = False
        known = self._known_target(task)
        if search:
            if known:
                task = dict(task, query=self._bare(task["query"]))
            faced = self._face(dict(task, known_target=known) if known else task, cancel, progress)
            task = dict(task, query=self._bare(task["query"]))  # it has turned: "sau lưng" would now be the other way round
            if faced.get("status") == "target_lost_after_recenter" and settings.get("relocate_rounds", 0) and not cancel.is_set():
                moved = True  # it was seen, but no longer there after the turn: look around once more
                faced = self._face(task, cancel, progress)
            if faced.get("status") != "found":
                return faced
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            task = dict(task, target=faced["action"]["look"])
        relocations = settings.get("relocate_rounds", 0) if search else 0
        budget = config["rolling"]["max_total_commanded_m"]
        began = time.monotonic();used_total = 0.;rounds = [];legs_total = 0
        time_budget = settings.get("relocate_time_s", 150.)
        while True:
            round_config = json.loads(json.dumps(config))
            rolling = round_config["rolling"]  # one distance, one time and one leg budget shared by all rounds
            rolling["max_total_commanded_m"] = budget - used_total
            rolling["max_duration_s"] = min(rolling["max_duration_s"], max(time_budget - (time.monotonic() - began), 1.))
            round_config["rolling_legs_used"], round_config["rolling_used_m"] = legs_total, used_total
            state, used = self._approach_round(task, cancel, progress, round_config, admit)
            used_total += used
            if len(rounds) == 0 and state.get("distance_limit_m"):
                budget = min(budget, state["distance_limit_m"])  # what the first look measured bounds the whole order, also after a new search
            legs_total = max(legs_total, state.get("legs_used", 0))
            reason = state.get("reason");kind = state.get("state")
            rounds.append({"reason": reason, "state": kind, "commanded_m": round(used, 3)})
            stopped = cancel.is_set()
            if state.get("arrived") and (stopped or not config["execute"]):  # no pointing follows that would give the camera its time to close
                state = dict(self._closed(), legs_used=state["legs_used"])
            state["approach_rounds"] = rounds
            if stopped:
                return dict(state, status="cancelled", answer="Mình dừng rồi.")
            if not config["execute"]:
                return dict(state, status="shadow", answer="Mình nhìn xong rồi, mà mình chưa có đi tới đó nha.")
            if kind == "NEEDS_CLARIFICATION":
                return dict(state, status="needs_clarification")
            if reason in self.CAMERA_GOAL:
                intro = "Mình tìm lại được rồi, tới nơi rồi nè, " if moved else "Tới nơi rồi nè, "
                arrived = _search_answer(task, "arrived_again" if moved else "arrived")
                self.at_desk = bool(state.get("at_furniture"))
                if self.at_desk:
                    intro = way_lines.at_furniture(state["at_furniture"])
                    arrived = intro + "nó đây nè."
                try:
                    pointing = self._point(state, cancel, progress, {"status": "estimated_goal", "answer": arrived})
                finally:
                    closed = self._closed() if state.get("arrived") else state
                state = dict(closed, legs_used=state.get("legs_used", 0), approach_rounds=rounds)
                answer = arrived if pointing["status"] == "pointed" else intro + self.POINT_ANSWERS.get(pointing["status"], "")
                if pointing["status"] == "stuck":  # nothing was said yet: where it is, and then what happened to the arm
                    answer = pointing.get("correction") or arrived + " " + sayings.pick(sayings.ARM_STUCK)
                cancelled = pointing["status"] == "cancelled"
                return dict(state, status="cancelled" if cancelled else "estimated_goal", camera_confirmed=True, object_moved=moved,
                            physical_arrival_verified=False, pointing=pointing, pointing_accuracy_verified=False,
                            **{k: pointing[k] for k in ("correction",) if k in pointing},
                            answer="Mình dừng rồi." if cancelled else answer)
            if reason == "obstacle_ahead":
                self._remember_way(task, state)
                return dict(state, status="blocked", answer=self.asked_way or way_lines.sentence(state.get("obstacle"), task.get("query") or ""))
            lost = kind == "NOT_FOUND" or reason in self.LOST_TARGET or str(reason).startswith("target_lost")
            exhausted = (len(rounds) > relocations or budget - used_total < .3
                         or time_budget - (time.monotonic() - began) < self.MIN_ROUND_S)
            if "owner ACK rejected" in str(reason):
                # The leg controller refused the command (manual stick input, mode/eligibility change, emergency stop, or a
                # lease that ran out). Never reopen it automatically: that could override the operator.
                return dict(state, status="failed", owner_revoked=True, answer=sayings.pick(sayings.TROUBLE))
            if exhausted or not lost:
                if lost:
                    return dict(state, status="not_found", object_moved=moved,
                                answer="Mình không thấy nó nữa, bạn chỉ lại giúp mình nhé.")
                if reason in self.NOT_YET:
                    self._remember_way(task, state)
                    return dict(state, status="failed", answer=far_lines.sentence({} if reason == "range_unsure" else state))
                return dict(state, status="failed", answer=self.ROLLING_ENDS.get(reason) or sayings.pick(sayings.TROUBLE))
            blocked = self._search_blocked(state, config)
            if blocked:
                # Searching turns the robot: not before it is known to be stopped and released, and never against the operator.
                return dict(state, status="failed", search_blocked=blocked, answer=sayings.pick(sayings.TROUBLE))
            # The target is lost: search again (head scan, 180 deg turn) and face it; the next round walks only after a fresh look.
            moved = True
            self.approach = None  # that round has stopped and let go; from here the search moves the robot
            faced = self._face(dict(task, prefer_heading_deg=self._last_heading(state)), cancel, progress)
            if faced.get("status") != "found":
                # "Not found again" only when it looked and did not see it. A question or a fault keeps its own sentence.
                unseen = str(faced.get("status")).startswith("not_found") or faced.get("status") == "target_lost_after_recenter"
                return dict(faced, object_moved=True, approach_rounds=rounds,
                            answer="Mình không tìm lại được nó, bạn chỉ giúp mình nhé." if unseen else faced.get("answer") or sayings.pick(sayings.TROUBLE))
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
            task = dict(task, target=faced["action"]["look"])

    pointing = False  # True while the arm may be owned by the pointing after an arrival
    # Closing the camera and the depth worker takes up to about 4.5 s after the last look. The robot stands still, the object may not.
    POINT_MAX_AGE_S = 6.
    POINT_MAX_TURN_DEG = 30.  # body heading since the look is taken out of the position; after more than this the robot stands elsewhere
    WAIST_MAX_DEG = 95.      # what the arm agent accepts
    HEAD_ROOM_DEG = 5.       # as in the search: the waist turns only so far that the head keeps this much of its range
    RELEASE_RETRY_S = 5.     # the arm agent restarts in about 3 s
    LOWER_S = 9.             # a cancelled arm returns over a desk in 7 s at most; after this it is released where it is
    VOICE_MARKER = "/run/hb/voice_speaking"
    POINT_ANSWERS = {   # when it is "pointed", the answer is the arrival sentence
        "no_position": "mà mình chưa nhìn rõ vị trí nên không chỉ tay được.",
        "out_of_reach": "mà chỗ này mình với tay chỉ không tới.",
        "arm_refused": "mà tay mình chưa sẵn sàng nên mình không chỉ được.",
        "failed": "mà mình chỉ tay chưa được.",
    }

    def _agent(self, method, timeout_s=2, **params):
        from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
        return call_agent({"method": method, "params": params}, timeout_s=timeout_s)

    def _lower_arm(self):
        """End a pointing after a cancel. Over a desk the arm goes back the way it came ("lowering"), else it is released at once."""
        try:
            return self._agent("lower")
        except Exception:
            return self._agent("release")

    def _release_arm(self, retry_s=0.):
        """The arm counts as free only once the agent confirms that it stopped sending; raises otherwise."""
        end = time.monotonic() + retry_s
        while True:
            try:
                if self._agent("release").get("status") == "released":
                    self.pointing = False
                    return
                error = RuntimeError("arm release not confirmed")
            except Exception as exc:
                error = exc
            if time.monotonic() >= end:
                raise error
            time.sleep(.25)

    def _narration(self, progress, sentence):
        return Narration(self._agent, lambda: progress({"phase": "pointing", "say": sentence}), self.VOICE_MARKER)

    def _find_and_point(self, task, cancel, progress):
        """The search runs in its own process and points at the end. The sentence starts together with the arm, or already with
        the body when it has to turn to the object first: that takes 5 to 10 s, and the object was accepted before it."""
        try:
            self._agent("pointing")  # an agent that does not know this must not be asked during the motion: it releases on any error
        except Exception:
            return self._search(task, cancel, face_only=False)
        said, over = {}, threading.Event()

        def say():
            said["said"] = _search_answer(task, "found", self._found_distance())  # only now is it known which view was accepted
            progress({"phase": "pointing", "say": {"status": "found", "answer": said["said"]}})

        def say_point():
            said["said"] = _search_answer(task, "found", self._found_distance())
            progress({"phase": "pointing", "say_after": {"status": "found", "answer": said["said"]}})
        narration = Narration(self._agent, say, self.VOICE_MARKER, on_point=say_point)

        def watch():
            while not over.wait(self.config["poll_s"]):
                if not cancel.is_set():
                    if narration.stage is None and self._search_wrote("TARGET_TURN"):
                        narration.turning(lambda: progress({"phase": "turning", "say": {"status": "found", "answer": sayings.TURNING}}), final=False)
                    elif narration.stage is None and self._search_wrote("WAIST_TO_TARGET"):
                        # The waist takes 1.5 to 2.5 s and the first sound 2 s: the voice then comes with the arm, not after it.
                        narration.turning(narration.say, final=True)
                    narration.step()
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            result = self._search(task, cancel, face_only=False)
        finally:
            over.set()
            watcher.join()
        return result if cancel.is_set() else {**result, **said, **narration.correction((result.get("action") or {}).get("max_joint_error_deg"), result)}

    def _found_distance(self):
        """Whether the object that the running search points at is near or far, see _distance."""
        running = getattr(self.search, "ACTIVE", None)
        try:
            output = Path(running["output"])
            events = [json.loads(line) for line in (output / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            chosen = [event["observation_id"] for event in events if event.get("state") == "LOOK_AND_POINT"][-1]
            for file in output.rglob("geometry.json"):
                if json.loads((file.parent / "bbox/result.json").read_text(encoding="utf-8")).get("observation_id") == chosen:
                    sample = file.with_name("range_sample.json")
                    return _distance(json.loads(file.read_text(encoding="utf-8")).get("details"),
                                     json.loads(sample.read_text(encoding="utf-8")) if sample.is_file() else None)
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            pass  # a file is half written, or another kind of search: then the sentence says nothing about near or far
        return None

    def _search_wrote(self, state):
        """TARGET_TURN: the running search accepted an object and turns the body to it. WAIST_TO_TARGET: it turns only the waist.
        Its events are the only word from its process."""
        running = getattr(self.search, "ACTIVE", None)
        try:
            return bool(running) and '"%s"' % state in (Path(running["output"]) / "events.jsonl").read_text(encoding="utf-8")
        except (OSError, ValueError):  # not there yet, or a letter is half written
            return False

    def _waist_for(self, body_point):
        """Waist angle in degrees to point at a pelvis_link point: 0 while the head reaches it from the centre, as in the search."""
        vision = json.loads((Path(self.config["app_root"]) / "experiments/r1_target_control/vision_config.json").read_text())
        low, high = (math.degrees(v) for v in vision["head_command_yaw_rad"])
        bearing = math.degrees(math.atan2(body_point[1], body_point[0]))
        if low + self.HEAD_ROOM_DEG <= bearing <= high - self.HEAD_ROOM_DEG:
            return 0.
        waist = bearing - (high - self.HEAD_ROOM_DEG if bearing > 0 else low + self.HEAD_ROOM_DEG)
        if abs(waist) > self.WAIST_MAX_DEG:
            raise ValueError("bearing %.0f deg is behind the robot" % bearing)
        return waist

    def _body_point(self, look, arm):
        """The position of the last look for the body as it stands now: the heading may have changed when the feet came to rest."""
        turned = math.radians(-arm["moved_since"]["turned_deg"])
        x, y, z = look["point"]
        return [x * math.cos(turned) - y * math.sin(turned), x * math.sin(turned) + y * math.cos(turned), z]

    at_desk = False  # the walk ended in front of furniture

    def _point_plan(self, body_point, arm):
        """Joint target for a pelvis_link point. The object was just seen, so the head may stop at its limit; the arm may not."""
        app = Path(self.config["app_root"])
        folder, urdf = app / "experiments/r1_target_control", app / "assets/R1.urdf"
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
        from control import JOINTS
        from vision_geometry import body_to_waist, plan_point
        control, vision = (json.loads((folder / name).read_text()) for name in ("config.json", "vision_config.json"))
        joints = dict(zip(JOINTS, arm["q"]), waist_roll_joint=arm["waist_roll_rad"], waist_yaw_joint=arm["waist_yaw_rad"])
        plan = plan_point(body_to_waist(body_point, joints, urdf), joints, urdf, control, vision, head_required=False)
        if plan["status"] != "planned":
            raise ValueError(plan["status"])
        return {"schema": "r1_target_control.v1", "kind": "arrival_body_point", "joints_rad": plan["joints_rad"],
                "selected_arm": plan["details"]["selected_arm"], "policy_sha256": control["policy_sha256"],
                "approximate_target_waist_xyz_m": plan["details"]["approximate_target_waist_xyz_m"],
                "at_desk": self.at_desk,  # the arm then lifts before it extends; the agent does the same for a raised object nearer than 1 m
                "range_is_measured": True, "collision_checked": False, "balance_validated": False}

    def _point(self, state, cancel, progress, sentence):
        """Point at the object where the final standing look of the walk measured it: no new image, no new search, no step.
        An object too far to the side for the head gets the waist first.
        `sentence` is what to say from the start of the arm on.

        Returns {"status": a POINT_ANSWERS key or "cancelled", "reason": ...}. Raises only while the arm may still be owned.
        """
        look = state.get("arrival_look")
        if not look:
            return {"status": "no_position", "reason": "the walk reported no measured position"}
        blocked = self._search_blocked(state, {"release_owner_after_stop": True})
        if blocked:
            return {"status": "arm_refused", "reason": blocked}
        try:
            self._agent("release")  # start from an arm nobody commands, without a fault left over from the walk
            arm = self._agent("state", since_s=look["stamp"])
            moved = arm["moved_since"]
        except Exception as exc:
            return {"status": "arm_refused", "reason": "arm agent: %r" % exc}
        if moved["stick"]:
            return {"status": "arm_refused", "reason": "the operator moved the stick after the last look"}
        if moved["turned_deg"] is None or abs(moved["turned_deg"]) > self.POINT_MAX_TURN_DEG:
            return {"status": "no_position", "reason": "the body turned %s deg after the last look" % moved["turned_deg"]}
        try:
            point = self._body_point(look, arm)
            waist = self._waist_for(point)
            target = self._point_plan(point, dict(arm, waist_yaw_rad=math.radians(waist)) if waist else arm)
        except Exception as exc:
            return {"status": "out_of_reach" if isinstance(exc, ValueError) else "failed", "reason": str(exc)}
        age = time.monotonic() - look["stamp"]
        if not 0 <= age <= self.POINT_MAX_AGE_S:
            return {"status": "no_position", "reason": "the measured position is %.1f s old" % age}
        progress({"phase": "pointing", "target": target})
        reply, narration = {}, self._narration(progress, sentence)

        def turn_waist():
            """The target for the waist where it came to rest, or for the centred one when the controller cannot turn it."""
            try:
                self._agent("move_waist", 12, waist_deg=waist, head_yaw_deg=math.degrees(target["joints_rad"]["head_yaw_joint"]))
            except RuntimeError as exc:
                if "waist did not move" not in str(exc) or cancel.is_set():
                    raise
                return self._point_plan(point, arm)
            now = self._agent("state", since_s=look["stamp"])
            if now["moved_since"]["stick"]:
                raise RuntimeError("the operator moved the stick")
            if now["moved_since"]["turned_deg"] is None:
                raise RuntimeError("the body heading is unknown")
            return dict(self._point_plan(self._body_point(look, now), now), waist_yaw_deg=math.degrees(now["waist_yaw_rad"]))

        def execute():
            nonlocal target
            try:
                if waist:
                    target = turn_waist()
                if cancel.is_set():
                    raise RuntimeError("cancelled")
                reply.update(self._agent("execute_target", 55, target=target, since_s=look["stamp"]))
            except Exception as exc:
                reply["error"] = str(exc)
        self.pointing = True  # before the last look at cancel: from here cancel() releases the arm
        if cancel.is_set():
            self.pointing = False
            return {"status": "cancelled", "reason": "cancelled before the arm moved"}
        if waist:  # it takes 1.5 to 2.5 s and the first sound 2 s: the voice then comes with the arm, not after it
            narration.turning(narration.say, final=True)
        worker = threading.Thread(target=execute, daemon=True)
        worker.start()
        lower_until = None
        while worker.is_alive():
            if cancel.is_set():  # again on every poll: a release that arrives before the target does stops nothing
                lower_until = lower_until or time.monotonic() + self.LOWER_S
                try:
                    self._lower_arm() if time.monotonic() < lower_until else self._agent("release")
                except Exception:
                    pass
            else:
                narration.step()
            worker.join(self.config["poll_s"])
        self._release_arm(self.RELEASE_RETRY_S)
        error = reply.get("max_joint_error_deg") if narration.refused is None else narration.refused
        if cancel.is_set():
            return {"status": "cancelled", "reason": reply.get("error", "cancelled")}
        if reply.get("status") == "arm_stuck":
            return {"status": "stuck", "reason": "something holds the arm",
                    **({"correction": sayings.pick(sayings.ARM_STUCK)} if narration.stage else {})}
        if narration.refused is not None or reply.get("status") == "command_completed" and (error is None or not error <= narration.MAX_JOINT_ERROR_DEG):
            return {"status": "failed", "reason": "the arm did not follow the command", "max_joint_error_deg": error,
                    **narration.correction(error)}
        if reply.get("status") != "command_completed":
            return {"status": "failed", "reason": reply.get("error", "arm agent: %s" % reply.get("status")), **narration.correction()}
        return {"status": "pointed", "side": target["selected_arm"], "waist_deg": round(target.get("waist_yaw_deg", 0.), 1), "position_age_s": round(age, 2), "held_s": reply.get("held_s"),
                "speech_heard": narration.heard,
                "compensation": reply.get("compensation"), "max_joint_error_deg": error}

    def _check_front(self, task, cancel, progress=None):
        """Check only the current front view via the shared search/front-gate flow (no scan, no pointing)."""
        return self._search(task, cancel, face_only=False, current_view_only=True)

    def _search(self, task, cancel, face_only, current_view_only=False):
        # This stdlib orchestrator launches image processing in its own env.
        self.search = importlib.import_module("experiments.r1_object_grounding.p5_voice_search.server")
        if cancel.is_set():
            return {"status": "cancelled"}
        settings = self.config["search"]
        extra = {}
        if settings.get("front_gate_enabled"):
            extra["front_gate"] = True
        if settings.get("front_gate_config"):
            extra["front_gate_config"] = Path(settings["front_gate_config"])
        if current_view_only or task.get("current_view_only"):
            extra["current_view_only"] = True
        if task.get("known_target"):
            extra["known_target"] = task["known_target"]
        if task.get("prefer_heading_deg") is not None:
            extra["prefer_heading_deg"] = task["prefer_heading_deg"]
        with open(self.config["camera_lock"], "a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.search.run_search(
                task["query"], adapter_argv=Path(settings["adapter_argv"]),
                runtime_root=Path(self.config["hb_root"]),
                bbox_config=Path(settings["bbox_config"]),
                vision_config=Path(settings["vision_config"]),
                output_root=Path(self.config["runs_dir"]) / "search",
                head_only=settings["head_only"], body_turns=settings["body_turns"],
                body_step_deg=settings["body_step_deg"], batch_head_capture=True,
                python_executable=self.config["search_python"], cancel_event=cancel,
                face_only=face_only, perception_workers=settings.get("worker_count", 2),
                worker_ready_timeout_s=settings.get("worker_ready_timeout_s", 10),
                worker_view_timeout_s=settings.get("worker_view_timeout_s", 120),
                **extra)
        if result.pop("trouble", False):
            result["answer"] = "Mình dừng rồi." if cancel.is_set() else sayings.pick(sayings.TROUBLE)
        return result

    def cancel(self, task):
        if self.config["mode"] == "shadow":
            if self.approach and self.approach.active:
                self.approach.cancel.set()
            return {"status": "cancel_requested"}
        if task["action"] == "gesture":
            return self.owner("cancel")
        if task["action"] == "approach":
            if self.approach and self.approach.cancel:
                self.approach.cancel.set()
            if self.pointing:
                return self._lower_arm()
            active = self.search.ACTIVE if self.search else None
            if active:  # still in the find-and-face phase
                active["cancel"].touch()
                from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
                return call_agent({"method": "release"}, timeout_s=2)
            return {"status": "cancel_requested"}
        if task["action"] in ("turn", "circle"):
            return self._agent("release")
        if task["action"] == "find_and_point":
            active = self.search.ACTIVE if self.search else None
            if active:
                active["cancel"].touch()
            # Release sender promptly even while vision/cloud is finishing.
            return self._lower_arm()
        return {"status": "cancel_requested"}

    def free(self, task):
        """After a cancelled search or walk has ended: nobody commands the arm and the owner would take a walk again."""
        if self.config["mode"] == "execute":
            self._release_arm()
            importlib.import_module("runtime").owner_permits()
        return True

    def _search_over(self):
        """No search runs, and the agent confirms that nobody commands the arm, the head and the body."""
        if self.search and self.search.ACTIVE:
            return False
        try:
            if self._agent("pointing").get("phase"):
                return False  # the arm still goes back over the desk: releasing it there would drop it on the desk
            self._release_arm()
        except Exception:
            return False
        return True

    def recover(self, task):
        """A failed worker must not free motion ownership on an uncertain reply."""
        if task["action"] == "gesture":
            result = self.owner("status")
            return result.get("ok") is True and result.get("status") == "idle"
        if task["action"] == "approach":
            if self.approach is None:
                return self._search_over()
            if self.pointing:
                try:
                    self._release_arm()
                except Exception:
                    return False
            state = self.approach.snapshot()
            stop = state.get("stop") or {}
            return (not state["active"] and ((not stop and not state.get("motion_requests_sent", 0))
                    or (stop.get("stop_acknowledged") is True and stop.get("release_acknowledged") is not False)))
        if task["action"] in ("turn", "circle"):
            try:
                self._release_arm()
            except Exception:
                return False
            return True
        if task["action"] == "walk":  # its session is gone: one STOP and RELEASE of a new one, at zero speed
            try:
                stop = importlib.import_module("runtime").APV(release_after_stop=True).close()
            except Exception as exc:
                stop = getattr(exc, "apv_cleanup", None) or {}
            return stop.get("stop_acknowledged") is True and stop.get("release_acknowledged") is not False
        return task["action"] == "find_and_point" and self._search_over()
