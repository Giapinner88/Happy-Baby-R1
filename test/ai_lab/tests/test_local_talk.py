"""KB002 between the microphone and the Realtime model: what it answers, what it hands over, and that nobody answers twice."""
import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_turn_taking import ACT, LONG, MERGING, Judge, rig_for, run, users  # noqa: E402
from test_v3 import _fake_hier_llm  # noqa: E402
from hb_voice import local_talk, talk_models, turn_wire  # noqa: E402

SUM, NAME, ASK_NAME = "12 cộng 30 bằng mấy", "mình tên là Nam", "bạn nhớ tên mình không"


def dead(*_, **__):
    raise OSError("no Qwen")


chatty = _fake_hier_llm(domain="social", chat_reply="Nghe vui ghê, kể thêm đi bạn.")


def rig_with(tmp_path, llm=dead, name="s3", local=None, **kwargs):
    rig = rig_for(name, tmp_path, **kwargs)
    rig.local = rig.turns.wire.local = local or local_talk.LocalTalk(llm)
    return rig


class Slow:
    """Stands for KB002 while Qwen works: `answers` after `wait_s`."""
    wiped, call = False, None

    def __init__(self, answers, wait_s=0.0):
        self.answers, self.wait_s, self.asked, self.log = answers, wait_s, [], []

    async def answer(self, text, over):
        self.asked.append(text)
        await asyncio.sleep(self.wait_s)
        said = self.answers.get(text)
        if isinstance(said, Exception):
            raise said
        if said:
            await over.wait()
        return said, "test"

    def undo(self):
        self.log.append("undo")

    def heard(self, said, kept):
        self.log.append(("heard", kept))

    def note(self, question, answer):
        self.log.append(("note", question, answer))


# ---------------------------------------------------------------- who answers
@pytest.mark.parametrize("name", ["s1", "s2", "s3"])
def test_a_settled_answer_never_asks_the_server(name, tmp_path):
    async def story(rig):
        await rig.say(SUM)
        await rig.quiet(LONG)
        await rig.robot_done()
        assert len(rig.said) == 1 and "42" in rig.said[0]
        assert rig.server.asked == [] and rig.transcripts == [SUM]
        assert rig.server.conversation == [("user", SUM), ("assistant", rig.said[0])]
    run(rig_with(tmp_path, name=name), story)


def test_the_server_reads_what_kb002_said_and_the_other_way_round(tmp_path, monkeypatch):
    """Only the order goes to the server. Afterwards each side knows the whole talk."""
    monkeypatch.setattr(turn_wire, "ACTING_S", 0.0)

    async def story(rig):
        order = "đi tới cái ly"
        rig.server.script[order] = [{"call": "approach_object"}]
        for words in (SUM, order, NAME, ASK_NAME):
            await rig.say(words)
            await rig.quiet(ACT if words == order else LONG)
            await rig.robot_done()
        assert set(rig.server.asked) == {order} and rig.ran == ["approach_object"] and rig.said[1] == "xong việc"
        assert "Nam" in rig.said[3]
        assert users(rig) == [SUM, order, NAME, ASK_NAME]
        assert {"role": "assistant", "content": "xong việc"} in rig.local._core.history
    run(rig_with(tmp_path), story)


def test_a_tale_is_told_without_the_server_and_without_a_model(tmp_path):
    async def story(rig):
        await rig.say("kể chuyện đi")
        await rig.quiet(LONG)
        await rig.robot_done()
        tales = [tale for kind in rig.local._core.tales._all.values() for tale in kind]
        assert len(rig.said) == 1 and any(rig.said[0].endswith(tale) for tale in tales) and rig.server.asked == []
    run(rig_with(tmp_path), story)


@pytest.mark.parametrize("order,tool", [("đi tới cái ly", "approach_object"), ("tìm giúp mình cái ghế", "find_and_point"),
                                        ("vẫy tay đi", "perform_gesture"), ("nhìn xem đây là gì", "inspect_camera")])
def test_an_order_is_handed_over_and_runs_once(order, tool, tmp_path):
    async def story(rig):
        rig.server.script[order] = [{"call": tool}]
        await rig.say(order)
        await rig.quiet(ACT)
        await rig.robot_done()
        assert rig.ran == [tool] and rig.said == ["xong việc"] and rig.server.asked[0] == order
    run(rig_with(tmp_path), story)


def test_small_talk_from_qwen_is_spoken(tmp_path):
    async def story(rig):
        await rig.say("hôm nay mình vui lắm")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["Nghe vui ghê, kể thêm đi bạn."] and rig.server.asked == []
    run(rig_with(tmp_path, chatty), story)


def harmless(said):
    """A stock sentence: something is said, and it claims no act and no blindness."""
    words = local_talk.router.normal(said or "")
    return bool(words) and not local_talk._CLAIMS.search(words) and not local_talk._BLIND.search(words)


def test_without_a_model_kb002_says_a_stock_sentence_and_the_model_is_left_alone_for_a_while():
    calls = []

    def broken(*_, **__):
        calls.append(1)
        raise OSError
    talk = local_talk.LocalTalk(talk_models.Models(("qwen", broken)))

    async def go():
        over = asyncio.Event()
        over.set()
        said = [(await talk.answer("hôm nay mình vui lắm", over))[0] for _ in range(5)]
        assert all(map(harmless, said)) and len(set(said)) > 1     # not the same words each time
        assert len(calls) == 1
        assert "42" in (await talk.answer(SUM, over))[0]
    asyncio.run(go())


def test_a_slow_qwen_costs_no_more_than_the_budget():
    talk = local_talk.LocalTalk(lambda *a, **k: time.sleep(1.0), budget_s=0.2)

    async def go():
        over = asyncio.Event()
        over.set()
        began = time.monotonic()
        assert harmless((await talk.answer("hôm nay mình vui lắm", over))[0])
        assert time.monotonic() - began < 0.6
    asyncio.run(go())


@pytest.mark.parametrize("answers", [{}, {"chào bạn": RuntimeError("bug")}])
def test_a_handover_or_a_bug_leaves_one_answer(answers, tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"] and rig.server.asked == ["chào bạn"]
        assert ("note", "chào bạn", "trả lời: chào bạn") in rig.local.log
    run(rig_with(tmp_path, local=Slow(answers)), story)


def test_no_transcript_from_the_server_is_not_waited_for_long(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_wire, "TEXT_S", 0.1)

    async def story(rig):
        rig.server.late = []
        await rig.say("chào bạn")
        await rig.quiet(LONG)
        await rig.until(lambda: rig.server.asked)
        rig.server.release()
        await rig.robot_done()
        assert rig.said == ["trả lời: chào bạn"] and rig.local.asked == []
    run(rig_with(tmp_path, local=Slow({"chào bạn": "Chào!"})), story)


# ---------------------------------------------------------------- the person goes on, or interrupts
def test_a_pause_does_not_let_kb002_speak_or_remember(tmp_path):
    async def story(rig):
        await rig.say(NAME)
        await rig.quiet(0.5)
        assert rig.said == [] and rig.tts.got == [] and rig.local._core.memory.facts() == {}
        await rig.say("kể chuyện đi")
        await rig.quiet(1.6)
        await rig.robot_done()
        whole = f"{NAME} kể chuyện đi"
        assert users(rig) == [whole] and len(rig.said) == 1 and rig.server.asked == []     # one answer, to the whole sentence
        assert rig.local._core.history[-2:] == [{"role": "user", "content": whole}, {"role": "assistant", "content": rig.said[0]}]
    run(rig_with(tmp_path, judge=Judge(0.1)), story)


@pytest.mark.parametrize("name", MERGING)
def test_speech_while_qwen_works_drops_the_try(name, tmp_path):
    async def story(rig):
        await rig.say("chào bạn")
        await rig.quiet(0.8)
        assert rig.local.asked == ["chào bạn"] and rig.said == []
        rig.local.wait_s = 0
        await rig.say("khoẻ không")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert users(rig) == ["chào bạn khoẻ không"] and rig.said == ["Khoẻ!"] and rig.server.asked == []
        assert "undo" in rig.local.log
    run(rig_with(tmp_path, name=name, local=Slow({"chào bạn": "Chào!", "chào bạn khoẻ không": "Khoẻ!"}, 5)), story)


@pytest.mark.parametrize("name", MERGING)
def test_an_unheard_answer_is_taken_back_on_both_sides(name, tmp_path):
    async def story(rig):
        rig.tts.free.clear()
        await rig.say("chào bạn")
        await rig.quiet(0.9)
        assert rig.tts.got == ["Chào!"]
        await rig.say("khoẻ không")
        rig.tts.free.set()
        await rig.quiet(LONG)
        await rig.robot_done()
        assert rig.said == ["Khoẻ!"] and rig.local.log.count("undo") >= 1
        assert rig.server.conversation == [("user", "chào bạn khoẻ không"), ("assistant", "Khoẻ!")]
    run(rig_with(tmp_path, name=name, local=Slow({"chào bạn": "Chào!", "chào bạn khoẻ không": "Khoẻ!"})), story)


def test_undo_and_heard_change_what_kb002_remembers():
    talk = local_talk.LocalTalk(dead)

    async def go():
        over = asyncio.Event()
        over.set()
        await talk.answer(SUM, over)
        before = talk._core.history
        said, _ = await talk.answer("5 cộng 6 bằng mấy", over)
        talk.undo()
        assert talk._core.history == before
        talk.note("kể chuyện đi", "Ngày xưa có một con mèo. Bạn thích không?")
        talk.heard("Ngày xưa có một con mèo. Bạn thích không?", "Ngày xưa")
        assert talk._core.history[-1]["content"] == "Ngày xưa"
        talk.undo()
        assert talk._core.history == before and not talk._cloud_asked
    asyncio.run(go())


# ---------------------------------------------------------------- while the robot does something
@pytest.mark.parametrize("words", ["dừng lại", SUM])
def test_while_a_tool_runs_everything_goes_straight_to_the_server(words, tmp_path):
    async def story(rig):
        rig.tool_wait = asyncio.Event()
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        rig.server.script["dừng lại"] = [{"call": "cancel_task"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        assert rig.ran == ["approach_object"]
        await rig.say(words)
        await rig.quiet(LONG)
        assert rig.local.asked == ["đi tới cái ly"] and words in rig.server.asked
        assert ("cancel_task" in rig.ran) == (words == "dừng lại")
        rig.tool_wait.set()
        rig.unclean = True
    run(rig_with(tmp_path, local=Slow({})), story)


def test_kb002_is_back_some_time_after_the_task(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_wire, "ACTING_S", 0.0)

    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        await rig.say("đi tới cái ly")
        await rig.quiet(ACT)
        await rig.robot_done()
        await rig.say(SUM)
        await rig.quiet(LONG)
        await rig.robot_done()
        assert "42" in rig.said[-1]
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- privacy
def test_forget_me_empties_the_server_as_well(tmp_path):
    async def story(rig):
        for words in (NAME, "kể chuyện đi", "quên tên mình đi"):
            await rig.say(words)
            await rig.quiet(LONG)
            await rig.robot_done()
        assert rig.server.conversation == [("assistant", rig.said[-1])]
        assert not rig.local._core.memory.facts().get("name")
        rig.unclean = True
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- push-to-talk
async def press(rig, words):
    await rig.set_gate(coordinator_mic=True, ptt=True)
    await rig.say(words)
    await rig.set_gate(coordinator_mic=False, ptt=False)


def test_push_to_talk_asks_kb002_first(tmp_path):
    async def story(rig):
        rig.server.script["đi tới cái ly"] = [{"call": "approach_object"}]
        for number, words in enumerate((SUM, "kể chuyện đi", "đi tới cái ly"), 1):
            await press(rig, words)
            await rig.until(lambda: len(rig.said) == number)
            await rig.settle(0.1)
        assert "42" in rig.said[0] and len(rig.said[1]) > 60 and rig.said[2:] == ["xong việc"]     # the second is a tale
        assert rig.ran == ["approach_object"] and rig.server.asked == ["đi tới cái ly"] * 2  # only the order and its result
        assert {"role": "assistant", "content": rig.said[1]} in rig.local._core.history
        assert rig.turns.wire._running == {} and rig.turns.wire.acting
    run(rig_with(tmp_path), story, hands_free=False)


def test_a_new_press_drops_the_question_kb002_still_has(tmp_path):
    async def story(rig):
        await press(rig, "chào bạn")
        await rig.until(lambda: rig.local.asked == ["chào bạn"])
        rig.local.wait_s = 0
        await press(rig, "khoẻ không")
        await rig.until(lambda: rig.said)
        await rig.settle(0.1)
        assert rig.said == ["Khoẻ!"] and rig.server.asked == []
    run(rig_with(tmp_path, local=Slow({"chào bạn": "Chào!", "khoẻ không": "Khoẻ!"}, 5)), story, hands_free=False)


# ---------------------------------------------------------------- what may be answered here
@pytest.mark.parametrize("words", [
    "dừng lại", "đứng lại ngay", "đi tới cái ghế", "tìm giúp mình cái laptop", "vẫy tay chào đi", "nhìn xem có gì", "có mấy người ở đây",
    "cái ghế cách bao xa", "chỉ cho mình cái cửa",
    "không tìm nữa đâu", "thôi không cần nữa", "đi theo mình nhé", "vậy gật đầu hai lần thật đi", "có bé bị ngã không đứng dậy được", "chụp ảnh cho mình đi", "đọc chữ trên bảng", "lại đây với mình"])
def test_kb002_leaves_these_alone(words):
    async def go():
        over = asyncio.Event()
        over.set()
        said, why = await local_talk.LocalTalk(chatty).answer(words, over)
        assert said is None, (said, why)
    asyncio.run(go())


@pytest.mark.parametrize("words", ["kể chuyện cổ tích đi", "thủ đô nước Pháp là gì", "vì sao trời xanh", "tiếng Nhật nói cảm ơn thế nào"])
def test_kb002_answers_all_talk_itself(words):
    async def go():
        over = asyncio.Event()
        over.set()
        said, why = await local_talk.LocalTalk(chatty).answer(words, over)
        assert said and why in ("story", "chat"), (said, why)
    asyncio.run(go())


@pytest.mark.parametrize("claim", ["Mình gật đầu hai lần rồi.", "Mình đã chỉ vào tấm bảng đó rồi.", "Mình sẽ dẫn bạn đến bàn hoa ngay.",
                                   "Mình đang tìm cho bạn đây.", "Mình chụp lại nón cho bạn nhé.", "Mình không nhìn thấy áo bạn."])
def test_qwen_may_not_claim_an_act_or_blindness(claim):
    llm = _fake_hier_llm(domain="social", chat_reply=claim)

    async def go():
        over = asyncio.Event()
        over.set()
        said, why = await local_talk.LocalTalk(llm).answer("hôm nay mình vui lắm", over)
        assert said != claim and claim not in said and harmless(said), (said, why)   # a stock sentence instead
    asyncio.run(go())


def test_only_a_short_reply_to_a_question_of_the_server_goes_back_to_it(monkeypatch):
    talk = local_talk.LocalTalk(chatty)
    question = "Bạn muốn mình nhìn thử không?"

    async def go():
        over = asyncio.Event()
        over.set()
        talk.note("nhìn xem có gì", "Mình thấy một cái ghế.")
        assert (await talk.answer("hôm nay mình vui lắm", over))[0]     # it asked nothing: KB002 goes on
        talk.note("đố bạn", question)
        assert (await talk.answer("vì sao trời lại xanh như thế nhỉ", over))[0]  # no reply to it, but a new question
        talk.note("đố bạn", question)
        assert await talk.answer("ừ được đó", over) == (None, "answer to a question")
        talk.note("đố bạn", question)
        monkeypatch.setattr(local_talk, "CLOUD_TALK_S", 0.0)    # too long ago
        assert (await talk.answer("ừ được đó", over))[0]
    asyncio.run(go())


def test_a_short_yes_after_a_question_of_the_server_goes_to_the_server():
    talk = local_talk.LocalTalk(chatty)

    async def go():
        over = asyncio.Event()
        over.set()
        talk.note("đố bạn", "Bạn muốn mình nhìn thử không?")
        assert await talk.answer("ừ được đó", over) == (None, "answer to a question")
    asyncio.run(go())


def test_a_running_approved_event_is_answered_here_and_an_ended_one_is_not():
    from hb_voice.kb002 import knowledge

    async def go():
        over = asyncio.Event()
        over.set()
        for now, known in ((1_907_000_000.0, True), (2_200_000_000.0, False)):  # June 2030, and long after
            talk = local_talk.LocalTalk(dead, events=knowledge.DATA / "samples", wall_clock=lambda: now)
            said, why = await talk.answer("Sự kiện Mây Em gửi xe ở đâu vậy?", over)
            assert bool(talk.events) == known and bool(said and "tầng hầm" in said) == known, (said, why, talk.events)
    asyncio.run(go())


def test_the_setting(monkeypatch):
    monkeypatch.delenv("HB_DIALOGUE", raising=False)
    assert local_talk.from_env() is None
    monkeypatch.setenv("HB_DIALOGUE", "kb002")
    assert local_talk.from_env() is not None
    monkeypatch.setattr(local_talk, "LocalTalk", lambda *a, **k: 1 / 0)
    assert local_talk.from_env() is None


def test_the_repository_has_the_event_folder_and_switches_kb002_on():
    assert local_talk.EVENTS.is_dir() and any(local_talk.EVENTS.iterdir())  # git does not keep an empty folder
    routing = json.loads((local_talk.EVENTS.parents[2] / "assistant/config/model_routing.json").read_text())
    assert routing["dialogue"] == "kb002"
