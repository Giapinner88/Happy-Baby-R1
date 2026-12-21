"""T7: replay the saved P03 cloud answers through the second look. Offline; no model is ever called.

  python replay_t7.py --raw P03/cloud_raw.json --mode local --out DIR
  python replay_t7.py --raw P03/cloud_raw.json --mode fake --fixtures DIR --out DIR

Each answer is copied with its `raw` untouched and only `final` replaced; scoring is analyse_p03.score_cloud and the
baseline branch is the saved answer itself, on the same ids. `local` allows no second call (and forbids the network);
`fake` lets the doubtful scenes ask a fake verifier that gives one fixed verdict per fixture file (match, mismatch,
unknown, timeout), none of them derived from the P03 answers: it checks the wiring and the decision rules, it does
not measure the accuracy or the latency of the cloud. Without cloud_raw.json the result is BLOCKED_MISSING_RAW.
"""
import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse
import hashlib
from collections import Counter
import io
import json
from multiprocessing import Pool
from pathlib import Path
import sys
import time
import urllib.request

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "assistant/app")]
import analyse_p03 as an
import cloud_p03 as cl
import scenes3d as sc
from ai_modules.vision import grounding_verify as gv

FIXTURES = {"match": {"kind": "match", "colour": "match", "attributes": "match"},
            "mismatch": {"kind": "match", "colour": "match", "attributes": "mismatch"},
            "unknown": {"kind": "unknown", "colour": "unknown", "attributes": "unknown"},
            "timeout": {"raise": "TimeoutError"}}
GROUPS = ("present", "absent", "ambiguous")


def decode(jpeg):
    """What the runtime holds after cv2.imdecode: BGR, uint8."""
    return np.ascontiguousarray(np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB"))[:, :, ::-1])


def fixture_verifier(fixture, counter):
    def verifier(request, timeout_s):
        counter.append(1)
        if "raise" in fixture:
            raise TimeoutError()
        return {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(fixture)}]}]}
    return verifier


def verify_job(job):
    """One scene -> {variant: (final, trimmed record)}; the image is built once and dropped."""
    spec, answer, variants = job
    if answer["raw"] is None:
        return spec["id"], {}
    image = decode(cl.jpeg(spec))
    out = {}
    for name, fixture in variants:
        calls = []
        config = {**cl.CONFIG, "verification": {**gv.DEFAULTS, "enabled": True, "allow_cloud_on_doubt": fixture is not None}}
        final, record = gv.verify_selection(spec["query"], answer["raw"], image, config,
                                            verifier=fixture_verifier(fixture, calls) if fixture is not None else None)
        assert len(calls) == record["cloud_calls"] <= 1
        inspection = record.get("inspection", {})
        colour = inspection.get("query", {}).get("colour")
        out[name] = (final, {"outcome": record["outcome"], "reasons": record["reasons"], "cloud_calls": record["cloud_calls"],
                             "cloud_verdict": (record.get("cloud") or {}).get("verdict"),
                             "cloud_error": (record.get("cloud") or {}).get("error"), "query_colour": colour, "looks_like": inspection.get("looks_like"),
                             "colour_fractions": inspection.get("colour_fractions"),
                             "valid_pixels": inspection.get("valid_pixels")})
    return spec["id"], out


def group_of(record):
    return "absent" if record["category"] == "absent" else "ambiguous" if record["category"] == "ambiguous" else "present"


def cell(record):
    if record["decision"] is None:
        return "no_answer"
    if record["decision"] == "selected":
        return "selected_wrong" if record["recognised_wrong"] else "selected_correct"
    return record["decision"]


def summarise(records):
    """Recognition only, before IK and admission: the decision of the saved or the new answer."""
    table = {g: Counter(cell(r) for r in records if group_of(r) == g) for g in GROUPS}
    present = [r for r in records if group_of(r) == "present"]
    right = sum(cell(r) == "selected_correct" for r in present)
    out = {"scenes": len(records), "present": len(present), "present_selected_correct": right,
           "recall": round(right / len(present), 4),
           "present_selected_wrong": sum(cell(r) == "selected_wrong" for r in present),
           "present_not_selected": sum(cell(r) not in ("selected_correct", "selected_wrong") for r in present),
           "absent_selected": sum(cell(r).startswith("selected") for r in records if group_of(r) == "absent"),
           "absent": sum(group_of(r) == "absent" for r in records),
           "ambiguous_selected": sum(cell(r).startswith("selected") for r in records if group_of(r) == "ambiguous"),
           "ambiguous": sum(group_of(r) == "ambiguous" for r in records),
           "confusion": {g: dict(table[g]) for g in GROUPS}}
    out["by_style"] = {s: {"present_correct": sum(cell(r) == "selected_correct" for r in present if r["style"] == s),
                           "present": sum(r["style"] == s for r in present),
                           "absent_selected": sum(cell(r).startswith("selected") for r in records
                                                  if group_of(r) == "absent" and r["style"] == s),
                           "absent": sum(group_of(r) == "absent" and r["style"] == s for r in records)}
                       for s in ("seen", "unseen")}
    out["by_category"] = {c: {"n": sum(r["category"] == c for r in records),
                              "selected_correct": sum(cell(r) == "selected_correct" for r in records if r["category"] == c),
                              "selected_wrong": sum(cell(r) == "selected_wrong" for r in records if r["category"] == c)}
                          for c in dict.fromkeys(r["category"] for r in records)}
    return out


def head(text):
    kind, colours = an.bl.grounding._head_phrase(text or "")
    return kind, frozenset(colours)


def absent_gap(records, specs):
    """Absent scenes that were still selected: what did the model pick, compared with the request?"""
    by_id, rows = {s["id"]: s for s in specs}, []
    for r in records:
        if group_of(r) == "absent" and r["decision"] == "selected":
            (kq, cq), (kp, cp) = head(by_id[r["id"]]["query"]), head(r["raw_picked"])
            rows.append({"id": r["id"], "query": by_id[r["id"]]["query"], "picked": r["raw_picked"],
                         "label": r.get("label"),
                         "why": "box_on_no_object" if r["raw_picked"] is None else
                                "same_colour_other_kind" if cp == cq and kp != kq else
                                "same_colour_same_kind" if cp == cq else "other_colour"})
    return rows


def evaluate(base, new):
    drop = round((base["recall"] - new["recall"]) * 100, 2)
    checks = {"absent_selected": {"value": new["absent_selected"], "n": new["absent"], "limit": 0,
                                  "pass": new["absent_selected"] == 0},
              "recall_drop_points": {"baseline": f"{base['present_selected_correct']}/{base['present']}",
                                     "new": f"{new['present_selected_correct']}/{new['present']}", "value": drop,
                                     "limit": 2.0, "pass": drop <= 2.0},
              "ambiguous_selected_not_higher": {"baseline": base["ambiguous_selected"], "new": new["ambiguous_selected"],
                                                "n": new["ambiguous"], "pass": new["ambiguous_selected"] <= base["ambiguous_selected"]}}
    return {"status": "OFFLINE_PASS" if all(c["pass"] for c in checks.values()) else "FAIL", "checks": checks}


def measure_time(specs, answers, clear_ids, warmup=20, repeats=30):
    """verify_selection on decoded images, clear scenes only: 20 warm-up calls, then 30 timed calls per image."""
    config = {**cl.CONFIG, "verification": {**gv.DEFAULTS, "enabled": True}}
    off = {**cl.CONFIG, "verification": gv.DEFAULTS}
    ms, medians, off_ms = [], [], []
    first = True
    for spec, answer in zip(specs, answers, strict=True):
        if spec["id"] not in clear_ids:
            continue
        image = decode(cl.jpeg(spec))
        if first:
            for _ in range(warmup):
                gv.verify_selection(spec["query"], answer["raw"], image, config)
            first = False
        times = []
        for _ in range(repeats):
            t = time.perf_counter()
            gv.verify_selection(spec["query"], answer["raw"], image, config)
            times.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            gv.verify_selection(spec["query"], answer["raw"], image, off)
            off_ms.append((time.perf_counter() - t) * 1000)
        ms += times
        medians.append(float(np.median(times)))
    pct = lambda v, q: round(float(np.percentile(v, q)), 3)
    return {"scenes": len(medians), "calls": len(ms), "warmup": warmup, "repeats_per_image": repeats,
            "enabled_ms": {"p50": pct(ms, 50), "p95": pct(ms, 95), "max": round(max(ms), 3)},
            "per_image_median_ms": {"p50": pct(medians, 50), "p95": pct(medians, 95), "max": round(max(medians), 3)},
            "disabled_ms": {"p50": pct(off_ms, 50), "p95": pct(off_ms, 95)},
            "added_p95_ms": round(pct(ms, 95) - pct(off_ms, 95), 3), "limit_ms": 20.0,
            "pass": pct(ms, 95) - pct(off_ms, 95) <= 20.0,
            "note": "single process on the lab host, shared and loaded; a pass here is a bound, not the robot's latency"}


def run(raw_path, mode, fixtures, out, jobs):
    out.mkdir(parents=True, exist_ok=True)
    if not raw_path.is_file():
        (out / "replay.json").write_text(json.dumps({"status": "BLOCKED_MISSING_RAW", "raw": str(raw_path.name)}) + "\n")
        print("BLOCKED_MISSING_RAW")
        return 3
    cloud = json.loads(raw_path.read_text(encoding="utf-8"))
    specs = sc.cloud_specs()
    ids = [s["id"] for s in specs]
    frozen = json.loads((HERE / "p03_split.json").read_text())
    problems = [name for name, ok in (
        ("spec digest differs from the saved split", sc.digest(specs) == cloud["split"]["spec_sha256"]),
        ("saved split differs from p03_split.json", cloud["split"] == frozen),
        ("ids differ from the scenes", ids == [a["id"] for a in cloud["answers"]]),
        ("ids are not 150 unique", len(set(ids)) == len(ids) == 150),
        ("saved config differs from the runtime config", cloud["config"] == cl.CONFIG)) if not ok]
    if problems:
        (out / "replay.json").write_text(json.dumps({"status": "BLOCKED", "problems": problems}) + "\n")
        print("BLOCKED", problems)
        return 3
    real_urlopen = urllib.request.urlopen

    def forbidden(*a, **k):
        raise AssertionError("the network is forbidden in this replay")
    urllib.request.urlopen = forbidden
    answers = cloud["answers"]
    if mode == "local":
        variants = [("local", None)]
    else:
        fixtures.mkdir(parents=True, exist_ok=True)
        for name, value in FIXTURES.items():
            if not (fixtures / f"{name}.json").exists():
                (fixtures / f"{name}.json").write_text(json.dumps(value, indent=1) + "\n")
        variants = [(f"fixture_{p.stem}", json.loads(p.read_text())) for p in sorted(fixtures.glob("*.json"))]
    with Pool(jobs) as pool:
        base_records = pool.map(an.score_cloud, list(zip(specs, answers, strict=True)), chunksize=4)
        verified = dict(pool.map(verify_job, [(s, a, variants) for s, a in zip(specs, answers, strict=True)], chunksize=4))
        by_id = {s["id"]: (s, a) for s, a in zip(specs, answers, strict=True)}
        rescore, plan = [], {}
        for name, _ in variants:
            for i, (final, _) in ((i, v[name]) for i, v in verified.items() if name in v):
                if final != by_id[i][1]["final"]:
                    plan[name, i] = len(rescore)
                    rescore.append((by_id[i][0], {**by_id[i][1], "final": final}))
        rescored = pool.map(an.score_cloud, rescore, chunksize=4)
    base = summarise(base_records)
    assert (base["present"], base["absent"], base["ambiguous"]) == (102, 24, 24), "the groups differ from the plan"
    report = {"label": "synthetic scenes, saved cloud answers; the verifier is local or fake, never a model",
              "mode": mode, "spec_sha256": cloud["split"]["spec_sha256"], "raw_file_sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(), "scenes": len(specs),
              "denominators": {"present": 102, "absent": 24, "ambiguous": 24, "all": 150},
              "baseline": base, "variants": {}}
    for name, fixture in variants:
        records = [rescored[plan[name, r["id"]]] if (name, r["id"]) in plan else r for r in base_records]
        summary = summarise(records)
        changed = []
        for before, after in zip(base_records, records, strict=True):
            if before["decision"] != after["decision"]:
                final, trim = verified[before["id"]][name]
                changed.append({"id": before["id"], "category": before["category"], "style": before["style"],
                                "query": by_id[before["id"]][0]["query"], "was": cell(before), "now": cell(after),
                                "outcome": trim["outcome"], "reasons": trim["reasons"]})
        inspected = [(i, v[name][1]) for i, v in verified.items() if name in v and v[name][1]["outcome"] in (
            "clear", "verified", "rejected", "unconfirmed")]
        doubtful = [t for _, t in inspected if t["outcome"] in ("verified", "rejected", "unconfirmed")]
        outcomes = Counter(v[name][1]["outcome"] for v in verified.values() if name in v)
        sets = Counter("+".join(t["reasons"]) for t in doubtful)
        # a scene whose label contradicted the request never reaches the pixel check, so it is not counted as inspected
        calls = sum(v[name][1]["cloud_calls"] for v in verified.values() if name in v)
        clear_calls = sum(v[name][1]["cloud_calls"] for v in verified.values() if name in v and v[name][1]["outcome"] == "clear")
        variant = {"fixture": fixture, "summary": summary, "outcomes": dict(outcomes), "inspected": len(inspected),
                   "doubtful": len(doubtful), "doubtful_rate": round(len(doubtful) / len(inspected), 4) if inspected else None,
                   "cloud_calls_total": calls, "cloud_calls_on_clear": clear_calls,
                   "cloud_needed_if_allowed": len(doubtful),
                   "reason_occurrences": dict(Counter(r for t in doubtful for r in t["reasons"]).most_common()),
                   "reason_sets": dict(sets.most_common()), "refusal_rate_present": {
                       "baseline": f"{base['present_not_selected']}/{base['present']}",
                       "new": f"{summary['present_not_selected']}/{summary['present']}"},
                   "decision_changed": changed, "absent_still_selected": absent_gap(records, specs),
                   "evaluation": evaluate(base, summary)}
        if mode == "local":
            consistent = [i for i, v in verified.items() if v.get(name) and v[name][1]["outcome"] == "label_contradiction"
                          and v[name][0] != by_id[i][1]["final"]]
            variant["label_check_differs_from_saved_final"] = consistent
            clear_ids = {i for i, v in verified.items() if v.get(name) and v[name][1]["outcome"] == "clear"}
            variant["timing"] = measure_time(specs, answers, clear_ids)
        report["variants"][name] = variant
        (out / f"replay_{name}.json").write_text(json.dumps(
            {"summary": variant, "scenes": {i: v[name][1] for i, v in verified.items() if name in v}},
            ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    urllib.request.urlopen = real_urlopen
    (out / "replay.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, v in report["variants"].items():
        s = v["summary"]
        print(f"{name}: recall {s['present_selected_correct']}/{s['present']} (baseline {base['present_selected_correct']}), "
              f"absent selected {s['absent_selected']}/{s['absent']} (baseline {base['absent_selected']}), "
              f"ambiguous selected {s['ambiguous_selected']}/{s['ambiguous']} (baseline {base['ambiguous_selected']}), "
              f"doubtful {v['doubtful']}/{v['inspected']}, {v['evaluation']['status']}")
    return 0


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--raw", type=Path, required=True)
    a.add_argument("--mode", choices=("local", "fake"), required=True)
    a.add_argument("--fixtures", type=Path)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--jobs", type=int, default=4)
    args = a.parse_args()
    if HERE.parents[2] in args.out.resolve().parents:
        a.error("results stay out of the repo")
    if args.mode == "fake" and not args.fixtures:
        a.error("--fixtures is required with --mode fake")
    raise SystemExit(run(args.raw, args.mode, args.fixtures, args.out, args.jobs))


if __name__ == "__main__":
    main()
