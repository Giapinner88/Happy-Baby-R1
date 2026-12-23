"""What the Realtime server and Pipecat may see of a turn while the robot decides whether it is over.

Everything is decided on raw server messages, before Pipecat parses them. A prepared answer that is dropped has
therefore never existed for TTS, the transcript log, the conversation context or a tool.

  message of a dropped commit or response  -> discarded, and its items are deleted on the server
  message of a turn not confirmed yet      -> held, handed on in order at confirm()
  a finished tool call of a turn not final -> held on its own, handed on by allow_actions()
  a stop tool                              -> handed on at once, even from an answer that was dropped

One response at a time: a request made while another response is still running waits for its response.done.

With `local` (KB002 in local_talk.py) a question is not sent on at once. The audio is committed, the server writes the
words down, and KB002 answers them or leaves them to the server. Its answer is written into the server's conversation and
handed to Pipecat as the same messages as a response, so sound, interruption and transcript know no difference. While the
robot is doing something, and shortly after, every turn goes straight to the server: a stop order may not wait.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

from loguru import logger
from pipecat.services.openai.realtime.events import (
    ConversationItem,
    ConversationItemCreateEvent,
    ConversationItemDeleteEvent,
    InputAudioBufferClearEvent,
    InputAudioBufferCommitEvent,
    ItemContent,
    ResponseCancelEvent,
    ResponseCreateEvent,
    ResponseProperties,
)

from .camera_consent import is_withdrawal

# Stopping is safe on half a sentence and must never wait.
STOP_TOOLS = frozenset({"cancel_task", "cancel_find", "cancel_approach", "cancel_gesture"})
REQUEST_METADATA = "hb_voice_request"
REQUEST_PREFIX = "hbt_ask_"
CALL_READY = "response.function_call_arguments.done"
BUSY = "conversation_already_has_active_response"
DYING_RESPONSE_S = 1.5  # how long a cancelled response may take to say it is over
MAYBE_STOP_S = 3.0  # a dropped answer to a turn this short may still become a stop call, so it is not cancelled
CHECK_S = 5.0       # no answer about a short sound: the tools that wait for it do not start
PATIENCE_S = 0.3    # unless the next answer has waited this long for it
TEXT_S = 2.0        # no words from the server by then: it answers without KB002
ACTING_S = 20.0     # after a tool ran, what is said is mostly about that
TOOL_LIMIT_S = 330.0  # a tool that never reported its end (the longest task may take 320 s)
RETRY_DELAYS_S = (1.0, 3.0)  # a confirmed question whose answer failed on the server
QUIET_AFTER_FAILURE_S = 10.0  # no prepared answers for this long after a rate limit
NOT_FINISHED = {
    "ok": False, "status": "not_requested",
    "answer": "Chưa nghe hết câu nên chưa làm gì. Nói đúng một câu ngắn: 'Mình chưa nghe rõ, bạn nói lại giúp mình nhé.'",
}


@dataclass(eq=False)
class Turn:
    """One utterance of the person, however many pauses it has."""

    audio: bytearray = field(default_factory=bytearray)
    confirmed: bool = False  # the answer may be heard
    final: bool = False      # tools may run
    refused: bool = False    # the end was never heard: tools may not run at all
    acted: bool = False      # a tool has run, so this turn cannot be taken back any more
    spoken: bool = False     # the robot has started to talk
    merged: bool = False     # speech went on after confirm()
    stopped_early: bool = False  # a stop tool of a withdrawn answer ran: the new answer covers its result
    holds: bool = False      # an action waits until a possible stop is resolved
    checked_turn: Turn | None = None  # the request this side check can invalidate
    listen_in: bool = False  # asked beside the robot's sentence, only for a stop order; dropped at its end
    text: str | None = None  # what the server wrote down
    await_text: bool = False  # hold the reply to a quiet utterance until it has recognizable words
    reheard: bool = False    # asked again because of a faint sound
    loud: float = 0.0        # typical peak of its speech
    trying: bool = False     # KB002 has the question, the server was not asked for an answer yet
    attempt: asyncio.Task | None = None
    over: asyncio.Event | None = None  # set by confirm(): KB002 may speak and remember
    words: asyncio.Event | None = None  # `text` is there
    noted: bool = False      # KB002 keeps something of this turn, see LocalTalk.undo
    prepared: int = 0
    failures: int = 0
    held: list = field(default_factory=list)   # (message, owner) in wire order
    calls: list = field(default_factory=list)  # the same, for finished tool calls


@dataclass(eq=False)
class _Commit:
    turn: Turn
    event_id: str
    item_id: str | None = None
    dead: bool = False


@dataclass(eq=False)
class _Ask:
    turn: Turn
    event_id: str
    response_id: str | None = None
    dead: bool = False
    done: bool = False
    whole: bool = False  # the server finished it
    cancelled: bool = False
    unwanted: bool = False  # the next answer waits for its end: cancel it as soon as it is known not to be a stop
    items: dict = field(default_factory=dict)  # output item id -> call id, or None for a message
    names: dict = field(default_factory=dict)  # call id -> tool name
    ran: set = field(default_factory=set)      # call ids handed to Pipecat
    gone: set = field(default_factory=set)     # item ids deleted already
    text: str = ""            # all of it, also what was dropped
    text_kind: str | None = None  # "text" or "audio", so both delta streams never double
    voiced: bool = False      # handed on, so the robot may be saying it
    after: str | None = None  # the item before this answer
    keep: str | None = None   # cut off: the part that was heard replaces the answer
    kept_id: str | None = None
    from_word: int = 0        # said again from this word on
    noted: bool = False       # KB002 knows this answer


class TurnWire:
    def __init__(self, service) -> None:
        self._service = service
        self.on = False  # hands-free with local turns; push-to-talk is passed through untouched
        self.hearing = False  # the person is speaking: nobody may ask for an answer now
        self.missed = False  # somebody did ask while the person was speaking
        self.checking: Turn | None = None  # a short sound that may be a stop order; until that is known no tool starts
        self.quiet_until = 0.0
        self.local = None  # LocalTalk
        self._ready: asyncio.Queue = asyncio.Queue()
        self._ids = 0
        self._tasks: set[asyncio.Task] = set()
        self.reset()

    def reset(self) -> None:
        """New connection: nothing of the old conversation is left."""
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        for turn in (getattr(self, "current", None), getattr(self, "_pressed", None)):
            self._stop_trying(turn)
        self.current: Turn | None = None
        self._pressed: Turn | None = None  # push-to-talk: the turn that was just committed
        self._known: dict[str, None] = {}  # every item of the server's conversation
        self._press_open = False           # its answer was not asked for yet
        self._press_said = ""              # the server's answer to it
        self._running: dict[str, float] = {}  # tools without a result yet, and when they started
        self._ran_at = float("-inf")
        self.hearing = self.missed = self.speech_pending = False
        self.checking = None
        self._commits: list[_Commit] = []
        self._asks: list[_Ask] = []
        self._made: set[str] = set()  # items this class wrote; Pipecat must not see them
        self._last_item: str | None = None
        self._waiting: ResponseCreateEvent | None = None
        self._own: ResponseCreateEvent | None = None  # asked by the turn taker, not by Pipecat after a tool result
        while not self._ready.empty():
            self._ready.get_nowait()

    # ------------------------------------------------------------------ to the server
    def _id(self, kind: str) -> str:
        self._ids += 1
        return f"hbt_{kind}_{self._ids}"

    async def _send(self, event) -> None:
        await self._service.send_client_event(event)

    async def clear(self) -> None:
        await self._send(InputAudioBufferClearEvent(event_id=self._id("clear")))

    async def ask(self, turn: Turn, *, commit: bool = True) -> None:
        """Commit what was sent and request the answer. It stays held until confirm()."""
        self.current = turn
        self.missed = False
        if commit:
            record = _Commit(turn, self._id("commit"))
            self._commits.append(record)
            await self._send(InputAudioBufferCommitEvent(event_id=record.event_id))
            if self.local is not None and not turn.listen_in and not self.acting:
                self._try_local(turn)
                return
        self._own = ResponseCreateEvent()
        await self._send(self._own)

    # ------------------------------------------------------------------ KB002 first
    @property
    def acting(self) -> bool:
        now = time.monotonic()
        return now - self._ran_at < ACTING_S or any(now - began < TOOL_LIMIT_S for began in self._running.values())

    def _try_local(self, turn: Turn) -> None:
        self._stop_trying(turn)
        turn.trying, turn.over = True, asyncio.Event()
        if turn.confirmed:
            turn.over.set()
        turn.attempt = attempt = asyncio.create_task(self._local_answer(turn), name="hb-local-talk")
        self._tasks.add(attempt)
        attempt.add_done_callback(self._tasks.discard)

    @staticmethod
    def _stop_trying(turn: Turn | None) -> None:
        if turn is not None and turn.trying:
            turn.trying = False
            if turn.attempt is not None:
                turn.attempt.cancel()

    async def _local_answer(self, turn: Turn) -> None:
        began, text, why = time.monotonic(), None, "no words"
        try:
            if turn.text is None:
                turn.words = asyncio.Event()
                self.local.ready()
                await asyncio.wait_for(turn.words.wait(), TEXT_S)
            if turn.text and turn.text.strip():
                turn.noted = True
                text, why = await self.local.answer(turn.text, turn.over)
        except asyncio.TimeoutError:
            pass
        except Exception as error:
            logger.error("KB002 failed: {!r}", error)
            why = "failed"
        if not turn.trying or turn.attempt is not asyncio.current_task():
            return
        turn.trying = False
        logger.info("KB002 {} after {:.0f}ms: {}", "answers" if text else "hands over", (time.monotonic() - began) * 1000, why)
        if text:
            await self._local_say(turn, text)
        elif turn is self._pressed or turn is self.current:
            self._own = ResponseCreateEvent()
            await self._send(self._own)

    async def _local_say(self, turn: Turn, text: str) -> None:
        after = next((c.item_id for c in reversed(self._commits) if c.turn is turn and not c.dead), None)
        if self.local.wiped:
            await self._delete(list(self._known))
            after = None
        item_id = self._id("item")
        ask = _Ask(turn, self._id("ask"), response_id=self._id("local"), done=True, whole=True, items={item_id: None},
                   text=text, text_kind="text", after=after, noted=True)
        self._asks = [*self._asks[-15:], ask]
        self._last_item = item_id
        await self._create(item_id, after, text)
        item = {"id": item_id, "type": "message", "role": "assistant", "content": []}
        response = {"id": ask.response_id, "object": "realtime.response", "status_details": None, "output": [item]}
        where = {"response_id": ask.response_id, "item_id": item_id, "output_index": 0, "content_index": 0}
        for kind, body in (
            ("response.created", {"response": {**response, "status": "in_progress"}}),
            ("conversation.item.added", {"item": item}),
            ("response.output_text.delta", {**where, "delta": text}),
            ("response.output_text.done", {**where, "text": text}),
            ("response.done", {"response": {**response, "status": "completed"}}),
        ):
            self._hand_on(json.dumps({"type": kind, "event_id": self._id("event"), **body}), ask)

    async def aside(self, text: str) -> bool:
        """A sentence of the robot's own while a tool runs. Not while somebody speaks or waits for an answer.

        The server is not told, but a person who speaks over it must cut this sentence and not the answer before it.
        """
        turn = self.current
        if self.hearing or self.checking is not None or self._waiting is not None or turn is None or not (
                turn.confirmed and self._running and not turn.trying and self.has_answer(turn)):
            return False
        self._asks = [*self._asks[-15:], _Ask(turn, self._id("ask"), response_id=self._id("local"), done=True, whole=True,
                                              text=text, text_kind="text", voiced=True)]
        await self._service.say(text)
        return True

    def has_answer(self, turn: Turn, *, running: bool = False) -> bool:
        return turn.trying or self._waiting is not None or any(
            a.turn is turn and not a.dead and not (running and a.done) for a in self._asks)

    def may_act(self, turn: Turn) -> bool:
        """A tool call waits, or the answer is not complete and may still bring one."""
        return turn.trying or bool(turn.calls) or any(a.turn is turn and not a.dead and not a.done for a in self._asks)

    def has_run(self, turn: Turn) -> bool:
        return any(ask.turn is turn and ask.ran for ask in self._asks)

    def admit(self, event) -> bool:
        """Every event passes here, also the response.create that Pipecat sends after a tool result."""
        if isinstance(event, ConversationItemCreateEvent) and event.item.type == "function_call_output":
            self._running.pop(event.item.call_id, None)
            self._ran_at = time.monotonic()
        if not self.on and self.local is not None:
            return self._admit_pressed(event)
        if not self.on or not isinstance(event, ResponseCreateEvent):
            return True
        if self.hearing or self.current is None:
            # The result is in the conversation already; the answer to what is being said now will cover it.
            self.missed = self.hearing
            return self.current is None and not self.hearing
        if event is not self._own:
            self._stop_trying(self.current)  # the answer to a tool result covers what was said meanwhile
        if event is not self._own and self.current.stopped_early:
            self.current.stopped_early = False
            if not any(ask.turn is self.current and not ask.dead and ask.ran for ask in self._asks):
                return False
        if any(not ask.done for ask in self._asks):
            self._waiting = event
            if all(ask.dead for ask in self._asks if not ask.done):
                self._later(PATIENCE_S, self._cancel_dead)
                self._later(PATIENCE_S + DYING_RESPONSE_S, self._ask_anyway)
            return False
        event.event_id = self._id("ask")
        self._asks = [*self._asks[-15:], _Ask(self.current, event.event_id)]
        return True

    def _admit_pressed(self, event) -> bool:
        """Push-to-talk: Pipecat commits and asks at once. KB002 gets the question in between."""
        if isinstance(event, InputAudioBufferClearEvent):  # a new press, or the turn was thrown away
            self._stop_trying(self._pressed)
        elif isinstance(event, InputAudioBufferCommitEvent):
            self._stop_trying(self._pressed)
            self._pressed, self._press_open = Turn(confirmed=True, final=True), True
            event.event_id = self._id("press")
            self._commits.append(_Commit(self._pressed, event.event_id))
        elif isinstance(event, ResponseCreateEvent) and event is not self._own and self._press_open:
            self._press_open = False
            if not self.acting:
                self._try_local(self._pressed)
                return False
        return True

    def _watch_pressed(self, kind: str, event: dict) -> None:
        """Push-to-talk: what the server says and does, for KB002."""
        if kind == "response.created":
            self._press_said = ""
        elif kind == "response.output_text.delta":
            self._press_said += event.get("delta") or ""
        elif kind == CALL_READY:
            self._running[event.get("call_id")] = time.monotonic()
        elif kind == "response.done" and self._press_said.strip() and self._pressed is not None and self._pressed.text:
            self.local.note(self._pressed.text, self._press_said)

    def _note(self, ask: _Ask) -> None:
        """KB002 has to know what the server said, but only what the person can hear."""
        if (self.local is not None and ask.done and not ask.dead and not ask.noted and ask.turn.confirmed
                and not ask.turn.listen_in and ask.text.strip() and ask.turn.text):
            ask.noted = ask.turn.noted = True
            self.local.note(ask.turn.text, ask.text)

    async def _words_only(self) -> None:
        """After a refused call: the model may not simply call again."""
        await self._send(ResponseCreateEvent(response=ResponseProperties(
            tool_choice="none", output_modalities=self._service._get_enabled_modalities())))  # the default is audio

    async def _next(self) -> None:
        if (self.on and self.checking is not None and not self._checking_started(self.checking)
                and not self.hearing and all(ask.done for ask in self._asks)):
            await self._check()
            return
        event, self._waiting = self._waiting, None
        if event is not None:
            await self._send(event)

    async def _ask_anyway(self) -> None:
        if self._waiting is not None:
            # One that has not even begun by now must not block the next answer for good.
            await self._cancel([ask for ask in self._asks if ask.dead and not ask.done
                                and ask.items and not STOP_TOOLS.intersection(ask.names.values())])
            for ask in self._asks:
                ask.done = ask.done or ask.dead
            await self._next()

    async def _cancel_dead(self) -> None:
        if self._waiting is not None:
            for ask in self._asks:
                ask.unwanted = ask.unwanted or (ask.dead and not ask.done)
            await self._cancel_unless_stop([ask for ask in self._asks if ask.unwanted])

    async def _cancel_unless_stop(self, asks) -> None:
        """Until its first item shows what an answer is going to be, it may be a stop call."""
        await self._cancel([ask for ask in asks if not ask.done and ask.items
                            and not STOP_TOOLS.intersection(ask.names.values())])

    async def _cancel(self, asks) -> None:
        for ask in asks:
            if not ask.cancelled:  # one response at a time, so there is at most one to cancel
                ask.cancelled = True
                await self._send(ResponseCancelEvent(event_id=self._id("cancel")))

    async def answer_results(self) -> None:
        await self._send(ResponseCreateEvent())

    async def answer_missed(self) -> None:
        """The person's turn came to nothing: give the answer that it had put off."""
        if self.missed and not self.hearing:
            self.missed = False
            await self._send(ResponseCreateEvent())

    def silent(self) -> None:
        """Hands-free ends: a request that still waits belongs to a turn that is over."""
        self.on = self.missed = False
        self.checking = self._waiting = None
        self._stop_trying(self.current)

    def _later(self, delay: float, action) -> None:
        async def run():
            await asyncio.sleep(delay)
            await action()
        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ decisions of the turn taker
    def confirm(self, turn: Turn) -> None:
        turn.confirmed = True
        if turn.over is not None:
            turn.over.set()
        if not turn.await_text:
            held, turn.held = turn.held, []
            for message, owner in held:
                self._hand_on(message, owner)
            for ask in self._asks:
                if ask.turn is turn:
                    self._note(ask)

    async def allow_actions(self, turn: Turn) -> None:
        turn.refused |= is_withdrawal(turn.text or "")
        turn.final = self.on and turn is self.current and not turn.refused
        if turn.final and self._held_back():
            return  # _checked() goes on
        calls, turn.calls = turn.calls, []
        if turn.refused and calls:
            for message, ask in calls:
                await self._refuse(ask, json.loads(message)["call_id"])
            await self._words_only()
            return
        for message, ask in calls:
            await self._call(message, ask, json.loads(message)["call_id"])

    async def withdraw(self, turn: Turn, *, question: bool) -> None:
        """Take back every answer to this turn that nobody has heard and, with `question`, what it answered."""
        turn.held.clear()
        turn.calls.clear()
        self._stop_trying(turn)
        gone = []
        if question:
            if turn.noted:
                turn.noted = False
                self.local.undo()
            turn.text = None
            for record in self._commits:
                if record.turn is turn and not record.dead:
                    record.dead = True
                    if record.item_id:  # otherwise deleted when its commit is reported
                        gone.append(record.item_id)
        running = []
        for ask in self._asks:
            if ask.dead or (ask.turn.listen_in and ask.turn is not turn):
                continue
            if ask.done and (turn.spoken or ask.turn is not turn):
                gone += self._forget(ask, calls_only=True)  # heard, so it stays, but not a call that never ran
                continue
            ask.dead = True
            turn.stopped_early = turn.stopped_early or (bool(ask.ran) and not turn.acted)
            if ask.done:
                gone += self._forget(ask)
            else:
                running.append(ask)  # its items are deleted when the server says it is over
        self._waiting = None
        if len(turn.audio) / 48000 > MAYBE_STOP_S:
            await self._cancel_unless_stop(running)
        await self._delete(gone)

    def _forget(self, ask: _Ask, *, calls_only: bool = False) -> list[str]:
        """Item ids to delete. A call that ran stays: its output is, or will be, in the conversation."""
        gone = []
        for item_id, call_id in ask.items.items():
            if call_id in ask.ran or (calls_only and call_id is None):
                continue
            gone.append(item_id)
            if call_id is not None:
                self._service._pending_function_calls.pop(call_id, None)
        for item_id in gone:
            del ask.items[item_id]
        ask.gone.update(gone)
        return gone

    async def _drop(self, turn: Turn) -> None:
        """Take back this turn alone, the answers to all others stay."""
        self._stop_trying(turn)
        turn.held.clear()
        turn.calls.clear()
        gone = []
        for record in self._commits:
            if record.turn is turn and not record.dead:
                record.dead = True
                if record.item_id:
                    gone.append(record.item_id)
        for ask in self._asks:
            if ask.turn is turn and not ask.dead:
                ask.dead = True
                if ask.done:
                    gone += self._forget(ask)
        await self._delete(gone)

    async def _delete(self, item_ids) -> None:
        for item_id in item_ids:
            self._known.pop(item_id, None)
            await self._send(ConversationItemDeleteEvent(event_id=self._id("delete"), item_id=item_id))

    # ------------------------------------------------------------------ an answer that is cut off
    def saying(self, start: str) -> _Ask | None:
        """The answer whose sound begins with these words, or else the latest one that was handed on."""
        voiced = [ask for ask in self._asks if ask.voiced and ask.text]
        begin = start.split()
        for ask in reversed(voiced):
            spoken = ask.text.split()[ask.from_word:]
            if begin and spoken[:len(begin)] == begin:
                return ask
        return voiced[-1] if voiced else None

    async def cut(self, ask: _Ask, count: int) -> None:
        """Only the first `count` words of this sound were heard. What was to follow it was not heard at all."""
        for later in self._asks[self._asks.index(ask) + 1:]:
            if later.voiced and not later.dead:
                later.dead, later.keep = True, ""
                if later.done:
                    await self._replace(later)
        ask.keep = " ".join(ask.text.split()[:ask.from_word + count])
        if ask.noted:
            self.local.heard(ask.text, ask.keep)
        ask.dead = True
        if ask.done:
            await self._replace(ask)

    async def _replace(self, ask: _Ask) -> None:
        gone = self._forget(ask)
        if ask.kept_id:
            gone.append(ask.kept_id)
            ask.kept_id = None
        await self._delete(gone)
        if ask.keep:
            ask.kept_id = self._id("item")
            await self._write(ask, ask.after)

    async def _write(self, ask: _Ask, after: str | None) -> None:
        await self._create(ask.kept_id, after, ask.keep)

    async def _create(self, item_id: str, after: str | None, text: str) -> None:
        self._made.add(item_id)
        self._known[item_id] = None
        await self._send(ConversationItemCreateEvent(
            event_id=item_id, previous_item_id=after, item=ConversationItem(
                id=item_id, type="message", role="assistant", status="completed",
                content=[ItemContent(type="output_text", text=text)])))

    async def restore(self, ask: _Ask) -> bool:
        """It was not a person after all. True: the robot can say the rest. False: it has to answer again."""
        lost_a_call = any(call_id not in ask.ran for call_id in ask.names)
        if self.has_run(ask.turn) or (ask.whole and not lost_a_call):
            ask.keep = ask.text
            if ask.done:
                await self._replace(ask)
            return True
        ask.keep = ""
        if ask.done:
            await self._replace(ask)
        return False

    def answers_first(self, ask: _Ask) -> bool:
        """It is the first answer to its question, not the result of a task or a cue."""
        return ask is next((a for a in self._asks if a.turn is ask.turn and a.voiced and not a.dead), None)

    async def listen_in(self, turn: Turn) -> None:
        """Is this short sound a stop order? Nothing else can come of it.

        While an answer is being made the question waits for its end. Tools wait for the reply.
        """
        turn.listen_in = True
        turn.checked_turn = self.current
        if self.checking is not None and self.checking.checked_turn is turn.checked_turn:
            turn.holds = turn.holds or self.checking.holds
            if not self._checking_started(self.checking):
                turn.audio = self.checking.audio + turn.audio
        self.checking = turn
        if all(ask.done for ask in self._asks) and not self.hearing:
            await self._check()
        else:
            await self._cut_in(turn)
        self._later(CHECK_S, lambda: self._checked(turn, late=True))

    def _held_back(self) -> bool:
        return self.checking is not None and self.checking.holds

    def _checking_started(self, turn: Turn) -> bool:
        return any(ask.turn is turn for ask in self._asks)

    async def _cut_in(self, turn: Turn) -> None:
        """A stop order may not wait for a long answer. What is written by now is spoken."""
        if self.on and self.checking is turn and not self._checking_started(turn) and not self.hearing:
            await self._cancel_unless_stop(self._asks)

    def unasked_sound(self) -> bytes:
        """A short sound that still waits to be asked about: the person speaks again, so it belongs to that."""
        if self.checking is None or self._checking_started(self.checking):
            return b""
        turn, self.checking = self.checking, None
        return bytes(turn.audio)

    async def _check(self) -> None:
        turn, before = self.checking, self.current
        await self._service.send_turn_audio(bytes(turn.audio))
        self._waiting, waiting = None, self._waiting
        missed = self.missed
        await self.ask(turn)
        self.current, self._waiting, self.missed = before, waiting, missed

    async def _checked(self, turn: Turn, *, late: bool = False) -> None:
        if self.checking is not turn:
            return
        current = turn.checked_turn
        if current is not None and (is_withdrawal(turn.text or "") or (turn.holds and (late or turn.text is None))):
            current.refused, current.final = True, False
        self.checking = None
        await self._drop(turn)
        if current is not None and current is self.current and (current.final or current.refused):
            await self.allow_actions(current)

    # ------------------------------------------------------------------ from the server
    async def messages(self, websocket, observe):
        """The server's messages as Pipecat may see them."""
        async def pump():
            try:
                async for message in websocket:
                    observe(message)
                    await self._receive(message)
                self._ready.put_nowait((None, None))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._ready.put_nowait((error, None))

        task = asyncio.create_task(pump(), name="hb-turn-wire")
        try:
            while True:
                message, owner = await self._ready.get()
                if message is None:
                    return
                if isinstance(message, Exception):
                    raise message
                if owner is None or not owner.dead:
                    yield message
        finally:
            task.cancel()

    def _pass(self, message, owner=None) -> None:
        self._ready.put_nowait((message, owner))

    def _owner(self, kind: str, event: dict):
        """The commit or response this message belongs to; None when it is not one of ours."""
        response = event.get("response_id") or (event.get("response") or {}).get("id")
        item = event.get("item") or {}
        item_id = event.get("item_id") or item.get("id")
        if kind == "response.created":
            metadata = event["response"].get("metadata") or {}
            request = metadata.get(REQUEST_METADATA)
            pending = [a for a in self._asks if a.response_id is None]
            # With no tag, accept an unambiguous response from a compatible server.
            ask = next((a for a in pending if a.event_id == request), None)
            if request is None and len(pending) == 1:
                ask = pending[0]
            if ask is not None:
                ask.response_id, ask.after = response, self._last_item
                if ask.dead:  # given up on: a cancel sent before now met nothing
                    ask.done = ask.cancelled = False
            return ask
        if response:
            owner = next((a for a in self._asks if a.response_id == response), None)
        else:
            owner = next((a for a in self._asks if item_id and item_id in a.items), None)
            if owner is None:
                owner = next((c for c in self._commits if item_id and c.item_id == item_id), None)
            if owner is None and kind == "conversation.item.added" and (
                item.get("type") == "function_call" or item.get("role") == "assistant"
            ):
                owner = next((a for a in self._asks if a.response_id and not a.done), None)
        if isinstance(owner, _Ask):
            for output in [item, *((event.get("response") or {}).get("output") or [])]:
                if output.get("id") and output["id"] not in owner.gone and output.get("type") in ("message", "function_call"):
                    call_id = output.get("call_id") if output["type"] == "function_call" else None
                    owner.items.setdefault(output["id"], call_id)
                    if call_id:
                        owner.names[call_id] = output.get("name")
        return owner

    async def _receive(self, message) -> None:
        try:
            event = json.loads(message)
            kind = event["type"]
        except (ValueError, TypeError, KeyError):
            self._pass(message)  # Pipecat reports it as before
            return
        item_id = event.get("item_id") or (event.get("item") or {}).get("id")
        if item_id in self._made:
            return
        if kind == "error":
            await self._error(message, event.get("error") or {})
            return
        if kind == "input_audio_buffer.committed":
            record = next((c for c in self._commits if c.item_id is None), None)
            if record is not None:
                record.item_id = event.get("item_id")
                if record.dead:
                    await self._delete([record.item_id])
                self._commits = self._commits[-16:]
            self._pass(message)
            return
        owner = self._owner(kind, event)
        if kind == "conversation.item.added" and item_id:
            self._known[item_id] = None
        if kind == "conversation.item.added" and not (owner and owner.dead):
            self._last_item = item_id
        if kind == "response.output_text.delta" and isinstance(owner, _Ask):
            if owner.text_kind in (None, "text"):
                owner.text_kind = "text"
                owner.text += event.get("delta") or ""
        elif kind == "response.output_audio_transcript.delta" and isinstance(owner, _Ask):
            if owner.text_kind in (None, "audio"):
                owner.text_kind = "audio"
                owner.text += event.get("delta") or ""
        elif kind == "conversation.item.input_audio_transcription.completed" and owner is not None and not owner.dead:
            turn = owner.turn
            turn.text = event.get("transcript") or ""
            if turn.words is not None:
                turn.words.set()
            if turn.await_text:
                turn.await_text = False
                if not turn.text.strip():
                    turn.refused = True
                    await self._drop(turn)
                    return
                self.confirm(turn)
        if owner is None:
            if not self.on and self.local is not None:
                self._watch_pressed(kind, event)
            response_event = kind.startswith("response.") or (
                kind == "conversation.item.added" and event["item"].get("type") == "function_call")
            if not self.on or not response_event:
                self._pass(message)
        elif isinstance(owner, _Ask) and kind == "response.done":
            await self._done(message, owner, event["response"])
        elif isinstance(owner, _Ask) and kind == "conversation.item.added" and event["item"].get("name") in STOP_TOOLS:
            self._pass(message)
        elif isinstance(owner, _Ask) and kind == CALL_READY and owner.names.get(event.get("call_id")) in STOP_TOOLS:
            if event["call_id"] in owner.ran:
                return
            owner.ran.add(event["call_id"])
            if owner.dead and not owner.turn.acted:
                owner.turn.stopped_early = True
            self._pass(message)
            owner.turn.refused, owner.turn.final = True, False
            if self.current is not None:
                current = self.current
                current.refused, current.final = True, False
                if owner.turn.listen_in:
                    await self.withdraw(current, question=False)
                elif current is owner.turn:
                    await self.allow_actions(current)
        elif (isinstance(owner, _Ask) and not owner.dead and self.checking is not None
              and owner.turn is not self.checking and not owner.done
              and kind == "response.output_item.added"):
            self._hand_on(message, owner)
            await self._cut_in(self.checking)
        elif owner.dead:
            if isinstance(owner, _Ask) and (owner.unwanted or len(owner.turn.audio) / 48000 > MAYBE_STOP_S):
                await self._cancel_unless_stop([owner])
        elif isinstance(owner, _Ask) and kind == CALL_READY:
            await self._call(message, owner, event.get("call_id"))
        else:
            self._hand_on(message, owner)
            if kind == "conversation.item.input_audio_transcription.completed" and owner.turn.final and owner.turn.calls:
                await self.allow_actions(owner.turn)

    def _hand_on(self, message, owner) -> None:
        if owner.turn.confirmed and not owner.turn.await_text:
            if isinstance(owner, _Ask):
                owner.voiced = True
            self._pass(message, owner)
        else:
            owner.turn.held.append((message, owner))

    async def _call(self, message, ask: _Ask, call_id: str) -> None:
        """A tool call is complete: run it, keep it, or tell the model that it may not run."""
        turn = ask.turn
        if ask.dead or ask.cancelled or call_id in ask.ran or (ask.done and not ask.whole):
            return
        if turn.text is not None and (not turn.text.strip() or is_withdrawal(turn.text)):
            turn.refused, turn.final = True, False
        if (self.on and turn is self.current and turn.final and ask.whole and turn.text
                and not turn.await_text and not self.hearing and not self.speech_pending and not self._held_back()):
            ask.ran.add(call_id)
            self._running[call_id] = time.monotonic()
            turn.acted = True
            self._pass(message, ask)
        elif turn.refused:
            await self._refuse(ask, call_id)
            await self._words_only()
        else:
            turn.calls.append((message, ask))

    async def _refuse(self, ask: _Ask, call_id: str) -> None:
        logger.info("Tool call {} refused: the end of the sentence was not heard", ask.names.get(call_id))
        ask.ran.add(call_id)
        self._service._pending_function_calls.pop(call_id, None)
        self._service.claim_tool_output(call_id)
        await self._service.send_tool_output(call_id, NOT_FINISHED)

    async def _done(self, message, ask: _Ask, response: dict) -> None:
        ask.done = True
        ask.whole = response.get("status") == "completed"
        if not ask.whole and any(owner is ask for _, owner in ask.turn.calls):
            ask.turn.refused, ask.turn.final = True, False
            ask.turn.calls[:] = [(call, owner) for call, owner in ask.turn.calls if owner is not ask]
        if ask.turn.listen_in:
            await self._drop(ask.turn)
            await self._checked(ask.turn, late=not ask.whole)
        elif response.get("status") == "failed" and not ask.dead:
            await self._failed(message, ask)
        elif not ask.dead:
            self._note(ask)
            self._hand_on(message, ask)
            if ask.whole and ask.turn.final and ask.turn.calls:
                await self.allow_actions(ask.turn)
        elif ask.keep is not None:
            await self._replace(ask)
        else:
            await self._delete(self._forget(ask))
        await self._next()

    async def _failed(self, message, ask: _Ask) -> None:
        """The server gave no answer. A held one is asked for again at confirm(), a confirmed one a little later."""
        turn = ask.turn
        ask.done = True
        turn.calls[:] = [(call, owner) for call, owner in turn.calls if owner is not ask]
        self.quiet_until = time.monotonic() + QUIET_AFTER_FAILURE_S
        if ask.ran or turn is not self.current or turn.failures >= len(RETRY_DELAYS_S):
            self._hand_on(message, ask)
            return
        ask.dead = True
        delay = RETRY_DELAYS_S[turn.failures]
        turn.failures += 1
        logger.warning("Realtime answer failed; confirmed={} attempt={}", turn.confirmed, turn.failures)
        await self._delete(self._forget(ask))
        if turn.confirmed:
            async def again():
                if self.current is turn and not self.hearing and not self.has_answer(turn):
                    await self.ask(turn, commit=False)
            self._later(delay, again)

    async def _error(self, message, error: dict) -> None:
        """Pipecat ends the connection on most errors, so the ones we expect must not reach it."""
        event_id, code = error.get("event_id") or "", error.get("code")
        ask = next((a for a in self._asks if a.event_id == event_id), None)
        if ask is None and code == BUSY:
            ask = next((a for a in self._asks if a.response_id is None and not a.done), None)
        if ask is None and code == "rate_limit_exceeded":
            ask = next((a for a in self._asks if not a.done), None)
        if ask is not None and code == BUSY:
            self._asks.remove(ask)
            if not ask.dead:
                self._waiting = self._waiting or ResponseCreateEvent()
            self._later(0.3, self._ask_anyway)
        elif ask is not None and code == "rate_limit_exceeded":
            if ask.response_id is None:
                self._asks.remove(ask)  # there will be no response.created for it
            if ask.dead:
                ask.done = True
            else:
                await self._failed(message, ask)
            await self._next()
        elif event_id.startswith("hbt_commit"):
            record = next((c for c in self._commits if c.event_id == event_id), None)
            logger.warning("The server refused a turn: {}", error.get("message"))
            if record is not None:
                self._commits.remove(record)
                if not record.dead:
                    await self.withdraw(record.turn, question=False)
        elif event_id.startswith("hbt_press"):
            self._stop_trying(self._pressed)
            self._commits = [c for c in self._commits if c.event_id != event_id]
            self._pass(message)
        elif event_id.startswith("hbt_item"):
            ask = next((a for a in self._asks if a.kept_id == event_id), None)
            logger.warning("Could not write down what was heard: {}", error.get("message"))
            if ask is not None and ask.after is not None:
                ask.after = None
                await self._write(ask, None)
        elif event_id.startswith(("hbt_delete", "hbt_cancel", "hbt_clear")):
            logger.debug("Ignored: {}", error.get("message"))  # the item or the response was gone already
        else:
            self._pass(message)
