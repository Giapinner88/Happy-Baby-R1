"""Powers, roots and the ways to say them. Where two readings are possible there must be no answer."""

from fractions import Fraction
from types import SimpleNamespace

import pytest

from hb_voice import lines
from hb_voice.kb002 import arithmetic, stage2
from hb_voice.kb002.evidence import Ledger


@pytest.mark.parametrize("said, value", [
    ("căn bậc hai của 81", 9), ("căn bậc hai của tám mươi mốt bằng bao nhiêu", 9), ("căn 144 là mấy", 12), ("căn hai của 49", 7), ("√16", 4),
    ("căn bậc ba của 27 bằng mấy", 3), ("căn bậc bốn của 16", 2), ("căn của 0,25", Fraction(1, 2)), ("can bac hai cua 81", 9),
    ("3 bình phương", 9), ("ba bình phương bằng mấy vậy", 9), ("bình phương của 12", 144), ("5²", 25), ("1,5 bình phương", Fraction(9, 4)),
    ("2 lập phương", 8), ("lập phương của 3 bằng bao nhiêu", 27), ("2 mũ 10", 1024), ("hai mũ mười bằng bao nhiêu", 1024), ("2^8", 256),
    ("10 lũy thừa 3", 1000), ("7 mũ 0", 1), ("một trăm chia tư", 25), ("hai mươi tư chia tư bằng mấy", 6), ("100 chia cho tư", 25),
    ("3 bình phương cộng 4 bình phương", 25), ("3 bình phương cộng 4", 13), ("căn 9 cộng căn 16", 7), ("5 cộng căn 16", 9),
    ("căn 9 rồi cộng 16", 19), ("tổng của 3 bình phương và 4 bình phương", 25),
    # as before
    ("18 nhân 18", 324), ("20 phần trăm của 150", 30), ("36 chia đôi", 18), ("5 cộng 3 nhân 2", 11)])
def test_exact(said, value):
    found = arithmetic.solve(said)
    assert found is not None and (found.value, found.missing, found.about) == (value, None, False)


@pytest.mark.parametrize("said", [
    "3 cộng 4 bình phương", "2 nhân 3 bình phương", "căn 9 cộng 16", "căn bậc hai của 81 cộng 19", "bình phương của 3 cộng 4", "2 mũ 3 cộng 1",
    "âm 3 bình phương", "2 phần 3 bình phương", "căn của 3 bình phương", "căn bậc hai của âm 4", "căn bậc 281", "căn 2 cộng 1", "0 mũ 0",
    "2 mũ 100", "10000000 bình phương", "2 mũ trừ 2", "2 mũ 0,5", "2 mũ mấy bằng 8", "mấy bình phương bằng 9", "2 mũ", "căn bậc hai của",
    "3 mét bình phương", "căn 81 mét", "2 mũ 3 áo", "căn nhà số 5", "2 căn cộng 3 căn", "hai ba bình phương", "căn bậc hai của 0,00002",
    # for the language model
    "có 12 cái kẹo, cho 5 cái", "x cộng 3 bằng 7", "diện tích hình vuông cạnh 3", "x bình phương bằng 9", "không phải 3 bình phương"])
def test_left_alone(said):
    assert arithmetic.solve(said) is None


@pytest.mark.parametrize("said, value", [("căn bậc hai của 2", "1,41"), ("căn 10 bằng bao nhiêu", "3,16"), ("căn bậc ba của 100", "4,64")])
def test_a_rounded_root_is_said_as_one(said, value):
    found = arithmetic.solve(said)
    assert found.about and arithmetic.say(found) == f"Khoảng {value} nhé."
    for turn in range(len(arithmetic.sentences(found))):
        said = arithmetic.say(found, turn=turn)
        assert value in said and any(word in said.lower() for word in ("khoảng", "chừng", "cỡ"))


def test_nothing_is_worked_out_from_a_rounded_root():
    ledger = Ledger("s")
    ledger.begin()
    kept = arithmetic.to_evidence(ledger, arithmetic.solve("5 cộng 5"))
    ledger.close([kept.link.request])
    assert stage2.follow_calculation("nhân đôi lên", ledger.recall(kind="calculation")).value == 20
    ledger.begin()
    kept = arithmetic.to_evidence(ledger, arithmetic.solve("căn 2"))
    ledger.close([kept.link.request])
    assert stage2.follow_calculation("nhân đôi lên", ledger.recall(kind="calculation")) is None


def test_the_caller_may_choose_the_sentence():
    found = arithmetic.solve("18 nhân 18")
    assert arithmetic.say(found, choose=lambda forms: forms[-1]) == arithmetic.sentences(found)[-1] % 324
    assert len({arithmetic.say(found, turn=turn) for turn in range(16)}) == 16
    assert arithmetic.sentences(arithmetic.solve("5 chia 0")) == ()
    assert arithmetic.say(arithmetic.solve("5 chia 0"), choose=None).startswith("Mình không chia")


def test_the_nghe_an_set_has_every_form():
    found = lines.load("nghe_an")
    kinds = [SimpleNamespace(refusal=None, missing=None, about=about, kind=kind)
             for about, kind in ((True, "expression"), (False, "expression"), (False, "time"), (False, "remaining"), (False, "duration"))]
    forms = {form for kind in kinds for form in arithmetic.sentences(kind)} | {"Khoảng %s nhé."}
    for form in forms:
        for value in ("1,41", "âm 3", "2 giờ 5 phút"):
            said = form % value
            said = said[0].upper() + said[1:]
            other = found.one(said)
            assert other and other.lower() != said.lower() and value in other.lower()
