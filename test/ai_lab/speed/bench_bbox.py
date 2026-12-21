"""bench.py bbox: S4b, the bbox stage of pipeline.py in a child process (cli), in the pipeline process (inline), or called in a
warm process (direct), over a fake OpenAI server on loopback.

Every pair runs one case of CASES through each variant, in an order from --seed, in its own output folder. Each run is a real
`pipeline.py --capture-dir` (cli, inline) or a `view_core.run_captured_view` call in a warm driver (direct), under an interpreter
that has cv2 (cv2_python). The runs of a pair must leave the same files: JSON compared field by field (1e-9 for floats) without
timestamps, durations, our own paths, command lines and version fields; images, sources and calibration compared by hash. They
must also make the same provider calls. Time is the wall time of the whole pipeline.py run (cli, inline) or of the call (direct).
Pass: every pair equal, no bbox process in inline and direct (a `git rev-parse` for provenance is counted apart), P50 of cli minus
inline at least --min-gain-ms, no blocked network attempt. --sim-start-ms delays the start of the bbox child of cli, to model a
slower host; report that row apart from the real one."""
import functools
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import fakes, metrics

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant" / "app"
TARGET = APP / "experiments" / "r1_target_control"
P2 = APP / "experiments" / "r1_object_grounding" / "p2_bbox_baseline"
DRIVER = Path(__file__).resolve().with_name("bbox_driver.py")

DESCRIPTION = "S4b: pipeline.py bbox stage as a child process, inline, or called in a warm process (fake OpenAI, same output)"
VARIANTS = ("cli", "inline", "direct")
WIDTH, HEIGHT = 1280, 720
VOLATILE_KEYS = {"created_utc", "loaded_at_utc", "request_duration_ms", "local_ms", "ms", "python", "opencv", "numpy", "git_head"}
VOLATILE_FILES = {"command.txt"}

SHIM = fakes._GUARD_SOURCE + '''
install()
import json, os, subprocess, sys, time, urllib.request
_BASE = os.environ.get("HB_FAKE_OPENAI")
if _BASE:
    _real = urllib.request.urlopen
    def _urlopen(request, *args, **kwargs):
        url = getattr(request, "full_url", request)
        if url != "https://api.openai.com/v1/responses":
            return _real(request, *args, **kwargs)
        headers = dict(request.header_items())
        headers["X-hb-case"] = os.environ.get("HB_CASE", "")
        return _real(urllib.request.Request(_BASE + "/v1/responses", data=request.data, headers=headers, method="POST"),
                     *args, **kwargs)
    urllib.request.urlopen = _urlopen
_LOG = os.environ.get("HB_POPEN_LOG")
if _LOG:
    _init = subprocess.Popen.__init__
    def _popen(self, args, *a, **k):
        with open(_LOG, "a") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "args": list(args) if isinstance(args, (list, tuple)) else [args]},
                                    default=str) + "\\n")
        _init(self, args, *a, **k)
    subprocess.Popen.__init__ = _popen
_SIM = float(os.environ.get("HB_SIM_BBOX_START_MS") or 0)
if _SIM and sys.argv and sys.argv[0].endswith("p2_bbox_baseline/run.py"):
    time.sleep(_SIM / 1000)
'''


@functools.lru_cache(maxsize=None)
def cv2_python():
    """An interpreter with cv2, numpy and PIL: HB_CV2_PYTHON, the running one, or /usr/bin/python3. None when there is none."""
    for candidate in (os.environ.get("HB_CV2_PYTHON"), sys.executable, "/usr/bin/python3"):
        if candidate and Path(candidate).exists() and subprocess.run(
                [candidate, "-c", "import cv2, numpy, PIL"], capture_output=True).returncode == 0:
            return candidate
    return None


# ---------------------------------------------------------------- the cases
def box(x0, y0, x1, y1):
    return {"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1}


def proposal(decision, label=None, bbox=None, clarification=None, candidates=()):
    return {"decision": decision, "label": label, "bbox": bbox, "clarification": clarification, "candidates": list(candidates)}


def completed(value):
    return {"id": "resp_fake", "model": "fake-model", "status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}]}


REFUSAL = {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}
RED, MORE = "quả bóng đỏ", "quả bóng đỏ có chữ"
CENTRE, LEFT, RIGHT, FAR = box(450, 400, 550, 600), box(300, 400, 400, 600), box(600, 400, 700, 600), box(60, 400, 160, 600)
MATCH = {"kind": "match", "colour": "match", "attributes": "match"}


def case(id, query=RED, colour="red", where=CENTRE, ground=None, verify=None, bbox="plain", vision="base", arms=False):
    ground = completed(proposal("selected", query, where)) if ground is None else ground
    return {"id": id, "query": query, "colour": colour, "box": where, "ground": ground, "verify": verify, "bbox": bbox,
            "vision": vision, "arms": arms}


ASKED = proposal("ask", clarification="Bóng nào?", candidates=[{"label": "bóng trái", "bbox": LEFT},
                                                                {"label": "bóng phải", "bbox": RIGHT}])
CASES = [
    case("centre"), case("left", where=LEFT), case("right", where=RIGHT), case("far_left", where=FAR), case("measured_seed", arms=True),
    case("local_range", vision="local"), case("local_comp", vision="comp"),
    case("ask", ground=completed(ASKED)), case("not_found", ground=completed(proposal("not_found"))),
    case("label_contradiction", ground=completed(proposal("selected", "quả bóng xanh", CENTRE))),
    case("provider_500", ground=500), case("provider_refusal", ground=REFUSAL),
    case("provider_malformed", ground=completed({"decision": "selected"})),
    case("verify_clear", bbox="verify"), case("verify_pink_asks", colour="pink", bbox="verify"),
    case("cloud_mismatch", colour="pink", bbox="cloud", verify=completed({**MATCH, "colour": "mismatch"})),
    case("cloud_match", query=MORE, bbox="cloud", verify=completed(MATCH)),
    case("cloud_unknown", query=MORE, bbox="cloud", verify=completed({**MATCH, "attributes": "unknown"})),
    case("cloud_error", query=MORE, bbox="cloud", verify=503),
    case("cloud_match_local_range", query=MORE, bbox="cloud", verify=completed(MATCH), vision="comp", where=LEFT),
]


# ---------------------------------------------------------------- the fake provider
class Provider:
    """POST /v1/responses on loopback. The case comes from X-Hb-Case; the kind is "ground" or "verify" from the request."""

    def __init__(self, delay_ms=0):
        self.script, self.log, self.delay = {}, [], delay_ms / 1000
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                name = self.headers.get("X-Hb-Case", "")  # "<case>#<run>": the run keeps its own list of calls
                kind = "verify" if str(body.get("instructions", "")).startswith("You check whether") else "ground"
                owner.log.append((name, kind))
                time.sleep(owner.delay)
                reply = (owner.script.get(name.split("#")[0]) or {}).get(kind) or 500
                code, payload = (reply, {"error": {"code": "server_error"}}) if isinstance(reply, int) else (200, reply)
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def calls(self, name):
        return [kind for case_name, kind in list(self.log) if case_name == name]


# ---------------------------------------------------------------- the world: fake runtime root, configs, captures
class World:
    def __init__(self, root, provider, python):
        self.root, self.provider, self.python = Path(root), provider, python
        self.shim, self.netlog = self.root / "shim", self.root / "netguard.log"
        self.shim.mkdir(parents=True, exist_ok=True)
        (self.shim / "sitecustomize.py").write_text(SHIM)
        self.netlog.write_text("")
        control = json.loads((TARGET / "config.json").read_text())
        runtime = self.root / "runtime"
        bundle = runtime / "controller/policies/locomotion" / control["policy_bundle"]
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "policy.onnx").write_bytes(b"fake policy")
        digest = hashlib.sha256(b"fake policy").hexdigest()
        (bundle / "policy.yaml").write_text("sha256: %s\ncontract: %s\n" % (digest, control["policy_contract"]))
        for name in ("controller/src/config/RobotSpec.hpp", "controller/src/input/TeleopReceiver.hpp",
                     "controller/src/app/ApplicationPolicy.cpp", "controller/config/locomotion.yaml", "controller/config/gestures.yaml"):
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            (runtime / name).write_bytes(name.encode())
        (runtime / "teleop/src/assets").mkdir(parents=True, exist_ok=True)
        shutil.copy2(APP / "assets/R1.urdf", runtime / "teleop/src/assets/R1.urdf")
        self.runtime, self.control = runtime, self.root / "control.json"
        self.control.write_text(json.dumps({**control, "policy_sha256": digest}))
        base = json.loads((TARGET / "vision_config.json").read_text())
        self.vision = {"base": base, "local": {**base, "point_use_local_range": True},
                       "comp": {**base, "point_use_local_range": True, "point_compensation_enabled": True}}
        for name, value in self.vision.items():
            (self.root / ("vision_%s.json" % name)).write_text(json.dumps(value))
        bbox = json.loads((P2 / "config.json").read_text())
        verification = {"plain": bbox["verification"], "verify": {**bbox["verification"], "enabled": True},
                        "cloud": {**bbox["verification"], "enabled": True, "allow_cloud_on_doubt": True}}
        for name, value in verification.items():
            (self.root / ("bbox_%s.json" % name)).write_text(json.dumps({**bbox, "verification": value}))
        self.cases = [dict(c) for c in CASES]
        for item in self.cases:
            provider.script[item["id"]] = {"ground": item["ground"], "verify": item["verify"]}
            self.capture(item)

    def capture(self, item):
        import numpy as np
        from PIL import Image
        directory = self.root / "captures" / item["id"]
        directory.mkdir(parents=True, exist_ok=True)
        colours = {"red": (200, 30, 30), "pink": (235, 90, 160)}
        pixels = np.full((HEIGHT, WIDTH, 3), 128, np.uint8)
        b = item["box"]
        pixels[round(b["y_min"] * HEIGHT / 1000):round(b["y_max"] * HEIGHT / 1000),
               round(b["x_min"] * WIDTH / 1000):round(b["x_max"] * WIDTH / 1000)] = colours[item["colour"]]
        Image.fromarray(pixels).save(directory / "frame.jpg", quality=92)
        q = {"head_pitch_joint": 0.0, "head_yaw_joint": 0.0}
        if item["arms"]:
            for side, sign in (("left", 1), ("right", -1)):
                q.update({"%s_%s_joint" % (side, part): value for part, value in zip(
                    ("shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow", "wrist_roll"), (0.35, sign * 0.18, 0, 0.87, 0))})
        (directory / "capture.json").write_text(json.dumps({
            "image_sha256": hashlib.sha256((directory / "frame.jpg").read_bytes()).hexdigest(),
            "rpc_midpoint_proxy_monotonic_s": 50.0, "state_near_rpc_midpoint_proxy": {"received_monotonic_s": 50.0, "q_rad": q}}))
        item["dir"] = directory

    def env(self, name, popen_log, sim_start_ms=0):
        env = {k: v for k, v in os.environ.items() if k not in ("ELEVENLABS_API_KEY", "PYTHONPATH")}
        env.update(PYTHONPATH=str(self.shim), PYTHONDONTWRITEBYTECODE="1", OPENAI_API_KEY="sk-offline",
                   HB_FAKE_OPENAI=self.provider.url, HB_CASE=name, HB_SPEED_NETGUARD_LOG=str(self.netlog),
                   HB_POPEN_LOG=str(popen_log), HB_SIM_BBOX_START_MS=str(sim_start_ms))
        return env

    def arguments(self, item, out):
        return {"capture_dir": str(item["dir"]), "query": item["query"], "output_dir": str(out),
                "bbox_config": str(self.root / ("bbox_%s.json" % item["bbox"])),
                "vision_config": str(self.root / ("vision_%s.json" % item["vision"])),
                "runtime_root": str(self.runtime), "control_config": str(self.control)}

    def command(self, item, out, inline):
        a = self.arguments(item, out)
        return [self.python, str(TARGET / "pipeline.py"), "--capture-dir", a["capture_dir"], "--query", a["query"],
                "--control-config", a["control_config"], "--vision-config", a["vision_config"], "--bbox-config", a["bbox_config"],
                "--runtime-root", a["runtime_root"], "--output-dir", a["output_dir"]] + (["--inline-bbox"] if inline else [])

    def tag(self, item, out):
        return "%s#%s" % (item["id"], Path(out).name)

    def run_cli(self, item, out, inline, sim_start_ms=0):
        """One pipeline.py run: {"returncode", "stdout", "ms", "popen"} (popen: what the run started, from the shim's log)."""
        log = out.parent / (out.name + ".popen")
        started = time.monotonic()
        process = subprocess.run(self.command(item, out, inline), env=self.env(self.tag(item, out), log, sim_start_ms),
                                 capture_output=True, text=True, timeout=180)
        ms = (time.monotonic() - started) * 1000
        return {"returncode": process.returncode, "stdout": process.stdout, "stderr": process.stderr, "ms": ms,
                "popen": popen_entries(log, 0)}


def popen_entries(path, start):
    path = Path(path)
    lines = path.read_text().splitlines() if path.exists() else []
    return [json.loads(line) for line in lines[start:]]


class Driver:
    """A warm process that calls view_core.run_captured_view for each job. `ask` returns the job's result."""

    def __init__(self, world, query_fn="default"):
        self.world, self.log = world, world.root / ("driver_%s.popen" % query_fn)
        self.query_fn = query_fn
        self.process = subprocess.Popen([world.python, str(DRIVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                        env=world.env("", self.log), bufsize=1)

    def ask(self, item, out, mode=None, **extra):
        start = len(popen_entries(self.log, 0))
        job = {"case": self.world.tag(item, out), "args": self.world.arguments(item, out), "mode": mode or self.query_fn, **extra}
        self.process.stdin.write(json.dumps(job) + "\n")
        self.process.stdin.flush()
        for line in self.process.stdout:
            if line.startswith("@@"):
                reply = json.loads(line[2:])
                reply["popen"] = popen_entries(self.log, start)
                return reply
        raise RuntimeError("the driver ended without an answer")

    def close(self):
        self.process.stdin.close()
        self.process.wait(30)


# ---------------------------------------------------------------- comparing runs
def _clean(value):
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def snapshot(out, replace=()):
    """relative name -> comparable content of every file under out. Volatile files give None; our own path becomes <OUT>.
    replace: more (old, new) text substitutions, applied to text and JSON before they are compared."""
    out, files = Path(out).resolve(), {}

    def read(path):
        text = path.read_text().replace(str(out), "<OUT>")
        for old, new in replace:
            text = text.replace(old, new)
        return text
    for path in sorted(p for p in out.rglob("*") if p.is_file()):
        name = path.relative_to(out).as_posix()
        if name in VOLATILE_FILES or name.endswith(".log"):
            files[name] = None
        elif name.endswith(".json"):
            value = _clean(json.loads(read(path)))
            files[name] = [[s["stage"], s["returncode"]] for s in value] if name == "stages.json" else value
        elif name.endswith((".txt",)):
            files[name] = read(path)
        else:
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def differences(a, b, where="", tol=1e-9):
    """Paths at which two cleaned values differ; numbers within tol."""
    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if number(a) and number(b):
        return [] if a == b or (math.isfinite(a) and math.isfinite(b) and abs(a - b) <= tol) else [where or "."]
    if isinstance(a, dict) and isinstance(b, dict):
        found = ["%s/%s (only one side)" % (where, k) for k in sorted(set(a) ^ set(b))]
        for key in sorted(set(a) & set(b)):
            found += differences(a[key], b[key], "%s/%s" % (where, key), tol)
        return found
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return ["%s (length %d != %d)" % (where, len(a), len(b))]
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, "%s[%d]" % (where, i), tol)]
    return [] if a == b and type(a) is type(b) else [where or "."]


def stdout_value(text, out):
    return _clean(json.loads(text.replace(str(Path(out).resolve()), "<OUT>"))) if text.strip() else None


def started_processes(entries):
    """(bbox or other children, git calls): what a run started."""
    git = [e for e in entries if e["args"][:1] == ["git"]]
    return [e for e in entries if e not in git], git


# ---------------------------------------------------------------- the run
def add_arguments(parser):
    parser.add_argument("--min-gain-ms", type=float, default=100.0)
    parser.add_argument("--sim-start-ms", type=float, default=0.0, help="delay at the start of the cli bbox child")
    parser.add_argument("--provider-ms", type=float, default=0.0)
    parser.add_argument("--keep", action="store_true", help="keep the output folders of equal pairs too")


def row(what, values):
    summary = metrics.describe(values)
    return {"what": what, "n": summary["n"], "p50_ms": summary["p50"], "p95_ms": summary["p95"], "max_ms": summary["max"]}


def run(ctx):
    python = cv2_python()
    if python is None:
        return {"ok": False, "error": "no interpreter with cv2, numpy and PIL; set HB_CV2_PYTHON"}
    started = time.monotonic()
    work = ctx.out / "work"
    work.mkdir(exist_ok=True)
    variants = ctx.variants or ["cli", "inline"]
    times = {v: [] for v in variants}
    unequal, children, git_calls, provider_calls = [], {v: [] for v in variants}, {v: [] for v in variants}, {}
    with Provider(ctx.provider_ms) as provider:
        world = World(work, provider, python)
        driver = Driver(world) if "direct" in variants else None
        if driver:
            driver.ask(world.cases[0], work / "runs" / "warmup")
        try:
            for number, order in enumerate(metrics.pair_orders(ctx.seed, ctx.pairs, variants)):
                item, shots = world.cases[number % len(world.cases)], {}
                for variant in order:
                    out = work / "runs" / ("%03d_%s" % (number, variant))
                    out.parent.mkdir(exist_ok=True)
                    if variant == "direct":
                        reply = driver.ask(item, out)
                        shots[variant] = {"ms": reply["ms"], "popen": reply["popen"], "error": reply["error"],
                                          "stdout": stdout_value(json.dumps(reply["result"]), out) if reply["result"] else None}
                    else:
                        result = world.run_cli(item, out, variant == "inline", ctx.sim_start_ms)
                        shots[variant] = {**result, "stdout": stdout_value(result["stdout"], out) if result["returncode"] == 0 else None,
                                          "error": None if result["returncode"] == 0 else result["stderr"][-300:]}
                    shots[variant]["calls"] = provider.calls(world.tag(item, out))
                    shots[variant]["files"] = snapshot(out)
                    times[variant].append(shots[variant]["ms"])
                    other, git = started_processes(shots[variant]["popen"])
                    children[variant].append(len(other))
                    git_calls[variant].append(len(git))
                reference = shots[variants[0]]
                bad = []
                for variant in variants[1:]:
                    mine = shots[variant]
                    found = differences(reference["files"], mine["files"]) + differences(reference["stdout"], mine["stdout"], "stdout")
                    if reference["calls"] != mine["calls"]:
                        found.append("provider calls %s != %s" % (reference["calls"], mine["calls"])[:200])
                    if (reference["error"] is None) != (mine["error"] is None):
                        found.append("one run failed: %s | %s" % (reference["error"], mine["error"]))
                    if found:
                        bad.append({"variant": variant, "differences": found[:12]})
                provider_calls[item["id"]] = reference["calls"]
                if bad:
                    unequal.append({"pair": number, "case": item["id"], "against": variants[0], "bad": bad})
                elif not ctx.keep:
                    for variant in variants:
                        shutil.rmtree(work / "runs" / ("%03d_%s" % (number, variant)), ignore_errors=True)
        finally:
            if driver:
                driver.close()
    blocked = [line for line in world.netlog.read_text().splitlines() if line.strip()]
    if getattr(ctx, "guard", None):
        blocked += ctx.guard.blocked()
    spawned = {v: metrics.describe(children[v])["max"] for v in variants}
    no_bbox_process = (all(c == 0 for c in children.get("inline", [])) and all(c == 0 for c in children.get("direct", []))
                       and all(c >= 1 for c in children.get("cli", [1])))
    p50 = {v: metrics.describe(times[v])["p50"] for v in variants}
    gain = round(p50["cli"] - p50["inline"], 3) if "cli" in p50 and "inline" in p50 else None
    checks = {"pairs": ctx.pairs, "pairs_equal": ctx.pairs - len(unequal), "cases": len(world.cases),
              "bbox_processes_max": spawned, "git_calls_per_run_max": {v: max(git_calls[v] or [0]) for v in variants},
              "p50_gain_cli_minus_inline_ms": gain, "min_gain_ms": ctx.min_gain_ms, "sim_start_ms": ctx.sim_start_ms,
              "blocked_network_attempts": len(blocked), "provider_calls_by_case": provider_calls}
    ok = (not unequal and no_bbox_process and not blocked and (gain is None or gain >= ctx.min_gain_ms))
    table = [row(v + " (wall, ms)", times[v]) for v in variants]
    return {"ok": ok, "table": table, "checks": checks, "unequal": unequal,
            "elapsed_s": round(time.monotonic() - started, 1)}
