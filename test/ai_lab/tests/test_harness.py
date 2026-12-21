"""Harness self-tests: the oracle must notice planted faults. Not product evidence."""
import copy
import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import replay  # noqa: E402


def case(name):
    return replay.load_case(LAB / "cases" / (name + ".json"))


@pytest.mark.parametrize("name,fault,field", [
    ("RACE01", "leak_old_pcm", "sink_markers"),
    ("CHAT01", "drop_stream_end", "streams_ended"),
    ("CHAT01", "swap_speaker", "speaker"),
    ("PIC01", "stale_frame", "uploaded_frames"),
    ("STOP01", "duplicate_admission", "admitted"),
    ("BUSY01", "busy_autorun", "admitted"),
])
def test_planted_fault_is_caught(name, fault, field):
    result, _ = replay.run_case(case(name), faults=[fault])
    assert result["status"] == "FAIL"
    assert field in [d["field"] for d in result["differences"]]


def test_gap_judgement_is_strict():
    gap = {"expect": {"n": 0, "m": 0}, "known_gap": {"id": "G", "observed": {"n": 1}}}
    assert replay.judge(gap, {"n": 1, "m": 0})[0] == "KNOWN_GAP"
    assert replay.judge(gap, {"n": 0, "m": 0})[0] == "FAIL"  # closed gaps must be unmarked
    assert replay.judge(gap, {"n": 1, "m": 1})[0] == "FAIL"  # a second problem is not covered
    assert replay.judge(gap, {"n": 1})[0] == "FAIL"  # missing is not zero


@pytest.mark.parametrize("change", [
    {"schema": 2}, {"clock": "real"}, {"transport": "live"}, {"events": []}, {"expect": {}}, {"seed": "42"},
    {"events": [{"at_ms": 5, "type": "a"}, {"at_ms": 4, "type": "a"}]}, {"case": "OTHER"},
])
def test_bad_fixture_is_rejected(tmp_path, change):
    data = {**case("CHAT01"), **change}
    path = tmp_path / "CHAT01.json"
    path.write_text(json.dumps(data))
    with pytest.raises(replay.FixtureError):
        replay.load_case(path)


def test_empty_set_unknown_event_and_missing_required_case_exit_2(tmp_path):
    config = tmp_path / "offline.json"
    cases = tmp_path / "cases"
    cases.mkdir()
    settings = {"transport": "fake_only", "cases_dir": "cases", "required_cases": []}
    run = ["--config", str(config), "--out", str(tmp_path)]
    config.write_text(json.dumps(settings))
    assert replay.main(run) == 2
    bad = copy.deepcopy(case("CHAT01"))
    bad["events"][0]["type"] = "not_an_event"
    (cases / "CHAT01.json").write_text(json.dumps(bad))
    assert replay.main(run) == 2
    config.write_text(json.dumps({**settings, "required_cases": ["RACE01"]}))
    assert replay.main(run) == 2


def test_network_and_subprocess_are_refused_and_counted():
    from sandbox import Counters, ForbiddenIO, VirtualLoop, sandbox
    loop, counters = VirtualLoop(), Counters()
    with sandbox(loop, counters, lambda function, args: 0.001):
        with pytest.raises(ForbiddenIO):
            socket.create_connection(("127.0.0.1", 9))
        with pytest.raises(ForbiddenIO):
            subprocess.run(["true"])
    loop.close()
    assert counters.network_calls >= 1 and counters.hardware_calls == 1
    assert subprocess.run(["true"]).returncode == 0  # restored afterwards


def test_overlay_is_removed_between_cases():
    replay.run_case(case("PIC01"))
    from hb_voice.vision_tools import VisionToolController
    assert not hasattr(VisionToolController, "_r1_assistant_installed")
    assert replay.run_case(case("PIC01_BASE"))[0]["status"] == "PASS"
