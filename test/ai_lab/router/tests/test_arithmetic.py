"""T040, T045: the sums and the numbers behind them. No model, network, GPU or robot."""
import random
import re
import sys
from fractions import Fraction
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(LAB), str(LAB / "hybrid")]
from arithmetic_bench import load, score_sums  # noqa: E402
from hybrid.arithmetic import Result, apply, change, say, solve, to_evidence  # noqa: E402
from hybrid.evidence import Ledger, Rejected  # noqa: E402
from hybrid.numbers_vi import find, read, write  # noqa: E402

B3 = "14 giờ 35 bắt đầu, mất 48 phút, lúc 15 giờ 10 còn mấy phút?"


@pytest.mark.parametrize("text,value", [
    ("1.500", 1500), ("3,5", Fraction(7, 2)), ("3.5", Fraction(7, 2)), ("1.500,5", Fraction(3001, 2)),
    ("1,500,000", 1500000), ("0,500", Fraction(1, 2)), ("mười lăm", 15), ("hai mươi mốt", 21), ("hai mươi tư", 24),
    ("ba mươi nhăm", 35), ("hai lăm", 25), ("một trăm linh năm", 105), ("một trăm lẻ tám", 108), ("trăm rưỡi", 150),
    ("một trăm năm mươi", 150), ("nghìn rưỡi", 1500), ("hai triệu rưỡi", 2500000), ("một tỷ hai trăm triệu", 12 * 10**8),
    ("ba phẩy năm", Fraction(7, 2)), ("ba phẩy không năm", Fraction(61, 20)), ("âm sáu mươi mốt", -61),
    ("nửa", Fraction(1, 2)), ("một phần tư", Fraction(1, 4)), ("hai chục", 20), ("2 triệu", 2000000), ("năm", 5)])
def test_read(text, value):
    assert read(text) == value and type(read(text)) is type(value)


@pytest.mark.parametrize("text", [
    "1,500", "trăm hai", "nghìn hai", "triệu hai", "hai triệu năm trăm", "hai ba", "mười năm", "trăm", "ba bạn",
    "hai rưỡi", "mấy", "", "1.5.5", "9" * 40])
def test_read_refuses_what_is_unclear(text):
    assert read(text) is None


def test_write():
    assert write(-61) == "âm sáu mươi mốt"
    assert write(1005) == "một nghìn không trăm linh năm"
    assert write(1000500) == "một triệu không nghìn năm trăm"
    assert write(Fraction(5, 4)) == "một phẩy hai mươi lăm"
    for bad in (Fraction(1, 3), 10**12):
        with pytest.raises(ValueError):
            write(bad)


def test_write_then_read_is_exact():
    rng = random.Random(1)
    numbers = list(range(-200, 2100)) + list(range(-10000, 1000001, 997)) + [10**6, 10**9 + 5, 10**12 - 1]
    numbers += [Fraction(rng.randint(-10**6, 10**6), 10 ** rng.randint(1, 4)) for _ in range(500)]
    assert [n for n in numbers if read(write(n)) != n] == []


@pytest.mark.parametrize("sentence", [
    "Năm nay ba mẹ cho mình một chút quà nhé.", "Không sao, để mình tư vấn cho.", "Cơm chín rồi đó.",
    "Đó là một ý hay, mình kể một câu chuyện nhé.", "Bạn là một người tốt.", "Chờ mình một phút nhé.",
    "Hôm nay là thứ hai.", "Chúc mừng năm mới!", "Hai ba hôm nữa nhé."])
def test_ordinary_words_are_not_numbers(sentence):
    assert find(sentence) == []


def test_find_reports_place_sign_and_unit():
    sentence = "có bốn bạn, 3 ngón tay, 1 tiếng rưỡi và âm 61 nhé"
    found = find(sentence)
    assert [(n.value, n.unit) for n in found] == [(4, "người"), (3, "ngón"), (Fraction(3, 2), "giờ"), (-61, "nhé")]
    assert [sentence[n.start:n.unit_end] for n in found[:3]] == ["bốn bạn", "3 ngón tay", "1 tiếng rưỡi"]
    assert sentence[found[3].start:found[3].end] == "âm 61" and not found[3].known
    assert [n.value for n in find("92-153 và -5")] == [92, 153, -5]


@pytest.mark.parametrize("text,value,unit", [
    (B3, 13, "phút"),
    ("14 giờ 35 bắt đầu mất 48 phút lúc 15 giờ 10 còn mấy phút", 13, "phút"),  # no commas, as speech arrives
    ("mười bốn giờ ba mươi lăm bắt đầu, mất bốn mươi tám phút, lúc mười lăm giờ mười còn mấy phút", 13, "phút"),
    ("23 giờ 30 bắt đầu, mất 1 tiếng, qua đêm, lúc 0 giờ 10 còn mấy phút", 20, "phút"),
    ("từ 8 giờ đến 9 giờ sáng hôm sau là mấy tiếng", 25, "giờ"),
    ("từ 22 giờ đến 6 giờ là bao lâu", 480, "phút"),  # a night, said from one end to the other
    ("bây giờ là 14 giờ 35, 48 phút nữa là mấy giờ", "15 giờ 23", "")])
def test_clock(text, value, unit):
    result = solve(text)
    assert (result.value, result.unit, result.missing) == (value, unit, None)


@pytest.mark.parametrize("text,missing", [
    ("23 giờ 30 bắt đầu, mất 1 tiếng, lúc 0 giờ 10 còn mấy phút", "day"),
    ("14 giờ 35 bắt đầu, mất 48, lúc 15 giờ 10 còn mấy phút", "unit"),
    ("14 giờ 35 bắt đầu, mất 48 phút, còn mấy phút", "now"),
    ("mất 48 phút, lúc 15 giờ 10 còn mấy phút", "start"),
    ("bắt đầu lúc 14 giờ 35, lúc 15 giờ 10 còn mấy phút", "duration"),
    ("12 giờ 50 bắt đầu, mất 30 phút, lúc 1 giờ còn mấy phút", "period"),
    ("từ 8 giờ đến 10 giờ tối là bao lâu", "period"),
    ("từ 6 giờ tối đến 5 giờ là bao lâu", "period"),
    ("12:30", "time_or_division"), ("12:30 là mấy", "time_or_division"), ("15 cộng", "operand")])
def test_asks_for_the_one_missing_thing(text, missing):
    result = solve(text)
    assert result.missing == missing and result.value is None and say(result).endswith("?")


@pytest.mark.parametrize("text", [
    "đừng tính 2+2", "không phải 2 cộng 3", "1+2 rồi dừng", "2 cộng 3 rồi đi tới đó", "5+6=9",
    "14 giờ 35 bắt đầu, mất 48 phút, phòng có 3 người, lúc 15 giờ 10 còn mấy phút",  # a fact too many
    "14 giờ 35 bắt đầu, mất 48 phút, lúc 16 giờ còn mấy phút",                        # already over
    "bắt đầu lúc 14 giờ còn mấy phút",                                                # two things missing
    "4 người thêm 3 quả bóng là mấy", "10 phút cộng 5", "2 cộng mấy", "__import__(\"os\")", "2**12",
    "1+1+1+1+1+1+1", "((((1+1))))+1", "99999999999999999 cộng 1", "1000000000 nhân 1000000000", "1+" * 100 + "1",
    "1,500 cộng 1", "Một năm có mấy tháng?", "", "?"])
def test_left_to_the_model(text):
    assert solve(text) is None


def test_refusals_carry_a_reason():
    for text, reason in (("8 chia 0", "division_by_zero"), ("6 : 0", "division_by_zero"),
                         ("3 chia mở ngoặc 2 trừ 2 đóng ngoặc", "division_by_zero"),
                         ("2 mét cộng 3 ki-lô-gam", "mixed_units"), ("3 mét bằng mấy phút", "mixed_units")):
        result = solve(text)
        assert result.refusal == reason and result.value is None and say(result)


def test_operand_order_is_kept_and_never_spoken():
    assert solve("92 trừ 153").form == "92 - 153" and solve("153 trừ 92").form == "153 - 92"
    assert say(solve("92 trừ 153")) == "Kết quả là âm 61 nhé."
    assert say(solve("1 chia 3")) == "Kết quả là 1 phần 3 nhé."
    assert say(solve(B3)) == "Còn 13 phút nữa nhé."
    assert say(solve("từ 8 giờ 15 đến 10 giờ là bao lâu")) == "Là 105 phút, tức là 1 giờ 45 phút nhé."
    assert say(solve("từ 8 giờ đến 9 giờ sáng hôm sau là bao lâu")) == "Là 1500 phút, tức là 25 giờ nhé."
    assert say(solve("7 chia 2")) == "Kết quả là 3,5 nhé."


@pytest.mark.parametrize("text,answer", [  # every question the SENSE002 pilot answers, answered the same way
    ("35 nhân 12 bằng bao nhiêu?", 420), ("7 cộng 9", 16), ("7 chia 2", Fraction(7, 2)),
    ("Tính giúp mình 3 + 2 × 5", 13), ("2 x 3", 6)])
def test_pilot_answers_still_hold(text, answer):
    assert solve(text).value == answer


def test_no_text_is_ever_evaluated():
    for name in ("arithmetic.py", "numbers_vi.py", "claim_check.py"):
        source = (LAB.parents[1] / "voice/hb_voice/kb002" / name).read_text(encoding="utf-8")
        assert not re.search(r"(?<![\w.])(?:eval|exec|compile|__import__)\(|^\s*import ast\b", source, re.M)


def test_results_enter_the_ledger_with_their_state():
    ledger = Ledger("s", lambda: 100.0)
    with pytest.raises(Rejected, match="inactive"):
        to_evidence(ledger, solve("2 cộng 3"))
    ledger.begin()
    done, asked, refused = (to_evidence(ledger, solve(t)) for t in ("92 trừ 153", "12:30", "1 chia 0"))
    assert (done.kind, done.state, done.value.amount, done.reason) == ("calculation", "ready", -61, "92 - 153")
    assert (asked.state, asked.value) == ("unclear", None) and (refused.state, refused.value) == ("failed", None)
    assert to_evidence(ledger, solve("14 giờ 35 thêm 48 phút là mấy giờ")).value.amount == "15 giờ 23"
    assert ledger.usable()[0] is done


@pytest.mark.parametrize("text, value", [
    ("tổng của 5 và 7 là bao nhiêu", 12), ("hiệu của 5 và 7", -2), ("lấy 8 nhân 4 rồi trừ 2 là mấy", 30),
    ("5 cộng 5 rồi nhân 2", 20), ("chia 20 làm 4 phần bằng nhau", 5), ("trừ 5 khỏi 20 còn mấy", 15),
    ("Happy ơi, 100 chia đôi là mấy vậy ta", 50)])
def test_spoken_frames(text, value):
    assert solve(text).value == value


def test_the_present_comes_from_the_caller():
    assert solve("48 phút nữa là mấy giờ").missing == "now"
    assert solve("48 phút nữa là mấy giờ", now=(14, 35)).value == "15 giờ 23"
    assert solve("30 phút nữa là mấy giờ", now=(23, 40)).value == "0 giờ 10"  # no doubt about the day here
    assert solve("còn bao lâu nữa đến 10 giờ", now=(21, 45)).value == 15  # the next time a clock shows 10
    # a present that is said wins over the caller's
    assert solve("bây giờ là 3 giờ, 48 phút nữa là mấy giờ", now=(14, 35)).value == "3 giờ 48"


@pytest.mark.parametrize("name", ["dev", "dev2", "dev3"])
def test_dev_cases(name):
    assert score_sums(load(name))[2] == []


@pytest.mark.parametrize("text,value", [
    ("hẹn 9 giờ rưỡi mà 10 giờ 5 mới tới là trễ mấy phút", 35),
    ("mình gửi xe lúc 8 giờ 37 giờ 11 giờ 2 phút rồi đã gửi bao nhiêu phút", 145),  # "giờ" means "now" here
    ("họp hai giờ chiều kéo dài một tiếng rưỡi giờ là ba giờ mười thì còn mấy phút", 20),  # ten past three, pm
    ("xe chạy lúc 6 giờ 45 bây giờ 6 giờ 18 còn mấy phút nữa", 27),  # not started: until it starts
    ("trận banh đá 90 phút nghỉ giữa hiệp 15 phút bắt đầu 19 giờ thì lúc 20 giờ còn mấy phút nữa hết", 45),
    ("ba ca mỗi ca 40 phút giữa hai ca nghỉ 10 phút thì từ đầu đến cuối mất mấy phút", 140),
    ("từ 23 giờ 40 tới 0 giờ 25 là mấy phút", 45)])
def test_the_parts_of_a_time_are_read(text, value):
    result = solve(text)
    assert (result.value, result.unit) == (value, "phút")


@pytest.mark.parametrize("text", [
    "Mình học từ 7 giờ tới 11 giờ mệt quá", "Lúc 3 giờ mẹ đón mình rồi", "Chờ mình mấy phút nha",
    "Mẹ đi từ 7 giờ đến 8 giờ mấy phút mới về", "từ 8 giờ đến 10 giờ mà không mất bao lâu",
    "bắt đầu 9 giờ dài 30 phút còn mấy phút thì nhắc mình",
    "từ 7 giờ đến 9 giờ, đi từ nhà tới trường mất bao lâu"])
def test_a_time_said_in_passing_is_left_alone(text):
    assert solve(text) is None and solve(text, now=(14, 35)) is None


def test_the_unit_is_said_back_and_kept_under_one_name():
    ledger = Ledger("s", lambda: 100.0)
    ledger.begin()
    for text, spoken_unit, kept in (("4500 gam là mấy ký", "ký", "ki-lô-gam"), ("8 bạn trừ 3 bạn", "bạn", "người"),
                                    ("mét rưỡi là bao nhiêu phân", "phân", "xăng-ti-mét")):
        result = solve(text)
        assert result.unit == spoken_unit and spoken_unit in say(result)
        assert to_evidence(ledger, result).value.unit == kept


@pytest.mark.parametrize("text,words,value", [
    ("nếu 3 người đi về thì còn mấy", "3 người đi về", 4),
    ("rồi có một người vô nữa thì sao", "có một người vô nữa", 8),
    ("giả sử mỗi người dẫn thêm một người nữa thì tổng là mấy", "mỗi người dẫn thêm một người nữa", 14),
    ("nếu thêm hai ông bà nội nữa thì mấy người", "thêm hai ông bà nội nữa", 9),
    ("nếu bỏ hai chú bảo vệ ra thì còn mấy khách", "bỏ hai chú bảo vệ ra", 5),
    ("rồi đoàn mười khách tới nữa thì tổng khách là mấy", "đoàn mười khách tới nữa", 17),
    ("nếu thêm 3", "thêm 3", 10)])
def test_a_change_is_read_in_many_words(text, words, value):
    ledger = Ledger("s", lambda: 100.0)
    ledger.begin()
    base = to_evidence(ledger, solve("7 người cộng 0 người"))
    assert change(text) == words and apply(ledger, base, text).value.amount == value


@pytest.mark.parametrize("text,value", [
    ("cụp hai ngón xuống thì còn mấy", 1), ("nếu gập một ngón lại thì sao", 2), ("gấp hai ngón lại thì còn mấy", 1),
    ("nếu tay kia cũng giơ y vậy thì tổng mấy ngón", 6), ("thêm hai ngón nữa là mấy", 5)])
def test_fingers_fold_and_come_up(text, value):
    ledger = Ledger("s", lambda: 100.0)
    ledger.begin()
    base = to_evidence(ledger, solve("3 ngón cộng 0 ngón"))
    assert apply(ledger, base, text).value.amount == value


@pytest.mark.parametrize("text", [
    "nếu 3 người đó đói thì sao", "có một người bán bánh", "nếu 2 con chó chạy vào thì sao", "cụp hai ngón xuống",
    "bỏ hai chú bảo vệ ra", "rủ thêm 2 bạn nữa đi chơi", "nếu thêm ba mẹ nó nữa thì sao", "3 bạn về nhà rồi",
    "nếu 2 người tới muộn thì sao", "nếu thêm 3 người thì vui không", "nếu gập một ngón lại thì sao"])
def test_what_changes_no_count_of_people(text):
    ledger = Ledger("s", lambda: 100.0)
    ledger.begin()
    assert apply(ledger, to_evidence(ledger, solve("7 người cộng 0 người")), text) is None


def test_the_other_hand_needs_a_free_hand():
    ledger = Ledger("s", lambda: 100.0)
    ledger.begin()
    assert apply(ledger, to_evidence(ledger, solve("7 ngón cộng 0 ngón")), "nếu tay kia cũng giơ y vậy thì sao") is None


def test_no_input_raises():
    words = ("một hai ba năm mươi mười trăm nghìn triệu linh phẩy rưỡi nửa âm phần cộng trừ nhân chia thêm bớt gấp đôi "
             "mở ngoặc đóng giờ phút kém từ đến lúc bắt đầu mất còn mấy bao nhiêu nữa nếu thì sao người bạn cái của "
             "đổi ra mét gam là bằng 0 1 7 12 1.500 3,5 : / ( ) - + * x % ? , . hôm sau sáng chiều tối "
             "tổng hiệu tích thương của và với lấy đem rồi xong chia đôi lần lên đi khỏi làm thành đều phần cho số sau "
             "happy robot r1 ơi còn bây giờ từ giờ").split()
    rng, ledger = random.Random(3), Ledger("s", lambda: 100.0)
    ledger.begin()
    base = to_evidence(ledger, solve("2 cộng 2"))
    for _ in range(20000):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(1, 14)))
        find(text), read(text), apply(ledger, base, text)
        result = solve(text, now=(rng.randrange(24), rng.randrange(60)) if rng.random() < 0.5 else None)
        assert result is None or isinstance(result, Result) and say(result)
