"""The product's cloud model asked in text: same instructions and tool descriptions, one out-of-band response per item.

Only sentences written for the lab and synthetic pictures are sent. The key is read from the environment and never shown.
"""
import asyncio
import base64
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
URL = "wss://api.openai.com/v1/realtime?model="


def product_setup():
    """Model, instructions and tools as the assistant mode sends them with gestures on."""
    for path in (ROOT / "voice", ROOT / "assistant/runtime"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from hb_voice import gesture_tools, vision_tools
    from r1_assistant import voice as overlay
    tuning = (ROOT / "voice/config/tuning.yaml").read_text(encoding="utf-8")
    model = re.search(r'^openai:.*?^\s+model: "([^"]+)"', tuning, re.S | re.M).group(1)
    prompt = next(p for p in (ROOT / "voice/config").glob("*prompt*") if p.is_file()).read_text(encoding="utf-8").strip()
    gestures = gesture_tools.GestureToolController(mode="execute" if "execute" in gesture_tools.SUPPORTED_MODES else
                                                   next(m for m in gesture_tools.SUPPORTED_MODES if m != "off"),
                                                   socket_path=Path("/nonexistent"), timeout_s=1.0)
    camera = vision_tools.VisionToolController(network_interface="lab")
    query = {"query": {"type": "string", "description": "Một vật đích và đặc điểm phân biệt."}}
    source = Path(overlay.__file__).read_text(encoding="utf-8")
    tools = [{"type": "function", "name": t.name, "description": t.description,
              "parameters": {"type": "object", "properties": t.properties, "required": t.required}} for t in [*camera.tools, *gestures.tools]]
    for name in ("find_and_point", "approach_object", "cancel_task", "task_status"):
        described = re.search(r'\("%s", "([^"]+)"' % name, source).group(1)
        needs = query if name in ("find_and_point", "approach_object") else {}
        tools.append({"type": "function", "name": name, "description": described,
                      "parameters": {"type": "object", "properties": needs, "required": list(needs)}})
    text = "\n\n".join((prompt, vision_tools.VISION_TOOL_INSTRUCTIONS, overlay.INSTRUCTIONS, gesture_tools.GESTURE_TOOL_INSTRUCTIONS))
    return {"model": model, "instructions": text, "tools": tools}


class Cloud:
    """`async with Cloud(setup)`; `ask` streams ('text', piece) and ('tool', name, args)."""

    def __init__(self, setup, url=None):
        self.setup, self.url = setup, url or URL + setup["model"]
        self.sent = 0
        self.last = {}

    async def __aenter__(self):
        import websockets
        started = time.perf_counter()
        self.link = await websockets.connect(self.url, max_size=None, open_timeout=10, close_timeout=2,
                                             additional_headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        await self._send({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["text"], "instructions": self.setup["instructions"], "tools": self.setup["tools"],
            "tool_choice": "auto", "max_output_tokens": 512}})
        while True:
            event = json.loads(await asyncio.wait_for(self.link.recv(), 10))
            if event["type"] == "error":
                raise RuntimeError("session refused: %s" % event["error"].get("code"))
            if event["type"] == "session.updated":
                break
        self.connect_ms = 1000 * (time.perf_counter() - started)
        return self

    async def __aexit__(self, *_):
        await self.link.close()

    async def _send(self, event):
        raw = json.dumps(event, ensure_ascii=False)
        self.sent += len(raw.encode())
        await self.link.send(raw)

    async def ask(self, text, jpeg=None, tools=True):
        content = [{"type": "input_text", "text": text}]
        if jpeg is not None:
            content.insert(0, {"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()})
        before, started = self.sent, time.perf_counter()
        self.last = {"ttft_ms": None, "total_ms": None, "usage": None, "bytes": None}
        response = {"conversation": "none", "output_modalities": ["text"], "input": [{"type": "message", "role": "user", "content": content}]}
        if not tools:
            response["tool_choice"] = "none"
        await self._send({"type": "response.create", "response": response})
        self.last["bytes"] = self.sent - before
        while True:
            event = json.loads(await self.link.recv())
            kind = event["type"]
            if kind == "error":
                raise RuntimeError("cloud error: %s" % event["error"].get("code"))
            if kind in ("response.output_text.delta", "response.function_call_arguments.done") and self.last["ttft_ms"] is None:
                self.last["ttft_ms"] = 1000 * (time.perf_counter() - started)
            if kind == "response.output_text.delta":
                yield "text", event["delta"]
            elif kind == "response.function_call_arguments.done":
                yield "tool", event["name"], json.loads(event["arguments"] or "{}")
            elif kind == "response.done":
                done = event["response"]
                self.last.update(total_ms=1000 * (time.perf_counter() - started), usage=done.get("usage"), status=done.get("status"))
                if done.get("status") != "completed":
                    why = (done.get("status_details") or {}).get("error") or {}
                    raise RuntimeError("response %s: %s" % (done.get("status"), why.get("code") or why.get("type")))
                return
