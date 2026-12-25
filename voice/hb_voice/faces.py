"""The robot knows again who asked to be remembered: one picture for one greeting or one request, looked at on the robot, sent to nobody.

    "Chào R1"            -> a picture -> the numbers of the face -> people.json -> "Chào An, rất vui được gặp lại!"
    "nhớ mặt mình nhé"   -> name and consent, see kb002/dispatch.py -> a picture -> people.json

Only numbers and names are kept, in the state folder of the service, never a picture. The log says how a look ended, not who it was.
"""
from __future__ import annotations

import asyncio
import functools
import io
import os
import time
from pathlib import Path

from loguru import logger

from .kb002 import face_model
from .kb002.person_identity import FaceSample, PersonStore
from .local_look import MODELS

FOLDER = "faces"
FILES = (face_model.FIND, face_model.DESCRIBE)
NAME = "people.json"
MATCH = 0.45   # see docs/voice.md for the measurement
MARGIN = 0.08  # to the second best person
ARM_S = 4.0  # to be remembered waits this long for a robot arm that may be in the picture
TRIES = 3  # pictures for one request to be remembered: people blink and turn away


def open_store(path) -> PersonStore:
    return PersonStore(path, encoder_version=face_model.VERSION, match_threshold=MATCH, margin_threshold=MARGIN)


def store_path() -> Path | None:
    """Beside the robot's own sentences in StateDirectory=. Without that folder nothing is kept: /run is empty after a boot."""
    folder = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
    return Path(folder) / NAME if folder else None


def load_model(models: Path = MODELS) -> face_model.FaceModel:
    """Every file as it was tested, or an error."""
    from .local_words import check
    check(models / FOLDER)
    return face_model.FaceModel(models / FOLDER)


def sample_of(model, jpeg: bytes, purpose: str) -> FaceSample:
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as image:
        seen = model(image.convert("RGB"), face_model.KEEP if purpose == "enroll" else face_model.KNOW)
    logger.info("A look at faces: {} in front, {}", seen.faces, seen.why)
    return FaceSample(faces=seen.faces, quality=seen.quality, vector=seen.vector, encoder_version=face_model.VERSION)


def first_run(model) -> None:
    """The first run of a model is its slowest one: it is made ahead, on an empty picture."""
    from PIL import Image
    model.find(Image.new("RGB", (face_model.FIND_SIDE, face_model.FIND_SIDE)))
    model.describe(Image.new("RGB", (face_model.FACE_SIDE, face_model.FACE_SIDE)))


class Memory:
    """The model and the store, one for as long as the service runs. The model loads on first use."""

    def __init__(self, store: PersonStore, load=load_model) -> None:
        self.store, self._load, self._model, self._lock = store, load, None, asyncio.Lock()

    async def sample(self, jpeg: bytes, purpose: str) -> FaceSample:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load)
            return await asyncio.to_thread(sample_of, self._model, jpeg, purpose)

    async def warm(self) -> None:
        """Loaded when the service starts and kept, so that no greeting waits for it, also not the first one after somebody is remembered."""
        try:
            async with self._lock:
                if self._model is None:
                    model = await asyncio.to_thread(self._load)
                    if model is not None:
                        await asyncio.to_thread(first_run, model)
                    self._model = model
        except Exception as error:  # a look at a face tries again and says what is wrong
            logger.warning("The face model could not be loaded ahead: {!r}", error)


class Faces:
    """`capture` is the face_capture of the dispatcher, for one session."""

    def __init__(self, vision, memory: Memory) -> None:
        self._vision, self._memory = vision, memory
        self.store = memory.store
        self.may_look = None  # async () -> bool, set for each turn, see TurnWire._may_look

    async def _free(self, wait_s: float) -> bool:
        end = time.monotonic() + wait_s
        while self.may_look is not None:
            if await self.may_look():
                return True
            if time.monotonic() >= end:
                break
            await asyncio.sleep(0.2)
        return False

    async def capture(self, purpose: str) -> FaceSample:
        began, sample = time.monotonic(), FaceSample(faces=0, quality=0.0, error="not_allowed")
        try:
            for _ in range(TRIES if purpose == "enroll" else 1):
                if not await self._free(ARM_S if purpose == "enroll" else 0):
                    return FaceSample(faces=0, quality=0.0, error="not_allowed")
                capture = await self._vision.picture()
                self._vision.forget_picture()  # taken for the face alone: inspect_camera may not send it
                sample = await self._memory.sample(capture.jpeg, purpose)
                if sample.vector is not None or sample.faces > 1:
                    break
            return sample
        except asyncio.CancelledError:
            self._vision.forget_picture()
            raise
        except Exception as error:  # the camera is busy or broken, or the model files are others
            logger.warning("The robot could not look at a face: {!r}", error)
            return FaceSample(faces=0, quality=0.0, error="camera_error")
        finally:
            logger.info("The look at a face to {} took {:.0f} ms", purpose, (time.monotonic() - began) * 1000)


@functools.cache
def service_memory() -> Memory | None:
    """None: the robot knows nobody again, and everything else goes on as before."""
    path = store_path()
    if path is None:
        logger.info("Faces are not remembered: the service has no state folder")
        return None
    if missing := [name for name in FILES if not (MODELS / FOLDER / name).is_file()]:
        logger.warning("Faces are not remembered, missing in {}: {}", MODELS / FOLDER, ", ".join(missing))
        return None
    try:
        return Memory(open_store(path))
    except Exception as error:  # a broken file stays as it is, somebody may want to repair it
        logger.error("Faces are not remembered, {} cannot be read: {!r}", path, error)
        return None
