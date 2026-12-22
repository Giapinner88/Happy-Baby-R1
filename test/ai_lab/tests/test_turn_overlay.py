"""Local turns through the real assistant overlay (r1_assistant.voice) and its own consent gate."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "assistant" / "runtime"))
from test_turn_taking import ACT, ALL, rig_for, run  # noqa: E402

from hb_voice import gesture_tools, latency, vision_tools  # noqa: E402
from r1_assistant import voice as overlay  # noqa: E402


@pytest.fixture
def world(monkeypatch):
    """The overlay as installed on the robot; its HTTP service is replaced by a list of what was asked of it."""
    controller, calls = vision_tools.VisionToolController, []
    monkeypatch.setattr(controller, "tools", controller.tools)
    monkeypatch.setattr(controller, "_capture_serialized", controller._capture_serialized)
    monkeypatch.setattr(controller, "_r1_assistant_installed", False, raising=False)
    monkeypatch.setattr(gesture_tools.GestureToolController, "_send_owner_request",
                        gesture_tools.GestureToolController._send_owner_request)
    monkeypatch.setattr(vision_tools, "VISION_TOOL_INSTRUCTIONS", vision_tools.VISION_TOOL_INSTRUCTIONS)
    monkeypatch.setattr(latency.TurnLatencyTracker, "set_transcript", latency.TurnLatencyTracker.set_transcript)
    monkeypatch.setattr(overlay, "CONSENT", {"text": "", "t": 0.0, "used": True})
    monkeypatch.setattr(overlay, "CONSENT_WAIT_S", 0.3)
    monkeypatch.setattr(overlay, "install_tts_fallback", lambda: None)

    def call(path, payload):
        calls.append((path, payload.get("action")))
        if path == "/tasks":
            return {"status": "accepted", "task_id": "t1"}
        return {"task_id": "t1", "active": False, "result": {"status": "completed", "answer": "xong việc"}}
    monkeypatch.setattr(overlay, "call", call)
    overlay.install()
    tools = [tool for tool in controller(network_interface="lo", camera_timeout_s=1).tools
             if tool.name in ("find_and_point", "approach_object", "cancel_task")]
    assert len(tools) == 3

    def make(name, tmp_path, **kwargs):
        rig = rig_for(name, tmp_path, tools=tools, tracker=latency.TurnLatencyTracker(), **kwargs)
        rig.started = lambda: [action for path, action in calls if path == "/tasks"]
        return rig
    return make


@pytest.mark.parametrize("name", ALL)
def test_a_request_answered_by_a_tool_call_alone_starts_once(world, name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        await rig.robot_done()
        assert rig.started() == ["approach"] and rig.said == ["xong việc"]
        assert rig.transcripts == ["đi tới cái ly"] and overlay.CONSENT["used"]  # written late: no second permission
    run(world(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_one_transcript_unlocks_one_action(world, name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi đây"}, {"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.robot_done()
        await rig.quiet(ACT)
        await rig.settle(0.1)
        assert rig.started() == ["approach"] and rig.transcripts == ["đi tới cái ly"]
        assert overlay.CONSENT["used"]
    run(world(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("pause", [0.4, 1.0])
def test_a_request_that_is_taken_back_unlocks_nothing(world, name, pause, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        rig.server.script["đi tới cái ly à thôi đừng"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(pause)
        if pause == 0.4 and name == "s3":
            assert rig.server.asked and overlay.CONSENT["text"] == ""  # prepared, but nobody may know
        await rig.say("à thôi đừng")
        await rig.quiet(2.5)
        assert rig.started() == []
    run(world(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_push_to_talk(world, name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.set_gate(coordinator_mic=True, ptt=True)
        await rig.say("đi tới cái ly")
        await rig.set_gate(coordinator_mic=False, ptt=False)
        await rig.until(lambda: rig.said)
        assert rig.started() == ["approach"]
    run(world(name, tmp_path), story, hands_free=False)
