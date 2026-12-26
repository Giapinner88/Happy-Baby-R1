"""Orders to turn and to walk straight on: which words count, and that no walk starts without a yes to its own question."""
import asyncio
import json
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "voice/tests"), str(ROOT / "test/ai_lab/tests")]

from hb_voice import movement, sayings  # noqa: E402
from hb_voice.camera_consent import CameraConsent, clear_order, is_withdrawal, lowers_arm  # noqa: E402
from hb_voice.kb002 import router  # noqa: E402
from hb_voice.turn_wire import Turn, TurnWire, order_event  # noqa: E402
from test_hb_speech_night import Server  # noqa: E402

TURNS = {
    "left": ("quay trái", "Quay sang trái đi.", "xoay sang bên trái giúp mình", "bạn ngoảnh sang trái nhé", "nhìn sang trái đi", "ngó qua bên trái xem nào",
             "quay người sang trái một chút", "robot ơi quay trái được không?", "bạn có thể quay sang trái không", "quai chái đi", "quay sang phía tay trái của bạn",
             "mình muốn bạn quay trái"),
    "right": ("quay phải", "xoay sang phải đi", "nhìn sang phải", "rẽ phải đi bạn", "quay đầu sang bên phải", "quây phãi đi", "ừ quay phải đi"),
    "front": ("quay lại đi", "nhìn thẳng", "quay lại phía trước đi", "nhìn thẳng về phía trước", "quay về giữa đi", "quay đầu lại nhé", "xoay lại nào")}
WALKS = {
    "đi lùi": ("backward", None), "lùi lại": ("backward", None), "lùi một chút": ("backward", None), "Lùi lại một bước đi.": ("backward", .3),
    "bạn lùi ra sau nửa mét nhé": ("backward", .5), "lùi 30 phân": ("backward", .3), "lùi hai mét đi": ("backward", 2), "lui lại đi": ("backward", None),
    "lùi 0,4 mét": ("backward", .4), "đi thẳng": ("forward", None), "đi tới đi": ("forward", None), "tiến lên": ("forward", None), "tiến lên nào": ("forward", None),
    "đi tiến": ("forward", None), "đi về phía trước một mét": ("forward", 1), "tiến lên năm mươi phân": ("forward", .5), "đi một bước": ("forward", .3),
    "robot ơi đi thẳng được không": ("forward", None), "đi tới hai bước": ("forward", .6), "tiến một mét rưỡi": ("forward", 1.5)}
CIRCLES = {
    "left": ("quay một vòng", "Quay một vòng đi bạn.", "xoay một vòng tròn", "bạn quay 1 vòng tại chỗ nhé", "xoay 360 độ đi", "quay một vòng bên trái",
             "bạn có thể quay một vòng không", "quay tròn một vòng cho mình xem", "xoay người một vòng nào", "vòng tròn đi"),
    "right": ("quay một vòng bên phải", "xoay một vòng sang phải đi", "quay phải một vòng", "quay sang bên phải một vòng nhé")}
NO_CIRCLE = ("chạy một vòng quanh phòng", "đi một vòng đi", "đi vòng quanh cái bàn", "quay trái", "quay phải", "đừng quay một vòng", "hôm qua mình quay một vòng",
             "quay phim một vòng", "quay một vòng quanh cái bàn", "mình quay một vòng rồi", "quay một vòng tìm cái ghế", "vòng tay của mẹ", "quay một vòng là gì")
NOTHING = (
    "mình đi lùi thì ngã", "quay phim", "quay phim bên trái", "quay lại chuyện lúc nãy", "nó ở bên phải cái bàn", "lùi lịch lại", "lùi lịch họp một tuần",
    "đừng quay trái", "không lùi nữa", "hôm qua mình quay trái", "nếu quay trái thì sao", "bên trái có gì", "nhìn sang trái có gì không", "nhìn lại đi",
    "quả trái cây này ngon", "bé trai nhìn mình", "mẹ quay sang phải", "xe đi lùi", "đi lùi là gì", "sao phải lùi", "đi tới cái ghế", "đi đi", "đi lên lầu",
    "tiến bộ lên", "đi thẳng vào vấn đề", "kể chuyện đi lùi", "quay sang phải cái bàn", "nhìn bên phải mình", "chào bạn", "dừng lại", "bên phải bạn đấy", "")


class WordsTest(unittest.TestCase):
    def test_turns(self):
        for side, texts in TURNS.items():
            for text in texts:
                with self.subTest(text):
                    self.assertEqual(movement.order(text), ("turn_view", {"side": side}))
                    self.assertEqual(clear_order(text), "turn_view")

    def test_walks(self):
        for text, walk in WALKS.items():
            with self.subTest(text):
                direction, metres = movement.walk_order(text)
                self.assertEqual((direction, metres and round(metres, 2)), walk)
                self.assertEqual(clear_order(text), "walk_straight")

    def test_circles(self):
        for side, texts in CIRCLES.items():
            for text in texts:
                with self.subTest(text):
                    self.assertEqual(movement.order(text), ("turn_circle", {"direction": side}))
                    self.assertEqual(clear_order(text), "turn_circle")
        for text in NO_CIRCLE:
            with self.subTest(text):
                self.assertIsNone(movement.circle_order(text))
                self.assertNotEqual(clear_order(text), "turn_circle")

    def test_a_circle_is_no_gesture_by_rule(self):
        from hb_voice import social_gesture
        for text in (*CIRCLES["left"], *CIRCLES["right"], "ừ", "trống rồi", "xung quanh trống rồi bạn"):
            self.assertIsNone(social_gesture.read(text), text)

    def test_answers_to_is_it_free_all_round(self):
        circle = movement.Circle("left", 0., 1, 0.)
        for text in ("ừ", "trống rồi", "ok quay đi", "xung quanh trống rồi", "rồi, quay một vòng đi", "không có ai đâu", "được"):
            self.assertTrue(circle.agreed(text), text)
        for text in ("chưa", "khoan", "đợi chút", "không", "quay phải", "có cái ghế", "sao phải quay", ""):
            self.assertFalse(circle.agreed(text), text)
        for question in movement._ASK_CIRCLE:
            self.assertTrue(circle.is_asked_in(question))
            self.assertIn("trống", question)

    def test_what_is_no_movement(self):
        for text in NOTHING:
            with self.subTest(text):
                self.assertIsNone(movement.order(text))
                self.assertNotIn(clear_order(text), movement.MOVE_TOOLS)
        self.assertEqual(clear_order("đi tới cái ghế"), "approach_object")
        self.assertEqual(clear_order("tìm cái ghế bên phải"), "find_and_point")

    def test_limits(self):
        for direction, metres, kept in (("backward", 2, .5), ("backward", None, .5), ("forward", 3, 1.), ("forward", .05, .2), ("forward", "x", .5),
                                        ("forward", float("nan"), .5), ("backward", -1, .5), ("backward", .3, .3)):
            self.assertEqual(movement.clamped(direction, metres), kept)

    def test_answers_to_is_it_free(self):
        for direction in ("forward", "backward"):
            walk = movement.Walk(direction, .5, 1, 0.)
            for text in ("không có gì đâu đi đi", "không vướng gì", "không có ai cả", "Không còn ai đâu, đi thôi.", "an toàn rồi", "sẵn sàng", "đi thôi"):
                self.assertTrue(walk.agreed(text), text)
            for text in ("không", "không có chỗ", "có người", "có gì đó", "không, có ai đó", "không có ai đó", "không. Có người", "không có gì ở đó nhưng có ghế", "thôi", "không có gì hết nhưng khoan", "có cái ghế",
                         "không được đâu", "không thấy gì", "đừng đi", "ừ thôi"):
                self.assertFalse(walk.agreed(text), text)

    # Without commas too: that is how the words are written down that the robot reads itself.
    STOPS = ("dừng", "dừng lại", "Dừng lại!", "dừng dừng", "dừng ngay", "dừng lại ngay lập tức", "dừng lại đi bạn ơi", "dừng tay", "đứng im", "đứng yên",
      "đứng yên đó", "đứng lại", "đứng lại đi", "đứng lại ngay", "stop", "stop robot", "Robot ơi dừng lại đi", "thôi dừng lại", "thôi dừng đi",
      "à thôi dừng lại", "khoan dừng lại", "không không dừng lại", "dừng lại giúp mình với", "bạn dừng lại được không", "bạn có thể dừng lại không",
      "dừng lại nghe không", "mình bảo dừng lại", "mình đã bảo dừng lại mà", "mẹ ơi bảo robot dừng lại đi", "mình muốn bạn dừng lại",
      "bạn phải dừng lại ngay", "cho mình dừng lại", "dừng lại có người kìa", "dừng lại có em bé", "dừng lại kẻo ngã", "dừng lại nguy hiểm quá",
      "dừng lại không ngã bây giờ", "dừng lại đừng đi nữa", "dừng lại, đừng đi nữa", "dừng lại gần tường quá rồi", "dừng ở đó", "dừng lại ở đây",
      "dừng ngay chỗ đó", "đứng yên tại chỗ", "dừng lại ngay tại đó", "dừng lại trước đã", "dừng bước", "dừng tìm đi", "dừng đi tới đó",
      "ngừng quay", "dừng lại rồi nói chuyện", "tới rồi dừng lại đi", "đủ rồi dừng lại", "đi xa quá rồi dừng lại",
      "đi tới cái bàn à mà thôi dừng lại đi", "có mấy người? dừng lại", "Dừng lại. Có mấy người?", "được rồi dừng", "trời ơi dừng lại",
      "đừng đi nữa", "đừng đi nữa mình sợ lắm", "đừng lùi nữa", "không tiến lên nữa", "không đi nữa", "không tìm nữa", "thôi không tìm nữa",
      "không tìm nữa đâu", "đừng tìm cái ghế nữa", "không cần tìm nữa", "đừng đi tới cái bàn nữa", "đừng đi tới cái bàn", "đừng đi",
      "đừng lại gần mình", "đừng tới đây", "đừng quay nữa", "đừng vẫy tay nữa", "đừng chỉ nữa", "khỏi tìm nữa", "không đi",
      "mẹ ơi đừng cho nó lại nữa đừng đi nữa", "khỏi đi", "thôi", "thôi thôi", "thôi đi", "à thôi", "à thôi đừng", "thôi đừng", "thôi khỏi",
      "thôi không cần nữa", "thôi được rồi", "đủ rồi", "khoan", "khoan đã", "khoan khoan", "khoan, có người", "khoan có người kìa", "đừng",
      "đừng đừng", "hủy đi", "hủy lệnh đi", "thôi bỏ đi", "à mà thôi", "thôi đừng đi nữa", "khoan đi đã", "khoan để mình dọn cái này đã",
      "khoan hãy đi", "robot ơi dừng", "dừng giùm cái", "thôi dừng ở đó đi", "dừng lại dùm con", "ê ê dừng lại", "dừng lại mau lên", "ngưng lại",
      "ngừng lại đi", "đừng có đi nữa", "đừng có lại gần nữa", "dừng lại đi mà", "đứng lại coi", "quay trái quay trái thôi dừng",
      "khoan vẫy tay đã em ơi", "cứ đứng yên đó", "dừng lại một chút rồi mình kể cho nghe", "gần tới cái bàn rồi dừng lại", "có người rồi dừng lại",
      "vướng cái ghế rồi dừng lại", "sắp ngã rồi dừng lại", "dừng hè", "thôi hè", "dừng nhiệm vụ đi", "khoan chỉ đã",
      "đừng đi tiếp nữa", "khoan, đừng đi vội", "đợi đã", "chờ đã", "từ từ đã", "đừng đi, nguy hiểm lắm",
      "đừng đi tới đó, thôi", "dừng lại, vẫy tay thôi", "hủy tác vụ đi", "hủy việc này đi", "hủy cái này đi")
    GOES_ON = ("đừng dừng", "đừng dừng lại", "đừng dừng lại, cứ đi tiếp đi", "không cần dừng", "không cần phải dừng lại", "chưa dừng lại đâu",
      "khoan hãy dừng", "mình không bảo dừng", "đi tiếp đi", "cứ đi đi", "đi thôi", "thôi đi đi", "thôi đi tiếp đi", "chậm thôi", "đi chậm thôi",
      "nhẹ thôi", "một chút thôi", "vậy thôi", "đi từ từ thôi", "dừng lại chưa", "bạn dừng lại chưa", "bạn đã dừng lại chưa?", "dừng lại xong chưa",
      "khi nào thì bạn dừng", "bao giờ bạn dừng lại", "sao bạn dừng lại", "tại sao robot lại dừng", "dừng lại à", "bạn có dừng lại không",
      "dừng lại là gì", "làm sao để dừng lại", "nói gì thì bạn dừng lại", "bạn dừng lại khi nào", "nút dừng ở đâu",
      "hôm qua xe dừng lại giữa đường", "xe dừng lại rồi", "con mèo dừng lại rồi nhìn", "nó dừng lại", "chú gấu đứng im", "người ta dừng lại xem",
      "mình đang dừng xe", "trời ngừng mưa rồi", "cô giáo bảo đứng yên", "kể chuyện con thỏ dừng lại ngủ", "nếu có người thì dừng lại",
      "dừng lại khi có người", "bạn dừng lại rồi", "mình đã dừng lại", "đồng hồ dừng rồi", "đèn đỏ thì xe phải dừng", "dừng ở cái bàn",
      "dừng lại ở cái ghế", "dừng trước cái tủ", "dừng lại trước mặt mình", "đứng yên ở chỗ cái bàn", "đi tới cái ghế rồi dừng lại",
      "đi tới cái bàn thì dừng", "dừng cách cái ghế một mét", "đi tới cái ghế dừng lại cạnh nó rồi chỉ", "dừng xe", "dừng phim", "dừng nhạc",
      "dừng kể chuyện", "ngừng nói đi", "đừng nói nữa", "đừng kể nữa", "đừng hát nữa", "thôi kể chuyện khác đi", "thôi, kể chuyện khác cho mình đi",
      "thôi mình về đây tạm biệt", "thôi, tạm biệt nhé", "thôi thì", "khoan nha mình nghĩ đã", "bạn có thể dừng xe không",
      "dừng lại một chút rồi đi tiếp thì sao", "thôi được để mình kể", "mình thích đứng yên", "em bé biết đứng yên chưa", "1+2 rồi dừng",
      "2 nhân 9 rồi dừng lại", "mình đứng hơi gần vật nên dừng ở đây", "đừng đi nếu trời mưa", "kể chuyện chú bé dừng lại bên đường",
      "trò chơi đứng yên là gì", "hôm nay mình không đi học", "mình không đi học nữa", "không sao đâu đi tiếp đi", "không biết đi đâu",
      "mình không muốn đi chơi", "không đi học muộn được", "không có gì đâu đi đi", "đừng đi theo người lạ", "đừng khóc nữa", "đừng lo đi đi",
      "không phải bên đó quay trái đi", "mình không tìm được cái ví", "trong phòng không có ai đi tới đi", "không quay phim", "quay trái",
      "lùi lại", "tìm cái ghế", "chào bạn", "máy khoan tường", "khoan tường", "hạ tay xuống", "thu tay lại", "kể chuyện đi", "ừ", "không",
      "được rồi", "đi tới cái ghế", "bạn thích đứng hay ngồi", "bạn hay dừng lại quá",
      "bạn đứng yên được bao lâu", "ai bảo bạn dừng lại", "bài hát dừng lại giữa chừng", "không thôi mình đi", "Đừng vẫy, chào bằng lời thôi",
      "đừng đi tới cái bàn, tới cái ghế thôi", "bạn dừng lại hay đi tiếp",
      "bạn có dừng được không", "dừng chân ở đâu", "bỏ đi đâu rồi", "khoan có chuyện này muốn hỏi", "khoan để mình hỏi cái này")

    def test_words_that_end_what_the_body_does(self):
        for text in self.STOPS:
            self.assertTrue(movement.stops(text), text)
            self.assertTrue(is_withdrawal(text) and router.stops(text), text)
        for text in self.GOES_ON:
            self.assertFalse(movement.stops(text), text)

    def test_the_talk_the_arm_and_the_body(self):
        for text in ("ngưng nói đi", "được rồi ngưng nói đi", "đừng kể nữa", "im lặng nào"):
            self.assertTrue(movement.stops_talk(text) and router.stops(text) and not movement.stops(text), text)
        for text in ("thu tay lại", "hạ tay xuống"):
            self.assertTrue(lowers_arm(text) and not movement.stops(text) and not movement.stops_talk(text), text)

    def test_words_for_going_to_the_thing_that_was_just_found(self):
        for text in ("đi tới đi", "tới đó đi", "Lại đó đi.", "ra đó đi", "bạn đi tới đó nha", "tới đi", "đến đó đi", "đi lại đó", "qua đó đi bạn"):
            self.assertTrue(movement.to_it(text), text)
        for text in ("đi tới nửa mét", "đi tới một chút", "đi tới hai bước", "đi thẳng", "tiến lên", "đi tới nữa đi", "lại đây đi", "tới đây", "lại mình đi",
                     "đi tới mình đi", "tới rồi", "tới đó rồi", "đừng tới đó", "đi tới đâu rồi", "đi tới cái ghế", "lùi lại", "đi đi", "lại đi", "đi ra", ""):
            self.assertFalse(movement.to_it(text), text)

    def test_a_question_about_the_way_is_no_order(self):
        for text in ("đi tới đâu rồi", "bạn đi đến đâu rồi"):
            self.assertIsNone(clear_order(text), text)
        self.assertEqual(clear_order("đi tới cái ghế"), "approach_object")

    def test_every_question_names_direction_and_distance_and_a_yes_means_go(self):
        for direction, questions in movement._ASK.items():
            for metres in (.2, .3, .5):
                for question in questions:
                    walk = movement.Walk(direction, metres, 1, 0., question.format(far=movement.far(metres)))
                    self.assertTrue(walk.is_asked_in(walk.question), walk.question)
                    self.assertNotIn("không có", walk.question)
                    other = movement.Walk("forward" if direction == "backward" else "backward", metres, 1, 0.)
                    self.assertFalse(walk.is_asked_in(other.question))
                    self.assertFalse(walk.is_asked_in(walk.question.replace(movement.far(metres), "40 phân")))


class GateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ran, self.consent = [], CameraConsent(wait_s=.05, local_turns=True)
        self.item = 0

    async def call(self, tool, **arguments):
        results = []

        async def handler(params):
            self.ran.append((tool, params.arguments))
            await params.result_callback({"status": "completed"})

        async def back(value, **_):
            results.append(value)
        gate = self.consent._gated_move if tool in movement.MOVE_TOOLS else self.consent._gated
        run = gate(handler, tool=tool) if self.refusal is None else self.through_the_gate(handler, tool)
        await run(types.SimpleNamespace(arguments=arguments, result_callback=back))
        return results[-1]

    refusal = None

    def refuse(self, refusal):
        self.refusal = refusal

    def through_the_gate(self, handler, wanted):
        """As the assistant hands its tools over: the reason why no circle is possible hangs on the handler of turn_circle."""
        from pipecat.adapters.schemas.function_schema import FunctionSchema

        async def circle(params):
            await handler(params)
        circle.refusal = self.refusal
        tools = [FunctionSchema(name=name, description="", properties={}, required=[], handler=circle if name == "turn_circle" else handler)
                 for name in ("turn_view", "turn_circle", "walk_straight")]
        return next(tool.handler for tool in self.consent.gate(tools) if tool.name == wanted)

    def person(self, text):
        self.item += 1
        self.consent.open_turn()
        self.consent.observe(text, f"i{self.item}")

    async def ask(self, text="lùi lại đi", heard=True, **arguments):
        self.person(text)
        answer = await self.call("walk_straight", **(arguments or {"direction": "backward"}))
        self.assertEqual(answer["status"], "needs_confirmation")
        question = answer["answer"]  # nothing but what is said
        if heard:
            self.consent.note_assistant(question)
        return question

    async def test_a_turn_starts_at_once_and_the_words_decide_the_side(self):
        self.person("quay sang phải đi")
        await self.call("turn_view", side="left")
        self.assertEqual(self.ran, [("turn_view", {"side": "right"})])

    async def test_no_turn_without_an_order(self):
        for text in ("đừng quay trái", "quay phim", "quay lại chuyện lúc nãy", "nó ở bên phải cái bàn", "hôm nay vui quá"):
            self.person(text)
            self.assertFalse((await self.call("turn_view", side="left"))["ok"], text)
        self.assertEqual(self.ran, [])

    async def test_the_side_of_a_lost_thing_goes_on_with_the_search(self):
        for text in ("bên phải bạn đấy", "quay phải đi"):
            await self.asyncSetUp()
            self.consent.note_lost("find_and_point", "cái ghế", ordered=True)
            self.person(text)
            self.assertEqual(self.consent.expected(text), ("find_and_point", {"query": "cái ghế bên phải"}))
            self.assertIn("find_and_point", (await self.call("turn_view", side="right"))["guidance"])
            await self.call("find_and_point", query="cái ghế")
            self.assertEqual([(tool, a["query"]) for tool, a in self.ran], [("find_and_point", "cái ghế bên phải")])

    async def test_a_walk_needs_a_yes_and_keeps_what_was_asked(self):
        for yes in ("ừ", "được", "Đi đi.", "lùi đi", "trống rồi", "ok", "ừ lùi đi bạn", "phía sau trống rồi", "vâng ạ"):
            await self.asyncSetUp()
            question = await self.ask("lùi lại một bước", direction="forward", distance_m=3)
            self.assertIn("30 phân", question)
            self.assertIn("lùi", question.lower())
            self.assertEqual(self.ran, [])
            self.person(yes)
            self.assertEqual(self.consent.expected(yes), ("walk_straight", {"direction": "backward", "distance_m": .3}), yes)
            await self.call("walk_straight", direction="forward", distance_m=9)
            self.assertEqual(self.ran, [("walk_straight", {"direction": "backward", "distance_m": .3})], yes)

    async def ask_circle(self, text="quay một vòng đi", **arguments):
        self.person(text)
        answer = await self.call("turn_circle", **arguments)
        self.assertEqual(answer["status"], "needs_confirmation")
        self.consent.note_assistant(answer["answer"])
        return answer["answer"]

    async def test_a_circle_needs_a_yes_and_keeps_the_side(self):
        for text, side in (("quay một vòng đi", "left"), ("xoay một vòng bên phải", "right"), ("làm một cú xoay tròn đi", "left")):
            for yes in ("ừ", "trống rồi", "quay đi", "xung quanh trống rồi bạn"):
                await self.asyncSetUp()
                self.assertIn(await self.ask_circle(text), movement._ASK_CIRCLE)
                self.assertEqual(self.ran, [])
                self.person(yes)
                self.assertEqual(self.consent.expected(yes), ("turn_circle", {"direction": side}), (text, yes))
                await self.call("turn_circle", direction="left")
                self.assertEqual(self.ran, [("turn_circle", {"direction": side})])
                self.person("ừ")
                await self.call("turn_circle")
                self.assertEqual(len(self.ran), 1)  # one yes is one circle

    async def test_a_circle_that_is_impossible_is_refused_before_the_question(self):
        """The robot knows that it cannot turn: it says so at once and does not ask whether the space is free."""
        cannot = {"status": "cannot_see", "answer": "Quay trọn một vòng thì mình chưa làm được."}
        asked = []

        async def refusal():
            asked.append(1)
            return cannot
        for tool in ("turn_circle", "walk_straight"):
            await self.asyncSetUp()
            self.refuse(refusal)
            self.person("quay một vòng đi")
            answer = await self.call(tool, direction="forward")
            self.assertEqual((answer["status"], answer["answer"], answer["ok"]), ("cannot_see", cannot["answer"], False))
            self.consent.note_assistant(answer["answer"])
            self.person("ừ")
            self.assertIsNone(self.consent.expected("ừ"))
            await self.call("turn_circle")
            self.assertEqual(self.ran, [])
        count = len(asked)
        await self.asyncSetUp()
        self.refuse(refusal)
        await self.ask("lùi lại một bước")
        self.assertEqual(len(asked), count)     # a walk is no circle
        cannot = None
        self.assertIn(await self.ask_circle(), movement._ASK_CIRCLE)

    async def test_no_circle_without_its_yes(self):
        for no in ("chưa", "khoan", "không", "có cái ghế kìa", "quay phải", "để mình xem"):
            await self.asyncSetUp()
            await self.ask_circle()
            self.person(no)
            self.assertIsNone(self.consent.expected(no), no)
            await self.call("turn_circle")
            self.assertEqual(self.ran, [], no)

    async def test_a_yes_is_only_for_the_movement_that_was_asked_about(self):
        await self.ask_circle()
        self.person("ừ")
        self.assertFalse((await self.call("walk_straight", direction="forward"))["ok"])
        self.assertEqual(self.ran, [])
        await self.asyncSetUp()
        await self.ask()
        self.person("ừ")
        self.assertFalse((await self.call("turn_circle"))["ok"])
        self.assertEqual(self.ran, [])

    async def test_a_lap_or_a_look_to_a_side_is_no_circle(self):
        for text in ("chạy một vòng quanh phòng", "quay trái", "đừng quay một vòng"):
            await self.asyncSetUp()
            self.person(text)
            answer = await self.call("turn_circle")
            self.assertNotIn(answer.get("answer"), movement._ASK_CIRCLE)
            self.assertEqual(self.ran, [], text)
        self.person("quay trái đi")
        await self.call("turn_view", side="left")
        self.assertEqual(self.ran, [("turn_view", {"side": "left"})])  # at once, as before

    async def test_no_yes_no_walk(self):
        for no in ("chưa", "không", "thôi", "khoan đã", "ừ mà khoan", "để mình xem", "hả", "lùi một mét đi", "đi tới đi", "tiến lên", "hôm nay vui quá", "à",
                   "được chưa", "phía trước trống rồi"):
            await self.asyncSetUp()
            await self.ask()
            self.person(no)
            self.assertIsNone(self.consent.expected(no), no)
            self.assertFalse((await self.call("walk_straight", direction="backward"))["ok"], no)
            self.assertEqual(self.ran, [], no)

    async def test_another_walk_is_asked_about_again(self):
        await self.ask()
        question = await self.ask("tiến lên một mét", direction="backward")
        self.assertIn("một mét", question)
        self.person("ừ")
        await self.call("walk_straight")
        self.assertEqual(self.ran, [("walk_straight", {"direction": "forward", "distance_m": 1.})])

    async def test_a_yes_too_late(self):
        await self.ask()
        with patch.object(movement.time if hasattr(movement, "time") else time, "monotonic", lambda now=time.monotonic(): now + 30):
            self.assertIsNone(self.consent.expected("ừ"))
            self.person("ừ")
            await self.call("walk_straight", direction="backward")
        self.assertEqual(self.ran, [])

    async def test_a_question_that_nobody_heard(self):
        question = await self.ask(heard=False)
        self.person("ừ")
        await self.call("walk_straight", direction="backward")
        self.assertEqual(self.ran, [])
        for heard, walks in (("Mình", 0), (question.split(",")[0], 1)):
            await self.asyncSetUp()
            question = await self.ask(heard=False)
            self.consent.cut_off(heard if not walks else question.split(",")[0] + ", " + " ".join(question.split(", ")[1].split()[:-1]), question)
            self.consent.note_assistant(question)
            self.person("ừ")
            await self.call("walk_straight", direction="backward")
            self.assertEqual(len(self.ran), walks, heard)

    async def test_one_yes_is_one_walk(self):
        await self.ask()
        for _ in range(2):
            self.person("ừ")
            await self.call("walk_straight", direction="backward")
            await self.call("walk_straight", direction="backward")
        self.assertEqual(len(self.ran), 1)

    async def test_only_the_next_thing_that_is_said(self):
        await self.ask()
        self.person("hôm nay trời đẹp")
        self.person("ừ")
        await self.call("walk_straight", direction="backward")
        self.assertEqual(self.ran, [])

    async def test_a_yes_to_another_question_and_a_word_that_may_be_missing(self):
        await self.ask()
        self.consent.note_assistant("Bạn muốn mình nhìn thử không?")
        self.person("ừ")
        await self.call("walk_straight", direction="backward")
        self.assertEqual(self.ran, [])
        await self.asyncSetUp()
        await self.ask()
        self.person("ừ")
        self.consent.in_doubt = True
        await self.call("walk_straight", direction="backward")
        self.assertEqual(self.ran, [])

    async def test_a_yes_to_the_walk_starts_no_search(self):
        self.person("cái ghế")
        await self.call("find_and_point", query="cái bình")  # "Bạn muốn mình tìm và chỉ vào cái bình đúng không?"
        await self.ask()
        self.person("ừ")
        self.assertEqual(self.consent.expected("ừ")[0], "walk_straight")


class FoundTest(unittest.IsolatedAsyncioTestCase):
    """2026-12-24: found and pointed at the monitor, "đi tới đi", and the robot offered half a metre."""

    async def asyncSetUp(self):
        self.ran, self.consent = [], CameraConsent(wait_s=.05, local_turns=True)
        self.item = 0

    async def say(self, text, tool, status="found", **arguments):
        out = []

        async def handler(params):
            self.ran.append((tool, params.arguments.get("query") or params.arguments))
            await params.result_callback({"status": status, "answer": "."})

        async def result(value, **_):
            out.append(value)
        self.consent.open_turn()
        self.expected = self.consent.expected(text)
        self.item += 1
        self.consent.observe(text, f"found{self.item}")
        gate = self.consent._gated_move if tool in movement.MOVE_TOOLS else self.consent._gated
        await gate(handler, tool=tool)(types.SimpleNamespace(arguments=arguments, result_callback=result))
        return out[0]

    async def test_it_walks_to_the_thing(self):
        await self.say("tìm màn hình đi", "find_and_point", query="màn hình bên phải")
        reply = await self.say("đi tới đi", "walk_straight", direction="forward")
        self.assertEqual(self.expected, ("approach_object", {"query": "màn hình"}))
        self.assertIn("approach_object", reply["guidance"])
        self.assertNotIn("nửa mét", reply["guidance"])
        await self.say("tới đó đi", "approach_object", "estimated_goal", query="chỗ đó")
        self.assertEqual(self.ran[-1], ("approach_object", "màn hình"))
        await self.say("đi tới đi", "walk_straight", direction="forward")  # it is there already
        self.assertIsNone(self.expected)

    async def test_everything_else_stays_the_straight_walk_with_its_question(self):
        for before, text in (("found", "đi tới nửa mét"), ("found", "đi thẳng"), ("found", "tiến lên"), ("not_found_in_observed_views", "đi tới đi"),
                             (None, "đi tới đi"), ("old", "đi tới đi")):
            with self.subTest(before=before, text=text):
                await self.asyncSetUp()
                if before:
                    await self.say("tìm màn hình đi", "find_and_point", "found" if before == "old" else before, query="màn hình")
                if before == "old":
                    self.consent._found = "màn hình", self.consent._found[1] - 61
                reply = await self.say(text, "walk_straight", direction="forward")
                self.assertIsNone(self.expected)
                self.assertIn("trống", reply["answer"])


class WireTest(unittest.IsolatedAsyncioTestCase):
    def test_the_tool_and_its_arguments_are_forced(self):
        event = order_event("walk_straight", "ừ", None, {"direction": "backward", "distance_m": .3})
        self.assertEqual(event.response.tool_choice["name"], "walk_straight")
        self.assertIn('"distance_m": 0.3', event.response.instructions)
        self.assertIn('"side": "left"', order_event("turn_view", "quay trái đi").response.instructions)

    async def test_after_an_answer_it_says_that_it_stops(self):
        said = []
        with patch.object(TurnWire, "_local_say", lambda wire, turn, text, own=False: asyncio.sleep(0, said.append(text))):
            await self.heard("dừng lại", answered="Mình đang lùi đây.", _moving=1)
        self.assertEqual(len(said), 1)
        self.assertIn(said[0], sayings.STOPPING)

    async def heard(self, text, answered="", **consent):
        server = Server()
        wire = TurnWire(server)
        wire.on, wire.local = True, None
        wire.consent = CameraConsent(local_turns=True)
        for name, value in consent.items():
            setattr(wire.consent, name, value)
        turn = wire.current = Turn(confirmed=True, final=True)
        from hb_voice.turn_wire import _Ask, _Commit
        if answered:
            wire._asks = [_Ask(turn, "a", done=True, whole=True, text=answered, voiced=True)]
        wire._commits = [_Commit(turn, "c", item_id="i")]
        await wire._receive(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "i", "transcript": text}))
        await asyncio.sleep(.02)
        return server.stops

    async def test_a_stop_while_it_moves_does_not_wait_for_the_model(self):
        for text in ("dừng", "Dừng lại!", "đứng lại đi", "thôi thôi", "khoan"):
            self.assertEqual(await self.heard(text, _moving=1), 1, text)
        self.assertEqual(await self.heard("quay trái đi", _moving=1), 0)
        self.assertEqual(await self.heard("dừng", _moved_at=time.monotonic()), 1)
        self.assertEqual(await self.heard("thôi kể chuyện khác cho mình đi", _moved_at=time.monotonic()), 0)
        self.assertEqual(await self.heard("dừng"), 0)  # as before: the model calls the stop tool


class ChainTest(unittest.TestCase):
    """The whole hands-free chain with a fake server whose calls carry no arguments."""

    def test_question_yes_and_a_second_yes(self):
        from pipecat.adapters.schemas.function_schema import FunctionSchema
        from test_turn_taking import ACT, rig_for, run
        walked = []

        async def walk(params):
            walked.append(params.arguments)
            await params.result_callback({"status": "completed"})

        class Local:
            wiped, named, call = False, None, None
            order = staticmethod(clear_order)
            gesture = staticmethod(lambda _: None)
            ready = undo = note = heard = lambda *_: None

            async def answer(self, text, over):
                return (None, "action") if clear_order(text) else ("Vậy hả bạn.", "chat")
        tool = FunctionSchema(name="walk_straight", description="walk", properties={}, required=[], handler=walk)

        async def story(rig):
            server, respond = rig.server, rig.server.respond

            def speak(failure=None, tools=True, metadata=None):
                role, text = server.conversation[-1]
                question = re.search(r"answer\W+((?:Mình|Để) [^\"\\]+)", text) if role == "function_call_output" else None
                if question:
                    said = next(t for r, t in reversed(server.conversation) if r == "user")
                    old, server.items = server.items, {**server.items}
                    last = list(server.items)[-1]
                    server.items[last] = ("noted", text)
                    server.script[said], kept = [{"say": question[1]}], server.script.get(said)
                    respond(failure, tools, metadata)
                    server.script[said] = kept
                    server.items[last] = old[last]
                else:
                    respond(failure, tools, metadata)
            server.respond = speak
            rig.turns.wire.local = Local()
            rig.turns.wire.consent = rig.consent
            rig.consent._local_turns = True
            for said in ("lùi lại một bước", "ừ"):
                server.script[said] = [{"call": "walk_straight"}]
            await rig.say("lùi lại một bước")
            await rig.quiet(ACT)
            await rig.robot_done()
            assert walked == [] and "30 phân" in rig.said[-1], rig.said
            await rig.say("ừ", .5)
            await rig.quiet(ACT)
            await rig.until(lambda: walked)
            assert walked == [{"direction": "backward", "distance_m": .3}]
            forced = [e["response"]["tool_choice"]["name"] for e in server.sent if e["type"] == "response.create" and isinstance(
                (e.get("response") or {}).get("tool_choice"), dict)]
            assert forced == ["walk_straight"] * 2, forced
            await rig.robot_done()
            await rig.say("ừ", .5)
            await rig.quiet(ACT)
            await rig.settle(.1)
            assert len(walked) == 1
            rig.unclean = True
        with tempfile.TemporaryDirectory() as folder:
            run(rig_for("s3", Path(folder), tools=[tool]), story)


if __name__ == "__main__":
    unittest.main()
