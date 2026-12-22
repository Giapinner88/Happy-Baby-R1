"""Time marks of one turn (T013). Standard library only; the clock is injected.

    end_of_speech        the person stops speaking, or releases the button
    commit               the audio of the turn is committed
    final_transcript     the final words arrive
    route_chosen         who will answer
    <source>.queued, .started, .finished     each specialised source; sources may overlap
    evidence_checked     evidence passed the ledger
    first_text           first piece of text of the answer
    claim_checked        the conclusion was checked
    first_pcm            first audio bytes
    first_useful_sound   first useful sound at the loudspeaker (acoustic: only where the speaker is measured)
    end_of_answer        the answer is over
    cancel               the turn was cancelled

A mark that was not taken stays None and says why. Nothing is filled in from another mark.
"""
from __future__ import annotations

import math
import time

MARKS = ("end_of_speech", "commit", "final_transcript", "route_chosen", "evidence_checked", "first_text", "claim_checked",
         "first_pcm", "first_useful_sound", "end_of_answer", "cancel")
STEPS = ("queued", "started", "finished")
ACOUSTIC = ("first_useful_sound",)
# Only orders that cannot be otherwise. A commit before the end of speech is a real failure (early commit) and is kept.
BEFORE = (("commit", "final_transcript"), ("first_text", "claim_checked"), ("first_pcm", "first_useful_sound"),
          ("first_pcm", "end_of_answer"), ("first_useful_sound", "end_of_answer"))


class Trace:
    def __init__(self, clock_name, clock=time.monotonic, speaker_measured=False):
        self.clock_name, self.clock, self.speaker_measured = clock_name, clock, speaker_measured
        self._marks, self._skipped, self._sources, self._last = {}, {}, [], -math.inf

    def mark(self, name, at=None, clock_name=None):
        """Now, or `at` a time that was read earlier from the clock called `clock_name`."""
        if name not in MARKS:
            raise ValueError("unknown mark: %s" % name)
        if name in ACOUSTIC and not self.speaker_measured:
            raise ValueError("%s is NOT_RUN without a loudspeaker measurement" % name)
        self._put(name, at, clock_name, [a for a, b in BEFORE if b == name], [b for a, b in BEFORE if a == name])

    def source(self, source, step, at=None, clock_name=None):
        if step not in STEPS or not source:
            raise ValueError("unknown step: %s %s" % (source, step))
        i = STEPS.index(step)
        self._put("%s.%s" % (source, step), at, clock_name, ["%s.%s" % (source, s) for s in STEPS[:i]],
                  ["%s.%s" % (source, s) for s in STEPS[i + 1:]])
        if source not in self._sources:
            self._sources.append(source)

    def skip(self, name, reason):
        """Why a mark will be missing."""
        if name not in MARKS or not reason:
            raise ValueError("skip needs a known mark and a reason")
        self._skipped[name] = reason

    def _put(self, name, at, clock_name, earlier, later):
        if clock_name not in (None, self.clock_name) or at is not None and clock_name is None:
            raise ValueError("%s comes from another or an unnamed clock: %s" % (name, clock_name))
        read = at is None
        at = self.clock() if read else at
        if type(at) not in (int, float) or not math.isfinite(at):
            raise ValueError("%s is not a time" % name)
        if read:
            if at < self._last:
                raise ValueError("the clock ran backwards at %s" % name)
            self._last = at
        if name in self._marks:
            raise ValueError("%s is marked twice" % name)
        if any(self._marks.get(n, at) > at for n in earlier) or any(self._marks.get(n, at) < at for n in later):
            raise ValueError("%s runs backwards" % name)
        self._marks[name] = at

    def run_marks(self):
        """For `metrics.Run(marks=..., clock=self.clock_name)`: only what was really taken."""
        return dict(self._marks)

    def report(self, start, end):
        """Times in seconds. `start` and `end` name the two marks of the waiting time that is being claimed.

        parts_sum_s adds every queue and work time, sources_wall_s is the time during which some source was pending.
        Both are None as soon as one source lacks a step, a partial sum would look fast.
        """
        names = [*MARKS, *("%s.%s" % (s, step) for s in self._sources for step in STEPS)]
        if start not in names or end not in names:
            raise ValueError("unknown mark: %s or %s" % (start, end))
        marks = {n: self._marks.get(n) for n in names}
        missing = {n: self._skipped.get(n) or ("NOT_RUN: no loudspeaker measurement" if n in ACOUSTIC and not self.speaker_measured
                                               else "not recorded") for n in names if marks[n] is None}
        sources, spans = {}, []
        for s in self._sources:
            queued, started, finished = (marks["%s.%s" % (s, step)] for step in STEPS)
            sources[s] = {"queue_s": _took(queued, started), "work_s": _took(started, finished)}
            spans.append((queued, finished))
        total = wall = None
        if all(None not in part.values() for part in sources.values()):
            total = sum(part["queue_s"] + part["work_s"] for part in sources.values())
            wall = _union(spans)
        measured = _took(marks[start], marks[end])
        if measured is not None and measured < 0:
            raise ValueError("%s runs backwards from %s" % (end, start))
        return {"clock": self.clock_name, "marks": marks, "missing": missing, "sources": sources, "parts_sum_s": total,
                "sources_wall_s": wall, "end_to_end_s": measured, "parts_minus_wall_s": _took(wall, total),
                "parts_minus_end_to_end_s": _took(measured, total)}


def _took(start, end):
    return None if start is None or end is None else end - start


def _union(spans):
    total, reached = 0, -math.inf
    for start, end in sorted(spans):
        total += max(0, end - max(start, reached))
        reached = max(reached, end)
    return total
