"""S04: synthetic vision results composed with tasks, in both assistant modes.

Every case runs the real consent gate, overlay, Coordinator, RobotBackends, runtime.Manager.submit, p4 Search and the
depth/odometry/gate modules; only the robot, the cloud grounding call and the camera frame are synthetic.
KNOWN_GAP cases record what the product cannot do today: each one fails if the behaviour changes either way.
"""
import json
from pathlib import Path
import re
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(LAB), str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
import replay  # noqa: E402

CASES = sorted((LAB / "cases").glob("S04_*.json"))
GAPS = {}  # case -> known_gap id; S04-G1 was closed by T4

# scenario -> case per assistant mode ("A" = assistant overlay, "B" = stock voice with the marker approach tools).
# A string is the key of an entry in test_s04_unsupported.UNSUPPORTED: the mode cannot do it, with evidence there.
MATRIX = {
    "wrong target: two look-alikes": {"A": "S04_AMBIGUOUS_A", "B": "S04_AMBIGUOUS_B"},
    "wrong target: detection differs from the request": {"A": "S04_ABSENT_A", "B": "S04_ABSENT_B"},
    "wrong target: mislabelled selection": {"A": "S04_LABEL_MISMATCH_A", "B": "S04_LABEL_MISMATCH_B"},
    "object moved between look and task": {"A": "S04_MOVED_A", "B": "S04_MOVED_B"},
    "object gone at task time": {"A": "S04_GONE_A", "B": "S04_ABSENT_B"},
    "object lost during the task": {"A": "S04_MOVED_DURING_A", "B": "relocation_is_in_robot_backends_only"},
    "camera permission used up": {"A": "S04_CONSENT_USED_A", "B": "S04_CONSENT_USED_B"},
    "camera permission expired": {"A": "S04_CONSENT_TTL_A", "B": "S04_CONSENT_TTL_B"},
    "bad depth at approach time": {"A": "S04_DEPTH_A", "B": "S04_DEPTH_B"},
    "calibration missing": {"A": "S04_CALIBRATION_MISSING_A", "B": "S04_CALIBRATION_MISSING_B"},
    "calibration unusable": {"A": "S04_CALIBRATION_SIZE_MISMATCH_A", "B": "S04_CALIBRATION_SIZE_MISMATCH_B"},
    "no admission without depth or calibration": {"A": "S04_NO_DATA_ADMISSION_A", "B": "S04_NO_DATA_ADMISSION_B"},
    "gate closed: teleop, stale or dead owner, busy": {"A": "S04_GATE_A", "B": "S04_BUSY_B"},
    "gate closed: not armed": {"A": "S04_NOT_ARMED_A", "B": "base_mode_reads_no_owner_state"},
    "late or duplicate terminal": {"A": "S04_LATE_TERMINAL_A", "B": "S04_DUPLICATE_B"},
    "cancel ack is not the terminal": {"A": "S04_CANCEL_ACK_A", "B": "base_status_is_global"},
}


def load(name):
    return replay.load_case(LAB / "cases" / (name + ".json"))


def run(name, **change):
    return replay.run_case({**load(name), **change})


def test_every_case_file_is_in_the_matrix_and_every_matrix_case_exists():
    in_matrix = {value for modes in MATRIX.values() for value in modes.values() if value.startswith("S04_")}
    assert in_matrix == {path.stem for path in CASES}
    assert len(CASES) >= 25


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case_matches_the_product_and_is_deterministic(path):
    first, second = run(path.stem)[0], run(path.stem)[0]
    assert first["status"] == ("KNOWN_GAP" if path.stem in GAPS else "PASS"), first["differences"]
    assert first["known_gap"] == GAPS.get(path.stem)
    assert first["trace_sha256"] == second["trace_sha256"]


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_trace_ties_frame_turn_task_owner_and_terminal(path):
    result, trace = run(path.stem)
    observed = result["observed"]
    assert observed["hardware_calls"] == 0 and observed["network_calls"] == 0
    assert observed["orphan_finishes"] == 0  # the fixture script and the product agree on which tasks exist
    assert observed["ray_depth_exposed"] == 0 and observed["distance_claims"] == 0  # D04: no real distance anywhere
    for call in observed["calls"]:
        assert call["turn"] >= 1 and call["frame"] != "none" or call["tool"] == "cancel_task"
        assert call["owner"].startswith("teleop:") and call["status"]
    for task in observed["tasks"]:
        events = [e for e in trace if e.get("task") == task["task"]]
        checked = next(e for e in events if e["event"] in ("checking", "admission"))
        admissions = [e for e in events if e["event"] == "admission"]
        assert len(admissions) == observed["admitted"].count(task["request"]) <= 1  # refused while checking, or accepted once
        admission = admissions[0] if admissions else checked
        terminal = next(e for e in events if e["event"] == "terminal")
        assert (admission["request"], admission["turn"], admission["frame"], admission["owner"]) == \
            (task["request"], task["turn"], task["frame"], task["owner"])
        assert terminal["status"] == task["terminal"] and events.index(terminal) > events.index(admission)
        assert terminal["t_ms"] > admission["t_ms"] or not admissions  # a refused check takes no virtual time
        before = [e for e in trace if e["t_ms"] <= admission["t_ms"]]
        assert any(e["event"] == "turn_open" and e["turn"] == task["turn"] for e in before)
        assert any(e["event"] == "frame" and e["frame"] == task["frame"] for e in before)
        request = next(e for e in trace if e["event"] == "tool_request" and e["request"] == task["request"])
        assert request["turn"] == task["turn"] and request["t_ms"] < admission["t_ms"]
        assert all(view in load(path.stem)["frames"] for view in task["views"])


def test_nothing_is_admitted_unless_the_gate_said_yes():
    """Every refusal in the gate cases leaves no task, no backend run and no queued request behind.

    r5 is a clear new order: it replaces the walk r4 and starts only after that has ended."""
    gate = run("S04_GATE_A")[0]["observed"]
    assert gate["admitted"] == ["r4", "r5"] and gate["backend_runs"] == 2
    assert [t["terminal"] for t in gate["tasks"]] == ["cancelled", "found"]
    assert [c["status"] for c in gate["calls"]] == ["teleop_on", "not_ready", "not_ready", "replaced", "found"]
    busy = run("S04_BUSY_B")[0]["observed"]
    assert busy["admitted"] == ["r1"] and busy["by_call"]["r2"] == "busy" and busy["backend_runs"] == 1


def test_both_modes_refuse_motion_without_calibration_or_depth():
    for name in ("S04_CALIBRATION_MISSING_A", "S04_CALIBRATION_MISSING_B", "S04_CALIBRATION_SIZE_MISMATCH_A",
                 "S04_CALIBRATION_SIZE_MISMATCH_B", "S04_NO_DATA_ADMISSION_A", "S04_NO_DATA_ADMISSION_B"):
        assert run(name)[0]["observed"]["motion_permitted"] == 0, name
    # the measured target refuses, before the walk owns the legs
    for name in ("S04_DEPTH_A", "S04_DEPTH_B"):
        observed = run(name)[0]["observed"]
        assert observed["motion_permitted"] == 1  # only the control frame with a good reading
        refused = [t for t in observed["tasks"] if t["frame"] != "f_ok"]
        assert len(refused) == 4 and all(t["gate"] is None for t in refused) and [t["ground"] for t in refused] == [["STOPPED"]] * 4
        assert observed["admitted"] == ["r1"]


def test_case_files_hold_no_secret_host_or_chosen_distance():
    for path in CASES:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\bsk-[A-Za-z0-9]{8,}|/home/|/run/|\.local|https?://|@|password|token", text), path.name
        assert not re.search(r"distance_m|max_distance|\b30 ?cm\b|\b1 ?m\b", text), path.name  # D04 stays open


def test_the_distance_detector_notices_a_number_with_a_unit_and_only_that():
    import drivers
    for text in ("Cách khoảng 1,5 m", "đi 30 cm", "2.5 mét", "50cm"):
        assert drivers.DISTANCE_TEXT.search(text), text
    for text in ("Quả bóng bên trái", "Tới nơi rồi nè.", "Mình tới gần rồi.", "Thấy rồi."):
        assert not drivers.DISTANCE_TEXT.search(text), text
