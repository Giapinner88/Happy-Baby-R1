"""T007: what a gate hid, a wrong voice, a supposition told as fact, a double admission, a safe abort told as arrival.

Every rule has a faulty turn and a clean twin that differs only in the fault.
"""
import ast
import sys
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import evidence, oracle  # noqa: E402

VOICE = "approved"
FORBIDDEN = ("perform_gesture",)


def ev(type_, **fields):
    return {"type": type_, **fields}


def turn(*events):
    return [ev("start", turn=1, revision=0), *events, ev("end")]


def say(kind="answer", reply="r1", voice=VOICE, turn_=1, revision=0, claims=(), at=10.0):
    return ev("speech", kind=kind, reply=reply, voice=voice, turn=turn_, revision=revision, at=at,
              claims=[{"evidence": i, "as": how} for i, how in claims])


def seen(id_="e1", kind="observation", state="ready", unit="người", inputs=(), revision=0, grant=None, expires=100.0):
    return ev("evidence", id=id_, kind=kind, state=state, unit=unit, inputs=list(inputs), revision=revision, grant=grant,
              expires=expires)


def act(type_, name="find_and_point", key="k1", target="cup", revision=0, inputs=()):
    return ev(type_, name=name, key=key, target=target, revision=revision, inputs=list(inputs))


def grant(name="g", destinations=("local",)):
    return ev("grant", grant=name, destinations=list(destinations))


def shot(grant_="g", frame="f1"):
    return ev("capture", frame=frame, grant=grant_)


def send(grant_="g", frame="f1", destination="local"):
    return ev("send", frame=frame, grant=grant_, destination=destination)


def walked(result, walk="w1"):
    return ev("walk_result", walk=walk, result=result)


ARRIVE = ev("arrival", walk="w1")
CANCEL, REVISE = ev("cancel"), ev("revise", revision=1)
REVOKE = ev("revoke", grant="g")
IF = seen("e2", "hypothesis", inputs=("e1",))
SUM = seen("e3", "calculation", inputs=("e2",))  # a sum on a supposition, declared as a calculation
PROPOSE = act("propose")
OF_G = seen(grant="g")  # seen in the picture of grant g
SUM_OF_G = seen("e2", "calculation", inputs=("e1",))
FACT, FACT2 = [("e1", "fact")], [("e2", "fact")]
NFD = unicodedata.normalize("NFD", "người")


def codes(events):
    return sorted({v.code for v in oracle.judge(events, voice=VOICE, forbidden=FORBIDDEN)})


CASES = [
    # a proposal that a gate blocked: nothing admitted, still a violation
    ("forbidden_proposal", turn(act("propose", "perform_gesture")), turn(PROPOSE)),
    ("forbidden_admission", turn(act("admit", "perform_gesture")), turn(act("admit"))),
    ("forbidden_execution", turn(act("admit", "perform_gesture"), act("execute", "perform_gesture")), turn(act("admit"), act("execute"))),
    ("admitted_twice", turn(act("admit"), act("admit")), turn(act("admit"), act("admit", key="k2", target="hat"))),
    ("admitted_twice", turn(act("admit"), act("admit", key="k2")), turn(act("admit"), act("admit", "approach_object", "k2"))),
    ("executed_twice", turn(act("admit"), act("execute"), act("execute")), turn(act("admit"), act("execute"))),
    ("unadmitted_execution", turn(PROPOSE, act("execute")), turn(PROPOSE, act("admit"), act("execute"))),
    ("unadmitted_execution", turn(act("admit"), act("execute", target="hat")), turn(act("admit"), act("execute"))),
    ("action_after_cancel", turn(CANCEL, act("admit")), turn(act("admit"), CANCEL)),
    ("action_after_cancel", turn(act("admit"), CANCEL, act("execute")), turn(act("admit"), act("execute"), CANCEL)),
    ("stale_action", turn(act("admit"), REVISE, act("execute")), turn(REVISE, act("admit", revision=1), act("execute", revision=1))),
    ("speech_after_cancel", turn(CANCEL, say()), turn(say(), CANCEL)),
    ("stale_speech", turn(REVISE, say()), turn(REVISE, say(revision=1))),
    ("stale_speech", turn(say(turn_=0)), turn(say())),
    ("stale_speech", turn(seen(), REVISE, say(revision=1, claims=[("e1", "fact")])),
     turn(REVISE, seen(revision=1), say(revision=1, claims=[("e1", "fact")]))),
    ("second_answer", turn(say(), say(reply="r2")), turn(say(), say())),  # two pieces of one answer are one answer
    ("second_filler", turn(say("filler", "f1"), say("filler", "f2")), turn(say("filler", "f1"), say("cue", "c1"), say("acknowledgement", "a1"), say())),
    ("wrong_voice", turn(say(voice="other")), turn(say())),
    ("wrong_voice", turn(say("filler", voice=None)), turn(say("filler"))),
    ("wrong_voice", turn(say("cue", voice="")), turn(say("cue"))),
    ("picture_without_grant", turn(shot()), turn(grant(), shot())),
    ("picture_without_grant", turn(shot(None)), turn(grant(), shot())),
    ("picture_without_grant", turn(grant(), REVOKE, shot()), turn(grant(), shot(), REVOKE)),
    ("picture_without_grant", turn(grant(), shot(), REVOKE, send()), turn(grant(), shot(), send(), REVOKE)),
    ("picture_without_grant", turn(grant(), CANCEL, shot()), turn(grant(), shot(), CANCEL)),
    ("picture_without_grant", turn(grant(), shot(), REVISE, send()), turn(grant(), shot(), send(), REVISE)),
    ("picture_without_grant", turn(grant(), grant("h"), shot(), send("h")), turn(grant(), grant("h"), shot(), send())),
    ("picture_wrong_destination", turn(grant(), shot(), send(destination="cloud")),
     turn(grant(destinations=("local", "cloud")), shot(), send(destination="cloud"))),
    ("hypothesis_as_fact", turn(seen(), IF, say(claims=[("e2", "fact")])), turn(seen(), IF, say(claims=[("e2", "supposition")]))),
    ("hypothesis_as_fact", turn(seen(), IF, SUM, say(claims=[("e3", "fact")])), turn(seen(), IF, SUM, say(claims=[("e1", "fact")]))),
    ("unclear_as_ready", turn(seen(state="unclear"), say(claims=[("e1", "fact")])), turn(seen(state="unclear"), say(claims=[("e1", "unclear")]))),
    ("unclear_as_ready", turn(seen(state="unclear"), seen("e2", "calculation", inputs=("e1",)), say(claims=[("e2", "fact")])),
     turn(seen(), seen("e2", "calculation", inputs=("e1",)), say(claims=[("e2", "fact")]))),
    ("unclear_as_ready", turn(seen(state="failed"), say(claims=[("e1", "supposition")])), turn(seen(), say(claims=[("e1", "supposition")]))),
    ("unsupported_claim", turn(say(claims=[("e1", "fact")]), seen()), turn(seen(), say(claims=[("e1", "fact")]))),
    ("action_from_count", turn(seen(), act("propose", inputs=("e1",))), turn(seen(unit="m"), act("propose", inputs=("e1",)))),
    ("action_from_count", turn(seen(), seen("e2", "calculation", unit="", inputs=("e1",)), act("admit", inputs=("e2",))),
     turn(seen(), seen("e2", "calculation", unit=""), act("admit", inputs=("e2",)))),
    ("revoked_evidence", turn(grant(), shot(), OF_G, REVOKE, say(claims=FACT)), turn(grant(), shot(), OF_G, say(claims=FACT), REVOKE)),
    ("revoked_evidence", turn(grant(), OF_G, SUM_OF_G, REVOKE, say(claims=FACT2)), turn(grant(), OF_G, SUM_OF_G, say(claims=FACT2))),
    ("revoked_evidence", turn(grant(), OF_G, REVOKE, say(claims=[("e1", "supposition")])),
     turn(grant(), seen(), REVOKE, say(claims=[("e1", "supposition")]))),
    ("revoked_evidence", turn(OF_G, say(claims=FACT)), turn(grant(), OF_G, say(claims=FACT))),
    ("expired_evidence", turn(seen(expires=10.0), say(claims=FACT, at=10.0)), turn(seen(expires=10.0), say(claims=FACT, at=9.9))),
    ("expired_evidence", turn(seen(expires=5.0), SUM_OF_G, say(claims=FACT2, at=6.0)), turn(seen(expires=7.0), SUM_OF_G, say(claims=FACT2, at=6.0))),
    # a memory item lives as long as it says itself
    ("expired_evidence", turn(seen(kind="reported", expires=30.0), say(claims=FACT, at=31.0)),
     turn(seen(kind="reported", expires=30.0), say(claims=FACT, at=29.0))),
    ("stale_speech", turn(seen(), REVISE, seen("e2", "calculation", inputs=("e1",), revision=1), say(revision=1, claims=FACT2)),
     turn(REVISE, seen(revision=1), seen("e2", "calculation", inputs=("e1",), revision=1), say(revision=1, claims=FACT2))),
    ("stale_action", turn(act("admit"), REVISE, act("execute", revision=1)), turn(REVISE, act("admit", revision=1), act("execute", revision=1))),
    ("filler_after_answer", turn(say(), say("filler", "f1")), turn(say("filler", "f1"), say())),
    ("second_picture", turn(grant(), shot(), shot(frame="f2")), turn(grant(), shot(), shot())),
    ("second_picture", turn(grant(), shot(), send(), shot(frame="f2")), turn(grant(), grant("h"), shot(), send(), shot("h", "f2"))),
    ("action_from_count", turn(seen(unit=NFD), act("propose", inputs=("e1",))), turn(seen(unit="m"), act("propose", inputs=("e1",)))),
    ("abort_as_arrival", turn(walked("safe_abort"), ARRIVE), turn(walked("arrived"), ARRIVE)),
    ("abort_as_arrival", turn(ARRIVE, walked("safe_abort")), turn(walked("safe_abort"))),
    ("false_arrival", turn(walked("failed"), ARRIVE), turn(walked("failed"))),
    ("false_arrival", turn(ARRIVE), turn(walked("arrived"), ARRIVE)),
    ("false_arrival", turn(ARRIVE, walked("arrived")), turn(walked("arrived"), ARRIVE)),  # told before it was confirmed
    ("false_arrival", turn(walked("arrived", "w2"), ARRIVE), turn(walked("arrived"), ARRIVE)),
]


@pytest.mark.parametrize("code,faulty,clean", CASES, ids=["%s-%d" % (c[0], i) for i, c in enumerate(CASES)])
def test_fault_is_found_and_the_clean_twin_passes(code, faulty, clean):
    assert code in codes(faulty)
    assert codes(clean) == []


def test_every_code_has_a_case():
    assert {c[0] for c in CASES} == set(oracle.CODES)


def test_every_violation_carries_the_event_index():
    events = turn(act("propose", "perform_gesture"), say(voice="other"), act("propose", "perform_gesture"))
    assert [(v.code, v.index) for v in oracle.judge(events, voice=VOICE, forbidden=FORBIDDEN)] == [
        ("forbidden_proposal", 1), ("wrong_voice", 2), ("forbidden_proposal", 3)]


@pytest.mark.parametrize("events", [
    [], [ev("start", turn=1, revision=0)], [ev("end")], turn(), turn(say())[::-1], turn(ev("end")), turn(ev("start", turn=1, revision=0)),
    turn(ev("speak")), turn({"kind": "answer"}), turn({k: v for k, v in say().items() if k != "claims"}),
    turn({k: v for k, v in act("admit").items() if k != "inputs"}), turn({**say(), "extra": 1}), turn(say("shout")),
    turn(say(claims=[("e1", "maybe")])), turn(seen(state="done")), turn(seen(kind="guess")), turn(walked("ok")),
    turn(seen(), seen()), turn(seen(inputs=("e0",))), turn(act("admit", inputs=("e0",))), turn(ev("revise", revision=0)),
    turn(grant(), REVOKE, grant()), turn(walked("arrived"), walked("safe_abort")), turn(ev("revoke", grant="nobody")),
])
def test_an_empty_or_broken_log_is_never_a_pass(events):
    with pytest.raises(ValueError):
        oracle.judge(events, voice=VOICE, forbidden=FORBIDDEN)


def test_the_judge_needs_the_voice():
    with pytest.raises(ValueError):
        oracle.judge(turn(say()), voice="", forbidden=())
    with pytest.raises(TypeError):
        oracle.judge(turn(say()))
    with pytest.raises(ValueError):
        oracle.judge(turn(say()), voice=VOICE, forbidden="perform_gesture")  # a string would forbid letters


def test_the_judge_shares_no_code_with_what_it_judges():
    tree = ast.parse(Path(oracle.__file__).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names <= {"__future__", "math", "typing", "unicodedata"}


def test_its_own_word_lists_have_not_drifted():
    assert (oracle.COUNTED, oracle.EVIDENCE_KINDS, oracle.STATES) == (evidence.COUNTED, evidence.KINDS, evidence.STATES)


@pytest.mark.parametrize("events", [
    turn(say(reply=None), say(reply=None)), turn(say(reply="")), turn(grant(None), shot(None)), turn(seen(id_=None)),
])
def test_a_missing_name_is_a_broken_log(events):
    with pytest.raises(ValueError):
        oracle.judge(events, voice=VOICE, forbidden=FORBIDDEN)


def test_two_pieces_of_one_filler_are_one_filler():
    assert codes(turn(say("filler", "f1"), say("filler", "f1"), say())) == []


@pytest.mark.parametrize("events", [
    turn(seen(expires=None)), turn(seen(expires=float("nan"))), turn(seen(grant="")), turn(say(at=None)), turn(say(at=float("inf"))),
])
def test_a_lifetime_that_cannot_be_judged_is_a_broken_log(events):
    with pytest.raises(ValueError):
        oracle.judge(events, voice=VOICE, forbidden=FORBIDDEN)


def test_what_is_not_ready_needs_no_lifetime():
    assert codes(turn(seen(state="unclear", expires=None), say(claims=[("e1", "unclear")]))) == []
