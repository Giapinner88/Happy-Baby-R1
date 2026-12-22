"""One scripted Realtime turn per WebSocket connection."""
import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class TurnScript:
    speech_end_ms: int
    transcript: str
    answer_deltas: tuple[str, ...]
    pause_intervals_ms: tuple[tuple[int, int], ...] = ()
    fault: str = "none"


_FAULTS = ("none", "timeout", "malformed_json", "disconnect", "late_transcript", "late_commit",
           "duplicate_event", "cancel_before_commit", "disconnect_after_commit",
           "tool_before_transcript", "transcript_before_tool")


class RealtimeScenario:
    """Use a schedule row or DelayProfile for timing.

    A schedule row can also supply mode and an optional tool definition
    (name, call_id and arguments). session.update can select turn detection.
    """

    def __init__(self, script: TurnScript, timing):
        self.script = script
        self.timing = timing if hasattr(timing, "get") else vars(timing)
        self.fault = self.timing.get("fault", script.fault)
        if self.fault not in _FAULTS:
            raise ValueError("unknown Realtime fault")
        self.tool = self.timing.get("tool")
        if self.tool is None and self.fault in ("tool_before_transcript", "transcript_before_tool"):
            self.tool = {"name": "inspect_camera", "call_id": "call_1", "arguments": "{}"}

    @staticmethod
    def _start(state, name, coro):
        task = asyncio.create_task(coro)
        state[name] = task
        state["tasks"].append(task)
        return task

    @staticmethod
    async def _error(ws, code):
        await ws.send_json({"type": "error", "error": {"code": code}})

    def _ms(self, state, field):
        return self.timing.get(field, getattr(state["provider"].profile, field))

    async def __call__(self, ws, trace, state, event):
        mode = state.setdefault("mode", self.timing.get("mode", "manual"))
        kind = event.get("type")
        provider = state["provider"]
        if kind == "session.update":
            session = event.get("session") or {}
            audio_input = (session.get("audio") or {}).get("input") or {}
            turn = audio_input.get("turn_detection", session.get("turn_detection", {}))
            if turn is None or turn.get("type") in ("manual", "semantic", "semantic_vad"):
                state["mode"] = "manual" if turn is None or turn.get("type") == "manual" else "semantic"
            await ws.send_json({"type": "session.updated", "session": session})
        elif kind == "input_audio_buffer.append" and "speech_task" not in state:
            self._start(state, "speech_task", self._speech(ws, trace, state, mode))
        elif kind == "input_audio_buffer.commit":
            if mode == "semantic":
                await self._error(ws, "client_commit_in_semantic_mode")
            elif "commit_task" in state:
                await self._error(ws, "duplicate_commit")
            else:
                self._start(state, "commit_task", self._commit(ws, trace, state))
        elif kind == "conversation.item.create":
            item = event.get("item") or {}
            if item.get("type") == "function_call_output":
                state["outputs"].add(item.get("call_id"))
                provider._note("rt_tool_result", trace)
            for part in item.get("content") or []:
                if part.get("type") == "input_image":
                    state["images"] += 1
                    provider._note("rt_image", trace)
        elif kind == "response.create":
            provider._note("rt_create", trace)
            if mode == "semantic" and not state.get("tool_sent_once"):
                await self._error(ws, "client_create_in_semantic_mode")
            elif "commit_task" not in state:
                await self._error(ws, "commit_required")
            elif state.get("response_task") and not state["response_task"].done():
                await self._error(ws, "response_in_progress")
            elif state["call_id"] and not (state["call_id"] in state["outputs"] and state["images"]):
                await self._error(ws, "missing_image_or_tool_output")
            elif state.get("answered"):
                await self._error(ws, "response_already_completed")
            else:
                self._start(state, "response_task", self._respond(ws, trace, state))
        elif kind == "response.cancel":
            task = state.get("response_task") or state.get("commit_task") or state.get("speech_task")
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await self._cancelled(ws, trace, state)

    async def _speech(self, ws, trace, state, mode):
        await ws.send_json({"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "item_1"})
        end = self.script.speech_end_ms
        hold = self._ms(state, "commit_ms")
        if mode == "semantic":
            for start, stop in self.script.pause_intervals_ms:
                if stop - start >= hold and start < end:
                    end = start
                    break
        await asyncio.sleep(end / 1000)
        await ws.send_json({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": end, "item_id": "item_1"})
        if mode == "semantic":
            self._start(state, "commit_task", self._commit(ws, trace, state, auto=True))

    async def _cancelled(self, ws, trace, state):
        state["provider"]._note("rt_cancelled", trace)
        await ws.send_json({"type": "response.done", "response": {"status": "cancelled", "output": []}})

    async def _commit(self, ws, trace, state, auto=False):
        provider = state["provider"]
        if self.fault == "cancel_before_commit":
            await self._cancelled(ws, trace, state)
            return False
        if self.fault == "timeout":
            await asyncio.Future()
        if self.fault in ("malformed_json", "disconnect"):
            if self.fault == "malformed_json":
                await ws.send_str("{")
            else:
                await ws.close()
            return False
        delay = self._ms(state, "commit_ms") + (500 if self.fault == "late_commit" else 0)
        committed = {"type": "input_audio_buffer.committed", "item_id": "item_1"}
        await provider._play(ws, trace, "rt_commit", [(delay, committed)])
        state["committed_at"] = asyncio.get_running_loop().time()
        provider._note("rt_commit", trace)
        if self.fault == "disconnect_after_commit":
            await ws.close()
            return False
        if self.fault == "duplicate_event":
            await ws.send_json(committed)
        self._start(state, "transcript_task", self._transcript(ws, trace, state))
        if auto and "response_task" not in state:
            self._start(state, "response_task", self._respond(ws, trace, state))
        return True

    async def _transcript(self, ws, trace, state):
        provider = state["provider"]
        message = {"type": "conversation.item.input_audio_transcription.completed",
                   "item_id": "item_1", "transcript": self.script.transcript}
        delay = self._ms(state, "transcript_ms") + (500 if self.fault == "late_transcript" else 0)
        if self.fault == "tool_before_transcript":
            await state.setdefault("tool_sent", asyncio.Event()).wait()
        await provider._play(ws, trace, "rt_transcript", [(delay, message)])

    async def _respond(self, ws, trace, state):
        if not await asyncio.shield(state["commit_task"]):
            return
        provider = state["provider"]
        if self.tool and not state.get("tool_sent_once"):
            if self.fault == "transcript_before_tool":
                await asyncio.shield(state["transcript_task"])
            tool = {"type": "function_call", **self.tool}
            state["call_id"] = tool["call_id"]
            await provider._play(ws, trace, "rt_tool", [
                (0, {"type": "response.created", "response": {"status": "in_progress"}}),
                (self._ms(state, "tool_ms"), {"type": "response.done", "response": {
                    "status": "completed", "output": [tool]}}),
            ])
            state["tool_sent_once"] = True
            provider._note("rt_tool", trace)
            state.setdefault("tool_sent", asyncio.Event()).set()
            return
        delay = self._ms(state, "answer_ms")
        if not state.get("tool_sent_once"):
            elapsed = (asyncio.get_running_loop().time() - state["committed_at"]) * 1000
            delay = max(0, delay - elapsed)
        steps = provider._answer_steps(delay, self.script.answer_deltas)
        await provider._play(ws, trace, "rt_answer", steps)
        state["answered"] = True
        provider._note("rt_final", trace)
