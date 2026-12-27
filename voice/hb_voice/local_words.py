"""What was said, read on the robot itself: Zipformer beside the transcript of the server.

While the server is there its words count, for KB002, for the tools and for every order. These words come a little sooner and also
without the server: turn_taking.py uses them to know that a sentence is whole, turn_wire.py when the server's words do not come, and
link.py puts them in the place of the server's when it cannot be reached.

The files are zzasdf/viet_iter3_pseudo_label on Hugging Face, revision e827965a37aab92a4455566fac49c0e80a23afef (Apache-2.0). Only
onnxruntime and numpy are needed: the features of Kaldi and the search are written here. The search leans a little towards
the words of orders: the plain one hears 'dừng' as 'rừng' and 'cái ghế' as 'cái nghế' in a loud room.
"""

from __future__ import annotations

import asyncio
import hashlib
import multiprocessing
import os
import re
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from loguru import logger

from . import movement
from .camera_consent import clear_order, is_withdrawal, lowers_arm
from .hearing import THINGS
from .kb002 import numbers_vi

VOICE = Path(__file__).resolve().parents[1]
MODELS, SUMS, NAME = VOICE / "models", VOICE / "config/models.sha256", "zipformer-vi"
RATE, HEARD_RATE = 16000, 24000
THREADS = 2         # as for the turn model, so that the motors keep cores
LONGEST_S = 15.0    # a longer turn is a story: nobody waits for its end, and reading it would take seconds
SHORTEST_S = 0.2
FAILURES = 3        # in a row, then this session goes on without it
HUNG_S = 15.0       # a reading that takes this long has no end
WIDTH, BONUS = 4, 1.5   # of the search, and what each piece of an expected phrase is worth
STOP_BONUS = 2.5        # of a stop: with more, noise becomes one
STOPPING = ("dừng", "dừng lại", "đứng lại", "đứng yên", "hạ tay xuống", "thu tay lại", "đừng đi nữa")
EXPECTED = ("đi tới", "đi đến", "tìm", "chỉ vào", "quay trái", "quay phải", "lùi lại", "tiến lên", *THINGS)
NICE = 5            # everything else of the voice comes first

_WINDOW, _SHIFT, _SIZE = 400, 160, 512
_FILL = frozenset("à ạ ơi ờ ừ ừm ờm nhé nha nhá ha hả thì là vậy thế nhỉ bạn robot em cho mình tôi giúp đi với nào".split())


def _filters(count: int = 80, low: float = 20.0, high: float = RATE / 2 - 400) -> np.ndarray:
    """Kaldi's triangles, which are straight on the mel scale and not in Hz."""
    def mel(hz):
        return 1127.0 * np.log(1.0 + hz / 700.0)
    step = (mel(high) - mel(low)) / (count + 1)
    at = mel(np.arange(_SIZE // 2) * RATE / _SIZE)[None]
    left = mel(low) + np.arange(count)[:, None] * step
    rows = np.maximum(0, np.minimum((at - left) / step, (left + 2 * step - at) / step))
    return np.pad(rows, ((0, 0), (0, 1))).astype(np.float32)


class Features:
    """Kaldi's log mel energies as sherpa-onnx makes them: Povey window, 0.97 of the sample before taken off, no dither, edges mirrored."""

    def __init__(self) -> None:
        self._window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_WINDOW) / (_WINDOW - 1))) ** 0.85
        self._filters = _filters().T

    def __call__(self, samples: np.ndarray) -> np.ndarray:
        """samples: float, 1.0 is full scale."""
        count = (len(samples) + _SHIFT // 2) // _SHIFT
        before = _WINDOW // 2 - _SHIFT // 2
        after = max(0, (count - 1) * _SHIFT - before + _WINDOW - len(samples))
        x = np.pad(samples.astype(np.float64), (before, after), mode="symmetric")
        frames = np.lib.stride_tricks.sliding_window_view(x, _WINDOW)[::_SHIFT][:count]
        frames = frames - frames.mean(axis=1, keepdims=True)
        frames = frames - 0.97 * np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
        spectrum = np.fft.rfft(frames * self._window, _SIZE, axis=1)
        power = (spectrum.real ** 2 + spectrum.imag ** 2).astype(np.float32)
        return np.log(np.maximum(power @ self._filters, np.finfo(np.float32).eps)).astype(np.float32)


def check(folder: Path, sums: Path = SUMS) -> None:
    """Every file as it was tested, or an error that says which one is not."""
    wanted = [line.split(maxsplit=1) for line in sums.read_text(encoding="utf-8").splitlines() if line.strip()]
    wanted = [(digest, Path(name.strip()).name) for digest, name in wanted if name.strip().startswith(f"{folder.name}/")]
    if not wanted:
        raise ValueError(f"{sums} names no file of {folder.name}")
    for digest, name in wanted:
        have = hashlib.sha256()
        with (folder / name).open("rb") as file:
            for chunk in iter(lambda: file.read(1 << 20), b""):
                have.update(chunk)
        if have.hexdigest() != digest:
            raise ValueError(f"{folder / name} has the wrong SHA-256")


class Reader:
    """Blocking and not thread-safe: never on the event loop."""

    def __init__(self, folder: Path = MODELS / NAME, *, sums: Path = SUMS, threads: int = THREADS) -> None:
        check(folder, sums)
        import onnxruntime as ort

        def session(name: str, count: int):
            options = ort.SessionOptions()
            options.intra_op_num_threads, options.inter_op_num_threads = count, 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            return ort.InferenceSession(str(folder / name), options, providers=["CPUExecutionProvider"])
        self._encoder = session("encoder-epoch-12-avg-8.int8.onnx", threads)
        self._decoder = session("decoder-epoch-12-avg-8.onnx", 1)
        self._joiner = session("joiner-epoch-12-avg-8.int8.onnx", 1)
        lines = (folder / "tokens.txt").read_text(encoding="utf-8").splitlines()
        self._tokens = {int(number): token for token, number in (line.rsplit(maxsplit=1) for line in lines if line.strip())}
        self._features = Features()
        self._expected = self._tree({**dict.fromkeys(EXPECTED, BONUS), **dict.fromkeys(STOPPING, STOP_BONUS)})

    def _tree(self, phrases: dict) -> dict:
        """The phrases as pieces of the model, longest piece first: piece -> [what it is worth, whether a phrase ends here, what may follow]."""
        number = {token: at for at, token in self._tokens.items()}
        tree: dict = {}
        for phrase, worth in phrases.items():
            rest, pieces = "▁" + unicodedata.normalize("NFC", phrase).upper().replace(" ", "▁"), []
            while rest and (size := next((size for size in range(len(rest), 0, -1) if rest[:size] in number), 0)):
                pieces.append(number[rest[:size]])
                rest = rest[size:]
            if not rest:
                follow = tree
                for piece in pieces:
                    node = follow.setdefault(piece, [worth, False, {}])
                    node[0], follow = max(node[0], worth), node[2]
                node[1] = True
        return tree

    def __call__(self, samples: np.ndarray) -> str:
        """The words in samples (float, 16 kHz), in lower case and without marks."""
        x = self._features(samples)[None]
        encoded, _ = self._encoder.run(None, {"x": x, "x_lens": np.array([x.shape[1]], np.int64)})
        states: dict = {}

        def state(last: tuple):
            if last not in states:
                states[last] = self._decoder.run(None, {"y": np.array([last], np.int64)})[0]
            return states[last]
        ways = {(-1, 0): (0.0, None, 0.0)}  # pieces -> (score, place in the tree, what an unfinished phrase has to give back)
        for frame in encoded[0]:
            keys = list(ways)
            scores = self._joiner.run(None, {"encoder_out": np.repeat(frame[None], len(keys), 0),
                                             "decoder_out": np.concatenate([state(key[-2:]) for key in keys])})[0]
            scores = scores - np.logaddexp.reduce(scores, axis=1, keepdims=True)
            new: dict = {}
            for key, row in zip(keys, scores):
                score, node, owed = ways[key]
                for piece in {*np.argpartition(row, -WIDTH)[-WIDTH:].tolist(), *(node[2] if node else ())}:
                    if piece in (0, 2):  # blank or unknown
                        to, way = key, (score + float(row[piece]), node, owed)
                    else:
                        place, back, extra = node[2].get(piece) if node else None, owed, 0.0
                        if place is None:
                            place, back, extra = self._expected.get(piece), 0.0, -owed
                        if place is not None:
                            extra, back = extra + place[0], 0.0 if place[1] else back + place[0]
                        to, way = (*key, piece), (score + float(row[piece]) + extra, place, back)
                    new[to] = (float(np.logaddexp(new[to][0], way[0])), *new[to][1:]) if to in new else way
            ways = dict(sorted(new.items(), key=lambda item: -item[1][0])[:WIDTH])
        said = max(ways, key=lambda key: ways[key][0] - ways[key][2])
        text = "".join(self._tokens[number] for number in said[2:]).replace("▁", " ")
        return unicodedata.normalize("NFC", " ".join(text.split()).lower())


_reader: Reader | None = None  # in the process of its own


def _open(folder: Path) -> None:
    global _reader
    os.nice(NICE)
    _reader = Reader(folder)
    _reader(np.zeros(RATE, np.float32))  # the first run is slow


def _read(audio: bytes) -> str:
    return _reader(_at_16k(audio))


class LocalWords:
    """Reads the sound of a turn. Whatever goes wrong here, the turns go on as if it were not there.

    In a process of its own: loading the model would hold up the event loop of the voice for seconds, and a crash in it would end the voice.
    One reading at a time; of those that wait only the newest is still of use.
    """

    def __init__(self, folder: Path = MODELS / NAME, *, reader=None) -> None:
        """reader: only for tests, called with the 24 kHz sound in a thread."""
        self._folder, self._reader = folder, reader
        self._pool = ThreadPoolExecutor(1) if reader else ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
        self._failures = 0
        self._running: float | None = None  # since when
        self._next: tuple | None = None
        self._last: tuple = (b"", None)     # the sound that was read last, and its future
        self._loaded = asyncio.Event()      # or it never will be
        if reader:
            self._loaded.set()
        self.agreed = self.compared = 0

    @property
    def works(self) -> bool:
        return self._reader is not None and self._failures < FAILURES

    async def load(self) -> None:
        if self._reader is not None:
            return
        began = time.monotonic()
        try:
            await asyncio.get_running_loop().run_in_executor(self._pool, _open, self._folder)
            self._reader = _read
            logger.info("Local words are ready after {:.1f}s", time.monotonic() - began)
        except Exception as error:
            logger.error("No local words, only the server writes down what is said: {!r}", error)
            self._pool.shutdown(wait=False)
        finally:
            self._loaded.set()

    def _reading(self, audio: bytes) -> asyncio.Future:
        """link.py and turn_wire.py ask for the same sound: it is read once."""
        known, reading = self._last
        if reading is None or known != audio or reading.done() and (reading.cancelled() or reading.exception() is not None):
            reading = asyncio.get_running_loop().run_in_executor(self._pool, self._reader, audio)
            self._last = audio, reading
        return reading

    async def words(self, audio: bytes) -> str | None:
        """The words of this sound, whatever else is asked meanwhile. None: it cannot be read. For link.py, which has no other words."""
        await self._loaded.wait()
        if not self.works:
            return None
        try:
            return await asyncio.shield(self._reading(audio))
        except Exception as error:
            logger.warning("Local words failed: {!r}", error)
            return None

    def read(self, audio: bytes, wanted, done) -> None:
        """audio: 24 kHz PCM16. done(text, milliseconds) is called on the event loop, once. It is not called when the reading fails, or when
        `wanted()` is no longer true as its turn comes."""
        if not self.works or not SHORTEST_S <= len(audio) / 2 / HEARD_RATE <= LONGEST_S:
            return
        self._next = audio, wanted, done
        if self._running is None:
            self._start()
        elif time.monotonic() - self._running > HUNG_S:
            self._failures = FAILURES
            logger.warning("Local words hang, not used any more")
            self.close()

    def _start(self) -> None:
        (audio, wanted, done), self._next = self._next, None
        if not wanted():
            return
        self._running = began = time.monotonic()

        def ready(result) -> None:
            self._running = None
            if result.cancelled():
                return
            if (error := result.exception()) is not None:
                self._failures += 1
                logger.warning("Local words failed{}: {!r}", "" if self.works else ", not used any more", error)
            else:
                self._failures = 0
                done(result.result(), (time.monotonic() - began) * 1000)
            if self._next is not None and self.works:
                self._start()
        try:
            self._reading(audio).add_done_callback(ready)
        except RuntimeError as error:  # closed, or the process has died
            self._running, self._failures = None, FAILURES
            logger.warning("Local words are not used any more: {!r}", error)

    def compare(self, server: str, local: str) -> str:
        """For the log: whether both mean the same. Not a word of what was said."""
        self.compared += 1
        same = same_meaning(server, local)
        self.agreed += same
        return f"local text {'agrees' if same else 'differs'}, {self.agreed} of {self.compared}"

    def close(self) -> None:
        processes = list((getattr(self._pool, "_processes", None) or {}).values())
        self._next, self._last = None, (b"", None)
        self._pool.shutdown(wait=False, cancel_futures=True)
        for process in processes:  # nobody waits for a reading at the end of the session
            process.kill()


def _at_16k(audio: bytes) -> np.ndarray:
    """Two samples for three. Everything above 8 kHz is taken out, or it would fold into the speech."""
    x = np.frombuffer(audio, np.int16).astype(np.float32) / 32768.0
    third = len(x) // 6 * 2     # an even number of samples in the end
    return np.fft.irfft(np.fft.rfft(x[:third * 3])[:third + 1] * (2 / 3), third * 2).astype(np.float32)


_SIGNS = {"×": "nhân", "*": "nhân", "x": "nhân", "÷": "chia", ":": "chia", "/": "chia", "+": "cộng", "-": "trừ", "−": "trừ", "=": "bằng", "%": "phần trăm"}
_SIGN = re.compile(r"[×÷=%]|(?<=\d)(?: [*x:/+−-] |[*x+])(?=\d)")


def _words(text: str) -> list[str]:
    """Numbers as digits, no marks: "18 nhân 18?" and "mười tám nhân mười tám" are the same, and so is "18 × 18"."""
    said = numbers_vi.normalise(_SIGN.sub(lambda sign: f" {_SIGNS[sign[0].strip()]} ", unicodedata.normalize("NFC", text).lower()))
    for number in reversed(numbers_vi.find(said)):
        said = f"{said[:number.start]} {number.value} {said[number.end:]}"
    return re.findall(r"\w+", said)


def same_words(one: str, two: str) -> bool:
    return _words(one) == _words(two)


def _order(text: str) -> tuple:
    return clear_order(text), movement.order(text) or "", is_withdrawal(text), lowers_arm(text)


def same_meaning(one: str, two: str) -> bool:
    """The same numbers, the same order if it is one, and nearly the same words."""
    a, b = ([word for word in _words(text) if word not in _FILL] for text in (one, two))
    if [word for word in a if word.isdigit()] != [word for word in b if word.isdigit()] or _order(one) != _order(two):
        return False
    return a == b or SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.75
