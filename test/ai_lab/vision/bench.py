"""I03 measurements on the train host, synthetic only. Not robot numbers.

  python bench.py --section capture|prefetch|resize --out DIR [--n N]

capture : real VisionToolController.inspect_camera with a stub probe child
          (a) baseline  (b) temp dir on disk vs /dev/shm
prefetch: fake camera with a stated delay, prefetch vs none (c)
resize  : long edge 384/640/960/original at one JPEG quality (d)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
for extra in (HERE, ROOT / "voice"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import io  # noqa: E402

from PIL import Image  # noqa: E402

import scenes as sc  # noqa: E402

STUB = HERE / "probe_stub.py"
SYSTEM_PYTHON = Path("/usr/bin/python3")
EDGES = (384, 640, 960, None)  # None = original, untouched


def pct(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q / 100 * (len(ordered) - 1))))]


def summary(values):
    return {"n": len(values), "p50": round(pct(values, 50), 3), "p95": round(pct(values, 95), 3), "max": round(max(values), 3)}


def meta():
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    cpu = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "?")
    import PIL
    return {"cpu": cpu, "python": platform.python_version(), "pillow": PIL.__version__, "base_sha": sha,
            "note": "synthetic, train CPU, NOT robot numbers"}


# ---------- resize ----------

def resize_long_edge(jpeg: bytes, edge, quality: int = sc.QUALITY) -> bytes:
    """Decode, shrink so the long edge is `edge`, re-encode. Never upscales: a smaller image is returned untouched."""
    if edge is None:
        return jpeg
    image = Image.open(io.BytesIO(jpeg))
    w, h = image.size
    if max(w, h) <= edge:
        return jpeg
    scale = edge / max(w, h)
    image = image.convert("RGB").resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


def section_resize(n: int) -> dict:
    scenes = sc.build_scenes()
    jpegs = {name: s.jpeg() for name, s in scenes.items()}
    rows = {}
    for edge in EDGES:
        label = "original" if edge is None else str(edge)
        per_scene, checks = {}, {}
        for name, scene in scenes.items():
            cpu, wall = [], []
            data = jpegs[name]
            for _ in range(n):
                c0, w0 = time.process_time(), time.perf_counter()
                data = resize_long_edge(jpegs[name], edge)
                cpu.append((time.process_time() - c0) * 1000)
                wall.append((time.perf_counter() - w0) * 1000)
            image = Image.open(io.BytesIO(data))
            per_scene[name] = {"size": list(image.size), "bytes": len(data), "b64_bytes": 4 * ((len(data) + 2) // 3),
                               "cpu_ms": summary(cpu), "wall_ms": summary(wall)}
            checks[name] = sc.check_scene(scene, image)
        rows[label] = {"per_scene": per_scene, "checks": checks, "rss_kb": peak_rss(edge, jpegs["payload_texture"])}
    return rows


def peak_rss(edge, jpeg: bytes) -> dict:
    """Peak RSS growth (VmHWM, kB) of a fresh process doing 20 resizes of the texture frame (worst-case bytes).

    ru_maxrss is not used: it carries the parent's peak across exec.
    """
    code = (
        "import sys,io\nfrom PIL import Image\n"
        "def hwm():\n  return int([l for l in open('/proc/self/status') if l.startswith('VmHWM')][0].split()[1])\n"
        "data=open(sys.argv[1],'rb').read();edge=None if sys.argv[2]=='None' else int(sys.argv[2])\n"
        "base=hwm()\n"
        "for _ in range(20):\n"
        "  im=Image.open(io.BytesIO(data))\n"
        "  if edge and max(im.size)>edge:\n"
        "    s=edge/max(im.size);im=im.convert('RGB').resize((round(im.size[0]*s),round(im.size[1]*s)),Image.Resampling.LANCZOS)\n"
        "    o=io.BytesIO();im.save(o,'JPEG',quality=85)\n"
        "print(base,hwm())"
    )
    with tempfile.NamedTemporaryFile(suffix=".jpg") as handle:
        handle.write(jpeg)
        handle.flush()
        out = subprocess.run([sys.executable, "-c", code, handle.name, str(edge)], capture_output=True, text=True, check=True).stdout.split()
    return {"before": int(out[0]), "after": int(out[1]), "growth": int(out[1]) - int(out[0])}


# ---------- capture through the real product code ----------

class Tracker:
    def __init__(self):
        self.t = {}

    def mark_tool(self, kind):
        pass

    def mark(self, metric):
        self.t[metric] = time.perf_counter()

    def camera_capture(self, *, subprocess_ms, total_ms):
        self.t["captured"] = time.perf_counter()
        self.sub, self.total = subprocess_ms, total_ms


async def one_inspect(controller) -> dict:
    tracker = Tracker()
    controller._latency_tracker = tracker
    sent = {}

    async def send(event):
        sent["t"] = time.perf_counter()

    async def result(_):
        pass

    params = SimpleNamespace(llm=SimpleNamespace(send_client_event=send), result_callback=result)
    t0 = time.perf_counter()
    await controller.inspect_camera(params)
    return {
        "subprocess_ms": tracker.sub,
        "capture_other_ms": tracker.total - tracker.sub,          # mkdtemp + glob + read + validate + sha256 + rmtree
        "thread_hop_ms": (tracker.t["captured"] - t0) * 1000 - tracker.total,
        "build_event_ms": (sent["t"] - tracker.t["captured"]) * 1000,  # base64 + ConversationItem
        "total_ms": (sent["t"] - t0) * 1000,
    }


def section_capture(n: int) -> dict:
    from hb_voice.vision_tools import VisionToolController

    scenes = sc.build_scenes()
    work = Path(tempfile.mkdtemp(prefix="hb-i03-", dir="/dev/shm"))
    payloads = {}
    for name in ("colour_cards", "payload_texture"):
        path = work / (name + ".jpg")
        path.write_bytes(scenes[name].jpeg())
        payloads[name] = path
    controller = VisionToolController(network_interface="offline", camera_probe=STUB, python_executable=SYSTEM_PYTHON, process_timeout_s=10)
    floor = []
    for _ in range(n):
        t = time.perf_counter()
        subprocess.run([str(SYSTEM_PYTHON), "-c", "pass"], check=True)
        floor.append((time.perf_counter() - t) * 1000)

    async def run():
        out = {}
        variants = [(p, d) for p in payloads for d in ("disk", "tmpfs")]
        for p, d in variants:
            out[f"{p}/{d}"] = {k: [] for k in ("subprocess_ms", "capture_other_ms", "thread_hop_ms", "build_event_ms", "total_ms")}
        for i in range(n + 3):                                   # 3 warm-up rounds dropped
            for p, d in (variants if i % 2 == 0 else variants[::-1]):  # alternate order so drift hits both
                os.environ["HB_STUB_JPEG"] = str(payloads[p])
                tempfile.tempdir = "/dev/shm" if d == "tmpfs" else "/tmp"
                r = await one_inspect(controller)
                if i >= 3:
                    for k, v in r.items():
                        out[f"{p}/{d}"][k].append(v)
        tempfile.tempdir = None
        return out

    raw = asyncio.run(run())
    res = {k: {s: summary(v) for s, v in stages.items()} for k, stages in raw.items()}
    res["bytes"] = {p: payloads[p].stat().st_size for p in payloads}
    res["python_start_floor_ms"] = summary(floor)
    res["tmp_fs"] = {"disk": "/tmp on ext4 NVMe", "tmpfs": "/dev/shm"}
    for path in payloads.values():
        path.unlink()
    work.rmdir()
    return res


# ---------- prefetch with a fake camera ----------

def section_prefetch(n: int, delay_ms: float = 200.0, model_ms=(0, 100, 200, 400)) -> dict:
    from hb_voice.vision_tools import CameraCapture, VisionToolController

    jpeg = b"\xff\xd8fake\xff\xd9"

    def make():
        controller = VisionToolController(network_interface="offline")
        state = {"calls": 0, "done_at": None}

        def fake():
            state["calls"] += 1
            time.sleep(delay_ms / 1000)
            state["done_at"] = time.perf_counter()
            return CameraCapture(jpeg=jpeg, elapsed_ms=delay_ms, sha256="x")

        controller._capture_frame = fake
        return controller, state

    async def trial(mode, think_ms):
        controller, state = make()
        t_hint = time.perf_counter()
        if mode == "prefetch":
            controller.prefetch()                    # transcript hint, same turn
        await asyncio.sleep(think_ms / 1000)         # model decides to call the tool
        sent = {}

        async def send(event):
            sent["t"] = time.perf_counter()

        async def result(_):
            pass

        t_tool = time.perf_counter()
        await controller.inspect_camera(SimpleNamespace(llm=SimpleNamespace(send_client_event=send), result_callback=result))
        return {"tool_to_image_ms": (sent["t"] - t_tool) * 1000, "frame_age_at_tool_ms": max(0.0, (t_tool - state["done_at"]) * 1000),
                "hint_to_image_ms": (sent["t"] - t_hint) * 1000, "captures": state["calls"]}

    async def run():
        out = {}
        for rep in range(n + 1):
            for mode in ("none", "prefetch"):
                results = await asyncio.gather(*(trial(mode, m) for m in model_ms))
                if rep == 0:
                    continue
                for m, r in zip(model_ms, results):
                    for k, v in r.items():
                        out.setdefault(f"{mode}/model_{m}ms", {}).setdefault(k, []).append(v)
        return out

    raw = asyncio.run(run())
    res = {k: {s: (summary(v) if s != "captures" else {"min": min(v), "max": max(v)}) for s, v in st.items()} for k, st in raw.items()}

    async def wasted():
        controller, state = make()
        controller.prefetch()
        await asyncio.sleep(delay_ms / 1000 + 0.1)
        controller.discard_prefetch()                # tool never came
        return {"captures": state["calls"], "uploads": 0}

    res["prefetch_without_tool_call"] = asyncio.run(wasted())
    res["fake_camera_delay_ms"] = delay_ms
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--section", choices=("capture", "prefetch", "resize"), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=100)
    a = ap.parse_args()
    from loguru import logger
    logger.remove()  # product logs one line per capture
    data = {"capture": section_capture, "prefetch": section_prefetch, "resize": section_resize}[a.section](a.n)
    a.out.mkdir(parents=True, exist_ok=True)
    target = a.out / f"{a.section}.json"
    target.write_text(json.dumps({"meta": meta(), "n": a.n, "result": data}, indent=1, sort_keys=True))
    print(target)


if __name__ == "__main__":
    main()
