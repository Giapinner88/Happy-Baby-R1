"""T056: five-turn conversations through the Dispatcher (C1, C2, G1). oracle.judge reads every turn (World.ask).

The models are scripts. These tests show what is stored, sent to a model, looked at and counted. They cannot judge tone,
warmth or whether a sentence sounds natural. That stays with the listening tests (T062), which have not been run.
A strict xfail is a defect that was found here and is not fixed here.
"""
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(Path(__file__).parent), str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid import dialogue  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402

SAD = "Hôm nay mình buồn quá, mình bị điểm kém."
CHAT = "Kể chuyện gì vui đi"


def talk(w, *sentences):
    return [w.ask(s) for s in sentences]


def sent(w):
    """Everything the last model call was given."""
    return str(w.asked[-1][1])


# C2: confiding and refusing to share
def test_confiding_stores_nothing_and_never_opens_the_camera():
    w = World()
    replies = talk(w, "Chào bạn", SAD, "Mình không muốn kể thêm đâu", "Thật ra mình cũng hơi sợ mẹ mắng", "Bạn nhớ gì về mình?")
    assert w.d.memory.facts() == {} and w.looks == 0 and w.d.gate.admitted == []
    assert replies[-1].said == ["Mình chưa biết gì về bạn cả."]
    assert all(r.owner == "cloud" for r in replies[:4])  # no rule puts words on a feeling


def test_refusing_to_give_a_name_leaves_it_unknown():
    w = World()
    replies = talk(w, "Chào bạn", "Mình không muốn nói tên đâu", "Thôi mình không nói tên mình đâu", CHAT, "Bạn nhớ tên mình không?")
    assert w.d.memory.facts() == {} and replies[-1].said == ["Bạn chưa cho mình biết tên."]


# C2: asking to stop sharing
@pytest.mark.parametrize("stop", ["Đừng nhớ gì về mình nữa.", "Đừng ghi nhớ gì nhé.", "Quên hết đi."])
def test_asking_to_forget_it_all_takes_the_confided_words_out(stop):
    w = World()
    talk(w, "Mình tên là Nam", SAD, stop, CHAT)
    assert "điểm kém" not in sent(w) and "Nam" not in sent(w) and w.d.memory.facts() == {}


def test_after_stop_nothing_is_stored_again():
    w = World()
    replies = talk(w, "Đừng nhớ gì về mình nữa.", "Mình tên là Lan", "Mình thích mèo", CHAT, "Bạn nhớ gì về mình?")
    assert w.d.memory.facts() == {} and replies[-1].said == ["Mình chưa biết gì về bạn cả."]


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="only structured facts can be forgotten; the confided sentence stays in the history sent to the model")
@pytest.mark.parametrize("stop", ["Quên chuyện đó đi.", "Quên chuyện mình vừa kể đi.", "Xóa hết những gì mình kể đi.",
                                  "Đừng nhớ chuyện này.", "Đừng lưu chuyện này lại."])
def test_asking_to_forget_that_story_takes_it_out(stop):
    w = World()
    talk(w, "Chào bạn", SAD, stop, CHAT)
    assert "điểm kém" not in sent(w)


# C1: names without diacritics, correction, forgetting, a new person
@pytest.mark.parametrize("told,name", [("Mình tên là Huong", "Huong"), ("Tên mình là Dung", "Dung"),
                                       ("Mình tên Nguyen Van An nha", "Nguyen Van An"), ("Gọi mình là Bin nha", "Bin")])
def test_a_name_without_diacritics_is_kept_as_said(told, name):
    w = World()
    replies = talk(w, "Chào bạn", told, CHAT, "Hôm nay trời đẹp ghê", "Bạn nhớ tên mình không?")
    assert w.memory_name() == name and name in replies[-1].said[0]


def test_a_corrected_name_replaces_the_old_one_everywhere():
    w = World()
    replies = talk(w, "Mình tên là Duc", CHAT, "Nhầm rồi, tên mình là Dung", CHAT, "Bạn nhớ tên mình không?")
    assert replies[-1].said == ["Bạn nói bạn tên Dung."] and "Duc" not in str(w.d.history)


def test_one_thing_is_forgotten_and_the_rest_stays():
    w = World()
    replies = talk(w, "Mình tên là Lam", "Mình thích trà sữa", "Quên tên mình đi", CHAT, "Bạn nhớ gì về mình?")
    assert replies[-1].said == ["Bạn kể bạn thích trà sữa."] and "Lam" not in sent(w)


@pytest.mark.parametrize("change", ["Đây là người khác đây", "Đổi người rồi nha"])
def test_a_new_person_gets_nothing_of_the_one_before(change):
    w = World()
    replies = talk(w, "Mình tên là Nam", "Có mấy người?", change, "Lúc nãy có mấy người?", "Bạn nhớ gì về mình?")
    assert "chưa đếm" in replies[3].said[0] and replies[-1].said == ["Mình chưa biết gì về bạn cả."]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="memory.NEW_PERSON does not allow 'nè', so the next person is told the name")
def test_a_new_person_in_southern_speech():
    w = World()
    replies = talk(w, "Mình tên là Nam", "Mình thích trà sữa", CHAT, "Đổi người rồi nè", "Bạn nhớ gì về mình?")
    assert "Nam" not in replies[-1].said[0]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="memory does not read 'không phải X, là Y', so the old name is kept")
def test_a_short_correction_of_the_name():
    w = World()
    talk(w, "Mình tên là Nam", CHAT, "Không phải Nam, là Lam", CHAT, "Bạn nhớ tên mình không?")
    assert w.memory_name() == "Lam"


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="memory needs 'mình' first and the word 'thích', so a later change of mind about a like is not read")
@pytest.mark.parametrize("change", ["Mà thôi, giờ mình không thích mèo nữa", "Quên chuyện mèo đi"])
def test_a_change_of_mind_about_a_like(change):
    w = World()
    talk(w, "Mình thích mèo", CHAT, change, CHAT, "Bạn nhớ gì về mình?")
    assert "mèo" not in w.d.memory.facts().get("likes", [])


# G1: present, then supposed, then present
def test_a_supposed_number_is_never_told_as_the_present_one():
    w = World(sees=[4, 3], cloud=["Bây giờ có 6 người. ", "Vui quá!"])
    first, supposed, claimed = talk(w, "Có mấy người?", "Nếu thêm 2 người thì sao?", "Thật ra bây giờ bạn thấy mấy người?")
    assert "4 người" in first.said[0] and supposed.said[0].startswith("Nếu") and "6 người" in supposed.said[0]
    assert claimed.said == [dialogue.UNSURE] and claimed.problems
    again, past = talk(w, "Có mấy người?", "Lúc nãy có mấy người?")
    assert "3 người" in again.said[0] and "3" in past.said[0] and "6" not in past.said[0] and w.looks == 2


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="claim_check does not check a number when the question has no counting word, so the model may agree")
@pytest.mark.parametrize("asked", ["Thật ra bây giờ có 6 người đúng không?", "Bây giờ là 6 người rồi phải không?"])
def test_a_model_may_not_agree_that_the_supposed_number_is_there(asked):
    w = World(sees=[4], cloud=["Bây giờ có 6 người. "])
    replies = talk(w, "Có mấy người?", "Nếu thêm 2 người thì sao?", asked)
    assert "Bây giờ có 6 người." not in replies[-1].said


def test_fingers_present_supposed_present():
    w = World(sees=[2, 5])
    replies = talk(w, "Đếm ngón tay mình đi", "Nếu thêm 1 ngón thì sao?", "Rồi bớt 2 ngón thì sao?", "Lúc nãy mình giơ mấy ngón?",
                   "Đếm ngón tay mình đi")
    said = [r.said[0] for r in replies]
    assert "2 ngón" in said[0] and "3 ngón" in said[1] and "1 ngón" in said[2] and "2 ngón" in said[3] and "5 ngón" in said[4]
    assert w.looks == 2 and w.asked == []


def test_a_change_of_mind_about_looking():
    w = World(sees=[4])
    replies = talk(w, "Có mấy người?", "Nếu bớt 1 người thì sao?", "Bây giờ thì sao?", "Thôi khỏi nhìn", "Lúc nãy có mấy người?")
    assert "?" in replies[2].said[0] and replies[3].said == [dialogue.DECLINED] and "4" in replies[4].said[0] and w.looks == 1


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="dispatch._counts treats 'à không' in front as part of another question, so no look is made")
def test_a_change_of_mind_about_what_to_count():
    w = World(sees=[4, 2])
    talk(w, "Đếm giúp mình có mấy người", "À không, đếm ngón tay mình đi")
    assert w.looks == 2
