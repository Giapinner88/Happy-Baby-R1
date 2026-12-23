"""Single-source-of-truth loaders for model routing (OpenAI/Qwen) and robot TTS voice."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
from typing import Any

MODEL_MODES = ("qwen_only", "openai_only", "qwen_fallback", "openai_fallback")
TTS_PROVIDERS = ("elevenlabs", "openai", "openai_reader")
OPENAI_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
TURN_STRUCTURES = ("s0", "s1", "s2", "s3")
FRONT_GATE_BACKENDS = ("auto", "qwen", "openai", "none")

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _check_num(val: Any, name: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not lo <= val <= hi:
        raise ValueError(f"{name} must be a finite number in [{lo}, {hi}], got {val!r}")
    return float(val)


def _check_int(val: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or type(val) is not int or not lo <= val <= hi:
        raise ValueError(f"{name} must be an int in [{lo}, {hi}], got {val!r}")
    return val


def resolve_model_order(mode: str) -> tuple[str, ...]:
    """Return ordered list of LLM/VLM backends ('local' for Qwen, 'cloud' for OpenAI)."""
    if mode == "qwen_only":
        return ("local",)
    if mode == "openai_only":
        return ("cloud",)
    if mode == "qwen_fallback":
        return ("cloud", "local")
    if mode == "openai_fallback":
        return ("local", "cloud")
    raise ValueError(f"unsupported model routing mode: {mode!r}; expected one of {MODEL_MODES}")


def load_model_routing(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_CONFIG_DIR / "model_routing.json"
    raw = json.loads(target.read_text(encoding="utf-8"))
    if raw.get("schema") != "hb_model_routing.v1":
        raise ValueError("unsupported model_routing schema")
    mode = raw.get("mode")
    if mode not in MODEL_MODES:
        raise ValueError(f"model_routing.mode must be one of {MODEL_MODES}, got {mode!r}")
    qwen = raw.get("qwen") or {}
    openai = raw.get("openai") or {}
    if not isinstance(qwen, dict) or not isinstance(openai, dict):
        raise ValueError("model_routing.qwen and .openai must be objects")
    if not isinstance(qwen.get("model"), str) or not qwen["model"].strip():
        raise ValueError("model_routing.qwen.model required")
    if not isinstance(qwen.get("url"), str) or not qwen["url"].startswith(("http://", "https://")):
        raise ValueError("model_routing.qwen.url must be http(s)")
    _check_int(qwen.get("ctx", 2048), "qwen.ctx", 512, 32768)
    _check_int(qwen.get("n_parallel", 1), "qwen.n_parallel", 1, 8)
    _check_int(qwen.get("gpu_layers", 99), "qwen.gpu_layers", 0, 200)
    _check_num(qwen.get("timeout_s", 20.0), "qwen.timeout_s", 0.5, 120.0)
    if not isinstance(openai.get("model"), str) or not openai["model"].strip():
        raise ValueError("model_routing.openai.model required")
    _check_num(openai.get("timeout_s", 12.0), "openai.timeout_s", 0.5, 120.0)
    if not isinstance(openai.get("dialogue_model", "gpt-6-luna"), str) or not openai.get("dialogue_model", "gpt-6-luna").strip():
        raise ValueError("model_routing.openai.dialogue_model must be a model name")
    if openai.get("dialogue_effort", "none") not in ("none", "low", "medium", "high"):
        raise ValueError("model_routing.openai.dialogue_effort must be none, low, medium or high")
    fg_backend = raw.get("front_gate_backend", "auto")
    if fg_backend not in FRONT_GATE_BACKENDS:
        raise ValueError(f"front_gate_backend must be one of {FRONT_GATE_BACKENDS}, got {fg_backend!r}")
    if fg_backend == "auto":
        fg_resolved = "openai" if mode in ("openai_only", "qwen_fallback") else "qwen"
    else:
        fg_resolved = fg_backend
    tt = raw.get("turn_taking") or {}
    struct = tt.get("structure", "s0")
    if struct not in TURN_STRUCTURES:
        raise ValueError(f"turn_taking.structure must be one of {TURN_STRUCTURES}, got {struct!r}")
    barge_in = tt.get("barge_in", False)
    if type(barge_in) is not bool:
        raise ValueError("turn_taking.barge_in must be bool")
    if raw.get("dialogue", "openai") not in ("kb002", "openai"):
        raise ValueError("model_routing.dialogue must be 'kb002' or 'openai'")
    order = resolve_model_order(mode)
    return {
        **raw,
        "resolved_order": order,
        "primary": order[0],
        "fallback": order[1] if len(order) > 1 else None,
        "resolved_front_gate_backend": fg_resolved,
    }


def load_tts_voice(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_CONFIG_DIR / "tts_voice.json"
    raw = json.loads(target.read_text(encoding="utf-8"))
    if raw.get("schema") != "hb_tts_voice.v1":
        raise ValueError("unsupported tts_voice schema")
    provider = raw.get("provider")
    if provider not in TTS_PROVIDERS:
        raise ValueError(f"tts_voice.provider must be one of {TTS_PROVIDERS}, got {provider!r}")
    if raw.get("language") != "vi":
        raise ValueError("tts_voice.language must be 'vi'")
    if type(raw.get("normalize_vi", True)) is not bool:
        raise ValueError("tts_voice.normalize_vi must be bool")
    _check_int(raw.get("response_volume_percent", 100), "response_volume_percent", 0, 100)
    _check_num(raw.get("response_gain", 1.0), "response_gain", 0.0, 2.0)
    el = raw.get("elevenlabs") or {}
    oa = raw.get("openai") or {}
    if not isinstance(el, dict) or not isinstance(oa, dict):
        raise ValueError("tts_voice.elevenlabs and .openai must be objects")
    if not isinstance(el.get("model"), str) or not el["model"].strip():
        raise ValueError("tts_voice.elevenlabs.model required")
    _check_num(el.get("stability", 0.75), "elevenlabs.stability", 0.0, 1.0)
    _check_num(el.get("similarity_boost", 0.85), "elevenlabs.similarity_boost", 0.0, 1.0)
    _check_num(el.get("speed", 1.05), "elevenlabs.speed", 0.7, 1.2)
    if type(el.get("use_speaker_boost", True)) is not bool:
        raise ValueError("elevenlabs.use_speaker_boost must be bool")
    if el.get("first_chunk", "sentence") not in ("sentence", "clause"):
        raise ValueError("elevenlabs.first_chunk must be 'sentence' or 'clause'")
    if oa.get("voice") not in OPENAI_VOICES:
        raise ValueError(f"tts_voice.openai.voice must be one of {OPENAI_VOICES}, got {oa.get('voice')!r}")
    _check_num(oa.get("speed", 1.05), "openai.speed", 0.25, 1.5)
    reader = raw.get("openai_reader") or {}
    if not isinstance(reader, dict):
        raise ValueError("tts_voice.openai_reader must be an object")
    if reader.get("voice", "marin") not in OPENAI_VOICES:
        raise ValueError(f"tts_voice.openai_reader.voice must be one of {OPENAI_VOICES}, got {reader.get('voice')!r}")
    model = reader.get("model", "gpt-realtime-2.1-mini")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("tts_voice.openai_reader.model must be a name")
    if type(reader.get("fallback", True)) is not bool:
        raise ValueError("tts_voice.openai_reader.fallback must be bool")
    return raw


def build_runtime_env(
    routing_path: str | Path | None = None,
    tts_path: str | Path | None = None,
) -> dict[str, str]:
    """Export unified environment variables consumed by voice/, p4_search/, and hybrid/."""
    r_path = Path(routing_path) if routing_path else DEFAULT_CONFIG_DIR / "model_routing.json"
    t_path = Path(tts_path) if tts_path else DEFAULT_CONFIG_DIR / "tts_voice.json"
    routing = load_model_routing(r_path)
    tts = load_tts_voice(t_path)
    tt = routing.get("turn_taking") or {}
    env = {
        "HB_MODEL_ROUTING_CONFIG": str(r_path.resolve()),
        "HB_MODEL_MODE": routing["mode"],
        "HB_QWEN_MODEL": routing["qwen"]["model"],
        "HB_QWEN_URL": routing["qwen"]["url"],
        "HB_DIALOGUE": routing.get("dialogue", "openai"),
        "HB_TALK_MODEL": routing["openai"].get("dialogue_model", "gpt-6-luna"),
        "HB_TALK_EFFORT": routing["openai"].get("dialogue_effort", "none"),
        "HB_TTS_CONFIG": str(t_path.resolve()),
        "HB_TTS_NORMALIZE_VI": "1" if tts.get("normalize_vi", True) else "0",
        "HB_TURN_STRUCTURE": tt.get("structure", "s0"),
        "HB_BARGE_IN": "1" if tt.get("barge_in", False) else "0",
    }
    if tt.get("turn_model"):
        # "none" switches the model off; a relative path starts at assistant/.
        env["HB_TURN_MODEL"] = "none" if tt["turn_model"] == "none" else str(DEFAULT_CONFIG_DIR.parent / tt["turn_model"])
    return env


if __name__ == "__main__" and sys.argv[1:] == ["voice"]:  # for run_voice.sh; sound and voice stay in voice/config/tuning.yaml
    for name, value in build_runtime_env().items():
        if name in ("HB_TURN_STRUCTURE", "HB_BARGE_IN", "HB_TURN_MODEL", "HB_DIALOGUE", "HB_QWEN_URL",
                    "HB_MODEL_MODE", "HB_TALK_MODEL", "HB_TALK_EFFORT"):
            print(f"{name}={value}")
elif __name__ == "__main__":
    print(json.dumps(build_runtime_env(), ensure_ascii=False, indent=2))
