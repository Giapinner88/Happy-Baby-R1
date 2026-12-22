"""bench.py status: S4a, from task end to the voice callback, waiting on /status/wait.

Every case runs against the real Coordinator, HTTP handler and r1_assistant.voice.invoke on loopback with a fake backend and
ends at start + 250 ms + i/pairs * 200 ms. Two latencies are reported: fake backend returned -> result_callback called
(includes the Coordinator's own fsync of task.json), and Coordinator published the ended state (its notify) ->
result_callback called; the pass check uses the second. A second pass times a /cancel request while a voice loop waits.
Pass: P95 below --max-p95-ms, /cancel P95 below --max-cancel-p95-ms, every task completed, no blocked network attempt."""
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

DESCRIPTION = "S4a: task end -> voice callback, over /status/wait, plus /cancel time (real service, fake backend)"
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


async def finish_case(svc, calls, number, phase_ms):
    os.environ["R1_ASSISTANT_PORT"] = str(svc.port)
    svc.backend.returned_ns = svc.notified_ns = None
    svc.backend.finish_at = time.monotonic() + (HEAD_MS + phase_ms) / 1000
    params = Params("s4a-%d" % number)
    before = len(calls.paths)
    await voice.invoke(params, "find_and_point")
    (called_ns, value), = params.results
    if value.get("status") != "completed":
        return None, len(calls.paths) - before
    return ((called_ns - svc.backend.returned_ns) / 1e6, (called_ns - svc.notified_ns) / 1e6,
            (svc.notified_ns - svc.backend.returned_ns) / 1e6), len(calls.paths) - before


async def cancel_case(svc, calls, number, phase_ms):
    os.environ["R1_ASSISTANT_PORT"] = str(svc.port)
    svc.backend.finish_at = time.monotonic() + 30
    params = Params("s4a-cancel-%d" % number)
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
    parser.add_argument("--max-cancel-p95-ms", type=float, default=50.0)


async def run(ctx):
    started = time.monotonic()
    original, saved = voice.call, os.environ.get("R1_ASSISTANT_PORT")
    real_teleop = service.teleop_start_state
    service.teleop_start_state = lambda *args, **kwargs: "off"
    calls = Calls()
    voice.call = calls
    directory = ctx.out / "status"
    directory.mkdir(exist_ok=True)
    svc = Service(directory)
    latency, total, publish, requests, cancel, wrong = [], [], [], [], [], 0
    phases = [i * CYCLE_MS / ctx.pairs for i in range(ctx.pairs)]
    random.Random(ctx.seed).shuffle(phases)
    try:
        for number, phase in enumerate(phases):
            value, count = await finish_case(svc, calls, number, phase)
            if value is None:
                wrong += 1
                continue
            for values, ms in zip((total, latency, publish), value):
                values.append(ms)
            requests.append(count)
        for number, phase in enumerate(phases):
            cancel.append(await cancel_case(svc, calls, number, phase))
    finally:
        voice.call = original
        service.teleop_start_state = real_teleop
        os.environ.pop("R1_ASSISTANT_PORT", None) if saved is None else os.environ.__setitem__("R1_ASSISTANT_PORT", saved)
        svc.close()
    p95, cancel_p95 = metrics.describe(latency)["p95"], metrics.describe(cancel)["p95"]
    blocked = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    ok = (not wrong and p95 is not None and p95 < ctx.max_p95_ms and cancel_p95 < ctx.max_cancel_p95_ms and blocked == 0)
    table = [row("published -> callback", latency), row("backend return -> callback", total),
             row("backend return -> published", publish), row("/cancel request", cancel), row("http requests per task", requests)]
    return {"ok": ok, "table": table, "checks": {"not_completed": wrong, "blocked_network_attempts": blocked},
            "elapsed_s": round(time.monotonic() - started, 1)}
