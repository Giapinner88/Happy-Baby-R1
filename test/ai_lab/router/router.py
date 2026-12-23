"""The router is product code in voice/hb_voice/kb002; `import router` gives that module."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "voice"))
from hb_voice.kb002 import router as _router  # noqa: E402

sys.modules[__name__] = _router
