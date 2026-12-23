"""Hands-free turns decided on the robot (HB_TURN_STRUCTURE s1 to s3), against a strict fake server."""
import asyncio
import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from turn_rig import CHUNK_S, Judge, Rig  # noqa: E402
from hb_voice import turn_wire  # noqa: E402
from hb_voice.turn_taking import (  # noqa: E402
    STRUCTURES, VAD_FAILURES, SpeechDetector, TurnTaker, experiment_from_env,
)

ALL, MERGING = ["s1", "s2", "s3"], ["s2", "s3"]
LONG = 1.3  # silence that ends any turn, but is too short for a tool to run
ACT = 1.8   # enough for a tool


class Loudness(SpeechDetector):
    """The product's own fallback, so that no VAD model is needed."""

    def __init__(self):
        super().__init__(500)
        self.failures = VAD_FAILURES

    def load(self):
        pass


def rig_for(name, tmp_path, *, judge=None, detector=None, answers=None, tools=None, tracker=None, **rules):
    def turns(rig):
        return TurnTaker(replace(STRUCTURES[name], **rules), rig.llm, min_speech_peak=500, judge=judge or Judge(),
                         detector=detector or Loudness(), on_merge=rig.user.reset)
    return Rig(turns, tmp_path, answers, tools, tracker)


def users(rig):
    return [text for role, text in rig.server.conversation if role == "user"]


def check(rig):
    """Holds after every test: the connection lives, and the server keeps no answer that nobody heard."""
    assert rig.errors == [] and not rig.llm._disconnecting
    assert set(rig.server.errors) <= {"response_cancel_not_active", "conversation_already_has_active_response",
                                      "rate_limit_exceeded"}
    if not rig.unclean:  # the story ended in the middle of a turn
        assert [text for role, text in rig.server.conversation if role == "assistant"] == rig.said


def run(rig, story, **kwargs):
    async def go():
        async with rig.run(**kwargs):
            await story(rig)
            await rig.settle(0.05)
            check(rig)
    asyncio.run(asyncio.wait_for(go(), 60))


# ---------------------------------------------------------------- the end of a turn
@pytest.mark.parametrize("name", ALL)
def test_one_commit_and_one_answer(name, tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.server.conversation == [("user", "chào bạn"), ("assistant", "trả lời: chào bạn")]
        assert rig.said == ["trả lời: chào bạn"] and rig.transcripts == ["chào bạn"]
        await rig.say("mấy giờ rồi")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert users(rig) == ["chào bạn", "mấy giờ rồi"] and len(rig.said) == 2 and rig.opened == 2
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_pause_inside_a_sentence(name, tmp_path):
    """The model says "not finished": 0.9 s of silence does not end the sentence."""
    async def story(rig):
        await rig.say("hôm nay")
        await rig.quiet(0.9)
        assert rig.said == [] and rig.tts.got == [] and rig.transcripts == []
        await rig.say("trời đẹp không")
        await rig.quiet(1.6)
        await rig.robot_done()
        whole = "hôm nay trời đẹp không"
        assert rig.server.conversation == [("user", whole), ("assistant", f"trả lời: {whole}")]
        assert rig.said == rig.tts.got == [f"trả lời: {whole}"] and rig.opened == 1
        assert rig.transcripts == [whole]
    run(rig_for(name, tmp_path, judge=Judge(0.1)), story)


def test_the_answer_is_prepared_early_and_spoken_at_the_end(tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(0.35)
        assert rig.server.asked == ["chào bạn"] and rig.tts.got == []
        await rig.quiet(0.35)
        assert rig.tts.got == ["trả lời: chào bạn"] and rig.server.sent_kinds().count("response.create") == 1
    run(rig_for("s3", tmp_path), story)


def test_every_pause_prepares_until_the_limit(tmp_path):
    async def story(rig):
        for number in range(5):
            await rig.say(f"đoạn{number}", 0.3)
            await rig.quiet(0.4)
        assert len(rig.server.asked) == 3
        await rig.quiet(1.2)
        await rig.robot_done()
        whole = "đoạn0 đoạn1 đoạn2 đoạn3 đoạn4"
        assert rig.server.conversation == [("user", whole), ("assistant", f"trả lời: {whole}")]
    run(rig_for("s3", tmp_path, judge=Judge(0.1), max_prepared_per_turn=3), story)


# ---------------------------------------------------------------- "I keep asking right after the robot closed the turn"
@pytest.mark.parametrize("name", ALL)
def test_speech_after_the_end_before_the_robot_talks(name, tmp_path):
    async def story(rig):
        rig.tts.free.clear()
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        assert rig.tts.got == ["trả lời: đi tới cái ly"]
        await rig.say("màu đỏ nhé")
        rig.tts.free.set()
        await rig.quiet(LONG)
        await rig.robot_done()
        assert len(rig.said) == 1
        whole = "đi tới cái ly màu đỏ nhé"
        assert users(rig) == ([whole] if name != "s1" else ["đi tới cái ly", "màu đỏ nhé"])
        if name != "s1":
            assert rig.said == [f"trả lời: {whole}"] and rig.transcripts[-1] == whole
            assert [m["content"] for m in rig.context.get_messages() if m["role"] == "user"] == [whole]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_a_word_that_begins_as_the_robot_starts_to_talk(name, tmp_path):
    """The sound is ready when only one or two windows of the word were heard: the robot waits and gives way."""
    async def story(rig):
        rig.tts.free.clear()
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        word = asyncio.create_task(rig.say("màu đỏ nhé"))
        await rig.until(lambda: rig.turns._run)
        rig.tts.free.set()
        await word
        await rig.quiet(LONG)
        await rig.robot_done()
        assert len(rig.said) == 1
        assert " ".join(users(rig)) == "đi tới cái ly màu đỏ nhé"
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_a_click_as_the_robot_starts_to_talk(name, tmp_path):
    async def story(rig):
        rig.tts.free.clear()
        await rig.say("chào bạn")
        await rig.quiet(0.8)
        await rig.click()
        rig.tts.free.set()
        await rig.quiet(0.3)
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"] and users(rig) == ["chào bạn"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_sound_that_got_out_does_not_lose_the_sentence(name, tmp_path):
    """The microphone closes for a moment in the middle of speech: answered, but no tool runs on it."""
    async def story(rig):
        rig.server.script["đi tới cái ly à thôi"] = [{"call": "get_status"}]
        await rig.say("đi tới cái ly")
        await rig.set_gate(voice_speaking=True)
        await rig.say("mất tiếng", 0.3)
        await rig.set_gate(voice_speaking=False)
        await rig.say("à thôi")
        await rig.quiet(2.5)
        assert users(rig) == ["đi tới cái ly à thôi"] and rig.ran == []
        assert len(rig.said) == 1
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_a_new_question_just_after_the_echo_tail(name, tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.say("thế còn mai")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.server.conversation == [
            ("user", "chào bạn"), ("assistant", "trả lời: chào bạn"),
            ("user", "thế còn mai"), ("assistant", "trả lời: thế còn mai")]
    run(rig_for(name, tmp_path), story)


# ---------------------------------------------------------------- safety: nothing starts from an unfinished sentence
@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("tool,first,rest", [
    ("approach_object", "đi tới cái ly", "à thôi đừng"),
    ("find_and_point", "chỉ cái ly", "à thôi đừng"),
    ("inspect_camera", "nhìn xem đây là gì", "à thôi đừng nhìn"),
    ("perform_gesture", "vẫy tay chào đi", "à thôi đừng"),
])
@pytest.mark.parametrize("pause", [0.5, 1.0, 1.3])
def test_no_action_when_the_person_takes_it_back(name, tool, first, rest, pause, tmp_path):
    async def story(rig):
        rig.server.script[first] = [{"call": tool}]
        await rig.say(first)
        await rig.quiet(pause)
        assert rig.ran == []
        await rig.say(rest)
        await rig.quiet(2.5)
        assert rig.ran == [] and len(rig.said) == 1
        assert not any(role in ("call", "function_call_output") for role, _ in rig.server.conversation)
        assert " ".join(users(rig)) == f"{first} {rest}"
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("tool,order", [
    ("approach_object", "đi tới cái ly"), ("inspect_camera", "nhìn xem đây là gì"), ("perform_gesture", "vẫy tay đi")])
def test_a_finished_order_runs_once(name, tool, order, tmp_path):
    async def story(rig):
        rig.server.script[order] = [{"call": tool}]
        await rig.say(order)
        await rig.quiet(1.3)
        assert rig.ran == []
        await rig.quiet(0.5)
        await rig.robot_done()
        assert rig.ran == [tool] and rig.said == ["xong việc"]
        assert [role for role, _ in rig.server.conversation] == ["user", "call", "function_call_output", "assistant"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", MERGING)
def test_consent_is_judged_on_the_whole_utterance(name, tmp_path):
    """The model still calls the camera after the merge: the refusal in the second half counts."""
    async def story(rig):
        rig.server.script["nhìn xem đây là gì"] = [{"call": "inspect_camera"}]
        rig.server.script["nhìn xem đây là gì à thôi đừng nhìn"] = [{"call": "inspect_camera"}]
        await rig.say("nhìn xem đây là gì")
        await rig.quiet(1.0)
        await rig.say("à thôi đừng nhìn")
        await rig.quiet(2.5)
        assert rig.ran == [] and rig.said == ["xong việc"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", MERGING)
def test_a_yes_that_goes_on_still_answers_the_offer(name, tmp_path):
    async def story(rig):
        rig.server.script["đố bạn"] = [{"say": "Bạn muốn mình nhìn thử không?"}]
        rig.server.script["ừ được đó"] = [{"call": "inspect_camera"}]
        await rig.say("đố bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        rig.tts.free.clear()
        await rig.say("ừ", 0.3)
        await rig.quiet(0.8)
        await rig.say("được đó")
        rig.tts.free.set()
        await rig.quiet(ACT)
        assert rig.ran == ["inspect_camera"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("taken_back", [True, False])
def test_text_and_tool_in_one_answer(name, taken_back, tmp_path):
    """The robot says "I am going" at once. The task starts after the rest of the silence, or not at all."""
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi đây"}, {"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.robot_done()
        assert rig.said == ["mình đi đây"] and rig.ran == []
        if taken_back:
            await rig.say("à thôi đừng")
        await rig.quiet(2.0)
        assert rig.ran == ([] if taken_back else ["approach_object"])
        assert (("call", "approach_object") in rig.server.conversation) is not taken_back
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_stop_never_waits(name, tmp_path):
    async def story(rig):
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        await rig.say("dừng", 0.25)
        await rig.quiet(0.35 if name == "s3" else 0.55)
        assert rig.ran == ["cancel_task"]
        await rig.quiet(1.5)
        assert rig.ran == ["cancel_task"] and rig.said == ["xong việc"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", MERGING)
def test_the_person_goes_on_after_a_stop_that_ran(name, tmp_path):
    async def story(rig):
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        await rig.say("dừng", 0.25)
        await rig.quiet(0.55)
        await rig.say("đứng yên đó")
        await rig.quiet(LONG)
        assert rig.ran == ["cancel_task"] and len(rig.said) == 1
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_speech_during_a_task_is_a_new_turn(name, tmp_path):
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        rig.server.script["dừng lại"] = [{"call": "cancel_task"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        assert rig.ran == ["approach_object"]
        await rig.say("dừng lại", 0.4)
        await rig.quiet(0.6)
        assert rig.ran == ["approach_object", "cancel_task"]
        rig.tool_wait.set()
        await rig.quiet(1.5)
        assert users(rig) == ["đi tới cái ly", "dừng lại"]
        assert ("call", "approach_object") in rig.server.conversation
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_no_action_when_the_end_was_not_heard(name, tmp_path):
    """The microphone goes away after a possible end: the call is refused and the robot asks again."""
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.turns.mic_closed(by_voice=False)
        await rig.quiet(2.0)
        assert rig.ran == [] and rig.said == ["xong việc"]
        assert any("Chưa nghe hết câu" in text for role, text in rig.server.conversation if role != "user")
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_operator_stop(name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi đây"}, {"call": "approach_object"}]
        rig.tts.free.clear()
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.turns.stop()
        assert rig.turns.wire.current.refused
        await rig.llm.broadcast_interruption()
        await rig.settle()
        rig.tts.free.set()
        await rig.quiet(2.5)
        assert rig.ran == [] and rig.said == []
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_operator_stop_long_after_a_turn(name, tmp_path):
    """The turn is over and its task still runs: the report of the task may lead to another tool as before."""
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        await rig.turns.stop()
        assert not rig.turns.wire.current.refused
        rig.tool_wait.set()
        await rig.quiet(0.5)
        assert rig.said == ["xong việc"]
    run(rig_for(name, tmp_path), story)


# ---------------------------------------------------------------- found by the review of be6fd13
class Quiet(Loudness):
    """Sure that it is speech, also below the floor: what Silero says about a low voice."""

    async def __call__(self, pcm):
        size, samples = 512, np.concatenate([self._rest, np.frombuffer(pcm, np.int16)])
        count = len(samples) // size
        self._rest = samples[count * size:]
        peaks = [int(np.abs(samples[i * size:(i + 1) * size].astype(int)).max()) for i in range(count)]
        return [(peak >= 500, peak >= 100) for peak in peaks]


@pytest.mark.parametrize("name", ALL)
def test_taken_back_in_a_low_voice(name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.7)
        await rig.say("à thôi đừng", level=300)
        await rig.quiet(2.5)
        assert rig.ran == [] and " ".join(users(rig)) == "đi tới cái ly à thôi đừng"
    run(rig_for(name, tmp_path, detector=Quiet()), story)


@pytest.mark.parametrize("name", ALL)
def test_nothing_is_sent_before_the_models_are_loaded(name, tmp_path):
    """What was said meanwhile is kept and judged like any other speech: a repair after it still counts."""
    free = threading.Event()

    class Slow(Loudness):
        def load(self):
            free.wait(20)

    async def story(rig):
        await rig.set_gate(coordinator_mic=True, coordinator_speaker=True, conv_mode=True)
        switch = asyncio.create_task(rig.mic.set_conversation_mode(True))
        await rig.settle()
        await rig.say("đi tới cái ly")
        await rig.quiet(0.4)
        assert rig.server.asked == [] and "input_audio_buffer.append" not in rig.server.sent_kinds()
        free.set()
        await switch
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert " ".join(users(rig)) == "đi tới cái ly chào bạn"
    run(rig_for(name, tmp_path, detector=Slow()), story, hands_free=False, wait_mode=False)


def test_no_action_after_hands_free_is_switched_off(tmp_path):
    """A request still waits behind a cancelled answer when the operator goes back to push-to-talk."""
    async def story(rig):
        rig.server.script["đi tới cái ly"] = rig.server.script["đi tới"] = [{"call": "approach_object"}]
        rig.server.paused = True
        await rig.say("đi tới")
        await rig.quiet(0.3)
        await rig.say("cái ly")
        await rig.quiet(0.3)
        await rig.mic.set_conversation_mode(False)
        rig.server.paused = False
        rig.server.go()
        await rig.settle(0.5)
        assert rig.ran == []
    run(rig_for("s3", tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_shouting_stop_again_and_again(name, tmp_path):
    """The answer to the first shout is still being made when the second one comes: it stops the robot anyway."""
    async def story(rig):
        rig.server.script = {" ".join(["dừng"] * n): [{"call": "cancel_task"}] for n in range(1, 6)}
        rig.server.paused = True
        await rig.say("dừng", 0.3)
        await rig.quiet(0.5)
        await rig.say("dừng", 0.3)
        assert rig.ran == []
        rig.server.paused = False
        rig.server.go()
        await rig.settle(0.03)
        assert rig.ran == ["cancel_task"]
        await rig.quiet(2.0)
        assert len(rig.said) == 1
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("gap", [0.25, 0.5, 0.8])
def test_repeated_stop_is_no_slower_than_today(name, gap, tmp_path):
    """Same shouts, same 0.67 s for the model. s0: the server commits 0.96 s after the last shout it can hear."""
    shouts = 5

    def prepare(rig):
        rig.server.think_s = 0.67
        rig.server.heard = lambda pcm: "dừng"
        rig.server.script["dừng"] = [{"call": "cancel_task"}]

    async def today(rig):
        prepare(rig)
        rig.server.vad_starts()
        for number in range(shouts):
            await rig.say("dừng", 0.3)
            await rig.quiet(gap if number < shouts - 1 else 0.96)
        rig.server.vad_ends()
        await rig.quiet(1.5)

    async def ours(rig):
        prepare(rig)
        for _ in range(shouts):
            await rig.say("dừng", 0.3)
            await rig.quiet(gap)
        await rig.quiet(2.5)

    (tmp_path / "s0").mkdir()
    old, new = Rig(None, tmp_path / "s0"), rig_for(name, tmp_path)
    run(old, today)
    run(new, ours)
    assert new.ran_at[0] <= old.ran_at[0]


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("sound,gap", [(1.0, 0.0), (0.2, 0.3), (0.3, 0.55)])
def test_a_noisy_room_still_gets_an_answer(name, sound, gap, tmp_path):
    """Steady noise and noise that comes again and again after a real question."""
    async def story(rig):
        rig.server.heard = lambda pcm: "ồn"
        rig.server.script["ồn"] = [{"say": "chưa rõ"}, {"call": "approach_object"}]
        while not rig.said and rig.now < 12:
            if rig.now >= 5:  # the wait before the first sound is on a clock
                rig.chunk_wait_s = CHUNK_S
            await rig.say("ồn", sound)
            if gap:
                await rig.quiet(gap)
        assert "chưa rõ" in rig.said and rig.now < 10 and rig.ran == []
        rig.unclean = True
    run(rig_for(name, tmp_path, max_turn_s=6.0, judge=Judge(0.1)), story)


@pytest.mark.parametrize("name", ALL)
def test_stop_inside_endless_speech(name, tmp_path):
    async def story(rig):
        whole = []
        rig.server.heard = lambda pcm: whole.append(len(pcm)) or "ồn dừng lại ồn"
        rig.server.script["ồn dừng lại ồn"] = [{"call": "cancel_task"}]
        await rig.say("ồn", 6.0)
        assert "cancel_task" in rig.ran
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_heard_again_right_after_the_length_limit(name, tmp_path):
    async def story(rig):
        rig.server.heard = lambda pcm: "dừng lại" if len(pcm) < 48000 * 2 else "ồn"
        rig.server.script["dừng lại"] = [{"call": "cancel_task"}]
        await rig.say("ồn", 3.0)
        await rig.quiet(0.2)
        await rig.robot_done()
        await rig.say("dừng lại", 0.5)
        await rig.quiet(0.7)
        assert rig.ran == ["cancel_task"]
    run(rig_for(name, tmp_path, max_turn_s=3.0, probe_s=99.0), story)


def test_held_call_is_answered_at_the_length_limit(tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly", 1.0)
        await rig.quiet(2.5)
        assert rig.ran == [] and rig.said == ["xong việc"]
    run(rig_for("s3", tmp_path, judge=Judge(0.1), max_turn_s=1.6), story)


@pytest.mark.parametrize("name", ALL)
def test_a_task_that_ends_while_the_person_speaks(name, tmp_path):
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        word = asyncio.create_task(rig.say("xong chưa"))
        await rig.until(lambda: rig.turns.wire.hearing)
        rig.tool_wait.set()
        await word
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.quiet(0.5)
        assert "xong việc" in rig.said or name != "s3"
        assert ("function_call_output" in [role for role, _ in rig.server.conversation]) and rig.said
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("how", ["microphone", "operator"])
def test_a_task_result_is_told_after_a_dropped_turn(name, how, tmp_path):
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        await rig.say("à mà")
        await (rig.turns.mic_closed(by_voice=False) if how == "microphone" else rig.turns.stop())
        rig.tool_wait.set()
        await rig.quiet(1.0)
        assert rig.said == ["xong việc"]
    run(rig_for(name, tmp_path), story)


def test_a_request_put_off_by_a_dropped_turn_is_sent(tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.say("à")
        await rig.llm.request_response()
        assert len(rig.server.asked) == 1
        await rig.turns.mic_closed(by_voice=False)
        await rig.settle()
        await rig.robot_done()
        assert len(rig.server.asked) == len(rig.said) == 2
    run(rig_for("s3", tmp_path), story)


def test_two_refused_calls_give_one_answer(tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}, {"call": "perform_gesture"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.turns.mic_closed(by_voice=False)
        await rig.quiet(1.0)
        assert rig.ran == [] and rig.said == ["xong việc"]
    run(rig_for("s3", tmp_path), story)


# ---------------------------------------------------------------- the server
@pytest.mark.parametrize("name", MERGING)
def test_commit_reported_after_the_person_went_on(name, tmp_path):
    async def story(rig):
        rig.server.late = []
        rig.tts.free.clear()
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        await rig.say("màu đỏ nhé")
        rig.server.release()
        rig.tts.free.set()
        await rig.quiet(LONG)
        await rig.robot_done()
        whole = "đi tới cái ly màu đỏ nhé"
        assert rig.server.conversation == [("user", whole), ("assistant", f"trả lời: {whole}")]
        assert rig.transcripts == [whole]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", MERGING)
def test_answer_is_cancelled_while_it_is_being_made(name, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"say": "nửa câu"}, {"call": "approach_object"}]
        rig.server.paused = True
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        rig.server.start_outputs()
        await rig.say("màu đỏ nhé")
        rig.server.paused = False
        await rig.quiet(LONG)
        await rig.robot_done()
        whole = "đi tới cái ly màu đỏ nhé"
        assert rig.server.conversation == [("user", whole), ("assistant", f"trả lời: {whole}")]
        assert "response.cancel" in rig.server.sent_kinds()
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_answer_ends_just_before_the_cancel(name, tmp_path):
    async def story(rig):
        rig.server.paused = True
        await rig.say("đi tới cái ly")
        await rig.quiet(0.8)
        # An answer without output may still be a stop call and must not be cancelled.
        rig.server.start_outputs()
        await rig.settle()
        real = rig.server.on_response_cancel

        def late(event, event_id):
            rig.server.on_response_cancel = real
            rig.server.go()
            real(event, event_id)
        rig.server.on_response_cancel = late
        await rig.say("màu đỏ nhé")
        rig.server.paused = False
        await rig.quiet(LONG)
        await rig.robot_done()
        assert len(rig.said) == 1 and rig.server.errors == ["response_cancel_not_active"]
        assert " ".join(users(rig)) == "đi tới cái ly màu đỏ nhé"
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("failure", ["busy", "rate_limit", "failed"])
def test_the_request_for_an_answer_fails(name, failure, tmp_path):
    async def story(rig):
        rig.server.fail_next = [failure]
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.until(lambda: rig.said, 4)
        assert rig.said == ["trả lời: chào bạn"] and users(rig) == ["chào bạn"]
    run(rig_for(name, tmp_path), story)


def test_no_early_answers_after_a_rate_limit(tmp_path):
    async def story(rig):
        rig.server.fail_next = ["rate_limit"]
        await rig.say("một")
        await rig.quiet(0.3)
        await rig.say("hai")
        await rig.quiet(0.3)
        assert rig.server.asked == [] and rig.server.sent_kinds().count("response.create") == 1
        await rig.quiet(1.0)
        await rig.robot_done()
        assert rig.said == ["trả lời: một hai"]
    run(rig_for("s3", tmp_path), story)


def test_task_report_while_an_answer_is_held(tmp_path):
    """Neither the answer to the question nor the report gets lost, and the question comes first."""
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(2.8)
        await rig.say("xong chưa")
        await rig.quiet(0.4)
        assert rig.server.asked[-1] == "xong chưa" and rig.said == []
        rig.tool_wait.set()
        await rig.settle(0.05)
        await rig.quiet(1.2)
        await rig.robot_done()
        await rig.quiet(0.5)
        assert rig.said == ["trả lời: xong chưa", "xong việc"]
    run(rig_for("s3", tmp_path, judge=Judge(0.1)), story)


# ---------------------------------------------------------------- failures of the models, noise, switches
@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("value", [None, RuntimeError("broken")])
def test_turn_model_fails(name, value, tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(1.0)
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"]
    run(rig_for(name, tmp_path, judge=Judge(value)), story)


@pytest.mark.parametrize("name", ALL)
def test_turn_model_hangs(name, tmp_path):
    free = threading.Event()

    async def story(rig):
        for phrase in ("chào bạn", "mấy giờ rồi"):
            await rig.say(phrase)
            await rig.quiet(1.0)
            await rig.robot_done()
        assert len(rig.said) == 2
        free.set()
    run(rig_for(name, tmp_path, judge=Judge(lambda _: free.wait(20) and 1.0)), story)


@pytest.mark.parametrize("name", ALL)
def test_voice_detection_fails(name, tmp_path):
    class Broken(SpeechDetector):
        def load(self):
            self._model = None  # every call raises

    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"] and users(rig) == ["chào bạn"]
        assert rig.turns._detector.failures == VAD_FAILURES
    run(rig_for(name, tmp_path, detector=Broken(500)), story)


def test_threshold_belongs_to_the_model(tmp_path):
    strict = Judge(0.7)
    strict.threshold = 0.95

    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(0.8)
        assert rig.said == [] and rig.tts.got == []
        await rig.quiet(0.8)
        assert rig.said == ["trả lời: chào bạn"]
    run(rig_for("s2", tmp_path, judge=strict), story)


def test_the_model_is_asked_after_its_own_silence(tmp_path):
    late = Judge(1.0)
    late.after_s = 0.5

    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(0.4)
        assert late.calls == 0
        await rig.quiet(0.25)
        assert late.calls == 1 and rig.tts.got == ["trả lời: chào bạn"]
    run(rig_for("s2", tmp_path, judge=late), story)


@pytest.mark.parametrize("name", ALL)
def test_noise_opens_nothing(name, tmp_path):
    async def story(rig):
        await rig.play(np.random.default_rng(1).integers(-300, 300, 24000 * 8))
        for _ in range(5):
            await rig.click()
            await rig.quiet(0.3)
        assert rig.opened == 0 and "input_audio_buffer.append" not in rig.server.sent_kinds()
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_sound_without_an_end(name, tmp_path):
    async def story(rig):
        rig.server.phrases.clear()
        rig.server.heard = lambda pcm: "ồn"
        rig.server.script["ồn"] = [{"call": "approach_object"}]
        await rig.say("ồn", 6.0)
        await rig.robot_done()
        assert rig.ran == [] and "xong việc" in rig.said
        assert 1 <= rig.server.sent_kinds().count("input_audio_buffer.commit") <= 2  # the rest may be a turn of its own
        rig.unclean = True
    run(rig_for(name, tmp_path, max_turn_s=5.0), story)


@pytest.mark.parametrize("name", ALL)
def test_microphone_restarts_in_the_middle_of_speech(name, tmp_path):
    async def story(rig):
        await rig.say("đi tới")
        await rig.turns.mic_closed(by_voice=False)
        await rig.quiet(LONG)
        assert rig.server.asked == [] and not rig.server.buffer
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert users(rig) == ["chào bạn"]
    run(rig_for(name, tmp_path), story)


@pytest.mark.parametrize("name", ALL)
def test_switch_to_push_to_talk_and_back(name, tmp_path):
    async def story(rig):
        await rig.say("đi tới")
        await rig.set_gate(conv_mode=False, coordinator_mic=False)
        await rig.mic.set_conversation_mode(False)
        await rig.set_gate(coordinator_mic=True, ptt=True)
        await rig.say("chào bạn")
        await rig.set_gate(coordinator_mic=False, ptt=False)
        await rig.robot_done()
        assert users(rig) == ["chào bạn"] and rig.said == ["trả lời: chào bạn"]
        await rig.set_gate(conv_mode=True, coordinator_mic=True)
        await rig.mic.set_conversation_mode(True)
        await rig.say("mấy giờ rồi")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert users(rig) == ["chào bạn", "mấy giờ rồi"] and len(rig.said) == 2
    run(rig_for(name, tmp_path), story)


def test_lost_connection_leaves_nothing_behind(tmp_path):
    async def story(rig):
        await rig.say("đi tới")
        rig.turns.disconnected()
        assert rig.turns._turn is None and rig.turns.wire.current is None and not rig.turns.wire.hearing
    run(rig_for("s3", tmp_path), story)


class Service:
    """What TurnWire needs of the Realtime service."""

    def __init__(self):
        self.sent, self._pending_function_calls = [], {}

    async def send_client_event(self, event):
        self.sent.append(event)


def held_answer(wire, turn):
    """A prepared answer with text and a finished tool call, as the wire keeps it."""
    messages = [
        {"type": "response.created", "response": {"id": "r"}},
        {"type": "conversation.item.added", "item": {"id": "m", "type": "message", "role": "assistant"}},
        {"type": "conversation.item.added", "item": {
            "id": "f", "type": "function_call", "name": "approach_object", "call_id": "c"}},
        {"type": "response.output_text.delta", "response_id": "r", "item_id": "m", "delta": "nửa câu"},
        {"type": "response.function_call_arguments.done", "response_id": "r", "item_id": "f", "call_id": "c"},
    ]

    async def receive():
        wire.on = True
        await wire.ask(turn)
        assert wire.admit(turn_wire.ResponseCreateEvent())
        for message in messages:
            await wire._receive(json.dumps(message))
    return receive()


def test_withdrawn_between_release_and_reading():
    """The answer was released, but Pipecat has not read it yet when the person goes on."""
    async def go():
        wire, turn = turn_wire.TurnWire(Service()), turn_wire.Turn()
        await held_answer(wire, turn)
        assert len(turn.held) == 4 and len(turn.calls) == 1
        wire.confirm(turn)
        await wire.withdraw(turn, question=True)
        await wire.allow_actions(turn)
        assert not turn.acted

        class Closed:
            async def __aiter__(self):
                return
                yield
        assert [message async for message in wire.messages(Closed(), lambda message: None)] == []
    asyncio.run(go())


def test_nothing_is_sent_while_hands_free_is_off():
    async def go():
        service = Service()
        turns = TurnTaker(STRUCTURES["s3"], service, judge=Judge(), detector=Loudness())
        for _ in range(40):
            await turns.hear(np.full(1024, 3000, "<i2").tobytes())
        assert service.sent == [] and turns._turn is None
        turns.close()
    asyncio.run(go())


def test_unknown_structure_is_refused(monkeypatch):
    monkeypatch.setenv("HB_TURN_STRUCTURE", "s4")
    with pytest.raises(ValueError):
        experiment_from_env()
    monkeypatch.setenv("HB_TURN_STRUCTURE", "")
    assert experiment_from_env()[0] is None


@pytest.mark.parametrize("score,threshold", [(0.50, 1.5), (0.49, 2.5), (RuntimeError("judge"), 2.5)])
def test_action_waits_for_the_correct_amount_of_live_silence(score, threshold, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(threshold - 0.15)
        assert rig.ran == []
        await rig.quiet(0.30)
        assert rig.ran == ["approach_object"]

    run(rig_for("s3", tmp_path, judge=Judge(score)), story)


@pytest.mark.parametrize("calls", [
    [{"call": "cancel_task"}, {"call": "approach_object"}],
    [{"call": "approach_object"}, {"call": "cancel_task"}],
])
def test_stop_supersedes_motion_in_the_same_response(calls, tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = calls
        await rig.say("đi tới cái ly")
        await rig.quiet(3.0)
        assert rig.ran == ["cancel_task"]

    run(rig_for("s3", tmp_path), story)


def test_cancelled_answer_does_not_release_held_call(tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        finish = rig.server.finish
        rig.server.finish = lambda status, usage=None: finish("cancelled", usage) if status == "completed" else finish(status, usage)
        await rig.say("đi tới cái ly")
        await rig.quiet(3.0)
        assert not rig.ran
        rig.unclean = True

    run(rig_for("s3", tmp_path), story)


def test_response_created_uses_request_id_when_old_response_is_late():
    async def story():
        wire = turn_wire.TurnWire(Service())
        wire.on = True
        old, new = turn_wire.Turn(), turn_wire.Turn()
        wire.current = old
        old_event = turn_wire.ResponseCreateEvent()
        assert wire.admit(old_event)
        await wire.withdraw(old, question=True)
        wire._asks[0].done = True  # cancelled request timed out before response.created
        wire.current = new
        new_event = turn_wire.ResponseCreateEvent()
        assert wire.admit(new_event)
        for name, event in (("new", new_event), ("old", old_event)):
            response = {"id": name, "metadata": {turn_wire.REQUEST_METADATA: event.event_id}}
            await wire._receive(json.dumps({"type": "response.created", "response": response}))
        assert [(ask.response_id, ask.turn, ask.dead) for ask in wire._asks] == [
            ("old", old, True), ("new", new, False),
        ]

    asyncio.run(story())


@pytest.mark.parametrize("score, pauses, wait", [(0.59, 0, 1.1), (0.65, 0, 1.1), (0.59, 2, 1.5), (0.34, 2, 2.25)])
def test_duplex_waits_for_continuation_before_playback(score, pauses, wait, tmp_path):
    judge = Judge(score)
    judge.is_duplex = True
    judge.threshold = 0.52

    async def story(rig):
        for part in ["hôm nay", "ở đây"][:pauses]:
            await rig.say(part)
            await rig.quiet(0.4)
        await rig.say("thời tiết")
        await rig.quiet(wait)
        assert not rig.tts.got
        judge.value = 0.9
        await rig.say("thế nào")
        await rig.quiet(0.85)
        await rig.robot_done()
        whole = " ".join(["hôm nay", "ở đây"][:pauses] + ["thời tiết thế nào"])
        assert rig.said == [f"trả lời: {whole}"]
    run(rig_for("s3", tmp_path, judge=judge), story)


def test_duplex_still_answers_after_repeated_pauses(tmp_path):
    judge = Judge(0.2)
    judge.is_duplex = True

    async def story(rig):
        for part in ("hôm nay", "ở đây", "có mưa không"):
            await rig.say(part)
            await rig.quiet(0.4)
        await rig.quiet(2.2)
        await rig.robot_done()
        assert rig.said == ["trả lời: hôm nay ở đây có mưa không"]
    run(rig_for("s3", tmp_path, judge=judge), story)


def test_duplex_keeps_a_quiet_first_word_but_does_not_open_on_it(tmp_path):
    judge = Judge(0.92)
    judge.is_duplex = True

    async def story(rig):
        await rig.say("cho mình", seconds=0.65, level=240)
        assert not rig.server.asked and not rig.opened
        await rig.say("hỏi giờ")
        await rig.quiet(0.9)
        await rig.robot_done()
        assert rig.said == ["trả lời: cho mình hỏi giờ"]
    run(rig_for("s3", tmp_path, judge=judge, detector=Quiet()), story)
