"""Answer an inspect_camera call with one follow-up: image, tool output and response.create back to back (S3a).

Pipecat 1.5 sends a tool output, and asks for the reply, only when the assistant
aggregator pushes its context (`OpenAIRealtimeLLMService._process_completed_function_calls`), and the aggregator holds
that push while the bot is speaking. Here the three messages go out under one lock; the call_id is then marked done
in the service, so Pipecat's context pass skips it, and the result enters the context with run_llm=False.

One case is left to Pipecat: a response that holds other tool calls too, or whose response.done never came. A reply asked
for here would then start before the other outputs are in the conversation. The image still goes out once.
"""

from __future__ import annotations

import asyncio
import enum

from loguru import logger
from pipecat.frames.frames import FunctionCallResultProperties
from pipecat.services.openai.realtime import events


class Stage(enum.Enum):
    NEW = "new"
    IMAGE_SENT = "image_sent"
    OUTPUT_SENT = "output_sent"
    RESPONSE_REQUESTED = "response_requested"
    DONE = "done"
    ABORTED = "aborted"
    PIPECAT = "pipecat"  # not ours to finish: other calls share the response, or it never ended


_NO_RERUN = FunctionCallResultProperties(run_llm=False)
_TURN_OVER = {"ok": False, "status": "turn_over", "response_language": "vi"}


class _Aborted(Exception):
    pass


class VisionReplyCoordinator:
    """The only sender of an inspect_camera image, its output and the follow-up request."""

    def __init__(self, llm, *, timeout_ms: int = 2000, latency_tracker=None) -> None:
        if not 250 <= timeout_ms <= 5000:
            raise ValueError("camera.reply_timeout_ms must be between 250 and 5000")
        self._llm = llm
        self._timeout_s = timeout_ms / 1000.0
        self._latency_tracker = latency_tracker
        self._lock = asyncio.Lock()
        self._stale_through = 0  # turns up to this id are over
        self.stages: dict[str, Stage] = {}
        llm.track_tool_responses()

    def invalidate_turn(self, turn_id: int) -> None:
        self._stale_through = max(self._stale_through, turn_id)

    def _live(self, turn_id: int, permit) -> bool:
        return turn_id > self._stale_through and permit.valid

    def _set(self, call_id: str, stage: Stage) -> None:
        self.stages[call_id] = stage
        while len(self.stages) > 32:
            self.stages.pop(next(iter(self.stages)))

    async def abandon(self, *, call_id: str, result_callback) -> None:
        """The turn ended before its image went out: finish the call with nothing on the wire."""
        self.cancelled(call_id)
        await result_callback(dict(_TURN_OVER), properties=_NO_RERUN)

    def cancelled(self, call_id: str) -> None:
        """Nothing more may go out for this call, not even Pipecat's "CANCELLED" output and its reply."""
        self._set(call_id, Stage.ABORTED)
        self._llm.claim_tool_output(call_id)

    async def complete_image_call(
        self, *, turn_id: int, call_id: str, permit, image_item, result: dict, result_callback
    ) -> None:
        self._set(call_id, Stage.NEW)
        stage = Stage.NEW
        image_on_wire = False  # set before the send: a cancel inside it may still leave the picture there
        try:
            # Response 1 must be over and hold this one call; otherwise Pipecat sends the outputs and asks for the reply.
            reply = await self._llm.wait_tool_response(call_id, self._timeout_s)
            if not self._live(turn_id, permit) or (reply is not None and reply[1] in ("cancelled", "failed")):
                raise _Aborted("turn over before the image")
            if reply is None or reply[0] != 1 or self._llm.pending_tool_calls():
                self._set(call_id, Stage.PIPECAT)
                logger.info("Vision reply: left to Pipecat for call={} response={}", call_id, reply)
                permit.check()
                await self._llm.send_client_event(events.ConversationItemCreateEvent(item=image_item))
                self._mark("image_attached")
                await result_callback(result)
                return
            async with self._lock:
                self._step(turn_id, permit)
                image_on_wire = True
                await self._llm.send_client_event(events.ConversationItemCreateEvent(item=image_item))
                stage = Stage.IMAGE_SENT
                self._set(call_id, stage)
                self._mark("image_attached")
                self._step(turn_id, permit)
                self._llm.claim_tool_output(call_id)
                await self._llm.send_tool_output(call_id, result)
                stage = Stage.OUTPUT_SENT
                self._set(call_id, stage)
                self._step(turn_id, permit)
                await self._llm.request_response()
                stage = Stage.RESPONSE_REQUESTED
                self._set(call_id, stage)
                self._mark("followup_requested")
            await result_callback(result, properties=_NO_RERUN)
            self._set(call_id, Stage.DONE)
        except asyncio.CancelledError:
            if stage is not Stage.RESPONSE_REQUESTED:
                self.cancelled(call_id)
                if image_on_wire and self._llm.realtime_ready:
                    await self._forget_image(image_item)
            raise
        except Exception as error:
            if stage is Stage.RESPONSE_REQUESTED:
                raise
            logger.warning("Vision reply stopped at {} for call={}: {}", stage.value, call_id, error)
            self.cancelled(call_id)
            if image_on_wire and self._llm.realtime_ready:
                await self._forget_image(image_item)
            await result_callback(dict(_TURN_OVER), properties=_NO_RERUN)

    def _step(self, turn_id: int, permit) -> None:
        if not self._live(turn_id, permit):
            raise _Aborted("turn over")
        if not self._llm.realtime_ready:
            raise _Aborted("realtime connection is down")

    async def _forget_image(self, image_item) -> None:
        """Take the picture back out of the server's conversation so no later turn sees it."""
        await self._llm.send_client_event(events.ConversationItemDeleteEvent(item_id=image_item.id))

    def _mark(self, metric: str) -> None:
        if self._latency_tracker:
            self._latency_tracker.mark(metric)
