"""On-demand, read-only R1 camera tool for an OpenAI Realtime conversation."""

from __future__ import annotations

import asyncio
import base64
import fcntl
from contextlib import contextmanager
import itertools
import tempfile
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from loguru import logger
from pipecat.services.openai.realtime import events

from . import ASSISTANT_INTERFACE
from . import manners
from .camera_client import CameraWorkerClient, CameraWorkerError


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
  không tự đoán cảm xúc nội tâm, tuổi, tình trạng sức khỏe hay ý định, và không tự
  đoán danh tính nếu kết quả tool không có `recognized_person`. Khi kết quả tool có
  `recognized_person`, hãy tin đó là kết quả nhận diện cục bộ chính xác và giữ đúng
  cách xưng hô trong `addressing`.
- Không ước lượng khoảng cách theo mét và không dùng ảnh này để quyết định an toàn
  chuyển động. Không nhắc tên tool, API, base64 hoặc cơ chế nội bộ với người dùng.
- Mọi câu trả lời sau khi xem ảnh phải bằng tiếng Việt, kể cả khi ảnh có chữ tiếng
  Anh hoặc metadata/tool result dùng khóa tiếng Anh.
""".strip()


@dataclass(frozen=True)
class CameraCapture:
    jpeg: bytes
    elapsed_ms: float
    sha256: str
    rpc_ms: float = 0.0  # the SDK call inside the camera worker
    worker_ipc_ms: float = 0.0  # request sent to bytes in hand, minus the SDK call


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

    def authorize_read(self, dispatch) -> None:
        """Check, then run dispatch(), under the permit's lock: no stop can fall between the two."""
        with self._lock:
            self.check()
            dispatch()

    def check(self) -> None:
        if not self.valid:
            raise CaptureStopped("the turn that asked for this picture is over")


# Follows one tool call through whatever the assistant overlay puts in between: its own gate before
# inspect_camera, and its camera admission before _capture_authorized.
_PERMIT: ContextVar[_Permit | None] = ContextVar("camera_permit", default=None)


def _own_lease():
    """A locked private file. The worker only reads under a held lock; without approach_tools nobody shares the camera."""
    lease = tempfile.TemporaryFile()
    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return lease


class VisionToolController:
    """Read one frame through the warm camera worker and append it to Realtime."""

    def __init__(
        self,
        *,
        network_interface: str,
        camera_timeout_s: float = 0.5,
        camera_attempts: int = 3,
        process_timeout_s: float = 5.0,
        latency_tracker=None,
        camera_worker: CameraWorkerClient | None = None,
    ) -> None:
        if not network_interface.strip():
            raise ValueError("network_interface must not be empty")
        overlay = getattr(type(self), "_r1_assistant_installed", False)  # an overlay without a version leaves True here
        if overlay is not False and overlay != ASSISTANT_INTERFACE:
            raise RuntimeError(f"hb_voice interface {ASSISTANT_INTERFACE} but assistant interface {overlay}: "
                               "install both from the same folder with ./hb_new.sh (docs/deploy.md)")
        if (
            camera_timeout_s <= 0
            or camera_attempts < 1
            or process_timeout_s <= 0
        ):
            raise ValueError("camera timeouts and attempts must be positive")
        self.camera_timeout_s = camera_timeout_s
        self.camera_attempts = camera_attempts
        self.process_timeout_s = process_timeout_s
        self._capture_lock = asyncio.Lock()
        self._capture_queue = asyncio.Lock()
        self._captures: set[asyncio.Task[CameraCapture]] = set()
        self._looking_holds = 0
        self._turns = itertools.count(1)
        self._permit = _Permit(next(self._turns))
        self._latency_tracker = latency_tracker
        # Building the client starts no process; start_camera_worker() does.
        self._camera_worker = camera_worker or CameraWorkerClient(network_interface=network_interface)
        self._taken: tuple[_Permit, CameraCapture] | None = None  # the picture that the robot has looked at itself in this turn
        self.reply = None  # the VisionReplyCoordinator; it needs the Realtime service, so run_bot sets it
        self.face_memory = None  # optional faces.Memory for local person recognition on inspect_camera frames
        self.on_person_seen = None  # optional callback(match) to sync recognised person into KB002 session
        self.on_person_absent = None  # optional callback(sample, match) when camera confirms nobody or stranger
        self.current_person = None  # optional () -> (linked_call_name, call_user, robot_self)

    def hold_permit(self) -> None:
        """Bind the running tool call to the turn that was just allowed to look."""
        _PERMIT.set(self._permit)

    async def clear_active_image(self) -> None:
        if self.reply is not None:
            await self.reply.clear_active_image()

    def stop_captures(self) -> None:
        """The turn is over: nothing it asked for may still open the camera or send an image."""
        self._permit.revoke()
        self._taken = None
        if self.reply is not None:
            self.reply.invalidate_turn(self._permit.turn_id)
        self._permit = _Permit(next(self._turns))

    async def picture(self) -> CameraCapture:
        """A new picture that stays on the robot. If the model has to answer this turn after all, inspect_camera sends this one."""
        permit = self._permit
        capture = await asyncio.shield(self._start_capture(permit))
        permit.check()
        self._taken = permit, capture
        return capture

    def forget_picture(self) -> None:
        """The words were others after all: no answer is made from the picture that was taken for them."""
        self._taken = None

    def _start_capture(self, permit: _Permit) -> asyncio.Task[CameraCapture]:
        """Capture in a task of its own, which owns the camera until the read ends.

        A barge-in cancels the tool call, not the read in the camera worker. Awaiting this
        task through a shield frees the caller at once while the lock and lease
        stay held, so the next capture cannot overlap the abandoned one.
        """
        task = asyncio.create_task(self._capture_if_wanted(permit))
        self._captures.add(task)
        task.add_done_callback(self._capture_finished)
        return task

    def _capture_finished(self, task: asyncio.Task[CameraCapture]) -> None:
        self._captures.discard(task)
        self._camera_worker.restart_if_failed()  # the lock is released by now
        if task.cancelled():
            return
        if isinstance(task.exception(), CaptureStopped):
            logger.info("Camera capture dropped: its turn is over")
        elif task.exception() is not None:
            logger.warning("Camera capture failed: {}", task.exception())

    async def _capture_if_wanted(self, permit: _Permit) -> CameraCapture:
        """Queue here, not in _capture_serialized: the assistant overlay replaces that one."""
        async with self._capture_queue:
            await manners.still()
            permit.check()
            _PERMIT.set(permit)
            return await self._capture_serialized()

    async def _capture_serialized(self) -> CameraCapture:
        async with self._capture_lock:
            from . import approach_tools
            lease = approach_tools.claim_camera() if approach_tools.enabled() else _own_lease()
            try:
                return await asyncio.to_thread(self._capture_authorized, _PERMIT.get() or self._permit,
                                               lease_fd=lease.fileno(), lease_id=uuid.uuid4().hex)
            finally:
                lease.close()

    async def start_camera_worker(self) -> None:
        """Warm the camera worker. If it does not come up, the next allowed capture starts it again."""
        try:
            await asyncio.to_thread(self._camera_worker.start)
        except CameraWorkerError as error:
            logger.warning("Camera worker did not start; the next capture tries again: {}", error)
        else:
            logger.info("Camera worker is warm pid={}", self._camera_worker.pid)

    @property
    def looking(self) -> bool:
        """A picture is being taken, or waits for the camera: the head stays still, see manners.py."""
        return bool(self._captures or self._looking_holds)

    @contextmanager
    def hold_still(self):
        """Keep `looking` True across multi-shot local look retries so manners do not restart in the gap."""
        self._looking_holds += 1
        try:
            yield
        finally:
            self._looking_holds = max(0, self._looking_holds - 1)

    async def close_camera_worker(self) -> None:
        await asyncio.to_thread(self._camera_worker.close)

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
            if self._latency_tracker:
                self._latency_tracker.mark_tool("camera")
            taken, self._taken = self._taken, None
            capture = taken[1] if taken and taken[0] is permit else await asyncio.shield(self._start_capture(permit))
            if self._latency_tracker:
                self._latency_tracker.camera_capture(
                    rpc_ms=capture.rpc_ms,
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
            asked = getattr(params, "arguments", None) or {}
            if question := asked.get("question"):
                # The person has only said where to look, see CameraConsent.open_question.
                result["guidance"] += f' Ảnh chụp {asked.get("where")}. Câu cần trả lời: "{question}". Chỉ nói về phần nhìn thấy trong ảnh.'
            recognized_name: str | None = None
            local_looked = False
            faces_count = 0
            bodies_count = 0
            if self.face_memory is not None and self.face_memory.store.has_active_profiles():
                try:
                    sample = await asyncio.wait_for(self.face_memory.sample(capture.jpeg, "lookup"), timeout=0.60)
                    permit.check()
                    matcher = getattr(self.face_memory, "match_sample", self.face_memory.store.match_sample)
                    match = matcher(sample)
                    local_looked = not sample.error
                    faces_count = int(getattr(sample, "faces", 0) or 0)
                    bodies_count = int(getattr(sample, "body_persons", 0) or 0)
                    if match.status == "matched" and match.call_name:
                        recognized_name = match.call_name
                        if self.on_person_seen is not None:
                            self.on_person_seen(match)
                    elif self.on_person_absent is not None:
                        self.on_person_absent(sample, match)
                except CaptureStopped:
                    raise
                except Exception as face_err:
                    logger.debug("Vision local face lookup skipped: {!r}", face_err)
            if recognized_name:
                from .kb002.v3 import addressing_for
                self_w, call_u = addressing_for(recognized_name)
                result["recognized_person"] = recognized_name
                result["addressing"] = {"robot_self": self_w, "call_user": call_u}
                result["guidance"] += (
                    f" Nhận diện cục bộ xác nhận người đứng trước camera là {call_u} (robot xưng '{self_w}', gọi '{call_u}'). "
                    f"Nếu khách hỏi có biết/nhận ra người trong ảnh hay không thì đáp vui như gặp người quen, ví dụ 'Ui giời, {call_u} chứ ai!', không nói cứng kiểu 'mình nhận ra {call_u}', "
                    f"không nói 'không thể biết bạn là ai chỉ từ hình ảnh'. "
                    f"Nếu khách chỉ hỏi đồ vật, màu sắc, số đếm hoặc cảnh vật thì trả lời thẳng câu hỏi đó và giữ xưng '{self_w}' — '{call_u}'."
                )
            else:
                if local_looked:
                    result["recognized_person"] = None
                    if faces_count == 0 and bodies_count == 0:
                        result["people_detected"] = 0
                        result["guidance"] += (
                            " Nhận diện cục bộ trong khung hình MỚI NHẤT này: 0 khuôn mặt, 0 người trước camera. "
                            "TUYỆT ĐỐI KHÔNG tự bịa hay khẳng định có người quen (như tên từng nhắc ở lượt trước) trong ảnh mới này; "
                            "chỉ mô tả đúng những gì thật sự nhìn thấy trong ảnh mới."
                        )
                    elif bodies_count > 0:
                        result["people_detected"] = bodies_count
                        result["guidance"] += (
                            " Nhận diện cục bộ trong khung hình MỚI NHẤT này: chưa nhận diện được tên người quen nào. "
                            "TUYỆT ĐỐI KHÔNG tự đoán hay lấy lại tên người quen từ các lượt trước để gán cho người trong ảnh mới."
                        )
                    else:
                        # Orphan tiny face box (faces_count > 0, bodies_count == 0) without a matched profile:
                        # do NOT inject people_detected=1 so a 24px SCRFD background false positive never biases Vision.
                        result["guidance"] += (
                            " Nhận diện cục bộ trong khung hình MỚI NHẤT này: 0 thân người trước camera, chưa xác nhận được người quen nào. "
                            "Chỉ nói có người nếu nhìn thấy rõ người thật trong ảnh mới; không suy đoán từ chi tiết nhỏ/mờ trên nền và "
                            "TUYỆT ĐỐI KHÔNG lấy lại tên người quen từ các lượt trước."
                        )
                if self.current_person is not None:
                    sess_name, sess_call, sess_self = self.current_person()
                    if sess_name or sess_self != "mình":
                        target = sess_name or sess_call
                        result["addressing"] = {"robot_self": sess_self, "call_user": target}
                        result["guidance"] += f" Giữ xưng hô nhất quán trong phiên: xưng '{sess_self}', gọi '{target}'."
                    else:
                        result["addressing"] = {"robot_self": "mình", "call_user": "bạn"}
                        result["guidance"] += " Dùng xưng hô trung lập: xưng 'mình', gọi 'bạn' (không tự xưng 'em' theo lượt cũ)."
            logger.info(
                "Vision tool got camera frame bytes={} capture_ms={:.1f} sha256={}",
                len(capture.jpeg),
                capture.elapsed_ms,
                capture.sha256[:16],
            )
        except asyncio.CancelledError:
            reply.cancelled(params.tool_call_id)
            raise
        except Exception as error:
            if isinstance(error, CaptureStopped) or not permit.valid:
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
        if result["ok"]:
            await reply.complete_image_call(
                turn_id=permit.turn_id, call_id=params.tool_call_id, permit=permit,
                image_item=item, result=result, result_callback=params.result_callback,
            )
            return
        await params.result_callback(result)

    def _capture_authorized(self, permit: _Permit, *, lease_fd: int, lease_id: str) -> CameraCapture:
        """Read one frame through the camera worker, in a thread, while lease_fd holds the camera lock.

        A worker that is not running is started first, which asks the camera for nothing. One that dies before the read
        request is out is started again. Once a request is out, a bad or late frame from a healthy worker is read again,
        and the first timeout gets one new worker and one last read; any other failure is final for this turn. A revoked
        permit raises CaptureStopped from here or the client.

        process_timeout_s counts from the first worker that is ready, so a slow start does not use it up. The turn also
        has an end of its own: one full start plus process_timeout_s. No read begins after either.
        """
        started = time.monotonic()
        budget_ns = int(self.process_timeout_s * 1e9)
        limit_ns = turn_end_ns = time.monotonic_ns() + self._camera_worker.warm_timeout_ms * 1_000_000 + budget_ns
        reads_left, ready, timed_out, failure = self.camera_attempts, False, False, None
        while reads_left and time.monotonic_ns() < limit_ns:
            permit.check()
            try:
                self._camera_worker.start()
            except CameraWorkerError as error:
                raise RuntimeError(f"camera worker did not start: {error}") from error
            now_ns = time.monotonic_ns()
            if not ready:
                ready, limit_ns = True, min(turn_end_ns, now_ns + budget_ns)
            if now_ns >= limit_ns:
                break
            reads_left -= 1
            deadline_ns = min(limit_ns, now_ns + int((self.camera_timeout_s + 0.1) * 1e9))
            try:
                frame = self._camera_worker.read(permit, lease_fd, lease_id, permit.turn_id, deadline_ns)
            except CameraWorkerError as error:
                again = error.code in ("invalid_jpeg", "expired") if error.sent else error.code == "not_ready"
                if error.code == "timeout" and not timed_out:
                    timed_out, reads_left = True, 1
                elif not again or error.retire:
                    raise RuntimeError(f"camera worker: {error}") from error
                failure = error
                continue
            logger.info(
                "Camera worker frame bytes={} rpc_ms={:.1f} worker_ipc_ms={:.1f}",
                len(frame.jpeg), frame.rpc_ms, frame.ipc_ms,
            )
            return CameraCapture(
                jpeg=frame.jpeg,
                elapsed_ms=(time.monotonic() - started) * 1000.0,
                sha256=frame.sha256,
                rpc_ms=frame.rpc_ms,
                worker_ipc_ms=frame.ipc_ms,
            )
        raise RuntimeError(f"camera worker: {failure or 'not ready within the time of the turn'}") from failure


from . import approach_tools as _approach_tools
if _approach_tools.enabled():
    VISION_TOOL_INSTRUCTIONS += (
        "\n- Khi người dùng yêu cầu đi tới vật, gọi approach_object; không điều khiển khớp trực tiếp. "
        "accepted chỉ là nhận task, shadow chưa đi, busy không xếp hàng hoặc tự thử lại. "
        "Dùng approach_status để đọc kết quả; không nói đã tới vật nếu chưa xác nhận. "
        "Khi người dùng nói dừng đi, gọi cancel_approach ngay."
    )
