#!/usr/bin/env python3
"""Camera worker of the voice app. Python 3.8, standard library plus the Unitree SDK, no Pipecat.

Started as `python3 -u camera_worker.py --fd N` with one end of a socketpair. `warm` imports the SDK and starts DDS and
nothing else: no VideoClient exists, and no camera is read, until a `read` arrives that carries the descriptor holding
the camera lock. That descriptor stays open until the SDK call has returned, so the lock outlives the voice process."""
import argparse
import hashlib
import os
import socket
import stat
import threading
import time

try:
    from . import camera_ipc as ipc
except ImportError:  # started as a script
    import camera_ipc as ipc

RPC_TIMEOUT = 3104  # unitree_sdk2py.rpc.internal.RPC_ERR_CLIENT_API_TIMEOUT
READ_LIMITS = {"turn_id": (0, 2 ** 63 - 1), "deadline_ns": (0, 2 ** 63 - 1), "timeout_ms": (1, 5000),
               "attempts": (1, 3), "max_bytes": (4, 16000000)}


class Reject(Exception):
    """A request that ends with an `error` packet whose code is `code`."""

    def __init__(self, code, detail=""):
        Exception.__init__(self, code)
        self.code, self.detail = code, detail


class Sdk(object):
    """What warm() found. Holds the VideoClient class, never an instance."""

    def __init__(self, video_client):
        self.video_client = video_client
        self.close_api = callable(getattr(video_client, "Close", None))


def warm(interface, domain):
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient
        ChannelFactoryInitialize(domain, interface)
    except Exception as error:
        raise Reject("sdk_error", "warm failed: %r" % (error,))
    return Sdk(VideoClient)


def _complete(jpeg):
    return jpeg.startswith(b"\xff\xd8") and jpeg.rstrip(b"\x00").endswith(b"\xff\xd9")


def read_frame(sdk, request, cancelled):
    """Create a client, read up to `attempts` times, close the client. Return (jpeg, begin_ns, end_ns)."""
    if not sdk.close_api:  # the SDK client is closed with Close() or not at all: do not leak one per request
        raise Reject("sdk_error", "VideoClient has no public Close(); no client is created")
    client, code = None, "sdk_error"
    try:
        for _ in range(request["attempts"]):
            if cancelled.is_set():
                raise Reject("cancelled")
            if time.monotonic_ns() >= request["deadline_ns"]:
                raise Reject("expired")
            if client is None:
                client = sdk.video_client()
                client.SetTimeout(request["timeout_ms"] / 1000.0)
                client.Init()
            begin = time.monotonic_ns()
            status, data = client.GetImageSample()
            end = time.monotonic_ns()
            jpeg = bytes(data) if data is not None else b""
            if status == 0 and len(jpeg) > request["max_bytes"]:
                raise Reject("oversize")
            if status != 0:
                code = "timeout" if status == RPC_TIMEOUT else "sdk_error"
            elif not _complete(jpeg):
                code = "invalid_jpeg"
            elif end > request["deadline_ns"]:
                raise Reject("expired")
            elif cancelled.is_set():
                raise Reject("cancelled")
            else:
                return jpeg, begin, end
        raise Reject(code)
    finally:
        if client is not None:
            client.Close()


def _error(request_id, code, detail=""):
    return {"op": "error", "request_id": request_id, "code": code, "detail": str(detail)[:200], "jpeg_bytes": 0}


class _Job(threading.Thread):
    """One read. Owns the lock descriptor and closes it as soon as the SDK call is over."""

    def __init__(self, sdk, request, fd, send):
        threading.Thread.__init__(self)
        self.sdk, self.request, self.fd, self.send = sdk, request, fd, send
        self.cancelled, self.done = threading.Event(), threading.Event()

    def run(self):
        request, jpeg = self.request, b""
        try:
            jpeg, begin, end = read_frame(self.sdk, request, self.cancelled)
            answer = {"op": "frame", "request_id": request["request_id"], "turn_id": request["turn_id"],
                      "permit_id": request["permit_id"], "rpc_begin_ns": begin, "rpc_end_ns": end,
                      "jpeg_bytes": len(jpeg), "sha256": hashlib.sha256(jpeg).hexdigest()}
        except Reject as error:
            jpeg, answer = b"", _error(request["request_id"], error.code, error.detail)
        except Exception as error:
            jpeg, answer = b"", _error(request["request_id"], "sdk_error", repr(error))
        os.close(self.fd)
        self.done.set()  # a new read may start while this answer is still being sent
        self.send(answer, jpeg)


def _int(header, key, low, high):
    value = header.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ipc.ProtocolError("%s must be an int in %d..%d" % (key, low, high))
    return value


def _text(header, key):
    value = header.get(key)
    if type(value) is not str or not 0 < len(value) <= 128:
        raise ipc.ProtocolError("%s must be a string of 1..128 characters" % key)
    return value


def _check_read(header, generation, fds, used):
    """The request as a dict, or ProtocolError. Nothing has been opened yet."""
    request = dict((key, _int(header, key, low, high)) for key, (low, high) in READ_LIMITS.items())
    request.update((key, _text(header, key)) for key in ("request_id", "permit_id", "lease_id"))
    if header.get("generation") != generation:
        raise ipc.ProtocolError("generation does not match")
    if request["request_id"] in used or request["permit_id"] in used:
        raise ipc.ProtocolError("request_id and permit_id are never reused")
    if len(fds) != 1 or not stat.S_ISREG(os.fstat(fds[0]).st_mode):
        raise ipc.ProtocolError("a read carries exactly one lock file descriptor")
    return request


def serve(sock):
    """Answer packets until the parent closes the socket or sends `shutdown`; let a running read finish first."""
    send_lock, used, sdk, generation, job = threading.Lock(), set(), None, 0, None

    def send(header, payload=b""):
        try:
            with send_lock:
                ipc.send_packet(sock, dict(header, generation=generation), payload)
        except OSError:
            pass  # the parent is gone and the loop below is about to see it

    while True:
        fds = []
        try:
            header, _, fds = ipc.recv_packet(sock)
        except (EOFError, OSError):
            break
        except ipc.ProtocolError as error:  # framing is lost: stop
            send(_error("", "protocol_error", error))
            break
        op, request_id = header["op"], header.get("request_id")
        reply_to = request_id if isinstance(request_id, str) else ""
        try:
            if op == "warm" and sdk is None:
                generation = _int(header, "generation", 1, 2 ** 31)
                sdk = warm(_text(header, "interface"), _int(header, "domain", 0, 232))
                send({"op": "ready", "pid": os.getpid(), "ready_ns": time.monotonic_ns(), "close_api": sdk.close_api})
            elif op == "read" and sdk is not None:
                request = _check_read(header, generation, fds, used)
                used.update((request["request_id"], request["permit_id"]))
                if job is not None and not job.done.is_set():
                    raise Reject("busy")
                if request["deadline_ns"] <= time.monotonic_ns():
                    raise Reject("expired")
                job = _Job(sdk, request, fds.pop(), send)
                job.start()
            elif op == "cancel":
                if job is not None and (job.request["request_id"], job.request["permit_id"]) == (
                        request_id, header.get("permit_id")):
                    job.cancelled.set()
            elif op == "shutdown":
                break
            else:
                raise ipc.ProtocolError("unexpected op %r" % op)
        except Reject as error:
            send(_error(reply_to, error.code, error.detail))
            if sdk is None:  # warm failed: nothing to serve
                break
        except ipc.ProtocolError as error:
            send(_error(reply_to, "protocol_error", error))
        finally:
            for fd in fds:
                os.close(fd)
    if job is not None:
        job.cancelled.set()
        job.join()
    return 0 if sdk is not None else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fd", type=int, required=True, help="the socketpair end this process serves")
    sock = socket.socket(fileno=parser.parse_args(argv).fd)
    try:
        return serve(sock)
    finally:
        sock.close()


if __name__ == "__main__":
    raise SystemExit(main())
