"""What the robot is doing in the conversation, for the small motions that run_r1 plays: listening, thinking, talking.

The voice only says what is going on. run_r1 owns the motors: it chooses the clip, and it lets go for a walk, a search, a pointing or a gesture.
One word in a file, as with /run/hb/voice_speaking: "listen", "think", "talk" or nothing, with " head" behind it when something stands so near
that the arms could touch it. A file that is older than a second counts as nothing, so a voice that has died moves nothing.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import socket
import sys
import time
from pathlib import Path

from . import settings

MARKER = Path("/run/hb/voice_manner")
SEEN = "/run/hb-approach/seen.sock"   # the watcher of the YOLO process, see arm_room.py
AGENT_PORT = 5572
ARMS_M = .50     # the arms of these motions reach 0.40 m to the front of the pelvis, and arm_room keeps 0.10 m
LOOK_S = 1.      # how often it asks what stands in front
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
    told, told_at, looked_at, checked_busy, free, running, prev_word = None, 0., -LOOK_S, -BUSY_S, False, False, ""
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
                if word == "talk" and now - looked_at >= LOOK_S:
                    looked_at, free = now, await asyncio.to_thread(room)
                    word = state() if ON else ""
                    if word and busy is not None and bool(await busy()):
                        running = True
                        checked_busy = time.monotonic()
                        word = ""
                    now = time.monotonic()
                word = word + " head" if word and (word != "talk" or not free) else word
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
