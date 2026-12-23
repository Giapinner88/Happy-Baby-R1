#!/usr/bin/env python3
"""Speed of the on-board models, through the classes the robot uses. No DDS, no motor command, no service change.

Each part needs the interpreter that runs the model on the robot (docs/side-by-side.md):
  object_search venv   bench_models.py yolo-cpu  --image FRAME.jpg [--save REF.npz]
  object_search venv   bench_models.py yolo-gpu  --image FRAME.jpg [--save REF.npz]   (needs yolo.engine, see yolo_engine.py)
  voice venv           bench_models.py turn
  /usr/bin/python3     bench_models.py depth-gpu
  object_search venv   bench_models.py depth-cpu
  any                  bench_models.py qwen --image FRAME.jpg --url http://127.0.0.1:PORT/v1/chat/completions
Prints one JSON line per measurement: median, 95th percentile and the first (cold) call, in milliseconds.
"""
import argparse
import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
P6 = ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local"
MODELS = Path(os.environ.get("HB_MODELS", str(ROOT / "assistant/models")))


def measure(name, call, count, **extra):
    times = []
    for _ in range(count + 1):
        start = time.perf_counter()
        call()
        times.append((time.perf_counter() - start) * 1000)
    first, times = times[0], sorted(times[1:])
    print(json.dumps(dict(name=name, n=count, median_ms=round(statistics.median(times), 1),
                          p95_ms=round(times[min(count - 1, int(count * .95))], 1), first_ms=round(first, 1), **extra)),
          flush=True)


def frame(path):
    import cv2
    image = cv2.imread(path)
    if image is None:
        sys.exit("cannot read " + path)
    return cv2.resize(image, (1280, 720))


def tensor(image):
    """One 640 px network input, as Yolo26Detector._boxes prepares it."""
    import cv2
    import numpy as np
    import front_gate as fg
    height, width = image.shape[:2]
    nw, nh, left, top = fg._fit_letterbox(width, height)
    canvas = np.full((fg.SIZE, fg.SIZE, 3), 114, dtype=np.uint8)
    canvas[top:top + nh, left:left + nw] = cv2.cvtColor(cv2.resize(image, (nw, nh)), cv2.COLOR_BGR2RGB)
    return np.ascontiguousarray((canvas.transpose(2, 0, 1)[None].astype(np.float32)) / 255.0)


def compare(outputs, path):
    """The first engine writes its scores and boxes, the next one is compared with them where a score matters."""
    import numpy as np
    scores, boxes = outputs
    scores = 1 / (1 + np.exp(-np.clip(scores[0].astype(np.float64), -50, 50)))
    if not Path(path).exists():
        np.savez(path, scores=scores, boxes=boxes)
        return
    ref = np.load(path)
    rows = ref["scores"].max(axis=1) > .25
    print(json.dumps({"name": "same answer as the reference", "objects": int(rows.sum()),
                      "max_score_difference": round(float(np.abs(scores - ref["scores"]).max()), 4),
                      "max_box_difference": round(float(np.abs(boxes[0][rows] - ref["boxes"][0][rows]).max(initial=0)), 5)}))


def yolo_cpu(args):
    sys.path.insert(0, str(P4))
    import front_gate as fg
    image, model = frame(args.image), MODELS / "yolo26n/yolo.onnx"
    for threads in args.threads:
        detector = fg.Yolo26Detector(model, threads)
        session = detector._get_session()
        x = tensor(image)
        measure("yolo cpu, one pass", lambda: session.run(None, {"pixel_values": x}), args.count, threads=threads)
        measure("yolo cpu, whole frame search", lambda: detector.detect(image, "person", image_id="i", turn_id="t"),
                args.count, threads=threads, passes=1 + fg.TILES)
    if args.save:
        compare(session.run(None, {"pixel_values": x}), args.save)


def yolo_gpu(args):
    sys.path.insert(0, str(P4))
    import front_gate as fg
    image, model = frame(args.image), MODELS / "yolo26n/yolo.onnx"
    start = time.perf_counter()
    detector = fg.Yolo26Detector(model)
    detector.warm_gpu().join()
    session, x = detector._get_session(), tensor(image)
    if type(session).__name__ != "EngineSession":
        sys.exit("no GPU engine next to " + str(model))
    print(json.dumps({"name": "yolo gpu, load and first run", "ms": round((time.perf_counter() - start) * 1000, 1)}))
    measure("yolo gpu, one pass", lambda: session.run(None, {"pixel_values": x}), args.count)
    measure("yolo gpu, whole frame search", lambda: detector.detect(image, "person", image_id="i", turn_id="t"),
            args.count, passes=1 + fg.TILES)
    if args.save:
        compare(session.run(None, {"pixel_values": x}), args.save)


def turn(args):
    sys.path.insert(0, str(ROOT / "voice"))
    import numpy as np
    import onnxruntime as ort
    from hb_voice.turn_judge import TurnJudge
    path = str(MODELS / "duplexturn-nano/duplexturn_nano_eou_int8.onnx")
    judge = TurnJudge(path)
    pcm = (np.random.default_rng(0).normal(0, 2000, 6 * 16000)).astype(np.int16).tobytes()
    for threads in args.threads:
        options = ort.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        judge._model._session = ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])
        assert judge.complete(pcm) is not None
        measure("end of turn cpu, 6 s of audio", lambda: judge.complete(pcm), args.count, threads=threads)


def depth_gpu(args):
    sys.path.insert(0, str(P6))
    import cv2
    import numpy as np
    from dac_runtime import Geometry, TensorRT
    folder = MODELS / "dac01"
    geometry, model = Geometry(folder / "geometry.npz"), TensorRT(folder / "dac.engine")
    image = cv2.imread(str(folder / "reference.jpg"))
    x, _ = geometry.prepare(image)
    y = model.infer(x)
    measure("depth gpu, model only", lambda: model.infer(x), args.count)
    measure("depth, prepare picture (cpu)", lambda: geometry.prepare(image), args.count)
    measure("depth, result to metres (cpu)", lambda: geometry.restore(y), args.count)
    measure("depth gpu, whole step", lambda: geometry.restore(model.infer(geometry.prepare(image)[0])), args.count)
    expected = np.load(str(folder / "reference_output.npy"))
    error = np.abs(model.infer(np.load(str(folder / "reference_input.npy"))) - expected) / np.maximum(np.abs(expected), 1e-3)
    print(json.dumps({"name": "depth difference from the reference", "p99_relative": round(float(np.percentile(error, 99)), 4)}))
    model.close()


def depth_cpu(args):
    import numpy as np
    import onnxruntime as ort
    folder = MODELS / "dac01"
    x = np.load(str(folder / "reference_input.npy"))
    for threads in args.threads:
        options = ort.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        session = ort.InferenceSession(str(folder / "dac.onnx"), options, providers=["CPUExecutionProvider"])
        name = session.get_inputs()[0].name
        measure("depth cpu, model only", lambda: session.run(None, {name: x}), args.count, threads=threads)


def qwen(args):
    sys.path.insert(0, str(P4))
    import front_gate as fg
    image = frame(args.image)
    boxes = [(60, 120, 420, 690), (430, 150, 760, 690), (800, 100, 1200, 700)]
    candidates = [fg._candidate(box, "person", .9, (1280, 720), "i", "t", n + 1) for n, box in enumerate(boxes)]
    verifier, grounder = fg.QwenHttpVerifier(args.url, 120.0), fg.QwenHttpGrounder(args.url)
    for number in (1, 3):
        crop = fg.build_crop_canvas(image, candidates[:number])
        measure("qwen, confirm %d candidate(s)" % number, lambda: verifier(
            query="a person", crop_jpeg=crop, candidates=candidates[:number], context_jpeg=None, image_id="i", turn_id="t", timeout_s=120.0),
            args.count)
    measure("qwen, find in the whole frame", lambda: grounder(image, "a person", image_id="i", turn_id="t", timeout_s=120.0),
            args.count)

    def talk():
        body = {"messages": [{"role": "user", "content": "Trẻ em mấy tuổi thì đi học lớp một? Trả lời một câu ngắn."}],
                "temperature": 0, "seed": 42, "max_tokens": 48, "cache_prompt": False}
        request = urllib.request.Request(args.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as reply:
            talk.timings = json.load(reply).get("timings", {})
    measure("qwen, one short spoken answer", talk, args.count)
    print(json.dumps({"name": "qwen text speed", "tokens_per_s": round(talk.timings.get("predicted_per_second", 0), 1)}))


def main():
    parts = {"yolo-cpu": yolo_cpu, "yolo-gpu": yolo_gpu, "turn": turn, "depth-gpu": depth_gpu, "depth-cpu": depth_cpu,
             "qwen": qwen}
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=sorted(parts))
    parser.add_argument("--image")
    parser.add_argument("--save")
    parser.add_argument("--url", default="http://127.0.0.1:23482/v1/chat/completions")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 2, 4])
    args = parser.parse_args()
    parts[args.part](args)


if __name__ == "__main__":
    main()
