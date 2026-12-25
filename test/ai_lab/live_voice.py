"""Measure the REAL cloud voice path (OpenAI Realtime -> ElevenLabs) once the owner supplies keys.

Drives the product classes in a real pipecat pipeline: ServerTurnRealtimeLLMService, the app's
session properties and TTS factory, GestureTurnGuardProcessor and LLMUserAggregator. WAV questions
are fed as 24 kHz mono PCM paced in real time. No microphone, speaker, camera, robot tool or DDS.

Modes: ptt (push-to-talk turn), hands-free (semantic VAD + trailing silence), tts-ab (TTS only,
identical replayed text to `sentence` and `clause`). Nothing here has run against a provider yet.
Costs stay null; usage is reported in units. Exit: 0 ok, 2 usage/input, 3 missing key,
4 env-file, 5 stopped by a cap, 7 internal error.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass, field, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "voice"))

RATE = 24000
CHUNK_S = 0.02
CHUNK_BYTES = int(RATE * CHUNK_S) * 2
VARIANTS = ("sentence", "clause")
SECRET_NAMES = ("OPENAI_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID")
PLACEHOLDERS = {"sk-your-openai-key-here", "your-elevenlabs-api-key-here", "your-elevenlabs-voice-id-here"}
DEFAULT_OUT = Path.home() / "workspace/hb-assets/benchmarks/V06"
METRICS = ("commit_ms", "final_transcript_ms", "first_model_text_ms", "first_tts_text_ms", "first_pcm_ms",
           "gather_ms", "tts_ms")
REPLAY_TEXTS = (
    "Chào bạn, mình là robot Hạnh Phúc, rất vui được gặp bạn!",
    "Mình thấy một quả bóng màu đỏ, nằm ngay cạnh chân bàn. Bạn muốn chơi không?",
    "Con voi là loài vật rất to, có cái vòi dài để uống nước và hái lá cây.",
    "Hai cộng ba bằng năm. Bạn tính giỏi lắm!",
)
EXIT = {"ok": 0, "usage": 2, "missing_key": 3, "env_file": 4, "cap": 5, "internal": 7}


class RunnerError(Exception):
    def __init__(self, kind: str, detail: str = "", exit_key: str = "usage"):
        super().__init__(kind)
        self.kind, self.detail, self.exit_code = kind, detail, EXIT[exit_key]

    def line(self) -> str:
        return f"error: {self.kind}" + (f" {self.detail}" if self.detail else "")


# ---------------------------------------------------------------- statistics

def percentile(values, p):
    """Rank method of 03_BENCHMARK_PROTOCOL: index ceil(p*n), counted from 1."""
    ordered = sorted(values)
    return ordered[max(1, math.ceil(p * len(ordered))) - 1] if ordered else None


def summarize(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0, "p50": None, "p95": None, "min": None, "max": None}
    return {"n": len(values), "p50": round(statistics.median(values), 1),
            "p95": round(percentile(values, 0.95), 1), "min": round(min(values), 1),
            "max": round(max(values), 1)}


def derive_metrics(marks: dict, origin: str):
    """ms from `origin`; a missing marker or a negative interval is null, never 0."""
    out, anomalies = {}, []

    def delta(name, later, earlier):
        a, b = marks.get(later), marks.get(earlier)
        if a is None or b is None:
            out[name] = None
        elif a < b:
            out[name], _ = None, anomalies.append("negative:" + name)
        else:
            out[name] = round((a - b) / 1e6, 1)

    for name, later in (("commit_ms", "commit"), ("final_transcript_ms", "final_transcript"),
                        ("first_model_text_ms", "first_model_text"), ("first_tts_text_ms", "first_tts_text"),
                        ("first_pcm_ms", "first_pcm")):
        delta(name, later, origin)
    delta("gather_ms", "first_tts_text", "first_model_text")
    delta("tts_ms", "first_pcm", "first_tts_text")
    return out, anomalies


def summarize_turns(turns):
    """Statistics over non-warmup turns. Failures stay in the denominator."""
    counted = [t for t in turns if not t["warmup"]]
    stats = {"scheduled": len(counted)}
    for key in ("attempted", "ok", "timeout", "error", "no_audio", "cap", "not_attempted"):
        stats[key] = sum(1 for t in counted if t["status"] == key)
    stats["attempted"] = sum(1 for t in counted if t["status"] != "not_attempted")
    stats["interrupted"] = sum(1 for t in counted if t["interruptions"])
    stats["success_rate"] = round(stats["ok"] / len(counted), 3) if counted else None
    stats["metrics"] = {m: summarize([t["metrics"].get(m) for t in counted if t["status"] == "ok"])
                        for m in METRICS}
    return stats


def paired_deltas(turns):
    """clause minus sentence, per metric, over complete pairs of successful turns."""
    pairs = {}
    for t in turns:
        if not t["warmup"] and t["pair"] is not None:
            pairs.setdefault((t["case_id"], t["pair"]), {})[t["variant"]] = t
    complete = [p for p in pairs.values() if all(v in p and p[v]["status"] == "ok" for v in VARIANTS)]
    out = {"pairs_scheduled": len(pairs), "pairs_both_ok": len(complete), "delta": {}}
    for m in METRICS:
        d = [p["clause"]["metrics"][m] - p["sentence"]["metrics"][m] for p in complete
             if p["clause"]["metrics"].get(m) is not None and p["sentence"]["metrics"].get(m) is not None]
        out["delta"][m] = summarize(d)
    out["enough_pairs_for_claim"] = len(complete) >= 30
    return out


# ---------------------------------------------------------------- inputs

class Redactor:
    def __init__(self, secrets=()):
        self.secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def scrub(self, text) -> str:
        text = str(text)
        for secret in self.secrets:
            text = text.replace(secret, "[redacted]")
        return re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "[redacted]", text)


def read_env_file(path: Path, names=SECRET_NAMES) -> dict:
    """Only allow-listed names are returned; the file must be mode 600."""
    try:
        info = path.stat()
    except OSError:
        raise RunnerError("ENV_FILE_UNREADABLE", exit_key="env_file") from None
    if info.st_mode & 0o777 != 0o600:
        raise RunnerError("ENV_FILE_MODE", f"mode={info.st_mode & 0o777:o} required=600", "env_file")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key in names and value and value not in PLACEHOLDERS:
            values[key] = value
    return values


def require_keys(values: dict, needed) -> None:
    missing = [n for n in needed if n not in values]
    if missing:
        raise RunnerError("MISSING_KEY", "names=" + ",".join(missing), "missing_key")


def inside_git(path: Path) -> bool:
    return any((p / ".git").exists() for p in (path.resolve(), *path.resolve().parents))


def load_wav(path: Path) -> bytes:
    """24 kHz mono 16-bit PCM from any PCM16 WAV."""
    import numpy as np
    import soxr
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise RunnerError("WAV_NOT_16BIT", path.name)
        rate, channels, raw = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    samples = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        samples = samples[: len(samples) // channels * channels].reshape(-1, channels).mean(axis=1)
    if rate != RATE:
        samples = soxr.resample(samples.astype("float32"), rate, RATE)
    return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()


def load_manifest(audio_dir: Path, manifest: Path) -> list[dict]:
    """JSON {"items": [...]} or JSONL; each item has id, wav (relative) and optional sha256.

    The FLEURS subset.json is accepted as is (file/sentence_id); its reference text is never read."""
    try:
        text = manifest.read_text(encoding="utf-8")
        rows = json.loads(text)["items"] if text.lstrip().startswith("{") and '"items"' in text else \
            [json.loads(line) for line in text.splitlines() if line.strip()]
    except (OSError, ValueError, KeyError, TypeError):
        raise RunnerError("MANIFEST_UNREADABLE") from None
    items, seen, base = [], set(), audio_dir.resolve()
    for row in rows:
        cid = str(row.get("id") or row.get("sentence_id") or "")      # FLEURS subset.json uses file/sentence_id
        rel = str(row.get("wav") or row.get("file") or "")
        wav = (base / rel).resolve()
        if not cid or cid in seen or base not in wav.parents or not wav.is_file():
            raise RunnerError("MANIFEST_ITEM", f"id={cid or '?'}")
        digest = hashlib.sha256(wav.read_bytes()).hexdigest()
        if row.get("sha256") and row["sha256"] != digest:
            raise RunnerError("MANIFEST_HASH", f"id={cid}")
        seen.add(cid)
        items.append({"id": cid, "path": wav, "sha256": digest})
    if not items:
        raise RunnerError("MANIFEST_EMPTY")
    return items


def builtin_replay():
    """Synthetic text and token timing (35 ms per word): a TTS fixture, not a model measurement."""
    out = []
    for i, text in enumerate(REPLAY_TEXTS):
        words = text.split(" ")
        out.append({"id": f"synthetic-{i}", "deltas": [[35 * k, ("" if k == 0 else " ") + w]
                                                       for k, w in enumerate(words)]})
    return out


def load_replay(path: Path | None):
    if path is None:
        return builtin_replay(), "builtin_synthetic"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["items"]
        assert rows and all(r["id"] and r["deltas"] for r in rows)
    except Exception:
        raise RunnerError("REPLAY_UNREADABLE") from None
    return rows, "file"


def schedule(case_ids, variant, max_turns, warmup, seed):
    """[(case, variant, pair)] with A/B order alternating from a seeded start; ab keeps whole pairs."""
    if variant != "ab":
        turns = [(c, variant, None) for c in case_ids]
        return turns[:max_turns], min(warmup, max_turns)
    flip = random.Random(seed).randint(0, 1)
    turns = []
    for i, c in enumerate(case_ids):
        first = VARIANTS[(i + flip) % 2]
        turns += [(c, first, i), (c, VARIANTS[1 - VARIANTS.index(first)], i)]
    turns = turns[: max_turns - max_turns % 2]
    return turns, min(warmup + warmup % 2, len(turns))


@dataclass
class Caps:
    max_turns: int
    audio_s: float
    tts_chars: int


@dataclass
class Usage:
    audio_s_sent: float = 0.0
    tts_chars_sent: int = 0
    openai_input_tokens: int | None = None
    openai_output_tokens: int | None = None
    openai_total_tokens: int | None = None
    sockets_opened: int = 0

    def add_tokens(self, usage):
        for name, value in (("input", usage.prompt_tokens), ("output", usage.completion_tokens),
                            ("total", usage.total_tokens)):
            attr = f"openai_{name}_tokens"
            setattr(self, attr, (getattr(self, attr) or 0) + (value or 0))


# ---------------------------------------------------------------- pipeline sessions

from loguru import logger  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    ErrorFrame, InputAudioRawFrame, InterruptionFrame, LLMFullResponseEndFrame,
    LLMFullResponseStartFrame, LLMTextFrame, TTSAudioRawFrame, TTSStoppedFrame, UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

MARKERS = ("turn_start", "last_speech", "commit", "final_transcript", "first_model_text",
           "first_text_released", "first_tts_text", "first_pcm", "tts_done")
TRACKER_NAMES = {"first_tts_text_sent": "first_tts_text", "first_tts_pcm": "first_tts_pcm_context"}


class Recorder:
    """Duck-typed latency tracker for the product services, plus per-turn evidence. One clock."""

    def __init__(self, clock=time.monotonic_ns):
        self.clock = clock
        self.marks: dict[str, int] = {}
        self.errors: list[dict] = []
        self.interruptions = 0
        self.cap: str | None = None
        self.done = asyncio.Event()
        self.tts_chars = 0
        self.pcm = bytearray()
        self.pcm_bytes = 0
        self.deltas: list[tuple[int, str]] = []
        self.keep_pcm = False
        self.silent_tts = False

    def mark(self, name: str) -> None:
        self.marks.setdefault(TRACKER_NAMES.get(name, name), self.clock())

    def fail(self, provider: str, kind: str) -> None:
        if not self.done.is_set():
            self.errors.append({"provider": provider, "type": kind})
            self.done.set()


class Probe(FrameProcessor):
    def __init__(self, rec: Recorder, where: str, on_llm_end=None):
        super().__init__()
        self.rec, self.where, self.on_llm_end = rec, where, on_llm_end

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        rec = self.rec
        if isinstance(frame, LLMTextFrame) and self.where == "mid":
            rec.deltas.append(((rec.clock() - rec.marks.get("turn_start", rec.clock())) // 1_000_000, frame.text))
        elif isinstance(frame, LLMFullResponseEndFrame) and self.on_llm_end:
            self.on_llm_end()
        elif isinstance(frame, TTSAudioRawFrame) and self.where == "sink":
            if not rec.silent_tts:  # stand-in silence is not a measurement
                rec.mark("first_pcm")
            rec.pcm_bytes += len(frame.audio)
            if rec.keep_pcm:
                rec.pcm += frame.audio
        elif isinstance(frame, TTSStoppedFrame) and self.where == "sink":
            rec.mark("tts_done")
            rec.done.set()
        elif isinstance(frame, InterruptionFrame) and ("first_model_text" in rec.marks or "first_pcm" in rec.marks):
            rec.interruptions += 1
        await self.push_frame(frame, direction)


@contextlib.asynccontextmanager
async def running(steps, rec: Recorder, owners: dict):
    worker = PipelineWorker(Pipeline(steps), idle_timeout_secs=0, params=PipelineParams(
        audio_in_sample_rate=RATE, audio_out_sample_rate=RATE))

    @worker.event_handler("on_pipeline_error")
    async def on_error(_worker, frame):
        owner = getattr(frame, "processor", None)
        provider = next((n for n, o in owners.items() if o is owner), "unknown")
        exc = getattr(frame, "exception", None)
        rec.fail(provider, type(exc).__name__ if exc else "ErrorFrame")

    runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
    await runner.add_workers(worker)
    task = asyncio.create_task(runner.run())
    try:
        yield worker
    finally:
        with contextlib.suppress(Exception):
            await worker.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 10)


async def sleep_until(clock, target_ns: int) -> None:
    gap = (target_ns - clock()) / 1e9
    if gap > 0:
        await asyncio.sleep(gap)


@dataclass
class RunContext:
    cfg: object
    caps: Caps
    usage: Usage = field(default_factory=Usage)
    pace: float = 1.0
    turn_timeout_s: float = 30.0
    connect_timeout_s: float = 10.0
    tts_idle_grace_s: float = 3.0
    trailing_max_s: float = 3.0
    save_pcm: Path | None = None
    clock: object = time.monotonic_ns
    stop_reason: str | None = None
    silent_tts: bool = False
    real_gate: bool = False
    gate_tail_s: float | None = None


class SilentElevenSocket:
    """Local stand-in for the TTS provider: accepts text, answers with silence, opens no connection."""

    def __init__(self):
        from websockets.protocol import State
        self.state, self._closed, self.queue = State.OPEN, State.CLOSED, asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def wait_closed(self):
        pass

    async def close(self):
        self.state = self._closed
        self.queue.put_nowait(None)

    async def send(self, data):
        message = json.loads(data)
        context = message.get("context_id")
        if message.get("close_socket"):
            await self.close()
        elif message.get("close_context"):
            self.queue.put_nowait(json.dumps({"isFinal": True, "contextId": context}))
        elif message.get("text", "").strip():
            self.queue.put_nowait(json.dumps({"audio": base64.b64encode(bytes(4800)).decode(), "contextId": context}))


def make_tts(rc: RunContext, cfg, rec: Recorder):
    """The app's own factory; automatic reconnect is off so a failed turn stays a failure."""
    from hb_voice.app import _create_external_tts
    if rc.silent_tts:   # no network: the OpenAI reader behind ElevenLabs would open a real connection
        cfg = replace(cfg, reader_fallback=False)
    tts = _create_external_tts(cfg, rec)
    tts._reconnect_on_error = False
    tts._hb_reconnect_attempts = 0
    send_text = tts._send_text
    if rc.silent_tts:
        async def connect_silent():
            tts._websocket = tts._websocket or SilentElevenSocket()
        tts._connect_websocket = connect_silent
    else:
        connect, opened = tts._connect_websocket, []

        async def connect_once():   # the product connects again for the next piece of text, which on a slow machine still comes in a failed turn
            if opened:
                raise ConnectionError("one connection per turn")
            opened.append(1)
            await connect()
        tts._connect_websocket = connect_once

    async def guarded(text, context_id):
        if rc.usage.tts_chars_sent + len(text) > rc.caps.tts_chars:
            rec.cap = rec.cap or "tts_chars"  # the request is never sent
            rec.done.set()
            return
        rc.usage.tts_chars_sent += len(text)
        rec.tts_chars += len(text)
        await send_text(text, context_id)

    tts._send_text = guarded
    return tts


async def wait_ready(rc, ready) -> bool:
    deadline = time.monotonic() + rc.connect_timeout_s
    while time.monotonic() < deadline:
        if ready():
            return True
        await asyncio.sleep(0.02)
    return False


def audio_cap_blocks(rc, seconds: float) -> bool:
    return rc.usage.audio_s_sent + seconds > rc.caps.audio_s + 1e-9


def last_loud_chunk(pcm: bytes) -> int:
    """Index of the last chunk above 8% of the clip's own peak."""
    peaks = [max(map(abs, memoryview(pcm[i:i + CHUNK_BYTES]).cast("h")), default=0)
             for i in range(0, len(pcm), CHUNK_BYTES)]
    return max(i for i, peak in enumerate(peaks) if peak >= 0.08 * max(peaks))


async def feed_audio(rc, worker, rec, pcm: bytes, hands_free: bool) -> None:
    clock, t0 = rc.clock, rc.clock()
    pace = rc.pace * CHUNK_S
    if not hands_free:
        await worker.queue_frame(UserStartedSpeakingFrame())
    index = 0

    async def send(chunk: bytes) -> bool:
        nonlocal index
        if audio_cap_blocks(rc, len(chunk) / 2 / RATE):
            rec.cap = rec.cap or "audio_s"
            rec.done.set()
            return False
        index += 1
        await sleep_until(clock, t0 + int(index * pace * 1e9))
        await worker.queue_frame(InputAudioRawFrame(chunk, RATE, 1))
        rc.usage.audio_s_sent += len(chunk) / 2 / RATE
        return True

    # Button release ends a PTT turn; hands-free waits from the voice, not from the clip's silent tail.
    last = last_loud_chunk(pcm) if hands_free else (len(pcm) - 1) // CHUNK_BYTES
    for i in range(0, len(pcm), CHUNK_BYTES):
        if not await send(pcm[i:i + CHUNK_BYTES]):
            return
        if i // CHUNK_BYTES == last:
            rec.mark("last_speech")
    if hands_free:  # keep the microphone "open" with silence until the server ends the turn
        for _ in range(int(rc.trailing_max_s / CHUNK_S)):
            if "commit" in rec.marks or rec.done.is_set() or not await send(b"\0" * CHUNK_BYTES):
                return
    else:  # same order as the app: drain queued audio, then commit
        if not await worker.flush_pipeline(timeout=3.0):
            rec.fail("pipeline", "ptt_drain_timeout")
            return
        await worker.queue_frame(UserStoppedSpeakingFrame())


GATE_CHUNK_BYTES = int(RATE * 0.128) * 2  # what the robot mic bridge hands the gate


class GateListener:
    """The product mic gate behind the service's turn events, logging when each one arrives."""

    def __init__(self, mic, rec, events):
        self.mic, self.rec, self.events = mic, rec, events

    def note_speech_stopped(self):
        self.events.append(("speech_stopped", self.rec.clock()))
        self.mic.note_speech_stopped()

    def note_turn_committed(self):
        self.events.append(("committed", self.rec.clock()))
        self.mic.note_turn_committed()

    def reset_hands_free_gate(self):
        self.mic.reset_hands_free_gate()


async def feed_audio_gated(rc, worker, rec, pcm: bytes, mic, stats: dict) -> None:
    """Hands-free through the product gate: same chunk size as the robot mic, stream time as its clock."""
    clock, t0 = rc.clock, rc.clock()
    stream_s, kept, real_ids = 0.0, [], set()

    async def push(chunk: bytes) -> bool:
        nonlocal stream_s
        stream_s += len(chunk) / 2 / RATE
        await sleep_until(clock, t0 + int(stream_s * rc.pace * 1e9))
        kept.append(chunk)
        real_ids.add(id(chunk))
        for out in mic._hands_free_frames(InputAudioRawFrame(chunk, RATE, 1), chunk, now=stream_s):
            seconds = len(out.audio) / 2 / RATE
            if audio_cap_blocks(rc, seconds):
                rec.cap = rec.cap or "audio_s"
                rec.done.set()
                return False
            await worker.queue_frame(out)
            rc.usage.audio_s_sent += seconds
            stats["real_s" if id(out.audio) in real_ids else "zero_s"] += seconds
        return True

    cut = (last_loud_chunk(pcm) + 1) * CHUNK_BYTES  # the last loud sample ends a chunk: last_speech is exact
    for part, mark in ((pcm[:cut], "last_speech"), (pcm[cut:], None)):
        for start in range(0, len(part), GATE_CHUNK_BYTES):
            if not await push(part[start:start + GATE_CHUNK_BYTES]):
                return
        if mark:
            rec.mark(mark)
    for _ in range(int(rc.trailing_max_s / (GATE_CHUNK_BYTES / 2 / RATE)) + 1):
        if "commit" in rec.marks or rec.done.is_set() or not await push(bytes(GATE_CHUNK_BYTES)):
            return


def finish_turn(rc, rec, plan, origin: str, timed_out: bool, extra: dict) -> dict:
    index, case_id, variant, pair, warmup = plan
    if rec.cap:
        status = "cap"
    elif rec.errors:
        status = "error"
    elif timed_out:
        status = "timeout"
    elif ("first_tts_text" if rec.silent_tts else "first_pcm") not in rec.marks:
        status = "no_audio"
    else:
        status = "ok"
    metrics, anomalies = derive_metrics(rec.marks, origin) if origin in rec.marks else (
        {m: None for m in METRICS}, [f"no_origin:{origin}"])
    start = rec.marks.get("turn_start")
    return {"index": index, "case_id": case_id, "variant": variant, "pair": pair, "warmup": warmup,
            "status": status, "markers_ms": {m: (None if m not in rec.marks else round((rec.marks[m] - start) / 1e6, 1))
                                             for m in MARKERS},
            "marks_ns": {m: rec.marks[m] for m in MARKERS if m in rec.marks},
            "metrics": metrics, "anomalies": anomalies, "errors": rec.errors,
            "interruptions": rec.interruptions, "tts_chars": rec.tts_chars, "pcm_bytes": rec.pcm_bytes,
            "cap_reason": rec.cap, **extra}


async def wait_done(rc, rec) -> bool:
    try:
        await asyncio.wait_for(rec.done.wait(), rc.turn_timeout_s)
        return False
    except asyncio.TimeoutError:
        return True


def save_pcm_file(rc, rec, plan) -> str | None:
    if not (rc.save_pcm and rec.pcm):
        return None
    name = f"turn{plan[0]:03d}_{plan[2]}.s16le.24k.pcm"
    fd = os.open(rc.save_pcm / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(bytes(rec.pcm))
    return name


async def run_live_turn(rc: RunContext, plan, pcm: bytes, hands_free: bool) -> dict:
    from hb_voice.app import ServerTurnRealtimeLLMService, _openai_session_properties
    from hb_voice.latency import GestureTurnGuardProcessor
    cfg = replace(rc.cfg, elevenlabs_first_chunk=plan[2])
    rec = Recorder(rc.clock)
    rec.keep_pcm = rc.save_pcm is not None
    rec.silent_tts = rc.silent_tts
    llm = ServerTurnRealtimeLLMService(
        guard_gesture_text=False, latency_tracker=rec, api_key=cfg.api_key,
        settings=OpenAIRealtimeLLMService.Settings(
            model=cfg.model, system_instruction=cfg.load_prompt(),  # no tools: no tool prompt either
            session_properties=_openai_session_properties(cfg, conversation_mode=hands_free, tools=None)))
    llm.set_transcript_observer(lambda text, item_id: rec.mark("final_transcript"))
    gate_events, gate_stats, mic = [], {"real_s": 0.0, "zero_s": 0.0}, None
    if rc.real_gate and hands_free:
        import hb_voice.input as mic_input
        if rc.gate_tail_s is not None:
            mic_input.HANDS_FREE_ZERO_TAIL_S = rc.gate_tail_s
        mic = mic_input.UnitreeMicBridge(bridge_path=Path("unused"), network_interface="lo",
                                         target_sample_rate=RATE, min_speech_peak=cfg.min_speech_peak)
        llm.set_input_turn_listener(GateListener(mic, rec, gate_events))
    tts = make_tts(rc, cfg, rec)
    send, speech_stopped, usage_hook = llm._ws_send, llm._handle_evt_speech_stopped, llm.start_llm_usage_metrics
    tokens, sent_types, item_added = Usage(), [], llm._handle_evt_conversation_item_added

    async def spy_send(message):
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "input_audio_buffer.commit":
            rec.mark("commit")
        if kind in ("response.create", "input_audio_buffer.commit"):
            sent_types.append(kind)
        await send(message)

    async def spy_item(evt):
        if evt.item.role == "assistant":
            sent_types.append("server_reply")
        await item_added(evt)

    async def spy_stopped(evt):
        rec.mark("commit")  # hands-free: the server's end-of-speech event
        await speech_stopped(evt)

    async def spy_usage(value):
        tokens.add_tokens(value)
        rc.usage.add_tokens(value)
        await usage_hook(value)

    llm._ws_send, llm._handle_evt_speech_stopped, llm.start_llm_usage_metrics = spy_send, spy_stopped, spy_usage
    llm._handle_evt_conversation_item_added = spy_item

    def llm_ended():
        asyncio.get_running_loop().call_later(
            rc.tts_idle_grace_s, lambda: None if "first_tts_text" in rec.marks else rec.done.set())

    steps = [GestureTurnGuardProcessor(lambda hint: llm.set_turn_gesture_guard(False)),
             LLMUserAggregator(LLMContext(), _realtime_service_mode=True), llm,
             Probe(rec, "mid", llm_ended), tts, Probe(rec, "sink")]
    timed_out, pcm_file = False, None
    async with running(steps, rec, {"openai": llm, "elevenlabs": tts}) as worker:
        if not await wait_ready(rc, lambda: llm._api_session_ready and tts._websocket is not None):
            rec.fail("connect", "connect_timeout")  # no audio was sent
        else:
            rec.mark("turn_start")
            feeder = asyncio.create_task(feed_audio_gated(rc, worker, rec, pcm, mic, gate_stats) if mic else
                                         feed_audio(rc, worker, rec, pcm, hands_free))
            timed_out = await wait_done(rc, rec)
            feeder.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await feeder
            pcm_file = save_pcm_file(rc, rec, plan)
    if "turn_start" not in rec.marks:
        rec.marks["turn_start"] = rec.clock()
    extra = {"audio_s_sent": round(rc.usage.audio_s_sent, 3), "pcm_file": pcm_file,
             "client_response_creates": sent_types.count("response.create"),
             "server_replies": sent_types.count("server_reply"),
             "gate": ({"real_pcm_s": round(gate_stats["real_s"], 3), "zero_pcm_s": round(gate_stats["zero_s"], 3),
                       "server_events_ms": {n: round((t - rec.marks["turn_start"]) / 1e6, 1) for n, t in gate_events}}
                      if mic else None),
             "openai_tokens": {"input": tokens.openai_input_tokens, "output": tokens.openai_output_tokens,
                               "total": tokens.openai_total_tokens}}
    result = finish_turn(rc, rec, plan, "last_speech", timed_out, extra)
    result["_deltas"] = rec.deltas
    return result


async def run_tts_turn(rc: RunContext, plan, deltas) -> dict:
    cfg = replace(rc.cfg, elevenlabs_first_chunk=plan[2])
    rec = Recorder(rc.clock)
    rec.keep_pcm = rc.save_pcm is not None
    rec.silent_tts = rc.silent_tts
    tts = make_tts(rc, cfg, rec)
    timed_out, pcm_file = False, None
    async with running([tts, Probe(rec, "sink")], rec, {"elevenlabs": tts}) as worker:
        if not await wait_ready(rc, lambda: tts._websocket is not None):
            rec.fail("connect", "connect_timeout")
        else:
            t0 = rc.clock()
            rec.mark("turn_start")
            await worker.queue_frame(LLMFullResponseStartFrame())
            for t_ms, text in deltas:
                await sleep_until(rc.clock, t0 + int(t_ms * rc.pace * 1e6))
                rec.mark("first_model_text")
                await worker.queue_frame(LLMTextFrame(text))
            await worker.queue_frame(LLMFullResponseEndFrame())
            timed_out = await wait_done(rc, rec)
            pcm_file = save_pcm_file(rc, rec, plan)
    rec.marks.setdefault("turn_start", rec.clock())
    result = finish_turn(rc, rec, plan, "first_model_text", timed_out, {"pcm_file": pcm_file, "audio_s_sent": 0.0})
    for name in ("commit_ms", "final_transcript_ms", "first_model_text_ms"):
        result["metrics"][name] = None  # not applicable: the origin is the first replayed text
    return result


# ---------------------------------------------------------------- orchestration

def not_attempted(plan) -> dict:
    index, case_id, variant, pair, warmup = plan
    return {"index": index, "case_id": case_id, "variant": variant, "pair": pair, "warmup": warmup,
            "status": "not_attempted", "markers_ms": {m: None for m in MARKERS}, "marks_ns": {},
            "metrics": {m: None for m in METRICS}, "anomalies": [], "errors": [], "interruptions": 0,
            "tts_chars": 0, "pcm_bytes": 0, "cap_reason": None, "audio_s_sent": 0.0, "pcm_file": None}


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


async def run_plan(rc: RunContext, mode: str, plans, warmup: int, items: dict, replay: dict) -> list[dict]:
    asyncio.get_running_loop().set_exception_handler(
        lambda loop, ctx: print("warning: task exception " + type(ctx.get("exception")).__name__, file=sys.stderr))
    turns, hands_free, cache = [], mode == "hands-free", {}
    for index, (case_id, variant, pair) in enumerate(plans):
        plan = (index, case_id, variant, pair, index < warmup)
        if not rc.stop_reason:
            if mode == "tts-ab":
                need = sum(len(t) for _, t in replay[case_id])
                blocked = "tts_chars" if rc.usage.tts_chars_sent + need > rc.caps.tts_chars else None
            else:
                pcm = cache.setdefault(case_id, load_wav(items[case_id]["path"]))
                planned = len(pcm) / 2 / RATE + (rc.trailing_max_s if hands_free else 0)
                blocked = ("audio_s" if audio_cap_blocks(rc, planned) else
                           "tts_chars" if rc.usage.tts_chars_sent >= rc.caps.tts_chars else None)
            rc.stop_reason = blocked  # checked before the request: nothing is sent for this turn
        if rc.stop_reason:
            turns.append(not_attempted(plan))
            continue
        try:
            result = await (run_tts_turn(rc, plan, replay[case_id]) if mode == "tts-ab"
                            else run_live_turn(rc, plan, cache[case_id], hands_free))
        except Exception as error:  # a failed turn is data; never retried
            result = not_attempted(plan)
            result.update(status="error", errors=[{"provider": "runner", "type": type(error).__name__}])
        if result.get("cap_reason"):
            rc.stop_reason = result["cap_reason"]
        turns.append(result)
    return turns


def build_results(rc, mode, args, turns, replay_source, cfg_view) -> dict:
    variants = sorted({t["variant"] for t in turns})
    out = {"schema": 1, "mode": mode, "label": args.label, "seed": args.seed, "pace": rc.pace,
           "classification": ("live_cloud_measurement" if rc.pace == 1.0 else "logic_only_not_realtime"),
           "origin": "first_replayed_text" if mode == "tts-ab" else "last_speech",
           "replay_source": replay_source, "resolved": cfg_view,
           "caps": {"max_turns": rc.caps.max_turns, "max_audio_s": rc.caps.audio_s, "max_tts_chars": rc.caps.tts_chars},
           "stop_reason": rc.stop_reason,
           "usage": {"openai_audio_input_seconds": round(rc.usage.audio_s_sent, 3),
                     "openai_input_tokens": rc.usage.openai_input_tokens,
                     "openai_output_tokens": rc.usage.openai_output_tokens,
                     "openai_total_tokens": rc.usage.openai_total_tokens,
                     "elevenlabs_characters": rc.usage.tts_chars_sent},
           "cost": {"amount": None, "note": "no prices from memory; multiply the units by the current price list"},
           "by_variant": {v: summarize_turns([t for t in turns if t["variant"] == v]) for v in variants},
           "paired_clause_minus_sentence": paired_deltas(turns) if len(variants) == 2 else None,
           "caveats": ["Failures stay in the denominator; percentiles use successful turns only, rank ceil(p*n).",
                       "Warm-up turns are traced but excluded from statistics."]}
    if mode != "tts-ab" and len(variants) == 2:
        out["caveats"].append("Live A/B: the model reply differs between the two calls; use tts-ab for identical text.")
    if rc.pace != 1.0:
        out["caveats"].append("pace != 1: audio was not fed in real time, so these are not latency measurements.")
    out["turns"] = [{k: v for k, v in t.items() if not k.startswith("_")} for t in turns]
    return out


def write_outputs(out_dir: Path, run_id: str, results: dict, argv, source_sha, replay_path, replay_items) -> Path:
    run_dir = out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    results["run_id"], results["source_sha"] = run_id, source_sha
    (run_dir / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    with open(run_dir / "events.jsonl", "w") as handle:
        for t in results["turns"]:
            for name, ns in t["marks_ns"].items():
                handle.write(json.dumps({"schema": 1, "run": run_id, "session": f"s{t['index']}", "turn": t["index"],
                                         "attempt": 1, "kind": results["mode"], "event": name, "mono_ns": ns,
                                         "status": t["status"], "mode": "live"}) + "\n")
    shown, skip = [], False
    for a in argv:
        shown.append("<path>" if skip else a)
        skip = a in ("--env-file",)
    (run_dir / "command.txt").write_text(" ".join(shown) + "\n")
    if replay_path is not None:
        fd = os.open(replay_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump({"note": "contains model text; keep outside git", "items": replay_items}, handle, ensure_ascii=False)
    return run_dir


def git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except Exception:
        return None


def parse_args(argv):
    p = argparse.ArgumentParser(prog="live_voice.py", description=__doc__.split("\n\n")[0])
    p.add_argument("mode", choices=("ptt", "hands-free", "tts-ab"))
    p.add_argument("--audio-dir", type=Path)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--replay", type=Path, help="tts-ab: JSON items with recorded [t_ms, text] deltas")
    p.add_argument("--env-file", type=Path, help="mode-600 file with the provider keys")
    p.add_argument("--tuning", type=Path)
    p.add_argument("--silent-tts", action="store_true",
                   help="ptt/hands-free: replace ElevenLabs by local silence; first_pcm stays null")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    p.add_argument("--save-pcm", type=Path, help="explicit directory (outside git) for the listening test")
    p.add_argument("--record-replay", type=Path, help="explicit file; stores MODEL TEXT with token timing")
    p.add_argument("--variant", choices=("sentence", "clause", "ab"), default="sentence")
    p.add_argument("--max-turns", type=int, default=6)
    p.add_argument("--max-audio-s", type=float, default=60.0)
    p.add_argument("--max-tts-chars", type=int, default=2000)
    p.add_argument("--warmup", type=int, default=0)
    p.add_argument("--seed", type=int, default=20260101)
    p.add_argument("--turn-timeout-s", type=float, default=30.0)
    p.add_argument("--trailing-max-s", type=float, default=3.0)
    p.add_argument("--pace", type=float, default=1.0, help="1.0 = real time; anything else is logic-only")
    p.add_argument("--label", default="")
    p.add_argument("--real-gate", action="store_true",
                   help="hands-free: pass the audio through the product mic gate (hb_voice.input) instead of straight to the server")
    p.add_argument("--gate-tail-s", type=float, help="override HANDS_FREE_ZERO_TAIL_S (0 = the old gate)")
    p.add_argument("--dry-run", action="store_true")
    try:
        args = p.parse_args(argv)
    except SystemExit as error:
        raise RunnerError("USAGE", exit_key="usage") from error
    if min(args.max_turns, args.max_tts_chars) < 1 or args.max_audio_s <= 0 or args.pace < 0 or args.warmup < 0:
        raise RunnerError("USAGE", "caps must be positive")
    if args.silent_tts and (args.mode == "tts-ab" or args.save_pcm):
        raise RunnerError("USAGE", "--silent-tts has no audio to compare or save")
    if args.mode != "tts-ab" and not (args.audio_dir and args.manifest):
        raise RunnerError("USAGE", "--audio-dir and --manifest are required for ptt and hands-free")
    return args


def max_response_tokens(tuning: Path | None) -> int:
    import yaml
    path = tuning or ROOT / "voice/config/tuning.yaml"
    return int(yaml.safe_load(path.read_text())["openai"]["max_response_tokens"])


def dry_run_report(args, plans, warmup, items, replay) -> dict:
    hands_free = args.mode == "hands-free"
    if args.mode == "tts-ab":
        chars = sum(sum(len(t) for _, t in replay[c]) for c, _, _ in plans)
        speech = sent_max = 0.0
    else:
        speech = sum(wav_seconds(items[c]["path"]) for c, _, _ in plans)
        sent_max = speech + (args.trailing_max_s * len(plans) if hands_free else 0)
        chars = None
    return {"dry_run": True, "mode": args.mode, "turns": len(plans), "warmup_turns": warmup,
            "sockets_opened": 0, "keys_read": False,
            "expected_units": {
                "openai_audio_input_seconds_speech": round(speech, 2), "openai_audio_input_seconds_max": round(sent_max, 2),
                "openai_output_tokens_max": None if args.mode == "tts-ab" else len(plans) * max_response_tokens(args.tuning),
                "elevenlabs_characters": chars, "elevenlabs_characters_note": None if chars is not None else "model-generated; bounded by the cap"},
            "caps": {"max_turns": args.max_turns, "max_audio_s": args.max_audio_s, "max_tts_chars": args.max_tts_chars},
            "would_exceed_caps": bool(sent_max > args.max_audio_s or (chars or 0) > args.max_tts_chars),
            "cost": None}


def elevenlabs_tuning(tree: Path = ROOT) -> str:
    """The checked-in settings with ElevenLabs as the speaker, whichever voice they select now: this lab measures that path."""
    text = (Path(tree) / "voice/config/tuning.yaml").read_text(encoding="utf-8")
    text = re.sub(r'(?m)^  provider: "\w+"\n', "", text, count=1)
    text, found = re.subn(r"(?m)^tts:\n", 'tts:\n  provider: "elevenlabs"\n', text, count=1)
    if not found:
        raise RunnerError("CONFIG_INVALID", "no tts section in tuning.yaml")
    return text


@contextlib.contextmanager
def tuning_file(text: str):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "tuning.yaml"
        path.write_text(text, encoding="utf-8")
        yield path


def build_config(values: dict, tuning: Path | None):
    if tuning is None:
        with tuning_file(elevenlabs_tuning()) as path:
            return build_config(values, path)
    from hb_voice.config import VoiceConfig, VoiceConfigError
    env = {"OPENAI_API_KEY": values.get("OPENAI_API_KEY", "offline-unused"),
           "ELEVENLABS_API_KEY": values["ELEVENLABS_API_KEY"], "ELEVENLABS_VOICE_ID": values["ELEVENLABS_VOICE_ID"]}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        cfg = VoiceConfig.load(tuning)
    except VoiceConfigError:
        raise RunnerError("CONFIG_INVALID") from None
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    if cfg.tts_provider != "elevenlabs":
        raise RunnerError("TTS_PROVIDER_NOT_ELEVENLABS")
    return cfg


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    redactor = Redactor()
    try:
        args = parse_args(argv)
        items = replay = {}
        replay_source = None
        if args.mode == "tts-ab":
            rows, replay_source = load_replay(args.replay)
            replay = {r["id"]: [(int(t), str(x)) for t, x in r["deltas"]] for r in rows}
            case_ids = list(replay)
        else:
            items = {i["id"]: i for i in load_manifest(args.audio_dir, args.manifest)}
            case_ids = list(items)
        plans, warmup = schedule(case_ids, "ab" if args.mode == "tts-ab" else args.variant,
                                 args.max_turns, args.warmup, args.seed)
        if args.dry_run:
            print(json.dumps(dry_run_report(args, plans, warmup, items, replay), indent=1))
            return 0
        for target in (args.save_pcm, args.out_dir):
            if target and inside_git(target):
                raise RunnerError("OUTPUT_INSIDE_GIT")
        if args.record_replay and inside_git(args.record_replay.parent):
            raise RunnerError("OUTPUT_INSIDE_GIT")
        if not args.env_file:
            raise RunnerError("MISSING_KEY", "no --env-file", "missing_key")
        values = read_env_file(args.env_file)
        redactor = Redactor(values.values())
        require_keys(values, ("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID") if args.mode == "tts-ab"
                     else ("OPENAI_API_KEY",) if args.silent_tts else SECRET_NAMES)
        if args.silent_tts:
            values = {**values, "ELEVENLABS_API_KEY": "offline-unused", "ELEVENLABS_VOICE_ID": "offline-unused"}
        cfg = build_config(values, args.tuning)
        logger.remove()
        logger.add(lambda m: sys.stderr.write(redactor.scrub(m)), level="WARNING", format="{level}: {message}\n",
                   diagnose=False, backtrace=False)
        if args.save_pcm:
            args.save_pcm.mkdir(parents=True, exist_ok=True)
        if args.record_replay:
            args.record_replay.parent.mkdir(parents=True, exist_ok=True)
        rc = RunContext(cfg, Caps(args.max_turns, args.max_audio_s, args.max_tts_chars), pace=args.pace,
                        turn_timeout_s=args.turn_timeout_s, trailing_max_s=args.trailing_max_s, save_pcm=args.save_pcm,
                        silent_tts=args.silent_tts, real_gate=args.real_gate, gate_tail_s=args.gate_tail_s)
        turns = asyncio.run(run_plan(rc, args.mode, plans, warmup, items, replay))
        view = {"openai_model": cfg.model, "tts_model": cfg.elevenlabs_model, "language": cfg.language,
                "tts_stability": cfg.elevenlabs_stability, "tts_similarity": cfg.elevenlabs_similarity_boost,
                "tts_speed": cfg.elevenlabs_speed, "max_response_tokens": cfg.max_response_tokens,
                "prompt_sha256": hashlib.sha256(cfg.load_prompt().encode()).hexdigest()[:16],
                "tools_offered": 0, "real_gate": args.real_gate, "gate_tail_s": args.gate_tail_s,
                "tts": "local silence" if args.silent_tts else "elevenlabs", "variant": args.variant}
        results = build_results(rc, args.mode, args, turns, replay_source, view)
        run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-V06-{(git_sha() or 'nosha')[:8]}-{os.urandom(2).hex()}"
        record = None
        if args.record_replay and args.mode != "tts-ab":
            seen = {}
            for t in turns:
                if t["status"] == "ok" and t["case_id"] not in seen and t.get("_deltas"):
                    seen[t["case_id"]] = [[ms, text] for ms, text in t["_deltas"]]
            record = [{"id": c, "deltas": d} for c, d in seen.items()]
        run_dir = write_outputs(args.out_dir, run_id, results, argv, git_sha(), args.record_replay if record is not None else None, record)
        print(json.dumps({"run_dir": str(run_dir), "stop_reason": rc.stop_reason, "usage": results["usage"],
                          "by_variant": {v: {k: s[k] for k in ("scheduled", "ok", "success_rate")}
                                         for v, s in results["by_variant"].items()}}, indent=1))
        return EXIT["cap"] if rc.stop_reason else 0
    except RunnerError as error:
        print(redactor.scrub(error.line()), file=sys.stderr)
        return error.exit_code
    except Exception as error:
        print(f"error: INTERNAL type={type(error).__name__}", file=sys.stderr)
        return EXIT["internal"]


if __name__ == "__main__":
    sys.exit(main())
