#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HB_ROOT="${HB_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
VOICE_DIR="$HB_ROOT/voice"
PYTHON="$VOICE_DIR/.venv/bin/python"

if [[ -r /etc/hb/stack.env ]]; then
    set -a
    # shellcheck disable=SC1091
    source /etc/hb/stack.env
    set +a
fi
export HB_ROOT
# One approved voice: stops the assistant overlay from switching to the OpenAI voice when
# the ElevenLabs keys are missing. Not overridable from stack.env.
export HB_TTS_STRICT=1
# Load the optional search tool from the same canonical HB deploy tree.
OBJECT_SEARCH_OVERLAY="${HB_OBJECT_SEARCH_ROOT:-$HB_ROOT/object_search}/experiments/r1_object_grounding/p5_voice_search/voice_overlay"
ASSISTANT_DIR="${HB_ASSISTANT_ROOT:-$HB_ROOT/assistant}"
if [[ -f "$ASSISTANT_DIR/overlay/sitecustomize.py" && -f /etc/hb/assistant_enabled ]]; then
    # Unified voice tasks (find/face/approach, consent gate) served by hb_assistant; replaces the
    # object_search overlay and hb_local_approach tools. See integration/scripts/install_assistant.sh.
    export R1_ASSISTANT_VOICE=1 R1_P5_VOICE_ENABLED=0 R1_ASSISTANT_PORT=5595
    export R1_ASSISTANT_CAMERA_LOCK=/run/hb-approach/camera.lock
    # Hands-free turn taking and Qwen from assistant/config/model_routing.json; a value in stack.env wins (HB_TURN_STRUCTURE=s0: the old way).
    TURN_ENV="$("$PYTHON" "$ASSISTANT_DIR/runtime/r1_assistant/profile.py" voice)"
    while IFS='=' read -r name value; do [[ -n "${!name:-}" ]] || export "$name=$value"; done <<<"$TURN_ENV"
    export HB_YOLOE_WORDS="$ASSISTANT_DIR/models/yoloe26m"   # the robot counts fingers itself, see docs/voice.md
    export PYTHONPATH="$ASSISTANT_DIR/overlay:$ASSISTANT_DIR/runtime:$VOICE_DIR${PYTHONPATH:+:$PYTHONPATH}"
elif [[ -f "$OBJECT_SEARCH_OVERLAY/sitecustomize.py" && -f /etc/hb/object_search_enabled ]]; then
    export R1_P5_VOICE_ENABLED=1 R1_P5_PORT=5591
    export PYTHONPATH="$OBJECT_SEARCH_OVERLAY:$VOICE_DIR${PYTHONPATH:+:$PYTHONPATH}"
fi
# How the robot speaks and hears: /etc/hb/giong_noi.conf, a copy of voice/config/giong_noi.conf. The file wins; without it stack.env, then the defaults.
while IFS='=' read -r name value; do [[ -z "$name" ]] || export "$name=$value"; done < <("$PYTHON" "$VOICE_DIR/hb_voice/settings.py" env || true)
# KB002 and speaking over the robot need the assistant.
[[ "${R1_ASSISTANT_VOICE:-}" == 1 ]] || export HB_DIALOGUE=openai HB_BARGE_IN=0
cd "$VOICE_DIR"
exec "$PYTHON" -m hb_voice
