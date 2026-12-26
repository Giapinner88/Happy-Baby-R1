"""tts.provider=elevenlabs requires its keys; the OpenAI voice is only used when selected explicitly."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hb_voice.config import DEFAULT_TUNING_PATH, VoiceConfig, VoiceConfigError


def tuning_with(provider):
    text = Path(DEFAULT_TUNING_PATH).read_text(encoding="utf-8")
    lines = text.replace("\ntts:\n", '\ntts:\n  provider: "%s"\n' % provider, 1).splitlines()
    handle = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
    handle.write("\n".join(lines) + "\n")
    handle.close()
    return handle.name


class TtsFallbackTests(unittest.TestCase):
    def setUp(self):
        self.path = tuning_with("elevenlabs")
        self.addCleanup(os.unlink, self.path)
        env_patch = patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-tts-fallback"})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_missing_keys_are_an_error_not_another_voice(self):
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "ELEVENLABS_VOICE_ID": "", "HB_TTS_STRICT": ""}):
            with self.assertRaises(VoiceConfigError):
                VoiceConfig.load(self.path)
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "your-elevenlabs-api-key-here", "ELEVENLABS_VOICE_ID": "v" * 20}):
            with self.assertRaises(VoiceConfigError):
                VoiceConfig.load(self.path)
        explicit = tuning_with("openai")
        self.addCleanup(os.unlink, explicit)
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "ELEVENLABS_VOICE_ID": ""}):
            self.assertEqual(VoiceConfig.load(explicit).tts_provider, "openai")

    def test_keys_present_use_elevenlabs(self):
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "k" * 32, "ELEVENLABS_VOICE_ID": "v" * 20}):
            config = VoiceConfig.load(self.path)
        self.assertEqual(config.tts_provider, "elevenlabs")
        self.assertEqual(config.elevenlabs_voice_id, "v" * 20)

    def test_strict_mode_still_fails_without_keys(self):
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "ELEVENLABS_VOICE_ID": "", "HB_TTS_STRICT": "1"}):
            with self.assertRaises(VoiceConfigError):
                VoiceConfig.load(self.path)

    def test_repository_default_selects_the_openai_reader_with_or_without_elevenlabs_keys(self):
        for key, voice in (("k" * 32, "v" * 20), ("", "")):
            with patch.dict(os.environ, {"ELEVENLABS_API_KEY": key, "ELEVENLABS_VOICE_ID": voice}):
                self.assertEqual(VoiceConfig.load().tts_provider, "openai_reader")


if __name__ == "__main__":
    unittest.main()
