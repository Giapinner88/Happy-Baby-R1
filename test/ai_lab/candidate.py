"""C01-C05: check the conversation candidate against the develop code it would replace. Lab only, no robot, no network.

  python candidate.py check BASE_TREE           source, imports, settings, dependencies, going back
  python candidate.py soak [--turns 100]        whole voice chain with fake provider sockets, memory and handles

BASE_TREE is a clean worktree of the develop commit. Exit code 1 when a check fails.
"""
import argparse
import asyncio
import gc
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = ("voice", "integration", "assistant", "object_search", "voice_presets", "teleop")  # what hb_new.sh copies
SECRET_FIELDS = ("api_key", "elevenlabs_api_key", "elevenlabs_voice_id")
DEPENDENCY_FILES = ("voice/pyproject.toml", "voice/uv.lock")
KEYS = {"OPENAI_API_KEY": "offline-unused", "ELEVENLABS_API_KEY": "offline-unused", "ELEVENLABS_VOICE_ID": "offline-unused"}
FORBIDDEN = re.compile(r"(^|/)\.env$|\.(pt|pth|onnx|gguf|safetensors|wav|mp3|flac|pcm|jpe?g)$")


def git(tree, *args):
    return subprocess.run(["git", "-C", str(tree), *args], check=True, capture_output=True, text=True).stdout


def is_runtime(path):
    """The deploy script's own idea: tests, docs and Markdown need no restart."""
    return path.split("/")[0] in PAYLOAD and not re.search(r"(^|/)(tests?|docs)/|\.md$", path)


def python(tree, code, **env):
    """Run code against one tree's voice package only."""
    clean = {k: v for k, v in os.environ.items() if k not in KEYS and k != "HB_TTS_STRICT"}
    clean.update(PYTHONPATH=str(Path(tree) / "voice"), PYTHONDONTWRITEBYTECODE="1", **env)
    with tempfile.TemporaryDirectory() as empty:
        return subprocess.run([sys.executable, "-c", code], cwd=empty, env=clean, capture_output=True, text=True, timeout=60)


def settings(tree, tuning):
    code = ("import dataclasses, json; from hb_voice.config import VoiceConfig\n"
            f"print(json.dumps(dataclasses.asdict(VoiceConfig.load({str(tuning)!r})), default=str))")
    run = python(tree, code, **KEYS)
    if run.returncode:
        raise RuntimeError(run.stderr.strip().splitlines()[-1])
    return {k: v.replace(str(tree), "") if isinstance(v, str) else v
            for k, v in json.loads(run.stdout.splitlines()[-1]).items() if k not in SECRET_FIELDS}


def refusal(tree, **env):
    """What a start with these keys gives: REFUSED and the reason, or the voice. ElevenLabs is selected unless the caller brings settings."""
    if "VOICE_TUNING_PATH" not in env:
        import live_voice as lv
        with lv.tuning_file(lv.elevenlabs_tuning(tree)) as path:
            return refusal(tree, VOICE_TUNING_PATH=str(path), **env)
    run = python(tree, "from hb_voice.config import VoiceConfig, VoiceConfigError\ntry:\n    print(VoiceConfig.load().tts_provider)\n"
                       "except VoiceConfigError as e:\n    print('REFUSED', e)", **env)
    return run.stdout.strip().splitlines()[-1]


def check(base):
    old, new = "voice/config/tuning.yaml", "voice/config/tuning.yaml"
    changed = [p for p in git(ROOT, "diff", "--name-only", git(base, "rev-parse", "HEAD").strip()).split() if is_runtime(p)]
    tracked = [p for p in git(ROOT, "ls-files", *PAYLOAD).split("\n") if p]
    lab = [p for p in tracked if is_runtime(p) and Path(ROOT / p).suffix in (".py", ".sh", ".yaml", ".toml", ".json", ".in")
           and (ROOT / p).is_file() and "ai_lab" in (ROOT / p).read_text(errors="ignore")]
    loaded = python(ROOT, "import sys, hb_voice.app\nprint([m.__file__ for m in list(sys.modules.values()) "
                          "if '/test/' in str(getattr(m, '__file__', '') or '')])", **KEYS)
    before, after = settings(base, base / old), settings(ROOT, ROOT / new)
    old_files = set(git(base, "ls-files", *PAYLOAD).split("\n"))
    out = {
        "base": git(base, "rev-parse", "HEAD").strip(), "candidate": git(ROOT, "rev-parse", "HEAD").strip(),
        "uncommitted": git(ROOT, "status", "--porcelain").splitlines(),
        "runtime_files": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest()[:16] if (ROOT / p).exists() else "deleted" for p in changed},
        "settings_changed": {k: [before.get(k, "absent"), after.get(k, "absent")] for k in sorted(before.keys() | after.keys())
                             if before.get(k, "absent") != after.get(k, "absent")},
        "missing_keys": {"base": refusal(base, OPENAI_API_KEY="offline-unused"), "candidate": refusal(ROOT, OPENAI_API_KEY="offline-unused")},
    }
    bad = Path(tempfile.mkdtemp()) / "tuning.yaml"
    bad.write_text((ROOT / new).read_text().replace('first_chunk: "sentence"', 'first_chunk: "word"'))
    wrong = refusal(ROOT, **KEYS, VOICE_TUNING_PATH=str(bad))
    bad.unlink(), bad.parent.rmdir()
    out["checks"] = {
        "app_imports": loaded.returncode == 0,
        "no_lab_code_in_payload": not lab and loaded.stdout.strip().endswith("[]"),
        "no_model_media_or_env_added": not [p for p in tracked if p not in old_files and FORBIDDEN.search(p)],
        "dependencies_unchanged": all((ROOT / p).read_bytes() == (base / p).read_bytes() for p in DEPENDENCY_FILES),
        "missing_voice_keys_refused": out["missing_keys"]["candidate"].startswith("REFUSED"),
        "wrong_setting_refused": wrong.startswith("REFUSED"),
        # Going back replaces code and settings; one of the two may arrive first.
        "old_code_reads_new_settings": settings(base, ROOT / new) == before,
        "new_code_reads_old_settings": settings(ROOT, base / old) == after,
    }
    return out


# ---------------------------------------------------------------- long run
def handles():
    return len(os.listdir("/proc/self/fd"))


def rss_mib():
    return int(re.search(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text())[1]) / 1024


async def _soak(turns):
    sys.path[:0] = [str(ROOT / "test/ai_lab"), str(ROOT / "test/ai_lab/tests")]
    import live_voice as lv
    import test_live_voice as fake
    import pipecat.services.elevenlabs.tts as eleven
    import pipecat.services.openai.realtime.llm as openai
    lv.logger.remove()
    state = type("S", (), {"openai": [], "eleven": [], "response_creates": 0, "b": fake.Behavior()})()

    async def open_openai(**_):
        state.openai.append(fake.FakeOpenAI(state.b, state))
        return state.openai[-1]

    async def open_eleven(*_, **__):
        state.eleven.append(fake.FakeEleven(state.b, state))
        return state.eleven[-1]

    openai.websocket_connect, eleven.websocket_connect = open_openai, open_eleven
    cfg = lv.build_config(KEYS, None)
    rc = lv.RunContext(cfg, lv.Caps(turns, 1e9, 10**9), pace=0, turn_timeout_s=10)
    pcm, rows, words = b"\x00\x20" * 4800, [], " ".join("".join(fake.REPLY).split())
    for i in range(turns):
        made, variant = state.response_creates, "sentence" if i % 2 == 0 else "clause"
        turn = await lv.run_live_turn(rc, (i, "tone", variant, i, False), pcm, False)
        spoken = " ".join(" ".join(t.strip() for t in state.eleven[-1].texts).split())
        rows.append({"ok": turn["status"] == "ok" and state.response_creates - made == 1 and spoken == words,
                     "closed": not state.eleven[-1].state_open and state.openai[-1].closed,
                     "fd": handles(), "tasks": len(asyncio.all_tasks())})
        state.openai.clear(), state.eleven.clear()
        del turn
        gc.collect()  # a finished session is one big cycle; without this RSS shows waste, not a leak
        rows[-1]["rss"] = rss_mib()
    third = max(1, turns // 3)

    def middle(rows_, key):
        return round(sorted(r[key] for r in rows_)[len(rows_) // 2], 1)

    out = {"turns": turns, "right": sum(r["ok"] for r in rows), "sockets_closed": sum(r["closed"] for r in rows)}
    out.update({k: [middle(rows[:third], k), middle(rows[third:2 * third], k), middle(rows[-third:], k)] for k in ("rss", "fd", "tasks")})
    out["checks"] = {"every_turn_right": out["right"] == turns, "sockets_closed": out["sockets_closed"] == turns,
                     "handles_flat": out["fd"][2] <= out["fd"][0], "tasks_flat": out["tasks"][2] <= out["tasks"][0],
                     "memory_flat": out["rss"][2] <= out["rss"][0] * 1.03}
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("command", choices=("check", "soak"))
    a.add_argument("base", nargs="?", type=Path)
    a.add_argument("--turns", type=int, default=100)
    args = a.parse_args()
    if args.command == "check" and not args.base:
        a.error("check needs BASE_TREE")
    started = time.monotonic()
    out = check(args.base.resolve()) if args.command == "check" else asyncio.run(_soak(args.turns))
    out["seconds"] = round(time.monotonic() - started, 1)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    sys.exit(0 if all(out["checks"].values()) else 1)


if __name__ == "__main__":
    main()
