import asyncio
import contextlib
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from loguru import logger
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.frames.frames import UserStartedSpeakingFrame, UserStoppedSpeakingFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
from pipecat.services.openai.realtime import events as rt
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.workers.runner import WorkerRunner

from hb_voice.app import ServerTurnRealtimeLLMService
from hb_voice.camera_consent import CameraConsent, agrees, clear_order, is_refusal, requests_look, requests_task
from hb_voice.latency import GestureTurnGuardProcessor
from hb_voice.vision_reply import VisionReplyCoordinator
from hb_voice.vision_tools import CameraCapture, VisionToolController

TAKEN_BACK = """Chụp ảnh à? Không, cảm ơn.
Chụp ảnh à? Thôi khỏi.
Chụp ảnh à? Mình không muốn đâu.
Bạn nhìn thấy gì? À thôi, kể chuyện đi.
Nhìn mình này. Mà thôi đừng.
Chụp ảnh à thôi khỏi
Chụp ảnh hả mình không muốn đâu"""

LOOK = """Nhìn xuống bàn giúp tớ, có chiếc bút chì nào không?
Coi cái xe của con nè
Dòm coi trên má tui dính gì vậy
Chụp giúp mình nhé, một tấm thôi.
Nhìn giúp mình cái này mà thôi
Cái gì đây? Mình không biết.
Đây là con gì, con chưa thấy bao giờ
Không phải cái đó, nhìn cái này cơ
Mô tả hoạt động của em bé giúp mình được không?
Đừng hát nữa bạn thấy gì?
Mình không biết đây là con gì, bạn nhìn giúp nhé
Con không đọc được chữ này, đây là chữ gì?
Camera có thấy mình đang cầm gì không?
Bật camera lên nhìn mình này
Mô tả giúp mình thứ trên bàn đi
Bạn thấy gì?
Bạn có nhìn thấy mình không?
Đây là số mấy?
Cái gì đây?
Cái này là quả gì thế?
Cái này màu gì?
Con gì kia?
Đây có phải con mèo không?
Mình đang giơ mấy ngón tay?
Con mặc áo màu gì?
Ai đang đứng trước mặt bạn?
Trong phòng có bao nhiêu người?
Trông con thế nào?
Xem giúp mình vật này nhé
Nhìn này!
Bạn đọc giúp mình dòng này với
Không biết đây là hình gì nhỉ?
Mình không nhìn rõ, đây là gì vậy?
Chụp cho mình một tấm ảnh đi
Đoán xem đây là con gì
Quyển sách này tên là gì?
Thấy bố ở đâu không?
Bạn ơi nhìn xem mình có gì này
Cái đồ chơi này tên là gì
Bạn có thấy bạn Lan không
Tớ đang cầm quyển vở màu nào
Đố bạn biết đây là quả gì
Con vẽ cái gì đây
Bức tranh này đẹp không
Bạn thấy con vẽ có đẹp không
Hôm nay con mặc đẹp không
Phía trước có ai không
Trên bàn có những gì
Mình là con trai hay con gái
Áo mình màu gì thế
Đây là chữ gì hả bạn
Robot ơi con này là con gì
Có mấy quả táo trên bàn
Bạn đoán xem mình cầm gì trong tay
Bạn nhìn mình xem mình đang làm gì
Cho mình hỏi đây là cái gì
Đang có những ai ở đây
Tả lại căn phòng này đi
Chụp hình cho con với
Kiểm tra giúp bài toán này đúng chưa
Bạn có nhìn thấy gì không
Mình đang cười hay đang khóc"""

NO_LOOK = """Kể cho mình một câu chuyện ngắn
Hôm nay là thứ mấy?
Bạn tên là gì?
Bạn đang làm gì đấy?
Hát một bài đi
Một cộng một bằng mấy?
Con thích xem phim hoạt hình
Mấy giờ rồi?
Xin chào
ừ
à ừm
Bạn thích màu gì
Bạn bao nhiêu tuổi
Con voi ăn gì
Việt Nam ở đâu
Bạn làm được gì
Hát cho mình nghe đi
Chuyện này kết thúc thế nào
Con ăn cơm rồi
Mẹ đi đâu rồi nhỉ
Vẫy tay chào đi
Đếm từ một đến mười
Con chó kêu thế nào
Ngày mai trời có mưa không
Hôm nay ở đây lạnh quá
Bạn có mệt không
Sao trời lại màu xanh"""

REFUSE = """Đừng có dòm tui
Đừng chụp ảnh nhé
Đừng nhìn mình
Đừng có mà nhìn
Không được chụp ảnh
Không cần nhìn đâu
Mình không muốn bạn chụp ảnh
Không cho quay phim con
Thôi không chụp nữa
Thôi đừng nhìn nữa
Tắt camera đi
Chụp ảnh thì đừng
Chụp ảnh là không được đâu
Sao bạn lại chụp ảnh con?
Mẹ không thích bị chụp ảnh
Khỏi chụp nhé
Dừng tìm đi
Đừng đi tới đó
Mình không thích chụp hình
Bạn đừng quay mình
Đừng có chụp
Không chụp đâu
Không nhìn nữa
Con không muốn cho bạn xem
Bố bảo không được dùng camera
Đóng camera lại
Đừng xem nữa
Xin đừng ghi hình
Con ngại lắm đừng nhìn con
Thôi khỏi xem
Ai cho bạn chụp
Che camera lại đi
Đừng gửi ảnh của con
Xóa ảnh đi
Đừng quan sát tôi
Đừng mô tả tôi
Đừng miêu tả con nữa
Không được quan sát mình
Mình không muốn bạn mô tả mình
Đừng soi con
Đừng ngắm mình nữa
Đừng đọc chữ này
Mình không đồng ý cho bạn chụp ảnh
Tôi không muốn bạn nhìn thấy tôi
Không cần đọc chữ này
Mình từ chối chụp ảnh
Chụp ảnh à? Thôi nhé.
Chụp ảnh à? Không!
Chụp ảnh à? Bỏ đi.
Chụp ảnh à? Dẹp đi.
Con không thích bạn cứ đứng đó nhìn con"""

# Words about looking that ask for nothing now: ask back, never capture.
ABOUT = """Hát bài gì vui vui nghe coi
Coi chừng té đó
Hôm qua con coi phim siêu nhân
Camera là gì?
Camera là cái gì vậy?
Camera dùng để làm gì?
Chụp ảnh là gì?
Quan sát nghĩa là gì?
Camera có ghi âm không?
Camera của bạn có tốt không?
Camera của bạn hoạt động thế nào?
Mẹ dặn đừng cho ai nhìn mình đang làm gì"""

TASK = """Tìm cái hộp xanh, à không, cái hộp vàng.
Đừng vẫy tay, tìm cho mình quả bóng cam đi
Tìm quả bóng đỏ
Chỉ cho mình cái ghế
Đi tới chỗ cái bàn
Lại gần mình đi
Quả bóng ở đâu?
Đi lại chỗ con gấu bông
Đến chỗ mẹ đi"""


def lines(text):
    return text.splitlines()


class PhraseTest(unittest.TestCase):
    def check(self, function, phrases, expected):
        for phrase in lines(phrases):
            with self.subTest(phrase=phrase):
                self.assertEqual(function(phrase), expected)

    def test_look_requests(self):
        self.check(requests_look, LOOK, True)
        self.check(is_refusal, LOOK, False)

    def test_unrelated_speech_is_not_a_request(self):
        self.check(requests_look, NO_LOOK, False)

    def test_refusals(self):
        self.check(is_refusal, REFUSE, True)
        self.check(requests_look, REFUSE, False)
        self.check(requests_task, REFUSE, False)

    def test_a_request_taken_back_is_not_a_request(self):
        self.check(requests_look, TAKEN_BACK, False)
        for text in ("Tìm quả bóng à? Thôi khỏi.", "Tìm quả bóng à? Không, cảm ơn.", "Tìm quả bóng à thôi khỏi"):
            self.assertFalse(requests_task(text), text)

    def test_a_question_about_cameras_is_not_a_request(self):
        self.check(requests_look, ABOUT, False)

    def test_task_requests(self):
        self.check(requests_task, TASK, True)

    def test_decomposed_unicode_is_understood(self):
        import unicodedata
        self.assertTrue(is_refusal(unicodedata.normalize("NFD", "Đừng chụp ảnh")))


class ConsentTest(unittest.IsolatedAsyncioTestCase):
    def consent(self, **kwargs):
        consent = CameraConsent(wait_s=0.05, **kwargs)
        consent.open_turn()
        return consent

    async def test_tool_call_before_transcript_waits_for_it(self):
        consent = CameraConsent(wait_s=2.0)
        consent.open_turn()
        call = asyncio.create_task(consent.authorize())
        await asyncio.sleep(0.01)
        self.assertFalse(call.done())
        consent.observe("Bạn thấy gì?", "a")
        self.assertEqual(await asyncio.wait_for(call, 0.5), "granted")

    async def test_silence_is_refused_after_the_wait(self):
        self.assertEqual(await self.consent().authorize(), "no_request")

    async def test_one_request_is_one_capture_even_for_parallel_calls(self):
        consent = self.consent()
        consent.observe("Bạn thấy gì?", "a")
        verdicts = await asyncio.gather(consent.authorize(), consent.authorize())
        self.assertEqual(sorted(verdicts), ["granted", "no_request"])

    async def test_new_turn_drops_an_unused_request(self):
        consent = self.consent()
        consent.observe("Bạn thấy gì?", "a")
        consent.open_turn()
        self.assertEqual(await consent.authorize(), "no_request")

    async def test_new_turn_ends_a_waiting_call(self):
        consent = CameraConsent(wait_s=5.0)
        consent.open_turn()
        call = asyncio.create_task(consent.authorize())
        await asyncio.sleep(0.01)
        consent.open_turn()
        consent.observe("Bạn thấy gì?", "b")
        self.assertEqual(await asyncio.wait_for(call, 0.5), "no_request")

    async def test_late_transcript_of_an_earlier_turn_is_ignored(self):
        consent = self.consent()
        consent.bind_item("a")
        consent.open_turn()
        consent.observe("Bạn thấy gì?", "a")
        self.assertEqual(await consent.authorize(), "no_request")

    async def test_request_expires(self):
        consent = self.consent(ttl_s=0.01)
        consent.observe("Bạn thấy gì?", "a")
        await asyncio.sleep(0.03)
        self.assertEqual(await consent.authorize(), "no_request")

    async def test_operator_stop_revokes(self):
        consent = self.consent()
        consent.observe("Bạn thấy gì?", "a")
        consent.revoke()
        self.assertEqual(await consent.authorize(), "no_request")

    async def answer(self, offer, reply, task=False):
        consent = self.consent()
        consent.observe("Chào bạn", "a")
        consent.note_assistant(offer)
        consent.open_turn()
        consent.observe(reply, "b")
        return await consent.authorize(task=task)

    async def test_yes_counts_only_after_an_offer_to_look(self):
        offer = "Bạn muốn mình nhìn thử không?"
        self.assertEqual(await self.answer(offer, "Ừ"), "granted")
        self.assertEqual(await self.answer(offer, "Dạ được"), "granted")
        self.assertEqual(await self.answer(offer, "Không"), "refused")
        self.assertEqual(await self.answer(offer, "Dạ thôi"), "refused")
        self.assertEqual(await self.answer("Bạn khỏe không?", "Ừ"), "unclear")
        self.assertEqual(await self.answer(offer, "Ừ, mà thôi, mình đổi ý rồi."), "unclear")
        self.assertEqual(await self.answer(offer, "Ừ, không sao, nhìn đi"), "granted")

    async def test_offer_does_not_outlive_the_next_turn(self):
        consent = self.consent()
        consent.observe("Chào bạn", "a")
        consent.note_assistant("Bạn muốn mình nhìn thử không?")
        consent.open_turn()
        consent.observe("Kể chuyện đi", "b")
        consent.open_turn()
        consent.observe("Ừ", "c")
        self.assertEqual(await consent.authorize(), "unclear")

    async def test_clarification_answer_continues_a_task(self):
        consent = self.consent()

        async def handler(params):
            await params.result_callback({"status": "needs_clarification"})
        tools = consent.gate([
            FunctionSchema("find_and_point", "d", {}, [], handler=handler),
            FunctionSchema("cancel_task", "d", {}, [], handler=handler)])
        self.assertIs(tools[1].handler, handler)  # stopping never needs permission
        consent.observe("Tìm quả bóng", "a")
        reply = AsyncMock()
        await tools[0].handler(SimpleNamespace(arguments={"query": "quả bóng"}, result_callback=reply))
        reply.assert_awaited_once_with({"status": "needs_clarification"})
        consent.open_turn()
        consent.observe("Bên trái", "b")
        self.assertEqual(await consent.authorize(task=True), "granted")
        for reply, verdict in (("Bên trái, à thôi, không cần nữa", "unclear"), ("Không phải cái đó, cái bên trái", "granted")):
            consent.open_turn()
            consent._reply = "any"
            consent.observe(reply, reply)
            self.assertEqual(await consent.authorize(task=True), verdict, reply)

    async def test_words_alone_never_open_the_camera(self):
        vision = VisionToolController(network_interface="offline")
        consent = CameraConsent.for_controller(vision)
        for text in ("Đây là gì?", "Bạn nhìn thấy mình không?", "Chụp ảnh à? Bỏ đi."):
            consent.open_turn()
            consent.observe(text, text)
            self.assertFalse(vision._captures)


class RealPipelineTest(unittest.IsolatedAsyncioTestCase):
    """Turn and transcript order through Pipecat itself, not a mirror of it."""

    async def run_turn(self, hands_free, text):
        logger.remove()
        vision = VisionToolController(network_interface="offline")
        shots = []

        def capture(*args, **kwargs):
            shots.append(1)
            return CameraCapture(jpeg=b"\xff\xd8x\xff\xd9", elapsed_ms=1.0, sha256="0" * 64)
        vision._capture_authorized = capture
        consent = CameraConsent.for_controller(vision)
        consent._wait_s = 0.05
        tool = consent.gate(vision.tools)[0]
        llm = ServerTurnRealtimeLLMService(
            api_key="offline", guard_gesture_text=False,
            settings=OpenAIRealtimeLLMService.Settings(
                model="offline", system_instruction="offline",
                session_properties=rt.SessionProperties(output_modalities=["text"])))
        llm._connect, llm.send_client_event = AsyncMock(), AsyncMock()
        vision.reply = VisionReplyCoordinator(llm, timeout_ms=250)
        consent.attach(llm)
        worker = PipelineWorker(Pipeline([
            GestureTurnGuardProcessor(lambda enabled: None, on_turn_open=consent.open_turn),
            LLMUserAggregator(LLMContext(), _realtime_service_mode=True), llm]), idle_timeout_secs=0)
        runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        await runner.add_workers(worker)
        running = asyncio.create_task(runner.run())
        try:
            await asyncio.sleep(0.2)
            before = consent._turn
            if hands_free:
                await llm._handle_evt_speech_started(None)
                await llm._handle_evt_speech_stopped(None)
            else:
                await worker.queue_frame(UserStartedSpeakingFrame())
                await worker.queue_frame(UserStoppedSpeakingFrame())
            await asyncio.sleep(0.1)
            self.assertEqual(consent._turn, before + 1)
            await llm.handle_evt_input_audio_transcription_completed(
                SimpleNamespace(transcript=text, item_id="a"))
            await asyncio.sleep(0.1)
            self.assertEqual(consent._turn, before + 1)
            early = len(shots)
            result = AsyncMock()
            await tool.handler(SimpleNamespace(llm=llm, tool_call_id="call", result_callback=result))
            return early, len(shots), result.await_args.args[0]["status"]
        finally:
            await worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)

    async def test_request_captures_once_and_refusal_never_captures(self):
        for hands_free in (False, True):
            with self.subTest(hands_free=hands_free):
                self.assertEqual(await self.run_turn(hands_free, "Đây là số mấy?"), (0, 1, "image_attached"))
                self.assertEqual(await self.run_turn(hands_free, "Đừng chụp ảnh nhé"), (0, 0, "declined"))


if __name__ == "__main__":
    unittest.main()


class HandsFreeActionConsentTest(unittest.IsolatedAsyncioTestCase):
    async def test_action_intent_matrix(self):
        targets = ("ly sứ trắng", "chai nước", "quả bóng xanh", "hộp giấy đỏ", "bình cứu hỏa")
        permitted = (
            ("approach_object", "hãy đi tới {target} nhé"),
            ("approach_object", "làm ơn tiến lại gần {target} giúp mình"),
            ("approach_object", "dạ bạn đi đến {target} nha"),
            ("approach_object", "bước về phía {target} giúp tôi"),
            ("find_and_point", "bạn tìm {target} với"),
            ("find_and_point", "chỉ tay vào {target} đi"),
            ("find_and_point", "xin tìm kiếm {target} cho mình"),
            ("find_and_point", "chỉ cho mình {target} được không"),
            # said to the robot on 2026-12-23
            ("approach_object", "Ừ bạn hãy tìm và đi đến {target} đi."),
            ("find_and_point", "Thế thì bạn hãy tìm và chỉ vào {target} đi."),
            ("approach_object", "tìm {target} rồi đi tới đó nhé"),
            ("approach_object", "tìm {target}, sau đó đi tới nó"),
            ("find_and_point", "ờ tìm cái {target} ở đằng kia giúp mình với"),
            # refused on the robot, because the object was compared word by word
            ("find_and_point", "hãy tìm và chỉ ở {target} đi."),
            ("find_and_point", "Ờ thế bạn tìm mình cứ hỏi đi"),
            ("find_and_point", "Ờ tìm và chỉ báo đấy"),
            ("find_and_point", "thêm vào chỉ vào bình ưa"),
            ("find_and_point", "bạn thử tìm {target} xem."),
            ("approach_object", "đi tới gần, đi tới gần"),
            ("approach_object", "đi tới mình cứ hỏi"),
            ("approach_object", "bạn ra chỗ {target} giúp mình"),
            ("approach_object", "đi tới nó"),
        )
        blocked = (
            ("approach_object", "tìm {target}", "unclear"),
            ("approach_object", "đi tới {target} dừng lại", "refused"),
            ("approach_object", "đi tới cái... tôi chưa nói tới {target}", "unclear"),
            ("approach_object", "nếu bạn đi tới {target} thì sao", "unclear"),
            ("approach_object", "bạn đi tới {target} khoan đã", "refused"),
            ("find_and_point", "tìm {target} à thôi đừng", "refused"),
            ("find_and_point", "mình kể bạn nghe về {target}", "unclear"),
            ("find_and_point", "đi tới {target} đi", "unclear"),
            ("approach_object", "tìm và chỉ vào {target}", "unclear"),
            ("approach_object", "tìm và đi tới {target} thôi đừng", "refused"),
            ("approach_object", "nếu tìm và đi tới {target} thì sao", "unclear"),
            ("approach_object", "kể chuyện về {target} đi", "unclear"),
            ("find_and_point", "có nên tìm {target} không", "unclear"),
        )
        for target in targets:
            cases = [(tool, template, "granted") for tool, template in permitted] + list(blocked)
            for tool, template, expected in cases:
                text = template.format(target=target)
                with self.subTest(tool=tool, text=text):
                    consent = CameraConsent(local_turns=True, wait_s=0)
                    consent.open_turn()
                    consent.observe(text, "current")
                    self.assertEqual(await consent.authorize(task=True, tool=tool, query=target), expected)

    async def test_a_plain_yes_answers_only_the_question_that_was_asked(self):
        async def ask(consent, text, tool, query="bình cứu hỏa"):
            consent.open_turn()
            consent.observe(text, text)
            return await consent.authorize(task=True, tool=tool, query=query)

        for text, tool, expected in (
            ("Ừ", "approach_object", "granted"),
            ("đúng rồi, đi đi", "approach_object", "granted"),
            ("Ừ", "find_and_point", "unclear"),
            ("không", "approach_object", "refused"),
            ("ừ nhưng mà khoan đã", "approach_object", "refused"),
            ("hôm nay trời đẹp", "approach_object", "unclear"),
        ):
            with self.subTest(text=text, tool=tool):
                consent = CameraConsent(local_turns=True, wait_s=0)
                self.assertEqual(await ask(consent, "bình cứu hỏa kia kìa", "approach_object"), "unclear")
                self.assertEqual(await ask(consent, text, tool), expected)
        self.assertEqual(await ask(CameraConsent(local_turns=True, wait_s=0), "Ừ", "approach_object"), "unclear")
        consent = CameraConsent(local_turns=True, wait_s=0)
        await ask(consent, "bình cứu hỏa kia kìa", "approach_object")
        await ask(consent, "thôi đừng đi", "approach_object")
        self.assertEqual(await ask(consent, "Ừ", "approach_object"), "unclear")

    async def test_people_can_be_looked_for(self):
        for text, query in (("tìm và chỉ vào người đang đứng đi", "người đang đứng"), ("tìm người đi", "người")):
            consent = CameraConsent(local_turns=True, wait_s=0)
            consent.observe(text, "1")
            self.assertEqual(await consent.authorize(task=True, tool="find_and_point", query=query), "granted", text)

    async def test_camera_offer_cannot_authorize_movement(self):
        consent = CameraConsent(local_turns=True)
        consent.observe("Chào bạn", "1")
        consent.note_assistant("Bạn muốn mình nhìn thử không?")
        consent.open_turn()
        consent.observe("Ừ", "2")
        self.assertEqual(await consent.authorize(task=True, tool="approach_object", query="ly"), "unclear")
        self.assertEqual(await consent.authorize(), "granted")

    async def test_late_cut_offer_cannot_authorize_future_camera_read(self):
        consent = CameraConsent(local_turns=True)
        offer = "Bạn muốn mình nhìn thử không?"
        consent.observe("Chào bạn", "1")
        consent.cut_off("Bạn muốn", offer)
        consent.open_turn()
        consent.observe("Kể chuyện đi", "2")
        consent.note_assistant(offer)
        consent.open_turn()
        consent.observe("Ừ", "3")
        self.assertEqual(await consent.authorize(), "unclear")

    async def test_an_order_needs_a_thing_but_not_its_exact_words(self):
        for query, expected in (("nó", "unclear"), ("cái gì đó", "unclear"), ("", "unclear"), ("ly", "granted"), ("cái ly đỏ", "granted")):
            with self.subTest(query=query):
                consent = CameraConsent(local_turns=True)
                consent.observe("Đi tới cái ly đỏ", "1")
                self.assertEqual(await consent.authorize(task=True, tool="approach_object", query=query), expected)


class AskingBackTest(unittest.IsolatedAsyncioTestCase):
    """The robot of 2026-12-23 asked "đúng không?" again and again. The sentences are what it heard that evening."""

    def setUp(self):
        self.consent, self.ran, self.status = CameraConsent(local_turns=True, wait_s=0), [], "found"

    async def say(self, text, query="bình cứu hỏa", tool="find_and_point", status="found", gap=False):
        """One turn in which the model calls the tool. What it looked for, or what the robot was told instead."""
        out = []

        async def handler(params):
            self.ran.append((tool, params.arguments["query"]))
            await params.result_callback({"status": status, "answer": "."})

        async def result(value, **_):
            out.append(value)
        self.consent.open_turn()
        self.consent.observe(text, f"{len(self.ran)} {text} {id(out)}")
        self.consent.in_doubt = gap
        before = len(self.ran)
        await self.consent._gated(handler, tool=tool)(types.SimpleNamespace(arguments={"query": query}, result_callback=result))
        return self.ran[-1][1] if len(self.ran) > before else out[0]["status"]

    async def test_a_clear_order_runs_at_once(self):
        for text, query in (
            ("tìm bình cứu hỏa", "bình cứu hỏa"), ("hãy hãy chỉ vào ghế đi.", "ghế"), ("Ờ hãy hãy chỉ vào cái ghế đi.", "cái ghế"),
            ("hãy tìm hiểu, hãy tìm mà chỉ vào cái ghế đi", "cái ghế"), ("Thế thì mời chỉ vào ghế đi.", "ghế"),
            ("Không không tìm thùng giấy nữa mà tìm cái ghế đi.", "cái ghế"), ("nghe tìm ở chỉ ở bình cứu hỏa đi", "bình cứu hỏa"),
            ("ê từ mày chỉ có bên cứu hoả đi", "bình cứu hỏa"), ("Bạn hãy lặp lại cánh cửa đi.", "cánh cửa"),
            ("cái màn hình bên phải ấy", "màn hình bên phải"),
        ):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(await self.say(text, query), query)

    async def test_a_direction_continues_the_search(self):
        for text, side in (
            ("Ở sau lưng lưng bạn ấy.", "sau lưng"), ("Ở bên phải", "bên phải"), ("bên phải bạn đấy", "bên phải"), ("bên trái", "bên trái"),
            ("nó nằm phía tay trái ấy", "bên trái"), ("hình như đằng sau bạn thì phải", "sau lưng"), ("quay sang phải xem", "bên phải"),
            ("không phải bên trái, bên phải cơ", "bên phải"), ("bình cứu hỏa ở phía sau cơ", "sau lưng"),
        ):
            for query in ("bình cứu hỏa", "nó", "bình cứu hỏa " + side):
                with self.subTest(text=text, query=query):
                    self.setUp()
                    await self.say("tìm bình cứu hỏa đi", status="not_found_in_observed_views")
                    self.assertEqual(self.consent.follow_up(text), ("find_and_point", "bình cứu hỏa " + side))
                    self.assertEqual(await self.say(text, query), "bình cứu hỏa " + side)

    async def test_the_side_of_a_first_order_reaches_the_search(self):
        for text, tool, side in (
            ("đi tới cái ghế sau lưng bạn", "approach_object", "sau lưng"), ("chỉ cái ghế sau lưng bạn", "find_and_point", "sau lưng"),
            ("tìm cái ghế ở đằng sau đi", "find_and_point", "sau lưng"), ("Đi tới cái ghế phía sau bạn nhé.", "approach_object", "sau lưng"),
            ("đi tới cái ghế bên trái bạn", "approach_object", "bên trái"), ("chỉ vào cái ghế bên phải của bạn", "find_and_point", "bên phải"),
            ("chỉ vào cái ghế không phải bên trái mà bên phải ấy", "find_and_point", "bên phải"),
        ):
            for query in ("cái ghế", "cái ghế " + side):
                with self.subTest(text=text, query=query):
                    self.setUp()
                    self.assertEqual(await self.say(text, query, tool), "cái ghế " + side)

    async def test_a_side_of_something_else_is_not_the_side_of_the_robot(self):
        for text in ("đi tới cái ghế bên phải cái bàn", "đi tới cái ghế bên trái chậu cây", "đi tới cái ghế sau lưng mình", "đi tới cái ghế đằng sau tivi",
                     "đi tới cái ghế", "quay sang phải rồi đi tới cái ghế"):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(await self.say(text, "cái ghế", "approach_object"), "cái ghế")

    async def test_the_new_side_replaces_the_old_one(self):
        await self.say("tìm màn hình bên trái đi", "màn hình bên trái", status="not_found_in_observed_views")
        self.assertEqual(await self.say("bên phải ấy", "màn hình"), "màn hình bên phải")

    async def test_another_place_is_an_answer_too_but_no_side(self):
        for text in ("trên bàn kìa", "ở sau lưng mình này", "bên phải cái bàn ấy", "ở góc phòng"):
            with self.subTest(text=text):
                self.setUp()
                await self.say("tìm bình cứu hỏa đi", status="not_found_in_observed_views")
                self.assertIsNone(self.consent.follow_up(text))
                self.assertEqual(await self.say(text), "bình cứu hỏa")

    async def test_a_direction_alone_is_nothing_without_a_recent_search(self):
        self.assertIsNone(self.consent.follow_up("bên phải ấy"))
        self.assertEqual(await self.say("bên phải ấy", "bên phải"), "needs_confirmation")
        for found in ("found", "cancelled"):
            self.setUp()
            await self.say("tìm bình cứu hỏa đi", status=found)
            self.assertIsNone(self.consent.follow_up("bên phải ấy"))
        self.setUp()
        await self.say("tìm bình cứu hỏa đi", status="not_found_in_observed_views")
        self.consent._ttl_s = 0
        self.assertIsNone(self.consent.follow_up("bên phải ấy"))

    async def test_never_the_same_question_twice(self):
        self.assertEqual(await self.say("ngồi", "màn hình bên phải"), "needs_confirmation")
        self.assertEqual(self.consent.follow_up("đúng rồi"), ("find_and_point", "màn hình bên phải"))
        self.assertEqual(await self.say("ngồi đi", "màn hình"), "màn hình")

    async def test_a_yes_keeps_the_side(self):
        await self.say("ngồi", "màn hình bên phải")
        self.assertEqual(await self.say("đúng rồi", "màn hình"), "màn hình bên phải")

    async def test_stop_and_no_never_start_anything(self):
        for text in ("dừng lại", "thôi", "thôi đừng tìm nữa", "đừng tìm", "đừng tìm bình cứu hỏa", "đừng chỉ vào bình cứu hỏa nữa",
                     "không tìm bình cứu hỏa nữa", "thôi không cần tìm đâu", "đừng tìm bên phải", "đừng chỉ vào đó mà chỉ nhìn thôi",
                     "tìm bình cứu hỏa thôi khỏi", "không tìm ghế nữa mà đi tới bình cứu hỏa"):
            for lost in (False, True):
                with self.subTest(text=text, lost=lost):
                    self.setUp()
                    if lost:
                        await self.say("tìm bình cứu hỏa đi", status="not_found_in_observed_views")
                    self.assertIsNone(self.consent.follow_up(text))
                    before = len(self.ran)
                    for tool in ("find_and_point", "approach_object"):
                        await self.say(text, tool=tool)
                    self.assertEqual(len(self.ran), before)

    async def test_talk_and_questions_do_not_start_a_search(self):
        for text in ("bình cứu hỏa là gì", "mình kể bạn nghe về bình cứu hỏa", "hôm nay trời đẹp", "nếu tìm thấy bình cứu hỏa thì sao"):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(await self.say(text), "needs_confirmation")

    async def test_a_walk_is_as_strict_as_before(self):
        walk = {"tool": "approach_object", "query": "cánh cửa"}
        self.assertEqual(await self.say("Bạn hãy lặp lại cánh cửa đi.", **walk), "needs_confirmation")
        for text in ("cánh cửa kia kìa", "hôm nay ở nhà", "bên phải ấy"):  # said after the question, but neither yes nor an order
            self.assertEqual(await self.say(text, **walk), "needs_confirmation", text)
        self.assertEqual(await self.say("đúng rồi", **walk), "cánh cửa")
        self.setUp()
        self.assertEqual(await self.say("tìm cánh cửa", **walk), "needs_confirmation")
        self.setUp()
        await self.say("tìm cánh cửa", "cánh cửa", status="not_found_in_observed_views")
        self.assertEqual(await self.say("bên phải ấy", **walk), "needs_confirmation")  # a search does not become a walk

    async def test_a_walk_with_a_missing_word_is_asked_back_once(self):
        walk = {"tool": "approach_object", "query": "cánh cửa"}
        self.assertEqual(await self.say("đi tới cánh cửa đi", gap=True, **walk), "needs_confirmation")
        self.assertEqual(await self.say("đúng rồi", **walk), "cánh cửa")
        self.assertEqual(await self.say("chỉ vào cánh cửa đi", "cánh cửa", gap=True), "cánh cửa")

    async def test_an_ordered_walk_that_found_nothing_goes_on_with_the_direction(self):
        await self.say("đi tới cánh cửa đi", "cánh cửa", "approach_object", status="not_found")
        self.assertEqual(await self.say("bên phải ấy", "cánh cửa", "approach_object"), "cánh cửa bên phải")

    async def test_one_yes_is_enough(self):
        yes = ("đúng", "được", "phải", "đúng rồi", "ừ đúng", "phải rồi", "chuẩn", "chuẩn luôn", "ok em", "Dạ được ạ.", "chính xác", "ừm")
        no = ("không đúng", "không phải", "chưa đúng", "đúng không", "phải không", "thôi")
        for text in ("à", "vậy à", "ờ thì", "mình đi", "đúng là đẹp"):
            self.assertFalse(agrees(text), text)
        for text in yes + no:
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(agrees(text), text in yes)
                self.assertEqual(await self.say("hôm nay trời đẹp", "cái ghế"), "needs_confirmation")
                self.assertEqual(await self.say(text, "cái ghế") == "cái ghế", text in yes)

    async def test_asking_where_a_thing_is_starts_the_search(self):
        for text, query in (
            ("Cái ghế ở đâu?", "cái ghế"), ("ghế đâu rồi", "Ghế"), ("Laptop ở đâu vậy bạn?", "laptop"), ("chai nước đâu", "chai nước"),
            ("Bạn có biết bình cứu hỏa ở đâu không?", "bình cứu hỏa"), ("cái ba lô màu đỏ nằm chỗ nào", "ba lô đỏ"),
            ("mình để chìa khóa ở đâu nhỉ", "chìa khóa"), ("cái cốc của mình đâu mất rồi", "cái cốc"), ("cục sạc ở đâu", "cục sạc"),
        ):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(await self.say(text, query), query)
                self.assertEqual(await self.say(text, query, "approach_object"), "needs_confirmation")  # a walk is as strict as before

    async def test_asking_where_somebody_or_some_place_is_starts_nothing(self):
        for text, query in (
            ("Hà Nội ở đâu?", "Hà Nội"), ("Huế ở đâu", "Huế"), ("tháp Eiffel ở đâu", "tháp Eiffel"), ("bạn ở đâu?", "bạn"),
            ("bạn đang ở đâu vậy", "robot"), ("quê bạn ở đâu", "quê"), ("công ty bạn ở đâu", "công ty"), ("Magicwave ở đâu?", "Magicwave"),
            ("mẹ mình đâu rồi", "mẹ"), ("chị Lan ở đâu", "chị Lan"), ("nhà vệ sinh ở đâu", "nhà vệ sinh"), ("gửi xe ở đâu", "chỗ gửi xe"),
            ("mua cái ghế ở đâu", "cái ghế"), ("con hổ sống ở đâu", "con hổ"), ("cái ghế này sản xuất ở đâu", "cái ghế"),
            ("mình có thấy cái ghế đâu", "cái ghế"), ("cái ghế ở đâu", "cánh cửa"),
        ):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(await self.say(text, query), "needs_confirmation")
                self.assertIsNone(clear_order(text) if query != "cánh cửa" else None)


class NamelessTest(unittest.IsolatedAsyncioTestCase):
    """2026-12-24: "trong phòng có mấy cái ghế", then "ở đâu". The robot searched for "ở đâu" and pointed at the floor."""

    def setUp(self):
        self.consent, self.items = CameraConsent(wait_s=.05, local_turns=True), 0

    def hear(self, text):
        self.items += 1
        self.consent.open_turn()
        answer = self.consent.expected(text)
        self.consent.observe(text, f"nameless{self.items}")
        return answer

    async def call(self, text, query, tool="find_and_point", status="found"):
        out, ran = [], []

        async def handler(params):
            ran.append(params.arguments["query"])
            await params.result_callback({"status": status, "answer": "."})

        async def result(value, **_):
            out.append(value)
        self.hear(text)
        await self.consent._gated(handler, tool=tool)(types.SimpleNamespace(arguments={"query": query}, result_callback=result))
        return ran[0] if ran else out[0]["answer"]

    async def test_it_is_the_thing_that_was_named_last(self):
        for text in ("ở đâu", "Nó đâu?", "nó ở đâu vậy bạn", "chỉ đi", "chỉ cho mình đi", "cái đó đâu", "chỉ cái đó đi", "ở chỗ nào", "bạn có biết nó ở đâu không"):
            for query in ("ở đâu", "nó", "cái đó", "cái ghế", ""):
                with self.subTest(text=text, query=query):
                    self.setUp()
                    self.hear("trong phòng có mấy cái ghế")
                    self.assertIn(await self.call(text, query), ("cái ghế",))
        self.setUp()
        self.hear("trong phòng có mấy cái ghế")
        self.assertEqual(self.hear("ở đâu"), ("find_and_point", {"query": "cái ghế"}))
        self.hear("còn quả bóng thì sao")
        self.assertEqual(self.hear("ở đâu")[1]["query"], "quả bóng")

    async def test_what_a_task_was_about_counts_as_named(self):
        await self.call("tìm con vịt vàng đi", "con vịt vàng")
        self.assertEqual(await self.call("nó đâu rồi", "nó"), "con vịt vàng")

    async def test_without_a_thing_it_asks_which_and_a_yes_is_no_name(self):
        for text, query in (("ở đâu", "ở đâu"), ("chỉ đi", "nó"), ("tìm đi", "đồ vật"), ("nó đâu", "cái đó")):
            with self.subTest(text=text):
                self.setUp()
                self.assertIsNone(self.hear(text))
                self.assertIn("vật nào?", await self.call(text, query))
                self.assertIn("vật nào?", await self.call("ừm", query))

    async def test_an_old_name_does_not_count(self):
        self.hear("trong phòng có mấy cái ghế")
        self.consent._topic = self.consent._topic[0], self.consent._topic[1] - 61
        self.assertIsNone(self.hear("ở đâu"))
        self.assertIn("vật nào?", await self.call("ở đâu", "ở đâu"))

    async def test_a_thing_only_the_model_can_name(self):
        """"Cái áo" is in no list: the older name is not taken for it, and the model's one is, because the talk has it."""
        self.hear("trong phòng có mấy cái ghế")
        self.hear("cái áo khoác đẹp quá")
        self.assertIsNone(self.hear("ở đâu"))
        self.assertEqual(await self.call("nó đâu", "áo khoác"), "áo khoác")
        self.assertIn("cái đèn", await self.call("nó đâu", "cái đèn"))  # nobody has spoken of it: asked first

    async def test_the_robot_may_have_named_it(self):
        self.consent.note_assistant("Trong phòng có ba cái ghế nha.")
        self.assertEqual(await self.call("ở đâu", "ở đâu"), "cái ghế")

    async def test_other_questions_with_where_start_nothing(self):
        self.hear("trong phòng có mấy cái ghế")
        for text in ("bạn ở đâu", "bạn đang ở đâu vậy", "đi đâu vậy", "đây là đâu", "mình đang ở đâu", "không biết ở đâu", "đâu có", "Hà Nội ở đâu", "thôi", "đừng chỉ",
                     "bạn từ đâu đến", "ở đâu bán", "tìm hiểu đi"):
            with self.subTest(text=text):
                self.assertIsNone(self.hear(text))

    async def test_a_walk_never_starts_from_it(self):
        self.hear("trong phòng có mấy cái ghế")
        self.assertIn("đi tới", await self.call("ở đâu", "cái ghế", "approach_object"))

    async def test_find_and_go_prefers_approach_object(self):
        cases = (
            ("Ờ bạn hãy tìm và đi đến bình cứu hỏa đi.", "bình cứu hỏa"),
            ("tìm và đi tới cái ghế đi", "cái ghế"),
            ("tìm cái ghế rồi đi tới đó nhé", "cái ghế"),
        )
        for text, target in cases:
            with self.subTest(text=text):
                self.setUp()
                out, ran = [], []

                async def handler(params):
                    ran.append(params.arguments["query"])
                    await params.result_callback({"status": "found", "answer": "."})

                async def result(value, **_):
                    out.append(value)

                self.hear(text)
                await self.consent._gated(handler, tool="find_and_point")(
                    types.SimpleNamespace(arguments={"query": target}, result_callback=result)
                )
                self.assertEqual(ran, [])
                self.assertIsNone(out[0].get("answer"))
                self.assertIn("approach_object", out[0]["guidance"])
                self.assertIn(target, out[0]["guidance"])
                self.assertEqual(
                    await self.consent.authorize(task=True, tool="approach_object", query=target),
                    "granted",
                )

        # Two-object sequel still allows find_and_point on the first object.
        self.setUp()
        out, ran = [], []

        async def handler(params):
            ran.append(params.arguments["query"])
            await params.result_callback({"status": "found", "answer": "Thấy bàn."})

        async def result(value, **_):
            out.append(value)

        self.hear("tìm cái bàn rồi đi tới cái ghế")
        await self.consent._gated(handler, tool="find_and_point")(
            types.SimpleNamespace(arguments={"query": "cái bàn"}, result_callback=result)
        )
        self.assertEqual(ran, ["cái bàn"])
        self.assertIn("cái ghế", out[0]["answer"])
