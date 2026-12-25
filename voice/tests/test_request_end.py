"""When are the words of a person a whole request? The sentences are made up, none is from a recording."""

import random
import time
import types

import pytest

from hb_voice import request_end
from hb_voice.request_end import CLOSED, MAY_GO_ON, said_in_full
from hb_voice.turn_taking import STRUCTURES, TurnTaker
from hb_voice.turn_wire import Turn

QUESTIONS = """bao nhiêu
mười tám nhân mười tám bằng bao nhiêu
bảy nhân tám ra mấy
chín cộng sáu được nhiêu
hai mươi trừ ba bằng mấy vậy ta
45 chia 9 là bao nhiêu hả bạn
15 nhân 15 bằng bao nhiu
12 cộng 7 bằng mái
muoi tam nhan muoi tam bang bao nhieu
ban ten la gi
bao nhiêu tuổi thì được chơi trò này
bao nhiêu người đang đứng trước mặt bạn
ở đây có mấy người vậy
mấy giờ rồi bạn ơi
bạn mấy tuổi rồi
thủ đô của nước Pháp là gì?
ai là người làm ra bạn
tại sao bầu trời lại màu xanh
làm thế nào để mình cao hơn
con voi nặng bao nhiêu ký
nhà vệ sinh ở đâu vậy
cái ba lô của mình đâu rồi
hôm nay bạn có khỏe không
bạn biết bơi hông
ăn cơm chưa
đây là cái gì đấy
bạn nhìn xem có gì trên bàn
Mấy giờ rồi? Bạn ơi."""
ORDERS = """tìm cái ghế đi
quay sang trái đi
tìm giúp mình cái bình nước với
kể cho mình nghe một câu chuyện nhé
chỉ nó đi
hát cho mình đi
dừng lại
đứng yên
tính giúp mình 45 cộng 55 nhé
đúng rồi
à mà thôi. Tìm cái bàn đi."""
BARE = """18 nhân 18
mười tám nhân mười tám
mình đố bạn chín nhân chín
cộng 5 với 7
một trăm chia tư
căn bậc hai của 81
3 bình phương
20 phần trăm của 150
hãy tìm và chỉ vào cái cánh cửa
đi tới cái ghế
đi thẳng một mét
quay trái"""
UNFINISHED = """18 nhân
18 nhân với
18 nhân 18 cộng
18 nhân 18 trừ đi
18 nhân 18 bằng
18 nhân 18 là
sáu cộng bảy rồi
một trăm trừ
căn bậc hai của
hai mũ
mười phần trăm của
hãy tìm
hãy tìm cái
tìm cho mình
bạn hãy tìm cho mình
chỉ vào
tìm cái ghế ở
hãy đi tới
đi
bạn hãy đi
hôm nay mình đi
mình muốn hỏi là
cho mình hỏi
bạn ơi cho mình hỏi chút
bạn ơi
đố bạn biết
bạn có biết
bạn có thể
mình muốn
nếu mình có 5 cái kẹo
nếu mình có mấy cái kẹo thì
có 12 cái kẹo
có 12 cái kẹo cho đi 5 cái
mình không
mình cũng không
tại sao
tại sao bầu trời
khi nào
ai là
trong phòng có bao nhiêu
hôm qua mình đi học về và
mấy cái ghế kia
con mèo nhà mình
kể cho mình nghe
tìm cái ghế,
tìm cái ghế...
bằng bao
vì vậy
tìm cái ghế à
thôi thì
ừm
ờ
ok
à

..."""


@pytest.mark.parametrize("said, wanted", [(line, kind) for kind, table in ((CLOSED, QUESTIONS), (CLOSED, ORDERS), (MAY_GO_ON, BARE), (None, UNFINISHED))
                                          for line in table.split("\n")])
def test_the_words_tell_whether_something_is_missing(said, wanted):
    assert said_in_full(said) == wanted


@pytest.mark.parametrize("whole", [line for table in (QUESTIONS, ORDERS, BARE) for line in table.split("\n")])
def test_a_connecting_word_behind_it_opens_it_again(whole):
    whole = whole.rstrip("?.! ")
    for word in ("và", "của", "ở", "vì"):
        assert said_in_full(f"{whole} {word}") is None


def test_it_is_quick_and_takes_any_words():
    chance = random.Random(4)
    known = " ".join((QUESTIONS, ORDERS, BARE, UNFINISHED)).split() + ["²", "√", "/", "0", "^", "999999999999999999999", "-", "%", "(", ")", "12:30"]
    spent = []
    for _ in range(3000):
        said = " ".join(chance.choice(known) for _ in range(chance.randint(1, 14)))
        began = time.perf_counter()
        said_in_full(said)
        spent.append(time.perf_counter() - began)
    assert sorted(spent)[len(spent) * 95 // 100] < 0.005
    request_end.said_in_full.cache_clear()


def pause(text, verdict=0.3, prepared=1):
    judge = types.SimpleNamespace(threshold=0.52, after_s=0.5, is_duplex=True)
    taker = TurnTaker(STRUCTURES["s3"], types.SimpleNamespace(), judge=judge, detector=types.SimpleNamespace(reset=lambda: None, close=lambda: None))
    taker._turn, taker._asked, taker._verdict = Turn(text=text, prepared=prepared), True, verdict
    try:
        return taker._ended_at_s(), taker._action_silence_s()
    finally:
        taker.close()


def test_a_clear_question_ends_sooner_and_a_bare_sum_a_little_later():
    assert pause("mười lăm nhân mười lăm bằng bao nhiêu")[0] == 0.55
    assert pause("tìm cái ghế đi")[0] == 0.85
    assert pause("mười lăm nhân mười lăm")[0] == 1.1
    assert pause("mười lăm nhân")[0] == pause(None)[0] == 1.3
    assert pause("mười lăm nhân mười lăm", verdict=0.8)[0] == 0.6  # the sound may still end it sooner


def test_whoever_went_on_twice_is_not_hurried():
    assert pause("mười lăm nhân mười lăm bằng bao nhiêu", prepared=3)[0] == 2.4


def test_no_tool_runs_sooner_for_it():
    """The wait of a tool keeps the rule of the last word."""
    for text, wait in (("tìm cái ghế đi", 1.5), ("tìm cái ghế", 2.5), ("cái ghế màu đỏ có bao nhiêu chân", 2.5), ("ừm", 2.5)):
        assert pause(text)[1] == wait
