"""The one place that knows whether OpenAI is there.

The voice lives on the robot: microphone, end of a sentence, words, rules, tools and speech need nobody else. OpenAI Realtime is plugged
into it here, behind the same messages. While it is there every message goes through unchanged. When it is not, the same questions are
answered on the robot: a committed sound gets its words from Zipformer, a request for an answer gets one from offline.py. Nothing behind
this class has to ask which of the two it was, and nothing ends because a connection did.

      TurnWire, Pipecat  <-- the messages of the Realtime API -->  Link  <-- websocket -->  OpenAI
                                                                    |
                                                                    +-- words(sound), answer(request) on the robot

A connection that is lost is looked for again in the background. What it still owed (words of a sound, an answer) is made here at once, so
the turn of the person goes on. The new connection gets the settings, the last sentences of the talk and the sound that is not committed
yet; it takes over only between two answers.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field

from loguru import logger

FIRST_S = 3.0        # at the start the voice waits this long for OpenAI, then it begins without
CONNECT_S = 6.0      # to open a connection, and the same again to set it up
SEND_S = 1.5         # a dead network takes no more sound after some of it
ACK_S = 3.0          # a commit or a request without any sign of life from the server
RETRY_S, RETRY_MAX_S = 0.5, 10.0
PING_S = 3.0         # a network that has gone without a word is noticed after two of these at most
WORDS_S = 6.0        # to read a sound here
ANSWER_S = 20.0      # to find an answer here
KEPT = 40            # entries of the talk that are remembered, and of them so many go to a new connection
REPLAYED = 12
SHORTEST = 24000 * 2 // 10  # bytes; the server refuses less than 0.1 s
HEARD_WORDS = 25     # of an answer in several parts: more than this may be spoken already, see ANNOUNCEMENT in turn_wire.py
OVER = frozenset({"session_expired"})  # an error that ends the connection


@dataclass(eq=False)
class _Sound:
    audio: bytes
    event_id: str | None
    item_id: str | None = None


@dataclass(eq=False)
class Request:
    """A response.create, with what the talk says about it."""

    payload: dict
    response_id: str | None = None
    text: str = ""
    calls: dict = field(default_factory=dict)  # call id -> whether its arguments are complete
    cancelled: bool = False
    said: str = ""                # the last words of the person
    call: dict | None = None      # {"name", "arguments"} of the tool whose result is the last thing in the talk
    result: object = None         # that result
    picture: str | None = None    # the picture that belongs to it
    answering: asyncio.Task | None = None

    @property
    def event_id(self) -> str:
        return self.payload.get("event_id") or ""

    @property
    def metadata(self) -> dict | None:
        return (self.payload.get("response") or {}).get("metadata")


class Link:
    """What Pipecat takes for the websocket."""

    def __init__(self, connect, words, answer) -> None:
        """connect: async () -> websocket. words: async (24 kHz PCM16) -> text or None. answer: async (Request) -> {"say": text},
        {"call": tool, "args": {...}} or {} for nothing."""
        self._connect, self._words, self._answer = connect, words, answer
        self.online = False
        self._ws = None              # connected, perhaps not set up yet
        self._created = self._set_up = self._told = False
        self._gone = asyncio.Event()
        self._out: asyncio.Queue = asyncio.Queue()
        self._lock = asyncio.Lock()  # one message after the other, and none while a new connection is brought up to date
        self._session: str | None = None
        self._buffer = bytearray()   # the sound that is not committed yet
        self._open: list = []        # _Sound and Request that the server still owes something
        self._jobs: list = []        # the same, being done here
        self._writing: asyncio.Task | None = None    # the newest sound: words come in order
        self._replying: asyncio.Task | None = None   # the newest request: one answer at a time, but no words wait for an answer
        self._keeper: asyncio.Task | None = None
        self._first = self._ack = None
        self._talk: list[dict] = []  # {"id", "role": user | assistant | result, "text", ...} in order
        self._calls: dict[str, dict] = {}   # call id -> {"name", "arguments"}
        self._there: set[str] = set()       # items and calls that this connection knows
        self._replayed: set[str] = set()
        self._numbers = 0
        self._began = time.monotonic()
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ the side of the voice
    def open(self) -> None:
        self._began = time.monotonic()
        self._emit("session.created", session={})
        self._keeper = asyncio.create_task(self._keep(), name="hb-link")

    async def __aiter__(self):
        while (message := await self._out.get()) is not None:
            yield message

    async def close(self) -> None:
        for timer in (self._first, self._ack):
            if timer is not None:
                timer.cancel()
        tasks = [task for task in (self._keeper, *self._tasks) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ws, self._ws, self.online = self._ws, None, False
        if ws is not None:
            await self._shut(ws)
        self._out.put_nowait(None)

    async def send(self, text: str) -> None:
        event = json.loads(text)
        kind = event["type"]
        async with self._lock:
            if kind == "session.update":
                self._session = text
                if self._created and await self._to_cloud(text):
                    if not self.online:
                        self._tell_session(event)
                    return
                self._tell_session(event)
                return
            sound = self._note(event)
            if kind == "response.cancel":
                self._cancel()
            if self.online:
                owed = self._owed(event, sound)
                if owed is not None:
                    self._open.append(owed)
                ok = await self._to_cloud(text if (changed := await self._for_this_server(event)) is event else changed)
                if ok:
                    if owed is not None:
                        self._expect()
                    return
                if owed is not None:
                    return  # _lost() has seen to it
            self._here(event, sound)

    def renew(self, reason: str) -> None:
        """The server will not go on with this connection. The voice does."""
        self._lost(reason)

    # ------------------------------------------------------------------ the connection
    async def _keep(self) -> None:
        delay, quiet = RETRY_S, False
        while True:
            reader, was, reason = None, False, "closed"
            self._gone = asyncio.Event()
            try:
                ws = await asyncio.wait_for(self._connect(), CONNECT_S)
                self._created = self._set_up = False
                self._ws, self._there, self._replayed = ws, set(), set()
                reader = asyncio.create_task(self._read(ws), name="hb-link-read")
                gone = asyncio.create_task(self._gone.wait())
                try:
                    await asyncio.wait({reader, gone}, timeout=CONNECT_S, return_when=asyncio.FIRST_COMPLETED)
                    if not (self._set_up or reader.done() or self._gone.is_set()):
                        raise TimeoutError("the session was not set up")
                    await asyncio.wait({reader, gone}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    gone.cancel()
                was = self._set_up
                if reader.done() and (error := reader.exception()) is not None:
                    reason = repr(error)
            except asyncio.CancelledError:
                if reader is not None:
                    reader.cancel()
                raise
            except Exception as error:
                reason = repr(error)
            if reader is not None:
                reader.cancel()
            self._lost(reason)
            if was:
                delay, quiet = RETRY_S, False
            elif not quiet:
                quiet = True  # once for each time that it is away
                logger.warning("OpenAI cannot be reached, the robot goes on by itself: {}", reason[:200])
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_S)

    async def _read(self, ws) -> None:
        async for message in ws:
            if self._ws is not ws:
                return
            await self._from_cloud(message)

    async def _to_cloud(self, message) -> bool:
        ws = self._ws
        if ws is None:
            return False
        try:
            await asyncio.wait_for(ws.send(message if isinstance(message, str) else json.dumps(message)), SEND_S)
            return True
        except Exception as error:
            self._lost(repr(error))
            return False

    def _expect(self) -> None:
        """The server answers a commit or a request within some tenths of a second. A network that is gone says nothing at all."""
        if self._ack is None and self._open:
            self._ack = asyncio.get_running_loop().call_later(ACK_S, self._lost, "no sign of life")

    def _lost(self, reason: str) -> None:
        ws, self._ws, online, self.online = self._ws, None, self.online, False
        self._created = self._set_up = False
        self._gone.set()
        if self._ack is not None:
            self._ack.cancel()
            self._ack = None
        if ws is not None:
            self._task(self._shut(ws))
        if not online:
            return
        logger.warning("The connection to OpenAI is lost ({}), the robot goes on by itself", reason[:200])
        owed, self._open = self._open, []
        for item in owed:
            if isinstance(item, _Sound) and item.item_id is None:
                self._committed(item)
            self._do(item)

    @staticmethod
    async def _shut(ws) -> None:
        try:
            await asyncio.wait_for(ws.close(), 2)
        except Exception:
            pass

    async def _attach(self) -> None:
        """Under the lock: the new connection gets what it has to know, and takes over."""
        last = [entry for entry in self._talk if entry["role"] in ("user", "assistant") and entry["text"].strip()][-REPLAYED:]
        for entry in last:
            kind = "input_text" if entry["role"] == "user" else "output_text"
            self._replayed.add(entry["id"])
            self._there.add(entry["id"])
            if not await self._to_cloud({"type": "conversation.item.create", "event_id": self._id("again"), "item": {
                    "id": entry["id"], "type": "message", "role": entry["role"], "status": "completed",
                    "content": [{"type": kind, "text": entry["text"]}]}}):
                return
        for start in range(0, len(self._buffer), 48000):
            if not await self._to_cloud({"type": "input_audio_buffer.append",
                                         "audio": base64.b64encode(self._buffer[start:start + 48000]).decode("ascii")}):
                return
        self.online = True
        logger.info("OpenAI is there, {} sentences of the talk went with it", len(last))

    async def _attach_when_idle(self, ws) -> None:
        while self._ws is ws and not self.online:
            async with self._lock:
                if self._ws is ws and not self._jobs:
                    await self._attach()
                    return
            await asyncio.sleep(0.05)

    # ------------------------------------------------------------------ from the server
    async def _from_cloud(self, message) -> None:
        if self._ack is not None:
            self._ack.cancel()
            self._ack = None
        text = message.decode(errors="replace") if isinstance(message, bytes) else message
        if '"response.output_audio.delta"' in text[:300]:
            self._out.put_nowait(message)
            return
        try:
            event = json.loads(text)
            kind = event["type"]
        except (ValueError, TypeError, KeyError):
            self._out.put_nowait(message)
            return
        if kind == "session.created":
            self._created = True
            async with self._lock:
                if self._session is not None:
                    await self._to_cloud(self._session)
            return
        if kind == "session.updated":
            if not self._set_up:
                self._set_up, ws = True, self._ws
                async with self._lock:
                    if not self._jobs:
                        await self._attach()
                if not self.online:
                    self._task(self._attach_when_idle(ws))
            self._told_session()
        elif kind == "error":
            error = event.get("error") or {}
            if error.get("code") in OVER:
                self._lost(str(error.get("code")))
                return
            self._open = [owed for owed in self._open if not error.get("event_id") or owed.event_id != error["event_id"]]
        elif self._seen(kind, event):
            return
        self._out.put_nowait(message)

    def _seen(self, kind: str, event: dict) -> bool:
        """Keep the talk and what is still owed up to date. True: the voice has sent this item itself, to a connection before."""
        item = event.get("item") or {}
        item_id = event.get("item_id") or item.get("id")
        if item_id:
            self._there.add(item_id)
        if kind.startswith("conversation.item.") and item_id in self._replayed:
            return kind != "conversation.item.deleted"
        if kind == "input_audio_buffer.committed":
            sound = next((owed for owed in self._open if isinstance(owed, _Sound) and owed.item_id is None), None)
            if sound is not None:
                sound.item_id = item_id
            self._say(item_id, "user", "")
        elif kind.startswith("conversation.item.input_audio_transcription.") and not kind.endswith(".delta"):
            self._open = [owed for owed in self._open if not (isinstance(owed, _Sound) and owed.item_id == item_id)]
            self._say(item_id, "user", event.get("transcript") or "")
        elif kind == "conversation.item.added":
            self._item(item)
        elif kind == "response.created":
            response = event["response"]
            waiting = [owed for owed in self._open if isinstance(owed, Request) and owed.response_id is None]
            request = next((owed for owed in waiting if owed.metadata is not None and owed.metadata == response.get("metadata")),
                           waiting[0] if len(waiting) == 1 else None)
            if request is not None:
                request.response_id = response.get("id")
        elif kind in ("response.output_text.delta", "response.output_audio_transcript.delta"):
            if (request := self._request(event)) is not None:
                request.text += event.get("delta") or ""
            self._say(item_id, "assistant", event.get("delta") or "", more=True)
        elif kind == "response.function_call_arguments.done":
            if (call := self._calls.get(event.get("call_id"))) is not None:
                call["arguments"] = event.get("arguments") or "{}"
            if (request := self._request(event)) is not None:
                request.calls[event.get("call_id")] = True
        elif kind == "response.output_item.added" and item.get("type") == "function_call":
            if (request := self._request(event)) is not None:
                request.calls.setdefault(item.get("call_id"), False)
        elif kind == "response.done":
            if (request := self._request(event)) is not None:
                self._open.remove(request)
        return False

    def _request(self, event: dict) -> Request | None:
        response_id = event.get("response_id") or (event.get("response") or {}).get("id")
        return next((owed for owed in self._open if isinstance(owed, Request) and owed.response_id == response_id), None)

    # ------------------------------------------------------------------ the talk
    def _say(self, item_id: str, role: str, text: str, *, more: bool = False, after: str | None = None, **extra) -> None:
        known = next((entry for entry in self._talk if entry["id"] == item_id), None)
        if known is not None:
            known["text"] = known["text"] + text if more else text
            return
        entry = {"id": item_id, "role": role, "text": text, **extra}
        at = next((n + 1 for n, other in enumerate(self._talk) if after is not None and other["id"] == after), len(self._talk))
        self._talk.insert(at, entry)
        del self._talk[:-KEPT]

    def _item(self, item: dict) -> None:
        if item.get("type") == "function_call" and item.get("call_id"):
            self._there.add(item["call_id"])
            self._calls[item["call_id"]] = {"name": item.get("name"), "arguments": item.get("arguments") or "{}"}
            while len(self._calls) > KEPT:
                self._calls.pop(next(iter(self._calls)))
        elif item.get("type") == "message" and item.get("role") in ("user", "assistant") and item.get("id"):
            if all(entry["id"] != item["id"] for entry in self._talk):
                self._say(item["id"], item["role"], "")

    def _note(self, event: dict) -> bytes:
        """What the voice sends changes the talk and the sound that waits. Returns the sound that a commit takes."""
        kind = event["type"]
        if kind == "input_audio_buffer.append":
            self._buffer += base64.b64decode(event["audio"])
        elif kind == "input_audio_buffer.clear":
            self._buffer.clear()
        elif kind == "input_audio_buffer.commit":
            sound = bytes(self._buffer)
            self._buffer.clear()
            return sound
        elif kind == "conversation.item.delete":
            self._talk = [entry for entry in self._talk if entry["id"] != event["item_id"]]
        elif kind == "conversation.item.create":
            item = event["item"]
            if item.get("type") == "function_call_output":
                self._say(item.get("id") or self._id("result"), "result", item.get("output") or "", call_id=item.get("call_id"))
            elif item.get("type") == "message":
                parts = item.get("content") or []
                picture = next((part["image_url"] for part in parts if part.get("type") == "input_image"), None)
                self._say(item.get("id") or self._id("said"), "picture" if picture else item.get("role") or "user",
                          "".join(part.get("text") or "" for part in parts), after=event.get("previous_item_id"),
                          **({"picture": picture} if picture else {}))
        return b""

    def _owed(self, event: dict, sound: bytes):
        if event["type"] == "input_audio_buffer.commit":
            return _Sound(sound, event.get("event_id")) if len(sound) >= SHORTEST else None
        if event["type"] == "response.create" and (event.get("response") or {}).get("conversation") != "none":
            return Request(event)
        return None

    async def _for_this_server(self, event: dict):
        """Another connection than the one before: what this event speaks of may not be known here."""
        kind, item = event["type"], event.get("item") or {}
        if kind == "conversation.item.create":
            if item.get("id"):
                self._there.add(item["id"])
            call_id = item.get("call_id")
            if item.get("type") == "function_call_output" and call_id not in self._there and call_id in self._calls:
                self._there.add(call_id)
                call_item = self._id("call")
                self._replayed.add(call_item)
                await self._to_cloud({"type": "conversation.item.create", "event_id": self._id("again"), "item": {
                    "id": call_item, "type": "function_call", "call_id": call_id, "status": "completed", **self._calls[call_id]}})
            if event.get("previous_item_id") and event["previous_item_id"] not in self._there:
                return {key: value for key, value in event.items() if key != "previous_item_id"}
        return event

    # ------------------------------------------------------------------ on the robot
    def _id(self, kind: str) -> str:
        self._numbers += 1
        return f"hbl_{kind}_{self._numbers}"

    def _emit(self, kind: str, **body) -> None:
        self._out.put_nowait(json.dumps({"type": kind, "event_id": self._id("event"), **body}, ensure_ascii=False))

    def _task(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _tell_session(self, event: dict) -> None:
        """The settings are kept for the next connection, and the voice may go on. At the very start it waits a little for OpenAI."""
        def tell():
            self._told_session()
            self._emit("session.updated", session=event["session"])
        self._told_session()
        left = self._began + FIRST_S - time.monotonic()
        if left > 0 and not self._told:
            self._first = asyncio.get_running_loop().call_later(left, tell)
        else:
            tell()

    def _told_session(self) -> None:
        self._told = self._told or self._set_up or time.monotonic() - self._began >= FIRST_S
        if self._first is not None:
            self._first.cancel()
            self._first = None

    def _here(self, event: dict, sound: bytes) -> None:
        """The robot does itself what the server would have done with this event."""
        kind = event["type"]
        if kind == "input_audio_buffer.clear":
            self._emit("input_audio_buffer.cleared")
        elif kind == "conversation.item.delete":
            self._emit("conversation.item.deleted", item_id=event["item_id"])
        elif kind == "input_audio_buffer.commit":
            owed = self._owed(event, sound)
            if owed is None:
                self._emit("error", error={"type": "invalid_request_error", "code": "input_audio_buffer_commit_empty",
                                           "message": "no sound", "event_id": event.get("event_id")})
                return
            self._committed(owed)
            self._do(owed)
        elif kind == "response.create":
            if (request := self._owed(event, b"")) is not None:
                self._do(request)

    def _cancel(self) -> None:
        request = next((job for job in (*self._jobs, *self._open) if isinstance(job, Request) and not job.cancelled), None)
        if request is not None:
            request.cancelled = True
            if request.answering is not None:
                request.answering.cancel()

    def _committed(self, sound: _Sound) -> None:
        sound.item_id = self._id("user")
        self._say(sound.item_id, "user", "")
        self._emit("input_audio_buffer.committed", item_id=sound.item_id, previous_item_id=None)
        self._emit("conversation.item.added", item={
            "id": sound.item_id, "type": "message", "role": "user", "content": [{"type": "input_audio"}]})

    def _do(self, job) -> None:
        self._jobs.append(job)
        if isinstance(job, _Sound):
            self._writing = self._task(self._work(job, self._write_down, self._writing))
        else:
            self._replying = self._task(self._work(job, self._reply, self._writing, self._replying))

    async def _work(self, job, do, *before) -> None:
        try:
            if earlier := [task for task in before if task is not None and not task.done()]:
                await asyncio.wait(earlier)
            await do(job)
        except Exception:
            logger.exception("The robot could not do this by itself")
        finally:
            self._jobs.remove(job)

    async def _write_down(self, sound: _Sound) -> None:
        text = None  # TurnWire says that nothing was understood
        try:
            text = await asyncio.wait_for(self._words(sound.audio), WORDS_S)
        except Exception as error:
            logger.warning("No words for this sound: {!r}", error)
        self._say(sound.item_id, "user", text or "")
        self._emit("conversation.item.input_audio_transcription.completed", item_id=sound.item_id, content_index=0, transcript=text or "")

    async def _reply(self, request: Request) -> None:
        begun = request.response_id is not None
        if begun and (request.text or request.calls):
            self._end_begun(request)
            return
        request.response_id = request.response_id or self._id("resp")
        if not begun:
            self._emit("response.created", response=self._response(request, "in_progress", []))
        out = {}
        if not request.cancelled:
            self._look_back(request)
            request.answering = self._task(self._answer(request))
            try:
                out = await asyncio.wait_for(request.answering, ANSWER_S) or {}
            except asyncio.CancelledError:
                if not request.cancelled:
                    raise
            except Exception as error:  # an answer that never ends would keep the turn open
                logger.warning("No answer here: {!r}", error)
        if request.cancelled:
            self._emit("response.done", response=self._response(request, "cancelled", []))
            return
        made = []
        if out.get("call"):
            made.append(self._calls_tool(request, out["call"], out.get("args") or {}))
        elif (out.get("say") or "").strip():
            made.append(self._says(request, out["say"].strip()))
        self._emit("response.done", response=self._response(request, "completed", made))

    def _look_back(self, request: Request) -> None:
        said = [entry for entry in self._talk if entry["role"] == "user" and entry["text"]]
        request.said = said[-1]["text"] if said else ""
        last = next((entry for entry in reversed(self._talk) if entry["role"] != "picture"), None)
        if last is not None and last["role"] == "result":
            request.result, request.call = last["text"], self._calls.get(last.get("call_id"))
            request.picture = next((entry["picture"] for entry in reversed(self._talk) if entry["role"] == "picture"), None)

    def _says(self, request: Request, text: str) -> dict:
        item = {"id": self._id("msg"), "type": "message", "role": "assistant", "content": []}
        where = {"response_id": request.response_id, "item_id": item["id"], "output_index": 0, "content_index": 0}
        self._say(item["id"], "assistant", text)
        self._emit("response.output_item.added", response_id=request.response_id, output_index=0, item=item)
        self._emit("conversation.item.added", item=item)
        self._emit("response.output_text.delta", delta=text, **where)
        self._emit("response.output_text.done", text=text, **where)
        return item

    def _calls_tool(self, request: Request, tool: str, arguments: dict) -> dict:
        written = json.dumps(arguments, ensure_ascii=False)
        # The assistant keeps the ids of its orders over a restart, so a count is not enough.
        item = {"id": self._id("fc"), "type": "function_call", "name": tool, "call_id": f"hb-here-{time.monotonic_ns()}", "arguments": written}
        self._item(item)
        self._emit("response.output_item.added", response_id=request.response_id, output_index=0, item=item)
        self._emit("conversation.item.added", item=item)
        self._emit("response.function_call_arguments.done", response_id=request.response_id, item_id=item["id"], output_index=0,
                   call_id=item["call_id"], arguments=written)
        return item

    def _end_begun(self, request: Request) -> None:
        """The connection was lost in the middle of an answer. Nobody has heard a short one yet: TurnWire asks for it again, and then it is
        made here. The person may have heard the beginning of a long one, so that ends where it is."""
        whole = bool(request.calls) and all(request.calls.values())
        again = not whole and not request.cancelled and len(request.text.split()) <= HEARD_WORDS
        status = "cancelled" if request.cancelled else "completed" if whole else "failed" if again else "incomplete"
        self._emit("response.done", response=self._response(request, status, []))

    @staticmethod
    def _response(request: Request, status: str, output: list) -> dict:
        details = {"error": {"message": "the answer was not finished"}} if status == "failed" else None
        return {"id": request.response_id, "object": "realtime.response", "status": status, "status_details": details,
                "output": output, "metadata": request.metadata}
