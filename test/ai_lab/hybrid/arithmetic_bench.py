"""Offline benchmark of the sums and the claim check. CPU only, standard library only.

    python arithmetic_bench.py --set dev                      cases used while writing the code
    python arithmetic_bench.py --set dev2                     first held-out cases, since opened
    python arithmetic_bench.py --random 20000 --roundtrip     random expressions and write-then-read
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import sys
import time
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "sense002")]
from hybrid.arithmetic import MAX_CHARS, MAX_DENOMINATOR, MAX_VALUE, apply, solve  # noqa: E402
from hybrid.claim_check import check  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Link, Value  # noqa: E402
from hybrid.numbers_vi import read, write  # noqa: E402
from sense import calc  # noqa: E402  the SENSE002 pilot, the baseline

SUMS = ("right", "wrong_answer", "solved_leave_alone", "asked_needlessly", "missed")
PILOT_GROUPS = ("expression", "words", "leave")
NOW = 100.0


def load(name):
    return json.loads((HERE / "arithmetic_cases" / (name + ".json")).read_text(encoding="utf-8"))["cases"]


def files(which):
    return (which, "claims_" + which)


# ---- sums

def outcome(result):
    """(status, value or missing or reason, unit)."""
    if result is None:
        return "none", "", ""
    if result.refusal:
        return "refuse", result.refusal, ""
    if result.missing:
        return "ask", result.missing, ""
    return "solved", str(result.value), result.unit


def grade(expected, got):
    status, value, unit = expected
    if status == "none":
        return "right" if got[0] == "none" else "asked_needlessly" if got[0] == "ask" else "solved_leave_alone"
    if got == (status, value, unit):
        return "right"
    if got[0] in ("solved", "refuse", "impossible"):
        return "wrong_answer"
    return "asked_needlessly" if got[0] == "ask" and status != "ask" else "missed"


def pilot(text):
    value = calc(text)
    return ("none", "", "") if value is None else ("solved", str(Fraction(value)), "")


def follow_up(text, base):
    """The outcome of apply() on a sum that gave `base`, [amount, unit]."""
    ledger = Ledger("bench")
    ledger.begin()
    link = ledger.ask("arithmetic", "calculation", budget_s=1.0)
    now = ledger.clock()
    held = Evidence(link, "calculation", "ready", "base", Value(base[0], base[1], "bench"), now, now + 60)
    assert ledger.post(held)
    got = apply(ledger, held, text)
    if got is None:
        return "none", "", ""
    return ("impossible", got.reason, "") if got.state == "failed" else ("solved", str(got.value.amount), got.value.unit)


def score_sums(cases):
    """Counts per group for solve() and for the pilot, plus every case that solve() got wrong."""
    ours, base, failures = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter), []
    for group, text, status, value, unit, *rest in cases:
        expected, given = (status, value, unit), rest[0] if rest else {}  # {"now": [h, m]} or {"base": [amount, unit]}
        got = follow_up(text, given["base"]) if "base" in given else outcome(solve(text, now=given.get("now")))
        verdict = grade(expected, got)
        ours[group][verdict] += 1
        if verdict != "right":
            failures.append((verdict, group, text, "want %s" % (expected,), "got %s" % (got,)))
        if group in PILOT_GROUPS:
            base[group][grade(expected, pilot(text))] += 1
    return ours, base, failures


# ---- claims

def evidence(rows):
    """Evidence objects from the short rows of a claim case."""
    kinds = {"obs": "observation", "old": "observation", "rep": "reported", "hyp": "hypothesis",
             "calc": "calculation", "task": "task_status"}
    out = []
    for number, row in enumerate(rows):
        link = Link("bench", 1, 0, "1.0.%d" % number, "bench")
        if row[0] == "unclear":
            out.append(Evidence(link, "observation", "unclear", "hidden"))
            continue
        kind, amount, unit = row[:3]
        subject = row[3] if len(row) > 3 else "việc đang làm" if kind == "task" else "bench"
        if isinstance(amount, str) and "/" in amount:
            amount = Fraction(amount)
        taken = NOW - (10 if kind == "old" else 0.1)
        out.append(Evidence(link, kinds[kind], "ready", "case", Value(amount, unit, subject), taken,
                            taken + (1 if kind in ("old", "obs") else 60)))
    return out


def score_claims(cases):
    counts, failures = collections.Counter(), []
    for case in cases:
        problems = check(case["s"], evidence(case["ev"]), question=case["q"], now=NOW)
        codes = [p.code for p in problems]
        if case["fault"] is None:
            verdict = "good_blocked" if problems else "good_passed"
        else:
            verdict = "fault_found" if problems else "fault_missed"
            counts["named_as_expected"] += case["fault"] in codes
        counts[verdict] += 1
        if verdict in ("good_blocked", "fault_missed") or (case["fault"] and case["fault"] not in codes):
            failures.append((verdict, case["fault"], codes, case["q"], case["s"]))
    return counts, failures


# ---- time

def timed(calls, repeats):
    """P50, P95 and max in microseconds per call, after a warm-up pass."""
    for call in calls:
        call()
    spent = []
    for _ in range(repeats):
        for call in calls:
            start = time.perf_counter_ns()
            call()
            spent.append((time.perf_counter_ns() - start) / 1000)
    spent.sort()
    return "n=%d P50=%.1f us P95=%.1f us max=%.1f us" % (
        len(spent), spent[len(spent) // 2], spent[int(len(spent) * 0.95)], spent[-1])


# ---- random expressions against an independent evaluation

class Over(Exception):
    pass


class Exact:
    """A Fraction with the module's bounds. Python's own precedence evaluates it, not the module's parser."""

    def __init__(self, value):
        self.v = Fraction(value)
        if abs(self.v) > MAX_VALUE or self.v.denominator > MAX_DENOMINATOR:
            raise Over()

    def __add__(self, other):
        return Exact(self.v + other.v)

    def __sub__(self, other):
        return Exact(self.v - other.v)

    def __mul__(self, other):
        return Exact(self.v * other.v)

    def __truediv__(self, other):
        return Exact(self.v / other.v)


def operand(rng):
    value = Fraction(rng.choice((rng.randint(0, 12), rng.randint(0, 100), rng.randint(0, 100), rng.randint(0, 10000))))
    if rng.random() < 0.15:
        value += Fraction(rng.randint(1, 99), 100)
    negative = value and rng.random() < 0.1
    if rng.random() < 0.35 and value < 1000:
        text = write(value)
    elif value.denominator == 1:
        text = format(int(value), ",").replace(",", ".") if rng.random() < 0.2 else str(int(value))
    else:
        text = ("%.2f" % value).rstrip("0").replace(".", ",")
    if negative:
        value, text = -value, "âm " + text
    return text, "E('%s')" % value


def expression(rng, count, depth=0):
    parts, left = [], count
    while left:
        if depth < 2 and left >= 2 and rng.random() < 0.2:
            size = rng.randint(2, left)
            text, code = expression(rng, size, depth + 1)
            opening, closing = rng.choice((("(", ")"), ("mở ngoặc", "đóng ngoặc")))
            parts.append(("%s %s %s" % (opening, text, closing), "(%s)" % code))
            left -= size
        else:
            parts.append(operand(rng))
            left -= 1
    text, code = parts[0]
    for more_text, more_code in parts[1:]:
        sign, words = rng.choice((("+", ("+", "cộng", "cộng với")), ("-", ("-", "trừ", "trừ đi")),
                                  ("*", ("*", "nhân", "x", "×", "nhân với")), ("/", ("/", "chia", ":", "chia cho"))))
        text, code = "%s %s %s" % (text, rng.choice(words), more_text), "%s %s %s" % (code, sign, more_code)
    return text, code


def random_check(count, seed):
    rng, tally, bad = random.Random(seed), collections.Counter(), []
    while sum(tally.values()) < count:
        size = rng.randint(2, 6)
        text, code = expression(rng, size)
        text = rng.choice(("", "tính giúp mình ", "cho mình hỏi ", "bạn ơi ")) + text + rng.choice(
            ("", " bằng mấy?", " là bao nhiêu", " bằng bao nhiêu vậy bạn"))
        if len(text) > MAX_CHARS:
            continue
        try:
            expected = ("solved", eval(code, {"E": Exact}).v)  # our own generated code, never user text
        except ZeroDivisionError:
            expected = ("refuse", None)
        except Over:
            expected = ("none", None)
        result = solve(text)
        got = ("none", None) if result is None else ("refuse", None) if result.refusal else (
            ("solved", Fraction(result.value)) if result.value is not None else ("ask", None))
        tally[expected[0] + ("_agree" if got == expected else "_DIFFER")] += 1
        if got != expected:
            bad.append((text, code, got))
    return tally, bad


def roundtrip():
    bad = [n for n in range(-10000, 1000001) if read(write(n)) != n]
    rng = random.Random(7)
    decimals = [Fraction(rng.randint(-10**7, 10**7), 10 ** rng.randint(1, 4)) for _ in range(20000)]
    bad += [d for d in decimals if read(write(d)) != d]
    large = [rng.randint(10**6, 10**12 - 1) for _ in range(20000)]
    bad += [n for n in large if read(write(n)) != n]
    return 1010001, len(decimals), len(large), bad


def table(title, rows):
    print("\n" + title)
    print("%-12s %5s " % ("group", "n") + " ".join("%18s" % name for name in SUMS))
    total = collections.Counter()
    for group, counts in list(rows.items()) + [("TOTAL", None)]:
        counts = total if counts is None else counts
        if group != "TOTAL":
            total.update(counts)
        print("%-12s %5d " % (group, sum(counts.values())) + " ".join("%18d" % counts[name] for name in SUMS))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", help="dev, dev2 or another pair of files in arithmetic_cases/")
    parser.add_argument("--show", action="store_true", help="print the failed cases")
    parser.add_argument("--random", type=int, default=0)
    parser.add_argument("--seed", type=int, default=20261222)
    parser.add_argument("--roundtrip", action="store_true")
    args = parser.parse_args()
    if args.set:
        sums_file, claims_file = files(args.set)
        cases, claims = load(sums_file), load(claims_file)
        ours, base, failures = score_sums(cases)
        table("solve() on %s.json" % sums_file, ours)
        table("pilot calc() on the same expression and leave-alone cases", base)
        counts, claim_failures = score_claims(claims)
        faults = counts["fault_found"] + counts["fault_missed"]
        good = counts["good_passed"] + counts["good_blocked"]
        print("\ncheck() on %s.json: n=%d" % (claims_file, len(claims)))
        print("faults found %d/%d, faults missed %d, code as expected %d, good sentences blocked %d/%d" % (
            counts["fault_found"], faults, counts["fault_missed"], counts["named_as_expected"],
            counts["good_blocked"], good))
        print("\nsolve: " + timed([lambda t=c[1]: solve(t) for c in cases], 200))
        prepared = [(c["s"], evidence(c["ev"]), c["q"]) for c in claims]
        print("check: " + timed([lambda s=s, e=e, q=q: check(s, e, question=q, now=NOW) for s, e, q in prepared], 200))
        if args.show:
            for row in failures + claim_failures:
                print(*row, sep=" | ")
    if args.random:
        tally, bad = random_check(args.random, args.seed)
        print("\nrandom expressions n=%d seed=%d: %s" % (args.random, args.seed, dict(sorted(tally.items()))))
        for row in bad[:10]:
            print(*row, sep=" | ")
    if args.roundtrip:
        whole, decimals, large, bad = roundtrip()
        print("\nwrite-then-read: %d integers -10000..1000000, %d decimals, %d large integers, failures %d %s" % (
            whole, decimals, large, len(bad), bad[:5]))


if __name__ == "__main__":
    main()
