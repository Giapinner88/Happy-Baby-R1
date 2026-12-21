"""P03: score the saved cloud answers, sweep range and timing errors, and give every failure one primary cause.

  python analyse_p03.py --p02 P02_RESULTS_DIR --out P03_RESULTS_DIR

Offline: reads cloud_raw.json from --out and never calls a model. Synthetic scenes, nominal mount, 4 processes.
"""
import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse
from collections import Counter, defaultdict
import json
from multiprocessing import Pool
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline as bl
import measure_p02 as m
import scenes3d as sc

HERE = Path(__file__).resolve().parent
LIMIT_DEG = 5.0  # "failing" for attribution only; the project has no agreed pass threshold
CAUSES = ("assumed_range", "perception", "grounding", "label_check", "calibration", "time", "undetermined")
RANGE_ERRORS = (-30, -20, -10, -5, 0, 5, 10, 20, 30)


# ---------------------------------------------------------------- one primary cause per failure
def primary_cause(error_deg, repaired_deg):
    """repaired_deg: cause -> arm error after replacing only that input by the answer key.

    The cause is the single repair that brings the error to LIMIT_DEG or less; the best one if several do.
    When no single repair is enough the errors are mixed and the scene stays undetermined.
    """
    if error_deg <= LIMIT_DEG:
        return None
    enough = {c: e for c, e in repaired_deg.items() if e is not None and e <= LIMIT_DEG}
    return min(enough, key=enough.get) if enough else "undetermined"


def describe(o):
    return f"{sc.NAMES[o['kind']]} {o['colour']}"


def names(label, description):
    """Strictly: does the label give the object's own kind and colour? (The runtime check lets near colours pass.)"""
    said, true = bl.grounding._head_phrase(label), bl.grounding._head_phrase(description)
    return said[0] in (None, true[0]) and (not said[1] or said[1] == true[1])


def classify(record, spec):
    """(cause, detail) for a scored scene, or None when it is right and within LIMIT_DEG.

    perception: the picture was read wrongly (missed, misnamed, badly located). grounding: the picture was read
    rightly, by its own label, but the wrong object or the wrong decision was chosen. The colour detector of P02
    chooses with a fixed rule that is right on correct detections, so all its choice errors are perception.
    """
    if record["refuse"] and not record["selected"] and record["right_reason"]:
        return None
    is_cloud = "raw_decision" in record
    choice = "grounding" if is_cloud else "perception"
    if record["recognised_wrong"] or record.get("raw_wrong") or record["wrong"]:
        what = "picked an object although it had to refuse or ask" if record["refuse"] else "picked another object"
        if is_cloud and record["raw_picked"] is None:
            return "perception", what + ", box on no object"
        misread = is_cloud and not names(record["raw_label"], record["raw_picked"])
        stopped = "" if record["recognised_wrong"] or record["wrong"] else ", stopped by the label check"
        return "perception" if misread else choice, what + stopped
    if record["refuse"]:
        return choice if record["reason"] == "ambiguous" else "perception", f'refused, wrong reason: {record["reason"]}'
    if not record["selected"]:
        reason = record["reason"]
        if reason == "label_contradiction":
            # The check is only to blame when the label was true. A false label is a naming error it acted on.
            if is_cloud and names(record["raw_label"], describe(spec["objects"][0])):
                return "label_check", "right object, true name, still blocked"
            return "perception", "right object, wrong name"
        if reason in ("not_found", "partial"):
            return "perception", "visible target not found"
        if reason == "ambiguous":
            return choice, "asked although one object fits"
        return "undetermined", f"refused: {reason}"
    cause = primary_cause(record["angle_error_deg"],
                          {"assumed_range": record.get("angle_true_range"), "perception": record.get("angle_true_ray")})
    return cause and (cause, "arm error above 5 degrees")


def count_causes(records, specs):
    by_id, table, details, left = {s["id"]: s for s in specs}, Counter(), Counter(), []
    for r in records:
        found = classify(r, by_id[r["id"]])
        if found:
            table[found[0]] += 1
            details[" | ".join((found[0], r["category"], found[1]))] += 1
            if found[0] == "undetermined":
                left.append(r["id"])
    return {"scenes": len(records), "failing": sum(table.values()), "by_cause": {c: table[c] for c in CAUSES},
            "detail": dict(details.most_common()), "undetermined_ids": left}


# ---------------------------------------------------------------- cloud answers
class Replay(bl.Baseline):
    """The P02 chain with the recognition step replaced by a saved cloud answer."""

    answer = None

    def recognise(self, image, query):
        raw, final = self.answer["raw"], self.answer["final"]
        if final is None:
            raise bl.Refused("no_answer", "request failed or was rejected")
        if raw["decision"] == "selected" and final["decision"] != "selected":
            return final, "label_contradiction"
        return final, {"ask": "ambiguous", "not_found": "not_found"}.get(final["decision"])


_REPLAY = None


def score_cloud(job):
    global _REPLAY
    spec, answer = job
    _REPLAY = _REPLAY or Replay()
    _REPLAY.answer = answer
    r = m.score(spec, _REPLAY, separate=True)
    raw = answer["raw"] or {}
    r.update(style=spec["style"], kind=spec["objects"][0]["kind"], decision=(answer["final"] or {}).get("decision"),
             raw_decision=raw.get("decision"), raw_label=raw.get("label"), raw_wrong=None, raw_picked=None)
    if raw.get("decision") == "selected":
        index = m.picked(raw["bbox"], sc.observe(spec)[1], len(spec["objects"]))
        r["raw_wrong"] = spec["key"]["target"] is None or index != spec["key"]["target"]
        r["raw_picked"] = None if index is None else describe(spec["objects"][index])
    return r


def recognition_summary(records):
    """Recognition alone, before geometry can refuse anything."""
    solvable, refuse = ([r for r in records if r["refuse"] is x] for x in (False, True))
    chosen = [r for r in records if r["decision"] == "selected"]
    raw = [r for r in records if r["raw_decision"] == "selected"]
    blocked = [r for r in raw if r["decision"] != "selected"]
    rays = [r["ray_error_deg"] for r in solvable if "ray_error_deg" in r]
    right = {"absent": "not_found", "ambiguous": "ambiguous"}
    return {
        "scenes": len(records), "no_answer": sum(r["decision"] is None for r in records),
        "wrong_target_rate": m.rate(sum(bool(r["recognised_wrong"]) for r in chosen), len(chosen)),
        "wrong_target_rate_without_label_check": m.rate(sum(bool(r["raw_wrong"]) for r in raw), len(raw)),
        "false_refusal_rate": m.rate(sum(r["decision"] != "selected" for r in solvable), len(solvable)),
        "correct_refusal_rate": {**m.rate(sum(r["decision"] != "selected" for r in refuse), len(refuse)),
                                 "right_reason": sum(r["reason"] == right.get(r["category"]) or
                                                     r["reason"] == "label_contradiction" and r["category"] == "absent" for r in refuse)},
        "picked_something_when_absent": m.rate(sum(r["decision"] == "selected" for r in records if r["category"] == "absent"),
                                               sum(r["category"] == "absent" for r in records)),
        "ray_error_deg": m.spread(rays),
        "ray_error_deg_part_hidden": m.spread([r["ray_error_deg"] for r in solvable
                                               if "ray_error_deg" in r and r["category"] == "part_hidden"]),
        "label_check": {"blocked_wrong_pick": sum(bool(r["raw_wrong"]) for r in blocked),
                        "blocked_right_pick": sum(not r["raw_wrong"] for r in blocked),
                        "missed_wrong_pick": sum(bool(r["recognised_wrong"]) for r in chosen)},
        "by_type": {c: dict(Counter(f'{r["decision"]}{" WRONG" if r["recognised_wrong"] else ""}'
                                    for r in records if r["category"] == c)) for c in dict.fromkeys(r["category"] for r in records)},
    }


def usage_summary(answers, calls):
    done = [a for a in answers if a.get("latency_s")]
    t = [a["latency_s"] for a in done]
    tokens = {k: [a["usage"][k] for a in done if a.get("usage")] for k in ("input_tokens", "output_tokens")}
    return {"calls_total_including_smoke_and_retries": calls, "answers": len(done), "models": sorted({a["model"] for a in done}),
            "failed_requests": dict(Counter(e for a in answers for e in a["errors"])),
            "latency_s": {"p50": round(float(np.percentile(t, 50)), 2), "p95": round(float(np.percentile(t, 95)), 2),
                          "max": max(t), "n": len(t), "note": "8 requests in parallel, from the lab machine"},
            "over_10s_robot_timeout": sum(x > 10 for x in t),
            "tokens": {k: {"sum": sum(v), "median": float(np.median(v))} for k, v in tokens.items()}}


# ---------------------------------------------------------------- geometry sweeps, no pictures needed
_BASE = None


# Measured arm posture at capture. It seeds the arm solver, so it changes the final elbow and the parallax a little.
POSTURES = {"straight": [0.] * 10, "rest": json.loads((bl.TARGET / "config.json").read_text())["default_arm_rad"]}


def aim(q0, seen_from, seen, range_m, believed_q=None, posture=None):
    """Arm joints the runtime plans when it saw point `seen` with the camera `seen_from`=(R, t)."""
    global _BASE
    _BASE = _BASE or bl.Baseline()
    ray = seen_from[0].T @ (np.asarray(seen) - seen_from[1])
    p, y = believed_q or q0
    capture = {"rpc_midpoint_proxy_monotonic_s": 0., "state_near_rpc_midpoint_proxy": {
        "received_monotonic_s": 0., "q_rad": {"head_pitch_joint": p, "head_yaw_joint": y,
                                             **(dict(zip(bl.control.ARM_JOINTS, POSTURES[posture])) if posture else {})}}}
    plan = _BASE.plan(ray / np.linalg.norm(ray), capture, float(range_m))
    return plan["joints_rad"] if plan["status"] == "planned" else None


def arm_error(joints, point):
    return None if joints is None else m.arm_error(joints, point, .2)[1]


def poses(per_cell):
    """Target directions inside the head range, the same ones at each distance: (arm side, distance, q0, point)."""
    out = []
    for side, (low, high) in enumerate(((.12, .38), (-.55, -.12))):
        for n in range(per_cell):
            rng = np.random.default_rng([20260302, side, n])
            q0 = (rng.uniform(-.08, .35), rng.uniform(-.35, .25))
            pitch, yaw = rng.uniform(-.05, .45), rng.uniform(low, high)
            out += [("left right".split()[side], d, q0, sc._towards(q0, pitch, yaw, d)) for d in sc.RANGES]
    return out


def range_job(job):
    (arm, d, q0, point), percent, posture = job
    joints = aim(q0, sc.true_camera(*q0), point, 1.5 if percent is None else d * (1 + percent/100), posture=posture)
    return arm, d, percent, arm_error(joints, point)


def range_table(rows):
    cells = defaultdict(list)
    for arm, d, percent, error in rows:
        cells[d, percent].append(error)
    out = {}
    for d in sc.RANGES:
        curve = {p: float(np.median([e for e in cells[d, p] if e is not None])) for p in RANGE_ERRORS}
        worst = {p: float(np.max([e for e in cells[d, p] if e is not None])) for p in RANGE_ERRORS}
        row = {"median_deg": {f"{p:+d}%": round(v, 2) for p, v in curve.items()},
               "max_deg": {f"{p:+d}%": round(v, 2) for p, v in worst.items()},
               "constant_1.5m": m.spread([e for e in cells[d, None] if e is not None]),
               "not_planned": sum(e is None for p in (*RANGE_ERRORS, None) for e in cells[d, p]), "tolerance": {}}
        for limit in (3., 5.):  # largest range error whose worst arm error stays under the limit
            row["tolerance"][f"{limit:g}deg"] = {
                name: _crossing([(abs(p), worst[p]) for p in sorted(RANGE_ERRORS, key=abs) if p * sign >= 0], limit)
                for name, sign in (("too_short", -1), ("too_long", 1))}
        out[f"{d}m"] = row
    return out


def _crossing(points, limit):
    """Percent at which a rising curve reaches the limit, linearly between samples."""
    for (a, ea), (b, eb) in zip(points, points[1:]):
        if eb > limit:
            return f"{a + (b-a)*(limit-ea)/(eb-ea):.0f}%"
    return f">{points[-1][0]}%"


TIME_CASES = [("waist_turned_deg", v) for v in (2, 5, 10, 20)] + [("head_state_late_deg", v) for v in (1, 2, 4)] + \
             [("object_moved_m", v) for v in (.05, .1, .2, .5)]


def time_job(job):
    """The planner gets the true range, so only the change between picture and pointing is left."""
    (arm, d, q0, point), (kind, amount) = job
    camera, now, believed = sc.true_camera(*q0), point, None
    if kind == "waist_turned_deg":
        now = sc.Rotation.from_rotvec([0, 0, np.radians(amount)]).as_matrix().T @ point
    elif kind == "head_state_late_deg":
        believed = (q0[0], q0[1] + np.radians(amount))
    else:
        u = point - camera[1]
        side = np.cross([0, 0, 1], u)
        now = point + amount * side / np.linalg.norm(side)
    return kind, amount, d, arm_error(aim(q0, camera, point, d, believed), now)


def time_table(rows):
    cells = defaultdict(list)
    for kind, amount, d, error in rows:
        cells[kind, amount, d].append(error)
    return {f"{k}={a}": {f"{d}m": m.spread([e for e in cells[k, a, d] if e is not None]) for d in sc.RANGES} for k, a in TIME_CASES}


# ---------------------------------------------------------------- can the rule recover a known cause?
FAULTS = {"assumed_range": 0.55, "perception": 6.0, "calibration": 6.0, "time": 10.0}


def injected_job(job):
    """Break one input on purpose, then attribute using only errors after single repairs."""
    (arm, d, q0, point), fault = job
    good = {"assumed_range": np.linalg.norm(point - sc.true_camera(*q0)[1]), "perception": np.eye(3), "calibration": np.eye(3),
            "time": np.eye(3)}
    turn = lambda axis, deg: sc.Rotation.from_rotvec(np.radians(deg) * np.eye(3)[axis]).as_matrix()
    broken = {**good, fault: {"assumed_range": good["assumed_range"] * FAULTS["assumed_range"],
                              "perception": turn(1, FAULTS["perception"]), "calibration": turn(0, FAULTS["calibration"]),
                              "time": turn(2, FAULTS["time"])}[fault]}

    def run(x):
        R, t = sc.true_camera(*q0)
        seen = R @ x["calibration"] @ x["perception"] @ R.T @ (point - t) + t
        return arm_error(aim(q0, (R, t), seen, x["assumed_range"]), x["time"].T @ point)
    return fault, primary_cause(run(broken), {c: run({**broken, c: good[c]}) for c in good})


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--p02", type=Path, required=True)
    a.add_argument("--out", type=Path, required=True)
    args = a.parse_args()
    if HERE.parents[2] in args.out.resolve().parents:
        a.error("results stay out of the repo")
    cloud = json.loads((args.out / "cloud_raw.json").read_text(encoding="utf-8"))
    specs = sc.cloud_specs()
    if sc.digest(specs) != cloud["split"]["spec_sha256"] or [s["id"] for s in specs] != [x["id"] for x in cloud["answers"]]:
        a.error("answers belong to other scenes")
    grid = poses(3)
    with Pool(4) as pool:
        records = pool.map(score_cloud, list(zip(specs, cloud["answers"], strict=True)), chunksize=4)
        ranges = pool.map(range_job, [(p, e, s) for p in grid for e in (*RANGE_ERRORS, None) for s in POSTURES], chunksize=8)
        times = pool.map(time_job, [(p, c) for p in grid for c in TIME_CASES], chunksize=8)
        injected = pool.map(injected_job, [(p, f) for p in grid if p[1] == 1.5 for f in FAULTS], chunksize=2)
    seen, unseen = ([r for r in records if r["style"] == s] for s in ("seen", "unseen"))
    causes = {}
    for split in ("dev", "heldout", "unseen"):
        old = json.loads((args.p02 / f"{split}.json").read_text(encoding="utf-8"))["records"]
        causes["p02_" + split] = count_causes(old, sc.specs(split))
    for name, rows in (("cloud_seen", seen), ("cloud_unseen", unseen)):
        causes[name] = count_causes(rows, specs)
    report = {
        "label": "synthetic scenes, nominal mount; the cloud model is real, the pictures are not",
        "config": cloud["config"], "split": cloud["split"],
        "cloud": {"seen": recognition_summary(seen), "unseen": recognition_summary(unseen),
                  "unseen_by_kind": {k: recognition_summary([r for r in unseen if r["kind"] == k and not r["refuse"]])["false_refusal_rate"]
                                     for k in ("ball", "box", "cup")},
                  "usage": usage_summary(cloud["answers"], cloud["calls_used"]),
                  "whole_chain": {"seen": m.summarise(seen), "unseen": m.summarise(unseen)}},
        "attribution": {"limit_deg": LIMIT_DEG, "rule": primary_cause.__doc__, **causes},
        "rule_check_on_injected_faults": {f: dict(Counter(str(c) for g, c in injected if g == f)) for f in FAULTS},
        "range_tolerance": range_table(ranges), "after_the_picture": time_table(times)}
    (args.out / "analysis.json").write_text(json.dumps({**report, "records": records}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
