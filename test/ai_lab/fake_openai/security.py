"""Validate simulator boundaries before opening sockets."""
from collections.abc import Mapping
from urllib.parse import urlsplit

FAKE_KEY = "hb-lab-only"
HOST = "127.0.0.1"


def validate_environment(env: Mapping[str, str]) -> None:
    for name in ("OPENAI_API_KEY", "ELEVENLABS_API_KEY"):
        if env.get(name) not in (None, "", FAKE_KEY, "sk-offline"):
            del env  # tracebacks that show arguments must not print the environment
            raise ValueError(f"{name} is forbidden in the offline simulator")


def validate_bind(host: str, port: int) -> None:
    if host != HOST or port != 0:
        raise ValueError("simulator requires IPv4 loopback and an ephemeral port")


def validate_authorization(value: str | None) -> None:
    if value not in (None, f"Bearer {FAKE_KEY}"):
        del value
        raise ValueError("authorization is forbidden in the offline simulator")


def validate_url(url: str) -> None:
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError("invalid simulator URL")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid simulator URL") from None
    if (parsed.scheme not in ("http", "ws") or not port
            or parsed.netloc != f"{HOST}:{port}" or parsed.fragment):
        raise ValueError("simulator URL must use IPv4 loopback and an explicit port")
