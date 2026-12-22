"""Synchronous bbox benchmark adapter for the shared simulator."""
import asyncio

from aiohttp import web

from .core import FakeProvider


class BboxProvider:
    def __init__(self, delay_ms: int = 0):
        self.script, self.log = {}, []
        self.delay = delay_ms / 1000
        self._provider = FakeProvider(responses_handler=self._responses)

    def __enter__(self):
        asyncio.run(self._provider.start())
        self.url = self._provider.http_url
        return self

    def __exit__(self, *exc):
        asyncio.run(self._provider.close())

    def calls(self, name: str) -> list:
        return [kind for case, kind in self.log if case == name]

    async def _responses(self, request, provider):
        body = await request.clone(client_max_size=0).json()
        name = request.headers.get("X-Hb-Case", "")
        kind = "verify" if str(body.get("instructions", "")).startswith("You check whether") else "ground"
        self.log.append((name, kind))
        await asyncio.sleep(self.delay)
        reply = (self.script.get(name.split("#")[0]) or {}).get(kind) or 500
        if isinstance(reply, int):
            return web.json_response({"error": {"code": "server_error"}}, status=reply)
        return web.json_response(reply)
