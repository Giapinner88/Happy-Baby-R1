import asyncio
import contextlib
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
from hb_voice.camera_consent import CameraConsent, is_refusal, requests_look, requests_task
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
        await tools[0].handler(SimpleNamespace(result_callback=reply))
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
            ("approach_object", "đi tới nó", "unclear"),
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

    async def test_it_means_the_object_named_before(self):
        async def ask(consent, text, tool, query):
            consent.open_turn()
            consent.observe(text, text)
            return await consent.authorize(task=True, tool=tool, query=query)

        for text, tool, query, expected in (
            ("tìm và đi tới và chỉ vào nó", "approach_object", "bình cứu hỏa", "granted"),
            ("đi tới đi", "approach_object", "bình cứu hoả", "granted"),
            ("chỉ vào nó đi", "find_and_point", "bình cứu hỏa", "granted"),
            ("chỉ vào nó đi", "approach_object", "bình cứu hỏa", "unclear"),
            ("đi tới nó", "approach_object", "quả bóng", "unclear"),
            ("đi tới cái... mình chưa nghĩ ra", "approach_object", "bình cứu hỏa", "unclear"),
            ("Ừ", "approach_object", "bình cứu hỏa", "unclear"),
        ):
            with self.subTest(text=text, tool=tool, query=query):
                consent = CameraConsent(local_turns=True, wait_s=0)
                self.assertEqual(await ask(consent, "bình cứu hỏa ở đâu", "approach_object", "bình cứu hỏa"), "unclear")
                self.assertEqual(await ask(consent, text, tool, query), expected)
        consent = CameraConsent(local_turns=True, wait_s=0)
        await ask(consent, "bình cứu hỏa ở đâu", "approach_object", "bình cứu hỏa")
        self.assertEqual(await ask(consent, "thôi đừng đi", "approach_object", "bình cứu hỏa"), "refused")
        self.assertEqual(await ask(consent, "đi tới nó", "approach_object", "bình cứu hỏa"), "unclear")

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

    async def test_rejects_wrong_target_and_matches_classifier(self):
        for query, expected in (
            ("chai nhựa", "unclear"), ("ly", "unclear"), ("cái ly đỏ", "granted"),
        ):
            with self.subTest(query=query):
                consent = CameraConsent(local_turns=True)
                consent.observe("Đi tới cái ly đỏ", "1")
                self.assertEqual(await consent.authorize(task=True, tool="approach_object", query=query), expected)
