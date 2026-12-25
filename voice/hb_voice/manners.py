"""What the robot is doing in the conversation, for the small motions that run_r1 plays: listening, thinking, talking.

The voice only says what is going on. run_r1 owns the motors: it chooses the clip, and it lets go for a walk, a search, a pointing or a gesture.
One word in a file, as with /run/hb/voice_speaking: "listen", "think", "talk" or nothing, with " head" behind it when something stands so near
that the arms could touch it. A file that is older than a second counts as nothing, so a voice that has died moves nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path

from . import settings

MARKER = Path("/run/hb/voice_manner")
SEEN = "/run/hb-approach/seen.sock"   # the watcher of the YOLO process, see arm_room.py
ARMS_M = .50     # the arms of these motions reach 0.40 m to the front of the pelvis, and arm_room keeps 0.10 m
LOOK_S = 1.      # how often it asks what stands in front
STEP_S = .1
FRESH_S = .4     # run_r1 forgets after 1 s
HOME_S = .7      # after the last word the head turns with 0.2 rad/s at most: 2 pixels in 1/60 s. A count of fingers has only 1.8 s
ON = True        # cu_chi_khi_noi in giong_noi.conf, see _as_set
_moved_at = float("-inf")   # when a word stood last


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


async def still() -> None:
    """Before a picture: wait until the head is nearly home and slow. No wait when no motion was on, and `follow` starts none while a picture is due."""
    await asyncio.sleep(max(0., _moved_at + HOME_S - time.monotonic()))


def write(word: str, path=MARKER) -> None:
    if not word:
        Path(path).unlink(missing_ok=True)
        return
    part = Path(str(path) + ".part")   # run_r1 never reads half a word
    part.write_text(word + "\n")
    os.replace(part, path)


async def follow(state, path=MARKER, room=room_for_arms) -> None:
    """`state()` is asked ten times a second. It never waits for the robot and nothing in the conversation waits for it."""
    global _moved_at
    told, told_at, looked_at, free = None, 0., -LOOK_S, False
    try:
        while True:
            now = time.monotonic()
            try:
                word = state() if ON else ""
                if word and now - looked_at >= LOOK_S:
                    looked_at, free = now, await asyncio.to_thread(room)
                word = word + " head" if word and not free else word
                if word != told or word and now - told_at >= FRESH_S:
                    write(word, path)
                    told, told_at = word, now
                if word:
                    _moved_at = now
            except Exception as exc:   # the conversation goes on without the motions
                if told is not False:
                    print("hb_voice: manners: %r" % exc, file=sys.stderr, flush=True)
                told = False
            await asyncio.sleep(STEP_S)
    finally:
        write("", path)
