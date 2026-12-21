#!/usr/bin/env python3
"""Camera worker of the voice app. Python 3.8, standard library plus the Unitree SDK, no Pipecat.

Started as `python3 -u camera_worker.py --fd N` with one end of a socketpair. `warm` imports the SDK, starts DDS and builds
the one VideoClient this process will ever have: that opens the DDS request and response channels and sends nothing, so
no image is requested or received until a `read` arrives. A read carries the descriptor holding the camera lock; the
worker asks the parent to re-check the permit (`ask`, answered `go`) right before the single GetImageSample, and keeps the
descriptor open until that call has returned, so the lock outlives a dead voice process. After a timeout, an SDK error, a
cancel that came too late or a transport fault the worker answers once and exits: a retired process is never reused."""
import argparse
import fcntl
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
INT_MAX = 2 ** 63 - 1
READ_LIMITS = {"turn_id": (0, INT_MAX), "deadline_ns": (0, INT_MAX), "timeout_ms": (1, 5000), "max_bytes": (4, 16000000),
               "lock_dev": (0, 2 ** 64 - 1), "lock_ino": (0, 2 ** 64 - 1)}


class Reject(Exception):
    """A request that ends with an `error` packet whose code is `code`. `retire`: the process must not serve again."""

    def __init__(self, code, detail="", retire=False):
        Exception.__init__(self, code)
        self.code, self.detail, self.retire = code, detail, retire


def warm(interface, domain):
    """Return the process's one initialized VideoClient. Nothing here asks the camera for anything."""
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient
        ChannelFactoryInitialize(domain, interface)
        client = VideoClient()
        client.Init()
    except Exception as error:
        raise Reject("sdk_error", "warm failed: %r" % (error,))
    return client


def _complete(jpeg):
    return jpeg.startswith(b"\xff\xd8") and jpeg.rstrip(b"\x00").endswith(b"\xff\xd9")


def read_frame(client, request, cancelled, authorized):
    """One GetImageSample on the process's client. Return (jpeg, begin_ns, end_ns) or raise Reject.
    `authorized()` asks the parent to re-check the permit and is True only for a `go`."""
    if not authorized():
        raise Reject("cancelled" if cancelled.is_set() else "expired")
    now = time.monotonic_ns()  # last look before the request channel is written
    if cancelled.is_set():
        raise Reject("cancelled")
    if now >= request["deadline_ns"]:
        raise Reject("expired")
    client.SetTimeout(min(request["timeout_ms"] / 1000.0, (request["deadline_ns"] - now) / 1e9))
    begin = time.monotonic_ns()
    try:
        status, data = client.GetImageSample()
    except Exception as error:
        raise Reject("sdk_error", repr(error), retire=True)
    end = time.monotonic_ns()
    if cancelled.is_set():  # the permit ended while the call was running: drop the answer, drop the process
        raise Reject("cancelled", retire=True)
    if status != 0:
        raise Reject("timeout" if status == RPC_TIMEOUT else "sdk_error", "status %r" % (status,), retire=True)
    jpeg = bytes(data) if data is not None else b""
    if len(jpeg) > request["max_bytes"]:
        raise Reject("oversize")
    if not _complete(jpeg):
        raise Reject("invalid_jpeg")
    if end > request["deadline_ns"]:
        raise Reject("expired")
    return jpeg, begin, end


def _error(request_id, code, detail="", retire=False):
    return {"op": "error", "request_id": request_id, "code": code, "detail": str(detail)[:200], "retire": retire,
            "jpeg_bytes": 0}


class _Job(threading.Thread):
    """One read. Owns the lock descriptor and closes it as soon as the SDK call is over."""

    def __init__(self, client, request, fd, sock, send):
        threading.Thread.__init__(self)
        self.client, self.request, self.fd, self.sock, self.send = client, request, fd, sock, send
        self.go, self.cancelled, self.woken, self.done = (threading.Event() for _ in range(4))

    def authorized(self):
        self.send({"op": "ask", "request_id": self.request["request_id"]})
        self.woken.wait(max(0.0, (self.request["deadline_ns"] - time.monotonic_ns()) / 1e9))
        return self.go.is_set() and not self.cancelled.is_set()

    def run(self):
        request, retire = self.request, False
        try:
            jpeg, begin, end = read_frame(self.client, request, self.cancelled, self.authorized)
            answer = {"op": "frame", "request_id": request["request_id"], "turn_id": request["turn_id"],
                      "permit_id": request["permit_id"], "rpc_begin_ns": begin, "rpc_end_ns": end,
                      "jpeg_bytes": len(jpeg), "sha256": hashlib.sha256(jpeg).hexdigest()}
        except Reject as error:
            jpeg, retire = b"", error.retire
            answer = _error(request["request_id"], error.code, error.detail, error.retire)
        except Exception as error:
            jpeg, retire, answer = b"", True, _error(request["request_id"], "sdk_error", repr(error), True)
        os.close(self.fd)
        self.done.set()  # a new read may start while this answer is still being sent
        self.send(answer, jpeg)
        if retire:  # the serve loop sees the end of the socket and the process exits
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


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


def _verify_lock(fd, request):
    """The descriptor must be the lock file the parent named, and that file must be locked right now."""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (request["lock_dev"], request["lock_ino"]):
            raise ipc.ProtocolError("the descriptor is not the named lock file")
        probe = os.open("/proc/self/fd/%d" % fd, os.O_RDONLY)  # a new open file description of the same file
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # somebody holds it, as it must be
        finally:
            os.close(probe)
    except OSError as error:
        raise ipc.ProtocolError("cannot verify the camera lock: %r" % (error,))
    raise ipc.ProtocolError("the camera lock is not held")


def _check_read(header, generation, fds, used):
    """The request as a dict, or ProtocolError. Nothing has been asked of the camera yet."""
    request = dict((key, _int(header, key, low, high)) for key, (low, high) in READ_LIMITS.items())
    request.update((key, _text(header, key)) for key in ("request_id", "permit_id", "lease_id"))
    if header.get("generation") != generation:
        raise ipc.ProtocolError("generation does not match")
    if request["request_id"] in used:
        raise ipc.ProtocolError("request_id is never reused")
    if len(fds) != 1:
        raise ipc.ProtocolError("a read carries exactly one lock file descriptor")
    _verify_lock(fds[0], request)
    return request


def serve(sock):
    """Answer packets until the parent closes the socket, sends `shutdown` or the job retires; let a running read finish."""
    send_lock, used, client, generation, job = threading.Lock(), set(), None, 0, None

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
            if op == "warm" and client is None:
                generation = _int(header, "generation", 1, 2 ** 31)
                client = warm(_text(header, "interface"), _int(header, "domain", 0, 232))
                send({"op": "ready", "pid": os.getpid(), "ready_ns": time.monotonic_ns()})
            elif op == "read" and client is not None:
                request = _check_read(header, generation, fds, used)
                used.add(request["request_id"])
                if job is not None and not job.done.is_set():
                    raise Reject("busy")
                if request["deadline_ns"] <= time.monotonic_ns():
                    raise Reject("expired")
                job = _Job(client, request, fds.pop(), sock, send)
                job.start()
            elif op in ("go", "cancel"):
                if job is not None and job.request["request_id"] == request_id and (
                        op == "go" or job.request["permit_id"] == header.get("permit_id")):
                    (job.go if op == "go" else job.cancelled).set()
                    job.woken.set()
            elif op == "shutdown":
                break
            else:
                raise ipc.ProtocolError("unexpected op %r" % op)
        except Reject as error:
            send(_error(reply_to, error.code, error.detail))
            if client is None:  # warm failed: nothing to serve
                break
        except ipc.ProtocolError as error:
            send(_error(reply_to, "protocol_error", error))
        finally:
            for fd in fds:
                os.close(fd)
    if job is not None:
        job.cancelled.set()
        job.woken.set()
        job.join()
    return 0 if client is not None else 1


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
