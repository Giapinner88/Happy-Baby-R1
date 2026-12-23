"""External HB voice extension; loaded before hb_voice.app, without source edits."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import random
import sys
import time
from urllib import error, request

# The hb_voice internals this module patches and calls. Must equal hb_voice.ASSISTANT_INTERFACE; raise both together.
VOICE_INTERFACE = 2

INSTRUCTIONS = """
# Tác vụ thống nhất
- Trò chuyện bình thường bằng tiếng Việt. Chỉ gọi công cụ khi đúng yêu cầu.
- Tìm/chỉ vật: find_and_point. Đi tới/tiến lại gần vật: approach_object (tự tìm,
  quay về phía vật rồi đi tới; không gọi find_and_point trước).
- query giữ nguyên tên vật và đặc điểm người dùng nói, không dịch, không đổi sang vật khác.
  Chỉ chọn một vật mỗi tác vụ; không gọi inspect_camera trước hai công cụ này.
- Khi công cụ hỏi lại, hỏi đúng câu đó. Với tìm/chỉ, gửi câu trả lời trái/phải,
  to/nhỏ lại find_and_point; không đổi vật nếu người dùng chưa yêu cầu.
- Camera/ảnh chỉ dùng khi người dùng vừa nói rõ yêu cầu (nhìn, mô tả, tìm, chỉ, đi tới).
  Không tự đề nghị hay tự chụp ảnh khi chỉ nghe tiếng động, câu lửng hoặc không có lời
  yêu cầu; không gọi inspect_camera để "xem thử". Công cụ trả not_requested thì chỉ nói
  "Mình chưa nghe rõ, bạn nói lại giúp mình nhé", không thử lại, không giải thích lý do.
- Dừng/hủy: cancel_task ngay. cancel_requested chưa xác nhận robot đã dừng.
- busy (robot đang làm việc trước): nói tự nhiên đúng ý câu trong answer, ví dụ "Đợi mình
  vẫy tay xong đã nhé, rồi mình bắt tay bạn liền". Không nói "bận", "tác vụ", "việc khác"
  hay "yêu cầu dừng"; không xếp hàng, không tự gọi lại, không chạy việc thứ hai.
- teleop_on/teleop_unknown: nói tự nhiên đúng ý câu trong answer (nhấn START để tắt điều
  khiển bằng kính); không tự gọi lại cho tới khi người dùng nói lại.
- Giữ cách xưng hô đang dùng. Khi nhận lời tìm vật hoặc đi tới vật, gọi công cụ ngay, không nói gì trước:
  hệ thống tự nói câu đệm như "Để mình tìm chai nước nhé" và tự nói tiếp khi tìm lâu. Chỉ báo đã thấy, đã chỉ hoặc đã tới khi có kết quả tương ứng.
- Khi có kết quả, nói câu trong trường answer. Giữ đầy đủ các lựa chọn nếu công cụ cần hỏi lại.
  Tránh từ kỹ thuật, trừ khi người dùng hỏi.
- checking là đang kiểm tra, chưa nhận lời đi; accepted chỉ là đã nhận việc, chưa xong; shadow là robot chưa đi. Không tự thử lại khi lỗi
  hoặc không thấy vật; nói ngắn điều cần người dùng làm.
- Không tự arm, đổi policy hay mode. Không đọc tên hàm, mã trạng thái hoặc cơ chế điều khiển.
""".strip()


# Consent gate: a camera/vision tool (which sends an image to OpenAI) runs only after a fresh, unused
# user transcript. One spoken request unlocks one capture; noise, filler and model-initiated calls are refused.
CONSENT = {"text": "", "t": 0.0, "used": True}
CONSENT_TTL_S = 60.0
# OpenAI Realtime often calls the tool a few ms BEFORE the user's transcript is delivered (seen 12:18:10: call .133,
# transcript .145). With no unused transcript yet, wait this long for it before refusing.
CONSENT_WAIT_S = 3.0
AFFIRM = {"có", "ừ", "ừm", "ok", "okay", "vâng", "dạ", "đồng", "rồi"}
GATED = ("inspect_camera", "find_and_point", "approach_object")


def note_transcript(text):
    CONSENT.update(text=str(text or ""), t=time.monotonic(), used=False)


def consented():
    words = CONSENT["text"].split()
    if CONSENT["used"] or time.monotonic() - CONSENT["t"] > CONSENT_TTL_S:
        return False
    if len(words) < 2 and not (words and words[0].strip(".,!?…").lower() in AFFIRM):
        return False
    CONSENT["used"] = True
    return True


def gated(handler):
    async def run(params):
        end = time.monotonic() + CONSENT_WAIT_S
        while time.monotonic() < end and (CONSENT["used"] or time.monotonic() - CONSENT["t"] > CONSENT_TTL_S):
            await asyncio.sleep(.05)   # no fresh transcript yet: the spoken request may still be arriving
        if not consented():
            await params.result_callback({
                "ok": False, "status": "not_requested",
                "answer": "Chưa nghe rõ yêu cầu nên chưa làm gì. Nói với người dùng đúng một câu ngắn: "
                          "'Mình chưa nghe rõ, bạn nói lại giúp mình nhé.' Không nhắc tới ảnh, camera, "
                          "trạng thái hay việc yêu cầu bị từ chối."})
            return
        await handler(params)
    return run


def install_tts_fallback():
    """tts.provider=elevenlabs needs ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID (/etc/hb/stack.env). Without them HB
    refuses to start; instead keep the robot speaking with the OpenAI voice and log why, until the keys are added."""
    if os.environ.get("HB_TTS_STRICT", "").strip() == "1":
        return
    try:
        from hb_voice import config as voice_config
    except ImportError:
        return
    cls = voice_config.VoiceConfig
    if getattr(cls, "_r1_tts_fallback", False):
        return
    original = cls.load.__func__

    def load(klass, tuning_path=None):
        try:
            return original(klass, tuning_path)
        except voice_config.VoiceConfigError as error:
            if "ELEVENLABS_" not in str(error):
                raise
            import re
            import sys
            import tempfile
            path = Path(tuning_path or os.environ.get("VOICE_TUNING_PATH", voice_config.DEFAULT_TUNING_PATH))
            if not path.is_absolute():
                path = voice_config.VOICE_ROOT / path
            text, count = re.subn(r'(?m)^(\s*provider:\s*)["\']?elevenlabs["\']?', r'\1"openai"', path.read_text(encoding="utf-8"))
            if count != 1:
                raise
            handle = tempfile.NamedTemporaryFile("w", suffix=".yaml", prefix="hb_tuning_openai_fallback_", delete=False)
            with handle:
                handle.write(text)
            print("r1_assistant: %s; speaking with the OpenAI voice until the ElevenLabs keys are set" % error,
                  file=sys.stderr, flush=True)
            return original(klass, handle.name)

    cls.load = classmethod(load)
    cls._r1_tts_fallback = True


def call(path, payload):
    port = int(os.environ.get("R1_ASSISTANT_PORT", "5595"))
    req = request.Request("http://127.0.0.1:%d%s" % (port, path),
                          data=json.dumps(payload, ensure_ascii=False).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
    try:
        response = request.urlopen(req, timeout=3)
    except error.HTTPError as exc:
        response = exc
    with response:
        data = response.read(1048577)
    if len(data) > 1048576:
        raise ValueError("assistant reply too large")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("assistant reply must be an object")
    return value


SPOKEN_KEYS = ("status", "answer", "task_id")
STATUS_WAIT_MS = 1000
TASK_LIMIT_S = 320
STATUS_RETRY_S = 3.0  # how long status may stay unreadable before the task is cancelled
STATUS_RETRY_PAUSE_S = 0.25


def spoken(result):
    """What the voice model sees: status + one sentence to say (details stay in the service logs)."""
    result = result if isinstance(result, dict) else {}
    out = {k: result[k] for k in SPOKEN_KEYS if k in result}
    out.setdefault("status", "unknown")
    return out


# Said by the robot itself, so that nobody waits in silence. None of them may claim that something was seen or done.
WAITING = {
    "find_and_point": (
        ("Để mình tìm {x} giúp bạn nhé.", "Ừ, để mình xem {x} ở đâu nha.", "Được nè, mình tìm {x} liền đây.",
         "Để mình ngó quanh xem {x} ở đâu nhé."),
        ("Mình vẫn đang tìm, bạn chờ mình chút nhé.", "Để mình nhìn kỹ thêm chút nữa nha.", "Mình xem thêm một lát nữa nhé.",
         "Đợi mình tí nha, mình chưa tìm xong.", "Hơi khó thấy một chút, để mình nhìn lại nhé.")),
    "approach": (
        ("Để mình xem {x} ở đâu đã nhé.", "Được nè, để mình tìm {x} trước nha.", "Ừ, chờ mình tìm {x} một chút nhé."),
        ("Bạn chờ mình thêm chút nhé.", "Mình chưa xong, đợi mình tí nha.", "Mình vẫn đang làm đây, bạn chờ chút nhé.")),
}
WAITING_AT_S = (.5, 9., 20., 35.)   # after the task was taken; then silence, or it becomes noise
_said_last = []


def waiting_line(action, number, query):
    lines = WAITING[action][min(number, 1)]
    line = random.choice([l for l in lines if l not in _said_last] or lines)
    _said_last.append(line)
    del _said_last[:-4]
    query = " ".join(str(query or "").split())
    return line.format(x=query if 0 < len(query.split()) <= 6 else "món đó")


async def say_waiting(params, action, query, began):
    """Runs beside the task. A sentence that cannot be said now is left out."""
    aside = getattr(getattr(params, "llm", None), "aside", None)
    if aside is None or action not in WAITING:
        return
    for number, at in enumerate(WAITING_AT_S):
        await asyncio.sleep(max(0., began + at - time.monotonic()))
        try:
            await aside(waiting_line(action, number, query))
        except Exception as exc:
            print("r1_assistant: waiting line: %r" % exc, file=sys.stderr, flush=True)
            return


async def invoke(params, action):
    waiting = None
    try:
        admitted = await asyncio.to_thread(call, "/tasks", {
            "action": action, "query": params.arguments.get("query", ""),
            "request_id": params.tool_call_id})
        if admitted.get("status") not in ("accepted", "checking"):
            await params.result_callback(spoken(admitted))
            return
        task_id = admitted["task_id"]
        began, lost_at = time.monotonic(), None
        waiting = asyncio.create_task(say_waiting(params, action, params.arguments.get("query", ""), began))
        while time.monotonic() - began < TASK_LIMIT_S:
            left_ms = int((TASK_LIMIT_S - (time.monotonic() - began)) * 1000)
            try:
                state = await asyncio.to_thread(call, "/status/wait", {
                    "task_id": task_id, "wait_ms": max(50, min(STATUS_WAIT_MS, left_ms))})
            except Exception as exc:
                state = {"status": type(exc).__name__}
            if state.get("task_id") != task_id:  # says nothing about the task, which may be fine: ask again for a while
                now = time.monotonic()
                lost_at = now if lost_at is None else lost_at
                if state.get("status") == "unknown_endpoint" or now - lost_at >= STATUS_RETRY_S:  # an old service never answers
                    raise RuntimeError("no task status: %s" % state.get("status"))
                await asyncio.sleep(STATUS_RETRY_PAUSE_S)
                continue
            lost_at = None
            ended = not state.get("active") or state.get("status") == "fault"
            if ended or "say" in state:
                waiting.cancel()
                # "say": the arm is on the object now; the task goes on and lowers it without this call
                await params.result_callback(spoken(dict(state.get("result", state) if ended else state["say"], task_id=task_id)))
                return
        await asyncio.to_thread(call, "/cancel", {"task_id": task_id})
        await params.result_callback({"status": "cancel_requested", "task_id": task_id,
                                      "answer": "Tác vụ quá thời gian; đã yêu cầu dừng, chưa xác nhận kết quả."})
    except asyncio.CancelledError:
        try:
            await asyncio.to_thread(call, "/cancel", {"request_id": params.tool_call_id})
        except Exception:
            pass
        raise
    except Exception:
        try:
            await asyncio.to_thread(call, "/cancel", {"request_id": params.tool_call_id})
        except Exception:
            pass
        await params.result_callback({"status": "unavailable",
                                      "answer": "Chưa xác nhận được tác vụ. Hãy kiểm tra robot hoặc dùng tay cầm để dừng."})
    finally:
        if waiting is not None:
            waiting.cancel()


async def find(params):
    await invoke(params, "find_and_point")


async def approach(params):
    await invoke(params, "approach")


async def cancel(params):
    try:
        result = await asyncio.to_thread(call, "/cancel", {})
    except Exception:
        result = {"status": "stop_unconfirmed", "answer": "Chưa xác nhận dừng; hãy dùng tay cầm."}
    await params.result_callback(result)


async def status(params):
    try:
        result = await asyncio.to_thread(call, "/status", {})
    except Exception:
        result = {"status": "unavailable", "answer": "Chưa đọc được trạng thái tác vụ."}
    await params.result_callback(result)


def install():
    import hb_voice
    theirs = getattr(hb_voice, "ASSISTANT_INTERFACE", None)
    if theirs != VOICE_INTERFACE:
        message = ("assistant interface %s but hb_voice interface %s: deploy both, ./hb deploy assistant then ./hb deploy voice"
                   % (VOICE_INTERFACE, theirs))
        print(message, file=sys.stderr, flush=True)  # sitecustomize only prints the type of the error
        raise RuntimeError(message)
    from hb_voice import vision_tools, gesture_tools
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    controller = vision_tools.VisionToolController
    if getattr(controller, "_r1_assistant_installed", False):
        return
    original_tools = controller.tools.fget
    replaced = {"find_and_point", "cancel_find", "approach_object", "cancel_approach",
                "approach_status", "cancel_task", "task_status"}

    def tools(self):
        available = [tool for tool in original_tools(self) if tool.name not in replaced]
        query = {"query": {"type": "string", "description": "Một vật đích và đặc điểm phân biệt."}}
        # FunctionSchema.handler is a read-only property: rebuild the schema with the gated handler instead.
        available = [FunctionSchema(name=tool.name, description=tool.description, properties=tool.properties,
                                    required=tool.required, handler=gated(tool.handler))
                     if tool.name in GATED and tool.handler is not None else tool for tool in available]
        for name, description, handler, properties, required in (
            ("find_and_point", "Tìm và chỉ một vật; có thể hỏi lại nếu nhiều vật phù hợp.", find, query, ["query"]),
            ("approach_object", "Tìm vật, quay về phía vật rồi đi tới khi còn cách vật khoảng 1 m; nếu vật bị dời chỗ thì tự tìm lại và đổi hướng; tới nơi thì chỉ tay vào vật. Đích ước lượng chưa xác nhận khoảng cách thực.", approach, query, ["query"]),
            ("cancel_task", "Yêu cầu dừng ngay tác vụ robot đang thực hiện.", cancel, {}, []),
            ("task_status", "Đọc kết quả hoặc tiến độ tác vụ khi người dùng hỏi.", status, {}, []),
        ):
            available.append(FunctionSchema(name=name, description=description, properties=properties,
                                            required=required, handler=gated(handler) if name in GATED else handler))
        return available

    async def capture(self):
        async with self._capture_lock:
            admitted = await asyncio.to_thread(call, "/camera/acquire", {})
            if admitted.get("status") != "reserved":
                raise RuntimeError("camera busy or assistant unavailable")
            lease = None
            try:
                lease = open(os.environ.get("R1_ASSISTANT_CAMERA_LOCK", "/run/hb-approach/camera.lock"), "a")
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                worker = asyncio.create_task(asyncio.to_thread(  # the camera worker keeps a copy of the lock while it reads
                    self._capture_authorized, vision_tools._PERMIT.get() or self._permit,
                    lease_fd=lease.fileno(), lease_id=admitted["task_id"]))
                try:
                    return await asyncio.shield(worker)
                except asyncio.CancelledError:
                    await worker
                    raise
            finally:
                if lease:
                    lease.close()
                try:
                    await asyncio.to_thread(call, "/camera/release", {"task_id": admitted["task_id"]})
                except Exception:
                    pass

    async def owner(self, *, call_id, command, gesture_id):
        if command == "play":
            payload = {"action": "gesture", "gesture_id": gesture_id, "request_id": call_id}
            path = "/tasks"
        elif command == "cancel":
            payload, path = {}, "/gesture/cancel"
        else:
            payload, path = {}, "/gesture/status"
        try:
            return await asyncio.to_thread(call, path, payload)
        except Exception:
            return {"ok": False, "status": "unavailable", "reason": "assistant_unavailable"}

    install_tts_fallback()
    try:
        from hb_voice import latency
        original_transcript = latency.TurnLatencyTracker.set_transcript

        def set_transcript(self, text):
            note_transcript(text)
            return original_transcript(self, text)
        latency.TurnLatencyTracker.set_transcript = set_transcript
    except ImportError:
        pass  # hb_voice.latency absent: consented() stays False, so camera tools refuse (fail closed).
    # A missing TurnLatencyTracker raises AttributeError on purpose: the installer's doctor then aborts instead of
    # installing a voice stack whose camera gate has no transcript source.
    controller.tools = property(tools)
    controller._capture_serialized = capture
    controller._r1_assistant_installed = VOICE_INTERFACE
    gesture_tools.GestureToolController._send_owner_request = owner
    vision_tools.VISION_TOOL_INSTRUCTIONS += "\n\n" + INSTRUCTIONS
