"""Run one command under a named memory profile and watch it from outside.

Works for any binary because nothing is injected: GPU use comes from nvidia-smi,
matched by card UUID and by the job's process tree. This is `observed_only`
screening. A spike shorter than the sampling interval can be missed, nothing is
isolated, and no number here predicts Jetson speed.

    python runner.py --profile edge_4gb --gpu 1 --timeout 600 --label asr \
        --out ~/workspace/hb-assets/benchmarks/L03 -- ./llama-server ...

Exit code: 0 PASS, 1 FAIL, 3 SKIP_RESOURCE. The command keeps this process's
stdio. It sees HB_RESOURCE_BUDGET_BYTES, and may declare its own allocator cap by
writing {"allocator_cap_bytes": N} to the path in HB_RESOURCE_CHILD_REPORT.
"""
import argparse
import csv
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple

MIB = 1 << 20
GIB = 1 << 30
PROFILES = {"edge_%dgb" % n: n * GIB for n in (4, 6, 8, 10, 12)}
PROFILES["full_24gb"] = None  # what the card has free at launch, less MARGIN
MARGIN = 512 * MIB
INTERVAL_S = 0.2
BASELINE_SAMPLES = 3
TERM_GRACE_S = 2.0
LINGER_S = 1.0  # helpers may outlive the leader this long before being stopped
SETTLE_S = 5.0
MAX_LOST = 3  # consecutive failed GPU reads before the job is stopped
COLUMNS = ("t_s", "phase", "gpu_job_bytes", "gpu_card_used_bytes", "host_rss_bytes",
           "host_pss_bytes", "job_swap_bytes", "system_swap_bytes",
           "gpu_plus_pss_bytes", "processes")


class SamplerError(RuntimeError):
    pass


class Reading(NamedTuple):
    used: int
    free: int
    apps: list  # (gpu uuid, pid, bytes or None) for every card


class NvidiaSmi:
    def __init__(self, index):
        rows = self._query("--query-gpu=index,uuid,name")
        match = [r for r in rows if r[0] == str(index)]
        if not match:
            raise SamplerError("no GPU with index %s" % index)
        self.uuid, self.name = match[0][1:]
        self.label = "gpu%s" % index

    @staticmethod
    def _query(*args):
        try:
            out = subprocess.run(["nvidia-smi", *args, "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=2, check=True).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise SamplerError(type(exc).__name__) from None
        return [[c.strip() for c in line.split(",")] for line in out.splitlines() if line.strip()]

    def read(self):
        # Processes first: a job that grows in between shows up on the card, not the reverse.
        apps = self._query("--query-compute-apps=gpu_uuid,pid,used_memory")
        card = self._query("--query-gpu=memory.used,memory.free", "-i", self.uuid)
        try:
            return Reading(int(card[0][0]) * MIB, int(card[0][1]) * MIB,
                           [(u, int(p), int(m) * MIB if m.isdigit() else None) for u, p, m in apps])
        except (ValueError, IndexError):
            raise SamplerError("unreadable nvidia-smi output") from None


class Proc(NamedTuple):
    pid: int
    ppid: int
    pgrp: int
    state: str


def _processes():
    found = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                fields = Path("/proc", entry, "stat").read_text(errors="replace").rpartition(")")[2].split()
            except OSError:
                continue
            found[int(entry)] = Proc(int(entry), int(fields[1]), int(fields[2]), fields[0])
    return found


def _kb_fields(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == "kB":
            out[parts[0][:-1]] = int(parts[1]) * 1024
    return out


def _swap_used():
    mem = _kb_fields("/proc/meminfo")
    return mem["SwapTotal"] - mem["SwapFree"]


class Job:
    """Everything started by the command, even after a parent exits or calls setsid."""

    def __init__(self, command, env):
        # As subreaper, orphaned descendants come back to us instead of to init.
        if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):
            raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")
        self.not_ours = {p.pid for p in _processes().values() if p.ppid == os.getpid()}
        self.leader = subprocess.Popen(command, env=env, start_new_session=True)

    def members(self):
        table = _processes()
        children = {}
        for p in table.values():
            children.setdefault(p.ppid, []).append(p)
        todo = [p for p in children.get(os.getpid(), []) if p.pid not in self.not_ours]
        live = []
        while todo:
            p = todo.pop()
            todo += children.get(p.pid, [])
            if p.state not in "ZX":
                live.append(p)
            elif p.ppid == os.getpid() and p.pid != self.leader.pid:
                try:
                    os.waitpid(p.pid, os.WNOHANG)
                except ChildProcessError:
                    pass
        return live

    def _signal(self, number):
        members = self.members()
        if any(p.pgrp == self.leader.pid for p in members):
            try:
                os.killpg(self.leader.pid, number)
            except ProcessLookupError:
                pass
        for p in members:
            if p.pgrp != self.leader.pid:
                try:
                    os.kill(p.pid, number)
                except ProcessLookupError:
                    pass

    def stop(self):
        """Terminate, then kill. Returns how many processes survived."""
        for number in (signal.SIGTERM, signal.SIGKILL):
            self._signal(number)
            deadline = time.monotonic() + TERM_GRACE_S
            while time.monotonic() < deadline:
                self.leader.poll()
                if not self.members():
                    return 0
                if number == signal.SIGKILL:
                    self._signal(number)  # catch anything forked meanwhile
                time.sleep(0.02)
        return len(self.members())


class Monitor:
    def __init__(self, sampler, writer):
        self.sampler, self.writer = sampler, writer
        self.start = time.monotonic()
        self.rows = []
        self.lost = self.lost_in_a_row = 0
        self.per_process = {}
        self.other_card = False
        self.pss_estimated = False

    def sample(self, phase, members=()):
        when = time.monotonic() - self.start
        try:
            reading = self.sampler.read()
            ours = {p.pid for p in members}
            gpu = 0
            for uuid, pid, used in reading.apps:
                if pid not in ours:
                    continue
                if used is None:
                    raise SamplerError("no per-process figure for the job")
                if uuid != self.sampler.uuid:
                    self.other_card = True
                    continue
                gpu += used
                self.per_process[pid] = max(used, self.per_process.get(pid, 0))
        except SamplerError:
            self.lost += 1
            self.lost_in_a_row += 1
            return None
        self.lost_in_a_row = 0
        rss = pss = swap = 0
        for p in members:
            try:
                status = _kb_fields("/proc/%d/status" % p.pid)
                rss += status.get("VmRSS", 0)
                swap += status.get("VmSwap", 0)
                try:
                    pss += _kb_fields("/proc/%d/smaps_rollup" % p.pid).get("Pss", 0)
                except PermissionError:
                    pss += status.get("VmRSS", 0)
                    self.pss_estimated = True
            except (FileNotFoundError, ProcessLookupError):
                pass  # exited since the listing
        row = dict(zip(COLUMNS, (round(when, 3), phase, gpu, reading.used, rss, pss, swap,
                                 _swap_used(), gpu + pss, len(members))))
        self.rows.append(row)
        self.writer.writerow(row)
        return reading

    def peak(self, column):
        return max((r[column] for r in self.rows if r["phase"] == "run"), default=0)


def _declared_cap(path):
    try:
        value = json.loads(path.read_text())["allocator_cap_bytes"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value if type(value) is int and value > 0 else None


def _watch(job, monitor, budget, timeout, signals):
    """Sample until the job ends or must be stopped. Returns the failure reason."""
    started = tick = time.monotonic()
    leader_gone = None
    while True:
        exited = job.leader.poll() is not None
        members = job.members()
        now = time.monotonic()
        if exited:
            leader_gone = leader_gone or now
            if not members:
                return None
        monitor.sample("run", members)
        if monitor.other_card:
            return "wrong_gpu"
        if monitor.peak("gpu_job_bytes") > budget:
            return "budget_breach"
        if monitor.lost_in_a_row >= MAX_LOST:
            return "sampler_lost"
        if signals:
            return "interrupted_" + signals[0]
        if now - started > timeout:
            return "timeout"
        if exited and now - leader_gone > LINGER_S:
            return None
        tick = max(tick + INTERVAL_S, time.monotonic())
        pause = max(0, tick - time.monotonic())
        if exited:
            time.sleep(pause)
        else:
            try:
                job.leader.wait(pause)
            except subprocess.TimeoutExpired:
                pass


def run(command, profile, sampler, timeout, out, label, cap_bytes=None):
    """Returns (run directory, summary). Main thread only: it handles signals."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", label):
        raise ValueError("label must be a short plain name")
    nominal = PROFILES[profile]
    if cap_bytes is not None and not 0 < cap_bytes <= (nominal or cap_bytes):
        raise ValueError("a cap may only lower the profile")
    out = Path(out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = Path(tempfile.mkdtemp(prefix="%s-%s-%s-" % (stamp, label, profile), dir=out)).resolve()
    report = folder / "child_report.json"
    reasons, job, exit_code, budget, survivors, stopped, wall = [], None, None, None, 0, 0, 0.0
    settled, baseline = None, {}
    signals = []  # only noted here, so none can land between launch and bookkeeping

    def note(number, _frame):
        signals.append(signal.Signals(number).name)
    old = {s: signal.signal(s, note) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    with open(folder / "resources.csv", "w", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS)
        writer.writeheader()
        monitor = Monitor(sampler, writer)
        try:
            readings = []
            for _ in range(BASELINE_SAMPLES):
                readings.append(monitor.sample("baseline"))
                time.sleep(INTERVAL_S)
            if None in readings:
                reasons.append("sampler_lost")
            else:
                free = min(r.free for r in readings)
                baseline = {"gpu_used_bytes": max(r.used for r in readings), "gpu_free_bytes": free,
                            "system_swap_bytes": monitor.rows[-1]["system_swap_bytes"]}
                budget = cap_bytes or nominal or free - MARGIN
                # "full" on a mostly occupied card would not be a reference run.
                need = budget if nominal or cap_bytes else PROFILES["edge_12gb"]
                if free < need + MARGIN:
                    reasons.append("not_enough_free_gpu_memory")
                else:
                    env = dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID",
                               CUDA_VISIBLE_DEVICES=sampler.uuid,
                               HB_RESOURCE_BUDGET_BYTES=str(budget),
                               HB_RESOURCE_CHILD_REPORT=str(report))
                    launched = time.monotonic()
                    try:
                        job = Job(command, env)
                    except OSError:
                        reasons.append("launch_failed")
                    if job:
                        reason = _watch(job, monitor, budget, timeout, signals)
                        wall = time.monotonic() - launched
                        if reason:
                            reasons.append(reason)
        finally:
            try:
                if job:
                    stopped = len(job.members())
                    survivors = job.stop()
                    exit_code = job.leader.poll()
                    deadline = time.monotonic() + SETTLE_S
                    while not settled and time.monotonic() < deadline:
                        after = monitor.sample("after", job.members())
                        settled = after is not None and after.used <= baseline["gpu_used_bytes"] + 16 * MIB
                        if not settled:
                            time.sleep(INTERVAL_S)
            finally:
                for s, handler in old.items():
                    signal.signal(s, handler)
    if job and not reasons and exit_code != 0:
        reasons.append("nonzero_exit")
    if survivors:
        reasons.append("processes_survived_cleanup")
    skipped = reasons == ["not_enough_free_gpu_memory"]
    times = [r["t_s"] for r in monitor.rows if r["phase"] == "run"]
    summary = {
        "schema": 1,
        "label": label,
        "program": Path(command[0]).name,
        "verdict": "SKIP_RESOURCE" if skipped else "FAIL" if reasons else "PASS",
        "reasons": reasons,
        "exit_code": exit_code,
        "wall_s": round(wall, 3),
        "clock_start_s": monitor.start,  # t_s in resources.csv counts from here, CLOCK_MONOTONIC
        "timeout_s": timeout,
        "profile": profile,
        "budget_bytes": budget,
        "budget_lowered_by_caller": cap_bytes is not None,
        "enforcement": "observed_only",
        "allocator_cap_bytes_declared_by_child": _declared_cap(report),
        "gpu": {"label": sampler.label, "name": sampler.name},
        "baseline": baseline,
        "peak": {
            "gpu_job_bytes": monitor.peak("gpu_job_bytes"),
            "gpu_card_used_bytes": monitor.peak("gpu_card_used_bytes"),
            "host_rss_bytes": monitor.peak("host_rss_bytes"),
            "host_pss_bytes": monitor.peak("host_pss_bytes"),
            "gpu_plus_pss_simultaneous_bytes": monitor.peak("gpu_plus_pss_bytes"),
            "job_swap_bytes": monitor.peak("job_swap_bytes"),
            "system_swap_bytes": monitor.peak("system_swap_bytes"),
            "processes": monitor.peak("processes"),
        },
        "not_simultaneous_for_comparison": {
            "sum_of_per_process_gpu_peaks_bytes": sum(monitor.per_process.values()),
            "gpu_peak_plus_pss_peak_bytes": monitor.peak("gpu_job_bytes") + monitor.peak("host_pss_bytes"),
        },
        "gpu_seen": bool(monitor.per_process),
        "pss_estimated_from_rss": monitor.pss_estimated,
        "sampling": {"interval_ms": round(INTERVAL_S * 1000), "run_samples": len(times),
                     "max_gap_ms": round(1000 * max((b - a for a, b in zip(times, times[1:])), default=0)),
                     "lost": monitor.lost},
        "cleanup": {"stopped_by_runner": stopped, "survivors": survivors,
                    "gpu_back_to_baseline": settled},
        "limits": "Sampled from outside; short spikes can be missed. No isolation. "
                  "The budget covers GPU memory only. Not evidence of Jetson performance.",
    }
    (folder / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return folder, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--gpu", required=True, type=int, help="physical index in nvidia-smi")
    parser.add_argument("--timeout", required=True, type=float, help="seconds")
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--cap-mib", type=int, help="lower the profile budget")
    parser.add_argument("command", nargs="+", help="after --")
    args = parser.parse_args()
    try:
        folder, summary = run(args.command, args.profile, NvidiaSmi(args.gpu), args.timeout, args.out,
                              args.label, args.cap_mib * MIB if args.cap_mib is not None else None)
    except (SamplerError, ValueError) as exc:
        parser.error(str(exc))
    print("%s %s %s" % (summary["verdict"], ",".join(summary["reasons"]) or "-", folder), file=sys.stderr)
    return {"PASS": 0, "FAIL": 1, "SKIP_RESOURCE": 3}[summary["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
