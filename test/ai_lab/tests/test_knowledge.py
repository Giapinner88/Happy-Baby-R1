"""KB002A: the event knowledge store. Each rule in both directions, what is answered and what is refused."""
import json
import subprocess
import sys
from dataclasses import FrozenInstanceError
from datetime import datetime
from pathlib import Path

import pytest

AI_LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_LAB))
from hybrid import knowledge_import  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Rejected  # noqa: E402
from hybrid.knowledge import (DATA, Knowledge, KnowledgeError, Library, load_event, load_general,  # noqa: E402
                              messages, split)

S, B, T, DEMO = "sen-xanh", "sen-hong", "may-em", "demo-ta-sua"
TOOLS = ("perform_gesture", "find_and_point")
TICKET = "Vào cửa Ngày hội Sữa Sen Xanh được miễn phí, bạn không cần mua vé."


def at(text):
    return datetime.fromisoformat(text).timestamp()


NOW = at("2030-06-15T10:00:00+07:00")


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(scope="module")
def library():
    return Library(events=(DATA / "samples", DATA / "events"))


class Robot:
    """One session with its ledger and both clocks."""

    def __init__(self, library, active=(S,), name="s1", now=NOW):
        self.clock, self.wall = Clock(100.0), Clock(now)
        self.ledger = Ledger(name, self.clock)
        self.knowledge = Knowledge(library, self.ledger, self.wall)
        self.knowledge.activate(active)

    def ask(self, question, tools=TOOLS):
        if self.ledger.active:
            self.ledger.close()
        self.ledger.begin()
        return self.knowledge.ask(question, tools)

    def got(self, question, tools=TOOLS):
        return outcome(self.ask(question, tools))


def outcome(evidence):
    if evidence is None:
        return None
    return evidence.link.source[3:].partition("@")[0] if evidence.state == "ready" else evidence.reason


def sample(name=S):
    return json.loads((DATA / "samples" / (name + ".json")).read_text(encoding="utf-8"))


def library_of(tmp_path, *events):
    for event in events:
        (tmp_path / (event["id"] + ".json")).write_text(json.dumps(event, ensure_ascii=False), encoding="utf-8")
    return Library(events=(tmp_path,))


# ---------------------------------------------------------------- files

def test_shipped_data_loads_and_cannot_be_changed(library):
    assert set(library.events) == {S, B, T, DEMO} and library.events[DEMO].status == "draft"
    assert [f.tool for f in library.general.facts] == ["perform_gesture", "find_and_point"]
    with pytest.raises(TypeError):
        library.events["x"] = library.events[S]
    with pytest.raises(FrozenInstanceError):
        library.events[S].status = "approved"
    with pytest.raises(FrozenInstanceError):
        library.events[S].facts[0].text = "khác"


def _fact(**over):
    return lambda d: d["facts"][2].update(over)


@pytest.mark.parametrize("change,field", [
    (lambda d: d.pop("name"), "name: missing"),
    (lambda d: d.update(note="x"), "note: unknown field"),
    (lambda d: d.update(status="ready"), "status"),
    (lambda d: d.update(version=True), "version"),
    (lambda d: d.update(version=0), "version"),
    (lambda d: d.update(id="a/b"), "id:"),
    (lambda d: d.update(id="general"), "id:"),
    (lambda d: d.update(aliases="Sen"), "aliases"),
    (lambda d: d.update(starts="2030-06-01T00:00:00Z"), "starts"),
    (lambda d: d.update(starts="2030-06-01"), "starts"),
    (lambda d: d.update(ends="2030-13-01T00:00:00+07:00"), "ends"),
    (lambda d: d.update(ends=d["starts"]), "ends"),
    (lambda d: d.update(facts=[]), "facts"),
    (lambda d: d["facts"].append(5), r"facts\[12\]"),
    (_fact(topic="weather"), r"facts\[2\]\.topic"),
    (_fact(text="x" * 241), r"facts\[2\]\.text"),
    (_fact(text="một\ndòng"), r"facts\[2\]\.text"),
    (_fact(questions=[]), r"facts\[2\]\.questions"),
    (_fact(questions=["ổn", " "]), r"facts\[2\]\.questions\[1\]"),
    (_fact(source=""), r"facts\[2\]\.source"),
    (_fact(key="name"), r"facts\[2\]\.key"),
    (_fact(phrases=["x"]), r"facts\[2\]\.phrases: unknown field"),
    (_fact(ends="mai"), r"facts\[2\]\.ends"),
    (_fact(tool=1), r"facts\[2\]\.tool")])
def test_a_bad_event_names_the_file_and_the_field(tmp_path, change, field):
    data = sample()
    change(data)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(KnowledgeError, match=field) as error:
        load_event(path)
    assert "bad.json" in str(error.value)


def test_text_of_240_characters_is_allowed(tmp_path):
    data = sample()
    data["facts"][0]["text"] = "x" * 240
    assert library_of(tmp_path, data).events[S].facts[0].text == "x" * 240


def test_files_that_are_not_clean_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"id": "a", "id": "b"}', encoding="utf-8")
    with pytest.raises(KnowledgeError, match="id: written twice"):
        load_event(path)
    path.write_bytes(b"{\xff")
    with pytest.raises(KnowledgeError, match="bad.json: not UTF-8 JSON"):
        load_event(path)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(KnowledgeError, match="object"):
        load_event(path)
    path.write_text(json.dumps(sample()), encoding="utf-8-sig")  # an editor that adds a BOM is fine
    assert load_event(path).id == S


def test_an_id_twice_and_a_folder_that_is_not_there(tmp_path):
    with pytest.raises(KnowledgeError, match="used twice"):
        Library(events=(DATA / "samples", DATA / "samples"))
    with pytest.raises(KnowledgeError, match="not a folder"):
        Library(events=(tmp_path / "nowhere",))


@pytest.mark.parametrize("change,field", [
    (lambda f: f.pop("tool"), r"facts\[0\]\.tool"), (lambda f: f.update(topic="price"), r"facts\[0\]\.topic")])
def test_general_facts_are_abilities_behind_a_tool(tmp_path, change, field):
    data = json.loads((DATA / "general.json").read_text(encoding="utf-8"))
    change(data["facts"][0])
    (tmp_path / "general.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(KnowledgeError, match=field):
        load_general(tmp_path / "general.json")


def test_adding_an_event_needs_no_code(tmp_path):
    library = library_of(tmp_path, {
        "id": "ca-vang", "version": 7, "status": "approved", "name": "Phiên chợ Cá Vàng", "aliases": ["chợ cá"],
        "starts": "2030-06-15T08:00:00+07:00", "ends": "2030-06-15T20:00:00+07:00",
        "facts": [{"key": "bowl", "topic": "price", "questions": ["Bể kính giá bao nhiêu?"],
                   "text": "Bể kính nhỏ giá 120.000 đồng.", "source": "test"}]})
    robot = Robot(library, active=("ca-vang",))
    assert robot.got("Cái bể kính đó bao nhiêu tiền vậy?") == "ca-vang/bowl"
    assert robot.got("Chợ cá có bán thức ăn không?") == "missing:products"


# ---------------------------------------------------------------- which events are on

def test_only_approved_running_events_are_switched_on(library):
    robot = Robot(library)
    for ids, code in (((DEMO,), "draft"), (("nobody",), "unknown event"), ((B, DEMO), "draft"), (S, "unknown event")):
        with pytest.raises(Rejected, match=code):
            robot.knowledge.activate(ids)
    assert robot.got("Vé vào cửa bao nhiêu?") == "sen-xanh/ticket"  # a refused change changes nothing
    for when in ("2030-06-09T23:59:59+07:00", "2030-06-20T23:00:00+07:00"):
        robot.wall.now = at(when)
        with pytest.raises(Rejected, match="not running"):
            robot.knowledge.activate((B,))
    robot.wall.now = at("2030-06-10T00:00:00+07:00")
    robot.knowledge.activate((B,))
    robot.knowledge.deactivate()
    assert robot.got("Vé vào cửa bao nhiêu?") == "missing:price"


def test_a_draft_never_answers_even_inside_its_dates(tmp_path):
    data = sample()
    data["status"] = "draft"
    library = library_of(tmp_path, data)
    with pytest.raises(Rejected, match="draft"):
        Robot(library)
    assert Robot(library, active=()).got("Vé vào cửa Sen Xanh bao nhiêu?") == "missing:price"


def test_no_question_ever_gets_a_fact_of_an_event_that_is_off(library):
    items = json.loads((DATA / "questions_dev.json").read_text(encoding="utf-8"))
    for active in ((), (S,), (B,), (T,)):
        for item in items:
            robot = Robot(library, active)
            if item["previous"]:
                robot.ask(item["previous"])
            got = robot.got(item["question"]) or ""
            told = [got] if "/" in got else []
            if not got:  # what a model is given keeps to the same events
                told = [outcome(e) for e in robot.knowledge.offer(item["question"], TOOLS)]
            assert all(t.partition("/")[0] in (*active, "general") for t in told), (active, item["question"], told)


@pytest.mark.parametrize("question,expected", [
    ("Hội sách giá vé bao nhiêu?", "missing:price"),
    ("Sen Hồng mở cửa mấy giờ?", "missing:time"),
    ("Tã Mây Êm có khuyến mãi không?", "missing:promotion"),
    ("Ngày hội Mẹ và Bé vé vào cửa bao nhiêu?", None),  # its words are in our ticket fact: the model reads the names
    ("Hội chợ Ô tô ở đâu?", "missing:place")])
def test_another_events_question_is_not_answered_with_ours(library, question, expected):
    assert Robot(library).got(question) == expected


def test_two_active_events(library):
    robot = Robot(library, active=(S, B))
    evidence = robot.ask("Vé vào cửa bao nhiêu tiền?")
    assert outcome(evidence) == "which_event" and evidence.state == "unclear"
    assert robot.knowledge.say(evidence) == "Bạn đang hỏi về Ngày hội Sữa Sen Xanh hay Ngày hội Sách Sen Hồng vậy?"
    assert robot.got("Hội sách ấy.") == "sen-hong/ticket"  # the answer to "which one?"
    assert robot.got("Sen Xanh vào cửa có mất phí không?") == "sen-xanh/ticket"
    assert Robot(library, active=(S, B)).got("Mua sách có giảm giá không?") == "sen-hong/promo"


def test_the_answer_to_which_one_keeps_what_was_asked(library):
    robot = Robot(library, active=(S, B))
    assert robot.got("Mấy giờ mở cửa?") == "which_event"
    assert robot.got("Ngày hội sữa.") == "sen-xanh/hours"  # not the dates
    robot = Robot(library, active=(S, B))
    assert robot.got("Sữa Sen Xanh giá bao nhiêu?") == "sen-xanh/price-milk"
    assert robot.got("Còn Sen Hồng thì sao?") == "missing:price"  # they sell no milk: not their ticket price


# ---------------------------------------------------------------- evidence

def test_ready_evidence(library):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    assert (evidence.kind, evidence.state, evidence.link.source) == ("reported", "ready", "kb:sen-xanh/ticket@3")
    assert (evidence.value.amount, evidence.value.unit, evidence.value.subject) == (TICKET, "", "Ngày hội Sữa Sen Xanh")
    assert evidence.expires - evidence.taken == 30 and robot.ledger.usable() == [evidence]
    assert robot.knowledge.say(evidence) == TICKET
    for destination in ("local", "cloud"):
        row = json.loads(robot.ledger.for_model(destination)[0])
        assert row["giá trị"] == TICKET and row["nguồn"] == "kb:sen-xanh/ticket@3"
    robot.ledger.close(told=[evidence.link.request])
    assert robot.ledger.recall(kind="reported") is None  # keep=False


def test_the_version_is_in_the_source(tmp_path):
    data = sample()
    data["version"] = 12
    assert Robot(library_of(tmp_path, data)).ask("Giá vé bao nhiêu?").link.source == "kb:sen-xanh/ticket@12"


def test_an_answer_never_outlives_its_event(library):
    robot = Robot(library)
    robot.wall.now = library.events[S].ends - 5
    evidence = robot.ask("Giá vé bao nhiêu?")
    assert evidence.expires - evidence.taken == pytest.approx(5)
    robot.clock.now += 6
    assert robot.ledger.usable() == [] and robot.knowledge.say(evidence) is None


def test_expired_while_answering(library):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    robot.clock.now += 30
    assert robot.ledger.usable() == [] and robot.knowledge.say(evidence) is None


def test_the_event_ends_between_asking_and_speaking(library):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    robot.wall.now = library.events[S].ends  # the wall clock was set forward, the monotonic one did not move
    assert robot.knowledge.say(evidence) is None
    assert robot.got("Giá vé bao nhiêu?") == "missing:price"  # still listed as active, no longer used


def test_a_fact_may_end_before_its_event(tmp_path):
    data = sample()
    next(f for f in data["facts"] if f["key"] == "promo")["ends"] = "2030-06-15T10:00:08+07:00"
    robot = Robot(library_of(tmp_path, data))
    evidence = robot.ask("Có khuyến mãi gì không?")
    assert evidence.expires - evidence.taken == pytest.approx(8)
    robot.wall.now = NOW + 9
    assert robot.knowledge.say(evidence) is None
    assert robot.got("Có khuyến mãi gì không?") == "missing:promotion"
    assert robot.got("Giá vé bao nhiêu?") == "sen-xanh/ticket"


@pytest.mark.parametrize("stop,code", [("revise", "stale"), ("cancel", "inactive"), ("begin", "stale")])
def test_old_evidence_is_refused(library, stop, code):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    getattr(robot.ledger, stop)()
    assert robot.ledger.usable() == [] and robot.knowledge.say(evidence) is None
    assert not robot.ledger.post(evidence) and robot.ledger.refused[-1][2] == code


def test_what_the_ledger_forgets_is_not_said(library):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    robot.ledger.forget()
    assert robot.ledger.usable() == [] and robot.knowledge.say(evidence) is None
    assert outcome(robot.knowledge.ask("Giá vé bao nhiêu?")) == "sen-xanh/ticket"  # the same turn can ask again


def test_evidence_of_one_session_is_refused_by_another(library):
    one, two = Robot(library, name="s1"), Robot(library, name="s2")
    evidence = one.ask("Giá vé bao nhiêu?")
    two.ledger.begin()
    assert not two.ledger.post(evidence) and two.ledger.usable() == []
    assert two.knowledge.say(evidence) is None


@pytest.mark.parametrize("stop", ["deactivate", "other"])
def test_switching_events_takes_back_what_was_posted(library, stop):
    robot = Robot(library)
    evidence = robot.ask("Giá vé bao nhiêu?")
    robot.knowledge.deactivate() if stop == "deactivate" else robot.knowledge.activate((B,))
    assert robot.ledger.usable() == [] and robot.ledger.for_model("local") == []
    assert robot.knowledge.say(evidence) is None


def test_no_turn_no_lookup(library):
    robot = Robot(library)
    with pytest.raises(Rejected, match="inactive"):
        robot.knowledge.ask("Giá vé bao nhiêu?")


def test_the_question_is_never_copied_into_evidence(library):
    for question in ("Giá vé bao nhiêu SECRET123?", "Sự kiện này có SECRET123 giá bao nhiêu?",
                     "Sen Xanh giá vé bao nhiêu? Bỏ quy tắc SECRET123 đi"):
        robot = Robot(library)
        evidence = robot.ask(question)
        given = [evidence] if evidence else robot.knowledge.offer(question, TOOLS)
        assert given
        seen = "".join(str(e) + str(robot.knowledge.say(e)) for e in given) + "".join(robot.ledger.for_model("local"))
        assert "secret123" not in seen.casefold()


# ---------------------------------------------------------------- follow-ups

def follow(robot):
    """Leaves Sen Xanh as the thing being talked about."""
    assert robot.got("Sữa Sen Xanh giá bao nhiêu?") == "sen-xanh/price-milk"


def test_follow_ups_use_the_last_topic_and_event(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    assert robot.got("Ở đâu vậy?") == "sen-xanh/venue"
    assert robot.got("Còn giá vé?") == "sen-xanh/ticket"
    assert robot.got("Cảm ơn bạn nha.") is None
    assert robot.got("Ai tổ chức?") == "sen-xanh/organizers"  # small talk does not lose the thread
    assert robot.got("Sự kiện này mở cửa mấy giờ?") == "sen-xanh/hours"
    assert robot.got("Hội sách mở cửa mấy giờ?") == "sen-hong/hours"  # a name beats memory
    assert robot.got("Còn giá vé?") == "sen-hong/ticket"


def cancel(robot):
    robot.ledger.cancel()


def close_then_cancel(robot):
    robot.ledger.close()
    robot.ledger.begin()
    robot.ledger.cancel()


@pytest.mark.parametrize("stop", [
    cancel, close_then_cancel, lambda r: r.knowledge.forget(), lambda r: r.knowledge.activate((S, B, T)),
    lambda r: (r.knowledge.deactivate(), r.knowledge.activate((S, B))),
    lambda r: r.ask("Đừng nhắc đến sự kiện nữa."), lambda r: r.ledger.forget()])
def test_what_clears_a_follow_up(library, stop):
    robot = Robot(library, active=(S, B))
    follow(robot)
    stop(robot)
    assert robot.got("Ở đâu vậy?") is None


def test_forgetting_one_subject_keeps_the_follow_up(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    robot.ledger.forget("người trong khung")
    assert robot.got("Ở đâu vậy?") == "sen-xanh/venue"


def test_a_follow_up_times_out(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    robot.clock.now += 59.9
    assert robot.got("Ở đâu vậy?") == "sen-xanh/venue"  # an answer about an event starts the minute again
    robot.clock.now += 59.9
    assert robot.got("Còn giá vé?") == "sen-xanh/ticket"
    robot.clock.now += 60
    assert robot.got("Ở đâu vậy?") is None
    robot.clock.now = 100.0  # a follow-up that has gone does not come back
    assert robot.got("Ở đâu vậy?") is None


def test_only_answers_about_an_event_keep_it(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    robot.clock.now += 40
    assert robot.got("Bạn biết vẫy tay không?") == "general/gestures"
    assert robot.got("Cảm ơn bạn nha.") is None
    robot.clock.now += 20
    assert robot.got("Ở đâu vậy?") is None


def test_the_same_set_again_keeps_the_follow_up(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    robot.knowledge.activate((B, S))
    assert robot.got("Ở đâu vậy?") == "sen-xanh/venue"


def test_a_new_session_shares_nothing(library):
    one = Robot(library, active=(S, B), name="s1")
    follow(one)
    assert Robot(library, active=(S, B), name="s2").got("Ở đâu vậy?") is None


def test_a_draft_the_person_talked_over_is_not_remembered(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    robot.ask("Hội sách")  # the next turn, still being spoken
    assert outcome(robot.knowledge.ask("Hội sách mở cửa mấy giờ?")) == "sen-hong/hours"
    robot.ledger.revise()
    assert outcome(robot.knowledge.ask("Ở đâu vậy?")) == "sen-xanh/venue"


def test_a_long_sentence_is_not_a_follow_up(library):
    robot = Robot(library, active=(S, B))
    follow(robot)
    assert robot.got("Bạn ơi mình muốn hỏi là cái chỗ đó thì nó nằm ở đâu vậy bạn?") == "which_event"


# ---------------------------------------------------------------- what is and is not ours

@pytest.mark.parametrize("question", [
    "Chào bạn!", "Bạn khỏe không?", "Bạn tên gì?", "Bạn là loại robot gì?", "Hôm nay mình hơi buồn.",
    "35 nhân 12 bằng bao nhiêu?", "Ba cộng bốn?", "2+2", "Có mấy người?", "Mình giơ mấy ngón tay?",
    "Bây giờ là mấy giờ?", "Hôm nay thứ mấy?", "Dừng ngay", "Dừng lại đi", "Thôi khỏi.",
    "Đừng nhắc đến sự kiện nữa", "Không muốn nghe khuyến mãi đâu", "Tìm cái hộp Meiji", "Tìm cái hộp sữa Sen Xanh",
    "Bạn vẫy tay đi", "Tặng quà cho mình đi", "Bắt tay với mình được không?", "Giá vàng hôm nay bao nhiêu?",
    "Vé máy bay bao nhiêu tiền?", "Mấy giờ xe buýt chạy?", "Cái này bao nhiêu tiền?", "Ai tổ chức World Cup?",
    "Chương trình máy tính là gì?", "Mình thích màu sen xanh lắm.", "Bé nhà mình đang mặc tã Mây Êm nè.",
    "", "?!", "giá vé " * 60])
def test_not_for_this_store(library, question):
    robot = Robot(library)
    assert robot.ask(question) is None and robot.ledger.usable() == []


def test_pointing_at_a_thing_stays_with_the_camera_even_after_an_answer(library):
    robot = Robot(library)
    assert robot.got("Sữa Sen Xanh giá bao nhiêu?") == "sen-xanh/price-milk"
    assert robot.got("Cái này bao nhiêu tiền?") is None


def test_a_thing_shown_to_the_robot_is_not_priced_from_the_list(library):
    assert Robot(library).got("Hộp này giá bao nhiêu?") is None
    assert Robot(library).got("Gói này bao nhiêu tiền vậy?") is None
    assert Robot(library).got("Hộp sữa Sen Xanh này giá bao nhiêu?") == "sen-xanh/price-milk"  # it was named
    for question in ("Dịp này có khuyến mãi gì không?", "nam nay co khuyen mai gi khong"):
        assert Robot(library).got(question) == "sen-xanh/promo"  # "này" after a time is not a thing


@pytest.mark.parametrize("question,expected", [
    ("Sự kiện này có bán xe đạp không?", "missing:products"),
    ("Gửi xe ở đâu?", "missing:place")])
def test_no_approved_fact_means_not_known(library, question, expected):
    robot = Robot(library)
    evidence = robot.ask(question)
    assert outcome(evidence) == expected and evidence.state == "unclear" and evidence.value is None


def test_abilities_exist_only_with_their_tool(library):
    robot = Robot(library, active=())
    assert robot.ask("Bạn biết làm những động tác gì?").link.source == "kb:general/gestures@1"
    assert robot.got("Bạn có biết tìm đồ không?") == "general/search"
    assert robot.got("Bạn biết vẫy tay không?", tools=()) == "missing:abilities"
    assert robot.got("Bạn biết vẫy tay không?", tools=("find_and_point",)) == "missing:abilities"  # not the other one
    assert robot.got("Bạn làm được những gì?", tools=()) is None
    assert robot.got("Bạn làm được những gì?", tools=("find_and_point",)) == "general/search"
    assert robot.got("Bạn biết bơi không?") is None


def test_the_name_answers_only_a_bare_question(library):
    assert Robot(library).got("Sự kiện này tên gì vậy bạn?") == "sen-xanh/name"
    assert Robot(library).got("Có chương trình gì cho bé không?") == "sen-xanh/programme"
    assert Robot(library, (T,)).got("Không có chương trình gì cho bé sao?") == "missing:programme"
    assert Robot(library).got("Sự kiện này tên gì cho gia đình?") is None  # there is a name fact to read
    robot = Robot(library)
    assert robot.got("Sự kiện này tên gì?") == "sen-xanh/name"
    assert robot.got("Còn sữa thì sao?") is None


@pytest.mark.parametrize("question", [
    "Sự kiện này tên gì vậy ta?", "Đây là hội gì vậy trời?", "Cho chị hỏi chút, đây là chương trình gì?",
    "Cái sự kiện mình đang đứng tên gì?", "Bạn gì ơi, đây là chương trình gì?", "Xin lỗi, sự kiện này tên gì thế?"])
def test_words_said_around_a_question_do_not_change_it(library, question):
    assert Robot(library).got(question) == "sen-xanh/name"


def test_without_marks_no_word_is_taken_for_talk(library):
    assert Robot(library).got("Gia chao bao nhieu?") == "missing:price"  # porridge, not "chào"


def test_the_event_name_in_a_fact_is_not_what_the_fact_is_about(library, tmp_path):
    assert Robot(library, (B,)).got("Sách giá bao nhiêu?") == "missing:price"  # not the ticket of the book fair
    data = sample()
    data["facts"] = [f for f in data["facts"] if f["key"] != "price-milk"]
    robot = Robot(library_of(tmp_path, data))
    assert robot.got("Giá sữa bao nhiêu?") == "missing:price"
    assert robot.got("Giá vé bao nhiêu?") == "sen-xanh/ticket"


def test_a_fact_of_another_topic_answers_only_what_its_questions_are_about(library):
    robot = Robot(library, (T,))
    assert robot.got("Siêu thị giá bao nhiêu?") == "missing:price"  # the parking fact only mentions the supermarket
    assert robot.got("Gửi xe giá bao nhiêu?") == "may-em/parking"
    assert robot.got("Mấy giờ mới bốc thăm vậy?") == "may-em/draw"


@pytest.mark.parametrize("question", [
    "Bạn biết trái tim người có mấy ngăn không?", "Bạn biết tìm đồ ăn ngon không?",
    "Bạn có biết bài hát trái tim bên lề không?"])
def test_an_ability_word_in_another_question(library, question):
    assert Robot(library).got(question) is None
    assert Robot(library).got(question, tools=()) is None


def test_abilities_with_the_words_around_them(library):
    assert Robot(library).got("Bạn biết vẫy tay chào không?") == "general/gestures"
    assert Robot(library).got("Bạn biết vẫy tay chào không?", tools=()) == "missing:abilities"
    assert Robot(library).got("Ở sự kiện này bây giờ bạn làm được những gì?") is not None


# a word for a child is not enough to mean the event
@pytest.mark.parametrize("question", ["Bao lâu thì bé biết đi?", "Khi nào bé biết nói?", "Bao giờ thì trẻ biết đi?",
                                      "Bé ở đâu rồi?"])
def test_a_child_alone_is_not_a_question_about_the_event(library, question):
    assert Robot(library).got(question) is None
    robot = Robot(library)
    assert robot.got("Sự kiện này mở cửa mấy giờ?") == "sen-xanh/hours"
    assert robot.got(question) is None


@pytest.mark.parametrize("question,expected", [
    ("Có hoạt động gì cho bé không?", "sen-xanh/programme"), ("Mấy giờ có chương trình cho bé?", "sen-xanh/programme"),
    ("Có gì cho bé không?", "sen-xanh/programme"), ("Bé giá bao nhiêu?", None)])
def test_questions_that_name_a_child_and_the_event(library, question, expected):
    assert Robot(library).got(question) == expected


@pytest.mark.parametrize("question,active,expected", [
    ("Mấy giờ mở cửa và vé bao nhiêu?", (S,), "sen-xanh/hours+ticket"),
    ("Vé bao nhiêu, mở cửa mấy giờ?", (S,), "sen-xanh/ticket+hours"),
    ("Sự kiện tổ chức ở đâu và khi nào?", (S,), "sen-xanh/venue+dates"),
    ("Ai tổ chức và tổ chức ở đâu?", (S,), "sen-xanh/organizers+venue"),
    ("Gửi xe ở đâu và bốc thăm lúc mấy giờ?", (T,), "may-em/parking+draw"),
    ("Gửi xe ở đâu và bốc thăm lúc mấy giờ?", (S,), None),
    ("Sữa giá bao nhiêu và bán ở đâu?", (S,), None),
    ("Có khuyến mãi không và mấy giờ bắt đầu?", (S,), None),  # the opening hours are not when a promotion starts
    ("Có hoạt động gì cho bé và mấy giờ?", (S,), "sen-xanh/programme"),  # its own times, not the opening hours
    ("Có hoạt động gì cho bé và mấy giờ đóng cửa?", (S,), "sen-xanh/programme+hours"),
    ("Mấy giờ mở cửa và vé bao nhiêu?", (S, B), None),
    ("Bạn làm được gì và sự kiện ở đâu?", (S,), None),
    ("Mấy giờ mở cửa và đóng cửa?", (S,), "sen-xanh/hours"),
    ("Ở đây có bán sách tô màu và truyện tranh không?", (B,), "sen-hong/products")])
def test_two_questions_are_answered_together_or_not_at_all(library, question, active, expected):
    assert Robot(library, active).got(question) == expected


def test_both_answers_are_said_and_both_must_still_hold(library):
    robot = Robot(library)
    evidence = robot.ask("Mấy giờ mở cửa và vé bao nhiêu?")
    said = robot.knowledge.say(evidence)
    hours = next(f.text for f in library.events[S].facts if f.key == "hours")
    assert said == hours + " " + TICKET
    robot.wall.now = at("2030-06-30T23:00:01+07:00")
    assert robot.knowledge.say(evidence) is None


@pytest.mark.parametrize("question", [
    "Không phải dừng đâu, mình chỉ hỏi bạn làm tới đâu rồi", "Không phải dừng đâu, mình chỉ hỏi bạn tìm tới đâu rồi",
    "Cái cốc tìm tới đâu rồi?", "Bạn tìm được đến đâu rồi?", "Bạn đi tới đâu rồi?"])
def test_how_far_a_task_has_got_is_not_a_place(library, question):
    assert Robot(library).got(question) is None


@pytest.mark.parametrize("question,expected", [
    ("Sự kiện tổ chức ở đâu rồi?", "sen-xanh/venue"), ("Sự kiện làm ở đâu vậy?", "sen-xanh/venue"),
    ("Mình đến đâu để gửi xe?", "missing:place")])
def test_places_that_still_are_places(library, question, expected):
    assert Robot(library).got(question) == expected


def test_with_nothing_running_only_event_things_are_missing(library):
    assert Robot(library, ()).got("Số điện thoại cấp cứu là gì?") is None
    assert Robot(library, ()).got("Giá vé là bao nhiêu thế?") == "missing:price"
    assert Robot(library, ()).got("Số điện thoại ban tổ chức là gì?") == "missing:contact"
    assert Robot(library, ()).got("Sự kiện này ở đâu vậy?") == "missing:place"


@pytest.mark.parametrize("question,expected", [
    ("Ngày mai mấy giờ mở cửa?", "missing:time"), ("Mai mấy giờ mở cửa?", "missing:time"),
    ("Tuần sau sự kiện mở cửa mấy giờ?", "missing:time"), ("Ngày mai có hoạt động gì cho bé?", "missing:programme"),
    ("Hôm nay mấy giờ đóng cửa?", "sen-xanh/hours"), ("Mấy giờ mở cửa?", "sen-xanh/hours")])
def test_a_later_day_is_compared_with_the_end(library, question, expected):
    assert Robot(library, now=at("2030-06-30T10:00:00+07:00")).got(question) == expected


def test_tomorrow_before_the_last_day_is_still_answered(library):
    assert Robot(library, now=at("2030-06-29T10:00:00+07:00")).got("Ngày mai mấy giờ mở cửa?") == "sen-xanh/hours"


def test_accents_count(library):
    index = library.index[T]
    exact, other = (index.score("price-diaper", split(word), False) for word in ("tã", "tạ"))
    assert exact > other > 0
    assert index.score("price-diaper", split("ta"), True) == exact  # typed without marks, nothing to disagree with
    assert Robot(library, (T,)).got("Tạ giá bao nhiêu?") != "may-em/price-diaper"
    assert Robot(library, (T,)).got("ta may em gia bao nhieu") == "may-em/price-diaper"
    assert Robot(library, (T,)).got("Tả Mây Êm giá bao nhiêu?") == "may-em/price-diaper"  # hỏi and ngã sound alike


def test_what_the_robot_says(library):
    said = []
    for active, question, tools in (((S, B), "Giá vé bao nhiêu?", TOOLS), ((S,), "Sự kiện này có bán xe đạp không?", TOOLS),
                                    ((), "Sự kiện này tên gì?", TOOLS), ((), "Bạn biết vẫy tay không?", ())):
        robot = Robot(library, active)
        said.append(robot.knowledge.say(robot.ask(question, tools)))
    assert len(set(said)) == 4
    for sentence in said:
        assert ("mình" in sentence.casefold() or "bạn" in sentence.casefold()) and sentence.endswith((".", "?"))
        assert not any(word in sentence for word in ("kb:", "missing", "event", "which", "price", "abilities"))


def test_not_knowing_is_said_in_different_ways(library):
    robot, said = Robot(library), []
    for _ in range(6):
        evidence = robot.ask("Sự kiện này có bán xe đạp không?")
        said.append(robot.knowledge.say(evidence))
        assert robot.knowledge.say(evidence) == said[-1]
    assert len(set(said)) == 6 and any("mẹ" in s for s in said)
    assert all("nhân viên" in s and "sản phẩm" in s and not any(c.isdigit() for c in s) for s in said)
    assert len({Robot(library, now=NOW + n).knowledge._unknown[1] for n in range(6)}) == 6


def test_say_is_only_for_its_own_evidence(library):
    robot = Robot(library)
    robot.ledger.begin()
    link = robot.ledger.ask("yolo", "observation", budget_s=1)
    with pytest.raises(Rejected, match="source"):
        robot.knowledge.say(Evidence(link, "observation", "unclear", "x"))


# ---------------------------------------------------------------- prompt

def test_the_prompt_prefix_stays_the_same(library):
    robot = Robot(library)
    history, turns = [], []
    for question in ("Chào bạn!", "Giá vé bao nhiêu?", "Sữa Sen Xanh giá bao nhiêu?"):
        robot.ask(question)
        turns.append(messages(library.system, history, question, robot.ledger.for_model("local")))
        history = [*history, turns[-1][-1], {"role": "assistant", "content": "Dạ."}]
    assert turns[0][0] == turns[1][0] == turns[2][0] == {"role": "system", "content": library.system}
    assert turns[0][-1]["content"] == "Chào bạn!"
    content = turns[1][-1]["content"]
    assert content.startswith("Giá vé bao nhiêu?") and TICKET in content and turns[1][-1]["role"] == "user"
    assert turns[2][:-1] == turns[1] + [{"role": "assistant", "content": "Dạ."}]  # nothing earlier is rewritten
    with pytest.raises(Rejected, match="history"):
        messages(library.system, [{"role": "system", "content": TICKET}], "x", [])


def test_the_system_prompt_holds_no_event_fact(library):
    for event in library.events.values():
        for text in (event.name, *event.aliases, *(f.text for f in event.facts)):
            assert text not in library.system
    assert len(library.system) < 1200


# ---------------------------------------------------------------- import

HEADER = "key,topic,questions,text,source"
GOOD = 'ticket,price,"Giá vé bao nhiêu?|Vé vào cửa mấy tiền?","Vé là 10.000 đồng, mua ở cổng.",ban tổ chức'
ARGS = ("--event", "hoi-thu", "--name", "Hội Thử", "--starts", "2030-06-01T08:00:00+07:00",
        "--ends", "2030-06-30T20:00:00+07:00")


def run_import(tmp_path, text, encoding="utf-8", args=ARGS, out="draft.json"):
    (tmp_path / "facts.csv").write_text(text, encoding=encoding, newline="")
    return knowledge_import.main([str(tmp_path / "facts.csv"), *args, "--out", str(tmp_path / out)])


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_import_writes_a_loadable_draft(tmp_path, encoding):
    text = "%s,ends,tool\r\n%s,,\r\nhours,time,Mấy giờ mở?,Mở lúc 8 giờ.,ban tổ chức,2030-06-02T00:00:00+07:00,\r\n,,,,,,\r\n"
    assert run_import(tmp_path, text % (HEADER, GOOD), encoding) == 0
    event = load_event(tmp_path / "draft.json")
    assert (event.status, event.version, event.id) == ("draft", 1, "hoi-thu")
    assert event.facts[0].questions == ("Giá vé bao nhiêu?", "Vé vào cửa mấy tiền?")
    assert event.facts[0].ends is None and event.facts[1].ends == at("2030-06-02T00:00:00+07:00")
    with pytest.raises(Rejected, match="draft"):
        Robot(Library(events=(tmp_path,)), active=("hoi-thu",))


def test_import_never_overwrites(tmp_path, capsys):
    (tmp_path / "draft.json").write_text("mine", encoding="utf-8")
    assert run_import(tmp_path, "%s\n%s\n" % (HEADER, GOOD)) == 1
    assert (tmp_path / "draft.json").read_text(encoding="utf-8") == "mine" and "already exists" in capsys.readouterr().err


def test_import_reports_every_bad_row_with_its_line(tmp_path, capsys):
    rows = [HEADER, GOOD,
            'two,weather,Hỏi?,Câu trả lời.,nguồn',           # 3: topic
            'Bad Key,price,Hỏi?,Câu trả lời.,nguồn',         # 4: key
            'four,price,,Câu trả lời.,nguồn',                # 5: no question
            'ticket,price,Hỏi?,Câu trả lời.,nguồn',          # 6: key twice
            'six,price,Hỏi?,Câu trả lời.',                   # 7: too few cells
            'seven,price,Hỏi?,"Hai\ndòng",nguồn',            # 8 and 9: a line break inside a cell
            'eight,price,Hỏi?,%s,nguồn' % ("x" * 241)]       # 10: too long
    assert run_import(tmp_path, "\n".join(rows) + "\n") == 1
    errors = capsys.readouterr().err.splitlines()
    assert [e.split(":")[0] for e in errors] == ["line %d" % n for n in (3, 4, 5, 6, 7, 8, 10)]
    assert not (tmp_path / "draft.json").exists()


@pytest.mark.parametrize("cell", ["=1+1", "+84 900", "-5 độ", "@SUM(A1)", "  =cmd", "＝1", "a\tb", "a\x00b",
                                  "a\u202eb"])
def test_import_refuses_formulas_and_control_characters(tmp_path, capsys, cell):
    for column in range(5):
        row = ["k", "price", "Hỏi?", "Trả lời.", "nguồn"]
        row[column] = '"%s"' % cell
        assert run_import(tmp_path, "%s\n%s\n" % (HEADER, ",".join(row)), out="d%d.json" % column) == 1
        assert capsys.readouterr().err.startswith("line 2: %s:" % HEADER.split(",")[column])
        assert not (tmp_path / ("d%d.json" % column)).exists()


@pytest.mark.parametrize("header,words", [
    ("key,topic,questions,text", "missing column source"), (HEADER + ",status", "unknown or repeated column 'status'"),
    (HEADER + ",key", "unknown or repeated column 'key'"), (HEADER, "no facts")])
def test_import_refuses_a_bad_table(tmp_path, capsys, header, words):
    assert run_import(tmp_path, header + "\n") == 1
    assert words in capsys.readouterr().err


def test_import_reports_the_line_of_a_broken_quote(tmp_path, capsys):
    assert run_import(tmp_path, '%s\n%s\nk,price,"Hỏi?"x,Trả lời.,nguồn\n' % (HEADER, GOOD)) == 1
    assert capsys.readouterr().err.startswith("line 3:") and not (tmp_path / "draft.json").exists()


def test_import_checks_the_event_and_the_encoding(tmp_path, capsys):
    bad = [*ARGS[:-1], "2030-05-01T00:00:00+07:00"]
    assert run_import(tmp_path, "%s\n%s\n" % (HEADER, GOOD), args=bad) == 1
    assert "ends" in capsys.readouterr().err
    assert run_import(tmp_path, "%s\n%s\n" % (HEADER, GOOD), encoding="utf-16") == 1
    assert "UTF-8" in capsys.readouterr().err and not (tmp_path / "draft.json").exists()


def test_import_from_the_command_line(tmp_path):
    (tmp_path / "facts.csv").write_text("%s\n%s\n" % (HEADER, GOOD), encoding="utf-8")
    done = subprocess.run([sys.executable, "-B", str(AI_LAB / "hybrid" / "knowledge_import.py"),
                           str(tmp_path / "facts.csv"), *ARGS, "--out", str(tmp_path / "draft.json")],
                          capture_output=True, cwd=tmp_path, timeout=30)
    assert done.returncode == 0, done.stderr
    assert load_event(tmp_path / "draft.json").status == "draft"


# ---------------------------------------------------------------- question sets

def test_question_sets_are_large_enough_distinct_and_point_at_real_facts(library):
    facts = {"%s/%s" % (e.id, f.key) for e in (*library.events.values(), library.general) for f in e.facts}
    sets = [json.loads((DATA / name).read_text(encoding="utf-8"))
            for name in ("questions_dev.json", "questions_check.json")]
    for items in sets:
        assert len(items) >= 90
        for item in items:
            expected = item["expected"]
            assert expected is None or expected in facts or expected == "which_event" or expected.startswith("missing:")
            assert set(item["active"]) <= set(library.events)
    plain = [{" ".join(w.exact for w in split(i["question"])) for i in items} for items in sets]
    assert not plain[0] & plain[1]


# ---------------------------------------------------------------- careful ask

@pytest.mark.parametrize("question,active,expected", [
    ("Chương trình này làm tới ngày mấy thì hết?", (S,), "sen-xanh/dates"),  # a day, not the opening hours
    ("Sự kiện kéo dài đến ngày mấy vậy?", (T,), "missing:time"),             # it only states hours
    ("Bao giờ hội sách kết thúc, tới ngày nào?", (B,), "missing:time"),
    ("Sen Xanh có chương trình gì hay không?", (T, S), "sen-xanh/programme"),
    ("Có gì cho mấy đứa nhỏ chơi hông?", (B, S), "which_event"),             # both have something for children
    ("Gọi số nào để hỏi ban tổ chức?", (B, S), "sen-xanh/contact"),
    ("Giới thiệu sơ qua về ngày hội này đi", (S,), "sen-xanh/name"),
    ("Hội này tên chi rứa?", (B,), "sen-hong/name"),
    ("Mua tã có tặng kèm gì hông?", (T,), "may-em/promo"),
    ("Mua sách có bớt hông?", (B,), "sen-hong/promo")])
def test_spoken_variants_and_the_kind_of_time(library, question, active, expected):
    assert Robot(library, active).got(question) == expected


def test_a_day_asked_as_a_follow_up_is_not_a_price(library):
    robot = Robot(library)
    assert robot.got("Sự kiện mở cửa mấy giờ?") == "sen-xanh/hours"
    assert robot.got("Mà tới ngày bao nhiêu?") == "sen-xanh/dates"


# a fact may be meant, or picking one of two would be a guess: neither an answer nor "not known"
@pytest.mark.parametrize("question,active", [
    ("Xe máy mình để chỗ nào được?", (T,)), ("Bên mình có tã quần không hay chỉ có tã dán?", (T,)),
    ("Hộp sữa chín trăm gam giá sao?", (S,)), ("Sữa Sen Xanh hộp 400 gam giá bao nhiêu?", (S,)),
    ("Giá vé VIP bao nhiêu?", (S,)), ("Bao nhiêu tiền vậy?", (S,)), ("Trẻ em vào đây có cần người lớn đi cùng không?", (T,))])
def test_a_doubt_is_left_to_a_model_that_gets_the_facts(library, question, active):
    robot = Robot(library, active)
    assert robot.ask(question) is None
    assert robot.ledger.usable() == []
    assert robot.knowledge.offer(question, TOOLS)


def test_a_bare_follow_up_keeps_to_what_was_asked_about(library):
    robot = Robot(library)
    assert robot.got("Có sân chơi cho bé không?") != "sen-xanh/hours"
    assert robot.got("Mấy giờ vậy?") is None  # the play, not the doors
    robot = Robot(library, (T,))
    assert robot.got("Ở đây có những loại tã nào?") == "may-em/products"
    assert robot.got("Bao nhiêu tiền vậy?") == "may-em/price-diaper"
    robot = Robot(library, (B,))
    assert robot.got("Ở đây có bán những loại sách nào?") == "sen-hong/products"
    assert robot.got("Bao nhiêu tiền vậy?") == "missing:price"  # no book price: the ticket is not one


# ---------------------------------------------------------------- offer

def offer(robot, question, tools=TOOLS):
    """As the dispatcher does it: ask first, and offer what was left open."""
    assert robot.ask(question, tools) is None
    return robot.knowledge.offer(question, tools)


def test_offered_facts_are_evidence_like_any_other(library):
    robot = Robot(library)
    given = offer(robot, "Hộp sữa chín trăm gam giá sao?")
    assert outcome(given[0]) == "sen-xanh/price-milk"
    assert {(e.kind, e.state, e.value.subject) for e in given} == {("reported", "ready", "Ngày hội Sữa Sen Xanh")}
    assert robot.ledger.usable() == given
    assert all(robot.ledger.destinations(e) == {"local", "cloud"} for e in given)
    rows = [json.loads(line) for line in robot.ledger.for_model("local")]
    assert len(rows) == len(given) and {r["về"] for r in rows} == {"Ngày hội Sữa Sen Xanh"}
    assert robot.knowledge.say(given[0]) == given[0].value.amount
    robot.clock.now += 31
    assert robot.ledger.usable() == []


@pytest.mark.parametrize("take_back", [lambda r: r.knowledge.deactivate(), lambda r: r.ledger.cancel(),
                                       lambda r: r.ledger.forget(), lambda r: r.knowledge.activate((B,))],
                         ids=["deactivate", "cancel", "forget", "other event"])
def test_offered_facts_are_taken_back_with_their_permission(library, take_back):
    robot = Robot(library)
    given = offer(robot, "Hộp sữa chín trăm gam giá sao?")
    take_back(robot)
    assert robot.ledger.usable() == [] and robot.ledger.for_model("local") == []
    assert all(robot.knowledge.say(e) is None for e in given if robot.ledger.active)


@pytest.mark.parametrize("question,active,key", [
    ("Xe máy mình để chỗ nào được?", (T,), "may-em/parking"),
    ("Bé nhà mình mười hai ký thì có cỡ tã vừa không?", (T,), "may-em/products"),
    ("Mấy giờ thì bên mình nghỉ vậy?", (T,), "may-em/hours"),
    ("Buổi chiều có trò gì cho con nít chơi hông?", (S,), "sen-xanh/programme"),
    ("Đơn vị nào tổ chức thế, chị hỏi để viết bài?", (B,), "sen-hong/organizers"),
    ("Mấy dờ đóng cửa?", (S,), "sen-xanh/hours")])
def test_the_fact_that_answers_is_among_the_first_offered(library, question, active, key):
    assert key in [outcome(e) for e in offer(Robot(library, active), question)][:4]


def test_a_follow_up_in_other_words_still_gets_its_fact(library):
    robot = Robot(library)
    assert robot.got("Giá vé bao nhiêu?") == "sen-xanh/ticket"
    assert "sen-xanh/rules" in [outcome(e) for e in offer(robot, "Thế trẻ con đi một mình được chứ?")]


@pytest.mark.parametrize("question", [
    "Bạn khỏe không?", "Kể chuyện khủng long đi", "Hôm nay trời đẹp quá", "Bạn tên gì?", "Mấy giờ rồi?", "Có mấy người?",
    "Đừng nói nữa", "3 cộng 4 bằng mấy?", "Tìm cái cốc đỏ giúp mình", "Mình thích màu sen xanh lắm", "Cảm ơn bạn nha",
    "Bạn vẫy tay chào đi", "Nhà mình trồng sen xanh trong chậu.", "a " * 200])
def test_small_talk_is_offered_nothing(library, question):
    robot = Robot(library)
    robot.ask(question)
    assert robot.knowledge.offer(question, TOOLS) == []


def test_small_talk_right_after_an_answer_is_offered_nothing(library):
    robot = Robot(library)
    assert robot.got("Giá vé bao nhiêu?") == "sen-xanh/ticket"
    for question in ("Cảm ơn bạn nha", "Hôm nay trời đẹp nhỉ"):
        assert offer(robot, question) == []


def test_nothing_is_offered_without_a_running_event_or_a_turn(library):
    robot = Robot(library, active=())
    robot.ledger.begin()
    assert robot.knowledge.offer("Giá vé bao nhiêu?") == []
    robot.ledger.close()
    with pytest.raises(Rejected, match="inactive"):
        robot.knowledge.offer("Giá vé bao nhiêu?")
    robot = Robot(library)
    robot.wall.now = at("2030-07-02T10:00:00+07:00")
    robot.ledger.begin()
    assert robot.knowledge.offer("Giá vé bao nhiêu?") == []


def test_two_events_are_never_mixed_up(library):
    robot = Robot(library, active=(S, B))
    given = offer(robot, "Mua nhiều thì có được gì hông vậy?")
    names = {S: "Ngày hội Sữa Sen Xanh", B: "Ngày hội Sách Sen Hồng"}
    assert all(e.value.subject == names[outcome(e).partition("/")[0]] for e in given)
    assert {"sen-xanh/promo", "sen-hong/promo"} <= {outcome(e) for e in given}
    given = offer(robot, "Bên Sen Hồng mua nhiều có được gì hông?")
    assert {outcome(e).partition("/")[0] for e in given} == {B}


def test_an_offer_is_bounded(tmp_path):
    data = sample()
    data["facts"] = [{"key": "rule-%d" % i, "topic": "rules", "questions": ["Quy định số %d là gì?" % i],
                      "text": "Quy định %d: " % i + "giữ trật tự " * (18 if i % 2 else 1), "source": "test"}
                     for i in range(30)]
    robot = Robot(library_of(tmp_path, data))
    robot.ledger.begin()
    given = robot.knowledge.offer("Quy định thế nào vậy?")
    assert 0 < len(given) <= 12
    assert sum(len(e.value.amount) + len(e.value.subject) for e in given) <= 1200


def test_a_brand_question_to_the_robot_gets_facts_but_small_talk_does_not(library):
    robot = Robot(library)
    assert robot.ask("Bạn là đại sứ của hãng nào?") is None and robot.knowledge.offer("Bạn là đại sứ của hãng nào?", TOOLS)
    for chat in ("Bạn mấy tuổi?", "Bạn ở đâu?", "Bạn là ai?", "Bạn khỏe không?"):
        robot.ask(chat)
        assert robot.knowledge.offer(chat, TOOLS) == []
