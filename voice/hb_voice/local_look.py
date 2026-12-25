"""The robot looks itself: fingers and shown numbers are read on the robot, and the picture is sent to nobody.

    question -> KB002 reads it (kb002/looking.py) -> the person has finished -> a new picture -> kb002/counting.py -> a sentence of KB002

Whenever this does not lead to an answer that is certain, the turn goes the way of every other look: the Realtime model calls inspect_camera,
behind the consent and with the picture that was just taken. Only the log says why.
"""
from __future__ import annotations

import functools
import os
import time
from pathlib import Path

from loguru import logger

from .kb002 import counting
from .kb002.eyes import Eyes
from .local_talk import HandOver

BUDGET_S = 1.8  # for one picture
MODELS = Path(__file__).resolve().parents[1] / "models"  # sent by ./hb_new.sh, checked with voice/config/models.sha256 as they are loaded
FILES = ("hands/palm_detection_full.onnx", "hands/hand_landmark_full.onnx", "digits/PP-OCRv6_det_small.onnx", "digits/PP-OCRv6_rec_small.onnx")
# The picture shows no fingers that could be shown better, so the model gets it.
NOT_FINGERS = frozenset({"no_hand", "holds_something"})


def worker(models: Path = MODELS) -> counting.Worker | None:
    """The process that looks, not started yet. HB_YOLOE_WORDS is the folder of the YOLOE of the assistant, see run_voice.sh."""
    if missing := [name for name in FILES if not (models / name).is_file()]:
        logger.warning("The robot does not count fingers itself, missing in {}: {}", models, ", ".join(missing))
        return None
    words = os.environ.get("HB_YOLOE_WORDS", "")
    if not (words and (Path(words) / "yoloe.classes.json").is_file()):
        logger.warning("Without the words of YOLOE hands are not looked for a second time from nearer")
        words = ""
    # The motors and the voice itself come first.
    return counting.Worker(["nice", "-n", "5", *counting.command(models, words)], env={**os.environ, "OMP_NUM_THREADS": "1"})


@functools.cache
def service_worker() -> counting.Worker | None:
    """One process for as long as the voice service runs. It ends by itself when the service does, because its socket closes then."""
    return worker()


class LocalLook:
    """`look` of the dispatcher. It raises HandOver instead of returning nothing."""

    UNITS = ("ngón", "số")

    def __init__(self, vision, consent, worker) -> None:
        self._vision, self._consent, self._worker = vision, consent, worker
        self._eyes = Eyes(worker, self._capture, budget_s=BUDGET_S)
        self.may_look = None  # async () -> bool, set for each turn, see TurnWire.may_look

    async def _capture(self):
        capture = await self._vision.picture()
        return capture.jpeg, time.monotonic()

    async def __call__(self, ledger, unit, grant):
        try:
            # A process that is still loading, that cannot load, or that is still at a late picture costs no time: this question goes to the model.
            if not self._worker.warm(.01) or self.may_look is None or not await self.may_look():
                logger.info("The robot does not look itself now, free={}", self._worker.free)
                raise HandOver("look")
            seen = await self._see(ledger, unit, grant)
            if seen is not None and seen.state == "unclear" and unit == "ngón" and seen.reason not in NOT_FINGERS:
                ledger.drop(seen)  # the hand moved, or it is half hidden: once more, at once
                ledger.grant(grant + "-again", ("capture", "process", "local", "remember"))
                seen = await self._see(ledger, unit, grant + "-again")
        except Exception as error:  # the camera is busy or broken
            logger.warning("The robot could not look itself: {!r}", error)
            raise HandOver("look") from error
        finally:
            self._worker.start()  # one that died loads again now and not at the next question
        if seen is None or seen.state != "ready" and (seen.state != "unclear" or unit != "ngón" or seen.reason in NOT_FINGERS):
            raise HandOver("look")
        self._consent.spend()
        return seen

    async def _see(self, ledger, unit, grant):
        began = time.monotonic()
        seen = await self._eyes(ledger, unit, grant)
        logger.info("The robot looked itself for {} in {:.0f} ms: {} ({})", unit, (time.monotonic() - began) * 1000,
                    seen.value.amount if seen and seen.value else "no number", seen.reason if seen else "refused")
        return seen
