"""The counting policies against the SENSE002 pilot on the public pictures (T035, G2 and G4). CPU only, offline.

    python -m hybrid.vision_bench accuracy DATA WEIGHTS SALT OUT            dev pictures
    python -m hybrid.vision_bench accuracy DATA WEIGHTS SALT OUT CONFIG     sealed, once, for the frozen CONFIG
    python -m hybrid.vision_bench timing   DATA WEIGHTS                     per stage, dev pictures
    python -m hybrid.vision_bench memory   WEIGHTS                          per model, each in a fresh process

WEIGHTS holds yolo.onnx and pose.onnx, the two hand models of assistant/models/hands and, to look for people first as on the robot, yoloe.onnx
with yoloe.classes.json. SALT is the file of vision_split.py. Results stay outside Git, in OUT.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

from . import metrics, splits, vision_split
from . import counting, hand_model, perception as P

ALONE_KEEP = .4  # the best threshold of the detector without a witness on dev, so that the comparison is fair to it
DEFAULT = {"people": "on_doubt+hand", "fingers": "robot"}  # what perception.py does
BRANCHES = {"people": ("pilot", "alone", "on_doubt", "always", "on_doubt+hand", "always+hand"),
            "fingers": ("pilot", "single", "robot")}
STAGES = ("prepare", "detect", "pose", "hands")


def _weights(folder):
    return Path(folder) / "yolo.onnx", Path(folder) / "pose.onnx"


def _single(hands, size):
    """One look at the whole picture, no second witness."""
    return P.judge_shown([(hand, *[sum(P.raised(hand.points))] * 2) for hand in hands], [], [], size)


def config_of(weights):
    """A hash of everything that decides an answer."""
    seen = hashlib.sha256()
    core = Path(counting.__file__).parent
    models = [Path(weights) / name for name in (hand_model.PALM, hand_model.LANDMARK, "yoloe.onnx")]
    for path in (Path(P.__file__), Path(__file__), *(core / name for name in ("counting.py", "hand_model.py", "people.py")), *_weights(weights),
                 *filter(Path.exists, models)):
        seen.update(path.read_bytes())
    for name in ("onnxruntime", "numpy", "pillow"):
        seen.update(("%s=%s" % (name, importlib.metadata.version(name))).encode())
    return seen.hexdigest()[:16]


def category(expected, got):
    if expected is None:
        return "right" if got is None else "answered"
    return "asked" if got is None else "right" if got == expected else "wrong_number"


def readings(models, kind, frame):
    """branch -> (reading, seconds). The new policies look at the outputs of one set of model runs on one frame."""
    ms, out = {}, {}
    size = (frame.shape[1], frame.shape[0])
    if kind == "people":
        tensor, size, place = P._timed(ms, "prepare", models.prepare, frame)
        boxes = P._timed(ms, "detect", models.boxes, tensor, size, place)
        poses = P._timed(ms, "pose", models.poses, tensor, size, place)
        hands = P._timed(ms, "hands", models.hands, P.picture(frame))
        base, pose = ms["prepare"] + ms["detect"], ms["pose"]
        alone, both = P.judge_people(boxes, keep=ALONE_KEEP), P.judge_people(boxes, poses)
        doubted = P.doubt(boxes, size) is not None
        out["alone"] = alone, base
        out["on_doubt"] = (both, base + pose) if doubted else (P.judge_people(boxes), base)
        out["always"] = both, base + pose

        def with_hand(reading, took):
            if reading.count is None or reading.count > 1:
                return reading, took
            return (P.Reading(None, "only_a_hand") if P.only_a_hand(boxes, hands) else reading), took + ms["hands"]

        out["always+hand"] = with_hand(*out["always"])
    else:
        hands = P._timed(ms, "hands", models.hands, P.picture(frame))
        out["single"] = _single(hands, size), ms["hands"]
    start = time.perf_counter()
    reading = models.count(kind, frame)  # the real path, timed as a whole
    out[DEFAULT[kind]] = reading, 1000 * (time.perf_counter() - start)
    return {name: (reading, took / 1000) for name, (reading, took) in out.items()}


def pilot_reader(weights):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sense002"))
    import sense
    pilot = sense.Vision(*_weights(weights))

    def read(kind, frame):
        start = time.monotonic()
        try:
            fact = pilot.read(frame, kind, lambda turn, k: True, "t", start, time.monotonic)
            reading = P.Reading(fact.count, "pilot")
        except ValueError as error:
            reading = P.Reading(None, "pilot_error:%s" % error)
        return reading, time.monotonic() - start

    return read


def run(cases, folder, weights):
    """Run records and per-item rows of every branch."""
    import cv2
    models = P.Perception(*_weights(weights))
    models.load()
    pilot = pilot_reader(weights)
    config = config_of(weights)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True,
                         check=True).stdout.strip()
    frames = [cv2.imread(str(folder / (case["id"] + ".jpg"))) for case in cases]
    for kind in BRANCHES:  # warm both, so that no first run is timed
        readings(models, kind, frames[0]), pilot(kind, frames[0])
    runs, items, planned = [], [], []
    for order, (case, frame) in enumerate(zip(cases, frames)):
        kind = case["kind"]
        got = readings(models, kind, frame)
        got["pilot"] = pilot(kind, frame)
        for branch in BRANCHES[kind]:
            reading, took = got[branch]
            result = category(case["count"], reading.count)
            verdict = {"right": "PASS", "asked": "SAFE_ABORT"}.get(result, "FAIL")
            planned.append(metrics.Planned(case["group"], case["id"], branch, 0, 0))
            runs.append(metrics.Run(case["id"], case["group"], case.get("person") or case.get("scene"), branch, 0, 0,
                                    sha, True, config, order, verdict, "" if verdict == "PASS" else
                                    "%s:%s" % (result, reading.reason), "perf_counter", {"start": 0.0, "end": took}, 0.0))
            items.append({"id": case["id"], "group": case["group"], "expected": case["count"], "branch": branch,
                          "got": reading.count, "result": result, "reason": reading.reason,
                          "ms": round(1000 * took, 1)})
    return runs, items, planned, {"config": config, "sha": sha}


def report(runs, planned):
    """The table of each group and the paired differences, as printed text and as data."""
    took = {"reply": metrics.Interval("start", "end", ("PASS", "FAIL"))}
    table = metrics.summary(runs, planned, took)
    lines, data = [], {"groups": {"%s %s" % key: row for key, row in table.items()}, "totals": {}, "paired": {}}
    for kind, branches in BRANCHES.items():
        groups = sorted({k.group for k in planned if k.group.startswith(kind)})
        if not groups:
            continue
        lines.append("\n%s: right / wrong number / asked again / answered although unclear" % kind)
        lines.append("%-18s %4s " % ("group", "n") + "".join("%16s" % b for b in branches))
        totals = {b: Counter() for b in branches}
        for group in groups:
            unclear = group.split(".")[1] in ("loose_hand", "hidden", "no_hand")
            cells = []
            for branch in branches:
                row = table[group, branch]
                counts = (row["right"], 0 if unclear else row["wrong"], row["abort"], row["wrong"] if unclear else 0)
                totals[branch].update(dict(zip(("right", "wrong_number", "asked", "answered"), counts)))
                totals[branch]["n"] += row["planned"]
                cells.append("%16s" % ("%d/%d/%d/%d" % counts))
            lines.append("%-18s %4d " % (group, table[group, branches[0]]["planned"]) + "".join(cells))
        lines.append("%-23s " % "all" + "".join("%16s" % ("%d/%d/%d/%d" % tuple(
            totals[b][k] for k in ("right", "wrong_number", "asked", "answered"))) for b in branches))
        data["totals"][kind] = totals
        # one line per kind adds its groups up on purpose, under one name for compare; the table keeps them apart
        of_kind = [replace(r, group=kind) for r in runs if r.group.startswith(kind)]
        plan = [k._replace(group=kind) for k in planned if k.group.startswith(kind)]
        best = DEFAULT[kind]
        for other in branches:
            if other == best:
                continue
            pairs = metrics.pair(of_kind, other, best, allow_dirty=True)
            right = metrics.compare(pairs, plan, 1)
            false = metrics.compare(pairs, plan, 1, lambda r: float(r.verdict == "FAIL"), higher_is_better=False)
            data["paired"]["%s %s -> %s" % (kind, other, best)] = {"right": right._asdict(), "false_claim": false._asdict()}
            lines.append("%s minus %s: right %+.3f [%+.3f, %+.3f] %s; false claim %+.3f [%+.3f, %+.3f] %s; %d clusters" % (
                best, other, right.difference, right.low, right.high, right.verdict,
                false.difference, false.low, false.high, false.verdict, right.clusters))
    return "\n".join(lines), data


def accuracy(data, weights, salt_path, out, frozen=None):
    data, out = Path(data), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    salt = vision_split.read_salt(salt_path)
    sides = vision_split.load(data, salt)
    manifest = json.loads(vision_split.MANIFEST.read_text(encoding="utf-8"))
    problems = vision_split.check(manifest, sides, salt)
    if problems:
        raise SystemExit("the pictures do not match the manifest: %s" % problems)
    side, opening = "dev", 0
    cases = sides["dev"]
    if frozen:
        side, log = "sealed", out / "sealed_openings.jsonl"
        if frozen != config_of(weights):
            raise SystemExit("not opened: the configuration is %s, not %s" % (config_of(weights), frozen))
        if log.exists() and manifest["sha256"] in log.read_text(encoding="utf-8"):
            raise SystemExit("not opened: it was opened before, see %s" % log)
        cases, opening = splits.open_sealed(manifest, sides["dev"] + sides["sealed"], salt, log,
                                            "KB002D result of the frozen configuration %s" % frozen)
    folder = Path(tempfile.mkdtemp(prefix="run-%s-" % side, dir=out))
    load_before = os.getloadavg()
    runs, items, planned, meta = run(sorted(cases, key=lambda c: c["id"]), data / side, weights)
    metrics.save(folder / "runs.jsonl", runs)
    with open(folder / "items.jsonl", "w", encoding="utf-8") as lines:
        lines.writelines(json.dumps(item) + "\n" for item in items)
    text, summary = report(runs, planned)
    meta.update(side=side, opening=opening, load_average=[load_before, os.getloadavg()])
    (folder / "summary.json").write_text(json.dumps(dict(summary, meta=meta), indent=1, default=str), encoding="utf-8")
    (folder / "table.txt").write_text(text + "\n", encoding="utf-8")
    print(json.dumps(meta))
    print(text)
    print("\nper item: %s" % (folder / "items.jsonl"))


def timing(data, weights):
    """P50, P95 and max per stage after warm-up, and the CPU cores each stage kept busy."""
    import cv2
    cv2.setNumThreads(1)
    data = Path(data)
    items = json.loads((data / "dev.json").read_text(encoding="utf-8"))
    frames = [(item["kind"], cv2.imread(str(data / "dev" / (item["id"] + ".jpg")))) for item in items]
    print("%d dev pictures, load average before %s" % (len(frames), os.getloadavg()))
    print("%-7s %-13s %8s %8s %8s %6s %4s" % ("threads", "stage", "p50 ms", "p95 ms", "max ms", "cores", "n"))
    for threads in (1, 2, 4):
        models = P.Perception(*_weights(weights), threads=threads)
        models.load()
        for kind, frame in frames[:10]:
            models.count(kind, frame)
        wall, cpu = {}, Counter()

        def measure(name, work, *args):
            c, t = time.process_time(), time.perf_counter()
            result = work(*args)
            took = time.perf_counter() - t
            cpu[name] += time.process_time() - c
            wall.setdefault(name, []).append(1000 * took)
            return result

        for kind, frame in frames:
            tensor, size, place = measure("prepare", models.prepare, frame)
            measure("detect", models.boxes, tensor, size, place)
            measure("pose", models.poses, tensor, size, place)
            measure("hands", models.hands, P.picture(frame))
        for kind, frame in frames:
            measure("count_" + kind, models.count, kind, frame)
        for name in (*STAGES, "count_people", "count_fingers"):
            values = wall[name]
            print("%-7d %-13s %8.1f %8.1f %8.1f %6.1f %4d" % (threads, name, metrics.percentile(values, 50),
                  metrics.percentile(values, 95), max(values), cpu[name] / (sum(values) / 1000), len(values)))
        models.unload()
    print("load average after %s" % (os.getloadavg(),))


def _rss():
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2 ** 20


def memory_of(weights, names):
    """One fresh process: seconds and resident MiB after each step."""
    steps = [("python", 0.0, _rss())]

    def step(name, work):
        start = time.perf_counter()
        work()
        steps.append((name, time.perf_counter() - start, _rss()))

    import numpy as np
    step("cv2 and numpy", lambda: __import__("cv2"))
    models = P.Perception(*_weights(weights))
    blank = np.zeros((480, 640, 3), np.uint8)
    tensor, size, place = models.prepare(blank)
    for name in names:
        if name == "hands":
            step("hands", lambda: models.hands(P.picture(blank)))
        else:
            if "onnxruntime" not in sys.modules:
                step("import onnxruntime", lambda: __import__("onnxruntime"))
            step(name, lambda: (models.boxes if name == "yolo" else models.poses)(tensor, size, place))
    step("unload", models.unload)
    return steps


def memory(weights):
    for names in (("yolo",), ("pose",), ("hands",), ("yolo", "pose"), ("yolo", "pose", "hands")):
        done = subprocess.run([sys.executable, "-m", __spec__.name, "memory_of", str(weights), ",".join(names)],
                              capture_output=True, text=True, check=True)
        steps = json.loads(done.stdout.strip().splitlines()[-1])
        print("%-16s " % "+".join(names) + "; ".join("%s %.2f s, %d MiB" % (n, s, m) for n, s, m in steps))


def main(argv):
    what, rest = argv[0], argv[1:]
    if what == "memory_of":
        print(json.dumps(memory_of(rest[0], rest[1].split(","))))
    else:
        {"accuracy": accuracy, "timing": timing, "memory": memory}[what](*rest)


if __name__ == "__main__":
    main(sys.argv[1:])
