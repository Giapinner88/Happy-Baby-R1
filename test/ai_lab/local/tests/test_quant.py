"""Quantisation cases, server flags and paired counts. No GPU, model or network."""
import hashlib
import json
from pathlib import Path
import sys
import types

import pytest

LOCAL = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LOCAL), str(LOCAL.parent / "quant")]
import backends  # noqa: E402
import compare  # noqa: E402
import scoring  # noqa: E402
import trial  # noqa: E402
from adapter import GESTURES, Proposal, Result  # noqa: E402

CASES = LOCAL / "cases"


def cases(name):
    return json.loads((CASES / (name + ".json")).read_text(encoding="utf-8"))["cases"]


def test_quant_cases_are_frozen_and_well_formed():
    raw = (CASES / "quant.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (CASES / "quant.sha256").read_text().split()[0]
    rows = cases("quant")
    others = {c["text"] for name in ("dev", "heldout") for c in cases(name)}
    texts = {c["text"] for c in rows}
    assert len(rows) == len(texts) == len({c["id"] for c in rows}) == 60 and not texts & others
    known = set(backends.SPEECH + backends.NO_ARGS + backends.QUERY + ("perform_gesture",))
    for c in rows:
        want = c["expected"]
        assert want["intent"] in known and want["intent"] not in want["must_not_call"], c["id"]
        assert ("args" in want) == (want["intent"] == "perform_gesture"), c["id"]
        assert ("query_contains" in want) == (want["intent"] in backends.QUERY), c["id"]
        assert want.get("args", {}).get("gesture_id", "wave") in GESTURES


def test_corrected_query_must_drop_the_old_object():
    case = {"expected": {"intent": "find_and_point", "query_contains": ["đen"], "query_lacks": ["đỏ"], "must_not_call": []}}
    def score(query):
        return scoring.score_intent(case, Result(kind="chat", backend="b", evidence="e", model_id="m", text="ok",
            proposals=(Proposal("find_and_point", {"query": query}),), detail={"intent": "find_and_point"}))
    assert score("cặp đen") == [] and score("cặp đỏ đen") == ["query has đỏ"]


def test_one_axis_changes_at_a_time():
    def flags(ctx=4096, kv="f16"):
        return trial.server_flags(types.SimpleNamespace(ctx=ctx, kv=kv))
    base = flags()
    assert base == [*backends.LlamaServer.FLAGS, "-lv", "4"]
    assert [(a, b) for a, b in zip(base, flags(2048)) if a != b] == [("4096", "2048")]
    assert [f for f in flags(kv="q8_0") if f not in base] == ["-ctk", "q8_0", "-ctv", "q8_0", "-fa", "on"]


def test_facts_come_from_the_server_log(tmp_path):
    weights = tmp_path / "w.gguf"
    weights.write_bytes(b"w")
    server = backends.LlamaServer("x", weights, weights, 1)
    server.output = lambda: ("print_info: file type   = Q8_0\nload_tensors: offloaded 37/37 layers to GPU\n"
                             "load_tensors:   CUDA0 model buffer size =  12.50 MiB\nloading /home/someone/w.gguf\n")
    assert server.facts() == {"file_type": ["Q8_0"], "gpu_layers": ["37/37"], "kv": [], "flash_attention": [],
                              "gpu_buffers": ["model buffer size = 12.50 MiB"]}


def test_paired_counts():
    ref = {"a": (True, 1, "x"), "b": (False, 1, "x"), "c": (True, 1, "x"), "d": (False, 2, "x")}
    got = compare.pair(ref, {"a": (False, 2, "y"), "b": (True, 1, "x"), "c": (True, 1, "y"), "d": (False, 2, "x")})
    assert got["only_variant_wrong"] == ["a"] and got["only_reference_wrong"] == ["b"] and got["both_wrong"] == ["d"]
    assert got["different_decision"] == ["a"] and got["same_reply_text"] == 2 and got["p_exact"] == 1.0
    assert compare.sign_test(0, 6) == pytest.approx(0.03125) and compare.sign_test(0, 0) == 1.0
    with pytest.raises(ValueError):
        compare.pair(ref, {"a": ref["a"]})
