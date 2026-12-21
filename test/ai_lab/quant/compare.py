"""Paired comparison of L04 runs: python compare.py RUNS_DIR. Reads result.json and summary.json, prints JSON.

A run is keyed by weights-ctx-kv. Every case is compared with the same case of the reference, so the
useful numbers are the discordant counts: only the reference wrong against only the variant wrong.
"""
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
import scoring  # noqa: E402

REFERENCE = "f16-c4096-f16"
GIB = 1 << 30


def sign_test(a, b):
    """Exact two-sided McNemar p for a and b discordant pairs."""
    n = a + b
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(a, b) + 1)) / 2 ** n) if n else 1.0


def config(result):
    flags = result["server_flags"]
    kv = flags[flags.index("-ctk") + 1] if "-ctk" in flags else "f16"
    return "%s-c%s-%s" % (result["weights"], flags[flags.index("-c") + 1], kv)


def outcomes(result):
    """{case id: (ok, decision, reply)}"""
    if result["trial"] == "image":
        return {"%s: %s" % (r["scene"], r["question"]): (r["ok"], r["answer"], r["answer"])
                for r in result["rows"] if r["scored"]}
    return {r["id"]: (not r["problems"], [r["intent"], r["proposals"]], r["say"]) for r in result["rows"]}


def pair(ref, other):
    if set(ref) != set(other):
        raise ValueError("not the same cases")
    only_ref = sorted(k for k in ref if other[k][0] and not ref[k][0])
    only_other = sorted(k for k in ref if ref[k][0] and not other[k][0])
    return {"n": len(ref), "both_wrong": sorted(k for k in ref if not ref[k][0] and not other[k][0]),
            "only_reference_wrong": only_ref, "only_variant_wrong": only_other,
            "p_exact": round(sign_test(len(only_ref), len(only_other)), 4),
            "different_decision": sorted(k for k in ref if ref[k][1] != other[k][1]),
            "same_reply_text": sum(ref[k][2] == other[k][2] for k in ref)}


def load(folder):
    """{(trial or split, config): [(result, summary)]} in time order."""
    runs = {}
    for path in sorted(Path(folder).glob("*/result.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        summary = json.loads(path.with_name("summary.json").read_text(encoding="utf-8"))
        runs.setdefault((result.get("split", result["trial"]), config(result)), []).append((result, summary))
    return runs


def report(runs):
    out = {}
    for (split, name), items in sorted(runs.items()):
        first = outcomes(items[0][0])
        peak = [s["peak"] for _, s in items]
        entry = {"runs": len(items), "n": len(first), "passed": sum(v[0] for v in first.values()),
                 "same_answers_every_run": all(outcomes(r) == first for r, _ in items),
                 "wrong": sorted(k for k, v in first.items() if not v[0]),
                 "load_ms": [round(r.get("load_cold_ms") or r["load_warm_ms"]) for r, _ in items],
                 "timing_per_run": [{k: r["timing"][k] for k in ("ttft_ms", "total_ms", "prefill_tokens_per_s",
                                                                 "decode_tokens_per_s")} for r, _ in items],
                 "gpu_peak_gib": round(max(p["gpu_job_bytes"] for p in peak) / GIB, 2),
                 "rss_peak_gib": round(max(p["host_rss_bytes"] for p in peak) / GIB, 2),
                 "gpu_plus_pss_gib": round(max(p["gpu_plus_pss_simultaneous_bytes"] for p in peak) / GIB, 2)}
        if split != "image":
            entry["must_not_call_violations"] = items[0][0]["must_not_call_violations"]
            rows = [row for r, _ in items for row in r["rows"] if "ttft_ms" in row]
            entry["all_runs"] = {k: scoring.spread([v for row in rows for v in row[k]]) for k in ("ttft_ms", "total_ms")}
        if name != REFERENCE and (split, REFERENCE) in runs:
            entry["versus_reference"] = pair(outcomes(runs[split, REFERENCE][0][0]), first)
        out["%s %s" % (split, name)] = entry
    return out


if __name__ == "__main__":
    print(json.dumps(report(load(sys.argv[1])), ensure_ascii=False, indent=1))
