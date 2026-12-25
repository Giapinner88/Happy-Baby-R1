"""Changes the set of sentences and the other live settings while the robot runs, see lines.py and settings.py.

Nothing restarts: the microphone, the conversation, the assistant and above all the motor owner go on. The change waits until nobody
speaks and no walk, search, pointing or gesture runs. A set whose sound is not on the disk is refused and the present one stays.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from loguru import logger

from . import lines, own_lines, settings

LOOK_S = 1.0  # how often the file is looked at; it costs nothing
STATUS = Path("/run/hb/giong_noi.json")  # for integration/scripts/giong_noi.py


def wanted() -> str:
    """The set in the settings file; without the file the one in the environment."""
    for problem in settings.read()[1]:
        logger.error("{}", problem)
    name = settings.given().get("bo_cau") or lines.STANDARD
    if name not in lines.names():
        logger.error("There is no set of sentences {!r}, the robot keeps {}", name, lines.active())
        return lines.active()
    return name


def note(state: str, name: str, reason: str = "") -> None:
    path = Path(os.environ.get("HB_LINES_STATUS") or STATUS)
    try:
        new = path.with_suffix(".new")
        new.write_text(json.dumps({"state": state, "active": lines.active(), "wanted": name, "reason": reason, "pid": os.getpid(), "at": time.time()},
                                  ensure_ascii=False), encoding="utf-8")
        new.replace(path)
    except OSError as error:
        logger.debug("No status of the set of sentences: {}", error)


def usable(name: str, sound_missing) -> tuple[lines.LineSet | None, str]:
    """(the set, why it cannot be used). `sound_missing(set)`: how many of its sentences have no sound on the disk."""
    try:
        found = lines.load(name, own_lines.LINES)
        if found is not None and (count := sound_missing(found)):
            raise ValueError(f"thiếu tiếng làm sẵn của {count} câu")
        return found, ""
    except ValueError as error:
        return None, str(error)


def refuse(name: str, why: str) -> None:
    logger.error("The set of sentences {} is not used, the robot keeps {}: {}", name, lines.active(), why)
    note("refused", name, why)


def begin(sound_missing=lambda found: 0) -> None:
    """At the start, before anything was said."""
    for tell in settings.TOLD:
        tell()
    name = wanted()
    if name != lines.active():
        found, why = usable(name, sound_missing)
        if why:
            refuse(name, why)
            return
        lines.use(found)
    note("active", name)


async def follow(*, idle, busy=None, sound_missing=lambda found: 0, changed=None, take=None, look_s: float = LOOK_S) -> None:
    """Runs beside the voice. idle(): nobody speaks and nothing is said. await busy(): a task of the robot runs. `sound_missing` None: the
    Realtime voice speaks, which has no sets. await take(): the loudness, and settings.TOLD the rest that needs no restart; also once at the
    beginning, because a new session starts with the settings that the service was started with."""
    async def free() -> bool:
        return idle() and not (busy is not None and await busy()) and idle()

    waiting, others, stamp = None, False, object()  # the set that waits; whether the other settings wait; the file as it was when it was read last
    while True:
        await asyncio.sleep(look_s)
        try:
            path = settings.where()
            now = (path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None
            if now != stamp:  # saved again, perhaps with the same words: the command wants an answer
                stamp, others = now, True
                waiting = wanted() if sound_missing is not None else None
                if waiting is not None and waiting == lines.active():
                    note("active", waiting)
                    waiting = None
            if others and await free():
                others = False
                if take is not None:
                    await take()
                for tell in settings.TOLD:
                    tell()
            if waiting is None:
                continue
            found, why = await asyncio.to_thread(usable, waiting, sound_missing)
            if why:
                refuse(waiting, why)
                waiting = None
            elif not await free():
                note("waiting", waiting)
            else:
                name, waiting = waiting, None
                lines.use(found)  # from here on every sentence is one of the new set
                if changed is not None:
                    await changed()
                note("active", name)
        except Exception as error:
            logger.error("Changing the set of sentences failed: {!r}", error)
