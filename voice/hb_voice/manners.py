"""What the robot is doing in the conversation, for the small motions that run_r1 plays: listening, thinking, talking.

The voice only says what is going on. run_r1 owns the motors: it chooses the clip, and it lets go for a walk, a search, a pointing or a gesture.
One word in a file, as with /run/hb/voice_speaking: "listen", "think", "agree", "decline", "short", "story" (or legacy "talk") or nothing, with " head" behind it when something stands so near
that the arms could touch it. A file that is older than a second counts as nothing, so a voice that has died moves nothing.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import socket
import sys
import time
from pathlib import Path
from unicodedata import normalize

from . import settings

MARKER = Path("/run/hb/voice_manner")
SEEN = "/run/hb-approach/seen.sock"   # the watcher of the YOLO process, see arm_room.py
AGENT_PORT = 5572
# Temporarily disable camera-based front-room arm blocking for conversational manners
# (matches assistant/runtime/r1_assistant/backends.py FRONT_ROOM_CHECK_ENABLED = False).
FRONT_ROOM_CHECK_ENABLED = False
ARMS_M = .40     # max URDF hand reach across tro_chuyen is 0.374 m (0.24-0.27 m for low agree/decline); matches normal chat distance
LOOK_S = .5      # how often it asks what stands in front (matches 2 Hz watcher)
BUSY_S = .25     # how often it checks whether r1_assistant still runs a task
STEP_S = .1
FRESH_S = .4     # run_r1 forgets after 1 s
HOME_S = .7      # fallback wait when head_state telemetry is unavailable
STILL_SPEED_RAD_S = .15    # <= 8.6 deg/s (~1.3 px blur at 1/60 s)
STILL_HOME_RAD = .14       # <= 8 deg from neutral head pose
STILL_MAX_S = .85          # hard cap so local_look keeps its 1.8 s budget
STILL_POLL_S = .04
STILL_RETRACT_LAG_S = .12  # >= one 100 ms PollVoiceManner tick after clearing MARKER
ON = True        # cu_chi_khi_noi in giong_noi.conf, see _as_set
TALK_WORDS = frozenset({"talk", "agree", "decline", "short", "story"})
AGREE_HOLD_S = 2.8    # let the opening nod + low hand finish before chaining into follow-up speech
DECLINE_HOLD_S = 3.0  # let the opening head-shake + soft sweep finish before follow-up speech
STORY_AFTER_S = 3.5   # streaming replies speaking past this promote to varied story motions

_SILENT_WHY = frozenset({"lost_person", "unsafe_motion", "stop"})
_STORY_WHY = frozenset({"story", "riddle", "about"})
_AGREE_WHY = frozenset({"correction_ack", "memory", "check_in"})
_DECLINE_WHY = frozenset({
    "refusal", "no_scene_vision", "no_gesture", "no_action", "clarify_needed",
    "it has no such movement", "trouble", "not_found",
})
_STORY_ASK = re.compile(
    r"\b(?:kể|chuyện|truyện|bài thơ|đọc thơ|giải thích|hướng dẫn)\b"
)
_DECLINE_OPEN = re.compile(
    r"^(?:không|hông|nỏ|chưa|chẳng|đâu có|tiếc quá|tiếc ghê|xin lỗi)\b"
)
_DECLINE_CUE = re.compile(
    r"\b(?:không ăn|hông ăn|nỏ ăn|không phải nhân viên|nỏ phải nhân viên|không ăn ngủ|không ăn uống|"
    r"chưa tự làm|chưa tự mần|chưa làm được|chưa mần|chưa biết rõ|chưa biết chắc|chưa có đáp án|"
    r"nghĩ mãi chưa ra|chưa kịp ra|chưa hiểu ý|chưa nghe rõ|chưa thấy|chưa chộ|hơi mờ|đang hơi vướng|"
    r"chưa thực hiện ngay|vượt quá khả năng|hơi khó với|không được đâu|chịu thôi|chưa rõ lắm|"
    r"không có thông tin|chưa có thông tin|không thể|chưa thể|chưa đi thành vòng|vòng quanh thì mình chịu)\b"
)
_AGREE_OPEN = re.compile(
    r"^(?:đúng rồi|chuẩn luôn|chuẩn rồi|có chứ|được chứ|được luôn|được nha|được nè|được thôi|"
    r"dạ đúng|dạ vâng|dạ có|dạ được|vâng|ừ đúng|ừm đúng|ừ|ok|tất nhiên|chắc chắn|"
    r"mình nghe rõ|nghe rõ rồi|mình nhớ rồi|nhất trí|đồng ý|chính xác|rất sẵn lòng|sẵn sàng)\b"
)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w ]+", " ", normalize("NFC", text or "").lower()).split())


def _sentence_count(text: str) -> int:
    return len([part for part in re.split(r"[.!?\n]+", text or "") if part.strip()])


def classify_talk(why: str = "", text: str = "", question: str = "", elapsed_s: float = 0.0) -> str:
    """Pick the conversational talking group from KB002 why, reply text, question, and speech duration."""
    why_base = (why or "").split(",", 1)[0].strip().lower()
    if why_base in _SILENT_WHY:
        return ""
    said = _norm(text)
    asked = _norm(question)
    words = said.split()
    sentences = _sentence_count(text)
    is_long = why_base in _STORY_WHY or bool(_STORY_ASK.search(asked)) or len(words) >= 26 or sentences >= 3

    is_decline = why_base in _DECLINE_WHY or bool(_DECLINE_OPEN.search(said)) or bool(_DECLINE_CUE.search(said))
    if is_decline:
        if elapsed_s >= DECLINE_HOLD_S and (len(words) >= 18 or sentences >= 2):
            return "story" if is_long and len(words) >= 30 else "short"
        return "decline"

    is_agree = why_base in _AGREE_WHY or bool(_AGREE_OPEN.search(said))
    if is_agree:
        if elapsed_s >= AGREE_HOLD_S:
            if is_long:
                return "story"
            if len(words) >= 12 or sentences >= 2:
                return "short"
        return "agree"

    if is_long or elapsed_s >= STORY_AFTER_S:
        return "story"
    return "short"
_moved_at = float("-inf")   # when a word stood last
_active_path = MARKER
_active_word = ""


def _as_set() -> None:
    """Called again when the file of the settings changes."""
    global ON
    ON = settings.number("cu_chi_khi_noi") > 0


_as_set()
settings.TOLD.append(_as_set)


def room_for_arms(path=SEEN) -> bool:
    """False also when nobody knows: these motions are never needed, so the head alone is enough then."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(.2)
            s.connect(path)
            s.sendall(b'{"op": "front"}\n')
            things = json.loads(s.makefile().readline()).get("things")
    except (OSError, ValueError):
        return False
    return things is not None and not any(t["distance_m"] < ARMS_M and not t.get("low") for t in things)


def head_state(port=AGENT_PORT) -> dict | None:
    """Read-only head pose and speed from robot_agent (never renews motion leases), or None when unavailable."""
    try:
        with socket.create_connection(("127.0.0.1", port), .08) as s:
            s.settimeout(.08)
            s.sendall(b'{"method": "head_state", "params": {}}\n')
            reply = json.loads(s.makefile("r").readline(4096) or "{}").get("result")
    except (OSError, ValueError):
        return None
    if not isinstance(reply, dict) or "unavailable" in reply:
        return None
    keys = ("pitch_rad", "yaw_rad", "dpitch_rad_s", "dyaw_rad_s")
    if not all(isinstance(reply.get(k), (int, float)) and math.isfinite(reply[k]) for k in keys):
        return None
    return reply


async def still(head=None) -> None:
    """Before a picture: clear the manner marker at once and wait until the head is slow/near home (bounded by STILL_MAX_S)."""
    global _active_word
    cleared_now = False
    if _active_word:
        write("", _active_path)
        _active_word = ""
        cleared_now = True
    probe = head if head is not None else (head_state if _active_path == MARKER else None)
    if probe is not None:
        began = time.monotonic()
        deadline = began + STILL_MAX_S
        slow_count = 0
        first = True
        while True:
            state = await asyncio.to_thread(probe)
            if state is None:
                if first:
                    break  # telemetry absent at first call -> fall back to HOME_S
                return
            first = False
            speed = max(abs(state["dpitch_rad_s"]), abs(state["dyaw_rad_s"]))
            offset = max(abs(state["pitch_rad"]), abs(state["yaw_rad"]))
            slow = speed <= STILL_SPEED_RAD_S
            near_home = offset <= STILL_HOME_RAD
            slow_count = slow_count + 1 if slow else 0
            elapsed = time.monotonic() - began
            if (not cleared_now or elapsed >= STILL_RETRACT_LAG_S) and ((slow and near_home) or slow_count >= 3):
                return
            if time.monotonic() >= deadline:
                return
            await asyncio.sleep(min(STILL_POLL_S, max(0., deadline - time.monotonic())))
    await asyncio.sleep(max(0., _moved_at + HOME_S - time.monotonic()))


def write(word: str, path=MARKER) -> None:
    if not word:
        Path(path).unlink(missing_ok=True)
        return
    part = Path(str(path) + ".part")   # run_r1 never reads half a word
    part.write_text(word + "\n")
    os.replace(part, path)


async def follow(state, path=MARKER, room=room_for_arms, busy=None) -> None:
    """`state()` is asked ten times a second. It never waits for the robot and nothing in the conversation waits for it."""
    global _moved_at, _active_path, _active_word
    _active_path, _active_word = Path(path), ""
    told, told_at, looked_at, checked_busy, free, running, prev_word = None, 0., -LOOK_S, -BUSY_S, not FRONT_ROOM_CHECK_ENABLED, False, ""
    try:
        while True:
            now = time.monotonic()
            try:
                raw_word = state() if ON else ""
                word = raw_word
                if not raw_word:
                    prev_word, running = "", False
                elif busy is not None:
                    if raw_word != prev_word or now - checked_busy >= BUSY_S:
                        running = bool(await busy())
                        now = time.monotonic()
                        checked_busy = now
                        raw_word = state() if ON else ""
                    prev_word = raw_word
                    word = "" if running else raw_word
                if FRONT_ROOM_CHECK_ENABLED:
                    if word in TALK_WORDS and now - looked_at >= LOOK_S:
                        looked_at, free = now, await asyncio.to_thread(room)
                        word = state() if ON else ""
                        if word and busy is not None and bool(await busy()):
                            running = True
                            checked_busy = time.monotonic()
                            word = ""
                        now = time.monotonic()
                else:
                    free = True
                word = word + " head" if word and (word not in TALK_WORDS or not free) else word
                if word != told or word and now - told_at >= FRESH_S:
                    write(word, path)
                    told, told_at = word, now
                _active_word = word
                if word:
                    _moved_at = now
            except Exception as exc:   # the conversation goes on without the motions
                if told is not False:
                    print("hb_voice: manners: %r" % exc, file=sys.stderr, flush=True)
                told = False
            await asyncio.sleep(STEP_S)
    finally:
        _active_word = ""
        write("", path)
