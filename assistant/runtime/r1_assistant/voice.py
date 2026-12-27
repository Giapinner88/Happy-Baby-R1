"""External HB voice extension; loaded before hb_voice.app, without source edits."""
import asyncio
import fcntl
import json
import math
import os
from pathlib import Path
import sys
import time
from urllib import error, request

import hb_voice

# The hb_voice internals this module patches and calls. Must equal hb_voice.ASSISTANT_INTERFACE; raise both together.
VOICE_INTERFACE = 3
if (theirs := getattr(hb_voice, "ASSISTANT_INTERFACE", None)) != VOICE_INTERFACE:  # before anything of it is imported that an older one lacks
    message = ("assistant interface %s but hb_voice interface %s: install both from the same folder with ./hb_new.sh (docs/deploy.md)"
               % (VOICE_INTERFACE, theirs))
    print(message, file=sys.stderr, flush=True)  # sitecustomize only prints the type of the error
    raise RuntimeError(message)

from hb_voice import own_lines, sayings, waiting

INSTRUCTIONS = """
# Tác vụ thống nhất
- Trò chuyện bình thường bằng tiếng Việt. Chỉ gọi công cụ khi đúng yêu cầu.
- Tìm/chỉ vật: find_and_point. Đi tới/tiến lại gần vật (kể cả khi người dùng nói "tìm và đi tới/đi đến X" hay "tìm X rồi đi tới"): CHỈ gọi approach_object (tự tìm, quay về phía vật rồi đi tới; không gọi find_and_point).
- query giữ nguyên tên vật và đặc điểm người dùng nói, không dịch, không đổi sang vật khác.
  Chỉ chọn một vật mỗi tác vụ; không gọi inspect_camera trước hai công cụ này.
- Người dùng nói vật ở bên nào của bạn ("đi tới cái ghế sau lưng bạn", "chỉ cái ghế bên trái") thì để chỗ đó ở cuối query: "cái ghế sau lưng",
  "cái ghế bên trái".
- Sau khi chưa tìm thấy, người dùng chỉ nói chỗ ("bên phải bạn đấy", "ở sau lưng bạn", "trên bàn") là bảo tìm lại: gọi
  find_and_point ngay với tên vật cũ kèm chỗ đó ở cuối, ví dụ "bình cứu hỏa bên phải", "bình cứu hỏa sau lưng"; không hỏi lại.
- Hỏi một đồ vật ở đâu ("cái ghế ở đâu?", "bình nước đâu rồi?") là muốn bạn tìm và chỉ: gọi find_and_point ngay, không hỏi lại. Hỏi một địa danh,
  công ty, một người hay chính bạn ở đâu là trò chuyện: trả lời, không gọi công cụ.
- Lệnh tìm hoặc chỉ mà đã biết vật nào thì gọi công cụ ngay, không hỏi xác nhận, kể cả khi vừa hỏi lại một lần.
- Bạn chỉ được bằng tay. Không bao giờ nói mình không chỉ, không tìm hay không đi tới được khi chưa có kết quả công cụ nói vậy.
- Khi công cụ hỏi lại, hỏi đúng câu đó. Với tìm/chỉ, gửi câu trả lời trái/phải,
  to/nhỏ lại find_and_point; không đổi vật nếu người dùng chưa yêu cầu.
- Camera/ảnh chỉ dùng khi người dùng vừa nói rõ yêu cầu (nhìn, mô tả, tìm, chỉ, đi tới).
  Không tự đề nghị hay tự chụp ảnh khi chỉ nghe tiếng động, câu lửng hoặc không có lời
  yêu cầu; không gọi inspect_camera để "xem thử". Công cụ trả not_requested thì chỉ nói
  "Mình chưa nghe rõ, bạn nói lại giúp mình nhé", không thử lại, không giải thích lý do.
- Lệnh tìm, chỉ hoặc đi tới vật khác trong lúc đang làm việc cũ: gọi ngay công cụ của lệnh mới. Hệ thống tự dừng việc cũ trước;
  không gọi cancel_task, không hỏi lại, không bảo người dùng đợi.
- "Quay trái", "quay phải", "nhìn sang trái", "quay lại phía trước" mà không tìm vật nào: turn_view ngay, không hỏi lại. Bạn chỉ
  ngoảnh đầu và xoay hông, chân đứng yên.
- "Đi tới", "tiến lên", "lùi lại" mà không nói tới vật nào: walk_straight. Công cụ sẽ đưa một câu hỏi lại: nói đúng câu đó rồi chờ.
  Khi người dùng đồng ý thì gọi lại đúng walk_straight. Chưa có kết quả completed thì không nói là đã đi.
- "Quay một vòng", "xoay một vòng tròn": turn_circle. Công cụ cũng hỏi lại một câu như walk_straight: nói đúng câu đó, chờ đồng ý rồi gọi lại
  turn_circle. Chỉ kết quả completed mới là đã quay đủ vòng. "Chạy một vòng quanh phòng" thì bạn không làm được.
- blocked: có người hoặc đồ chắn đường, bạn đã dừng và nhờ tránh ra. Khi người dùng bảo "đi tiếp đi", "tránh rồi", "dời rồi" thì gọi lại
  approach_object với đúng query cũ. Đừng tự đi tiếp, đừng gọi walk_straight.
- Dừng/hủy: cancel_task ngay, rồi nói đúng câu answer. Không nói là đã dừng khi chưa có kết quả; cancel_requested chưa xác nhận robot đã dừng.
- busy (robot đang làm việc trước): nói tự nhiên đúng ý câu trong answer. Chỉ hứa "xong rồi mình làm liền" khi answer hứa như vậy:
  khi đó hệ thống tự làm tiếp. Không nói "bận", "tác vụ", "việc khác"
  hay "yêu cầu dừng"; không xếp hàng, không tự gọi lại, không chạy việc thứ hai.
- teleop_on: nói tự nhiên đúng ý câu trong answer (nhấn START để tắt điều
  khiển bằng kính); không tự gọi lại cho tới khi người dùng nói lại.
- Câu answer chỉ nói mình gặp chút vấn đề: nói đúng câu đó. Không đoán, không nêu nguyên nhân, không nhắc tay cầm hay quyền điều khiển.
- Giữ cách xưng hô đang dùng. Khi nhận lời tìm vật hoặc đi tới vật, chỉ gọi công cụ, không viết chữ nào kèm theo:
  hệ thống tự nói một câu nhận lời ngắn, và tự nói thêm khi phải tìm lâu. Chỉ báo đã thấy, đã chỉ hoặc đã tới khi có kết quả tương ứng.
- Khi có kết quả, nói câu trong trường answer. Trường guidance là lời dặn riêng cho bạn: làm theo, tuyệt đối không đọc thành tiếng.
  Không có answer thì tự nói một câu ngắn theo guidance. Giữ đầy đủ các lựa chọn nếu công cụ cần hỏi lại.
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
GATED = ("inspect_camera", "find_and_point", "approach_object")


def note_transcript(text):
    CONSENT.update(text=str(text or ""), t=time.monotonic(), used=False)


def consented():
    from hb_voice.camera_consent import agrees  # one rule: on 2026-12-24 a second list here did not know "đúng"
    if CONSENT["used"] or time.monotonic() - CONSENT["t"] > CONSENT_TTL_S:
        return False
    if len(CONSENT["text"].split()) < 2 and not agrees(CONSENT["text"]):
        return False
    CONSENT["used"] = True
    return True


def gated(handler):
    async def run(params):
        from hb_voice import camera_consent
        authorized = getattr(camera_consent, "authorized_object_call", None)
        if authorized is not None and authorized.get() == params.tool_call_id:
            await handler(params)
            return
        end = time.monotonic() + CONSENT_WAIT_S
        while time.monotonic() < end and (CONSENT["used"] or time.monotonic() - CONSENT["t"] > CONSENT_TTL_S):
            await asyncio.sleep(.05)   # no fresh transcript yet: the spoken request may still be arriving
        if not consented():
            await params.result_callback({
                "ok": False, "status": "not_requested",
                "answer": "Mình chưa nghe rõ, bạn nói lại giúp mình nhé.",
                "guidance": "Chưa nghe rõ yêu cầu nên chưa làm gì. Nói đúng câu trong answer. Không nhắc tới ảnh, camera, "
                            "trạng thái hay việc yêu cầu bị từ chối."})
            return
        if getattr(params, "function_name", "") == "inspect_camera":  # the answer about a picture comes 4 s after the question
            await waiting.Search(time.monotonic(), "look").say_taken(params)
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
    if out["status"] == "teleop_unknown":
        out["status"] = "not_ready"  # the model made a sentence about the control mode of it
    if out.get("answer") in sayings.TROUBLE:
        out["answer"] = sayings.again(out["answer"])  # a gesture may have said the same one just before
    return out


def reported(state):
    """The same for a question about the task: what it is and how it ended, and no `reason` that the model could make a sentence of."""
    result = state.get("result") if isinstance(state.get("result"), dict) else {}
    out = {k: state[k] for k in ("active", "mode", "action", "query", "gesture_id", "stage") if k in state}
    return {**out, **spoken({**state, **{k: result[k] for k in ("answer",) if result.get(k)}})}


_newest = [None]  # the call that was taken last


async def confirm_order(tool):
    """The confirmation of an order whose tool is not called yet. None when the service would refuse it at once, or still does
    something: then the answer to the call says what is going on."""
    from .service import teleop_start_state
    action = {"find_and_point": "find_and_point", "approach_object": "approach", "turn_view": "turn"}.get(tool)
    if action is None or teleop_start_state() != "off" or (await asyncio.to_thread(call, "/status", {})).get("active") is not False:
        return None
    return sayings.pick(sayings.TAKEN[action])


async def task_runs():
    """Whether a walk, a search, pointing or a gesture runs. Not known counts as yes."""
    if _running_after:
        return True
    try:
        return (await asyncio.to_thread(call, "/status", {})).get("active") is not False
    except Exception:
        return True


async def begin_now():
    """The person does not want to wait for the end of a gesture. True: the order that waited for it begins."""
    try:
        return (await asyncio.to_thread(call, "/hurry", {})).get("status") == "hurried"
    except Exception as exc:
        print("r1_assistant: hurry: %r" % exc, file=sys.stderr, flush=True)
        return False


AFTER_S, AFTER_POLL_S = 60., .25  # the longest hold of the arm is 12 s
REMARK_S = 8.  # how long the sentence about a failed arm waits for the end of the one before it
_after = set()
_running_after = set()  # task_ids that already returned an early "say" result while still active in r1_assistant


async def correct(params, task_id):
    """The answer was given while turning or while the arm was on its way. After a turn, announce the object once the arm holds on it;
    if the arm then did not follow or the object was lost, the end of the task says so, once."""
    remark = getattr(getattr(params, "llm", None), "remark", None)
    try:
        end, text, said_after = time.monotonic() + AFTER_S, None, False
        while remark is not None and time.monotonic() < end:
            await asyncio.sleep(AFTER_POLL_S)  # not /status/wait: that returns at once while "say" is there
            state = await asyncio.to_thread(call, "/status", {"task_id": task_id})
            if state.get("task_id") != task_id or state.get("replaced_by"):
                return
            if not said_after and (say_after := (state.get("say_after") or {}).get("answer")):
                if await remark(say_after, params.tool_call_id) is not False:
                    said_after = True
            if not state.get("active"):
                text = (state.get("result") or {}).get("correction")
                break
        _running_after.discard(task_id)
        end = time.monotonic() + REMARK_S
        while text and _newest[0] == params.tool_call_id and time.monotonic() < end:
            if await remark(text, params.tool_call_id) is not False:  # said, or the person has begun something new
                return
            await asyncio.sleep(min(.2, AFTER_POLL_S))
    except Exception as exc:
        print("r1_assistant: end of the task: %r" % exc, file=sys.stderr, flush=True)
    finally:
        _running_after.discard(task_id)


PROMISE_S = 125.  # a little longer than the service waits


async def follow_promise(controller, params, task_id, gesture_id):
    """The robot has promised this gesture for later. The service starts it; here it gets its sentence, or the one that it did not work."""
    remark = getattr(getattr(params, "llm", None), "remark", None)
    try:
        end = time.monotonic() + PROMISE_S
        while time.monotonic() < end:
            state = await asyncio.to_thread(call, "/status", {"task_id": task_id})
            if state.get("task_id") != task_id or state.get("status") == "cancelled":
                return
            if state.get("status") != "waiting":
                break
            await asyncio.sleep(min(.3, AFTER_POLL_S))
        else:
            return
        began = state.get("status") in ("running", "completed")
        if began:
            controller._voice_owned_active = True
        text = sayings.pick(sayings.WITH_GESTURE[gesture_id]) if began else (state.get("result") or {}).get("answer") or sayings.pick(sayings.TROUBLE)
        end = time.monotonic() + (3. if began else REMARK_S)  # the gesture is short
        while remark is not None and time.monotonic() < end:
            if await remark(text, params.tool_call_id) is not False:
                return
            await asyncio.sleep(min(.2, AFTER_POLL_S))
    except Exception as exc:
        print("r1_assistant: promised gesture: %r" % exc, file=sys.stderr, flush=True)


async def close_silently(params, value):
    """The call gets its result, but the model is not asked to say anything about it."""
    from pipecat.frames.frames import FunctionCallResultProperties
    send = getattr(getattr(params, "llm", None), "send_tool_output", None)
    if send is not None and not getattr(params, "local_call", False):  # otherwise Pipecat sends it with the next message, and asks for an answer to it then
        params.llm.claim_tool_output(params.tool_call_id)
        await send(params.tool_call_id, value)
    await params.result_callback(value, properties=FunctionCallResultProperties(run_llm=False))


async def invoke(params, action, move=None):
    """`move`: what a turn or a walk is to do, in the words of the service. Such an order always takes the place of a running task."""
    try:
        admitted = await asyncio.to_thread(call, "/tasks", {
            "action": action, "query": params.arguments.get("query", "") if move is None else move,
            "replace": move is not None or params.arguments.get("clear_order") is True,
            "request_id": params.tool_call_id})
        if getattr(params, "local_call", False):
            from loguru import logger
            logger.info("Local object admission {} {}: {}", params.tool_call_id, action, admitted.get("status"))
        if admitted.get("status") not in ("accepted", "checking"):
            await params.result_callback(spoken(admitted))
            return
        task_id = admitted["task_id"]
        began, lost_at = time.monotonic(), None
        _newest[0] = params.tool_call_id
        search = waiting.Search(began, action, lambda: _newest[0] == params.tool_call_id)
        search.heard_already(params, began)
        due_s = await search.step(params, {})
        while time.monotonic() - began < TASK_LIMIT_S:
            left_ms = int((TASK_LIMIT_S - (time.monotonic() - began)) * 1000)
            due_ms = STATUS_WAIT_MS if not due_s else math.ceil(due_s * 1000)  # due but not possible now: with the next poll
            try:
                state = await asyncio.to_thread(call, "/status/wait", {
                    "task_id": task_id, "wait_ms": max(50, min(STATUS_WAIT_MS, left_ms, due_ms)), "stage": search.stage or "looking"})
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
            if ended and state.get("replaced_by"):
                await close_silently(params, {"status": "replaced", "task_id": task_id})
                return
            if ended and action == "turn" and state.get("status") == "completed":
                await close_silently(params, {"status": "completed", "task_id": task_id})  # one sees that it has turned
                return
            if ended or "say" in state:
                await waiting.end(params)
                # "say": the arm is on its way to the object; the task goes on and lowers it without this call
                if not ended:
                    _running_after.add(task_id)
                try:
                    await params.result_callback(spoken(dict(state.get("result", state) if ended else state["say"], task_id=task_id)))
                except BaseException:
                    if not ended:
                        _running_after.discard(task_id)
                    raise
                if not ended:
                    after = asyncio.create_task(correct(params, task_id))
                    _after.add(after)
                    after.add_done_callback(_after.discard)
                return
            due_s = await search.step(params, state)
        await asyncio.to_thread(call, "/cancel", {"task_id": task_id})
        await params.result_callback({"status": "cancel_requested", "task_id": task_id,
                                      "answer": "Lâu quá rồi, để mình dừng lại nha."})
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
                                      "answer": sayings.NOT_STOPPED})


async def circle(params):
    await invoke(params, "circle", "right" if params.arguments.get("direction") == "right" else "left")


async def circle_refusal():
    """The result that says why no circle is possible here, or None. hb_voice asks for it before its question, not after the yes."""
    try:
        value = await asyncio.to_thread(call, "/circle/room", {})
    except (OSError, ValueError):
        return None     # the same check stands before the turn itself
    return spoken(value) if value.get("status") in ("cannot_see", "no_room") and value.get("answer") else None


circle.refusal = circle_refusal


async def find(params):
    await invoke(params, "find_and_point")


async def approach(params):
    await invoke(params, "approach")


async def turn(params):
    await invoke(params, "turn", str(params.arguments.get("side", "")))


async def walk(params):
    """hb_voice lets this through only after the person said yes to its question, see camera_consent.py."""
    try:
        metres = float(params.arguments.get("distance_m"))
    except (TypeError, ValueError):
        metres = .5
    await invoke(params, "walk", "%s %.2f" % (params.arguments.get("direction", ""), metres))


STOP_WAIT_S, STOP_POLL_S = 6., .1   # a walk brakes, stops and gives its owner back within 1 to 3 s


async def cancel(params):
    """Says that it stopped only when the task is over, and nothing before that."""
    unconfirmed = {"status": "stop_unconfirmed", "answer": sayings.NOT_STOPPED}
    try:
        result = await asyncio.to_thread(call, "/cancel", {})
        task_id, end = result.get("task_id"), time.monotonic() + STOP_WAIT_S
        while result.get("status") == "cancel_requested" and task_id and time.monotonic() < end:
            task = await asyncio.to_thread(call, "/status", {"task_id": task_id})
            if task.get("status") == "fault":
                result = unconfirmed
            elif task.get("active") is False:
                result = {"status": "cancelled", "task_id": task_id, "answer": sayings.pick(sayings.STOPPED)}
            else:
                await asyncio.sleep(STOP_POLL_S)
        if result.get("status") == "cancel_requested" and (result.get("stop") or {}).get("status") == "stop_unconfirmed":
            result = unconfirmed  # the request for the stop failed, and the task did not end by itself either
    except Exception:
        result = unconfirmed
    await params.result_callback(result)


async def status(params):
    try:
        result = await asyncio.to_thread(call, "/status", {})
    except Exception:
        result = {"status": "unavailable", "answer": "Mình không biết việc đó tới đâu rồi."}
    await params.result_callback(reported(result))


def install():
    from hb_voice import vision_tools, gesture_tools
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    controller = vision_tools.VisionToolController
    if getattr(controller, "_r1_assistant_installed", False):
        return
    original_tools = controller.tools.fget
    replaced = {"turn_view", "walk_straight", "turn_circle", "find_and_point", "cancel_find", "approach_object", "cancel_approach",
                "approach_status", "cancel_task", "task_status"}

    def tools(self):
        available = [tool for tool in original_tools(self) if tool.name not in replaced]
        query = {"query": {"type": "string", "description": "Một vật đích và đặc điểm phân biệt."}}
        # FunctionSchema.handler is a read-only property: rebuild the schema with the gated handler instead.
        try:
            from hb_voice.camera_consent import MOVE_TOOLS  # hb_voice itself lets a walk through only after a yes to its question
        except ImportError:
            MOVE_TOOLS = ()  # an older hb_voice would start it without asking
        available = [FunctionSchema(name=tool.name, description=tool.description, properties=tool.properties,
                                    required=tool.required, handler=gated(tool.handler))
                     if tool.name in GATED and tool.handler is not None else tool for tool in available]
        side = {"side": {"type": "string", "enum": ["left", "right", "front"], "description": "Bên trái, bên phải của robot, hoặc nhìn thẳng lại."}}
        straight = {"direction": {"type": "string", "enum": ["forward", "backward"], "description": "Đi tới hoặc đi lùi."},
                    "distance_m": {"type": "number", "description": "Số mét người dùng nói; bỏ trống nếu không nói. Một bước là 0.3."}}
        around = {"direction": {"type": "string", "enum": ["left", "right"], "description": "Chiều người dùng nói; bỏ trống nếu không nói."}}
        for name, description, handler, properties, required in (
            ("turn_circle", "Xoay cả người trọn một vòng tại chỗ. Công cụ tự hỏi lại trước khi quay.", circle, around, []),
            ("turn_view", "Ngoảnh đầu và xoay hông sang trái, sang phải hoặc nhìn thẳng lại. Chân đứng yên.", turn, side, ["side"]),
            ("walk_straight", "Đi thẳng tới hoặc lùi lại một đoạn ngắn, không nhắm vào vật nào. Công cụ tự hỏi lại trước khi đi.", walk, straight, ["direction"]),
            ("find_and_point", "Chỉ dùng khi người dùng muốn tìm hoặc chỉ vào một vật mà KHÔNG bảo đi tới; nếu người dùng nói 'tìm và đi tới/đi đến' thì gọi approach_object.", find, query, ["query"]),
            ("approach_object", "Tìm vật, quay về phía vật rồi đi tới khi còn cách vật khoảng 1 m; nếu vật bị dời chỗ thì tự tìm lại và đổi hướng; tới nơi thì chỉ tay vào vật. Đích ước lượng chưa xác nhận khoảng cách thực.", approach, query, ["query"]),
            ("cancel_task", "Yêu cầu dừng ngay tác vụ robot đang thực hiện.", cancel, {}, []),
            ("task_status", "Đọc kết quả hoặc tiến độ tác vụ khi người dùng hỏi.", status, {}, []),
        ):
            if name in ("turn_view", "walk_straight", "turn_circle") and name not in MOVE_TOOLS:
                continue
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
            result = await asyncio.to_thread(call, path, payload)
        except Exception:
            result = {"ok": False, "status": "unavailable", "reason": "assistant_unavailable"}
        if promised := result.pop("promised", None):
            self.__dict__.setdefault("_promises", {})[call_id] = promised
        if command == "play" and result.get("ok") is not True and not result.get("answer") and "busy" not in str(result.get("status")):
            print("r1_assistant: gesture %s: %s" % (gesture_id, json.dumps(result, ensure_ascii=False)[:500]), file=sys.stderr, flush=True)
            result = {"ok": False, "status": result.get("status", "failed"), "answer": sayings.pick(sayings.TROUBLE)}
        return result

    original_gesture = gesture_tools.GestureToolController.perform_gesture

    async def perform_gesture(self, params, gesture_id):
        await original_gesture(self, params, gesture_id)
        if promised := self.__dict__.get("_promises", {}).pop(params.tool_call_id, None):
            after = asyncio.create_task(follow_promise(self, params, promised, gesture_id))
            _after.add(after)
            after.add_done_callback(_after.discard)

    install_tts_fallback()
    own_lines.register(confirm_order, begin_now, task_runs)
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
    gesture_tools.GestureToolController.perform_gesture = perform_gesture
    from hb_voice.deeds import ABILITIES
    vision_tools.VISION_TOOL_INSTRUCTIONS += "\n\n" + INSTRUCTIONS + "\n- " + ABILITIES
