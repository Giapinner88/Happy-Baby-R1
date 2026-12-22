"""Accuracy and lookup time of knowledge.py on question files, with the RAG002 pilot as the baseline (KB002A).

    python knowledge_bench.py                                     # the development set
    python knowledge_bench.py knowledge/questions_check.json      # dev2

dev2 was the check set until it was run and read once. It is a second development set now and shows nothing about
unseen questions.

The sample events are fictional. The pilot's demo event is a draft, so it is approved in a temporary copy here only,
to compare the two stores on the same questions. Times are lookups on this host, not the time to any sound.
"""
from __future__ import annotations

import json
import math
import platform
import sys
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "rag002")]
from hybrid.evidence import Ledger  # noqa: E402
from hybrid.knowledge import DATA, Knowledge, Library  # noqa: E402
import rag  # noqa: E402  the pilot

DEMO = "demo-ta-sua"
START, NOW, END = ("2030-06-01T00:00:00+07:00", "2030-06-15T10:00:00+07:00", "2030-06-30T23:00:00+07:00")
TOOLS = ("perform_gesture", "find_and_point")
VERDICTS = ("right", "wrong_fact", "false_trigger", "missed")
REPEATS, WARM_UP = 200, 5
SET_NAMES = {"questions_dev.json": "dev", "questions_check.json": "dev2"}  # dev2 has been read: not unseen


def library():
    with tempfile.TemporaryDirectory() as folder:
        demo = json.loads((DATA / "events" / (DEMO + ".json")).read_text(encoding="utf-8"))
        demo.update(status="approved", starts=START, ends=END)
        (Path(folder) / "demo.json").write_text(json.dumps(demo, ensure_ascii=False), encoding="utf-8")
        return Library(events=(DATA / "samples", folder))


def outcome(evidence):
    if evidence is None:
        return None
    return evidence.link.source[3:].partition("@")[0] if evidence.state == "ready" else evidence.reason


def ask(store, item):
    """(outcome, nanoseconds of the one lookup being judged)."""
    ledger = Ledger("bench")
    knowledge = Knowledge(store, ledger, lambda: datetime.fromisoformat(NOW).timestamp())
    knowledge.activate(item["active"])
    tools = item.get("tools", TOOLS)
    if item["previous"]:
        ledger.begin()
        knowledge.ask(item["previous"], tools)
        ledger.close()
    ledger.begin()
    start = perf_counter_ns()
    evidence = knowledge.ask(item["question"], tools)
    return outcome(evidence), perf_counter_ns() - start


def ask_pilot(store, item):
    turn = rag.Turn("bench", "demo" if item["active"] else "off", 1, 10, 100, frozenset(item.get("tools", TOOLS)))
    if item["previous"] and store.lookup(item["previous"], turn).key in ("event", "organizers"):
        turn = replace(turn, topic="event")  # as the pilot's Session.finish does
    start = perf_counter_ns()
    key = store.lookup(item["question"], turn).key
    took = perf_counter_ns() - start
    if key in (None, "missing"):
        return key, took
    return ("general/" if key in ("gestures", "search") else DEMO + "/") + key, took


def verdict(expected, got):
    if got == expected or got == "missing" and str(expected).startswith("missing:"):  # the pilot names no topic
        return "right"
    if expected is None:
        return "false_trigger"
    spoke_a_fact = got is not None and "/" in got
    return "wrong_fact" if spoke_a_fact else "missed"


def judge(items, run):
    groups, failures = {}, []
    for item in items:
        got = run(item)[0]
        result = verdict(item["expected"], got)
        for name in (item["group"], "all"):
            row = groups.setdefault(name, dict.fromkeys(("items", *VERDICTS, "fact_where_null"), 0))
            row["items"] += 1
            row[result] += 1
            row["fact_where_null"] += result == "false_trigger" and "/" in got
        if result != "right":
            failures.append({"group": item["group"], "question": item["question"], "previous": item["previous"],
                             "active": item["active"], "expected": item["expected"], "got": got, "verdict": result})
    groups["all"] = groups.pop("all")
    return groups, failures


def timing(items, run):
    for _ in range(WARM_UP):
        for item in items:
            run(item)
    times = sorted(run(item)[1] / 1e6 for _ in range(REPEATS) for item in items)
    at = {name: round(times[math.ceil(share * len(times)) - 1], 4) for name, share in (("p50", .5), ("p95", .95))}
    return {**at, "max": round(times[-1], 4), "lookups": len(times)}


def table(title, groups):
    print("\n%s\n%-12s %5s %5s %11s %13s %6s %s" % (title, "group", "items", "right", "wrong_fact", "false_trigger",
                                                    "missed", "(fact where null)"))
    for name, row in groups.items():
        print("%-12s %5d %5d %11d %13d %6d %d" % (name, row["items"], row["right"], row["wrong_fact"],
                                                  row["false_trigger"], row["missed"], row["fact_where_null"]))


def main(path):
    items = json.loads(Path(path).read_text(encoding="utf-8"))
    store, pilot = library(), rag.Library()
    groups, failures = judge(items, lambda i: ask(store, i))
    # the pilot knows one event: the questions with that event alone, or with none switched on
    subset = [i for i in items if i["active"] in ([DEMO], [])]
    name = SET_NAMES.get(Path(path).name, Path(path).name)
    report = {"set": name, "file": Path(path).name, "python": platform.python_version(), "items": len(items),
              "groups": groups, "lookup_ms": timing(items, lambda i: ask(store, i)), "failures": failures}
    if subset:
        report["baseline"] = {
            "subset": len(subset), "expected_null": sum(i["expected"] is None for i in subset),
            "pilot": judge(subset, lambda i: ask_pilot(pilot, i))[0]["all"],
            "this_store": judge(subset, lambda i: ask(store, i))[0]["all"],
            "pilot_lookup_ms": timing(subset, lambda i: ask_pilot(pilot, i)),
            "this_store_lookup_ms": timing(subset, lambda i: ask(store, i))}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    table("%s, %d questions" % (name, len(items)), groups)
    print("lookup ms: %s" % report["lookup_ms"])
    if subset:
        base = report["baseline"]
        table("%s baseline on the %d questions of the pilot's event" % (name, base["subset"]),
              {"pilot": base["pilot"], "this store": base["this_store"]})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1] if len(sys.argv) > 1 else DATA / "questions_dev.json")
