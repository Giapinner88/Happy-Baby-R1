"""I04: the frozen hard scenes through the local VLM at four image sizes, paired per question.

Start it through resources/runner.py (see the go.sh next to the results). It refuses to run when the
scene set differs from the frozen hash, or when any network besides loopback exists.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "local")]
import adapter  # noqa: E402
import bench  # noqa: E402
import hard_scenes as hs  # noqa: E402
import scoring  # noqa: E402
import trial  # noqa: E402
from PIL import Image  # noqa: E402

SIZES = (("384", 384), ("640", 640), ("960", 960), ("original", None))
LABELS = [label for label, _ in SIZES]
MAX_TOKENS = 200


def summarise(items, cells):
    """items: [(id, kind, seed)], cells[(id, label)] = {'ok', 'invented', 'ttft_ms', 'prompt_tokens', ...}. Pure."""
    kinds = sorted({k for _, k, _ in items})
    by_type = {k: {l: [sum(cells[(i, l)]["ok"] for i, kk, _ in items if kk == k), sum(1 for _, kk, _ in items if kk == k)] for l in LABELS}
               for k in kinds}
    overall = {l: [sum(cells[(i, l)]["ok"] for i, _, _ in items), len(items)] for l in LABELS}
    paired = {l: {"lost": sum(cells[(i, "original")]["ok"] and not cells[(i, l)]["ok"] for i, _, _ in items),
                  "gained": sum(not cells[(i, "original")]["ok"] and cells[(i, l)]["ok"] for i, _, _ in items)}
              for l in LABELS if l != "original"}
    probe = [i for i, _, _ in items if cells[(i, "original")]["invented"] is not None]
    invented = {l: [sum(bool(cells[(i, l)]["invented"]) for i in probe), len(probe)] for l in LABELS}
    errors = {l: sum(bool(cells[(i, l)].get("error")) for i, _, _ in items) for l in LABELS}
    ttft = {l: scoring.spread([t for i, _, _ in items for t in cells[(i, l)]["ttft_ms"]]) for l in LABELS}
    prompt = {l: scoring.spread([cells[(i, l)]["prompt_tokens"] for i, _, _ in items]) for l in LABELS}
    return {"ok_by_type": by_type, "ok_overall": overall, "paired_vs_original": paired, "invented": invented,
            "errors": errors, "ttft_ms": ttft, "prompt_tokens": prompt}


def run(args, items):
    cells, files, meta = {}, {}, {}
    with tempfile.TemporaryDirectory() as folder, trial.open_server(args) as server:
        backend = trial.connect(server)
        for item in items:
            original = item.jpeg()
            for label, edge in SIZES:
                data = bench.resize_long_edge(original, edge)
                files[(item.id, label)] = path = Path(folder) / ("%s-%s.jpg" % (item.id, label))
                path.write_bytes(data)
                meta[(item.id, label)] = {"dims": list(Image.open(io.BytesIO(data)).size), "bytes": len(data)}
        backend.chat("Ảnh có gì?", files[(items[0].id, "original")], MAX_TOKENS)  # warm-up, not scored
        image_tokens = {label: backend.count_image_tokens(files[(items[0].id, label)]) for label in LABELS}
        raw = {key: [] for key in files}
        for _ in range(args.passes):
            for n, item in enumerate(items):
                order = SIZES[n % 4:] + SIZES[:n % 4]  # rotate so no size always goes first
                for label, _edge in order:
                    try:
                        r = backend.chat(item.question, files[(item.id, label)], MAX_TOKENS)
                        raw[(item.id, label)].append({"answer": r.text, "ttft_ms": r.timing.ttft_ms, "prefill_ms": r.timing.prefill_ms,
                                                      "prompt_tokens": r.detail["prompt_tokens"]})
                    except adapter.LocalAIError as error:
                        raw[(item.id, label)].append({"answer": "", "error": error.code, "ttft_ms": None, "prompt_tokens": None})
    for item in items:
        for label in LABELS:
            passes = raw[(item.id, label)]
            first = passes[0]
            verdict = hs.check(item.key, first["answer"]) if not first.get("error") else {"ok": False, "invented": None}
            cells[(item.id, label)] = {**verdict, "answer": first["answer"], "error": first.get("error"), **meta[(item.id, label)],
                                       "same_every_pass": all(p["answer"] == first["answer"] for p in passes),
                                       "ttft_ms": [p["ttft_ms"] for p in passes], "prompt_tokens": first["prompt_tokens"]}
    return cells, image_tokens, server.load_ms


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", required=True, type=lambda p: Path(p).expanduser())
    parser.add_argument("--frozen", required=True, type=Path)
    parser.add_argument("--weights", default="f16", choices=trial.WEIGHTS)
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--ctx", type=int, default=4096)
    parser.add_argument("--kv", choices=("f16", "q8_0"), default="f16")
    args = parser.parse_args()
    report = os.environ.get("HB_RESOURCE_CHILD_REPORT")
    if not report:
        raise SystemExit("start this through resources/runner.py")
    offline = trial.require_offline()
    items = hs.build_items()
    frozen = json.loads(args.frozen.read_text())
    if hs.set_digest(items) != frozen["set_sha256"]:
        raise SystemExit("scene set differs from the frozen one")
    started = time.perf_counter()
    cells, image_tokens, load_ms = run(args, items)
    rows = [{"id": i.id, "type": i.kind, "seed": i.seed, "question": i.question, "key": i.key,
             "sizes": {l: cells[(i.id, l)] for l in LABELS}} for i in items]
    result = {"trial": "hard_scenes", "model": trial.VLM, "weights": args.weights, "set_sha256": frozen["set_sha256"],
              "n": len(items), "passes": args.passes, "jpeg_quality": hs.sc.QUALITY, "max_tokens": MAX_TOKENS, "offline": offline,
              "image_prompt": trial.backends.IMAGE_PROMPT, "server_flags": trial.server_flags(args), "load_warm_ms": load_ms,
              "image_tokens_by_size": image_tokens,
              "summary": summarise([(i.id, i.kind, i.seed) for i in items], cells), "rows": rows,
              "wall_s": round(time.perf_counter() - started, 1)}
    Path(report).with_name("result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
