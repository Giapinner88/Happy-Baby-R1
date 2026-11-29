"""Quest thumbsticks -> normalized base command, and its UTB1 loopback packet.

Contract (mirrored by ``controller/src/input/TeleopReceiver.hpp``):

* Values are normalized to [-1, 1] in the R3 remote convention used by
  ``run_r1``: +vx forward, +vy left, +yaw turn left. ``run_r1`` multiplies them
  by its own slow/fast velocity limits; no m/s number is introduced here.
* Left stick drives translation, right stick x drives yaw. WebXR/vendor axes
  are x right = +1, y front = -1.
* UTB1 (20 bytes, little-endian): uint32 magic 'UTB1', uint32 seq, float vx,
  vy, yaw. The sidecar sends it right after an enabled H4 UTL1 frame with the
  same seq. ``run_r1`` honours it only while that UTL1 stream is ACTIVE.
"""
from __future__ import annotations

import math
import struct
from typing import Any

BASE_MAGIC = 0x31425455  # "UTB1"
BASE_PACKET = struct.Struct("<II3f")
ZERO = (0.0, 0.0, 0.0)


def quest_base_stick(left_xy: Any, right_xy: Any) -> dict[str, float]:
    """Map vendor thumbstick vectors; any malformed axis yields all zeros."""
    zero = {"vx": 0.0, "vy": 0.0, "yaw": 0.0}
    try:
        lx, ly = (float(value) for value in left_xy)
        rx, ry = (float(value) for value in right_xy)
    except (TypeError, ValueError):
        return zero
    if not all(math.isfinite(value) for value in (lx, ly, rx, ry)):
        return zero

    def clamp(value: float) -> float:
        return 0.0 if value == 0.0 else max(-1.0, min(1.0, value))

    return {"vx": clamp(-ly), "vy": clamp(-lx), "yaw": clamp(-rx)}


def parse_base_stick(value: Any) -> tuple[float, float, float] | None:
    """Strictly validate a wire ``base_stick``; raise ValueError if malformed."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("base_stick must be an object")
    result = []
    for key in ("vx", "vy", "yaw"):
        item = value[key]
        if type(item) not in (int, float):
            raise ValueError(f"base_stick.{key} must be a number")
        item = float(item)
        if not math.isfinite(item) or abs(item) > 1.0:
            raise ValueError(f"base_stick.{key} outside [-1, 1]")
        result.append(item)
    return tuple(result)  # type: ignore[return-value]


def encode_base(sequence: int, stick: tuple[float, float, float]) -> bytes:
    return BASE_PACKET.pack(BASE_MAGIC, sequence, *stick)
