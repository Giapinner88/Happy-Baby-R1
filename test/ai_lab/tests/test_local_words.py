"""The words that the robot reads itself, beside those of the server: what they may do, what they may not, and every order of arrival."""
import asyncio
import hashlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import Slow  # noqa: E402
from test_turn_taking import ACT, Judge, rig_for, run  # noqa: E402
from hb_voice import local_words, turn_wire  # noqa: E402
from hb_voice.local_words import LocalWords, same_meaning, same_words  # noqa: E402
from hb_voice.turn_taking import STRUCTURES, TurnTaker  # noqa: E402
from hb_voice.turn_wire import Turn  # noqa: E402

SUM, WHOLE = "mười tám nhân mười tám", "mười tám nhân mười tám bằng bao nhiêu"
WALK = "đi tới cái ly"
LONG = 1.6  # the model says "not finished", so only words end a turn sooner than this


class Ears(LocalWords):
    """Reads what the test says that it reads, `wait_s` after it was asked."""

    def __init__(self, rig, reads=None, wait_s=0.0):
        super().__init__(reader=object())
        self.rig, self.reads, self.wait_s, self.asked = rig, reads or {}, wait_s, []

    def read(self, audio, wanted, done):
        said = self.rig.server.heard(audio)
        self.asked.append(said)
        asyncio.get_running_loop().call_later(self.wait_s, lambda: wanted() and done(self.reads.get(said, said), 5.0))

    async def words(self, audio):
        said = self.rig.server.heard(audio)
        return self.reads.get(said, said)


class Talk(Slow):
    """KB002 that knows which words are talk."""
    order = staticmethod(lambda text: None)

    def ready(self):
        pass

    def is_talk(self, text):
        return text in self.answers


def rig_with(tmp_path, answers=None, reads=None, *, wait_s=0.0, local=None, verdict=0.1):
    rig = rig_for("s3", tmp_path, judge=Judge(verdict))
    rig.local = rig.turns.wire.local = local or Talk(answers or {})
    rig.ears = rig.turns.wire.ears = Ears(rig, reads, wait_s)
    rig.turns.wire.consent = rig.consent
    rig.turns.wire.silence_s = lambda: rig.turns._silence_s
    return rig


# ---------------------------------------------------------------- the end of a turn
def waits(verdict=0.3, prepared=1, **turn):
    judge = SimpleNamespace(threshold=0.52, after_s=0.5, is_duplex=True)
    taker = TurnTaker(STRUCTURES["s3"], SimpleNamespace(), judge=judge, detector=SimpleNamespace(reset=lambda: None, close=lambda: None))
    taker._turn, taker._asked, taker._verdict = Turn(prepared=prepared, **turn), True, verdict
    try:
        return taker._ended_at_s(), taker._action_silence_s()
    finally:
        taker.close()


def test_the_waits_are_those_of_the_servers_words():
    assert waits(local_text=WHOLE)[0] == waits(text=WHOLE)[0] == 0.55
    assert waits(text="tìm cái ghế đi")[0] == 0.85
    assert waits(local_text=SUM)[0] == waits(text=SUM)[0] == 1.1
    assert waits(local_text="mười tám nhân")[0] == waits(local_text="")[0] == waits()[0] == 1.3
    assert waits(local_text=WHOLE, prepared=3)[0] == waits(text=WHOLE, prepared=3)[0] == 2.4


def test_the_servers_words_count_as_soon_as_they_are_there():
    assert waits(text=SUM, local_text=WHOLE)[0] == 1.1
    assert waits(text=WHOLE, local_text="mười tám nhân")[0] == 0.55
    assert waits(text="", local_text=WHOLE)[0] == 1.3


def test_no_tool_begins_sooner():
    assert waits(text="tìm cái ghế đi")[1] == 1.5
    assert waits(local_text="tìm cái ghế đi")[1] == 2.5


def test_local_words_end_the_turn_before_the_servers_are_there(tmp_path):
    async def story(rig):
        rig.server.late = []
        await rig.say(WHOLE)
        await rig.quiet(0.45)
        assert not rig.turns.wire.current.confirmed
        await rig.quiet(0.2)
        assert rig.turns.wire.current.confirmed and rig.turns.wire.current.text is None and rig.said == []
        rig.server.release()
        await rig.quiet(0.1)
        await rig.robot_done()
        assert rig.said == ["324"] and rig.local.asked == [WHOLE] and rig.server.asked == []
    run(rig_with(tmp_path, {WHOLE: "324"}), story)


def test_servers_words_that_may_go_on_open_the_turn_again(tmp_path):
    async def story(rig):
        rig.server.late = []
        await rig.say(SUM)
        await rig.quiet(0.9)
        turn = rig.turns.wire.current
        assert turn.confirmed
        rig.server.release()
        await rig.settle()
        assert not turn.confirmed and rig.said == [] and rig.tts.got == []
        await rig.quiet(0.1)
        assert not turn.confirmed
        await rig.quiet(0.2)
        assert turn.confirmed
        await rig.robot_done()
        assert rig.said == ["324"] and rig.opened == 1
    run(rig_with(tmp_path, {SUM: "324"}, {SUM: WHOLE}), story)


def test_and_then_the_person_goes_on_in_the_same_turn(tmp_path):
    async def story(rig):
        rig.server.late = []
        await rig.say(SUM)
        await rig.quiet(0.9)
        rig.server.release()
        await rig.settle()
        await rig.say("cộng năm")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["329"] and rig.transcripts == [f"{SUM} cộng năm"]
        assert rig.server.conversation == [("user", f"{SUM} cộng năm"), ("assistant", "329")]
    run(rig_with(tmp_path, {SUM: "324", f"{SUM} cộng năm": "329"}, {SUM: WHOLE}), story)


def test_a_turn_whose_answer_is_out_is_not_opened_again():
    wire = turn_wire.TurnWire(SimpleNamespace())
    for state in ({"spoken": True}, {"acted": True}, {"final": True}, {"taken": True}, {"refused": True}):
        turn = Turn(confirmed=True)
        for name, value in state.items():
            setattr(turn, name, value)
        assert not wire.reopen(turn) and turn.confirmed
    turn = Turn(confirmed=True)
    wire._asks = [turn_wire._Ask(turn, "a", voiced=True)]
    assert not wire.reopen(turn)
    wire._asks = []
    assert wire.reopen(turn) and not turn.confirmed


def test_the_person_goes_on_before_the_sound_is_read(tmp_path):
    """What is read of half a sentence does not count for the whole one."""
    async def story(rig):
        rig.server.late = []
        await rig.say(WHOLE)
        await rig.quiet(0.4)
        await rig.say("và")
        await rig.settle(0.15)
        assert rig.turns.wire.current.local_text is None
        rig.ears.wait_s = 0
        await rig.quiet(1.0)
        assert rig.turns.wire.current.local_text == f"{WHOLE} và" and not rig.turns.wire.current.confirmed
        rig.server.release()
        rig.unclean = True
    run(rig_with(tmp_path, wait_s=0.1), story)


def test_nothing_is_read_while_the_person_speaks(tmp_path):
    async def story(rig):
        await rig.say("một câu chuyện rất dài", 6.0)
        assert rig.server.sent_kinds().count("input_audio_buffer.commit") == 1 and rig.ears.asked == []
        await rig.quiet(LONG)
        assert rig.ears.asked == ["một câu chuyện rất dài"]
        await rig.robot_done()
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- the server's words do not come
@pytest.fixture
def soon(monkeypatch):
    monkeypatch.setattr(turn_wire, "TEXT_S", 0.1)


@pytest.mark.parametrize("server", ["bạn khoẻ không", "bạn khoẻ không thế", "tìm giúp mình cái ghế", "chào bạn đi"])
def test_kb002_answers_the_local_words_and_nobody_answers_twice(server, tmp_path, soon):
    async def line(tool):
        return "Ok, có liền nha!"

    async def story(rig):
        rig.turns.wire.order_line, rig.local.order = line, lambda text: "find_and_point" if "tìm" in text else None
        rig.server.late = []
        await rig.say(server)
        await rig.quiet(LONG)
        await rig.until(lambda: rig.said)
        rig.server.release()
        await rig.robot_done()
        await rig.quiet(ACT)
        assert rig.said == ["Khoẻ!"] and rig.server.asked == [] and rig.ran == []
        assert rig.local.asked == ["bạn khoẻ không"]
    run(rig_with(tmp_path, {"bạn khoẻ không": "Khoẻ!"}, {server: "bạn khoẻ không"}), story)


def test_later_words_win_while_nothing_was_said(tmp_path, soon):
    async def story(rig):
        rig.server.late = []
        await rig.say("bạn thích màu gì")
        await rig.quiet(0.4)
        await rig.until(lambda: rig.local.asked)
        rig.server.release()
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.local.asked == ["bạn khoẻ không", "bạn thích màu gì"] and rig.local.log == ["undo"]
        assert rig.said == ["Xanh!"] and rig.server.asked == []
        assert rig.server.conversation == [("user", "bạn thích màu gì"), ("assistant", "Xanh!")]
    run(rig_with(tmp_path, {"bạn khoẻ không": "Khoẻ!", "bạn thích màu gì": "Xanh!"}, {"bạn thích màu gì": "bạn khoẻ không"}), story)


def test_the_same_words_do_not_ask_kb002_again(tmp_path, soon):
    async def story(rig):
        rig.server.late = []
        await rig.say("bạn khoẻ không")
        await rig.quiet(0.6)
        await rig.until(lambda: rig.local.asked)
        rig.server.release()
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.local.asked == ["bạn khoẻ không"] and rig.said == ["Khoẻ!"] and rig.server.asked == []
    run(rig_with(tmp_path, {"bạn khoẻ không": "Khoẻ!"}), story)


def test_the_answer_to_a_quiet_turn_waits_for_the_servers_words(tmp_path, soon):
    async def story(rig):
        rig.turns.worn = True
        rig.server.late = []
        await rig.say("bạn thích màu gì", level=1000)
        await rig.quiet(LONG)
        await rig.until(lambda: rig.local.asked)
        await rig.settle(0.05)
        assert rig.turns.wire.current.await_text and rig.said == []
        rig.server.release()
        await rig.robot_done()
        assert rig.said == ["Xanh!"] and rig.server.asked == []
    run(rig_with(tmp_path, {"bạn khoẻ không": "Khoẻ!", "bạn thích màu gì": "Xanh!"}, {"bạn thích màu gì": "bạn khoẻ không"}), story)


def test_an_order_long_after_that_answer_is_not_taken(tmp_path, soon, monkeypatch):
    monkeypatch.setattr(turn_wire, "QUEUED_S", 0.0)

    async def line(tool):
        return "Ok, có liền nha!"

    async def story(rig):
        rig.turns.wire.order_line, rig.local.order = line, lambda text: "find_and_point"
        rig.server.late = []
        await rig.say("tìm giúp mình cái ghế")
        await rig.quiet(LONG)
        await rig.robot_done()
        rig.server.release()
        await rig.quiet(ACT)
        assert rig.said == ["Khoẻ!"] and rig.server.asked == rig.ran == []
    run(rig_with(tmp_path, {"bạn khoẻ không": "Khoẻ!"}, {"tìm giúp mình cái ghế": "bạn khoẻ không"}), story)


@pytest.mark.parametrize("words", ["không", "ừ", WHOLE, "có 3 con mèo không"])
def test_single_words_and_numbers_are_left_to_the_server(words, tmp_path, soon):
    async def story(rig):
        rig.server.late = []
        await rig.say(words)
        await rig.quiet(LONG)
        await rig.until(lambda: rig.server.asked)
        rig.server.release()
        await rig.robot_done()
        assert rig.local.asked == [] and rig.said == [f"trả lời: {words}"]
    run(rig_with(tmp_path, {words: "Sai!"}), story)


def test_local_words_start_no_walk(tmp_path, soon):
    async def story(rig):
        rig.server.script[WALK] = [{"call": "approach_object"}]
        rig.server.late = []
        await rig.say(WALK)
        await rig.quiet(3.0)
        assert rig.turns.wire.current.local_text == WALK and rig.ran == []
        rig.server.release()
        await rig.until(lambda: rig.ran)
        await rig.robot_done()
        assert rig.ran == ["approach_object"]
    run(rig_with(tmp_path), story)


def test_local_words_are_no_yes_to_a_walk(tmp_path, soon, monkeypatch):
    """The robot has asked whether it may walk: neither KB002 nor a tool gets the local "được rồi đi đi"."""
    async def story(rig):
        monkeypatch.setattr(type(rig.consent), "expects_move", property(lambda self: True))
        rig.server.script["được rồi đi đi"] = [{"call": "approach_object"}]
        rig.server.late = []
        await rig.say("được rồi đi đi")
        await rig.quiet(3.0)
        assert rig.local.asked == [] and rig.ran == [] and rig.transcripts == [] and rig.server.asked == ["được rồi đi đi"]
        rig.unclean = True
    run(rig_with(tmp_path, {"được rồi đi đi": "Sai!"}), story)


@pytest.mark.parametrize("server", ["dừng lại", "đứng lại", "kể chuyện đi"])
def test_a_local_stop_is_enough_and_runs_once(server, tmp_path, soon):
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script[WALK] = [{"call": "approach_object"}]
        await rig.say(WALK)
        await rig.quiet(2.8)
        assert rig.ran == ["approach_object"]
        rig.server.late, rig.server.paused = [], True
        await rig.say(server)
        await rig.quiet(0.5)
        await rig.until(lambda: "cancel_task" in rig.ran)
        rig.server.release()
        await rig.quiet(LONG)
        assert rig.ran == ["approach_object", "cancel_task"]  # the task is the walk itself, nobody has said that something moves
        rig.tool_wait.set()
        rig.unclean = True
    run(rig_with(tmp_path, reads={server: "dừng lại"}), story)


def test_nothing_read_here_leaves_the_turn_as_it_was(tmp_path, soon):
    async def story(rig):
        rig.server.late = []
        rig.ears.read = lambda *_: None
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.until(lambda: rig.server.asked)
        rig.server.release()
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"] and rig.local.asked == []
    run(rig_with(tmp_path, {"chào bạn": "Chào!"}), story)


def test_somebody_who_interrupts_gets_a_reading_of_their_own(tmp_path):
    """The reading of the turn before may end now, but it belongs to that turn."""
    async def go():
        done = []
        wire = turn_wire.TurnWire(SimpleNamespace(send_client_event=lambda event: asyncio.sleep(0)))
        wire.on, wire.ears = True, SimpleNamespace(read=lambda audio, wanted, then: done.append((wanted, then)), compare=lambda *_: "")
        first, second = Turn(audio=bytearray(9600)), Turn(audio=bytearray(9600))
        await wire.ask(first)
        await wire.ask(second)
        done[0][1]("chào bạn", 1.0)
        assert (first.local_text, second.local_text) == ("chào bạn", None)
        await wire.withdraw(second, question=True)
        assert not done[1][0]()
        done[1][1]("muộn rồi", 1.0)
        assert second.local_text is None
        wire.reset()
    asyncio.run(go())


def test_the_line_of_the_times_says_both_and_no_words(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_wire, "LOG_AFTER_S", 0.01)
    lines = []

    async def story(rig):
        await rig.say(WHOLE)
        await rig.quiet(LONG)
        await rig.robot_done()
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
    rig = rig_with(tmp_path, {WHOLE: "324", "chào bạn": "Chào!"}, {"chào bạn": "tìm cái ghế"})
    write = turn_wire.logger.add(lambda message: lines.append(str(message)), filter=lambda record: "Turn times" in record["message"])
    try:
        run(rig, lambda rig: story(rig))
    finally:
        turn_wire.logger.remove(write)
    assert len(lines) == 2 and "local " in lines[0] and "words " in lines[0]
    assert "local text agrees, 1 of 1" in lines[0] and "local text differs, 1 of 2" in lines[1]
    assert not any(word in line for line in lines for word in ("mười", "chào", "ghế"))


# ---------------------------------------------------------------- the reader
def test_the_same_meaning():
    for one, two in (("18 nhân 18 bằng bao nhiêu?", WHOLE), ("Tìm cái ghế đi nhé!", "tìm cái ghế đi"), ("Bạn tên gì?", "bạn tên là gì"), ("", "")):
        assert same_meaning(one, two) and same_meaning(two, one)
    for one, two in (("18 nhân 18", "mười tám nhân tám"), ("tìm cái ghế đi", "tìm cái ghế đi đừng"), ("Đi tới cái ghế.", "tới cái bế"),
                     ("có", "không"), ("rẽ trái", "rẽ phải"), ("chào bạn", "")):
        assert not same_meaning(one, two)
    assert same_words("18 nhân 18?", SUM) and not same_words("bạn tên gì", "bạn tên là gì")


async def read(ears, seconds=1.0, wanted=lambda: True):
    out = []
    ears.read(bytes(int(48000 * seconds)), wanted, lambda *found: out.append(found))
    await asyncio.sleep(0.1)
    return out


def test_a_reader_that_fails_is_given_up_after_three_times():
    calls = []

    def broken(_):
        calls.append(1)
        raise RuntimeError("bug")

    async def go():
        ears = LocalWords(reader=broken)
        for _ in range(5):
            assert await read(ears) == []
        assert len(calls) == local_words.FAILURES and not ears.works
        ears.close()
    asyncio.run(go())


def test_what_is_not_wanted_or_too_long_is_not_read():
    async def go():
        ears = LocalWords(reader=lambda _: "chào")
        assert (await read(ears))[0][0] == "chào"
        assert await read(ears, wanted=lambda: False) == await read(ears, 0.1) == await read(ears, 16.0) == []
        ears.close()
        assert await read(ears) == [] and not ears.works
    asyncio.run(go())


def test_only_the_newest_of_those_that_wait_is_read():
    async def go():
        read_, out = [], []
        ears = LocalWords(reader=lambda audio: read_.append(len(audio)) or time.sleep(0.05) or "chào")
        for number in range(1, 5):
            ears.read(bytes(48000 * number), lambda: True, lambda text, ms, number=number: out.append(number))
        await asyncio.sleep(0.3)
        assert read_ == [48000, 48000 * 4] and out == [1, 4]
        ears.close()
    asyncio.run(go())


def test_a_reading_without_an_end_is_given_up(monkeypatch):
    monkeypatch.setattr(local_words, "HUNG_S", 0.05)

    async def go():
        ears = LocalWords(reader=lambda _: time.sleep(0.3))
        await read(ears)
        assert ears.works and await read(ears) == [] and not ears.works
    asyncio.run(go())


def test_the_event_loop_does_not_wait_for_it():
    async def go():
        ears, out, longest = LocalWords(reader=lambda _: time.sleep(0.3) or "chào"), [], 0.0
        ears.read(bytes(48000 * 10), lambda: True, lambda *found: out.append(found))
        while not out:
            began = time.monotonic()
            await asyncio.sleep(0.001)
            longest = max(longest, time.monotonic() - began)
        assert longest < 0.1
        ears.close()
    asyncio.run(go())


def test_missing_or_changed_files_say_so_and_nothing_else_changes(tmp_path):
    folder, sums = tmp_path / "zipformer-vi", tmp_path / "models.sha256"
    folder.mkdir()
    (folder / "tokens.txt").write_bytes(b"<blk> 0\n")
    sums.write_text(f"{hashlib.sha256(b'<blk> 0' + bytes([10])).hexdigest()}  zipformer-vi/tokens.txt\n")
    local_words.check(folder, sums)
    (folder / "tokens.txt").write_bytes(b"<blk> 1\n")
    with pytest.raises(ValueError, match="tokens.txt has the wrong SHA-256"):
        local_words.check(folder, sums)
    with pytest.raises(ValueError, match="names no file"):
        local_words.check(tmp_path / "another", sums)
    said = []

    async def go():
        ears = LocalWords(tmp_path / "nowhere" / "zipformer-vi")
        await ears.load()
        assert not ears.works and await read(ears) == []
        ears.close()
    write = local_words.logger.add(lambda message: said.append(str(message)))
    try:
        asyncio.run(go())
    finally:
        local_words.logger.remove(write)
    assert any("No local words" in line for line in said)


def test_two_samples_for_three():
    at = np.arange(24000) / 24000
    out = local_words._at_16k((np.sin(2 * np.pi * 440 * at) * 16384).astype("<i2").tobytes())
    assert len(out) == 16000 and np.abs(out[100:-100] - 0.5 * np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)[100:-100]).max() < 0.001


@pytest.mark.skipif(not (local_words.MODELS / local_words.NAME / "tokens.txt").exists(), reason="the model files are not in git")
def test_the_real_model_in_its_process_and_the_death_of_that_process():
    async def go():
        ears = LocalWords()
        await ears.load()
        got = asyncio.Event()
        ears.read(bytes(48000), lambda: True, lambda text, _: text == "" and got.set())
        await asyncio.wait_for(got.wait(), 10)
        next(iter(ears._pool._processes.values())).kill()
        await asyncio.sleep(0.3)
        for _ in range(4):
            assert await read(ears) == []
        assert not ears.works
        ears.close()
    asyncio.run(go())


# ---------------------------------------------------------------- the search
@pytest.mark.parametrize("ahead, said", [(1.0, "dừng"), (4.0, "rừng")])
def test_the_word_of_an_order_wins_when_it_is_nearly_as_likely(ahead, said):
    """A loud room makes "rừng" of "dừng". Whoever says "rừng" clearly is still understood."""
    reader = object.__new__(local_words.Reader)
    reader._tokens = {0: "<blk>", 1: "▁DỪNG", 2: "<unk>", 3: "▁RỪNG", 4: "▁CÂY", 5: "▁HOA"}
    reader._expected = reader._tree({"dừng": 1.5, "dừng thế này": 1.5})  # the second one has pieces that the model does not have
    reader._features = lambda samples: np.zeros((4, 80), np.float32)
    scores = np.array([[-9, 5 - ahead, -9, 5, -9, -9], [9, -9, -9, -9, -9, -9]], np.float32)
    reader._encoder = SimpleNamespace(run=lambda *_: (np.arange(2, dtype=np.float32).reshape(1, 2, 1), None))
    reader._decoder = SimpleNamespace(run=lambda _, given: (np.zeros((1, 4), np.float32),))
    reader._joiner = SimpleNamespace(run=lambda _, given: (scores[given["encoder_out"][:, 0].astype(int)],))
    assert reader(np.zeros(1600, np.float32)) == said
