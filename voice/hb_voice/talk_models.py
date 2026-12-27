"""The language model inside KB002: Qwen on the robot or an OpenAI model, chosen by mo_hinh in voice/config/giong_noi.conf.

Both are called the same way, ask(messages, grammar=None, max_tokens=...) -> text, so KB002 does not know which one answers.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import ContextVar

from loguru import logger

ORDER = {"openai_only": ("openai",), "qwen_only": ("qwen",),
         "openai_fallback": ("qwen", "openai"), "qwen_fallback": ("openai", "qwen")}    # the fallback is the second one
OPENAI_TIMEOUT_S, QWEN_TIMEOUT_S = 3.0, 3.0     # of one call
AGAIN_S = 0.9       # a call is mostly done in 0.8 s; after this the same is asked once more and the first answer counts
CONNECTIONS, IDLE_S = 3, 50.0   # kept open; an older one may be dead without a sign
answered: ContextVar[list | None] = ContextVar("answered", default=None)  # takes the names of the models that were asked, for the log
REST_S, REST_ALONE_S = 30.0, 5.0    # a model that failed is not asked for this long, shorter if there is no other


def qwen(url: str, timeout_s: float = QWEN_TIMEOUT_S):
    def ask(messages, *, grammar=None, max_tokens=112):
        body = {"messages": messages, "temperature": 0, "seed": 42, "max_tokens": max_tokens, "cache_prompt": True}
        if grammar:
            body["grammar"] = grammar
        request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return json.load(response)["choices"][0]["message"]["content"].strip()
    return ask


def labels(grammar: str | None) -> list[str] | None:
    """The choices of a grammar that only lists them (root ::= "a" | "b"), else None."""
    if not grammar or not re.fullmatch(r'root ::= "[^"\\]*"(?: \| "[^"\\]*")*', grammar):
        return None
    return re.findall(r'"([^"]*)"', grammar)


def openai(model: str, key: str, effort: str = "none", timeout_s: float = OPENAI_TIMEOUT_S, connect=http.client.HTTPSConnection,
           again_s: float = AGAIN_S):
    """Responses API. A list of choices becomes a strict schema; every other format is checked by KB002 itself."""
    idle: list = []     # (connection, since when): a new one costs a TLS handshake
    usage = {"calls": 0, "input": 0, "output": 0}
    lock = threading.Lock()
    pool = ThreadPoolExecutor(12, "openai")

    def kept():
        while True:
            try:
                connection, since = idle.pop()
            except IndexError:
                return None
            if time.monotonic() - since < IDLE_S:
                return connection
            connection.close()

    def open_one():
        connection = connect("api.openai.com", timeout=timeout_s)
        connection.connect()
        idle.append((connection, time.monotonic()))

    def ready():
        """Somebody has spoken: open the connections while the words are still being written down. Costs no tokens."""
        fresh = sum(time.monotonic() - since < IDLE_S for _, since in list(idle))
        for _ in range(CONNECTIONS - fresh):
            pool.submit(open_one)

    def ask(messages, *, grammar=None, max_tokens=112):
        choices = labels(grammar)
        body = {"model": model, "input": messages, "reasoning": {"effort": effort}, "store": False,
                "max_output_tokens": 40 if choices else 2 * max_tokens}
        if choices:
            body["text"] = {"format": {"type": "json_schema", "name": "choice", "strict": True, "schema": {
                "type": "object", "properties": {"label": {"type": "string", "enum": choices}},
                "required": ["label"], "additionalProperties": False}}}
        end, error = time.monotonic() + timeout_s, None
        waiting = {pool.submit(once, body, choices)}
        if not wait(waiting, min(again_s, timeout_s)).done:
            waiting.add(pool.submit(once, body, choices))
        while waiting:
            done, waiting = wait(waiting, max(0.0, end - time.monotonic()), FIRST_COMPLETED)
            if not done:
                raise TimeoutError("OpenAI is too slow")
            for call in done:
                error = call.exception()
                if error is None:
                    return call.result()
        raise error

    def once(body, choices):
        connection = kept()
        reused = connection is not None
        if not reused:
            connection = connect("api.openai.com", timeout=timeout_s)
        try:
            try:
                status, data = _post(connection, key, body)
            except (http.client.HTTPException, ConnectionError):
                if not reused:
                    raise
                connection.close()      # the server had closed the idle connection
                connection = connect("api.openai.com", timeout=timeout_s)
                status, data = _post(connection, key, body)
        except BaseException:
            connection.close()
            raise
        idle.append((connection, time.monotonic()))
        answer = json.loads(data)
        if status != 200:
            raise RuntimeError(f"OpenAI {status} {(answer.get('error') or {}).get('code')}")
        used = answer.get("usage") or {}
        with lock:
            usage["calls"] += 1
            usage["input"] += used.get("input_tokens", 0)
            usage["output"] += used.get("output_tokens", 0)
        text = "".join(part["text"] for item in answer["output"] if item.get("type") == "message"
                       for part in item["content"] if part.get("type") == "output_text").strip()
        if choices:
            return json.loads(text)["label"]
        if answer.get("status") == "incomplete":    # cut off: keep the whole sentences
            text = text[:max(text.rfind(mark) for mark in ".!?") + 1]
        if not text:
            raise ValueError("OpenAI sent no text")
        return text
    ask.usage, ask.ready = usage, ready
    return ask


def _post(connection, key, body):
    connection.request("POST", "/v1/responses", json.dumps(body).encode(),
                       {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    response = connection.getresponse()
    return response.status, response.read()


def _key(messages, options):
    return json.dumps([messages, options], sort_keys=True)


class Models:
    """The first model that answers. One that failed rests, so the following steps do not wait for it again."""

    def __init__(self, *models) -> None:    # (name, ask)
        self._models = models
        self._resting = {}
        self._early = {}    # what was asked before its answer is needed
        self._pool = ThreadPoolExecutor(4, "ahead")
        self.cloud_there = lambda: True     # False: nobody waits for a model that cannot be reached, see link.py

    def _rests(self, name: str) -> bool:
        away = name == "openai" and len(self._models) > 1 and not self.cloud_there()
        return away or time.monotonic() < self._resting.get(name, 0.0)

    def _awake(self):
        return next((name for name, _ in self._models if not self._rests(name)), None)

    def ready(self) -> None:
        for _, ask in self._models:
            getattr(ask, "ready", lambda: None)()

    def ahead(self, *questions) -> None:
        """Ask (messages, options) now; the same question later gets this answer. Qwen has one slot, so there it would only queue."""
        self._early = {}
        if self._awake() == "openai":  # and nobody else: when it fails, only the question that is needed goes to Qwen, not all of them at once
            self._early = {_key(messages, options): self._pool.submit(self._ask, messages, others=False, **options) for messages, options in questions}

    def __call__(self, messages, **options):
        early = self._early.pop(_key(messages, options), None)
        failed = []
        try:
            text, names = early.result() if early is not None else self._ask(messages, **options)
        except Exception:
            if early is None or self._awake() is None:
                raise
            failed, (text, names) = ["openai"], self._ask(messages, **options)
        if (told := answered.get()) is not None:
            told += [*failed, *names]
        return text

    def _ask(self, messages, *, others=True, **options):
        """(the answer, the models that were asked for it)"""
        failure, asked = None, []
        for name, ask in self._models:
            if self._rests(name):
                continue
            try:
                asked.append(name)
                return ask(messages, **options), asked
            except Exception as error:
                failure = error
                rest = REST_S if len(self._models) > 1 else REST_ALONE_S
                self._resting[name] = time.monotonic() + rest
                logger.warning("KB002: {} failed ({}: {}), not asked for {:.0f}s", name, type(error).__name__, error, rest)
                if not others:
                    break
        raise failure or TimeoutError("every model rests")


def from_env() -> Models:
    """HB_MODEL_MODE and the rest come from giong_noi.conf by way of run_voice.sh, the address of Qwen from assistant/config/model_routing.json."""
    mode = os.environ.get("HB_MODEL_MODE", "openai_only")
    make = {
        "openai": lambda: openai(os.environ.get("HB_TALK_MODEL", "gpt-6-luna"), os.environ.get("OPENAI_API_KEY", ""),
                                 os.environ.get("HB_TALK_EFFORT", "none")),
        "qwen": lambda: qwen(os.environ.get("HB_QWEN_URL", "http://127.0.0.1:23482/v1/chat/completions")),
    }
    return Models(*((name, make[name]()) for name in ORDER[mode]))
