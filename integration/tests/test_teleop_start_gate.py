"""Find/approach are allowed only while run_r1 reports START teleop off (status.env high_teleop=0).

Quest teleop processes may run in the background: run_r1 ignores the Quest stream, the Quest base
stick and H4 zero-torque unless START is on, so the START flag, not the process list, is the gate.
Missing, stale or unknown status must refuse (older controller/integration builds).
"""
import importlib.util
from pathlib import Path
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/runtime"))
from hb_voice import sayings  # noqa: E402
from r1_assistant import service  # noqa: E402


def load_agent(relative):
    path = ROOT / relative
    # The agent imports its own sibling `control`/`feedback`; never reuse another copy's.
    for name in ("control", "feedback"):
        sys.modules.pop(name, None)
    for extra in (path.parent, path.parent / "target_control"):
        sys.path.insert(0, str(extra))
    spec = importlib.util.spec_from_file_location("agent_" + relative.replace("/", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AGENT = "assistant/app/agent/robot_agent.py"


def status(tmp_path, teleop="0", age_s=0.0, **overrides):
    values = {"high_alive": "1", "high_armed": "1", "remote_alive": "1",
              "high_state": "LOCOMOTION", "high_mode": "walk",
              "updated_monotonic_ms": str(int(1000 * (time.monotonic() - age_s)))}
    if teleop is not None:
        values["high_teleop"] = teleop
    values.update(overrides)
    path = tmp_path / "status.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return path


@pytest.mark.parametrize("teleop,expected", [("0", "off"), ("1", "on"),
                                             ("unknown", "unknown"), (None, "unknown")])
def test_service_reads_start_flag(tmp_path, teleop, expected):
    assert service.teleop_start_state(status(tmp_path, teleop)) == expected


def test_service_treats_stale_or_dead_owner_as_unknown(tmp_path):
    assert service.teleop_start_state(status(tmp_path, "0", age_s=5)) == "unknown"
    assert service.teleop_start_state(status(tmp_path, "0", high_alive="0")) == "unknown"
    assert service.teleop_start_state(tmp_path / "missing.env") == "unknown"


class NoMotion:
    def run(self, task, cancel, progress):
        return {"status": "completed"}

    def start_gesture(self, task):
        return {"ok": True, "status": "accepted"}


def coordinator(tmp_path, owner_status):
    return service.Coordinator({"runs_dir": str(tmp_path / "runs"), "mode": "execute",
                                "owner_status": str(owner_status)}, NoMotion())


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
@pytest.mark.parametrize("teleop,code", [("1", "teleop_on"), ("unknown", "teleop_unknown"),
                                         (None, "teleop_unknown")])
def test_find_and_approach_refused_unless_start_off(tmp_path, action, teleop, code):
    hub = coordinator(tmp_path, status(tmp_path, teleop))
    http, reply = hub.submit({"action": action, "query": "bình nước", "request_id": "r1"})
    assert (http, reply["status"], reply["ok"]) == (409, code, False)
    assert "START" in reply["answer"] if code == "teleop_on" else reply["answer"] in sayings.TROUBLE
    assert hub.active is None and not list((tmp_path / "runs").glob("*/task.json"))


@pytest.mark.parametrize("action", ["find_and_point", "approach"])
def test_find_and_approach_admitted_with_start_off(tmp_path, action):
    hub = coordinator(tmp_path, status(tmp_path, "0"))
    http, reply = hub.submit({"action": action, "query": "bình nước", "request_id": "r2"})
    assert (http, reply["status"]) == (202, "accepted")


def test_gestures_do_not_depend_on_start(tmp_path):
    hub = coordinator(tmp_path, status(tmp_path, "1"))
    http, reply = hub.submit({"action": "gesture", "gesture_id": "wave", "request_id": "r3"})
    assert reply["status"] == "accepted"


def test_agent_search_mode_requires_start_off(tmp_path):
    agent = load_agent(AGENT)
    agent.require_walk_search_mode(status(tmp_path, "0"))
    for teleop in ("1", "unknown", None):
        with pytest.raises(RuntimeError, match="START"):
            agent.require_walk_search_mode(status(tmp_path, teleop))


@pytest.mark.parametrize("mode", ["walk", "teleop"])
def test_agent_search_runs_in_both_walking_modes_with_start_off(tmp_path, mode):
    agent = load_agent(AGENT)
    agent.require_walk_search_mode(status(tmp_path, "0", high_mode=mode))
    with pytest.raises(RuntimeError, match="START"):
        agent.require_walk_search_mode(status(tmp_path, "1", high_mode=mode))
    with pytest.raises(RuntimeError, match="locomotion"):
        agent.require_walk_search_mode(status(tmp_path, "0", high_mode="none"))


def test_agent_ignores_quest_processes_but_blocks_unguarded_senders(tmp_path):
    agent = load_agent(AGENT)
    runtime = tmp_path / "HB"
    owner = runtime / "controller/build/run_r1"
    owner.parent.mkdir(parents=True)
    owner.write_text("")
    proc = tmp_path / "proc"

    def spawn(pid, *argv):
        d = proc / str(pid)
        d.mkdir(parents=True)
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / "exe").symlink_to(owner if Path(argv[0]).name == "run_r1" else "/bin/true")

    spawn(10, str(owner))
    spawn(11, "python", "teleop/scripts/teleop/run_r1_vendor_ik_stream.py")
    spawn(12, "python", "teleop/scripts/teleop/run_r1_vendor_targets.py")
    assert agent.check_runtime_processes(runtime, proc)["owner_pid"] == "10"
    spawn(13, "python", "run_r1_policy_rollout.py")
    with pytest.raises(RuntimeError, match="competing"):
        agent.check_runtime_processes(runtime, proc)
