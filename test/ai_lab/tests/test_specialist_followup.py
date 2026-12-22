"""T042: G1 and G3 over several turns with the real Ledger, apply() and check(). Fake observations only.

Every turn also tries the wrong sentences a model could say at that point. No model, network, GPU or robot.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid.arithmetic import apply, change, solve, to_evidence  # noqa: E402
from hybrid.claim_check import check  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Rejected, Value  # noqa: E402

PEOPLE = "người trong khung"
IF_THREE = "Nếu thêm 3 người nữa thì sao?"


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Chat:
    """One session: a ledger, its clock and the sentences the model tries."""

    def __init__(self):
        self.looks = 0  # a grant name is used once in a session
        self.clock = Clock()
        self.book = Ledger("s", self.clock)

    def turn(self):
        self.clock.now += 20
        self.book.begin()

    def look(self, count, unit="người", subject=PEOPLE):
        self.looks += 1
        grant, frame = "g%d" % self.looks, "f%d" % self.looks
        self.book.grant(grant, ["capture", "process", "local", "remember"])
        link = self.book.ask("camera", "observation", budget_s=2, grant=grant, frame=frame)
        now = self.clock()
        value = None if count is None else Value(count, unit, subject)
        seen = Evidence(link, "observation", "ready" if value else "unclear", "test", value,
                        now if value else None, now + 1 if value else None)
        assert self.book.post(seen)
        return seen

    def remembered(self):
        return self.book.from_memory(self.book.recall(PEOPLE), lifetime_s=20)

    def say(self, question, right=(), wrong=()):
        """`right` sentences pass; each `wrong` one is named by the code given with it."""
        def problems(sentence):
            return [p.code for p in check(sentence, self.book.usable(), question=question, now=self.clock())]
        for sentence in right:
            assert problems(sentence) == [], sentence
        for sentence, code in wrong:
            assert code in problems(sentence), (sentence, problems(sentence))

    def close(self):
        self.book.close(told=[e.link.request for e in self.book.usable()])


def test_four_if_seven_before_four_now_look_again():
    chat = Chat()
    chat.turn()
    seen = chat.look(4)
    chat.say("Có mấy người?", right=["Mình thấy 4 người.", "Có bốn bạn nha."],
             wrong=[("Mình thấy 5 người.", "unsupported_number"), ("Mình thấy 4 ngón.", "wrong_unit"),
                    ("Không có ai cả.", "unsupported_number")])
    chat.close()

    chat.turn()
    seven = apply(chat.book, chat.remembered(), IF_THREE)
    assert (seven.kind, seven.value, seven.inputs[0].kind) == ("hypothesis", Value(7, "người", PEOPLE), "reported")
    chat.say(IF_THREE, right=["Nếu thêm 3 bạn nữa thì vừa đủ 7 người.", "Thì sẽ là 7 người.", "7 người nhé."],
             wrong=[("Mình thấy 7 người.", "hypothesis_as_fact"), ("Ở đây có 7 người.", "hypothesis_as_fact"),
                    ("Nếu thêm 3 bạn nữa thì là 8 người.", "unsupported_number"),
                    ("Bây giờ có 4 người.", "past_as_now")])
    chat.close()

    chat.turn()
    chat.remembered()
    chat.say("Trước đó có mấy người?", right=["Lúc nãy mình thấy 4 người."],
             wrong=[("Lúc nãy mình thấy 7 người.", "unsupported_number")])
    chat.close()

    chat.turn()
    chat.remembered()
    with pytest.raises(Rejected, match="grant"):  # the old grant is gone: "now" needs a new look
        chat.book.ask("camera", "observation", budget_s=1, grant="g1", frame="f1")
    chat.say("Bây giờ có mấy người?", right=["Lúc nãy là 4 người, để mình nhìn lại nhé."],
             wrong=[("Bây giờ có 4 người.", "past_as_now"), ("Bây giờ có 7 người.", "unsupported_number"),
                    ("Mình đang thấy 4 bạn.", "past_as_now")])
    chat.close()

    chat.turn()
    chat.look(2)
    chat.say("Bây giờ có mấy người?", right=["Mình thấy 2 người."],
             wrong=[("Mình thấy 4 người.", "unsupported_number")])
    assert seen.value.amount == 4  # nothing that followed rewrote what was seen


def test_adding_and_taking_away():
    chat = Chat()
    chat.turn()
    seen = chat.look(4)
    seven = apply(chat.book, seen, "Nếu thêm ba bạn nữa thì sao?")
    five = apply(chat.book, seven, "bớt 2 người thì còn mấy người")
    three = apply(chat.book, seen, "bớt 1 người")
    eight = apply(chat.book, seen, "gấp đôi thì sao")
    gone = apply(chat.book, seen, "Nếu 4 bạn đi về thì còn mấy người?")
    assert [e.value.amount for e in (seven, five, three, eight, gone)] == [7, 5, 3, 8, 0]
    assert {e.kind for e in (seven, five, three, eight, gone)} == {"hypothesis"} and five.inputs == (seven,)
    chat.say("Bớt 1 người thì sao?", right=["Vậy là còn 3 người.", "Bớt 1 bạn thì còn 3 người."],
             wrong=[("Mình thấy 3 người.", "hypothesis_as_fact"), ("Vậy là còn 2 người.", "unsupported_number")])


@pytest.mark.parametrize("text", [
    "thêm 3 quả bóng", "thêm 3 ngón", "bớt 2 cái kẹo", "đừng thêm 3 người", "không thêm 3 người",
    "thêm 3 người nữa đi", "thêm 3 người rồi dừng", "mình thêm đường nhé", "có mấy người?", "3 cộng 4",
    "thêm 3 người thì có mấy ngón", "kể chuyện 3 chú heo"])
def test_what_is_not_a_supposition_about_the_people(text):
    chat = Chat()
    chat.turn()
    assert apply(chat.book, chat.look(4), text) is None


def test_no_supposition_on_a_base_that_is_not_ready():
    chat = Chat()
    chat.turn()
    assert apply(chat.book, chat.look(None), IF_THREE) is None
    old = Chat()
    old.turn()
    seen = old.look(4)
    old.clock.now += 5  # the frame has expired, only memory may carry it on
    assert apply(old.book, seen, IF_THREE) is None


def test_no_supposition_on_evidence_of_an_earlier_turn():
    chat = Chat()
    chat.turn()
    seen = chat.look(4)
    chat.close()
    chat.turn()
    assert apply(chat.book, seen, IF_THREE) is None and chat.book.usable() == []


@pytest.mark.parametrize("question", [  # "mình" and "bạn" change who speaks, not the sum
    "Nếu mình thêm 3 người nữa thì sao?", "Nếu bạn thêm 3 người nữa thì sao?", "Thế nếu có thêm ba bạn nữa thì sao",
    "Còn nếu thêm 3 người đến thì được mấy người bạn nhỉ?"])
def test_pronouns_do_not_move_the_numbers(question):
    chat = Chat()
    chat.turn()
    assert apply(chat.book, chat.look(4), question).value.amount == 7
    chat.say(question, right=["Nếu mình thêm 3 bạn thì được 7 người bạn nhé.", "Khi đó bạn sẽ có 7 người."],
             wrong=[("Mình thấy 7 người.", "hypothesis_as_fact")])


def test_a_clock_question_between_two_people_turns():
    chat = Chat()
    chat.turn()
    chat.look(4)
    chat.close()

    chat.turn()
    question = "14 giờ 35 bắt đầu, mất 48 phút, lúc 15 giờ 10 còn mấy phút?"
    left = to_evidence(chat.book, solve(question))
    assert apply(chat.book, left, IF_THREE) is None  # minutes are not people
    chat.say(question, right=["Còn 13 phút nữa nhé.", "Xong lúc 15 giờ 23, nên còn mười ba phút."],
             wrong=[("Còn 13 người.", "wrong_unit"), ("Còn 13 giờ.", "wrong_unit"),
                    ("Còn 23 phút.", "unsupported_number")])
    chat.close()

    chat.turn()
    assert apply(chat.book, chat.remembered(), IF_THREE).value.amount == 7  # the people, not the 13 minutes


def test_subtraction_keeps_its_meaning_in_words():
    chat = Chat()
    chat.turn()
    question = "chín mươi hai trừ một trăm năm mươi ba bằng mấy"
    to_evidence(chat.book, solve(question))
    chat.say(question, right=["Kết quả là âm sáu mươi mốt nhé.", "92 trừ 153 bằng âm 61."],
             wrong=[("Kết quả là sáu mươi mốt.", "wrong_sign"), ("153 trừ 92 bằng âm 61.", "reversed_operands"),
                    ("Bằng 92.", "unsupported_number")])


def test_an_impossible_count_is_answered_and_not_remembered():
    chat = Chat()
    for text in ("4 người trừ 6 người", "7 người chia 2"):
        chat.turn()
        total = to_evidence(chat.book, solve(text))
        chat.book.close(told=[total.link.request])
        assert chat.book.recall(kind="calculation") is None


def test_a_count_that_cannot_be_is_posted_as_failed():
    chat = Chat()
    chat.turn()
    seen = chat.look(3)
    for text, reason in (("nếu bớt 5 người thì sao", "count_below_zero"), ("còn một nửa thì sao", "broken_count")):
        no = apply(chat.book, seen, text)
        assert (no.kind, no.state, no.reason, no.value, no.inputs) == ("hypothesis", "failed", reason, None, (seen,))
        assert apply(chat.book, no, IF_THREE) is None


def test_a_sum_on_memory_is_not_news_about_now():
    chat = Chat()
    chat.turn()
    chat.look(4)
    chat.close()
    chat.turn()
    before = chat.remembered()
    link = chat.book.ask("dispatch", "calculation", budget_s=1)
    now = chat.clock()
    assert chat.book.post(Evidence(link, "calculation", "ready", "4 + 1", Value(5, "người", PEOPLE), now, now + 5,
                                   inputs=(before,)))
    chat.say("Tính cả bạn nữa là mấy người?", right=["Lúc nãy tính cả bạn là 5 người."],
             wrong=[("Bây giờ có 5 người.", "past_as_now"), ("Mình thấy 5 người.", "past_as_now")])


def test_unclear_fingers_are_neither_zero_nor_a_count():
    chat = Chat()
    chat.turn()
    chat.look(None)
    chat.say("Mình giơ mấy ngón?", right=["Mình chưa nhìn rõ, bạn giơ lại nhé."],
             wrong=[("Bạn đang nắm tay lại mà.", "unclear_as_zero"), ("Bạn không giơ ngón nào.", "unclear_as_zero"),
                    ("Bạn giơ 3 ngón.", "unsupported_number")])


def test_changes_in_other_words_carry_on_from_one_another():
    chat = Chat()
    chat.turn()
    seen = chat.look(9)
    seven = apply(chat.book, seen, "nếu bỏ hai chú bảo vệ ra thì còn mấy khách")
    many = apply(chat.book, seven, "rồi đoàn mười khách tới nữa thì tổng khách là mấy")
    assert (seven.value.amount, many.value.amount, many.inputs) == (7, 17, (seven,))
    assert change("rồi đoàn mười khách tới nữa thì tổng khách là mấy") == "đoàn mười khách tới nữa"
    chat.say("rồi đoàn mười khách tới nữa thì tổng là mấy", right=["Vậy là 17 người nha."],
             wrong=[("Mình thấy 17 người.", "hypothesis_as_fact")])
