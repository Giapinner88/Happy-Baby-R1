"""S04: the new cases must notice product breakage. Each mutation is applied in-process, the unmutated run is the control."""
import importlib
from pathlib import Path
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
APP = ROOT / "assistant/app"
P6 = APP / "experiments/r1_object_grounding/p6_robot_local"
sys.path[:0] = [str(LAB), str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
import replay  # noqa: E402


def status(name):
    return replay.run_case(replay.load_case(LAB / "cases" / (name + ".json")))[0]["status"]


def fails(*names):
    assert [status(n) for n in names] == ["FAIL"] * len(names), names


def controls(*names):
    assert [status(n) for n in names] == ["PASS"] * len(names), names


@pytest.fixture
def app_path(monkeypatch):
    monkeypatch.syspath_prepend(str(APP))
    monkeypatch.syspath_prepend(str(P6))
    return importlib.import_module("runtime")


def mutate_loaded(monkeypatch, module_name, change):
    """The lab loads p4 search and the grounding module by file for every run: change them right after the load."""
    import drivers
    original = drivers._load

    def load(name, path):
        module = original(name, path)
        if name == module_name:
            change(module)
        return module
    monkeypatch.setattr(drivers, "_load", load)


def test_permission_not_spent_by_the_look_is_caught_in_both_modes(monkeypatch):
    from hb_voice.camera_consent import CameraConsent
    from r1_assistant import voice as overlay
    controls("S04_CONSENT_USED_A", "S04_CONSENT_USED_B")
    original = CameraConsent.authorize

    async def authorize(self, *, task=False):
        verdict = await original(self, task=task)
        self._used = False
        return verdict
    monkeypatch.setattr(CameraConsent, "authorize", authorize)
    fails("S04_CONSENT_USED_B")
    # in assistant mode the overlay keeps its own single-use flag, so one layer alone is not enough to break it
    controls("S04_CONSENT_USED_A")
    monkeypatch.setattr(overlay, "consented", lambda: True)
    fails("S04_CONSENT_USED_A")


def test_a_longer_permission_ttl_is_caught_in_both_modes(monkeypatch):
    from hb_voice.camera_consent import CameraConsent
    from r1_assistant import voice as overlay
    controls("S04_CONSENT_TTL_A", "S04_CONSENT_TTL_B")
    monkeypatch.setitem(CameraConsent.__init__.__kwdefaults__, "ttl_s", 600.0)
    fails("S04_CONSENT_TTL_B")
    controls("S04_CONSENT_TTL_A")  # the overlay TTL still refuses at 61 s
    monkeypatch.setattr(overlay, "CONSENT_TTL_S", 600.0)
    fails("S04_CONSENT_TTL_A")


def test_a_gate_that_ignores_teleop_is_caught(monkeypatch):
    from r1_assistant import service
    controls("S04_GATE_A")
    monkeypatch.setattr(service, "teleop_start_state", lambda *args, **kwargs: "off")
    fails("S04_GATE_A")


def test_a_gate_that_runs_a_second_task_is_caught_in_assistant_mode(monkeypatch):
    from r1_assistant import service
    controls("S04_GATE_A")
    submit = service.Coordinator.submit

    def forgetful(self, payload):
        kept, self.active = self.active, None
        try:
            return submit(self, payload)
        finally:
            self.active = self.active or kept
    monkeypatch.setattr(service.Coordinator, "submit", forgetful)
    fails("S04_GATE_A")


def test_a_gate_that_runs_a_second_task_is_caught_in_base_mode(monkeypatch, app_path):
    controls("S04_BUSY_B")
    voice_tools = importlib.import_module("voice_tools")
    manager = app_path.Manager.submit

    def forget(self, payload):
        self.active = False
        return manager(self, payload)
    monkeypatch.setattr(app_path.Manager, "submit", forget)
    monkeypatch.setattr(voice_tools, "claim_camera", lambda path: open("/dev/null"))  # the camera lock would refuse too
    fails("S04_BUSY_B")


def test_a_duplicate_request_that_is_admitted_again_is_caught(monkeypatch):
    from r1_assistant import service
    controls("S04_LATE_TERMINAL_A")
    submit = service.Coordinator.submit

    def forgetful(self, payload):
        self.requests.clear()
        return submit(self, payload)
    monkeypatch.setattr(service.Coordinator, "submit", forgetful)
    fails("S04_LATE_TERMINAL_A")


def test_a_late_cancel_that_overwrites_the_terminal_state_is_caught(monkeypatch):
    from r1_assistant import service
    controls("S04_LATE_TERMINAL_A")
    cancel = service.Coordinator.cancel

    def overwrite(self, task_id=None, request_id=None):
        reply = cancel(self, task_id, request_id)
        if task_id in self.results:
            self.results[task_id]["status"] = "cancelled"
        return reply
    monkeypatch.setattr(service.Coordinator, "cancel", overwrite)
    fails("S04_LATE_TERMINAL_A")


def test_choosing_one_of_two_candidates_alone_is_caught(monkeypatch):
    controls("S04_AMBIGUOUS_A")

    def pick_first(module):
        original = module.Search.accept_observation

        def accept(self, o, head, body, captured=None):
            o = original(self, o, head, body, captured)
            if o["decision"] == "ask":
                first, box = o["candidates"][0], o["candidates"][0]["bbox"]
                o.update(decision="selected", identity_key=first["label"], target_heading_deg=0.0,
                         bbox=[box["x_min"] / 1000, box["y_min"] / 1000, box["x_max"] / 1000, box["y_max"] / 1000])
            return o
        module.Search.accept_observation = accept
    mutate_loaded(monkeypatch, "search", pick_first)
    fails("S04_AMBIGUOUS_A")


def test_accepting_bad_depth_as_good_is_caught_in_both_modes(monkeypatch, app_path):
    controls("S04_DEPTH_A", "S04_DEPTH_B")
    from ai_modules.vision import range_window
    original = range_window.RangeWindow.update

    def lenient(self, stamp, now, value):
        return original(self, stamp, now, 1.0 if value is None or value != value or value <= 0 else value)
    monkeypatch.setattr(range_window.RangeWindow, "update", lenient)
    fails("S04_DEPTH_A", "S04_DEPTH_B")


def test_skipping_the_calibration_check_is_caught_in_both_modes(monkeypatch, app_path):
    controls("S04_CALIBRATION_MISSING_A", "S04_CALIBRATION_MISSING_B", "S04_CALIBRATION_SIZE_MISMATCH_A",
             "S04_CALIBRATION_SIZE_MISMATCH_B")

    def no_check(module):
        module.optical_ray = lambda uv, wh, path: {"depth_m": None}
    mutate_loaded(monkeypatch, "grounding", no_check)
    fails("S04_CALIBRATION_MISSING_A", "S04_CALIBRATION_MISSING_B", "S04_CALIBRATION_SIZE_MISMATCH_A",
          "S04_CALIBRATION_SIZE_MISMATCH_B")


def test_a_stale_frame_for_the_task_is_caught(monkeypatch):
    """The task must look at the frame current at task time, not the one the look used."""
    controls("S04_MOVED_A", "S04_MOVED_B")
    import drivers
    original = drivers.VisionTaskWorld.begin_task

    def stale(self, request):
        original(self, request)
        self.feed = drivers.ViewFeed(["f1"])
    monkeypatch.setattr(drivers.VisionTaskWorld, "begin_task", stale)
    fails("S04_MOVED_A", "S04_MOVED_B")


def test_the_known_gaps_close_loudly(monkeypatch):
    """A fixed product turns KNOWN_GAP into FAIL until the case is updated: no silent change in either direction."""
    from r1_assistant import service
    original = service.teleop_start_state

    def armed_aware(path=service.OWNER_STATUS, now_s=None):
        state = original(path, now_s)
        values = dict(line.split("=", 1) for line in Path(path).read_text().splitlines() if "=" in line)
        return "unknown" if values.get("high_armed") == "0" else state
    monkeypatch.setattr(service, "teleop_start_state", armed_aware)
    assert status("S04_NOT_ARMED_A") == "FAIL"  # GAP_CLOSED: the script then ends a task that was never admitted
