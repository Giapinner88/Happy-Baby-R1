"""Benches and lab parts of KB002. The dialogue core itself is product code in voice/hb_voice/kb002.

Its modules keep their old names here, as the same objects, so that `from hybrid import v3` and `hybrid.v3` are one module.
"""
import importlib
from pathlib import Path
import sys

_VOICE = Path(__file__).resolve().parents[3] / "voice"
if str(_VOICE) not in sys.path:
    sys.path.insert(0, str(_VOICE))
for _path in sorted((_VOICE / "hb_voice/kb002").glob("*.py")):
    if _path.stem != "__init__":
        globals()[_path.stem] = sys.modules[f"{__name__}.{_path.stem}"] = importlib.import_module(f"hb_voice.kb002.{_path.stem}")
