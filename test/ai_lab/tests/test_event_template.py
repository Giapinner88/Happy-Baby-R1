"""The form for real event facts: an empty line is refused, a filled one loads, and nothing is told before a person approves it."""
import csv
import json
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB),) if p not in sys.path]
from hybrid import blind_bench, knowledge as kb, knowledge_import  # noqa: E402
from hybrid.evidence import Ledger, Rejected  # noqa: E402

FORM = kb.DATA / "template/mau-su-kien.csv"
WHEN = ["--starts", "2030-01-10T08:00:00+07:00", "--ends", "2030-01-20T21:00:00+07:00"]


def load(path, out):
    return knowledge_import.main([str(path), "--event", "thu", "--name", "Sự kiện thử", *WHEN, "--out", str(out)])


def test_the_empty_form_is_refused_line_by_line(tmp_path, capsys):
    assert load(FORM, tmp_path / "e.json") == 1 and not (tmp_path / "e.json").exists()
    assert "line 2: text" in capsys.readouterr().err


def test_a_filled_form_is_told_only_after_approval(tmp_path):
    rows = list(csv.DictReader(open(FORM, encoding="utf-8")))
    assert {r["topic"] for r in rows} <= set(kb.TOPICS)
    row = next(r for r in rows if r["key"] == "hours")
    row.update(text="Sự kiện thử mở cửa từ 8 giờ sáng.", source="test")
    with open(tmp_path / "f.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, rows[0])
        w.writeheader(), w.writerow(row)
    (tmp_path / "events").mkdir()
    out = tmp_path / "events/e.json"
    assert load(tmp_path / "f.csv", out) == 0

    def store():
        ledger = Ledger("s")
        return ledger, kb.Knowledge(kb.Library(events=(tmp_path / "events",)), ledger, lambda: kb.parse_time("2030-01-12T09:00:00+07:00", ""))
    with pytest.raises(Rejected):
        store()[1].activate(["thu"])
    out.write_text(json.dumps({**json.loads(out.read_text(encoding="utf-8")), "status": "approved"}), encoding="utf-8")
    ledger, knowledge = store()
    knowledge.activate(["thu"])
    ledger.begin()
    assert "8 giờ sáng" in knowledge.say(knowledge.ask("Mấy giờ mở cửa?"))


def test_items_are_sorted_by_their_key_and_never_by_the_result():
    part = [blind_bench.section({"expected": x}) for x in ("may-em/hours", "which_event", "missing:price", None)]
    assert part == ["in_facts", "in_facts", "missing", "not_ours"]
    assert blind_bench.in_section("in_facts", "missed", None) == "missed"
    assert [blind_bench.in_section("missing", "x", got) for got in (None, "may-em/hours", "missing:time")] == ["left to the model", "told a fact", "right"]
