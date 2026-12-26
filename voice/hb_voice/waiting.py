"""When the robot says a short sentence of its own because an answer or a task takes time, how often, and when it is over.

Two things take time: a task, whose stages the assistant reports (Search), and a question that a language model answers (Thinking). The
sentences and the choice among them are in sayings.py. The way out is always aside(), which refuses while somebody speaks or the robot
is talking; a sentence counts as said only when it was accepted.
"""

from __future__ import annotations

import sys
import time

from . import lines, sayings, settings

TAKEN_S = 1.5   # later than this the first sentence would no longer sound like an answer to the order
RETRY_S = .2    # somebody still speaks, or the turn is not confirmed yet
SETTLE_S = .7   # many answers are there by then, and a sentence would only hold them back
# These are set by giong_noi.conf, see _as_set.
LOOK_S = 2.     # the user, 2026-12-24: a search of more than 2 s must not be silent
AGAIN_S = 5.    # the user, 2026-12-24: about every 5 s while the search goes on
MOST = 5        # then silence, or it becomes noise
THINKS = True   # whether it says that it thinks
LONG_S = 5.     # one more sentence when the answer takes this long


def _as_set() -> None:
    """Called again when the file of the settings changes."""
    global LOOK_S, AGAIN_S, MOST, THINKS, LONG_S
    number = settings.number
    LOOK_S, AGAIN_S, MOST = number("cau_cho_bat_dau_s"), number("cau_cho_cach_nhau_s"), int(number("cau_cho_nhieu_nhat"))
    THINKS, LONG_S = number("cau_cho_khi_nghi") > 0, number("cau_cho_nghi_lau_s")


_as_set()
settings.TOLD.append(_as_set)


class Search:
    """Whether a sentence is due while a task runs. The order is confirmed at once. After that the stage of the task decides, see
    service.search_stage: a thing that is in front, or was found, needs no word about looking, and neither does a walk to a known thing.
    `newest`: whether this task is still the last one that was taken; a replaced one does not say that it is still looking."""

    def __init__(self, now, action="find_and_point", newest=lambda: True):
        self.action, self.began, self.newest = action, now, newest
        self.stage, self.since, self.said_at, self.count = "", now, None, 0
        self.taken = False  # the last sentence was the confirmation
        self.waited = 0  # sentences about the search

    def confirms(self, now):
        return self.count == 0 and now - self.began < TAKEN_S

    def left_s(self, state, now):
        """Seconds until the next sentence, None while there is none to come. A service without stages counts as looking."""
        stage = state.get("stage", "looking")
        if stage != self.stage:
            self.stage, self.since = stage, now if self.stage else self.since  # the first look began with the order
        if self.confirms(now):
            return 0.
        if stage not in ("looking", "scanning") or self.count >= MOST:
            return None
        looked = 0. if stage == "scanning" else self.since + LOOK_S - now
        return max(0., looked, 0. if self.said_at is None else self.said_at + AGAIN_S - now)

    def kind(self):
        """Which sentence fits now."""
        return "long" if self.waited > 1 else "more" if self.waited else "front" if self.stage == "looking" else "around"

    def heard_already(self, params, now):
        """TurnWire confirms a clear order as soon as its words are known: then not once more."""
        confirmed = getattr(getattr(params, "llm", None), "order_confirmed", None)
        if confirmed is not None and confirmed(params.tool_call_id):
            self.said_at, self.count, self.taken = now, 1, True

    async def say_taken(self, params):
        aside = getattr(getattr(params, "llm", None), "aside", None)
        try:
            if aside is not None:
                await _say(aside, sayings.TAKEN[self.action])
        except Exception as exc:
            print("hb_voice: confirmation: %r" % exc, file=sys.stderr, flush=True)

    async def step(self, params, state):
        """`state` was read just now. Returns the seconds until the next step that is due."""
        llm = getattr(params, "llm", None)
        aside, unheard = getattr(llm, "aside", None), getattr(llm, "aside_unheard", None)
        if aside is None or not self.newest():
            return None
        before, now = self.stage, time.monotonic()
        left = self.left_s(state, now)
        try:
            if left is None and before in ("", "looking", "scanning") and unheard is not None and not self.taken:
                await unheard()  # found while the sentence was still being made; a confirmation is right all the same
            elif left == 0.:
                confirms = self.confirms(now)
                if await _say(aside, sayings.TAKEN[self.action] if confirms else getattr(sayings.SEARCHING, self.kind())):
                    self.said_at, self.count, self.taken, self.waited = now, self.count + 1, confirms, self.waited + (not confirms)
                    return self.left_s(state, now)
                left = RETRY_S if confirms else 0.
        except Exception as exc:
            print("hb_voice: waiting line: %r" % exc, file=sys.stderr, flush=True)
            self.count = MOST
            return None
        return left


async def _say(aside, choices) -> bool:
    line = sayings.choose(choices)
    said = await aside(line) is not False
    if said:
        sayings.note(line)  # one that nobody heard may come again
    return said


async def end(params):
    """The answer is known: a waiting sentence that is queued or playing ends now."""
    over = getattr(getattr(params, "llm", None), "aside_over", None)
    if over is not None:
        try:
            await over()
        except Exception as exc:  # the answer still comes, after the sentence
            print("hb_voice: waiting line not cut: %r" % exc, file=sys.stderr, flush=True)


class Thinking:
    """The same for one question that a language model answers, whichever model it is: one sentence, and one more if it takes long.
    TurnWire reports what it knows, see _think()."""

    def __init__(self, kind):
        self.kind, self.count = kind, 0
        self.began = None  # the person has finished
        self.task = None  # TurnWire says the sentences from it
        self.sounded = False  # something of the sentence was heard
        self.answered = False  # an answer was handed on, or a tool began

    @property
    def alone(self):
        """All that the person can have heard so far is that it thinks."""
        return self.count > 0 and not self.answered

    def left_s(self, now):
        """Seconds until the next sentence, None when there is none to come."""
        if not THINKS or self.began is None or self.answered or self.count > 1:
            return None
        return max(0., self.began + (LONG_S if self.count else SETTLE_S) - now)

    async def say(self, aside) -> bool:
        said = await _say(aside, sayings.THINKING["long" if self.count else self.kind])
        self.count += said
        return said


def is_thought(text: str) -> bool:
    """Whether this is a sentence about thinking, or the part of one that was heard: no answer to anything."""
    text, found = " ".join(text.split()), lines.current()
    ours = [line for kind in sayings.THINKING.values() for line in kind]
    pool = sayings.addressed_variants((*ours, *(found.lines(ours) if found else ())))
    return bool(text) and any(line.startswith(text) for line in pool)
