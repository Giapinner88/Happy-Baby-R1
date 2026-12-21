"""Run cases_point.txt for every variant and seed through run.sh, then print and save the pointing-error table.

Existing trials are kept, never overwritten: a second call only runs what is missing.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shlex
import statistics
import subprocess

HERE = Path(__file__).resolve().parent
VARIANTS = {name: ["--point-range", mode] + (["--point-compensation"] if fix else [])
            for name, mode, fix in (("A", "assumed", 0), ("B", "oracle", 0), ("C", "noisy", 0),
                                    ("D", "assumed", 1), ("E", "oracle", 1), ("F", "noisy", 1))}
OUT_OF_REACH = {"side_r", "side_l"}
MEAN_DEG, MAX_DEG = 5., 8.


def cases():
    return {words[0]: words[1:] for words in map(shlex.split, (HERE / "cases_point.txt").read_text().splitlines()) if words}


def summarise(rows):
    """Every planned trial counts: a missing or failed one fails the variant instead of leaving the average."""
    reach = [r for r in rows if r["case"] not in OUT_OF_REACH]
    refuse = [r for r in rows if r["case"] in OUT_OF_REACH]
    values = [r["result"].get("real_pointing_error_deg") for r in reach]
    good = [v for v in values if v is not None]
    ok = (bool(good) and len(good) == len(reach) and not any(r["result"].get("harness_error") for r in rows)
          and all(r["result"].get("final_state") == "LOCOMOTION" for r in rows)
          and all(r["result"].get("point_status") == "unreachable_head" for r in refuse))
    out = {"pointed": "%d/%d" % (len(good), len(reach)), "mean_deg": round(statistics.mean(good), 2) if good else None,
           "max_deg": max(good) if good else None,
           "refused": "%d/%d" % (sum(r["result"].get("point_status") == "unreachable_head" for r in refuse), len(refuse)),
           "case_mean_deg": {}, "complete": ok}
    for case in sorted({r["case"] for r in reach}):
        each = [r["result"]["real_pointing_error_deg"] for r in reach if r["case"] == case and "real_pointing_error_deg" in r["result"]]
        out["case_mean_deg"][case] = round(statistics.mean(each), 2) if each else None
    out["passed"] = bool(ok and out["mean_deg"] <= MEAN_DEG and out["max_deg"] <= MAX_DEG)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("sim", "controller", "project", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--variants", nargs="+", choices=sorted(VARIANTS), default=["A", "B", "C"])
    p.add_argument("--seeds", nargs="+", type=int, default=[1, 2, 3])
    p.add_argument("--jobs", type=int, default=7, choices=range(1, 8))
    p.add_argument("--timeout-s", type=float, default=170)
    a = p.parse_args()
    work = [(v, case, seed) for v in a.variants for seed in a.seeds for case in cases()]

    def trial(job):
        variant, case, seed = job
        out = (a.out / variant / case / str(seed)).resolve()
        if not out.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
            command = ["bash", str(HERE / "run.sh"), "--sim", str(a.sim.resolve()), "--controller", str(a.controller.resolve()),
                       "--project", str(a.project.resolve()), "--out", str(out), "--seed", str(seed), *cases()[case], *VARIANTS[variant]]
            with (out.parent / ("%d.log" % seed)).open("w") as log:
                try:
                    subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=a.timeout_s)
                except subprocess.TimeoutExpired:
                    log.write("timeout\n")
        file = out / "result.json"
        result = json.loads(file.read_text()) if file.is_file() else {"harness_error": "no result.json"}
        return {"variant": variant, "case": case, "seed": seed, "result": result}
    with ThreadPoolExecutor(a.jobs) as pool:
        rows = list(pool.map(trial, work))
    table = {v: summarise([r for r in rows if r["variant"] == v]) for v in a.variants}
    (a.out / ("matrix_%s.json" % "".join(a.variants))).write_text(json.dumps({"summary": table, "trials": rows}, ensure_ascii=False, indent=1))
    print(json.dumps(table, indent=1))


if __name__ == "__main__":
    main()
