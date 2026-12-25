"""Local turns through the real assistant overlay (r1_assistant.voice) and its own consent gate."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "assistant" / "runtime"))
from test_turn_taking import ACT, ALL, rig_for, run  # noqa: E402

from hb_voice import gesture_tools, latency, sayings, vision_tools  # noqa: E402
from r1_assistant import voice as overlay  # noqa: E402


def confirmations(rig):
    """Takes the robot's own confirmation out of what was said and returns it: the server is not told of it, see TurnWire.aside."""
    own = [text for text in rig.said if text in sayings.TAKEN["approach"]]
    rig.said[:] = [text for text in rig.said if text not in own]
    return own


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
        await rig.until(lambda: "xong việc" in rig.said)
        assert len(confirmations(rig)) == 1 and rig.started() == ["approach"] and rig.said == ["xong việc"]
        assert rig.transcripts == ["đi tới cái ly"] and overlay.CONSENT["used"]  # written late: no second permission
    run(world(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_one_transcript_unlocks_one_action(world, name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.quiet(ACT)
        await rig.settle(0.1)
        assert len(confirmations(rig)) == 1 and rig.started() == ["approach"] and rig.transcripts == ["đi tới cái ly"]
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


@pytest.mark.parametrize("taken_back", [False, True])
def test_the_order_is_confirmed_before_the_call(world, taken_back, tmp_path, monkeypatch):
    """The sentence sounds while the call still waits for the person's silence, and it does not make the call wait longer."""
    from r1_assistant import service
    from test_turn_interrupt import robot_talks, talking
    from hb_voice.camera_consent import clear_order

    class Local:
        wiped, named = False, None
        order = staticmethod(clear_order)
        ready = undo = note = heard = lambda *_: None

        async def answer(self, text, over):
            return None, "action" if clear_order(text) else "talk"
    monkeypatch.setattr(service, "teleop_start_state", lambda: "off")

    async def story(rig):
        await talking(rig, sound_s=3.0)
        rig.turns.wire.local, rig.turns.wire.order_line = Local(), overlay.confirm_order
        rig.turns.wire.may_confirm = lambda: rig.talk.available and not rig.turns.doubtful
        for said in ("đi tới cái ly", "à thôi đừng"):
            rig.server.script[said] = [{"call": "approach_object"}] if "ly" in said else [{"say": "ừ"}]
        await rig.say("đi tới cái ly")
        spoken = rig.now
        await robot_talks(rig)
        assert rig.started() == [] and rig.now - spoken < 1.2
        if taken_back:
            await rig.say("à thôi đừng", 1.0)
            await rig.quiet(2.5)
            assert rig.started() == []
            rig.unclean = True
            return
        while not rig.started() and rig.now - spoken < 4:
            await rig.quiet(0.05)
        assert 1.4 < rig.now - spoken < 2.0  # action_silence_s, although the robot spoke
        await rig.until(lambda: "xong việc" in rig.tts.got)
        assert len([text for text in rig.tts.got if text in sayings.TAKEN["approach"]]) == 1
        rig.unclean = True
    run(world("s3", tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_push_to_talk(world, name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.set_gate(coordinator_mic=True, ptt=True)
        await rig.say("đi tới cái ly")
        await rig.set_gate(coordinator_mic=False, ptt=False)
        await rig.until(lambda: "xong việc" in rig.said)
        assert len(confirmations(rig)) == 1 and rig.started() == ["approach"]
    run(world(name, tmp_path), story, hands_free=False)


@pytest.mark.parametrize("free", [True, False])
def test_the_robots_own_look_asks_for_the_camera_like_every_other(world, free, monkeypatch, tmp_path):
    """A search that runs keeps the camera: then there is no picture for counting fingers either."""
    import asyncio
    from types import SimpleNamespace
    asked = []

    def call(path, payload):
        asked.append(path)
        return {"ok": free, "status": "reserved" if free else "busy", "task_id": "t1"}
    monkeypatch.setattr(overlay, "call", call)
    monkeypatch.setenv("R1_ASSISTANT_CAMERA_LOCK", str(tmp_path / "camera.lock"))
    controller = vision_tools.VisionToolController(network_interface="lo", camera_worker=SimpleNamespace(restart_if_failed=lambda: None))
    monkeypatch.setattr(controller, "_capture_authorized", lambda *_, **__: SimpleNamespace(jpeg=b"\xff\xd8", sha256="0" * 64))
    if free:
        assert asyncio.run(controller.picture()).jpeg == b"\xff\xd8" and asked == ["/camera/acquire", "/camera/release"]
    else:
        with pytest.raises(RuntimeError, match="busy"):
            asyncio.run(controller.picture())
        assert asked == ["/camera/acquire"]
