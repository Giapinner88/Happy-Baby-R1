"""What is said when something went wrong: a small problem and "say it again", never the hand controller, never a cause."""
import asyncio
import json
import re
from pathlib import Path
import sys
import threading
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / "assistant/runtime", ROOT / "assistant/app"):
    sys.path.insert(0, str(folder))
from hb_voice import sayings  # noqa: E402
from r1_assistant import backends, voice  # noqa: E402
from experiments.r1_object_grounding.p5_voice_search import server  # noqa: E402

BLAME = ("tay cầm", "quyền", "START", "R2", "điều khiển", "log", "kết quả thử nghiệm")


def test_the_lines_blame_nobody_and_never_repeat():
    assert len(set(sayings.TROUBLE)) >= 5 and not [line for line in sayings.TROUBLE if any(word in line for word in BLAME)]
    said = [sayings.pick(sayings.TROUBLE) for _ in range(300)]
    assert set(said) == set(sayings.TROUBLE) and all(a != b for a, b in zip(said, said[1:]))
    assert sayings.again(said[-1]) != said[-1]


@pytest.fixture
def search(monkeypatch, tmp_path):
    def run(reason, status="failed", cancelled=False, action=None):
        class Search:
            def __init__(self, command, **_):
                self.out = Path(command[command.index("--output-dir") + 1])

            def communicate(self, timeout):
                self.out.mkdir(parents=True)
                (self.out / "result.json").write_text(json.dumps({"status": status, "reason": reason, "action": action}))
                return "", None
        monkeypatch.setenv("OPENAI_API_KEY", "dummy")
        monkeypatch.setattr(server.subprocess, "Popen", Search)
        robot = backends.RobotBackends.__new__(backends.RobotBackends)
        robot.config = {"search": {"adapter_argv": "/a", "bbox_config": "/b", "vision_config": "/v", "head_only": True, "body_turns": 0, "body_step_deg": 30},
                        "camera_lock": str(tmp_path / "lock"), "hb_root": "/h", "runs_dir": str(tmp_path), "search_python": "python"}
        cancel = threading.Event()
        real = server.run_search

        def run_search(*args, **options):
            result = real(*args, **options)
            if cancelled:
                cancel.set()
            return result
        monkeypatch.setattr(server, "run_search", run_search)
        return robot._search({"query": "ghế"}, cancel, face_only=False)
    return run


@pytest.mark.parametrize("reason", ["RuntimeError: head target not tracking", "RuntimeError: waist yaw stale state", "RuntimeError: verifier timeout",
                                    "RuntimeError: the operator moved the stick", "RuntimeError: object search requires armed R2+A or R2+X locomotion"])
def test_a_failed_search_asks_for_the_order_again_and_keeps_the_cause_apart(search, reason):
    result = search(reason)
    assert result["status"] == "failed" and result["answer"] in sayings.TROUBLE and result["reason"] == reason
    assert set(voice.spoken(result)) == {"status", "answer"}


def test_an_arm_that_was_held_in_a_search_is_named(search):
    """The hand was under the table top; the robot took it back and said only that it could not point (simulation, 2026-12-28)."""
    result = search(None, "found", action={"status": "arm_stuck"})
    narration = backends.Narration(None, None, "/nowhere")
    narration.stage = "pointing"
    assert result["status"] == "failed" and narration.correction(None, result)["correction"] in sayings.ARM_STUCK
    assert search(None, "found", action={"status": "refused"})["action"] is None


def test_a_cancel_claims_no_problem(search):
    assert search("RuntimeError: head target not tracking", cancelled=True)["answer"] == "Mình dừng rồi."


def test_what_the_person_must_know_stays(search):
    assert "trạng thái cơ thể" in search("RuntimeError: no fresh LowState")["answer"]
    assert search("stop failed: timed out")["answer"] == sayings.NOT_STOPPED
    assert search(None, "not_found_in_observed_views")["answer"] == "Mình chưa thấy nó quanh đây."


def test_only_another_table_was_seen(search, monkeypatch):
    real = json.dumps
    monkeypatch.setattr(json, "dumps", lambda value, **k: real({**value, "similar": True} if value.get("status") == "not_found_in_observed_views" else value, **k))
    result = search(None, "not_found_in_observed_views")
    assert result["answer"] == server.SIMILAR and "bàn khác" in result["answer"] and result["similar"] is True
    robot = backends.RobotBackends.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute"}
    robot.look_ahead, robot._remember = lambda: None, lambda *_: None
    robot._find_and_point = lambda *_: dict(result)
    assert robot.run({"action": "find_and_point", "query": "bàn ăn", "request_id": "r"}, threading.Event(), None)["answer"] == server.SIMILAR


def test_the_model_never_gets_the_cause(monkeypatch):
    task = {"status": "failed", "task_id": "t", "action": "approach", "query": "ghế", "active": False, "mode": "execute", "progress": {"x": 1},
            "result": {"status": "failed", "owner_revoked": True, "reason": "owner ACK rejected: status=11 lease=taken", "answer": sayings.TROUBLE[0]}}
    monkeypatch.setattr(voice, "call", lambda *_: json.loads(json.dumps(task)))
    got = []

    async def back(value, **_):
        got.append(value)
    sayings.pick(sayings.TROUBLE)
    asyncio.run(voice.status(types.SimpleNamespace(result_callback=back)))
    assert got[0]["answer"] in sayings.TROUBLE and (got[0]["status"], got[0]["query"]) == ("failed", "ghế")
    assert not {"reason", "result", "owner_revoked", "progress"} & set(got[0]) and "ACK" not in json.dumps(got)
    assert voice.spoken({"status": "teleop_unknown", "answer": sayings.TROUBLE[1]})["status"] == "not_ready"
    assert "teleop_unknown" not in voice.INSTRUCTIONS


def test_no_answer_sounds_like_a_program():
    folder = ROOT / "assistant/runtime/r1_assistant"
    for file in ("service.py", "backends.py", "voice.py", "way_lines.py"):
        text = (folder / file).read_text(encoding="utf-8")
        for answer in re.findall(r'(?:"answer": |answer=)"([^"]*)"', text):
            assert not re.search(r"tác vụ|xác nhận|trạng thái|hệ thống|đang chờ|;", answer, re.I) or "Nói với người dùng" in answer, (file, answer)


def test_no_answer_names_the_hand_controller():
    """The user's rule. The only places left are a comment and the instruction that forbids the word."""
    objects = "assistant/app/experiments/r1_object_grounding"
    for folder in ("assistant/runtime/r1_assistant", "voice/hb_voice", f"{objects}/p5_voice_search", f"{objects}/p6_robot_local"):
        for file in (ROOT / folder).glob("*.py"):
            for line in file.read_text(encoding="utf-8").splitlines():
                assert "tay cầm" not in line or line.lstrip().startswith("#") or "không nhắc tay cầm" in line, (file.name, line)
