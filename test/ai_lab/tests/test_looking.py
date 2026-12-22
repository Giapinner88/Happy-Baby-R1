"""When does a sentence ask for a count? The wording comes from the first blind set after it was opened, so this shows no accuracy."""
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "tests"), str(LAB / "router"), str(LAB)) if p not in sys.path]
import router  # noqa: E402
from hybrid import dialogue  # noqa: E402
from hybrid.looking import read  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def ask(text, last=None):
    found = read(router.normal(text), last)
    return found and tuple(found)


@pytest.mark.parametrize("text,unit", [
    ("đếm người đi em", "người"), ("coi thử có ai không", "người"), ("có ai ở đây hông", "người"), ("mấy người đó bạn", "người"),
    ("đếm xem tụi nhỏ mấy đứa", "người"), ("đếm xem đủ năm người chưa", "người"), ("con giơ mấy ngón nè", "ngón"),
    ("đố bạn mình giơ mấy ngón", "ngón"), ("đếm người à không đếm ngón tay mình đi", "ngón"), ("thôi đếm người đi", "người"), ("đếm đi con", None)])
def test_a_request_for_a_look(text, unit):
    assert ask(text) == ("now", unit)


@pytest.mark.parametrize("text", ["đếm lại đi", "ừ nhìn lại đi", "thử lại coi", "coi giúp đi", "con đổi rồi đếm lại đi"])
def test_again_means_what_was_counted_last(text):
    assert ask(text, "ngón") == ("now", "ngón")


@pytest.mark.parametrize("text,when", [("nãy mình xòe mấy ngón nhỉ", "past"), ("cho cô hỏi lại lúc nãy mấy đứa", "past"),
                                       ("lúc đầu bạn thấy mấy người", "first")])
def test_an_earlier_look(text, when):
    assert ask(text)[0] == when


@pytest.mark.parametrize("text", [
    "Đừng đếm người nữa", "Đếm người đi, thôi khỏi", "Đếm người đi thôi", "Đội bóng có mấy người?", "nhà em có mấy người", "Có ai biết đường ra không?",
    "Có ai tên Nam không?", "Đếm từ 1 tới 10 đi", "Đếm mấy hộp sữa trên bàn", "Xem lại phim này đi", "Có mấy người mặc áo đỏ?", "Kể lại đi",
    "Trong lớp mình có mấy bạn nữ?", "Lúc nãy mấy giờ rồi?", "Lúc nãy mình ăn mấy cái bánh?", "Việt Nam có bao nhiêu người?",
    "Hôm qua có mấy người tới?", "Có người ở đây rồi", "Mấy người đó làm gì vậy?", "lớp con có 28 bạn hôm nay nghỉ 3 bạn còn mấy bạn",
    "vé 30 nghìn một người nhà tui 5 người hết bao nhiêu", "Mấy người được vào một lượt?", "Bao nhiêu người thì được giảm giá?"])
def test_no_picture_for_these(text):
    assert ask(text, "người") is None


def test_the_first_and_the_last_number_and_what_to_count():
    w = World(sees=[2, 5, 3])
    w.ask("Có mấy người?"), w.ask("đếm lại đi")
    assert "2" in w.ask("lúc đầu bạn thấy mấy người").said[0] and "5" in w.ask("lúc nãy mấy người").said[0]
    w = World(sees=[3])
    assert w.ask("đếm đi con").said == [dialogue.WHICH] and w.looks == 0
    assert "3 ngón" in w.ask("ngón tay").said[0]
    w = World()
    w.ask("đếm đi con")
    w.ask("Mà thôi kể chuyện đi")
    assert w.looks == 0


def test_please_be_quiet_stops():
    assert router.stops("được rồi ngưng nói đi") and not router.stops("Bạn nói chuyện với mình đi")


def test_still_shown_fingers_asks_to_look_without_matching_remaining_math():
    assert read(router.normal("Nhìn thử xem mình giơ còn mấy ngón tay?"), "ngón") == ("now", "ngón")
    assert read(router.normal("Còn mấy người?"), "người") is None
