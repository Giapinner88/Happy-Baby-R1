"""Low-overhead, behavior-neutral latency markers for robot voice turns."""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from loguru import logger
from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


_GESTURE_HINT = re.compile(
    r"\b(vẫy|bắt\s*tay|trái\s*tim|thả\s*tim|khoanh\s*tay|tạo\s*dáng|"
    r"ngầu|nắm\s*tay|quyết\s*tâm|tặng\s*quà|đưa\s*quà|cử\s*chỉ|"
    r"động\s*tác|hạ\s*tay|dừng\s*lại|chào|tạm\s*biệt|hẹn\s*gặp\s*lại|"
    r"rất\s*vui\s*được\s*gặp|dễ\s*thương|đáng\s*yêu|tuyệt\s*vời|"
    r"thông\s*minh|xinh|đẹp|giỏi)\b",
    re.IGNORECASE,
)


def looks_like_gesture_request(text: str) -> bool:
    """Conservative hint used only to decide whether spoken text is buffered."""
    return bool(_GESTURE_HINT.search(text))


class GestureTurnGuardProcessor(FrameProcessor):
    """Select the gesture guard from transcripts and announce each new user turn."""

    def __init__(
        self,
        callback: Callable[[bool], None],
        on_turn_open: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._callback = callback
        self._on_turn_open = on_turn_open
        self._gesture_hint = False
        self._transcript_hint = ""

    def reset_turn(self) -> None:
        self._gesture_hint = False
        self._transcript_hint = ""
        self._callback(False)

    def _apply_transcript_hint(self, text: str) -> None:
        self._gesture_hint = self._gesture_hint or looks_like_gesture_request(text)
        self._callback(self._gesture_hint)

    def observe_transcript(self, text: str, *, incremental: bool) -> None:
        """Apply one Realtime transcript delta or final transcript."""
        self._transcript_hint = (
            self._transcript_hint + text if incremental else text
        )
        self._apply_transcript_hint(self._transcript_hint)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStartedSpeakingFrame):
            self.reset_turn()
            if self._on_turn_open:
                self._on_turn_open()
        elif isinstance(frame, InterimTranscriptionFrame) and frame.text.strip():
            # Accumulate deltas so a phrase split across them is still recognised.
            self.observe_transcript(frame.text, incremental=True)
        elif isinstance(frame, TranscriptionFrame) and frame.text.strip():
            self.observe_transcript(frame.text, incremental=False)
        await self.push_frame(frame, direction)


class TurnLatencyTracker:
    """Correlate monotonic timing markers without changing pipeline control flow."""

    def __init__(self) -> None:
        self._sequence = 0
        self._started_at: float | None = None
        self._released_at: float | None = None
        self._kind = "unknown"
        self._seen: set[str] = set()
        self.on_sound = lambda: None  # the robot begins to sound

    @property
    def turn_id(self) -> int:
        return self._sequence

    def note_release(self) -> None:
        """Remember the push-to-talk release; hands-free turns have no such edge."""
        self._released_at = time.monotonic()

    def start_turn(self) -> None:
        self._sequence += 1
        self._started_at = time.monotonic()
        self._kind = "unknown"
        self._seen.clear()
        logger.info("VOICE_LATENCY turn={} event=turn_stopped", self._sequence)
        if self._released_at is not None:
            logger.info(
                "VOICE_LATENCY turn={} kind={} metric=release_to_commit_ms ms={:.1f}",
                self._sequence,
                self._kind,
                (self._started_at - self._released_at) * 1000.0,
            )
            self._released_at = None

    def set_transcript(self, text: str) -> None:
        if self._started_at is None:
            self.start_turn()
        if self._kind not in {"gesture", "camera"}:
            self._kind = (
                "gesture_candidate" if looks_like_gesture_request(text) else "chat"
            )

    def mark_tool(self, kind: str) -> None:
        self._kind = kind
        self.mark("tool_call")

    def mark(self, metric: str) -> None:
        if metric == "turn_to_first_audio_ms":
            self.on_sound()
        if self._started_at is None or metric in self._seen:
            return
        self._seen.add(metric)
        elapsed_ms = (time.monotonic() - self._started_at) * 1000.0
        logger.info(
            "VOICE_LATENCY turn={} kind={} metric={} ms={:.1f}",
            self._sequence,
            self._kind,
            metric,
            elapsed_ms,
        )

    def camera_capture(self, *, rpc_ms: float, total_ms: float) -> None:
        logger.info(
            "VOICE_LATENCY turn={} kind=camera metric=camera_rpc_ms ms={:.1f}",
            self._sequence,
            rpc_ms,
        )
        logger.info(
            "VOICE_LATENCY turn={} kind=camera metric=camera_capture_total_ms ms={:.1f}",
            self._sequence,
            total_ms,
        )

