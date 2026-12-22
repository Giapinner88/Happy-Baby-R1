"""What stays loaded when memory is short (T077). Pure: the caller gives measured or assumed sizes, nothing is read here.

plan.md, "Complexity Tracking": short of RAM, stop background work, drop the costly extra check, then drop features.
Stop and interruption, control and the voice never go.
"""
import math
from typing import NamedTuple

KEPT = ("stop", "control", "voice")
# The first goes first. The projector goes before its model and the detectors before the camera, which they need.
# The order among the features is a choice of this lab that no measurement backs.
OPTIONAL = ("background", "pose_check", "projector", "local_model", "hands", "detector", "camera")


class Decision(NamedTuple):
    load: tuple       # the parts that stay
    drop: tuple       # the parts switched off, first to go first
    short_mib: float  # still missing although only what must stay is left, 0 when it fits


def decide(sizes_mib, free_mib):
    """`sizes_mib` is {part: MiB} of all that wants to run, `free_mib` what these parts may use together."""
    unknown = sorted(set(sizes_mib) - {*KEPT, *OPTIONAL})
    if unknown:
        raise ValueError("unknown part: " + ", ".join(unknown))
    for name, size in (*sizes_mib.items(), ("free", free_mib)):
        # a missing size is never guessed; free memory may be below zero when others already took too much
        if type(size) not in (int, float) or not math.isfinite(size) or size < 0 and name != "free":
            raise ValueError("no usable size for " + name)
    need, drop = math.fsum(sizes_mib.values()), []
    for part in OPTIONAL:
        if need <= free_mib:
            break
        if part in sizes_mib:
            drop.append(part)
            need = math.fsum(size for name, size in sizes_mib.items() if name not in drop)  # no rounding drift
    return Decision(tuple(p for p in sizes_mib if p not in drop), tuple(drop), max(0, need - free_mib))
