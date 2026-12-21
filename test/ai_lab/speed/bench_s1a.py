"""bench.py s1a: checks the fakes and the cost arithmetic. A sequential turn is run against provider delays
`--low-ms` and `--high-ms`; own time must not follow the provider delay."""
import asyncio
import base64
import json
import random
import time

import aiohttp

from . import fakes, metrics

DESCRIPTION = "S1a self-check: own_ms of a sequential turn does not move with provider delay"
VARIANTS = ("low", "high")
STAGES = ("sdk", "http", "realtime", "tts")
TOLERANCE_MS = 15.0
DEVICE = fakes.DelayProfile(sdk_init_ms=20, camera_rpc_ms=10)


def add_arguments(parser):
    parser.add_argument("--low-ms", type=int, default=40, help="provider delay of the low variant")
    parser.add_argument("--high-ms", type=int, default=200, help="provider delay of the high variant")
    parser.add_argument("--stages", default=",".join(STAGES), help="comma list of: " + ",".join(STAGES))


async def run_sample(provider, session, trace_id, profile, stages=STAGES):
    """One turn, strictly sequential: camera, grounding request, tool turn with image, TTS. Real clock."""
    provider.set_profile(profile)
    sdk = fakes.FakeSdk(profile, trace_id=trace_id)
    metrics.mark(trace_id, metrics.SAMPLE, "begin")
    headers = {"X-Trace-Id": trace_id}
    jpeg = b""
    try:
        if "sdk" in stages:
            sdk.ChannelFactoryInitialize(0, "lo")
            client = sdk.VideoClient()
            client.Init()
            jpeg = client.GetImageSample()[1]
        if "http" in stages:
            async with session.post(provider.http_url + "/v1/responses", headers=headers,
                                    json={"input": [{"type": "input_text", "text": "find the cup"}]}) as response:
                await response.json()
        if "realtime" in stages:
            await _realtime_turn(provider, session, headers, jpeg)
        if "tts" in stages:
            async with session.ws_connect(provider.tts_url, headers=headers) as ws:
                await ws.send_json({"text": "xin chào "})
                await ws.receive_json()
                await ws.send_json({"text": ""})
                await ws.receive_json()
    finally:
        metrics.mark(trace_id, metrics.SAMPLE, "end")
        sdk.close()
    return metrics.summarize_trace(metrics.RECORDER.events(trace_id), trace_id)


async def _realtime_turn(provider, session, headers, jpeg):
    async with session.ws_connect(provider.realtime_url, headers=headers) as ws:
        await ws.send_json({"type": "input_audio_buffer.commit"})
        call_id = None
        while call_id is None:
            event = await ws.receive_json()
            for item in (event.get("response") or {}).get("output", []):
                if item.get("type") == "function_call":
                    call_id = item["call_id"]
        image = "data:image/jpeg;base64," + base64.b64encode(jpeg or b"\xff\xd8\xff\xd9").decode()
        await ws.send_json({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": call_id, "output": json.dumps({"status": "ok"})}})
        await ws.send_json({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_image", "image_url": image}]}})
        await ws.send_json({"type": "response.create"})
        while (await ws.receive_json()).get("type") != "response.done":
            pass


def aggregation_error_ms():
    """Prebuilt spans with a known answer: two 500 ms requests overlapping 300 ms, device inside the second."""
    ms = 1_000_000
    spans = [metrics.Span(100 * ms, 600 * ms, provider=True), metrics.Span(300 * ms, 800 * ms, provider=True),
             metrics.Span(750 * ms, 900 * ms, device=True)]
    got = metrics.summarize(spans, 0, 1000 * ms)
    want = {"total_ms": 1000, "fake_provider_ms": 700, "own_ms": 300, "device_ms": 100, "software_ms": 200}
    return max(abs(got[key] - value) for key, value in want.items())


async def run(ctx):
    stages = tuple(s for s in ctx.stages.split(",") if s)
    if not stages or set(stages) - set(STAGES):
        raise SystemExit("bench s1a: unknown stage in --stages")
    profiles = {"low": DEVICE.with_provider_ms(ctx.low_ms), "high": DEVICE.with_provider_ms(ctx.high_ms)}
    provider = await fakes.FakeProvider().start()
    samples = {name: [] for name in profiles}
    invalid = {name: 0 for name in profiles}
    started = time.monotonic()
    try:
        async with aiohttp.ClientSession() as session:
            for pair, order in enumerate(metrics.pair_orders(ctx.seed, ctx.pairs, profiles)):
                for name in order:
                    result = await run_sample(provider, session, "s1a-%d-%s" % (pair, name), profiles[name], stages)
                    if result["valid"]:
                        samples[name].append(result)
                    else:
                        invalid[name] += 1
    finally:
        await provider.close()
    rows = []
    for name in profiles:
        row = {"variant": name, "n": len(samples[name]), "invalid": invalid[name]}
        for key in ("total_ms", "fake_provider_ms", "own_ms", "device_ms", "software_ms"):
            row[key + "_p50"] = metrics.describe([s[key] for s in samples[name]])["p50"]
        row["own_ms_p95"] = metrics.describe([s["own_ms"] for s in samples[name]])["p95"]
        rows.append(row)
    own = {name: metrics.describe([s["own_ms"] for s in samples[name]]) for name in profiles}
    diff = None if None in (own["low"]["p50"], own["high"]["p50"]) else round(abs(own["low"]["p50"] - own["high"]["p50"]), 3)
    error = aggregation_error_ms()
    guard_attempts = len(ctx.guard.blocked()) if getattr(ctx, "guard", None) else None
    checks = {"aggregation_error_ms": round(error, 6), "aggregation_ok": error < 1.0,
              "own_p50_diff_ms": diff, "own_p50_diff_ok": diff is not None and diff <= TOLERANCE_MS,
              "invalid_samples": sum(invalid.values()), "blocked_network_attempts": guard_attempts,
              "no_real_network": guard_attempts == 0}
    ok = checks["aggregation_ok"] and checks["own_p50_diff_ok"] and not checks["invalid_samples"] and checks["no_real_network"]
    return {"ok": ok, "table": rows, "checks": checks, "stages": stages, "elapsed_s": round(time.monotonic() - started, 1),
            "provider_requests": {k: provider.count(k) for k in ("http_responses", "realtime_connect", "tts_connect")}}
