"""A gesture that the words name, a greeting and kind words: by rule, without waiting for the Realtime model."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with  # noqa: E402
from test_turn_taking import ACT, run  # noqa: E402
from hb_voice import local_talk, sayings, social_gesture  # noqa: E402

STARTED = {"perform_gesture": {"ok": True, "status": "accepted"}}


@pytest.mark.parametrize("text, gesture, alone", [
    ("Xin chào robot.", "wave", True), ("Ồ, xin chào robot.", "wave", True), ("Ồ, chào robot nhé.", "wave", True),
    ("Ờ, chào robot nha", "wave", True), ("Ừm, xin chào bạn", "wave", True), ("rất vui dc gặp bạn", "wave", True), ("Hân hạnh được làm quen với bạn", "wave", True),
    ("gặp bạn mình vui quá", "wave", True), ("lâu rồi không gặp bạn", "wave", True), ("Chào bạn, hôm nay bạn khỏe không?", "wave", False),
    ("Tôi rất quý bạn.", "heart", True), ("con thương robot nhất trên đời", "heart", True), ("robot dễ thương quá", "heart", True),
    ("Cảm ơn bạn, yêu bạn nhiều", "heart", True), ("Bắt tay với tôi.", "handshake", True), ("vẫy tay đi", "wave", True)])
def test_the_meaning_counts_and_not_the_exact_words(text, gesture, alone):
    found = local_talk.LocalTalk().quick_gesture(text)
    assert found[0] == gesture and bool(found[1]) == alone


@pytest.mark.parametrize("text", [
    "Mẹ yêu em lắm", "bạn có yêu tôi không", "Mình không yêu bạn nữa", "tôi ghét bạn", "xin chào tiếng Anh là gì", "mẹ bảo chào bạn đi",
    "bạn vừa vẫy tay à", "đừng vẫy tay", "tôi thích bạn mặc áo đen kia", "alo alo nghe rõ không", "Chào bạn, đi tới cái ghế đi",
    "chào bạn, tôi bị ngã đau quá", "dừng lại", "bạn giỏi toán không", ""])
def test_what_is_no_reason_for_a_gesture(text):
    assert local_talk.LocalTalk().quick_gesture(text) is None


@pytest.mark.parametrize("text", [
    "Bạn không đẹp", "bạn chẳng dễ thương gì cả", "bạn chưa giỏi lắm", "robot không thông minh lắm", "bạn đâu có đẹp", "bạn kém thông minh quá",
    "bạn có đẹp đâu", "bạn hết dễ thương rồi", "Em bé dễ thương quá", "bạn gái mình dễ thương lắm", "robot ơi em bé dễ thương quá",
    "bạn của mình giỏi lắm", "bạn ấy dễ thương quá", "cô bạn dễ thương quá", "các bạn giỏi quá", "chị em dễ thương quá", "dễ thương quá em bé ơi",
    "con mình giỏi quá", "robot kia đẹp quá", "bạn trai em đẹp quá", "cháu dễ thương quá", "bạn thấy em bé dễ thương không", "cái áo bạn đẹp quá"])
def test_praise_that_is_negated_or_for_somebody_else(text):
    assert social_gesture.read(text) is None


@pytest.mark.parametrize("text", [
    "Bạn đẹp quá", "bạn dễ thương ghê", "bạn rất thông minh", "bạn hôm nay đẹp quá", "em dễ thương quá", "chú robot này dễ thương quá", "robot của mình giỏi quá",
    "giỏi quá bạn ơi", "dễ thương quá", "mình thấy bạn dễ thương lắm", "cảm ơn bạn, bạn giỏi quá", "robot ơi bạn dễ thương quá", "bạn nói chuyện dễ thương quá",
    "Em robot xinh gái quá", "bạn đẹp trai ghê", "tuyệt quá, bạn giỏi thật", "bạn tuyệt vời"])
def test_praise_for_the_robot_still_gets_a_heart(text):
    assert social_gesture.read(text) == ("heart", True)


def test_a_social_gesture_is_not_wanted_while_something_runs():
    talk = local_talk.LocalTalk()
    assert talk.quick_gesture("xin chào robot", social=False) is None and talk.quick_gesture("vẫy tay đi", social=False)


@pytest.mark.parametrize("words, gesture", [("bắt tay với tôi", "handshake"), ("xin chào robot", "wave"), ("mình quý bạn lắm", "heart")])
def test_it_runs_once_and_no_model_is_asked(words, gesture, tmp_path):
    async def story(rig):
        rig.server.script[words] = [{"call": "perform_gesture"}]
        await rig.say(words)
        await rig.quiet(ACT)
        await rig.until(lambda: rig.said)
        assert rig.ran == ["perform_gesture"] and rig.said[0] in (sayings.GREETING["hello"] if gesture == "wave" else sayings.WITH_GESTURE[gesture]) and len(rig.said) == 1
        assert rig.server.asked == [] and rig.server.errors == []
        assert rig.server.conversation == [("user", words), ("assistant", rig.said[0])]
    run(rig_with(tmp_path, answers=STARTED), story)


def test_right_after_a_gesture_the_answer_of_the_model_is_taken_back(tmp_path):
    """There the server is asked at once, in case it is a stop order: 24 Dec 2026, 20:12:54."""
    async def story(rig):
        rig.server.script["bắt tay với tôi"] = [{"call": "perform_gesture"}]
        for count in (1, 2):
            await rig.say("bắt tay với tôi")
            await rig.quiet(ACT)
            await rig.until(lambda: len(rig.said) == count)
            await rig.robot_done()
        assert rig.ran == ["perform_gesture"] * 2 and rig.server.errors == []
        assert all(said in sayings.WITH_GESTURE["handshake"] for said in rig.said)
    run(rig_with(tmp_path, answers=STARTED), story)


def test_it_waits_until_the_person_has_finished(tmp_path):
    async def story(rig):
        await rig.say("bắt tay với tôi")
        await rig.quiet(0.3)
        assert rig.ran == []
        await rig.say("à thôi đừng")
        await rig.quiet(ACT)
        await rig.settle(0.05)
        assert "perform_gesture" not in rig.ran
    run(rig_with(tmp_path, answers=STARTED), story)


def test_a_stop_order_after_it_still_stops(tmp_path):
    async def story(rig):
        await rig.say("vẫy tay đi")
        await rig.quiet(ACT)
        await rig.robot_done()
        await rig.say("dừng lại")
        await rig.quiet(ACT)
        await rig.until(lambda: "cancel_task" in rig.ran)
    rig = rig_with(tmp_path, answers={**STARTED, "cancel_task": {"status": "cancelled"}})
    async def scripted(rig):
        rig.server.script["dừng lại"] = [{"call": "cancel_task"}]
        await story(rig)
    run(rig, scripted)


@pytest.mark.parametrize("words, answer, said", [
    ("vẫy tay đi", {"ok": False, "status": "busy", "answer": "Mình đang dở tay xíu nha."}, ("Mình đang dở tay xíu nha.",)),
    ("vẫy tay đi", {"ok": False, "status": "disabled"}, ("Mình chưa làm động tác đó được, bạn đợi mình xíu rồi thử lại nha.",)),
    ("xin chào robot", {"ok": False, "status": "busy", "answer": "Mình đang dở tay xíu nha."}, sayings.GREETING["hello"])])
def test_when_it_does_not_start_the_robot_does_not_claim_it(words, answer, said, tmp_path):
    async def story(rig):
        await rig.say(words)
        await rig.quiet(ACT)
        await rig.until(lambda: rig.said)
        assert len(rig.said) == 1 and rig.said[0] in said
    run(rig_with(tmp_path, answers={"perform_gesture": answer}), story)


def test_a_greeting_with_a_question_gets_the_answer_and_a_wave(tmp_path):
    class Talk(local_talk.LocalTalk):
        async def answer(self, text, over):
            await over.wait()
            return "Mình khỏe nha.", "chat"

    async def story(rig):
        await rig.say("chào bạn, hôm nay bạn khỏe không")
        await rig.quiet(ACT)
        await rig.until(lambda: rig.said and rig.ran)
        assert rig.said == ["Mình khỏe nha."] and rig.ran == ["perform_gesture"] and rig.server.asked == []
    run(rig_with(tmp_path, local=Talk(), answers=STARTED), story)
