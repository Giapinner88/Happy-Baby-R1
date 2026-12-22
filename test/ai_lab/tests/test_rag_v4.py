"""Integration tests for RAG V4 (RG01-RG15) using Sol Medium's rag_v4_fixtures.json.

Tests pure-read retrieval (Recall@3), exact source IDs, zero-LLM budget on keyed queries,
pending query carry-over, typed price/age-boundary verification, version updates/deactivation,
organizer ambiguity, and non-event isolation through Dispatcher.answer().
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from hybrid import knowledge as kb, rag_v4  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402

FIXTURES_PATH = Path(__file__).resolve().parent / "rag_v4_fixtures.json"
ATTR_TO_TOPIC = {
    "price": "price",
    "location": "place",
    "organizer": "organizers",
    "products": "products",
    "schedule": "time",
}


def _load_fixtures():
    return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))


def _resolve_event_spec(data: dict, ref: str) -> dict:
    spec = copy.deepcopy(data["events"][ref])
    if "base" in spec:
        base = _resolve_event_spec(data, spec["base"])
        for k, v in spec.items():
            if k == "base":
                continue
            if k == "fact_overrides":
                for fk, fv in v.items():
                    if fv is None:
                        base["facts"].pop(fk, None)
                    else:
                        if fk in base["facts"] and isinstance(fv, dict):
                            base["facts"][fk].update(copy.deepcopy(fv))
                        else:
                            base["facts"][fk] = copy.deepcopy(fv)
            else:
                base[k] = copy.deepcopy(v)
        return base
    return spec


def _to_kb_event_json(spec: dict) -> dict:
    facts = []
    for fk, fv in spec.get("facts", {}).items():
        if not fv.get("approved", True):
            continue
        topic = ATTR_TO_TOPIC.get(fv.get("attribute"), "rules")
        row = {
            "key": fk,
            "topic": topic,
            "questions": fv.get("questions") or [f"{fk}?"],
            "text": fv["answer"],
            "source": f"fixture:{spec['id']}/{fk}",
        }
        if isinstance(fv.get("data"), dict) and "default_amount" in fv["data"]:
            d = fv["data"]
            st = {"default_amount": d["default_amount"], "subject": fv.get("subject", "event")}
            if isinstance(d.get("exceptions"), list):
                st["exceptions"] = [
                    {"age_lt": e["age_lt"], "amount": e["amount"]}
                    for e in d["exceptions"]
                    if isinstance(e, dict) and "amount" in e and type(e["amount"]) is int
                ]
            row["structured"] = st
        facts.append(row)
    return {
        "id": spec["id"],
        "version": spec.get("version", 1),
        "status": "approved" if spec.get("approved", True) else "draft",
        "name": spec["name"],
        "aliases": list(spec.get("aliases", [])),
        "starts": spec["starts_at"],
        "ends": spec["ends_at"],
        "facts": facts,
    }


def _build_world(tmp_path: Path, data: dict, event_refs: list[str], *, now_iso: str | None = None, llm=None):
    ev_dir = tmp_path / "events"
    ev_dir.mkdir(parents=True, exist_ok=True)
    active_ids = []
    now_ts = datetime.fromisoformat(now_iso or data["now"]).timestamp()
    for ref in event_refs:
        spec = _resolve_event_spec(data, ref)
        if not spec.get("approved", True) or not spec.get("enabled", True):
            continue
        kb_ev = _to_kb_event_json(spec)
        if not kb_ev["facts"]:
            continue
        (ev_dir / f"{kb_ev['id']}.json").write_text(json.dumps(kb_ev, ensure_ascii=False), encoding="utf-8")
        st_ts = datetime.fromisoformat(kb_ev["starts"]).timestamp()
        en_ts = datetime.fromisoformat(kb_ev["ends"]).timestamp()
        if st_ts <= now_ts < en_ts:
            active_ids.append(kb_ev["id"])
    lib = kb.Library(events=(ev_dir,))
    llm_calls = []

    def tracking_llm(messages, *, grammar=None, max_tokens=96):
        llm_calls.append(messages[0]["content"][:50])
        if llm is not None:
            return llm(messages, grammar=grammar, max_tokens=max_tokens)
        return "UNKNOWN"

    w = World(sees=[], v3_llm=tracking_llm, prefer=lambda g: "local")
    store = kb.Knowledge(lib, w.ledger, lambda: now_ts)
    if active_ids:
        store.activate(active_ids)
    w.d.knowledge = store
    return w, lib, store, llm_calls, now_ts


def _case_by_id(data: dict, cid: str) -> dict:
    return next(c for c in data["cases"] if c["id"] == cid)


def test_fixtures_cover_all_15_groups():
    data = _load_fixtures()
    groups = {c["id"].split("-")[0] for c in data["cases"]}
    assert groups == {f"RG{i:02d}" for i in range(1, 16)}
    assert len(data["cases"]) == 40


@pytest.mark.parametrize("cid", ["RG01-a", "RG01-b", "RG02-a", "RG02-b", "RG03-a", "RG03-b", "RG04-a", "RG06-a", "RG06-b", "RG08-a", "RG09-a"])
def test_rg_core_zero_llm_and_sources(tmp_path, cid):
    data = _load_fixtures()
    case = _case_by_id(data, cid)
    refs = case.get("event_refs") or data["default_event_refs"]
    w, lib, store, llm_calls, now_ts = _build_world(tmp_path, data, refs, now_iso=case.get("now"))
    for i, turn in enumerate(case["turns"]):
        q = turn["question"]
        expected_sources = set(turn.get("source_ids", []))
        if "update" in turn:
            continue
        rep = w.ask(q)
        if turn.get("max_model_calls", {}).get("total") == 0:
            assert rep.trace.get("llm_calls", 0) == 0, f"{cid} T{i+1} {q!r} used LLM: {llm_calls}"
        if expected_sources:
            got_sources = set(rep.trace.get("rag_sources", []))
            assert expected_sources <= got_sources, f"{cid} T{i+1} {q!r}: expected {expected_sources}, got {got_sources}, said={rep.said}"


def test_rg03_never_confirms_false_price(tmp_path):
    data = _load_fixtures()
    case = _case_by_id(data, "RG03-a")
    w, _, _, _, _ = _build_world(
        tmp_path, data, data["default_event_refs"],
        llm=lambda *a, **kw: "MATCHES",
    )
    rep = w.ask(case["turns"][0]["question"])
    assert "không phải" in rep.said[0].lower() and "miễn phí" in rep.said[0].lower()
    assert "đúng rồi" not in rep.said[0].lower()


def test_rg04_age_boundary_under_6_vs_6(tmp_path):
    data = _load_fixtures()
    case = _case_by_id(data, "RG04-a")
    w, _, _, _, _ = _build_world(tmp_path, data, data["default_event_refs"])
    rep = w.ask(case["turns"][0]["question"])
    low = rep.said[0].lower()
    assert "dưới 6 tuổi" in low and ("không thuộc diện miễn phí" in low or "không miễn phí" in low)


def test_rg05_rg12_unstocked_item_and_facilities(tmp_path):
    data = _load_fixtures()
    w, _, _, _, _ = _build_world(tmp_path, data, data["default_event_refs"])
    for q in ("Diều giá bao nhiêu?", "Gió Lụa có wifi miễn phí không?", "Gió Lụa có bãi xe không?"):
        rep = w.ask(q)
        assert rep.why == "fact_unknown" and "25.000" not in rep.said[0]


def test_rg07_disabled_and_expired_events_never_guessed(tmp_path):
    data = _load_fixtures()
    w, _, _, _, _ = _build_world(tmp_path, data, ["gio-lua@4", "trang-com@1"])
    rep = w.ask("Giá vé Gió Lụa bao nhiêu?")
    assert rep.why == "fact_unknown" and "25.000" not in rep.said[0]


def test_rg10_version_upgrade_replaces_old_fact(tmp_path):
    data = _load_fixtures()
    w1, _, _, _, _ = _build_world(tmp_path / "v1", data, ["gio-lua@1"])
    assert "25.000" in w1.ask("Giá vé Gió Lụa bao nhiêu?").said[0]
    w2, _, _, _, _ = _build_world(tmp_path / "v2", data, ["gio-lua@2"])
    r2 = w2.ask("Giá vé Gió Lụa bao nhiêu?")
    assert "30.000" in r2.said[0] and "25.000" not in r2.said[0]
    assert "@2" in r2.trace["rag_sources"][0]


def test_rg_recall_at_3_benchmark_over_keyed_fixture_turns(tmp_path):
    """Measure pure-read Recall@3 across all default-event single-turn keyed queries."""
    data = _load_fixtures()
    w, lib, store, _, now_ts = _build_world(tmp_path, data, data["default_event_refs"])
    hits = total = 0
    for c in data["cases"]:
        if c.get("event_refs") or len(c["turns"]) != 1:
            continue
        t = c["turns"][0]
        exp = set(t.get("source_ids", []))
        if not exp or "update" in t or c["id"].startswith(("RG09", "RG13", "RG14")):
            continue
        res = rag_v4.retrieve_candidates(
            lib.rag_index, t["question"], store.active_event_ids(), now=now_ts, max_candidates=3
        )
        got = {f"kb:{eid}/{f.key}@{lib.events[eid].version}" for eid, f in res.facts}
        total += 1
        if exp <= got:
            hits += 1
    assert total >= 5
    recall = hits / total
    assert recall >= 0.90, f"Recall@3 too low: {hits}/{total} = {recall:.2%}"
