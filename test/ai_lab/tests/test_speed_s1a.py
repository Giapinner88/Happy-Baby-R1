"""S1a: fake provider, fake SDK, network guard and cost arithmetic of the speed lab."""
import asyncio
import json
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import aiohttp
import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
from speed import bench, bench_s1a, fakes, metrics  # noqa: E402

MS = 1_000_000


def drive(coro):
    return asyncio.run(coro)


def test_union_overlapping_requests():
    spans = [metrics.Span(0, 500 * MS, provider=True), metrics.Span(200 * MS, 700 * MS, provider=True)]
    got = metrics.summarize(spans, 0, 1000 * MS)
    assert got["fake_provider_ms"] == 700 and got["own_ms"] == 300  # 500 + 500 - 300 overlap
    assert metrics.summarize(spans, 100 * MS, 600 * MS)["fake_provider_ms"] == 500  # clipped to the window
    nested = spans + [metrics.Span(250 * MS, 300 * MS, provider=True), metrics.Span(700 * MS, 800 * MS, provider=True)]
    assert metrics.summarize(nested, 0, 1000 * MS)["fake_provider_ms"] == 800  # touching and nested spans


def test_device_time_stays_in_own_time_and_splits_out_of_software():
    spans = [metrics.Span(0, 400 * MS, provider=True), metrics.Span(300 * MS, 500 * MS, device=True),
             metrics.Span(600 * MS, 650 * MS, device=True)]
    got = metrics.summarize(spans, 0, 1000 * MS)
    assert got["own_ms"] == 600 and got["device_ms"] == 150 and got["software_ms"] == 450
    assert got["own_ms"] == got["device_ms"] + got["software_ms"]


def test_summary_from_marks_is_exact_to_a_millisecond():
    assert bench_s1a.aggregation_error_ms() < 1.0
    ticks = iter(range(0, 10**12, 100 * MS))
    recorder = metrics.Recorder(clock=lambda: next(ticks))
    recorder.mark("t", "sample", "begin")
    recorder.mark("t", "http", "begin", provider=True, span=1)
    recorder.mark("t", "http", "begin", provider=True, span=2)
    recorder.mark("t", "http", "end", provider=True, span=1)
    recorder.mark("t", "http", "end", provider=True, span=2)
    recorder.mark("t", "sample", "end")
    got = metrics.summarize_trace(recorder.events(), "t")
    assert got["valid"] and got["total_ms"] == 500 and got["fake_provider_ms"] == 300 and got["own_ms"] == 200


def test_missing_provider_mark_invalidates_the_sample_instead_of_guessing():
    ticks = iter(range(0, 10**12, 100 * MS))
    recorder = metrics.Recorder(clock=lambda: next(ticks))
    recorder.mark("t", "sample", "begin")
    recorder.mark("t", "http", "begin", provider=True, span=1)
    recorder.mark("t", "sample", "end")
    got = metrics.summarize_trace(recorder.events(), "t")
    assert not got["valid"] and got["own_ms"] is None and got["bad"][0]["reason"] == "missing_end"
    with pytest.raises(ValueError):
        recorder.mark("t", "x", "middle")


def test_delay_profile_rejects_bad_values():
    assert fakes.DelayProfile().tts_ms == 150
    for bad in (-1, 30001, 1.5, "5", True, None):
        with pytest.raises(ValueError):
            fakes.DelayProfile(tts_ms=bad)
    assert fakes.DelayProfile().with_provider_ms(7).answer_ms == 7


def test_provider_delay_invariance(tmp_path):
    """Provider delay 100 -> 600 ms moves the provider time, not the own time of a sequential turn."""
    stages = ("sdk", "http", "tts")
    device = fakes.DelayProfile(sdk_init_ms=20, camera_rpc_ms=10)

    async def go():
        provider = await fakes.FakeProvider().start()
        out = {100: [], 600: []}
        try:
            async with aiohttp.ClientSession() as session:
                for pair in range(3):
                    for ms in ((100, 600) if pair % 2 else (600, 100)):
                        out[ms].append(await bench_s1a.run_sample(
                            provider, session, "inv-%d-%d" % (pair, ms), device.with_provider_ms(ms), stages))
        finally:
            await provider.close()
        return out
    out = drive(go())
    assert all(s["valid"] for runs in out.values() for s in runs)
    own = {ms: metrics.describe([s["own_ms"] for s in runs])["p50"] for ms, runs in out.items()}
    assert abs(own[100] - own[600]) <= 15, own
    assert metrics.describe([s["fake_provider_ms"] for s in out[600]])["p50"] >= 1150  # http + tts at 600 ms each
    assert metrics.describe([s["fake_provider_ms"] for s in out[100]])["p50"] < 300


def test_network_is_loopback_only(tmp_path):
    original = socket.getaddrinfo
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    child = textwrap.dedent("""
        import socket, sys
        out = []
        for host, port in (("192.0.2.1", 9), ("example.invalid", 80), ("127.0.0.1", int(sys.argv[1]))):
            try:
                socket.create_connection((host, port), timeout=1).close()
                out.append("ok")
            except Exception as error:
                out.append(type(error).__name__)
        print(",".join(out))
    """)
    try:
        with fakes.loopback_only(tmp_path / "guard") as guard:
            for address in (("192.0.2.1", 9), ("203.0.113.5", 443)):
                with pytest.raises(PermissionError):
                    socket.create_connection(address, timeout=1)
            with pytest.raises(PermissionError):
                socket.getaddrinfo("example.com", 443)
            with pytest.raises(PermissionError):
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("198.51.100.1", 53))
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            socket.create_connection(("localhost", port), timeout=1).close()
            before = len(guard.blocked())
            run = subprocess.run([sys.executable, "-c", child, str(port)], capture_output=True, text=True, timeout=30)
            assert run.stdout.strip() == "NetworkBlocked,NetworkBlocked,ok", run.stdout + run.stderr
            assert len(guard.blocked()) == before + 2  # the children's attempts are logged too
        assert socket.getaddrinfo is original  # the patch is gone afterwards
    finally:
        server.close()


def test_provider_and_clients_work_under_the_guard(tmp_path):
    async def go():
        with fakes.loopback_only(tmp_path / "guard") as guard:
            provider = await fakes.FakeProvider().start(fakes.DelayProfile().with_provider_ms(1))
            try:
                async with aiohttp.ClientSession() as session:
                    result = await bench_s1a.run_sample(provider, session, "g", fakes.DelayProfile(
                        sdk_init_ms=1, camera_rpc_ms=1).with_provider_ms(1))
            finally:
                await provider.close()
            return result, guard.blocked()
    result, blocked = drive(go())
    assert result["valid"] and blocked == []


def test_fake_sdk_never_reads_without_request():
    sdk = fakes.FakeSdk(fakes.DelayProfile(sdk_init_ms=1, camera_rpc_ms=1))
    try:
        client = sdk.VideoClient()
        with pytest.raises(RuntimeError):
            client.Init()  # the channel is not up yet
        sdk.ChannelFactoryInitialize(0, "lo")
        subscriber = sdk.ChannelSubscriber("rt/lowstate", None)
        seen = []
        subscriber.Init(seen.append, 10)
        client.SetTimeout(0.5)
        client.Init()
        time.sleep(0.1)
        assert sdk.count("GetImageSample") == 0 and seen  # init and LowState traffic read no image
        with pytest.raises(RuntimeError):
            sdk.depth_engine().infer()  # an unloaded engine cannot infer
        code, data = client.GetImageSample()
        assert (code, data[:2], data[-2:]) == (0, b"\xff\xd8", b"\xff\xd9") and sdk.count("GetImageSample") == 1
    finally:
        sdk.close()


def test_fake_sdk_engine_owner_and_module_install():
    sdk = fakes.FakeSdk(fakes.DelayProfile(depth_load_ms=1, depth_infer_ms=1, sdk_init_ms=1, camera_rpc_ms=1))
    first, second = sdk.depth_engine(), sdk.depth_engine()
    first.load()
    second.load()
    assert sdk.max_live_engines == 2 and sdk.count("engine_load") == 2
    first.close()
    second.close()
    assert sdk.live_engines == 0
    owner = sdk.owner()
    owner.acquire("a")
    with pytest.raises(RuntimeError):
        owner.acquire("b")
    owner.release("a")
    before = sys.modules.get("unitree_sdk2py")
    with sdk.install_modules():
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient
        ChannelFactoryInitialize(0, "lo")
        client = VideoClient()
        client.Init()
        assert client.GetImageSample()[0] == 0
    assert sys.modules.get("unitree_sdk2py") is before
    sdk.close()


async def _events_until(ws, predicate, limit=10):
    seen = []
    while len(seen) < limit:
        event = await asyncio.wait_for(ws.receive_json(), 10)
        seen.append(event)
        if predicate(event):
            return seen
    raise AssertionError("not reached: %r" % seen)


def _tool_call(event):
    return next((i for i in (event.get("response") or {}).get("output", []) if i.get("type") == "function_call"), None)


@pytest.mark.parametrize("order", ["before", "after"])
def test_realtime_answer_only_after_image_and_matching_output(order):
    async def go():
        provider = await fakes.FakeProvider().start(fakes.DelayProfile().with_provider_ms(5), {"transcript_order": order})
        try:
            async with aiohttp.ClientSession() as session, session.ws_connect(provider.realtime_url) as ws:
                await ws.send_json({"type": "input_audio_buffer.commit"})
                first = await _events_until(ws, lambda e: _tool_call(e))
                kinds = [e["type"] for e in first]
                assert ("conversation.item.input_audio_transcription.completed" in kinds) == (order == "before")
                call_id = _tool_call(first[-1])["call_id"]
                # output without an image, then a wrong call_id with an image: both refused
                await ws.send_json({"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": call_id}})
                await ws.send_json({"type": "response.create"})
                assert (await _events_until(ws, lambda e: e["type"] == "error"))[-1]["error"]["code"] == "missing_image_or_tool_output"
                image = {"type": "conversation.item.create", "item": {"type": "message", "role": "user", "content": [
                    {"type": "input_image", "image_url": "data:image/jpeg;base64,/9j/2Q=="}]}}
                await ws.send_json(image)
                await ws.send_json({"type": "response.create"})  # image and the right output are now both there
                done = await _events_until(ws, lambda e: e["type"] == "response.done")
                assert [e["delta"] for e in done if e["type"] == "response.output_text.delta"] == ["Tôi thấy ", "một chiếc cốc."]
        finally:
            await provider.close()
    drive(go())


def test_realtime_wrong_call_id_never_answers():
    async def go():
        provider = await fakes.FakeProvider().start(fakes.DelayProfile().with_provider_ms(2))
        try:
            async with aiohttp.ClientSession() as session, session.ws_connect(provider.realtime_url) as ws:
                await ws.send_json({"type": "input_audio_buffer.commit"})
                await _events_until(ws, lambda e: _tool_call(e))
                await ws.send_json({"type": "conversation.item.create", "item": {
                    "type": "function_call_output", "call_id": "other"}})
                await ws.send_json({"type": "conversation.item.create", "item": {"type": "message", "content": [
                    {"type": "input_image", "image_url": "data:image/jpeg;base64,/9j/2Q=="}]}})
                await ws.send_json({"type": "response.create"})
                assert (await _events_until(ws, lambda e: e["type"] in ("error", "response.done")))[-1]["type"] == "error"
        finally:
            await provider.close()
    drive(go())


@pytest.mark.parametrize("fault", ["realtime_error", "disconnect_after_commit"])
def test_realtime_error_and_disconnect(fault):
    async def go():
        provider = await fakes.FakeProvider().start(fakes.DelayProfile().with_provider_ms(2), {"fault": fault})
        try:
            async with aiohttp.ClientSession() as session, session.ws_connect(provider.realtime_url) as ws:
                await ws.send_json({"type": "input_audio_buffer.commit"})
                if fault == "realtime_error":
                    assert (await _events_until(ws, lambda e: e["type"] == "error"))[-1]["error"]["code"] == "server_error"
                else:
                    await _events_until(ws, lambda e: e["type"] == "input_audio_buffer.committed")
                    assert (await ws.receive(timeout=5)).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
        finally:
            await provider.close()
    drive(go())


def test_realtime_cancel_ends_the_provider_span_as_cancelled():
    async def go():
        provider = await fakes.FakeProvider().start(fakes.DelayProfile(answer_ms=3000))
        try:
            async with aiohttp.ClientSession() as session, session.ws_connect(provider.realtime_url, headers={"X-Trace-Id": "cx"}) as ws:
                await ws.send_json({"type": "response.create"})
                await asyncio.sleep(0.1)
                await ws.send_json({"type": "response.cancel"})
                done = await _events_until(ws, lambda e: e["type"] == "response.done")
                assert done[-1]["response"]["status"] == "cancelled"
        finally:
            await provider.close()
    drive(go())
    spans, bad = metrics.spans_from_events(metrics.RECORDER.events("cx"))
    assert not bad and [s.status for s in spans] == ["cancelled"] and spans[0].provider


def test_http_provider_spans_status_and_client_abort():
    async def go():
        provider = await fakes.FakeProvider().start(fakes.DelayProfile(grounding_ms=3000), {"http_status": 500})
        try:
            async with aiohttp.ClientSession() as session:
                try:
                    await session.post(provider.http_url + "/v1/responses", json={}, headers={"X-Trace-Id": "ab"},
                                       timeout=aiohttp.ClientTimeout(total=0.2))
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(0.2)
                provider.set_profile(fakes.DelayProfile(grounding_ms=1), {"http_status": 500})
                async with session.post(provider.http_url + "/v1/responses", json={}, headers={"X-Trace-Id": "err"}) as r:
                    assert r.status == 500
        finally:
            await provider.close()
        return provider
    provider = drive(go())
    aborted, _ = metrics.spans_from_events(metrics.RECORDER.events("ab"))
    assert [s.status for s in aborted] == ["cancelled"]  # a closed connection still closes the span
    assert provider.count("http_responses") == 2


def test_tts_stream_and_disconnect():
    async def go(fault):
        provider = await fakes.FakeProvider().start(fakes.DelayProfile(tts_ms=5), {"fault": fault})
        try:
            async with aiohttp.ClientSession() as session, session.ws_connect(provider.tts_url) as ws:
                await ws.send_json({"text": "xin chào "})
                first = await asyncio.wait_for(ws.receive(), 5)
                return first.type, (json.loads(first.data) if first.type == aiohttp.WSMsgType.TEXT else None)
        finally:
            await provider.close()
    kind, data = drive(go(None))
    assert kind == aiohttp.WSMsgType.TEXT and data["isFinal"] is False and data["audio"]
    assert drive(go("tts_disconnect"))[0] in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)


def test_trace_file_collects_marks_of_a_child_process(tmp_path, monkeypatch):
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setenv(metrics.TRACE_ENV, str(trace))
    child = "import sys; sys.path.insert(0, %r); from speed import metrics; metrics.mark('c', 'x', 'point', turn_id=3, k=1)" % str(LAB)
    subprocess.run([sys.executable, "-c", child], check=True, timeout=30)
    metrics.RECORDER.mark("c", "y", "point")
    events = metrics.load_events(trace)
    assert [e["stage"] for e in events] == ["x", "y"] and events[0]["turn_id"] == 3 and events[0]["task_id"] is None
    assert events[0]["pid"] != events[1]["pid"] and events[0]["fields"] == {"k": 1}
    assert {"trace_id", "task_id", "turn_id", "view_id", "stage", "edge", "monotonic_ns", "pid", "provider",
            "status"} <= set(events[0])


def test_bench_loads_modules_by_name_without_editing_bench(tmp_path, capsys):
    (tmp_path / "bench_zzdemo.py").write_text(textwrap.dedent("""
        DESCRIPTION = "demo"
        VARIANTS = ("a", "b")
        def add_arguments(parser):
            parser.add_argument("--n", type=int, default=2)
        async def run(ctx):
            return {"ok": ctx.n == 2, "table": [{"variants": ",".join(ctx.variants), "pairs": ctx.pairs}], "seed": ctx.seed}
    """))
    (tmp_path / "bench_zzbroken.py").write_text("raise RuntimeError('boom')\n")
    out = tmp_path / "out"
    assert bench.main(["zzdemo", "--variant", "a,b", "--pairs", "4", "--out", str(out)], extra_dirs=[tmp_path]) == 0
    report = json.loads((out / "zzdemo.json").read_text())
    assert report["result"]["table"] == [{"variants": "a,b", "pairs": 4}] and report["seed"] == 1
    assert bench.main(["zzdemo", "--n", "3", "--out", str(out)], extra_dirs=[tmp_path]) == 1
    assert bench.main(["zzbroken"], extra_dirs=[tmp_path]) == 3
    assert bench.main(["nosuch"], extra_dirs=[tmp_path]) == 2
    with pytest.raises(SystemExit):
        bench.main(["zzdemo", "--variant", "c", "--out", str(out)], extra_dirs=[tmp_path])
    assert bench.main(["list"], extra_dirs=[tmp_path]) == 0
    listing = capsys.readouterr().out
    assert "s1a" in listing and "demo" in listing and "IMPORT FAILED" in listing
    assert "s1a" in bench.discover()


def test_bench_s1a_command_runs_end_to_end(tmp_path):
    out = tmp_path / "run"
    code = bench.main(["s1a", "--pairs", "3", "--low-ms", "10", "--high-ms", "60", "--out", str(out)])
    report = json.loads((out / "s1a.json").read_text())["result"]
    assert code == 0 and report["ok"], report
    assert report["checks"]["blocked_network_attempts"] == 0 and report["provider_requests"]["http_responses"] == 6
    assert [row["variant"] for row in report["table"]] == ["low", "high"] and all(r["invalid"] == 0 for r in report["table"])
