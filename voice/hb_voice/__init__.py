"""Robot Hanh Phuc R1 headless voice runtime.

Nothing is imported here: the assistant service reads hb_voice.sayings with a Python that has neither yaml nor Pipecat."""

# What r1_assistant.voice (the assistant overlay) patches and calls in this package. Raise it together with
# VOICE_INTERFACE there whenever that changes; a mismatch is refused, because the two are deployed separately.
ASSISTANT_INTERFACE = 3
