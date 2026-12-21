"""Every fixture through the real product code; known gaps must match exactly."""
from pathlib import Path
import sys

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import replay  # noqa: E402

CASES = sorted((LAB / "cases").glob("*.json"))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case(path):
    case = replay.load_case(path)
    first, second = replay.run_case(case)[0], replay.run_case(case)[0]
    assert first["status"] in ("PASS", "KNOWN_GAP"), first["differences"]
    assert first["trace_sha256"] == second["trace_sha256"]
