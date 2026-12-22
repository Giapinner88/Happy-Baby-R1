"""T077: detector, projector, TTS, camera and control compete for memory. Arithmetic only, no memory is taken.

The TTS is part of "voice", a control simulation stands for "control". Sizes are whole MiB, rounded up, with their source
beside each. None was measured on a Jetson and none with all parts running together.
"""
import asyncio
import math
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid.budget import KEPT, OPTIONAL, decide  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402

GIB = 1024
# measured on x86 and written down
PROJECTOR = 836_180_256 / 2**20          # projector F16 file, test/ai_lab/local/manifest.json
MODEL_WITH_PROJECTOR = 5.87 * GIB        # GPU peak, Qwen3-VL-4B Q8 at context 2048, MODEL_BENCHMARKS.md L05
TOOL_PROCESS = 548_012 / 1024            # RSS of the whole Python tool process, specs/002 specialists.md
# measured on the robot, test/controller_lab/docs/HE_THONG_ROBOT.md: Orin NX with 15 GiB, about 1.2 GiB used at rest
BOARD, AT_REST = 15 * GIB, 1.2 * GIB
# planning hypothesis of docs/ai_improvement/JETSON_RESOURCE_EMULATION.md, not measured
CONTROL, RESERVE = 1 * GIB, 2 * GIB
SIZES = {
    "stop": 0,                            # assumed: a rule inside the voice process
    "control": CONTROL,                   # hypothesis: controller and DDS
    "voice": 512,                         # assumed: voice runtime with its TTS client
    "background": 256,                    # assumed
    "pose_check": 128,                    # assumed
    "projector": math.ceil(PROJECTOR),    # measured file
    "local_model": math.ceil(MODEL_WITH_PROJECTOR - PROJECTOR),  # derived from the two measured figures
    "hands": 128,                         # assumed
    "detector": math.ceil(TOOL_PROCESS),  # measured for the whole tool process, so too much rather than too little
    "camera": 256,                        # assumed
}
MUST = sum(SIZES[p] for p in KEPT)
ALL = sum(SIZES.values())


def test_everything_fits_on_the_documented_board():
    got = decide(SIZES, BOARD - AT_REST - RESERVE)
    assert got.drop == () and got.short_mib == 0 and got.load == tuple(SIZES)


@pytest.mark.parametrize("free,dropped", [
    (ALL - 1, ("background",)),
    (8 * GIB, ("background", "pose_check", "projector")),                 # text model stays: edge_8gb
    (6 * GIB, ("background", "pose_check", "projector", "local_model")),  # the detectors need no model: edge_6gb
    (MUST, OPTIONAL),
])
def test_optional_parts_go_first_in_the_order_of_the_plan(free, dropped):
    got = decide(SIZES, free)
    assert got.drop == dropped and got.short_mib == 0
    assert sum(SIZES[p] for p in got.load) <= free


@pytest.mark.parametrize("free", [MUST - 1, 100, 0, -500])
def test_what_must_stay_is_never_dropped(free):
    got = decide(SIZES, free)
    assert got.load == KEPT and got.drop == OPTIONAL and got.short_mib == MUST - free


def test_less_memory_never_brings_a_part_back():
    before = ()
    for free in range(math.ceil(ALL) + 64, -64, -64):
        got = decide(SIZES, free)
        assert set(KEPT) <= set(got.load) and got.drop == OPTIONAL[:len(got.drop)] and len(got.drop) >= len(before)
        assert got.short_mib == 0 and sum(SIZES[p] for p in got.load) <= free or got.drop == OPTIONAL
        before = got.drop


def test_only_what_is_there_is_switched_off():
    some = {p: SIZES[p] for p in ("camera", "control", "projector", "voice", "stop")}
    got = decide(some, MUST + SIZES["camera"])
    assert got.drop == ("projector",) and got.load == ("camera", "control", "voice", "stop")


def test_the_decision_changes_nothing_it_was_given():
    given = dict(SIZES)
    decide(given, 0)
    assert given == SIZES


@pytest.mark.parametrize("sizes,free", [
    ({"voice": None}, 1), ({"voice": -1}, 1), ({"voice": math.nan}, 1), ({"voice": "512"}, 1), ({"voice": 1}, None),
    ({"voice": 1}, math.inf), ({"radar": 1}, 1)])
def test_no_size_is_guessed(sizes, free):
    with pytest.raises(ValueError):
        decide(sizes, free)


def test_interruption_does_not_depend_on_what_was_switched_off():
    """With every optional part off: no local model, no camera. A turn is still cut and a running task still stopped."""
    assert decide(SIZES, MUST).load == KEPT
    w = World(sees=["dead"], cloud=["hang"])
    del w.d.models["local"]

    async def go():
        turn = asyncio.create_task(w.d.answer("Kể chuyện đi"))
        await asyncio.sleep(.01)
        w.d.cancel()
        return await turn

    assert asyncio.run(go()).end == "cancelled" and w.spoken == []
    w.d.busy = True
    assert w.ask("Dừng lại ngay").end == "tool"
