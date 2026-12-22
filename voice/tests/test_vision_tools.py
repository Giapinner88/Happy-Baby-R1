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
        """Only a bad or late frame, or a worker that died before the request went out, is worth another read."""
        cases = [("invalid_jpeg", True, False, 3), ("expired", True, False, 3), ("not_ready", False, False, 3),
                 ("timeout", True, True, 1), ("sdk_error", True, True, 1), ("worker_died", True, True, 1),
                 ("protocol_error", True, False, 1), ("cancelled", False, False, 1), ("busy", False, False, 1)]
        for code, sent, retire, reads in cases:
            with self.subTest(code=code):
                controller, asked = self.controller(), []

                def read(*args):
                    asked.append(args)
                    raise CameraWorkerError(code, sent=sent, retire=retire)
                controller._camera_worker = SimpleNamespace(start=lambda: None, read=read, restart_if_failed=lambda: None)
                params = FakeParams()
                await controller.inspect_camera(params)
                self.assertEqual(len(asked), reads)
                self.send.assert_not_awaited()
                self.assertEqual(params.result_callback.await_args.args[0]["status"], "camera_unavailable")

    async def test_a_worker_that_does_not_start_is_asked_for_nothing(self):
        controller, asked = self.controller(), []

        def start():
            raise CameraWorkerError("locked")
        controller._camera_worker = SimpleNamespace(
            start=start, read=lambda *a: asked.append(a), restart_if_failed=lambda: None)
        params = FakeParams()
        await controller.inspect_camera(params)
        self.assertEqual(asked, [])
        self.assertEqual(params.result_callback.await_args.args[0]["status"], "camera_unavailable")


if __name__ == "__main__":
    unittest.main()
