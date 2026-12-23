"""Reuse P4/P6 and native gesture protocols. Never publish DDS motor commands."""
import importlib
import fcntl
import json
from pathlib import Path
import socket
import sys
import threading
import time
import uuid

POINT_STATES = ("LOOK_AND_POINT", "FAST_RECENTER_POINT")
FOUND_ANSWER = "Nó ở đằng kia nè."
# Measured 2026-12-08 on 4 successful runs: LOOK_AND_POINT -> STOP 7.7-8.1 s, i.e. ~2.5 s arm ramp,
# 2.4 s hold, ~2.5 s retract; tool result -> first robot audio 0.87-0.96 s (+0.2 s status poll).
# Announcing 1.4 s after the point event puts the voice at ~2.5 s, when the arm arrives, and lets
# the errors raised at the start of execute_target (unreachable head, policy, START) surface first.
DEFAULT_POINT_ANNOUNCE_DELAY_S = 1.4


class PointAnnouncer:
    """Decide when to say the find answer while the arm is still pointing.

    Due once the newest search event has been a point event for `delay_s` (wall time seen by
    this process). Any later event (out of head range, recenter, STOP) cancels the pending
    announcement; a new point event starts a fresh wait. Fires at most once.
    """

    def __init__(self, delay_s):
        self.delay_s = float(delay_s)
        self.pending = None  # (index of point event, monotonic time it was first seen)
        self.fired = False

    def update(self, states, now_s):
        if self.fired or not states:
            return False
        index = len(states) - 1
        if states[-1] not in POINT_STATES:
            self.pending = None
            return False
        if self.pending is None or self.pending[0] != index:
            self.pending = (index, now_s)
        if now_s - self.pending[1] >= self.delay_s:
            self.fired = True
            return True
        return False


def read_event_states(path):
    """States of a search's events.jsonl; a partly written last line is ignored."""
    states = []
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return states
    for line in lines:
        try:
            states.append(json.loads(line)["state"])
        except (ValueError, KeyError, TypeError):
            continue
    return states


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

    def start_gesture(self, task):
        if self.config["mode"] == "shadow":
            return {"ok": True, "status": "shadow", "executed": False}
        return self.owner("play", task["request_id"], task["gesture_id"])

    def run(self, task, cancel, progress):
        action = task["action"]
        if self.config["mode"] == "shadow" and action != "approach":
            return {"status": "shadow", "executed": False,
                    "answer": "Chế độ quan sát: robot chưa thực hiện chuyển động."}
        if action == "gesture":
            while True:
                state = self.owner("status")
                progress(state)
                if state.get("ok") is not True:
                    raise RuntimeError("gesture status rejected")
                if state["status"] == "idle":
                    return {"status": "cancelled" if cancel.is_set() else "completed",
                            "owner": state, "answer": "Cử chỉ đã kết thúc."}
                cancel.wait(self.config["poll_s"]) if not cancel.is_set() else time.sleep(self.config["poll_s"])
        if action in ("find_and_point", "point"):
            done = threading.Event()
            announced = threading.Event()
            watcher = threading.Thread(target=self._announce_pointing,
                                       args=(task, done, announced, progress), daemon=True)
            watcher.start()
            try:
                # point ('chỉ vào X'): the current view only, no head scan or body turn.
                result = self._search(task, cancel, face_only=False, in_place=action == "point")
            finally:
                done.set()
                watcher.join(timeout=1.0)
            if result.get("status") == "found":
                result["answer"] = FOUND_ANSWER
                result["pointing_accuracy_verified"] = False
            if announced.is_set():
                result["early_answer_sent"] = True
                if result.get("status") != "found":
                    # Rare: the arm was already pointing when execution failed (E-stop, waist
                    # envelope, stream loss). The voice has spoken; keep the contradiction visible.
                    result["early_answer_contradicted"] = True
            return result
        if action == "approach":
            return self._approach(task, cancel, progress)
        raise ValueError("unknown action")

    # Reasons a look-once round can end with; see VisualSegments / runtime.
    CAMERA_GOAL = ("estimated_visual_goal", "goal_reached_kinematic")
    LOST_TARGET = ("look_once alignment not converged", "initial visual measurement timeout", "target_lost_latched",
                   "visual recheck timeout")
    # Profile A/B target-loss handling (VisualSegments blind_after_loss false / reground): the robot stopped where it
    # lost the object instead of walking on blind. The next round grounds again from there (no search turn, and never
    # the confirm-skip shortcut, because the stop is not an arrival estimate).
    REGROUP = ("target_lost_stopped", "reground_failed")

    def _face(self, task, cancel, progress):
        """P4 search in face-only mode, then release the search owner so approach can take the APV."""
        faced = self._search(task, cancel, face_only=True)
        progress({"phase": "search", "search": faced})
        if faced.get("status") == "found":
            try:
                from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
                call_agent({"method": "release"}, timeout_s=2)
            except Exception as exc:
                faced["release_error"] = str(exc)
        return faced

    def _approach_round(self, task, cancel, progress, config):
        module = importlib.import_module("runtime")
        module.validate_config(config)
        self.approach = module.Manager(config)
        if cancel.is_set():
            return {"status": "cancelled", "active": False}, 0.
        code, admitted = self.approach.submit({"query": task["query"]})
        if code != 202:
            return dict(admitted, active=False), 0.
        used = 0.
        while True:
            if cancel.is_set():
                self.approach.cancel.set()
            state = self.approach.snapshot()
            if isinstance(state.get("total_commanded_m"), (int, float)):
                used = max(used, float(state["total_commanded_m"]))
            progress(state)
            if not state["active"]:
                return state, used
            time.sleep(self.config["poll_s"])

    def _approach(self, task, cancel, progress):
        """Find + face, then walk; if the object is gone or moved when a round ends, look for it again and re-approach.

        A round that ends by camera (estimated_visual_goal) is final. A round that ends by dead reckoning (tracker lost) is
        followed by another round, whose fresh grounding either confirms the goal without moving or walks to the object's
        new place; a round that cannot see the object at all triggers a new find + face (head scan / 180 deg turn).
        Bounded by relocate_rounds, the shared commanded-distance budget and relocate_time_s.
        """
        settings = self.config.get("search", {})
        execute = self.config["mode"] == "execute"
        # approach_profile (baseline | A | B) is read per task, so switching needs no service restart.
        config = importlib.import_module("runtime").apply_profile(
            json.loads(Path(self.config["approach_config"]).read_text()))
        arrival = config.get("arrival") or {}
        standoff = config["planner"]["controller"]["standoff_m"]
        below_view_m = arrival.get("below_view_max_m")  # absolute: camera geometry, not standoff
        skip_confirm_m = None if arrival.get("skip_confirm_margin_m") is None else standoff + arrival["skip_confirm_margin_m"]
        previous_remaining = None
        if config["execute"] != execute:
            raise ValueError("assistant/approach mode mismatch")
        search = execute and settings.get("approach_search", False)
        if search:
            faced = self._face(task, cancel, progress)
            if faced.get("status") != "found":
                return faced
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}
        relocations = settings.get("relocate_rounds", 0) if search else 0
        budget = config.get("visual_segments", {}).get("max_total_commanded_m", 3.)
        began = time.monotonic();used_total = 0.;moved = False;rounds = []
        while True:
            round_config = json.loads(json.dumps(config))
            if "visual_segments" in round_config:  # one distance budget shared by all rounds
                round_config["visual_segments"]["max_total_commanded_m"] = budget - used_total
            state, used = self._approach_round(task, cancel, progress, round_config)
            used_total += used
            reason = state.get("reason");kind = state.get("state")
            rounds.append({"reason": reason, "state": kind, "commanded_m": round(used, 3)})
            state["approach_rounds"] = rounds
            if cancel.is_set():
                return dict(state, status="cancelled", answer="Mình dừng rồi.")
            if not config["execute"]:
                return dict(state, status="shadow", answer="Đã kết thúc quan sát; robot chưa đi tới vật.")
            if kind == "NEEDS_CLARIFICATION":
                return dict(state, status="needs_clarification")
            if reason in self.CAMERA_GOAL:
                answer = "Mình tìm lại được rồi, tới nơi rồi nè." if moved else "Tới nơi rồi nè."
                return dict(state, status="estimated_goal", camera_confirmed=True, object_moved=moved,
                            physical_arrival_verified=False, answer=answer)
            if reason == "reground_inconsistent":
                # A re-grounded object did not match where the lost one should be: never switch target silently.
                return dict(state, status="failed", object_moved=moved, target_switch_refused=True,
                            answer=state.get("answer") or "Mình dừng lại cho chắc, bạn bảo lại mình nhé.")
            lost = kind == "NOT_FOUND" or reason in self.LOST_TARGET
            regroup = reason in self.REGROUP
            done_by_estimate = reason == "estimated_goal_dead_reckoned"
            remaining = state.get("remaining_m")
            remaining = float(remaining) if isinstance(remaining, (int, float)) else None
            state["profile"] = config.get("approach_profile_applied", "baseline")
            if done_by_estimate and skip_confirm_m is not None and remaining is not None and remaining <= skip_confirm_m:
                # Profile A: a dead-reckoned stop already at the standoff skips the confirming round, whose camera
                # usually cannot see a low object this close (2026-12-14: round 3 grounded not_found 0.54 m from it).
                return dict(state, status="estimated_goal", camera_confirmed=False, confirm_skipped=True,
                            object_moved=moved, physical_arrival_verified=False, answer="Mình tới gần rồi.")
            if reason == "reground_not_found":
                # Same-round re-grounding found nothing where the robot stands: this round's remaining is the evidence.
                previous_remaining = remaining
            if (kind == "NOT_FOUND" and below_view_m is not None and previous_remaining is not None
                    and previous_remaining <= below_view_m):
                # The previous round stopped (dead reckoning) within below_view_max_m of the object, where a low
                # object leaves the bottom of the image: most likely below view, not gone. Inactive when the
                # standoff keeps the robot farther away than that.
                return dict(state, status="estimated_goal", camera_confirmed=False, target_below_view_assumed=True,
                            object_moved=moved, physical_arrival_verified=False,
                            answer="Mình tới gần rồi, nó ở ngay trước mặt mình nè.")
            previous_remaining = remaining if (done_by_estimate or regroup) else None
            exhausted = (len(rounds) > relocations or budget - used_total < .3
                         or time.monotonic() - began > settings.get("relocate_time_s", 150.))
            if "owner ACK rejected" in str(reason):
                # The leg controller revoked the approach session (manual stick input, mode/eligibility change,
                # emergency stop). Never reopen it automatically: that would override the operator.
                return dict(state, status="failed", owner_revoked=True,
                            answer="Mình dừng lại vì tay cầm vừa lấy lại quyền điều khiển. Bạn nói lại khi sẵn sàng nhé.")
            if exhausted or not (lost or done_by_estimate or regroup):
                if done_by_estimate:
                    return dict(state, status="estimated_goal", camera_confirmed=False, object_moved=moved,
                                physical_arrival_verified=False,
                                answer="Mình tới gần rồi.")
                if regroup:
                    return dict(state, status="not_found", object_moved=moved,
                                answer="Mình mất dấu nó giữa đường nên dừng lại, bạn chỉ lại giúp mình nhé.")
                if kind == "NOT_FOUND" or lost:
                    return dict(state, status="not_found", object_moved=moved,
                                answer="Mình không thấy nó nữa, bạn chỉ lại giúp mình nhé.")
                return dict(state, status="failed", answer="Mình chưa đi tới được, bạn thử lại giúp mình nhé.")
            if lost:
                # The object is not where the robot is looking: search again (head scan, 180 deg turn) and face it.
                moved = True
                faced = self._face(task, cancel, progress)
                if faced.get("status") != "found":
                    return dict(faced, object_moved=True, approach_rounds=rounds,
                                answer="Mình không tìm lại được nó, bạn chỉ giúp mình nhé.")
                if cancel.is_set():
                    return {"status": "cancelled", "answer": "Mình dừng rồi."}
            # After a dead-reckoned stop the next round's fresh grounding confirms the goal or follows the object.


    def _announce_pointing(self, task, done, announced, progress):
        """Publish the find answer on progress while the arm points, before it retracts."""
        delay = self.config.get("search", {}).get("point_announce_delay_s", DEFAULT_POINT_ANNOUNCE_DELAY_S)
        announcer = PointAnnouncer(delay)
        while not done.wait(0.05):
            active = getattr(self.search, "ACTIVE", None) if self.search else None
            if not active:
                continue
            if announcer.update(read_event_states(active["output"] / "events.jsonl"), time.monotonic()):
                announced.set()
                progress({"phase": "pointing",
                          "early_answer": {"status": "found", "answer": FOUND_ANSWER}})
                return

    def _search(self, task, cancel, face_only, in_place=False):
        # This stdlib orchestrator launches image processing in its own env.
        self.search = importlib.import_module("experiments.r1_object_grounding.p5_voice_search.server")
        if cancel.is_set():
            return {"status": "cancelled"}
        settings = self.config["search"]
        with open(self.config["camera_lock"], "a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.search.run_search(
                task["query"], adapter_argv=Path(settings["adapter_argv"]),
                runtime_root=Path(self.config["hb_root"]),
                bbox_config=Path(settings["bbox_config"]),
                vision_config=Path(settings["vision_config"]),
                output_root=Path(self.config["runs_dir"]) / "search",
                head_only=settings["head_only"], body_turns=settings["body_turns"],
                body_step_deg=settings["body_step_deg"], batch_head_capture=True,
                python_executable=self.config["search_python"], cancel_event=cancel,
                face_only=face_only, in_place=in_place)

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
            active = self.search.ACTIVE if self.search else None
            if active:  # still in the find-and-face phase
                active["cancel"].touch()
                from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
                return call_agent({"method": "release"}, timeout_s=2)
            return {"status": "cancel_requested"}
        if task["action"] in ("find_and_point", "point"):
            active = self.search.ACTIVE if self.search else None
            if active:
                active["cancel"].touch()
            # Release sender promptly even while vision/cloud is finishing.
            from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
            return call_agent({"method": "release"}, timeout_s=2)
        return {"status": "cancel_requested"}

    def recover(self, task):
        """A failed worker must not free motion ownership on an uncertain reply."""
        if task["action"] == "gesture":
            result = self.owner("status")
            return result.get("ok") is True and result.get("status") == "idle"
        if task["action"] == "approach":
            if self.approach is None:
                return False
            state = self.approach.snapshot()
            stop = state.get("stop") or {}
            return (not state["active"] and ((not stop and not state.get("motion_requests_sent", 0))
                    or (stop.get("stop_acknowledged") is True and stop.get("release_acknowledged") is not False)))
        return False  # Search worker must actually exit before admission resumes.
