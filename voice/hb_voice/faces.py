"""The robot knows again who asked to be remembered: one picture for one greeting or one request, looked at on the robot, sent to nobody.

    "Chào R1"            -> a picture -> the numbers of the face -> people.json -> "Chào An, rất vui được gặp lại!"
    "nhớ mặt mình nhé"   -> name and consent, see kb002/dispatch.py -> a picture -> people.json

Only numbers and names are kept, in the state folder of the service, never a picture. The log says how a look ended, not who it was.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import functools
import io
import os
import time
from pathlib import Path

from loguru import logger

from .kb002 import body_model, face_model
from .kb002.person_identity import FaceSample, MatchResult, PersonStore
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


def _body_model_path() -> Path | None:
    candidates = (
        Path(__file__).resolve().parents[2] / "assistant/models/yolo26n/yolo.onnx",
        Path("/home/unitree/HB/assistant/models/yolo26n/yolo.onnx"),
        Path("/home/unitree/HB_new/assistant/models/yolo26n/yolo.onnx"),
    )
    return next((p for p in candidates if p.is_file()), None)


def load_model(models: Path = MODELS) -> face_model.FaceModel:
    """Every file as it was tested, or an error."""
    from .local_words import check
    check(models / FOLDER)
    return face_model.FaceModel(models / FOLDER)


def load_body_model() -> body_model.BodyModel | None:
    """Load YOLO26n CPU person detector when installed on the robot; fail-open if absent."""
    path = _body_model_path()
    if path is None:
        return None
    try:
        return body_model.BodyModel(path, threads=4)
    except Exception as error:
        logger.warning("The body appearance model could not be loaded: {!r}", error)
        return None


def sample_of(model, jpeg: bytes, purpose: str) -> FaceSample:
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as image:
        seen = model(image.convert("RGB"), face_model.KEEP if purpose == "enroll" else face_model.KNOW)
    logger.info("A look at faces: {} in front, {}", seen.faces, seen.why)
    return FaceSample(
        faces=seen.faces, quality=seen.quality, vector=seen.vector,
        encoder_version=face_model.VERSION, face_box=seen.box,
    )


def sample_parallel(model, body_mdl, jpeg: bytes, purpose: str, pool: ThreadPoolExecutor) -> FaceSample:
    """Run FaceModel (2 threads) and BodyModel (YOLO26n 4 threads) continuously in parallel on one RGB frame."""
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as raw_im:
        rgb = raw_im.convert("RGB")
    limits = face_model.KEEP if purpose == "enroll" else face_model.KNOW
    f_face = pool.submit(model, rgb, limits)
    f_body = pool.submit(body_mdl, rgb)
    seen = f_face.result()
    try:
        b_seen = f_body.result()
    except Exception as error:
        logger.debug("Parallel body look skipped: {!r}", error)
        b_seen = None
    if b_seen is not None:
        logger.info("A look at faces: {} in front, {}; body: {} in front, {}", seen.faces, seen.why, b_seen.persons_in_front, b_seen.why)
    else:
        logger.info("A look at faces: {} in front, {}", seen.faces, seen.why)
    return FaceSample(
        faces=seen.faces,
        quality=seen.quality,
        vector=seen.vector,
        encoder_version=face_model.VERSION,
        face_box=seen.box,
        body_persons=b_seen.persons_in_front if b_seen is not None else 0,
        body_vector=b_seen.primary_vector if b_seen is not None else None,
        body_for_face=body_model.find_for_face(b_seen, seen.box),
    )


def first_run(model) -> None:
    """The first run of a model is its slowest one: it is made ahead, on an empty picture."""
    from PIL import Image
    model.find(Image.new("RGB", (face_model.FIND_SIDE, face_model.FIND_SIDE)))
    model.describe(Image.new("RGB", (face_model.FACE_SIDE, face_model.FACE_SIDE)))


class Memory:
    """The face+body models and the store, one for as long as the service runs. Models load on first use or warm()."""

    def __init__(self, store: PersonStore, load=load_model, *, body_load=None) -> None:
        self.store, self._load, self._model, self._lock = store, load, None, asyncio.Lock()
        self._body_load = (load_body_model if load is load_model else None) if body_load is None else body_load
        self._body_model = None
        self._body_tried = False
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hb-face-body")
        self.body_memory = body_model.SessionBodyMemory()

    def _ensure_body_sync(self):
        if not self._body_tried:
            self._body_tried = True
            if self._body_load is not None:
                self._body_model = self._body_load()
        return self._body_model

    def find(self, image) -> list:
        """Only where faces are, for gaze.py. Nothing before the model is loaded: the head does not wait for that."""
        return self._model.find(image) if self._model is not None else []

    async def sample(self, jpeg: bytes, purpose: str) -> FaceSample:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load)
            body_mdl = await asyncio.to_thread(self._ensure_body_sync)
            if body_mdl is not None and self._model is not None and isinstance(jpeg, (bytes, bytearray)):
                return await asyncio.to_thread(sample_parallel, self._model, body_mdl, jpeg, purpose, self._pool)
            return await asyncio.to_thread(sample_of, self._model, jpeg, purpose)

    def match_sample(self, sample: FaceSample) -> MatchResult:
        """Match by face first (always authoritative); refresh session body cue on match; fallback to body only when face is unreadable."""
        m = self.store.match_sample(sample)
        if m.status == "matched":
            self.body_memory.remember(m.person_id, m.call_name, m.version, sample.body_for_face or sample.body_vector)
            return m
        if not sample.error and (sample.faces == 0 or sample.vector is None):
            bm = self.body_memory.match_sample(sample)
            if bm is not None:
                return bm
            if sample.body_persons > 1:
                return MatchResult(status="multi_face", source="body")
        return m

    async def warm(self) -> None:
        """Loaded when the service starts and kept, so that no greeting waits for it, also not the first one after somebody is remembered."""
        try:
            async with self._lock:
                def _warm_both():
                    f_face = self._pool.submit(lambda: self._load() if self._model is None else self._model)
                    f_body = self._pool.submit(self._ensure_body_sync)
                    mdl = f_face.result()
                    bmdl = f_body.result()
                    w_f = self._pool.submit(first_run, mdl) if (mdl is not None and self._model is None) else None
                    w_b = self._pool.submit(bmdl.warm) if bmdl is not None else None
                    if w_f is not None:
                        w_f.result()
                    if w_b is not None:
                        w_b.result()
                    return mdl

                self._model = await asyncio.to_thread(_warm_both)
        except Exception as error:  # a look at a face tries again and says what is wrong
            logger.warning("The face model could not be loaded ahead: {!r}", error)


class Faces:
    """`capture` is the face_capture of the dispatcher, for one session."""

    def __init__(self, vision, memory: Memory) -> None:
        self._vision, self._memory = vision, memory
        self.store = memory.store
        self.body_memory = memory.body_memory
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
