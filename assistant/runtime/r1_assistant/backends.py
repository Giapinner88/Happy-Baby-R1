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

    def check_inputs(self, task, cancel):
        """Read-only: raises when calibration, camera or depth cannot support an approach. Nothing moves."""
        config = json.loads(Path(self.config["approach_config"]).read_text())
        if config["execute"] != (self.config["mode"] == "execute"):
            raise ValueError("assistant/approach mode mismatch")
        importlib.import_module("runtime").check_inputs(config, cancel)

    def run(self, task, cancel, progress, admit=None):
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
        if action == "find_and_point":
            result = self._search(task, cancel, face_only=False)
            if result.get("status") == "found":
                result["answer"] = "Nó ở đằng kia nè."
                result["pointing_accuracy_verified"] = False
            return result
        if action == "approach":
            return self._approach(task, cancel, progress, admit)
        raise ValueError("unknown action")

    # Reasons a look-once round can end with; see VisualSegments / runtime. Any reason starting with "target_lost" is a loss too.
    CAMERA_GOAL = ("estimated_visual_goal", "goal_reached_kinematic")
    LOST_TARGET = ("look_once alignment not converged", "initial visual measurement timeout", "target_lost_latched",
                   "visual recheck timeout")
    MIN_ROUND_S = 15.  # a new round needs this much of the shared time budget to be worth starting
    # Ends of a rolling round that are neither arrival nor loss. Anything else, a fault included, gets the generic failure.
    ROLLING_ENDS = {
        "too_close": "Mình đứng hơi gần vật rồi mà không đi lùi được nên dừng ở đây.",
        "leg_limit": "Mình đã đi hết số lần cho phép mà chưa tới được, bạn thử lại giúp mình nhé.",
        "depth_no_progress": "Mình đi mà thấy vật không gần thêm, nên mình dừng lại, bạn kiểm tra giúp mình nhé.",
        "insufficient_motion_budget": "Mình đã đi hết quãng được phép mà chưa tới được, bạn thử lại giúp mình nhé.",
    }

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

    def _approach_round(self, task, cancel, progress, config, admit=None):
        module = importlib.import_module("runtime")
        module.validate_config(config)
        self.approach = module.Manager(config, admit)
        if cancel.is_set():
            return {"status": "cancelled", "active": False}, 0.
        code, admitted = self.approach.submit({"query": task["query"]})
        if code != 202:
            return dict(admitted, active=False), 0.
        used, legs = 0., 0
        while True:
            if cancel.is_set():
                self.approach.cancel.set()
            state = self.approach.snapshot()
            if isinstance(state.get("total_commanded_m"), (int, float)):
                used = max(used, float(state["total_commanded_m"]))
            if type(state.get("segment_index")) is int:
                legs = max(legs, state["segment_index"])
            progress(state)
            if not state["active"]:
                # Any other end may hide a depth, worker or camera fault: look at depth again before the next approach.
                if not (state.get("reason") in self.CAMERA_GOAL or state.get("state") in ("NOT_FOUND", "NEEDS_CLARIFICATION")
                        or (cancel.is_set() and state.get("accepted"))):
                    module.DEPTH_OK.clear()
                return (dict(state, legs_used=legs) if legs and config.get("rolling", {}).get("enabled") else state), used
            time.sleep(self.config["poll_s"])

    def _approach(self, task, cancel, progress, admit=None):
        """Find + face, then walk; if the object is gone or moved when a round ends, look for it again and re-approach.

        A round that ends by camera (estimated_visual_goal) is final. A round that loses the target stops at once (STOP and
        RELEASE acknowledged, owner still permitting), then triggers a new find + face (head scan / 180 deg turn) and a new
        round, whose fresh grounding and depth either confirm the goal without moving or walk to the object's new place.
        Bounded by relocate_rounds, the shared commanded-distance budget and relocate_time_s (shared by all rounds).
        """
        settings = self.config.get("search", {})
        execute = self.config["mode"] == "execute"
        config = json.loads(Path(self.config["approach_config"]).read_text())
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
        began = time.monotonic();used_total = 0.;moved = False;rounds = [];legs_total = 0
        time_budget = settings.get("relocate_time_s", 150.)
        while True:
            round_config = json.loads(json.dumps(config))
            if "visual_segments" in round_config:  # one distance and one time budget shared by all rounds
                segments = round_config["visual_segments"]
                segments["max_total_commanded_m"] = budget - used_total
                segments["max_duration_s"] = min(segments["max_duration_s"], max(time_budget - (time.monotonic() - began), 1.))
            if config.get("rolling", {}).get("enabled"):  # one leg limit for all rounds, like the distance and time budgets
                round_config["rolling_legs_used"] = legs_total
            state, used = self._approach_round(task, cancel, progress, round_config, admit)
            used_total += used
            legs_total = max(legs_total, state.get("legs_used", 0))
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
                pointing = self._point(state, cancel, progress)
                answer = ("Mình tìm lại được rồi, tới nơi rồi nè, " if moved else "Tới nơi rồi nè, ") + self.POINT_ANSWERS.get(pointing["status"], "")
                cancelled = pointing["status"] == "cancelled"
                return dict(state, status="cancelled" if cancelled else "estimated_goal", camera_confirmed=True, object_moved=moved,
                            physical_arrival_verified=False, pointing=pointing, pointing_accuracy_verified=False,
                            answer="Mình dừng rồi." if cancelled else answer)
            lost = kind == "NOT_FOUND" or reason in self.LOST_TARGET or str(reason).startswith("target_lost")
            exhausted = (len(rounds) > relocations or budget - used_total < .3
                         or time_budget - (time.monotonic() - began) < self.MIN_ROUND_S)
            if "owner ACK rejected" in str(reason):
                # The leg controller revoked the approach session (manual stick input, mode/eligibility change,
                # emergency stop). Never reopen it automatically: that would override the operator.
                return dict(state, status="failed", owner_revoked=True,
                            answer="Mình dừng lại vì tay cầm vừa lấy lại quyền điều khiển. Bạn nói lại khi sẵn sàng nhé.")
            if exhausted or not lost:
                if lost:
                    return dict(state, status="not_found", object_moved=moved,
                                answer="Mình không thấy nó nữa, bạn chỉ lại giúp mình nhé.")
                return dict(state, status="failed", answer=self.ROLLING_ENDS.get(reason, "Mình chưa đi tới được, bạn thử lại giúp mình nhé."))
            blocked = self._search_blocked(state, config)
            if blocked:
                # Searching turns the robot: not before it is known to be stopped and released, and never against the operator.
                return dict(state, status="failed", search_blocked=blocked,
                            answer="Mình dừng lại và chưa tìm lại được, bạn nói lại khi sẵn sàng nhé.")
            # The target is lost: search again (head scan, 180 deg turn) and face it; the next round walks only after a fresh look.
            moved = True
            faced = self._face(task, cancel, progress)
            if faced.get("status") != "found":
                return dict(faced, object_moved=True, approach_rounds=rounds,
                            answer="Mình không tìm lại được nó, bạn chỉ giúp mình nhé.")
            if cancel.is_set():
                return {"status": "cancelled", "answer": "Mình dừng rồi."}

    pointing = False  # True while the arm may be owned by the pointing after an arrival
    # Closing the camera and the depth worker takes up to about 4.5 s after the last look. The robot stands still, the object may not.
    POINT_MAX_AGE_S = 6.
    POINT_MAX_JOINT_ERROR_DEG = 20.  # arm sag is below 8 deg per joint; beyond this the owner did not let the arm follow
    POINT_ANSWERS = {
        "pointed": "nó đây nè.",
        "no_position": "mà mình chưa nhìn rõ vị trí nên không chỉ tay được.",
        "out_of_reach": "mà chỗ này mình với tay chỉ không tới.",
        "arm_refused": "mà tay mình chưa sẵn sàng nên mình không chỉ được.",
        "failed": "mà mình chỉ tay chưa được.",
    }

    def _agent(self, method, timeout_s=2, **params):
        from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
        return call_agent({"method": method, "params": params}, timeout_s=timeout_s)

    def _release_arm(self):
        """The arm counts as free only once the agent confirms that it stopped sending; raises otherwise."""
        if self._agent("release").get("status") != "released":
            raise RuntimeError("arm release not confirmed")
        self.pointing = False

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
                "range_is_measured": True, "collision_checked": False, "balance_validated": False}

    def _point(self, state, cancel, progress):
        """Point at the object where the final standing look of the walk measured it: no new image, no new search.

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
            arm = self._agent("state")
        except Exception as exc:
            return {"status": "arm_refused", "reason": "arm agent: %s" % exc}
        try:
            target = self._point_plan(look["point"], arm)
        except Exception as exc:
            return {"status": "out_of_reach" if isinstance(exc, ValueError) else "failed", "reason": str(exc)}
        age = time.monotonic() - look["stamp"]
        if not 0 <= age <= self.POINT_MAX_AGE_S:
            return {"status": "no_position", "reason": "the measured position is %.1f s old" % age}
        progress({"phase": "pointing", "target": target})
        reply = {}

        def execute():
            try:
                reply.update(self._agent("execute_target", 55, target=target))
            except Exception as exc:
                reply["error"] = str(exc)
        self.pointing = True  # before the last look at cancel: from here cancel() releases the arm
        if cancel.is_set():
            self.pointing = False
            return {"status": "cancelled", "reason": "cancelled before the arm moved"}
        worker = threading.Thread(target=execute, daemon=True)
        worker.start()
        while worker.is_alive():
            if cancel.is_set():  # again on every poll: a release that arrives before the target does stops nothing
                try:
                    self._agent("release")
                except Exception:
                    pass
            worker.join(self.config["poll_s"])
        self._release_arm()
        error = reply.get("max_joint_error_deg")
        if cancel.is_set():
            return {"status": "cancelled", "reason": reply.get("error", "cancelled")}
        if reply.get("status") != "command_completed":
            return {"status": "failed", "reason": reply.get("error", "arm agent: %s" % reply.get("status"))}
        if error is None or not error <= self.POINT_MAX_JOINT_ERROR_DEG:
            return {"status": "failed", "reason": "the arm did not follow the command", "max_joint_error_deg": error}
        return {"status": "pointed", "side": target["selected_arm"], "position_age_s": round(age, 2),
                "compensation": reply.get("compensation"), "max_joint_error_deg": error}

    def _search(self, task, cancel, face_only):
        # This stdlib orchestrator launches image processing in its own env.
        self.search = importlib.import_module("experiments.r1_object_grounding.p5_voice_search.server")
        if cancel.is_set():
            return {"status": "cancelled"}
        settings = self.config["search"]
        workers = {}
        if settings.get("worker_enabled", False):
            workers = {"perception_workers": settings.get("worker_count", 2),
                       "worker_ready_timeout_s": settings.get("worker_ready_timeout_s", 10),
                       "worker_view_timeout_s": settings.get("worker_view_timeout_s", 120)}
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
                face_only=face_only, **workers)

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
                return self._agent("release")
            active = self.search.ACTIVE if self.search else None
            if active:  # still in the find-and-face phase
                active["cancel"].touch()
                from experiments.r1_object_grounding.p6_onboard.local_bridge import call_agent
                return call_agent({"method": "release"}, timeout_s=2)
            return {"status": "cancel_requested"}
        if task["action"] == "find_and_point":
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
            if self.pointing:
                try:
                    self._release_arm()
                except Exception:
                    return False
            state = self.approach.snapshot()
            stop = state.get("stop") or {}
            return (not state["active"] and ((not stop and not state.get("motion_requests_sent", 0))
                    or (stop.get("stop_acknowledged") is True and stop.get("release_acknowledged") is not False)))
        return False  # Search worker must actually exit before admission resumes.
