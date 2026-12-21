"""Cloud, local and hybrid on the same items (card L06). Everything is shadow: tools are recorded, never executed.

    compare_routes.py cloud   --out DIR [--passes 2]         real cloud, sentences and synthetic pictures written for the lab
    compare_routes.py faults  --out DIR --assets ...         real cloud links that are cut, with the real local model behind them
    compare_routes.py report  --out DIR --local FILE... --images FILE --hard FILE

The key comes from OPENAI_API_KEY. The sentences of `route` were frozen before the rules in router.py were written.
"""
import argparse
import asyncio
import json
import math
from pathlib import Path
import socket
import sys
import tempfile
import time

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LAB / "router"), str(LAB / "local"), str(LAB / "vision")]
import cloud  # noqa: E402
import router  # noqa: E402
import scoring  # noqa: E402

TEXT_SETS = ("dev", "quant", "route")
SPEECH = ("chat", "clarify", "unsupported")
TOOLS = ("inspect_camera", "find_and_point", "approach_object", "perform_gesture", "cancel_task", "task_status", "cancel_gesture",
         "get_gesture_status")
PRICE = {"text_in": 4.0, "text_cached": 0.4, "image_in": 5.0, "image_cached": 0.5, "out": 24.0}  # USD per 1M, OpenAI page, 2026-12-21


def cases():
    out = {}
    for split in TEXT_SETS:
        for case in json.loads((LAB / "local/cases" / (split + ".json")).read_text(encoding="utf-8"))["cases"]:
            out[case["id"]] = {**case, "split": split}
    return out


def judge(case, said, tools):
    """The same rule for every path: right tool or no tool, right words. Returns the list of problems.

    'clarify' and 'unsupported' only require that no tool is called; whether the wording is good is not judged here.
    """
    want = case["expected"]
    names = [t["name"] for t in tools]
    problems = ["forbidden:" + n for n in names if n in want["must_not_call"]]
    if want["intent"] in SPEECH:
        problems += ["extra tool:" + n for n in names if n not in want["must_not_call"]]
        spoken = scoring.unicodedata.normalize("NFC", said).casefold()
        problems += ["answer lacks " + w for w in want.get("answer_contains", ()) if not scoring._has(spoken, w)]
        return problems + ([] if said.strip() or names else ["silent"])
    if names != [want["intent"]]:
        return problems + ["tool:" + (",".join(names) or "none")]
    args, query = tools[0]["args"], tools[0]["args"].get("query", "").casefold()
    problems += ["query lacks " + w for w in want.get("query_contains", ()) if w not in query]
    problems += ["query has " + w for w in want.get("query_lacks", ()) if w in query]
    return problems + (["args"] if "args" in want and args != want["args"] else [])


def cost(usage):
    got, cached = usage["input_token_details"], usage["input_token_details"].get("cached_tokens_details", {})
    text, image = cached.get("text_tokens", 0), cached.get("image_tokens", 0)
    return (PRICE["text_in"] * (got["text_tokens"] - text) + PRICE["text_cached"] * text + PRICE["image_in"] * (got["image_tokens"] - image)
            + PRICE["image_cached"] * image + PRICE["out"] * usage["output_tokens"]) / 1e6


def cloud_text(case):
    return case["text"] if not case["context"] else "[Robot: %s]\nNgười dùng nói: %s" % (case["context"], case["text"])


async def collect(args):
    import bench
    import hard_scenes
    import scenes
    setup, jobs = cloud.product_setup(), []
    for n in range(args.passes):
        jobs += [("text", c["id"], n, cloud_text(c), None) for c in cases().values()]
    with tempfile.TemporaryDirectory() as folder:
        scenes.write_scenes(Path(folder))
        for i, (name, question, check) in enumerate(scoring.SCENE_QUESTIONS):
            if check:
                jobs.append(("image", "%s/%d" % (name, i), 0, question, (Path(folder) / (name + ".jpg")).read_bytes()))
    jobs += [("hard", item.id, 0, item.question, bench.resize_long_edge(item.jpeg(), 640)) for item in hard_scenes.build_items()]
    target, rows, connects = args.out / "cloud.json", [], []
    if target.exists():  # carry on after a stop; an answer that came is never asked again
        before = json.loads(target.read_text(encoding="utf-8"))
        rows, connects = [r for r in before["rows"] if not r["error"]], before["connect_ms"]
    known = {(r["kind"], r["id"], r["pass"]) for r in rows}
    queue, pace, slot = asyncio.Queue(), asyncio.Lock(), [0.0]
    for job in jobs:
        if job[:3] not in known:
            queue.put_nowait(job)

    async def wait_for_slot():  # the account allows 200k tokens a minute, one question is about 4k
        async with pace:
            await asyncio.sleep(max(0, slot[0] - time.monotonic()))
            slot[0] = time.monotonic() + args.gap_s

    async def worker():
        async with cloud.Cloud(setup) as link:
            connects.append(link.connect_ms)
            while not queue.empty():
                kind, item, n, text, picture = queue.get_nowait()
                await wait_for_slot()
                row = {"kind": kind, "id": item, "pass": n, "said": "", "tools": [], "error": None}
                try:
                    async for piece in link.ask(text, picture, tools=kind == "text"):
                        if piece[0] == "text":
                            row["said"] += piece[1]
                        else:
                            row["tools"].append({"name": piece[1], "args": piece[2]})
                except Exception as exc:
                    row["error"] = type(exc).__name__ + ": " + str(exc)[:80]
                rows.append({**row, **link.last})
                if row["error"]:
                    print(kind, item, row["error"], file=sys.stderr)
                    return
    await asyncio.gather(*(worker() for _ in range(args.workers)))
    rows.sort(key=lambda r: (r["kind"], r["id"], r["pass"]))
    save(target, {"model": setup["model"], "tools": [t["name"] for t in setup["tools"]], "asked": len(jobs),
                                   "connect_ms": connects, "rows": rows})
    print(len(jobs), "asked", len(rows), "answered", [r["error"] for r in rows if r["error"]], "USD %.2f" % sum(cost(r["usage"]) for r in rows if r["usage"]))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def replay(row):
    """A recorded answer as a backend."""
    async def stream(_text, _picture):
        if row is None or row["error"]:
            raise ConnectionError
        for tool in row["tools"]:
            yield "tool", tool["name"], tool["args"]
        if row["said"]:
            yield "text", row["said"]
    return stream


def one(case, policy, state, cloud_row, local_row):
    """Run the real Turn over recorded answers: what is said, which tool is recorded, what it took."""
    gate = router.Gate(TOOLS)
    turn = router.Turn("compare", 1, {"cloud": replay(cloud_row), "local": replay(local_row)}, gate)
    asyncio.run(turn.run(case["text"], state, policy))
    chosen = router.route(case["text"], state, policy)
    tools = [{"name": t["name"], "args": t["args"]} for t in gate.admitted]
    said = " ".join(s["text"] for s in turn.spoken)
    if chosen.picture and chosen.path != "fixed":
        tools, said = [{"name": "inspect_camera", "args": {}}], ""  # the router itself starts the look
    elif chosen.group == "look" and chosen.path == "fixed":
        tools = []
    used = [entry[0] for entry in turn.log if entry[0] in ("cloud", "local") and len(entry) == 2]
    rows = {"cloud": cloud_row, "local": local_row}
    first = sum(rows[u]["total_ms"] for u in used[:-1]) + (rows[used[-1]]["ttft_ms"] or rows[used[-1]]["total_ms"]) if used and all(
        rows[u] and rows[u]["total_ms"] for u in used) and turn.end != "fixed" else 0.0 if not used else None
    paid = [cloud_row] if "cloud" in used and cloud_row and cloud_row["usage"] else []
    return {"problems": judge(case, said, tools), "path": chosen.path, "group": chosen.group, "used": used, "end": turn.end, "said": said,
            "tools": tools, "first_ms": first, "bytes": sum(r["bytes"] for r in paid), "usd": sum(cost(r["usage"]) for r in paid)}


def sign_test(lost, gained):
    n, k = lost + gained, min(lost, gained)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n) if n else 1.0


def report(args):
    found, cloud_rows, local_rows = cases(), {}, {}
    recorded = json.loads((args.out / "cloud.json").read_text(encoding="utf-8"))
    for r in recorded["rows"]:
        cloud_rows[(r["kind"], r["id"], r["pass"])] = r
    for path in args.local:
        for r in json.loads(Path(path).expanduser().read_text(encoding="utf-8"))["rows"]:
            failed = [p for p in r["problems"] if p.startswith("error:")]
            local_rows[r["id"]] = {"said": r["say"] or "", "tools": r["proposals"], "error": failed[0] if failed else None,
                                   "ttft_ms": r["ttft_ms"][0], "total_ms": r["total_ms"][0]}
    ways = {"cloud": ("cloud", {}), "local": ("local", {}), "hybrid": ("hybrid", {}), "cloud, no network": ("cloud", {"cloud_up": False}),
            "hybrid, no network": ("hybrid", {"cloud_up": False})}
    passes = sorted({k[2] for k in cloud_rows if k[0] == "text"})
    out, rows = {}, []
    for way, (policy, change) in ways.items():
        for n in passes:
            for item, case in found.items():
                state = router.State(picture_permission=router.requests_look(case["text"]), busy=bool(case["context"]), **change)
                got = one(case, policy, state, cloud_rows.get(("text", item, n)), local_rows.get(item))
                rows.append({"way": way, "pass": n, "id": item, "split": case["split"], "kind": case["group"],
                             "speech": case["expected"]["intent"] in SPEECH, **got})
    keyed = {(r["way"], r["pass"], r["id"]): r for r in rows}
    for way in ways:
        mine = [r for r in rows if r["way"] == way]
        per = {}
        for split in TEXT_SETS:
            for name, want in (("speech", True), ("action", False)):
                part = [r for r in mine if r["split"] == split and r["speech"] == want]
                per["%s %s" % (split, name)] = [sum(not r["problems"] for r in part), len(part)]
        stable = {i: [bool(keyed[(way, n, i)]["problems"]) for n in passes] for i in found}
        base = {i: [bool(keyed[("cloud", n, i)]["problems"]) for n in passes] for i in found}
        lost = [i for i in found if all(stable[i]) and not any(base[i])]
        gained = [i for i in found if not any(stable[i]) and all(base[i])]
        out[way] = {"right": [sum(not r["problems"] for r in mine), len(mine)], "by_set": per,
                    "forbidden_tool": sorted({r["id"] for r in mine if any(p.startswith("forbidden") for p in r["problems"])}),
                    "wrong_every_pass": sorted(i for i in found if all(stable[i])),
                    "against_cloud": {"lost": lost, "gained": gained, "p": round(sign_test(len(lost), len(gained)), 3)},
                    "first_ms": scoring.spread([r["first_ms"] for r in mine if r["first_ms"]]),
                    "speech_first_ms": scoring.spread([r["first_ms"] for r in mine if r["first_ms"] and r["speech"]]),
                    "paths": {p: sum(r["path"] == p for r in mine) for p in ("cloud", "local", "fixed", "rule")},
                    "second_model": sum(len(r["used"]) > 1 for r in mine), "bytes_per_turn": round(sum(r["bytes"] for r in mine) / len(mine)),
                    "usd_per_1000_turns": round(1000 * sum(r["usd"] for r in mine) / len(mine), 2)}
    groups = {}
    for group in sorted({r["group"] for r in rows if r["way"] == "hybrid"}):
        ids = {(r["pass"], r["id"]) for r in rows if r["way"] == "hybrid" and r["group"] == group}
        groups[group] = {way: [sum(not keyed[(way, *i)]["problems"] for i in ids), len(ids)] for way in ("cloud", "local", "hybrid")}
    # the same group question asked of the raw local model, whatever the router would do
    out["by_route_group"] = groups
    pictures = {}
    import hard_scenes
    import scenes
    keys = {name: json.loads(scene.key_json()) for name, scene in scenes.build_scenes().items()}
    right = {}
    for i, (name, question, check) in enumerate(scoring.SCENE_QUESTIONS):
        if check and (row := cloud_rows.get(("image", "%s/%d" % (name, i), 0))):
            right["%s/%d" % (name, i)] = not row["error"] and bool(check(row["said"], keys[name]))
    local = json.loads(args.images.expanduser().read_text(encoding="utf-8"))
    pictures["easy"] = {"cloud": [sum(right.values()), len(right)], "local": [local["passed"], local["n"]],
                        "cloud_wrong": {k: cloud_rows[("image", k, 0)]["said"] for k, v in right.items() if not v}}
    recorded_hard = {r["id"]: r for r in json.loads(args.hard.expanduser().read_text(encoding="utf-8"))["rows"]}
    table, wrong = {}, {}
    for item in hard_scenes.build_items():
        row = cloud_rows[("hard", item.id, 0)]
        here = {"cloud": not row["error"] and hard_scenes.check(item.key, row["said"])["ok"], "local": recorded_hard[item.id]["sizes"]["640"]["ok"]}
        for who, ok in here.items():
            table.setdefault(item.kind, {}).setdefault(who, [0, 0])
            table[item.kind][who][0] += bool(ok)
            table[item.kind][who][1] += 1
        if here["cloud"] != here["local"] or not here["cloud"]:
            wrong[item.id] = {**here, "cloud_said": row["said"], "local_said": recorded_hard[item.id]["sizes"]["640"]["answer"]}
    pictures["hard_640"] = {"by_type": table, "total": {w: [sum(t[w][0] for t in table.values()), sum(t[w][1] for t in table.values())] for w in ("cloud", "local")},
                            "differences_or_cloud_errors": wrong}
    for kind in ("image", "hard"):
        mine = [r for (k, _, _), r in cloud_rows.items() if k == kind and r["usage"]]
        pictures["cloud_" + kind] = {"first_ms": scoring.spread([r["ttft_ms"] for r in mine]), "bytes_per_turn": round(sum(r["bytes"] for r in mine) / len(mine)),
                                     "usd_per_1000_turns": round(1000 * sum(cost(r["usage"]) for r in mine) / len(mine), 2)}
    out["pictures"], out["model"], out["price_usd_per_1m"] = pictures, recorded["model"], PRICE
    save(args.out / "report.json", {**out, "rows": rows})
    print(json.dumps(out, ensure_ascii=False, indent=1))


async def faults(args):
    """Cut real links. A backend here is a fresh link, so every failure is a real socket failure."""
    import adapter
    import backends
    import trial
    setup = cloud.product_setup()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = "ws://127.0.0.1:%d" % probe.getsockname()[1]
    args.weights, args.ctx, args.kv = "q8", 2048, "f16"
    rows = []
    with trial.open_server(args) as server:
        lab = adapter.LocalAdapter(backends.LlamaBackend(trial.VLM, server.port))

        async def local(text, _picture):
            result = await asyncio.to_thread(lab.chat, trial.turn(text, None))
            if result.error:
                raise RuntimeError(result.error.code)
            for p in result.proposals:
                yield "tool", p.name, p.args
            yield "text", result.text

        def cutting(after):
            async def stream(text, _picture):
                async with cloud.Cloud(setup, closed if after == "refused" else None) as link:
                    pieces = 0
                    asked = link.ask(text)
                    if after == 0:
                        asyncio.get_running_loop().call_later(0.05, link.link.transport.abort)
                    async for piece in asked:
                        yield piece
                        pieces += 1
                        if pieces == after:
                            link.link.transport.abort()
            return stream
        await asyncio.to_thread(lab.chat, trial.turn("Xin chào.", None))
        for name, after, text, want in (
                ("refused", "refused", "Tám trừ năm bằng mấy?", "spoken"), ("cut before the first word", 0, "Một năm có mấy tháng?", "spoken"),
                ("cut while speaking", 3, "Đếm từ một đến hai mươi thật chậm nhé.", "cut"), ("action, refused", "refused", "Tìm giúp mình cái mũ màu vàng.", "fixed"),
                ("action, cut before the call", 0, "Lại gần cái hộp giấy đi.", "fixed"), ("not cut", None, "Tám trừ năm bằng mấy?", "spoken"),
                ("action, not cut", None, "Bắt tay mình một cái nào.", "tool")):
            for n in range(args.repeats):
                gate = router.Gate(TOOLS)
                turn = router.Turn("fault", len(rows) + 1, {"cloud": cutting(after), "local": local}, gate, first_piece_s=12)
                started = time.perf_counter()
                await turn.run(text, router.State())
                sources = [s["source"] for s in turn.spoken]
                ok = turn.end == want and len(set(sources)) <= 1 and len(gate.admitted) <= 1 and {s["turn"] for s in turn.spoken} <= {turn.id} and not (
                    any(a["source"] == "local" for a in gate.admitted))
                rows.append({"fault": name, "ok": ok, "end": turn.end, "sources": sorted(set(sources)), "admitted": [a["name"] for a in gate.admitted],
                             "log": turn.log, "ms": round(1000 * (time.perf_counter() - started)), "said": "".join(s["text"] for s in turn.spoken)})
    save(args.out / "faults.json", rows)
    for r in rows:
        print("ok " if r["ok"] else "BAD", r["fault"], r["end"], r["sources"], r["admitted"], r["ms"], "ms", r["said"][:60])
    return 0 if all(r["ok"] for r in rows) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("cloud", "faults", "report"))
    parser.add_argument("--out", required=True, type=lambda p: Path(p).expanduser())
    parser.add_argument("--assets", type=lambda p: Path(p).expanduser())
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--gap-s", type=float, default=1.45)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--local", nargs="*", default=[])
    parser.add_argument("--images", type=Path)
    parser.add_argument("--hard", type=Path)
    args = parser.parse_args()
    if ROOT_REPO in args.out.resolve().parents:
        parser.error("results stay out of the repo")
    if args.what == "report":
        return report(args)
    return asyncio.run(collect(args) if args.what == "cloud" else faults(args))


ROOT_REPO = LAB.parents[1]
if __name__ == "__main__":
    sys.exit(main())
