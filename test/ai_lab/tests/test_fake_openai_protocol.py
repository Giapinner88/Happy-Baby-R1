import asyncio
import random
import statistics
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "test" / "ai_lab"), str(ROOT / "assistant" / "app")]

from ai_modules.vision.grounding_verify import extract_verdict  # noqa: E402
from fake_openai.client import verifier_client  # noqa: E402
from fake_openai.core import DelayProfile, FakeProvider, PROVIDER_FIELDS  # noqa: E402
from fake_openai.profiles import lognormal_ms, make_schedule  # noqa: E402
from fake_openai.realtime import RealtimeScenario, TurnScript  # noqa: E402
from fake_openai.responses import ScriptedResponses  # noqa: E402

COMMIT = "input_audio_buffer.committed"
TRANSCRIPT = "conversation.item.input_audio_transcription.completed"
DONE = "response.done"


@asynccontextmanager
async def provider(**hooks):
    fake = await FakeProvider(**hooks).start(DelayProfile().with_provider_ms(0))
    try:
        yield fake
    finally:
        await fake.close()


def test_quantile_fit():
    rng = random.Random(20261222)
    samples = [lognormal_ms(771, 1188, rng) for _ in range(100_000)]
    assert statistics.median(samples) == pytest.approx(771, rel=.02)
    assert statistics.quantiles(samples, n=100)[94] == pytest.approx(1188, rel=.02)


def test_same_seed_same_schedule():
    assert make_schedule(7, 50, "reference") == make_schedule(7, 50, "reference")
    assert make_schedule(7, 50, "reference") != make_schedule(8, 50, "reference")


def test_paired_variants_share_provider_draws():
    row = make_schedule(7, 1, "reference")[0]
    drawn = dict(row)
    state = {"provider": FakeProvider()}
    scenario_a, scenario_b = (RealtimeScenario(TurnScript(0, text, ()), row) for text in ("a", "b"))
    for field in PROVIDER_FIELDS:
        assert scenario_a._ms(state, field) == scenario_b._ms(state, field) == drawn[field]
    with pytest.raises(TypeError):
        row["answer_ms"] = 0


@pytest.mark.parametrize("fault", ["timeout", "malformed_json", "disconnect"])
def test_fault_schedule_rows_reach_realtime(fault):
    assert fault in {row["fault"] for row in make_schedule(7, 5, "fault")}

    async def run():
        async with realtime("manual", fault) as (fake, ws):
            await send(ws, "input_audio_buffer.commit")
            if fault == "timeout":
                with pytest.raises(TimeoutError):
                    await ws.receive(timeout=.1)
            else:
                message = await ws.receive(timeout=1)
                if fault == "malformed_json":
                    assert message.data == "{"
                else:
                    assert message.type == aiohttp.WSMsgType.CLOSE
            assert fake.count("rt_commit") == 0

    asyncio.run(run())


def test_unknown_realtime_fault_is_rejected():
    with pytest.raises(ValueError):
        RealtimeScenario(TurnScript(0, "", (), fault="typo"), {})


def test_provider_timeout_has_no_retry():
    async def run():
        async with provider(responses_handler=ScriptedResponses({"timeout": "timeout"})) as fake:
            with pytest.raises(TimeoutError):
                await asyncio.to_thread(verifier_client(fake.http_url), {}, .2)
            await asyncio.sleep(.3)
            assert fake.count("http_responses") == 1

    asyncio.run(run())


@pytest.mark.parametrize("case", ["match", "mismatch", "unknown", "not_requested", "malformed_json",
                                 "wrong_schema", "extra_field", "incomplete", "refusal",
                                 "http_400", "http_429", "http_500", "timeout", "disconnect"])
def test_response_fault_matrix(case):
    async def run():
        async with provider(responses_handler=ScriptedResponses({case: case})) as fake:
            verify = verifier_client(fake.http_url)
            if case in ("match", "mismatch", "unknown", "not_requested"):
                assert set(extract_verdict(await asyncio.to_thread(verify, {}, 1)).values()) == {case}
            elif case.startswith("http_"):
                with pytest.raises(aiohttp.ClientResponseError) as caught:
                    await asyncio.to_thread(verify, {}, 1)
                assert caught.value.status == int(case[5:])
            elif case in ("timeout", "disconnect"):
                error = TimeoutError if case == "timeout" else aiohttp.ServerDisconnectedError
                with pytest.raises(error):
                    await asyncio.to_thread(verify, {}, .2)
            else:
                with pytest.raises(ValueError):
                    extract_verdict(await asyncio.to_thread(verify, {}, 1))
            assert fake.count("http_responses") == 1

    asyncio.run(run())


@asynccontextmanager
async def realtime(mode, fault="none", **timing):
    script = TurnScript(10, "scripted", ("hello", " world"), fault=fault)
    scenario = RealtimeScenario(script, timing)
    async with provider(realtime_handler=scenario) as fake, aiohttp.ClientSession() as session:
        async with session.ws_connect(fake.realtime_url) as ws:
            turn = {"type": "semantic_vad"} if mode == "semantic" else None
            await ws.send_json({"type": "session.update", "session": {"audio": {"input": {"turn_detection": turn}}}})
            assert (await event(ws))["type"] == "session.updated"
            yield fake, ws


async def event(ws):
    return await ws.receive_json(timeout=2)


async def send(ws, kind, **fields):
    await ws.send_json({"type": kind, **fields})


async def until(ws, kind):
    while True:
        message = await event(ws)
        if message["type"] == kind:
            return message


def test_semantic_mode_rejects_client_commit():
    async def run():
        async with realtime("semantic") as (fake, ws):
            await send(ws, "input_audio_buffer.commit")
            assert (await event(ws))["error"]["code"] == "client_commit_in_semantic_mode"
            await send(ws, "input_audio_buffer.append")
            await until(ws, COMMIT)
            assert (await until(ws, DONE))["response"]["output_text"] == "hello world"
        assert fake.count("rt_commit") == fake.count("rt_final") == 1
        assert fake.count("rt_create") == 0

    asyncio.run(run())


def test_manual_mode_never_auto_commits():
    async def run():
        async with realtime("manual") as (fake, ws):
            await send(ws, "input_audio_buffer.append")
            await until(ws, "input_audio_buffer.speech_stopped")
            with pytest.raises(TimeoutError):
                await ws.receive_json(timeout=.05)
            assert fake.count("rt_commit") == 0
            await send(ws, "input_audio_buffer.commit")
            assert (await event(ws))["type"] == COMMIT
            assert (await event(ws))["type"] == TRANSCRIPT
            with pytest.raises(TimeoutError):
                await ws.receive_json(timeout=.05)
            await send(ws, "response.create")
            await until(ws, DONE)
        assert fake.count("rt_create") == fake.count("rt_final") == 1

    asyncio.run(run())


def test_no_final_transcript_before_commit():
    async def run():
        async with realtime("manual", transcript_ms=0) as (_, ws):
            await send(ws, "input_audio_buffer.append")
            await until(ws, "input_audio_buffer.speech_stopped")
            with pytest.raises(TimeoutError):
                await ws.receive_json(timeout=.05)
            await send(ws, "input_audio_buffer.commit")
            assert (await event(ws))["type"] == COMMIT
            assert (await event(ws))["type"] == TRANSCRIPT

    asyncio.run(run())


def test_provider_spans_overlap_without_double_count(monkeypatch):
    from speed import metrics

    marks = []

    def mark(trace, stage, edge, **fields):
        marks.append((stage, edge))

    monkeypatch.setattr(metrics, "mark", mark)

    async def run():
        async with realtime("manual", commit_ms=30, transcript_ms=250, answer_ms=30) as (_, ws):
            await send(ws, "input_audio_buffer.commit")
            await send(ws, "response.create")
            assert (await event(ws))["type"] == COMMIT
            await until(ws, DONE)
            assert (await event(ws))["type"] == TRANSCRIPT
            assert marks.index(("rt_transcript", "begin")) < marks.index(("rt_answer", "end"))
            assert marks.index(("rt_answer", "end")) < marks.index(("rt_transcript", "end"))

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["tool_before_transcript", "transcript_before_tool"])
def test_tool_order_and_followup(fault):
    async def run():
        async with realtime("semantic", fault) as (fake, ws):
            await send(ws, "input_audio_buffer.append")
            await until(ws, COMMIT)
            sequence = []
            while len(sequence) < 2:
                message = await event(ws)
                if message["type"] in (DONE, TRANSCRIPT):
                    sequence.append(message["type"])
            assert sequence == ([DONE, TRANSCRIPT] if fault == "tool_before_transcript" else [TRANSCRIPT, DONE])
            await send(ws, "response.create")
            assert (await event(ws))["error"]["code"] == "missing_image_or_tool_output"
            await send(ws, "conversation.item.create", item={"type": "function_call_output", "call_id": "call_1"})
            await send(ws, "conversation.item.create", item={"content": [{"type": "input_image"}]})
            await send(ws, "response.create")
            assert (await until(ws, DONE))["response"]["status"] == "completed"
        assert all(fake.count(kind) == 1 for kind in ("rt_tool", "rt_tool_result", "rt_image", "rt_final"))

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["duplicate_event", "cancel_before_commit", "disconnect_after_commit",
                                  "late_commit", "late_transcript"])
def test_realtime_commit_faults(fault):
    async def run():
        async with realtime("semantic", fault) as (fake, ws):
            await send(ws, "input_audio_buffer.append")
            await until(ws, "input_audio_buffer.speech_stopped")
            if fault == "cancel_before_commit":
                assert (await event(ws))["response"]["status"] == "cancelled"
                assert fake.count("rt_commit") == 0
                return
            if fault == "late_commit":
                with pytest.raises(TimeoutError):
                    await ws.receive_json(timeout=.05)
            assert (await event(ws))["type"] == COMMIT
            if fault == "duplicate_event":
                assert (await event(ws))["type"] == COMMIT
                assert fake.count("rt_commit") == 1
            elif fault == "disconnect_after_commit":
                assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.CLOSE
            elif fault == "late_transcript":
                await until(ws, DONE)
                assert (await event(ws))["type"] == TRANSCRIPT

    asyncio.run(run())


def test_response_cancel_counts_once():
    async def run():
        async with realtime("manual", answer_ms=1000) as (fake, ws):
            await send(ws, "input_audio_buffer.commit")
            await until(ws, COMMIT)
            await send(ws, "response.create")
            await send(ws, "response.cancel")
            assert (await until(ws, DONE))["response"]["status"] == "cancelled"
            assert fake.count("rt_cancelled") == 1
            assert fake.count("rt_final") == 0

    asyncio.run(run())


def test_semantic_pause_can_end_the_scripted_turn():
    async def run():
        script = TurnScript(1000, "scripted", ("answer",), ((10, 50),))
        scenario = RealtimeScenario(script, {"mode": "semantic", "commit_ms": 20})
        async with provider(realtime_handler=scenario) as fake, aiohttp.ClientSession() as session:
            async with session.ws_connect(fake.realtime_url) as ws:
                await send(ws, "input_audio_buffer.append")
                stopped = await until(ws, "input_audio_buffer.speech_stopped")
                assert stopped["audio_end_ms"] == 10
                await until(ws, COMMIT)

    asyncio.run(run())


def test_verifier_does_not_follow_redirects(monkeypatch):
    from aiohttp import web

    attempts = []

    async def redirect(request, fake):
        attempts.append(request.query.get("redirected"))
        raise web.HTTPTemporaryRedirect(location=fake.http_url + "/v1/responses?redirected=1")

    async def run():
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        async with provider(responses_handler=redirect) as fake:
            with pytest.raises(aiohttp.ClientResponseError) as caught:
                await asyncio.to_thread(verifier_client(fake.http_url), {}, 1)
            assert caught.value.status == 307
            assert attempts == [None]

    asyncio.run(run())
