"""Trace marks and the own-time arithmetic of the speed lab. Real monotonic clock, no product imports."""
import json
import math
import os
import random
import statistics
import threading
import time
from collections import deque
from typing import NamedTuple

EDGES = ("begin", "end", "point")
SAMPLE = "sample"  # begin/end marks of this stage delimit one measured sample
TRACE_ENV = "HB_SPEED_TRACE"  # optional JSONL file every process appends its marks to


class Span(NamedTuple):
    start_ns: int
    end_ns: int
    provider: bool = False
    device: bool = False
    stage: str = ""
    status: str = "ok"


class Recorder:
    def __init__(self, clock=time.monotonic_ns, path=None):
        self.clock, self.path, self._events, self._lock = clock, path, [], threading.Lock()

    def mark(self, trace_id, stage, edge, *, provider=False, device=False, task_id=None, turn_id=None,
             view_id=None, status=None, span=None, **fields):
        if not isinstance(trace_id, str) or not trace_id or not isinstance(stage, str) or not stage:
            raise ValueError("trace_id and stage must be non-empty strings")
        if edge not in EDGES:
            raise ValueError("edge must be one of %s" % (EDGES,))
        event = {"trace_id": trace_id, "task_id": task_id, "turn_id": turn_id, "view_id": view_id, "stage": stage,
                 "edge": edge, "monotonic_ns": self.clock(), "pid": os.getpid(), "provider": bool(provider),
                 "device": bool(device), "status": status, "span": span}
        if fields:
            event["fields"] = fields
        with self._lock:
            self._events.append(event)
        path = self.path or os.environ.get(TRACE_ENV)
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, sort_keys=True) + "\n")  # one write: appends do not interleave
        return event

    def events(self, trace_id=None):
        with self._lock:
            return [dict(e) for e in self._events if trace_id is None or e["trace_id"] == trace_id]

    def clear(self):
        with self._lock:
            self._events.clear()


RECORDER = Recorder()


def mark(trace_id, stage, edge, *, provider=False, **fields):
    """Record one event. `provider=True` marks time spent in a fake provider; `device=True` fake hardware."""
    return RECORDER.mark(trace_id, stage, edge, provider=provider, **fields)


def load_events(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def spans_from_events(events):
    """Pair begin/end events into spans. Anything unpaired is returned in `bad`, never repaired."""
    spans, bad, opened = [], [], {}
    order = {"begin": 0, "end": 1}
    ordered = sorted((e for e in events if e["edge"] != "point"), key=lambda e: (e["monotonic_ns"], order[e["edge"]]))
    for event in ordered:
        key = (event["trace_id"], event["stage"], event.get("span"), event["provider"], event["device"])
        if event["edge"] == "begin":
            opened.setdefault(key, deque()).append(event)
        elif opened.get(key):
            begin = opened[key].popleft()
            spans.append(Span(begin["monotonic_ns"], event["monotonic_ns"], event["provider"], event["device"],
                              event["stage"], event.get("status") or begin.get("status") or "ok"))
        else:
            bad.append({"reason": "missing_begin", "stage": event["stage"], "trace_id": event["trace_id"]})
    for queue in opened.values():
        bad.extend({"reason": "missing_end", "stage": e["stage"], "trace_id": e["trace_id"]} for e in queue)
    return spans, bad


def _span(item):
    if isinstance(item, Span):
        return item
    if isinstance(item, dict):
        return Span(**item)
    return Span(*item)


def union_ns(intervals, lo, hi):
    """Length of the union of the intervals clipped to [lo, hi]; overlaps are counted once."""
    clipped = sorted((max(a, lo), min(b, hi)) for a, b in intervals if min(b, hi) > max(a, lo))
    total, reach = 0, None
    for a, b in clipped:
        if reach is None or a > reach:
            total, reach = total + (b - a), b
        elif b > reach:
            total, reach = total + (b - reach), b
    return total


def summarize(spans, start_ns, end_ns):
    """total, fake provider (union), own = total - provider, device outside provider, software = own - device."""
    if end_ns < start_ns:
        raise ValueError("end_ns before start_ns")
    spans = [_span(s) for s in spans]
    provider = [(s.start_ns, s.end_ns) for s in spans if s.provider]
    device = [(s.start_ns, s.end_ns) for s in spans if s.device]
    total = end_ns - start_ns
    provider_ns = union_ns(provider, start_ns, end_ns)
    both_ns = union_ns(provider + device, start_ns, end_ns)
    return {"total_ms": total / 1e6, "fake_provider_ms": provider_ns / 1e6, "own_ms": (total - provider_ns) / 1e6,
            "device_ms": (both_ns - provider_ns) / 1e6, "software_ms": (total - both_ns) / 1e6,
            "provider_spans": sum(1 for s in spans if s.provider)}


def summarize_trace(events, trace_id):
    """One sample. Missing sample or span marks make it invalid with null numbers, never a configured delay."""
    events = [e for e in events if e["trace_id"] == trace_id]
    spans, bad = spans_from_events(events)
    window = [s for s in spans if s.stage == SAMPLE and not s.provider and not s.device]
    if len(window) != 1:
        bad.append({"reason": "sample_window", "count": len(window), "trace_id": trace_id})
    if bad:
        return {"valid": False, "bad": bad, "total_ms": None, "fake_provider_ms": None, "own_ms": None,
                "device_ms": None, "software_ms": None, "provider_spans": None}
    return {"valid": True, "bad": [], **summarize(spans, window[0].start_ns, window[0].end_ns)}


def percentile(values, p):
    """Rank method of 03_BENCHMARK_PROTOCOL: index ceil(p*n), counted from 1."""
    ordered = sorted(values)
    return ordered[max(1, math.ceil(p * len(ordered))) - 1] if ordered else None


def describe(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0, "p50": None, "p95": None, "min": None, "max": None}
    return {"n": len(values), "p50": round(statistics.median(values), 3), "p95": round(percentile(values, 0.95), 3),
            "min": round(min(values), 3), "max": round(max(values), 3)}


def pair_orders(seed, pairs, variants):
    """Fixed-seed order of the variants inside every pair, so A/B drift is spread over both."""
    rng = random.Random(seed)
    return [rng.sample(list(variants), len(variants)) for _ in range(pairs)]


def format_table(rows):
    if not rows:
        return ""
    columns = list(rows[0])
    cells = [[str(row.get(c, "")) for c in columns] for row in rows]
    widths = [max(len(c), *(len(r[i]) for r in cells)) for i, c in enumerate(columns)]
    line = lambda items: "  ".join(item.ljust(w) for item, w in zip(items, widths)).rstrip()
    return "\n".join([line(columns), line(["-" * w for w in widths])] + [line(r) for r in cells])
