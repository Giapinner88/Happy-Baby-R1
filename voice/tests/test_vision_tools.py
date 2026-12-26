import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from hb_voice.camera_client import CameraWorkerError, _complete
from hb_voice.vision_tools import (
    CameraCapture,
    VISION_TOOL_INSTRUCTIONS,
    VisionToolController,
)


class FakeReply:
    """Stands for VisionReplyCoordinator: the image goes to the client, then the result to the callback."""

    def __init__(self, send):
        self.send = send

    async def complete_image_call(self, *, image_item, result, result_callback, **_):
        await self.send(image_item)
        await result_callback(result)


class FakeParams:
    def __init__(self):
        self.tool_call_id = "call"
        self.result_callback = AsyncMock()


class VisionToolControllerTest(unittest.IsolatedAsyncioTestCase):
    def controller(self) -> VisionToolController:
        controller = VisionToolController(network_interface="eth10")
        self.send = AsyncMock()
        controller.reply = FakeReply(self.send)
        return controller

    async def test_schema_is_read_only_and_requires_no_arguments(self):
        tool = self.controller().tools[0]
        self.assertEqual(tool.name, "inspect_camera")
        self.assertEqual(tool.properties, {})
        self.assertNotIn("gesture", tool.description.lower())
        self.assertIn("đây là số mấy", tool.description)
        self.assertIn("không dùng lại ảnh", VISION_TOOL_INSTRUCTIONS)
        self.assertIn("không nói câu đệm", VISION_TOOL_INSTRUCTIONS)
        self.assertIn("để mình kiểm tra ảnh", VISION_TOOL_INSTRUCTIONS)
        self.assertIn("không nói rằng họ chưa hề giơ", VISION_TOOL_INSTRUCTIONS)
        self.assertIn("phải bằng tiếng Việt", VISION_TOOL_INSTRUCTIONS)

    async def test_image_is_attached_before_success_result(self):
        controller = self.controller()
        controller._capture_authorized = lambda *a, **k: CameraCapture(
            jpeg=b"\xff\xd8frame\xff\xd9", elapsed_ms=12.5, sha256="abc123"
        )
        params = FakeParams()
        order = []

        async def send(item):
            order.append("image")
            content = item.model_dump()["content"][0]
            self.assertEqual(content["type"], "input_image")
            self.assertTrue(content["image_url"].startswith("data:image/jpeg;base64,"))

        async def result(value):
            order.append("result")
            self.assertTrue(value["ok"])
            self.assertEqual(value["response_language"], "vi")

        self.send.side_effect = send
        params.result_callback.side_effect = result
        await controller.inspect_camera(params)
        self.assertEqual(order, ["image", "result"])

    async def test_the_open_question_goes_with_the_picture(self):
        controller = self.controller()
        controller._capture_authorized = lambda *a, **k: CameraCapture(jpeg=b"\xff\xd8frame\xff\xd9", elapsed_ms=1., sha256="abc")
        for arguments, there in (({"question": "có mấy người", "where": "bên trái bạn"}, True), ({}, False)):
            params, got = FakeParams(), []
            params.arguments = arguments

            async def result(value):
                got.append(value["guidance"])
            params.result_callback.side_effect = result
            await controller.inspect_camera(params)
            self.assertEqual("Ảnh chụp bên trái bạn. Câu cần trả lời: \"có mấy người\"" in got[0], there)

    async def test_capture_failure_returns_safe_result_without_image(self):
        controller = self.controller()

        def fail(*args, **kwargs):
            raise RuntimeError("camera offline")

        controller._capture_authorized = fail
        params = FakeParams()
        await controller.inspect_camera(params)
        self.send.assert_not_awaited()
        self.assertFalse(params.result_callback.await_args.args[0]["ok"])

    def test_rejects_incomplete_jpeg(self):
        self.assertFalse(_complete(b"not-a-jpeg"))
        self.assertTrue(_complete(b"\xff\xd8ok\xff\xd9"))
        self.assertTrue(_complete(b"\xff\xd8ok\xff\xd9\x00\x00"))

    def test_invalid_capture_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            VisionToolController(network_interface="")
        with self.assertRaises(ValueError):
            VisionToolController(network_interface="eth10", camera_attempts=0)
        with self.assertRaises(ValueError):
            VisionToolController(network_interface="eth10", process_timeout_s=0)

    async def test_which_worker_errors_are_read_again(self):
        """A bad or late frame or a worker that died before the request went out is read again, a timeout once."""
        cases = [("invalid_jpeg", True, False, 3), ("expired", True, False, 3), ("not_ready", False, False, 3),
                 ("timeout", True, True, 2), ("sdk_error", True, True, 1), ("worker_died", True, True, 1),
                 ("protocol_error", True, False, 1), ("cancelled", False, False, 1), ("busy", False, False, 1)]
        for code, sent, retire, reads in cases:
            with self.subTest(code=code):
                controller, asked = self.controller(), []

                def read(*args):
                    asked.append(args)
                    raise CameraWorkerError(code, sent=sent, retire=retire)
                controller._camera_worker = SimpleNamespace(start=lambda: None, read=read, restart_if_failed=lambda: None,
                    warm_timeout_ms=5000)
                params = FakeParams()
                await controller.inspect_camera(params)
                self.assertEqual(len(asked), reads)
                self.send.assert_not_awaited()
                self.assertEqual(params.result_callback.await_args.args[0]["status"], "camera_unavailable")

    async def test_a_timeout_is_read_again_even_with_one_attempt(self):
        controller, asked = VisionToolController(network_interface="eth10", camera_attempts=1), []

        def read(*args):
            asked.append(args)
            raise CameraWorkerError("timeout" if len(asked) == 1 else "invalid_jpeg", sent=True, retire=len(asked) == 1)
        controller._camera_worker = SimpleNamespace(start=lambda: None, read=read, warm_timeout_ms=5000)
        with self.assertRaisesRegex(RuntimeError, "invalid_jpeg"):
            controller._capture_authorized(controller._permit, lease_fd=0, lease_id="l")
        self.assertEqual(len(asked), 2)

    async def test_the_turn_has_an_upper_bound_whatever_the_starts_take(self):
        """Nothing is read once a start took more than one full start plus the read budget."""
        controller, asked = VisionToolController(network_interface="eth10", process_timeout_s=0.05), []
        controller._camera_worker = SimpleNamespace(start=lambda: time.sleep(0.2), read=lambda *a: asked.append(a),
                                                    warm_timeout_ms=50)
        with self.assertRaisesRegex(RuntimeError, "not ready within the time"):
            controller._capture_authorized(controller._permit, lease_fd=0, lease_id="l")
        self.assertEqual(asked, [])

    async def test_a_worker_that_does_not_start_is_asked_for_nothing(self):
        controller, asked = self.controller(), []

        def start():
            raise CameraWorkerError("locked")
        controller._camera_worker = SimpleNamespace(
            start=start, read=lambda *a: asked.append(a), restart_if_failed=lambda: None,
            warm_timeout_ms=5000)
        params = FakeParams()
        await controller.inspect_camera(params)
        self.assertEqual(asked, [])
        self.assertEqual(params.result_callback.await_args.args[0]["status"], "camera_unavailable")



    async def test_inspect_camera_recognizes_known_person_and_syncs_callback(self):
        import tempfile
        from hb_voice.kb002.person_identity import FaceSample, PersonStore
        from hb_voice.vision_tools import CameraCapture

        with tempfile.TemporaryDirectory() as td:
            store = PersonStore(f"{td}/people.json", match_threshold=0.6, margin_threshold=0.1)
            store.import_admin(
                admin_id="k1",
                display_name="Khánh",
                call_name="anh Khánh",
                samples=[FaceSample(faces=1, quality=0.9, vector=[1.0, 0.0, 0.0])],
            )

            class FakeFaceMemory:
                def __init__(self, st):
                    self.store = st
                    self.calls = 0

                async def sample(self, jpeg, purpose):
                    self.calls += 1
                    return FaceSample(faces=1, quality=0.95, vector=[0.99, 0.05, 0.0])

            fake_mem = FakeFaceMemory(store)
            synced = []
            controller = self.controller()
            controller._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=12.0, sha256="a" * 64)
            controller.face_memory = fake_mem
            controller.on_person_seen = lambda m: synced.append(m.call_name)

            params = FakeParams()
            await controller.inspect_camera(params)

            result = params.result_callback.await_args.args[0]
            self.assertEqual(fake_mem.calls, 1)
            self.assertEqual(synced, ["anh Khánh"])
            self.assertEqual(result["recognized_person"], "anh Khánh")
            self.assertEqual(result["addressing"], {"robot_self": "em", "call_user": "anh Khánh"})
            self.assertIn("anh Khánh", result["guidance"])
            self.assertNotIn("0.99", str(result))

    async def test_inspect_camera_skips_when_empty_and_fails_open_with_session_addressing(self):
        import tempfile
        from hb_voice.kb002.person_identity import FaceSample, PersonStore
        from hb_voice.vision_tools import CameraCapture

        with tempfile.TemporaryDirectory() as td:
            empty_store = PersonStore(f"{td}/empty.json")

            class ExplodingFaceMemory:
                def __init__(self, st):
                    self.store = st
                    self.calls = 0

                async def sample(self, jpeg, purpose):
                    self.calls += 1
                    raise RuntimeError("onnx failed")

            mem_empty = ExplodingFaceMemory(empty_store)
            c1 = self.controller()
            c1._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=10.0, sha256="b" * 64)
            c1.face_memory = mem_empty
            p1 = FakeParams()
            await c1.inspect_camera(p1)
            r1 = p1.result_callback.await_args.args[0]
            self.assertEqual(mem_empty.calls, 0)
            self.assertTrue(r1["ok"])
            self.assertNotIn("recognized_person", r1)

            filled_store = PersonStore(f"{td}/filled.json")
            filled_store.import_admin(
                admin_id="k1",
                display_name="Khánh",
                call_name="anh Khánh",
                samples=[FaceSample(faces=1, quality=0.9, vector=[1.0, 0.0, 0.0])],
            )
            mem_err = ExplodingFaceMemory(filled_store)
            c2 = self.controller()
            c2._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=10.0, sha256="c" * 64)
            c2.face_memory = mem_err
            c2.current_person = lambda: ("anh Khánh", "anh", "em")
            p2 = FakeParams()
            await c2.inspect_camera(p2)
            r2 = p2.result_callback.await_args.args[0]
            self.assertEqual(mem_err.calls, 1)
            self.assertTrue(r2["ok"])
            self.assertNotIn("recognized_person", r2)
            self.assertEqual(r2["addressing"], {"robot_self": "em", "call_user": "anh Khánh"})


    async def test_inspect_camera_grounds_zero_people_against_hallucination_and_preserves_spoken_honorific(self):
        import tempfile
        from hb_voice.kb002.person_identity import FaceSample, PersonStore
        from hb_voice.vision_tools import CameraCapture

        with tempfile.TemporaryDirectory() as td:
            store = PersonStore(f"{td}/people.json", match_threshold=0.6, margin_threshold=0.1)
            store.import_admin(
                admin_id="k1",
                display_name="Khánh",
                call_name="anh Khánh",
                samples=[FaceSample(faces=1, quality=0.9, vector=[1.0, 0.0, 0.0])],
            )

            class EmptyFrameFaceMemory:
                def __init__(self, st):
                    self.store = st

                async def sample(self, jpeg, purpose):
                    return FaceSample(faces=0, quality=0.0, vector=None, body_persons=0)

            # Case 1: 0 people + neutral session -> recognized_person=None, people_detected=0, neutral 'mình/bạn'
            c1 = self.controller()
            c1._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=10.0, sha256="d" * 64)
            c1.face_memory = EmptyFrameFaceMemory(store)
            c1.current_person = lambda: (None, "bạn", "mình")
            p1 = FakeParams()
            await c1.inspect_camera(p1)
            r1 = p1.result_callback.await_args.args[0]
            self.assertIsNone(r1["recognized_person"])
            self.assertEqual(r1["people_detected"], 0)
            self.assertIn("0 khuôn mặt, 0 người", r1["guidance"])
            self.assertEqual(r1["addressing"], {"robot_self": "mình", "call_user": "bạn"})

            # Case 2: 0 people + speaker actively spoke "anh/em" -> STILL blocks hallucinating name, YET keeps "em / anh"!
            c2 = self.controller()
            c2._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=10.0, sha256="e" * 64)
            c2.face_memory = EmptyFrameFaceMemory(store)
            c2.current_person = lambda: (None, "anh", "em")
            p2 = FakeParams()
            await c2.inspect_camera(p2)
            r2 = p2.result_callback.await_args.args[0]
            self.assertIsNone(r2["recognized_person"])
            self.assertEqual(r2["people_detected"], 0)
            self.assertEqual(r2["addressing"], {"robot_self": "em", "call_user": "anh"})

if __name__ == "__main__":
    unittest.main()
