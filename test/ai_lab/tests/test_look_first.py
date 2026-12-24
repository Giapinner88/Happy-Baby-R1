"""On 2026-12-24 "trong phòng có mấy cái ghế" was answered with "Có 3 cái ghế nha" and no picture. What only a picture answers is looked at first."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with  # noqa: E402
from test_turn_taking import ACT, run  # noqa: E402

COUNT = "trong phòng có mấy cái ghế"


def obeys(server):
    """Like the real one: with a tool_choice there is only that call, without one it guesses."""
    create = server.on_response_create

    def on_response_create(event, event_id):
        choice = (event.get("response") or {}).get("tool_choice")
        server.script[COUNT] = [{"call": choice["name"]}] if isinstance(choice, dict) else [{"say": "Có ba cái ghế nha."}]
        create(event, event_id)
    server.on_response_create = on_response_create


@pytest.mark.parametrize("before", [None, "vẫy tay đi", "tìm giúp mình cái ghế"])
def test_a_count_is_never_said_without_a_picture(before, tmp_path):
    """Also shortly after a gesture, when the server is asked before anybody knows the words."""
    async def story(rig):
        obeys(rig.server)
        rig.server.script["vẫy tay đi"], rig.server.script["tìm giúp mình cái ghế"] = [{"call": "perform_gesture"}], [{"call": "find_and_point"}]
        if before:
            await rig.say(before)
            await rig.quiet(ACT)
            await rig.robot_done()
        before_it = len(rig.said)
        await rig.say(COUNT)
        await rig.quiet(ACT)
        await rig.until(lambda: len(rig.said) > before_it)
        assert rig.ran[-1] == "inspect_camera" and rig.ran.count("inspect_camera") == 1
        assert not any("ba cái ghế" in said for said in rig.said) and rig.said[-1] == "xong việc"
        assert ("assistant", "Có ba cái ghế nha.") not in rig.server.conversation
    run(rig_with(tmp_path), story)


@pytest.mark.parametrize("words", ["mấy giờ rồi nhỉ bạn", "bạn thích ăn gì"])
def test_talk_needs_no_picture(words, tmp_path):
    async def story(rig):
        rig.server.script["vẫy tay đi"] = [{"call": "perform_gesture"}]
        await rig.say("vẫy tay đi")
        await rig.quiet(ACT)
        await rig.robot_done()
        await rig.say(words)
        await rig.quiet(ACT)
        await rig.until(lambda: len(rig.said) > 1)
        assert "inspect_camera" not in rig.ran and rig.said[-1] == f"trả lời: {words}"
    run(rig_with(tmp_path), story)
