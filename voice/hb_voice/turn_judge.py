"""Ask a small audio model whether the person sounds finished (Smart Turn v3 inputs and outputs)."""

from __future__ import annotations

import math

import numpy as np
from loguru import logger

MODEL_RATE = 16000
MODEL_SECONDS = 8


class TurnJudge:
    """Blocking and not thread-safe: call it from one worker thread, never from the event loop."""

    def __init__(self, model_path: str | None = None) -> None:
        # Imported here: onnxruntime takes about half a second and s0 does not need it.
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

        self._model = LocalSmartTurnAnalyzerV3(smart_turn_model_path=model_path, cpu_count=1)

    def complete(self, pcm: bytes) -> float | None:
        """Probability that the turn is over; pcm is int16 mono 16 kHz. None: the model failed."""
        try:
            samples = np.frombuffer(pcm, np.int16)[-MODEL_RATE * MODEL_SECONDS:]
            if not samples.size:
                return None
            value = float(self._model._predict_endpoint(samples.astype(np.float32) / 32768.0)["probability"])
        except Exception as error:
            logger.warning("Turn judge failed: {}", error)
            return None
        return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None
