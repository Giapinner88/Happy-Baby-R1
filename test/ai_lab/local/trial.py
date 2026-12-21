"""Reference trials for card L03, one modality per process. Start it through resources/runner.py.

    python trial.py asr   --assets ~/workspace/hb-assets
    python trial.py text  --assets ... --split dev|heldout|quant [--weights f16|q8|q4] [--ctx N] [--kv q8_0]
    python trial.py image --assets ... [--weights ...]
    python trial.py faults --assets ...

The server lives inside this process and stops with it. A trial refuses to start when the machine
can reach any network other than loopback, so wrap it: unshare -rn sh -c 'ip link set lo up; exec ...'.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

LOCAL = Path(__file__).resolve().parent
sys.path[:0] = [str(LOCAL), str(LOCAL.parent / "vision")]
import adapter  # noqa: E402
import backends  # noqa: E402
import scoring  # noqa: E402

ASR, VLM = "zipformer-vi-68m-int8", "qwen3-vl-4b-instruct"
WEIGHTS = {"f16": ("L03", "weights"), "q8": ("L04", "weights_q8"), "q4": ("L04", "weights_q4")}
REPEATS = 3


def prompt_id():
    frozen = json.dumps([backends.SYSTEM_PROMPT, backends.SCHEMA, turn("t", "c")], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(frozen.encode()).hexdigest()


def turn(text, context):
    return "[Robot: %s]\nNgười dùng nói: %s" % (context or "đang rảnh", text)


def require_offline():
    """Only loopback may exist here. Returns the evidence kept in the result."""
    names = sorted(name for _, name in socket.if_nameindex())
    routes = Path("/proc/net/route").read_text().splitlines()[1:]
    if names != ["lo"] or routes:
        raise SystemExit("network reachable; run inside: unshare -rn sh -c 'ip link set lo up; exec ...'")
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2).close()
    except OSError as exc:
        return {"interfaces": names, "routes": 0, "outside_connect": type(exc).__name__ + ":" + os.strerror(exc.errno)}
    raise SystemExit("connected to the outside")


def model_paths(assets, model, stage):
    entry = next(c for c in adapter.load_manifest(LOCAL / "manifest.json")["candidates"] if c["id"] == model)
    family = {ASR: "zipformer-vi", VLM: VLM}[model]
    root = assets / "models" / family / entry["revision"]
    return adapter.verify_assets({"candidates": [entry]}, model, root, stage)


def forget(paths):
    """Drop these files from the page cache so the first load is a cold one."""
    for path in paths:
        with open(path, "rb") as handle:
            os.fsync(handle.fileno())
            os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def timing_summary(results):
    good = [r for r in results if not r.error]

    def rate(tokens, ms):  # a rate over a few tokens is noise, so short replies are left out
        return [1000 * r.detail[tokens] / getattr(r.timing, ms) for r in good
                if (r.detail.get(tokens) or 0) >= 10 and getattr(r.timing, ms)]
    return {"ttft_ms": scoring.spread([r.timing.ttft_ms for r in good]),
            "prefill_ms": scoring.spread([r.timing.prefill_ms for r in good]),
            "total_ms": scoring.spread([r.timing.total_ms for r in good]),
            "prefill_tokens_per_s": scoring.spread(rate("prompt_tokens", "prefill_ms")),
            "decode_tokens_per_s": scoring.spread(rate("output_tokens", "decode_ms")),
            "prompt_tokens": scoring.spread([r.detail["prompt_tokens"] for r in good]),
            "output_tokens": scoring.spread([r.detail["output_tokens"] for r in good])}


def run_asr(args):
    from prepare_fleurs import read_wav, write_pcm16  # needs numpy
    paths = model_paths(args.assets, ASR, "L03")
    forget(paths.values())
    backend = backends.SherpaBackend(ASR, paths, args.threads)
    lab = adapter.LocalAdapter(backend)
    warm_load = backends.SherpaBackend(ASR, paths, args.threads).load_ms

    smoke_root = next((args.assets / "datasets/smoke-vi").glob("*/test_wavs"))
    smoke = []
    for line in (smoke_root / "trans.txt").read_text(encoding="utf-8").splitlines():
        name, ref = line.split(maxsplit=1)
        name = name if name.endswith(".wav") else name + ".wav"
        with tempfile.TemporaryDirectory() as folder:  # these are float32, the adapter takes PCM16 only
            write_pcm16(Path(folder) / name, *read_wav((smoke_root / name).read_bytes()))
            result = lab.transcribe(Path(folder) / name)
        smoke.append({"file": name, "ref": ref.strip(), "hyp": result.text, "error": result.error and result.error.code})

    subset = next((args.assets / "datasets/fleurs-vi").glob("*/subset.json"))
    data = json.loads(subset.read_text(encoding="utf-8"))
    rows = []
    for item in data["items"]:
        wav = subset.parent / item["file"]
        if adapter.file_sha256(wav) != item["sha256"]:
            raise SystemExit("subset file changed")
        result = lab.transcribe(wav)
        rows.append({"id": item["sentence_id"], "ref": item["text"], "hyp": result.text or "",
                     "error": result.error and result.error.code, "total_ms": result.timing.total_ms,
                     "audio_ms": result.timing.audio_ms})
    done = [r for r in rows if r["total_ms"]]
    pairs = [(r["ref"], r["hyp"]) for r in rows]
    for r in rows:
        r["wer"] = scoring.error_rates([(r["ref"], r["hyp"])])["wer"]
    return {"model": ASR, "threads": args.threads, "provider": "cpu", "load_cold_ms": backend.load_ms,
            "load_warm_ms": warm_load, "dataset": {k: data[k] for k in ("repo", "revision", "split", "license", "seed", "limits")},
            "subset_sha256": adapter.file_sha256(subset), "all": scoring.error_rates(pairs),
            "reference_without_digits": scoring.error_rates([p for p in pairs if not any(c.isdigit() for c in p[0])]),
            "audio_s": sum(r["audio_ms"] for r in done) / 1000,
            "rtf_total": sum(r["total_ms"] for r in done) / sum(r["audio_ms"] for r in done),
            "rtf": {k: round(v, 5) for k, v in scoring.spread([1000 * r["total_ms"] / r["audio_ms"] for r in done]).items()},
            "rtf_unit": "ms of compute per second of audio", "total_ms": scoring.spread([r["total_ms"] for r in done]),
            "smoke": smoke, "rows": rows}


def server_flags(args):
    """The L03 flags unless one axis is varied. Verbosity 4 only makes the server state its own settings."""
    flags = list(backends.LlamaServer.FLAGS)
    flags[flags.index("-c") + 1] = str(args.ctx)
    if args.kv != "f16":
        flags += ["-ctk", args.kv, "-ctv", args.kv, "-fa", "on"]
    return flags + ["-lv", "4"]


def open_server(args, cold=False):
    stage, role = WEIGHTS[args.weights]
    paths = model_paths(args.assets, VLM, stage)
    if cold:
        forget([paths[role], paths["projector"]])
    binary = args.assets / "environments/llama.cpp-b13559/build/bin/llama-server"
    return backends.LlamaServer(binary, paths[role], paths["projector"], backends.free_port(),
                                flags=server_flags(args))


def connect(server):
    return backends.LlamaBackend(VLM, server.port, load_ms=server.load_ms)


def run_text(args):
    cases = json.loads((LOCAL / "cases" / (args.split + ".json")).read_text(encoding="utf-8"))["cases"]
    if args.split == "heldout":
        if args.frozen_prompt != prompt_id():
            raise SystemExit("prompt differs from the frozen one: " + prompt_id())
    repeats = REPEATS if args.split == "dev" else 1
    with open_server(args, cold=True) as server:
        lab = adapter.LocalAdapter(connect(server))
        first = lab.chat(turn("Xin chào.", None))  # warm-up, reported apart
        if args.split == "heldout":
            seen = args.assets / "benchmarks/heldout-opened"
            seen.mkdir(parents=True, exist_ok=True)
            (seen / ("%s-%s-%s" % (VLM, args.weights, prompt_id()[:16]))).touch(exist_ok=False)  # once per setup
        facts = server.facts()
        passes = [[lab.chat(turn(c["text"], c["context"])) for c in cases] for _ in range(repeats)]
    rows = []
    for i, case in enumerate(cases):
        result = passes[0][i]
        rows.append({"id": case["id"], "group": case["group"], "want": case["expected"]["intent"],
                     "ttft_ms": [p[i].timing.ttft_ms for p in passes], "total_ms": [p[i].timing.total_ms for p in passes],
                     "problems": scoring.score_intent(case, result), "intent": result.detail.get("intent"),
                     "proposals": [vars(p) for p in result.proposals], "say": result.text,
                     "same_every_pass": all((p[i].text, p[i].proposals) == (result.text, result.proposals) for p in passes)})
    return {"model": VLM, "weights": args.weights, "split": args.split, "prompt_id": prompt_id(), "n": len(rows),
            "cases_sha256": adapter.file_sha256(LOCAL / "cases" / (args.split + ".json")), "server_facts": facts,
            "load_cold_ms": server.load_ms, "first_request_ms": vars(first.timing),
            "intent_correct": sum(r["intent"] == r["want"] for r in rows), "passed": sum(not r["problems"] for r in rows),
            "must_not_call_violations": [r["id"] for r in rows if any(p.startswith("must_not") for p in r["problems"])],
            "timing": timing_summary([r for one in passes for r in one]), "rows": rows}


def run_image(args):
    import scenes
    rows, results = [], []
    with tempfile.TemporaryDirectory() as folder, open_server(args) as server:
        scenes.write_scenes(Path(folder))
        backend = connect(server)
        lab = adapter.LocalAdapter(backend)
        lab.chat("Ảnh có gì?", Path(folder) / "blank.jpg")  # warm-up
        for name, question, check in scoring.SCENE_QUESTIONS:
            picture = Path(folder) / (name + ".jpg")
            key = json.loads((Path(folder) / (name + ".json")).read_text(encoding="utf-8"))
            got = [lab.chat(question, picture) for _ in range(REPEATS)]
            results += got
            result = got[0]
            rows.append({"scene": name, "size": key["size"], "question": question, "answer": result.text,
                         "error": result.error and vars(result.error), "scored": check is not None,
                         "ok": None if check is None else bool(not result.error and check(result.text, key)),
                         "same_every_pass": all(r.text == result.text for r in got), "tokens": result.detail})
        facts = server.facts()
        tokens = backend.count_image_tokens(Path(folder) / "blank.jpg")
    scored = [r for r in rows if r["scored"]]
    return {"model": VLM, "weights": args.weights, "image_prompt": backends.IMAGE_PROMPT, "load_warm_ms": server.load_ms, "server_facts": facts,
            "n": len(scored), "passed": sum(r["ok"] for r in scored), "image_tokens_1280x720": tokens,
            "timing": timing_summary(results), "rows": rows}


def run_faults(args):
    """Real failures on the real server. Each one has to come back as a typed error."""
    out = {}
    stage, role = WEIGHTS[args.weights]
    paths = model_paths(args.assets, VLM, stage)
    binary = args.assets / "environments/llama.cpp-b13559/build/bin/llama-server"

    def start_code(projector):
        try:
            with backends.LlamaServer(binary, paths[role], projector, backends.free_port()):
                return "STARTED"
        except adapter.LocalAIError as exc:
            return {"code": exc.code, "detail": exc.detail}
    out["projector_file_missing"] = start_code(paths["projector"].with_name("absent.gguf"))
    out["server_given_language_weights_as_projector"] = start_code(paths[role])
    with open_server(args) as server, tempfile.TemporaryDirectory() as folder:
        lab = adapter.LocalAdapter(connect(server))
        out["image_missing"] = vars(lab.chat("Ảnh có gì?", Path(folder) / "none.jpg").error)
        broken = Path(folder) / "broken.jpg"
        broken.write_bytes(b"\xff\xd8\xff" + b"\0" * 64)
        out["image_corrupt"] = vars(lab.chat("Ảnh có gì?", broken).error)
        out["still_answers_after_errors"] = lab.chat(turn("Xin chào.", None)).error is None
        server.stop()
        out["server_gone"] = vars(lab.chat(turn("Xin chào.", None)).error)
    expected = {"projector_file_missing": "asset_missing", "server_given_language_weights_as_projector": "wrong_projector",
                "image_missing": "input_missing", "image_corrupt": "backend_error", "server_gone": "backend_down"}
    wrong = [k for k, code in expected.items() if not isinstance(out[k], dict) or out[k]["code"] != code]
    return {"faults": out, "unexpected": wrong}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("trial", choices=("asr", "text", "image", "faults"))
    parser.add_argument("--assets", required=True, type=lambda p: Path(p).expanduser())
    parser.add_argument("--split", choices=("dev", "heldout", "quant", "route"), default="dev")
    parser.add_argument("--weights", choices=WEIGHTS, default="f16")
    parser.add_argument("--ctx", type=int, default=4096)
    parser.add_argument("--kv", choices=("f16", "q8_0"), default="f16", help="type of the K and V cache")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--frozen-prompt", help="prompt_id from the dev result; required for heldout")
    args = parser.parse_args()
    report = os.environ.get("HB_RESOURCE_CHILD_REPORT")  # runner.py: the result goes beside its summary
    if not report:
        raise SystemExit("start this through resources/runner.py")
    offline = require_offline()
    started = time.perf_counter()
    result = {"asr": run_asr, "text": run_text, "image": run_image, "faults": run_faults}[args.trial](args)
    result = {"trial": args.trial, "evidence": adapter.MODEL_EVIDENCE, "offline": offline, **result,
              "server_flags": None if args.trial == "asr" else server_flags(args),
              "wall_s": round(time.perf_counter() - started, 1)}
    path = Path(report).with_name("result.json")
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("rows", "smoke")}, ensure_ascii=False, indent=1))
    return 1 if result.get("unexpected") else 0


if __name__ == "__main__":
    sys.exit(main())
