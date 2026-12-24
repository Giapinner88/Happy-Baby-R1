"""bench.py camera: S2a camera worker against a fake SDK in a child process.

Part 1 starts and stops `--warms` workers (fake DDS init `--init-ms`, fake VideoClient constructor `--ctor-ms`) and checks
that warming asked the camera for nothing. Part 2 starts one worker and reads `--reads` frames one after another (fake SDK
read `--rpc-ms`, JPEG `--jpeg-kib`). Pass: P95 of read request sent -> validated bytes in hand below `--max-p95-ms`, no
GetImageSample while warming, one VideoClient per process, no invalid read, no leaked process or descriptor, no blocked
network attempt."""
import contextlib
import fcntl
import json
import os
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

from . import fakes, metrics

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "voice"))
from hb_voice.camera_client import CameraWorkerClient  # noqa: E402

DESCRIPTION = "S2a camera worker: warm cost, read-to-bytes latency, SDK call counts and leaks (fake SDK)"
VARIANTS = ("worker",)
PROFILE = fakes.DelayProfile()  # the assumed SDK delays of the speed lab

FAKE_SDK = '''
import json, os, time
CONFIG = json.loads(os.environ["HB_FAKE_SDK"])
STATE = {"channel": False, "jpeg": None, "timeout": 1.0}

def log(name, **fields):
    line = json.dumps(dict(fields, name=name, pid=os.getpid(), t=time.monotonic_ns())) + "\\n"
    fd = os.open(CONFIG["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)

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
            calls = sum(1 for line in handle if '"GetImageSample"' in line)  # across processes
        log("GetImageSample")
        mode = CONFIG["plan"][calls] if calls < len(CONFIG["plan"]) else "ok"
        if mode == "raise":
            raise RuntimeError("fake sdk fault")
        if STATE["jpeg"] is None:
            STATE["jpeg"] = open(CONFIG["jpeg"], "rb").read()
        if mode == "timeout":
            time.sleep(STATE["timeout"])
            return 3104, None
        time.sleep(CONFIG["rpc_ms"] / 1000.0)
        if mode == "transport":
            return 3102, None
        return 0, (STATE["jpeg"][:-2] if mode == "short" else STATE["jpeg"])
'''
FAKE_FILES = {"unitree_sdk2py/__init__.py": "", "unitree_sdk2py/_fake.py": FAKE_SDK,
              "unitree_sdk2py/core/__init__.py": "",
              "unitree_sdk2py/core/channel.py": "from .._fake import ChannelFactoryInitialize\n",
              "unitree_sdk2py/go2/__init__.py": "", "unitree_sdk2py/go2/video/__init__.py": "",
              "unitree_sdk2py/go2/video/video_client.py": "from ..._fake import VideoClient\n"}


class Stopped(RuntimeError):
    """What the product's CaptureStopped is to the client: the permit was revoked."""


class Permit(object):
    """The three things CameraWorkerClient needs from the product's _Permit. `revoke_at=n`: the n-th authorize_read call
    finds the permit revoked (1 is the read request, 2 the go that releases the SDK call)."""

    def __init__(self, revoke_at=None):
        self.permit_id, self.valid, self._lock = uuid.uuid4().hex, True, threading.Lock()
        self.revoke_at, self.calls = revoke_at, 0

    def check(self):
        if not self.valid:
            raise Stopped("permit revoked")

    def authorize_read(self, dispatch):
        with self._lock:
            self.calls += 1
            self.valid = self.valid and self.calls != self.revoke_at
            self.check()
            dispatch()

    def revoke(self):
        with self._lock:
            self.valid = False


@contextlib.contextmanager
def lease(path):
    """A file descriptor holding an exclusive flock, like the camera lease of the overlay."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def sized_jpeg(size):
    """A valid JPEG of about `size` bytes: the small fake image plus comment segments."""
    base = fakes.make_jpeg()
    out, pad = bytearray(base[:2]), max(0, size - len(base))
    while pad >= 4:
        n = min(pad, 65537)
        out += b"\xff\xfe" + struct.pack(">H", n - 2) + b"\0" * (n - 4)
        pad -= n
    return bytes(out + base[2:])


class FakeCamera(object):
    """A fake unitree_sdk2py package in `directory` and the environment that makes a child process import it."""

    def __init__(self, directory, *, init_ms=0, ctor_ms=500, rpc_ms=0, jpeg=None, plan=()):
        directory = Path(directory)
        for name, text in FAKE_FILES.items():
            (directory / name).parent.mkdir(parents=True, exist_ok=True)
            (directory / name).write_text(text)
        self.jpeg = jpeg or fakes.make_jpeg()
        (directory / "frame.jpg").write_bytes(self.jpeg)
        self.log = directory / "sdk.log"
        self.log.write_text("")
        config = {"log": str(self.log), "init_ms": init_ms, "ctor_ms": ctor_ms, "rpc_ms": rpc_ms,
                  "jpeg": str(directory / "frame.jpg"), "plan": list(plan)}
        self.env = dict(os.environ, HB_FAKE_SDK=json.dumps(config),
                        PYTHONPATH=os.pathsep.join(filter(None, [str(directory), os.environ.get("PYTHONPATH")])))

    def calls(self, name=None):
        lines = [json.loads(line) for line in self.log.read_text().splitlines() if line]
        return [c for c in lines if name is None or c["name"] == name]

    def per_process(self, name):
        """name -> how many times each process called it."""
        counts = {}
        for call in self.calls(name):
            counts[call["pid"]] = counts.get(call["pid"], 0) + 1
        return counts

    def counts(self):
        counts = {}
        for call in self.calls():
            counts[call["name"]] = counts.get(call["name"], 0) + 1
        return counts


def open_fds():
    return len(os.listdir("/proc/self/fd"))


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] not in "ZX"  # X: its parent is just collecting it
    except OSError:
        return False


def row(what, values):
    summary = metrics.describe(values)
    return {"what": what, "n": summary["n"], "p50_ms": summary["p50"], "p95_ms": summary["p95"]}


def add_arguments(parser):
    parser.add_argument("--reads", type=int, default=200)
    parser.add_argument("--warms", type=int, default=30)
    parser.add_argument("--init-ms", type=int, default=PROFILE.sdk_init_ms)
    parser.add_argument("--ctor-ms", type=int, default=500, help="the real VideoClient constructor sleeps 0.5 s")
    parser.add_argument("--rpc-ms", type=int, default=PROFILE.camera_rpc_ms)
    parser.add_argument("--jpeg-kib", type=int, default=512)
    parser.add_argument("--max-p95-ms", type=float, default=130.0)


def run(ctx):
    started = time.monotonic()
    work = ctx.out / "camera"
    work.mkdir(exist_ok=True)
    camera = FakeCamera(work, init_ms=ctx.init_ms, ctor_ms=ctx.ctor_ms, rpc_ms=ctx.rpc_ms,
                        jpeg=sized_jpeg(ctx.jpeg_kib * 1024))

    def new_client():
        return CameraWorkerClient(network_interface="lo", camera_python=sys.executable, env=camera.env)

    fds_before, pids, warm_ms = open_fds(), [], []
    for _ in range(ctx.warms):
        client = new_client()
        begin = time.monotonic()
        client.start()
        warm_ms.append((time.monotonic() - begin) * 1000)
        pids.append(client.pid)
        client.close()
    warming = camera.counts()
    camera_calls_warming = warming.get("GetImageSample", 0)

    client, rows, bad, wall_ms = new_client(), [], 0, []
    client.start()
    pids.append(client.pid)
    with lease(work / "lease.lock") as fd:
        for turn in range(ctx.reads):
            permit, begin = Permit(), time.monotonic()
            try:
                capture = client.read(permit, fd, "bench", turn, time.monotonic_ns() + 2 * 10 ** 9)
            except Exception:
                bad += 1
                continue
            wall_ms.append((time.monotonic() - begin) * 1000)
            bad += capture.jpeg != camera.jpeg
            rows.append(capture)
    client.close()
    leaked = [pid for pid in pids if alive(pid)]
    elapsed = metrics.describe([c.elapsed_ms for c in rows])
    table = [row("warm: spawn + SDK init", warm_ms), row("read sent -> bytes", [c.elapsed_ms for c in rows]),
             row("  sdk call inside", [c.rpc_ms for c in rows]), row("  ipc and checks", [c.ipc_ms for c in rows]),
             row("read() wall clock", wall_ms)]
    blocked = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    counts = camera.counts()
    checks = {"p95_ms": elapsed["p95"], "p95_ok": elapsed["p95"] is not None and elapsed["p95"] < ctx.max_p95_ms,
              "camera_calls_while_warming": camera_calls_warming, "bad_reads": bad,
              "clients_built_per_process": sorted(set(camera.per_process("VideoClient").values())),
              "warming_calls": {k: v for k, v in warming.items() if k != "ChannelFactoryInitialize"},
              "leaked_pids": leaked, "leaked_fds": open_fds() - fds_before, "blocked_network_attempts": blocked}
    ok = (checks["p95_ok"] and not camera_calls_warming and not bad and not leaked and not checks["leaked_fds"]
          and blocked == 0 and len(rows) == ctx.reads and checks["clients_built_per_process"] == [1])
    return {"ok": ok, "table": table, "checks": checks, "sdk_calls": counts, "reads": ctx.reads, "warms": ctx.warms,
            "jpeg_bytes": len(camera.jpeg), "elapsed_s": round(time.monotonic() - started, 1)}
