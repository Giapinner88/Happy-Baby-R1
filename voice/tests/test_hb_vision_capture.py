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
