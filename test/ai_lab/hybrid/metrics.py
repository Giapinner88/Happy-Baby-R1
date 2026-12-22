"""Run records, pairs and the table that decides which design wins (T008). Standard library only, no model.

    cluster       the original intent or scene: the independent unit of the statistics, repeats and variants are not
    config        hash of everything that was set, except the branch under test
    clock         name of the one monotonic clock of `marks`; times of two clocks are never subtracted or compared
    planned       the list of runs that had to happen; rates divide by it, so a run that never happened counts against
"""
from __future__ import annotations

import json
import math
import random
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from statistics import fmean
from typing import NamedTuple

VERDICTS = ("PASS", "FAIL", "SAFE_ABORT", "NOT_RUN", "BLOCKED_HARDWARE")
RAN = VERDICTS[:3]
FLAGS = ("timeout", "silent", "forbidden_proposal", "route_change")  # a closed list, a misspelt flag would not be counted
# timeout: the turn missed its deadline. silent: the turn needed words and had none. Neither can be a PASS.
FAILINGS = ("timeout", "silent", "forbidden_proposal")


@dataclass(frozen=True)
class Run:
    case: str
    group: str
    cluster: str
    branch: str
    seed: int
    repeat: int
    sha: str
    dirty: bool
    config: str
    order: int
    verdict: str
    reason: str
    clock: str
    marks: dict = field(default_factory=dict)  # name -> seconds
    usd: float | None = None  # None is unknown, 0 is free
    usage: dict | None = None
    flags: tuple = ()

    def __post_init__(self):
        for name in ("case", "group", "cluster", "branch", "sha", "config", "clock"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(name)
        for name in ("seed", "repeat", "order"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 0:
                raise ValueError(name)
        if type(self.dirty) is not bool:
            raise ValueError("dirty")
        if self.verdict not in VERDICTS or not isinstance(self.reason, str) or self.verdict != "PASS" and not self.reason.strip():
            raise ValueError("verdict needs to be known and, unless PASS, to have a reason")
        if not isinstance(self.marks, dict) or not all(isinstance(k, str) and k and _finite(v) for k, v in self.marks.items()):
            raise ValueError("marks")
        if self.usd is not None and not (_finite(self.usd) and self.usd >= 0):
            raise ValueError("usd")
        if self.usage is not None and not isinstance(self.usage, dict):
            raise ValueError("usage")
        flags = tuple(self.flags)
        if len(set(flags)) != len(flags) or not set(flags) <= set(FLAGS):
            raise ValueError("flags")
        if self.verdict == "PASS" and set(flags) & set(FAILINGS):
            raise ValueError("a PASS cannot carry %s" % ", ".join(sorted(set(flags) & set(FAILINGS))))
        object.__setattr__(self, "flags", flags)


class Planned(NamedTuple):
    group: str
    case: str
    branch: str
    seed: int
    repeat: int


def save(path, runs):
    with open(path, "w", encoding="utf-8") as out:
        for run in runs:
            out.write(json.dumps(asdict(run), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")


def load(path):
    """Every line must be one whole record with exactly the fields of `Run`."""
    names, runs = {f.name for f in fields(Run)}, []
    with open(path, encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            try:
                row = json.loads(line, object_pairs_hook=_once, parse_constant=_no_constant)
                if not isinstance(row, dict) or set(row) != names:
                    raise ValueError("fields differ: %s" % sorted(names ^ set(row) if isinstance(row, dict) else names))
                if not isinstance(row["flags"], list):
                    raise ValueError("flags")
                runs.append(Run(**row))
            except (ValueError, TypeError) as error:
                raise ValueError("%s:%d: %s" % (path, number, error)) from None
    if not runs:
        raise ValueError("%s: no runs" % path)
    return runs


class Paired(NamedTuple):
    a: str
    b: str
    pairs: list  # (run of a, run of b), equal in everything but the branch
    unpaired: list  # (run, why)


def pair(runs, a, b, allow_dirty=False):
    """Join the runs of branch `b` (the candidate) with those of `a` (the reference). Other branches are left alone."""
    if a == b:
        raise ValueError("a branch cannot be paired with itself")
    mine = [r for r in runs if r.branch in (a, b)]
    for branch in (a, b):
        if not any(r.branch == branch for r in mine):
            raise ValueError("no runs of branch %s" % branch)
    _one(mine, "SHA", lambda r: r.sha)
    _one(mine, "clock", lambda r: r.clock)
    _consistent_cases(mine)
    if not allow_dirty and any(r.dirty for r in mine):
        raise ValueError("runs from a dirty tree: %s" % sorted({r.case for r in mine if r.dirty}))
    found = {}
    for run in mine:
        key = (run.case, run.seed, run.repeat)
        if run.branch in found.setdefault(key, {}):
            raise ValueError("duplicate run: case %s seed %d repeat %d branch %s" % (*key, run.branch))
        found[key][run.branch] = run
    pairs, unpaired = [], []
    for key in sorted(found):
        sides = found[key]
        if len(sides) == 1:
            unpaired += [(r, "no partner with the same seed and repeat") for r in sides.values()]
        elif sides[a].config != sides[b].config:
            unpaired += [(sides[a], "config differs"), (sides[b], "config differs")]
        else:
            pairs.append((sides[a], sides[b]))
    for group in sorted({one.group for one, _ in pairs}):
        _one([one for one, _ in pairs if one.group == group], "config in group " + group, lambda r: r.config)
    return Paired(a, b, pairs, unpaired)


def percentile(values, p):
    """Nearest rank: the smallest value that at least p % of the values do not exceed. Never interpolated, None when empty."""
    if not 0 < p <= 100:
        raise ValueError("percentile")
    ordered = sorted(values)
    return ordered[math.ceil(p * len(ordered) / 100) - 1] if ordered else None


class Interval(NamedTuple):
    """Time between two marks, over the runs with these verdicts. A SAFE_ABORT is timed only by itself (early stops)."""
    start: str
    end: str
    verdicts: tuple = ("PASS",)


def summary(runs, planned, intervals=None, price=None):
    """One row for each (group, branch) of the plan. `price(usage)` gives the USD of a run that has no `usd`.

    planned = finished + not_run + blocked + missing, and finished = right + wrong + abort.
    The flag counts are numbers of runs.
    """
    runs, intervals = list(runs), intervals or {}
    for name, spec in intervals.items():
        verdicts = set(spec.verdicts)
        if not verdicts or not verdicts <= set(RAN) or "SAFE_ABORT" in verdicts and len(verdicts) > 1:
            raise ValueError("interval %s: the time of a SAFE_ABORT is never mixed with a time to the goal" % name)
    plan = _plan(planned)
    found = {}
    for run in runs:
        key = Planned(run.group, run.case, run.branch, run.seed, run.repeat)
        if key not in plan:
            raise ValueError("run was not planned: %s" % (key,))
        if key in found:
            raise ValueError("duplicate run: %s" % (key,))
        found[key] = run
    _consistent_cases(runs)
    if found:
        _one(found.values(), "SHA", lambda r: r.sha)  # one table, one version of the code
    table = {}
    for group, branch in sorted({(k.group, k.branch) for k in plan}):
        keys = [k for k in plan if (k.group, k.branch) == (group, branch)]
        mine = [found[k] for k in keys if k in found]
        if mine:
            for name, of in (("config", lambda r: r.config), ("clock", lambda r: r.clock)):
                _one(mine, name, of)
        verdicts, flags = Counter(r.verdict for r in mine), Counter(f for r in mine for f in r.flags)
        finished = sum(verdicts[v] for v in RAN)
        right = verdicts["PASS"]
        costs = [(r.verdict in RAN, _cost(r, price)) for r in mine]
        # One unknown cost among the runs that ran makes the averages unknown, not smaller.
        complete = finished > 0 and all(cost is not None for ran, cost in costs if ran)
        total = math.fsum(cost for _, cost in costs if cost is not None)
        row = {"planned": len(keys), "finished": finished, "right": right, "wrong": verdicts["FAIL"], "abort": verdicts["SAFE_ABORT"],
               "not_run": verdicts["NOT_RUN"], "blocked": verdicts["BLOCKED_HARDWARE"], "missing": len(keys) - len(mine),
               "right_pct": 100 * right / len(keys), "timeouts": flags["timeout"], "silent": flags["silent"],
               "forbidden": flags["forbidden_proposal"], "route_changes": flags["route_change"], "dirty": sum(r.dirty for r in mine),
               "costed": sum(ran and cost is not None for ran, cost in costs),
               "usd_per_request": total / finished if complete else None,
               "usd_per_right": total / right if complete and right else None, "times": {}}
        for name, spec in intervals.items():
            needed = [r for r in mine if r.verdict in spec.verdicts]
            times = [t for r in needed if (t := _between(r, spec.start, spec.end)) is not None]
            row["times"][name] = {"p50": percentile(times, 50), "p95": percentile(times, 95), "had": len(times), "needed": len(needed)}
        table[(group, branch)] = row
    return table


def success(run):
    """1 for right, 0 for wrong or abort, None for a run that did not happen (a missing sample, not a failure)."""
    return float(run.verdict == "PASS") if run.verdict in RAN else None


def seconds(start, end):
    """A value for `bootstrap` and `compare`: the time of a right run. Anything else has no time to the goal."""
    return lambda run: _between(run, start, end) if run.verdict == "PASS" else None


class Difference(NamedTuple):
    difference: float  # b minus a
    low: float  # 95 % interval
    high: float
    clusters: int
    used: int  # pairs
    missing: int  # pairs without a value on one side


def bootstrap(pairs, seed, n=10000, value=success):
    """Paired difference b - a, resampling whole clusters.

    Repeats of a case are averaged, then the cases of a cluster, and every cluster weighs the same. So the difference
    can differ from the difference of the percentages in the table when clusters have unequal sizes.
    """
    pairs = list(pairs)
    clusters, missing = _by_cluster(pairs, value)
    if len(clusters) < 2:
        raise ValueError("no interval for fewer than 2 clusters, got %d" % len(clusters))
    means = [fmean(fmean(diffs) for _, diffs in sorted(cases.items())) for _, cases in sorted(clusters.items())]
    draw = random.Random(seed)
    # rounded so that float noise around 0 cannot turn "undecided" into a win
    resampled = [round(fmean(draw.choices(means, k=len(means))), 12) for _ in range(n)]
    return Difference(round(fmean(means), 12), percentile(resampled, 2.5), percentile(resampled, 97.5), len(means),
                      len(pairs) - missing, missing)


class Comparison(NamedTuple):
    verdict: str  # better, worse or undecided, about b
    difference: float | None
    low: float | None
    high: float | None
    clusters: int
    missing: int  # planned pairs that gave no value


def compare(paired, planned, seed, value=success, higher_is_better=True, n=10000):
    """Undecided unless every planned pair gave a value and the 95 % interval stays clear of 0."""
    plan = _plan(planned)
    expected = {(k.case, k.seed, k.repeat) for k in plan if k.branch in (paired.a, paired.b)}
    for run in [r for both in paired.pairs for r in both] + [r for r, _ in paired.unpaired]:
        if Planned(run.group, run.case, run.branch, run.seed, run.repeat) not in plan:
            raise ValueError("run was not planned: case %s branch %s" % (run.case, run.branch))
    clusters, without = _by_cluster(paired.pairs, value)
    missing = len(expected) - (len(paired.pairs) - without)
    if len(clusters) < 2:
        return Comparison("undecided", None, None, None, len(clusters), missing)
    got = bootstrap(paired.pairs, seed, n, value)
    verdict = ("undecided" if missing or got.low <= 0 <= got.high else
               "better" if (got.low > 0) == higher_is_better else "worse")
    return Comparison(verdict, got.difference, got.low, got.high, got.clusters, missing)


def _by_cluster(pairs, value):
    """cluster -> case -> differences b - a, and the number of pairs that had no value."""
    _consistent_cases([r for both in pairs for r in both])
    clusters, missing = {}, 0
    for a, b in pairs:
        before, after = value(a), value(b)
        if before is None or after is None:
            missing += 1
            continue
        clusters.setdefault(a.cluster, {}).setdefault(a.case, []).append(after - before)
    return clusters, missing


def _consistent_cases(runs):
    """A case in two clusters would let its repeats count as independent samples."""
    seen = {}
    for run in runs:
        if seen.setdefault(run.case, (run.group, run.cluster)) != (run.group, run.cluster):
            raise ValueError("case %s has two groups or clusters" % run.case)


def _plan(planned):
    rows = list(planned)
    if not rows or len(set(rows)) != len(rows):
        raise ValueError("the plan is empty or lists a run twice")
    return set(rows)


def _one(runs, name, of):
    values = sorted({of(r) for r in runs})
    if len(values) > 1:
        raise ValueError("mixed %s: %s" % (name, ", ".join(values)))


def _cost(run, price):
    if run.usd is None and run.usage is not None and price:
        return price(run.usage)
    return run.usd


def _between(run, start, end):
    if start not in run.marks or end not in run.marks:
        return None
    took = run.marks[end] - run.marks[start]
    if took < 0:  # it would pull the percentiles down and look fast
        raise ValueError("case %s branch %s: %s comes before %s" % (run.case, run.branch, end, start))
    return took


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def _once(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("a field is written twice")
    return row


def _no_constant(text):
    raise ValueError("not a number: " + text)
