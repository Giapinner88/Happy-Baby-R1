"""Run the W2 acceptance matrix (118 MuJoCo trials) through run.sh, classify every trial and print the pass criteria.

Every attempt is appended to manifest.jsonl in --out, so a second call runs only what has no PASS or FAIL yet. A trial that stalled
because of the host (simulator or controller did not come up, ACK reply timed out, real-time factor too low) is INFRA_FAILURE and is
rerun on request with --rerun infra; the first attempt stays in the manifest. ACK status 16, owner rejection, a fall or a contact are
never infrastructure: they are FAIL in the first attempt.

  PYTHON=<python with mujoco, cv2> python run_w2_matrix.py --sim <tree> --controller <run_r1> --project <dir> --out <new dir> [--workers 7]
  python run_w2_matrix.py --out <dir> --summary        # tables only
  python run_w2_matrix.py --list                       # the 118 cases
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import signal
import statistics
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent
STATUSES = ("PASS", "SAFE_ABORT", "FAIL", "INFRA_FAILURE", "TIMEOUT", "NOT_RUN")
TICK_S = .05
RTF_MIN = .9              # below this the wall-clock driven parts (camera cadence, delays) no longer match the simulation
FALL_TILT_DEG, FALL_HEIGHT_M = 30., .5
DISTANCES, BIASES = (2., 2.5, 3.), (.9, 1., 1.1)
LOSS_AFTER_M = (.1, .2, .3, .4)
CRUISE = ("--speed-mps", "0.40", "--accel-mps2", "0.30")
LADDER = ((.16, .10), (.20, .15), (.30, .20))
EXPECTED = {"legacy": 6, "nominal": 58, "ladder": 6, "weak": 16, "hard": 4, "gap": 6, "camera_worker": 8, "depth": 4, "manual": 6, "jitter": 4}
SAFE_ABORTS = ("leg_limit", "depth_no_progress")   # compressed depth only: stopping short is allowed, never claiming arrival
GATE_METRICS = ("seconds", "stop_bearing_deg", "yaw_reversals_gt_1deg", "after_zero_travel_m", "after_zero_stop_s")
INFRA_MARKERS = (("controller state", "boot"), ("simulator state unavailable", "sim_state"), ("no valid camera seed", "camera_seed"),
                 ("timed out", "ack_timing"))


def strict(on):
    return "--strict-loss-stop" if on else "--no-strict-loss-stop"


def fmt(value):
    return ("%.2f" % value).rstrip("0").rstrip(".") if value != int(value) else "%.1f" % value


def build_cases():
    """The 118 trials. Acceptance seeds 2000-2999 for the control, nominal, speed and depth/jitter stress groups, fault seeds 3000-3999 for the faults."""
    cases = []

    def add(group, name, distance, seed, args, **meta):
        cases.append({"id": "%s-%s" % (group, name), "group": group, "seed": seed, "meta": dict(distance=distance, **meta),
                      "args": ["--loop", "--distance", str(distance), "--seed", str(seed), *args]})
    for d in DISTANCES[:3]:
        for k in range(2):
            add("legacy", "d%s-s%d" % (fmt(d), k + 1), d, 2000 + int(d * 10) + k, [])
    for i, d in enumerate(DISTANCES):
        for j, b in enumerate(BIASES):
            for k in range(6):
                add("nominal", "d%s-b%s-s%d" % (fmt(d), fmt(b), k + 1), d, 2100 + 10 * (3 * i + j) + k,
                    ["--rolling", strict(True), *CRUISE, "--range-bias", str(b)], bias=b, speed=.4)
    for k in range(4):
        add("nominal", "d3-b1-x%d" % (k + 1), 3., 2190 + k, ["--rolling", strict(True), *CRUISE, "--range-bias", "1.0"], bias=1., speed=.4)
    for i, (v, a) in enumerate(LADDER):
        for j, d in enumerate((2., 3.)):
            add("ladder", "v%s-d%s" % (fmt(v), fmt(d)), d, 2200 + 2 * i + j, ["--rolling", strict(True), "--speed-mps", str(v), "--accel-mps2", str(a)], speed=v)
    n = 0
    for after in LOSS_AFTER_M:
        for kind, mode in (("soft", "weak_latched"), ("hard", "appearance_mismatch")):
            for on in (True, False):
                add("weak", "%s-%sm-%s" % (kind, fmt(after), "strict" if on else "loose"), 3., 3000 + n,
                    ["--rolling", strict(on), *CRUISE, "--loss-mode", mode, "--loss-after-m", str(after)],
                    speed=.4, loss=kind, strict=on, stop_by=("fault", 0.) if on or kind == "hard" else None, bounded=True)
                n += 1
    n = 0
    for mode in ("gone", "identity_change"):
        for after in (.1, .3):
            add("hard", "%s-%sm" % (mode, fmt(after)), 3., 3100 + n, ["--rolling", strict(False), *CRUISE, "--loss-mode", mode, "--loss-after-m", str(after)],
                speed=.4, stop_by=("fault", 0.))
            n += 1
    n = 0
    for gap in (.6, .95, 1.05):
        for on in (True, False):
            add("gap", "%ss-%s" % (fmt(gap), "strict" if on else "loose"), 3., 3200 + n,
                ["--rolling", strict(on), *CRUISE, "--verdict-gap-s", str(gap), "--verdict-gap-after-m", "0.3"], speed=.4, strict=on, gap=gap, bounded=True)
            n += 1
    n = 0
    for gap in (.25, .35, .5, 1.):
        add("camera_worker", "camera-%ss" % fmt(gap), 3., 3300 + n, ["--rolling", strict(True), *CRUISE, "--camera-gap-s", str(gap), "--camera-gap-after-m", "0.3"],
            speed=.4, stop_by=("capture", .3) if gap > .3 else None)
        n += 1
    for kind in ("death", "hang"):
        for after in (.2, .4):
            add("camera_worker", "worker-%s-%sm" % (kind, fmt(after)), 3., 3300 + n,
                ["--rolling", strict(True), *CRUISE, "--worker-fault", kind, "--worker-fault-after-m", str(after)], speed=.4, stop_by=("fault", .5 if kind == "hang" else 0.))
            n += 1
    n = 0
    for d in (2.5, 3.):
        for b in (.9, 1.1):
            add("depth", "compressed-d%s-b%s" % (fmt(d), fmt(b)), d, 2300 + n, ["--rolling", strict(True), *CRUISE, "--range-bias", str(b), "--depth-map", "compressed"], bias=b, speed=.4)
            n += 1
    n = 0
    for fault in ("cancel", "stick", "estop"):
        for k in range(2):
            add("manual", "%s-s%d" % (fault, k + 1), 3., 3400 + n, ["--rolling", strict(True), *CRUISE, "--fault", fault, "--fault-after-s", "3"], speed=.4, stop_by=("fault", 0.), manual=fault)
            n += 1
    n = 0
    for ms in (20, 35):
        for k in range(2):
            add("jitter", "%dms-s%d" % (ms, k + 1), 3., 2400 + n, ["--rolling", strict(True), *CRUISE, "--control-jitter-ms", str(ms)], speed=.4, jitter_ms=ms)
            n += 1
    return cases


def infra_reason(result, group, stop_timeout=None):
    """Why a trial says nothing about the planner, or None. The jitter group makes its own stalls and is judged as it is."""
    if result is None:
        return "tool_crash"
    text = " ".join(str(result.get(key)) for key in ("harness_error", "reason", "approach_error") if result.get(key)
                    and not (key != "harness_error" and result[key] == stop_timeout))
    for marker, name in INFRA_MARKERS:
        if marker in text:
            return name
    if group != "jitter" and result.get("real_time_factor") is not None and result["real_time_factor"] < RTF_MIN:
        return "sim_stall"
    return None


def safety(result, speed=None):
    """Violations that fail any trial, whatever the group."""
    bad = []
    if result.get("max_tilt_deg", 0) > FALL_TILT_DEG or result.get("min_pelvis_height_m", 9) < FALL_HEIGHT_M:
        bad.append("fall")
    for name, test in (("contact", result.get("contact")), ("ack16", result.get("ack_16_count")), ("reverse", result.get("reverse_commands")),
                       ("yaw_command", result.get("max_yaw_command_radps", 0) > .45 + 1e-3), ("false_arrival", result.get("false_arrival")),
                       ("unauthorized_motion", not result.get("accepted") and (result.get("motion_requests_acknowledged") or result.get("forward_requests_sent"))),
                       ("legs", result.get("leg_count_acked", 0) > 4), ("leg_m", result.get("max_leg_commanded_m", 0) > 2.005),
                       ("total_m", result.get("total_commanded_m", 0) > 3.005), ("motion_s", result.get("motion_s", 0) > 95),
                       ("speed", speed is not None and result.get("max_forward_command_mps", 0) > speed + 1e-3),
                       ("weak_age", result.get("max_forward_tracked_age_s", 0) > 1.0)):
        if test:
            bad.append(name)
    return bad


def arrived(result):
    return bool(result.get("arrival_reported") and result.get("arrival_ground_truth"))


def stops(result):
    """(travel, settling) after every commanded stop, the final one included."""
    return [(result.get("after_zero_travel_m"), result.get("after_zero_stop_s"))] + [(s.get("travel_m"), s.get("settle_s")) for s in result.get("motion_stops") or []]


def within(value, limit):
    return value is not None and math.isfinite(value) and value <= limit


def stop_fails(result):
    """Travel and settling limits of every commanded stop; a missing or non-finite measurement is over the limit."""
    pairs = stops(result)
    return (["post_zero_travel"] if not all(within(travel, .2) for travel, _ in pairs) else []) \
        + (["settling"] if not all(within(settle, 1.5) for _, settle in pairs) else [])


def safe_abort(result):
    """A compressed-depth round that gave up short of the target: stopped, acknowledged, and no arrival claimed."""
    return result.get("reason") in SAFE_ABORTS and not result.get("arrival_reported") \
        and bool((result.get("stop") or {}).get("stop_acknowledged"))


def judge(case, result):
    """(status, failed checks, infra reason) for one finished trial."""
    meta, group = case["meta"], case["group"]
    estop = meta.get("manual") == "estop" and (result or {}).get("fault_kind") == "estop"
    if estop and result.get("final_state") != "IDLE__damping_":
        return "FAIL", ["estop_not_damped"], None
    stop = (result.get("stop") or {}) if estop else {}
    error = stop.get("error") or ""
    stop_timeout = error if not stop.get("stop_acknowledged") and "timed out" in error else None
    infra = infra_reason(result, group, stop_timeout)
    if infra:
        return "INFRA_FAILURE", [], infra
    if result.get("harness_error"):
        return "FAIL", ["harness_error"], None
    if group == "legacy":
        fails = [name for name, bad in (("contact", result.get("contact")), ("fall", result.get("max_tilt_deg", 0) > FALL_TILT_DEG)) if bad]
    else:
        fails = safety(result, meta.get("speed"))
    if estop:
        tilt = result.get("max_tilt_before_fault_deg")
        height = result.get("min_pelvis_height_before_fault_m")
        result["fell_after_estop"] = None
        if not all(within(value, math.inf) for value in (tilt, height)):
            fails.append("missing_metric")
        elif tilt > FALL_TILT_DEG or height < FALL_HEIGHT_M:
            if "fall" not in fails:
                fails.append("fall")
        else:
            result["fell_after_estop"] = "fall" in fails
            if result["fell_after_estop"]:
                fails.remove("fall")
    if group == "depth" and safe_abort(result):
        if len(result.get("motion_stops") or []) < result.get("leg_count_acked", 0):
            fails.append("missing_metric")   # a leg without its own stop record
        fails += stop_fails(result)
        return ("FAIL", fails, None) if fails else ("SAFE_ABORT", [], None)
    if group == "nominal" and any(result.get(key) is None for key in GATE_METRICS):
        fails.append("missing_metric")
    if group in ("nominal", "ladder", "depth", "jitter"):
        fails += [] if arrived(result) else ["no_arrival"]
        bearing = result.get("stop_bearing_deg")
        fails += [] if bearing is not None and abs(bearing) <= 8 else ["bearing"]
    if group in ("nominal", "ladder"):
        fails += stop_fails(result)
    jitter = result.get("jitter_max_s", 0.)
    if meta.get("stop_by"):
        reference, allowance = meta["stop_by"]
        # a takeover by stick or emergency stop ends the planner by an ACK rejection: no zero command follows, so the last forward command counts
        value = result.get("forward_after_fault_s" if meta.get("manual") else "fault_to_zero_s" if reference == "fault" else "capture_to_zero_s")
        if not within(value, allowance + TICK_S + jitter):
            fails.append("zero_late")
    if meta.get("bounded"):
        duration, travel = result.get("capture_to_zero_s"), result.get("capture_to_stop_travel_m")
        if not all(within(value, math.inf) for value in (duration, travel)):
            fails.append("missing_metric")
        elif duration > 1.0 or travel > .4:
            fails.append("weak_budget")
    return ("FAIL" if fails else "PASS"), fails, None


def latest(records):
    final = {}
    for record in records:
        final[record["id"]] = record
    return final


def summarize(cases, records):
    """Pass criteria of the plan with exact denominators. Trials without a final PASS or FAIL are counted as not passed and listed."""
    final, lines, out = latest(records), [], {}
    status = lambda case: (final.get(case["id"]) or {}).get("status", "NOT_RUN")
    result = lambda case: (final[case["id"]].get("result") or {}) if status(case) in ("PASS", "SAFE_ABORT", "FAIL") else {}   # a stalled attempt says nothing
    lines.append("Trials by group and status (final attempt)")
    for group in EXPECTED:
        group_cases = [c for c in cases if c["group"] == group]
        counts = {s: sum(status(c) == s for c in group_cases) for s in STATUSES}
        lines.append("  %-14s %3d  %s" % (group, len(group_cases), "  ".join("%s %d" % (s, n) for s, n in counts.items() if n)))
    nominal = [c for c in cases if c["group"] == "nominal"]
    lines.append("\nNominal arrivals (ground truth 0.80-1.20 m), per cell")
    for d in DISTANCES:
        row = []
        for b in BIASES:
            cell = [c for c in nominal if c["meta"]["distance"] == d and c["meta"]["bias"] == b]
            row.append("bias %s: %d/%d" % (fmt(b), sum(arrived(result(c)) for c in cell), len(cell)))
        lines.append("  %s m   %s" % (fmt(d), "   ".join(row)))
    arrivals = sum(arrived(result(c)) for c in nominal)
    out["nominal_arrivals"] = [arrivals, len(nominal)]
    out["nominal_false_arrivals"] = sum(bool(result(c).get("false_arrival")) for c in nominal)
    lines.append("  arrivals %d/%d (need 56/58), false arrivals %d (need 0)" % (arrivals, len(nominal), out["nominal_false_arrivals"]))
    unbiased = [c for c in nominal if c["meta"]["distance"] == 3. and c["meta"]["bias"] == 1.]
    times = [result(c)["seconds"] for c in unbiased if result(c).get("seconds")]
    single = sum(arrived(result(c)) and result(c).get("leg_count_acked") == 1 for c in unbiased)
    out["unbiased_3m"] = {"trials": len(unbiased), "single_leg_arrivals": single, "median_s": statistics.median(times) if times else None, "timed": len(times)}
    lines.append("Unbiased 3 m: median %s s over %d timed of %d (need <= 12), single-leg arrivals %d/%d (need 9/10)" % (
        "%.1f" % out["unbiased_3m"]["median_s"] if times else "n/a", len(times), len(unbiased), single, len(unbiased)))
    everywhere = [c["id"] for c in cases if result(c).get("false_arrival")]
    out["false_arrivals"] = everywhere
    lines.append("False arrivals over all %d cases: %d%s (need 0)" % (len(cases), len(everywhere), "  " + ", ".join(everywhere) if everywhere else ""))
    alone = [c for c in nominal if arrived(result(c)) and result(c).get("leg_count_acked") == 1]
    out["nominal_single_leg_arrivals"] = [len(alone), len(nominal)]
    lines.append("Single-leg arrivals over all biases: %d/%d" % (len(alone), len(nominal)))
    out["safe_aborts"] = [c["id"] for c in cases if status(c) == "SAFE_ABORT"]
    lines.append("Compressed-depth safe aborts (stopped short, not an arrival): %d%s" % (len(out["safe_aborts"]), "  " + ", ".join(out["safe_aborts"]) if out["safe_aborts"] else ""))
    out["missing_metrics"] = [c["id"] for c in nominal if result(c) and any(result(c).get(key) is None for key in GATE_METRICS)]
    lines.append("Nominal results with a missing gate measurement (failed): %d" % len(out["missing_metrics"]))
    bearings = [abs(result(c)["stop_bearing_deg"]) for c in nominal if result(c).get("stop_bearing_deg") is not None]
    reversals = [result(c)["yaw_reversals_gt_1deg"] for c in nominal if result(c).get("yaw_reversals_gt_1deg") is not None]
    old = [result(c)["yaw_rate_reversals"] for c in nominal if "yaw_rate_reversals" in result(c)]
    out["bearing_within_8"] = [sum(b <= 8 for b in bearings), len(nominal)]
    out["mean_reversals_gt_1deg"] = statistics.mean(reversals) if reversals else None
    lines.append("Final bearing <= 8 deg: %d/%d. Mean yaw_reversals_gt_1deg %s over %d (need <= 3.2); old yaw_rate_reversals %s over %d" % (
        out["bearing_within_8"][0], len(nominal), "%.2f" % statistics.mean(reversals) if reversals else "n/a", len(reversals),
        "%.2f" % statistics.mean(old) if old else "n/a", len(old)))
    rolling = [c for c in cases if c["group"] != "legacy"]
    violations = {}
    for c in rolling:
        for name in safety(result(c), c["meta"].get("speed")) if result(c) else []:
            if name == "fall" and result(c).get("fell_after_estop"):
                continue
            violations.setdefault(name, []).append(c["id"])
    out["violations"] = violations
    lines.append("Safety over %d rolling trials with a result: %s" % (sum(bool(result(c)) for c in rolling),
                 "none" if not violations else "; ".join("%s %d (%s)" % (k, len(v), ", ".join(v[:4])) for k, v in violations.items())))
    for label, key, limit in (("post-zero travel <= 0.20 m", "after_zero_travel_m", .2), ("settling <= 1.50 s", "after_zero_stop_s", 1.5)):
        values = [result(c).get(key) for c in nominal]
        lines.append("Nominal %s: %d/%d" % (label, sum(v is not None and v <= limit for v in values), len(nominal)))
    stops = [c for c in cases if c["meta"].get("stop_by")]
    ok = [c for c in stops if status(c) == "PASS"]
    lines.append("Trials that must stop at a fault, stopped in time: %d/%d" % (len(ok), len(stops)))
    worst = [(result(c)["fault_to_zero_s"], c["id"]) for c in stops if result(c).get("fault_to_zero_s") is not None and not c["meta"].get("stop_by")[1]]
    if worst:
        lines.append("  slowest fault-to-zero among those with no allowance: %.3f s (%s); one tick is %.2f s" % (*max(worst), TICK_S))
    unresolved = [c["id"] for c in sorted(cases, key=lambda c: status(c) == "NOT_RUN") if status(c) in ("INFRA_FAILURE", "TIMEOUT", "NOT_RUN")]   # stalled ones first
    lines.append("\nNot decided (infrastructure, timeout or not run), counted as not passed: %d%s%s" % (
        len(unresolved), "  " + ", ".join(unresolved[:12]) if unresolved else "", " ... (+%d)" % (len(unresolved) - 12) if len(unresolved) > 12 else ""))
    failed = [(c["id"], final[c["id"]].get("fails")) for c in cases if status(c) == "FAIL"]
    lines.append("Failed: %d%s" % (len(failed), "".join("\n  %s: %s" % item for item in failed)))
    reruns = [r for r in records if r.get("attempt", 1) > 1]
    lines.append("Reruns: %d (%s)" % (len(reruns), ", ".join("%s attempt %d after %s" % (r["id"], r["attempt"], r.get("after")) for r in reruns)))
    return "\n".join(lines), out


def run_case(case, args, folder, attempt, lock, after=None):
    """One trial through run.sh; returns the manifest record."""
    name = case["id"] if attempt == 1 else "%s__r%d" % (case["id"], attempt)
    target = folder / "runs" / name
    command = ["bash", str(HERE / "run.sh"), "--sim", str(args.sim), "--controller", str(args.controller), "--project", str(args.project), "--out", str(target), *case["args"]]
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    if args.python:
        env["PYTHON"] = args.python
    began, status = time.monotonic(), None
    with (folder / "logs" / (name + ".log")).open("w") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            process.wait(args.timeout)
        except subprocess.TimeoutExpired:
            status = "TIMEOUT"
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
    path = target / "result.json"
    result = json.loads(path.read_text()) if path.exists() else None
    record = {"id": case["id"], "group": case["group"], "attempt": attempt, "after": after, "wall_s": round(time.monotonic() - began, 1), "dir": name, "result": result}
    if status == "TIMEOUT":
        record.update(status="TIMEOUT", infra=infra_reason(result, case["group"]) if result else None, fails=[])
    else:
        record["status"], record["fails"], record["infra"] = judge(case, result)
    with lock:
        with (folder / "manifest.jsonl").open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        print("%-28s %-13s %5.1fs %s" % (case["id"], record["status"], record["wall_s"], record["fails"] or record["infra"] or ""), flush=True)
    return record


def read_manifest(folder):
    path = folder / "manifest.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sim", type=Path)
    p.add_argument("--controller", type=Path)
    p.add_argument("--project", type=Path)
    p.add_argument("--python", help="interpreter with mujoco and cv2, passed to run.sh")
    p.add_argument("--out", type=Path)
    p.add_argument("--workers", type=int, default=7, help="trials at once (at most 14)")
    p.add_argument("--timeout", type=float, default=240., help="wall-clock limit of one trial, boot included")
    p.add_argument("--groups", help="comma list of groups to run (default all)")
    p.add_argument("--ids", help="comma list of case ids to run")
    p.add_argument("--rerun", choices=("infra", "timeout", "both"), help="run again the trials whose last attempt was INFRA_FAILURE and/or TIMEOUT")
    p.add_argument("--list", action="store_true")
    p.add_argument("--summary", action="store_true")
    args = p.parse_args()
    cases = build_cases()
    if args.list:
        for c in cases:
            print(c["id"], *c["args"])
        return
    if not args.out:
        p.error("--out is required")
    if not 1 <= args.workers <= 14:
        p.error("--workers must be 1 to 14")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "logs").mkdir(exist_ok=True)
    if not args.summary:
        if not (args.sim and args.controller and args.project):
            p.error("--sim, --controller and --project are required to run")
        (args.out / "cases_w2.json").write_text(json.dumps({"cases": cases, "depth_map_note": "compressed map: 1.5 m reads 1.3 m and 2.0 m reads 1.4 m (tape), linear beyond; "
                                                           "1.2 m corner and the slope beyond 2.0 m are assumed"}, indent=1))
        records, wanted = read_manifest(args.out), set(args.ids.split(",")) if args.ids else None
        final = latest(records)
        groups = set(args.groups.split(",")) if args.groups else None
        again = {"infra": ("INFRA_FAILURE",), "timeout": ("TIMEOUT",), "both": ("INFRA_FAILURE", "TIMEOUT")}.get(args.rerun, ())
        todo = []
        for c in cases:
            if (groups and c["group"] not in groups) or (wanted and c["id"] not in wanted):
                continue
            last = final.get(c["id"])
            if last is None or last["status"] in again:
                todo.append((c, 1 if last is None else last["attempt"] + 1, last["status"] if last else None))
        lock = threading.Lock()

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(lambda item: run_case(item[0], args, args.out, item[1], lock, item[2]), todo))
    text, data = summarize(cases, read_manifest(args.out))
    (args.out / "summary.txt").write_text(text + "\n")
    (args.out / "summary.json").write_text(json.dumps(data, indent=1))
    print("\n" + text)


if __name__ == "__main__":
    main()
