"""What a run was made with (T002) and whether the exported files still match their recorded hashes (T004).

    inventory.py [--models DIR]        prints JSON; exit 1 when a recorded hash differs

It names no host, no user and no path outside the checkout, and it reads no key: the output can go into Git.
"""
import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGES = ("mediapipe", "numpy", "onnxruntime", "openai", "opencv-contrib-python", "pipecat-ai", "pytest", "websockets")
PROMPTS = ("voice/config/prompt.txt", "test/ai_lab/rag002/system.txt", "voice/hb_voice/kb002/knowledge/system.txt")


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def differences(root=ROOT):
    """Files whose content no longer has the hash written in the two manifests."""
    out = []
    for manifest, base, key in (("assistant/EXPORT.json", "assistant", "files_sha256"), ("test/ai_lab/vla/contract.json", "", "source_sha256")):
        for name, want in json.loads((root / manifest).read_text(encoding="utf-8"))[key].items():
            path = root / base / name
            got = digest(path) if path.is_file() else "missing"
            if got != want:
                out.append({"manifest": manifest, "file": name, "problem": "missing" if got == "missing" else "changed"})
    return out


def gpus():
    try:
        run = subprocess.run(["nvidia-smi", "--query-gpu=index,name,driver_version", "--format=csv,noheader"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return run.stdout.strip().splitlines() if run.returncode == 0 else []


def inventory(models=None):
    versions = {}
    for name in PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    model = re.search(r"model:\s*[\"']?([\w.\-]+)", (ROOT / "voice/config/tuning.yaml").read_text(encoding="utf-8"))
    return {"sha": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain")), "python": platform.python_version(),
            "machine": platform.machine(), "packages": versions, "realtime_model": model and model.group(1), "gpus": gpus(),
            "prompts": {p: digest(ROOT / p)[:16] for p in PROMPTS if (ROOT / p).is_file()},
            "models": {p.name: digest(p)[:16] for p in sorted(Path(models).rglob("*")) if p.suffix in (".onnx", ".gguf")} if models else {},
            "export_differences": differences()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--models")
    result = inventory(parser.parse_args().models)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    sys.exit(bool(result["export_differences"]))
