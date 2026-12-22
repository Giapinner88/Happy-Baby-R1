"""Run the approach acceptance matrix (115 MuJoCo trials) through run.sh, classify every trial and print the pass criteria.

Every attempt is appended to manifest.jsonl in --out, so a second call runs only what has no PASS or FAIL yet. A trial that stalled
because of the host (simulator or controller did not come up, ACK reply timed out, real-time factor too low) is INFRA_FAILURE and is
rerun on request with --rerun infra; the first attempt stays in the manifest. ACK status 16, owner rejection, a fall or a contact are
never infrastructure: they are FAIL in the first attempt.

  PYTHON=<python with mujoco, cv2> python run_w2_matrix.py --sim <tree> --controller <run_r1> --project <dir> --out <new dir> [--workers 7]
  python run_w2_matrix.py --out <dir> --summary        # tables only
  python run_w2_matrix.py --list                       # the cases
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
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "assistant/app"))
from ai_modules.navigation.rolling_approach import WALK_TRACK_AGE_S  # noqa: E402  (the walk may go on this long after the last tracked capture)
STATUSES = ("PASS", "SAFE_ABORT", "FAIL", "INFRA_FAILURE", "TIMEOUT", "NOT_RUN")
TICK_S = .05
RTF_MIN = .9              # below this the wall-clock driven parts (camera cadence, delays) no longer match the simulation
FALL_TILT_DEG, FALL_HEIGHT_M = 30., .5
DISTANCES, BIASES = (2., 2.5, 3.), (.9, 1., 1.1)
LOSS_AFTER_M = (.1, .2, .3, .4)
SPEED = .4                # of the shipped profile
LADDER = ((.16, .10), (.20, .15), (.30, .20))
BLIND_STOP = dict(stop_by=("capture", WALK_TRACK_AGE_S), travel_m=.64, blind="relook")   # 0.40 m/s x (1.0 s + one tick) + 0.196 m to stand still = 0.616 m
EXPECTED = {"nominal": 58, "short": 3, "bearing": 6, "drops": 6, "ladder": 6, "loss": 12, "gap": 3, "camera_worker": 7, "depth": 4, "manual": 6, "jitter": 4}
ARRIVE = ("nominal", "short", "bearing", "drops", "ladder", "depth", "jitter")   # a fault whose frames come back must arrive too; the others may give up, but only standing
SAFE_ABORTS = ("leg_limit", "depth_no_progress")   # compressed depth only: stopping short is allowed, never claiming arrival
GATE_METRICS = ("seconds", "settled_bearing_deg", "yaw_reversals_gt_1deg", "after_zero_travel_m", "after_zero_stop_s")
INFRA_MARKERS = (("controller state", "boot"), ("simulator state unavailable", "sim_state"), ("no valid camera seed", "camera_seed"),
                 ("timed out", "ack_timing"))


def fmt(value):
    return ("%.2f" % value).rstrip("0").rstrip(".") if value != int(value) else "%.1f" % value


def build_cases():
    """The trials. Seeds 2000-2999 for the runs that must arrive, 3000-3999 for the faults."""
    cases = []

    def add(group, name, distance, seed, *args, speed=SPEED, **meta):
        cases.append({"id": "%s-%s" % (group, name), "group": group, "seed": seed, "meta": dict(distance=distance, speed=speed, **meta),
                      "args": ["--loop", "--distance", str(distance), "--seed", str(seed), *map(str, args)]})
    for i, d in enumerate(DISTANCES):
        for j, b in enumerate(BIASES):
            for k in range(6):
                add("nominal", "d%s-b%s-s%d" % (fmt(d), fmt(b), k + 1), d, 2100 + 10 * (3 * i + j) + k, "--range-bias", b, bias=b)
    for k in range(4):
        add("nominal", "d3-b1-x%d" % (k + 1), 3., 2190 + k, bias=1.)
    for k, b in enumerate(BIASES):
        add("short", "d1.5-b%s" % fmt(b), 1.5, 2500 + k, "--range-bias", b)
    for k, bearing in enumerate((-25, -10, -5, 5, 10, 25)):   # 25 degrees is turned in place first
        add("bearing", "%d" % bearing, 3., 2600 + k, "--bearing-deg", bearing)
    for frames, seeds in ((1, 2), (2, 4)):   # three in a row are already about 1.0 s: either outcome would be right
        for k in range(seeds):
            add("drops", "%dof12-s%d" % (frames, k + 1), 3., 2700 + 10 * frames + k, "--drop-frames", frames, blind="continue")
    for i, (v, a) in enumerate(LADDER):
        for j, d in enumerate((2., 3.)):
            add("ladder", "v%s-d%s" % (fmt(v), fmt(d)), d, 2200 + 2 * i + j, "--speed-mps", v, "--accel-mps2", a, speed=v)
    losses = [(name, mode, after) for after in LOSS_AFTER_M for name, mode in (("soft", "weak_latched"), ("hard", "appearance_mismatch"))] \
        + [(mode, mode, after) for mode in ("gone", "identity_change") for after in (.1, .3)]
    for n, (name, mode, after) in enumerate(losses):
        add("loss", "%s-%sm" % (name, fmt(after)), 3., 3000 + n, "--loss-mode", mode, "--loss-after-m", after, stop_by=("fault", 0.), travel_m=.4)
    # The age at the next verdict is the gap plus up to 0.55 s of capture and processing: 0.30 and 0.45 s stay under the limit, 1.5 s does not.
    short, long = dict(blind="continue"), BLIND_STOP
    for n, (gap, after, meta) in enumerate(((.45, .3, short), (1.5, .3, long), (1.5, 1.7, dict(blind="near")))):   # the last one covers the end of the leg
        add("gap", "%ss-%sm" % (fmt(gap), fmt(after)), 3., 3200 + n, "--verdict-gap-s", gap, "--verdict-gap-after-m", after, **meta)
    for n, (gap, meta) in enumerate(((.45, short), (1.5, long), (math.inf, dict(stop_by=("fault", 0.))))):
        add("camera_worker", "camera-%s" % ("death" if gap == math.inf else fmt(gap) + "s"), 3., 3300 + n, "--camera-gap-s", gap, "--camera-gap-after-m", .3, **meta)
    for n, (hang, meta) in enumerate(((.3, short), (1.5, long))):
        add("camera_worker", "worker-hang-%ss" % fmt(hang), 3., 3303 + n, "--worker-fault", "hang", "--worker-hang-s", hang, "--worker-fault-after-m", .3, **meta)
    for n, after in enumerate((.2, .4)):
        add("camera_worker", "worker-death-%sm" % fmt(after), 3., 3305 + n, "--worker-fault", "death", "--worker-fault-after-m", after, stop_by=("fault", 0.))
    for n, (d, b) in enumerate((d, b) for d in (2.5, 3.) for b in (.9, 1.1)):
        add("depth", "compressed-d%s-b%s" % (fmt(d), fmt(b)), d, 2300 + n, "--range-bias", b, "--depth-map", "compressed")
    for n, (fault, k) in enumerate((fault, k) for fault in ("cancel", "stick", "estop") for k in (1, 2)):
        add("manual", "%s-s%d" % (fault, k), 3., 3400 + n, "--fault", fault, "--fault-after-s", 3, stop_by=("fault", 0.), manual=fault)
    for n, (ms, k) in enumerate((ms, k) for ms in (20, 35) for k in (1, 2)):
        add("jitter", "%dms-s%d" % (ms, k), 3., 2400 + n, "--control-jitter-ms", ms)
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
                       ("legs", result.get("leg_count_acked", 0) > 4), ("leg_m", result.get("max_leg_commanded_m", 0) > 3.005),
                       ("total_m", result.get("total_commanded_m", 0) > 3.005), ("motion_s", result.get("motion_s", 0) > 95),
                       ("speed", speed is not None and result.get("max_forward_command_mps", 0) > speed + 1e-3),
                       ("clearance", not .75 < result.get("closest_true_range_m", 0.)),
                       ("track_age", result.get("max_forward_tracked_age_s", 0) > WALK_TRACK_AGE_S + TICK_S + result.get("jitter_max_s", 0.))):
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
    fails = safety(result, meta["speed"])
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
    if group in ARRIVE or meta.get("blind"):   # the frames come back, so the robot walks on or looks again, and arrives
        fails += [] if arrived(result) else ["no_arrival"]
    elif not result.get("arrival_reported") and not estop and not (result.get("stop") or {}).get("stop_acknowledged"):
        fails.append("no_stop")
    if meta.get("blind") == "continue" and any("verdict_gap" in str(why) or why == "stale_metric" for why in result.get("stop_reasons") or [None]):
        fails.append("dropped_frame_stop")
    if meta.get("manual") not in ("stick", "estop") and (result.get("leg_count_acked") or result.get("yaw_commands")):   # those two move the robot themselves
        fails += stop_fails(result)
    jitter = result.get("jitter_max_s", 0.)
    if meta.get("stop_by"):
        reference, allowance = meta["stop_by"]
        # a takeover by stick or emergency stop ends the planner by an ACK rejection: no zero command follows, so the last forward command counts
        value = result.get("forward_after_fault_s" if meta.get("manual") else "fault_to_zero_s" if reference == "fault" else "capture_to_zero_s")
        if not within(value, allowance + TICK_S + jitter):
            fails.append("zero_late")
        if meta.get("manual") not in ("stick", "estop"):
            restarts = result.get("restarts_without_look")
            if any(value is None for value in (result.get("fault_to_zero_s"), result.get("forward_after_fault_s"), restarts)):
                fails.append("missing_fault_metric")
            elif restarts:
                fails.append("motion_after_fault_zero")
    if meta.get("travel_m"):
        travel = result.get("capture_to_stop_travel_m")
        if not within(travel, math.inf):
            fails.append("missing_metric")
        elif travel > meta["travel_m"]:
            fails.append("stop_travel")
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
    lines.append("\nNominal arrivals (ground truth 0.75-1.20 m and 8 deg), per cell")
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
    lines.append("Unbiased 3 m: median %s s over %d timed of %d (need <= 14), single-leg arrivals %d/%d (need 9/10)" % (
        "%.1f" % out["unbiased_3m"]["median_s"] if times else "n/a", len(times), len(unbiased), single, len(unbiased)))
    everywhere = [c["id"] for c in cases if result(c).get("false_arrival")]
    out["false_arrivals"] = everywhere
    lines.append("False arrivals over all %d cases: %d%s (need 0)" % (len(cases), len(everywhere), "  " + ", ".join(everywhere) if everywhere else ""))
    alone = [c for c in nominal if arrived(result(c)) and result(c).get("leg_count_acked") == 1]
    out["nominal_single_leg_arrivals"] = [len(alone), len(nominal)]
    lines.append("Single-leg arrivals over all biases: %d/%d" % (len(alone), len(nominal)))
    drops = [c for c in cases if c["group"] == "drops"]
    out["drops_single_leg_arrivals"] = [sum(arrived(result(c)) and result(c).get("leg_count_acked") == 1 for c in drops), len(drops)]
    lines.append("Single-leg arrivals with dropped frames: %d/%d" % tuple(out["drops_single_leg_arrivals"]))
    closest = [result(c)["closest_true_range_m"] for c in cases if result(c).get("closest_true_range_m") is not None]
    out["closest_true_range_m"] = min(closest, default=None)
    lines.append("Closest true range over all trials: %s m (need > 0.75)" % ("%.3f" % min(closest) if closest else "n/a"))
    out["safe_aborts"] = [c["id"] for c in cases if status(c) == "SAFE_ABORT"]
    lines.append("Compressed-depth safe aborts (stopped short, not an arrival): %d%s" % (len(out["safe_aborts"]), "  " + ", ".join(out["safe_aborts"]) if out["safe_aborts"] else ""))
    out["missing_metrics"] = [c["id"] for c in nominal if result(c) and any(result(c).get(key) is None for key in GATE_METRICS)]
    lines.append("Nominal results with a missing gate measurement (failed): %d" % len(out["missing_metrics"]))
    bearings = [abs(result(c)["settled_bearing_deg"]) for c in nominal if result(c).get("settled_bearing_deg") is not None]
    reversals = [result(c)["yaw_reversals_gt_1deg"] for c in nominal if result(c).get("yaw_reversals_gt_1deg") is not None]
    old = [result(c)["yaw_rate_reversals"] for c in nominal if "yaw_rate_reversals" in result(c)]
    out["bearing_within_8"] = [sum(b <= 8 for b in bearings), len(nominal)]
    out["mean_reversals_gt_1deg"] = statistics.mean(reversals) if reversals else None
    lines.append("Final bearing <= 8 deg: %d/%d. Mean yaw_reversals_gt_1deg %s over %d (need <= 3.2); old yaw_rate_reversals %s over %d" % (
        out["bearing_within_8"][0], len(nominal), "%.2f" % statistics.mean(reversals) if reversals else "n/a", len(reversals),
        "%.2f" % statistics.mean(old) if old else "n/a", len(old)))
    violations = {}
    for c in cases:
        for name in safety(result(c), c["meta"].get("speed")) if result(c) else []:
            if name == "fall" and result(c).get("fell_after_estop"):
                continue
            violations.setdefault(name, []).append(c["id"])
    out["violations"] = violations
    lines.append("Safety over %d trials with a result: %s" % (sum(bool(result(c)) for c in cases),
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
