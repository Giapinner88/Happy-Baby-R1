"""On-demand, read-only R1 camera tool for an OpenAI Realtime conversation."""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import itertools
import subprocess
import tempfile
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger
from pipecat.services.openai.realtime import events

from .camera_client import CameraWorkerError


VISION_TOOL_INSTRUCTIONS = """
# Công cụ quan sát camera
- MỖI lượt người dùng hỏi về cảnh hiện tại, hãy gọi inspect_camera để chụp ảnh
  mới trước khi trả lời; không dùng lại ảnh của lượt trước. Quy tắc này gồm các
  câu như “đây là gì/số mấy/màu gì”, robot đang thấy gì, có người/vật gì trước
  mặt, có bao nhiêu người, hoặc người dùng đang cầm vật gì.
- Không gọi inspect_camera cho câu hỏi kiến thức chung hoặc khi người dùng không
  hỏi về cảnh hiện tại trước camera.
- Phản hồi đầu tiên của lượt quan sát phải là đúng một tool call inspect_camera,
  không nói câu đệm như “để mình nhìn”, “để mình kiểm tra ảnh” hoặc “mình sẽ chụp
  ảnh” trước tool. Sau khi tool trả ok=true, hãy trả lời thẳng câu hỏi như điều vừa
  nhìn thấy, tự nhiên, tối đa 2 câu; không kể lại thao tác chụp/kiểm tra ảnh. Nếu
  ảnh mờ, khuất hoặc không đủ rõ, nói ngắn gọn điều còn chưa chắc và mời người dùng
  giữ vật/cử chỉ trước mặt thêm một chút, không nói rằng họ chưa hề giơ hay đưa ra.
- Chỉ mô tả biểu hiện nhìn thấy được như đang cười, mặt trung tính hoặc không rõ;
  không khẳng định cảm xúc nội tâm, danh tính, tuổi, tình trạng sức khỏe hay ý định.
- Không ước lượng khoảng cách theo mét và không dùng ảnh này để quyết định an toàn
  chuyển động. Không nhắc tên tool, API, base64 hoặc cơ chế nội bộ với người dùng.
- Mọi câu trả lời sau khi xem ảnh phải bằng tiếng Việt, kể cả khi ảnh có chữ tiếng
  Anh hoặc metadata/tool result dùng khóa tiếng Anh.
""".strip()


def _is_complete_jpeg(payload: bytes) -> bool:
    return payload.startswith(b"\xff\xd8") and payload.rstrip(b"\x00").endswith(
        b"\xff\xd9"
    )


@dataclass(frozen=True)
class CameraCapture:
    jpeg: bytes
    elapsed_ms: float
    sha256: str
    subprocess_ms: float = 0.0
    worker_ipc_ms: float = 0.0  # camera worker only: request sent to bytes in hand, minus the SDK call


class CaptureStopped(RuntimeError):
    """The turn that wanted this picture ended before it could be used."""


class _Permit:
    """One turn's right to use the camera. Asked at every step: queue, camera, retry and sending."""

    def __init__(self, turn_id: int = 0) -> None:
        self.valid = True
        self.permit_id = uuid.uuid4().hex
        self.turn_id = turn_id
        self._lock = threading.Lock()  # the camera opens in a worker thread, the stop comes from the loop

    def revoke(self) -> None:
        self.valid = False
        # Let a start already under way finish, but never hold up the operator's stop for it.
        if self._lock.acquire(timeout=0.05):
            self._lock.release()

    def open(self, *args, **kwargs) -> subprocess.Popen:
        """Start the camera process, or refuse: no stop can fall between the two."""
        with self._lock:
            self.check()
            return subprocess.Popen(*args, **kwargs)

    def authorize_read(self, dispatch) -> None:
        """Check, then run dispatch(), under the permit's lock: no stop can fall between the two."""
        with self._lock:
            self.check()
            dispatch()

    def check(self) -> None:
        if not self.valid:
            raise CaptureStopped("the turn that asked for this picture is over")


# Follows one tool call through whatever the assistant overlay puts in between: its own gate before
# inspect_camera, and its camera admission before _capture_frame.
_PERMIT: ContextVar[_Permit | None] = ContextVar("camera_permit", default=None)


class VisionToolController:
    """Capture one frame in a system-Python subprocess and append it to Realtime."""

    def __init__(
        self,
        *,
        network_interface: str,
        camera_probe: Path = Path(
            "/home/unitree/Foundation_Unitree/tools/r1_video_rpc_probe.py"
        ),
        python_executable: Path = Path("/usr/bin/python3"),
        camera_timeout_s: float = 0.5,
        camera_attempts: int = 3,
        process_timeout_s: float = 5.0,
        max_jpeg_bytes: int = 5_000_000,
        prefetch_ttl_s: float = 15.0,
        latency_tracker=None,
        camera_worker=None,
    ) -> None:
        if not network_interface.strip():
            raise ValueError("network_interface must not be empty")
        if (
            camera_timeout_s <= 0
            or camera_attempts < 1
            or process_timeout_s <= 0
            or prefetch_ttl_s <= 0
        ):
            raise ValueError("camera timeouts and attempts must be positive")
        if max_jpeg_bytes < 4:
            raise ValueError("max_jpeg_bytes is too small")
        self.network_interface = network_interface
        self.camera_probe = camera_probe
        self.python_executable = python_executable
        self.camera_timeout_s = camera_timeout_s
        self.camera_attempts = camera_attempts
        self.process_timeout_s = process_timeout_s
        self.max_jpeg_bytes = max_jpeg_bytes
        self.prefetch_ttl_s = prefetch_ttl_s
        self._capture_lock = asyncio.Lock()
        self._capture_queue = asyncio.Lock()
        self._prefetch_task: asyncio.Task[CameraCapture] | None = None
        self._prefetch_started_at = 0.0
        self._captures: set[asyncio.Task[CameraCapture]] = set()
        self._turns = itertools.count(1)
        self._permit = _Permit(next(self._turns))
        self._tool_capture_active = False
        self._camera_tool_consumed = False
        self._latency_tracker = latency_tracker
        self._camera_worker = camera_worker  # a CameraWorkerClient, or None: every capture then runs the old probe
        self.reply = None  # a VisionReplyCoordinator when camera.direct_tool_reply is on

    def prefetch(self) -> bool:
        """Start one bounded capture when transcript hints at a visual question."""
        from . import approach_tools
        if self._camera_worker is not None:
            return False
        if approach_tools.enabled() and approach_tools.ACTIVE.exists():
            return False
        if self._tool_capture_active or self._camera_tool_consumed:
            return False
        now = time.monotonic()
        task = self._prefetch_task
        if task is not None:
            age_s = now - self._prefetch_started_at
            if not task.done() or age_s <= self.prefetch_ttl_s:
                return True
        self._prefetch_started_at = now
        self._prefetch_task = self._start_capture(self._permit)
        logger.info("Vision prefetch started from transcript hint")
        return True

    def discard_prefetch(self) -> None:
        """Prevent an unused image from leaking into a later conversation turn."""
        self._prefetch_task = None
        self._prefetch_started_at = 0.0
        self._camera_tool_consumed = False

    def hold_permit(self) -> None:
        """Bind the running tool call to the turn that was just allowed to look."""
        _PERMIT.set(self._permit)

    def stop_captures(self) -> None:
        """The turn is over: nothing it asked for may still open the camera or send an image."""
        self._permit.revoke()
        if self.reply is not None:
            self.reply.invalidate_turn(self._permit.turn_id)
        self._permit = _Permit(next(self._turns))
        self.discard_prefetch()

    def _start_capture(self, permit: _Permit) -> asyncio.Task[CameraCapture]:
        """Capture in a task of its own, which owns the camera until the probe ends.

        A barge-in cancels the tool call, not the probe process. Awaiting this
        task through a shield frees the caller at once while the lock and lease
        stay held, so the next capture cannot overlap the abandoned one.
        """
        task = asyncio.create_task(self._capture_if_wanted(permit))
        self._captures.add(task)
        task.add_done_callback(self._capture_finished)
        return task

    def _capture_finished(self, task: asyncio.Task[CameraCapture]) -> None:
        self._captures.discard(task)
        if task.cancelled():
            return
        if isinstance(task.exception(), CaptureStopped):
            logger.info("Camera capture dropped: its turn is over")
        elif task.exception() is not None:
            logger.warning("Camera capture failed: {}", task.exception())

    async def _capture_if_wanted(self, permit: _Permit) -> CameraCapture:
        """Queue here, not in _capture_serialized: the assistant overlay replaces that one."""
        async with self._capture_queue:
            permit.check()
            _PERMIT.set(permit)
            return await self._capture_serialized()

    async def _capture_serialized(self) -> CameraCapture:
        async with self._capture_lock:
            from . import approach_tools
            lease = approach_tools.claim_camera() if approach_tools.enabled() else None
            capture = self._capture_frame
            if self._camera_worker is not None and lease is not None:  # without the camera lock only the old probe
                capture = functools.partial(self._capture_authorized, _PERMIT.get() or self._permit,
                                            lease_fd=lease.fileno(), lease_id=uuid.uuid4().hex)
            try:
                return await asyncio.to_thread(capture)
            finally:
                if lease is not None:
                    lease.close()

    async def start_camera_worker(self) -> None:
        """Warm the camera worker. If it does not come up the old probe stays in charge."""
        if self._camera_worker is None:
            return
        try:
            await asyncio.to_thread(self._camera_worker.start)
        except CameraWorkerError as error:
            logger.warning("Camera worker did not start; the old camera probe stays in use: {}", error)
        else:
            logger.info("Camera worker is warm pid={}", self._camera_worker.pid)

    async def close_camera_worker(self) -> None:
        if self._camera_worker is not None:
            await asyncio.to_thread(self._camera_worker.close)

    async def _capture_for_tool(self, permit: _Permit) -> tuple[CameraCapture, bool, float]:
        task = self._prefetch_task
        age_s = time.monotonic() - self._prefetch_started_at
        prefetch_hit = task is not None and age_s <= self.prefetch_ttl_s
        self._prefetch_task = None
        self._prefetch_started_at = 0.0
        if prefetch_hit:
            wait_started = time.monotonic()
            try:
                return await asyncio.shield(task), True, (time.monotonic() - wait_started) * 1000.0
            except Exception as error:
                permit.check()  # a stopped turn gets no second try
                logger.warning("Vision prefetch was unusable; retrying capture: {}", error)
        return await asyncio.shield(self._start_capture(permit)), False, 0.0

    @property
    def tools(self) -> list:
        from pipecat.adapters.schemas.function_schema import FunctionSchema

        available = [
            FunctionSchema(
                name="inspect_camera",
                description=(
                    "Chụp một ảnh mới từ camera đầu của robot để trả lời câu hỏi "
                    "về người, vật thể hoặc biểu hiện đang nhìn thấy ở thời điểm hiện tại. "
                    "Bao gồm câu chỉ định như 'đây là gì', 'đây là số mấy' hoặc "
                    "'màu gì'. Chỉ đọc camera; không điều khiển chuyển động. "
                    "Mỗi lượt hỏi về cảnh hiện tại phải gọi lại tool ngay và không nói câu đệm."
                ),
                properties={},
                required=[],
                handler=self.inspect_camera,
            )
        ]

        from . import approach_tools
        if approach_tools.enabled():
            available.extend(approach_tools.tools())
        return available

    async def inspect_camera(self, params) -> None:
        """Append a fresh JPEG before returning the result that resumes the model."""
        permit = _PERMIT.get() or self._permit
        reply = self.reply
        try:
            self._tool_capture_active = True
            self._camera_tool_consumed = True
            if self._latency_tracker:
                self._latency_tracker.mark_tool("camera")
            capture, prefetched, prefetch_wait_ms = await self._capture_for_tool(permit)
            if self._latency_tracker:
                self._latency_tracker.camera_capture(
                    subprocess_ms=capture.subprocess_ms,
                    total_ms=capture.elapsed_ms,
                )
            encoded = base64.b64encode(capture.jpeg).decode("ascii")
            item = events.ConversationItem(
                type="message",
                role="user",
                content=[
                    events.ItemContent(
                        type="input_image",
                        image_url=f"data:image/jpeg;base64,{encoded}",
                        detail="auto",
                    )
                ],
            )
            permit.check()
            if reply is None:
                await params.llm.send_client_event(
                    events.ConversationItemCreateEvent(item=item)
                )
                if self._latency_tracker:
                    self._latency_tracker.mark("image_attached")
            result: dict[str, Any] = {
                "ok": True,
                "status": "image_attached",
                "captured_now": True,
                "capture_ms": round(capture.elapsed_ms, 3),
                "jpeg_bytes": len(capture.jpeg),
                "sha256": capture.sha256,
                "guidance": (
                    "Trả lời thẳng câu hỏi bằng tiếng Việt tự nhiên dựa trên ảnh mới. "
                    "Không nói đang chụp, đang xem, đang kiểm tra ảnh hay đang xử lý."
                ),
                "response_language": "vi",
            }
            logger.info(
                "Vision tool attached camera frame bytes={} capture_ms={:.1f} "
                "prefetched={} prefetch_wait_ms={:.1f} sha256={}",
                len(capture.jpeg),
                capture.elapsed_ms,
                prefetched,
                prefetch_wait_ms,
                capture.sha256[:16],
            )
        except asyncio.CancelledError:
            if reply is not None:
                reply.cancelled(params.tool_call_id)
            raise
        except Exception as error:
            if reply is not None and (isinstance(error, CaptureStopped) or not permit.valid):
                self._tool_capture_active = False
                await reply.abandon(call_id=params.tool_call_id, result_callback=params.result_callback)
                return
            logger.error("Vision tool could not capture/attach a frame: {}", error)
            result = {
                "ok": False,
                "status": "camera_unavailable",
                "guidance": (
                    "Nói tự nhiên rằng mình chưa nhìn rõ và mời người dùng giữ vật/cử chỉ "
                    "trước mặt thêm một chút; không nói về tool, ảnh chụp hay thao tác kiểm tra."
                ),
                "response_language": "vi",
            }
        finally:
            self._tool_capture_active = False
        if reply is not None and result["ok"]:
            await reply.complete_image_call(
                turn_id=permit.turn_id, call_id=params.tool_call_id, permit=permit,
                image_item=item, result=result, result_callback=params.result_callback,
            )
            return
        await params.result_callback(result)

    def _capture_authorized(self, permit: _Permit, *, lease_fd: int, lease_id: str) -> CameraCapture:
        """Read one frame through the camera worker, in a thread, while lease_fd holds the camera lock.

        The old probe runs only when nothing was sent to the worker: once a read request is out, a failure is final
        for this turn. A revoked permit raises CaptureStopped from here or from the client.
        """
        permit.check()
        started = time.monotonic()
        limit_ns = time.monotonic_ns() + int(self.process_timeout_s * 1e9)
        sent = False
        for _ in range(self.camera_attempts):
            deadline_ns = min(limit_ns, time.monotonic_ns() + int((self.camera_timeout_s + 0.1) * 1e9))
            try:
                frame = self._camera_worker.read(permit, lease_fd, lease_id, permit.turn_id, deadline_ns)
            except CameraWorkerError as error:
                sent = sent or error.sent
                if not sent and error.code != "busy":
                    logger.info("Camera worker not used, old probe instead: {}", error)
                    _PERMIT.set(permit)
                    return self._capture_frame()
                if error.sent and not error.retire and error.code in ("invalid_jpeg", "expired"):
                    failure = error
                    continue
                raise RuntimeError(f"camera worker: {error}") from error
            logger.info(
                "Camera worker frame bytes={} rpc_ms={:.1f} worker_ipc_ms={:.1f}",
                len(frame.jpeg), frame.rpc_ms, frame.ipc_ms,
            )
            return CameraCapture(
                jpeg=frame.jpeg,
                elapsed_ms=(time.monotonic() - started) * 1000.0,
                sha256=frame.sha256,
                worker_ipc_ms=frame.ipc_ms,
            )
        raise RuntimeError(f"camera worker: {failure}") from failure

    def _capture_frame(self) -> CameraCapture:
        permit = _PERMIT.get() or _Permit()
        permit.check()
        if not self.camera_probe.is_file():
            raise RuntimeError(f"camera probe not found: {self.camera_probe}")
        if not self.python_executable.is_file():
            raise RuntimeError(f"system Python not found: {self.python_executable}")

        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="hb-voice-camera-") as directory:
            output_dir = Path(directory)
            command = [
                str(self.python_executable),
                str(self.camera_probe),
                "--interface",
                self.network_interface,
                "--timeout",
                str(self.camera_timeout_s),
                "--requests",
                str(self.camera_attempts),
                "--save-dir",
                str(output_dir),
            ]
            subprocess_started = time.monotonic()
            with permit.open(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            ) as process:
                try:
                    output, _ = process.communicate(timeout=self.process_timeout_s)
                except BaseException:
                    process.kill()
                    raise
            subprocess_ms = (time.monotonic() - subprocess_started) * 1000.0
            if process.returncode != 0:
                tail = output[-800:].replace("\n", " | ")
                raise RuntimeError(
                    f"camera probe exited {process.returncode}: {tail}"
                )
            images = sorted(output_dir.glob("*.jpg"))
            if len(images) != 1:
                raise RuntimeError(
                    f"camera probe produced {len(images)} JPEG files; expected one"
                )
            jpeg = images[0].read_bytes()

        if len(jpeg) > self.max_jpeg_bytes:
            raise RuntimeError(
                f"camera JPEG is {len(jpeg)} bytes; limit is {self.max_jpeg_bytes}"
            )
        if not _is_complete_jpeg(jpeg):
            raise RuntimeError("camera probe produced an incomplete JPEG")
        return CameraCapture(
            jpeg=jpeg,
            elapsed_ms=(time.monotonic() - started) * 1000.0,
            sha256=hashlib.sha256(jpeg).hexdigest(),
            subprocess_ms=subprocess_ms,
        )


from . import approach_tools as _approach_tools
if _approach_tools.enabled():
    VISION_TOOL_INSTRUCTIONS += (
        "\n- Khi người dùng yêu cầu đi tới vật, gọi approach_object; không điều khiển khớp trực tiếp. "
        "accepted chỉ là nhận task, shadow chưa đi, busy không xếp hàng hoặc tự thử lại. "
        "Dùng approach_status để đọc kết quả; không nói đã tới vật nếu chưa xác nhận. "
        "Khi người dùng nói dừng đi, gọi cancel_approach ngay."
    )
