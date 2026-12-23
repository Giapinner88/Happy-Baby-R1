"""Explicit robot paths and bounded task settings; no implicit motor authority."""
import json
import math
from pathlib import Path

GESTURES = ("wave", "heart", "handshake", "cool_pose", "determined", "give_gift")


def load(path):
    config = json.loads(Path(path).read_text())
    if config.get("schema") != "r1_assistant.v1":
        raise ValueError("unsupported assistant configuration")
    if config.get("mode") not in ("shadow", "execute"):
        raise ValueError("mode must be shadow or execute")
    if config.get("host") != "127.0.0.1":
        raise ValueError("assistant must bind robot loopback")
    if type(config.get("port")) is not int or not 1024 <= config["port"] <= 65535:
        raise ValueError("invalid port")
    for name in ("task_timeout_s", "poll_s", "camera_lease_s"):
        value = config.get(name)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("invalid " + name)
    if config["task_timeout_s"] > 300 or not .02 <= config["poll_s"] <= 1:
        raise ValueError("invalid task timing")
    for name in ("runs_dir", "instance_lock", "camera_lock", "gesture_socket",
                 "hb_root", "app_root", "approach_config", "search_python",
                 "approach_python", "unitree_sdk_python_root", "unitree_python_site"):
        if not isinstance(config.get(name), str) or not Path(config[name]).is_absolute():
            raise ValueError("absolute path required: " + name)
    search = config.get("search")
    if search is not None:
        if not isinstance(search, dict):
            raise ValueError("invalid search")
        if type(search.get("worker_count", 2)) is not int or search.get("worker_count", 2) not in (1, 2):
            raise ValueError("invalid search.worker_count")
        for name, default, low, high in (("worker_ready_timeout_s", 10, 1, 30), ("worker_view_timeout_s", 120, 5, 120)):
            value = search.get(name, default)
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError("invalid search." + name)
        if "front_gate_enabled" in search and type(search["front_gate_enabled"]) is not bool:
            raise ValueError("invalid search.front_gate_enabled")
        if "front_gate_config" in search and (not isinstance(search["front_gate_config"], str) or not Path(search["front_gate_config"]).is_absolute()):
            raise ValueError("absolute path required: search.front_gate_config")
    for name in ("model_routing_config", "tts_voice_config"):
        if name in config and (not isinstance(config[name], str) or not Path(config[name]).is_absolute()):
            raise ValueError("absolute path required: " + name)
    return config


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    durable_write(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def durable_write(path, text):
    """Write via temp file + fsync + rename + directory fsync, so a power cut leaves the old or the new file,
    never a zero-length one (seen 2026-11-21 12:51: units, enabled marker and voice drop-in were empty after a reset)."""
    import os
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    directory = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
