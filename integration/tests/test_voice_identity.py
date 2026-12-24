"""One approved ElevenLabs voice: no code path may pick another speaker by itself (D02, D12)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime")]

from hb_voice.config import VoiceConfig, VoiceConfigError  # noqa: E402
from hb_voice.tts import ResilientElevenLabsTTSService  # noqa: E402
from r1_assistant.voice import install_tts_fallback  # noqa: E402

BASE = {"OPENAI_API_KEY": "sk-test-only", "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0"}


def launched_environment(**extra):
    """Run the real launcher with a fake interpreter that only prints its environment."""
    with tempfile.TemporaryDirectory() as directory:
        python = Path(directory) / "voice/.venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\nexec env\n")
        python.chmod(0o755)
        output = subprocess.run(["bash", str(ROOT / "integration/scripts/run_voice.sh")], check=True, text=True,
                                capture_output=True, env={"PATH": os.environ["PATH"], "HB_ROOT": directory, **extra}).stdout
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


class VoiceIdentityTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):        # the clone voice, whichever voice the checked-in tuning selects now
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tuning = Path(folder.name) / "tuning.yaml"
        self.tuning.write_text((ROOT / "voice/config/tuning.yaml").read_text(encoding="utf-8").replace(
            'provider: "openai_reader"', 'provider: "elevenlabs"', 1), encoding="utf-8")

    def test_missing_or_placeholder_credentials_never_select_another_voice(self):
        for keys in ({}, {"ELEVENLABS_API_KEY": "k"}, {"ELEVENLABS_VOICE_ID": "v"},
                     {"ELEVENLABS_API_KEY": "your-elevenlabs-api-key-here", "ELEVENLABS_VOICE_ID": "v"}):
            for strict in ({}, {"HB_TTS_STRICT": "0"}, {"HB_TTS_STRICT": "1"}):
                with self.subTest(keys=keys, strict=strict), patch.dict(os.environ, {**BASE, **keys, **strict}, clear=True):
                    with self.assertRaisesRegex(VoiceConfigError, "ELEVENLABS_"):
                        VoiceConfig.load(self.tuning)

    def test_launcher_disables_the_overlay_fallback_even_if_configured_off(self):
        self.assertEqual("1", launched_environment()["HB_TTS_STRICT"])
        self.assertEqual("1", launched_environment(HB_TTS_STRICT="0")["HB_TTS_STRICT"])

    def test_overlay_under_the_launcher_environment_does_not_switch_voice(self):
        original = vars(VoiceConfig)["load"]
        try:
            with patch.dict(os.environ, {**BASE, "HB_TTS_STRICT": launched_environment()["HB_TTS_STRICT"]}, clear=True):
                install_tts_fallback()
                with self.assertRaisesRegex(VoiceConfigError, "ELEVENLABS_"):
                    VoiceConfig.load(self.tuning)
        finally:
            VoiceConfig.load = original
            if "_r1_tts_fallback" in vars(VoiceConfig):
                del VoiceConfig._r1_tts_fallback

    async def test_voice_cannot_change_while_running(self):
        tts = ResilientElevenLabsTTSService(
            api_key="test", settings=ResilientElevenLabsTTSService.Settings(voice="approved"))
        tts._disconnect, tts._connect = AsyncMock(), AsyncMock()
        self.assertEqual({}, await tts._update_settings(ResilientElevenLabsTTSService.Settings(voice="other")))
        self.assertEqual("approved", tts._settings.voice)
        tts._connect.assert_not_awaited()
        changed = await tts._update_settings(ResilientElevenLabsTTSService.Settings(speed=1.1))
        self.assertIn("speed", changed)


if __name__ == "__main__":
    unittest.main()
