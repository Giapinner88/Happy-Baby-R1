import ast
import asyncio
import socket
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "test" / "ai_lab"))

from fake_openai.core import FakeProvider, NetworkGuard  # noqa: E402
from fake_openai.security import validate_authorization, validate_bind, validate_environment, validate_url  # noqa: E402

IMPORTS = ("fake_openai", "speed.fakes", "test.ai_lab")
PRODUCT = ("voice/hb_voice", "assistant", "controller")


def product_nodes():
    for directory in PRODUCT:
        paths = list((ROOT / directory).rglob("*.py"))
        assert paths, directory
        for path in paths:
            for node in ast.walk(ast.parse(path.read_bytes())):
                yield path, node


def test_product_never_imports_fake_openai():
    for path, node in product_nodes():
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [f"{node.module or ''}.{alias.name}".lstrip(".") for alias in node.names]
        else:
            continue
        assert not any(name.startswith(IMPORTS) for name in names), path


def test_product_has_no_dynamic_fake_import():
    markers = (*IMPORTS, "fake_openai/", "speed/fakes", "test/ai_lab")
    text = set()  # docstrings: nothing imports from them, and they may name the bench
    for path, node in product_nodes():  # an expression statement comes before the string in it
        if isinstance(node, ast.Expr):
            text.add(node.value)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in text:
            assert not any(marker in node.value for marker in markers), path


def test_product_has_no_fake_endpoint():
    markers = (b"hb-lab-only", b"HB_FAKE_OPENAI", b"fake_openai")
    for directory in PRODUCT:
        for path in (ROOT / directory).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".json", ".yaml", ".yml", ".toml", ".sh", ".env", ".service"):
                data = path.read_bytes()
                assert not any(marker in data for marker in markers), path


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1", "localhost", ""])
def test_reject_wildcard_bind(host):
    with pytest.raises(ValueError):
        validate_bind(host, 0)


@pytest.mark.parametrize("url", [
    "http://localhost:80", "http://127.0.0.1", "http://127.0.0.1:80@localhost",
    "http://user@127.0.0.1:80", "https://127.0.0.1:80",
])
def test_reject_url(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_reject_real_key_before_bind(monkeypatch):
    def unexpected(*args):
        pytest.fail("server reached bind")

    monkeypatch.setattr(FakeProvider, "_serve", unexpected)
    for name in ("OPENAI_API_KEY", "ELEVENLABS_API_KEY"):
        with monkeypatch.context() as patch:
            patch.setenv(name, "sk-synthetic-rejected")
            with pytest.raises(ValueError, match=f"^{name} is forbidden"):
                asyncio.run(FakeProvider().start())


@pytest.mark.parametrize("check, argument", [
    (validate_environment, {"OPENAI_API_KEY": "sk-synthetic-rejected"}),
    (validate_authorization, "Bearer sk-synthetic-rejected"),
])
def test_rejected_key_is_not_in_traceback_locals(check, argument):
    with pytest.raises(ValueError) as caught:
        check(argument)
    frame = caught.traceback[-1].frame
    assert "sk-synthetic-rejected" not in str(caught.value) + repr(dict(frame.f_locals))


def with_provider(check):
    async def run():
        provider = await FakeProvider().start()
        try:
            await check(provider)
        finally:
            await provider.close()

    asyncio.run(run())


def test_bind_only_ipv4_loopback():
    async def check(provider):
        assert provider._runner.addresses == [("127.0.0.1", provider.port)]

    with_provider(check)


def test_reject_real_authorization():
    async def check(provider):
        headers = {"Authorization": "Bearer sk-synthetic-rejected"}
        async with aiohttp.ClientSession() as session:
            async with session.post(provider.http_url + "/v1/responses", headers=headers) as reply:
                assert reply.status == 401
                assert "sk-synthetic-rejected" not in await reply.text()
            with pytest.raises(aiohttp.WSServerHandshakeError) as caught:
                await session.ws_connect(provider.realtime_url, headers=headers)
            assert caught.value.status == 401
        assert not provider.log

    with_provider(check)


def test_child_cannot_connect_outside_loopback(tmp_path):
    with NetworkGuard(tmp_path) as guard:
        script = """
import socket
with socket.socket() as sock:
    for method, address in [(sock.connect, ('192.0.2.1', 80)), (sock.bind, ('0.0.0.0', 0))]:
        try:
            method(address)
        except PermissionError:
            continue
        raise AssertionError('guard did not block socket')
"""
        subprocess.run([sys.executable, "-c", script], check=True)
        assert guard.blocked() == ["192.0.2.1:80", "0.0.0.0:0"]


def test_guard_restores_socket_methods(tmp_path):
    methods = ("bind", "connect", "connect_ex", "sendto")
    original = [getattr(socket.socket, method) for method in methods]
    with NetworkGuard(tmp_path):
        assert all(getattr(socket.socket, m) is not o for m, o in zip(methods, original))
        with socket.socket(socket.AF_UNIX) as sock:
            # An abstract Linux socket leaves no file.
            sock.bind("\0hb-isolation-" + str(id(sock)))
    assert [getattr(socket.socket, method) for method in methods] == original


def test_bbox_has_one_provider_implementation():
    from fake_openai.bbox_adapter import BboxProvider
    from speed.bench_bbox import Provider

    assert Provider is BboxProvider
    with Provider() as adapter:
        assert isinstance(adapter._provider, FakeProvider)
