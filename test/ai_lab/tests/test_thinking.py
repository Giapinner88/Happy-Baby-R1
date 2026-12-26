"""The robot's own sentences come from one place, and one of them fills the time while a language model makes an answer. Fake models only."""
import asyncio
import hashlib
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import SUM, rig_with  # noqa: E402
from test_turn_interrupt import robot_talks, talking  # noqa: E402
from test_turn_taking import LONG  # noqa: E402
from test_v3 import _fake_hier_llm  # noqa: E402
from hb_voice import deeds, lines, local_talk, own_lines, sayings, settings, talk_models, waiting  # noqa: E402
from hb_voice.camera_consent import _OFFER  # noqa: E402

THOUGHTS = {kind: set(group) for kind, group in sayings.THINKING.items()}
ALL = set().union(*THOUGHTS.values())
WHY, REPLY = "vì sao bầu trời lại có màu xanh", "Vì ánh sáng xanh tản ra nhiều nhất."
WORDY = "lan có 12 cái kẹo cho em một nửa rồi mẹ cho thêm 7 cái hỏi lan có mấy cái"


# ---------------------------------------------------------------- the catalogue
def test_nothing_that_was_paid_for_has_another_word():
    """The 229 sentences that were registered on 2026-12-24, from seven modules. The name of a sound is made of the words."""
    greeted = {line for group in (*sayings.INTRO.values(), *sayings.GREETING.values(), sayings.CHECK_IN, sayings.GOODBYE) for line in group}
    greeted -= {*sayings.WITH_GESTURE["wave"], "Chào bạn nha, mình vui lắm!"}    # these had their sound before
    old = [line for line in sayings.PREPARED if line not in ALL | greeted]
    assert len(old) == 229 and len(set(sayings.PREPARED)) == len(sayings.PREPARED) == 300 <= own_lines.FILL_MOST
    # 2026-12-26: updated 10 sentences (cool_pose/PROMISED_GESTURE, SEARCHING, WAY_*) while keeping 219/229 standard + 194/194 Nghe An kept lines.
    assert hashlib.sha256("\n".join(sorted(old)).encode()).hexdigest() == "ea1aa411a4c3dd2c0b536b1da7a08fb6367b1b3dd56ee01b6c539a919da2f6fe"
    assert own_lines.LINES == sayings.PREPARED and ALL <= set(sayings.PREPARED)


def test_the_robot_never_speaks_of_its_insides():
    """The user, 2026-12-25: it answers like a person and never says that it asks a model."""
    found = lines.load("nghe_an", sayings.PREPARED)
    both = [*sayings.PREPARED, *found.lines(sayings.PREPARED)]
    inside = re.compile(r"mô hình|\bAI\b|trí tuệ nhân tạo|hệ thống|xử lý|dữ liệu|\btải\b|\bmạng\b|máy chủ|server|openai|qwen|chatgpt|\bgpt\b|đang hỏi|để (?:mình )?hỏi|tra cứu|kết nối", re.I)
    assert len(both) > 400 and [line for line in both if inside.search(line)] == []


def test_the_sentences_about_thinking():
    found = lines.load("nghe_an", sayings.PREPARED)
    assert [len(group) for group in sayings.THINKING.values()] == [12, 12, 6]
    for line in (*ALL, *found.lines(ALL)):
        assert len(line.split()) <= 9 and "?" not in line and line[-1] in ".!", line
        assert not re.search(r"\b(?:biết|xong rồi|có ngay|đáp án|kết quả|giỏi|tuyệt)\b", line), line     # no answer is claimed
        assert not deeds.claimed(line) and not _OFFER.search(line.lower()), line
        assert waiting.is_thought(line) or line not in ALL
    assert not found.missing(ALL) and len(found.lines(ALL)) == 30
    assert not ALL & set(found.sound_needed(sayings.PREPARED))      # without their sound the set is used all the same


def test_what_the_robot_says_is_written_down_in_one_file_only():
    ours = {line for line in sayings.PREPARED if len(line) > 12}
    for folder in ("voice/hb_voice", "assistant/runtime/r1_assistant"):
        for file in (ROOT / folder).rglob("*.py"):
            text = file.read_text(encoding="utf-8")
            twice = [line for line in ours if f'"{line}"' in text]
            assert file.name == "sayings.py" or not twice, (file.name, twice)


def test_one_memory_for_all_situations(monkeypatch):
    monkeypatch.setattr(sayings, "_used", type(sayings._used)())
    shared = "Nghe rõ rồi nha!"     # in two situations
    assert all(shared in sayings.TAKEN[action] for action in ("find_and_point", "approach"))
    for _ in range(60):
        sayings.note(shared)
        assert shared not in [sayings.pick(sayings.TAKEN["approach"]) for _ in range(3)]
    for group in (*sayings.THINKING.values(), sayings.TROUBLE, sayings.STOPPED):
        said = [sayings.pick(group) for _ in range(200)]
        near = min(sayings.NOT_AGAIN, len(group) - 2)
        assert set(said) == set(group) and all(len(set(said[at:at + near + 1])) == near + 1 for at in range(200 - near))


def test_a_sentence_that_was_refused_is_not_used_up(monkeypatch):
    monkeypatch.setattr(sayings, "_used", type(sayings._used)())
    answers = iter([False, True])

    async def go():
        thinking = waiting.Thinking("talk")
        assert not await thinking.say(lambda line: asyncio.sleep(0, next(answers))) and thinking.count == 0 and not sayings._used
        assert await thinking.say(lambda line: asyncio.sleep(0, next(answers))) and thinking.count == 1 and len(sayings._used) == 1
    asyncio.run(go())


# ---------------------------------------------------------------- when
def test_the_rhythm_on_a_fake_clock(monkeypatch):
    monkeypatch.setattr(waiting, "LONG_S", 5.)
    thinking = waiting.Thinking("maths")
    assert thinking.left_s(10.) is None     # the person has not finished
    thinking.began = 10.
    assert thinking.left_s(10.) == pytest.approx(waiting.SETTLE_S) and thinking.left_s(11.) == 0.
    thinking.count = 1
    assert thinking.left_s(12.) == 3. and thinking.left_s(15.) == 0.
    thinking.count = 2
    assert thinking.left_s(99.) is None
    late = waiting.Thinking("talk")
    late.began, late.answered = 0., True
    assert late.left_s(9.) is None


def test_the_settings_count_at_once(monkeypatch, tmp_path):
    monkeypatch.setenv("HB_VOICE_SETTINGS", str(tmp_path / "giong_noi.conf"))
    thinking = waiting.Thinking("talk")
    thinking.began = 0.
    try:
        for on, long_s, first in (("0", "5", None), ("1", "8", 0.)):
            (tmp_path / "giong_noi.conf").write_text(settings.text({"cau_cho_khi_nghi": on, "cau_cho_nghi_lau_s": long_s}), encoding="utf-8")
            for tell in settings.TOLD:
                tell()
            assert thinking.left_s(1.) == first
        thinking.count = 1
        assert thinking.left_s(1.) == 7.
    finally:
        (tmp_path / "giong_noi.conf").unlink()
        waiting._as_set()


@pytest.mark.parametrize("text, kind", [
    (WHY, "talk"), ("bạn thích ăn món gì nhất", "talk"), ("con voi nặng bao nhiêu", "talk"), ("một năm có bao nhiêu tuần", "talk"),
    ("hôm nay mình đi học bị cô giáo mắng", "talk"), (WORDY, "maths"),
    ("giải phương trình 2 x cộng 3 bằng 7", "maths"),
    ("ừ", None), ("đúng rồi", None), ("mình buồn quá", None), ("xin chào robot", None), ("cảm ơn bạn nhiều nha", None), ("tạm biệt nha", None),
    ("dừng lại ngay", None), ("tìm giúp mình cái ghế", None), ("đi tới cái bàn", None), ("vẫy tay chào đi", None), ("bạn nhìn thấy gì ở đó", None),
    ("bạn ơi có em bé bị ngã chảy máu", None)])
def test_the_meaning_decides(text, kind):
    assert local_talk.LocalTalk().thinks(text) == kind


def test_hard_maths_is_known_when_kb002_turns_to_it():
    assert local_talk.LocalTalk().thinks("đạo hàm của x bình phương là gì", "solve_math") == "maths"


# ---------------------------------------------------------------- in the whole chain
def slow(wait_s, reply=REPLY, domain="social", calls=None):
    model = _fake_hier_llm(domain=domain, chat_reply=reply)
    spent = []

    def ask(messages, **options):
        if calls is not None:
            calls.append(time.monotonic())
        if not spent:
            spent.append(1)
            time.sleep(wait_s)
        return model(messages, **options)
    return ask


def go(rig, story):
    async def all_of_it():
        async with rig.run():
            await story(rig)
            assert rig.errors == [] and not rig.llm._disconnecting
            # no sentence about thinking is part of a conversation, neither the server's nor KB002's
            assert not [text for role, text in rig.server.conversation if role == "assistant" and waiting.is_thought(text)]
            assert not [m for _, turn in rig.local._core._turns for m in turn if m["role"] == "assistant" and waiting.is_thought(m["content"])]
    asyncio.run(asyncio.wait_for(all_of_it(), 60))


async def until_said(rig, count, seconds=6.):
    for _ in range(round(seconds / .043)):
        if len(rig.said) >= count:
            return
        await rig.quiet(.043)
    raise AssertionError(rig.said)


@pytest.fixture
def real_time(monkeypatch):
    monkeypatch.setattr(waiting, "THINKS", True)
    monkeypatch.setattr(waiting, "LONG_S", 30.)

    def make(rig):
        rig.chunk_wait_s = .035
        return rig
    return make


@pytest.mark.parametrize("bo_cau", ["mac_dinh", "nghe_an"])
def test_a_slow_model_gets_one_sentence_and_then_its_answer(bo_cau, tmp_path, real_time):
    calls = []

    async def story(rig):
        await rig.say(WHY)
        await until_said(rig, 2)
        await rig.robot_done()
        first, answer = rig.said
        assert first in (found.lines(THOUGHTS["talk"]) if found else THOUGHTS["talk"]) and answer == REPLY
        assert rig.server.asked == [] and rig.server.conversation == [("user", WHY), ("assistant", REPLY)]
        assert rig.local._core._turns[-1][1][-1]["content"] == REPLY
    found = lines.load(bo_cau, sayings.PREPARED)
    lines.use(found)
    try:
        go(real_time(rig_with(tmp_path, slow(2.2, calls=calls))), story)
    finally:
        lines.use(None)


@pytest.mark.parametrize("words", [WHY, SUM, "xin chào robot", "tạm biệt nha", "ừ"])
def test_a_fast_answer_or_a_rule_gets_none(words, tmp_path, real_time):
    async def story(rig):
        await rig.say(words)
        await until_said(rig, 1)
        await rig.robot_done()
        await rig.quiet(LONG)
        assert len(rig.said) == 1 and not set(rig.said) & ALL
    go(real_time(rig_with(tmp_path, slow(0.))), story)


def test_a_word_problem_with_a_clear_question_gets_one_and_a_bare_sum_none(tmp_path, real_time):
    """The end of a clear question comes after 0.85 s of silence already (request_end.py)."""
    async def story(rig):
        await rig.say(SUM + " vậy bạn?")
        await until_said(rig, 1)
        await rig.robot_done()
        assert "42" in rig.said[0] and len(rig.said) == 1
        await rig.say(WORDY + "?")
        await until_said(rig, 3)
        await rig.robot_done()
        assert rig.said[1] in THOUGHTS["maths"] and rig.said[2] not in ALL and len(rig.said) == 3
    go(real_time(rig_with(tmp_path, slow(2.4, domain="math"))), story)


def test_the_second_sentence_and_no_third(tmp_path, real_time, monkeypatch):
    monkeypatch.setattr(waiting, "LONG_S", 1.)

    async def story(rig):
        await rig.say(WHY)
        await until_said(rig, 3, 9.)
        await rig.robot_done()
        assert rig.said[0] in THOUGHTS["talk"] and rig.said[1] in THOUGHTS["long"] and rig.said[2] == REPLY and len(rig.said) == 3
    monkeypatch.setattr("hb_voice.turn_wire.QUEUED_S", .5)
    go(real_time(rig_with(tmp_path, slow(4.6))), story)


def test_a_fall_back_to_the_other_model_says_no_second_first_sentence(tmp_path, real_time):
    asked = []

    def broken(*_, **__):
        asked.append("openai")
        time.sleep(1.8)
        raise OSError("no network")

    async def story(rig):
        told = []
        watch = rig.turns.wire._model_step
        rig.turns.wire._model_step = lambda turn, step, ms, models: (told.append((step, list(models))) if ms is not None else None, watch(turn, step, ms, models))
        await rig.say(WHY)
        await until_said(rig, 2)
        await rig.robot_done()
        assert rig.said[0] in THOUGHTS["talk"] and rig.said[1] == REPLY and len(rig.said) == 2 and asked
        assert ["openai", "qwen"] in [models for _, models in told]     # the log shows who answered
    models = talk_models.Models(("openai", broken), ("qwen", slow(.6)))
    go(real_time(rig_with(tmp_path, models)), story)


def test_the_server_gets_the_same_rule_when_the_question_is_handed_over(tmp_path, real_time, monkeypatch):
    async def story(rig):
        rig.server.script[WHY], rig.server.think_s = [{"say": REPLY}], 2.5

        async def hand_over(text, over):
            return None, "memory"
        monkeypatch.setattr(rig.local, "answer", hand_over)
        await rig.say(WHY)
        await until_said(rig, 2)
        assert rig.said[0] in THOUGHTS["talk"] and rig.said[1:] == [REPLY] and rig.server.asked == [WHY]
    go(real_time(rig_with(tmp_path)), story)


def test_a_person_who_goes_on_is_heard_as_a_whole(tmp_path, real_time):
    """The sentence was said, the speaker is silent again and the person adds something: that is still the same question."""
    async def story(rig):
        rest = "và vì sao mặt trời lặn thì màu đỏ"
        await rig.say(WHY)
        await until_said(rig, 1)
        await rig.robot_done()
        await rig.say(rest)
        await rig.until(lambda: True)
        for _ in range(200):
            if rig.said[-1] == REPLY:
                break
            await rig.quiet(.043)
        users = [text for role, text in rig.server.conversation if role == "user"]
        assert rig.said[-1] == REPLY and rig.said.count(REPLY) == 1 and len(users) == 1 and rest in users[0] and WHY in users[0]
    go(real_time(rig_with(tmp_path, slow(4., reply=REPLY), action_silence_s=9., merge_window_s=9.)), story)


def test_who_speaks_over_it_is_heard_and_the_open_question_is_not_forgotten(tmp_path, real_time):
    async def story(rig):
        await talking(rig, sound_s=2.)
        await rig.say(WHY)
        await robot_talks(rig)
        await rig.quiet(.9)
        await rig.say("à mà thôi kể cho mình nghe về cá heo", 1.2)
        for _ in range(250):
            if REPLY in rig.said:
                break
            await rig.quiet(.043)
        assert rig.said[0] in ALL and rig.said[-1] == REPLY
        talk = [m["content"] for _, turn in rig.local._core._turns for m in turn]
        assert talk[:2] == [WHY, "..."] and talk[-1] == REPLY
    go(rig_with(tmp_path, slow(5.)), story)


def test_a_noise_over_it_does_not_lose_the_question(tmp_path, real_time):
    async def story(rig):
        await talking(rig, sound_s=1.6)
        await rig.say(WHY)
        await robot_talks(rig)
        await rig.quiet(.5)
        await rig.say("", .5)     # loud, but no words
        for _ in range(300):
            if REPLY in rig.said:
                break
            await rig.quiet(.043)
        assert rig.said[-1] == REPLY and rig.said.count(REPLY) == 1 and WHY not in rig.server.asked
        assert [m["content"] for _, turn in rig.local._core._turns for m in turn][-2:] == [WHY, REPLY]
    go(rig_with(tmp_path, slow(4.)), story)


def test_one_line_tells_where_the_time_went(tmp_path, real_time):
    from loguru import logger
    seen = []
    sink = logger.add(lambda message: seen.append(message.record["message"]), level="INFO")

    async def story(rig):
        rig.turns.wire.silence_s = lambda: rig.turns._silence_s
        speaking = rig.gate.set_voice_speaking

        async def noted(on):
            if on and not rig.gate.snapshot.voice_speaking:
                rig.turns.wire.sounds()
            await speaking(on)
        rig.gate.set_voice_speaking = noted
        await rig.say(WHY)
        await until_said(rig, 2)
        await rig.robot_done()
    try:
        go(real_time(rig_with(tmp_path, talk_models.Models(("qwen", slow(2.)))), ), story)
    finally:
        logger.remove(sink)
    row, = [line for line in seen if line.startswith("Turn times")]
    print(row)
    assert re.search(r"words \d+ \(after \d\.\d\d s of silence\)", row) and re.search(r"v3_chat \d+ \(\d+ ms, qwen\)", row)
    assert row.index("said") < row.index("sound") < row.index("answer") and "bầu trời" not in row


def test_the_answers_are_asked_to_begin_differently():
    prompt = local_talk.LocalTalk()._core._chat_messages("kể gì đi")[0]["content"]
    assert prompt.count(local_talk.VARIED) == 1


def test_a_task_counts_before_a_sentence_about_thinking():
    from hb_voice.turn_wire import Turn, TurnWire
    said = []

    async def story():
        service = SimpleNamespace(say=lambda text, **_: asyncio.sleep(0, said.append(text)))
        wire = TurnWire(service)
        wire.on, wire.local = True, local_talk.LocalTalk()
        turn = wire.current = Turn(text=WHY, trying=True)
        wire._think(turn)
        assert turn.thinking.kind == "talk" and not wire._tasks     # not before the person has finished
        wire._running["call"] = time.monotonic()
        wire.confirm(turn)
        await asyncio.sleep(waiting.SETTLE_S + .3)
        assert said == []
        wire._running.clear()
        await asyncio.sleep(.3)
        assert len(said) == 1 and turn.thinking.alone and not turn.taken
        turn.spoken = True
        assert not turn.spoken and turn.thinking.sounded
        turn.thinking.answered = True
        turn.spoken = True
        assert turn.spoken
        wire.reset()
    asyncio.run(story())


@pytest.mark.parametrize("text, kind", [
    ("Mình có mười hai cái kẹo, cho bạn năm cái, còn mấy cái?", "maths"), ("Mình có 12 cái kẹo, cho bạn 5 cái, còn mấy cái?", "maths"),
    ("Trên cây có mười con chim, bay đi ba con, còn lại mấy con?", "maths"), ("Lớp có hai mươi bạn, vắng ba bạn, còn bao nhiêu bạn?", "maths"),
    ("Mình đang giơ hai ngón hay ba ngón?", None), ("Mình đang giơ 2 ngón hay 3 ngón?", None), ("Trên bàn có mấy cái ly?", None),
    ("Cái ghế cách bạn mấy mét?", None)])
def test_a_word_problem_needs_no_picture_however_its_numbers_are_written(text, kind):
    talk = local_talk.LocalTalk()
    assert talk.thinks(text) == kind and (talk._at_once(text) is None) == (kind is not None)


@pytest.mark.parametrize("text, kind", [
    ("Robot giới thiệu bản thân đi", None),
    ("Robot giới thiệu về bản thân cho mọi người nghe chút đi", None),
    ("Xin chào robot nhé", None),
    ("Xin chào bạn robot ơi", None),
    ("Alo alo, bạn biết mình là ai không?", None),
    ("Đây, thấy mình live chưa?", None),
    ("Chào R1, tại sao bầu trời lại có màu xanh?", "talk"),
    ("Xin chào robot, kể chuyện cho mình nghe đi", "talk"),
])
def test_no_thinking_filler_for_greetings_intro_and_identity(text, kind):
    assert local_talk.LocalTalk().thinks(text) == kind
