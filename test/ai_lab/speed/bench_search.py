"""bench.py search: S4c, one find-and-point search through P5 and P4 with a fake robot agent and a fake OpenAI, on loopback.

P5 run_search, P4 run.py, its two warm workers and the vision code are the real ones; the agent, the provider and the camera
frames are fake. The runs go through SCENES in turn. own_ms is wall time without fake provider time. --sim-worker-ms adds a
start delay to every worker, to model a slower host.
Pass: each scene ends as EXPECTED says and moves the robot the same way every time, no pipeline or bbox process, no worker
replaced, warm dispatch overhead P95 below 50 ms, no leftover process, no blocked network attempt."""
import asyncio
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

from aiohttp import web

from . import bench_bbox, metrics

APP = bench_bbox.APP
ROOT = bench_bbox.ROOT
BRIDGE = APP / "experiments" / "r1_object_grounding" / "p6_onboard" / "local_bridge.py"
DESCRIPTION = "S4c: a whole fake search through P5 and P4 with two warm perception workers"
QUERY = bench_bbox.RED
EXPECTED = {"found": "found", "absent": "not_found_in_observed_views", "found_left": "found", "ask": "needs_clarification"}
SCENES = tuple(EXPECTED)
MOTION = ("rest_arms", "move_head", "move_waist", "move_body", "capture", "execute_target", "stop", "release")

SHIM_EXTRA = '''
with open("/proc/self/cmdline", "rb") as _h:
    _CMD = _h.read().split(b"\\0")
if b"--multiprocessing-fork" in _CMD:
    time.sleep(float(os.environ.get("HB_SIM_WORKER_START_MS") or 0) / 1000)
    try:  # the first worker that takes this file dies before it is ready
        os.unlink(os.environ.get("HB_SIM_WORKER_DIES") or "")
        os._exit(3)
    except OSError:
        pass
'''


class Provider(bench_bbox.Provider):
    """Replies in arrival order from `replies`: (delay_ms, response or HTTP status); spans are kept for own_ms."""

    def __init__(self):
        super().__init__()
        self.replies, self.spans = [], []

    async def _responses(self, request, provider):
        await request.read()
        delay, reply = self.replies[min(len(self.spans), len(self.replies) - 1)]
        span = [time.monotonic(), None]
        self.spans.append(span)  # one event loop, so there is no await between the choice and this line
        await asyncio.sleep(delay / 1000)
        span[1] = time.monotonic()
        if isinstance(reply, int):
            return web.json_response({"error": {"code": "server_error"}}, status=reply)
        return web.json_response(reply)


class Agent:
    """The robot agent's socket protocol: head, waist and body arrive after a fixed time, captures are fake frames."""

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
        self.axes = {name: [0.0, 0.0, 0.0] for name in ("head", "waist", "body")}  # [from, goal, arrival time]
        self.shots = 0
        del self.log[:]

    def angle(self, name):
        start, goal, arrival = self.axes[name]
        return goal if time.monotonic() >= arrival else start

    def state(self):
        return {"time_s": time.monotonic(), "head_yaw_deg": self.angle("head"), "body_heading_deg": self.angle("body"),
                "head_speed_deg_s": 0.0, "body_speed_deg_s": 0.0, "waist_yaw_deg": self.angle("waist"), "waist_speed_deg_s": 0.0,
                "q": [0.0] * 10 + [math.radians(self.angle("head")), 0.0],  # ten arm joints, head yaw, head pitch
                "waist_roll_rad": 0.0, "waist_yaw_rad": math.radians(self.angle("waist"))}

    def turn(self, name, goal):
        delay = self.head_ms if name == "head" else self.body_ms
        self.axes[name] = [self.angle(name), goal, time.monotonic() + delay / 1000]

    def call(self, method, params):
        if method in MOTION:
            self.log.append([method, params.get("yaw_deg", params.get("heading_deg", params.get("waist_deg"))), time.monotonic()])
        if method == "state":
            return self.state()
        if method in ("move_head", "move_body"):
            self.turn(method[5:], params["yaw_deg" if method == "move_head" else "heading_deg"])
        if method == "move_waist":
            self.turn("waist", params["waist_deg"])
            self.turn("head", params["head_yaw_deg"])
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
                "head_pitch_joint": 0.0, "head_yaw_joint": math.radians(yaw), "waist_roll_joint": 0.0,
                "waist_yaw_joint": pose["waist_yaw_rad"]}}}))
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
    def __init__(self, root, python, head_ms=300, body_ms=600, sim_worker_ms=0):
        self.root, self.python = Path(root), python
        self.sim_worker_ms, self.worker_dies = sim_worker_ms, self.root / "one_worker_dies"  # touch it to lose one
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

    def search(self, name, replies, cancel=None, query=QUERY, follow_up=False, **options):
        """One run_search. replies: (delay_ms, response) per provider request, in order. follow_up: answers the last question."""
        out, marker = self.root / "runs" / name, uuid.uuid4().hex
        out.mkdir(parents=True)
        self.agent.reset()
        self.provider.replies[:] = replies
        del self.provider.spans[:]
        popen = out / "popen.jsonl"
        env = self.world.env(name, popen)
        env.update(HB_S4C_RUN=marker, HB_SIM_WORKER_START_MS=str(self.sim_worker_ms),
                   HB_SIM_WORKER_DIES=str(self.worker_dies))
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        if not follow_up:
            self.server.PENDING = None
        started = time.monotonic()
        try:
            result = self.server.run_search(
                query, adapter_argv=self.argv, runtime_root=ROOT, bbox_config=self.world.root / "bbox_plain.json",
                vision_config=bench_bbox.TARGET / "vision_config.json", output_root=out, head_only=False, body_turns=1,
                body_step_deg=180, batch_head_capture=True, python_executable=self.python, cancel_event=cancel,
                **options)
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
             for e in run["events"] if e["state"] in ("REST_ARMS", "SCAN_VIEW", "CAPTURED_VIEW")][:5]
    rows += [["view %d sent" % v["view_id"], v["sent_ms"]] for v in run["stats"]["views"]]
    return sorted(rows, key=lambda row: row[1])


def add_arguments(parser):
    parser.add_argument("--grounding-ms", type=float, default=500.0)
    parser.add_argument("--head-ms", type=float, default=300.0, help="time the fake head takes to arrive")
    parser.add_argument("--sim-worker-ms", type=float, default=0.0)


def row(what, values):
    summary = metrics.describe(values)
    return {"what": what, "n": summary["n"], "p50_ms": summary["p50"], "p95_ms": summary["p95"], "max_ms": summary["max"]}


def run(ctx):
    python = bench_bbox.cv2_python()
    if python is None:
        return {"ok": False, "error": "no interpreter with cv2, numpy and PIL; set HB_CV2_PYTHON"}
    work = ctx.out / "work"
    shutil.rmtree(work, ignore_errors=True)
    lab = Lab(work, python, head_ms=ctx.head_ms, sim_worker_ms=ctx.sim_worker_ms)
    got, wrong, moves, chart, started = [], [], {}, None, time.monotonic()
    load = [os.getloadavg()]
    try:
        for number in range(ctx.pairs):
            scene = SCENES[number % len(SCENES)]
            shot = lab.search("%03d" % number, replies(scene, ctx.grounding_ms))
            got.append(shot)
            if shot["status"] != EXPECTED[scene] or shot["commands"] != moves.setdefault(scene, shot["commands"]):
                wrong.append({"run": number, "scene": scene, "status": shot["status"], "commands": shot["commands"]})
            chart = chart or timeline(shot)
    finally:
        lab.close()
    load.append(os.getloadavg())
    stats = [s["stats"] for s in got]
    views = [v for s in stats for v in s["views"]]
    checks = {
        "runs": len(got), "views": len(views), "provider_calls": sum(s["provider_calls"] for s in got),
        "pipeline_and_bbox_processes": sum(s["processes"] for s in got), "workers_replaced": sum(s["replaced"] for s in stats),
        "leftover_processes": sum(len(s["leftovers"]) for s in got),
        "blocked_network_attempts": len(lab.world.netlog.read_text().splitlines()) + len(ctx.guard.blocked() if ctx.guard else []),
        "dispatch_overhead_p95_ms": metrics.describe([v["overhead_ms"] for v in views])["p95"],
        "simulated_worker_start_ms": ctx.sim_worker_ms, "loadavg_before_after": load}
    table = [row("task wall", [s["wall_ms"] for s in got]), row("task own_ms", [s["own_ms"] for s in got]),
             row("view own_ms", [x for s in got for x in s["view_own_ms"]]),
             row("cold: start to ready", [x for s in stats for x in s["ready_ms"]]),
             row("warm: dispatch overhead", [v["overhead_ms"] for v in views]),
             row("warm: view work", [v["work_ms"] for v in views]),
             row("wait for a ready worker", [v["sent_ms"] - v["asked_ms"] for v in views])]
    ok = (not wrong and checks["provider_calls"] == len(views) and not checks["pipeline_and_bbox_processes"]
          and not checks["workers_replaced"] and not checks["leftover_processes"] and not checks["blocked_network_attempts"]
          and checks["dispatch_overhead_p95_ms"] < 50)
    return {"ok": ok, "table": table, "checks": checks, "wrong": wrong, "timeline_first_run": chart,
            "elapsed_s": round(time.monotonic() - started, 1)}
