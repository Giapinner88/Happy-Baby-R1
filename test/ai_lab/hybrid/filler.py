"""When to say one short line while an answer is on its way (T061). Three policies with an injected clock.

    silent      never
    fixed       at 1.2 s without an answer
    adaptive    as soon as the typical time still to wait (median of development turns of the same group that were also
                still waiting) is long enough to finish the line

Never for stop, refusal, thanks, short questions, errors or permission questions. At most one per turn. An answer that
is queued drops a pending line; an answer that comes while the line is spoken follows it directly and the wait it added
is measured. An interruption or an emergency stop ends everything at once.

The line lengths are estimated from a syllable count, no audio was measured, and nobody has listened to any of this.

    cd test/ai_lab && python -m hybrid.filler ~/workspace/hb-assets/benchmarks/L06/cloud.json    # the three policies
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from statistics import fmean, median

from .metrics import percentile

SILENT, FIXED, ADAPTIVE = "silent", "fixed", "adaptive"
NEVER = frozenset(("stop", "refusal", "thanks", "empty"))  # groups of the lab router
TEXT = {"number": "Để mình tính lại cho chắc nhé.", "look": "Để mình nhìn kỹ một chút nhé.", "action": "Để mình xem thử nhé."}
DEFAULT = "Để mình nghĩ một chút nhé."
WAIT_S, ONSET_S, STEP_S = 1.2, 0.3, 0.1
SHORT_WORDS = 4  # a question of this length gets no line
MIN_SAMPLES = 8  # below this the time still to wait is unknown
SYLLABLE_S = 0.22  # assumed speaking rate
LONG_S = 1.2  # a silent stretch longer than this is counted as noticed; an assumption as well


def duration(text):
    return len(text.split()) * SYLLABLE_S


class Filler:
    """One turn, made at the end of speech. The caller sleeps until `due()`, then calls `tick()`."""

    def __init__(self, policy, group, question, clock, *, samples=None, error=False, permission=False):
        if policy not in (SILENT, FIXED, ADAPTIVE):
            raise ValueError("unknown policy")
        self.policy, self.group, self.clock, self.samples = policy, group, clock, samples or {}
        self.text, self.started = TEXT.get(group, DEFAULT), clock()
        self.spoken, self.added_delay, self._cut, self._due = None, 0.0, False, None  # spoken: (start, end) of the line
        if policy != SILENT and group not in NEVER and len(question.split()) > SHORT_WORDS and not error and not permission:
            self._due = self.started + (WAIT_S if policy == FIXED else ONSET_S)

    def due(self):
        """The next time at which a line may be spoken, or None."""
        return self._due

    def tick(self):
        """The line to speak now, or None."""
        now = self.clock()
        if self._due is None or now < self._due:
            return None
        if self.policy == ADAPTIVE:
            elapsed = now - self.started
            left = [s - elapsed for s in self.samples.get(self.group, ()) if s > elapsed]
            if len(left) < MIN_SAMPLES:
                self._due = None
                return None
            if median(left) < duration(self.text):
                self._due = now + STEP_S
                return None
        self._due = None
        self.spoken = now, now + duration(self.text)
        return self.text

    def drop(self, reason):
        """An error, or the turn turned into a permission question: nothing more is started."""
        self._due = None

    def answer_queued(self):
        """When the answer may start, or None when the turn was cut. A pending line is dropped."""
        if self._cut:
            return None
        now, self._due = self.clock(), None
        if self.spoken and now < self.spoken[1]:
            self.added_delay = self.spoken[1] - now
            return self.spoken[1]
        return now

    def interrupt(self):
        now, self._due, self._cut, self.added_delay = self.clock(), None, True, 0.0
        if self.spoken and now < self.spoken[1]:
            self.spoken = self.spoken[0], now

    emergency_stop = interrupt


def simulate(policy, turns, samples):
    """`turns` are (group, question, seconds until the answer is ready). `samples` are the development times per group.

    Overlaps and repeats are counted from what `tick` returned and when the answer started, not from the policy's notes.
    """
    first, delays, filled, long, overlaps, repeats = [], [], 0, 0, 0, 0
    for group, question, ready in turns:
        now = [0.0]
        line = Filler(policy, group, question, lambda: now[0], samples=samples)
        said = []
        while line.due() is not None and line.due() < ready:
            now[0] = line.due()
            if text := line.tick():
                said.append((now[0], now[0] + duration(text)))
        now[0] = ready
        answer = line.answer_queued()
        filled += bool(said)
        repeats += len(said) > 1
        overlaps += any(answer < end - 1e-9 for _, end in said)
        first.append(said[0][0] if said else answer)
        delays.append(answer - ready)
        long += first[-1] > LONG_S + 1e-9 or bool(said) and answer - said[-1][1] > LONG_S
    n = len(turns)
    return {"turns": n, "with_filler": filled / n, "first_sound_p50": percentile(first, 50), "first_sound_p95": percentile(first, 95),
            "long_silence": long / n, "added_delay_mean": fmean(delays), "added_delay_p95": percentile(delays, 95),
            "overlaps": overlaps, "repeats": repeats}


def report(path, offset):
    """The three policies on the recorded first-text times of L06 (spoken answers only), plus `offset` seconds.

    Half of the sentences are development data for the adaptive policy, the other half is measured.
    """
    lab = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(lab / "router"))
    import router  # noqa: PLC0415  only for the report, it reads the product's wording rules

    cases = {c["id"]: c for name in ("dev", "quant", "route")
             for c in json.loads((lab / "local/cases" / (name + ".json")).read_text(encoding="utf-8"))["cases"]}
    rows = [r for r in json.loads(Path(path).read_text(encoding="utf-8"))["rows"]
            if r["kind"] == "text" and r["said"] and r["ttft_ms"] and not r["error"]]
    side = {name: i % 2 for i, name in enumerate(sorted({r["id"] for r in rows}))}
    samples, turns = {}, []
    for r in rows:
        question = cases[r["id"]]["text"]
        group = router.route(question, router.State(), "hybrid").group
        seconds = r["ttft_ms"] / 1000 + offset
        if side[r["id"]]:
            turns.append((group, question, seconds))
        else:
            samples.setdefault(group, []).append(seconds)
    return {"offset_s": offset, "development": {g: len(v) for g, v in sorted(samples.items())},
            "groups_measured": {g: sum(t[0] == g for t in turns) for g in sorted({t[0] for t in turns})},
            "ready_p50": percentile([t[2] for t in turns], 50), "ready_p95": percentile([t[2] for t in turns], 95),
            **{p: simulate(p, turns, samples) for p in (SILENT, FIXED, ADAPTIVE)}}


if __name__ == "__main__":
    for extra in (0.0, 0.7):  # as recorded, and with an assumed 0.7 s for commit and first audio
        got = report(sys.argv[1], extra)
        print(json.dumps({k: {a: round(b, 3) if isinstance(b, float) else b for a, b in v.items()} if isinstance(v, dict) else v
                          for k, v in got.items()}, ensure_ascii=False))
