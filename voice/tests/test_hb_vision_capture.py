"""Camera ownership when a capture is slow, stuck, cancelled or contended."""
import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from hb_voice.camera_consent import CameraConsent
from hb_voice.vision_tools import CameraCapture, VisionToolController


def frame(name):
    return CameraCapture(jpeg=b"\xff\xd8" + name.encode() + b"\xff\xd9", elapsed_ms=1.0, sha256=name)


def params():
    """`send` gets the image of this call: the coordinator double below finds it on the callback."""
    result = AsyncMock()
    return SimpleNamespace(send=result.send, tool_call_id="call", result_callback=result)


class FakeReply:
    """Stands for VisionReplyCoordinator, with its check that the turn is still the current one."""

    def invalidate_turn(self, turn_id):
        pass

    def cancelled(self, call_id):
        pass

    async def abandon(self, *, call_id, result_callback):
        await result_callback({"ok": False, "status": "turn_over"})

    async def complete_image_call(self, *, turn_id, call_id, permit, image_item, result, result_callback):
        if not permit.valid:
            await self.abandon(call_id=call_id, result_callback=result_callback)
            return
        await result_callback.send(image_item)
        await result_callback(result)


class Worker:
    """A camera worker that only takes a read through the permit, as CameraWorkerClient does."""

    warm_timeout_ms = 5000

    def __init__(self, stop=lambda: None):
        self.opened, self.stop = 0, stop

    def start(self):
        pass

    def restart_if_failed(self):
        pass

    def read(self, permit, lease_fd, lease_id, turn_id, deadline_ns):
        self.stop()

        def dispatch():
            self.opened += 1
        permit.authorize_read(dispatch)
        return SimpleNamespace(jpeg=b"\xff\xd8x\xff\xd9", sha256="0" * 64, rpc_ms=1.0, ipc_ms=1.0)


class SlowCamera:
    """Counts captures that overlap; each one ends only when released."""

    def __init__(self):
        self.active = self.peak = self.count = 0
        self.release = threading.Event()
        self.guard = threading.Lock()

    def __call__(self, *args, **kwargs):
        with self.guard:
            self.count += 1
            number = self.count
            self.active += 1
            self.peak = max(self.peak, self.active)
        self.release.wait(5)
        with self.guard:
            self.active -= 1
        return frame("f%d" % number)


class CaptureOwnershipTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.camera = SlowCamera()
        self.vision = VisionToolController(network_interface="offline")
        self.vision.reply = FakeReply()
        self.vision._capture_authorized = self.camera
        self.addCleanup(self.camera.release.set)

    async def started(self, count):
        for _ in range(200):
            if self.camera.count >= count:
                return
            await asyncio.sleep(0.005)
        self.fail("capture did not start")

    async def cancel(self, call):
        call.cancel()
        began = time.monotonic()
        await asyncio.wait({call}, timeout=1)
        self.assertTrue(call.cancelled())
        self.assertLess(time.monotonic() - began, 0.2)  # a barge-in never waits for the camera

    async def test_cancelled_capture_keeps_the_camera_until_it_really_ends(self):
        first, second = params(), params()
        call = asyncio.create_task(self.vision.inspect_camera(first))
        await self.started(1)
        await self.cancel(call)
        following = asyncio.create_task(self.vision.inspect_camera(second))
        await asyncio.sleep(0.05)
        self.assertEqual(self.camera.count, 1)
        self.camera.release.set()
        await asyncio.wait_for(following, 2)
        self.assertEqual(self.camera.peak, 1)
        first.send.assert_not_awaited()
        image = second.send.await_args.args[0].content[0].image_url
        import base64
        self.assertIn(b"f2", base64.b64decode(image.split(",")[1]))

    async def test_a_waiting_capture_never_starts_after_the_turn_is_stopped(self):
        for stop in ("revoke", "open_turn"):
            for overlay in (False, True):
                with self.subTest(stop=stop, overlay=overlay):
                    self.setUp()
                    if overlay:  # the assistant replaces this method, without a lock of ours
                        self.vision._capture_serialized = lambda: asyncio.to_thread(self.vision._capture_authorized)
                    consent = CameraConsent.for_controller(self.vision)
                    abandoned = asyncio.create_task(self.vision.inspect_camera(params()))
                    await self.started(1)
                    await self.cancel(abandoned)
                    consent.open_turn()
                    call = params()
                    waiting = asyncio.create_task(self.vision.inspect_camera(call))  # waits for the camera
                    await asyncio.sleep(0.02)
                    getattr(consent, stop)()
                    self.camera.release.set()
                    await asyncio.sleep(0.1)
                    self.assertEqual(self.camera.count, 1)
                    call.send.assert_not_awaited()
                    await asyncio.wait_for(waiting, 1)  # the tool still ends, so nothing hangs
                    self.assertEqual(call.result_callback.await_args.args[0]["status"], "turn_over")
                    after = params()
                    await asyncio.wait_for(self.vision.inspect_camera(after), 1)
                    self.assertEqual(after.result_callback.await_args.args[0]["status"], "image_attached")

    async def test_a_picture_taken_when_the_turn_is_stopped_is_not_sent(self):
        consent = CameraConsent.for_controller(self.vision)
        call = params()
        running = asyncio.create_task(self.vision.inspect_camera(call))
        await self.started(1)
        consent.revoke()
        self.camera.release.set()
        await asyncio.wait_for(running, 1)
        call.send.assert_not_awaited()

    async def test_no_stop_fits_between_the_last_check_and_the_camera(self):
        vision, call = VisionToolController(network_interface="offline"), params()
        vision.reply = FakeReply()
        vision._camera_worker = worker = Worker(stop=vision.stop_captures)  # after our check, before the request
        await vision.inspect_camera(call)
        self.assertEqual(worker.opened, 0)
        call.send.assert_not_awaited()

    async def test_a_stop_never_waits_for_a_camera_that_hangs_while_starting(self):
        from hb_voice import vision_tools
        permit, inside, release = vision_tools._Permit(), threading.Event(), threading.Event()

        def hang():
            inside.set()
            release.wait(5)
        starting = threading.Thread(target=permit.authorize_read, args=(hang,))
        starting.start()
        inside.wait(1)
        began = time.monotonic()
        permit.revoke()
        self.assertLess(time.monotonic() - began, 0.5)
        release.set()
        starting.join(1)
        with self.assertRaises(vision_tools.CaptureStopped):
            permit.authorize_read(lambda: self.fail("dispatched after the stop"))

    async def test_a_stop_after_the_capture_or_before_a_retry_sends_nothing(self):
        loop = asyncio.get_running_loop()
        for broken in (False, True):
            with self.subTest(broken=broken):
                self.setUp()
                consent, shots, call = CameraConsent.for_controller(self.vision), [], params()

                def shoot(*args, **kwargs):
                    shots.append(1)
                    time.sleep(0.01)  # an instant camera would be sent before any stop can arrive
                    loop.call_soon_threadsafe(consent.revoke)  # lands before the result does
                    if broken:
                        raise OSError("camera failed")
                    return frame("late")
                self.vision._capture_authorized = shoot
                running = asyncio.create_task(self.vision.inspect_camera(call))
                await asyncio.wait_for(running, 1)
                self.assertEqual(len(shots), 1)
                call.send.assert_not_awaited()

    async def test_a_stop_while_the_assistant_admits_the_capture_keeps_the_camera_closed(self):
        from hb_voice import vision_tools
        for stopped in (True, False):
            vision, worker = VisionToolController(network_interface="offline"), Worker()
            vision.reply, vision._camera_worker = FakeReply(), worker
            consent, admitted, call = CameraConsent.for_controller(vision), asyncio.Event(), params()

            async def overlay_capture():  # as in assistant/runtime/r1_assistant/voice.py
                await admitted.wait()
                return await asyncio.create_task(asyncio.to_thread(
                    vision._capture_authorized, vision_tools._PERMIT.get(), lease_fd=0, lease_id="l"))
            vision._capture_serialized = overlay_capture
            running = asyncio.create_task(vision.inspect_camera(call))
            await asyncio.sleep(0.02)
            if stopped:
                consent.revoke()
            admitted.set()
            await asyncio.wait_for(running, 5)
            self.assertEqual(worker.opened, 0 if stopped else 1)

    async def test_a_stop_while_the_assistant_gate_waits_sends_nothing(self):
        from pipecat.adapters.schemas.function_schema import FunctionSchema
        for stop in (None, "revoke", "open_turn"):
            with self.subTest(stop=stop):
                self.setUp()
                self.camera.release.set()
                waiting = asyncio.Event()
                consent, call = CameraConsent.for_controller(self.vision), params()

                async def overlay_gate(call_params):  # gated() in the overlay waits for its own transcript
                    await waiting.wait()
                    await self.vision.inspect_camera(call_params)
                tool = consent.gate([FunctionSchema("inspect_camera", "d", {}, [], handler=overlay_gate)])[0]
                consent.open_turn()
                consent.observe("Bạn thấy gì?", "a")
                running = asyncio.create_task(tool.handler(call))
                await asyncio.sleep(0.02)
                if stop:
                    getattr(consent, stop)()
                waiting.set()
                await asyncio.wait_for(running, 1)
                self.assertEqual(self.camera.count, 0 if stop else 1)
                self.assertEqual(call.send.await_count, 0 if stop else 1)

    async def test_busy_camera_reports_unavailable_and_recovers(self):
        def busy(*args, **kwargs):
            raise BlockingIOError("camera lease is taken")
        self.vision._capture_authorized = busy
        first = params()
        await self.vision.inspect_camera(first)
        self.assertEqual(first.result_callback.await_args.args[0]["status"], "camera_unavailable")
        first.send.assert_not_awaited()
        self.vision._capture_authorized = lambda *a, **k: frame("ok")
        second = params()
        await self.vision.inspect_camera(second)
        self.assertEqual(second.result_callback.await_args.args[0]["status"], "image_attached")


if __name__ == "__main__":
    unittest.main()
