"""One robot-local task at a time, observable completion and cancellation."""
from collections import OrderedDict
import copy
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading
import time
import uuid

from hb_voice import sayings
from .config import GESTURES, write


# Spoken answers for a request that arrives while another one is running. The model repeats `answer`
# almost verbatim, so it must already sound like a person: name what the robot is doing and what it
# will do next, never "bận", "tác vụ" or "yêu cầu dừng" (people found those robotic).
GESTURE_PHRASES = {
    "wave": "vẫy tay", "heart": "tạo hình trái tim", "handshake": "bắt tay",
    "cool_pose": "tạo dáng ngầu", "determined": "giơ nắm tay cố lên", "give_gift": "tặng quà",
}


def _doing(action, query="", gesture=None):
    """Vietnamese verb phrase for one task, e.g. 'đi tới bình nước'."""
    if action == "gesture":
        return GESTURE_PHRASES.get(gesture, "làm động tác này")
    if action == "find_and_point":
        return f"tìm {query}".strip() if query else "tìm đồ vật"
    if action == "approach":
        return f"đi tới {query}".strip() if query else "đi tới chỗ đó"
    if action == "inspect_camera":
        return "nhìn xung quanh"
    if action == "turn":
        return TURNS.get(query, "quay sang")
    if action == "walk":
        return WALKS.get(query.partition(" ")[0], "đi")
    if action == "circle":
        return "quay một vòng"
    return "làm việc này"


TURNS = {"left": "quay sang trái", "right": "quay sang phải", "front": "quay lại phía trước", "back": "quay ra phía sau"}
WALKS = {"forward": "đi tới", "backward": "lùi lại"}
SEARCHES = ("find_and_point", "approach")
MOVES = ("turn", "walk", "circle")  # their query is not a thing: "left", or "backward 0.50" with the metres


def _known_move(action, query):
    if action == "turn":
        return query in TURNS
    if action == "circle":
        return query in ("left", "right")
    direction, _, metres = query.partition(" ")
    return direction in WALKS and re.fullmatch(r"[01]\.\d\d", metres) is not None


# How long a new order waits for the replaced task to end: as long as the search service gives a cancelled search.
FOLLOW_S = 5.          # the voice asks for a task about once a second; when it stops asking it is dead, and nobody can say "dừng lại" any more
REPLACE_S = 12.
AFTER_GESTURE_S = 20.  # and for the end of a gesture; a yes to "is the way free?" is not good for longer either
LOOK_S = 1.5           # a gesture waits this long to know what is in front: the watcher needs up to 1 s for its two pictures after a task
PROMISE_S = 120.       # a promised gesture waits this long for the end of a search or a walk
NOT_AFTER = frozenset({"fault", "cancelled", "failed", "arm_refused", "not_ready", "not_stopped", "teleop_on", "teleop_unknown", "not_armed",
                       "expired", "interrupted"})  # no gesture by itself after one of these ends
NOT_STOPPED_ANSWER = "Mình chưa dừng hẳn việc trước nên chưa {doing} được. Bạn đợi chút rồi nói lại giúp mình nhé."


def _same_order(task, action, query):
    """The same thing in slightly other words: "cái ghế" and "ghế"."""
    if action in MOVES:
        return False  # "quay trái" once more turns further, and a second walk was confirmed on its own

    def thing(text):
        return [word for word in text.lower().split() if word not in ("cái", "chiếc", "con", "quả")]
    return task["action"] == action and thing(task.get("query", "")) == thing(query)


# What the events of a running search say about its stage; an event that is not listed changes nothing.
SCANS = frozenset({"SCAN_VIEW", "SCAN_ORDER"})  # it is not in front: the head or the body turns
SEEN = frozenset({"LOOK_AND_POINT", "FACE_TARGET", "FACED", "TARGET_TURN", "TARGET_NEEDS_STEPS", "KNOWN_TARGET"})
STAGE_POLL_S = .2  # the search runs in its own process and wakes nobody up


def search_stage(events):
    """looking: the view in front is not judged yet. scanning: it was not there. seen: a box was accepted. over: this round has ended."""
    stage = "looking"
    for event in events:
        state, decision = event.get("state"), event.get("decision")
        if state in SEEN or decision == "selected":
            stage = "seen"
        elif state in SCANS or state == "BODY_TURN_COMMAND" and stage != "seen":
            stage = "scanning"
        elif state == "KNOWN_TARGET_GONE":
            stage = "looking"
        elif state == "STOP" or state == "SCAN_ROUND_RESULT" and decision == "not_found":
            stage = "over"
    return stage


ACCEPTED = "Rồi, mình làm nè."
OWNER_STATUS = Path("/run/hb/status.env")
TELEOP_ON_ANSWER = ("Mình đang được điều khiển bằng kính nên chưa {doing} được. "
                    "Bạn nhấn START để thoát ra rồi nói lại giúp mình nha.")
NOT_ARMED_ANSWER = ("Mình chưa sẵn sàng đi lại nên chưa {doing} được. "
                    "Bạn nhờ người phụ trách chuẩn bị giúp mình nha.")


def teleop_start_state(path=OWNER_STATUS, now_s=None):
    """'off' / 'on' / 'not_armed' / 'unknown' from run_r1's flags (status.env high_teleop, high_armed).

    Quest teleop owns arms, head and base only while START is on; find/approach must not
    start then. 'not_armed' is START off while the owner cannot walk; the robot agent refuses that
    too, but only after the task was accepted. A missing, stale or unparsable status is 'unknown'.
    """
    try:
        values = dict(line.split("=", 1) for line in Path(path).read_text().splitlines() if "=" in line)
        stamp = int(values["updated_monotonic_ms"])
    except (OSError, ValueError, KeyError):
        return "unknown"
    now_ms = int(1000 * (time.monotonic() if now_s is None else now_s))
    if stamp > now_ms + 100 or now_ms - stamp > 2000 or values.get("high_alive") != "1":
        return "unknown"
    teleop = {"0": "off", "1": "on"}.get(values.get("high_teleop"), "unknown")
    if teleop != "off":
        return teleop
    return {"0": "not_armed", "1": "off"}.get(values.get("high_armed"), "unknown")


def busy_answer(active_task, action, query="", gesture=None, promised=False):
    """What to say when `action` cannot start because `active_task` is still running. `promised`: it starts by itself afterwards.

    On 2026-12-24 the robot said "rồi mình tạo dáng ngầu liền" three times and never did it: nothing may be promised here without that.
    """
    current = _doing(active_task.get("action"), active_task.get("query", ""),
                     active_task.get("gesture_id"))
    requested = _doing(action, query, gesture)
    if requested == current:
        return f"Mình đang {current} đây nè!"
    if promised:
        return f"Đợi mình {current} xong là mình {requested} liền nha."
    return f"Mình đang {current}, xong rồi bạn nói lại giúp mình nha."


class Coordinator:
    def __init__(self, config, backends):
        self.config, self.backends = config, backends
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)  # notified under the lock when a task ends, faults or is cancelled
        self.active = None
        self.pending = None  # an order that replaces the active task and waits for its end; never runs beside it
        self.promised = None  # the gesture that was asked for last while something else ran; it starts when that has ended well
        self.results = OrderedDict()
        self.requests = OrderedDict()
        self.cancelled_requests = OrderedDict()
        self.followed = OrderedDict()     # task id -> when the voice asked for it last
        self.provenance = {}
        if config.get("release_manifest"):
            self.provenance["release_manifest_sha256"] = hashlib.sha256(Path(config["release_manifest"]).read_bytes()).hexdigest()
            owner = Path(config["hb_root"]) / "build_metadata.json"
            self.provenance["owner_build"] = json.loads(owner.read_text())
        self.root = Path(config["runs_dir"])
        self.root.mkdir(parents=True, exist_ok=True)
        for path in sorted(self.root.glob("*/task.json"), key=lambda p: p.stat().st_mtime)[-128:]:
            old = json.loads(path.read_text())
            if old.get("request_id"):
                signature = (old["action"], old.get("query", ""), old.get("gesture_id"))
                reply = {"ok": False, "status": "previous_request", "task_id": old["task_id"],
                         "answer": "Cái này mình nhận rồi, nên mình không làm lại nữa nha."}
                self.requests[old["request_id"]] = signature, reply
                old["status"] = "interrupted" if old.get("status") in ("starting", "waiting", "checking", "running") else old["status"]
                self.results[old["task_id"]] = old

    def _trim(self):
        for mapping, limit in ((self.requests, 128), (self.results, 64), (self.cancelled_requests, 128), (self.followed, 64)):
            while len(mapping) > limit:
                mapping.popitem(last=False)

    def _persist(self, task):
        task["provenance"] = self.provenance
        task["reproduction"] = {"action": task["action"], "query": task.get("query"),
                                "gesture_id": task.get("gesture_id"),
                                "note": "Use a new request_id for an intentional rerun; never replay motion automatically"}
        write(self.root / task["task_id"] / "task.json", task)

    def snapshot(self, task_id=None):
        with self.lock:
            if task_id:
                task = self.results.get(task_id)
                if task is None:
                    return {"status": "unknown_task", "task_id": task_id, "ok": False}
            else:
                record = self.active or self.pending
                task = record["task"] if record else next(reversed(self.results.values()), None)
            if task is None:
                return {"status": "idle", "active": False, "mode": self.config["mode"]}
            result = copy.deepcopy(task)
            result["active"] = self._unfinished(task["task_id"])
            result["mode"] = self.config["mode"]
            if result["active"] and task["action"] in SEARCHES:
                result["stage"] = self._stage(task["task_id"])
            elif result["active"] and task["action"] in MOVES:
                result["stage"] = "moving"
            return result

    def _stage(self, task_id):
        """Under the lock: what an active search or walk is doing. A sentence like "đợi mình tìm nhé" fits only looking and scanning."""
        record = self.active
        if record is None or record["task"]["task_id"] != task_id:
            return "stopping"  # it waits for the end of the order that it replaces
        task = record["task"]
        if record["cancel"].is_set() or "say" in task or task.get("status") == "fault":
            return "over"
        running = getattr(getattr(self.backends, "search", None), "ACTIVE", None)
        if running:
            path = Path(running["output"]) / "events.jsonl"
            try:
                size = path.stat().st_size
                if record.get("events") != (path, size):
                    lines = path.read_text(encoding="utf-8").split("\n")[:-1]  # what is behind the last line end is still being written
                    record["events"], record["stage"] = (path, size), search_stage(map(json.loads, lines))
            except (OSError, ValueError):
                return "looking"  # it has just started
            return record["stage"]
        if record.get("events"):  # that search has ended
            return "over" if task["action"] == "find_and_point" else "walking"
        if task["action"] == "find_and_point":
            return "looking"
        return "checking" if task["status"] == "checking" and "progress" not in task else "walking"

    def _unfinished(self, task_id):
        return any(record is not None and record["task"]["task_id"] == task_id for record in (self.active, self.pending, self.promised))

    def wait_status(self, task_id, wait_ms, stage=None):
        """snapshot(task_id) once the task ended, faulted, has something to say or is unknown, or after wait_ms. The lock is free while waiting.

        With `stage`, the one that the caller knows, also as soon as it is another one."""
        def settled():
            task = self.results.get(task_id)
            return task is None or not self._unfinished(task_id) or task.get("status") == "fault" or "say" in task
        with self.changed:
            end = time.monotonic() + wait_ms / 1000
            self.followed[task_id] = end
            while not self.changed.wait_for(settled, max(0., min(end - time.monotonic(), STAGE_POLL_S if stage else wait_ms / 1000))):
                state = self.snapshot(task_id)
                if time.monotonic() >= end or stage and state.get("stage") != stage:
                    break
            else:
                state = self.snapshot(task_id)
            if state.get("active") and "say" not in state:
                self.followed[task_id] = time.monotonic()
            else:
                self.followed.pop(task_id, None)    # after "say" the arm comes down without anybody
            return state

    def _start_refusal(self, action, query):
        """(status, answer) while the owner does not allow find/approach, else None."""
        teleop = teleop_start_state(self.config.get("owner_status", OWNER_STATUS))
        if teleop == "not_armed" and self.config["mode"] == "shadow":
            teleop = "off"  # observation only, nothing will move
        if teleop == "off":
            return None
        if teleop not in ("on", "not_armed"):
            print("r1_assistant: %s refused, the status of the controller is missing or old" % action, file=sys.stderr, flush=True)
            return "teleop_unknown", sayings.pick(sayings.TROUBLE)
        status, template = {"on": ("teleop_on", TELEOP_ON_ANSWER), "not_armed": ("not_armed", NOT_ARMED_ANSWER)}[teleop]
        return status, template.format(doing=_doing(action, query))

    def submit(self, payload):
        if not isinstance(payload, dict):
            return 400, {"status": "invalid_request"}
        action = payload.get("action")
        if action not in ("gesture", *SEARCHES, *MOVES):
            return 400, {"status": "unknown_action"}
        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
            return 400, {"status": "invalid_request_id"}
        query = payload.get("query", "")
        if not isinstance(query, str):
            return 400, {"status": "invalid_query"}
        if action != "gesture" and (not isinstance(query, str) or not 1 <= len(query.strip()) <= 180):
            return 400, {"status": "invalid_query"}
        if action in MOVES and not _known_move(action, query.strip()):
            return 400, {"status": "invalid_query"}
        gesture = payload.get("gesture_id")
        if action == "gesture" and gesture not in GESTURES:
            return 400, {"status": "unknown_gesture"}
        signature = (action, query.strip(), gesture)
        if action != "gesture":
            refusal = self._start_refusal(action, query.strip())
            if refusal:
                return 409, {"status": refusal[0], "ok": False, "answer": refusal[1]}
        with self.lock:
            if request_id in self.cancelled_requests:
                return 409, {"ok": False, "status": "cancelled_before_admission"}
            if request_id in self.requests:
                previous, reply = self.requests[request_id]
                if previous != signature:
                    return 409, {"status": "request_id_conflict", "ok": False}
                return 200, dict(reply, duplicate=True)
            current = self.pending or self.active
            replaces = (current is not None and payload.get("replace") is True and action in SEARCHES + MOVES
                        and current["task"]["action"] in SEARCHES + MOVES
                        and (current["cancel"].is_set() or not _same_order(current["task"], action, query.strip())))
            after = (current is not None and not replaces and action in SEARCHES + MOVES and self.active is not None
                     and self.active["task"]["action"] == "gesture" and self.active["task"].get("status") != "fault"
                     and not (self.pending and _same_order(self.pending["task"], action, query.strip())))
            if (current and action == "gesture" and current["task"].get("status") != "fault" and not current["cancel"].is_set()
                    and _doing(action, "", gesture) != _doing(current["task"]["action"], "", current["task"].get("gesture_id"))):
                return self._promise(current, request_id, signature)
            if current and not replaces and not after:
                return 409, {"status": "busy", "ok": False,
                             "task_id": current["task"]["task_id"],
                             "answer": busy_answer(current["task"], action,
                                                   query.strip(), gesture)}
            task = {"task_id": uuid.uuid4().hex, "request_id": request_id,
                    "action": action, "query": query.strip(), "gesture_id": gesture,
                    "status": "starting", "created_monotonic_s": time.monotonic(),
                    "physical_arrival_verified": False}
            record = {"task": task, "cancel": threading.Event(), "thread": None}
            self._drop_promised()  # the newest order counts
            if replaces or after:
                return self._queue(record, signature, after or self.pending is not None and self.pending["after"])
            self.active = record
            self.results[task["task_id"]] = task
            self._trim()
            self._persist(task)
            # Persist admission before dispatch. No task replay after a restart.
            write(self.root / task["task_id"] / "resolved_config.json", self.config)
            if action == "gesture":
                code, reply = self._begin_gesture(record)
                if code == 200:
                    self.requests[request_id] = signature, reply
                    self._trim()
                if code is not None:
                    return code, reply
            # An approach is only "checking" until _admit; a backend without check_inputs has nothing to check.
            record["checking"] = action == "approach" and hasattr(self.backends, "check_inputs")
            task["status"] = "checking" if record["checking"] else "running"
            record["thread"] = threading.Thread(target=self._run, args=(record,), daemon=True)
            reply = {"ok": True, "status": "checking" if record["checking"] else "accepted", "task_id": task["task_id"],
                     "mode": self.config["mode"], "physical_arrival_verified": False,
                     "answer": "Mình chỉ đang nhìn thôi, chưa có đi nha." if self.config["mode"] != "execute"
                     else "Để mình xem thử đã nhé." if record["checking"] else ACCEPTED}
            record["reply"] = reply
            self.requests[request_id] = signature, reply
            while len(self.requests) > 128:
                self.requests.popitem(last=False)
            record["thread"].start()
            return 202, dict(reply)

    @property
    def camera_task(self):
        """The action that the watcher steps aside for. None also while a gesture waits for the pictures of the watcher."""
        with self.lock:
            record = self.active
            return None if record is None or record.get("looking") else record["task"]["action"]

    def _begin_gesture(self, record):
        """Under the lock, `record` is the active one: asks the owner to start it. (None, None) when it runs, else what to answer.

        While nobody knows what is in front it asks again for LOOK_S. The lock is free in between: for a stop, and for the watcher to be told."""
        task, end = record["task"], time.monotonic() + LOOK_S
        try:
            record["looking"] = True
            while (owner := self.backends.start_gesture(task)).get("status") == "cannot_see" and time.monotonic() < end:
                self.changed.wait(.1)
                if record["cancel"].is_set():
                    owner = {"ok": False, "status": "cancelled", "answer": "Mình dừng rồi."}
                    break
        except Exception as exc:
            task.update(status="fault", reason=type(exc).__name__,
                        answer=sayings.NOT_STOPPED)
            self._persist(task)
            self.changed.notify_all()
            return 503, dict(self.snapshot(), ok=False)
        finally:
            record["looking"] = False
        if owner.get("status") == "shadow" or owner.get("ok") is not True:
            task.update(status=owner.get("status", "rejected"), result=owner)
            if self.active is record:   # a cancel may have ended it already
                self.active = None
            self._persist(task)
            self.changed.notify_all()
            return 200, dict(owner, task_id=task["task_id"])
        if owner.get("status") != "accepted":
            task.update(status="fault", result=owner)
            self._persist(task)
            self.changed.notify_all()
            return 503, dict(self.snapshot(), ok=False)
        return None, None

    def _promise(self, current, request_id, signature):
        """Under the lock: this gesture starts by itself after what runs now, and the answer may say so."""
        action, _, gesture = signature
        self._drop_promised()
        task = {"task_id": uuid.uuid4().hex, "request_id": request_id, "action": action, "query": "", "gesture_id": gesture,
                "status": "waiting", "created_monotonic_s": time.monotonic(), "physical_arrival_verified": False}
        record = {"task": task, "cancel": threading.Event(), "checking": False, "before": current["task"]}
        self.promised = record
        self.results[task["task_id"]] = task
        self._persist(task)
        reply = {"status": "busy", "ok": False, "task_id": current["task"]["task_id"], "promised": task["task_id"],
                 "answer": busy_answer(current["task"], action, "", gesture, promised=True)}
        self.requests[request_id] = signature, reply
        self._trim()
        record["thread"] = threading.Thread(target=self._keep_promise, args=(record,), daemon=True)
        record["thread"].start()
        return 409, dict(reply)

    def _drop_promised(self):
        """Under the lock: the promised gesture is not wanted any more."""
        record, self.promised = self.promised, None
        if record is not None:
            record["cancel"].set()
            self._end_unstarted(record, "cancelled", "Mình dừng rồi.")

    def _keep_promise(self, record):
        """Thread of a promised gesture: waits for the end of what runs, then starts it, or ends it with a sentence that says it did not."""
        task, end, before = record["task"], time.monotonic() + PROMISE_S, record["before"]
        with self.changed:
            while self.promised is record and (self.active or self.pending) and time.monotonic() < end:
                before = (self.active or self.pending)["task"]
                if before.get("status") == "fault":
                    break
                self.changed.wait(.5)
            if self.promised is not record:
                return  # stopped, or something newer was asked for
            self.promised = None
            if self.active or self.pending or before.get("status") in NOT_AFTER:
                self._end_unstarted(record, "not_started", sayings.pick(sayings.TROUBLE))
                return
            task.update(waited_s=round(time.monotonic() - task["created_monotonic_s"], 2), created_monotonic_s=time.monotonic())
            self.active = record
            code, _ = self._begin_gesture(record)
            if code is not None:
                task.setdefault("result", {}).setdefault("answer", sayings.pick(sayings.TROUBLE))
                return
            task["status"] = "running"
            self._persist(task)
            self.changed.notify_all()
        self._run(record)

    def _queue(self, record, signature, after=False):
        """Under the lock: this order takes the place of the running one, and of another that still waits.

        `after`: a gesture runs, which takes a few seconds and is not cut off. The order starts when it has ended."""
        task = record["task"]
        old = self.pending["old"] if self.pending else self.active
        self._drop_pending()
        if not after:
            old["task"]["replaced_by"] = task["task_id"]  # its caller says nothing: the new order speaks
        task.update(status="waiting", replaces=old["task"]["task_id"])
        record.update(old=old, checking=False, after=after)
        self.pending = record
        self.results[task["task_id"]] = task
        self._persist(task)
        write(self.root / task["task_id"] / "resolved_config.json", self.config)
        record["reply"] = {"ok": True, "status": "accepted", "task_id": task["task_id"], "mode": self.config["mode"],
                           "physical_arrival_verified": False, "replaces": old["task"]["task_id"],
                           "answer": "Rồi, mình dừng việc kia đã nha."}
        self.requests[task["request_id"]] = signature, record["reply"]
        self._trim()
        record["thread"] = threading.Thread(target=self._replace, args=(record,), daemon=True)
        record["thread"].start()
        return 202, dict(record["reply"])

    def _drop_pending(self):
        """Under the lock: the waiting order will never start."""
        record, self.pending = self.pending, None
        if record is not None:
            record["cancel"].set()
            self._end_unstarted(record, "cancelled", "Mình dừng rồi.")

    def _end_unstarted(self, record, status, answer):
        record["task"].update(status=status, result={"status": status, "answer": answer}, finished_monotonic_s=time.monotonic())
        self._persist(record["task"])
        self.changed.notify_all()

    def _replace(self, record):
        """Thread of a replacing order: stop the old task the usual way, see it ended, only then start."""
        task, old = record["task"], record["old"]
        end = time.monotonic() + (AFTER_GESTURE_S if record["after"] else REPLACE_S)
        if not record["after"]:
            self.cancel(old["task"]["task_id"])
        free = False
        while self.pending is record and not free and time.monotonic() < end:
            with self.changed:
                self.changed.wait_for(lambda: self.pending is not record or self.active is not old, min(.5, max(0., end - time.monotonic())))
                ended, fault = self.active is not old, old["task"].get("status") == "fault"
            if ended:
                try:
                    free = self.backends.free(old["task"])
                except Exception as exc:
                    with self.lock:
                        task["not_free"] = repr(exc)
                if not free:
                    record["cancel"].wait(.2)
            elif fault and record["after"]:
                break
            elif fault:
                self.cancel(old["task"]["task_id"])  # asks the backend whether it has recovered
                record["cancel"].wait(.5)
        with self.lock:
            if self.pending is not record:
                return  # stopped, or replaced in turn
            self.pending = None
            if not free:
                self._end_unstarted(record, "not_stopped", NOT_STOPPED_ANSWER.format(doing=_doing(task["action"], task["query"])))
                return
            refusal = self._start_refusal(task["action"], task["query"])
            if refusal:
                self._end_unstarted(record, *refusal)
                return
            record["checking"] = task["action"] == "approach" and hasattr(self.backends, "check_inputs")
            task.update(status="checking" if record["checking"] else "running", waited_s=round(time.monotonic() - task["created_monotonic_s"], 2),
                        created_monotonic_s=time.monotonic())  # the time limit of the task counts from here
            record["reply"]["status"] = "checking" if record["checking"] else "accepted"
            self.active = record
            self._persist(task)
        self._run(record)

    def _check(self, record):
        """First gate of an approach, before the robot looks around or turns. Returns the refusal, or None."""
        task, cancel = record["task"], record["cancel"]
        if self.config["mode"] == "shadow":
            return None  # keep observing whatever is missing; nothing can move
        try:
            self.backends.check_inputs(task, cancel)
        except Exception as exc:
            if not cancel.is_set():
                return {"status": "not_ready", "reason": repr(exc), "answer": sayings.pick(sayings.TROUBLE)}
        if cancel.is_set():
            return {"status": "cancelled", "answer": "Mình dừng rồi."}
        refusal = self._start_refusal(task["action"], task["query"])
        return refusal and {"status": refusal[0], "answer": refusal[1]}

    def _admit(self, record):
        """Asked by the approach with a measured target in hand, before its first command: may it start?

        The first yes turns "checking" into accepted; later rounds of the same task are only re-checked.
        """
        task = record["task"]
        refusal = self._start_refusal(task["action"], task["query"])
        with self.lock:
            if record["cancel"].is_set() or self.active is not record:
                return False
            record["refusal"] = refusal
            if refusal:
                return False
            if task["status"] == "checking":
                task.update(status="running", accepted_monotonic_s=time.monotonic())
                record["reply"].update(status="accepted")
                if self.config["mode"] == "execute":
                    record["reply"]["answer"] = ACCEPTED
            return True

    def _run(self, record):
        task, cancel = record["task"], record["cancel"]

        def progress(value):
            with self.lock:
                task["progress"] = copy.deepcopy(value)
                if value.get("say") and "say" not in task and not cancel.is_set():
                    task["say"] = dict(value["say"])  # an answer to speak while the task goes on
                    record["say_phase"] = value.get("phase")
                    self.changed.notify_all()
                if (value.get("say_after") and "say_after" not in task and not cancel.is_set()
                        and record.get("say_phase") == "turning"
                        and value["say_after"].get("answer") != (task.get("say") or {}).get("answer")):
                    task["say_after"] = dict(value["say_after"])  # spoken only after a preliminary turning announcement
                    self.changed.notify_all()

        try:
            if record["checking"]:
                result = self._check(record) or self.backends.run(task, cancel, progress, lambda: self._admit(record))
                if record.get("refusal") and not cancel.is_set():
                    result = dict(result, status=record["refusal"][0], answer=record["refusal"][1])
            else:
                result = self.backends.run(task, cancel, progress)
            stop = result.get("stop") or {}
            if (stop or result.get("motion_requests_sent", 0)) and stop.get("stop_acknowledged") is not True:
                raise RuntimeError("motion stop not acknowledged")
            if stop.get("release_acknowledged") is False:
                raise RuntimeError("motion ownership release not acknowledged")
            with self.lock:
                if task["status"] == "checking":  # ended without ever being accepted
                    record["reply"].update(ok=False, status=result.get("status", "failed"), answer=result.get("answer", ""))
                task.update(status=result.get("status", "failed"), result=result,
                            finished_monotonic_s=time.monotonic())
                self._persist(task)
                if self.active is record:
                    self.active = None
                while len(self.results) > 64:
                    self.results.popitem(last=False)
                self.changed.notify_all()
        except BaseException as exc:
            cancel.set()
            try:
                stopped = self.backends.cancel(task)
            except Exception:
                stopped = {"status": "unconfirmed"}
            with self.lock:
                task.update(status="fault", reason=str(exc), stop=stopped,
                            answer=sayings.NOT_STOPPED)
                # Retain ownership until recovery confirms idle; do not admit motion.
                self._persist(task)
                self.changed.notify_all()

    def cancel(self, task_id=None, request_id=None):
        with self.lock:
            record = self.active
            if request_id is not None:
                if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
                    return 400, {"status": "invalid_request_id"}
                self.cancelled_requests[request_id] = True
                self._trim()
            if self.promised is not None and (request_id is None and task_id in (None, self.promised["task"]["task_id"])
                                              or request_id == self.promised["task"]["request_id"]):
                its_own = task_id is not None or request_id is not None
                promised = self.promised["task"]["task_id"]
                self._drop_promised()
                if its_own or record is None and self.pending is None:
                    return 200, {"status": "cancel_requested", "task_id": promised, "answer": "Mình dừng rồi."}
            if self.pending is not None:
                waiting = self.pending["task"]
                its_own = waiting["request_id"] == request_id or waiting["task_id"] == task_id
                if its_own or request_id is None and task_id is None:
                    self._drop_pending()
                    if its_own or record is None:
                        return 200, {"status": "cancel_requested", "task_id": waiting["task_id"], "answer": "Mình dừng rồi."}
            if request_id is not None:
                if record is None or record["task"].get("request_id") != request_id:
                    return 200, {"status": "cancel_recorded", "answer": sayings.pick(sayings.STOPPING)}
            if record is None:
                look_ahead = getattr(self.backends, "look_ahead", None)
                if look_ahead is not None:
                    look_ahead(wait=False)  # it may still look to the side that it was turned to
                return 200, {"status": "idle", "active": False}
            if task_id and task_id != record["task"]["task_id"]:
                return 409, {"status": "task_id_mismatch"}
            record["cancel"].set()
            task = record["task"]
            task.pop("say", None)  # nobody has asked for it yet, and it must not be said after a cancel
            task.pop("say_after", None)
            record.pop("say_phase", None)
            # Keep admission locked until the bounded cancel RPC returns. A new
            # task must not replace the backend that this cancellation targets.
            try:
                result = self.backends.cancel(task)
                thread = record["thread"]
                if (thread is None or not thread.is_alive()) and self.backends.recover(task):
                    task.update(status="cancelled", result=result)
                    self._persist(task)
                    if self.active is record:
                        self.active = None
                    self.changed.notify_all()
            except Exception as exc:
                result = {"status": "stop_unconfirmed", "reason": type(exc).__name__}
        return 200, {"status": "cancel_requested", "task_id": task["task_id"],
                     "stop": result, "answer": sayings.pick(sayings.STOPPING)}

    def reserve_camera(self):
        with self.lock:
            current = self.pending or self.active
            if current:
                return 409, {"status": "busy",
                             "answer": busy_answer(current["task"], "inspect_camera")}
            task = {"task_id": uuid.uuid4().hex, "action": "inspect_camera", "status": "running",
                    "created_monotonic_s": time.monotonic()}
            self.active = {"task": task, "cancel": threading.Event(), "thread": None}
            self.results[task["task_id"]] = task
            self._trim()
            return 200, {"status": "reserved", "task_id": task["task_id"]}

    def release_camera(self, task_id):
        with self.lock:
            if not self.active or self.active["task"].get("action") != "inspect_camera" or self.active["task"]["task_id"] != task_id:
                return 409, {"status": "task_id_mismatch"}
            self.active["task"]["status"] = "completed"
            self.active = None
            self.changed.notify_all()
            return 200, {"status": "released"}

    def tick(self):
        with self.lock:
            record = self.active
            if not record:
                return
            task = record["task"]
            age = time.monotonic() - task["created_monotonic_s"]
            if task["action"] == "inspect_camera":
                if age > self.config["camera_lease_s"]:
                    # A crashed voice process releases its flock. Never expire a live RPC.
                    with open(self.config["camera_lock"], "a") as lease:
                        try:
                            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            return
                        self.active = None
                        task["status"] = "expired"
                        self.changed.notify_all()
                return
            left = time.monotonic() - self.followed.get(task["task_id"], time.monotonic()) > FOLLOW_S
            expired = (left or age > self.config["task_timeout_s"]) and not record["cancel"].is_set()
            if expired and left:
                print("r1_assistant: the voice does not ask for %s any more, it is stopped" % task["action"], file=sys.stderr, flush=True)
        if expired:
            self.cancel(task["task_id"])

    def route(self, path, payload):
        if not isinstance(payload, dict):
            return 400, {"status": "invalid_request"}
        if path == "/tasks":
            return self.submit(payload)
        if path == "/status":
            return 200, self.snapshot(payload.get("task_id"))
        if path == "/status/wait":
            task_id, wait_ms, stage = payload.get("task_id"), payload.get("wait_ms"), payload.get("stage")
            if not isinstance(task_id, str) or not task_id or type(wait_ms) is not int or not 50 <= wait_ms <= 1500 or not isinstance(stage, (str, type(None))):
                return 400, {"status": "invalid_request"}
            return 200, self.wait_status(task_id, wait_ms, stage)
        if path == "/cancel":
            if self.active and self.active["task"]["action"] == "inspect_camera":
                return 200, {"status": "camera_busy", "answer": "Mình chỉ đang nhìn thôi, không có đi nha."}
            return self.cancel(payload.get("task_id"), payload.get("request_id"))
        if path == "/camera/acquire":
            return self.reserve_camera()
        if path == "/camera/release":
            return self.release_camera(payload.get("task_id"))
        if path == "/circle/room":  # before the robot asks whether the space around it is free
            with self.lock:
                busy = self.active is not None   # the camera belongs to that task: the question is asked again before the turn
            return 200, (None if busy else self.backends.circle_refusal()) or {"status": "ok"}
        if path == "/gesture/status":
            return 200, self.backends.owner("status")
        if path == "/hurry":  # "không cần vậy nữa, quay luôn": the gesture ends the usual safe way, and the order that waits for it begins
            with self.lock:
                if self.pending is None or not self.pending["after"] or not self.active or self.active["task"]["action"] != "gesture":
                    return 200, {"ok": True, "status": "idle"}
                task_id = self.active["task"]["task_id"]
            code, result = self.cancel(task_id)
            return code, dict(result, ok=True, status="hurried") if result.get("status") == "cancel_requested" else result
        if path == "/gesture/cancel":
            with self.lock:
                self._drop_promised()
                if self.pending is not None and self.pending["after"]:
                    self._drop_pending()
                if not self.active or self.active["task"]["action"] != "gesture":
                    return 200, {"ok": True, "status": "idle"}
                task_id = self.active["task"]["task_id"]
            code, result = self.cancel(task_id)
            return code, dict(result, ok=True)
        return 404, {"status": "unknown_endpoint"}


def make_server(coordinator):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                self.connection.settimeout(2)
                size = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < size <= 4096:
                    raise ValueError("JSON object required")
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("incomplete body")
                code, result = coordinator.route(self.path, json.loads(raw))
            except (ValueError, TypeError, UnicodeError):
                code, result = 400, {"status": "invalid_request"}
            except Exception as exc:
                code, result = 503, {"status": "unavailable", "reason": type(exc).__name__}
            data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer((coordinator.config["host"], coordinator.config["port"]), Handler)
    server.daemon_threads = True
    return server
