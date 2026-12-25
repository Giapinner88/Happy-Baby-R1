"""The robot says only what is so, and no order is lost. Cases of the two live sessions of 2026-12-24, 15:58 and 16:38, and of 17:11."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with as plain_rig  # noqa: E402
from test_turn_interrupt import robot_talks, talking  # noqa: E402
from test_turn_taking import ACT, LONG, run  # noqa: E402
from hb_voice import deeds, hearing, local_talk, movement, own_lines  # noqa: E402
from hb_voice.camera_consent import CameraConsent, clear_order, counted, destination, perhaps_to, sequel  # noqa: E402

def rig_with(tmp_path, **kwargs):
    rig = plain_rig(tmp_path, **kwargs)
    rig.turns.wire.consent = rig.consent  # as app.py does it
    return rig


BOX, CHAIR = "đi tới thùng giấy", "đi đến cái ghế"


def obeys(server):
    """With a tool_choice there is only that call, like the real server."""
    create = server.on_response_create
    server.told = []

    def on_response_create(event, event_id):
        choice, scripts = (event.get("response") or {}).get("tool_choice"), dict(server.script)
        if isinstance(choice, dict):
            server.told.append((choice["name"], event["response"]["instructions"]))
            server.script = {text: [{"call": choice["name"]}] for text in (*server.script, *(p for p, _ in server.phrases.values()))}
        create(event, event_id)
        server.script = scripts
    server.on_response_create = on_response_create


# ---------------------------------------------------------------- a clear order in the last second of a walk (16:37:41)
@pytest.mark.parametrize("sound, starts", [(None, True), ("", True), ("cái đó đẹp ghê", True), ("à thôi đừng", False), ("không, cái khác cơ", False)])
def test_an_order_in_the_last_second_of_a_walk(sound, starts, tmp_path):
    """The walk to the box arrives while the call for the chair still waits for the silence of the person, and somebody makes a sound."""
    async def story(rig):
        await talking(rig, sound_s=1.0)
        rig.server.script[BOX] = rig.server.script[CHAIR] = [{"call": "approach_object"}]
        arrived = rig.tool_wait = asyncio.Event()
        await rig.say(BOX)
        await rig.quiet(ACT + 1)
        assert rig.ran == ["approach_object"]
        await rig.say(CHAIR)
        await rig.quiet(0.8)
        rig.tool_wait = None
        arrived.set()
        await robot_talks(rig)  # "Tới nơi rồi nè, nó đây nè."
        if sound is None:
            await rig.quiet(1.5)
            assert rig.ran == ["approach_object"] * 2  # at once, not after the sentence about the box and another silence
        else:
            rig.turns.wire.over_older_answer = lambda turn: False  # the sound comes before the silence is over
            await rig.robot_done()
            assert rig.ran == ["approach_object"]
            await rig.say(sound, 0.4)
        await rig.quiet(6.0)
        assert rig.ran.count("approach_object") == (2 if starts else 1)
        assert rig.turns.wire._kept is None and not any("chưa nghe rõ" in said for said in rig.said)
        rig.unclean = True
    run(rig_with(tmp_path), story)


def test_a_new_order_takes_the_place_of_the_one_that_waits(tmp_path):
    async def story(rig):
        await talking(rig, sound_s=0.5)
        rig.server.script[CHAIR] = [{"call": "approach_object"}]
        rig.server.script["tìm cái bàn đi"] = [{"call": "find_and_point"}]
        await rig.say(CHAIR)
        await rig.quiet(0.9)
        rig.turns._turn.spoken = True  # something was said by the robot meanwhile, so this is not one utterance any more
        await rig.say("tìm cái bàn đi")
        await rig.quiet(4.0)
        assert rig.ran == ["find_and_point"]
        rig.unclean = True
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- what the robot says about itself
@pytest.mark.parametrize("text, kinds", [
    ("Mình quay vòng tròn rồi nha, bạn có muốn mình quay lại không?", {"turn": True}), ("Nó đã đến thùng giấy rồi nè, bạn ơi!", {"walk": True}),
    ("Tới nơi rồi nè.", {"walk": True}), ("Mình chỉ rồi đó.", {"find": True}), ("Đã tìm thấy cái ghế rồi", {"find": True}), ("Mình quay trái đây!", {"turn": True}),
    ("Mình đang đi tới đó.", {"walk": False}), ("Mình vẫy tay chào rồi nè", {"gesture": True}),
    ("Mình chỉ có một mình thôi.", {}), ("Mình thấy vui lắm rồi.", {}), ("Hôm nay mình đã đi học rồi", {}), ("Mình chưa quay đâu", {}),
    ("Ngày xưa có con thỏ đã đi vào rừng rồi", {}), ("Bạn đi tới nơi rồi à?", {}), ("Vậy là đã đến mùa xuân rồi", {}), ("Mình tìm được câu trả lời rồi", {}),
    ("Mình có thể đi tới cái ghế.", {}), ("Mình sẽ kể chuyện cho bạn nghe nha.", {})])
def test_what_a_sentence_claims(text, kinds):
    assert deeds.claimed(text) == kinds


@pytest.mark.parametrize("text, wrong", [
    ("Bạn ơi, mình không thể đi đâu vì mình là robot, nhưng mình giúp bạn làm việc trên máy tính nha!", True), ("Mình không thể chỉ trực tiếp bằng tay", True),
    ("Mình không có chân nên không đi được", True), ("Mình không đi được xa đâu", False), ("Mình chưa thể quay cả vòng", True), ("Mình không quay một vòng được đâu", True),
    ("Mình không thể chạy một vòng quanh phòng", False), ("Mình không thể đi vòng tròn", False), ("Mình không thể quay một vòng vì vướng đồ", False),
    ("Mình không đi được vì có đồ chắn", False), ("Bạn không thể đi vào đó đâu", False), ("Mình không biết", False)])
def test_what_a_sentence_denies(text, wrong):
    assert deeds.denies(text) is wrong


def test_a_deed_counts_only_when_its_tool_really_ran():
    now = [0.0]
    did = deeds.Deeds(lambda: now[0])
    said = "Mình quay rồi nha."
    assert did.false(said) == {"turn"}
    did.began("1", "turn_view")
    assert did.false(said) == {"turn"} and not did.false("Mình đang quay nè.")  # it still turns: only its result may say that it is over
    did.ended("1", "needs_confirmation")
    assert did.false(said) == {"turn"}
    did.began("2", "turn_view")
    did.ended("2", "completed")
    assert not did.false(said) and did.false("Mình đã đi tới đó rồi.") == {"walk"}
    now[0] = 5.0
    assert did.false(said, since=4.0, ordered="turn_view") == {"turn"}  # the person has just ordered another turn
    now[0] = deeds.KEPT_S + 1
    assert did.false(said) == {"turn"}


@pytest.mark.parametrize("words, answer, ran, said", [
    ("quay trái đi bạn ơi", "Mình quay trái rồi nha.", ["turn_view"], None),                  # clear words: done instead of claimed
    ("trời ơi là trời", "Mình vừa đi tới cái ghế rồi nè.", [], own_lines.NOT_DONE),              # nothing to do: the honest sentence
    ("mình có cách nào mà cho nó đi hay không", "Bạn ơi, mình không thể đi đâu vì mình là robot.", [], own_lines.CAN),
    ("chạy một vòng quanh phòng", "Mình chạy rồi nha.", [], own_lines.LAP)])
@pytest.mark.parametrize("before", [False, True])
def test_a_false_sentence_is_never_said(words, answer, ran, said, before, tmp_path):
    """`before`: shortly after a gesture, when the server is asked at once."""
    async def story(rig):
        obeys(rig.server)
        rig.turns.wire.local._at_once = lambda text: "sounds like an order"  # KB002 leaves it to the Realtime model
        rig.server.script["vẫy tay đi"], rig.server.script[words] = [{"call": "perform_gesture"}], [{"say": answer}]
        if before:
            await rig.say("vẫy tay đi")
            await rig.quiet(ACT)
            await rig.robot_done()
        done = len(rig.ran)
        await rig.say(words)
        await rig.quiet(ACT + 1)
        await rig.settle(0.1)
        assert answer not in rig.said and ("assistant", answer) not in rig.server.conversation
        assert rig.ran[done:] == ran
        if said:
            assert rig.said[-1] in said
    run(with_moves(tmp_path) if ran else rig_with(tmp_path), story)


@pytest.mark.parametrize("answer", ["Mình quay vòng tròn rồi nha.", "Mình không thể quay một vòng tròn đâu."])
def test_a_circle_that_is_only_claimed_or_denied_becomes_the_question_for_it(answer, tmp_path):
    """See deeds.py: the model said "Mình quay vòng tròn rồi nha" and nothing had moved."""
    async def story(rig):
        obeys(rig.server)
        rig.turns.wire.local._at_once = lambda text: "sounds like an order"
        rig.server.script["quay một vòng tròn"] = [{"say": answer}]
        await rig.say("quay một vòng tròn")
        await rig.quiet(ACT + 1)
        await rig.settle(0.1)
        assert answer not in rig.said and rig.server.told[-1][0] == "turn_circle"
        assert rig.turns.wire.consent._walk.tool == "turn_circle" and rig.ran == []
    run(with_moves(tmp_path), story)


def with_moves(tmp_path):
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    rig = None

    def tool(name):
        async def handler(params):
            rig.ran.append(name)
            await params.result_callback({"status": "completed"})
        return FunctionSchema(name=name, description=name, properties={}, required=[], handler=handler)
    rig = rig_with(tmp_path, tools=[tool(name) for name in ("turn_view", "turn_circle", "perform_gesture", "cancel_task", "approach_object")])
    return rig


def test_only_the_walk_itself_says_that_it_has_arrived(tmp_path):
    """16:37:37: "Được rồi" while it still walked, and the model said "Nó đã đến thùng giấy rồi nè, bạn ơi!"."""
    async def story(rig):
        rig.server.script[BOX] = [{"call": "approach_object"}]
        rig.server.script["được rồi"] = [{"say": "Nó đã đến thùng giấy rồi nè, bạn ơi!"}]
        rig.tool_wait = asyncio.Event()
        await rig.say(BOX)
        await rig.quiet(ACT + 1)
        await rig.say("được rồi")
        await rig.quiet(ACT)
        await rig.settle(0.1)
        assert rig.said and rig.said[-1] in own_lines.STILL and rig.ran == ["approach_object"]
        rig.tool_wait.set()
        await rig.until(lambda: rig.said[-1] == "xong việc")
    run(rig_with(tmp_path), story)


def test_the_same_answer_to_the_same_words_is_not_said_twice(tmp_path):
    async def story(rig):
        rig.turns.wire.local._at_once = lambda text: "sounds like an order"
        rig.server.script["làm cái kia đi"] = rig.server.script[""] = [{"say": "Bạn muốn mình làm gì?"}]
        for _ in range(2):
            await rig.say("làm cái kia đi")
            await rig.quiet(ACT + 8)
        await rig.settle(0.1)
        assert rig.said[0] == "Bạn muốn mình làm gì?" and rig.said[1] in own_lines.REPEATED
    run(rig_with(tmp_path), story)


def test_an_empty_transcript_repeats_nothing(tmp_path):
    """16:39:29: a sound without words got the last answer once more."""
    async def story(rig):
        rig.turns.wire.local._at_once = lambda text: "sounds like an order"
        rig.server.script["làm cái kia đi"] = rig.server.script[""] = [{"say": "Bạn muốn mình làm gì?"}]
        await rig.say("làm cái kia đi")
        await rig.quiet(ACT + 8)
        await rig.say("", 0.5)
        await rig.quiet(ACT + 1)
        assert rig.said == ["Bạn muốn mình làm gì?"]
    run(rig_with(tmp_path), story)


def test_a_hearing_check_gets_an_answer_and_no_gesture(tmp_path):
    """16:35:24: "Alo, nghe rõ không chú bốt?" right after a wave, and the model waved again."""
    async def story(rig):
        check = "alo nghe rõ không chú bốt"
        rig.server.script["vẫy tay đi"] = rig.server.script[check] = [{"call": "perform_gesture"}]
        await rig.say("vẫy tay đi")
        await rig.quiet(ACT)
        await rig.robot_done()
        before = len(rig.said)
        await rig.say(check)
        await rig.quiet(ACT + 1)
        await rig.settle(0.1)
        assert rig.ran == ["perform_gesture"] and len(rig.said) == before + 1 and rig.said[-1] != "xong việc"
    run(rig_with(tmp_path), story)


@pytest.mark.parametrize("works", [True, False])
def test_what_was_promised_begins_now(works, tmp_path):
    """16:35:39: "Không cần vậy nữa, quay luôn" while the wave went on and the turn to the left was promised."""
    async def story(rig):
        hurried = []

        async def hurry():
            hurried.append(1)
            return works
        rig.turns.wire.hurry = hurry
        words = "không cần vậy nữa, quay luôn"
        rig.server.script["vẫy tay đi"], rig.server.script[words] = [{"call": "perform_gesture"}], [{"say": "Quay sang bên nào ạ?"}]
        rig.tool_wait = asyncio.Event()
        await rig.say("vẫy tay đi")
        await rig.quiet(ACT)
        await rig.say(words)
        await rig.quiet(ACT)
        await rig.settle(0.1)
        assert hurried and (rig.said[-1] in own_lines.HURRY) is works
        rig.tool_wait.set()
        rig.unclean = True
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- what the words mean
@pytest.mark.parametrize("text, side", [
    ("Quay trái, quay trái, nhìn thẳng.", "front"), ("quay trái quay trái", "left"), ("Quay trái. Quay phải.", "right"), ("quay trái rồi quay phải", None),
    ("Quay một vòng tròn.", None), ("quay sang trái xem", "left"), ("quay lại nhìn thẳng", "front"), ("nếu quay trái, quay phải thì sao", None)])
def test_a_repeated_turn_is_one_order(text, side):
    assert movement.turn_side(text) == side


@pytest.mark.parametrize("text, what", [
    ("Quay một vòng tròn.", None), ("Một vòng tròn.", None), ("xoay 360 độ đi", None), ("Chạy một vòng quanh... Chạy một vòng đấy.", "lap"),
    ("đi vòng quanh phòng đi", "lap"), ("quay vòng tay", None), ("quay trái đi", None), ("bạn có thích đi một vòng hồ gươm không", None), ("đừng quay vòng tròn", None)])
def test_what_it_cannot_do(text, what):
    assert movement.cannot(text) == what and (what is None or movement.order(text) is None)


@pytest.mark.parametrize("text, tool, thing", [
    ("Ừ. Đi ra máy tính làm việc đi.", "approach_object", "máy tính"), ("Đi trên cái ghế đi. Đi trên cái ghế đi.", "approach_object", "cái ghế"),
    ("lại chỗ cái tủ đi", "approach_object", "cái tủ"), ("qua chỗ thùng rác đi bạn", "approach_object", "thùng rác"), ("đi tới nửa mét", "walk_straight", None),
    ("đi ra ngoài chơi đi", None, None), ("đi về nhà đi", None, None), ("đi học đi", None, None), ("không đi tới cái ghế", None, None),
    ("chạy ra phía trước đi", "walk_straight", None)])
def test_a_walk_with_a_thing_goes_to_the_thing(text, tool, thing):
    assert clear_order(text) == tool and destination(text) == thing


@pytest.mark.parametrize("text, thing", [
    ("Đi bằng tivi đi.", "ti vi"), ("Đi từ bình cứu hỏa đi.", "bình cứu hỏa"), ("Đi từ thùng rap đi.", "thùng rác"), ("đi tư thùng rạc đi", "thùng rác"),
    ("đi từ từ thôi", None), ("đi mua cái ghế đi", None), ("đi từ nhà tới trường", None), ("đi theo mình đi", None), ("đi chậm lại đi", None),
    ("không đi từ thùng rác", None), ("đi bằng xe máy à", None)])
def test_a_misheard_small_word(text, thing):
    assert perhaps_to(text) == thing


def test_names_are_compared_by_their_sound():
    assert hearing.thing_heard("thùng rạc") == "thùng rác" and hearing.thing_heard("bình cứu hoả") == "bình cứu hỏa"
    assert hearing.thing_heard("bạn") is None and hearing.thing_heard("con mèo") is None


@pytest.mark.parametrize("text, part", [
    ("Đi tới bình nước. Đi tới cái ba lô màu xanh kia đi.", "đi tới cái ba lô màu xanh kia đi"), ("tìm cái ghế, tìm cái bàn đi", "tìm cái bàn đi"),
    ("đi tới cái ghế đi", "đi tới cái ghế đi"), ("Đi tới cái ghế, rồi đi tới cái bàn", "Đi tới cái ghế, rồi đi tới cái bàn")])
def test_the_last_of_two_targets_counts(text, part):
    assert counted(text) == part


def test_two_orders_one_after_the_other():
    assert sequel("đi tới cái ghế rồi tới cái bàn") == ("đi tới cái ghế", "approach_object", "cái bàn")
    assert sequel("tìm cái ghế rồi đi tới cái bàn")[1:] == ("approach_object", "cái bàn") and clear_order("tìm cái ghế rồi đi tới cái bàn") == "find_and_point"
    assert sequel("đi tới cái ghế rồi dừng lại") is None and sequel("đi tới cái ghế đi") is None


# ---------------------------------------------------------------- the gate in front of the tools
class Gate:
    def __init__(self, results=None):
        from pipecat.adapters.schemas.function_schema import FunctionSchema
        self.consent, self.calls, self.wait, self.results = CameraConsent(wait_s=0.05, local_turns=True), [], None, results or {}

        def tool(name):
            async def handler(params):
                self.calls.append((name, dict(params.arguments)))
                if self.wait:
                    await self.wait.wait()
                await params.result_callback(self.results.get(name, {"status": "completed", "answer": "Xong rồi."}))
            return FunctionSchema(name=name, description=name, properties={}, required=[], handler=handler)
        self.tools = {t.name: t.handler for t in self.consent.gate([tool(n) for n in ("approach_object", "find_and_point", "turn_view", "walk_straight")])}
        self.count = 0

    def hear(self, text):
        self.count += 1
        self.consent.open_turn()
        self.consent.observe(text, str(self.count))

    async def call(self, name, **arguments):
        came = []

        async def back(value, **_):
            came.append(value)
        await self.tools[name](SimpleNamespace(arguments=arguments, result_callback=back, function_name=name, tool_call_id=str(self.count)))
        return came[-1]

    async def say(self, text, name, **arguments):
        self.hear(text)
        return await self.call(name, **arguments)


def test_the_gate_never_walks_straight_on_when_a_thing_is_named():
    async def story():
        for words, thing in (("Đi ra máy tính làm việc đi.", "máy tính"), ("Đi từ thùng rap đi.", "thùng rác")):
            gate = Gate()
            told = await gate.say(words, "walk_straight", direction="forward")
            assert not gate.calls and "answer" not in told and f'approach_object với query "{thing}"' in told["guidance"]
        gate = Gate()
        told = await gate.say("Chạy một vòng quanh", "walk_straight", direction="forward")
        assert told["answer"] in own_lines.LAP and not gate.calls and not gate.consent.asked_walk
    asyncio.run(story())


def test_a_misheard_walk_asks_once_and_a_noise_keeps_the_question():
    """17:14:22: after "Rewind." the thing was forgotten."""
    async def story():
        gate = Gate()
        first = await gate.say("Đi từ bình cứu hỏa đi.", "approach_object", query="bình cứu hỏa")
        assert first["answer"] == "Bạn muốn mình đi tới bình cứu hỏa đúng không?"
        again = await gate.say("Rewind.", "approach_object", query="")
        assert "bình cứu hỏa" in again["answer"] and again["answer"] != first["answer"] and not gate.calls
        assert gate.consent.follow_up("ừ") == ("approach_object", "bình cứu hỏa")
        await gate.say("ừ", "approach_object", query="bình cứu hỏa")
        assert gate.calls == [("approach_object", {"query": "bình cứu hỏa", "clear_order": True})]
        # a thing that was named in the last minute needs no question
        gate = Gate()
        gate.hear("cái thùng rác ở đâu vậy")
        await gate.say("Đi từ thùng rap đi.", "approach_object", query="thùng rap")
        assert gate.calls == [("approach_object", {"query": "thùng rác", "clear_order": True})]
    asyncio.run(story())


def test_which_side_is_not_asked_twice_in_the_same_words():
    async def story():
        gate, answers = Gate(), []
        for _ in range(3):
            answers.append((await gate.say("quay đi xem nào", "turn_view", side="left"))["answer"])
        assert answers == list(own_lines.WHICH_SIDE)
        gate = Gate()
        for tool in ("turn_view", "walk_straight"):  # the wrong tool for a circle: the question of the circle all the same
            told = await gate.say("Quay một vòng tròn.", tool, side="left", direction="forward")
            assert told["answer"] in movement._ASK_CIRCLE and gate.consent.asked_walk and not gate.calls
    asyncio.run(story())


@pytest.mark.parametrize("model", ["bình nước", "cái ba lô màu xanh"])
def test_the_model_may_take_the_wrong_one_of_two(model):
    async def story():
        gate = Gate()
        await gate.say("Đi tới bình nước. Đi tới cái ba lô màu xanh kia đi.", "approach_object", query=model)
        assert [arguments["query"] for _, arguments in gate.calls] == ["cái ba lô màu xanh"]
    asyncio.run(story())


@pytest.mark.parametrize("status, offered", [("estimated_goal", True), ("not_found_in_observed_views", True), ("cancelled", False)])
def test_the_second_order_is_not_forgotten(status, offered):
    async def story():
        gate = Gate({"approach_object": {"status": status, "answer": "Tới nơi rồi nè."}})
        told = await gate.say("đi tới cái ghế rồi tới cái bàn", "approach_object", query="cái ghế")
        assert (told["answer"] == "Tới nơi rồi nè. Còn cái bàn, giờ mình đi tới luôn nha?") is offered
        assert (gate.consent.follow_up("ừ") == ("approach_object", "cái bàn")) is offered
    asyncio.run(story())


@pytest.mark.parametrize("words, query", [("Quay lại mà nhìn", "ba lô sau lưng"), ("bên trái ấy", "ba lô bên trái"), ("quay trái đi", None), ("dừng lại", None)])
def test_where_to_look_while_it_still_looks(words, query):
    """17:37:05 of the first session: the same search goes on behind the robot."""
    async def story():
        gate = Gate()
        gate.hear("tìm ba lô đi")
        gate.wait = asyncio.Event()
        search = asyncio.create_task(gate.call("find_and_point", query="ba lô"))
        await asyncio.sleep(0.02)
        assert gate.consent.searching
        gate.hear(words)
        assert gate.consent.follow_up(words) == (("find_and_point", query) if query else None)
        gate.wait.set()
        if query:
            await gate.call("find_and_point", query="ba lô")
            assert gate.calls[-1] == ("find_and_point", {"query": query, "clear_order": True})
        await search
        assert not gate.consent.searching
    asyncio.run(story())


def test_quay_lai_ma_nhin_needs_no_model(tmp_path):
    async def story(rig):
        obeys(rig.server)
        rig.server.script["tìm ba lô đi"], rig.server.script["quay lại mà nhìn"] = [{"call": "find_and_point"}], [{"say": "Bạn muốn mình quay sang bên nào?"}]
        rig.tool_wait = asyncio.Event()
        await rig.say("tìm ba lô đi")
        await rig.quiet(ACT + 1)
        rig.consent._search = "find_and_point", "ba lô"  # the calls of this rig have no arguments
        rig.tool_wait, wait = None, rig.tool_wait
        await rig.say("quay lại mà nhìn")
        await rig.quiet(ACT + 1)
        wait.set()
        assert [name for name, told in rig.server.told if "ba lô sau lưng" in told] and "Bạn muốn mình quay sang bên nào?" not in rig.said
        rig.unclean = True
    run(rig_with(tmp_path), story)


# ---------------------------------------------------------------- the model inside KB002
def test_the_model_inside_kb002_knows_the_body_and_may_not_deny_it():
    seen = []

    def llm(messages, *, grammar=None, max_tokens=112):
        seen.append(messages)
        return "Mình không thể đi đâu vì mình là robot."
    talk = local_talk.LocalTalk(llm)
    assert talk._core._chat_messages("bạn làm được gì")[0]["content"].endswith(deeds.ABILITIES)

    async def go():
        over = asyncio.Event()
        over.set()
        talk._core.asked = None
        return await talk.answer("bạn thích đi dạo không", over)
    said, _ = asyncio.run(go())
    assert said is None or "không thể đi" not in said


def test_a_refused_circle_does_not_deny_the_circle():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "assistant/runtime"))
    from r1_assistant import circle_lines
    for line in (*circle_lines.NOT_BEGUN, *circle_lines.NO_ROOM):
        assert not deeds.claimed(line) and not deeds.denies(line)
    did = deeds.Deeds()
    for status, wrong in (("no_room", {"turn"}), ("cannot_see", {"turn"}), ("completed", set())):
        did.began("1", "turn_circle")
        did.ended("1", status)
        assert did.false("Mình quay vòng tròn rồi nha.") == wrong


def test_every_new_sentence_is_kept_on_disk_and_true():
    for lines in (own_lines.LAP, own_lines.NOT_DONE, own_lines.STILL, own_lines.REPEATED, own_lines.CAN, own_lines.HURRY, own_lines.WHICH_SIDE):
        assert len(set(lines)) == len(lines) >= 3 and set(lines) <= set(own_lines.OURS)
        assert not any(deeds.claimed(line) or deeds.denies(line) for line in lines)


# ---------------------------------------------------------------- gestures by rule (social_gesture.py) beside orders and the tool
@pytest.mark.parametrize("text", [
    "đi tới cái ghế rồi vẫy tay", "tìm cái ghế giúp mình rồi bắt tay với mình", "đi tới trái tim đỏ", "tìm hộp quà", "tìm con gấu dễ thương",
    "đi tới người đang vẫy tay", "đi lại chỗ bạn dễ thương kia", "đi từ thùng rap đi, bạn giỏi quá", "robot ơi vẫy tay rồi đi tới cái ghế",
    "robot giỏi quá, đi tới cái ghế đi", "quay trái rồi vẫy tay", "chào bạn, quay sang trái đi", "chào bạn, đi bằng tivi đi", "chào bạn, quay một vòng đi"])
def test_a_gesture_word_inside_an_order_is_no_gesture(text):
    assert local_talk.LocalTalk().quick_gesture(text) is None


STARTED = {"perform_gesture": {"ok": True, "status": "accepted"}}


@pytest.mark.parametrize("words", ["bắt tay với tôi", "xin chào robot", "chào bạn, hôm nay bạn khỏe không"])
@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("late", [0.0, 0.3, 0.9])
def test_the_rule_and_the_tool_start_one_gesture_only_once(words, before, late, tmp_path):
    """`before`: right after another gesture, when the server is asked at once and calls the tool as well. `late`: the words come after its call."""
    async def story(rig):
        rig.server.script["vẫy tay đi"] = rig.server.script[words] = [{"call": "perform_gesture"}]
        if before:
            await rig.say("vẫy tay đi")
            await rig.quiet(ACT)
            await rig.robot_done()
        done = len(rig.ran)
        emit, held = rig.server.emit, []

        def words_late(kind, **fields):
            if kind.endswith("input_audio_transcription.completed"):
                held.append((kind, fields))
            else:
                emit(kind, **fields)
        if late:
            rig.server.emit = words_late
        await rig.say(words)
        await rig.quiet(late)
        rig.server.emit = emit
        for kind, fields in held:
            emit(kind, **fields)
        assert bool(held) == bool(late)
        await rig.quiet(ACT + 1)
        await rig.settle(0.1)
        assert rig.ran[done:] == ["perform_gesture"], rig.ran
        rig.unclean = True
    run(rig_with(tmp_path, answers=STARTED), story)


@pytest.mark.parametrize("sound", ["", "cái đó đẹp ghê"])
def test_a_gesture_that_waits_for_the_silence_is_not_lost_by_a_sound(sound, tmp_path):
    async def story(rig):
        await rig.say("bắt tay với tôi")
        await rig.quiet(0.8)
        assert rig.ran == []
        rig.turns._turn.spoken = True
        rig.turns.wire.over_older_answer = lambda turn: False
        await rig.say(sound, 0.4)
        await rig.quiet(5.0)
        assert rig.ran == ["perform_gesture"]
        rig.unclean = True
    run(rig_with(tmp_path, answers=STARTED), story)


def test_a_gesture_by_rule_counts_as_done():
    did = deeds.Deeds()
    did.began("hb-gesture-1", "perform_gesture")
    did.ended("hb-gesture-1", "refused")
    assert did.false("Mình vẫy tay chào rồi nè.") == {"gesture"}
    did.began("hb-gesture-2", "perform_gesture")
    did.ended("hb-gesture-2", "accepted")
    assert not did.false("Mình vẫy tay chào rồi nè.")
