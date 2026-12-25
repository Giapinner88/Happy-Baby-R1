"""External HB voice extension; loaded before hb_voice.app, without source edits."""
import asyncio
import fcntl
import json
import math
import os
from pathlib import Path
import random
import sys
import time
from typing import NamedTuple
from urllib import error, request

from . import trouble

# The hb_voice internals this module patches and calls. Must equal hb_voice.ASSISTANT_INTERFACE; raise both together.
VOICE_INTERFACE = 2

INSTRUCTIONS = """
# Tác vụ thống nhất
- Trò chuyện bình thường bằng tiếng Việt. Chỉ gọi công cụ khi đúng yêu cầu.
- Tìm/chỉ vật: find_and_point. Đi tới/tiến lại gần vật: approach_object (tự tìm,
  quay về phía vật rồi đi tới; không gọi find_and_point trước).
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
            await Waiting(time.monotonic(), "look").say_taken(params)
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
    if out.get("answer") in trouble.LINES:
        out["answer"] = trouble.say(out["answer"])  # a gesture may have said the same one just before
    return out


def reported(state):
    """The same for a question about the task: what it is and how it ended, and no `reason` that the model could make a sentence of."""
    result = state.get("result") if isinstance(state.get("result"), dict) else {}
    out = {k: state[k] for k in ("active", "mode", "action", "query", "gesture_id", "stage") if k in state}
    return {**out, **spoken({**state, **{k: result[k] for k in ("answer",) if result.get(k)}})}


# Said by the robot itself as soon as an order is taken. It does not repeat the order (the user, 2026-12-24). No question, or the person
# answers it. No promise to walk, which may still be refused. About 1 s, so that it is over when YOLO has found the thing.
TAKEN = {
    "find_and_point": ("Ok, làm liền nha!", "Được luôn!", "Rồi, để mình coi thử nha!", "Nghe rõ rồi nha!", "Dạ, mình coi liền!", "Ừ, để mình xem!", "Tuân lệnh!",
        "À, mình ngó thử nha!", "Được nè, chờ mình xíu!", "Hiểu rồi nha!", "Để đó cho mình!", "Để mình lo nha!", "Rõ rồi bạn ơi!", "Sẵn sàng luôn!"),
    "approach": ("Để mình coi đường trước nha!", "Nghe rõ rồi nha!", "Dạ, mình coi lối trước!", "Ừ, chờ mình chút nha!", "Hiểu rồi, mình coi đường đã!",
        "Cho mình ngó đường chút nha!", "Xem đường cái đã nha!", "Rõ rồi bạn ơi!", "À, mình dò đường chút nha!", "Được nè, chờ mình xíu!"),
    "look": ("Ừ, mình nhìn liền nha!", "Rồi, để mình xem!", "Để mình nhìn thử nha!", "Chờ mình coi chút nha!", "À, mình nhìn kỹ nha!", "Ok, mình ngó cái nha!",
        "Cho mình nhìn kỹ chút!", "Xíu nha, mình coi liền!", "Dạ, để mình coi cho rõ!", "Mình nhìn rồi trả lời nha!", "Khoan, nhìn cho chắc đã!",
        "Để mình căng mắt coi nha!"),
    "turn": ("Ok, mình quay nè!", "Quay liền nha!", "Có ngay!", "Dạ, quay đây!", "Được luôn nha bạn!", "Mình xoay người chút nha!", "Để mình đổi hướng nha!",
        "Rồi, mình xoay nè!", "Rõ hướng rồi nha!", "Theo ý bạn liền!", "Dễ thôi, xoay nè!", "Nghe lời bạn nè!"),
    "walk": ("Ok, mình đi nha!", "Rồi, mình đi từ từ nè!", "Dạ, mình đi đây!", "Có ngay, mình bước đây!", "Xuất phát nha!", "Mình bước từng bước nha!",
        "Một đoạn ngắn thôi nha!", "Vậy mình bước nha!", "Cảm ơn bạn, mình đi nha!", "Coi mình bước nè!", "Thong thả mình đi nha!",
        "Được rồi, mình đi nè!"),
    "circle": ("Ok, mình quay một vòng nè!", "Rồi, coi mình xoay nha!", "Dạ, mình bắt đầu quay đây!", "Có ngay, một vòng nha!", "Coi mình quay nè!",
        "Ok, xoay một vòng liền nha!", "Rồi, quay tròn cho bạn coi!",
        "Vậy mình xoay từ từ nha!", "Cảm ơn bạn, mình quay nha!", "Được rồi, xoay vòng nè!")}


class Lines(NamedTuple):
    front: tuple
    around: tuple
    more: tuple
    long: tuple


# Said while it has to search on, in this order: the first one fits what the robot does just then, the second says that nothing was found
# yet, the later ones that it takes long. None of them may claim that something was seen or done, or that it is nearly over.
WAITING = Lines(
    front=("Để mình nhìn kỹ hơn một chút nha.", "Chỗ này mình coi kỹ chút nha.", "Khoan nha, mình nhìn thêm cho chắc.", "Đợi mình xíu, mình đang ngó kỹ nè.",
        "Cho mình thêm chút xíu để coi kỹ nha."),
    around=("Để mình quay qua mấy phía coi thử nha.", "Mình ngó sang hướng khác thử nha.", "Chờ mình nhìn qua mấy phía nha.",
        "Đổi góc nhìn chút, mình coi tiếp nha.", "Để mình nhìn quanh một chút nha.", "Đợi xíu, mình tìm quanh đây nha.",
        "Mình xoay qua chỗ khác tìm thử nha."),
    more=("Chưa thấy, mình tìm tiếp nha.", "Mình coi một lúc rồi mà chưa thấy.", "Chưa ra nữa, để mình ngó thêm nha.", "Hơi khó tìm à nha, mình coi tiếp nè.",
        "Đợi mình tí nha, mình chưa tìm xong.", "Mình vẫn đang tìm, bạn chờ mình chút nha.", "Ủa, chưa thấy ta, để mình ngó tiếp nha.",
        "Từ từ nha, mình còn đang kiếm nè."),
    long=("Lâu hơn mình tưởng, bạn thông cảm nha.", "Cảm ơn bạn đã chờ, mình còn đang tìm nha.", "Kiếm nãy giờ chưa ra, mà mình chưa chịu thua đâu.",
        "Ca này khó à nha, để mình tìm thêm.", "Nãy giờ mình vẫn chưa thấy, để tìm thêm nha.", "Để bạn đợi lâu quá, mình vẫn đang tìm nè.",
        "Tìm hơi lâu rồi, bạn kiên nhẫn với mình nha.", "Khó thiệt chứ, mình vẫn đang ráng tìm nè."))
TAKEN_S = 1.5   # later than this the first sentence would no longer sound like an answer to the order
RETRY_S = .2    # somebody still speaks, or the turn is not confirmed yet
# The next three are set by giong_noi.conf, see wait_as_set.
LOOK_S = 2.     # the user, 2026-12-24: a search of more than 2 s must not be silent
AGAIN_S = 5.    # the user, 2026-12-24: about every 5 s while the search goes on
MOST = 5        # then silence, or it becomes noise
_said_last = []
_newest = [None]  # the call that was taken last: a replaced task does not say that it is still looking


def choose(lines):
    recent = _said_last[-min(6, len(lines) - 2):]
    line = random.choice([l for l in lines if l not in recent])
    _said_last.append(line)
    del _said_last[:-6]
    return line


class Waiting:
    """Whether a sentence of the robot's own is due. The order is confirmed at once. After that the stage of the task decides, see
    service.search_stage: a thing that is in front, or was found, needs no word about looking, and neither does a walk to a known thing."""

    def __init__(self, now, action="find_and_point"):
        self.action, self.began = action, now
        self.stage, self.since, self.said_at, self.count = "", now, None, 0
        self.taken = False  # the last sentence was the confirmation
        self.waited = 0  # sentences about the search

    def confirms(self, now):
        return self.count == 0 and now - self.began < TAKEN_S

    def left_s(self, state, now):
        """Seconds until the next sentence, None while there is none to come. A service without stages counts as looking."""
        stage = state.get("stage", "looking")
        if stage != self.stage:
            self.stage, self.since = stage, now if self.stage else self.since  # the first look began with the order
        if self.confirms(now):
            return 0.
        if stage not in ("looking", "scanning") or self.count >= MOST:
            return None
        looked = 0. if stage == "scanning" else self.since + LOOK_S - now
        return max(0., looked, 0. if self.said_at is None else self.said_at + AGAIN_S - now)

    def kind(self):
        """Which sentence fits now."""
        return "long" if self.waited > 1 else "more" if self.waited else "front" if self.stage == "looking" else "around"

    def heard_already(self, params, now):
        """hb_voice confirms a clear order as soon as its words are known, see confirm_order: then not once more."""
        confirmed = getattr(getattr(params, "llm", None), "order_confirmed", None)
        if confirmed is not None and confirmed(params.tool_call_id):
            self.said_at, self.count, self.taken = now, 1, True

    async def say_taken(self, params):
        aside = getattr(getattr(params, "llm", None), "aside", None)
        try:
            if aside is not None:
                await aside(choose(TAKEN[self.action]))
        except Exception as exc:
            print("r1_assistant: confirmation: %r" % exc, file=sys.stderr, flush=True)

    async def step(self, params, state):
        """`state` was read just now. Returns the seconds until the next step that is due."""
        llm = getattr(params, "llm", None)
        aside, unheard = getattr(llm, "aside", None), getattr(llm, "aside_unheard", None)
        if aside is None or _newest[0] != params.tool_call_id:
            return None
        before, now = self.stage, time.monotonic()
        left = self.left_s(state, now)
        try:
            if left is None and before in ("", "looking", "scanning") and unheard is not None and not self.taken:
                await unheard()  # found while the sentence was still being made; a confirmation is right all the same
            elif left == 0.:
                confirms, last = self.confirms(now), list(_said_last)
                if await aside(choose(TAKEN[self.action] if confirms else getattr(WAITING, self.kind()))) is not False:
                    self.said_at, self.count, self.taken, self.waited = now, self.count + 1, confirms, self.waited + (not confirms)
                    return self.left_s(state, now)
                _said_last[:] = last  # nobody heard it
                left = RETRY_S if confirms else 0.
        except Exception as exc:
            print("r1_assistant: waiting line: %r" % exc, file=sys.stderr, flush=True)
            self.count = MOST
            return None
        return left


async def confirm_order(tool):
    """The confirmation of an order whose tool is not called yet. None when the service would refuse it at once, or still does
    something: then the answer to the call says what is going on."""
    from .service import teleop_start_state
    action = {"find_and_point": "find_and_point", "approach_object": "approach", "turn_view": "turn"}.get(tool)
    if action is None or teleop_start_state() != "off" or (await asyncio.to_thread(call, "/status", {})).get("active") is not False:
        return None
    return choose(TAKEN[action])


async def task_runs():
    """Whether a walk, a search, pointing or a gesture runs. Not known counts as yes."""
    try:
        return (await asyncio.to_thread(call, "/status", {})).get("active") is not False
    except Exception:
        return True


def wait_as_set():
    """How soon and how often it speaks while it searches, from giong_noi.conf. Called again when that file changes."""
    global LOOK_S, AGAIN_S, MOST
    from hb_voice.settings import number
    LOOK_S, AGAIN_S, MOST = number("cau_cho_bat_dau_s"), number("cau_cho_cach_nhau_s"), int(number("cau_cho_nhieu_nhat"))


async def begin_now():
    """The person does not want to wait for the end of a gesture. True: the order that waited for it begins."""
    try:
        return (await asyncio.to_thread(call, "/hurry", {})).get("status") == "hurried"
    except Exception as exc:
        print("r1_assistant: hurry: %r" % exc, file=sys.stderr, flush=True)
        return False


async def end_waiting(params):
    """The answer is known: a waiting sentence that is queued or playing ends now."""
    over = getattr(getattr(params, "llm", None), "aside_over", None)
    if over is not None:
        try:
            await over()
        except Exception as exc:  # the answer still comes, after the sentence
            print("r1_assistant: waiting line not cut: %r" % exc, file=sys.stderr, flush=True)


AFTER_S, AFTER_POLL_S = 60., .5  # the longest hold of the arm is 12 s
REMARK_S = 8.  # how long the sentence about a failed arm waits for the end of the one before it
_after = set()


async def correct(params, task_id):
    """The answer was given while the arm was on its way. If the arm then did not follow, the end of the task says so, once."""
    remark = getattr(getattr(params, "llm", None), "remark", None)
    try:
        end, text = time.monotonic() + AFTER_S, None
        while remark is not None and time.monotonic() < end:
            await asyncio.sleep(AFTER_POLL_S)  # not /status/wait: that returns at once while "say" is there
            state = await asyncio.to_thread(call, "/status", {"task_id": task_id})
            if state.get("task_id") != task_id or state.get("replaced_by"):
                return
            if not state.get("active"):
                text = (state.get("result") or {}).get("correction")
                break
        end = time.monotonic() + REMARK_S
        while text and _newest[0] == params.tool_call_id and time.monotonic() < end:
            if await remark(text, params.tool_call_id) is not False:  # said, or the person has begun something new
                return
            await asyncio.sleep(min(.2, AFTER_POLL_S))
    except Exception as exc:
        print("r1_assistant: end of the task: %r" % exc, file=sys.stderr, flush=True)


# Said when a gesture that was promised begins.
KEPT = {"wave": "Chào cả nhà nha!", "heart": "Tặng bạn một trái tim nè!", "handshake": "Rất vui được gặp bạn nha!",
        "cool_pose": "Tới lượt tạo dáng ngầu nè!", "determined": "Cố lên nào!", "give_gift": "Một món quà dành cho bạn nè!"}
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
        text = KEPT[gesture_id] if began else (state.get("result") or {}).get("answer") or trouble.say()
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
    if send is not None:  # otherwise Pipecat sends it with the next message, and asks for an answer to it then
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
        if admitted.get("status") not in ("accepted", "checking"):
            await params.result_callback(spoken(admitted))
            return
        task_id = admitted["task_id"]
        began, lost_at = time.monotonic(), None
        _newest[0] = params.tool_call_id
        waiting = Waiting(began, action)
        waiting.heard_already(params, began)
        due_s = await waiting.step(params, {})
        while time.monotonic() - began < TASK_LIMIT_S:
            left_ms = int((TASK_LIMIT_S - (time.monotonic() - began)) * 1000)
            due_ms = STATUS_WAIT_MS if not due_s else math.ceil(due_s * 1000)  # due but not possible now: with the next poll
            try:
                state = await asyncio.to_thread(call, "/status/wait", {
                    "task_id": task_id, "wait_ms": max(50, min(STATUS_WAIT_MS, left_ms, due_ms)), "stage": waiting.stage or "looking"})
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
                await end_waiting(params)
                # "say": the arm is on its way to the object; the task goes on and lowers it without this call
                await params.result_callback(spoken(dict(state.get("result", state) if ended else state["say"], task_id=task_id)))
                if not ended:
                    after = asyncio.create_task(correct(params, task_id))
                    _after.add(after)
                    after.add_done_callback(_after.discard)
                return
            due_s = await waiting.step(params, state)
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
                                      "answer": trouble.NOT_STOPPED})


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


STOPPED = ("Mình dừng rồi nhé.", "Xong, mình dừng rồi nè.", "Mình ngừng lại rồi nha.", "Rồi nha, mình dừng hẳn rồi.", "Ok, mình đã dừng rồi đó.")
STOP_WAIT_S, STOP_POLL_S = 6., .1   # a walk brakes, stops and gives its owner back within 1 to 3 s


async def cancel(params):
    """Says that it stopped only when the task is over, and nothing before that."""
    unconfirmed = {"status": "stop_unconfirmed", "answer": trouble.NOT_STOPPED}
    try:
        result = await asyncio.to_thread(call, "/cancel", {})
        task_id, end = result.get("task_id"), time.monotonic() + STOP_WAIT_S
        while result.get("status") == "cancel_requested" and task_id and time.monotonic() < end:
            task = await asyncio.to_thread(call, "/status", {"task_id": task_id})
            if task.get("status") == "fault":
                result = unconfirmed
            elif task.get("active") is False:
                result = {"status": "cancelled", "task_id": task_id, "answer": choose(STOPPED)}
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
    import hb_voice
    theirs = getattr(hb_voice, "ASSISTANT_INTERFACE", None)
    if theirs != VOICE_INTERFACE:
        message = ("assistant interface %s but hb_voice interface %s: install both from the same folder with ./hb_new.sh (docs/deploy.md)"
                   % (VOICE_INTERFACE, theirs))
        print(message, file=sys.stderr, flush=True)  # sitecustomize only prints the type of the error
        raise RuntimeError(message)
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
            ("find_and_point", "Tìm và chỉ một vật; có thể hỏi lại nếu nhiều vật phù hợp.", find, query, ["query"]),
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
            result = {"ok": False, "status": result.get("status", "failed"), "answer": trouble.say()}
        return result

    original_gesture = gesture_tools.GestureToolController.perform_gesture

    async def perform_gesture(self, params, gesture_id):
        await original_gesture(self, params, gesture_id)
        if promised := self.__dict__.get("_promises", {}).pop(params.tool_call_id, None):
            after = asyncio.create_task(follow_promise(self, params, promised, gesture_id))
            _after.add(after)
            after.add_done_callback(_after.discard)

    install_tts_fallback()
    try:
        from hb_voice import own_lines
        from .backends import PREPARED as FOUND
        from .way_lines import PREPARED
        own_lines.register([line for lines in (*TAKEN.values(), *WAITING, STOPPED, FOUND, PREPARED, KEPT.values(), trouble.LINES, trouble.NOT_POINTED) for line in lines],
                           confirm_order, begin_now, task_runs)
        from hb_voice import settings
        wait_as_set()
        if wait_as_set not in settings.TOLD:
            settings.TOLD.append(wait_as_set)
    except (ImportError, AttributeError):
        pass  # an older hb_voice: the overlay confirms the order when the tool is called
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
