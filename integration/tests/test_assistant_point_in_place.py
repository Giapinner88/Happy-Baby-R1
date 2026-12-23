"""'chỉ vào X' points from the current view; 'tìm X' / 'tìm và chỉ X' keep the full search (2026-12-18).

Kinematic replay only (FeedbackReplay): no camera, grounding, arm or gait evidence.
"""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
sys.path.insert(0, str(P4))
sys.path.insert(0, str(ROOT / "assistant/runtime"))
from backends import FeedbackReplay  # noqa: E402
from search import Search, in_place_config, validate_config  # noqa: E402
from r1_assistant import backends, service, voice  # noqa: E402

CONFIG = json.loads((P4 / "config.json").read_text())
SELECTED = {"decision": "selected", "identity_key": "binh_1", "bbox": [0.4, 0.3, 0.6, 0.8]}


def run_in_place(observations, robot_cls=FeedbackReplay):
    events = []
    robot = robot_cls({"observations": observations})
    result = Search(robot, in_place_config(CONFIG), events.append).run("bình cứu hỏa")
    return result, events, robot


def states(events, name):
    return [e for e in events if e["state"] == name]


def test_in_place_config_is_valid_and_keeps_the_full_search_config_unchanged():
    c = in_place_config(CONFIG)
    validate_config(c)
    assert c["head_yaws_deg"] == [0] and c["enable_body"] is False and c["recenter_attempts"] == 0
    assert CONFIG["head_yaws_deg"] == [25, -25] and CONFIG["enable_body"] is True


def test_point_uses_one_centred_view_and_never_turns_the_body():
    result, events, robot = run_in_place([SELECTED])
    assert result["status"] == "found"
    assert [e["target_yaw_deg"] for e in states(events, "HEAD_SCAN")] == [0]
    assert not states(events, "BODY_TURN") and not states(events, "TARGET_RECENTER")
    assert len(states(events, "LOOK_AND_POINT")) == 1
    assert abs(robot.body) < 1e-9


def test_point_not_in_view_ends_without_scanning_or_turning():
    result, events, robot = run_in_place([{"decision": "not_found"}])
    assert result["status"] == "not_found_in_observed_views"
    assert len(states(events, "OBSERVATION")) == 1
    assert not states(events, "BODY_TURN")
    assert abs(robot.body) < 1e-9


class OutOfHeadRange(FeedbackReplay):
    def act(self, observation):
        raise ValueError("unreachable_head: target outside head envelope")


def test_point_outside_head_range_asks_for_a_search_instead_of_turning():
    observation = dict(SELECTED, target_heading_deg=70.0)
    result, events, robot = run_in_place([observation], OutOfHeadRange)
    assert result["status"] == "needs_body_turn"
    assert not states(events, "BODY_TURN") and not states(events, "TARGET_RECENTER")
    assert abs(robot.body) < 1e-9


def test_runner_records_in_place_and_refuses_face_only(tmp_path):
    out = tmp_path / "run"
    replay = tmp_path / "replay.json"
    replay.write_text(json.dumps({"synthetic": True, "observations": [SELECTED]}))
    command = [sys.executable, str(P4 / "run.py"), "--replay", str(replay), "--query", "bình",
               "--in-place", "--output-dir", str(out)]
    assert subprocess.run(command, cwd=P4, capture_output=True).returncode == 0
    resolved = json.loads((out / "resolved_config.json").read_text())["search"]
    assert resolved["in_place"] is True and resolved["head_yaws_deg"] == [0]
    events = [json.loads(line)["state"] for line in (out / "events.jsonl").read_text().splitlines()]
    assert "BODY_TURN" not in events
    refused = subprocess.run(command[:-2] + ["--face-only", "--output-dir", str(tmp_path / "x")],
                             cwd=P4, capture_output=True)
    assert refused.returncode != 0


def test_backend_runs_point_in_place_and_find_with_full_search():
    b = object.__new__(backends.RobotBackends)
    b.config = {"mode": "execute", "search": {"point_announce_delay_s": 0.05}}
    b.approach, b.search, calls = None, SimpleNamespace(ACTIVE=None), []

    def search(task, cancel, face_only, in_place=False):
        calls.append((task["action"], face_only, in_place))
        return {"status": "found"}
    b._search = search
    for action in ("point", "find_and_point"):
        result = b.run({"action": action, "query": "bình"}, threading.Event(), lambda value: None)
        assert result["answer"] == backends.FOUND_ANSWER
    assert calls == [("point", False, True), ("find_and_point", False, False)]


def test_service_admits_point_and_names_it():
    assert service._doing("point", "bình cứu hỏa") == "chỉ bình cứu hỏa"
    pointing = {"action": "point", "query": "bình", "progress": {"phase": "pointing"}}
    assert service.busy_answer(pointing, "point", "bình") == "Mình đang chỉ bình đây nè!"


def test_voice_routes_point_at_object_to_the_point_action(monkeypatch):
    seen = []

    def call(path, payload):
        seen.append((path, payload.get("action")))
        if path == "/tasks":
            return {"status": "accepted", "task_id": "t1"}
        return {"active": False, "result": {"status": "found", "answer": "Nó ở đằng kia nè."}}
    monkeypatch.setattr(voice, "call", call)
    results = []

    async def result_callback(value):
        results.append(value)
    params = SimpleNamespace(arguments={"query": "bình"}, tool_call_id="c1", result_callback=result_callback)
    asyncio.run(voice.point(params))
    assert seen[0] == ("/tasks", "point")
    assert results[0]["answer"] == "Nó ở đằng kia nè."
    assert "point_at_object" in voice.GATED
