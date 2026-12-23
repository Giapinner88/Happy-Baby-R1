"""Ask a small audio model whether the person sounds finished.

Two kinds of ONNX file work, told apart by the name of their input: Smart Turn v3 (bundled with Pipecat, or a tuned
copy) and DuplexTurn-Nano v1.0. The probabilities of the two are not comparable, so the limit that means "finished"
and the silence after which to ask belong to the model. A file next to the model with the same name and `.json`
may set them: {"threshold": 0.7, "after_s": 0.2}.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
from loguru import logger

# Pinned neilonix88/DuplexTurn revision bbbeb0155a2c80a75b7bb04d4cf3fde1d84166f8 (Apache-2.0).
DUPLEXTURN_V1_SHA256 = {
    "duplexturn_nano_eou_int8.onnx": "79acaf5c7fce52cdb8250d1b03824da8ede0d08c3f0e35a65383a8eea9bacefd",
}

RATE = 16000


class _SmartTurn:
    # FLEURS Vietnamese, chosen on dev (T2/HANDOFF-HF1.md); at 0.5 it takes 65 % of real pauses for the end.
    threshold, after_s, seconds = 0.95, 0.2, 8

    def __init__(self, path: str | None) -> None:
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

        self._model = LocalSmartTurnAnalyzerV3(smart_turn_model_path=path, cpu_count=1)

    def __call__(self, samples: np.ndarray) -> float:
        return float(self._model._predict_endpoint(samples)["probability"])


class _DuplexTurn:
    """DuplexTurn-Nano v1.0: Whisper log-mel of the last 6 s in, three classes out, the first is "finished"."""

    # Chosen on dev for 0.5 s of silence. Asked after 0.2 s it accepts only 17 % of the finished sentences.
    threshold, after_s, seconds = 0.52, 0.5, 6

    def __init__(self, session) -> None:
        self._session = session
        self._window = np.hanning(401)[:-1].astype(np.float32)
        self._filters = _mel_filters()

    def __call__(self, samples: np.ndarray) -> float:
        size = self.seconds * RATE
        x = np.pad(np.pad(samples, (size - len(samples), 0)), 200, mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(x, 400)[::160][:size // 160]
        spectrum = np.fft.rfft(frames * self._window, axis=1)
        power = (spectrum.real**2 + spectrum.imag**2).astype(np.float32)
        mel = np.log10(np.maximum(np.einsum("mf,tf->mt", self._filters, power), 1e-10))
        mel = ((np.maximum(mel, mel.max() - 8) + 4) / 4).astype(np.float32)
        logits = self._session.run(None, {"mel": mel[None]})[0][0]
        weights = np.exp(logits - logits.max())
        return float(weights[0] / weights.sum())


def _mel_filters(count: int = 80) -> np.ndarray:
    """Slaney mel filters, 0 to 8 kHz, for a 400-point FFT."""
    step, log_step = 200 / 3, math.log(6.4) / 27
    mels = np.linspace(0, 15 + math.log(8) / log_step, count + 2)
    edges = np.where(mels >= 15, 1000 * np.exp(log_step * (mels - 15)), mels * step)
    ramps, widths = edges[:, None] - np.linspace(0, 8000, 201), np.diff(edges)
    rows = [np.maximum(0, np.minimum(-ramps[i] / widths[i], ramps[i + 2] / widths[i + 1])) * 2 / (edges[i + 2] - edges[i])
            for i in range(count)]
    return np.array(rows, np.float32)


class TurnJudge:
    """Blocking and not thread-safe: call it from one worker thread, never from the event loop."""

    def __init__(self, model_path: str | None = None) -> None:
        values: dict = {}
        beside = Path(model_path).with_suffix(".json") if model_path else None
        if beside is not None and beside.is_file():
            values = json.loads(beside.read_text(encoding="utf-8"))
        verified = False
        if model_path is not None:
            expected = values.get("sha256") or DUPLEXTURN_V1_SHA256.get(Path(model_path).name)
            if expected:
                actual = _sha256(Path(model_path))
                if actual != str(expected).lower():
                    raise ValueError(f"Turn model {model_path} SHA-256 mismatch: expected {expected}, got {actual}")
                verified = True
        self._model = self._open(model_path)
        if isinstance(self._model, _DuplexTurn) and not verified:
            raise ValueError(f"DuplexTurn model {model_path} has no pinned SHA-256 or sidecar .json")
        self.is_duplex = isinstance(self._model, _DuplexTurn)
        self.threshold = float(values.get("threshold", self._model.threshold))
        self.after_s = float(values.get("after_s", self._model.after_s))
        logger.info("Turn model {} threshold={} asked after {} s of silence",
                    model_path or "Smart Turn (bundled)", self.threshold, self.after_s)

    @staticmethod
    def _open(path: str | None):
        if path is not None:
            import onnxruntime as ort

            options = ort.SessionOptions()
            # Orin NX, 6 s of audio: 214 ms with one thread, 118 with two, 71 with four. Two leave cores to run_r1.
            options.intra_op_num_threads, options.inter_op_num_threads = 2, 1
            session = ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])
            if [item.name for item in session.get_inputs()] == ["mel"]:
                return _DuplexTurn(session)
        return _SmartTurn(path)

    def complete(self, pcm: bytes) -> float | None:
        """Probability that the turn is over; pcm is int16 mono 16 kHz. None: the model failed."""
        try:
            samples = np.frombuffer(pcm, np.int16)[-RATE * self._model.seconds:]
            if not samples.size:
                return None
            value = self._model(samples.astype(np.float32) / 32768.0)
        except Exception as error:
            logger.warning("Turn judge failed: {}", error)
            return None
        return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
