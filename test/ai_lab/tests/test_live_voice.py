"""live_voice.py through the real pipecat classes with fake websockets. No provider is contacted.

Fake sockets prove logic, ordering and bookkeeping; none of these numbers is a latency measurement.
"""
import asyncio
import base64
import json
import math
from pathlib import Path
import struct
import sys
import types
import wave

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import live_voice as lv  # noqa: E402
from websockets.protocol import State  # noqa: E402

OPENAI_KEY, ELEVEN_KEY, VOICE = "sk-TESTSECRET0123456789abc", "xi-testsecret-9876", "VOICEIDSECRET123"
TRANSCRIPT = "Xin chao robot toi la be Bi"
REPLY = ["Chào bạn, ", "mình là ", "robot Hạnh Phúc. ", "Rất vui ", "được gặp bạn!"]


class Behavior:
    def __init__(self, **kw):
        self.hands_free = False
        self.transcript = True        # emit the final transcript event
        self.reply = REPLY
        self.llm_error = False        # server error event that echoes the API key
        self.tts_audio = True         # ElevenLabs returns PCM
        self.tts_final = True         # ElevenLabs answers close_context with isFinal
        self.tts_drop = False         # ElevenLabs closes its socket after the first text
        self.token_gap = 0.01
        self.__dict__.update(kw)


def ev(kind, **body):
    return json.dumps({"type": kind, "event_id": "e1", **body})


class FakeOpenAI:
    def __init__(self, b, state):
        self.b, self.state, self.q, self.sent, self.closed = b, state, asyncio.Queue(), [], False
        self.speaking, self.quiet, self.responses, self.tasks = False, 0, 0, []
        self.q.put_nowait(ev("session.created", session={}))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.q.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self):
        self.closed = True
        self.q.put_nowait(None)

    def push(self, kind, **body):
        self.q.put_nowait(ev(kind, **body))

    async def send(self, data):
        msg = json.loads(data)
        self.sent.append(msg)
        kind = msg["type"]
        if kind == "session.update":
            self.push("session.updated", session=msg["session"])
        elif kind == "input_audio_buffer.append" and self.b.hands_free:
            samples = struct.unpack("<%dh" % (len(base64.b64decode(msg["audio"])) // 2), base64.b64decode(msg["audio"]))
            loud = sum(abs(s) for s in samples) / max(1, len(samples)) > 500
            if loud and not self.speaking:
                self.speaking = True
                self.push("input_audio_buffer.speech_started", audio_start_ms=0, item_id="u1")
            elif self.speaking and not loud:
                self.quiet += 1
                if self.quiet == 5:
                    self.speaking = False
                    self.push("input_audio_buffer.speech_stopped", audio_end_ms=0, item_id="u1")
                    self.transcribe()
                    self.start_response()
        elif kind == "input_audio_buffer.commit":
            self.transcribe()
        elif kind == "response.create":
            self.state.response_creates += 1
            self.start_response()

    def transcribe(self):
        if self.b.transcript:
            self.push("conversation.item.input_audio_transcription.completed", item_id="u1", content_index=0,
                      transcript=TRANSCRIPT)

    def start_response(self):
        self.responses += 1
        self.tasks.append(asyncio.create_task(self.respond(self.responses)))

    async def respond(self, n):
        await asyncio.sleep(0.01)
        if self.b.llm_error:
            self.push("error", error={"type": "invalid_request_error", "code": "invalid_api_key",
                                      "message": f"Incorrect API key provided: {OPENAI_KEY}"})
            return
        item = {"id": f"a{n}", "type": "message", "role": "assistant", "status": "in_progress", "content": []}
        self.push("conversation.item.added", item=item)
        for token in self.b.reply:
            await asyncio.sleep(self.b.token_gap)
            self.push("response.output_text.delta", response_id=f"r{n}", item_id=f"a{n}", output_index=0,
                      content_index=0, delta=token)
        details = {"cached_tokens": 0, "text_tokens": 1, "audio_tokens": 0}
        self.push("response.done", response={"id": f"r{n}", "object": "realtime.response", "status": "completed",
                                             "status_details": None, "output": [],
                                             "usage": {"total_tokens": 30, "input_tokens": 20, "output_tokens": 10,
                                                       "input_token_details": details, "output_token_details": details}})


class FakeEleven:
    def __init__(self, b, shared):
        self.b, self.shared, self.q, self.sent, self.texts = b, shared, asyncio.Queue(), [], []
        self.state_open = True

    @property
    def state(self):
        return State.OPEN if self.state_open else State.CLOSED

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.q.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def wait_closed(self):
        return None

    async def close(self):
        self.state_open = False
        self.q.put_nowait(None)

    async def send(self, data):
        msg = json.loads(data)
        self.sent.append(msg)
        ctx = msg.get("context_id")
        if msg.get("close_socket"):
            await self.close()
        elif msg.get("close_context") and self.b.tts_final:
            self.q.put_nowait(json.dumps({"isFinal": True, "contextId": ctx}))
        elif msg.get("text", "").strip():
            self.texts.append(msg["text"])
            if self.b.tts_drop:
                await self.close()
            elif self.b.tts_audio:
                pcm = b"\x10\x00" * (len(msg["text"]) * 100)
                self.q.put_nowait(json.dumps({"audio": base64.b64encode(pcm).decode(), "contextId": ctx}))


@pytest.fixture
def fakes(monkeypatch):
    shared = types.SimpleNamespace(openai=[], eleven=[], urls=[], headers=[], response_creates=0, readers=[], b=Behavior())

    async def open_openai(uri=None, additional_headers=None, **kw):
        shared.openai.append(FakeOpenAI(shared.b, shared))
        shared.headers.append(additional_headers)
        return shared.openai[-1]

    async def open_eleven(url=None, additional_headers=None, **kw):
        sock = FakeEleven(shared.b, shared)
        shared.eleven.append(sock)
        shared.urls.append(url)
        return sock

    async def refuse_reader(url, **kw):  # the OpenAI reader stands by behind ElevenLabs; without this it calls the real server
        shared.readers.append(url)
        raise openai_reader.ReaderRefused("invalid_api_key")

    from hb_voice import openai_reader
    monkeypatch.setattr(openai_reader, "websockets", types.SimpleNamespace(connect=refuse_reader))
    monkeypatch.setattr("pipecat.services.openai.realtime.llm.websocket_connect", open_openai)
    monkeypatch.setattr("pipecat.services.elevenlabs.tts.websocket_connect", open_eleven)
    return shared


def tone(path, seconds=0.5, rate=24000):
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 300 * i / rate)))
                      for i in range(int(seconds * rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(frames)


@pytest.fixture
def lab(tmp_path):
    audio = tmp_path / "audio"
    audio.mkdir()
    for i, rate in enumerate((24000, 16000, 24000, 16000)):
        tone(audio / f"q{i}.wav", 0.4 + 0.1 * i, rate)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"items": [{"id": f"c{i}", "wav": f"q{i}.wav"} for i in range(4)]}))
    env = tmp_path / "keys.env"
    env.write_text(f"OPENAI_API_KEY={OPENAI_KEY}\nELEVENLABS_API_KEY={ELEVEN_KEY}\nELEVENLABS_VOICE_ID={VOICE}\n")
    env.chmod(0o600)
    return types.SimpleNamespace(tmp=tmp_path, audio=audio, manifest=manifest, env=env, out=tmp_path / "out")


def run(lab, capsys, mode, *extra, env=True):
    argv = [mode, "--out-dir", str(lab.out), "--pace", "0", "--label", "fake-sockets", "--turn-timeout-s", "5"]
    if mode != "tts-ab":
        argv += ["--audio-dir", str(lab.audio), "--manifest", str(lab.manifest)]
    if env:
        argv += ["--env-file", str(lab.env)]
    code = lv.main(argv + [str(x) for x in extra])
    captured = capsys.readouterr()
    results = None
    if lab.out.exists() and list(lab.out.glob("*/results.json")):
        results = json.loads(max(lab.out.glob("*/results.json"), key=lambda f: f.stat().st_mtime_ns).read_text())
    return code, captured.out, captured.err, results


def everything_written(lab, out, err):
    blob = out + err
    for path in lab.tmp.rglob("*"):
        if path.is_file() and path != lab.env and path.suffix != ".wav":
            blob += path.read_text(errors="ignore") if path.suffix != ".pcm" else ""
    return blob


# ---------------------------------------------------------------- pure logic

def test_percentile_known_vector_and_empty():
    assert lv.percentile(range(1, 22), 0.95) == 20          # protocol: 21 numbers, P95 = 20
    assert lv.percentile(range(1, 22), 0.5) == 11
    assert lv.percentile([], 0.95) is None
    assert lv.summarize([None, None]) == {"n": 0, "p50": None, "p95": None, "min": None, "max": None}
    assert lv.summarize([3.0, None, 1.0])["n"] == 2


def test_derive_metrics_null_for_missing_and_negative():
    marks = {"last_speech": 100_000_000, "commit": 150_000_000, "final_transcript": 90_000_000, "first_pcm": 400_000_000}
    metrics, anomalies = lv.derive_metrics(marks, "last_speech")
    assert metrics["commit_ms"] == 50.0 and metrics["first_pcm_ms"] == 300.0
    assert metrics["first_model_text_ms"] is None and metrics["gather_ms"] is None   # missing is null, not 0
    assert metrics["final_transcript_ms"] is None and "negative:final_transcript_ms" in anomalies


def turn(status, pcm_ms, variant="sentence", pair=0, case="c", warmup=False):
    metrics = {m: None for m in lv.METRICS}
    metrics["first_pcm_ms"] = pcm_ms
    return {"status": status, "metrics": metrics, "variant": variant, "pair": pair, "case_id": case,
            "warmup": warmup, "interruptions": 0}


def test_failures_stay_in_denominator_and_pairs_need_both_sides():
    turns = [turn("ok", 100.0), turn("ok", 300.0, pair=1, case="d"), turn("timeout", None, pair=2, case="e"),
             turn("ok", 50.0, warmup=True, pair=3, case="f"),
             turn("ok", 80.0, "clause"), turn("no_audio", None, "clause", pair=1, case="d"),
             turn("ok", 90.0, "clause", pair=2, case="e")]
    stats = lv.summarize_turns([t for t in turns if t["variant"] == "sentence"])
    assert (stats["scheduled"], stats["ok"], stats["timeout"], stats["success_rate"]) == (3, 2, 1, 0.667)
    assert stats["metrics"]["first_pcm_ms"]["n"] == 2          # warm-up and failure not in the percentile
    paired = lv.paired_deltas(turns)
    assert paired["pairs_scheduled"] == 3 and paired["pairs_both_ok"] == 1
    assert paired["delta"]["first_pcm_ms"]["p50"] == -20.0


def test_schedule_alternates_order_with_fixed_seed():
    ids = ["a", "b", "c", "d"]
    plan, warm = lv.schedule(ids, "ab", 8, 3, seed=7)
    firsts = [plan[i][1] for i in range(0, 8, 2)]
    assert firsts[0] != firsts[1] and firsts[0] == firsts[2] and warm == 4
    assert plan == lv.schedule(ids, "ab", 8, 3, seed=7)[0]
    assert lv.schedule(ids, "ab", 5, 0, 7)[0].__len__() == 4   # whole pairs only
    assert len(lv.schedule(ids, "clause", 3, 0, 7)[0]) == 3


# ---------------------------------------------------------------- keys, dry run, input checks

def test_env_file_must_be_mode_600_and_opens_no_socket(lab, fakes, capsys):
    lab.env.chmod(0o644)
    code, out, err, _ = run(lab, capsys, "ptt")
    assert code == 4 and "ENV_FILE_MODE" in err and not fakes.openai and not fakes.eleven
    assert OPENAI_KEY not in out + err


@pytest.mark.parametrize("content,missing", [
    ("ELEVENLABS_API_KEY=x\nELEVENLABS_VOICE_ID=y\n", "OPENAI_API_KEY"),
    (f"OPENAI_API_KEY={OPENAI_KEY}\nELEVENLABS_VOICE_ID=y\n", "ELEVENLABS_API_KEY"),
    (f"OPENAI_API_KEY={OPENAI_KEY}\nELEVENLABS_API_KEY=your-elevenlabs-api-key-here\nELEVENLABS_VOICE_ID=y\n", "ELEVENLABS_API_KEY"),
])
def test_missing_key_is_typed_and_precedes_any_connection(lab, fakes, capsys, content, missing):
    lab.env.write_text(content)
    code, out, err, _ = run(lab, capsys, "ptt")
    assert code == 3 and f"error: MISSING_KEY names={missing}" in err and not fakes.openai and not fakes.eleven
    assert run(lab, capsys, "ptt", env=False)[0] == 3


def test_dry_run_opens_no_socket_reads_no_keys_and_prints_units(lab, fakes, capsys):
    code, out, err, results = run(lab, capsys, "hands-free", "--dry-run", "--max-turns", "3", env=False)
    report = json.loads(out)
    assert code == 0 and results is None and not fakes.openai and not fakes.eleven
    units = report["expected_units"]
    assert report["sockets_opened"] == 0 and report["keys_read"] is False and report["cost"] is None
    assert units["openai_audio_input_seconds_speech"] == pytest.approx(0.4 + 0.5 + 0.6, abs=0.01)
    assert units["openai_audio_input_seconds_max"] == pytest.approx(1.5 + 3 * 3.0, abs=0.01)
    assert units["openai_output_tokens_max"] == 3 * 512 and report["would_exceed_caps"] is False
    code, out, _, _ = run(lab, capsys, "tts-ab", "--dry-run", "--max-turns", "4", "--max-tts-chars", "10", env=False)
    assert json.loads(out)["would_exceed_caps"] is True and json.loads(out)["expected_units"]["elevenlabs_characters"] > 100


def test_manifest_rejects_escape_missing_and_wrong_hash(lab, capsys):
    for rows in ([{"id": "x", "wav": "../keys.env"}], [{"id": "x", "wav": "nope.wav"}],
                 [{"id": "x", "wav": "q0.wav", "sha256": "0" * 64}], [{"id": "x", "wav": "q0.wav"}] * 2):
        lab.manifest.write_text(json.dumps({"items": rows}))
        code, _, err, _ = run(lab, capsys, "ptt", "--dry-run", env=False)
        assert code == 2 and "MANIFEST_" in err


def test_fleurs_style_manifest_is_accepted(lab, capsys):
    lab.manifest.write_text(json.dumps({"items": [{"file": "q0.wav", "sentence_id": "1684", "text": "x"}]}))
    code, out, _, _ = run(lab, capsys, "ptt", "--dry-run", env=False)
    assert code == 0 and json.loads(out)["turns"] == 1


def test_outputs_inside_git_are_refused(lab, fakes, capsys):
    root = lab.tmp / "a_repository"     # of its own: the tree of this test may be a copy without .git
    (root / ".git").mkdir(parents=True)
    code, _, err, _ = run(lab, capsys, "ptt", "--save-pcm", root / "deeper/pcm_here")
    assert code == 2 and "OUTPUT_INSIDE_GIT" in err and not fakes.openai


# ---------------------------------------------------------------- end to end through fake sockets

ORDER = ("turn_start", "last_speech", "commit", "final_transcript", "first_model_text", "first_tts_text",
         "first_pcm", "tts_done")


def test_ptt_marker_order_real_time_and_product_wiring(lab, fakes, capsys):
    code, out, err, results = run(lab, capsys, "ptt", "--max-turns", "1", "--pace", "1")
    assert code == 0, err
    t = results["turns"][0]
    assert t["status"] == "ok" and results["classification"] == "live_cloud_measurement"
    times = [t["markers_ms"][m] for m in ORDER]
    assert None not in times and times == sorted(times)
    # last speech is on the real-time clock: 0.4 s of audio fed at 1x
    assert 380 <= t["markers_ms"]["last_speech"] <= 600
    assert t["metrics"]["first_pcm_ms"] == pytest.approx(t["markers_ms"]["first_pcm"] - t["markers_ms"]["last_speech"], abs=0.2)
    update = [m for m in fakes.openai[0].sent if m["type"] == "session.update"][0]["session"]
    assert "turn_detection" in update["audio"]["input"] and update["audio"]["input"]["turn_detection"] is None
    assert not update.get("tools") and update["output_modalities"] == ["text"]   # no camera or gesture tool exists
    assert fakes.response_creates == 1 and len(fakes.openai) == 1 and len(fakes.eleven) == 1
    assert results["usage"]["elevenlabs_characters"] == len("".join(REPLY).strip()) or results["usage"]["elevenlabs_characters"] > 0
    assert results["usage"]["openai_total_tokens"] == 30 and results["cost"]["amount"] is None
    assert [m for m in fakes.eleven[0].sent if m.get("text", "").strip()]  # TTS got text only after the model produced it


def test_hands_free_uses_semantic_vad_and_answers_once(lab, fakes, capsys):
    fakes.b.hands_free = True
    code, out, err, results = run(lab, capsys, "hands-free", "--max-turns", "1", "--pace", "0.5")
    assert code == 0, err
    t = results["turns"][0]
    update = [m for m in fakes.openai[0].sent if m["type"] == "session.update"][0]["session"]
    assert update["audio"]["input"]["turn_detection"]["type"] == "semantic_vad"
    assert fakes.openai[0].responses == 1                     # the product service suppressed its own request
    assert t["status"] == "ok" and None not in [t["markers_ms"][m] for m in ORDER]
    assert t["markers_ms"]["commit"] > t["markers_ms"]["last_speech"]   # trailing silence precedes the endpoint
    assert results["usage"]["openai_audio_input_seconds"] > 0.4          # speech plus trailing silence


def test_missing_markers_are_null_not_zero_and_failures_count(lab, fakes, capsys):
    fakes.b.transcript = False
    _, _, _, results = run(lab, capsys, "ptt", "--max-turns", "1")
    t = results["turns"][0]
    assert t["status"] == "ok" and t["markers_ms"]["final_transcript"] is None
    assert t["metrics"]["final_transcript_ms"] is None and t["metrics"]["first_pcm_ms"] > 0
    fakes.b.transcript, fakes.b.tts_audio, fakes.b.tts_final = True, False, False   # TTS never answers
    shutil_clear(lab)
    code, _, _, results = run(lab, capsys, "ptt", "--max-turns", "2", "--turn-timeout-s", "1")
    stats = results["by_variant"]["sentence"]
    assert code == 0 and stats["scheduled"] == 2 and stats["timeout"] == 2 and stats["ok"] == 0
    assert stats["success_rate"] == 0.0 and stats["metrics"]["first_pcm_ms"] == {
        "n": 0, "p50": None, "p95": None, "min": None, "max": None}
    assert all(t["markers_ms"]["first_pcm"] is None and t["metrics"]["first_pcm_ms"] is None for t in results["turns"])
    fakes.b.tts_final = True                                    # finished but without any PCM
    fakes.readers.clear()
    shutil_clear(lab)
    _, _, _, results = run(lab, capsys, "ptt", "--max-turns", "1")
    assert fakes.readers                                        # the OpenAI reader was tried too, and refused
    assert results["turns"][0]["status"] == "no_audio" and results["by_variant"]["sentence"]["success_rate"] == 0.0


def appended_seconds(sockets):
    return sum(len(base64.b64decode(m["audio"])) / 2 / 24000 for s in sockets for m in s.sent
               if m["type"] == "input_audio_buffer.append")


def test_audio_cap_stops_before_the_request(lab, fakes, capsys):
    code, _, err, results = run(lab, capsys, "ptt", "--max-turns", "3", "--max-audio-s", "1.0")
    assert code == 5 and results["stop_reason"] == "audio_s"
    assert [t["status"] for t in results["turns"]] == ["ok", "ok", "not_attempted"]   # 0.4 + 0.5 s, third needs 0.6 s
    assert len(fakes.openai) == 2 and len(fakes.eleven) == 2     # nothing was even opened for the blocked turn
    assert appended_seconds(fakes.openai) <= 1.0 + 1e-6


def test_tts_char_cap_stops_before_the_request(lab, fakes, capsys):
    code, _, _, results = run(lab, capsys, "ptt", "--max-turns", "3", "--max-tts-chars", "20")
    assert code == 5 and results["stop_reason"] == "tts_chars"
    assert results["turns"][0]["status"] == "cap" and [t["status"] for t in results["turns"][1:]] == ["not_attempted"] * 2
    assert fakes.eleven[0].texts == [] and results["usage"]["elevenlabs_characters"] == 0
    assert len(fakes.openai) == 1


def test_no_automatic_retry_after_failures(lab, fakes, capsys):
    fakes.b.tts_drop = True
    code, _, _, results = run(lab, capsys, "ptt", "--max-turns", "2", "--turn-timeout-s", "3")
    assert [t["status"] for t in results["turns"]] == ["error", "error"]
    assert len(fakes.eleven) == 2 and len(fakes.openai) == 2     # one connection per turn, no reconnect
    assert [len(s.texts) for s in fakes.eleven] == [1, 1]        # the text was not resent
    fakes.b.tts_drop, fakes.b.llm_error = False, True
    code, _, _, results = run(lab, capsys, "ptt", "--max-turns", "1")
    assert results["turns"][-1]["status"] == "error" and len(fakes.openai) == 3
    assert results["turns"][-1]["errors"][0]["provider"] == "openai" and len(fakes.eleven) == 3
    assert results["turns"][-1]["client_response_creates"] == 1   # one request per turn


def test_no_secret_transcript_or_reply_in_any_output(lab, fakes, capsys):
    fakes.b.llm_error = True      # the server error message even echoes the key back
    code, out, err, _ = run(lab, capsys, "ptt", "--max-turns", "1", "--save-pcm", lab.tmp / "pcm")
    fakes.b.llm_error = False
    code2, out2, err2, results = run(lab, capsys, "ptt", "--max-turns", "1", "--save-pcm", lab.tmp / "pcm")
    blob = everything_written(lab, out + out2, err + err2)
    assert "Bearer " + OPENAI_KEY in str(fakes.headers)          # the key really was used to connect
    for secret in (OPENAI_KEY, ELEVEN_KEY, VOICE, TRANSCRIPT, "Hạnh Phúc", str(lab.env)):
        assert secret not in blob, secret
    assert any(VOICE in u for u in fakes.urls)                   # the voice id went to the provider, nowhere else
    assert "[redacted]" in err                                   # the echoed key was caught in the log path
    names = [p.name for p in (lab.tmp / "pcm").iterdir()]
    assert names and all((lab.tmp / "pcm" / n).stat().st_mode & 0o777 == 0o600 for n in names)
    assert results["turns"][0]["pcm_file"] in names and results["turns"][0]["pcm_bytes"] > 0


def test_tts_ab_replays_identical_text_alternates_order_and_pairs(lab, fakes, capsys):
    env_without_openai = f"ELEVENLABS_API_KEY={ELEVEN_KEY}\nELEVENLABS_VOICE_ID={VOICE}\n"
    lab.env.write_text(env_without_openai)
    code, out, err, results = run(lab, capsys, "tts-ab", "--max-turns", "4", "--seed", "3")
    assert code == 0, err
    assert not fakes.openai and len(fakes.eleven) == 4
    order = [t["variant"] for t in results["turns"]]
    assert order[0] != order[1] and order[2] != order[3] and order[0] != order[2]      # AB then BA
    by = {(t["pair"], t["variant"]): s for t, s in zip(results["turns"], fakes.eleven)}
    for pair in (0, 1):
        assert "".join(by[(pair, "sentence")].texts).replace(" ", "") == "".join(by[(pair, "clause")].texts).replace(" ", "")
        assert len(by[(pair, "clause")].texts[0]) < len(by[(pair, "sentence")].texts[0])  # clause is released first
    paired = results["paired_clause_minus_sentence"]
    assert paired["pairs_scheduled"] == 2 and paired["pairs_both_ok"] == 2 and paired["enough_pairs_for_claim"] is False
    assert paired["delta"]["first_tts_text_ms"]["n"] == 2 and results["replay_source"] == "builtin_synthetic"
    assert results["turns"][0]["metrics"]["commit_ms"] is None
    # the same seed gives the same order; a different seed may flip it
    shutil_clear(lab)
    _, _, _, again = run(lab, capsys, "tts-ab", "--max-turns", "4", "--seed", "3")
    assert [t["variant"] for t in again["turns"]] == order


def shutil_clear(lab):
    for old in lab.out.glob("*"):
        for f in old.iterdir():
            f.unlink()
        old.rmdir()


def test_tts_ab_char_cap_refuses_a_turn_before_connecting(lab, fakes, capsys):
    lab.env.write_text(f"ELEVENLABS_API_KEY={ELEVEN_KEY}\nELEVENLABS_VOICE_ID={VOICE}\n")
    code, _, _, results = run(lab, capsys, "tts-ab", "--max-turns", "4", "--max-tts-chars", "100")
    assert code == 5 and results["stop_reason"] == "tts_chars"
    assert [t["status"] for t in results["turns"]] == ["ok", "not_attempted", "not_attempted", "not_attempted"]
    assert len(fakes.eleven) == 1 and results["usage"]["elevenlabs_characters"] <= 100


def test_recorded_live_reply_replays_into_tts_ab(lab, fakes, capsys):
    rec = lab.tmp / "rec" / "replay.json"
    code, _, _, _ = run(lab, capsys, "ptt", "--max-turns", "1", "--record-replay", rec)
    data = json.loads(rec.read_text())
    assert code == 0 and rec.stat().st_mode & 0o777 == 0o600
    assert "".join(t for _, t in data["items"][0]["deltas"]) == "".join(REPLY)
    shutil_clear(lab)
    code, _, _, results = run(lab, capsys, "tts-ab", "--replay", rec, "--max-turns", "2")
    assert code == 0 and results["replay_source"] == "file" and results["usage"]["elevenlabs_characters"] > 0
    assert "".join(fakes.eleven[-1].texts).replace(" ", "") == "".join(REPLY).replace(" ", "")


def test_hands_free_makes_no_client_response_request(lab, fakes, capsys):
    fakes.b.hands_free = True
    _, _, _, results = run(lab, capsys, "hands-free", "--max-turns", "1", "--pace", "0.5")
    assert results["turns"][0]["client_response_creates"] == 0


@pytest.mark.parametrize("mode", ["ptt", "hands-free"])
def test_silent_tts_opens_only_openai_and_reports_no_pcm_latency(fakes, lab, capsys, mode):
    fakes.b.hands_free = mode == "hands-free"
    lab.env.write_text(f"OPENAI_API_KEY={OPENAI_KEY}\n")
    code, _, _, results = run(lab, capsys, mode, "--silent-tts", "--max-turns", 1)
    assert code == 0 and not fakes.eleven and len(fakes.openai) == 1
    metrics = results["turns"][0]["metrics"]
    assert results["turns"][0]["status"] == "ok"
    assert metrics["first_tts_text_ms"] is not None and metrics["first_pcm_ms"] is None


def test_hands_free_origin_is_the_voice_not_the_silent_tail():
    loud, quiet = struct.pack("<h", 9000) * (lv.CHUNK_BYTES // 2), bytes(lv.CHUNK_BYTES)
    assert lv.last_loud_chunk(quiet + loud * 3 + quiet * 5) == 3
    assert lv.last_loud_chunk(loud * 2 + quiet + loud) == 3
