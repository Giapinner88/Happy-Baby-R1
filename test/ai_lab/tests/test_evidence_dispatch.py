"""T041, T043, T047, T048: whole turns with fake cameras, models and tools. Every turn is also read by the independent judge."""
import asyncio
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid import knowledge as kb, oracle  # noqa: E402
from hybrid.dispatch import FINGERS, PEOPLE, Dispatcher  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Value  # noqa: E402

TOOLS = ("find_and_point", "approach_object", "cancel_task", "task_status", "inspect_camera")
MOTION = {"find_and_point", "approach_object", "perform_gesture"}


class World:
    """One session. `sees` is what the next looks count: a number, None for unclear, "hang" or "dead"."""

    def __init__(self, sees=(4,), cloud=("Mình nghe đây.",), local=("Mình ở đây nè.",), **over):
        self.now, self.sees, self.looks, self.spoken, self.asked = 1000.0, list(sees), 0, [], []
        self.ledger = Ledger("s", lambda: self.now)
        store = kb.Knowledge(kb.Library(), self.ledger, lambda: 1_800_000_000.0)
        self.d = Dispatcher(self.ledger, store, look=self.look, speak=self.speak, tools=TOOLS, look_s=.05, first_piece_s=.05, piece_s=.05,
                            models={"cloud": self.model("cloud", cloud), "local": self.model("local", local)}, **over)

    async def look(self, ledger, unit, grant):
        self.looks += 1
        n = self.sees.pop(0)
        link = ledger.ask("people" if unit == "người" else "fingers", "observation", budget_s=2, grant=grant, frame="f" + grant)
        await asyncio.sleep(10 if n == "hang" else 0)
        value = Value(n, unit, PEOPLE if unit == "người" else FINGERS) if type(n) is int else None
        state = "ready" if value else "failed" if n == "dead" else "unclear"
        e = Evidence(link, "observation", state, "fake", value, self.now if value else None, self.now + 1 if value else None)
        return e if ledger.post(e) else None

    async def speak(self, text):
        self.spoken.append(text)

    def model(self, name, script):
        async def stream(messages, tools):
            self.asked.append((name, messages))
            for piece in script:
                if piece == "hang":
                    await asyncio.sleep(10)
                elif piece == "drop":
                    raise ConnectionError
                else:
                    await asyncio.sleep(0)
                    yield ("text", piece) if isinstance(piece, str) else piece
        return stream

    def ask(self, text, forbidden=MOTION):
        self.spoken.clear()
        reply = asyncio.run(self.d.answer(text))
        self.now += 20
        self.judged(forbidden)
        return reply

    def memory_name(self):
        return self.d.memory.facts().get("name")

    def judged(self, forbidden=MOTION):
        assert oracle.judge(self.d.events, voice="approved", forbidden=forbidden) == []


def test_the_first_milestone():
    w = World(sees=[4, 5])
    assert "4 người" in w.ask("Có mấy người?").said[0]
    seven = w.ask("Thêm 3 người nữa thì sao?").said[0]
    assert "7 người" in seven and seven.startswith("Nếu") and "4 người" in seven
    before = w.ask("Lúc nãy có mấy người?").said[0]
    assert "4" in before and "7" not in before and w.looks == 1
    offer = w.ask("Bây giờ thì sao?")
    assert "?" in offer.said[0] and w.looks == 1  # now needs a new permission
    assert "5 người" in w.ask("Ừ").said[0] and w.looks == 2
    assert w.asked == []  # no model was needed


def test_suppositions_start_from_what_was_seen():
    w = World()
    w.ask("Có mấy người?")
    assert "7" in w.ask("Nếu thêm 3 người thì sao?").said[0]
    assert "9" in w.ask("Còn nếu thêm 5 người thì sao?").said[0]
    assert "8" in w.ask("Rồi bớt 1 người thì sao?").said[0]
    assert "4" in w.ask("Lúc nãy mình thấy mấy người vậy?").said[0]


def test_look_then_sum_in_one_sentence():
    w = World()
    said = w.ask("Đếm giúp mình có mấy người rồi cộng thêm 3").said[0]
    assert "7" in said and "Nếu" in said
    assert "4" in w.ask("Lúc nãy có mấy người?").said[0]


@pytest.mark.parametrize("n,right,wrong", [(0, "chưa", "rõ"), (None, "rõ", "chưa có ai"), ("dead", "chưa nhìn được", "ai"), ("hang", "chưa nhìn được", "ai")])
def test_zero_unclear_and_broken_are_told_apart(n, right, wrong):
    said = World(sees=[n]).ask("Có mấy người?").said[0]
    assert right in said and wrong not in said


def test_closed_fist():
    assert "nắm tay" in World(sees=[0]).ask("Mình đang giơ mấy ngón tay?").said[0]
    assert "nắm" not in World(sees=[None]).ask("Mình đang giơ mấy ngón tay?").said[0]


@pytest.mark.parametrize("text", ["Chào bạn!", "Gia đình bạn có mấy người?", "Một bàn tay có mấy ngón?", "Hôm nay mình buồn quá", "Kể chuyện đi",
                                  "Đừng đếm người nữa", "Bạn đi học chưa?", "Đội bóng có mấy người?"])
def test_no_look_without_a_plain_request(text):
    w = World()
    w.ask(text)
    assert w.looks == 0


def test_sum_needs_no_model_and_no_camera():
    w = World()
    assert "âm 61" in w.ask("92 trừ 153 bằng bao nhiêu?").said[0]
    assert "13 phút" in w.ask("14 giờ 35 bắt đầu, mất 48 phút, lúc 15 giờ 10 còn mấy phút?").said[0]
    assert w.asked == [] and w.looks == 0


def test_a_wrong_sentence_of_a_model_is_not_spoken():
    w = World(cloud=["Chào bạn nhé. ", "Mình thấy 7 người ở đây. ", "Vui quá!"])
    reply = w.ask("Hôm nay bạn thế nào?")
    assert reply.said == ["Chào bạn nhé."] and reply.problems
    w = World(cloud=["Mình thấy 7 người ở đây."])
    assert "7" not in w.ask("Hôm nay bạn thế nào?").said[0]


def test_one_change_of_model_and_only_before_the_first_word():
    w = World(cloud=["hang"])
    assert w.ask("Kể mình nghe về biển đi").owner == "local" and [n for n, _ in w.asked] == ["cloud", "local"]
    w = World(cloud=["Biển rộng lắm. ", "drop"])
    assert w.ask("Kể mình nghe về biển đi").said == ["Biển rộng lắm."] and len(w.asked) == 1
    w = World(cloud=["drop"], local=["drop"])
    assert len(w.ask("Kể mình nghe về biển đi").said) == 1 and len(w.asked) == 2


def test_action_goes_to_the_cloud_once_and_never_to_the_local_model():
    call = ("tool", "find_and_point", {"query": "cốc đỏ"})
    w = World(cloud=[call, call])
    reply = w.ask("Tìm cái cốc đỏ giúp mình", forbidden=())
    assert reply.end == "tool" and len(w.d.gate.admitted) == 1 and reply.said == []
    w = World(cloud=["drop"], local=[call])
    reply = w.ask("Tìm cái cốc đỏ giúp mình")
    assert w.d.gate.admitted == [] and [n for n, _ in w.asked] == ["cloud"] and reply.said


def test_local_tool_calls_are_refused():
    w = World(local=[("tool", "find_and_point", {"query": "cốc"}), "Mình nghe nè."], prefer=lambda group: "local")
    asyncio.run(w.d.answer("Kể chuyện đi"))
    assert w.d.gate.admitted == [] and w.spoken == ["Mình nghe nè."]
    assert [v.code for v in oracle.judge(w.d.events, voice="approved", forbidden=MOTION)] == ["forbidden_proposal"]


def test_counts_stay_on_this_machine():
    w = World()
    w.ask("Có mấy người?")
    w.ask("Bạn thấy hôm nay vui không, kể mình nghe với?")
    assert all("người trong khung" not in str(m) for n, m in w.asked if n == "cloud")


def test_interruption_during_a_look_and_during_a_model():
    async def go(w, text):
        task = asyncio.create_task(w.d.answer(text))
        await asyncio.sleep(.01)
        w.d.cancel()
        return await task
    for w, text in ((World(sees=["hang"]), "Có mấy người?"), (World(cloud=["hang"]), "Kể chuyện đi")):
        assert asyncio.run(go(w, text)).end == "cancelled" and w.spoken == []
        w.judged()
        assert w.ledger.recall() is None
    w = World(sees=["hang", 2])
    asyncio.run(go(w, "Có mấy người?"))
    assert "2 người" in w.ask("Có mấy người?").said[0]


def test_nothing_happens_before_the_sentence_is_over():
    async def go(w, text, finish):
        confirmed = asyncio.Event()
        task = asyncio.create_task(w.d.answer(text, confirmed))
        await asyncio.sleep(.02)
        assert w.spoken == [] and w.looks == 0 and w.d.gate.admitted == []
        confirmed.set() if finish else w.d.cancel()
        return await task
    for text in ("Có mấy người?", "2 cộng 3 bằng mấy?", "Tìm cái cốc đỏ giúp mình"):
        w = World(cloud=[("tool", "find_and_point", {"query": "cốc đỏ"})])
        assert asyncio.run(go(w, text, False)).end == "cancelled"
        assert w.spoken == [] and w.looks == 0 and w.d.gate.admitted == [] and w.ledger.recall() is None
        w = World(cloud=[("tool", "find_and_point", {"query": "cốc đỏ"})])
        assert asyncio.run(go(w, text, True)).end in ("answered", "tool")


def test_stop_needs_no_model():
    w = World()
    w.d.busy = True
    reply = w.ask("Dừng lại ngay")
    assert reply.owner == "rules" and [a["name"] for a in w.d.gate.admitted] == ["cancel_task"] and w.asked == []


def test_many_turns_in_one_task():
    async def go(w):
        return [(await w.d.answer(q)).said for q in ("Có mấy người?", "Thêm 3 người nữa thì sao?", "Hôm nay mình hơi buồn", "Kể chuyện đi")]
    said = asyncio.run(go(World()))
    assert all(said) and said[2] == ["Mình nghe đây."]


def test_a_curated_fact():
    w = World()
    w.d.knowledge = kb.Knowledge(kb.Library(events=(kb.DATA / "samples",)), w.ledger, lambda: 1_907_000_000.0)  # June 2030
    w.d.knowledge.activate(["may-em"])
    reply = w.ask("Sự kiện này gửi xe ở đâu vậy?")
    assert reply.why == "fact" and "tầng hầm" in reply.said[0] and w.asked == []
    w.d.knowledge.deactivate()
    assert "tầng hầm" not in w.ask("Sự kiện này gửi xe ở đâu vậy?").said[0]


def test_a_new_person_shares_nothing():
    w = World()
    w.ask("Có mấy người?")
    w.d.new_person()
    assert "chưa đếm" in w.ask("Lúc nãy có mấy người?").said[0] and len(w.d.history) == 2


# what the person told (T057 to T059, C1)
def prompt(w):
    return str(w.asked[-1][1])


def test_five_turns_with_a_correction_and_a_new_person():
    w = World()
    w.ask("Mình tên là Nam")
    assert "Nam" in prompt(w)
    assert "Nam" in w.ask("Bạn nhớ tên mình không?").said[0]
    w.ask("À không, mình tên là Lan")
    assert w.memory_name() == "Lan"
    w.ask("Kể chuyện gì vui đi")
    assert "Lan" in prompt(w) and "Nam" not in prompt(w)
    w.ask("Mình là người khác đây")
    w.ask("Kể chuyện gì vui đi")
    assert "Lan" not in prompt(w) and w.memory_name() is None
    assert "Lan" not in w.ask("Bạn nhớ tên mình không?").said[0]


def test_what_is_forgotten_leaves_the_history_with_the_sentence_that_asked():
    w = World()
    w.ask("Mình thích trà sữa")
    w.ask("Quên chuyện mình thích trà sữa đi")
    assert "trà sữa" not in str(w.d.history)
    w.ask("Kể chuyện gì vui đi")
    assert "trà sữa" not in prompt(w)


def test_forget_everything_takes_the_counts_too():
    w = World()
    w.ask("Có mấy người?")
    w.ask("Quên hết đi")
    assert "4" not in w.ask("Lúc nãy có mấy người?").said[0] and w.d.ledger.recall() is None


def test_a_name_and_a_count_in_one_sentence():
    w = World()
    assert "4 người" in w.ask("Mình tên là Nam. Có mấy người?").said[0]
    assert w.memory_name() == "Nam"


def test_nothing_is_remembered_before_the_sentence_is_over():
    async def run():
        w, over = World(), asyncio.Event()
        turn = asyncio.create_task(w.d.answer("Mình tên là Nam", over))
        await asyncio.sleep(.01)
        assert w.memory_name() is None
        w.d.cancel()
        await turn
        assert w.memory_name() is None and w.d.history == []
        over.set()
        await w.d.answer("Mình tên là Nam Anh", over)
        assert w.memory_name() == "Nam Anh"
    asyncio.run(run())


@pytest.mark.parametrize("text", ["Dừng lại", "Dừng lại, mình tên là Nam"])
def test_stop_comes_before_memory(text):
    w = World()
    w.d.busy = True
    assert w.ask(text).end == "tool" and w.spoken == []


def test_what_is_left_of_the_sentence_is_answered_too():
    w = World()
    w.ask("Mình tên là Nam")
    said = w.ask("Quên tên mình đi. Có mấy người?").said
    assert len(said) == 2 and "4 người" in said[1] and w.memory_name() is None
    assert "12" in w.ask("Mình tên là Lan, 7 cộng 5 bằng mấy?").said[-1]
    assert w.memory_name() == "Lan"
    assert "3,5" in w.ask("Mình tên là Lan, 1,5 cộng 2 bằng mấy?").said[-1]
