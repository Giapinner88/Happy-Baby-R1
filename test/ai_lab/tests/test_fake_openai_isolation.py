import ast
import asyncio
import socket
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest

from fake_openai.core import FakeProvider, NetworkGuard
from fake_openai.security import validate_bind, validate_url

ROOT = Path(__file__).resolve().parents[3]
IMPORTS = ("fake_openai", "speed.fakes", "test.ai_lab")



def test_product_isolation():
    for directory in ("voice/hb_voice", "assistant", "controller"):
        for path in (ROOT / directory).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    assert all(not alias.name.startswith(IMPORTS) for alias in node.names), path
                if isinstance(node, ast.ImportFrom):
                    assert not (node.module or "").startswith(IMPORTS), path
                    assert not (node.module == "speed" and any(a.name == "fakes" for a in node.names)), path
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert not any(marker in node.value for marker in (
                        *IMPORTS, "fake_openai/", "speed/fakes", "test/ai_lab",
                        "hb-lab-only", "HB_FAKE_OPENAI")), path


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


def test_bind_only_ipv4_loopback_and_reject_real_authorization():
    async def run():
        provider = await FakeProvider().start()
        try:
            assert provider._runner.addresses == [("127.0.0.1", provider.port)]
            headers = {"Authorization": "Bearer sk-synthetic-rejected"}
            async with aiohttp.ClientSession() as session:
                async with session.post(provider.http_url + "/v1/responses", headers=headers) as reply:
                    assert reply.status == 401
                    assert "sk-synthetic-rejected" not in await reply.text()
                with pytest.raises(aiohttp.WSServerHandshakeError) as caught:
                    await session.ws_connect(provider.realtime_url, headers=headers)
                assert caught.value.status == 401
            assert not provider.log
        finally:
            await provider.close()

    asyncio.run(run())


def test_child_cannot_connect_outside_loopback_and_guard_restores(tmp_path):
    methods = ("bind", "connect", "connect_ex", "sendto")
    original = [getattr(socket.socket, method) for method in methods]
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
