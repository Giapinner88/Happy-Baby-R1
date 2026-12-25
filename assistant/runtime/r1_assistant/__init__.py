"""Project-owned integration; HB remains the sole LowCmd writer."""
from pathlib import Path
import sys

# The assistant service, the simulation and the voice take the robot's own sentences from one file, hb_voice/sayings.py. HB_new keeps voice/
# beside assistant/, and the service is started without it on its path. At the end, so that nothing of this package is hidden.
_VOICE = str(Path(__file__).resolve().parents[3] / "voice")
if _VOICE not in sys.path:
    sys.path.append(_VOICE)

__version__ = "0.1.0"
