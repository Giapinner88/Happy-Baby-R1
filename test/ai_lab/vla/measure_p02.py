"""Score the P02 baseline against the answer key. Metric names and formulas follow contract.json.

  python measure_p02.py --split dev --out DIR
  python measure_p02.py --split heldout --out DIR   (heldout and unseen: once, after tuning is frozen)

Accuracy runs on 4 processes. Latency runs afterwards, alone, on one core.
"""
import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse
from collections import Counter, defaultdict
import contextlib
import hashlib
import json
import math
from multiprocessing import Pool
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline as bl
import scenes3d as sc

HERE = Path(__file__).resolve().parent


def angle_deg(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return math.degrees(math.atan2(np.linalg.norm(np.cross(a, b)), a @ b))


def wilson(k, n, z=1.959964):
    if not n:
        return None
    p, d = k / n, 1 + z*z/n
    c, h = (p + z*z/2/n) / d, z / d * math.sqrt(p*(1-p)/n + z*z/4/n/n)
    return [round(max(0, c-h), 4), round(min(1, c+h), 4)]


def rate(k, n):
    return {"k": k, "n": n, "rate": round(k/n, 4) if n else None, "wilson95": wilson(k, n)}


def spread(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": round(float(np.median(values)), 4),
            "p95": round(float(np.percentile(values, 95)), 4), "max": round(float(np.max(values)), 4)}


def picked(bbox, truth, count):
    """Index of the object whose visible box best overlaps the selected box, or None."""
    best, index = .1, None
    b = [bbox["x_min"]*1.28, bbox["y_min"]*.72, bbox["x_max"]*1.28, bbox["y_max"]*.72]
    for i in range(count):
        ys, xs = np.nonzero(truth["ids"] == i + 1)
        if not len(xs):
            continue
        a = [xs.min(), ys.min(), xs.max() + 1, ys.max() + 1]
        both = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
        iou = both / ((a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - both)
        if iou > best:
            best, index = iou, i
    return index


def arm_error(joints, point, tip):
    side, origin, axis = sc.pointing(joints, tip)
    return side, angle_deg(axis, np.asarray(point) - origin)


def score(spec, base, separate=False):
    """One scene -> record. The key is read only after the baseline has answered."""
    obs, truth = sc.observe(spec)
    result = base.propose(obs)
    key, trace, tip = spec["key"], result["trace"], base.control["ee_offset_m"]
    out = {"id": spec["id"], "category": spec["category"], "refuse": key["refuse"], "range": key["true_range_m"],
           "fault": spec["fault"], "selected": result["status"] == "proposed", "reason": result["reason"],
           "right_reason": result["reason"] in key["reasons"], "wrong": False, "recognised_wrong": None}
    recognised = trace.get("recognised", {})
    if recognised.get("decision") == "selected":
        index = picked(recognised["bbox"], truth, len(spec["objects"]))
        out["recognised_wrong"] = key["target"] is None or index != key["target"]
        out["label"] = recognised["label"]
    out["wrong"] = out["selected"] and (key["refuse"] or out["recognised_wrong"])
    plan = trace.get("plan")
    if plan:
        T = np.array(plan["details"]["camera_pose_at_capture"])
        gap = np.linalg.norm(T[:3, :3] - truth["R"])
        out["rotation_error_deg"] = math.degrees(2*math.asin(min(1, gap / (2*math.sqrt(2)))))
        out["translation_error_m"] = float(np.linalg.norm(T[:3, 3] - truth["t"]))
        out["runtime_plans"] = plan["status"] == "planned"  # what the runtime itself would do
        out["runtime_pitch_limited"] = plan["details"]["head"]["pitch_limited"]
    if key["target"] is not None and not key["refuse"]:
        point = np.array(spec["objects"][key["target"]]["pos"])
        true_ray = truth["R"].T @ (point - truth["t"])
        true_ray /= np.linalg.norm(true_ray)
        if out["recognised_wrong"] is False and "ray" in trace:
            out["ray_error_deg"] = angle_deg(trace["ray"], true_ray)
        if out["selected"] and not out["wrong"]:
            joints = result["proposal"]["actions"]["joints_rad"]
            out["arm"], out["angle_error_deg"] = arm_error(joints, point, tip)
            R, t = sc.true_camera(joints["head_pitch_joint"], joints["head_yaw_joint"])
            out["head_error_deg"] = angle_deg(R[:, 2], point - t)
            if separate:  # replace one input at a time by the answer key
                for name, ray, distance in (("true_range", trace["ray"], key["true_range_m"]),
                                            ("true_ray", true_ray, None), ("true_both", true_ray, key["true_range_m"])):
                    p = base.plan(ray.copy(), obs["capture"], distance)
                    if p["status"] == "planned":
                        out["angle_" + name] = arm_error(p["joints_rad"], point, tip)[1]
    return out


def summarise(records):
    solvable = [r for r in records if not r["refuse"]]
    refuse = [r for r in records if r["refuse"]]
    selected = [r for r in records if r["selected"]]
    bad = [r for r in refuse if r["category"] == "bad_data"]
    table = {}
    for arm in ("left", "right"):
        for d in sc.RANGES:
            rows = [r for r in solvable if r.get("arm") == arm and r["range"] == d]
            table[f"{arm}@{d}m"] = {"all_errors": spread([r["angle_error_deg"] for r in rows]),
                                    **{k: spread([r["angle_"+k] for r in rows if "angle_"+k in r])
                                       for k in ("true_range", "true_ray", "true_both")}}
    rows = [r for r in solvable if "angle_error_deg" in r]
    by_type = defaultdict(list)
    for r in records:
        by_type[r["category"]].append(r)
    return {
        "scenes": len(records),
        "angle_error_deg": {"by_arm_and_true_range": table, "all": spread([r["angle_error_deg"] for r in rows])},
        "head_error_deg": spread([r["head_error_deg"] for r in rows]),
        "ray_error_deg": {"all": spread([r["ray_error_deg"] for r in solvable if "ray_error_deg" in r]),
                          "part_hidden": spread([r["ray_error_deg"] for r in solvable
                                                 if "ray_error_deg" in r and r["category"] == "part_hidden"]),
                          "not_hidden": spread([r["ray_error_deg"] for r in solvable
                                                if "ray_error_deg" in r and r["category"] != "part_hidden"])},
        "wrong_target_rate": rate(sum(r["wrong"] for r in selected), len(selected)),
        "wrong_target_rate_without_label_check": rate(
            *(sum(r.get("without_label_check", r)[k] for r in records) for k in ("wrong", "selected"))),
        "wrong_object_picked_in_solvable": rate(sum(r["wrong"] for r in solvable), sum(r["selected"] for r in solvable)),
        "correct_refusal_rate": {**rate(sum(not r["selected"] for r in refuse), len(refuse)),
                                 "right_reason": sum(not r["selected"] and r["right_reason"] for r in refuse)},
        "false_refusal_rate": rate(sum(not r["selected"] for r in solvable), len(solvable)),
        "false_refusal_reasons": dict(Counter(f'{r["category"]}: {r["reason"]}' for r in solvable if not r["selected"])),
        "invalid_input_reject_rate": rate(sum(r["reason"] == "invalid_input" for r in bad), len(bad)),
        "rotation_error_deg_max": max((r["rotation_error_deg"] for r in records if "rotation_error_deg" in r), default=None),
        "translation_error_m_max": max((r["translation_error_m"] for r in records if "translation_error_m" in r), default=None),
        "by_type": {k: {"n": len(v), "proposed": sum(r["selected"] for r in v), "wrong": sum(r["wrong"] for r in v),
                        "reasons": dict(Counter(r["reason"] for r in v if r["reason"]))} for k, v in by_type.items()},
        "beyond_pitch_runtime_still_plans": rate(
            sum(bool(r.get("runtime_plans")) for r in by_type["beyond_pitch"]), len(by_type["beyond_pitch"])),
    }


def roundtrip():
    """project(unproject(uv)) over the image; the far corners have no solution and are counted, not hidden."""
    cam = bl.Fisheye()
    u, v = np.meshgrid(np.r_[np.arange(0, 1280, 8), 1280.], np.r_[np.arange(0, 720, 8), 720.])
    uv = np.stack([u, v], -1)
    error = np.linalg.norm(cam.project(cam.unproject(uv)) - uv, axis=-1)
    good = np.isfinite(error)
    named = {"centre": (640, 360), "left": (0, 360), "right": (1280, 360), "top": (640, 0), "bottom": (640, 720),
             "top_left": (0, 0), "top_right": (1280, 0), "bottom_left": (0, 720), "bottom_right": (1280, 720)}
    points = {k: float(np.linalg.norm(cam.project(cam.unproject(p)) - p)) for k, p in named.items()}
    return {"roundtrip_px_max": float(error[good].max()), "grid_points": int(good.size),
            "points_without_solution": int((~good).sum()), "theta_max_deg": math.degrees(cam.theta_max),
            "named": {k: None if math.isnan(v) else v for k, v in points.items()}}


CV2_CODE = """
import importlib.util, json, sys, cv2, numpy as np
s = importlib.util.spec_from_file_location("g", sys.argv[1]); g = importlib.util.module_from_spec(s); s.loader.exec_module(g)
uv = json.load(sys.stdin)
print(json.dumps({"cv2": cv2.__version__, "rays": [g.optical_ray(p, (1280, 720), sys.argv[2])["unit_xyz"] for p in uv]}))
"""


def cross_check(python):
    """Compare with the runtime optical_ray (cv2.fisheye) in an environment that already has cv2."""
    cam = bl.Fisheye()
    uv = [[float(u), float(v)] for u in np.linspace(0, 1280, 33) for v in np.linspace(0, 720, 19)]
    done = subprocess.run([python, "-B", "-c", CV2_CODE, str(sc.ROOT / "assistant/app/ai_modules/vision/openai_grounding.py"),
                           str(sc.CALIBRATION)], input=json.dumps(uv), capture_output=True, text=True, check=True)
    theirs = json.loads(done.stdout)
    ours = cam.unproject(uv)
    rows = [(p, angle_deg(a, b)) for p, a, b in zip(uv, ours, theirs["rays"], strict=True) if np.all(np.isfinite(a))]
    lost = [{"uv": p, "runtime_ray": b} for p, a, b in zip(uv, ours, theirs["rays"], strict=True) if not np.all(np.isfinite(a))]
    return {"cv2": theirs["cv2"], "points": len(rows), "max_angle_deg": max(r[1] for r in rows),
            "no_solution_here_but_runtime_returns_a_ray": lost}


def calibration_sensitivity(jobs):
    """Hypothetical errors we cannot measure yet: true ray and range, but the mount or the waist is off."""
    base, out = _base(), []
    for spec, name, axis, deg in jobs:
        obs, truth = {}, sc.true_camera(*spec["q0"])
        point = np.array(spec["objects"][0]["pos"])
        turn = sc.Rotation.from_rotvec(np.radians(deg) * np.eye(3)[axis]).as_matrix()
        if name == "mount":  # the real camera is turned in its own frame, the planner believes the nominal mount
            seen, after = (truth[0] @ turn).T @ (point - truth[1]), point
        else:  # the waist turns between the picture and the pointing
            seen, after = truth[0].T @ (point - truth[1]), turn.T @ point
        q = {"head_pitch_joint": spec["q0"][0], "head_yaw_joint": spec["q0"][1]}
        capture = {"rpc_midpoint_proxy_monotonic_s": 0., "state_near_rpc_midpoint_proxy": {"received_monotonic_s": 0., "q_rad": q}}
        plan = base.plan(seen, capture, spec["key"]["true_range_m"])
        if plan["status"] == "planned":
            out.append((f"{name}_{deg}deg_about_{'xyz'[axis]}", arm_error(plan["joints_rad"], after, base.control["ee_offset_m"])[1]))
    return out


def latency(scene_specs, warmup=5):
    """Batch 1, one process. Times are taken around the real functions."""
    base, ns = bl.Baseline(), Counter()

    @contextlib.contextmanager
    def timed(owner, name, bucket):
        real = getattr(owner, name)

        def wrapper(*a, **k):
            t = time.perf_counter_ns()
            try:
                return real(*a, **k)
            finally:
                ns[bucket] += time.perf_counter_ns() - t
        setattr(owner, name, wrapper)
        try:
            yield
        finally:
            setattr(owner, name, real)

    rows = []
    with timed(base, "recognise", "recognition"), timed(bl.geometry, "solve_head_point", "ik_head"), \
            timed(bl.geometry, "point_arm", "ik_arm"):
        for i, spec in enumerate(scene_specs):
            obs, _ = sc.observe(spec)
            ns.clear()
            t = time.perf_counter_ns()
            result = base.propose(obs)
            total = time.perf_counter_ns() - t
            if i >= warmup and result["status"] == "proposed":
                ik = ns["ik_head"] + ns["ik_arm"]
                rows.append({"total": total, "recognition": ns["recognition"], "ik": ik,
                             "geometry": total - ns["recognition"] - ik})
    return {"n": len(rows), "warmup_excluded": warmup, "batch": 1, "note": "synthetic detector, not the cloud model",
            **{k: {"p50_ms": round(float(np.percentile([r[k] for r in rows], 50)) / 1e6, 2),
                   "p95_ms": round(float(np.percentile([r[k] for r in rows], 95)) / 1e6, 2)}
               for k in ("total", "recognition", "geometry", "ik")}}


_BASE = None


def _base():
    global _BASE
    _BASE = _BASE or bl.Baseline()
    return _BASE


class WithoutLabelCheck(bl.Baseline):
    """Ablation: what would be pointed at if the runtime label check did not exist."""

    def recognise(self, image, query):
        return bl.choose(bl.detect(image), query, self.camera.wh)


def _score(spec):
    record = score(spec, _base(), separate=True)
    if record["reason"] == "label_contradiction":
        other = score(spec, WithoutLabelCheck())
        record["without_label_check"] = {"selected": other["selected"], "wrong": other["wrong"]}
    return record


def _pixels(spec):
    return hashlib.sha256(sc.render(spec)[0].tobytes()).hexdigest()


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--split", choices=list(sc.SPLITS), required=True)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--extras", action="store_true", help="round trip, sensitivity, latency")
    a.add_argument("--cv2-python", help="existing interpreter with cv2, for the cross-check")
    args = a.parse_args()
    if HERE.parents[2] in args.out.resolve().parents:
        a.error("results stay out of the repo")
    specs = sc.specs(args.split)
    frozen = json.loads((HERE / "p02_split.json").read_text())["splits"][args.split]
    if sc.digest(specs) != frozen["spec_sha256"]:
        a.error("scenes differ from the frozen split")
    target = args.out / f"{args.split}.json"
    if args.split != "dev" and target.exists():
        a.error(f"{args.split} was already opened")
    args.out.mkdir(parents=True, exist_ok=True)
    with Pool(4) as pool:
        records = pool.map(_score, specs, chunksize=4)
        images = pool.map(_pixels, specs, chunksize=8)
        report = {"split": args.split, "label": "synthetic scenes, nominal mount, assumed range", **frozen,
                  "image_sha256": hashlib.sha256("".join(images).encode()).hexdigest(),
                  "code_sha256": {n: hashlib.sha256((HERE / n).read_bytes()).hexdigest()
                                  for n in ("baseline.py", "scenes3d.py", "measure_p02.py")},
                  "tuned": bl.TUNED, "metrics": summarise(records)}
        if args.extras:
            easy = [s for s in specs if s["category"] == "plain"]
            jobs = [(s, *c) for s in easy[::2] for c in (("mount", 1, 2), ("mount", 1, 5), ("mount", 0, 5),
                                                         ("mount", 2, 5), ("waist", 2, 5), ("waist", 2, 10))]
            groups = defaultdict(list)
            for part in pool.map(calibration_sensitivity, [jobs[i::8] for i in range(8)]):
                for name, value in part:
                    groups[name].append(value)
            report["hypothetical_calibration_errors_deg"] = {k: spread(v) for k, v in sorted(groups.items())}
    if args.extras:
        report["roundtrip"] = roundtrip()
        report["latency_ms"] = latency([s for s in specs if s["category"] in ("plain", "same_colour")][:65])
        if args.cv2_python:
            report["cv2_cross_check"] = cross_check(args.cv2_python)
    report["records"] = records
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "records"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
