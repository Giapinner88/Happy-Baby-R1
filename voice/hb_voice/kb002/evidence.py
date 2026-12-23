"""Evidence shared by every source of a turn (T012). Standard library only, no I/O, no model.

A source never hands a bare number to a model. It asks the `Ledger` for a `Link`, works, and posts one `Evidence`.
The ledger refuses what is late, repeated, from an older revision or without a grant, so callers cannot forget to check.

    taken, now    monotonic seconds of one clock
    revision      goes up when the person goes on speaking or corrects the sentence; everything older is dropped
    observation   true for the moment it was taken; later it may only be told as the past
    hypothesis    "if three more came"; anything computed from one is a hypothesis too
"""
from __future__ import annotations

import json
import math
import time
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction

KINDS = ("observation", "calculation", "reported", "hypothesis", "task_status")
STATES = ("ready", "unclear", "denied", "expired", "failed", "cancelled")
COUNTED = ("người", "ngón", "bàn tay", "vật")  # units that only take whole numbers from 0
USES = ("capture", "process", "local", "cloud", "remember")  # what a grant may allow


class Rejected(ValueError):
    """A piece of evidence that breaks the contract. The message is a short code."""


@dataclass(frozen=True)
class Value:
    """`amount` is exact: int, Fraction or text. Floats are refused, they cannot be compared with a spoken number."""
    amount: int | Fraction | str
    unit: str     # "" only for a pure number or for text
    subject: str  # what it is about, e.g. "người trong khung"

    def __post_init__(self):
        if type(self.amount) not in (int, Fraction, str) or self.amount == "":
            raise Rejected("amount")
        if not isinstance(self.unit, str) or not isinstance(self.subject, str) or not self.subject.strip():
            raise Rejected("subject")
        for name in ("unit", "subject"):  # the same word typed in two ways would escape the comparisons
            object.__setattr__(self, name, unicodedata.normalize("NFC", getattr(self, name)))


@dataclass(frozen=True)
class Link:
    session: str
    turn: int
    revision: int
    request: str
    source: str
    grant: str | None = None
    frame: str | None = None  # an identifier, never the picture


@dataclass(frozen=True)
class Evidence:
    link: Link
    kind: str
    state: str
    reason: str  # why this is or is not enough, for the log
    value: Value | None = None
    taken: float | None = None
    expires: float | None = None
    score: float | None = None
    scale: str | None = None  # scores of different scales are never compared
    inputs: tuple[Evidence, ...] = ()

    def __post_init__(self):
        if self.kind not in KINDS or self.state not in STATES:
            raise Rejected("kind")
        if not self.reason or not all((self.link.session, self.link.request, self.link.source)):
            raise Rejected("source")
        if (self.state == "ready") != (self.value is not None):
            raise Rejected("value")  # unclear is never 0, and 0 is never unclear
        if self.score is not None and not (self.scale and math.isfinite(self.score)):
            raise Rejected("score")
        if self.state != "ready":
            return
        if not _finite(self.taken) or not _finite(self.expires) or self.expires <= self.taken:
            raise Rejected("time")
        amount = self.value.amount
        # A hypothesis or a sum may be negative ("4 take away 5"); something seen, now or earlier, may not.
        if self.kind in ("observation", "reported") and self.value.unit in COUNTED and (type(amount) is not int or amount < 0):
            raise Rejected("count")
        if self.kind == "observation" and self.link.frame and not self.link.grant:
            raise Rejected("grant")
        if any(e.state != "ready" for e in self.inputs):
            raise Rejected("inputs")
        if self.kind != "hypothesis" and any(e.kind == "hypothesis" for e in self.inputs):
            raise Rejected("hypothesis")  # a supposition never becomes a fact


@dataclass(frozen=True)
class Past:
    """What may be told later as "lúc nãy". No frame, no grant, no link."""
    kind: str
    value: Value
    turn: int
    taken: float
    destinations: frozenset  # where the first grant allowed it to go; time does not widen it


@dataclass
class _Request:
    link: Link
    kind: str
    asked: float
    deadline: float
    keep: bool
    past: Past | None = None


@dataclass
class Ledger:
    """The evidence of one session. One thread or one event loop owns it."""
    session: str
    clock: object = time.monotonic
    turn: int = 0
    revision: int = 0
    active: bool = False
    refused: list = field(default_factory=list)  # (request, source, code), shows forbidden attempts to the judge

    def __post_init__(self):
        if not self.session:
            raise Rejected("session")
        self._serial, self._pending, self._ready, self._grants, self._past = 0, {}, {}, {}, []
        self._names, self._frames = set(), {}  # grant names ever used; grant -> (its one frame, when it was first asked for)

    # the life of a turn
    def begin(self):
        self._drop()
        self.turn, self.revision, self.active = self.turn + 1, 0, True
        return self.turn

    def revise(self):
        """The person goes on speaking: the draft, its evidence and its grants are void."""
        self._need_turn()
        self._drop()
        self.revision += 1

    def cancel(self):
        self._drop()
        self.revision += 1
        self.active = False

    def close(self, told=()):
        """End the turn. Only evidence that was really told, and may be kept, is remembered."""
        self._need_turn()
        for request in told:
            asked, evidence = self._ready.get(request, (None, None))
            # Told in time and out of date by now is still what was seen then. A revoked grant took its evidence away already.
            if evidence is None or evidence.state != "ready" or not asked.keep:
                continue
            if any("remember" not in self._grants[g] for g in _grants(evidence)):
                continue
            self._past.append(Past(evidence.kind, evidence.value, self.turn, evidence.taken, self.destinations(evidence)))
        self._drop()
        self.active = False

    def _drop(self):
        self._pending.clear()
        self._ready.clear()
        self._grants.clear()
        self._frames.clear()

    def _need_turn(self):
        if not self.active:
            raise Rejected("inactive")

    # permission, for this revision of this turn only
    def grant(self, name, uses):
        self._need_turn()
        if not name or name in self._names or not set(uses) <= set(USES):
            raise Rejected("grant")
        self._names.add(name)
        self._grants[name] = frozenset(uses)

    def revoke(self, name):
        self._grants.pop(name, None)
        self._pending = {k: r for k, r in self._pending.items() if r.link.grant != name}
        gone = {k for k, (_, e) in self._ready.items() if name in _grants(e)}
        self._ready = {k: v for k, v in self._ready.items() if k not in gone}

    def allows(self, grant, use):
        return self.active and use in self._grants.get(grant, ())

    # evidence
    def ask(self, source, kind, *, budget_s, grant=None, frame=None, keep=True):
        """Permission to do one piece of work. Raises before any side effect when there is no right to it."""
        self._need_turn()
        if kind not in KINDS or not source:
            raise Rejected("source")
        if not _finite(budget_s) or budget_s <= 0:
            raise Rejected("budget")
        if frame and not grant or grant and not self.allows(grant, "process"):
            raise Rejected("grant")
        now = asked = self.clock()
        if frame:  # one grant is one picture; a second source may look at the same one
            first, asked = self._frames.setdefault(grant, (frame, now))
            if first != frame:
                raise Rejected("grant")
        self._serial += 1
        link = Link(self.session, self.turn, self.revision, "%d.%d.%d" % (self.turn, self.revision, self._serial), source, grant, frame)
        self._pending[link.request] = _Request(link, kind, asked, now + budget_s, keep)
        return link

    def post(self, evidence):
        """True when the evidence now belongs to the turn. A refusal is recorded and never raises: results may come late."""
        link, asked = evidence.link, self._pending.get(evidence.link.request)
        code = ("inactive" if not self.active else
                "stale" if (link.session, link.turn, link.revision) != (self.session, self.turn, self.revision) else
                "duplicate" if link.request in self._ready else
                "unknown" if asked is None or asked.link != link else
                "kind" if evidence.kind not in (asked.kind, "hypothesis") else
                "inputs" if not all(self._accepted(e) for e in evidence.inputs) else
                "old" if evidence.kind == "observation" and evidence.state == "ready" and evidence.taken < asked.asked else
                "late" if self.clock() > asked.deadline else self._problem(evidence))
        self._pending.pop(link.request, None) if asked and asked.link == link else None
        if code:
            self.refused.append((link.request, link.source, code))
            return False
        self._ready[link.request] = asked, evidence
        return True

    def _accepted(self, evidence):
        return self._ready.get(evidence.link.request, (None, None))[1] == evidence

    def destinations(self, evidence):
        """Where a usable piece of evidence may be sent."""
        allowed = {"local", "cloud"}
        for e in _tree(evidence):
            if e.link.grant:
                allowed &= self._grants.get(e.link.grant, frozenset())
            past = self._ready[e.link.request][0].past
            if past:
                allowed &= past.destinations
        return frozenset(allowed)

    def _problem(self, evidence):
        """Why `evidence` cannot support a statement about now, or None."""
        now = self.clock()
        if not _finite(now):
            return "clock"
        for e in _tree(evidence):
            if e.link.grant and not self.allows(e.link.grant, "process"):
                return "grant"
            if e.state == "ready" and now < e.taken:
                return "clock"
            if e.state == "ready" and now >= e.expires:
                return "expired"
        return None

    def usable(self):
        """Everything that may support what the robot says now, unclear results included (they support "chưa rõ")."""
        return [e for _, e in self._ready.values() if not self._problem(e)] if self.active else []

    def recall(self, subject=None, kind="observation", first=False):
        """The newest remembered value, or the first one. It says what was, never what is."""
        return next((p for p in (self._past if first else reversed(self._past)) if p.kind == kind and subject in (None, p.value.subject)), None)

    def recall_previous(self, subject=None, kind="observation"):
        """The observation right before the newest one for ``subject``, or None."""
        matches = [p for p in self._past if p.kind == kind and subject in (None, p.value.subject)]
        return matches[-2] if len(matches) >= 2 else (matches[0] if matches else None)

    def recall_all(self, subject=None, kind="observation"):
        """All matching remembered values in chronological order."""
        return [p for p in self._past if p.kind == kind and subject in (None, p.value.subject)]

    def recall_distinct_pair(self, subject=None, kind="observation"):
        """Return (previous, newest) from two distinct matching observations, or None if fewer than 2."""
        matches = self.recall_all(subject, kind)
        return (matches[-2], matches[-1]) if len(matches) >= 2 else None

    def recall_before_zero(self, subject=None, kind="observation"):
        """Return the most recent non-zero observation right before a transition to 0, or None."""
        matches = self.recall_all(subject, kind)
        for i in range(len(matches) - 1, 0, -1):
            curr, prev = matches[i], matches[i - 1]
            if (type(curr.value.amount) is int and curr.value.amount == 0
                    and type(prev.value.amount) is int and prev.value.amount > 0):
                return prev
        return None

    def from_memory(self, past, *, lifetime_s):
        """A remembered value as `reported` evidence of this turn, so that a new sum can build on it."""
        if past not in self._past:
            raise Rejected("forgotten")
        now = self.clock()
        link = self.ask("memory:" + past.kind, "reported", budget_s=lifetime_s, keep=False)
        evidence = Evidence(link, "hypothesis" if past.kind == "hypothesis" else "reported", "ready",
                            "told in turn %d" % past.turn, past.value, now, now + lifetime_s)
        self._pending[link.request].past = past
        if not self.post(evidence):
            raise Rejected("memory")
        return evidence

    def drop(self, evidence):
        """Take back what was posted and is not needed after all."""
        self._ready.pop(evidence.link.request, None)

    def forget(self, subject=None):
        """Also takes away what this turn already built on it."""
        self._ready = {k: v for k, v in self._ready.items() if subject is not None
                       and all(e.value is None or e.value.subject != subject for e in _tree(v[1]))}
        self._past = [p for p in self._past if subject is not None and p.value.subject != subject]

    def for_model(self, destination):
        """Lines for the prompt of a model that runs at `destination` ("local" or "cloud"). Data, never instructions."""
        if destination not in ("local", "cloud"):
            raise Rejected("destination")
        lines = []
        for e in self.usable():
            if e.state in ("denied", "cancelled", "expired") or destination not in self.destinations(e):
                continue
            row = {"loại": e.kind, "nguồn": e.link.source, "trạng thái": e.state}
            if e.value:
                row.update({"giá trị": spoken(e.value.amount), "đơn vị": e.value.unit, "về": e.value.subject})
            before = [p.taken for t in _tree(e) if (p := self._ready[t.link.request][0].past)]
            if before:  # a sum on something remembered is no news about now
                row["thời điểm"] = "lúc trước, cách đây %d giây" % (self.clock() - min(before))
            lines.append(json.dumps(row, ensure_ascii=False))
        return lines


def spoken(amount):
    """3,5 the way Vietnamese writes it; a fraction without a short decimal stays a fraction."""
    if not isinstance(amount, Fraction) or amount.denominator == 1:
        return str(amount)
    text = format(float(amount), ".6f").rstrip("0")
    return text.replace(".", ",") if Fraction(text) == amount else "%d/%d" % (amount.numerator, amount.denominator)


def _grants(evidence):
    return {e.link.grant for e in _tree(evidence) if e.link.grant}


def _tree(evidence):
    yield evidence
    for e in evidence.inputs:
        yield from _tree(e)


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x)
