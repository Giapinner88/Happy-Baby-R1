"""Camera ownership when a capture is slow, stuck, cancelled or contended."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from hb_voice.camera_consent import CameraConsent
from hb_voice.vision_tools import CameraCapture, VisionToolController


def frame(name):
    return CameraCapture(jpeg=b"\xff\xd8" + name.encode() + b"\xff\xd9", elapsed_ms=1.0, sha256=name)


def params():
    return SimpleNamespace(llm=SimpleNamespace(send_client_event=AsyncMock()), result_callback=AsyncMock())


class SlowCamera:
    """Counts captures that overlap; each one ends only when released."""

    def __init__(self):
        self.active = self.peak = self.count = 0
        self.release = threading.Event()
        self.guard = threading.Lock()

    def __call__(self):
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
        self.vision._capture_frame = self.camera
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
        for prefetched in (False, True):
            with self.subTest(prefetched=prefetched):
                self.setUp()
                first, second = params(), params()
                if prefetched:
                    self.vision.prefetch()
                call = asyncio.create_task(self.vision.inspect_camera(first))
                await self.started(1)
                await self.cancel(call)
                self.vision.discard_prefetch()
                following = asyncio.create_task(self.vision.inspect_camera(second))
                await asyncio.sleep(0.05)
                self.assertEqual(self.camera.count, 1)
                self.camera.release.set()
                await asyncio.wait_for(following, 2)
                self.assertEqual(self.camera.peak, 1)
                first.llm.send_client_event.assert_not_awaited()
                image = second.llm.send_client_event.await_args.args[0].item.content[0].image_url
                import base64
                self.assertIn(b"f2", base64.b64decode(image.split(",")[1]))

    async def test_a_waiting_capture_never_starts_after_the_turn_is_stopped(self):
        for stop in ("revoke", "open_turn"):
            for by_tool, overlay in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(stop=stop, by_tool=by_tool, overlay=overlay):
                    self.setUp()
                    if overlay:  # the assistant replaces this method, without a lock of ours
                        self.vision._capture_serialized = lambda: asyncio.to_thread(self.vision._capture_frame)
                    consent = CameraConsent.for_controller(self.vision)
                    abandoned = asyncio.create_task(self.vision.inspect_camera(params()))
                    await self.started(1)
                    await self.cancel(abandoned)
                    consent.open_turn()
                    self.vision.prefetch()  # waits for the camera
                    call, waiting = params(), None
                    if by_tool:
                        waiting = asyncio.create_task(self.vision.inspect_camera(call))
                        await asyncio.sleep(0.02)
                    getattr(consent, stop)()
                    self.camera.release.set()
                    await asyncio.sleep(0.1)
                    self.assertEqual(self.camera.count, 1)
                    call.llm.send_client_event.assert_not_awaited()
                    if waiting:  # the tool still answers, so the reply does not hang
                        await asyncio.wait_for(waiting, 1)
                        self.assertEqual(call.result_callback.await_args.args[0]["status"], "camera_unavailable")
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
        call.llm.send_client_event.assert_not_awaited()

    async def test_no_stop_fits_between_the_last_check_and_the_camera(self):
        from hb_voice import vision_tools
        with tempfile.TemporaryDirectory() as root:
            opened, probe = Path(root) / "opened", Path(root) / "probe.py"
            probe.write_text("open(%r, 'w').close()\n" % str(opened))
            vision = VisionToolController(network_interface="offline", camera_probe=probe,
                                          python_executable=Path(sys.executable))
            real, call = tempfile.TemporaryDirectory, params()

            def stop_late(*args, **kwargs):  # runs after the first check, just before the process starts
                vision.stop_captures()
                return real(*args, **kwargs)
            with patch.object(vision_tools.tempfile, "TemporaryDirectory", stop_late):
                await vision.inspect_camera(call)
            self.assertFalse(opened.exists())
            call.llm.send_client_event.assert_not_awaited()

    async def test_a_stop_never_waits_for_a_camera_that_hangs_while_starting(self):
        from hb_voice import vision_tools
        permit, inside, release = vision_tools._Permit(), threading.Event(), threading.Event()

        def hang(*args, **kwargs):
            inside.set()
            release.wait(5)
        with patch.object(vision_tools.subprocess, "Popen", hang):
            starting = threading.Thread(target=permit.open)
            starting.start()
            inside.wait(1)
            began = time.monotonic()
            permit.revoke()
            self.assertLess(time.monotonic() - began, 0.5)
            release.set()
            starting.join(1)
        with self.assertRaises(vision_tools.CaptureStopped):
            permit.open()

    async def test_a_stop_after_the_capture_or_before_a_retry_sends_nothing(self):
        loop = asyncio.get_running_loop()
        for broken in (False, True):
            with self.subTest(broken=broken):
                self.setUp()
                consent, shots, call = CameraConsent.for_controller(self.vision), [], params()

                def shoot():
                    shots.append(1)
                    time.sleep(0.01)  # an instant camera would be sent before any stop can arrive
                    loop.call_soon_threadsafe(consent.revoke)  # lands before the result does
                    if broken:
                        raise OSError("probe failed")
                    return frame("late")
                self.vision._capture_frame = shoot
                self.vision.prefetch()
                running = asyncio.create_task(self.vision.inspect_camera(call))
                await asyncio.wait_for(running, 1)
                self.assertEqual(len(shots), 1)
                call.llm.send_client_event.assert_not_awaited()

    async def test_a_stop_while_the_assistant_admits_the_capture_keeps_the_camera_closed(self):
        with tempfile.TemporaryDirectory() as root:
            opened, probe = Path(root) / "opened", Path(root) / "probe.py"
            probe.write_text("open(%r, 'w').close()\n" % str(opened))
            for stopped in (True, False):
                vision = VisionToolController(network_interface="offline", camera_probe=probe,
                                              python_executable=Path(sys.executable))
                consent, admitted, call = CameraConsent.for_controller(vision), asyncio.Event(), params()

                async def overlay_capture():  # as in assistant/runtime/r1_assistant/voice.py
                    await admitted.wait()
                    return await asyncio.create_task(asyncio.to_thread(vision._capture_frame))
                vision._capture_serialized = overlay_capture
                running = asyncio.create_task(vision.inspect_camera(call))
                await asyncio.sleep(0.02)
                if stopped:
                    consent.revoke()
                admitted.set()
                await asyncio.wait_for(running, 5)
                self.assertEqual(opened.exists(), not stopped)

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
                self.assertEqual(call.llm.send_client_event.await_count, 0 if stop else 1)

    async def test_the_end_of_a_reply_does_not_drop_a_running_tool_call(self):
        call = params()
        self.vision.prefetch()
        running = asyncio.create_task(self.vision.inspect_camera(call))
        await self.started(1)
        self.vision.discard_prefetch()
        self.camera.release.set()
        await asyncio.wait_for(running, 1)
        self.assertEqual(call.result_callback.await_args.args[0]["status"], "image_attached")

    async def test_busy_camera_reports_unavailable_and_recovers(self):
        def busy():
            raise BlockingIOError("camera lease is taken")
        self.vision._capture_frame = busy
        first = params()
        await self.vision.inspect_camera(first)
        self.assertEqual(first.result_callback.await_args.args[0]["status"], "camera_unavailable")
        first.llm.send_client_event.assert_not_awaited()
        self.vision._capture_frame = lambda: frame("ok")
        second = params()
        await self.vision.inspect_camera(second)
        self.assertEqual(second.result_callback.await_args.args[0]["status"], "image_attached")


class ProbeProcessTest(unittest.IsolatedAsyncioTestCase):
    """A real child process standing in for the camera probe."""

    async def shoot(self, body, timeout=5.0):
        with tempfile.TemporaryDirectory() as root:
            probe, temp = Path(root) / "probe.py", Path(root) / "tmp"
            temp.mkdir()
            probe.write_text("import sys,os,time\nout=sys.argv[sys.argv.index('--save-dir')+1]\n" + body)
            vision = VisionToolController(
                network_interface="offline", camera_probe=probe,
                python_executable=Path(sys.executable), process_timeout_s=timeout)
            call = params()
            began = time.monotonic()
            with patch.object(tempfile, "tempdir", str(temp)):
                await vision.inspect_camera(call)
            self.assertEqual(os.listdir(temp), [])
            self.assertFalse(vision._capture_lock.locked())
            return call.result_callback.await_args.args[0]["status"], time.monotonic() - began

    async def test_outcomes_leave_no_file_or_lock_behind(self):
        jpeg = "open(out+'/a.jpg','wb').write(b'\\xff\\xd8x\\xff\\xd9')\n"
        cases = {
            "ok": (jpeg, "image_attached"),
            "exit code": (jpeg + "sys.exit(3)\n", "camera_unavailable"),
            "no file": ("", "camera_unavailable"),
            "truncated": ("open(out+'/a.jpg','wb').write(b'\\xff\\xd8x')\n", "camera_unavailable"),
        }
        for name, (body, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual((await self.shoot(body))[0], expected)

    async def test_stuck_probe_is_killed_at_the_deadline(self):
        status, elapsed = await self.shoot("time.sleep(30)\n", timeout=0.4)
        self.assertEqual(status, "camera_unavailable")
        self.assertLess(elapsed, 3)


if __name__ == "__main__":
    unittest.main()
