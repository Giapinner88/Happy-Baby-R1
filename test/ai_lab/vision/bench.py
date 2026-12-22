"""I03 measurements on the train host, synthetic only. Not robot numbers.

  python bench.py --section resize --out DIR [--n N]

resize: long edge 384/640/960/original at one JPEG quality (d)
The camera path itself is measured by speed/bench.py camera and s2b.
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import io  # noqa: E402

from PIL import Image  # noqa: E402

import scenes as sc  # noqa: E402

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--section", choices=("resize",), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=100)
    a = ap.parse_args()
    data = section_resize(a.n)
    a.out.mkdir(parents=True, exist_ok=True)
    target = a.out / f"{a.section}.json"
    target.write_text(json.dumps({"meta": meta(), "n": a.n, "result": data}, indent=1, sort_keys=True))
    print(target)


if __name__ == "__main__":
    main()
