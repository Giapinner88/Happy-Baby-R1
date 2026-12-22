"""bench.py s2b: the voice camera path through the warm camera worker, over a fake SDK.

`World` is one VisionToolController. mode "overlay" runs the real `capture` of assistant/runtime/r1_assistant/voice.py (lease
request, flock, read); mode "base" runs the controller's own capture.
A turn is the tool call up to the result callback; the image goes to a double of VisionReplyCoordinator, so provider time is
0 and own = total. The first turn finds no process and pays for the start; the other rows are warm.
Pass: P95 of the warm capture below `--max-p95-ms`, every sample an attached, right image, one process, no RPC outside the
camera lock or overlapping another, no leaked process or descriptor, no network."""
import asyncio
import base64
import contextvars
import json
import os
import re
import struct
import sys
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

DESCRIPTION = "S2b voice camera path through the warm camera worker, own time of a tool turn (fake SDK)"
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
    overlay and the camera lock of the base capture."""
    from hb_voice import approach_tools
    from r1_assistant import voice as overlay
    if _SHARED["users"] == 0:
        original_claim = approach_tools.claim_camera
        _SHARED["undo"] = [(overlay, "call", overlay.call), (approach_tools, "enabled", approach_tools.enabled),
                           (approach_tools, "claim_camera", original_claim)]
        overlay.call = lambda path, payload: ACTIVE.get().assistant(path, payload)
        approach_tools.enabled = lambda: ACTIVE.get() is not None and ACTIVE.get().base_lock
        approach_tools.claim_camera = lambda: original_claim(str(ACTIVE.get().lock))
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


class Reply(object):
    """Stands for VisionReplyCoordinator: keeps the images instead of sending them. The real one is tested in S3a."""

    def __init__(self):
        self.images = []

    def invalidate_turn(self, turn_id):
        pass

    def cancelled(self, call_id):
        pass

    async def abandon(self, *, call_id, result_callback):
        await result_callback({"ok": False, "status": "turn_over"})

    async def complete_image_call(self, *, turn_id, call_id, permit, image_item, result, result_callback):
        permit.check()
        self.images.append(base64.b64decode(image_item.content[0].image_url.split(",", 1)[1]))
        await result_callback(result)


class Turn(object):
    """What one tool call did."""

    def __init__(self, tasks, paramses, images, before, after, began, ended):
        results = [{} if task.cancelled() else params.result_callback.await_args.args[0]
                   for task, params in zip(tasks, paramses)]
        self.cancelled = tasks[0].cancelled()
        self.result, self.statuses = results[0], [result.get("status") for result in results]
        self.status = self.statuses[0]
        self.images, self.sdk = images, after["sdk"] - before["sdk"]
        self.acquires, self.releases = after["acquire"] - before["acquire"], after["release"] - before["release"]
        self.own_ms = (ended - began) / 1e6
        match = SHOT.search(self.images[0][:64]) if self.images else None
        self.shot = int(match.group(1)) if match else None


class World(object):
    def __init__(self, root, *, mode="overlay", base_lock=True, init_ms=250, ctor_ms=0, rpc_ms=80,
                 camera_timeout_s=0.5, attempts=3, jpeg=None, frame_max_age_ms=1000):
        from hb_voice import vision_tools
        from hb_voice.camera_client import CameraWorkerClient
        self.root = Path(root)
        self.mode, self.base_lock = mode, base_lock
        self.jpeg = jpeg or lab.sized_jpeg(512 * 1024)
        self.camera = lab.FakeCamera(self.root / "sdk", init_ms=init_ms, ctor_ms=ctor_ms, rpc_ms=rpc_ms, jpeg=self.jpeg)
        self.lock, self.modes = self.root / "camera.lock", self.root / "modes"
        self.lock.touch()
        self.modes.write_text("")
        config = dict(json.loads(self.camera.env["HB_FAKE_SDK"]), lock=str(self.lock), modes=str(self.modes))
        self.camera.env["HB_FAKE_SDK"] = json.dumps(config)
        (self.root / "sdk" / "unitree_sdk2py" / "_fake.py").write_text(FAKE_SDK)
        self.client = CameraWorkerClient(network_interface="lo", camera_python=sys.executable, env=self.camera.env,
                                         rpc_timeout_ms=round(camera_timeout_s * 1000), frame_max_age_ms=frame_max_age_ms)

        class Controller(vision_tools.VisionToolController):
            pass
        if mode == "overlay":
            Controller._capture_serialized = overlay_capture()
        self.vision = Controller(network_interface="lo", camera_timeout_s=camera_timeout_s, camera_attempts=attempts,
                                 camera_worker=self.client)
        self.vision.reply = self.reply = Reply()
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
        if self.client.state != "WARM":
            raise RuntimeError("camera worker is " + self.client.state)
        return (time.monotonic() - began) * 1000.0

    def counts(self):
        names = [call["name"] for call in self.camera.calls()]
        paths = [path for path, _ in self.events]
        return {"sdk": names.count("GetImageSample"), "acquire": paths.count("/camera/acquire"), "release": paths.count("/camera/release")}

    def modes_next(self, *modes):
        """The behaviour of the next SDK reads: ok, short, timeout, transport, raise."""
        self.modes.write_text(" ".join(modes))

    def activate(self):
        """Make this World the one the process-wide doubles answer for."""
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
        paramses = [SimpleNamespace(tool_call_id="call_%d" % n, result_callback=AsyncMock()) for n in range(calls)]
        sent, before, began = len(self.reply.images), self.counts(), time.monotonic_ns()
        tasks = [asyncio.create_task(self.vision.inspect_camera(params)) for params in paramses]
        if during is not None:
            await during(tasks[0])
        await asyncio.wait(tasks, timeout=10)
        ended = time.monotonic_ns()
        if not all(task.done() for task in tasks):
            for task in tasks:
                task.cancel()
            raise TimeoutError("the tool call did not end")
        return Turn(tasks, paramses, self.reply.images[sent:], before, self.counts(), began, ended)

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
    """The fake SDK's frame has a numbering comment after the SOI marker."""
    return image[:2] == jpeg[:2] and image.endswith(jpeg[2:]) and SHOT.search(image[:64]) is not None


def add_arguments(parser):
    parser.add_argument("--init-ms", type=int, default=250, help="fake DDS init, paid once per process")
    parser.add_argument("--ctor-ms", type=int, default=0, help="fake VideoClient constructor (0.5 s in the real SDK)")
    parser.add_argument("--rpc-ms", type=int, default=80)
    parser.add_argument("--jpeg-kib", type=int, default=512)
    parser.add_argument("--max-p95-ms", type=float, default=150.0)


def summary(name, turns):
    own, capture = metrics.describe([t.own_ms for t in turns]), metrics.describe([t.result.get("capture_ms") for t in turns])
    return {"variant": name, "n": len(turns), "own_p50_ms": own["p50"], "own_p95_ms": own["p95"],
            "capture_p50_ms": capture["p50"], "capture_p95_ms": capture["p95"]}


async def run(ctx):
    started = time.monotonic()
    options = dict(init_ms=ctx.init_ms, ctor_ms=ctx.ctor_ms, rpc_ms=ctx.rpc_ms, jpeg=lab.sized_jpeg(ctx.jpeg_kib * 1024))
    fds_before, turns, bad = lab.open_fds(), [], 0
    world = World(ctx.out / "s2b", **options)
    try:
        for _ in range(ctx.pairs + 1):
            turn = await world.turn()
            bad += not (turn.status == "image_attached" and len(turn.images) == 1
                        and same_frame(turn.images[0], options["jpeg"]))
            turn.images = []
            world.reply.images.clear()
            turns.append(turn)
    finally:
        leaked = await world.close()
    warm = metrics.describe([t.result.get("capture_ms") for t in turns[1:]])
    audit = world.audit()
    blocked = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    checks = {"warm_capture_p95_ms": warm["p95"], "p95_ok": warm["p95"] is not None and warm["p95"] < ctx.max_p95_ms,
              "bad_samples": bad, "processes": world.client.generation, "rpc_audit": audit, "leaked_pids": leaked,
              "leaked_fds": lab.open_fds() - fds_before, "blocked_network_attempts": blocked}
    ok = (not bad and checks["p95_ok"] and checks["processes"] == 1 and not leaked and not checks["leaked_fds"]
          and blocked == 0 and not audit["overlapping"] and not audit["unlocked"] and audit["rpcs"] == len(turns))
    return {"ok": ok, "table": [summary("first turn, no process yet", turns[:1]), summary("warm", turns[1:])],
            "checks": checks, "jpeg_bytes": len(options["jpeg"]),
            "fake_sdk_ms": {"init": ctx.init_ms, "ctor": ctx.ctor_ms, "rpc": ctx.rpc_ms},
            "fake_provider_ms": 0, "elapsed_s": round(time.monotonic() - started, 1)}
