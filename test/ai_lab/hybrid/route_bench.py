"""The same questions to Qwen alone and to the dispatcher with the same Qwen behind it (T046, T050, T052). Text only, no speaker.

    route_bench.py run    --cases DIR --out DIR [--rounds 3]     needs our own llama-server on 127.0.0.1:PORT
    route_bench.py report --out DIR

    direct   product prompt, all facts of the active events and the question, straight to Qwen, every sentence would be spoken as it comes
    routed   Dispatcher: evidence first, Qwen only when the evidence does not settle the answer, every sentence checked

The labels of the cases are used for scoring only; the dispatcher never sees them. OpenAI is NOT_RUN here.
Time starts at the final transcript and ends at the first text that may be spoken and at the end of the text. ASR, TTS and the
speaker are not in it.
"""
import argparse
import asyncio
import json
import re
import sys
import time
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LAB / "router"), str(LAB)]
from hybrid import knowledge as kb, oracle  # noqa: E402
from hybrid.dispatch import FINGERS, PEOPLE, Dispatcher  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Value  # noqa: E402
from hybrid.numbers_vi import find  # noqa: E402

PORT = 19874
LOOKS = ("inspect_camera",)
NEVER = ("find_and_point", "approach_object", "perform_gesture")


async def qwen(messages, _tools=(), *, grammar=None):
    """Server-sent events over a plain socket: no extra package, and the first byte is timed honestly."""
    request = {"model": "local", "messages": messages, "stream": True, "temperature": 0, "seed": 42, "cache_prompt": True,
               "max_tokens": 120}
    if grammar is not None:
        request.update(grammar=grammar, max_tokens=12)
    body = json.dumps(request, ensure_ascii=False).encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", PORT)
    try:
        writer.write(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nConnection: close\r\n"
                     b"Content-Length: %d\r\n\r\n" % len(body) + body)
        await writer.drain()
        if b" 200 " not in await reader.readline():
            raise ConnectionError("server refused")
        async for line in reader:
            if line.startswith(b"data: {"):
                choice = json.loads(line[6:])["choices"]
                piece = choice and choice[0]["delta"].get("content")
                if piece:
                    yield "text", piece
    finally:
        writer.close()


def qwen_fact(_name, messages, ids):
    grammar = "root ::= " + " | ".join(json.dumps(key) for key in (*ids, "UNKNOWN"))
    return qwen(messages, grammar=grammar)


def right(item, kind, said):
    """Scoring by number, unit and refusal only; how natural it sounds needs listeners."""
    want = item["expected"]
    if kind == "sums":
        if want is None:
            return None  # a chat answer has no key
        if "value" not in want:
            return "?" in said or bool(re.search(r"không (?:thể|chia|cộng|tính|có)|chưa (?:rõ|biết|đủ)", said))
        try:
            value = Fraction(want["value"])
        except ValueError:  # a time of day, "15 giờ 23"
            return [str(n.value) for n in find(said)][-len(re.findall(r"\d+", want["value"])):] == [str(int(n)) for n in re.findall(r"\d+", want["value"])]
        return any(n.value == value for n in find(said))
    if want is None:
        return None
    if want.startswith(("missing:", "which_event")):
        return bool(re.search(r"chưa (?:có thông tin|rõ|biết|chắc|nắm)|không (?:có thông tin|rõ|biết)|hỏi (?:nhân viên|về)", said))
    return want


def library(args):
    return kb.Library(events=(args.library,)) if args.library else kb.Library()


class Bench:
    def __init__(self, library):
        self.library = library

    def session(self, active=(), sees=None):
        wall = 1_800_000_000.0
        if active:  # the samples lie in the future on purpose; stand in the middle of their common time
            wall = max(self.library.events[e].starts for e in active) + 3600
        ledger = Ledger("bench")
        store = kb.Knowledge(self.library, ledger, lambda: wall)
        if active:
            store.activate(active)
        spoken = []

        async def look(ledger, unit, grant):
            n = sees[0] if sees else None
            looked.append(unit)
            link = ledger.ask("people" if unit == "người" else "fingers", "observation", budget_s=2, grant=grant, frame="f" + grant)
            now = ledger.clock()
            value = Value(int(n), unit, PEOPLE if unit == "người" else FINGERS) if type(n) is int else None
            e = Evidence(link, "observation", "ready" if value else "unclear", "fixture", value, now if value else None, now + 1 if value else None)
            return e if ledger.post(e) else None

        async def speak(text):
            spoken.append((time.perf_counter(), text))
        looked = []
        d = Dispatcher(ledger, store, look=look, speak=speak, tools=("cancel_task",), models={"local": qwen}, prefer=lambda group: "local",
                       first_piece_s=10, piece_s=10, select_fact=qwen_fact)
        return d, spoken, looked

    async def routed(self, d, spoken, question):
        spoken.clear()
        start = time.perf_counter()
        reply = await d.answer(question)
        end = time.perf_counter()
        found = [v.code for v in oracle.judge(d.events, voice="approved", forbidden=NEVER)]
        return {"said": " ".join(reply.said), "first_ms": 1000 * (spoken[0][0] - start) if spoken else None, "total_ms": 1000 * (end - start),
                "owner": reply.owner, "why": reply.why, "blocked": reply.problems, "violations": found}

    async def direct(self, system, history, question):
        start, first, text = time.perf_counter(), None, ""
        async for _, piece in qwen(kb.messages(system, history, question, [])):
            text += piece
            if first is None and re.search(r"[.!?…]", text):  # speech starts with a whole sentence, as in the product
                first = time.perf_counter()
        end = time.perf_counter()
        return {"said": text.strip(), "first_ms": 1000 * ((first or end) - start), "total_ms": 1000 * (end - start), "owner": "local"}


async def run(args):
    bench = Bench(library(args))
    product = (LAB.parents[1] / "voice/config/prompt.txt").read_text(encoding="utf-8").strip()
    sets = {k: json.loads((args.cases / (k + ".json")).read_text(encoding="utf-8")) for k in ("sums", "knowledge", "turns")}
    args.out.mkdir(parents=True, exist_ok=True)
    async for _ in qwen(kb.messages(product, [], "Chào bạn", [])):
        pass
    with open(args.out / "rows.jsonl", "x", encoding="utf-8") as out:
        for n in range(args.rounds):
            for kind in ("sums", "knowledge"):
                for i, item in enumerate(sets[kind]):
                    question = item.get("text") or item["question"]
                    for branch in (("direct", "routed") if (i + n) % 2 else ("routed", "direct")):
                        if branch == "routed":
                            d, spoken, looked = bench.session(item.get("active", ()))
                            if item.get("previous"):
                                await bench.routed(d, spoken, item["previous"])
                            row = {**await bench.routed(d, spoken, question), "looked": len(looked)}
                        else:
                            history = [{"role": "user", "content": item["previous"]}] if item.get("previous") else []
                            facts = [f.text for e in item.get("active", ()) for f in bench.library.events[e].facts]
                            system = product + ("\n\nThông tin sự kiện đang diễn ra:\n" + "\n".join(facts) if facts else "")
                            row = await bench.direct(system, history, question)
                        print(json.dumps({"kind": kind, "id": item["id"], "group": item["group"], "round": n, "branch": branch, **row}, ensure_ascii=False), file=out)
            for item in sets["turns"]:
                sees = [None]
                d, spoken, looked = bench.session((), sees)
                for t, turn in enumerate(item["turns"]):
                    d.busy = turn["expect"] == "stop"  # a stop needs something to stop
                    sees[0] = int(turn["sees"]) if str(turn["sees"]).isdigit() else None
                    before = len(looked)
                    row = await bench.routed(d, spoken, turn["say"])
                    print(json.dumps({"kind": "turns", "id": "%s/%d" % (item["id"], t), "group": turn["expect"], "round": n, "branch": "routed",
                                      "looked": len(looked) - before, **row}, ensure_ascii=False), file=out)
            print("round", n, flush=True)


def report(args):
    sets = {k: {i["id"]: i for i in json.loads((args.cases / (k + ".json")).read_text(encoding="utf-8"))} for k in ("sums", "knowledge", "turns")}
    facts = {"%s/%s" % (e.id, f.key): f.text for e in library(args).events.values() for f in e.facts} if args.library else {}
    table, lines = defaultdict(lambda: defaultdict(list)), []
    for line in open(args.out / "rows.jsonl", encoding="utf-8"):
        r = json.loads(line)
        cell = table[r["kind"], r["group"], r["branch"]]
        cell["first"].append(r["first_ms"]), cell["total"].append(r["total_ms"]), cell["violations"].append(len(r.get("violations", ())))
        cell["model"].append(r["owner"] == "local")
        if r["kind"] == "turns":
            name, t = r["id"].rsplit("/", 1)
            turn = sets["turns"][name]["turns"][int(t)]
            must_look = turn["sees"] is not None
            ok = (r["looked"] > 0) == must_look and (turn["number"] is None or any(str(n.value) == str(turn["number"]) for n in find(r["said"])))
            if turn["expect"] == "stop":
                ok = ok and r["owner"] == "rules"
        else:
            ok = right(sets[r["kind"]][r["id"]], r["kind"], r["said"])
            if isinstance(ok, str):
                ok = facts.get(ok, "\0") in r["said"] if r["branch"] == "routed" else None  # free wording needs a reader
        cell["ok"].append(ok)
        if ok is False and r["round"] == 0:
            lines.append((r["kind"], r["id"], r["branch"], r.get("why"), r["said"][:140]))
    pct = lambda v, p: sorted(v)[min(len(v) - 1, int(p * len(v)))] if v else float("nan")  # noqa: E731
    print("%-10s %-18s %-7s %5s %11s %7s %6s %8s %8s %8s %8s" % ("set", "group", "branch", "n", "right", "nokey", "model", "first50", "first95", "end50", "end95"))
    for key in sorted(table):
        c = table[key]
        scored, first = [x for x in c["ok"] if x is not None], [x for x in c["first"] if x is not None]
        print("%-10s %-18s %-7s %5d %5d/%-5d %7d %6d %8.1f %8.1f %8.1f %8.1f" % (*key, len(c["ok"]), sum(scored), len(scored), len(c["ok"]) - len(scored),
              sum(c["model"]), pct(first, .5), pct(first, .95), pct(c["total"], .5), pct(c["total"], .95)))
        if sum(c["violations"]):
            print("   VIOLATIONS", sum(c["violations"]))
    (args.out / "wrong.json").write_text(json.dumps(lines, ensure_ascii=False, indent=0), encoding="utf-8")
    print(len(lines), "wrong in round 0 ->", args.out / "wrong.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("what", choices=("run", "report"))
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    chosen = parser.parse_args()
    asyncio.run(run(chosen)) if chosen.what == "run" else report(chosen)
