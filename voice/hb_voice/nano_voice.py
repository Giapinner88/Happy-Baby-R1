"""VieNeu-TTS v3 Nano: a Vietnamese voice made on the robot itself, in a process of its own. No network and no cost for a sentence.

Only what speaking needs is here, on onnxruntime and numpy. The way from phonemes to sound follows vieneu/v3nano.py of VieNeu-TTS 3.9.1
(Apache-2.0); the models are pnnbao-ump/VieNeu-TTS-v3-Nano, revision 58743fbdfbc6675cfdbe7b6f6d75489660cb16d9 (Apache-2.0). The way from
text to phonemes is the compiled core of sea-g2p 0.13.0 (Apache-2.0). voices.npz has the values of two speakers and nothing that could
copy another one: truc_ly is a voice of the model, be_trai was made from a sound that VoxCPM2 invented from a description, no real child.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import multiprocessing
import os
import platform
import re
import signal
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

VOICE = Path(__file__).resolve().parents[1]
FOLDER, SUMS, READING = VOICE / "models/nano-vi", VOICE / "config/models.sha256", VOICE / "config/doc_nano.json"
RATE = 24000
STEPS = 8            # twice as fast as 16, and the recognisers understand it as well (docs/voice.md)
SWAY, GUIDE = -1.0, 3.0
THREADS = 4          # the motors, the camera and the recogniser need the other cores
NICE = 2
LEVEL_DB = -20.0     # of the parts with speech: as loud as marin, so that am_luong means the same for every voice
LOAD_S = 25.0
STARTS, PAUSE_S = 3, 60.0  # loaded so many times without a word of it, then only once in this time
STARTING_S = 2.0
LONGEST_S = 15.0     # what the model has learned
QUIET, KEEP_S, FADE_S = 10 ** (-45 / 20), 0.04, 0.015


class NanoFailed(Exception):
    """The local voice cannot speak."""


def version() -> str:
    """Another model, another way to make or to read is another sound: it names the prepared sentences."""
    models = [line for line in SUMS.read_text(encoding="utf-8").splitlines() if " nano-vi/" in line and ".so" not in line]
    return hashlib.sha256("\n".join([*models, READING.read_text(encoding="utf-8"), f"{STEPS} {SWAY} {GUIDE} {LEVEL_DB}"]).encode()).hexdigest()[:12]


def per_second(work: float, sound: bytes) -> float:
    """Seconds of work for one second of sound. A piece costs as much as if it were STARTING_S longer."""
    return work / (len(sound) / 2 / RATE + STARTING_S)


class Reading:
    """What this voice would read wrong, as it should be spoken. The sentence that is shown and remembered stays as it is."""

    SUM = re.compile(r"(?<=\d) ?÷ ?(?=\d)|(?<=\d) : (?=\d)|(?<=\d):(?=\d(?![\d:]))|(?<=\d{3}):(?=\d)")  # 15:30 is a time of the day

    def __init__(self, table: dict | None = None) -> None:
        table = json.loads(READING.read_text(encoding="utf-8"))["doc"] if table is None else table
        self._table = {unicodedata.normalize("NFC", word).lower(): said for word, said in table.items()}
        words = "|".join(re.escape(word) for word in sorted(self._table, key=len, reverse=True))
        self._words = re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.IGNORECASE) if words else None

    def __call__(self, text: str) -> str:
        text = unicodedata.normalize("NFC", text)
        text = self.SUM.sub(" chia ", text).replace("√", " căn bậc hai của ")
        if self._words is not None:
            text = self._words.sub(lambda found: self._table[found[0].lower()], text)
        return " ".join(text.split())


def _g2p(folder: Path):
    file = folder / f"sea_g2p_rs.{platform.machine()}.so"
    if not file.is_file():  # a computer of a developer
        from sea_g2p import sea_g2p_rs
        return sea_g2p_rs
    loader = importlib.machinery.ExtensionFileLoader("sea_g2p_rs", str(file))
    module = importlib.util.module_from_spec(importlib.util.spec_from_file_location("sea_g2p_rs", str(file), loader=loader))
    loader.exec_module(module)
    return module


def trimmed(sound: np.ndarray) -> np.ndarray:
    """Without the silence of the model at both ends, and without a click there."""
    step = RATE // 100
    heard = np.flatnonzero(np.abs(sound[:len(sound) // step * step]).reshape(-1, step).mean(axis=1) > QUIET)
    if not len(heard):
        return sound[:0]
    keep = int(KEEP_S * RATE)
    sound = sound[max(0, heard[0] * step - keep):(heard[-1] + 1) * step + keep].copy()
    fade = min(int(FADE_S * RATE), len(sound) // 2)
    ramp = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, fade))).astype(np.float32)
    sound[:fade] *= ramp
    sound[-fade:] *= ramp[::-1]
    return sound


def levelled(sound: np.ndarray) -> np.ndarray:
    step = RATE // 50
    power = (sound[:len(sound) // step * step].reshape(-1, step) ** 2).mean(axis=1)
    if not len(power) or not power.max():
        return sound
    speech = power[power > 0.01 * power.max()].mean()
    return np.clip(sound * (10 ** (LEVEL_DB / 20) / math.sqrt(speech)), -1.0, 1.0)


class Nano:
    """Blocking and not thread-safe."""

    def __init__(self, folder: Path = FOLDER, *, threads: int = THREADS) -> None:
        import onnxruntime as ort

        settings = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        self._vocab, self._ends, self._fps = settings["vocab"], (settings["bos_id"], settings["eos_id"]), settings["flow_fps"]
        self._voices = dict(np.load(folder / "voices.npz"))
        options = ort.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads, options.log_severity_level = threads, 1, 3
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.device = "GPU" if "CUDAExecutionProvider" in ort.get_available_providers() else "CPU"
        providers = [*(["CUDAExecutionProvider"] if self.device == "GPU" else []), "CPUExecutionProvider"]
        self._text, self._length, self._flow, self._sound = (
            ort.InferenceSession(str(folder / f"{name}.onnx"), options, providers=providers)
            for name in ("text_encoder", "duration_predictor", "vector_estimator", "codec_decoder"))
        if "CUDAExecutionProvider" not in self._flow.get_providers():
            self.device = "CPU"
        spk, style = self._speaker("null")
        ids = np.array([self._ends], np.int64)
        self._null = {"ctx": self._text.run(None, {"ids": ids, "style": style})[0], "ctx_mask": ids != 0, "spk": spk, "style": style}
        g2p, words = _g2p(folder), str(folder / "sea_g2p.bin")
        self._normal, self._phones, self._reading = g2p.Normalizer(lang="vi", dict_path=words), g2p.G2P(words), Reading()
        # The same sentence with another beginning comes out a little different. These were chosen by two recognisers for the fixed sentences.
        self._takes = json.loads(READING.read_text(encoding="utf-8"))["lan"]

    def _speaker(self, name: str):
        return self._voices[f"{name}_spk"].reshape(1, -1), self._voices[f"{name}_style"][None]

    def phones(self, text: str) -> str:
        return self._phones.phonemize(self._normal.normalize(self._reading(text), False, math_mode=False), True, prefer_vi=True)

    def __call__(self, text: str, voice: str, steps: int = STEPS, stopped=lambda: False) -> bytes | None:
        """PCM16 at RATE; None when it was stopped. Everything of it is ready at once, there is no sound before that."""
        spk, style = self._speaker(voice)
        ids = np.array([[self._ends[0], *(self._vocab[sign] for sign in self.phones(text) if sign in self._vocab), self._ends[1]]], np.int64)
        if ids.shape[1] < 4:  # nothing to pronounce, for example only a smiley
            return b""
        about = {"ctx": self._text.run(None, {"ids": ids, "style": style})[0], "ctx_mask": ids != 0, "spk": spk}
        seconds = min(math.exp(float(self._length.run(None, about)[0][0])), LONGEST_S)
        about["style"] = style
        x = np.random.default_rng(self._takes.get(voice, {}).get(text, 0)).standard_normal((1, 144, max(2, round(seconds * self._fps)))).astype(np.float32)
        at = np.linspace(0.0, 1.0, steps + 1)
        sway = SWAY if steps < 16 else 0.0
        at = at + sway * (np.cos(np.pi / 2 * at) - 1 + at)
        for now, then in zip(at, at[1:]):
            if stopped():
                return None
            t = np.array([now], np.float32)
            free = self._flow.run(None, {"x": x, "t": t, **self._null})[0]
            x = x + np.float32(then - now) * (free + GUIDE * (self._flow.run(None, {"x": x, "t": t, **about})[0] - free))
        if stopped():
            return None
        sound = levelled(trimmed(self._sound.run(None, {"x": x})[0][0, 0].astype(np.float32)))
        return (sound * 32767).astype("<i2").tobytes()


def _serve(pipe, folder: Path, sums: Path, threads: int) -> None:
    """The process of the voice: (number, text, voice, steps) in, (number, sound or None, trouble, seconds) out. None stops the sentence."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.nice(NICE)
    try:
        from .local_words import check
        check(folder, sums)
        nano = Nano(folder, threads=threads)
        for _ in range(2):  # the first run is slow
            began = time.monotonic()
            sound = nano("Xin chào bạn, hôm nay mình rất vui được gặp bạn nha.", "truc_ly")
        pipe.send((0, nano.device, "", per_second(time.monotonic() - began, sound)))
    except Exception as error:
        pipe.send((0, None, f"{type(error).__name__}: {error}", 0.0))
        return
    order = None

    def stopped() -> bool:
        nonlocal order
        if pipe.poll():
            order = pipe.recv()  # None, or the next sentence of somebody who did not wait for this one
            return True
        return False
    try:
        while True:
            if order is None and (order := pipe.recv()) is None:
                continue
            (number, text, voice, steps), order = order, None
            began = time.monotonic()
            try:
                sound, trouble = nano(text, voice, steps, stopped), ""
            except (EOFError, OSError):
                raise
            except Exception as error:
                sound, trouble = None, f"{type(error).__name__}: {error}"
            pipe.send((number, sound, trouble, time.monotonic() - began))
    except (EOFError, OSError):  # the voice service has gone
        return


class NanoProcess:
    """One sentence at a time. Loading and speaking never hold up the event loop, and a crash in there does not end the voice."""

    LIMIT_S = 8.0  # for one piece: it hangs

    def __init__(self, folder: Path = FOLDER, *, sums: Path = SUMS, threads: int = THREADS) -> None:
        self._folder, self._sums, self._threads = folder, sums, threads
        self._process = self._pipe = self._pool = None
        self._loading: asyncio.Future | None = None
        self._one = asyncio.Lock()
        self._number = 0
        self._busy = False
        self._starts, self._began = 0, float("-inf")  # since it has spoken last
        self.device, self.pace, self.loaded_s = "", 0.25, 0.0  # pace: see per_second

    def start(self) -> None:
        if self._loading is None:
            if self._starts >= STARTS and time.monotonic() - self._began < PAUSE_S:
                raise NanoFailed(f"it failed {self._starts} times one after the other")
            self._starts += 1
            context = multiprocessing.get_context("spawn")
            self._pipe, theirs = context.Pipe()
            self._process = context.Process(target=_serve, args=(theirs, self._folder, self._sums, self._threads), daemon=True)
            self._process.start()
            theirs.close()
            self._pool = ThreadPoolExecutor(1)
            self._began = time.monotonic()
            self._loading = asyncio.ensure_future(self._load())
            self._loading.add_done_callback(lambda done: done.cancelled() or done.exception())

    async def _answer(self, limit_s: float):
        pipe = self._pipe

        def wait():
            if not pipe.poll(limit_s):
                raise NanoFailed(f"no answer for {limit_s:.0f} s")
            return pipe.recv()
        try:
            return await asyncio.get_running_loop().run_in_executor(self._pool, wait)
        except (EOFError, OSError) as error:
            raise NanoFailed("its process has ended") from error

    async def _load(self) -> None:
        _, self.device, trouble, self.pace = await self._answer(LOAD_S)
        if trouble:
            raise NanoFailed(trouble)
        self.loaded_s = time.monotonic() - self._began

    async def ready(self) -> None:
        self.start()
        await asyncio.shield(self._loading)

    async def make(self, text: str, voice: str, steps: int = STEPS) -> tuple[bytes | None, float]:
        """(sound, or None when it was stopped; seconds of work)"""
        await self.ready()
        async with self._one:
            self._number += 1
            self._busy = True
            try:
                self._pipe.send((self._number, text, voice, steps))
                number, sound, trouble, seconds = await self._answer(self.LIMIT_S)
                while number != self._number:  # of a sentence whose caller did not wait for the end
                    number, sound, trouble, seconds = await self._answer(self.LIMIT_S)
            except OSError as error:
                raise NanoFailed("its process has ended") from error
            finally:
                self._busy = False
            if trouble:
                raise NanoFailed(trouble)
            self._starts = 0
            return sound, seconds

    def stop(self) -> None:
        """Whatever is being made is not wanted any more."""
        if self._busy:
            try:
                self._pipe.send(None)
            except OSError:
                pass

    def close(self) -> None:
        process, self._process, loading, self._loading = self._process, None, self._loading, None
        if process is not None:
            process.kill()  # the thread that waits for its answer ends with it
            self._pool.shutdown(wait=False)
        if loading is not None:
            loading.cancel()
