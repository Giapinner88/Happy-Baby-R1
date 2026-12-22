"""T011: evidence that must be refused, and the one conversation the plan starts from (4, if 3 more 7, before 4)."""
import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid.evidence import Evidence, Ledger, Link, Rejected, Value, spoken  # noqa: E402

PEOPLE = "người trong khung"


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def book(clock):
    ledger = Ledger("s1", clock)
    ledger.begin()
    return ledger


def look(book, count=4, uses=("capture", "process", "local", "remember"), name="g", state="ready", ttl=1.0, **over):
    book.grant(name, uses)
    link = book.ask("yolo", "observation", budget_s=2, grant=name, frame="f1")
    now = book.clock()
    return Evidence(link, "observation", state, "clear" if state == "ready" else "hidden",
                    **{"value": Value(count, "người", PEOPLE) if state == "ready" else None, "taken": now, "expires": now + ttl, **over})


def add(book, seen, n, kind="hypothesis"):
    now = book.clock()
    link = book.ask("calc", kind, budget_s=1)
    return Evidence(link, kind, "ready", "exact", Value(seen.value.amount + n, "người", PEOPLE), now, now + 5, inputs=(seen,))


def test_zero_is_not_unclear(book):
    zero = look(book, 0)
    assert book.post(zero) and book.usable() == [zero]
    link = book.ask("hands", "observation", budget_s=1)
    with pytest.raises(Rejected, match="value"):
        Evidence(link, "observation", "unclear", "no hand", Value(0, "ngón", "tay"), 1, 2)
    with pytest.raises(Rejected, match="value"):
        Evidence(link, "observation", "ready", "clear", None, 1, 2)
    assert book.post(Evidence(link, "observation", "unclear", "no hand"))
    assert [e.state for e in book.usable()] == ["ready", "unclear"]


@pytest.mark.parametrize("amount", [True, 3.5, None, "", float("nan")])
def test_amount_is_exact(amount):
    with pytest.raises(Rejected, match="amount"):
        Value(amount, "người", PEOPLE)


@pytest.mark.parametrize("over,code", [
    ({"value": Value(-1, "người", PEOPLE)}, "count"), ({"value": Value(Fraction(7, 2), "ngón", "tay")}, "count"),
    ({"value": Value("4", "người", PEOPLE)}, "count"), ({"taken": None}, "time"), ({"taken": float("nan")}, "time"),
    ({"expires": 100.0}, "time"), ({"expires": float("inf")}, "time"), ({"score": 0.9}, "score"),
    ({"score": float("nan"), "scale": "yolo"}, "score")])
def test_broken_evidence(book, over, code):
    with pytest.raises(Rejected, match=code):
        look(book, **over)


def test_missing_source():
    for link in (Link("", 1, 0, "r", "s"), Link("s", 1, 0, "", "s"), Link("s", 1, 0, "r", "")):
        with pytest.raises(Rejected, match="source"):
            Evidence(link, "observation", "unclear", "x")


def test_a_picture_needs_a_grant(book):
    for grant in (None, "nobody"):
        with pytest.raises(Rejected, match="grant"):
            book.ask("yolo", "observation", budget_s=1, grant=grant, frame="f")
    book.grant("only-capture", ["capture"])
    with pytest.raises(Rejected, match="grant"):
        book.ask("yolo", "observation", budget_s=1, grant="only-capture", frame="f")
    with pytest.raises(Rejected, match="grant"):
        book.grant("x", ["motion"])


def test_duplicate_unknown_and_wrong_kind(book, clock):
    seen = look(book)
    assert book.post(seen) and not book.post(seen)
    assert not book.post(Evidence(Link("s1", 1, 0, "9.9.9", "yolo"), "observation", "unclear", "x"))
    link = book.ask("calc", "calculation", budget_s=1)
    assert not book.post(Evidence(link, "observation", "ready", "x", Value(9, "người", PEOPLE), 100.0, 101.0))
    assert [c for _, _, c in book.refused] == ["duplicate", "unknown", "kind"]
    assert book.usable() == [seen]


def test_time(book, clock):
    early = look(book, taken=99.0)
    assert not book.post(early)  # a frame from before the request
    seen = look(book, name="g2")
    assert book.post(seen)
    clock.now = 101.0
    assert book.usable() == []
    clock.now = 99.5
    assert book.usable() == []  # a clock that runs backwards supports nothing
    clock.now = 101.0
    slow = look(book, name="g3", ttl=10)
    clock.now = 103.5
    assert not book.post(slow)
    clock.now = 104.0
    assert not book.post(look(book, name="g4", taken=105.0, expires=106.0))
    assert [c for _, _, c in book.refused] == ["old", "late", "clock"]


@pytest.mark.parametrize("stop", ["revise", "cancel", "begin", "close"])
def test_nothing_survives_the_draft(book, stop):
    first, second = look(book, name="a"), look(book, name="b")
    book.post(first)
    getattr(book, stop)()
    assert not book.post(second) and book.usable() == [] and book.for_model("local") == []
    assert not book.allows("a", "process") and book.recall() is None


def test_revoking_removes_what_was_built_on_it(book):
    seen = look(book)
    book.post(seen)
    seven = add(book, seen, 3)
    book.post(seven)
    eight = add(book, seven, 1)
    book.post(eight)
    late = book.ask("hands", "observation", budget_s=1, grant="g", frame="f1")
    book.revoke("g")
    assert book.usable() == []
    assert not book.post(Evidence(late, "observation", "unclear", "x"))


def test_a_supposition_never_becomes_a_fact(book):
    seen = look(book)
    book.post(seen)
    seven = add(book, seen, 3)
    book.post(seven)
    with pytest.raises(Rejected, match="hypothesis"):
        add(book, seven, 1, kind="calculation")


def test_destinations_and_denied_results_stay_out_of_the_prompt(book):
    book.post(look(book))
    book.post(look(book, name="no", state="denied"))
    book.grant("x", ["process", "local", "cloud"])
    link = book.ask("pose", "observation", budget_s=1, grant="x", frame="f")
    book.post(Evidence(link, "observation", "unclear", "hidden"))
    rows = [json.loads(line) for line in book.for_model("local")]
    assert [r["trạng thái"] for r in rows] == ["ready", "unclear"] and rows[0]["giá trị"] == "4"
    assert "giá trị" not in rows[1]
    assert [json.loads(line)["nguồn"] for line in book.for_model("cloud")] == ["pose"]
    assert "f1" not in str(rows) and "s1" not in str(rows)


def test_four_then_if_seven_then_before_four_then_now(book, clock):
    seen = look(book)
    book.post(seen)
    book.close(told=[seen.link.request])

    clock.now = 130.0
    book.begin()
    assert book.usable() == []
    before = book.from_memory(book.recall(PEOPLE), lifetime_s=20)
    assert before.kind == "reported"
    seven = add(book, before, 3)
    assert book.post(seven) and seven.value.amount == 7
    book.close(told=[seven.link.request])

    book.begin()
    assert book.recall(PEOPLE).value.amount == 4
    assert book.recall(PEOPLE, "hypothesis").value.amount == 7
    assert book.usable() == []  # "bây giờ" has no support until a new look is allowed
    with pytest.raises(Rejected, match="grant"):
        book.ask("yolo", "observation", budget_s=1, grant="g", frame="f2")


def test_only_told_and_permitted_values_are_remembered(book):
    silent, private = look(book, 2, name="a"), look(book, 3, name="b", uses=("process", "local"))
    book.post(silent), book.post(private)
    fact = book.ask("kb", "reported", budget_s=1, keep=False)
    book.post(Evidence(fact, "reported", "ready", "curated", Value("Tên", "", "sự kiện"), 100.0, 110.0))
    book.close(told=[private.link.request, fact.request])
    assert book.recall() is None and book.recall(kind="reported") is None


def test_forget(book):
    seen = look(book)
    book.post(seen)
    book.close(told=[seen.link.request])
    past = book.recall(PEOPLE)
    book.forget("khác")
    assert book.recall(PEOPLE) == past
    book.forget(PEOPLE)
    assert book.recall() is None
    book.begin()
    with pytest.raises(Rejected, match="forgotten"):
        book.from_memory(past, lifetime_s=1)


def test_inputs_must_have_been_accepted(book):
    refused = look(book, taken=99.0)
    assert not book.post(refused) and not book.post(add(book, refused, 1, "calculation"))
    seen = look(book, name="h")
    book.post(seen)
    book.revise()
    assert not book.post(add(book, seen, 1)) and book.for_model("local") == []
    with pytest.raises(Rejected, match="grant"):
        book.grant("h", ["process"])  # a name that is used again would revive old evidence


def test_memory_keeps_the_limits_and_the_age(book, clock):
    seen = look(book)
    book.post(seen)
    clock.now = 104.0  # told in time, closed after its lifetime
    book.close(told=[seen.link.request])
    clock.now = 3700.0
    book.begin()
    base = book.from_memory(book.recall(PEOPLE), lifetime_s=20)
    total = add(book, base, 1, "calculation")
    assert book.post(total)
    assert book.for_model("cloud") == []
    assert all("3600 giây" in json.loads(line)["thời điểm"] for line in book.for_model("local"))
    book.close(told=[total.link.request])
    book.begin()
    book.from_memory(book.recall(PEOPLE, "calculation"), lifetime_s=20)
    assert book.for_model("cloud") == []


def test_unclear_and_private_values_are_not_remembered(book):
    unclear, private = look(book, state="unclear", name="u"), look(book, name="p", uses=("process", "local"))
    book.post(unclear), book.post(private)
    total = add(book, private, 0, "calculation")
    book.post(total)
    book.close(told=[unclear.link.request, total.link.request])
    assert book.recall(PEOPLE) is None and book.recall(kind="calculation") is None


def test_forget_reaches_the_running_turn(book):
    seen = look(book)
    book.post(seen)
    book.close(told=[seen.link.request])
    book.begin()
    total = add(book, book.from_memory(book.recall(PEOPLE), lifetime_s=20), 1, "calculation")
    book.post(total)
    book.forget(PEOPLE)
    assert book.usable() == []
    book.close(told=[total.link.request])
    assert book.recall(kind="calculation") is None


def test_one_grant_is_one_picture(book, clock):
    book.grant("g", ["process", "local"])
    first = book.ask("yolo", "observation", budget_s=2, grant="g", frame="f1")
    taken = clock.now
    clock.now += .5
    second = book.ask("pose", "observation", budget_s=2, grant="g", frame="f1")  # cross-check of the same picture
    for link in (first, second):
        assert book.post(Evidence(link, "observation", "ready", "clear", Value(4, "người", PEOPLE), taken, taken + 1))
    with pytest.raises(Rejected, match="grant"):
        book.ask("yolo", "observation", budget_s=2, grant="g", frame="f2")


def test_counts_that_cannot_be(book):
    import unicodedata
    link = book.ask("x", "reported", budget_s=1)
    for kind, amount, unit in (("reported", Fraction(-7, 2), "người"), ("observation", -1, unicodedata.normalize("NFD", "người"))):
        with pytest.raises(Rejected, match="count"):
            Evidence(link, kind, "ready", "x", Value(amount, unit, PEOPLE), 100.0, 101.0)


def test_spoken():
    assert [spoken(x) for x in (-61, Fraction(7, 2), Fraction(1, 3), Fraction(4), Fraction(1, 8), "a")] == ["-61", "3,5", "1/3", "4", "0,125", "a"]
