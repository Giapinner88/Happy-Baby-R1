"""S04: what a mode cannot do, each claim backed by a check on the product source or behaviour.

If the product changes so that a claim stops being true, the test fails and the entry must be revisited.
No product fix is made here; these are findings for the owners.
"""
import importlib
import inspect
from pathlib import Path
import re
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
APP = ROOT / "assistant/app"
P6 = APP / "experiments/r1_object_grounding/p6_robot_local"
sys.path[:0] = [str(LAB), str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
from test_s04_cases import MATRIX  # noqa: E402


@pytest.fixture(scope="module")
def runtime():
    sys.path[:0] = [str(APP), str(P6)]
    try:
        yield importlib.import_module("runtime")
    finally:
        for path in (str(APP), str(P6)):
            sys.path.remove(path)


def source(obj):
    return inspect.getsource(obj)


def test_matrix_unsupported_keys_are_all_documented():
    wanted = {value for modes in MATRIX.values() for value in modes.values() if not value.startswith("S04_")}
    assert wanted == set(UNSUPPORTED)


def test_base_mode_offers_no_task_tool_without_the_marker(monkeypatch):
    from hb_voice import approach_tools, vision_tools
    monkeypatch.setattr(approach_tools, "enabled", lambda: False)
    tools = vision_tools.VisionToolController(network_interface="offline").tools
    assert [tool.name for tool in tools] == ["inspect_camera"]  # no find, approach or cancel in stock voice


def test_base_marker_tools_are_the_only_base_task_path(monkeypatch):
    from hb_voice import approach_tools, vision_tools
    monkeypatch.setattr(approach_tools, "enabled", lambda: True)
    names = [tool.name for tool in vision_tools.VisionToolController(network_interface="offline").tools]
    assert names == ["inspect_camera", "approach_object", "cancel_approach", "approach_status"]


def test_label_check_G3_nothing_compares_the_selected_label_with_the_request(runtime):
    search = (APP / "experiments/r1_object_grounding/p4_search/search.py").read_text()
    server = (APP / "experiments/r1_object_grounding/p5_voice_search/server.py").read_text()
    assert "label" not in search and "label" not in source(runtime.Manager.run)
    assert not re.search(r"\blabel\b", server)


def test_base_cloud_grounding_runs_inside_manager_run_only(runtime):
    run = source(runtime.Manager.run)
    assert "query_openai" in run and "extract_proposal" in run  # the decision needs the cloud call and GPU workers
    assert "query_openai" not in source(runtime.Manager.submit)


def test_relocation_after_a_lost_target_lives_only_in_robot_backends():
    from r1_assistant import backends
    assert "relocate" in source(backends.RobotBackends._approach)
    assert "relocat" not in source(importlib.import_module("hb_voice.approach_tools"))


def test_gate_G2_admission_reads_no_armed_flag_in_either_mode(runtime):
    from r1_assistant import service
    assert "armed" not in source(service.teleop_start_state) and "armed" not in source(service.Coordinator.submit)
    submit = source(runtime.Manager.submit)
    assert not re.search(r"status\.env|teleop|armed|owner", submit)  # base admission reads no owner state at all
    gate = (P6 / "bounded_trial.py").read_text()
    assert "high_armed" in gate[gate.index("def owner_ready"):gate.index("def main")]  # the only armed check: at the owner ACK


def test_admission_G1_precedes_every_depth_and_calibration_check(runtime):
    from r1_assistant import service
    for text in (source(service.Coordinator.submit), source(runtime.Manager.submit)):
        assert not re.search(r"depth|calibration|range_m|optical_ray", text)
    assert "calibration" not in source(runtime.Manager.run)  # the consumers sit in the GPU worker and the grounding ray


def test_terminal_state_has_one_writer_per_service(runtime):
    from r1_assistant import service
    public = {name for name, value in vars(service.Coordinator).items()
              if callable(value) and not name.startswith("_")}
    assert public == {"snapshot", "submit", "cancel", "reserve_camera", "release_camera", "tick", "route"}  # no terminal input
    assert "task_id" not in inspect.signature(runtime.Manager.snapshot).parameters  # base keeps one global status
    paths = re.findall(r'if path == "([^"]+)"', source(service.Coordinator.route))
    assert not any("finish" in p or "done" in p or "terminal" in p or "result" in p for p in paths)


UNSUPPORTED = {
    "label_check_needs_cloud_grounding": "base mode decides inside Manager.run (cloud grounding, GPU); lab cannot reach it, "
                                         "and no code compares the label (see the G3 test)",
    "relocation_is_in_robot_backends_only": "re-search after a lost target is RobotBackends._approach; the marker approach "
                                            "in stock voice has none",
    "base_mode_reads_no_owner_state": "Manager.submit reads no owner or armed state; the gate is owner_ready at the owner ACK",
    "base_status_is_global": "runtime.Manager keeps one status, so base cannot ask the state of an earlier task by id",
}
