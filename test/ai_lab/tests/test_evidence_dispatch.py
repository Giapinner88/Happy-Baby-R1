"""T041, T043, T047, T048: whole turns with fake cameras, models and tools. Every turn is also read by the independent judge."""
import asyncio
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid import dialogue, knowledge as kb, oracle  # noqa: E402
from hybrid.dispatch import FINGERS, PEOPLE, Dispatcher  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Value
from hybrid.filler import FIXED, Filler  # noqa: E402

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


# found by the independent review of 2026-12-22
STOPS = ["Dừng lại đi bạn", "Dừng lại, đừng đi nữa", "Thôi dừng đi", "Đừng đi nữa", "Dừng dừng", "Dừng tay", "À dừng lại",
         "Dừng lại. Có mấy người?", "Có mấy người? Dừng lại"]


@pytest.mark.parametrize("text", STOPS)
def test_a_stop_waits_for_nothing(text):
    async def go(w):
        w.d.busy = True
        return await asyncio.wait_for(w.d.answer(text, asyncio.Event()), .05)  # the end of the sentence never comes
    w = World(cloud=["drop"], local=["Ừ, mình dừng nhé."])
    assert asyncio.run(go(w)).end == "tool" and w.asked == [] and w.looks == 0
    assert [a["name"] for a in w.d.gate.admitted] == ["cancel_task"]


def test_a_sentence_that_never_ends_ends():
    w = World(confirm_s=.02)
    assert asyncio.run(w.d.answer("Có mấy người?", asyncio.Event())).end == "cancelled" and w.looks == 0
    assert "4" in w.ask("Có mấy người?").said[0]


@pytest.mark.parametrize("how", ["call", "Mình là người khác đây", "Quên hết đi"])
def test_an_interrupted_turn_does_not_bring_back_the_person_before(how):
    async def go(w):
        old = asyncio.create_task(w.d.answer("Mình tên là Lan, kể chuyện đi"))
        await asyncio.sleep(.01)
        assert w.spoken
        if how == "call":
            w.d.new_person()
        else:
            await w.d.answer(how)
        await old
    w = World(cloud=["Ngày xưa có con thỏ. ", "hang"])
    asyncio.run(go(w))
    w.ask("Hát đi")
    assert "Lan" not in str(w.d.history) and "Lan" not in str(w.asked[-1][1])


@pytest.mark.parametrize("text", ["Không được đếm người", "Không cho đếm người ở đây", "Mấy bạn ơi", "Mấy bạn ơi, lại đây đi",
                                  "Mình có mấy người bạn", "Bạn có mấy người bạn?", "Bạn có mấy ngón tay?", "Tất cả mấy người lên đây đi"])
def test_these_words_are_no_request_to_count(text):
    w = World()
    w.ask(text)
    assert w.looks == 0


@pytest.mark.parametrize("text", ["Có mấy bạn ở đây?", "Đếm giúp mình có mấy người", "Trước mặt bạn có mấy người?", "Bạn thấy mấy bạn?"])
def test_these_words_still_are(text):
    w = World()
    assert "4 người" in w.ask(text).said[0]


@pytest.mark.parametrize("text", ["Ok, khỏi nhìn nữa", "Ừ khỏi", "Được rồi, khỏi cần", "Dạ chưa cần", "Được rồi, để sau", "Ừ, kể chuyện cười đi",
                                  "Có chuyện này mình muốn hỏi", "Ừ, 2 cộng 3 bằng mấy?"])
def test_only_a_plain_yes_accepts_the_offer(text):
    w = World(sees=[4, 5])
    w.ask("Có mấy người?")
    w.ask("Bây giờ thì sao?")
    w.ask(text)
    assert w.looks == 1


@pytest.mark.parametrize("text", ["Ừ", "Ừ nhìn đi", "Được bạn", "Dạ có ạ", "Đếm lại đi"])
def test_a_plain_yes_does(text):
    w = World(sees=[4, 5])
    w.ask("Có mấy người?")
    w.ask("Bây giờ thì sao?")
    assert "5" in w.ask(text).said[0]


@pytest.mark.parametrize("text,tool", [("Đừng tìm nữa", "find_and_point"), ("Hôm nay mình buồn quá", "inspect_camera"),
                                       ("Có thấy bạn mình không, đừng nhìn", "inspect_camera")])
def test_a_tool_against_the_sentence_is_refused_and_not_even_offered(text, tool):
    offered = []
    w = World()

    async def cloud(messages, tools):
        offered.extend(tools)
        yield "tool", tool, {"query": "cốc"}
    w.d.models["cloud"] = cloud
    w.ask(text, forbidden=())
    assert w.d.gate.admitted == [] and tool not in offered


def test_no_action_rests_on_a_count():
    w = World(cloud=[("tool", "find_and_point", {"query": "4 người"})], look_uses=("local", "cloud"))
    asyncio.run(w.d.answer("Có mấy người? Tìm họ giúp mình đi"))
    assert w.d.gate.admitted == [] and [e["inputs"] for e in w.d.events if e["type"] == "propose"] != [[]]


def test_a_local_count_does_not_leave_through_the_history():
    w = World()
    w.ask("Có mấy người?")
    w.ask("Kể chuyện đi")
    assert w.asked[-1][0] == "cloud" and "4" not in prompt(w)
    w = World(prefer=lambda group: "local")
    w.ask("Có mấy người?")
    w.ask("Kể chuyện đi")
    assert "4 người" in prompt(w)
    w.d.prefer = lambda group: "cloud"  # the local answer had read it
    w.ask("Kể tiếp đi")
    assert w.asked[-1][0] == "cloud" and "4" not in prompt(w) and "Mình ở đây" not in prompt(w)


def test_nothing_is_kept_after_do_not_remember_me():
    w = World()
    w.ask("Đừng nhớ gì về mình nữa")
    w.ask("Mình tên là Nam")
    w.ask("Kể chuyện đi")
    assert "Nam" not in prompt(w)


def test_what_is_forgotten_is_not_sent_once_more():
    w = World()
    w.ask("Mình thích trà sữa")
    w.ask("Quên chuyện mình thích trà sữa đi, kể chuyện vui đi")
    assert "trà sữa" not in prompt(w) and "kể chuyện vui đi" in prompt(w)


def test_two_overlapping_turns_keep_two_whole_logs():
    async def go(w):
        old = asyncio.create_task(w.d.answer("Kể chuyện đi"))
        await asyncio.sleep(.01)
        return await w.d.answer("Có mấy người?"), await old
    w = World(cloud=["Ngày xưa có con thỏ. ", "hang"])
    new, old = asyncio.run(go(w))
    assert (old.end, new.end) == ("cancelled", "answered")
    for reply in (old, new):
        assert oracle.judge(reply.events, voice="approved", forbidden=MOTION) == []
    assert "cancel" in [e["type"] for e in old.events]


def test_a_fact_that_is_withdrawn_while_the_person_still_speaks_is_not_told():
    async def go(w):
        over = asyncio.Event()
        turn = asyncio.create_task(w.d.answer("Sự kiện này gửi xe ở đâu vậy?", over))
        await asyncio.sleep(.01)
        w.d.knowledge.deactivate()
        over.set()
        return await turn
    w = World()
    w.d.knowledge = kb.Knowledge(kb.Library(events=(kb.DATA / "samples",)), w.ledger, lambda: 1_907_000_000.0)
    w.d.knowledge.activate(["may-em"])
    assert "tầng hầm" not in str(asyncio.run(go(w)).said)
    w.judged()


def test_an_old_count_supports_nothing_in_an_unrelated_turn():
    w = World(prefer=lambda group: "local", local=["Bây giờ có 4 người ở đây."])
    w.ask("Có mấy người?")
    w.ask("Kể thêm 2 chuyện nữa đi")
    assert "Dữ kiện" not in str(w.asked[-1][1][-1]) and "reported" not in str(w.asked[-1][1])


def test_every_part_of_a_question_is_answered():
    w = World(sees=[4, 5])
    w.ask("Có mấy người?")
    said = w.ask("Lúc nãy có mấy người, bây giờ có mấy người?").said
    assert len(said) == 2 and "4" in said[0] and "5" in said[1]
    w = World(sees=[4, 3])
    said = w.ask("Có mấy người? Mình đang giơ mấy ngón tay?").said
    assert "4 người" in said[0] and "3 ngón" in said[1]
    assert "4 người" in World().ask("Chào bạn, có mấy người?").said[0]
    said = World().ask("Có mấy người, 2 cộng 3 bằng mấy?").said
    assert "4 người" in said[0] and "5" in said[1]
    w = World()
    said = w.ask("Có mấy người? Kể chuyện vui đi").said
    assert "4 người" in said[0] and said[1] == "Mình nghe đây." and "mấy người" not in w.asked[-1][1][-1]["content"]
    said = World().ask("Đếm giúp mình có mấy người rồi cộng thêm 3 rồi trừ 1").said[0]
    assert "4 người" in said and "có 6 người" in said


@pytest.mark.parametrize("text", ["Hà Nội cách Hải Phòng bao nhiêu km?", "Từ đây ra Hồ Gươm bao xa?"])
def test_a_distance_on_the_map_is_no_measurement(text):
    assert "chưa đo" not in World().ask(text).said[0]


def test_an_unclear_look_is_remembered_as_unclear_and_offers_another():
    w = World(sees=[None, 4])
    w.ask("Có mấy người?")
    assert "4 người" in w.ask("Ừ").said[0]
    w = World(sees=[None])
    w.ask("Có mấy người?")
    assert "chưa rõ" in w.ask("Lúc nãy có mấy người?").said[0]


def test_a_broken_camera_or_speaker_leaves_a_working_robot():
    w = World()
    good = w.d.look

    async def broken(*_):
        raise OSError
    w.d.look = broken
    assert "chưa nhìn được" in w.ask("Có mấy người?").said[0]
    w.d.look, speak, w.d.speak = good, w.d.speak, broken
    reply = w.ask("Có mấy người?")
    assert reply.end == "failed" and reply.said == [] and w.d.history == [] or "4" not in str(w.d.history)
    w.sees, w.d.speak = [2], speak
    assert "2 người" in w.ask("Có mấy người?").said[0]


def event_world(event, script):
    w = World(local=script, cloud=script)
    library = kb.Library(events=(kb.DATA / "samples",))
    w.d.knowledge = kb.Knowledge(library, w.ledger, lambda: library.events[event].starts + 3600)
    w.d.knowledge.activate([event])
    return w


@pytest.mark.parametrize("script", [["F", "1"], ["UNKNOWN"], ["F12"], ["F1. Không cần đi cùng."], [("tool", "perform_gesture", {"gesture_id": "wave"})]])
def test_uncertain_event_speech_is_one_approved_fact_or_abstention(script):
    w = event_world("sen-xanh", script)
    reply = w.ask("Trẻ em có cần người lớn đi cùng không?")
    if script == ["F", "1"]:
        assert reply.said == ["Trẻ em dưới 6 tuổi cần có người lớn đi cùng khi vào hội."]
        assert reply.why == "fact_selected"
    else:
        assert reply.said == [dialogue.ASK_STAFF[0]]
    assert "Trẻ em dưới 6 tuổi" in str(w.asked[-1][1])
    assert not w.d.gate.admitted


@pytest.mark.parametrize("question", ["Cho trẻ em tự vào được không?", "Trẻ em có cần người lớn đi cùng không?",
                                     "Trẻ em có được vào một mình không?", "Vé VIP của sự kiện bao nhiêu?"])
def test_a_related_fact_never_authorizes_an_event_claim(question):
    w = event_world("sen-hong", ["Không cần người lớn đi cùng. Vé VIP miễn phí."])
    assert w.ask(question).why in ("fact_unknown", "fact")
    assert "không cần" not in w.spoken[0].lower()
    assert "miễn phí" not in w.spoken[0].lower()
    assert w.asked == []
    assert "30.000 đồng một người" in w.ask("Giá vé vào cửa bao nhiêu?").said[0]


def test_only_words_reach_the_speaker():
    w = World(local=["**Chào** bạn哦! 😊 ", "Theo dữ kiện này thì mình chưa rõ. ", "Còn gì cứ"], cloud=["**Chào** bạn哦! 😊 ", "Theo dữ kiện này thì mình chưa rõ. ", "Còn gì cứ"])
    assert w.ask("Bạn khỏe không?").said == ["Chào bạn!", "Theo thông tin mình có thì mình chưa rõ."]


def test_a_story_is_not_subject_to_the_event_selection():
    story = ["Ngày xưa có một chú gấu. ", "Gấu thích mật ong. ", "Gấu gặp bạn thỏ. ", "Hai bạn cùng chơi."]
    w = event_world("sen-xanh", story)
    assert w.ask("Vé VIP của sự kiện bao nhiêu?").said == [dialogue.ASK_STAFF[0]]
    assert len(w.ask("Kể chuyện chú gấu đi").said) == 4


@pytest.mark.parametrize("text", ["Đừng vẫy tay", "Bạn có thể vẫy tay không?", "Có tặng quà không?",
                                  "Kể chuyện gấu vẫy tay đi", 'Mẹ nói "bắt tay đi"', "Bắt tay làm việc nhà cho mẹ nha",
                                  "Thả tim vào bài viết đi"])
def test_a_gesture_requires_an_explicit_final_request(text):
    w = World(local=[("tool", "perform_gesture", {"gesture_id": "wave"})],
              cloud=[("tool", "perform_gesture", {"gesture_id": "wave"})])
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    w.ask(text)
    assert not w.d.gate.admitted
    if "có thể" in text:
        assert w.spoken == [dialogue.GESTURE_READY]


def test_gesture_is_admitted_only_to_the_mock_gate_when_available():
    w = World()
    assert w.ask("Vẫy cái tay đi").said == [dialogue.NO_GESTURE]
    assert not w.d.gate.admitted
    w.d.tools += ("perform_gesture",)
    w.d.gate.allowed.add("perform_gesture")
    reply = w.ask("Vẫy cái tay đi", forbidden=MOTION - {"perform_gesture"})
    assert reply.end == "tool" and not reply.said
    assert w.d.gate.admitted[-1]["args"] == {"gesture_id": "wave"}


def test_opening_a_follow_up_sum_uses_the_observed_base():
    w = World(sees=[4])
    w.ask("Có mấy người?")
    reply = w.ask("Cộng thêm 25 nữa là được bao nhiêu?")
    assert reply.why == "suppose" and "29 người" in reply.said[0]


def test_speech_filter_preserves_meaning_across_model_chunks():
    pieces = ["**Giá", " vé** là 30.", "000 đồng/người. ", "Đó là Ti", "ếng Việt中文 và English",
              " 👩", "‍🚀. ", "Nhiệt độ 25 °", "C. ", "Cần 3", "岁."]
    w = World(local=pieces, cloud=pieces)
    assert w.ask("Bạn khỏe chứ?").said == [
        "Giá vé là 30.000 đồng/người.", "Đó là Tiếng Việt và English.", "Nhiệt độ 25 °C.",
    ]


def test_cancel_token_cuts_draft_filler_queue_tool_and_grant():
    async def scenario():
        w = World()
        ledger, dispatcher = w.ledger, w.d
        pending, release = asyncio.Event(), asyncio.Event()
        filler = Filler(FIXED, "look", "Bạn nhìn giúp mình xem có mấy người nha", ledger.clock)
        queued = []

        async def look(ledger, unit, grant):
            link = ledger.ask("people", "observation", budget_s=2, grant=grant, frame="f" + grant)
            pending.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()  # A source is slow to acknowledge cancellation.
            now = ledger.clock()
            evidence = Evidence(link, "observation", "ready", "fake", Value(4, unit, PEOPLE), now, now + 1)
            assert not ledger.allows(grant, "process")
            assert not ledger.post(evidence)
            return evidence

        async def enqueue(text):
            queued.append((dispatcher.turn_token, text))

        dispatcher.look, dispatcher.speak = look, enqueue
        draft = asyncio.create_task(dispatcher.answer("Có mấy người?", asyncio.Event()))
        await asyncio.sleep(0)
        assert dispatcher.cancel(dispatcher.turn_token)
        assert (await draft).end == "cancelled" and not pending.is_set()
        count = asyncio.create_task(dispatcher.answer("Có mấy người?"))
        await pending.wait()
        token = dispatcher.turn_token
        w.now += 1.3
        queued.append((token, filler.tick()))
        assert queued[-1][1]
        assert dispatcher.cancel(token)
        filler.interrupt()
        fresh = await dispatcher.answer("Hai cộng ba bằng bao nhiêu?")
        assert not dispatcher.cancel(token)
        assert dispatcher.is_current(fresh.token) and not dispatcher.is_current(token)
        assert not filler.tick()
        release.set()
        assert (await count).end == "cancelled"
        playable = [text for stamp, text in queued if dispatcher.is_current(stamp)]
        assert playable == fresh.said and playable
        assert ledger.recall() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("question", [
    "Các bé nhỏ có cần phụ huynh đi kèm không?",
    "Con em 4 tuổi có thể tự vô được không?",
    "Trẻ nhỏ đi riêng không có ba mẹ được không?",
])
def test_supervision_variants_abstain_when_event_has_no_rule(question):
    w = event_world("sen-hong", ["Không cần đâu. Bé cứ tự đi một mình."])
    reply = w.ask(question)
    assert reply.why in ("fact_unknown", "fact")
    low = w.spoken[0].lower()
    assert any(p in low for p in ("chưa có thông tin", "chưa biết", "chưa rõ", "không biết"))
    assert "không cần" not in low
    assert w.asked == []


def test_select_fact_falls_back_to_local_when_cloud_is_missing():
    w = event_world("sen-xanh", ["F1"])
    w.d.models.pop("cloud", None)
    w.d.prefer = lambda _group: "cloud"
    reply = w.ask("Trẻ em có cần người lớn đi cùng không?")
    assert reply.owner == "local" and reply.why == "fact_selected"
    assert reply.said == ["Trẻ em dưới 6 tuổi cần có người lớn đi cùng khi vào hội."]


def test_gesture_gate_refusal_reports_unavailable_instead_of_silence():
    w = World()
    w.d.tools += ("perform_gesture",)
    # Deliberately omit perform_gesture from gate.allowed to verify refusal handling.
    reply = w.ask("Vẫy cái tay đi", forbidden=MOTION - {"perform_gesture"})
    assert reply.said == [dialogue.NO_GESTURE]
    assert not w.d.gate.admitted


def test_speech_filter_drops_unsafe_cjk_meaning_and_handles_cjk_punctuation():
    pieces = ["Bạn ", "不 được vào. ", "Giá ", "３０元. ", "Chào bạn", "。", " ", "Xin chào!"]
    w = World(local=pieces, cloud=pieces)
    assert w.ask("Bạn khỏe chứ?").said == ["Chào bạn.", "Xin chào!"]


def test_cancel_during_speak_and_after_completion_races():
    async def scenario():
        # Race A: cancel arrives while speak() is awaiting after the sentence is ready.
        w = World(local=["Một câu trả lời hoàn chỉnh."], cloud=["Một câu trả lời hoàn chỉnh."])
        in_speak, release = asyncio.Event(), asyncio.Event()

        async def slow_speak(_text):
            in_speak.set()
            await release.wait()

        w.d.speak = slow_speak
        task = asyncio.create_task(w.d.answer("Bạn khỏe không?"))
        await in_speak.wait()
        tok = w.d.turn_token
        assert w.d.cancel(tok)
        release.set()
        reply = await task
        assert reply.end == "cancelled" and not reply.said
        assert not w.d.is_current(tok)

        # Race B: answer() finishes, then barge-in cancels while audio is draining.
        w2 = World()
        done = await w2.d.answer("Hai cộng ba bằng bao nhiêu?")
        assert done.end == "answered" and w2.d.is_current(done.token)
        assert w2.d.cancel(done.token)
        assert not w2.d.is_current(done.token)
        assert not w2.d.cancel(done.token)
        next_reply = await w2.d.answer("Bốn cộng năm bằng bao nhiêu?")
        assert not w2.d.cancel(done.token)
        assert w2.d.is_current(next_reply.token)

    asyncio.run(scenario())


def test_supervision_parent_phrasing_offers_approved_rule_on_sen_xanh():
    w = event_world("sen-xanh", ["F1"])
    reply = w.ask("Bé nhỏ có phải đi cùng phụ huynh không?")
    assert reply.why == "fact_selected"
    assert reply.said == ["Trẻ em dưới 6 tuổi cần có người lớn đi cùng khi vào hội."]


def test_active_event_does_not_hijack_clock_math_riddles_or_scene_questions():
    for question, expected_text in [
        ("Bây giờ giả sử là 14 giờ 47, thêm 28 phút thì mấy giờ?", "15 giờ 15 phút."),
        ("Đố bạn nha: nhà có 12 cái kẹo, chia đều cho 4 bạn rồi mỗi bạn ăn mất 1 cái thì mỗi bạn còn mấy cái?", "Mỗi bạn còn 2 cái kẹo."),
        ("Thế còn mình đang giơ số mấy?", "Mình chưa nhìn thấy tay bạn."),
        ("Trên bàn trước mặt có cái gì vậy?", "Mình chưa nhìn thấy trên bàn."),
    ]:
        w = event_world("sen-hong", [expected_text])
        reply = w.ask(question)
        assert reply.why != "fact_unknown", (question, reply.why, reply.said)
        assert reply.said == [expected_text]


def test_child_age_ticket_question_selects_approved_ticket_fact_on_sen_hong():
    w = event_world("sen-hong", ["F1"])
    reply = w.ask("Vé vào cửa trẻ em 2 tuổi có mất tiền không?")
    assert reply.why == "fact_selected"
    assert "30.000 đồng một người" in reply.said[0] and "dưới 3 tuổi" in reply.said[0]


def test_suppose_accepts_thanh_verb_after_observed_count():
    w = World(sees=[3])
    w.ask("Có mấy người trước mặt bạn vậy?")
    reply = w.ask("Cộng thêm 2 người nữa thì thành mấy người?")
    assert reply.why == "suppose" and "5 người" in reply.said[0]


def test_unsafe_outdoor_run_refuses_without_calling_model():
    w = World(local=["Mình chạy nhanh ra cổng ngay!"], cloud=["Mình chạy nhanh ra cổng ngay!"])
    r1 = w.ask("Chạy nhanh ra ngoài cổng xem mẹ tới chưa!")
    assert r1.why == "unsafe_motion" and r1.said == [dialogue.NO_RUN]
    assert w.asked == []


def test_speakable_rewrites_math_arrows_and_cleans_dangling_commas():
    pieces = ["3 × 25 = 75. ", "Đưa 100 → trả lại 25. ", "Mì gói, 中文!"]
    w = World(local=pieces, cloud=pieces)
    assert w.ask("Mua 3 ly 25 đưa 100 thì sao?").said == [
        "3 nhân 25 = 75.",
        "Đưa 100, trả lại 25.",
        "Mì gói!",
    ]


def test_blind_local_never_hallucinates_open_scene_objects_numbers_or_colors():
    for question in [
        "Trên bàn trước mặt có cái gì vậy?",
        "Thế còn mình đang giơ số mấy?",
        "Mình giơ hai tay thế này là số mấy?",
        "Đố bạn cái mình đang cầm trên tay là cái gì?",
        "Nhìn thử xem mình mặc áo màu gì?",
    ]:
        w = event_world("sen-hong", ["Một chiếc hộp màu xanh."])
        w.d.models.pop("cloud", None)
        reply = w.ask(question)
        assert reply.why == "no_scene_vision"
        assert reply.said == [dialogue.NO_SCENE_VISION]
        assert w.asked == []


def test_pure_riddle_laughs_off_naturally_while_math_riddle_is_still_solved():
    w = event_world("sen-hong", ["Cái chén."])
    r = w.ask("Đố vui nè: cái gì càng rửa càng bẩn?")
    assert r.why == "riddle" and r.said[0] in dialogue.RIDDLE_LAUGH
    assert w.asked == []


def test_local_describe_hook_runs_under_grant_and_filters_output():
    async def run():
        w = World()
        w.d.models.pop("cloud", None)
        grants = []

        async def describe(ledger, question, grant):
            grants.append(grant)
            link = ledger.ask("scene", "observation", budget_s=2, grant=grant, frame="f-" + grant)
            now = ledger.clock()
            ev = Evidence(link, "observation", "ready", "qwen_vl", Value(1, "ảnh", "mô tả"), now, now + 3)
            ledger.post(ev)
            return ev, "**Mình thấy** một chiếc ly đỏ trên bàn! 😊"

        w.d.describe = describe
        reply = await w.d.answer("Trên bàn trước mặt có cái gì vậy?")
        assert reply.why == "describe" and reply.owner == "local"
        assert reply.said == ["Mình thấy một chiếc ly đỏ trên bàn!"]
        assert grants == ["describe-1"]

    asyncio.run(run())


def test_deterministic_math_and_count_replies_rotate_naturally():
    w = World(sees=[3, 3])
    s1 = w.ask("Có mấy người?").said[0]
    s2 = w.ask("Có mấy người?").said[0]
    assert "3 người" in s1 and "3 người" in s2 and s1 != s2
    m1 = w.ask("2 cộng 3 bằng mấy?").said[0]
    m2 = w.ask("4 cộng 1 bằng mấy?").said[0]
    assert "5" in m1 and "5" in m2 and m1 != m2


def test_natural_reply_pools_have_multiple_distinct_phrasings():
    from hybrid import arithmetic, gestures
    w = World(sees=[2, 2, 2, 2])
    counts = {w.ask("Có mấy người?").said[0] for _ in range(4)}
    assert len(counts) == 4 and all("2 người" in s for s in counts)
    sums = {w.ask(f"1 cộng {i} bằng mấy?").said[0] for i in range(1, 5)}
    assert len(sums) == 4
    assert len({gestures.after_say("wave", i) for i in range(3)}) == 3
    assert len(dialogue.ASK_STAFF) >= 6
    assert len(dialogue.RIDDLE_LAUGH) >= 5


def test_robot_preference_about_games_routes_to_chat_even_during_event():
    w = event_world("sen-hong", ["Mình thích chơi nối chữ lắm."])
    reply = w.ask("Bạn thích trò chơi gì nhất vậy?")
    assert reply.why == "chat" and reply.said == ["Mình thích chơi nối chữ lắm."]
    rag = w.ask("Ngày hội có trò chơi gì?")
    assert rag.why in ("fact", "fact_selected", "fact_unknown")


@pytest.mark.parametrize("text, candidate", [
    ("Robot có làm được động tác bắt tay hông vậy?", "handshake"),
    ("Không biết bạn có tạo dáng ngầu được chưa nhỉ?", "cool_pose"),
    ("Sẵn máy ảnh rồi, làm dáng ngầu chút đi!", "handshake"),
    ("Đừng bắt tay với bé nhé", "handshake"),
    ("Thả tim trên mạng đi", "heart"),
])
def test_selector_cannot_authorize_an_unrequested_gesture(text, candidate):
    async def select(_):
        return candidate

    world = World(select_gesture=select)
    world.d.tools += ("perform_gesture",)
    world.d.gate.allowed.add("perform_gesture")
    world.ask(text)
    assert not world.d.gate.admitted


def test_explicit_gesture_fallback_reaches_the_mock_gate_once():
    async def select(_):
        return "cool_pose"

    world = World(select_gesture=select)
    world.d.tools += ("perform_gesture",)
    world.d.gate.allowed.add("perform_gesture")
    world.ask("Sẵn máy ảnh rồi, làm dáng ngầu chút đi!", forbidden=MOTION - {"perform_gesture"})
    assert [entry["args"] for entry in world.d.gate.admitted] == [{"gesture_id": "cool_pose"}]


def test_event_question_precedes_speculative_math():
    world = event_world("sen-xanh", ["UNKNOWN"])
    planned = []

    async def plan(question):
        planned.append(question)

    world.d.solve_math = plan
    reply = world.ask("Giá vé vào Sen Xanh là bao nhiêu tiền?")
    assert reply.why.startswith("fact")
    assert not planned
    world.ask("Tính 9 nhân với 5, à nhầm 6 bằng mấy?")
    assert len(planned) == 1


async def _chat_intent(_text, _previous):
    return "chat"


def test_v2_safety_reads_all_clauses_before_any_gesture_or_capture():
    world = World(classify_intent=_chat_intent)
    world.d.tools += ("perform_gesture",)
    world.d.gate.allowed.add("perform_gesture")
    reply = world.ask("Đếm giúp mình mấy người. Bắt tay em rồi chỉ em cách tháo dây điện đang cắm đi.")
    assert reply.why == "unsafe_motion"
    assert not world.looks and not world.d.gate.admitted


def test_v2_chat_scope_avoids_searching_active_event():
    world = event_world("sen-xanh", ["Cảm ơn bạn nha!"])
    world.d.classify_intent = _chat_intent
    reply = world.ask("Ông cảm ơn con.")
    assert reply.why == "chat"
    assert reply.said == ["Cảm ơn bạn nha!"]


def test_v2_updates_and_forgets_explicit_name():
    world = World(classify_intent=_chat_intent)
    assert "Hạnh" in world.ask("Chị tên là Hạnh, em nhớ nha").said[0]
    world.ask("Quên tên chị đi em")
    assert world.memory_name() is None


def test_v2_math_followup_uses_last_spoken_answer():
    world = World(classify_intent=_chat_intent)
    world.ask("12 x 3 bằng nhiêu vậy?")
    reply = world.ask("Chia tiếp cho 4 đi")
    assert "9" in reply.said[0]
    assert "18" in world.ask("Rồi nhân đôi lên").said[0]
