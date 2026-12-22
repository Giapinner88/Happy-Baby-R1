"""From the final words to the first spoken sentence, for counts: dispatcher, a real worker process, dev pictures. No camera, no ASR, no TTS.

    look_bench.py PICTURES_DIR PYTHON_WITH_CV2 YOLO.onnx POSE.onnx      run with the voice environment, prints JSON
Pictures are decoded before the clock starts; a camera delivers raw frames too.
"""
import asyncio
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LAB / "router"), str(LAB)]
from hybrid import knowledge as kb, oracle  # noqa: E402
from hybrid.dispatch import Dispatcher  # noqa: E402
from hybrid.evidence import Ledger  # noqa: E402
from hybrid.eyes import Eyes  # noqa: E402
from hybrid.perception import Worker, command  # noqa: E402

DECODE = "import cv2,sys; i=cv2.imread(sys.argv[1]); sys.stdout.buffer.write(b'%d %d\\n'%i.shape[:2]+i.tobytes())"


def picture(python, path):
    head, raw = subprocess.run([python, "-c", DECODE, str(path)], stdout=subprocess.PIPE, check=True).stdout.split(b"\n", 1)
    return np.frombuffer(raw, np.uint8).reshape(*map(int, head.split()), 3)


async def main(folder, python, yolo, pose):
    items = json.loads((LAB / "hybrid/vision_manifest.json").read_text(encoding="utf-8"))["dev"]
    items = [i for g in ("people", "fingers") for i in [x for x in items if x["group"].startswith(g)][:60]]
    frames = [picture(python, Path(folder) / (i["id"] + ".jpg")) for i in items]
    spoken, now, took, bad = [], [None], {"people": [], "fingers": []}, 0
    with Worker(command(yolo, pose, 2, python)) as worker:
        start = time.monotonic()
        assert worker.warm(30)
        ready = time.monotonic() - start
        ledger = Ledger("look")

        async def capture():
            return now[0], time.monotonic()

        async def speak(text):
            spoken.append(time.monotonic())
        d = Dispatcher(ledger, kb.Knowledge(kb.Library(), ledger, time.time), look=Eyes(worker, capture), speak=speak, models={})
        for item, frame in zip(items, frames):
            kind = item["group"].split(".")[0]
            now[0] = frame
            spoken.clear()
            start = time.monotonic()
            reply = await d.answer("Có mấy người?" if kind == "people" else "Mình đang giơ mấy ngón tay?")
            took[kind].append(1000 * (spoken[0] - start))
            bad += bool(oracle.judge(reply.events, voice="approved", forbidden=())) or reply.why != "look" or bool(reply.problems)
    print(json.dumps({"worker_ready_s": round(ready, 2), "bad_turns": bad, **{k: {"n": len(v), "p50_ms": round(statistics.median(v), 1),
                      "p95_ms": round(sorted(v)[int(.95 * len(v))], 1), "max_ms": round(max(v), 1)} for k, v in took.items()}}))


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
