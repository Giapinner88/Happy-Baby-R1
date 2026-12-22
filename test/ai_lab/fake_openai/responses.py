"""Case-driven Responses API payloads for the offline lab."""
import asyncio
import json

from aiohttp import web

from .client import verifier_client as verifier_client

_VERDICTS = ("match", "mismatch", "unknown", "not_requested")
_STATUS = {"http_400": 400, "http_429": 429, "http_500": 500}


def completed_response(text: str, *, usage=None) -> dict:
    response = {
        "id": "resp_fake", "status": "completed", "output_text": text,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
    }
    if usage is not None:
        response["usage"] = usage
    return response


class ScriptedResponses:
    """Map case names to fault/verdict names or complete wire payloads.

    Select the case via X-Hb-Case or ?case=. Without a selector, use the
    default entry, the sole configured case, or the built-in match.
    """

    def __init__(self, cases: dict):
        self.cases = dict(cases)

    async def __call__(self, request, provider):
        body = await request.json()
        trace = provider._trace(request)
        provider._note("http_responses", trace, images=json.dumps(body).count("input_image"),
                       size=request.content_length)
        fallback = next(iter(self.cases)) if len(self.cases) == 1 else "default"
        case = request.headers.get("X-Hb-Case") or request.query.get("case") or fallback
        reply = self.cases.get(case, "match" if case == "default" else case)
        async with provider._span(trace, "http_responses"):
            await asyncio.sleep(provider.profile.grounding_ms / 1000)
            if reply == "timeout":
                await asyncio.Future()
            if reply == "disconnect":
                request.transport.abort()
                return web.Response()
        if isinstance(reply, dict):
            return web.json_response(reply)
        if reply in _VERDICTS:
            return web.json_response(completed_response(json.dumps(dict.fromkeys(
                ("kind", "colour", "attributes"), reply))))
        if reply in _STATUS:
            return web.json_response({"error": {"code": reply}}, status=_STATUS[reply])
        if reply == "malformed_json":
            return web.json_response(completed_response("{"))
        if reply == "wrong_schema":
            return web.json_response(completed_response('{"kind":"match"}'))
        if reply == "extra_field":
            return web.json_response(completed_response(
                '{"kind":"match","colour":"match","attributes":"match","extra":true}'))
        if reply == "incomplete":
            return web.json_response({"status": "incomplete", "output": []})
        if reply == "refusal":
            return web.json_response({"status": "completed", "output": [
                {"type": "message", "content": [{"type": "refusal", "refusal": "scripted refusal"}]}]})
        return web.json_response({"error": {"code": "unknown_case"}}, status=400)
