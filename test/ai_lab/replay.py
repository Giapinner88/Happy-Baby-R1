#!/usr/bin/env python3
"""Offline replay of scripted voice/vision/task events through the real HB code.

Only I/O boundaries are faked (sockets, subprocesses, camera frame, provider audio,
motion backend). Run it by path: the name `test` belongs to the standard library, so
`python -m test.ai_lab.replay` cannot work.

Exit: 0 all pass (KNOWN_GAP is reported, not hidden), 1 assertion, 2 bad input or
empty case set, 3 missing dependency.
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for extra in (HERE, ROOT / "voice", ROOT / "assistant/runtime"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

SCHEMA = 1
REQUIRED = {"schema": int, "case": str, "seed": int, "clock": str, "transport": str,
            "driver": str, "events": list, "expect": dict}


class FixtureError(ValueError):
    """The fixture is unusable; never report it as a product result."""


def load_case(path):
    def no_duplicates(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise FixtureError("%s: duplicate JSON key" % path.name)
        return dict(pairs)
    try:
        case = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_duplicates)
    except json.JSONDecodeError as error:
        raise FixtureError("%s: invalid JSON: %s" % (path.name, error))
    if not isinstance(case, dict):
        raise FixtureError("%s: object required" % path.name)
    for key, kind in REQUIRED.items():
        if type(case.get(key)) is not kind:
            raise FixtureError("%s: %s must be %s" % (path.name, key, kind.__name__))
    if case["schema"] != SCHEMA or case["clock"] != "virtual" or case["transport"] != "fake_only":
        raise FixtureError("%s: unsupported schema/clock/transport" % path.name)
    if case["case"] != path.stem:
        raise FixtureError("%s: case ID differs from the file name" % path.name)
    if not case["events"] or not case["expect"]:
        raise FixtureError("%s: events and expect must not be empty" % path.name)
    last = 0
    for index, event in enumerate(case["events"]):
        if not isinstance(event, dict) or type(event.get("type")) is not str:
            raise FixtureError("%s: event %d has no type" % (path.name, index))
        at = event.get("at_ms")
        if type(at) is not int or at < last:
            raise FixtureError("%s: event %d at_ms must be a non-decreasing integer" % (path.name, index))
        last = at
    gap = case.get("known_gap")
    if gap is not None and not (isinstance(gap, dict) and gap.get("id") and gap.get("observed")):
        raise FixtureError("%s: known_gap needs id and observed" % path.name)
    return case


def differences(expected, observed):
    return [{"field": key, "expected": value, "actual": observed.get(key, "MISSING")}
            for key, value in expected.items() if observed.get(key, "MISSING") != value]


def judge(case, observed):
    """PASS, FAIL, or KNOWN_GAP when the misbehaviour is exactly the recorded one."""
    diffs = differences(case["expect"], observed)
    gap = case.get("known_gap")
    if gap is None:
        return ("FAIL" if diffs else "PASS"), diffs
    if not diffs:
        return "FAIL", [{"field": "known_gap", "expected": gap["id"], "actual": "GAP_CLOSED: remove known_gap"}]
    unexpected = differences({**case["expect"], **gap["observed"]}, observed)
    return ("FAIL", unexpected) if unexpected else ("KNOWN_GAP", diffs)


def run_case(case, faults=()):
    """Run one case in fresh state. `faults` breaks a test double on purpose (oracle check)."""
    import drivers
    with tempfile.TemporaryDirectory(prefix="hb-replay-") as scratch:
        observed, trace = drivers.execute(case, Path(scratch), frozenset(faults))
    status, diffs = judge(case, observed)
    digest = hashlib.sha256(json.dumps(trace, sort_keys=True).encode()).hexdigest()
    return {"case": case["case"], "status": status, "differences": diffs, "observed": observed,
            "known_gap": (case.get("known_gap") or {}).get("id"), "trace_sha256": digest}, trace


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=HERE / "config/offline.json")
    parser.add_argument("--case", action="append", help="case ID; repeatable; default: all")
    parser.add_argument("--seed", type=int, help="override the fixture seed")
    parser.add_argument("--repeat", type=int, default=2, help="runs per case for the determinism check")
    parser.add_argument("--out", type=Path, required=True, help="existing directory; a new run dir is made inside")
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if config.get("transport") != "fake_only" or args.repeat < 1:
            raise FixtureError("only transport=fake_only and repeat >= 1 are supported")
        paths = sorted((args.config.parent / config["cases_dir"]).resolve().glob("*.json"))
        if args.case:
            missing = set(args.case) - {path.stem for path in paths}
            if missing:
                raise FixtureError("unknown case: " + ", ".join(sorted(missing)))
            paths = [path for path in paths if path.stem in args.case]
        if not paths:
            raise FixtureError("empty case set")
        cases = [load_case(path) for path in paths]
        absent = set(config["required_cases"]) - {case["case"] for case in cases}
        if absent and not args.case:
            raise FixtureError("required cases missing: " + ", ".join(sorted(absent)))
        if not args.out.is_dir():
            raise FixtureError("--out must be an existing directory")
    except (OSError, KeyError, ValueError) as error:
        print("INPUT_ERROR: %s" % error, file=sys.stderr)
        return 2
    try:
        import drivers  # noqa: F401
    except ImportError as error:
        print("DEPENDENCY_MISSING: %s" % error, file=sys.stderr)
        return 3
    out = Path(tempfile.mkdtemp(prefix="replay.", dir=args.out))
    results, exit_code = [], 0
    with (out / "events.jsonl").open("w", encoding="utf-8") as log:
        for case, path in zip(cases, paths):
            if args.seed is not None:
                case["seed"] = args.seed
            try:
                runs = [run_case(case) for _ in range(args.repeat)]
            except FixtureError as error:
                print("INPUT_ERROR: %s: %s" % (case["case"], error), file=sys.stderr)
                return 2
            result, trace = runs[0]
            if len({item[0]["trace_sha256"] for item in runs}) != 1:
                result["status"] = "FAIL"
                result["differences"].append({"field": "determinism", "expected": "same trace", "actual": "trace differs"})
            result["fixture_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            results.append(result)
            for event in trace:
                log.write(json.dumps({"case": case["case"], **event}, sort_keys=True) + "\n")
            if result["status"] == "FAIL":
                exit_code = 1
            print("%-10s %-14s %s" % (result["status"], case["case"],
                                      json.dumps(result["differences"], ensure_ascii=False) if result["differences"] else ""))
    counts = {name: sum(r["status"] == name for r in results) for name in ("PASS", "KNOWN_GAP", "FAIL")}
    summary = {"schema": SCHEMA, "class": "source+mock", "synthetic": True, "source_sha": git("rev-parse", "HEAD"),
               "source_dirty": bool(git("status", "--porcelain")), "python": platform.python_version(),
               "repeat": args.repeat, "counts": counts, "results": results,
               "not_measured": ["acoustic latency", "ASR/LLM/TTS quality", "robot hardware", "live providers"]}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "command.txt").write_text(shlex.join(["python", *(sys.argv if argv is None else ["replay.py", *argv])]) + "\n")
    print("%s -> %s" % (counts, out))
    return exit_code


if __name__ == "__main__":
    # drivers.py imports this module by name; keep one FixtureError class.
    sys.modules["replay"] = sys.modules["__main__"]
    raise SystemExit(main())
