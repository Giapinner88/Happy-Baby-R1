"""T076, case F2 of contracts/verification.md: a hang, a dead worker, no memory, a broken speaker.

After each one the next turn works, no old grant is usable again, no action is repeated, the voice stays and a late result
reaches no sentence. Faults are injected: nothing here exhausts memory or loads the machine.
"""
import asyncio
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
import router  # noqa: E402
from hybrid import dialogue  # noqa: E402
from hybrid.dispatch import PEOPLE  # noqa: E402
from hybrid.evidence import Evidence, Rejected, Value  # noqa: E402
from test_evidence_dispatch import MOTION, World  # noqa: E402

TOOL = ("tool", "find_and_point", {"query": "cốc đỏ"})
FIND = "Tìm cái cốc đỏ giúp mình"


class Faulty(World):
    """A World that notes every grant and every speech event, turn after turn."""

    def __init__(self, **over):
        super().__init__(**over)
        self.grants, self.voices, self.closed, grant = [], set(), [], self.ledger.grant

        def noted(name, uses):
            grant(name, uses)
            self.grants.append(name)

        self.ledger.grant = noted

    def ask(self, text, forbidden=MOTION):
        try:
            return super().ask(text, forbidden)
        finally:
            self.voices |= {e["voice"] for e in self.d.events if e["type"] == "speech"}

    def backend(self, name, *script):
        """A model. Each item is a sentence piece, a tool call, "hang" or an exception to raise."""
        async def stream(messages, tools):
            self.asked.append((name, messages))
            try:
                for piece in script:
                    if piece == "hang":
                        await asyncio.sleep(10)
                    elif isinstance(piece, BaseException):
                        raise piece
                    else:
                        await asyncio.sleep(0)
                        yield ("text", piece) if isinstance(piece, str) else piece
            finally:
                self.closed.append(name)

        self.d.models[name] = stream


def recovers(w, admitted=0):
    """The next turn, with everything working again."""
    w.d.look, w.d.speak, w.sees = w.look, w.speak, [2]
    reply = w.ask("Có mấy người?")
    assert reply.owner == "rules" and "2 người" in reply.said[0]
    assert len(w.d.gate.admitted) == admitted and not any(e["type"] == "propose" for e in w.d.events)
    w.ledger.begin()  # a turn that is open, or nothing would be allowed anyway
    for name in w.grants:
        assert not w.ledger.allows(name, "process")
        with pytest.raises(Rejected):
            w.ledger.ask("people", "observation", budget_s=1, grant=name, frame="again")
        with pytest.raises(Rejected):
            w.ledger.grant(name, ("process",))  # not under its old name either
    w.ledger.cancel()
    assert w.voices <= {"approved"}


# the local model hangs
def local_first(**over):
    return Faulty(prefer=lambda group: "local", **over)


def test_a_hung_local_model_is_dropped_for_the_other_one():
    w = local_first()
    w.backend("local", "hang")
    reply = w.ask("Kể chuyện đi")
    assert reply.owner == "cloud" and reply.said == ["Mình nghe đây."] and w.closed == ["local"]
    recovers(w)


def test_both_models_hang():
    w = local_first()
    w.backend("local", "hang")
    w.backend("cloud", "hang")
    assert w.ask("Kể chuyện đi").said == [router.SAY["no_answer"]] and w.closed == ["local", "cloud"]
    recovers(w)


def test_a_hang_after_the_first_sentence_ends_the_answer_there():
    w = local_first()
    w.backend("local", "Ngày xưa có một chú thỏ. ", "Chú thỏ rất", "hang")
    assert w.ask("Kể chuyện đi").said == ["Ngày xưa có một chú thỏ."]
    assert [n for n, _ in w.asked] == ["local"] and w.closed == ["local"]
    recovers(w)


@pytest.mark.parametrize("words,busy,admitted", [("Dừng lại", True, ["cancel_task"]), ("Thôi mình nói chuyện khác", False, [])])
def test_the_person_is_heard_while_the_model_hangs(words, busy, admitted):
    w = local_first()
    w.backend("local", "hang")

    async def go():
        first = asyncio.create_task(w.d.answer("Kể chuyện đi"))
        await asyncio.sleep(.01)
        w.backend("local", "Ừ.")
        w.d.busy = busy
        second = await w.d.answer(words)
        return await first, second

    first, second = asyncio.run(go())
    assert first.end == "cancelled" and first.said == [] and second.end in ("tool", "answered")
    assert [a["name"] for a in w.d.gate.admitted] == admitted and "local" in w.closed
    recovers(w, admitted=len(admitted))


# the look worker
@pytest.mark.parametrize("sees", ["hang", "dead"])
def test_a_look_that_hangs_or_fails_says_so(sees):
    w = Faulty(sees=[sees])
    assert w.ask("Có mấy người?").said == [dialogue.FAILED]
    recovers(w)


def late_worker(w, posted, after):
    """A worker that the dispatcher gives up on and that posts 9 people anyway, when `after` is set."""
    async def look(ledger, unit, grant):
        link = ledger.ask("people", "observation", budget_s=2, grant=grant, frame="f" + grant)

        async def work():
            await after.wait()
            posted.append(ledger.post(Evidence(link, "observation", "ready", "late", Value(9, unit, PEOPLE), w.now, w.now + 5)))

        w.worker = asyncio.create_task(work())
        await asyncio.shield(w.worker)  # the timeout ends the waiting, not the work

    return look


def test_a_look_that_answers_after_its_turn_is_refused():
    w, posted = Faulty(), []

    async def go():
        after = asyncio.Event()
        w.d.look = late_worker(w, posted, after)
        first = await w.d.answer("Có mấy người?")
        late = w.worker

        async def look(ledger, unit, grant):  # the next look: the old worker answers while this one is at work
            after.set()
            await late
            w.sees = [2]
            return await w.look(ledger, unit, grant)

        w.d.look = look
        return first, await w.d.answer("Có mấy người?")

    first, second = asyncio.run(go())
    assert first.said == [dialogue.FAILED] and posted == [False]
    assert "2 người" in second.said[0] and "9" not in second.said[0]
    with pytest.raises(Rejected):
        w.ledger.ask("people", "observation", budget_s=1, grant=w.grants[0], frame="again")
    recovers(w)


def test_a_look_that_answers_while_the_failure_is_said_is_neither_told_nor_remembered():
    w, posted = Faulty(), []

    async def go():
        after = asyncio.Event()

        async def speak(text):
            after.set()
            await w.worker

        w.d.look, w.d.speak = late_worker(w, posted, after), speak
        return await w.d.answer("Có mấy người?")

    assert asyncio.run(go()).said == [dialogue.FAILED]
    assert posted == [True] and w.ledger.recall() is None
    assert w.ask("Lúc nãy có mấy người?").said == [dialogue.past(None)]
    recovers(w)


# no memory
def test_a_model_out_of_memory_hands_over_to_the_other():
    w = local_first()
    w.backend("local", MemoryError())
    assert w.ask("Kể chuyện đi").owner == "cloud"
    recovers(w)


def test_both_models_out_of_memory():
    w = local_first()
    w.backend("local", MemoryError())
    w.backend("cloud", MemoryError())
    assert w.ask("Kể chuyện đi").said == [router.SAY["no_answer"]]
    recovers(w)


def test_out_of_memory_in_mid_sentence_speaks_no_half_sentence():
    w = local_first()
    w.backend("local", "Ngày xưa có một chú thỏ. ", "Chú thỏ rất", MemoryError())
    assert w.ask("Kể chuyện đi").said == ["Ngày xưa có một chú thỏ."] and [n for n, _ in w.asked] == ["local"]
    recovers(w)


# after a tool was admitted
def test_nothing_follows_an_admitted_tool():
    w = Faulty()
    w.backend("cloud", TOOL, TOOL, ConnectionError())
    w.backend("local", TOOL)
    reply = w.ask(FIND, forbidden=())
    assert reply.end == "tool" and [n for n, _ in w.asked] == ["cloud"] and w.closed == ["cloud"]
    recovers(w, admitted=1)


def test_an_interruption_after_admission_repeats_nothing():
    w = Faulty()
    w.backend("cloud", TOOL)
    w.ask(FIND, forbidden=())
    w.d.cancel()
    recovers(w, admitted=1)


# speech output fails
def broken(after=0):
    """A speaker that takes `after` pieces and then fails."""
    heard = []

    async def speak(text):
        if len(heard) == after:
            raise ConnectionError("speaker")
        heard.append(text)

    return speak


def test_the_next_turn_works_after_the_speaker_failed():
    w = Faulty()
    w.d.speak = broken()
    with pytest.raises(ConnectionError):  # the owner of the speaker learns of it
        asyncio.run(w.d.answer("Có mấy người?"))
    assert w.d.history == [] and w.ledger.recall() is None  # what was not heard is not remembered
    recovers(w)


def test_the_speaker_fails_in_the_middle_of_a_model_answer():
    w = Faulty()
    w.backend("cloud", "Câu một. ", "Câu hai. ", "Câu ba.")
    w.d.speak = broken(after=1)
    with pytest.raises(ConnectionError):
        asyncio.run(w.d.answer("Kể chuyện đi"))
    assert w.closed == ["cloud"] and len(w.asked) == 1
    recovers(w)


# one session through all of it
def test_one_voice_and_one_action_through_every_fault():
    w = Faulty()
    w.backend("cloud", TOOL)
    w.ask(FIND, forbidden=())
    for backends in ((["hang"], ["hang"]), ([MemoryError()], [MemoryError()]), ([ConnectionError()], ["Mình đây."])):
        w.backend("cloud", *backends[0])
        w.backend("local", *backends[1])
        w.ask("Kể chuyện đi")
    for sees in ("hang", "dead"):
        w.sees = [sees]
        w.ask("Có mấy người?")
    w.d.speak = broken()
    with pytest.raises(ConnectionError):
        asyncio.run(w.d.answer("2 cộng 3 bằng mấy?"))
    recovers(w, admitted=1)
    assert w.voices == {"approved"}


# defects of dispatch.py: only a cancel or a timeout ends a turn cleanly
def dying(error):
    async def look(ledger, unit, grant):
        ledger.ask("people", "observation", budget_s=2, grant=grant, frame="f" + grant)
        raise error

    return look


DEATHS = [pytest.param(e, marks=pytest.mark.xfail(strict=True, raises=type(e), reason="dispatch.py _count catches only "
                       "TimeoutError: a dead or out-of-memory look escapes answer() and nothing is said"), id=type(e).__name__)
          for e in (RuntimeError("worker died"), BrokenPipeError(), MemoryError())]


@pytest.mark.parametrize("error", DEATHS)
def test_a_look_that_dies_says_so(error):
    w = Faulty()
    w.d.look = dying(error)
    assert w.ask("Có mấy người?").said == [dialogue.FAILED]


@pytest.mark.parametrize("fault", ["look dies", "speaker fails"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="dispatch.py answer() neither closes nor cancels the ledger "
                   "on another exception: the turn stays open and its look grant still allows a capture")
def test_a_failed_turn_leaves_no_open_grant(fault):
    w = Faulty()
    if fault == "look dies":
        w.d.look = dying(RuntimeError("worker died"))
    else:
        w.d.speak = broken()
    with pytest.raises((RuntimeError, ConnectionError)):
        asyncio.run(w.d.answer("Có mấy người?"))
    assert not w.ledger.allows(w.grants[0], "capture") and not w.ledger.active


@pytest.mark.xfail(strict=True, raises=MemoryError, reason="dispatch.py _stream creates the model stream outside its "
                   "try: a backend that fails while loading is not handed over")
def test_a_model_that_fails_as_it_is_called_hands_over():
    w = local_first()

    def load(messages, tools):
        raise MemoryError

    w.d.models["local"] = load
    assert w.ask("Kể chuyện đi").owner == "cloud"


@pytest.mark.xfail(strict=True, raises=ConnectionError, reason="dispatch.py _stream lets an error of stream.aclose() "
                   "escape: the caller never learns that the tool was admitted and may ask again")
def test_a_stream_that_fails_on_close_after_a_tool_still_ends_the_turn():
    w = Faulty()

    async def stream(messages, tools):
        try:
            yield TOOL
        finally:
            raise ConnectionError("close")

    w.d.models["cloud"] = stream
    assert w.ask(FIND, forbidden=()).end == "tool"
