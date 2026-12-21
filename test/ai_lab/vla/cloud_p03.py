"""P03: ask the runtime's real cloud grounding model about rendered synthetic scenes. Paid; run once per frozen set.

  python cloud_p03.py --freeze                          write p03_split.json, no network
  python cloud_p03.py --key-file FILE --out DIR --smoke one dev scene, to check the plumbing
  python cloud_p03.py --key-file FILE --out DIR         the frozen scenes, once

Only the rendered JPEG and the synthetic query are sent, through build_request, query_openai and extract_proposal with
the settings of assistant/config/approach.json. The answer key never leaves this process. Scoring is analyse_p03.py.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import re
import sys
import threading
import time

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline as bl
import scenes3d as sc

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((sc.ROOT / "assistant/config/approach.json").read_text())["grounding"]
MAX_CALLS = 200


class Budget:
    """Counts every request, including retries and earlier runs, in one file."""

    def __init__(self, path, limit=MAX_CALLS):
        self.path, self.limit, self.lock = Path(path), limit, threading.Lock()
        self.used = json.loads(self.path.read_text())["calls"] if self.path.exists() else 0

    def take(self):
        with self.lock:
            if self.used >= self.limit:
                raise RuntimeError("call budget used up")
            self.used += 1
            self.path.write_text(json.dumps({"calls": self.used}) + "\n")


def load_key(path):
    for line in Path(path).read_text().splitlines():
        found = re.match(r"\s*(?:export\s+)?OPENAI_API_KEY\s*=\s*(.*?)\s*$", line)
        if found:
            os.environ["OPENAI_API_KEY"] = found[1].strip("\"'")
            return
    raise SystemExit("OPENAI_API_KEY not found in the key file")


def jpeg(spec):
    buffer = io.BytesIO()
    Image.fromarray(sc.render(spec)[0]).save(buffer, "JPEG", quality=CONFIG["jpeg_quality"])
    return buffer.getvalue()


def ask(spec, budget):
    """One scene -> what the model picked (raw) and what the runtime would use after its label check (final)."""
    request = bl.grounding.build_request(jpeg(spec), spec["query"], sc.WH, CONFIG)
    out = {"id": spec["id"], "raw": None, "final": None, "errors": []}
    for _ in range(2):  # at most one retry, and only when the request itself failed
        budget.take()
        started = time.perf_counter()
        try:
            response = bl.grounding.query_openai(request, CONFIG["timeout_s"])
        except Exception as exc:  # the runtime strips key material from these messages; keep the type only anyway
            out["errors"].append(type(exc).__name__)
            continue
        out.update(latency_s=round(time.perf_counter() - started, 3), usage=response.get("usage"), model=response.get("model"))
        try:
            out["raw"] = bl.grounding.extract_proposal(response, "")  # an empty request contradicts nothing
            out["final"] = bl.grounding.extract_proposal(response, spec["query"])
        except ValueError as exc:
            out["errors"].append(f"rejected: {exc}")
        break
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--freeze", action="store_true")
    a.add_argument("--smoke", action="store_true")
    a.add_argument("--key-file", type=Path)
    a.add_argument("--out", type=Path)
    args = a.parse_args()
    specs = sc.cloud_specs()
    frozen = {"schema": "hb_vla.p03_split", "schema_version": 1, "seed": sc.CLOUD_SEED, "n": len(specs),
              "rule": "Frozen before the first cloud call. One run, no tuning afterwards.", "spec_sha256": sc.digest(specs)}
    split = HERE / "p03_split.json"
    if args.freeze:
        if split.exists():
            a.error("already frozen")
        split.write_text(json.dumps(frozen, indent=1) + "\n")
        return
    if json.loads(split.read_text()) != frozen:
        a.error("scenes differ from the frozen set")
    if not args.key_file or not args.out or HERE.parents[2] in args.out.resolve().parents:
        a.error("--key-file and an --out outside the repo are required")
    target = args.out / ("smoke.json" if args.smoke else "cloud_raw.json")
    if target.exists():
        a.error("already run")
    args.out.mkdir(parents=True, exist_ok=True)
    load_key(args.key_file)
    budget = Budget(args.out / "calls.json")
    jobs = sc.specs("dev")[:1] if args.smoke else specs
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda s: ask(s, budget), jobs))
    target.write_text(json.dumps({"config": CONFIG, "split": frozen, "parallel": 8, "calls_used": budget.used,
                                  "answers": answers}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(answers), "answers,", sum(x["final"] is None for x in answers), "without a proposal,", budget.used, "calls")


if __name__ == "__main__":
    main()
