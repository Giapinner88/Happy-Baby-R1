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

With `ears` (LocalWords) the robot reads the sound itself as well. `Turn.text` stays what the server wrote; `Turn.local_text` is used for the
end of the turn, after TEXT_S without the server's words for talk, and for a stop, which does not wait for anybody while the robot acts.
Nothing else may be read out of it. When the server cannot be reached at all, link.py puts these words in the place of the server's, and
then they count like them.

A stop has one owner, _stops_what(): every path asks it (the server's words, the local ones, a faint sound), movement.stops says what the words
mean, and _lower() carries it out once, before any model answers.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field

from loguru import logger
from pydantic import PrivateAttr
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

from . import deeds, inner_text, lines, manners, movement, sayings, waiting
from .camera_consent import (
    LOOK_TOOLS,
    MOVE_TOOLS,
    TASK_TOOLS,
    clear_order,
    counted,
    destination,
    is_withdrawal,
    lowers_arm,
    may_lower_arm,
    orders,
    other_order,
    sequel,
)
from .hearing import sounds_like_stopping
from .kb002 import numbers_vi
from .local_words import same_words

# Stopping is safe on half a sentence and must never wait.
GESTURE_TOOL = "perform_gesture"
LOOK_TOOL = "inspect_camera"
BODY_TOOLS = TASK_TOOLS | MOVE_TOOLS | {GESTURE_TOOL}
STOP_TOOLS = frozenset({"cancel_task", "cancel_find", "cancel_approach", "cancel_gesture"})
REQUEST_METADATA = "hb_voice_request"
REQUEST_PREFIX = "hbt_ask_"
WARM = "hbw_warm"  # marks a response that only wakes the server up; nobody sees anything of it
CALL_READY = "response.function_call_arguments.done"
BUSY = "conversation_already_has_active_response"
DYING_RESPONSE_S = 1.5  # how long a cancelled response may take to say it is over
MAYBE_STOP_S = 3.0  # a dropped answer to a turn this short may still become a stop call, so it is not cancelled
CHECK_S = 5.0       # no answer about a short sound: the tools that wait for it do not start
PATIENCE_S = 0.3    # unless the next answer has waited this long for it
TEXT_S = 2.0        # no words from the server by then: it answers without KB002
ACTING_S = 20.0     # after a tool ran, what is said is mostly about that
GESTURE_RUNS_S = 10.0  # after a gesture only this long: then "bắt tay lại đi" is a new order, and words first are faster (0.8 s, not 1.9 s)
TOOL_LIMIT_S = 330.0  # a tool that never reported its end (the longest task may take 320 s)
RETRY_DELAYS_S = (1.0, 3.0)  # a confirmed question whose answer failed on the server
QUIET_AFTER_FAILURE_S = 10.0  # no prepared answers for this long after a rate limit
QUEUED_S = 2.5  # the first sound of a sentence comes this long after its text at the latest
NOT_HEARD = inner_text.NOT_HEARD
LOOKS = frozenset({"look", "describe", "count_clarify", "no_scene_vision"})  # KB002 leaves it to the camera
# An answer that a look would have changed. Not "mình chưa thấy cái ghế", the end of a search.
BLIND = re.compile(r"\b(?:không|chưa)\s+(?:(?:thể|có thể|có|nhận được|được|xem được|thấy)\s+)*(?:hình\s+ảnh|hình(?=\s*(?:$|[,.!?…]))|ảnh(?!\s+hưởng)|camera)\b"
                   r"|\b(?:không|chưa)\s+(?:thể|có thể)\s+(?:nhìn|thấy|quan sát)\b|\b(?:không|chưa)\s+nhìn\s+(?:thấy\s+)?được\b", re.I)
LOG_AFTER_S = 4.0  # the times of a turn are written down this long after its answer when no sound came
TOLD_S = 6.0  # "Mình sẽ tìm ghế nhé" came with the call: no second sentence about it this soon
LOWERS = {"cancel_requested": sayings.LOWERING, "idle": sayings.ARM_DOWN}
STOPS = {"cancel_requested": sayings.STOPPING, "idle": sayings.IDLE}
# The model says that it stops; it may only say so when a tool did it ("mình dừng lại đây nhé" without a call, 2026-12-24).
CLAIMS_STOP = re.compile(r"\b(?:mình|em|tớ|robot)\s+(?:(?:sẽ|xin|đang|đã|vừa|liền|ngay)\s+)*(?:dừng|ngừng|ngưng|(?:hạ|thu|cất|bỏ)\s+(?:cánh\s+)?tay)\b", re.I)
ANNOUNCEMENT = 25  # words; a longer text is an answer, not a sentence beside a tool call, and is no longer held back
TEXT_EVENTS = ("response.output_text.", "response.content_part.", "response.output_audio_transcript.")
NOT_WANTED = inner_text.result(
    "declined", "Người dùng vừa bảo dừng hoặc thôi nên không làm. Đáp một câu ngắn theo ý đó, không nói là mình không làm được.")
AGAIN_S = 90.0  # the same words of the model as an answer to the same words of the person within this time do not help
KEPT_WAIT_S = 15.0  # so long an order that was put by waits for the end of what the person says next
ONLY_TALK = inner_text.result("declined", "Người dùng chỉ hỏi chuyện, không bảo làm cử chỉ. Trả lời câu đó thật ngắn.")
NOT_FINISHED = inner_text.result("not_requested", f"Chưa nghe hết câu nên chưa làm gì. {inner_text.SAY_IT}", NOT_HEARD)


@dataclass(eq=False)
class Turn:
    """One utterance of the person, however many pauses it has."""

    audio: bytearray = field(default_factory=bytearray)
    confirmed: bool = False  # the answer may be heard
    final: bool = False      # tools may run
    refused: bool = False    # the end was never heard: tools may not run at all
    acted: bool = False      # a tool has run, so this turn cannot be taken back any more
    object_call: str | None = None
    merged: bool = False     # speech went on after confirm()
    gap: bool = False        # a word may be missing: the robot asks back before it walks
    stopped: bool = False    # a stop tool ran in this turn
    called_off: bool = False  # a later sound took it back
    lowered: bool = False    # "thu tay lại": the arm was told so by this class, not by the model
    stopped_early: bool = False  # a stop tool of a withdrawn answer ran: the new answer covers its result
    holds: bool = False      # an action waits until a possible stop is resolved
    checked_turn: Turn | None = None  # the request this side check can invalidate
    listen_in: bool = False  # asked beside the robot's sentence, only for a stop order; dropped at its end
    faint: bool = False      # the same as faint as the room: only its words are asked for, see overhear()
    text: str | None = None  # what the server wrote down
    local_text: str | None = None  # what was read on the robot, see _read_here()
    reading: object | None = None  # the reading that may still set it
    ended_here: bool = False   # it was ended on local_text
    heard_here: str | None = None  # KB002 was asked with these local words, because the server's did not come
    answered_here: bool = False    # and has answered them
    stopped_here: bool = False     # its words were a stop, and it was carried out
    await_text: bool = False  # hold the reply to a quiet utterance until it has recognizable words
    reheard: bool = False    # asked again because of a faint sound
    loud: float = 0.0        # typical peak of its speech
    trying: bool = False     # KB002 has the question, the server was not asked for an answer yet
    attempt: asyncio.Task | None = None
    over: asyncio.Event | None = None  # see _let_out(): KB002 may speak and remember
    said_ahead: str | None = None  # the local words that KB002 works on while the server's are still on their way, see _begin_ahead()
    ahead: asyncio.Task | None = None
    ready: tuple[str, str] | None = None  # (a sentence of KB002, how the robot says it) whose sound is being made, see _sound_ahead()
    words: asyncio.Event | None = None  # `text` is there
    noted: bool = False      # KB002 keeps something of this turn, see LocalTalk.undo
    went_on: bool = False    # its next answer replaces one that a sound without words cut off
    taken: bool = False      # the robot has said "Ok, có liền nha!" to this order
    late: bool = False       # its words were not there in time, so the server was asked without KB002
    gesture: tuple | None = None  # LocalTalk.quick_gesture(), found by rule, waits until the person has really finished
    covered: bool = False    # KB002 answered after all: the result of a gesture needs no sentence any more
    mended: bool = False     # the model only talked about this order, so it was asked for the tool itself
    began: float = field(default_factory=time.monotonic)
    ended: float | None = None  # when the person stopped speaking, as far as confirm() knows
    thinking: waiting.Thinking | None = None  # a language model has to answer
    times: list = field(default_factory=list)  # (step, when, more about it), see _write_times()
    prepared: int = 0
    failures: int = 0
    held: list = field(default_factory=list)   # (message, owner) in wire order
    calls: list = field(default_factory=list)  # the same, for finished tool calls
    answer_why: str = ""
    answer_text: str = ""
    talk_started: float | None = None
    _spoken: bool = False

    @property
    def spoken(self) -> bool:
        """The robot has started to talk. A sentence about thinking is no answer: whoever goes on speaking after it is still in the same turn."""
        return self._spoken

    @spoken.setter
    def spoken(self, talks: bool) -> None:
        alone = self.thinking is not None and self.thinking.alone
        if talks and alone:
            self.thinking.sounded = True
        self._spoken = talks and not alone

    def note(self, step: str, more: str = "") -> None:
        self.times.append((step, time.monotonic(), more))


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
    voiced_at: float = 0.0
    aside: bool = False       # only fills the time until a task has its result
    thinking: bool = False    # only fills the time until a model has its answer: it goes into no conversation
    after: str | None = None  # the item before this answer
    keep: str | None = None   # cut off: the part that was heard replaces the answer
    kept_id: str | None = None
    from_word: int = 0        # said again from this word on
    went_on: bool = False     # a sound without words cut it off once and the robot went on
    noted: bool = False       # KB002 knows this answer
    direct: bool = False      # it answers what the person said, not the result of a tool
    ordered: bool = False     # asked for one tool only: a text beside it is never an answer
    order: tuple | None = None  # which one, and its arguments as far as the words say them
    waits: list = field(default_factory=list)  # its messages, until it is known whether a tool call follows the text
    claims: bool = False      # held back: it says that the robot stops, and no tool did that
    unsure: bool = False      # it follows a call that did nothing, so it is held back until it is known what it claims
    instead: str = ""         # the sentence of that result


class _Ordered(ResponseProperties):
    tool_choice: dict  # one function by its name; Pipecat's own type knows only the modes


_NO_STOP = re.compile(r"\b(?:đúng|đừng (?:lo|sợ|ngại|buồn|dừng)|đường|trứng|thùng)\b")  # near to "dừng" in sound, and clear in meaning


class _OrderEvent(ResponseCreateEvent):
    response: _Ordered
    _order: tuple = PrivateAttr(default=None)  # (tool, arguments): what the instructions say in words, for offline.py


def order_event(tool: str, text: str, query: str | None = None, arguments: dict | None = None) -> ResponseCreateEvent:
    """The words are clear, so the model may not listen again and take "tìm" for "vẽ": it only fills in the object."""
    event = _worded_order(tool, text, query, arguments)
    event._order = tool, {**(arguments or {}), **({"query": query} if query else {})}
    return event


def _worded_order(tool: str, text: str, query: str | None, arguments: dict | None) -> _OrderEvent:
    if tool in MOVE_TOOLS or tool == GESTURE_TOOL:
        arguments = arguments or (movement.order(text) or (tool, {}))[1]
        return _OrderEvent(response=_Ordered(
            output_modalities=["text"], tool_choice={"type": "function", "name": tool},
            instructions=f'Người dùng vừa nói: "{text}". Gọi công cụ {tool} với đúng các tham số này: '
                         f'{json.dumps(arguments, ensure_ascii=False)}. Không nói gì thêm.'))
    if tool in LOOK_TOOLS:
        return _OrderEvent(response=_Ordered(
            output_modalities=["text"], tool_choice={"type": "function", "name": tool},
            instructions=f'Người dùng vừa hỏi: "{text}". Phải nhìn mới trả lời được: gọi công cụ {tool} ngay, không nói gì trước khi có ảnh.'))
    if query:
        return _OrderEvent(response=_Ordered(
            output_modalities=["text"], tool_choice={"type": "function", "name": tool},
            instructions=f'Người dùng vừa nói: "{text}". Câu đó nói về vật vừa nhắc tới. Gọi công cụ {tool} ngay với '
                         f'query đúng là "{query}". Không hỏi lại.'))
    return _OrderEvent(response=_Ordered(
        output_modalities=["text"], tool_choice={"type": "function", "name": tool},
        instructions=f'Người dùng vừa ra lệnh: "{text}". Gọi công cụ {tool}; query là tên vật trong câu đó bằng tiếng Việt. Chữ nghe '
                     'sai thì sửa cho có nghĩa ("mình cứu hỏa" là "bình cứu hỏa"). Câu không có tên vật thì lấy vật vừa nói trước đó; '
                     'không có vật nào thì query là "nó".'))


def _told(output: object) -> dict:
    """The result of a tool, which Pipecat encodes twice."""
    for _ in range(2):
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except ValueError:
                return {}
    return output if isinstance(output, dict) else {}


class TurnWire:
    def __init__(self, service) -> None:
        self._service = service
        self.on = False  # hands-free with local turns; push-to-talk is passed through untouched
        self.hearing = False  # the person is speaking: nobody may ask for an answer now
        self.missed = False  # somebody did ask while the person was speaking
        self.checking: Turn | None = None  # a short sound that may be a stop order; until that is known no tool starts
        self.overhearing: Turn | None = None  # the same for a faint one, see overhear()
        self.quiet_until = 0.0
        self.local = None  # LocalTalk
        self.ears = None  # LocalWords
        self.recheck = lambda turn: False  # TurnTaker: the server's words are there. True: the turn is open again
        self.taken_back = lambda turn: False  # TurnTaker: a faint voice took its order back. True: it is heard again as a whole
        self.consent = None  # CameraConsent: it knows which thing was not found
        self.sound_ahead = lambda text: None  # the reader makes the first sound of this text and keeps it; None: it is not wanted any more
        self.speaking = lambda: False  # whether the speaker plays
        self.may_confirm = lambda: True  # hands-free: the end of the sentence is certain, and "thôi đừng" would be heard
        self.order_line = None  # async (tool) -> the confirmation of an order, see own_lines.py
        self.hurry = None  # async () -> whether the order that waits for a gesture begins now
        self.deeds = deeds.Deeds()
        self.used_at = time.monotonic()  # the last turn, or the start of the connection
        self.silence_s = lambda: 0.0  # how long the person has been silent
        self.pressing = lambda: False  # whether the button is held, or what was said with it is still on its way
        self._ready: asyncio.Queue = asyncio.Queue()
        self._ids = 0
        self._tasks: set[asyncio.Task] = set()
        self._object_jobs: set[asyncio.Task] = set()
        self._stops: set[asyncio.Task] = set()  # never cancelled, not even by a new connection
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
        self._press_said_at = float("-inf")
        self.deeds.forget_running()
        self._kept: tuple[Turn, list, tuple | None] | None = None  # an order that is clear and waits: another sound came before its silence was over
        self._nothing_done: str | None = None  # the last result came from a call that did nothing; this is its sentence
        self._last_answer = "", "", float("-inf")  # (what the model said, to which words, when)
        self._running: dict[str, float] = {}  # tools without a result yet, and when they started
        self._ran_at = float("-inf")
        self._last_tool: str | None = None
        self._refused_calls: set[str] = set()  # they get a result, too, but nothing ran
        self._warm: set[str] = set()  # responses of warm()
        self.used_at = time.monotonic()
        self.hearing = self.missed = self.speech_pending = False
        self.checking = self.overhearing = None
        self._commits: list[_Commit] = []
        self._asks: list[_Ask] = []
        self._made: set[str] = set()  # items this class wrote; Pipecat must not see them
        self._last_item: str | None = None
        self._waiting: ResponseCreateEvent | None = None
        self._own: ResponseCreateEvent | None = None  # asked by the turn taker, not by Pipecat after a tool result
        self._repeat: Turn | None = None  # its call was refused: ask to say it again once the answer is complete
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

    async def ask(self, turn: Turn, *, commit: bool = True, paused: bool = True) -> None:
        """Commit what was sent and request the answer. It stays held until confirm(). Not `paused`: the person is still speaking."""
        self.current = turn
        self.missed = False
        if commit:
            record = _Commit(turn, self._id("commit"))
            self._commits.append(record)
            if paused and self.ears is not None:
                self._read_here(turn)
            await self._send(InputAudioBufferCommitEvent(event_id=record.event_id))
            if self.local is not None and not turn.listen_in and (not self.acting or self.words_first()):
                self._try_local(turn)
                return
        elif self.local is not None and turn.text and turn.thinking is not None and turn.thinking.alone:
            if turn.noted:  # a sound that was nobody cut off the sentence about thinking: the question is still KB002's
                turn.noted = False
                self.local.undo()
            self._try_local(turn)
            return
        # Asked again after a sound that was nobody: an order that was confirmed stays an order.
        tool = self.local.order(turn.text) if turn.taken and turn.text and self.local is not None else None
        self._own = order_event(tool, turn.text) if tool else ResponseCreateEvent()
        await self._send(self._own)

    # ------------------------------------------------------------------ the words that the robot reads itself
    def _read_here(self, turn: Turn) -> None:
        turn.reading = reading = object()

        def done(text: str, ms: float) -> None:
            if turn.reading is reading:
                turn.local_text = text
                if text and not turn.listen_in and hasattr(self.local, "note_utterance"):
                    self.local.note_utterance(text)
                turn.note("local", f"{ms:.0f} ms" + (f", {self.ears.compare(turn.text, text)}" if turn.text is not None else ""))
                if self.acting or turn.listen_in:
                    self._stop_from_here(turn)
                if not turn.listen_in:
                    self._begin_ahead(turn)
        self.ears.read(bytes(turn.audio), lambda: turn.reading is reading, done)

        async def late() -> None:
            if turn.reading is reading and not turn.trying:  # otherwise _local_answer() does it
                self._stop_from_here(turn)
        self._later(TEXT_S, late)

    def _stops_what(self, said: str) -> tuple | None:
        """The rest of the arguments of _lower() when these words tell the body to stop, or None. Only here it is decided."""
        if not self._service.can_stop():
            return None
        if lowers_arm(said) or self.acting and may_lower_arm(said):
            return ()
        waves = self.acting and self._last_tool == GESTURE_TOOL  # a gesture goes on after its result
        up = self.acting and self._last_tool in TASK_TOOLS and self._nothing_done is None
        if waves and movement.stops(said) or self.consent is not None and self.consent.stops_body(said, goes_on=up):
            return STOPS, sayings.NOT_STOPPED
        if self._running and self._last_tool in TASK_TOOLS | MOVE_TOOLS and not _NO_STOP.search(said.lower()) and sounds_like_stopping(said):
            return STOPS, sayings.NOT_STOPPED
        return None

    def _stop_from_here(self, turn: Turn) -> bool:
        """No words from the server yet: a stop that was read here is enough to stop or to lower the arm. True: there is nothing else in it."""
        said = turn.local_text
        active_turn = turn is self.current or (turn.listen_in and turn is self.checking)
        if turn.text is not None or not said or turn.stopped_here or not self.on or not active_turn or (how := self._stops_what(said)) is None:
            return False
        turn.stopped_here = True
        task = asyncio.create_task(self._lower(turn, *how), name="hb-stop-from-here")
        self._stops.add(task)
        task.add_done_callback(self._stops.discard)
        return not (orders(said, "find_and_point") or orders(said, "approach_object"))

    async def _answer_from_here(self, turn: Turn) -> tuple[str | None, str]:
        """No words from the server: KB002 may answer talk that was read here. Single words and numbers are often read wrong, and what the
        robot has just asked, an order or a look needs the server's words, so all that goes to the server as before."""
        said, talk = turn.local_text or "", getattr(self.local, "is_talk", None)
        if (not self.on or talk is None or len(said.split()) < 2 or self.acting or self.words_first() or numbers_vi.find(said) or not talk(said)):
            return None, "no words"
        turn.heard_here = said
        try:
            text, why = await self._ask_local(turn, said)
        except Exception as error:
            logger.error("KB002 failed: {!r}", error)
            text, why = None, "failed"
        if not turn.trying or turn.attempt is not asyncio.current_task():
            return None, "withdrawn"  # the person spoke on: what KB002 remembers now is the next turn's
        if text:
            return text, f"{why}, the server's words did not come"
        self._forget_here(turn)
        return None, "no words"

    def _forget_here(self, turn: Turn) -> None:
        turn.heard_here, turn.answered_here = None, False
        if turn.noted:
            turn.noted = False
            self.local.undo()

    async def _words_after(self, turn: Turn) -> bool:
        """The server's words come after the local ones were used. As long as nobody has heard anything they count, and KB002 is asked again.
        True: the answer to the local ones is out, so these get no second answer and give no order any more."""
        if turn.heard_here is None:
            return False
        if turn.answered_here and any(ask.turn is turn and ask.voiced and not ask.dead for ask in self._asks):
            return True
        turn.late = False
        if same_words(turn.text, turn.heard_here):
            turn.heard_here = None
            return turn.answered_here
        if turn is not self.current:
            return True  # the person has said something else since
        logger.info("The server's words differ from the local ones: KB002 is asked again")
        if turn.answered_here:
            await self.withdraw(turn, question=False)
        self._forget_here(turn)
        self._try_local(turn)
        return False

    def reopen(self, turn: Turn) -> bool:
        """Takes confirm() back. False: too late, something may have been heard or done."""
        if (turn.taken or turn.spoken or turn.acted or turn.final or turn.refused or turn.thinking is not None and turn.thinking.count
                or any(ask.turn is turn and ask.voiced for ask in self._asks)):
            return False
        turn.confirmed = False
        turn.times = [step for step in turn.times if step[0] != "confirmed"]
        if turn.over is not None:
            turn.over.clear()
        if turn.thinking is not None:
            turn.thinking.began = None
        return True

    # ------------------------------------------------------------------ KB002 first
    @property
    def acting(self) -> bool:
        now = time.monotonic()
        recent = GESTURE_RUNS_S if self._last_tool == GESTURE_TOOL else ACTING_S
        return now - self._ran_at < recent or any(now - began < TOOL_LIMIT_S for began in self._running.values())

    def words_first(self) -> bool:
        """Nothing runs that a stop order could be for, and the robot has just asked where a thing is or whether it may walk, or it has
        just moved: the words decide."""
        return self.consent is not None and not self._running and (
            self.consent.asked_where or self.consent.expects_move or self.consent.way_blocked
            or self.consent.open_question is not None
            or self.consent.topic is not None and self._last_tool != GESTURE_TOOL)  # a gesture goes on after its result

    def _try_local(self, turn: Turn) -> None:
        self._stop_trying(turn)
        turn.trying, turn.over = True, asyncio.Event()
        self._let_out(turn)
        turn.attempt = attempt = asyncio.create_task(self._local_answer(turn), name="hb-local-talk")
        self._tasks.add(attempt)
        attempt.add_done_callback(self._tasks.discard)

    def _stop_trying(self, turn: Turn | None) -> None:
        if turn is None:
            return
        if turn.trying:
            turn.trying = False
            if turn.attempt is not None:
                turn.attempt.cancel()
        self._drop_ahead(turn)
        if turn.ready is not None:
            turn.ready = None
            self.sound_ahead(None)

    # What each step of a turn waits for. Everything else goes on side by side:
    #     local words      a short pause
    #     server's words   the same pause
    #     rules, a look    any words, so the local ones; no order, no tool
    #     sound (Nano)     the text of the answer
    #     a paid model     the server's words
    #     being heard      the end of the turn, the server's words if the answer was made from others, the verdict of the judge if it was asked
    #     a tool           the server's words and the longer silence of an action, see allow_actions()
    def _let_out(self, turn: Turn) -> None:
        """The one place where an answer gets its way out: the person has finished, and the words that it answers are certain."""
        if turn.over is not None and turn.confirmed and turn.said_ahead is None:
            turn.over.set()

    def _begin_ahead(self, turn: Turn) -> None:
        """The robot has read the words itself, and the server's come 0.3 to 0.9 s later. KB002 begins with what needs no paid model: a sum, a fixed
        answer, a look. It waits before anything can be heard or remembered, and all of it is undone when the server writes other words."""
        begin, said = getattr(self.local, "prepare", None), turn.local_text or ""
        if (begin is None or not self.on or not turn.trying or turn.text is not None or turn.ahead is not None or turn.stopped_here
                or turn is not self.current or not said.strip() or self.acting or self.words_first()
                or movement.cannot(said) or self._place_in(said)):
            return
        turn.said_ahead = said
        turn.ahead = task = asyncio.create_task(self._put_to_local(turn, said, begin), name="hb-ahead")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _drop_ahead(self, turn: Turn) -> None:
        """Nobody will hear what was begun with the local words, and KB002 has never been asked."""
        task, turn.ahead, turn.said_ahead = turn.ahead, None, None
        if task is None:
            return
        task.cancel()
        turn.over = asyncio.Event()  # the old one stays shut for whoever still waits at it
        self._let_out(turn)
        if turn.noted:
            turn.noted = False
            self.local.undo()
        if turn.ready is not None:
            turn.ready = None
            self.sound_ahead(None)

    def _sound_ahead(self, turn: Turn, text: str) -> str:
        """KB002 has a sentence that it may not say yet: its sound is made meanwhile. Returns the sentence as the active set of lines says it."""
        if turn.ready is None or text not in turn.ready:
            turn.ready = text, lines.out(text)
            turn.note("sentence")
            self.sound_ahead(turn.ready[1])
        return turn.ready[1]

    async def _local_answer(self, turn: Turn) -> None:
        began, text, why, place, gesture = time.monotonic(), None, "no words", None, None
        acting = self.acting
        try:
            if turn.text is None:
                turn.words = asyncio.Event()
                self.local.ready()
                await asyncio.wait_for(turn.words.wait(), TEXT_S)
            if turn.text and turn.text.strip():
                place = self.consent.expected(turn.text) if self.words_first() else None
                place = place or self._place_in(turn.text)
            if place:
                why = "place"
            elif movement.cannot(turn.text or ""):
                text, why = sayings.pick(sayings.LAP), "it has no such movement"
                self.local.note(turn.text, text)
            elif acting and self._hurried(turn) and await self.hurry():
                text, why = sayings.pick(sayings.HURRY), "what waited begins now"
            elif acting and turn.text and self._only_talk(turn.text):
                text, why = await self._ask_local(turn)
            elif acting:
                why = "a task has just ended"
                gesture = self.local.gesture(turn.text) if turn.text else None
            elif turn.text and turn.text.strip():
                text, why = await self._ask_local(turn)
                gesture = self.local.call
        except asyncio.TimeoutError:
            turn.late = True
            if self._stop_from_here(turn):
                self._drop_ahead(turn)
                return  # _lower() says what came of it
            text, why = await self._answer_from_here(turn)
        except Exception as error:
            logger.error("KB002 failed: {!r}", error)
            why = "failed"
        if not turn.trying or turn.attempt is not asyncio.current_task():
            return
        self._drop_ahead(turn)  # something else than KB002 has decided
        turn.trying = False
        if text:
            turn.late, turn.answered_here = False, turn.heard_here is not None
            self._answer_ready(turn)
            await self._drop_unheard_thought(turn)
        logger.info("KB002 {} after {:.0f}ms: {}", "answers" if text else "hands over", (time.monotonic() - began) * 1000, why)
        if text:
            beside = self._quick(turn) if turn.text else None
            await self._local_say(turn, text, why=why)
            if beside and not beside[1]:    # "Chào bạn, hôm nay có gì chơi?": the answer, and a wave with it
                turn.gesture = beside
                await self._gesture_now(turn)
        elif turn is self._pressed or turn is self.current:
            words = self._counted(turn.text or "")
            tool, arguments = place or (clear_order(words) if why == "action" or acting and turn.text else None, {})
            if acting and not place and tool == "approach_object" and not destination(words):
                tool = None
            if tool is None and gesture:
                tool, arguments = gesture  # KB002 knows which one: the model is not left to guess it again
            if tool is None and (why in LOOKS or acting and self._needs_look(turn)):
                tool = LOOK_TOOL
            query = arguments.get("query")
            if tool or why in STOP_TOOLS or why == GESTURE_TOOL:
                self._answers(turn)  # a task has sentences of its own
            else:
                self._think(turn)
            if self.route_object_order(turn):
                return
            if tool and self._service.has_function(tool):
                logger.info("The words order {}: {!r} {}", tool, turn.text, arguments or "")
                self._own = order_event(tool, words, query, arguments)
            else:
                self._own = ResponseCreateEvent()
            await self._send(self._own)

    def route_object_order(self, turn: Turn) -> bool:
        """Reserve the confirmed turn before a late model response can submit a second task."""
        if turn.object_call is not None:
            return True
        resolve = getattr(self.consent, "object_order", None)
        if (resolve is None or not hasattr(self._service, "run_object_tool") or not self.on or turn is not self.current
                or not turn.final or turn.refused or turn.acted or turn.await_text or turn.gap or turn.listen_in
                or turn.gesture or self.hearing or self.speech_pending or self._held_back()):
            return False
        order = resolve(turn.text or "")
        if order is None or not self._service.has_function(order[0]):
            return False
        tool, arguments = order
        call_id = f"hb-object-{time.monotonic_ns()}"
        turn.object_call = call_id
        self._answers(turn)
        self._answer_ready(turn, tool)
        task = asyncio.create_task(self._run_object_order(turn, call_id, tool, arguments), name="hb-object-order")
        self._tasks.add(task)
        self._object_jobs.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._object_jobs.discard)
        return True

    async def _run_object_order(self, turn: Turn, call_id: str, tool: str, arguments: dict) -> None:
        result = {}
        owner = _Ask(turn, self._id("ask"), done=True, whole=True)
        owner.names[call_id] = tool
        owner.ran.add(call_id)
        self._running[call_id] = time.monotonic()
        self._last_tool = tool
        self.deeds.began(call_id, tool)
        try:
            await self.withdraw(turn, question=False)
            await self._drop_kept()
            if turn is not self.current or not turn.final or turn.refused or turn.stopped or self.hearing:
                return
            turn.acted = True
            self._asks = [*self._asks[-15:], owner]
            logger.info("Local object order {} {}: {}", call_id, tool, arguments)
            result = await self._service.run_object_tool(tool, call_id, arguments)
        except Exception:
            logger.exception("Local object order failed")
            result = {"status": "unavailable", "answer": sayings.NOT_STOPPED}
        finally:
            self._running.pop(call_id, None)
            self.deeds.ended(call_id, result.get("status"))
            if turn.acted:
                self._ran_at = time.monotonic()
        if (text := result.get("answer")) and turn is self.current and not turn.stopped and not turn.refused and not self.hearing:
            await self._local_say(turn, text, own=True)
            self._asks[-1].names[call_id] = tool
            self._asks[-1].ran.add(call_id)

    # ------------------------------------------------------------------ a gesture without a model
    def _quick(self, turn: Turn) -> tuple | None:
        """The gesture that a rule finds in these words. A greeting only while nothing runs and no question of the robot is open."""
        find = getattr(self.local, "quick_gesture", None)
        if find is None or not self._service.has_function(GESTURE_TOOL):
            return None
        return find(turn.text, social=not self._running and not self.words_first())

    async def _take_gesture(self, turn: Turn) -> bool:
        """The words have just arrived and a rule knows the gesture: no model is asked, or its answer is taken back."""
        if turn.listen_in or turn.refused or turn.acted or turn.gesture or self.has_run(turn) or not (self.on or turn.trying):
            return False
        if turn is not self.current and turn is not self._pressed or not (turn.text and turn.text.strip()) or is_withdrawal(turn.text):
            return False
        if any(ask.turn is turn and ask.voiced and not ask.dead and ask.text.strip() for ask in self._asks):
            return False  # an answer is being said already
        found = self._quick(turn)
        if not found or not found[1]:
            return False
        await self.withdraw(turn, question=False)
        turn.gesture, turn.trying = found, True  # nobody asks the server for an answer
        logger.info("The words {!r} are the gesture {} by rule", turn.text, found[0])
        await self._gesture_now(turn)
        return True

    async def _gesture_now(self, turn: Turn) -> None:
        """Run it if the person has really finished; otherwise allow_actions() comes back to it."""
        # Beside an answer that the person hears already, the end that let the answer out is enough.
        if turn.gesture is None or turn.refused or not (turn.final or turn.confirmed and not turn.gesture[1]):
            return
        if self.on and (turn is not self.current or self.hearing or self.speech_pending or self._held_back()):
            return
        gesture, turn.gesture = turn.gesture, None
        if gesture[2] is None:
            await self._drop_kept()  # asked for, and the newest order counts
        self._start_gesture(turn, gesture)

    def _start_gesture(self, turn: Turn, gesture: tuple) -> None:
        gesture_id, lines, instead = gesture
        call_id = f"hb-gesture-{time.monotonic_ns()}"
        turn.acted, self._last_tool = True, GESTURE_TOOL
        self._running[call_id] = time.monotonic()
        self.deeds.began(call_id, GESTURE_TOOL)
        task = asyncio.create_task(self._run_gesture(turn, call_id, gesture_id, lines, instead), name="hb-gesture")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_gesture(self, turn: Turn, call_id: str, gesture_id: str, lines: tuple[str, ...], instead: tuple[str, ...] | None) -> None:
        try:
            result = await self._service.run_gesture_tool(call_id, gesture_id)
        except Exception as error:
            logger.error("The gesture {} did not start: {!r}", gesture_id, error)
            result = {}
        finally:
            self._running.pop(call_id, None)
            self._ran_at = time.monotonic()
        started = result.get("ok") is True and result.get("status") == "accepted"
        self.deeds.ended(call_id, "accepted" if started else "refused")
        if started:
            self.local.did(gesture_id)
        if not lines:
            return
        turn.trying = False
        if self.hearing or turn is not self.current and turn is not self._pressed or turn.stopped or turn.lowered:
            return
        said = lines if started else instead
        await self._local_say(turn, sayings.pick(said) if said else result.get("answer") or sayings.NO_GESTURE, own=True, why="" if said else "no_gesture")
        self._asks[-1].ran.add(call_id)  # a promised gesture says its sentence later, see remark()

    @staticmethod
    def _counted(text: str) -> str:
        """The part that is to be done now: the last of two orders where the second one replaces the first, the first where both are meant."""
        both = sequel(text)
        return both[0] if both else counted(text)

    def _place_in(self, text: str) -> tuple[str, dict] | None:
        """(tool, arguments) for words that only make sense with what goes on: "quay lại mà nhìn" while it looks for a thing, or "đi từ thùng
        rap đi", where the thing says that it is a walk."""
        if self.consent is None:
            return None
        if self.consent.searching and (place := self.consent.follow_up(text)):
            return place[0], {"query": place[1]}
        thing = self.consent.perhaps_to(text)
        return ("approach_object", {"query": thing}) if thing else None

    def _hurried(self, turn: Turn) -> bool:
        return self.hurry is not None and bool(self._running) and bool(turn.text) and movement.hurries(turn.text)

    def _only_talk(self, text: str) -> bool:
        only = getattr(self.local, "only_talk", None)
        return bool(only is not None and only(text))

    async def _words_decide(self, turn: Turn) -> bool:
        """The server was asked at once, because something runs or has just ended. Some words need no model: then its answer is not waited for."""
        text = turn.text or ""
        if (not self.on or self.local is None or turn is not self.current or turn.trying or turn.listen_in or turn.refused or not text.strip()
                or self.has_run(turn) or any(ask.turn is turn and ask.voiced and ask.text.strip() for ask in self._asks)
                or not (self._place_in(text) or movement.cannot(text) or self._hurried(turn) or self._only_talk(text))):
            return False
        logger.info("The words decide: {!r}", text)
        mine = [(message, owner) for message, owner in turn.held if isinstance(owner, _Commit)]
        await self.withdraw(turn, question=False)
        turn.held.extend(mine)
        self._try_local(turn)
        return True

    def _needs_look(self, turn: Turn) -> bool:
        """The answer is in the picture. The model has counted the chairs without one, so it is not left to it."""
        needs = getattr(self.local, "needs_look", None)
        return bool(needs is not None and turn.text and needs(turn.text) and self._service.has_function(LOOK_TOOL))

    def _says_blind(self, ask: _Ask) -> bool:
        """"Mình không thể đếm vì không có hình ảnh": it has a camera. The consent rules decide whether it looks or asks first."""
        return bool(self.consent is not None and BLIND.search(ask.text) and self._service.has_function(LOOK_TOOL))

    async def _look_first(self, ask: _Ask) -> None:
        """It answered without a picture: nobody has heard that, and nobody will."""
        turn = ask.turn
        logger.info("Not said, there was no look before it: {!r}", ask.text)
        ask.dead = True
        await self._delete(self._forget(ask))
        self._own = order_event(LOOK_TOOL, turn.text or "")
        await self._send(self._own)

    def _untrue(self, ask: _Ask) -> str | None:
        """Why this text may not be said: it claims a deed that no tool did, denies what the body can do, or repeats what did not help."""
        words, now = ask.turn.text or "", time.monotonic()
        order = self._order_in(words)
        ordered = order[0] if order else None
        if wrong := self.deeds.false(ask.text, since=ask.turn.began, ordered=ordered):
            return "still" if wrong & self.deeds.running() else "claim"
        if not ask.direct:
            return None
        if ordered in deeds.OF_TOOL and deeds.promised(ask.text) & deeds.OF_TOOL[ordered] - self.deeds.running():
            return "claim"  # "mình đi tới đó nhé", and no tool was called
        if deeds.denies(ask.text):
            return "denies"
        said, to, at = self._last_answer
        if now - at <= AGAIN_S and deeds.same_words(said, ask.text):
            if not words.strip():
                return "to nobody"
            mine, before = set(words.lower().split()), set(to.lower().split())
            return "again" if 2 * len(mine & before) >= max(len(mine), len(before)) else None
        return None

    def _order_in(self, text: str) -> tuple[str, dict] | None:
        if not text.strip() or movement.cannot(text):
            return None
        words = self._counted(text)
        gesture = getattr(self.local, "gesture", None)
        return (tool, {}) if (tool := clear_order(words)) else gesture(words) if gesture is not None else None

    async def _set_right(self, ask: _Ask, why: str) -> None:
        """Nobody has heard this answer, and nobody will. An order in clear words is carried out instead, once; else the robot says what is so."""
        turn, order = ask.turn, self._order_in(ask.turn.text or "")
        logger.info("Not said ({}): {!r}", why, ask.text)
        ask.dead = True
        await self._delete(self._forget(ask))
        if why == "to nobody":
            return
        if why in ("claim", "denies") and order and not ask.unsure and not turn.mended and self._service.has_function(order[0]):
            turn.mended = True
            self._own = order_event(order[0], self._counted(turn.text), None, order[1])
            await self._send(self._own)
            return
        instead = {"still": sayings.STILL, "denies": sayings.CAN, "again": sayings.REPEATED}.get(why)
        if movement.cannot(turn.text or ""):
            instead = sayings.LAP
        line = sayings.pick(instead) if instead else ask.instead or sayings.pick(sayings.NOT_DONE)
        await self._local_say(turn, line, own=True)

    async def _ask_local(self, turn: Turn, said: str | None = None) -> tuple[str | None, str]:
        """KB002 has these words for certain now. What it has begun with the same words goes on, and anything else begins anew."""
        said = said or turn.text
        if turn.ahead is not None:
            if same_words(said, turn.said_ahead) and not turn.ahead.done():
                task, turn.ahead, turn.said_ahead = turn.ahead, None, None
                self._let_out(turn)
                text, why = await task
                if why != "a model":
                    return text, why
                self.local.undo()
            else:
                self._drop_ahead(turn)
        return await self._put_to_local(turn, said, self.local.answer)

    async def _put_to_local(self, turn: Turn, said: str, answer) -> tuple[str | None, str]:
        turn.noted = True
        if self.consent is not None:
            self.local.named = self.consent.named
        if getattr(self.local, "look", None) is not None:
            self.local.look.may_look = lambda: self._may_look(turn, said)
            self.local.look.may_tell = lambda: self._may_tell(turn, said)
        if getattr(self.local, "faces", None) is not None:
            self.local.faces.may_look = lambda: self._may_look(turn, said)
        self.local.watch = lambda step, ms=None, models=(): self._model_step(turn, step, ms, models)
        self.local.sound_ahead = lambda text: self._sound_ahead(turn, text)
        return await answer(said, turn.over)

    async def _may_look(self, turn: Turn, said: str) -> bool:
        """The robot may take a picture for itself as soon as these words ask for it, and not while its own arm may be in it. It need not wait for the
        end of the turn or for the longer silence before a tool: this picture goes nowhere, and nothing of it is told before _may_tell()."""
        while self._held_back():
            if turn.refused or turn is not self.current and turn is not self._pressed:
                return False
            await asyncio.sleep(0.02)
        arm = self._last_tool not in (None, LOOK_TOOL) and time.monotonic() - self._ran_at < GESTURE_RUNS_S
        if self._running or arm or turn.refused or turn is not self.current and turn is not self._pressed:
            return False
        return self.consent is None or self.consent.lets_robot_prepare(said)

    async def _may_tell(self, turn: Turn, said: str) -> tuple[bool, float]:
        """(whether the robot may use what it saw, when the person had finished). The words are certain now, and they pass every rule of the consent."""
        over = turn.over
        while over is not None and not over.is_set() or self._held_back():
            if turn.refused or turn is not self.current and turn is not self._pressed:
                return False, 0.0
            await asyncio.sleep(0.02)
        ended = time.monotonic()
        return not turn.refused and (self.consent is None or await self.consent.lets_robot_look(turn.text or said)), ended

    def _words_known(self, turn: Turn) -> None:
        """Called when the words of a turn arrive and when the turn ends: with both, the robot can already say something."""
        if self.local is None or not turn.confirmed or turn.listen_in or not (turn.text and turn.text.strip()):
            return
        words = self._counted(turn.text)
        tool = self.local.order(words) if self.order_line is not None and not turn.taken else None
        if self.acting and tool == "approach_object" and not (self._place_in(turn.text) or destination(words)):
            tool = None
        if tool and self._service.has_function(tool):
            work = self._confirm_order(turn, tool)
        elif turn.late and self.on:
            turn.late = False
            work = self._answer_late(turn)
        else:
            if not turn.trying and any(ask.turn is turn and ask.direct and not ask.done and not ask.ordered for ask in self._asks):
                gesture = getattr(self.local, "gesture", None)
                if gesture and gesture(words) and self._service.has_function(GESTURE_TOOL):
                    return
                self._think(turn)  # the server was asked at once, because something has just ended
            return
        task = asyncio.create_task(work, name="hb-words-known")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _confirm_order(self, turn: Turn, tool: str) -> None:
        """Say that the order is taken now. The call of the tool comes 0.1 to 1.1 s later, then the overlay would say it."""
        try:
            text = await self.order_line(tool)
        except Exception as error:
            logger.error("No confirmation of the order: {!r}", error)
            return
        if text and await self.aside(text, order=turn):
            logger.info("The order is confirmed before the call: {!r}", text)

    # ------------------------------------------------------------------ while a model thinks
    def _model_step(self, turn: Turn, step: str, ms: float | None, models) -> None:
        """KB002 asks its model (ms is None), or has its answer."""
        if ms is None:
            self._think(turn, step)
        else:
            turn.times.append((step, time.monotonic(), f"{ms:.0f} ms, {' then '.join(models) or 'no model'}"))

    def _think(self, turn: Turn, step: str = "") -> None:
        """It is certain that a language model has to answer these words, on the robot or elsewhere. The request is on its way already."""
        find, said = getattr(self.local, "thinks", None), turn.text or turn.heard_here  # what KB002 was asked with
        kind = find(said, step) if find is not None and said and not turn.listen_in else None
        if kind is None:
            return
        if turn.thinking is None:
            turn.thinking = waiting.Thinking(kind)
        elif kind == "maths":
            turn.thinking.kind = kind
        if turn.confirmed:
            self._say_that_it_thinks(turn)

    def _say_that_it_thinks(self, turn: Turn) -> None:
        thinking = turn.thinking
        if thinking.began is None:
            thinking.began = time.monotonic()
        if thinking.task is not None and not thinking.task.done():
            return

        async def run():
            while turn.thinking is thinking and (left := thinking.left_s(time.monotonic())) is not None and self._still_thinks(turn):
                if left > 0:
                    await asyncio.sleep(left)
                elif await thinking.say(lambda line: self.aside(line, thinking=turn)):
                    turn.note("said")
                    logger.info("The robot says that it thinks ({}, {})", thinking.kind, thinking.count)
                else:
                    await asyncio.sleep(waiting.RETRY_S)
        thinking.task = task = asyncio.create_task(run(), name="hb-thinking")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _still_thinks(self, turn: Turn) -> bool:
        if turn is not (self.current if self.on else self._pressed) or turn.stopped or turn.lowered or turn.called_off or turn.acted:
            return False
        return (turn.trying or not self.on or self._waiting is not None
                or any(ask.turn is turn and not ask.dead and not ask.aside and not ask.done for ask in self._asks))

    def _answers(self, turn: Turn) -> None:
        """Something else than a sentence about thinking is handed on."""
        if turn.thinking is not None:
            turn.thinking.answered = True

    async def _drop_unheard_thought(self, turn: Turn) -> None:
        """The answer is there. A sentence about thinking that has no sound yet would only be in its way; one that plays is said to its end."""
        thinking = turn.thinking
        if thinking is None:
            return
        last = next((ask for ask in reversed(self._asks) if ask.voiced), None)
        unheard = thinking.alone and not thinking.sounded and last is not None and last.thinking and not last.dead
        thinking.answered = True
        if unheard and not self.speaking() and time.monotonic() - last.voiced_at < QUEUED_S:
            await self._service.aside_unheard()

    # ------------------------------------------------------------------ where the time goes
    def sounds(self) -> None:
        """The first sound of the robot after a turn."""
        turn = self.current if self.on else self._pressed
        if turn is not None and turn.confirmed and all(step != "sound" for step, *_ in turn.times):
            turn.note("sound")
            self._write_times(turn, late=False)

    def _answer_ready(self, turn: Turn, more: str = "") -> None:
        async def write():
            self._write_times(turn)
        turn.note("answer", more)
        self._write_times(turn, late=False)
        self._later(LOG_AFTER_S, write)

    def _write_times(self, turn: Turn, *, late: bool = True) -> None:
        """One line for each turn, in ms after the end of the speech, once the answer has its sound. No words of anybody."""
        steps = [step for step, *_ in turn.times]
        if turn.ended is None or "written" in steps or not late and not {"answer", "sound"} <= set(steps):
            return
        logger.info("Turn times, ms after the speech: {}", "; ".join(
            f"{step} {(at - turn.ended) * 1000:.0f}" + (f" ({more})" if more else "") for step, at, more in turn.times))
        turn.note("written")

    def idle(self) -> bool:
        """Nobody speaks, nothing is being answered and nothing runs."""
        return not (self.hearing or self.speech_pending or self.checking or self.overhearing or self._waiting or self._press_open or self.pressing()
                    or self.speaking() or any(not ask.done for ask in self._asks)
                    or any(time.monotonic() - began < TOOL_LIMIT_S for began in self._running.values()))

    def answer_due(self) -> bool:
        """An answer is on its way and no tool runs: the robot stays turned to the person, see gaze.py."""
        turn = self.current if self.on else self._pressed
        return (turn is not None and not turn.spoken and not turn.stopped and self.has_answer(turn)
                and not any(time.monotonic() - began < TOOL_LIMIT_S for began in self._running.values()))

    def manner(self) -> str:
        """For the small motions, see manners.py. Nothing while a tool runs: it may look through the camera, point, walk or gesture."""
        if any(time.monotonic() - began < TOOL_LIMIT_S for began in self._running.values()):
            return ""
        if self.hearing:
            return "listen"
        turn = self.current if self.on else self._pressed
        if turn is not None and (
            turn.stopped or turn.lowered or turn.called_off
            or (getattr(turn, "taken", False) and not (getattr(turn, "acted", False) and getattr(self, "_last_tool", None) in LOOK_TOOLS))
        ):
            return ""  # it stands still, lowers its arm, or confirmed a body/pending tool (after inspect_camera finishes, gestures may play while answering)
        thinking = turn.thinking if turn is not None else None
        if thinking is not None and thinking.began is not None and not thinking.answered and self._still_thinks(turn):
            return "think"  # also while it says that it thinks
        if not self.speaking():
            return ""
        why = getattr(turn, "answer_why", "") if turn is not None else ""
        reply_text = getattr(turn, "answer_text", "") if turn is not None else ""
        if not reply_text and turn is not None:
            for ask in reversed(getattr(self, "_asks", ())):
                if ask.turn is turn and ask.voiced and not ask.dead and not ask.thinking and ask.text.strip():
                    reply_text = ask.text
                    break
        question = (getattr(turn, "text", None) or getattr(turn, "local_text", None) or "") if turn is not None else ""
        if not why and not reply_text and not question:
            return "talk"
        now = time.monotonic()
        started = getattr(turn, "talk_started", None) if turn is not None else None
        if started is None:
            started = now
            if turn is not None:
                try:
                    turn.talk_started = started
                except AttributeError:
                    pass
        return manners.classify_talk(why=why, text=reply_text, question=question, elapsed_s=max(0.0, now - started))

    def order_confirmed(self, call_id: str) -> bool:
        turn = next((ask.turn for ask in self._asks if call_id in ask.ran), self._pressed)
        return turn is not None and turn.taken

    async def _answer_late(self, turn: Turn) -> None:
        """"Alo bạn nghe rõ không" (2026-12-23 23:36:44): the words came after 4.3 s, the server had only waved, and its sentence came
        after 9.4 s. KB002 may still answer as long as nothing was said and nothing but a gesture was done."""
        def open_() -> bool:
            asks = [ask for ask in self._asks if ask.turn is turn]
            thinks = turn.thinking is not None and turn.thinking.alone
            return (self.on and turn is self.current and turn.confirmed and not self.hearing and (thinks or not self.speaking()) and not turn.refused
                    and not turn.trying and self.checking is None
                    and not any(ask.voiced and ask.text.strip() and not ask.dead and not ask.thinking for ask in asks)
                    and all(ask.names.get(call_id) == GESTURE_TOOL for ask in asks for call_id in ask.ran))
        if not open_():
            return
        text, why = await self._ask_local(turn)
        if not text:
            return
        if not open_():
            turn.noted = False
            self.local.undo()
            return
        logger.info("KB002 answers although the words came late: {}", why)
        self._answer_ready(turn)
        await self._drop_unheard_thought(turn)
        waved = any(ask.ran for ask in self._asks if ask.turn is turn)
        await self.withdraw(turn, question=False)
        turn.covered = waved
        await self._local_say(turn, text, why=why)

    async def warm(self) -> None:
        """After a long silence the first answer took up to 4 s. This wakes the server up: outside the conversation, without tools."""
        await self._service.send_raw({"type": "response.create", "event_id": WARM, "response": {
            "conversation": "none", "output_modalities": ["text"], "instructions": "Trả lời đúng một chữ: ok", "tools": [],
            "tool_choice": "none", "max_output_tokens": 16, "metadata": {REQUEST_METADATA: WARM},
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "ok"}]}]}})

    def _is_warm(self, message) -> bool:
        """Whether this message belongs to warm(): neither the turns nor Pipecat may see it."""
        if WARM not in message and not self._warm:
            return False
        try:
            event = json.loads(message)
            response = event.get("response") or {}
            if (response.get("metadata") or {}).get(REQUEST_METADATA) == WARM:
                self._warm.add(response["id"])
            mine = (event.get("response_id") or response.get("id")) in self._warm or (event.get("error") or {}).get("event_id") == WARM
            if mine and event["type"] in ("response.done", "error"):
                self._warm.discard(response.get("id"))
                logger.info("The server is awake: {}", response.get("status") or (event.get("error") or {}).get("code"))
            return mine
        except (ValueError, TypeError, KeyError, AttributeError):
            return False

    def _address(self, text: str) -> str:
        """Apply the active speaker honorific (e.g. em/anh, em/chị, con/chú) to a fixed 'mình / bạn' line."""
        current = getattr(self.local, "current_person", None)
        if current is None or not text:
            return text
        _, call_u, self_w = current()
        return sayings.address(text, self_w, call_u)

    def _address_result(self, output):
        """Apply active honorific to fixed `answer`/`correction` strings returned by assistant tools."""
        current = getattr(self.local, "current_person", None)
        if current is None or not output:
            return output
        _, call_u, self_w = current()
        if (self_w, call_u) == ("mình", "bạn"):
            return output
        if isinstance(output, str):
            try:
                inner = json.loads(output)
            except ValueError:
                return output
            changed = self._address_result(inner)
            return output if changed == inner else json.dumps(changed, ensure_ascii=False)
        if isinstance(output, dict):
            return {
                key: sayings.address(value, self_w, call_u) if key in ("answer", "correction") and isinstance(value, str) else value
                for key, value in output.items()
            }
        return output

    async def _local_say(self, turn: Turn, text: str, *, own: bool = False, why: str = "") -> None:
        """An answer of KB002, or with `own` a sentence that belongs behind everything said and done so far."""
        text = lines.out(text)
        if own:
            text = self._address(text)
        turn.answer_text = text
        if why:
            turn.answer_why = why
        turn.talk_started = None
        after = None if own else next((c.item_id for c in reversed(self._commits) if c.turn is turn and not c.dead), None)
        if not own and self.local.wiped:
            await self._delete(list(self._known))
            if self.consent is not None:
                await self.consent.notify_view_changed()
            after = None
        if not own and self.consent is not None and hasattr(self.consent, "note_local_assistant"):
            self.consent.note_local_assistant(turn.text or "", text)
        item_id = self._id("item")
        ask = _Ask(turn, self._id("ask"), response_id=self._id("local"), done=True, whole=True, items={item_id: None},
                   text=text, text_kind="text", after=after, noted=not own)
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
        if self._kept is not None:
            self._kept_after(turn, "")  # KB002 only talks: a question at its end is not about the order

    async def aside(self, text: str, *, order: Turn | None = None, thinking: Turn | None = None) -> bool:
        """A sentence of the robot's own while a tool runs, to an `order` before its tool runs, or while a model makes the answer to the
        turn `thinking`. Not while somebody speaks or, except for the last one, waits for an answer.

        The server is not told, but a person who speaks over it must cut this sentence and not the answer before it.
        """
        text = self._address(lines.out(text))
        button = not self.on and (self._pressed is not None or self.current is None)
        turn = self._pressed or Turn(confirmed=True, final=True) if button else self.current
        if self.hearing or self.checking is not None or self._waiting is not None or turn is None or not turn.confirmed:
            return False
        if order is not None:
            if (turn is not order or turn.taken or self._running or turn.refused or turn.stopped or turn.lowered or turn.called_off
                    or self.on and not self.may_confirm()):
                return False
        elif thinking is not None:
            if turn is not thinking or self._running or not self._still_thinks(turn):
                return False
        elif not self._running or turn.trying or not button and not self.has_answer(turn):
            return False
        told = self._press_said_at > turn.began if thinking is not None else time.monotonic() - self._press_said_at < TOLD_S
        if not self.on and (self.pressing() or self._press_open or told):
            return False
        last = next((ask for ask in reversed(self._asks) if ask.voiced and ask.text.strip()), None)
        if self.speaking() or last is not None and time.monotonic() - last.voiced_at < QUEUED_S:
            return False  # the robot talks already, or is about to
        if last is not None and self._called_a_task(last) and time.monotonic() - last.voiced_at < TOLD_S:
            return False
        turn.taken = turn.taken or thinking is None
        self._asks = [*self._asks[-15:], _Ask(turn, self._id("ask"), response_id=self._id("local"), done=True, whole=True, text=text, text_kind="text",
                                              voiced=True, voiced_at=time.monotonic(), aside=True, thinking=thinking is not None)]
        if thinking is not None:
            await self._service.say(text, answer_follows=True)
        else:
            await self._service.say(text)
        return True

    async def remark(self, text: str, call_id: str) -> bool | None:
        """One more sentence about a task whose result was given already. False: not now. None: the person has said something since."""
        turn = next((ask.turn for ask in self._asks if call_id in ask.ran), None)
        if turn is None or turn is not self.current or self.hearing or turn.stopped or turn.lowered:
            return None
        last = next((ask for ask in reversed(self._asks) if ask.voiced and ask.text.strip()), None)
        if (self.checking is not None or self.speech_pending or self.speaking() or self._waiting is not None or any(not ask.done for ask in self._asks)
                or last is not None and time.monotonic() - last.voiced_at < QUEUED_S):
            return False
        await self._local_say(turn, text, own=True)
        return True

    @staticmethod
    def _called_a_task(ask: _Ask) -> bool:
        return any(ask.names.get(call_id) in TASK_TOOLS for call_id in ask.ran)

    async def _lower(self, turn: Turn, answers=LOWERS, failed: str = sayings.NOT_LOWERED) -> None:
        """The person wants the arm down, or the robot to stand still: the stop tool runs now, whatever the model makes of the words.

        On half a sentence too: stopping is safe. Another order in the same sentence is still left to the model.
        """
        said = turn.text if turn.text is not None else turn.local_text or ""
        alone = not (orders(said, "find_and_point") or orders(said, "approach_object"))
        ran = {ask.names.get(call_id) for ask in self._asks if ask.turn is turn for call_id in ask.ran}
        if ran & STOP_TOOLS or not alone and ran & (TASK_TOOLS | MOVE_TOOLS):  # the model was faster; its new task must not be stopped
            return
        turn.stopped_here = True
        for task in self._object_jobs:
            task.cancel()
        await self._drop_kept()
        logger.info("The words {}: {!r}", "lower the arm" if answers is LOWERS else "stop the movement", said)
        if turn.listen_in:
            if self.current is not None:
                self.current.refused, self.current.final, self.current.called_off = True, False, True
                await self.withdraw(self.current, question=False)
        elif alone and (self.on or turn.trying):
            heard = next((ask for ask in self._asks if ask.turn is turn and ask.voiced and not ask.dead and ask.text.strip()), None)
            if heard is not None:
                await self.cut(heard, 0)
                await self._service.drop_answer()
            await self.withdraw(turn, question=False)
            turn.refused, turn.final, turn.stopped = True, False, True
            turn.lowered = turn.trying = True  # the sentence after the stop is the answer: nobody asks the server for one
        task = asyncio.create_task(self._stop_arm(turn, answers, failed), name="hb-lower-arm")
        self._stops.add(task)
        task.add_done_callback(self._stops.discard)

    async def _stop_arm(self, turn: Turn, said=LOWERS, failed: str = sayings.NOT_LOWERED) -> None:
        try:
            result = await self._service.run_stop_tool()
        except Exception as error:
            logger.error("The arm was not stopped: {!r}", error)
            result = {}
        stop = result.get("stop") if isinstance(result.get("stop"), dict) else {}
        status = "failed" if stop.get("status") == "stop_unconfirmed" else "cancel_requested" if result.get("status") == "cancelled" else result.get("status")
        logger.info("{}: {}", "Lowering the arm" if said is LOWERS else "Stopping", status)
        if turn.lowered and (turn is self.current or turn is self._pressed) and not self.hearing:
            turn.trying = False
            await self._local_say(turn, sayings.pick(said.get(status, (failed,))), own=True)

    async def _keep_word(self, ask: _Ask) -> None:
        """The answer said that the robot stops, and called no tool: stop now, and say what came of it."""
        turn = ask.turn
        await self._drop_kept()
        ask.claims, ask.dead = False, True
        await self._delete(self._forget(ask))
        turn.refused, turn.final, turn.stopped = True, False, True
        turn.lowered = turn.trying = True
        task = asyncio.create_task(self._stop_arm(turn, STOPS, sayings.NOT_STOPPED), name="hb-keep-word")
        self._stops.add(task)
        task.add_done_callback(self._stops.discard)

    def _release(self, ask: _Ask) -> None:
        """Hand on what waited. A text beside the call of a task is not said: the robot speaks when it knows something."""
        if ask.direct and ask.text.strip():
            self._last_answer = ask.text, ask.turn.text or "", time.monotonic()
        held, ask.waits, ask.direct, ask.unsure = ask.waits, [], False, False
        silent = ask.done and (ask.ordered or bool((TASK_TOOLS | MOVE_TOOLS).intersection(ask.names.values())))
        if silent and ask.text.strip():
            logger.info("Not said, a tool call came with it: {!r}", ask.text)
            ask.text = ""
        for message in held:
            if not (silent and json.loads(message)["type"].startswith(TEXT_EVENTS)):
                self._hand_on(message, ask)

    def end_aside(self) -> bool:
        """The result of a task is there. True: the robot is still saying, or about to say, that it is going to look.

        Such a sentence holds the result back: Pipecat's TTS passes nothing on while it speaks.
        """
        ask = next((ask for ask in reversed(self._asks) if ask.voiced and ask.text.strip()), None)
        if ask is None or ask.dead or self.hearing or not (ask.aside or self._called_a_task(ask)):
            return False
        if not self.speaking() and time.monotonic() - ask.voiced_at > QUEUED_S:
            return False
        ask.dead = ask.dead or ask.aside
        return True

    def has_answer(self, turn: Turn, *, running: bool = False) -> bool:
        return turn.trying or self._waiting is not None or any(
            a.turn is turn and not a.dead and not a.aside and not (running and a.done) for a in self._asks)

    def may_act(self, turn: Turn) -> bool:
        """A tool call waits, or the answer is not complete and may still bring one."""
        return turn.trying or bool(turn.calls) or any(a.turn is turn and not a.dead and not a.done for a in self._asks)

    def has_run(self, turn: Turn) -> bool:
        return any(ask.turn is turn and ask.ran for ask in self._asks)

    def admit(self, event) -> bool:
        """Every event passes here, also the response.create that Pipecat sends after a tool result."""
        if isinstance(event, ConversationItemCreateEvent) and event.item.type == "function_call_output":
            self._running.pop(event.item.call_id, None)
            event.item.output = self._address_result(lines.in_result(event.item.output))
            told = _told(event.item.output)
            self.deeds.ended(event.item.call_id, told.get("status"))
            self._nothing_done = str(told.get("answer") or "") if told.get("status") in deeds.NOT_RUN else None
            if event.item.call_id in self._refused_calls:
                self._refused_calls.discard(event.item.call_id)
            else:
                self._ran_at = time.monotonic()
            inner_text.note(event.item.output)
        if not self.on and self.local is not None:
            return self._admit_pressed(event)
        if not self.on or not isinstance(event, ResponseCreateEvent):
            return True
        if self.hearing or self.current is None:
            # The result is in the conversation already; the answer to what is being said now will cover it.
            self.missed = self.hearing
            return self.current is None and not self.hearing
        if event is not self._own and self.current.lowered:
            return False  # the result of the stopped task: the sentence about the arm is the answer to all of it
        if event is not self._own and self.current.covered:
            self.current.covered = False
            return False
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
        self._asks = [*self._asks[-15:], _Ask(self.current, event.event_id, went_on=self.current.went_on, direct=event is self._own,
                                              ordered=isinstance(event, _OrderEvent), order=getattr(event, "_order", None))]
        if event is not self._own and self._nothing_done is not None:
            self._asks[-1].unsure, self._asks[-1].instead = True, self._nothing_done
        self.current.went_on = False
        return True

    def _admit_pressed(self, event) -> bool:
        """Push-to-talk: Pipecat commits and asks at once. KB002 gets the question in between."""
        if isinstance(event, InputAudioBufferClearEvent):  # a new press, or the turn was thrown away
            self._stop_trying(self._pressed)
        elif isinstance(event, InputAudioBufferCommitEvent):
            self._stop_trying(self._pressed)
            self._pressed, self._press_open = Turn(confirmed=True, final=True), True
            self.used_at = time.monotonic()
            event.event_id = self._id("press")
            self._commits.append(_Commit(self._pressed, event.event_id))
        elif isinstance(event, ResponseCreateEvent) and event is not self._own and self._press_open:
            self._press_open = False
            if not self.acting or self.words_first():
                self._try_local(self._pressed)
                return False
        elif isinstance(event, ResponseCreateEvent) and event is not self._own and self._pressed is not None and self._pressed.lowered:
            return False
        return True

    def _watch_pressed(self, kind: str, event: dict) -> None:
        """Push-to-talk: what the server says and does, for KB002 and for aside()."""
        if kind == "response.created":
            self._press_said = ""
        elif kind == "response.output_text.delta":
            if self._pressed is not None:
                self._answers(self._pressed)
            self._press_said += event.get("delta") or ""
            self._press_said_at = time.monotonic()
        elif kind == CALL_READY:
            if self._pressed is not None:
                self._answers(self._pressed)
            self._running[event.get("call_id")] = time.monotonic()
        elif (kind == "response.done" and self._press_said.strip() and self._pressed is not None and self._pressed.text
              and self.local is not None):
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

    async def _after_refusal(self, turn: Turn) -> None:
        """A fixed sentence: the model gave reasons of its own, "Mình không thể chỉ trực tiếp bằng tay" (2026-12-23)."""
        if self.local is None or not self.on or turn.stopped or turn.called_off or is_withdrawal(turn.text or ""):
            await self._words_only()
        else:
            self._repeat = turn
            await self._ask_to_repeat()

    async def _ask_to_repeat(self) -> None:
        if self._repeat is not None and all(ask.done for ask in self._asks):
            turn, self._repeat = self._repeat, None
            if turn is self.current and not self.hearing:
                await self._local_say(turn, NOT_HEARD, own=True, why="clarify_needed")

    async def _next(self) -> None:
        await self._ask_to_repeat()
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
        self.checking = self.overhearing = self._waiting = self._kept = None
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
        self.used_at = time.monotonic()
        turn.ended = self.used_at - self.silence_s()
        turn.note("confirmed")
        if turn.thinking is not None:
            self._say_that_it_thinks(turn)
        self._let_out(turn)
        self._words_known(turn)
        if not turn.await_text:
            held, turn.held = turn.held, []
            for message, owner in held:
                self._hand_on(message, owner)
            for ask in self._asks:
                if ask.turn is turn:
                    self._note(ask)
                    if ask.claims and not ask.dead:
                        self._later(0, lambda ask=ask: self._keep_word(ask))

    async def allow_actions(self, turn: Turn) -> None:
        turn.refused |= is_withdrawal(turn.text or "")
        turn.final = self.on and turn is self.current and not turn.refused
        if turn.final and self._held_back():
            return  # _checked() goes on
        if turn.gesture is not None and turn.refused:
            lines, turn.gesture = turn.gesture[1], None
            if lines:
                turn.trying = False
                await self._after_refusal(turn)
        await self._gesture_now(turn)
        if self.route_object_order(turn):
            return
        calls, turn.calls = turn.calls, []
        if turn.refused and calls:
            for message, ask in calls:
                await self._refuse(ask, json.loads(message))
            await self._after_refusal(turn)
            return
        for message, ask in calls:
            await self._call(message, ask, json.loads(message)["call_id"])

    @property
    def order_waits(self) -> bool:
        return self._kept is not None

    def over_older_answer(self, turn: Turn) -> bool:
        """The robot says how the task before went, and a new order waits already: its silence goes on beside that sentence."""
        last = next((ask for ask in reversed(self._asks) if ask.voiced and ask.text.strip()), None)
        return bool(turn.calls) and last is not None and all(owner is not last for _, owner in turn.calls)

    async def put_by(self, turn: Turn) -> None:
        """Somebody makes a sound while a clear order still waits for its silence. The order is kept until it is known what was said."""
        calls = [(message, ask) for message, ask in turn.calls if ask.whole and not ask.dead and not ask.cancelled]
        if not ((calls or turn.gesture) and turn.confirmed and not turn.refused and turn.text and turn.text.strip()) or is_withdrawal(turn.text):
            return
        await self._drop_kept()
        logger.info("The order waits until it is known what was said over it: {!r}", turn.text)
        self._kept, turn.calls, turn.gesture = (turn, calls, turn.gesture), [], None

    async def _drop_kept(self) -> None:
        """It never ran, so it is taken out of the conversation like every other call that did not."""
        kept, self._kept = self._kept, None
        for _, ask in kept[1] if kept else ():
            await self._delete(self._forget(ask, calls_only=True))

    async def run_kept(self, *, back: bool) -> None:
        """The order begins now. `back`: nothing was said, so its turn is the current one again."""
        if self._kept is None:
            return
        (turn, calls, gesture), self._kept = self._kept, None
        if back or self.current is None:
            self.current, turn.final = turn, True
        logger.info("The order that waited begins: {!r}", turn.text)
        if self.consent is not None:
            self.consent.open_turn()
        observer = getattr(self._service, "_transcript_observer", None)
        if observer is not None:
            observer(turn.text, self._id("again"))
        if self.consent is not None:
            self.consent.in_doubt = turn.gap
        turn.acted = self.current.acted = True
        for message, ask in calls:
            self._start(message, ask, json.loads(message)["call_id"])
        if gesture:
            self._start_gesture(self.current, gesture)

    def _kept_after(self, turn: Turn, answer: str) -> None:
        """What was said meanwhile has its answer and was no order: the one that waits begins, unless the words may take it back."""
        async def then():
            end = time.monotonic() + KEPT_WAIT_S
            while self._kept is not None and turn is self.current and time.monotonic() < end:
                if turn.confirmed and not (self.hearing or self.speech_pending or self.checking or turn.trying or self._waiting):
                    if turn.refused or turn.calls or turn.stopped or answer.rstrip().endswith("?") or movement.says_no(turn.text or ""):
                        logger.info("The order that waited is over: {!r} was said after it", turn.text)
                        await self._drop_kept()
                    else:
                        await self.run_kept(back=False)
                    return
                await asyncio.sleep(0.05)
        self._later(0, then)

    async def withdraw(self, turn: Turn, *, question: bool) -> None:
        """Take back every answer to this turn that nobody has heard and, with `question`, what it answered."""
        if question:
            turn.thinking, turn.times = None, []
        elif turn.thinking is not None and turn.thinking.alone:
            if said := turn.text or turn.heard_here:
                self.local.unanswered(said)  # the person speaks on over that sentence, and what comes may go on from here
        self._repeat = None
        turn.gesture = None
        turn.held.clear()
        turn.calls.clear()
        self._stop_trying(turn)
        gone = []
        if question:
            turn.taken = False  # nobody heard the confirmation, and the order may be another one now
            if turn.lowered:  # the whole utterance is heard again and judged again
                turn.lowered = turn.refused = turn.stopped = False
            if turn.noted:
                turn.noted = False
                self.local.undo()
            turn.text = turn.local_text = turn.reading = turn.heard_here = None
            turn.ended_here = turn.answered_here = turn.stopped_here = False
            for record in self._commits:
                if record.turn is turn and not record.dead:
                    record.dead = True
                    if record.item_id:  # otherwise deleted when its commit is reported
                        gone.append(record.item_id)
        running = []
        for ask in self._asks:
            if ask.dead or (ask.turn.listen_in and ask.turn is not turn) or self._is_kept(ask):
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

    def _is_kept(self, ask: _Ask) -> bool:
        return self._kept is not None and any(owner is ask for _, owner in self._kept[1])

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

    async def drop(self, turn: Turn) -> None:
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
                if later.noted:
                    self.local.heard(later.text, "")
                if later.done:
                    await self._replace(later)
        ask.keep = "" if ask.thinking else " ".join(ask.text.split()[:ask.from_word + count])
        if ask.thinking:
            ask.turn.thinking.answered = False  # what followed it was not heard, see ask()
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

    def waits_for_call(self, ask: _Ask) -> bool:
        """An order of the person was not carried out yet: the answer that was cut off has to be asked for again."""
        return not self.has_run(ask.turn) and (ask.aside or any(call_id not in ask.ran for call_id in ask.names))

    async def restore(self, ask: _Ask) -> bool:
        """It was not a person after all. True: the robot can say the rest. False: it has to answer again."""
        if self.has_run(ask.turn) or (ask.whole and not self.waits_for_call(ask)):
            ask.keep = "" if ask.thinking else ask.text
            if ask.done:
                await self._replace(ask)
            return True
        ask.keep = ""
        if ask.done:
            await self._replace(ask)
        return False

    def answers_first(self, ask: _Ask) -> bool:
        """It is the first answer to its question, not the result of a task or a cue."""
        return ask is next((a for a in self._asks if a.turn is ask.turn and a.voiced and not a.dead and (a is ask or not a.thinking)), None)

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

    def about_to_move(self, turn: Turn) -> bool:
        """This turn has ordered something of the body, and it waits for its silence."""
        if turn.acted or turn.refused or turn.listen_in:
            return False
        said = turn.text if turn.text is not None else turn.local_text or ""
        return bool(turn.gesture or self._order_in(said) or BODY_TOOLS.intersection(ask.names.get(json.loads(call)["call_id"]) for call, ask in turn.calls))

    @property
    def body_runs(self) -> bool:
        """What a stop could be for goes on now."""
        return self.consent is not None and self.consent.body_runs or self._last_tool in BODY_TOOLS and (
            bool(self._running) or self._last_tool == GESTURE_TOOL and self.acting)

    async def overhear(self, turn: Turn) -> None:
        """A sound as faint as the room, while the body moves or is about to. Only its words are asked for, and of them only a stop or what takes the
        order back counts: noise, motors and an echo can neither order nor answer anything. What was read here comes first, and where that finds
        no word at all the server is not asked."""
        turn.listen_in = turn.faint = True
        turn.checked_turn = self.current
        if turn.holds:
            self.overhearing = turn
        self._later(CHECK_S, lambda: self._overheard(turn, ""))

        async def ask_server() -> None:
            if turn.refused or self.hearing:  # the server's buffer belongs to who speaks now
                await self._overheard(turn, "")
                return
            await self._service.send_turn_audio(bytes(turn.audio))
            self._commits.append(_Commit(turn, self._id("commit")))
            await self._send(InputAudioBufferCommitEvent(event_id=self._commits[-1].event_id))

        def read(text: str, ms: float) -> None:
            turn.local_text = text
            sure = not text.strip() or self._takes_back(turn, text)
            self._later(0, (lambda: self._overheard(turn, text)) if sure else ask_server)
        if self.ears is not None and self.ears.works:
            self.ears.read(bytes(turn.audio), lambda: not turn.refused, read)
        else:
            await ask_server()

    def _takes_back(self, turn: Turn, said: str) -> bool:
        return self._stops_what(said) is not None or turn.holds and is_withdrawal(said)

    async def _overheard(self, turn: Turn, said: str) -> None:
        """The words of a faint sound are known, or nobody has found any in time: then it was the room."""
        if turn.refused:
            return
        turn.refused = True  # it is over, whatever comes later
        current, takes_back = turn.checked_turn, self._takes_back(turn, said)
        logger.info("A faint sound {}", "is a stop" if takes_back else "counts for nothing")
        if self.overhearing is turn:
            self.overhearing = None
        await self.drop(turn)
        if takes_back and (how := self._stops_what(said)) is not None:
            await self._lower(turn, *how)
        elif current is not None and current is self.current:
            if takes_back and not current.acted:
                current.refused, current.final, current.called_off = True, False, True
                if self.taken_back(current):
                    return
            if current.final or current.refused:
                await self.allow_actions(current)

    # ------------------------------------------------------------------ for offline.py, which stands in for the model
    def asked_by(self, event_id: str) -> tuple[Turn | None, tuple | None]:
        """(the turn that this request answers, the order in it when the words were clear)."""
        ask = next((ask for ask in self._asks if ask.event_id == event_id), None)
        if ask is not None:
            ask.ordered = False     # the robot may ask back which thing instead of calling the tool, and that has to be heard
            return ask.turn, ask.order
        return self._pressed or self.current, getattr(self._own, "_order", None)

    def is_stop(self, said: str) -> bool:
        return self._stops_what(said) is not None

    def order_in(self, said: str) -> tuple[str, dict] | None:
        return self._order_in(said)

    def needs_look(self, said: str) -> bool:
        needs = getattr(self.local, "needs_look", None)
        return bool(needs is not None and needs(said))

    def person(self) -> tuple[str | None, str, str]:
        current = getattr(self.local, "current_person", None)
        return current() if current is not None else (None, "bạn", "mình")

    async def ask_alone(self, turn: Turn | None, said: str) -> tuple[str | None, str]:
        """KB002 once more, and now there is nobody else to leave the words to."""
        answer = getattr(self.local, "answer_alone", None)
        if answer is None or turn is None:
            return None, "no KB002"
        if turn.noted:
            turn.noted = False
            self.local.undo()
        if turn.over is None:
            turn.over = asyncio.Event()
            self._let_out(turn)
        return await self._put_to_local(turn, said, answer)

    def _held_back(self) -> bool:
        return self.checking is not None and self.checking.holds or self.overhearing is not None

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
            current.called_off = is_withdrawal(turn.text or "")
        self.checking = None
        await self.drop(turn)
        if current is not None and current is self.current and (current.final or current.refused):
            await self.allow_actions(current)

    # ------------------------------------------------------------------ from the server
    async def messages(self, websocket, observe):
        """The server's messages as Pipecat may see them."""
        async def pump():
            try:
                async for message in websocket:
                    if self._is_warm(message):
                        continue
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
            if turn.text and hasattr(self.local, "note_utterance"):
                self.local.note_utterance(turn.text)
            if turn.faint:
                await self._overheard(turn, turn.text)
                return
            turn.note("words", (f"after {self.silence_s():.2f} s of silence" if self.on else "")
                      + (f", {self.ears.compare(turn.text, turn.local_text)}" if turn.local_text is not None else ""))
            if turn.words is not None:
                turn.words.set()
            opened = self.recheck(turn)
            if turn.await_text and not turn.text.strip():
                turn.await_text, turn.refused = False, True
                await self.drop(turn)
                return
            over = await self._words_after(turn)
            if turn.await_text:
                turn.await_text = False
                if not opened:
                    self.confirm(turn)
            if turn.stopped_here:
                pass  # carried out already
            elif (how := self._stops_what(turn.text)) is not None:
                await self._lower(turn, *how)
            elif not over and not await self._take_gesture(turn) and not await self._words_decide(turn):
                self._words_known(turn)
        if owner is None:
            if not self.on:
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
            if event["call_id"] in owner.ran or owner.turn.stopped_here and (owner.dead or owner.turn.listen_in):
                return  # the words have stopped it already
            await self._drop_kept()
            owner.ran.add(event["call_id"])
            if owner.dead and not owner.turn.acted:
                owner.turn.stopped_early = True
            self._pass(message)
            owner.turn.refused, owner.turn.final = True, False
            owner.turn.stopped = True
            if self.current is not None:
                current = self.current
                current.refused, current.final = True, False
                current.called_off = current is not owner.turn
                if owner.turn.listen_in:
                    await self.withdraw(current, question=False)
                elif current is owner.turn:
                    await self.allow_actions(current)
        elif (isinstance(owner, _Ask) and not owner.dead and self.checking is not None
              and owner.turn is not self.checking and not owner.done
              and kind == "response.output_item.added"):
            if owner.direct or owner.unsure:
                owner.waits.append(message)
            else:
                self._hand_on(message, owner)
            await self._cut_in(self.checking)
        elif owner.dead:
            if isinstance(owner, _Ask) and (owner.unwanted or len(owner.turn.audio) / 48000 > MAYBE_STOP_S):
                await self._cancel_unless_stop([owner])
        elif isinstance(owner, _Ask) and kind == CALL_READY:
            await self._call(message, owner, event.get("call_id"))
        elif isinstance(owner, _Ask) and (owner.direct or owner.unsure) and not owner.done and not owner.turn.listen_in:
            owner.waits.append(message)
            if (not owner.ordered and len(owner.text.split()) > ANNOUNCEMENT and not self._needs_look(owner.turn)
                    and self._untrue(owner) is None):
                self._release(owner)
        else:
            self._hand_on(message, owner)
            if kind == "conversation.item.input_audio_transcription.completed" and owner.turn.final and owner.turn.calls:
                await self.allow_actions(owner.turn)

    def _hand_on(self, message, owner) -> None:
        if owner.turn.confirmed and not owner.turn.await_text:
            if isinstance(owner, _Ask):
                if not owner.voiced and owner.direct:
                    self._answer_ready(owner.turn, "server")
                self._answers(owner.turn)
                owner.voiced_at = owner.voiced_at if owner.voiced else time.monotonic()
                owner.voiced = True
            self._pass(message, owner)
        else:
            owner.turn.held.append((message, owner))

    async def _call(self, message, ask: _Ask, call_id: str) -> None:
        """A tool call is complete: run it, keep it, or tell the model that it may not run."""
        turn = ask.turn
        if ask.dead or ask.cancelled or call_id in ask.ran or (ask.done and not ask.whole) or turn.object_call is not None:
            return
        if turn.text is not None and (not turn.text.strip() or is_withdrawal(turn.text)):
            turn.refused, turn.final = True, False
        elif turn.stopped and not turn.called_off and turn is self.current and other_order(turn.text or "") == ask.names.get(call_id):
            turn.refused, turn.final = False, True  # "không tìm thùng giấy nữa mà tìm cái ghế đi": the stop was only for the first
        if (self.on and turn is self.current and turn.final and ask.whole and turn.text
                and not turn.await_text and not self.hearing and not self.speech_pending and not self._held_back()):
            if self.route_object_order(turn):
                return
            if turn.gap and self.consent is not None:
                self.consent.in_doubt = True
            if ask.names.get(call_id) == GESTURE_TOOL and self._only_talk(turn.text):
                await self._talk_instead(ask, call_id)
                return
            if ask.names.get(call_id) in TASK_TOOLS | MOVE_TOOLS:
                await self._drop_kept()  # the newest order counts
            turn.acted = True
            self._start(message, ask, call_id)
        elif turn.refused:
            await self._refuse(ask, json.loads(message))
            await self._after_refusal(turn)
        else:
            turn.calls.append((message, ask))

    def _start(self, message, ask: _Ask, call_id: str) -> None:
        self._answers(ask.turn)
        self._answer_ready(ask.turn, ask.names.get(call_id) or "tool")
        ask.ran.add(call_id)
        self._running[call_id] = time.monotonic()
        self._last_tool = ask.names.get(call_id)
        self.deeds.began(call_id, self._last_tool)
        self._pass(message, ask)

    async def _talk_instead(self, ask: _Ask, call_id: str) -> None:
        """A gesture that the words do not ask for."""
        turn = ask.turn
        logger.info("No gesture for {!r}", turn.text)
        ask.ran.add(call_id)
        self._service._pending_function_calls.pop(call_id, None)
        self._service.claim_tool_output(call_id)
        self._refused_calls.add(call_id)
        await self._service.send_tool_output(call_id, ONLY_TALK)
        if not self.has_answer(turn) or all(a.done for a in self._asks if a.turn is turn):
            self._try_local(turn)

    async def _refuse(self, ask: _Ask, call: dict) -> None:
        call_id, turn = call["call_id"], ask.turn
        name, unwanted = ask.names.get(call_id), turn.stopped or turn.called_off or is_withdrawal(turn.text or "")
        logger.info("Tool call {} refused: {}, heard {!r}", name,
                    "the person stopped it" if unwanted else "a part of the sentence was not heard", turn.text)
        if self.consent is not None and not unwanted:
            try:
                self.consent.note_lost(name, json.loads(call.get("arguments") or "{}").get("query"))
            except (ValueError, AttributeError):
                pass
        ask.ran.add(call_id)
        self._service._pending_function_calls.pop(call_id, None)
        self._service.claim_tool_output(call_id)
        self._refused_calls.add(call_id)
        await self._service.send_tool_output(call_id, NOT_WANTED if unwanted else NOT_FINISHED)

    async def _done(self, message, ask: _Ask, response: dict) -> None:
        ask.done = True
        ask.whole = response.get("status") == "completed"
        if not ask.whole and any(owner is ask for _, owner in ask.turn.calls):
            ask.turn.refused, ask.turn.final = True, False
            ask.turn.calls[:] = [(call, owner) for call, owner in ask.turn.calls if owner is not ask]
        if ask.turn.listen_in:
            await self.drop(ask.turn)
            await self._checked(ask.turn, late=not ask.whole)
        elif response.get("status") == "failed" and not ask.dead:
            await self._failed(message, ask)
        elif not ask.dead and ask.direct and not ask.names and self.acting and CLAIMS_STOP.search(ask.text) and self._service.can_stop():
            logger.info("The answer says that the robot stops, without a tool: {!r}", ask.text)
            ask.claims = True
            if ask.turn.confirmed:
                await self._keep_word(ask)
        elif (not ask.dead and ask.direct and ask.whole and not ask.names and ask.text.strip() and ask.turn is self.current and not self.hearing
              and not ask.turn.refused and (self._needs_look(ask.turn) or self._says_blind(ask))):
            await self._look_first(ask)
        elif (not ask.dead and (ask.direct or ask.unsure) and ask.whole and not ask.names and ask.text.strip() and ask.turn is self.current
              and not self.hearing and not ask.turn.refused and (why := self._untrue(ask))):
            await self._set_right(ask, why)
        elif not ask.dead:
            if ask.direct or ask.unsure:
                self._release(ask)
                if not ask.text:  # nobody hears it, so it was not said
                    await self._delete([item for item, call_id in ask.items.items() if call_id is None])
                    ask.items = {item: call_id for item, call_id in ask.items.items() if call_id is not None}
            self._note(ask)
            self._hand_on(message, ask)
            if ask.whole and ask.turn.final and ask.turn.calls:
                await self.allow_actions(ask.turn)
            if self._kept is not None and not ask.names and ask.text.strip():
                self._kept_after(ask.turn, ask.text)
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
            self._release(ask)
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
