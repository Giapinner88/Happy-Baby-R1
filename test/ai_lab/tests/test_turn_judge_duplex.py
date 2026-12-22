"""Check TurnJudge DuplexTurn-Nano v1.0 SHA-256 verification and parity with offline/duplex1.py."""
from pathlib import Path
import sys
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "voice"))

from hb_voice.turn_judge import TurnJudge  # noqa: E402

DUPLEX = Path.home() / "workspace/hb-assets/models/duplexturn-nano/duplexturn_nano_eou_int8.onnx"
OFFLINE = Path.home() / "workspace/hb-assets/benchmarks/FIX/T2/offline"


def test_turn_judge_rejects_bad_sha256(tmp_path):
    fake = tmp_path / "model.onnx"
    fake.write_bytes(b"not-a-model")
    (tmp_path / "model.json").write_text('{"sha256": "' + "0" * 64 + '"}', encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        TurnJudge(str(fake))


@pytest.mark.skipif(not DUPLEX.is_file(), reason="DuplexTurn-Nano v1.0 model not installed")
def test_turn_judge_duplex_loads_verified_and_matches_offline():
    judge = TurnJudge(str(DUPLEX))
    assert judge.threshold == pytest.approx(0.48)
    assert judge.after_s == pytest.approx(0.5)
    rng = np.random.default_rng(7)
    audio = (rng.normal(0, 0.05, 16000 * 6).clip(-1, 1) * 32767).astype("<i2")
    got = judge.complete(audio.tobytes())
    assert got is not None and 0.0 <= got <= 1.0
    if (OFFLINE / "duplex1.py").is_file():
        sys.path.insert(0, str(OFFLINE))
        from duplex1 import Duplex1
        ref = float(Duplex1().predict(audio.astype(np.float32) / 32768.0)[0])
        assert abs(got - ref) < 1e-4, (got, ref)
