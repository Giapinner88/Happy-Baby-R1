"""On 2026-12-24 at 16:01:38 the robot read an instruction for the model aloud. Also: who is in the room is looked at, however "không" is written."""
import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hb_voice import camera_consent, inner_text, turn_wire  # noqa: E402
from hb_voice.camera_consent import CameraConsent, requests_look, requests_task  # noqa: E402
from test_local_talk import rig_with  # noqa: E402
from test_turn_taking import ACT, run  # noqa: E402

LEAK = ("Chưa chắc người dùng muốn vậy. Nếu câu vừa rồi trả lời được mà không cần nhìn thì trả lời luôn. Nếu cần nhìn, nói đúng câu trong answer rồi chờ. "
        "Không gọi lại công cụ trong lượt này. Chưa có ảnh nào được chụp nên không nói như thể đã nhìn.")


@pytest.fixture(autouse=True)
def clean():
    inner_text._told.clear()


def spoken(*sentences):
    async def go():
        reader = inner_text.InnerTextFilter()
        return [out for text in sentences if (out := await reader.filter(text))]
    return asyncio.run(go())


def test_it_has_every_method_of_a_pipecat_filter():
    from pipecat.utils.text.base_text_filter import BaseTextFilter
    wanted = {name for name in vars(BaseTextFilter) if not name.startswith("_")}
    assert "filter" in wanted and all(asyncio.iscoroutinefunction(getattr(inner_text.InnerTextFilter, name, None)) for name in wanted)


def refused(verdict):
    return inner_text.result(*camera_consent._RESULTS[verdict])


@pytest.mark.parametrize("said", ["có người trong phòngko", "có người trong phòng không", "có người trong phòng ko", "Có người trong phòng hông?", "có ai trong phòngkhông vậy",
    "trong phòng có gì", "trong phòng có những gì vậy", "đếm xem trong phòng có mấy người", "đếm giúp mình mấy cái ghế", "có mấy người ở đây", "ở đây có ai không", "có ai ở đây không",
    "ngoài cửa có người không", "có người nào ngoài cửa không nhỉ", "phòng này có gì", "đằng kia có gì vậy", "có em bé nào trong phòng không", "sau lưng bạn có ai không"])
def test_who_and_what_is_here_is_looked_at_without_a_question(said):
    consent = CameraConsent(local_turns=True)
    consent.observe(said, "a")
    assert asyncio.run(consent.authorize(tool="inspect_camera")) == camera_consent.GRANTED


@pytest.mark.parametrize("said", ["bạn có biết hát không", "bạn có khỏe không", "mình đau hông", "xoay hông", "có ai yêu bạn không", "bạn có mấy anh em", "trong truyện có ai", "tên bạn có nghĩa gì",
    "ngày mai có gì vui không", "thôi đừng đếm người nữa", "không cần đếm người trong phòng", "yoko là ai", "hôm nay có chuyện gì ở đây"])
def test_talk_is_not_a_look(said):
    assert not requests_look(said)


def test_a_glued_word_changes_no_other_order():
    assert requests_task("tìm cái ghế đi") and camera_consent._normalise("Yoko và Keiko") == "yoko và keiko" and camera_consent._normalise("Xoay hông đi") == "xoay hông đi"


def test_answer_holds_only_what_may_be_said():
    """Whoever says "answer" as it is, says a sentence for a person."""
    results = [refused(verdict) for verdict in camera_consent._RESULTS] + [turn_wire.NOT_WANTED, turn_wire.NOT_FINISHED]
    consent = CameraConsent(local_turns=True)
    for words, tool, arguments in (("hôm qua vui lắm", "find_and_point", {"query": "cái ghế"}), ("hôm nay mệt quá", "approach_object", {"query": ""}), ("đi tới", "walk_straight", {"direction": "forward"}),
                                   ("ờ", "turn_view", {"side": "left"}), ("hôm nay đẹp trời", "inspect_camera", {})):
        consent.open_turn()
        consent.observe(words, words)

        async def keep(value, **_):
            results.append(value)

        async def never(_):
            raise AssertionError(words)
        gate = consent._gated_move if tool in camera_consent.MOVE_TOOLS else consent._gated
        params = type("P", (), {"arguments": dict(arguments), "result_callback": staticmethod(keep), "function_name": tool})()
        asyncio.run(gate(never, tool=tool)(params))
    results.append(consent._short_failure({"status": "failed", "answer": ""}, "cái ghế"))
    assert len(results) >= 11
    for result in results:
        assert result["guidance"] and not re.search(r"người dùng|công cụ|answer|Nói đúng|Hỏi đúng|_", result.get("answer", "")), result
    assert refused(camera_consent.UNCLEAR)["answer"] == "Bạn muốn mình nhìn thử không?"


def test_a_model_that_reads_the_instruction_aloud_is_not_heard():
    inner_text.note(json.dumps(json.dumps(refused(camera_consent.UNCLEAR), ensure_ascii=False)))
    assert spoken(*re.findall(r"[^.]+\.", LEAK)) == ["Bạn muốn mình nhìn thử không?"]
    assert spoken(LEAK) == ["Bạn muốn mình nhìn thử không?"]
    assert spoken("Chưa chắc người dùng muốn vậy.", "Bạn muốn mình nhìn thử không?") == ["Bạn muốn mình nhìn thử không?"]
    assert spoken("Mình sẽ gọi inspect_camera nhé.") == ["Bạn muốn mình nhìn thử không?"]


def test_an_instruction_without_a_sentence_asks_to_repeat():
    inner_text.note(json.dumps(turn_wire.NOT_WANTED))
    assert spoken("Người dùng vừa bảo dừng hoặc thôi nên không làm.") == [inner_text.NOT_HEARD]


def test_ordinary_answers_pass():
    for result in [refused(verdict) for verdict in camera_consent._RESULTS] + [turn_wire.NOT_WANTED, turn_wire.NOT_FINISHED]:
        inner_text.note(json.dumps(result))
    said = ["Bạn muốn mình nhìn thử không?", inner_text.NOT_HEARD, "Ok, mình sẽ không làm nha.", "Ừ, mình thôi nha.", "Người dùng điện thoại nhiều quá thì mỏi mắt đó.",
            "Mình thấy hai người trong phòng.", "Nếu cần nhìn,", "Mình trả lời luôn nè."]
    assert spoken(*said) == said


@pytest.mark.parametrize("told", ["", "x", "[1]", None, "{}", '{"guidance": ""}'])
def test_any_output_is_read(told):
    inner_text.note(told)
    assert not inner_text._told


def leaking(rig, words, answer):
    """The model calls no tool and answers `answer`; when only one tool is allowed it calls that."""
    create = rig.server.on_response_create

    def on_response_create(event, event_id):
        choice = (event.get("response") or {}).get("tool_choice")
        rig.server.script[words] = [{"call": choice["name"]}] if isinstance(choice, dict) else [{"say": answer}]
        create(event, event_id)
    rig.server.on_response_create = on_response_create


@pytest.mark.parametrize("words,before", [("đếm xem trong phòng có mấy người", None), ("cho mình biết phòng đông hay vắng", "vẫy tay đi")])
def test_no_picture_is_no_answer(words, before, tmp_path):
    """16:02:07: "Mình không thể đếm người trong phòng vì không có hình ảnh." """
    async def story(rig):
        leaking(rig, words, "Mình không thể đếm người trong phòng vì không có hình ảnh.")
        if before:   # then the model is asked and not KB002
            rig.server.script[before] = [{"call": "perform_gesture"}]
            await rig.say(before)
            await rig.quiet(ACT)
            await rig.robot_done()
            rig.turns.wire.consent = rig.consent
        done, outputs, admit = len(rig.said), [], rig.turns.wire.admit
        rig.turns.wire.admit = lambda event: (outputs.append(str(event)), admit(event))[1]
        await rig.say(words)
        await rig.quiet(ACT)
        await rig.until(lambda: len(rig.said) > done)
        if before:   # these words do not ask for a look, so it asks first
            assert "inspect_camera" not in rig.ran and any("Bạn muốn mình nhìn thử không?" in said for said in outputs)
        else:
            assert rig.ran == ["inspect_camera"]
        assert not any("hình ảnh" in said for said in rig.said)
    run(rig_with(tmp_path), story)


@pytest.mark.parametrize("answer,blind", [("Mình không có hình ảnh nên không đếm được.", True), ("Mình chưa nhìn thấy được căn phòng.", True), ("Mình không thể nhìn thấy bạn.", True),
    ("Mình chưa thấy cái ghế.", False), ("Chuyện đó không có ảnh hưởng gì.", False), ("Mình không có hình xăm.", False), ("Mình không thể xem phim.", False)])
def test_which_answers_are_blind(answer, blind):
    assert bool(turn_wire.BLIND.search(answer)) == blind
