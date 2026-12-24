"""On 2026-12-24 "đúng" answered the question of the first gate and the second one did not know the word."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytest.importorskip("pipecat")
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "voice")]
from r1_assistant import voice  # noqa: E402


@pytest.mark.parametrize("said,yes", [("đúng", True), ("Được.", True), ("phải", True), ("chuẩn", True), ("ừm", True), ("ok em", True),
                                      ("không", False), ("thôi", False), ("à", False), ("ghế", False), ("", False)])
def test_the_second_gate_knows_the_same_yes(said, yes):
    voice.note_transcript(said)
    assert voice.consented() is yes
    assert not voice.consented()  # one answer allows one action
