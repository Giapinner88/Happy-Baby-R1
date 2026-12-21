"""The candidate checker itself. The full check needs a develop worktree and is run by hand (C01, C05)."""
from pathlib import Path
import subprocess
import sys

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import candidate  # noqa: E402


def test_what_counts_as_runtime():
    assert candidate.is_runtime("voice/hb_voice/app.py") and candidate.is_runtime("integration/scripts/run_voice.sh")
    for path in ("voice/tests/test_latency.py", "voice/README.md", "test/ai_lab/router/router.py", "docs/a.py"):
        assert not candidate.is_runtime(path)


def test_model_and_key_files_are_spotted():
    for path in ("voice/.env", "assistant/models/a.onnx", "voice/x.wav"):
        assert candidate.FORBIDDEN.search(path)
    assert not candidate.FORBIDDEN.search("voice/.env.example")


def test_missing_voice_keys_stop_the_start_instead_of_changing_speaker():
    assert candidate.refusal(candidate.ROOT, OPENAI_API_KEY="offline-unused").startswith("REFUSED")


def test_short_soak():
    run = subprocess.run([sys.executable, str(LAB / "candidate.py"), "soak", "--turns", "10"], capture_output=True, text=True)
    assert '"every_turn_right": true' in run.stdout and '"sockets_closed": true' in run.stdout, run.stderr[-500:]
