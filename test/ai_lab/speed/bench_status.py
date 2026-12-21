"""bench.py status: S4a, from task end to the voice callback, polling /status every 0.2 s against waiting on /status/wait.

Each pair runs both ways (order from --seed) against the real Coordinator, HTTP handler and r1_assistant.voice.invoke on
loopback with a fake backend. Case i ends at start + 250 ms + i/pairs * 200 ms, so the ends spread evenly over one poll
cycle. Two latencies are reported: fake backend returned -> result_callback called (includes the Coordinator's own fsync of
task.json, which this task does not change), and Coordinator published the ended state (its notify) -> result_callback
called, the part a wait can shorten; the pass checks use the second. A second pass times a /cancel request while the task runs and a voice loop is polling or waiting.
Pass: wait P95 below --max-p95-ms, P50 gain at least --min-p50-gain-ms, P95 gain at least --min-p95-gain-ms, /cancel
P50 and P95 not more than --max-cancel-delta-ms slower with the wait than with polling, no blocked network attempt."""
import asyncio
import os
import random
import sys
import threading
import time
from pathlib import Path

from . import metrics

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "assistant" / "runtime"))
from r1_assistant import service, voice  # noqa: E402

DESCRIPTION = "S4a: task end -> voice callback, /status polling vs /status/wait, plus /cancel time (real service, fake backend)"
VARIANTS = ("poll", "wait")
CYCLE_MS = 200.0
HEAD_MS = 250.0


class Backend(object):
    """Runs until `finish_at` (monotonic) or until cancelled; remembers when it returned."""

    finish_at = 0.0
    returned_ns = None

    def run(self, task, cancel, progress):
        cancelled = cancel.wait(max(0.0, self.finish_at - time.monotonic()))
        self.returned_ns = time.monotonic_ns()
        return {"status": "cancelled" if cancelled else "completed", "answer": "xong"}

    def cancel(self, task):
        return {"status": "cancel_requested"}

    def recover(self, task):
        return True


class Service(object):
    def __init__(self, directory):
        self.backend = Backend()
        config = {"runs_dir": str(directory), "mode": "execute", "host": "127.0.0.1", "port": 0, "task_timeout_s": 300,
                  "camera_lock": str(directory / "camera.lock"), "camera_lease_s": 30}
        self.coordinator = service.Coordinator(config, self.backend)
        self.notified_ns = None
        notify_all = self.coordinator.changed.notify_all

        def noting():
            self.notified_ns = time.monotonic_ns()
            notify_all()
        self.coordinator.changed.notify_all = noting
        self.server = service.make_server(self.coordinator)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class Params(object):
    def __init__(self, request_id):
        self.arguments, self.tool_call_id, self.results = {"query": "cốc"}, request_id, []

    async def result_callback(self, value):
        self.results.append((time.monotonic_ns(), value))


class Calls(object):
    """Counts and times every request the voice side makes."""

    def __init__(self):
        self.paths, self.cancel_ms = [], []
        self.original = voice.call

    def __call__(self, path, payload):
        begin = time.monotonic()
        try:
            return self.original(path, payload)
        finally:
            self.paths.append(path)
            if path == "/cancel":
                self.cancel_ms.append((time.monotonic() - begin) * 1000)


async def finish_case(svc, calls, variant, number, phase_ms):
    os.environ["R1_ASSISTANT_PORT"] = str(svc.port)
    os.environ["R1_ASSISTANT_WAIT_STATUS"] = "1" if variant == "wait" else "0"
    svc.backend.returned_ns = svc.notified_ns = None
    svc.backend.finish_at = time.monotonic() + (HEAD_MS + phase_ms) / 1000
    params = Params("s4a-%s-%d" % (variant, number))
    before = len(calls.paths)
    await voice.invoke(params, "find_and_point")
    (called_ns, value), = params.results
    if value.get("status") != "completed":
        return None, len(calls.paths) - before
    return ((called_ns - svc.backend.returned_ns) / 1e6, (called_ns - svc.notified_ns) / 1e6,
            (svc.notified_ns - svc.backend.returned_ns) / 1e6), len(calls.paths) - before


async def cancel_case(svc, calls, variant, number, phase_ms):
    os.environ["R1_ASSISTANT_PORT"] = str(svc.port)
    os.environ["R1_ASSISTANT_WAIT_STATUS"] = "1" if variant == "wait" else "0"
    svc.backend.finish_at = time.monotonic() + 30
    params = Params("s4a-cancel-%s-%d" % (variant, number))
    task = asyncio.create_task(voice.invoke(params, "find_and_point"))
    await asyncio.sleep((HEAD_MS + phase_ms) / 1000)
    calls.cancel_ms.clear()
    await asyncio.to_thread(calls, "/cancel", {})
    await task
    return calls.cancel_ms[-1]


def row(what, values):
    summary = metrics.describe(values)
    return {"what": what, "n": summary["n"], "p50_ms": summary["p50"], "p95_ms": summary["p95"], "max_ms": summary["max"]}


def add_arguments(parser):
    parser.add_argument("--max-p95-ms", type=float, default=30.0)
    parser.add_argument("--min-p50-gain-ms", type=float, default=80.0)
    parser.add_argument("--min-p95-gain-ms", type=float, default=140.0)
    parser.add_argument("--max-cancel-delta-ms", type=float, default=20.0)


async def run(ctx):
    started = time.monotonic()
    original, saved = voice.call, {k: os.environ.get(k) for k in ("R1_ASSISTANT_PORT", "R1_ASSISTANT_WAIT_STATUS")}
    real_teleop = service.teleop_start_state
    service.teleop_start_state = lambda *args, **kwargs: "off"
    calls = Calls()
    voice.call = calls
    services = {}
    for variant in VARIANTS:
        directory = ctx.out / ("status_" + variant)
        directory.mkdir(exist_ok=True)
        services[variant] = Service(directory)
    try:
        latency = {v: [] for v in VARIANTS}
        total, publish = {v: [] for v in VARIANTS}, {v: [] for v in VARIANTS}
        requests = {v: [] for v in VARIANTS}
        wrong = {v: 0 for v in VARIANTS}
        cancel = {v: [] for v in VARIANTS}
        orders = metrics.pair_orders(ctx.seed, ctx.pairs, VARIANTS)
        phases = [i * CYCLE_MS / ctx.pairs for i in range(ctx.pairs)]
        random.Random(ctx.seed).shuffle(phases)
        for number, (order, phase) in enumerate(zip(orders, phases)):
            for variant in order:
                value, count = await finish_case(services[variant], calls, variant, number, phase)
                if value is None:
                    wrong[variant] += 1
                else:
                    total[variant].append(value[0])
                    latency[variant].append(value[1])
                    publish[variant].append(value[2])
                    requests[variant].append(count)
        for number, (order, phase) in enumerate(zip(orders, phases)):
            for variant in order:
                cancel[variant].append(await cancel_case(services[variant], calls, variant, number, phase))
    finally:
        voice.call = original
        service.teleop_start_state = real_teleop
        for key, value in saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        for svc in services.values():
            svc.close()
    p50 = {v: metrics.describe(latency[v])["p50"] for v in VARIANTS}
    p95 = {v: metrics.describe(latency[v])["p95"] for v in VARIANTS}
    cancel_p50 = {v: metrics.describe(cancel[v])["p50"] for v in VARIANTS}
    cancel_p95 = {v: metrics.describe(cancel[v])["p95"] for v in VARIANTS}
    blocked = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    complete = all(len(latency[v]) == ctx.pairs and not wrong[v] for v in VARIANTS)
    checks = {"wait_p95_ms": p95["wait"], "wait_p95_ok": p95["wait"] is not None and p95["wait"] < ctx.max_p95_ms,
              "p50_gain_ms": round(p50["poll"] - p50["wait"], 3), "p95_gain_ms": round(p95["poll"] - p95["wait"], 3),
              "total_p50_ms": {v: metrics.describe(total[v])["p50"] for v in VARIANTS},
              "total_p95_ms": {v: metrics.describe(total[v])["p95"] for v in VARIANTS},
              "cancel_p50_delta_ms": round(cancel_p50["wait"] - cancel_p50["poll"], 3),
              "cancel_p95_delta_ms": round(cancel_p95["wait"] - cancel_p95["poll"], 3),
              "http_requests_per_task": {v: metrics.describe(requests[v])["p50"] for v in VARIANTS},
              "not_completed": wrong, "blocked_network_attempts": blocked}
    ok = (complete and checks["wait_p95_ok"] and checks["p50_gain_ms"] >= ctx.min_p50_gain_ms
          and checks["p95_gain_ms"] >= ctx.min_p95_gain_ms and blocked == 0
          and max(checks["cancel_p50_delta_ms"], checks["cancel_p95_delta_ms"]) <= ctx.max_cancel_delta_ms)
    table = [row("published -> callback, " + v, latency[v]) for v in VARIANTS] + [
        row("backend return -> callback, " + v, total[v]) for v in VARIANTS] + [
        row("backend return -> published, " + v, publish[v]) for v in VARIANTS] + [
        row("/cancel request, " + v, cancel[v]) for v in VARIANTS] + [
        row("http requests per task, " + v, requests[v]) for v in VARIANTS]
    return {"ok": ok, "table": table, "checks": checks, "pairs": ctx.pairs, "elapsed_s": round(time.monotonic() - started, 1)}
