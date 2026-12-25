"""Who the robot is, what it can do, greetings: answered without a model and from the store, sentence by sentence."""
import asyncio
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "integration/tests")]

from pipecat.frames.frames import TTSStoppedFrame  # noqa: E402

from hb_voice import deeds, lines, local_talk, own_lines, sayings, social_gesture  # noqa: E402
from hb_voice.kb002 import tts_norm_vi, v3  # noqa: E402
from hb_voice.openai_reader import OpenAIReaderTTSService  # noqa: E402
from test_voice_reader import ReaderCase as _ReaderCase  # noqa: E402

SOUND = (np.sin(np.arange(48000) / 10) * 8000).astype(np.int16).tobytes()
NEW = (*sayings.INTRO.values(), *sayings.GREETING.values(), sayings.CHECK_IN, sayings.GOODBYE)


@pytest.fixture(autouse=True)
def standard_again():
    lines.use(None)
    yield
    lines.use(None)


def ask(text, talk=None, llm=None):
    """(answer, why, whether a model was asked)"""
    asked = []

    def model(*args, **kwargs):
        asked.append(args)
        if llm is None:
            raise RuntimeError("no model")
        return llm(*args, **kwargs)
    talk = talk or local_talk.LocalTalk()
    talk._core.v3_llm = model

    async def go():
        over = asyncio.Event()
        over.set()
        return await asyncio.wait_for(talk.answer(text, over), 8)
    return (*asyncio.run(go()), bool(asked))


def sentences(text):
    return re.split(r"(?<=[.!?])\s+", text)


ASKED = {
    "who": ("Bạn là ai vậy?", "bạn là ai", "Chào bạn, bạn là ai vậy?", "bạn là ai thế nhỉ", "robot là ai"),
    "name": ("bạn tên gì", "Tên bạn là gì?", "Bạn tên là gì vậy?", "Robot tên gì?", "chào bạn, bạn tên gì", "này bạn ơi cho mình hỏi bạn tên là gì"),
    "robot": ("bạn có phải người thật không", "bạn là robot hả", "bạn là người thật hay robot", "bạn có phải là robot không"),
    "owner": ("Robot này của ai?",),
    "about": ("Giới thiệu về bản thân đi", "bạn giới thiệu bản thân đi", "hãy giới thiệu về mình đi", "bạn giới thiệu về bạn đi", "kể về bản thân bạn đi",
              "nói cho mình nghe về bạn đi", "bạn có thể giới thiệu về bản thân không", "giới thiệu bản thân cho mọi người nghe đi"),
    # the first two are from the robot, 2026-12-25 18:53
    "skills": ("Bạn làm được những việc gì?", "Bạn có thể làm được những gì?", "bạn làm được gì", "bạn biết làm gì", "bạn có tài gì",
               "bạn giúp được gì cho mình", "bạn có thể giúp gì cho mình", "bạn có khả năng gì", "khả năng của bạn là gì", "bạn giỏi gì nhất",
               "chào bạn, bạn làm được gì", "bạn còn làm được gì khác không", "bạn có thể giúp mình làm gì", "robot làm được gì vậy")}


@pytest.mark.parametrize("kind, text", [(kind, text) for kind, texts in ASKED.items() for text in texts])
def test_each_question_gets_its_own_kind_without_a_model(kind, text):
    said, why, model = ask(text)
    parts = sayings._PARTS.get(kind, kind).split()
    assert why == "identity" and not model and len(sentences(said)) == len(parts)
    assert all(line in sayings.INTRO[part] for line, part in zip(sentences(said), parts))
    assert local_talk.LocalTalk().thinks(text) is None or why == "identity"
    talk = local_talk.LocalTalk()
    assert talk.is_talk(text) and (kind == "owner" or talk.only_talk(text))


@pytest.mark.parametrize("text", [
    "bạn biết mình là ai không", "giới thiệu sự kiện đi", "chào bạn, giá vé bao nhiêu", "tên của mình là Nam", "chào mọi người đi",
    "mình xin giới thiệu bản thân", "để mình giới thiệu bản thân", "dạy mình cách giới thiệu bản thân", "giới thiệu về bạn của mình",
    "bạn làm gì vậy", "bạn đang làm gì", "bạn làm được bài này không", "mẹ mình làm được gì", "hôm nay bạn làm được gì rồi",
    "bạn có biết mình làm gì không", "bạn có biết làm bánh không", "bạn biết làm gì khi bị lạc không", "bạn biết gì không", "con chó tên gì",
    "bạn gái mình là ai", "kể chuyện về bạn thỏ đi", "bạn thích làm gì"])
def test_what_asks_for_something_else(text):
    assert v3.asks_about_robot(text) is None and ask(text)[1] != "identity"
    assert v3.asks_about_robot("bạn là ai, quay sang trái đi") is None


@pytest.mark.parametrize("text, act", [
    ("alo", "check_in"), ("alo bạn nghe không", "check_in"), ("alo nghe không", "check_in"), ("bạn nghe rõ không", "check_in"),
    ("chào bạn", "greet"), ("hello", "greet"), ("con chào robot", "greet"), ("bạn ơi", "greet"), ("tạm biệt nha", "farewell"),
    ("bài này bạn nghe chưa", None), ("nghe nhạc không", None), ("chào bạn, giá vé bao nhiêu", None), ("mẹ bảo chào bạn đi", None)])
def test_hello_goodbye_and_can_you_hear_me(text, act):
    assert v3.fast_social_act(text) == act
    if act:
        said, why, model = ask(text)
        groups = {"check_in": (sayings.CHECK_IN,), "farewell": (sayings.GOODBYE,), "greet": sayings.GREETING.values()}[act]
        assert why == "chat" and not model and any(said in group for group in groups)


@pytest.mark.parametrize("text, kind", [("chào bạn", "hello"), ("con chào robot", "child"), ("chúng mình chào bạn", "several"), ("chào mọi người đi", "several")])
def test_a_greeting_still_waves_and_fits_who_greets(text, kind):
    gesture, said, instead = local_talk.LocalTalk().quick_gesture(text)
    assert gesture == "wave" and said == sayings.GREETING[kind] and instead == said
    assert local_talk.LocalTalk().quick_gesture("chào bạn, giá vé bao nhiêu")[:2] == ("wave", ())


def test_the_same_question_gets_other_words_each_time():
    talk = local_talk.LocalTalk()
    for text, least in (("bạn là ai", 5), ("bạn tên gì", 3), ("bạn làm được gì", 6), ("alo", 4), ("tạm biệt", 4)):
        said = [ask(text, talk)[0] for _ in range(24)]
        assert len(set(said)) >= least and not any(a == b for a, b in zip(said, said[1:])), text
        assert all(len(set(sentences(one))) == len(sentences(one)) for one in said)


def test_every_sentence_is_prepared_true_and_says_the_name_in_full():
    for line in (line for group in NEW for line in group):
        assert line in own_lines.LINES and sentences(line) == [line] and tts_norm_vi.normalize_vi_for_tts(line).count("Rờ một") == line.count("R1")
        assert 3 <= len(line.split()) <= 15 and not re.search(r"\bạ\b|bắt tay|tuổi|sự kiện|Tuần lễ|Bibione|Meiji|Merries", line)
        assert ("R1" in line) == ("Hạnh Phúc R1" in line)
        assert deeds.claimed(line) == {} and not deeds.denies(line)
    for group in (*sayings.GREETING.values(), sayings.GOODBYE, sayings.CHECK_IN):     # after a model has named the act, _say() reads them
        assert not [line for line in group if local_talk._CLAIMS.search(line.lower())]


def test_why_the_answer_of_a_model_about_its_skills_was_empty():
    """2026-12-25 18:53: a list of what it can do reads like a claim to have done it, so the rule dropped it for a stock sentence."""
    told = "Mình có thể trò chuyện với bạn, mình tìm đồ và mình vẫy tay nữa."
    assert local_talk._CLAIMS.search(told.lower())


def test_an_older_person_is_still_called_so():
    talk = local_talk.LocalTalk()
    talk._core.v3_state.user_honorific = "bác"
    for text in ("bạn là ai", "bạn làm được gì", "tạm biệt", "alo", "chào bạn"):
        for _ in range(12):
            said = ask(text, talk)[0]
            assert not re.search(r"\b(?:bạn(?! robot)|mình)\b", said, re.I), said


def test_the_two_sets_never_mix():
    found = lines.load("nghe_an", own_lines.LINES)
    lines.use(found)
    mine = {line for group in NEW for line in group}
    assert not {sayings_ for sayings_ in mine if lines._clean(sayings_) not in found.kept}
    dialect = set(found.lines(mine))
    state = v3.DialogueState(user_honorific="bác")
    for line in mine:
        assert lines.out(line) in dialect
    for line in (*(line for group in sayings.INTRO.values() for line in group), *sayings.GREETING["hello"], *sayings.CHECK_IN, *sayings.GOODBYE):
        other = v3._addressed(line, state)
        assert lines.out(other) != other, other
    for _ in range(20):
        assert set(sentences(lines.out(sayings.introduce("about")))) <= dialect
    new = {line for line in mine if line in found.new}
    assert len(new) == 41 and not set(found.lines(new)) & set(found.sound_needed(own_lines.LINES))   # drafts keep nobody from using the set


class FromTheStoreTest(_ReaderCase):
    async def test_every_sentence_of_an_answer_is_played_and_none_is_read(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict("os.environ", STATE_DIRECTORY=folder.name, HB_PREPARE_LINES="none"))
        reader = self.reader()
        for line in (line for group in NEW for line in group):
            self.assertTrue(reader.lines.put(line, SOUND))
        ear = await self.run_pipeline(OpenAIReaderTTSService(reader))
        for count, said in enumerate((*(sayings.introduce(kind) for kind in ASKED), sayings.pick(sayings.GREETING["hello"]), sayings.pick(sayings.GOODBYE)), 1):
            await self.reply(said)
            await ear.until(lambda: len(ear.of(TTSStoppedFrame)) >= count)
            self.assertTrue(ear.words.endswith(said))
        self.assertEqual(self.openai.asked, [])
