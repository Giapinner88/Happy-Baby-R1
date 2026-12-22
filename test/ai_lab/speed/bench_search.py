"""bench.py search: S4c, one find-and-point search through P5 and P4 with a fake robot agent and a fake OpenAI, on loopback.

legacy starts pipeline.py and the P2 bbox command for every view; pool asks two warm workers (--perception-workers 2).
P5 run_search, P4 run.py and the vision code are the real ones; the agent, the provider and the camera frames are fake.
Every pair runs one scene through both variants in an order from --seed. own_ms is wall time without fake provider time.
--sim-pipeline-ms / --sim-bbox-ms add a start delay to the two legacy processes, and their sum once to every worker.
Pass: same status, provider calls and agent commands per pair, no pipeline or bbox process in pool, warm dispatch overhead
P95 below 50 ms, task P95 of pool at most 5% above legacy, no leftover process, no blocked network attempt; with both
simulated delays also P50 own_ms per view at least 300 ms lower."""
import contextlib
import hashlib
import io
import json
import math
import os
import shutil
import socketserver
import sys
import threading
import time
import uuid
from pathlib import Path

from . import bench_bbox, metrics

APP = bench_bbox.APP
ROOT = bench_bbox.ROOT
BRIDGE = APP / "experiments" / "r1_object_grounding" / "p6_onboard" / "local_bridge.py"
DESCRIPTION = "S4c: a whole fake search with one pipeline process per view (legacy) or two warm workers (pool)"
VARIANTS = ("legacy", "pool")
QUERY = bench_bbox.RED
SCENES = ("found", "absent", "found_left", "ask")
MOTION = ("rest_arms", "move_head", "move_body", "capture", "execute_target", "stop", "release")

SHIM_EXTRA = '''
with open("/proc/self/cmdline", "rb") as _h:
    _CMD = _h.read().split(b"\\0")
_PIPE = float(os.environ.get("HB_SIM_PIPELINE_START_MS") or 0)
if _PIPE and len(_CMD) > 1 and _CMD[1].endswith(b"r1_target_control/pipeline.py"):
    time.sleep(_PIPE / 1000)
_WORK = float(os.environ.get("HB_SIM_WORKER_START_MS") or 0)
if _WORK and b"--multiprocessing-fork" in _CMD:
    time.sleep(_WORK / 1000)
'''


class Provider(bench_bbox.Provider):
    """Replies in arrival order from `replies`: (delay_ms, response or HTTP status); spans are kept for own_ms."""

    def __init__(self):
        super().__init__()
        self.replies, self.spans, lock = [], [], threading.Lock()
        owner = self

        class Handler(self.server.RequestHandlerClass):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                with lock:
                    delay, reply = owner.replies[min(len(owner.spans), len(owner.replies) - 1)]
                    span = [time.monotonic(), None]
                    owner.spans.append(span)
                time.sleep(delay / 1000)
                code, payload = (reply, {"error": {"code": "server_error"}}) if isinstance(reply, int) else (200, reply)
                data = json.dumps(payload).encode()
                span[1] = time.monotonic()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # a cancelled worker has gone
        self.server.RequestHandlerClass = Handler
        self.server.daemon_threads = True


class Agent:
    """The robot agent's socket protocol: the head and body arrive after a fixed time, captures are fake frames."""

    def __init__(self, frame, head_ms=300, body_ms=600):
        self.frame, self.head_ms, self.body_ms = Path(frame).read_bytes(), head_ms, body_ms
        self.log, self.directories, self.fault = [], [], None
        self.lock = threading.Lock()
        self.reset()
        owner = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                payload = json.loads(self.rfile.readline())
                with owner.lock:
                    result = owner.call(payload["method"], payload.get("params") or {})
                self.wfile.write((json.dumps({"result": result}) + "\n").encode())
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self):
        self.axes = {"head": [0.0, 0.0, 0.0], "body": [0.0, 0.0, 0.0]}  # [from, goal, arrival time]
        self.shots = 0
        del self.log[:]

    def angle(self, name):
        start, goal, arrival = self.axes[name]
        return goal if time.monotonic() >= arrival else start

    def state(self):
        return {"time_s": time.monotonic(), "head_yaw_deg": self.angle("head"), "body_heading_deg": self.angle("body"),
                "head_speed_deg_s": 0.0, "body_speed_deg_s": 0.0, "waist_yaw_deg": 0.0, "waist_speed_deg_s": 0.0}

    def call(self, method, params):
        if method in MOTION:
            self.log.append([method, params.get("yaw_deg", params.get("heading_deg")), time.monotonic()])
        if method == "state":
            return self.state()
        if method in ("move_head", "move_body"):
            name = method[5:]
            goal = params["yaw_deg" if name == "head" else "heading_deg"]
            delay = self.head_ms if name == "head" else self.body_ms
            self.axes[name] = [self.angle(name), goal, time.monotonic() + delay / 1000]
        if method == "capture":
            return self.capture()
        if method == "execute_target":
            return {"status": "command_completed"}
        return {"ok": True}

    def capture(self):
        pose = self.state()
        directory = Path("/tmp") / ("r1_p4_capture_" + uuid.uuid4().hex)
        directory.mkdir()
        self.directories.append(directory)
        frame = self.next_frame()  # an observation ID is a hash of the image: every view needs its own pixels
        (directory / "frame.jpg").write_bytes(frame)
        digest = hashlib.sha256(frame).hexdigest()
        yaw = pose["head_yaw_deg"] + (5.0 if self.fault == "pose" else 0.0)
        (directory / "capture.json").write_text(json.dumps({
            "image_sha256": "0" * 64 if self.fault == "hash" else digest,
            "rpc_midpoint_proxy_monotonic_s": pose["time_s"],
            "state_near_rpc_midpoint_proxy": {"received_monotonic_s": pose["time_s"], "q_rad": {
                "head_pitch_joint": 0.0, "head_yaw_joint": math.radians(yaw)}}}))
        return {"capture_dir": str(directory), "pose": pose, "captured_at_s": pose["time_s"]}

    def next_frame(self):
        from PIL import Image
        self.shots += 1
        image = Image.open(io.BytesIO(self.frame)).convert("RGB")
        image.paste((255, 255, 255), (0, 0, 16 * self.shots, 16))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=92)
        return out.getvalue()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        for directory in self.directories:
            shutil.rmtree(directory, ignore_errors=True)


def leftovers(marker):
    """Processes, other than this one, that still carry this run's environment marker."""
    found, needle = [], ("HB_S4C_RUN=" + marker).encode()
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            with contextlib.suppress(OSError):
                if needle in (entry / "environ").read_bytes().split(b"\0"):
                    found.append(int(entry.name))
    return found


class Lab:
    def __init__(self, root, python, head_ms=300, body_ms=600, sim_pipeline_ms=0, sim_bbox_ms=0, sim_worker_ms=None):
        self.root, self.python = Path(root), python
        self.sim = (sim_pipeline_ms, sim_bbox_ms, sim_pipeline_ms + sim_bbox_ms if sim_worker_ms is None else sim_worker_ms)
        self.provider = Provider().__enter__()
        self.world = bench_bbox.World(self.root / "world", self.provider, python)
        shim = self.world.shim / "sitecustomize.py"
        shim.write_text(shim.read_text() + SHIM_EXTRA)
        self.agent = Agent(self.world.cases[0]["dir"] / "frame.jpg", head_ms, body_ms)
        self.argv = self.root / "adapter_argv.json"
        self.argv.write_text(json.dumps([python, str(BRIDGE), "--port", str(self.agent.port)]))
        if str(APP) not in sys.path:
            sys.path.insert(0, str(APP))
        from experiments.r1_object_grounding.p5_voice_search import server
        self.server = server

    def close(self):
        self.agent.close()
        self.provider.__exit__(None, None, None)

    def search(self, name, replies, workers, cancel=None, **options):
        """One run_search. replies: (delay_ms, response) per provider request, in order."""
        out, marker = self.root / "runs" / name, uuid.uuid4().hex
        out.mkdir(parents=True)
        self.agent.reset()
        self.provider.replies[:] = replies
        del self.provider.spans[:]
        popen = out / "popen.jsonl"
        env = self.world.env(name, popen, self.sim[1])
        env.update(HB_S4C_RUN=marker, HB_SIM_PIPELINE_START_MS=str(self.sim[0]), HB_SIM_WORKER_START_MS=str(self.sim[2]))
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        self.server.PENDING = None
        started = time.monotonic()
        try:
            result = self.server.run_search(
                QUERY, adapter_argv=self.argv, runtime_root=ROOT, bbox_config=self.world.root / "bbox_plain.json",
                vision_config=self.world.root / "vision_base.json", output_root=out, head_only=False, body_turns=1,
                body_step_deg=180, batch_head_capture=True, python_executable=self.python, cancel_event=cancel,
                **({"perception_workers": workers} if workers else {}), **options)
        finally:
            ended = time.monotonic()
            os.environ.clear()
            os.environ.update(saved)
        time.sleep(0.05)
        run = Path(result["run"])
        events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
        spans = [(a, b or ended) for a, b in list(self.provider.spans)]
        provider_s = metrics.union_ns([(int(a * 1e9), int(b * 1e9)) for a, b in spans], int(started * 1e9), int(ended * 1e9)) / 1e9
        asked = [b - a for a, b in spans]
        observations = [e["observation"] for e in events if e["state"] == "OBSERVATION"]
        views = [(o["perception_finished_monotonic_s"] - o["perception_started_monotonic_s"]) * 1000
                 - 1000 * (sum(asked) / len(asked)) for o in observations]
        stats = run / "perception_workers.json"
        processes = [a for e in bench_bbox.popen_entries(popen, 0) for a in e["args"]
                     if str(a).endswith(("r1_target_control/pipeline.py", "p2_bbox_baseline/run.py"))]
        return {"status": result["status"], "run": run, "events": events, "wall_ms": (ended - started) * 1000,
                "own_ms": (ended - started - provider_s) * 1000, "view_own_ms": views, "provider_calls": len(spans),
                "spans": spans, "processes": len(processes), "stats": json.loads(stats.read_text()) if stats.exists() else None,
                "commands": [entry[:2] for entry in self.agent.log], "command_times": list(self.agent.log),
                "leftovers": leftovers(marker), "started_s": started}


def replies(scene, delay_ms):
    cases = {c["id"]: c for c in bench_bbox.CASES}
    first = {"found": ["centre"], "found_left": ["not_found", "left"], "absent": ["not_found"],
             "ask": ["not_found", "ask"]}[scene]
    return [(delay_ms, cases[name]["ground"]) for name in first]


def timeline(run):
    """Head turns against worker warm-up, ms from the pool start (search times are shifted by the first REST_ARMS)."""
    rows = [["worker ready", ms] for ms in run["stats"]["ready_ms"]]
    rows += [["%s %s" % (e["state"], e.get("target_yaw_deg", e.get("head_yaw_deg", ""))), round(e["time_s"] * 1000, 1)]
             for e in run["events"] if e["state"] in ("REST_ARMS", "HEAD_SCAN", "CAPTURED_VIEW")][:5]
    rows += [["view %d sent" % v["view_id"], v["sent_ms"]] for v in run["stats"]["views"]]
    return sorted(rows, key=lambda row: row[1])


def add_arguments(parser):
    parser.add_argument("--grounding-ms", type=float, default=500.0)
    parser.add_argument("--head-ms", type=float, default=300.0, help="time the fake head takes to arrive")
    parser.add_argument("--sim-pipeline-ms", type=float, default=0.0)
    parser.add_argument("--sim-bbox-ms", type=float, default=0.0)


def row(what, values):
    summary = metrics.describe(values)
    return {"what": what, "n": summary["n"], "p50_ms": summary["p50"], "p95_ms": summary["p95"], "max_ms": summary["max"]}


def run(ctx):
    python = bench_bbox.cv2_python()
    if python is None:
        return {"ok": False, "error": "no interpreter with cv2, numpy and PIL; set HB_CV2_PYTHON"}
    variants = ctx.variants if len(ctx.variants) == 2 else list(VARIANTS)
    work = ctx.out / "work"
    shutil.rmtree(work, ignore_errors=True)
    lab = Lab(work, python, head_ms=ctx.head_ms, sim_pipeline_ms=ctx.sim_pipeline_ms, sim_bbox_ms=ctx.sim_bbox_ms)
    got = {v: [] for v in variants}
    unequal, chart, started = [], None, time.monotonic()
    load = [os.getloadavg()]
    try:
        lab.search("warmup", replies("found", 0), 2)
        for number, order in enumerate(metrics.pair_orders(ctx.seed, ctx.pairs, variants)):
            scene, shots = SCENES[number % len(SCENES)], {}
            for variant in order:
                shots[variant] = lab.search("%03d_%s" % (number, variant), replies(scene, ctx.grounding_ms),
                                            2 if variant == "pool" else 0)
                got[variant].append(shots[variant])
            a, b = shots["legacy"], shots["pool"]
            bad = [k for k in ("status", "commands", "provider_calls") if a[k] != b[k]]
            if a["status"] == "failed" or bad:
                unequal.append({"pair": number, "scene": scene, "differ": bad,
                                "legacy": [a["status"], a["provider_calls"]], "pool": [b["status"], b["provider_calls"]]})
            chart = chart or timeline(b)
    finally:
        lab.close()
    load.append(os.getloadavg())
    pool = got["pool"]
    stats = [s["stats"] for s in pool]
    overhead = [v["overhead_ms"] for s in stats for v in s["views"]]
    checks = {
        "pairs": ctx.pairs, "pairs_equal": ctx.pairs - len(unequal),
        "views": {v: sum(len(s["view_own_ms"]) for s in got[v]) for v in variants},
        "provider_calls": {v: sum(s["provider_calls"] for s in got[v]) for v in variants},
        "pipeline_and_bbox_processes": {v: sum(s["processes"] for s in got[v]) for v in variants},
        "fallbacks_to_subprocess": sum(s["not_ready"] for s in stats),
        "leftover_processes": sum(len(s["leftovers"]) for v in variants for s in got[v]),
        "blocked_network_attempts": len(lab.world.netlog.read_text().splitlines()) + len(ctx.guard.blocked() if ctx.guard else []),
        "view_own_p50_gain_ms": round(metrics.describe([x for s in got["legacy"] for x in s["view_own_ms"]])["p50"]
                                      - metrics.describe([x for s in pool for x in s["view_own_ms"]])["p50"], 3),
        "task_wall_p95_ratio": round(metrics.describe([s["wall_ms"] for s in pool])["p95"]
                                     / metrics.describe([s["wall_ms"] for s in got["legacy"]])["p95"], 4),
        "dispatch_overhead_p95_ms": metrics.describe(overhead)["p95"],
        "simulated_start_ms": [ctx.sim_pipeline_ms, ctx.sim_bbox_ms], "loadavg_before_after": load}
    table = [row("%s %s" % (v, label), values) for v in variants for label, values in (
        ("task wall", [s["wall_ms"] for s in got[v]]), ("task own_ms", [s["own_ms"] for s in got[v]]),
        ("view own_ms", [x for s in got[v] for x in s["view_own_ms"]]))]
    table += [row("pool cold: start to ready", [x for s in stats for x in s["ready_ms"]]),
              row("pool warm: dispatch overhead", overhead),
              row("pool warm: view work", [v["work_ms"] for s in stats for v in s["views"]]),
              row("pool wait for a ready worker", [v["sent_ms"] - v["asked_ms"] for s in stats for v in s["views"]])]
    need_gain = ctx.sim_pipeline_ms >= 300 and ctx.sim_bbox_ms >= 160
    ok = (not unequal and checks["pipeline_and_bbox_processes"]["pool"] == 0 and not checks["leftover_processes"]
          and not checks["blocked_network_attempts"] and checks["dispatch_overhead_p95_ms"] < 50
          and checks["task_wall_p95_ratio"] <= 1.05 and (not need_gain or checks["view_own_p50_gain_ms"] >= 300))
    return {"ok": ok, "table": table, "checks": checks, "unequal": unequal, "timeline_first_pool_run": chart,
            "elapsed_s": round(time.monotonic() - started, 1)}
