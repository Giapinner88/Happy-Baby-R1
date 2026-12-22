"""Robot Hanh Phuc R1 headless voice runtime."""

from .config import VoiceConfig, VoiceConfigError

# What r1_assistant.voice (the assistant overlay) patches and calls in this package. Raise it together with
# VOICE_INTERFACE there whenever that changes; a mismatch is refused, because the two are deployed separately.
ASSISTANT_INTERFACE = 2

__all__ = ["VoiceConfig", "VoiceConfigError"]
