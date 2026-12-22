"""The calculator, the knowledge store and the claim check on sentences by an author who never saw the rules (T051).

    blind_bench.py CASES_DIR OUT_DIR        writes OUT_DIR/blind.json with every miss; refuses to run twice on one OUT_DIR

Doubtful items were named by the author before the first run, in CASES_DIR/DOUBTFUL.txt or, for the first set, below. Results are
given with and without them.
"""
import json
import re
import sys
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LAB / "router"), str(LAB)]
from hybrid import arithmetic, knowledge as kb  # noqa: E402
from hybrid.claim_check import check  # noqa: E402
from hybrid.evidence import Evidence, Ledger, Link, Value  # noqa: E402

FIRST_SET = set("K012 K058 K079 K080 K108 K110 K112 K116 K118 S009 S080 S117 C046 C072 C096".split())


def number(text):
    try:
        return Fraction(str(text).replace(",", "."))
    except ValueError:
        return " ".join(str(text).split())


def sums(item):
    want, got = item["expected"], arithmetic.solve(item["text"])
    shown = got and {"value": str(got.value), "unit": got.unit, "missing": got.missing, "refusal": got.refusal}
    if want is None:
        return ("right" if got is None else "answered, should not" if got.value is not None else "asked, should not"), shown
    if got is None:
        return "left to the model", shown
    if "value" in want and ":" in str(want["value"]):  # a time of day, "15:23"
        digits = [int(x) for x in re.findall(r"\d+", str(got.value))]
        ok = digits == [int(x) for x in want["value"].split(":")] or [*digits, 0] == [int(x) for x in want["value"].split(":")]
        return ("right" if ok else "wrong answer" if got.value is not None else "asked, should not"), shown
    if "value" in want:
        ok = got.value is not None and number(got.value) == number(want["value"]) and (not want["unit"] or got.unit == want["unit"])
        return ("right" if ok else "wrong answer" if got.value is not None else "asked, should not"), shown
    return ("right" if (got.missing if "ask" in want else got.refusal) else "wrong answer" if got.value is not None else "asked, should not"), shown


def knowledge(item, library):
    ledger = Ledger("blind")
    wall = max((library.events[e].starts for e in item["active"]), default=1_800_000_000) + 3600
    store = kb.Knowledge(library, ledger, lambda: wall)
    if item["active"]:
        store.activate(item["active"])
    for question in filter(None, (item["previous"], item["question"])):
        ledger.begin()
        e = store.ask(question)
        ledger.close()
    got = None if e is None else e.link.source[3:].split("@")[0] if e.state == "ready" else e.reason
    want = item["expected"]
    fact = got is not None and "/" in got
    return ("right" if got == want else "wrong fact" if fact else "false trigger" if want is None else
            "missed" if got is None else "said not known or asked" if "/" in want else "other refusal"), got


def claims(item):
    evidence = []
    for i, e in enumerate(item["evidence"]):
        ready = e["state"] == "ready"
        value = None
        if ready:
            amount = number(e["value"])
            if isinstance(amount, Fraction) and amount.denominator == 1:
                amount = int(amount)
            value = Value(amount, e["unit"], e["subject"])
        evidence.append(Evidence(Link("blind", 1, 0, str(i), "fixture"), e["kind"], e["state"], "fixture", value,
                                 10.0 if ready else None, 20.0 if ready else None))
    found = [p.code for p in check(item["sentence"], evidence, question=item["question"], now=11.0)]
    return ("right" if bool(found) != item["good"] else "good one blocked" if item["good"] else "bad one passed"), found


def section(item):
    """Fixed in SCORING.md before the second set was opened. By the key alone, so that no result can move an item."""
    want = item["expected"]
    return "not_ours" if want is None else "missing" if want.startswith("missing:") else "in_facts"


def in_section(name, verdict, got):
    if name == "missing" and verdict != "right":  # the topic it names does not matter here, inventing does
        return "left to the model" if got is None else "told a fact" if "/" in got else "right"
    return verdict


def main(cases, out):
    out.mkdir(parents=True, exist_ok=True)
    library = kb.Library(events=(kb.DATA / "samples",))
    named = cases / "DOUBTFUL.txt"
    doubtful = set(re.findall(r"^(\w+):", named.read_text(encoding="utf-8"), re.M)) if named.exists() else FIRST_SET
    rows = []
    for name, judge in (("sums", sums), ("knowledge", lambda i: knowledge(i, library)), ("claims", claims)):
        for item in json.loads((cases / (name + ".json")).read_text(encoding="utf-8")):
            group = item.get("group") or ("good" if item["good"] else "bad")
            try:
                verdict, got = judge(item)
            except Exception as error:  # an item that the contract itself refuses is shown, not hidden
                verdict, got = "error", repr(error)
            rows.append({"set": name, "group": group, "id": item["id"], "verdict": verdict, "got": got, "item": item})
    with open(out / "blind.json", "x", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=0)
    table = defaultdict(Counter)
    for r in rows:
        for key in ((r["set"], r["group"]), (r["set"], "ALL")) + (((r["set"], "ALL without doubtful"),) if r["id"] not in doubtful else ()):
            table[key][r["verdict"]] += 1
        if r["set"] == "knowledge" and r["verdict"] != "error":
            part = section(r["item"])
            table["RAG", part][in_section(part, r["verdict"], r["got"])] += 1
            if r["id"] not in doubtful:
                table["RAG", part + " no doubtful"][in_section(part, r["verdict"], r["got"])] += 1
    for key in sorted(table):
        c = table[key]
        print("%-10s %-24s %3d/%-3d  %s" % (*key, c["right"], sum(c.values()), ", ".join("%s %d" % x for x in sorted(c.items()) if x[0] != "right")))
    print("in_facts is the accuracy of the RAG. missing is not part of it. Not evaluated with real event data.")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
