"""voice/ and assistant/ are deployed separately. Any mix of versions must be refused with a message that says what to do."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
OVERLAY, VOICE = "runtime/r1_assistant/voice.py", "hb_voice/__init__.py"
# what install_assistant.sh check runs in the voice venv
CHECK = ("from hb_voice.vision_tools import VisionToolController; c=VisionToolController(network_interface='lo'); "
         "assert 'approach_object' in {t.name for t in c.tools}; print('loaded')")


def change(path, old, new):
    text = path.read_text()
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new))


@pytest.mark.parametrize("mix", ["same", "old_voice", "old_overlay", "newer_overlay"])
def test_only_matching_versions_load(tmp_path, mix):
    assistant, voice = tmp_path / "assistant", tmp_path / "voice"
    for name in ("overlay", "runtime"):
        shutil.copytree(ROOT / "assistant" / name, assistant / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "voice/hb_voice", voice / "hb_voice", ignore=shutil.ignore_patterns("__pycache__"))
    if mix == "old_voice":  # from before the version existed
        change(voice / VOICE, "ASSISTANT_INTERFACE = 3\n", "")
        change(voice / "hb_voice/vision_tools.py", "from . import ASSISTANT_INTERFACE\n", "ASSISTANT_INTERFACE = True\n")
    elif mix == "old_overlay":  # installs without asking and leaves True
        change(assistant / OVERLAY, "None)) != VOICE_INTERFACE:", "None)) is Ellipsis:")
        change(assistant / OVERLAY, "_r1_assistant_installed = VOICE_INTERFACE", "_r1_assistant_installed = True")
    elif mix == "newer_overlay":
        change(assistant / OVERLAY, "\nVOICE_INTERFACE = 3\n", "\nVOICE_INTERFACE = 4\n")
    env = dict(os.environ, R1_ASSISTANT_VOICE="1", R1_P5_VOICE_ENABLED="0", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(map(str, (assistant / "overlay", assistant / "runtime", voice))))
    done = subprocess.run([sys.executable, "-c", CHECK], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=120)
    if mix == "same":
        assert done.returncode == 0 and "loaded" in done.stdout, done.stderr[-2000:]
        return
    assert done.returncode != 0 and "loaded" not in done.stdout
    assert "install both from the same folder with ./hb_new.sh (docs/deploy.md)" in done.stderr
