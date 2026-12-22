"""Loopback-only fakes of the speed lab: provider servers, SDK doubles and the network guard."""
import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import io
import itertools
import json
import os
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

from aiohttp import WSMsgType, web

from speed import metrics

from .security import HOST, validate_authorization, validate_bind, validate_environment


@web.middleware
async def _authorize(request, handler):
    try:
        for value in request.headers.getall("Authorization", []):
            validate_authorization(value)
    except ValueError:
        raise web.HTTPUnauthorized() from None
    return await handler(request)


PROVIDER_FIELDS = ("commit_ms", "transcript_ms", "tool_ms", "answer_ms", "grounding_ms", "tts_ms")


@dataclasses.dataclass(frozen=True)
class DelayProfile:
    """Assumed delays for tests only, not a forecast. Every field is an int in 0..30000 ms."""
    commit_ms: int = 50
    transcript_ms: int = 80
    tool_ms: int = 200
    answer_ms: int = 400
    grounding_ms: int = 500
    tts_ms: int = 150
    sdk_init_ms: int = 250
    camera_rpc_ms: int = 80
    head_settle_ms: int = 300
    depth_load_ms: int = 800
    depth_infer_ms: int = 30

    def __post_init__(self):
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or not 0 <= value <= 30000:
                raise ValueError("%s must be an int in 0..30000, got %r" % (field.name, value))

    def replace(self, **changes):
        return dataclasses.replace(self, **changes)

    def with_provider_ms(self, ms):
        return self.replace(**{name: ms for name in PROVIDER_FIELDS})


DEFAULT_SCRIPT = {
    "transcript_text": "bạn nhìn thấy gì",
    "transcript_order": "after",  # the transcript event arrives "before" or "after" the tool call
    "tool": {"name": "inspect_camera", "call_id": "call_1", "arguments": "{}"},  # None: answer without a tool
    "answer_deltas": ["Tôi thấy ", "một chiếc cốc."],
    "http_text": "một chiếc cốc",
    "http_status": 200,
    "fault": None,  # realtime_error, disconnect_after_commit, disconnect_during_answer, tts_disconnect
}


class FakeProvider:
    """One local server for /v1/responses, the Realtime WebSocket and a TTS stream, in its own thread."""

    def __init__(self, *, responses_handler=None, realtime_handler=None):
        self.responses_handler = responses_handler
        self.realtime_handler = realtime_handler
        self.profile, self.script, self.log = DelayProfile(), dict(DEFAULT_SCRIPT), []
        self.port, self._loop, self._runner, self._thread, self._ids = None, None, None, None, itertools.count(1)

    async def start(self, profile=None, script=None):
        validate_environment(os.environ)
        validate_bind(HOST, 0)
        self.set_profile(profile or DelayProfile(), script)
        ready, failure = threading.Event(), []
        self._thread = threading.Thread(target=self._serve, args=(ready, failure), name="fake-provider", daemon=True)
        self._thread.start()
        await asyncio.get_running_loop().run_in_executor(None, ready.wait, 10)
        if failure or self.port is None:
            raise RuntimeError("fake provider did not start: %r" % failure)
        return self

    def set_profile(self, profile, script=None):
        self.profile = profile
        self.script = {**DEFAULT_SCRIPT, **(script or {})}

    async def close(self):
        if self._loop is None:
            return
        loop, thread = self._loop, self._thread
        self._loop = None
        asyncio.run_coroutine_threadsafe(self._runner.cleanup(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        await asyncio.get_running_loop().run_in_executor(None, thread.join, 10)

    @property
    def http_url(self):
        return "http://%s:%d" % (HOST, self.port)

    @property
    def realtime_url(self):
        return "ws://%s:%d/v1/realtime" % (HOST, self.port)

    @property
    def tts_url(self):
        return "ws://%s:%d/v1/text-to-speech/voice/stream-input" % (HOST, self.port)

    def count(self, kind):
        return sum(1 for entry in self.log if entry["kind"] == kind)

    def _serve(self, ready, failure):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            app = web.Application(middlewares=[_authorize])
            app.router.add_post("/v1/responses", self._responses)
            app.router.add_get("/v1/realtime", self._realtime)
            app.router.add_get("/v1/text-to-speech/{voice}/stream-input", self._tts)
            self._runner = web.AppRunner(app, handle_signals=False, handler_cancellation=True)
            loop.run_until_complete(self._runner.setup())
            site = web.TCPSite(self._runner, HOST, 0)
            loop.run_until_complete(site.start())
            self.port = self._runner.addresses[0][1]
            self._loop = loop
        except BaseException as error:
            failure.append(repr(error))
            ready.set()
            return
        ready.set()
        loop.run_forever()
        loop.close()

    def _note(self, kind, trace, **fields):
        self.log.append({"kind": kind, "trace_id": trace, "monotonic_ns": time.monotonic_ns(), **fields})

    @contextlib.asynccontextmanager
    async def _span(self, trace, stage):
        span, status = next(self._ids), "ok"
        metrics.mark(trace, stage, "begin", provider=True, span=span)
        try:
            yield
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except BaseException:
            status = "error"
            raise
        finally:
            metrics.mark(trace, stage, "end", provider=True, span=span, status=status)

    @staticmethod
    def _trace(request):
        return request.headers.get("X-Trace-Id") or request.query.get("trace") or "untraced"

    async def _responses(self, request):
        if self.responses_handler is not None:
            return await self.responses_handler(request, self)
        trace, script = self._trace(request), self.script
        body = await request.json()
        images = json.dumps(body).count("input_image")  # the bytes are not kept
        self._note("http_responses", trace, images=images, size=request.content_length)
        async with self._span(trace, "http_responses"):
            await asyncio.sleep(self.profile.grounding_ms / 1000)
        if script["http_status"] != 200:
            return web.json_response({"error": {"message": "fake provider error"}}, status=script["http_status"])
        text = script["http_text"]
        return web.json_response({"id": "resp_fake", "output_text": text, "output": [
            {"type": "message", "content": [{"type": "output_text", "text": text}]}]})

    async def _play(self, ws, trace, stage, steps):
        """Send (delay_ms, message) steps. The last message goes out after the provider span has ended."""
        async with self._span(trace, stage):
            for delay, message in steps[:-1]:
                await asyncio.sleep(delay / 1000)
                await ws.send_json(message)
            await asyncio.sleep(steps[-1][0] / 1000)
        await ws.send_json(steps[-1][1])

    async def _realtime(self, request):
        ws, trace = web.WebSocketResponse(), self._trace(request)
        await ws.prepare(request)
        state = {"call_id": None, "outputs": set(), "images": 0, "tasks": []}
        self._note("realtime_connect", trace)
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    event = json.loads(message.data)
                except ValueError:
                    await ws.send_json({"type": "error", "error": {"code": "invalid_json"}})
                    continue
                await self._realtime_event(ws, trace, state, event)
        finally:
            for task in state["tasks"]:
                task.cancel()
            await asyncio.gather(*state["tasks"], return_exceptions=True)
        return ws

    async def _realtime_event(self, ws, trace, state, event):
        kind = event.get("type")
        self._note("realtime_event", trace, type=kind)
        if self.realtime_handler is not None:
            state["provider"] = self
            await self.realtime_handler(ws, trace, state, event)
            return
        if kind == "input_audio_buffer.commit":
            state["tasks"].append(asyncio.ensure_future(self._first_response(ws, trace, state)))
        elif kind == "conversation.item.create":
            item = event.get("item") or {}
            if item.get("type") == "function_call_output":
                state["outputs"].add(item.get("call_id"))
            for part in item.get("content") or []:
                if part.get("type") == "input_image":
                    state["images"] += 1
        elif kind == "response.create":
            if state["call_id"] is not None and not (state["call_id"] in state["outputs"] and state["images"]):
                await ws.send_json({"type": "error", "error": {"code": "missing_image_or_tool_output",
                                                              "call_id": state["call_id"]}})
                return
            state["call_id"] = None
            state["tasks"].append(asyncio.ensure_future(self._answer(ws, trace)))
        elif kind == "response.cancel":
            task = state["tasks"][-1] if state["tasks"] else None
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await ws.send_json({"type": "response.done", "response": {"status": "cancelled", "output": []}})

    async def _first_response(self, ws, trace, state):
        profile, script = self.profile, self.script
        transcript = {"type": "conversation.item.input_audio_transcription.completed",
                      "item_id": "item_1", "transcript": script["transcript_text"]}
        committed = {"type": "input_audio_buffer.committed", "item_id": "item_1"}
        fault = script["fault"]
        try:
            if fault == "realtime_error":
                steps = [(profile.commit_ms, committed), (0, {"type": "error", "error": {"code": "server_error"}})]
            elif fault == "disconnect_after_commit":
                steps = [(profile.commit_ms, committed), (0, None)]
            elif script["tool"] is None:
                steps = [(profile.commit_ms, committed), (profile.transcript_ms, transcript)]
                steps += self._answer_steps(profile.answer_ms)
            else:
                tool = script["tool"]
                call = {"type": "response.done", "response": {"status": "completed", "output": [
                    {"type": "function_call", "name": tool["name"], "call_id": tool["call_id"],
                     "arguments": tool["arguments"]}]}}
                state["call_id"] = tool["call_id"]
                if script["transcript_order"] == "before":
                    steps = [(profile.commit_ms, committed), (profile.transcript_ms, transcript), (profile.tool_ms, call)]
                else:
                    steps = [(profile.commit_ms, committed), (profile.tool_ms, call), (profile.transcript_ms, transcript)]
            if steps[-1][1] is None:
                async with self._span(trace, "rt_response1"):
                    await asyncio.sleep(profile.commit_ms / 1000)
                    await ws.send_json(committed)
                await ws.close()
                return
            await self._play(ws, trace, "rt_response1", steps)
        except (ConnectionResetError, RuntimeError):
            pass  # the client went away

    def _answer_steps(self, first_delay_ms, deltas=None):
        if deltas is None:
            deltas = self.script["answer_deltas"]
        steps = [(first_delay_ms, {"type": "response.created", "response": {"status": "in_progress"}})]
        steps += [(0, {"type": "response.output_text.delta", "delta": text}) for text in deltas]
        steps.append((0, {"type": "response.done", "response": {"status": "completed", "output": [], "output_text": "".join(deltas)}}))
        return steps

    async def _answer(self, ws, trace):
        try:
            if self.script["fault"] == "disconnect_during_answer":
                async with self._span(trace, "rt_answer"):
                    await asyncio.sleep(self.profile.answer_ms / 1000)
                await ws.close()
                return
            await self._play(ws, trace, "rt_answer", self._answer_steps(self.profile.answer_ms))
        except (ConnectionResetError, RuntimeError):
            pass

    async def _tts(self, request):
        ws, trace = web.WebSocketResponse(), self._trace(request)
        await ws.prepare(request)
        self._note("tts_connect", trace)
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            text = json.loads(message.data).get("text", "")
            self._note("tts_text", trace, chars=len(text))
            if text == "":
                await ws.send_json({"isFinal": True})
                break
            if self.script["fault"] == "tts_disconnect":
                await ws.close()
                break
            async with self._span(trace, "tts_chunk"):
                await asyncio.sleep(self.profile.tts_ms / 1000)
            await ws.send_json({"audio": base64.b64encode(b"\0" * 960).decode(), "isFinal": False})
        return ws


def make_jpeg(width=64, height=48, seed=0):
    from PIL import Image
    image = Image.new("RGB", (width, height), (seed * 37 % 256, 90, 160))
    image.putpixel((seed % width, seed % height), (255, 255, 255))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def write_jpeg(directory, name="frame.jpg", **kwargs):
    path = Path(directory) / name
    path.write_bytes(make_jpeg(**kwargs))
    return path


class FakeSdk:
    """Doubles of the Unitree SDK, the depth engine and the owner. Records every call; sleeps the profile delays."""

    def __init__(self, profile=None, jpeg=None, trace_id="sdk"):
        self.profile, self.jpeg, self.trace_id = profile or DelayProfile(), jpeg or make_jpeg(), trace_id
        self.calls, self.channel_ready = [], False
        self.live_engines = self.max_live_engines = 0
        self.holder = None
        self._lock, self._stop, self._threads = threading.Lock(), threading.Event(), []

    def record(self, name, **fields):
        entry = {"name": name, "monotonic_ns": time.monotonic_ns(), "thread": threading.get_ident(), **fields}
        with self._lock:
            self.calls.append(entry)
        return entry

    def count(self, name):
        with self._lock:
            return sum(1 for entry in self.calls if entry["name"] == name)

    def _device_sleep(self, stage, ms):
        span = "%s-%d" % (stage, len(self.calls))
        metrics.mark(self.trace_id, stage, "begin", device=True, span=span)
        try:
            time.sleep(ms / 1000)
        finally:
            metrics.mark(self.trace_id, stage, "end", device=True, span=span)

    def ChannelFactoryInitialize(self, domain=0, interface=None):
        self.record("ChannelFactoryInitialize", domain=domain, interface=interface)
        self._device_sleep("sdk_init", self.profile.sdk_init_ms)
        self.channel_ready = True

    def ChannelSubscriber(self, topic, message_type=None):
        self.record("ChannelSubscriber", topic=topic)
        return _FakeSubscriber(self)

    def VideoClient(self):
        self.record("VideoClient")
        return _FakeVideoClient(self)

    def depth_engine(self):
        self.record("depth_engine")
        return _FakeEngine(self)

    def owner(self):
        return _FakeOwner(self)

    def close(self):
        self._stop.set()
        for thread in self._threads:
            thread.join(2)

    @contextlib.contextmanager
    def install_modules(self):
        """Put fake unitree_sdk2py modules in sys.modules for code that imports the real names."""
        names = {"unitree_sdk2py": {}, "unitree_sdk2py.core": {}, "unitree_sdk2py.core.channel": {
            "ChannelFactoryInitialize": self.ChannelFactoryInitialize, "ChannelSubscriber": self.ChannelSubscriber},
            "unitree_sdk2py.idl": {}, "unitree_sdk2py.idl.unitree_hg": {}, "unitree_sdk2py.idl.unitree_hg.msg": {},
            "unitree_sdk2py.idl.unitree_hg.msg.dds_": {"LowState_": object},
            "unitree_sdk2py.go2": {}, "unitree_sdk2py.go2.video": {},
            "unitree_sdk2py.go2.video.video_client": {"VideoClient": self.VideoClient}}
        saved = {name: sys.modules.get(name) for name in names}
        try:
            for name, attrs in names.items():
                module = types.ModuleType(name)
                module.__path__ = []
                vars(module).update(attrs)
                sys.modules[name] = module
            yield self
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module


class _FakeSubscriber:
    def __init__(self, sdk):
        self.sdk = sdk

    def Init(self, callback, queue=10):
        sdk = self.sdk
        sdk.record("LowState.Init")

        def pump():
            tick = 0
            while not sdk._stop.wait(0.01):
                tick += 1
                motors = [types.SimpleNamespace(q=0.0, dq=0.0) for _ in range(35)]
                sdk.record("LowState.callback", tick=tick)
                callback(types.SimpleNamespace(tick=tick, motor_state=motors, imu_state=types.SimpleNamespace(
                    quaternion=[1.0, 0.0, 0.0, 0.0], gyroscope=[0.0, 0.0, 0.0])))
        thread = threading.Thread(target=pump, name="fake-lowstate", daemon=True)
        sdk._threads.append(thread)
        thread.start()


class _FakeVideoClient:
    def __init__(self, sdk):
        self.sdk, self.ready = sdk, False

    def SetTimeout(self, seconds):
        self.sdk.record("VideoClient.SetTimeout", seconds=seconds)

    def Init(self):
        if not self.sdk.channel_ready:
            raise RuntimeError("ChannelFactoryInitialize was not called")
        self.sdk.record("VideoClient.Init")
        self.ready = True

    def GetImageSample(self):
        if not self.ready:
            raise RuntimeError("VideoClient.Init was not called")
        self.sdk.record("GetImageSample")
        self.sdk._device_sleep("camera_rpc", self.sdk.profile.camera_rpc_ms)
        return 0, self.sdk.jpeg


class _FakeEngine:
    def __init__(self, sdk):
        self.sdk, self.loaded = sdk, False

    def load(self):
        self.sdk.record("engine_load")
        self.sdk._device_sleep("depth_load", self.sdk.profile.depth_load_ms)
        with self.sdk._lock:
            self.sdk.live_engines += 1
            self.sdk.max_live_engines = max(self.sdk.max_live_engines, self.sdk.live_engines)
        self.loaded = True

    def infer(self):
        if not self.loaded:
            raise RuntimeError("engine is not loaded")
        self.sdk.record("engine_infer")
        self.sdk._device_sleep("depth_infer", self.sdk.profile.depth_infer_ms)
        return {"valid_pixels": 1000}

    def close(self):
        if self.loaded:
            self.loaded = False
            self.sdk.record("engine_close")
            with self.sdk._lock:
                self.sdk.live_engines -= 1


class _FakeOwner:
    def __init__(self, sdk):
        self.sdk = sdk

    def acquire(self, task_id):
        if self.sdk.holder not in (None, task_id):
            raise RuntimeError("owner is held by %s" % self.sdk.holder)
        self.sdk.holder = task_id
        self.sdk.record("owner_acquire", task_id=task_id)

    def release(self, task_id):
        self.sdk.record("owner_release", task_id=task_id)
        if self.sdk.holder == task_id:
            self.sdk.holder = None


# --- network guard -------------------------------------------------------------------------------
# One source: exec'd in this process and written as sitecustomize.py for every child process.
_GUARD_SOURCE = '''
import ipaddress, os, socket

class NetworkBlocked(PermissionError):
    pass

BLOCKED = []
_ORIGINAL = {}

def _loopback(host):
    if host in (None, "", "localhost"):
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False

def _deny(host, port=None):
    entry = "%s:%s" % (host, port)
    BLOCKED.append(entry)
    path = os.environ.get("HB_SPEED_NETGUARD_LOG")
    if path:
        with open(path, "a") as handle:
            handle.write("%d %s\\n" % (os.getpid(), entry))
    raise NetworkBlocked("non-loopback network access blocked: " + entry)

def _check(sock, address):
    if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and not _loopback(address[0]):
        _deny(address[0], address[1] if len(address) > 1 else None)

def install():
    if _ORIGINAL:
        return
    cls = socket.socket
    _ORIGINAL.update(bind=cls.bind, connect=cls.connect, connect_ex=cls.connect_ex, sendto=cls.sendto,
                     getaddrinfo=socket.getaddrinfo, gethostbyname=socket.gethostbyname,
                     gethostbyname_ex=socket.gethostbyname_ex)
    def bind(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple):
            if address[0] in (None, "", b""):
                _deny(address[0], address[1])
            _check(self, address)
        return _ORIGINAL["bind"](self, address)
    def connect(self, address):
        _check(self, address)
        return _ORIGINAL["connect"](self, address)
    def connect_ex(self, address):
        _check(self, address)
        return _ORIGINAL["connect_ex"](self, address)
    def sendto(self, data, *args):
        if args:
            _check(self, args[-1])
        return _ORIGINAL["sendto"](self, data, *args)
    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host):
            _deny(host)
        return _ORIGINAL["getaddrinfo"](host, *args, **kwargs)
    def gethostbyname(host):
        if not _loopback(host):
            _deny(host)
        return _ORIGINAL["gethostbyname"](host)
    def gethostbyname_ex(host):
        if not _loopback(host):
            _deny(host)
        return _ORIGINAL["gethostbyname_ex"](host)
    cls.bind = bind
    cls.connect, cls.connect_ex, cls.sendto = connect, connect_ex, sendto
    socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex = getaddrinfo, gethostbyname, gethostbyname_ex

def uninstall():
    cls = socket.socket
    if _ORIGINAL:
        cls.bind = _ORIGINAL["bind"]
        cls.connect, cls.connect_ex, cls.sendto = (_ORIGINAL[k] for k in ("connect", "connect_ex", "sendto"))
        socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex = (
            _ORIGINAL[k] for k in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"))
        _ORIGINAL.clear()
'''


class NetworkGuard:
    """Blocks non-loopback sockets and DNS here and in every child process started while it is active."""

    def __init__(self, workdir=None):
        self._own = workdir is None
        self.workdir = Path(workdir or tempfile.mkdtemp(prefix="hb-netguard-"))
        self.log = self.workdir / "blocked.log"
        self.module = {}
        self._env = {}

    def __enter__(self):
        self.workdir.mkdir(parents=True, exist_ok=True)
        (self.workdir / "sitecustomize.py").write_text(_GUARD_SOURCE + "\ninstall()\n")
        self.log.write_text("")
        for key in ("PYTHONPATH", "HB_SPEED_NETGUARD_LOG"):
            self._env[key] = os.environ.get(key)
        os.environ["HB_SPEED_NETGUARD_LOG"] = str(self.log)
        os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(self.workdir), self._env["PYTHONPATH"]]))
        exec(compile(_GUARD_SOURCE, "<netguard>", "exec"), self.module)
        self.module["install"]()
        return self

    def __exit__(self, *exc):
        self.module["uninstall"]()
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False

    def blocked(self):
        """Every blocked attempt, from this process and from children (the log file)."""
        return [line.split(" ", 1)[1] for line in self.log.read_text().splitlines() if " " in line]


loopback_only = NetworkGuard
