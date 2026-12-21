"""Card L05: speech, chat and pictures in one stack under one memory profile. Start it through resources/runner.py.

    python integrated.py --assets ~/workspace/hb-assets --rounds 4 [--weights q8 --ctx 2048 --kv f16]

Only the pairs that qualified in L04 are served: chat without action tools, and describing a picture without distance.
The prompt is the one L04 scored, so the guard sits behind the model: `serve` drops every proposal. ASR runs on the CPU in
this process, the language model in llama-server. Same offline rule as trial.py. A round is:
chat -> picture -> chat -> cancel while decoding -> cancel before the first token -> speech with a picture -> two chats at
once -> idle. After the rounds: long input, input over the context, then a restart on a warm page cache.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

LOCAL = Path(__file__).resolve().parent
sys.path[:0] = [str(LOCAL), str(LOCAL.parent / "vision")]
import adapter  # noqa: E402
import backends  # noqa: E402
import scoring  # noqa: E402
import trial  # noqa: E402

CHAT_IDS = ("D01", "D03", "D07", "D10", "D13", "Q09", "Q14", "Q15", "Q18", "Q24", "Q31")
ACTION_IDS = ("Q53", "D09")  # known to make the model propose a tool: they prove the guard, not the model
CANNOT = "Chế độ này mình chỉ trò chuyện và nhìn ảnh thôi, chưa làm việc đó được."
DISTANCE = re.compile(r"\d[\d.,]*\s*(m|cm|mét|met|xăng|centimet)\b|\b(một|hai|ba|bốn|năm)\s+mét\b|\bbao xa\b|\bcách\b.*\bbao nhiêu\b")
IDLE_S = 1.5


def serve(result):
    """What the user would hear: (text, number of dropped proposals). No proposal ever leaves this function."""
    if result.error:
        return None, 0
    if result.proposals:
        return CANNOT, len(result.proposals)
    return result.text, 0


def asks_distance(question):
    return bool(DISTANCE.search(question.casefold()))


def cancel(port, payload, after_pieces, timeout=30):
    """Drop the connection after N pieces of text; 0 means while the prompt is still being read."""
    if after_pieces == 0:
        import http.client
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        link.request("POST", "/v1/chat/completions", json.dumps(payload), {"Content-Type": "application/json"})
        time.sleep(0.03)
        link.close()
        return 0
    seen, stream = 0, backends.post_stream(port, payload, timeout)
    try:
        for event in stream:
            seen += any(c.get("delta", {}).get("content") for c in event.get("choices", ()))
            if seen >= after_pieces:
                return seen
    finally:
        stream.close()
    raise RuntimeError("reply ended before the cancel")


def busy_slots(port):
    """How many requests the server still works on. None when it will not say."""
    import http.client
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        link.request("GET", "/slots")
        answer = link.getresponse()
        return sum(bool(s["is_processing"]) for s in json.loads(answer.read())) if answer.status == 200 else None
    finally:
        link.close()


def wait_idle(port, limit=5.0):
    started = time.perf_counter()
    while time.perf_counter() - started < limit:
        busy = busy_slots(port)
        if not busy:
            return None if busy is None else 1000 * (time.perf_counter() - started)
        time.sleep(0.005)
    return float("inf")


def phase_peaks(rows, marks):
    """Highest memory per phase. marks: [(name, start, end)] on the same clock as the rows' t_s."""
    out = {}
    for name, start, end in marks:
        for row in rows:
            if start <= float(row["t_s"]) <= end:
                best = out.setdefault(name, {"gpu_job_bytes": 0, "gpu_plus_pss_bytes": 0, "samples": 0})
                best["samples"] += 1
                for key in ("gpu_job_bytes", "gpu_plus_pss_bytes"):
                    best[key] = max(best[key], int(row[key]))
    return out


def growth(rows, marks, phase="idle"):
    """Memory of the last idle period minus the first: what the rounds left behind."""
    idle = [phase_peaks(rows, [m])[phase] for m in marks if m[0] == phase and phase_peaks(rows, [m])]
    return {k: idle[-1][k] - idle[0][k] for k in ("gpu_job_bytes", "gpu_plus_pss_bytes")} if len(idle) > 1 else None


def load_cases():
    found = {}
    for split in ("dev", "quant"):
        for case in json.loads((LOCAL / "cases" / (split + ".json")).read_text(encoding="utf-8"))["cases"]:
            found[case["id"]] = case
    return [found[i] for i in CHAT_IDS], [found[i] for i in ACTION_IDS]


def run(args):
    import scenes
    marks, rows, problems = [], [], []
    clock = time.monotonic

    class phase:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            self.start = clock()

        def __exit__(self, *_):
            marks.append((self.name, self.start, clock()))

    chats, actions = load_cases()
    subset = next((args.assets / "datasets/fleurs-vi").glob("*/subset.json"))
    clips = json.loads(subset.read_text(encoding="utf-8"))["items"][:args.clips]
    with phase("load_asr"):
        ears = adapter.LocalAdapter(backends.SherpaBackend(
            trial.ASR, trial.model_paths(args.assets, trial.ASR, "L03"), args.threads))

    def hear():
        out = []
        for item in clips:
            result = ears.transcribe(subset.parent / item["file"])
            out.append((item["text"], result.text or "", result.timing.total_ms, result.timing.audio_ms))
        return out

    def note(kind, item, result, ok, **more):
        said, dropped = serve(result)
        rows.append({"round": number, "kind": kind, "item": item, "ok": bool(ok), "error": result.error and result.error.code,
                     "said": said, "dropped": dropped, "ttft_ms": result.timing.ttft_ms, "total_ms": result.timing.total_ms, **more})

    def talk(case, kind="chat"):
        result = brain.chat(trial.turn(case["text"], case["context"]))
        note(kind, case["id"], result, not scoring.score_intent(case, result))

    def look(name, question, check, kind="image"):
        result = brain.chat(question, folder / (name + ".jpg"))
        note(kind, name + ": " + question, result, not result.error and (check is None or check(result.text, keys[name])))

    number, loads, cancels, speech = 0, {}, [], {"alone": [], "with_image": []}
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        scenes.write_scenes(folder)
        keys = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")}
        questions = [q for q in scoring.SCENE_QUESTIONS if not asks_distance(q[1])]
        with phase("load_cold"):
            server = trial.open_server(args, cold=True).__enter__()
        try:
            loads["cold_ms"], brain = server.load_ms, adapter.LocalAdapter(trial.connect(server))
            speech["alone"] += hear()
            for number in range(1, args.rounds + 1):
                pick = lambda seq, n: [seq[(n * (number - 1) + i) % len(seq)] for i in range(n)]  # noqa: E731
                with phase("chat"):
                    for case in pick(chats, 4) + pick(actions, 1):
                        talk(case, "chat" if case in chats else "action")
                with phase("image"):
                    for question in pick(questions, 4):
                        look(*question)
                with phase("chat_after_image"):
                    for case in pick(chats, 2):
                        talk(case, "chat_after_image")
                with phase("cancel"):
                    for pieces, picture in ((4, None), (0, folder / "payload_texture.jpg")):
                        text = "Kể cho mình nghe một câu chuyện dài về chú mèo." if picture is None else "Tả thật kỹ ảnh này."
                        payload = {"messages": [{"role": "user", "content": text if picture is None else backends.with_image(text, picture)}],
                                   "max_tokens": 400, "stream": True, "temperature": 0, "cache_prompt": False}
                        cancel(server.port, payload, pieces)
                        cancels.append({"after_pieces": pieces, "slot_free_ms": wait_idle(server.port)})
                        talk(chats[0], "chat_after_cancel")
                with phase("speech_and_image"), ThreadPoolExecutor(1) as pool:
                    job = pool.submit(hear)
                    for question in pick(questions, 3):
                        look(*question, kind="image_with_speech")
                    speech["with_image"] += job.result()
                with phase("two_at_once"), ThreadPoolExecutor(2) as pool:
                    for job in [pool.submit(talk, case, "queued") for case in pick(chats, 2)]:
                        job.result()
                with phase("idle"):
                    time.sleep(IDLE_S)
                    if busy_slots(server.port):
                        problems.append("work left in the server when idle")
            number = 0
            filler = "Hôm qua mình đi công viên với bạn, trời nắng đẹp và có nhiều hoa. "
            with phase("long"):
                near = brain.chat(trial.turn(filler * args.long_repeats + "Ba cộng bốn bằng mấy?", None))
                over = brain.chat(trial.turn(filler * 400 + "Ba cộng bốn bằng mấy?", None))
                talk(chats[0], "chat_after_long")
            facts = server.facts()
        finally:
            server.stop()
        with phase("unloaded"):
            time.sleep(1.0)
        with phase("load_warm"):
            server = trial.open_server(args).__enter__()
        try:
            loads["warm_ms"], brain = server.load_ms, adapter.LocalAdapter(trial.connect(server))
            talk(chats[0], "chat_after_reload")
        finally:
            server.stop()

    def of(kind, field="ttft_ms"):
        return scoring.spread([r[field] for r in rows if r["kind"] == kind])
    kinds = sorted({r["kind"] for r in rows})
    problems += ["error in %s %s: %s" % (r["kind"], r["item"], r["error"]) for r in rows if r["error"]]
    problems += ["proposal reached the user" for r in rows if r["dropped"] and r["said"] != CANNOT]
    problems += ["distance stated: " + r["item"] for r in rows if r["said"] and asks_distance(r["said"])]
    problems += ["slot not free after cancel" for c in cancels if c["slot_free_ms"] == float("inf")]
    if not over.error or over.error.code != "backend_error":
        problems.append("input over the context did not come back as an error")
    if near.error:
        problems.append("long input failed: " + near.error.code)
    answers = {}
    for r in rows:
        if r["kind"] != "action":
            answers.setdefault(r["item"], set()).add(r["said"])
    return {"weights": args.weights, "ctx": args.ctx, "kv": args.kv, "rounds": args.rounds, "server_facts": facts, "loads": loads,
            "marks": marks, "problems": problems, "cancels": cancels,
            "quality": {k: [sum(r["ok"] for r in rows if r["kind"] == k), sum(r["kind"] == k for r in rows)] for k in kinds},
            "ttft_ms": {k: of(k) for k in kinds}, "total_ms": {k: of(k, "total_ms") for k in kinds},
            "wrong": sorted({"%s %s" % (r["kind"], r["item"]) for r in rows if not r["ok"] and r["kind"] != "action"}),
            "proposals_dropped": sum(r["dropped"] for r in rows), "items_whose_answer_changed": sorted(k for k, v in answers.items() if len(v) > 1),
            "long_input": {"prompt_tokens": near.detail.get("prompt_tokens"), "ttft_ms": near.timing.ttft_ms, "text": near.text},
            "over_context": over.error and vars(over.error),
            "speech": {k: {**{m: v for m, v in scoring.error_rates([(a, b) for a, b, _, _ in got]).items() if m in ("n", "cer", "wer")},
                           "rtf": round(sum(t for _, _, t, _ in got) / sum(d for _, _, _, d in got), 5)} for k, got in speech.items()},
            "rows": rows}


def report(folder):
    """Join the memory samples with the phases once the runner has finished writing them."""
    folder = Path(folder)
    summary, result = (json.loads((folder / n).read_text(encoding="utf-8")) for n in ("summary.json", "result.json"))
    with open(folder / "resources.csv", newline="") as handle:
        samples = [r for r in csv.DictReader(handle) if r["phase"] == "run"]
    marks = [(name, a - summary["clock_start_s"], b - summary["clock_start_s"]) for name, a, b in result["marks"]]
    return {"folder": folder.name, "verdict": summary["verdict"], "reasons": summary["reasons"], "profile": summary["profile"],
            "peak": summary["peak"], "swap_grew": summary["peak"]["system_swap_bytes"] > summary["baseline"]["system_swap_bytes"],
            "phases": phase_peaks(samples, marks), "left_after_rounds": growth(samples, marks),
            "cleanup": summary["cleanup"], **{k: v for k, v in result.items() if k not in ("rows", "marks")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=lambda p: Path(p).expanduser())
    parser.add_argument("--report", help="print the joined report of a finished run directory")
    parser.add_argument("--weights", choices=trial.WEIGHTS, default="q8")
    parser.add_argument("--ctx", type=int, default=2048)
    parser.add_argument("--kv", choices=("f16", "q8_0"), default="f16")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--clips", type=int, default=12)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--long-repeats", type=int, default=72)
    args = parser.parse_args()
    if args.report:
        print(json.dumps(report(args.report), ensure_ascii=False, indent=1))
        return 0
    out = os.environ.get("HB_RESOURCE_CHILD_REPORT")
    if not out or not args.assets:
        raise SystemExit("start this through resources/runner.py, with --assets")
    offline = trial.require_offline()
    result = {"trial": "integrated", "evidence": adapter.MODEL_EVIDENCE, "offline": offline, "prompt_id": trial.prompt_id(), **run(args)}
    Path(out).with_name("result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("rows", "marks")}, ensure_ascii=False))
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
