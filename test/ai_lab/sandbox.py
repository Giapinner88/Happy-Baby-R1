"""Virtual time and a fail-on-use I/O boundary for the replay."""
import asyncio
import contextlib
import selectors
import socket
import subprocess
from unittest.mock import patch

EPOCH_S = 1000.0


class ForbiddenIO(RuntimeError):
    pass


class _Selector(selectors.DefaultSelector):
    """Never sleep: when nothing is runnable, jump to the next timer."""
    clock = None

    def select(self, timeout=None):
        ready = super().select(0)
        if ready or timeout == 0:
            return ready
        if timeout is None:
            raise RuntimeError("replay deadlock: nothing scheduled")
        self.clock.now += max(timeout, 1e-9)
        return []


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        self.now = EPOCH_S
        selector = _Selector()
        selector.clock = self
        super().__init__(selector)

    def time(self):
        return self.now


class Counters:
    def __init__(self):
        self.network_calls = 0
        self.hardware_calls = 0


def _to_thread(latency_s):
    """asyncio.to_thread without a thread. Like the real one, the job still runs
    when its awaiter is cancelled, which is exactly the late-admission race."""
    async def run(function, /, *args, **kwargs):
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def job():
            try:
                value = function(*args, **kwargs)
            except Exception as error:
                if not future.cancelled():
                    future.set_exception(error)
            else:
                if not future.cancelled():
                    future.set_result(value)
        loop.call_later(latency_s(function, args), job)
        return await future
    return run


@contextlib.contextmanager
def sandbox(loop, counters, latency_s):
    def network(*_args, **_kwargs):
        counters.network_calls += 1
        raise ForbiddenIO("network access in offline replay")

    def process(*_args, **_kwargs):
        counters.hardware_calls += 1
        raise ForbiddenIO("subprocess in offline replay")

    async def async_process(*_args, **_kwargs):
        process()

    from hb_voice import manners

    with contextlib.ExitStack() as stack:
        # Before a picture the voice asks the robot agent how fast the head moves. No robot here: "unavailable", as on a robot without it.
        stack.enter_context(patch.object(manners, "head_state", lambda *_: None))
        for name in ("connect", "connect_ex", "sendto"):
            stack.enter_context(patch.object(socket.socket, name, network))
        stack.enter_context(patch.object(socket, "getaddrinfo", network))
        stack.enter_context(patch.object(subprocess.Popen, "__init__", process))
        stack.enter_context(patch.object(asyncio, "create_subprocess_exec", async_process))
        stack.enter_context(patch.object(asyncio, "create_subprocess_shell", async_process))
        stack.enter_context(patch.object(asyncio, "to_thread", _to_thread(latency_s)))
        stack.enter_context(patch("time.monotonic", loop.time))
        yield
