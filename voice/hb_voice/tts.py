"""Robot-specific lifecycle fixes for the external streaming TTS service."""

from __future__ import annotations

import asyncio
import time
from collections import deque

from loguru import logger
from pipecat.frames.frames import TTSAudioRawFrame
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

# One stall reconnect at a time and at most one per this interval: a link that
# keeps dropping must not turn into a reconnect loop.
STALL_RECOVERY_MIN_INTERVAL_S = 10.0


class ResilientElevenLabsTTSService(ElevenLabsTTSService):
    """Recover the ElevenLabs socket without discarding the OpenAI session.

    Pipecat already retries its receive loop.  If those retries are exhausted it
    emits an error frame; the application can call :meth:`recover_connection`
    for a fresh, bounded reconnect rather than cancelling the whole pipeline.

    ElevenLabs can also deliver audio after an interrupted context was closed.
    Remember those retired IDs and discard their late packets quietly.  They
    must never recreate an old context or leak into the next reply.

    A stalled socket (robot Wi-Fi loss: audio stops, no ``isFinal``) is handled
    here too.  Pipecat gives up on the context after ``stop_frame_timeout_s``
    but keeps two side effects that this class undoes:

    * ElevenLabs runs with ``pause_frame_processing=True``: after a reply's
      text the service stops taking frames until ``BotStoppedSpeakingFrame``.
      If the stall happened before any audio, the robot never started speaking,
      that frame never comes, and every later frame - tool results included -
      waits for the next user interruption (74 s on 2026-12-08).  Resume when a
      closed turn ends without a single audio chunk.
    * The dead socket stays in use until the 20 s keepalive ping times out
      (up to ~40 s).  Reconnect as soon as the stall is seen.
    """

    def __init__(
        self,
        *args,
        reconnect_attempts: int = 3,
        reconnect_initial_s: float = 0.5,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._hb_reconnect_attempts = reconnect_attempts
        self._hb_reconnect_initial_s = reconnect_initial_s
        self._hb_reconnect_lock = asyncio.Lock()
        self._hb_retired_contexts: deque[str] = deque(maxlen=64)
        # Per-context stall bookkeeping, dropped when the context ends.
        self._hb_audio_chunks: dict[str, int] = {}
        self._hb_turn_closed: set[str] = set()  # close_context sent
        self._hb_provider_closed: set[str] = set()  # isFinal / remove seen
        self._hb_stall_task: asyncio.Task | None = None
        self._hb_last_stall_recovery = float("-inf")

    def _retire_context(self, context_id: str | None) -> None:
        if context_id and context_id not in self._hb_retired_contexts:
            self._hb_retired_contexts.append(context_id)

    def _pop_context_state(self, context_id: str) -> tuple[int, bool, bool]:
        """Return (audio chunks, turn closed, provider closed) and forget them."""
        state = (
            self._hb_audio_chunks.pop(context_id, 0),
            context_id in self._hb_turn_closed,
            context_id in self._hb_provider_closed,
        )
        self._hb_turn_closed.discard(context_id)
        self._hb_provider_closed.discard(context_id)
        return state

    def should_recover_after_error(self, error_frame) -> bool:
        """Let Pipecat finish its own reconnect before starting another one.

        Pipecat reports an ErrorFrame after *each* failed reconnect attempt.
        Starting our recovery on the first frame closes the socket while its
        receive loop is still retrying, extending the period without speech.
        """
        message = str(getattr(error_frame, "error", "")).lower()
        exhausted = (
            "failed to reconnect after" in message
            or "times immediately after connecting" in message
        )
        return exhausted or not self._reconnect_in_progress

    async def append_to_audio_context(self, context_id, frame):
        if not context_id:
            return
        # ``None`` is Pipecat's internal deletion sentinel. It must still reach
        # the queue or the context task/map would leak during reconnect.
        if context_id in self._hb_retired_contexts and frame is not None:
            return
        if frame is None:
            # Pipecat's end-of-context sentinel: ElevenLabs sent isFinal (or
            # the socket was torn down on purpose).  Not a stall.
            self._hb_provider_closed.add(context_id)
        elif isinstance(frame, TTSAudioRawFrame):
            self._hb_audio_chunks[context_id] = (
                self._hb_audio_chunks.get(context_id, 0) + 1
            )
        await super().append_to_audio_context(context_id, frame)

    async def on_turn_context_completed(self):
        # The reply's text is complete and close_context goes out now, so
        # ElevenLabs owes this context an isFinal.
        # Tool-only replies never open an audio context; skip them so this set
        # only holds contexts whose completion will remove them again.
        if self._turn_context_id and self.audio_context_available(self._turn_context_id):
            self._hb_turn_closed.add(self._turn_context_id)
        await super().on_turn_context_completed()

    async def on_audio_context_interrupted(self, context_id: str):
        self._retire_context(context_id)
        self._pop_context_state(context_id)
        await super().on_audio_context_interrupted(context_id)

    async def on_audio_context_completed(self, context_id: str):
        self._retire_context(context_id)
        audio_chunks, turn_closed, provider_closed = self._pop_context_state(context_id)
        await super().on_audio_context_completed(context_id)
        if not turn_closed:
            # Still waiting for text: an idle timeout here is legitimate.
            return
        stalled = not provider_closed
        if stalled:
            # Pipecat ended the context on its idle timeout although the reply
            # was complete: ElevenLabs stopped answering mid-context.
            logger.warning(
                "ElevenLabs context {} stalled: no final message after {} audio chunk(s)",
                context_id,
                audio_chunks,
            )
        if audio_chunks == 0:
            # Nothing played, so BotStoppedSpeakingFrame will never resume us.
            # This also covers a reply whose text went out while a reconnect
            # tore the socket down: the teardown removes the context with the
            # same sentinel as isFinal, so it is not classified as a stall,
            # yet it too leaves frame processing paused (41 s on 2026-12-08).
            await self._maybe_resume_frame_processing()
            logger.warning(
                "Resumed TTS frame processing: context {} ended without audio "
                "so queued tool results are not held",
                context_id,
            )
        if stalled:
            self._schedule_stall_recovery()

    def _schedule_stall_recovery(self) -> None:
        now = time.monotonic()
        if self._hb_stall_task is not None and not self._hb_stall_task.done():
            return
        if self._reconnect_in_progress:
            return
        if now - self._hb_last_stall_recovery < STALL_RECOVERY_MIN_INTERVAL_S:
            logger.info("ElevenLabs stall reconnect skipped: one ran {:.1f}s ago",
                        now - self._hb_last_stall_recovery)
            return
        self._hb_last_stall_recovery = now
        # A task, not an await: disconnecting a dead socket can take seconds
        # and must not hold the audio-context queue we just unblocked.
        self._hb_stall_task = self.create_task(
            self._recover_after_stall(), name="elevenlabs_stall_recovery"
        )

    async def _recover_after_stall(self) -> None:
        logger.warning("Reconnecting ElevenLabs after a stalled reply")
        if not await self.recover_connection():
            logger.error(
                "ElevenLabs stall reconnect failed; Pipecat's own retry and the "
                "pipeline error handler remain in charge"
            )

    async def recover_connection(self) -> bool:
        """Try a fresh WebSocket connection while leaving the pipeline alive."""
        async with self._hb_reconnect_lock:
            delay = self._hb_reconnect_initial_s
            for attempt in range(1, self._hb_reconnect_attempts + 1):
                try:
                    # The failed receive loop may leave contexts that can no
                    # longer receive a final packet. Retire them before the
                    # base disconnect removes its bookkeeping.
                    for context_id in tuple(self.get_audio_contexts()):
                        self._retire_context(context_id)
                    await self._disconnect()
                    await self._connect()
                    if self._websocket is not None:
                        logger.info(
                            "ElevenLabs connection recovered attempt={}", attempt
                        )
                        return True
                except Exception as error:
                    logger.warning(
                        "ElevenLabs reconnect attempt={} failed: {}", attempt, error
                    )
                if attempt < self._hb_reconnect_attempts:
                    await asyncio.sleep(delay)
                    delay *= 2
            return False
