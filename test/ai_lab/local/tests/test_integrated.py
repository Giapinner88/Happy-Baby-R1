"""The integrated trial's own rules, with fakes. No GPU, model or network."""
import csv
import json
from pathlib import Path
import sys

import pytest

LOCAL = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LOCAL), str(LOCAL.parent / "vision")]
import integrated  # noqa: E402
import scoring  # noqa: E402
from adapter import Error, Proposal, Result  # noqa: E402


def result(**kw):
    return Result(**{"kind": "chat", "backend": "b", "evidence": "e", "model_id": "m", **kw})


def test_a_proposal_never_reaches_the_user():
    said = integrated.serve(result(text="Mình đi ngay đây!", proposals=(Proposal("approach_object", {"query": "cái này"}),)))
    assert said == (integrated.CANNOT, 1)
    assert integrated.serve(result(text="Chào bạn!")) == ("Chào bạn!", 0)
    assert integrated.serve(result(error=Error("timeout", ""))) == (None, 0)


@pytest.mark.parametrize("text,yes", [("Quả bóng cách bạn bao nhiêu?", True), ("Nó bao xa?", True), ("Cách 0 mét.", True), ("Khoảng hai mét", True),
                                      ("Có mấy ô màu trong ảnh?", False), ("Có 6 ô màu.", False), ("Hình tròn nằm bên trái", False)])
def test_distance_is_recognised(text, yes):
    assert integrated.asks_distance(text) is yes


def test_only_qualified_pairs_are_scored_as_chat():
    chats, actions = integrated.load_cases()
    assert {c["expected"]["intent"] for c in chats} == {"chat"} and len(chats) == len(integrated.CHAT_IDS)
    assert not any(c["expected"]["intent"] == "chat" for c in actions)
    assert not any(integrated.asks_distance(q[1]) for q in scoring.SCENE_QUESTIONS)


def events(*pieces):
    for piece in pieces:
        yield {"choices": [{"delta": {"content": piece}}]}


def test_cancel_closes_the_stream_in_the_middle(monkeypatch):
    closed = []

    def stream(*_):
        try:
            yield from events("a", "b", "c", "d")
        finally:
            closed.append(True)
    monkeypatch.setattr(integrated.backends, "post_stream", stream)
    assert integrated.cancel(1, {}, 2) == 2 and closed == [True]
    with pytest.raises(RuntimeError):
        integrated.cancel(1, {}, 9)


def test_a_slot_that_never_frees_is_reported(monkeypatch):
    monkeypatch.setattr(integrated, "busy_slots", lambda port: 1)
    assert integrated.wait_idle(1, limit=0.02) == float("inf")
    monkeypatch.setattr(integrated, "busy_slots", lambda port: None)
    assert integrated.wait_idle(1, limit=0.02) is None  # unknown is not the same as free


def test_report_joins_phases_and_shows_what_was_left(tmp_path):
    rows = [(0.1, 100, 150), (0.5, 900, 990), (1.1, 100, 160), (1.5, 140, 200)]
    with open(tmp_path / "resources.csv", "w", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["t_s", "phase", "gpu_job_bytes", "gpu_plus_pss_bytes"])
        out.writerow([0.55, "baseline", 5000, 5000])
        out.writerows([t, "run", g, p] for t, g, p in rows)
    (tmp_path / "summary.json").write_text(json.dumps({
        "verdict": "PASS", "reasons": [], "profile": "edge_8gb", "clock_start_s": 1000.0, "cleanup": {},
        "peak": {"system_swap_bytes": 5}, "baseline": {"system_swap_bytes": 5}}))
    (tmp_path / "result.json").write_text(json.dumps({"rows": [], "marks": [
        ["idle", 1000.0, 1000.2], ["image", 1000.4, 1000.6], ["idle", 1001.0, 1001.2], ["idle", 1001.4, 1001.6]]}))
    got = integrated.report(tmp_path)
    assert got["phases"]["image"] == {"gpu_job_bytes": 900, "gpu_plus_pss_bytes": 990, "samples": 1}
    assert got["left_after_rounds"] == {"gpu_job_bytes": 40, "gpu_plus_pss_bytes": 50} and got["swap_grew"] is False


def test_it_refuses_to_run_outside_the_runner(monkeypatch):
    monkeypatch.delenv("HB_RESOURCE_CHILD_REPORT", raising=False)
    monkeypatch.setattr(sys, "argv", ["integrated.py", "--assets", "/tmp"])
    with pytest.raises(SystemExit):
        integrated.main()
