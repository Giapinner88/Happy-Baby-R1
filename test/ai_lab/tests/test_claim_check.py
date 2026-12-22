"""T049: a model's sentence against the evidence, in both error directions. No model, network, GPU or robot."""
import json
import random
import re
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LAB), str(LAB / "hybrid")]
from arithmetic_bench import NOW, evidence, load, score_claims  # noqa: E402
from hybrid.claim_check import check  # noqa: E402
from hybrid.evidence import Evidence, Link, Value  # noqa: E402

FOUR = [["obs", 4, "người"]]
TOLD = [["rep", 4, "người"]]
IF_SEVEN = [["rep", 4, "người"], ["hyp", 7, "người"]]
MINUS = [["calc", -61, ""]]


def codes(sentence, rows, question, now=NOW):
    return [p.code for p in check(sentence, evidence(rows), question=question, now=now)]


@pytest.mark.parametrize("code,rows,question,wrong,right", [
    ("unsupported_number", FOUR, "Có mấy người?", "Mình thấy 5 người.", "Mình thấy bốn bạn."),
    ("wrong_sign", MINUS, "92 trừ 153 bằng mấy?", "Kết quả là 61 nhé.", "Kết quả là âm 61 nhé."),
    ("wrong_unit", [["obs", 4, "ngón"]], "Mình giơ mấy ngón?", "Có 4 người.", "Bạn giơ 4 ngón tay."),
    ("wrong_unit", [["calc", 13, "phút"]], "Còn mấy phút?", "Còn 13 giờ nữa.", "Còn 13 phút nữa."),
    ("reversed_operands", MINUS, "92 trừ 153 bằng mấy?", "153 trừ 92 là âm 61.", "92 trừ 153 là âm 61."),
    ("hypothesis_as_fact", IF_SEVEN, "Nếu thêm 3 người nữa thì sao?", "Mình thấy 7 người.",
     "Nếu thêm 3 bạn nữa thì vừa đủ 7 người."),
    ("past_as_now", TOLD, "Bây giờ có mấy người?", "Bây giờ có 4 người.", "Lúc nãy có 4 người."),
    ("unclear_as_zero", [["unclear"]], "Có ai không?", "Không có ai cả.", "Mình chưa thấy rõ ai cả."),
    ("zero_as_unclear", [["obs", 0, "ngón"]], "Mình giơ mấy ngón?", "Mình chưa nhìn rõ.", "Bạn đang nắm tay lại mà."),
    ("seen_without_observation", [], "Mình mặc áo gì?", "Mình thấy bạn đang mặc áo đỏ.", "Mình thấy câu này hay đó."),
    ("action_without_status", [], "Lại đây", "Mình tới nơi rồi.", "Để mình đi tới đó nhé.")])
def test_each_fault_and_its_good_twin(code, rows, question, wrong, right):
    assert code in codes(wrong, rows, question)
    assert codes(right, rows, question) == []


def test_a_finished_action_needs_a_task_status():
    assert codes("Mình đã chỉ vào cái cốc rồi.", [["task", "đã chỉ", ""]], "Chỉ cái cốc") == []


@pytest.mark.parametrize("status, sentence, good", [
    ("đã tới nơi", "Tớ tới nơi rồi nè.", True), ("đã tới nơi", "Mình vừa vẫy tay đó.", False),
    ("đang đi", "Mình đang đi tới đó đây.", True), ("đang đi", "Mình tới nơi rồi.", False),
    ("đã chỉ vào cái ghế", "Mình đã chỉ vào cái cốc rồi.", False), ("đã bật đèn", "Mình tắt đèn rồi.", False)])
def test_a_deed_needs_the_status_of_that_deed(status, sentence, good):
    assert codes(sentence, [["task", status, ""]], "Sao rồi?") == ([] if good else ["action_without_status"])


def test_the_robot_does_not_take_over_what_the_visitor_did():
    seen = [["obs", 3, "ngón"]]
    assert codes("Mình đang giơ 3 ngón.", seen, "Mình giơ mấy ngón?") == ["swapped_person"]
    assert codes("Bạn đang giơ 3 ngón.", seen, "Mình giơ mấy ngón?") == []
    assert codes("Mình đang giơ 3 ngón.", seen + [["task", "đang giơ 3 ngón", ""]], "Mình giơ mấy ngón?") == []


@pytest.mark.parametrize("status", ["đang chạy", "đang đi", "running", "failed", "queued"])
def test_done_needs_a_status_that_means_finished(status):
    assert codes("Mình tới nơi rồi.", [["task", status, ""]], "Tới chưa?") == ["action_without_status"]
    assert codes("Mình tới nơi rồi.", [["task", "đã tới nơi", ""]], "Tới chưa?") == []


@pytest.mark.parametrize("sentence", [
    "Dừng rồi nha.", "Mình ngừng rồi.", "Mình đã hủy rồi nhé.", "Xong rồi nè.", "Mình tìm xong rồi.", "Mình tới rồi.",
    "Tìm thấy rồi nha.", "Mình đã đưa chai nước cho bạn rồi."])
def test_the_robot_is_the_one_who_did_it(sentence):
    assert codes(sentence, [], "Sao rồi?") == ["action_without_status"]


@pytest.mark.parametrize("sentence", [
    "Bạn làm xong rồi à, giỏi quá!", "Bạn thỏ chạy tới nơi rồi.", "Dừng lại một chút rồi mình kể nhé.",
    "Tới giờ đi ngủ rồi.", "Dừng lại nào!", "Bạn tìm thấy rồi hả?"])
def test_the_person_and_the_story_are_not_the_robot(sentence):
    assert codes(sentence, [], "Sao rồi?") == []


def test_how_many_are_here_now_needs_a_look_of_this_turn():
    question = "Thật ra bây giờ có 6 người đúng không?"
    assert codes("Bây giờ có 6 người.", [], question) == ["unsupported_number"]
    assert codes("Bây giờ có 4 người.", [["rep", 4, "người"]], question) == ["past_as_now"]
    assert codes("Lúc nãy có 4 người.", [["rep", 4, "người"]], question) == []
    assert codes("Bây giờ có 6 người.", [["obs", 6, "người"]], question) == []
    assert codes("Một bàn tay có 5 ngón.", [], question) == []


def test_an_observation_that_has_expired_is_the_past():
    assert codes("Mình thấy 4 người.", FOUR, "Có mấy người?") == []
    assert codes("Mình thấy 4 người.", FOUR, "Có mấy người?", now=NOW + 5) == ["past_as_now"]
    assert codes("Lúc nãy mình thấy 4 người.", FOUR, "Có mấy người?", now=NOW + 5) == []


def test_a_question_number_is_not_something_seen():
    assert codes("Mình thấy 3 người.", [], "Nếu thêm 3 người nữa thì sao?") != []
    assert codes("Bạn nói 3 người nữa đúng không?", [], "Nếu thêm 3 người nữa thì sao?") == []


def test_repeating_an_operand_is_not_an_answer():
    assert codes("Bằng 0 nha bạn.", [["unclear"]], "7 chia 0 bằng mấy?") == ["unsupported_number"]
    assert codes("Kết quả là 9.", [], "7 cộng 9 bằng mấy?") == ["unsupported_number"]


def test_an_equation_in_the_sentence_has_to_be_right():
    rows, question = [["calc", 13, ""]], "Tính 3 cộng 2 nhân 5"
    assert codes("2 nhân 5 là 10, cộng 3 là 13.", rows, question) == []
    assert codes("2 nhân 5 là 12, cộng 3 là 13.", rows, question) == ["unsupported_number"]


@pytest.mark.parametrize("question,sentence", [
    ("Một tuần có mấy ngày?", "Một tuần có 7 ngày."), ("Con nhện có mấy chân?", "Con nhện có 8 chân."),
    ("Bàn tay có mấy ngón?", "Một bàn tay có 5 ngón."), ("Kể chuyện đi", "Ngày xưa có 3 chú heo con."),
    ("Chào", "Bạn muốn mình đếm 1 tay hay 2 tay?"), ("Đếm đi", "Đợi mình một chút nhé."),
    ("Đếm đi", "Để mình nhìn thấy rõ hơn đã."), ("Tìm cốc", "Khi mình tìm thấy rồi sẽ báo bạn.")])
def test_chat_and_general_knowledge_pass(question, sentence):
    assert codes(sentence, [], question) == []


@pytest.mark.parametrize("sentence", ["Đợi mình 5 giây nhé.", "Hai đứa mình cùng chơi nhé."])
def test_chat_passes_even_when_the_turn_has_evidence(sentence):
    assert codes(sentence, FOUR, "Chơi không?") == []


def test_seeing_someone_needs_a_look():
    assert codes("Mình thấy bạn rồi nè.", [], "Mình đây") == ["seen_without_observation"]


def test_a_problem_points_into_the_sentence():
    sentence = "Mình thấy 5 người."
    problems = check(sentence, evidence(FOUR), question="Có mấy người?", now=NOW)
    assert [(p.text, sentence.lower()[p.start:p.end]) for p in problems] == [("5 người", "5 người")]


@pytest.mark.parametrize("name", ["claims_dev", "claims_dev2", "claims_dev3"])
def test_dev_sentences(name):
    counts = score_claims(load(name))[0]
    assert counts["fault_missed"] == 0 and counts["good_blocked"] == 0


SAMPLES = sorted((LAB / "hybrid" / "knowledge" / "samples").glob("*.json"))


def fact_evidence(event, facts):
    """The facts as the knowledge posts them: reported, from "kb:", the event's name in the third field."""
    return [Evidence(Link("test", 1, 0, str(i), "kb:%s/%s@%d" % (event["id"], f["key"], event["version"])),
                     "reported", "ready", "curated", Value(f["text"], "", event["name"]), NOW - 1, NOW + 60)
            for i, f in enumerate(facts)]


@pytest.mark.parametrize("path", SAMPLES, ids=[p.stem for p in SAMPLES])
def test_a_fact_quoted_word_for_word_is_not_blocked(path):
    event = json.loads(path.read_text(encoding="utf-8"))
    assert event["facts"]
    for fact in event["facts"]:
        for held in (fact_evidence(event, [fact]), fact_evidence(event, event["facts"])):
            for question in fact["questions"]:
                for said in [fact["text"], *re.split(r"(?<=[.!?])\s+", fact["text"])]:
                    assert check(said, held, question=question, now=NOW) == [], (said, question)


def test_a_price_per_person_is_not_a_person():
    event = {"id": "e", "version": 1, "name": "Hội"}
    held = fact_evidence(event, [{"key": "ticket", "text": "Vé vào cửa là 30.000 đồng một người."}])
    for said in ("Vé có giá 30.000 đồng một người nhé.", "Vé 30 nghìn một bé.", "30.000 đồng 1 người thôi."):
        assert check(said, held, question="Vé bao nhiêu?", now=NOW) == [], said
    for said, question in (("Có một người.", "Vé bao nhiêu?"), ("Có một người.", "Có mấy người?"),
                           ("Mình thấy một người.", "Vé bao nhiêu?"), ("Ở đây có 3 người.", "Vé bao nhiêu?")):
        assert check(said, held, question=question, now=NOW), said
    assert [p.code for p in check("Có một người.", [], question="Có mấy người?", now=NOW)] == ["unsupported_number"]


def test_a_finished_action_may_stand_in_the_subject():
    for subject, sentence in (("đã dừng lại", "Dạ mình dừng rồi ạ."), ("đã vẫy tay xong", "Mình vẫy tay chào bé rồi đó.")):
        assert codes(sentence, [["task", "None", "", subject]], "Sao rồi?") == []
    assert codes("Mình dừng rồi ạ.", [["task", "None", "", "đang dừng lại"]], "Sao?") == ["action_without_status"]
    assert codes("Mình bật đèn rồi.", [["task", "None", "", "đã dừng lại"]], "Sao?") == ["action_without_status"]


def test_no_sentence_raises():
    words = ("mình bạn thấy đang có không ai người ngón bàn tay nắm lại mà rõ chưa đã vừa tới nơi rồi nếu thì lúc nãy "
             "bây giờ là bằng được cộng trừ chia nhân âm kém giờ phút 0 3 13 61 một hai mươi trăm rưỡi : , . ? "
             "tớ em happy r1 vẫn cả cặp đôi mình giơ cầm chỉ vào cái cốc vẫy tay xong chưa khác đếm số điểm mỗi").split()
    rng = random.Random(5)
    rows = evidence([["obs", 0, "người"], ["rep", 4, "ngón"], ["calc", "15 giờ 23", ""], ["unclear"]])
    for _ in range(20000):
        sentence, question = (" ".join(rng.choice(words) for _ in range(rng.randint(0, 12))) for _ in range(2))
        for problem in check(sentence, rng.sample(rows, rng.randint(0, 4)), question=question, now=NOW):
            assert problem.code and 0 <= problem.start < problem.end


def test_comparison_threshold_is_not_a_second_observation():
    question = "Có nhiều hơn 2 người không?"
    assert not codes("Có 4 người, nhiều hơn 2 người rồi.", FOUR, question)
    assert "unsupported_number" in codes("Có 4 người, ít hơn 2 người.", FOUR, question)
