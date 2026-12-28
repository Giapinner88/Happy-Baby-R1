"""One owner of "stop": whatever the body does and whoever wrote the words down, the stop tool runs once, before any model answers.

The state is always the real one: the tool runs, and nobody sets it by hand. Fake server, fake reader, fake models only."""
import asyncio
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with as kb002_rig  # noqa: E402
from test_local_words import Ears, rig_with  # noqa: E402
from test_thinking import REPLY, THOUGHTS, WHY, go, slow, until_said  # noqa: E402
from test_turn_interrupt import robot_talks, talking  # noqa: E402
from test_turn_taking import ACT, LONG, rig_for, run, users  # noqa: E402
from turn_rig import CHUNK, CHUNK_S  # noqa: E402
from hb_voice import movement, sayings, turn_wire, waiting  # noqa: E402
from hb_voice.camera_consent import CameraConsent  # noqa: E402

WALK, SEARCH, TURN, WAVE = "đi tới cái ly", "tìm cái ghế đi", "quay trái đi", "vẫy tay đi"
TOOLS = {WALK: "approach_object", SEARCH: "find_and_point", TURN: "turn_view", WAVE: "perform_gesture"}
DULL = [{"say": "mình nghe nè"}]  # what the Realtime model really answered to a stop


def rig_of(tmp_path, *, reads=None, ears=True, **kwargs):
    """Every tool of the body waits until the test lets it end; cancel_task ends it."""
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    over = asyncio.Event()

    def tool(name):
        async def handler(params):
            rig.ran.append(name)
            rig.ran_at.append(rig.now)
            if name == "cancel_task":
                over.set()
                await params.result_callback({"status": "cancel_requested"})
            elif name == "perform_gesture":
                await params.result_callback({"ok": True, "status": "accepted"})
            else:
                await over.wait()
                await params.result_callback({"status": "cancelled"})
        return FunctionSchema(name=name, description=name, properties={}, required=[], handler=handler)
    from test_local_words import Talk
    from test_turn_taking import Judge
    rig = rig_for("s3", tmp_path, judge=Judge(1.0), tools=[tool(name) for name in (*TOOLS.values(), "walk_straight", "cancel_task")], **kwargs)
    rig.local = rig.turns.wire.local = Talk({})
    rig.turns.wire.ears = rig.ears = Ears(rig, reads) if ears else None
    rig.turns.wire.consent, rig.over = rig.consent, over
    return rig


async def begin(rig, order=WALK, **say):
    rig.server.script[order] = [{"call": TOOLS[order]}]
    await rig.say(order, **say)
    await rig.quiet(2.8)
    assert rig.ran == [TOOLS[order]]
    if order == WAVE:  # the arm still waves while it says so
        await rig.robot_done()


async def hum(rig, seconds):
    """A motor or a fan without a pause, about 3 % of the person's voice. Nobody can read a word in it."""
    heard = type(rig.server).heard
    rig.server.heard = lambda pcm: heard(rig.server, np.where(np.frombuffer(bytes(pcm), np.int16) == 371, 0, np.frombuffer(bytes(pcm), np.int16)).tobytes())
    await rig.play(np.full(round(seconds / CHUNK_S) * CHUNK, 371))


# ---------------------------------------------------------------- the body stops
@pytest.mark.parametrize("order", TOOLS)
@pytest.mark.parametrize("words", ["dừng lại", "Đứng im!", "thôi", "đừng đi nữa mình sợ lắm"])
def test_the_words_stop_it_although_the_model_only_talks(order, words, tmp_path):
    async def story(rig):
        await begin(rig, order)
        said, rig.server.script[words] = len(rig.said), DULL
        await rig.say(words)
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.quiet(ACT)
        assert rig.ran == [TOOLS[order], "cancel_task"]
        assert len(rig.said) == said + 1 and rig.said[-1] in sayings.STOPPING
    run(rig_of(tmp_path), story)


@pytest.mark.parametrize("order", TOOLS)
def test_the_local_words_stop_it_when_the_servers_do_not_come(order, tmp_path):
    """At once: the model has not answered yet, and TEXT_S is not waited for."""
    async def story(rig):
        await begin(rig, order)
        said, rig.server.late, rig.server.paused = len(rig.said), [], True
        await rig.say("dừng lại")
        end = rig.now
        await rig.quiet(0.6)
        assert rig.ran == [TOOLS[order], "cancel_task"] and rig.ran_at[-1] - end < 0.5
        rig.server.release()
        await rig.quiet(LONG)
        assert rig.ran.count("cancel_task") == 1 and len(rig.said) == said + 1 and rig.said[-1] in sayings.STOPPING
        rig.unclean = True
    run(rig_of(tmp_path), story)


def test_words_and_model_together_stop_it_once(tmp_path):
    """The model hears the stop as well, and its call comes after the words have done it."""
    async def story(rig):
        await begin(rig)
        rig.server.script["dừng lại"], rig.server.think_s = [{"call": "cancel_task"}], 1.0
        await rig.say("dừng lại")
        await rig.quiet(3.0)
        assert rig.ran == ["approach_object", "cancel_task"] and rig.said[-1] in sayings.STOPPING and len(rig.said) == 1
    run(rig_of(tmp_path), story)


@pytest.mark.parametrize("words", ["bạn dừng lại chưa", "đừng dừng lại đi tiếp đi", "hôm nay mình không đi học", "ngưng nói đi", "dừng ở cái bàn", "xe dừng lại rồi"])
def test_these_words_are_left_to_the_model(words, tmp_path):
    async def story(rig):
        await begin(rig)
        await rig.say(words)
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.ran == ["approach_object"] and rig.server.asked[-1] == words
        rig.over.set()
        rig.unclean = True
    run(rig_of(tmp_path), story)


def test_nothing_runs_so_nothing_is_stopped(tmp_path):
    async def story(rig):
        rig.server.script["dừng lại"] = DULL
        await rig.say("dừng lại")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.ran == [] and rig.said == ["mình nghe nè"]
    run(rig_of(tmp_path), story)


@pytest.mark.parametrize("first, answer, tool", [
    ("tìm cái ghế đi", None, "find_and_point"), ("đi tới cái ghế", None, "approach_object"), ("quay trái đi", None, "turn_view"),
    ("đi thẳng nửa mét", "ừ trống rồi", "walk_straight"), ("quay một vòng đi", "ừ quay đi", "turn_circle")])
def test_the_consent_knows_every_task_that_runs(first, answer, tool):
    """Also a walk and a circle, which begin with the yes to a question. "Thôi" to the question itself stops nothing."""
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    consent, seen = CameraConsent(local_turns=True), []

    async def handler(params):
        seen.append((consent.body_runs, consent.stops_body("dừng lại")))
        await params.result_callback({"status": "completed"})
    gated = consent.gate([FunctionSchema(name=tool, description="", properties={}, required=[], handler=handler)])[0].handler

    async def call(words):
        out = []

        async def result(value, **_):
            out.append(value)
        consent.open_turn()
        consent.observe(words, words)
        await gated(types.SimpleNamespace(arguments={"query": "ghế"} if "ghế" in words else {}, result_callback=result))
        return out[-1]

    async def story():
        assert not consent.stops_body("dừng lại")
        asked = await call(first)
        if answer:
            assert not seen and not consent.stops_body("thôi")
            consent.note_assistant(asked["answer"])
            await call(answer)
        assert seen == [(True, True)] and not consent.body_runs
    asyncio.run(story())


# ---------------------------------------------------------------- as faint as the room
def test_a_faint_voice_takes_the_order_back(tmp_path):
    """Read here at once; the server hears the whole sentence once more, and nothing begins."""
    async def story(rig):
        rig.turns.worn = True
        rig.server.script[WALK] = [{"call": "approach_object"}]
        await rig.say(WALK, level=11000)
        await rig.quiet(1.0)
        await rig.say("à thôi đừng", level=370)
        await rig.quiet(ACT)
        assert rig.ran == [] and users(rig) == [f"{WALK} à thôi đừng"]
    run(rig_of(tmp_path), story)


@pytest.mark.parametrize("ears", [True, False])
@pytest.mark.parametrize("words", ["", "hai người khác nói chuyện", "tìm cái bàn đi", "ừ đúng rồi", "Rồi, mình dừng liền."])
def test_a_faint_sound_after_an_order_changes_nothing_else(words, ears, tmp_path):
    """The room, a motor, people beside it and the echo of the robot: the order was asked once, and it runs once."""
    async def story(rig):
        rig.turns.worn = True
        rig.server.script[WALK] = [{"call": "approach_object"}]
        await rig.say(WALK, level=11000)
        end = rig.now
        await rig.quiet(0.8)
        await rig.say(words, 0.5, level=370)
        await rig.quiet(1.5)
        assert rig.ran == ["approach_object"] and rig.ran_at[0] - end < 1.95
        assert rig.server.asked == [WALK] and users(rig) == [WALK]
        rig.over.set()
        rig.unclean = True
    run(rig_of(tmp_path, ears=ears), story)


@pytest.mark.parametrize("ears", [True, False])
def test_a_motor_that_never_pauses_holds_an_order_up_once(ears, tmp_path):
    async def story(rig):
        rig.turns.worn = True
        rig.server.script[WALK] = [{"call": "approach_object"}]
        await rig.say(WALK, level=11000)
        end = rig.now
        await hum(rig, 6.0)
        assert rig.ran == ["approach_object"] and rig.ran_at[0] - end < 2.2
        assert rig.server.asked == [WALK] and users(rig) == [WALK]
        rig.over.set()
        rig.unclean = True
    run(rig_of(tmp_path, ears=ears), story)


def test_noise_without_words_never_goes_to_the_server(tmp_path):
    async def story(rig):
        rig.turns.worn = True
        await begin(rig, level=11000)
        commits = rig.server.sent_kinds().count("input_audio_buffer.commit")
        await hum(rig, 5.0)
        await rig.quiet(0.5)
        assert rig.server.sent_kinds().count("input_audio_buffer.commit") == commits and "" in rig.ears.asked
        rig.over.set()
        rig.unclean = True
    run(rig_of(tmp_path), story)


@pytest.mark.parametrize("ears", [True, False])
@pytest.mark.parametrize("words, stops", [("dừng lại", True), ("à thôi đừng", True), ("tìm cái bàn đi", False), ("kể chuyện đi", False)])
def test_a_faint_voice_while_it_walks(words, stops, ears, tmp_path):
    async def story(rig):
        rig.turns.worn = True
        await begin(rig, level=11000)
        asked = len(rig.server.asked)
        await rig.say(words, level=370)
        await rig.quiet(1.0)
        assert rig.ran == ["approach_object", *(["cancel_task"] if stops else [])]
        if stops:
            await rig.robot_done()  # one sentence, from the result of the walk
            assert len(rig.said) == 1
        else:
            assert len(rig.server.asked) == asked and rig.said == [] and users(rig) == [WALK]
            rig.over.set()
            rig.unclean = True
    run(rig_of(tmp_path, ears=ears), story)


def test_a_faint_voice_while_nothing_moves_is_not_examined(tmp_path):
    async def story(rig):
        rig.turns.worn = True
        await rig.say("chào bạn", level=11000)
        await rig.quiet(0.8)
        read = len(rig.ears.asked)
        await rig.say("dừng lại", level=370)
        await rig.quiet(LONG)
        assert len(rig.ears.asked) == read and users(rig) == ["chào bạn"]
        rig.unclean = True
    run(rig_of(tmp_path), story)


# ---------------------------------------------------------------- the server's words are late
def late_words(tmp_path, monkeypatch, wait_s):
    monkeypatch.setattr(turn_wire, "TEXT_S", 0.3)
    monkeypatch.setattr(waiting, "THINKS", True)
    monkeypatch.setattr(waiting, "LONG_S", 30.0)
    rig = kb002_rig(tmp_path, slow(wait_s))
    rig.ears = rig.turns.wire.ears = Ears(rig)
    rig.turns.wire.consent = rig.consent
    rig.server.late = []
    return rig


def test_a_sentence_about_thinking_comes_on_the_local_words(tmp_path, monkeypatch):
    async def story(rig):
        rig.chunk_wait_s = 0.035
        assert not rig.turns.wire.answer_due()
        await rig.say(WHY)
        end = rig.now
        await until_said(rig, 1)
        assert rig.turns.wire.answer_due()        # the head stays on the person, see gaze.py
        assert rig.said[0] in THOUGHTS["talk"] and rig.now - end < 2.0 and rig.turns.wire.current.text is None
        await until_said(rig, 2)
        rig.server.release()
        await rig.robot_done()
        assert rig.said[1:] == [REPLY] and rig.ran == [] and not rig.turns.wire.answer_due()
    go(late_words(tmp_path, monkeypatch, 2.5), story)


@pytest.mark.parametrize("wrong", [False, True])
def test_the_whole_chain_with_late_words(wrong, tmp_path, monkeypatch):
    """Words read here (perhaps not quite right), a sentence about thinking, the small motion for it, and then the person says "dừng lại" over it."""
    async def story(rig):
        wire = rig.turns.wire
        await talking(rig, sound_s=2.0)
        rig.server.script["dừng lại"] = DULL
        await rig.say(WHY)
        await robot_talks(rig)
        assert rig.said[0] in THOUGHTS["talk"] and wire.manner() == "think" and wire.current.text is None
        await rig.quiet(0.9)  # sooner it would be the same sentence going on
        await rig.say("dừng lại")
        rig.server.release()
        await rig.quiet(LONG)
        assert wire.manner() != "think" and rig.ran == []
        await until_said(rig, 2)
        await rig.quiet(2.0)
        assert REPLY not in rig.said
        kept = [m["content"] for _, turn in rig.local._core._turns for m in turn]
        assert None not in kept and kept[:4] == [read, "...", "dừng lại", DULL[0]["say"]]
    read = "vì sao bầu trời lại xanh như thế" if wrong else WHY
    rig = late_words(tmp_path, monkeypatch, 4.0)
    rig.ears.reads[WHY] = read
    go(rig, story)


def test_nothing_unknown_goes_into_the_memory():
    async def story():
        kept = []
        wire = turn_wire.TurnWire(types.SimpleNamespace(send_client_event=lambda event: asyncio.sleep(0)))
        wire.local = types.SimpleNamespace(unanswered=kept.append)
        for heard, text in ((None, None), ("bạn khoẻ không", None), ("bạn khoẻ", "bạn khoẻ không")):
            turn = turn_wire.Turn(heard_here=heard, text=text, thinking=waiting.Thinking("talk"))
            turn.thinking.count = 1
            await wire.withdraw(turn, question=False)
        assert kept == ["bạn khoẻ không"] * 2
        wire.reset()
    asyncio.run(story())


def test_the_robot_never_stops_itself():
    from hb_voice import lines
    ours = [*sayings.PREPARED, *lines.load("nghe_an", sayings.PREPARED).lines(sayings.PREPARED)]
    assert [line for line in ours if movement.stops(line) or movement.stops(" ".join(re.findall(r"\w+", line)))] == []
