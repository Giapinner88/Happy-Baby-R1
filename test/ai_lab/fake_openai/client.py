"""Loopback-only client for one Responses request."""
import asyncio
import math
import os
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .security import FAKE_KEY, validate_environment, validate_url


def verifier_client(url: str):
    validate_url(url)
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.path not in ("", "/", "/v1/responses"):
        raise ValueError("expected a loopback Responses URL")
    endpoint = urlunsplit(("http", parsed.netloc, "/v1/responses", parsed.query, ""))

    async def post(request, timeout_s):
        timeout = aiohttp.ClientTimeout(total=timeout_s, ceil_threshold=math.inf)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.post(endpoint, json=request, allow_redirects=False,
                                    headers={"Authorization": f"Bearer {FAKE_KEY}"}) as reply:
                if reply.status != 200:
                    raise aiohttp.ClientResponseError(reply.request_info, (), status=reply.status)
                return await reply.json()

    def verify(request: dict, timeout_s: float) -> dict:
        validate_environment(os.environ)
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be positive and finite")
        return asyncio.run(post(request, timeout_s))

    return verify
