"""bench.py s2b: the voice camera path with and without the warm camera worker, over a fake SDK.

`World` is one VisionToolController. mode "overlay" runs the real `capture` of assistant/runtime/r1_assistant/voice.py (lease
request, flock, read); mode "base" runs the controller's own capture. Variant legacy has no worker: the old probe, a script
that sleeps SDK init + client constructor + read like the SDK would. Variant worker has a warmed CameraWorkerClient.
A turn is the tool call up to the result callback; the image goes to a mock client, so provider time is 0 and own = total.
Pass: P50 own time of the worker below legacy by `--min-gain-ms`, P95 of the warm capture below `--max-p95-ms`, every sample
an attached, right image, no probe or JPEG directory on the warm path, no RPC outside the camera lock or overlapping another,
no leaked process or descriptor, no network."""
import asyncio
import base64
import contextvars
import json
import os
import re
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from . import metrics
from . import bench_camera as lab

ROOT = Path(__file__).resolve().parents[3]
for _path in (ROOT / "voice", ROOT / "assistant" / "runtime"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

DESCRIPTION = "S2b voice camera path: legacy probe against the warm camera worker, own time of a tool turn (fake SDK)"
VARIANTS = ("legacy", "worker")
SHOT = re.compile(rb"n=(\d+)")

COMMON = r'''
import fcntl, json, os, struct, time
CONFIG = json.loads(os.environ["HB_FAKE_SDK"])
STATE = {"channel": False, "jpeg": None, "timeout": 1.0}

def log(name, **fields):
    line = json.dumps(dict(fields, name=name, pid=os.getpid(), t=time.monotonic_ns())) + "\n"
    fd = os.open(CONFIG["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)

def under_lock():
    probe = os.open(CONFIG["lock"], os.O_RDONLY)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(probe)

def jpeg():
    if STATE["jpeg"] is None:
        STATE["jpeg"] = open(CONFIG["jpeg"], "rb").read()
    return STATE["jpeg"]
'''

FAKE_SDK = COMMON + r'''
def numbered(data, n):
    tag = b"n=%d" % n
    return data[:2] + b"\xff\xfe" + struct.pack(">H", len(tag) + 2) + tag + data[2:]

def behaviour():
    """The next read's behaviour: the first word of the modes file, which is then used up."""
    try:
        words = open(CONFIG["modes"]).read().split()
    except OSError:
        words = []
    open(CONFIG["modes"], "w").write(" ".join(words[1:]))
    return words[0] if words else "ok"

def ChannelFactoryInitialize(domain=0, interface=None):
    log("ChannelFactoryInitialize", domain=domain, interface=interface)
    time.sleep(CONFIG["init_ms"] / 1000.0)
    STATE["channel"] = True

class VideoClient:  # like the real one: the constructor sleeps, there is no Close()
    def __init__(self):
        log("VideoClient")
        time.sleep(CONFIG["ctor_ms"] / 1000.0)
    def SetTimeout(self, seconds):
        STATE["timeout"] = seconds
        log("SetTimeout", seconds=seconds)
    def Init(self):
        if not STATE["channel"]:
            raise RuntimeError("ChannelFactoryInitialize was not called")
        log("Init")
    def GetImageSample(self):
        with open(CONFIG["log"]) as handle:
            n = 1 + sum(1 for line in handle if '"GetImageSample"' in line)  # across processes
        mode = behaviour()
        log("GetImageSample", n=n, locked=under_lock(), mode=mode)
        if mode == "raise":
            log("GetImageSampleEnd", n=n)
            raise RuntimeError("fake sdk fault")
        time.sleep(STATE["timeout"] if mode == "timeout" else CONFIG["rpc_ms"] / 1000.0)
        log("GetImageSampleEnd", n=n)
        if mode == "timeout":
            return 3104, None
        if mode == "transport":
            return 3102, None
        frame = numbered(jpeg(), n)
        return 0, (frame[:-2] if mode == "short" else frame)
'''

PROBE = COMMON + r'''
import sys
out = sys.argv[sys.argv.index("--save-dir") + 1]
log("probe", locked=under_lock())
time.sleep((CONFIG["init_ms"] + CONFIG["ctor_ms"] + CONFIG["rpc_ms"]) / 1000.0)
open(os.path.join(out, "frame.jpg"), "wb").write(jpeg())
'''

ACTIVE = contextvars.ContextVar("s2b_world", default=None)  # the World of the calling context
_SHARED = {"users": 0, "undo": [], "overlay": None}


def overlay_capture():
    """The `capture` of r1_assistant.voice.install(), taken from a throw-away subclass; the rest of install() is undone."""
    if _SHARED["overlay"] is None:
        from hb_voice import gesture_tools, latency, vision_tools
        from r1_assistant import voice as overlay

        class Scratch(vision_tools.VisionToolController):
            _r1_assistant_installed = False
        saved = (vision_tools.VISION_TOOL_INSTRUCTIONS, gesture_tools.GestureToolController._send_owner_request,
                 latency.TurnLatencyTracker.set_transcript, overlay.install_tts_fallback, vision_tools.VisionToolController)
        try:
            vision_tools.VisionToolController, overlay.install_tts_fallback = Scratch, lambda: None
            overlay.install()
            _SHARED["overlay"] = Scratch.__dict__["_capture_serialized"]
        finally:
            (vision_tools.VISION_TOOL_INSTRUCTIONS, gesture_tools.GestureToolController._send_owner_request,
             latency.TurnLatencyTracker.set_transcript, overlay.install_tts_fallback,
             vision_tools.VisionToolController) = saved
    return _SHARED["overlay"]


def _share():
    """Process-wide doubles for every World, each asking the World of its own context: the assistant HTTP calls of the
    overlay, the camera lock of the base capture and a count of JPEG directories made by the old probe path."""
    from hb_voice import approach_tools, vision_tools
    from r1_assistant import voice as overlay
    if _SHARED["users"] == 0:
        original_claim, original_tmp = approach_tools.claim_camera, tempfile.TemporaryDirectory

        def tmp(*args, **kwargs):
            if kwargs.get("prefix") == "hb-voice-camera-":
                ACTIVE.get().tempdirs += 1
            return original_tmp(*args, **kwargs)
        _SHARED["undo"] = [(overlay, "call", overlay.call), (approach_tools, "enabled", approach_tools.enabled),
                           (approach_tools, "claim_camera", original_claim), (vision_tools, "tempfile", vision_tools.tempfile)]
        overlay.call = lambda path, payload: ACTIVE.get().assistant(path, payload)
        approach_tools.enabled = lambda: ACTIVE.get() is not None and ACTIVE.get().base_lock
        approach_tools.claim_camera = lambda: original_claim(str(ACTIVE.get().lock))
        vision_tools.tempfile = SimpleNamespace(TemporaryDirectory=tmp)
    _SHARED["users"] += 1


def _unshare():
    _SHARED["users"] -= 1
    if _SHARED["users"] == 0:
        for owner, name, value in _SHARED["undo"]:
            setattr(owner, name, value)


def counting_permit(world, revoke_at):
    """A real _Permit of the world's controller that is revoked when its n-th authorize_read is asked for."""
    from hb_voice import vision_tools

    class Permit(vision_tools._Permit):
        calls = 0

        def authorize_read(self, dispatch):
            Permit.calls += 1
            if Permit.calls == revoke_at:
                self.revoke()
            super().authorize_read(dispatch)
    return Permit(next(world.vision._turns))


class Turn(object):
    """What one tool call did."""

    def __init__(self, tasks, paramses, before, after, began, ended):
        sent = [call for params in paramses for call in params.llm.send_client_event.await_args_list]
        results = [{} if task.cancelled() else params.result_callback.await_args.args[0]
                   for task, params in zip(tasks, paramses)]
        self.cancelled = tasks[0].cancelled()
        self.result, self.statuses = results[0], [result.get("status") for result in results]
        self.status = self.statuses[0]
        self.images = [base64.b64decode(c.args[0].item.content[0].image_url.split(",", 1)[1]) for c in sent]
        self.sdk, self.probes = after["sdk"] - before["sdk"], after["probe"] - before["probe"]
        self.acquires, self.releases = after["acquire"] - before["acquire"], after["release"] - before["release"]
        self.own_ms = (ended - began) / 1e6
        match = SHOT.search(self.images[0][:64]) if self.images else None
        self.shot = int(match.group(1)) if match else None


class World(object):
    def __init__(self, root, *, worker, mode="overlay", base_lock=True, init_ms=250, ctor_ms=0, rpc_ms=80,
                 camera_timeout_s=0.5, attempts=3, jpeg=None, frame_max_age_ms=1000):
        from hb_voice import vision_tools
        from hb_voice.camera_client import CameraWorkerClient
        self.root = Path(root)
        self.mode, self.base_lock, self.tempdirs = mode, base_lock, 0
        self.jpeg = jpeg or lab.sized_jpeg(512 * 1024)
        self.camera = lab.FakeCamera(self.root / "sdk", init_ms=init_ms, ctor_ms=ctor_ms, rpc_ms=rpc_ms, jpeg=self.jpeg)
        self.lock, self.modes = self.root / "camera.lock", self.root / "modes"
        self.lock.touch()
        self.modes.write_text("")
        config = dict(json.loads(self.camera.env["HB_FAKE_SDK"]), lock=str(self.lock), modes=str(self.modes))
        self.camera.env["HB_FAKE_SDK"] = json.dumps(config)
        (self.root / "sdk" / "unitree_sdk2py" / "_fake.py").write_text(FAKE_SDK)
        self.probe = self.root / "probe.py"
        self.probe.write_text(PROBE)
        self.client = (CameraWorkerClient(network_interface="lo", camera_python=sys.executable, env=self.camera.env,
                                          rpc_timeout_ms=round(camera_timeout_s * 1000), frame_max_age_ms=frame_max_age_ms)
                       if worker else None)

        class Controller(vision_tools.VisionToolController):
            pass
        if mode == "overlay":
            Controller._capture_serialized = overlay_capture()
        self.vision = Controller(network_interface="lo", camera_probe=self.probe, python_executable=Path(sys.executable),
                                 camera_timeout_s=camera_timeout_s, camera_attempts=attempts, camera_worker=self.client)
        self.events, self.hold = [], threading.Event()
        self.hold.set()  # clear it to keep /camera/acquire pending
        self._env = {key: os.environ.get(key) for key in ("HB_FAKE_SDK", "R1_ASSISTANT_CAMERA_LOCK")}
        _share()

    def assistant(self, path, payload):
        self.events.append((path, time.monotonic_ns()))
        if path == "/camera/acquire":
            self.hold.wait(10)
            return {"status": "reserved", "task_id": "lease-%d" % len(self.events)}
        return {"status": "released"}

    def permit(self, revoke_at):
        return counting_permit(self, revoke_at)

    async def start(self):
        """Warm the worker as run_bot does. Returns the warm time in ms."""
        began = time.monotonic()
        await self.vision.start_camera_worker()
        if self.client is not None and self.client.state != "WARM":
            raise RuntimeError("camera worker is " + self.client.state)
        return (time.monotonic() - began) * 1000.0

    def counts(self):
        names = [call["name"] for call in self.camera.calls()]
        paths = [path for path, _ in self.events]
        return {"sdk": names.count("GetImageSample"), "probe": names.count("probe"),
                "acquire": paths.count("/camera/acquire"), "release": paths.count("/camera/release")}

    def modes_next(self, *modes):
        """The behaviour of the next SDK reads: ok, short, timeout, transport, raise."""
        self.modes.write_text(" ".join(modes))

    def activate(self):
        """Make this World the one the process-wide doubles and the probe's environment answer for."""
        ACTIVE.set(self)
        os.environ.update(HB_FAKE_SDK=self.camera.env["HB_FAKE_SDK"], R1_ASSISTANT_CAMERA_LOCK=str(self.lock))

    async def turn(self, *, permit=None, revoke_first=False, during=None, calls=1):
        """One granted tool call of a new turn, as CameraConsent does it: open_turn, then hold_permit, then the handler.
        `calls` > 1 makes that many calls at once under the one permit; `during` gets the first call's task."""
        self.activate()
        self.vision.stop_captures()
        if permit is not None:
            self.vision._permit = permit
        self.vision.hold_permit()
        if revoke_first:
            self.vision.stop_captures()
        paramses = [SimpleNamespace(llm=SimpleNamespace(send_client_event=AsyncMock()), result_callback=AsyncMock())
                    for _ in range(calls)]
        before, began = self.counts(), time.monotonic_ns()
        tasks = [asyncio.create_task(self.vision.inspect_camera(params)) for params in paramses]
        if during is not None:
            await during(tasks[0])
        await asyncio.wait(tasks, timeout=10)
        ended = time.monotonic_ns()
        if not all(task.done() for task in tasks):
            for task in tasks:
                task.cancel()
            raise TimeoutError("the tool call did not end")
        return Turn(tasks, paramses, before, self.counts(), began, ended)

    async def until(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > end:
                raise TimeoutError("condition not met")
            await asyncio.sleep(0.002)

    def rpcs(self):
        """(begin_ns, end_ns, n, locked) of every SDK read, in order."""
        calls = self.camera.calls()
        ends = {c["n"]: c["t"] for c in calls if c["name"] == "GetImageSampleEnd"}
        return sorted((c["t"], ends.get(c["n"], c["t"]), c["n"], c["locked"]) for c in calls if c["name"] == "GetImageSample")

    def audit(self):
        """SDK reads made, reads that overlapped the one before, reads made without the camera lock held."""
        spans = self.rpcs()
        return {"rpcs": len(spans), "overlapping": sum(1 for a, b in zip(spans, spans[1:]) if b[0] < a[1]),
                "unlocked": sum(1 for span in spans if not span[3])}

    async def close(self):
        """Stop the worker, undo the process-wide doubles; returns the pids of fake SDK processes still alive."""
        await self.vision.close_camera_worker()
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _unshare()
        return [pid for pid in {c["pid"] for c in self.camera.calls("VideoClient")} if lab.alive(pid)]


def same_frame(image, jpeg):
    """The SDK's frame has a numbering comment after the SOI marker; the probe copies the file."""
    return image == jpeg or (image[:2] == jpeg[:2] and image.endswith(jpeg[2:]) and SHOT.search(image[:64]) is not None)


def add_arguments(parser):
    parser.add_argument("--init-ms", type=int, default=250, help="fake DDS init, paid per capture by the probe")
    parser.add_argument("--ctor-ms", type=int, default=0, help="fake VideoClient constructor (0.5 s in the real SDK)")
    parser.add_argument("--rpc-ms", type=int, default=80)
    parser.add_argument("--jpeg-kib", type=int, default=512)
    parser.add_argument("--cold", type=int, default=5, help="turns before the worker is warm; they use the probe")
    parser.add_argument("--min-gain-ms", type=float, default=150.0)
    parser.add_argument("--max-p95-ms", type=float, default=150.0)


def summary(name, turns):
    own, capture = metrics.describe([t.own_ms for t in turns]), metrics.describe([t.result.get("capture_ms") for t in turns])
    return {"variant": name, "n": len(turns), "own_p50_ms": own["p50"], "own_p95_ms": own["p95"],
            "capture_p50_ms": capture["p50"], "capture_p95_ms": capture["p95"]}


async def run(ctx):
    started = time.monotonic()
    names = ctx.variants or list(VARIANTS)
    options = dict(init_ms=ctx.init_ms, ctor_ms=ctx.ctor_ms, rpc_ms=ctx.rpc_ms, jpeg=lab.sized_jpeg(ctx.jpeg_kib * 1024))
    root, fds_before = ctx.out / "s2b", lab.open_fds()
    worlds = {name: World(root / name, worker=name == "worker", **options) for name in names}
    turns, bad, cold, warm_ms = {name: [] for name in names}, {name: 0 for name in names}, [], None
    try:
        if "worker" in worlds:
            for _ in range(ctx.cold):  # before the first start(): the worker is COLD and the old probe answers
                cold.append(await worlds["worker"].turn())
            warm_ms = await worlds["worker"].start()
        for order in metrics.pair_orders(ctx.seed, ctx.pairs, names):
            for name in order:
                turn = await worlds[name].turn()
                bad[name] += not (turn.status == "image_attached" and len(turn.images) == 1
                                  and same_frame(turn.images[0], options["jpeg"]))
                turn.images = []
                turns[name].append(turn)
    finally:
        leaked = [pid for world in worlds.values() for pid in await world.close()]
    rows = [summary(name, turns[name]) for name in names]
    if cold:
        rows.insert(0, summary("worker-cold", cold))
    own = {name: metrics.describe([t.own_ms for t in turns[name]]) for name in names}
    gain = round(own["legacy"]["p50"] - own["worker"]["p50"], 3) if {"legacy", "worker"} <= set(names) else None
    warm = metrics.describe([t.result.get("capture_ms") for t in turns.get("worker", [])])
    audit = worlds["worker"].audit() if "worker" in worlds else {}
    blocked = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    checks = {"own_p50_gain_ms": gain, "gain_ok": gain is not None and gain >= ctx.min_gain_ms,
              "warm_capture_p95_ms": warm["p95"], "p95_ok": warm["p95"] is not None and warm["p95"] < ctx.max_p95_ms,
              "bad_samples": bad, "warm_probes": sum(t.probes for t in turns.get("worker", [])),
              "warm_jpeg_dirs": worlds["worker"].tempdirs - len(cold) if "worker" in worlds else None,
              "legacy_jpeg_dirs": worlds["legacy"].tempdirs if "legacy" in worlds else None,
              "cold_probes": sum(t.probes for t in cold), "cold_state": "COLD", "warm_start_ms": warm_ms and round(warm_ms, 1),
              "rpc_audit": audit, "leaked_pids": leaked, "leaked_fds": lab.open_fds() - fds_before,
              "blocked_network_attempts": blocked}
    ok = (not sum(bad.values()) and not checks["warm_probes"] and not checks["warm_jpeg_dirs"] and not leaked
          and not checks["leaked_fds"] and blocked == 0 and not audit.get("overlapping") and not audit.get("unlocked")
          and checks["cold_probes"] == len(cold) and (gain is None or (checks["gain_ok"] and checks["p95_ok"])))
    return {"ok": ok, "table": rows, "checks": checks, "pairs": ctx.pairs, "jpeg_bytes": len(options["jpeg"]),
            "fake_sdk_ms": {"init": ctx.init_ms, "ctor": ctx.ctor_ms, "rpc": ctx.rpc_ms},
            "fake_provider_ms": 0, "elapsed_s": round(time.monotonic() - started, 1)}
