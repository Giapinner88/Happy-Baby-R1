"""Speaking over the robot and people in the background, through the whole hands-free chain.

The detector is a stand-in that goes by loudness; barge_in.py has its own tests.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest
from test_turn_taking import LONG, Judge, rig_for, run, users
from turn_rig import CHUNK_S

from hb_voice import turn_wire
from hb_voice.camera_consent import CameraConsent
from hb_voice.talk_over import SpokenWords, TalkOver
from hb_voice.turn_taking import MAX_FLOOR


class Ear:
    """"maybe" after one loud block, "person" after five."""

    def __init__(self):
        self.available, self.reset_count = True, 0
        self.reset()

    def played(self, pcm, at):
        pass

    def reset(self):
        self.audio, self.loud = b"", 0

    def hear(self, pcm, at):
        if np.abs(np.frombuffer(pcm, np.int16)).max(initial=0) > 300:
            self.loud += 1
            self.audio += pcm
        elif self.loud < 5:
            self.loud = 0
        return "person" if self.loud >= 5 else "maybe" if self.loud else "none"

    def take_audio(self):
        return self.audio


def talking(rig, *, sound_s=4.0, ear=None):
    """The robot's sentences last `sound_s` seconds and the microphone runs in real time."""
    rig.ear = ear or Ear()
    rig.tts.sound_s, rig.chunk_wait_s = sound_s, CHUNK_S
    spoken = rig.first_sound[0]
    assert isinstance(spoken, SpokenWords)
    rig.talk = TalkOver(rig.speaker, spoken, make=lambda source: rig.ear)
    rig.talk.floor = rig.turns.floor
    rig.mic.set_talk_over(rig.talk, rig.llm.interrupted)
    # The pieces of a phrase that went through the detector differ in length from the original.
    rig.server.heard = lambda pcm: " ".join(dict.fromkeys(
        rig.server.phrases[value][0] for value in np.frombuffer(bytes(pcm), np.int16)[::240].tolist()
        if value in rig.server.phrases)).strip()
    rig.turns._on_cut = rig.consent.cut_off
    return rig.talk.use("alsa_usb")


async def robot_talks(rig):
    for _ in range(80):
        if rig.gate.snapshot.voice_speaking:
            return
        await rig.quiet(CHUNK_S)
    raise AssertionError("the robot said nothing")


async def silent_for(rig, seconds):
    for _ in range(round(seconds / CHUNK_S)):
        assert not rig.gate.snapshot.voice_speaking
        await rig.quiet(CHUNK_S)


def interrupted(rig):
    return rig.gate.snapshot.voice_speaking is False


@pytest.mark.parametrize("name", ["s2", "s3"])
def test_a_new_question_over_the_answer(name, tmp_path):
    async def story(rig):
        await talking(rig)
        await rig.say("chào bạn")
        await robot_talks(rig)
        await rig.quiet(2.0)
        before = len(rig.server.asked)
        await rig.say("mấy giờ rồi", 1.0)
        assert interrupted(rig) and len(rig.server.asked) == before
        await rig.quiet(1.2)
        assert users(rig) == ["chào bạn", "mấy giờ rồi"]
        rig.unclean = True
    run(rig_for(name, tmp_path), story)


def test_a_waiting_call_is_dropped(tmp_path):
    """The robot says that it will walk; the person says no before it does."""
    async def story(rig):
        await talking(rig)
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi nhé"}, {"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await robot_talks(rig)
        assert rig.ran == []
        await rig.say("à thôi đừng", 1.0)
        assert interrupted(rig)
        await rig.quiet(LONG)
        assert "approach_object" not in rig.ran
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_stop_order_over_the_answer(tmp_path):
    async def story(rig):
        await talking(rig)
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        await rig.say("chào bạn")
        await robot_talks(rig)
        await rig.quiet(1.8)
        await rig.say("dừng", 0.4)
        await rig.quiet(1.0)
        assert rig.ran == ["cancel_task"]
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


@pytest.mark.parametrize("sound", ["", "vâng", "ừ hử", "ừ, đúng rồi"])
def test_a_sound_without_words_does_not_end_the_answer(sound, tmp_path):
    async def story(rig):
        await talking(rig, sound_s=3.0)
        rig.server.script["chào bạn"] = [{"say": "Một câu dài, " + "nói mãi " * 20 + "vẫn chưa hết."}]
        await rig.say("chào bạn")
        await robot_talks(rig)
        await rig.quiet(1.7)
        await rig.say(sound, 0.5)
        assert interrupted(rig)
        for _ in range(100):
            if len(rig.said) > 1:
                break
            await rig.quiet(CHUNK_S)
        assert len(rig.said[1].split()) >= 35 and rig.said[1] in rig.said[0]
        assert users(rig) == ["chào bạn"]
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_sentence_that_began_before_the_robot_talked(tmp_path):
    """After the length limit the robot answers while the person still speaks. No word gets lost, no tool runs."""
    async def story(rig):
        await talking(rig)
        rig.server.script["cái ly"] = rig.server.script["ồn đi tới cái ly"] = [{"call": "approach_object"}]
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        rig.server.think_s = 0.5
        await rig.say("ồn", 1.0)
        await rig.say("đi tới", 0.6)
        await robot_talks(rig) if rig.gate.snapshot.voice_speaking else None
        while not rig.gate.snapshot.voice_speaking and rig.now < 5:
            await rig.say("đi tới", 3 * CHUNK_S)
        await rig.say("cái ly", 1.0)
        await rig.quiet(LONG)
        assert "đi tới cái ly" in users(rig)[-1] and rig.ran == []
        rig.unclean = True
    run(rig_for("s3", tmp_path, max_turn_s=1.0, probe_s=99.0), story)


@pytest.mark.parametrize("level,opens", [(600, False), (1500, False), (2500, True)])
def test_people_in_the_background(level, opens, tmp_path):
    """Once the person has spoken, much quieter voices open no turn. The limit keeps a quieter person audible."""
    async def story(rig):
        rig.turns.worn = True
        await rig.say("chào bạn", level=11000)
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.quiet(1.0)
        await rig.say("người khác", level=level)
        await rig.quiet(LONG)
        # Under the floor it is only searched for a stop order: no question and no answer stay.
        assert ("người khác" in " ".join(users(rig))) is opens
        assert (rig.server.asked[-1] == "người khác") and rig.server.think_s == 0
        if opens:
            await rig.robot_done()
            await rig.quiet(1.0)
        await rig.say("dừng lại", level=MAX_FLOOR * 500 + 200)
        await rig.quiet(0.8)
        assert "dừng lại" in users(rig)[-1]
    run(rig_for("s3", tmp_path), story)


@pytest.mark.parametrize("level", [370, 600])
def test_a_low_voice_soon_after_an_order_counts(level, tmp_path):
    async def story(rig):
        rig.turns.worn = True
        await rig.say("chào bạn", level=11000)
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.quiet(1.0)
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly", level=11000)
        await rig.quiet(1.0)
        await rig.say("à thôi đừng", level=level)
        await rig.quiet(LONG)
        assert rig.ran == [] and users(rig)[-1] == "đi tới cái ly à thôi đừng"
    run(rig_for("s3", tmp_path), story)


def test_background_without_words_is_learned(tmp_path):
    """Nobody has spoken to the robot yet, and the server can write nothing down."""
    async def story(rig):
        rig.turns.worn = True
        for _ in range(6):
            await rig.say("", level=1300)
            await rig.quiet(1.0)
        # Below-floor audio can still be transcribed by the stop check.
        assert 2 <= rig.opened <= 3
        assert not rig.said
        await rig.say("chào bạn", level=2500)
        await rig.quiet(1.0)
        assert users(rig)[-1] == "chào bạn"
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_microphone_on_the_robot_has_no_such_limit(tmp_path):
    async def story(rig):
        await rig.say("chào bạn", level=11000)
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.quiet(1.0)
        await rig.say("em ở xa", level=600)
        await rig.quiet(1.0)
        assert users(rig)[-1] == "em ở xa"
    run(rig_for("s3", tmp_path), story)


def test_background_does_not_pause_the_robot(tmp_path):
    async def story(rig):
        await talking(rig, sound_s=3.0)
        rig.turns.worn = True
        await rig.say("chào bạn", level=11000)
        await robot_talks(rig)
        held = []
        hold = rig.speaker.hold

        async def noted():
            held.append(rig.now)
            await hold()
        rig.speaker.hold = noted
        await rig.quiet(0.5)
        await rig.say("người khác", 1.0, level=1000)
        assert not interrupted(rig) and held == []
        assert users(rig) == ["chào bạn"]
        await rig.say("dừng lại", 0.5, level=9000)
        assert interrupted(rig)
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


@pytest.mark.parametrize("reason", ["body microphone", "detector model unavailable", "detector failure"])
def test_interruption_unavailable(reason, tmp_path):
    """The microphone is muted as without interruption, and somebody can read why."""
    from loguru import logger
    lines = []

    async def story(rig):
        ear = Ear()
        await talking(rig, sound_s=1.5, ear=ear)
        await rig.say("chào bạn")
        await robot_talks(rig)
        if reason == "body microphone":
            await rig.talk.use("r1_multicast")
            await rig.talk.use("r1_multicast")
        elif reason == "detector model unavailable":
            rig.talk._make = lambda _: None
            await rig.talk.use("other_external")
            await rig.talk.use("other_external")
        else:
            def broken(*args):
                raise RuntimeError(reason)
            ear.hear = broken
        await rig.say("có ai không", 0.6)
        assert not interrupted(rig)
        await rig.robot_done()
        await rig.quiet(0.3)
        assert users(rig) == ["chào bạn"]
        await rig.say("còn nghe không")
        await rig.quiet(1.0)
        assert users(rig)[-1] == "còn nghe không"
        rig.unclean = True
    sink = logger.add(lambda line: lines.append(str(line)), level="WARNING")
    try:
        run(rig_for("s3", tmp_path), story)
    finally:
        logger.remove(sink)
    reports = [line for line in lines if "microphone is muted while" in line]
    assert len(reports) == 1 and reason in reports[0]


@pytest.mark.parametrize("name", ["s1", "s2", "s3"])
@pytest.mark.parametrize("off", [False, True])
def test_speech_while_the_models_load(name, off, tmp_path):
    async def story(rig):
        await rig.set_gate(conv_mode=False)
        ready, listen = asyncio.Event(), rig.turns.listen

        async def slow(enabled):
            if enabled:
                await ready.wait()
            await listen(enabled)
        rig.turns.listen = slow
        rig.server.script["đi tới cái ly à thôi đừng"] = [{"say": "vâng"}]
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.set_gate(conv_mode=True)
        loading = asyncio.create_task(rig.mic.set_conversation_mode(True))
        await rig.say("đi tới cái ly")
        await rig.quiet(0.4)
        if off:
            await rig.set_gate(coordinator_mic=False)
            await rig.quiet(0.1)
            await rig.set_gate(coordinator_mic=True)
        assert rig.server.asked == []
        ready.set()
        await loading
        await rig.say("à thôi đừng")
        await rig.quiet(LONG)
        assert rig.ran == [] and " ".join(users(rig)) == ("à thôi đừng" if off else "đi tới cái ly à thôi đừng")
    run(rig_for(name, tmp_path), story, wait_mode=False)


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("order", ["dừng", ""])
def test_a_short_sound_over_the_promise_of_a_walk(order, busy, tmp_path):
    """Too short to stop the robot. A stop order keeps the walk from starting, any other sound does not."""
    async def story(rig):
        await talking(rig, sound_s=1.2)
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi nhé"}, {"call": "approach_object"}]
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        await rig.say("đi tới cái ly")
        await robot_talks(rig)
        if busy:  # the server is writing one more answer
            rig.server.paused = True
            await rig.llm.send_client_event(turn_wire.ResponseCreateEvent())
        await rig.say(order, 3 * CHUNK_S)
        await rig.quiet(0.3)
        assert not interrupted(rig) and "approach_object" not in rig.ran
        if busy:
            rig.server.paused = False
            rig.server.active.outputs = [{"say": "à"}]
            rig.server.go()
        await rig.quiet(3.5)
        assert rig.ran == (["cancel_task"] if order else ["approach_object"])
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_words_under_a_cue(tmp_path):
    """What was said under the robot's voice may be missing, so the walk does not start."""
    async def story(rig):
        await talking(rig)
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.set_gate(voice_speaking=True)
        await rig.quiet(0.4)
        await rig.set_gate(voice_speaking=False)
        await rig.quiet(LONG)
        assert rig.ran == []
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_cough_while_the_call_waits(tmp_path):
    """The robot promised the walk, then somebody coughed. It promises again and walks, once."""
    async def story(rig):
        await talking(rig, sound_s=1.2)
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi nhé"}, {"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await robot_talks(rig)
        await rig.say("", 0.4)
        assert interrupted(rig)
        await rig.quiet(6.0)
        assert rig.ran == ["approach_object"] and users(rig)[0] == "đi tới cái ly"
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_consent_only_for_an_offer_that_was_heard():
    offer = "Bạn khỏe không? Mình nhìn thử bằng camera nhé?"

    async def granted(heard, noted_first, next_answer=None):
        gate = CameraConsent(wait_s=0.05)
        gate.observe("chào", "1")
        if noted_first:
            gate.note_assistant(offer)
        gate.cut_off(heard, offer)
        if not noted_first:
            gate.note_assistant(offer)
        gate.open_turn()
        if next_answer:
            gate.observe("chuyện khác", "2")
            gate.note_assistant(next_answer)
            gate.open_turn()
        gate.observe("ừ", "3")
        return await gate.authorize() == "granted"

    async def go():
        for noted_first in (True, False):
            assert not await granted("Bạn khỏe không?", noted_first)
            assert not await granted("Bạn khỏe không? Mình nhìn", noted_first)
            assert await granted(offer, noted_first)
        assert await granted("Bạn khỏe", True, "Bạn muốn mình nhìn thử không?")
        assert not await granted(offer, True, "Hôm nay trời đẹp.")
    asyncio.run(go())


@pytest.mark.parametrize("talks", [False, True])
def test_a_quiet_stop_order(talks, tmp_path):
    """Under the floor of the loud voice before it, while nothing happens and over the robot's voice."""
    async def story(rig):
        rig.turns.worn = True
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        if talks:
            await talking(rig, sound_s=3.0)
        await rig.say("chào bạn", level=11000)
        if talks:
            await robot_talks(rig)
            await rig.quiet(0.5)
        else:
            await rig.quiet(LONG)
            await rig.robot_done()
            await rig.quiet(2.0)
        await rig.say("dừng", 0.4, level=1500)
        await rig.quiet(1.0)
        assert rig.ran == ["cancel_task"]
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_stop_order_while_a_long_answer_is_written(tmp_path):
    """The check does not wait for the end of the answer. The walk that waits does not start."""
    async def story(rig):
        await talking(rig, sound_s=3.0)
        rig.server.script["đi tới cái ly"] = [{"say": "mình đi nhé"}, {"call": "approach_object"}]
        rig.server.script["dừng"] = [{"call": "cancel_task"}]
        await rig.say("đi tới cái ly")
        await robot_talks(rig)
        rig.server.paused = True
        await rig.llm.send_client_event(turn_wire.ResponseCreateEvent())
        rig.server.active.outputs = [{"say": "một câu trả lời dài"}]
        rig.server.start_outputs()
        onset = rig.now
        await rig.say("dừng", 3 * CHUNK_S)
        # The existing response stays paused until cancelled. The stop reply runs normally.
        rig.server.paused = False
        await rig.quiet(4.0)
        assert rig.ran == ["cancel_task"]
        assert rig.ran_at[0] - onset < 0.9
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


@pytest.mark.parametrize("calls", [True, False])
def test_a_faint_sound_before_a_tool_starts(calls, tmp_path):
    """Too faint to count as speech, it is heard again together with the order. A chat answer does not care."""
    async def story(rig):
        rig.server.heard = lambda pcm: "đi tới cái ly" + (
            " à thôi đừng" if 170 in np.frombuffer(pcm, np.int16) else "")
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}] if calls else [{"say": "ừ"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.5)
        await rig.play(np.full(round(0.4 / CHUNK_S) * 1024, 170))
        await rig.quiet(3.0)
        await rig.settle(0.2)
        assert rig.ran == [] and len(rig.said) == 1
        assert users(rig) == ["đi tới cái ly à thôi đừng" if calls else "đi tới cái ly"]
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_a_fault_costs_one_turn(tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(0.4)
        real = rig.turns._silence

        async def broken(turn):
            rig.turns._silence = real
            raise RuntimeError("fault")
        rig.turns._silence = broken
        await rig.quiet(LONG)
        assert rig.ran == []
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert users(rig)[-1] == "chào bạn" and rig.said[-1] == "trả lời: chào bạn"
        rig.unclean = True
    run(rig_for("s3", tmp_path), story)


def test_reconnect_keeps_new_audio_and_requires_live_silence(tmp_path):
    async def story(rig):
        await rig.say("bỏ câu cũ")
        rig.mic.reset_hands_free_gate()
        rig.turns.disconnected()
        rig.server.buffer.clear()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]

        await rig.say("đi tới cái ly")
        await rig.quiet(2.0)
        assert rig.server.asked == []
        await rig.mic.set_conversation_mode(True)
        await rig.quiet(0.9)
        assert rig.ran == [] and rig.server.asked == ["đi tới cái ly"]
        await rig.quiet(0.9)
        assert rig.ran == ["approach_object"]

    run(rig_for("s3", tmp_path), story)


def test_listener_sounds_and_echo_do_not_swallow_stop_words():
    from hb_voice.talk_over import nothing_said

    assert nothing_said("vâng", "mình kể tiếp nhé", "mình kể")
    assert nothing_said("mèo ok", "Mèo ăn cá", "Mèo ăn")
    assert not nothing_said("cá ok", "Mèo ăn cá", "Mèo ăn")
    assert not nothing_said("dừng ok", "Dừng ở đây nhé", "Dừng ở đây")
    assert not nothing_said("mèo ok", "Mèo ăn cá không?", "Mèo ăn cá không?")
    assert nothing_said("ừ hử", "mình kể tiếp nhé", "mình kể")
    assert not nothing_said("ừ hử", "bạn đồng ý không?", "bạn đồng ý không?")
    assert not nothing_said("ừ đúng rồi", "bạn đồng ý không?", "bạn đồng ý không?")
    assert not nothing_said("dừng lại ngay", "tôi sẽ dừng lại ngay", "tôi")
    assert not nothing_said("dừng lại ngay", "tôi sẽ dừng lại ngay", "tôi sẽ dừng lại ngay")
    assert not nothing_said("mình kể tiếp", "xin chào mình kể tiếp", "xin chào")
    assert nothing_said("xin chào bạn", "xin chào bạn", "xin chào bạn")
