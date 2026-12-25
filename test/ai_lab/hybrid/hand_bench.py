"""Fingers and numbers as the robot reads them, on the composed pictures of hand_scenes.py. CPU only, offline.

    python -m hybrid.hand_bench SCENES SIDE MODELS [THREADS]        SIDE: dev, or sealed, once at the end

MODELS holds hands/, digits/ and yoloe26m/ like assistant/models on the robot, here with yoloe.onnx for the CPU. Each picture is asked both
"mấy ngón?" and "số mấy?". Right answers: the count for fingers, the number for a sheet, None where two people show a hand or the sheet is empty.
"""
import json
import sys
import time
from collections import Counter as Tally, defaultdict
from pathlib import Path
from statistics import median

from .counting import Counter
from .people import Finder


def group_of(item):
    kind, *rest = item["group"].split("_")
    return " ".join((kind, *rest[::2])) if kind == "number" and item["right"] is not None else item["group"]


def main(scenes, side, models, threads=2):
    models, table, times, wrong = Path(models), defaultdict(Tally), defaultdict(list), []
    counters = {"with yolo": Counter(models / "hands", models / "digits", Finder(models / "yoloe26m", threads=4), threads),
                "without": Counter(models / "hands", models / "digits", None, threads)}
    for counter in counters.values():
        counter.load()
    for item in json.loads((Path(scenes) / (side + ".json")).read_text(encoding="utf-8")):
        frame = (Path(scenes) / side / (item["id"] + ".jpg")).read_bytes()
        sheet = item["group"].startswith("number")
        for name, counter in counters.items():
            for kind in ("fingers", "number"):
                if name == "without" and kind == "number":
                    continue
                began = time.perf_counter()
                reading = counter.count(kind, frame)
                times[name, kind].append(1000 * (time.perf_counter() - began))
                for stage, ms in reading.ms.items():
                    times[name, kind + ": " + stage].append(ms)
                right = None if item["right"] is None or sheet and kind == "fingers" else int(item["right"])
                zeros = sheet and right is not None and item["right"] != str(right)
                verdict = "passed on" if reading.count is None else "right" if reading.count == right and not zeros else "WRONG"
                table[group_of(item)][name, kind, verdict] += 1
                if verdict == "WRONG":
                    wrong.append((name, kind, item["id"], item["right"], reading.count, reading.of))
                if reading.count is None:
                    table["why"][name, kind, reading.reason] += 1
    columns = (("with yolo", "fingers"), ("without", "fingers"), ("with yolo", "number"))
    print("right / wrong / passed on".ljust(26), "".join(("%s, %s" % c).rjust(22) for c in columns))
    for group, row in table.items():
        if group != "why":
            print(group.ljust(26), "".join(("%d / %d / %d" % tuple(row[(*c, v)] for v in ("right", "WRONG", "passed on"))).rjust(22) for c in columns))
    print(*("%s: %s" % (" ".join(k), v) for k, v in table["why"].most_common()), sep="\n")
    print(*wrong, sep="\n")
    for key, values in times.items():
        print("%-34s median %5.0f ms, 95%% %5.0f ms" % (" ".join(key), median(values), sorted(values)[int(.95 * len(values))]))


if __name__ == "__main__":
    main(*sys.argv[1:4], *map(int, sys.argv[4:]))
