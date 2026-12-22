"""Voice-side owner of the camera worker process: one worker, one client inside it, one read at a time.

    client = CameraWorkerClient(network_interface="eth10")
    client.start()                                           # blocking: worker spawned, SDK up, one VideoClient built
    capture = client.read(permit, lease_fd, lease_id, turn_id, deadline_ns)   # blocking; run it in a thread
    client.cancel(permit.permit_id)                          # from any thread, after permit.revoke()
    client.close()

States: COLD (no process), WARMING, WARM (one initialized client, no image asked for), READING, FAULT (no process; the next
start() makes one), STOPPED (closed). There is no other way to read the camera, so start() is called before every read: it
returns at once when the worker is warm, waits for a start already under way and otherwise starts a process. A retired
process can be replaced earlier with restart_if_failed(), so the next turn normally finds a warm one. After LOCK_AFTER failures within
LOCK_WINDOW_S start() refuses with `locked` until the oldest of them is LOCK_WINDOW_S old.

`permit` needs `permit_id` (a new str per permit), `authorize_read(dispatch)` (under the permit's own lock: check(), then
dispatch() only if still valid, so a revoke can never fall between the two; called for the read request and again for the
`go` that releases the single SDK call) and `check()` (raises when revoked). `lease_fd` is the descriptor that holds the
camera flock. The worker gets a copy with the request and keeps it open until the SDK call is over, so do not LOCK_UN or
close yours before read() has returned or raised: when it does, no SDK call of that request is running. `deadline_ns` is a
time.monotonic_ns() value. A retry is a new read() with the same permit.

CameraWorkerError.sent is False when nothing reached the worker (the caller may start a worker and read) and True once the
read request was sent (the caller may then read once more after a timeout, through a new worker, but not after other
faults that retired the worker). The worker process is retired after an RPC
timeout, an SDK error, a cancel that arrived while the SDK call was running, a transport fault or an answer that does not
match its request; an invalid JPEG, an expired deadline or a cancel before the call leave it in service."""
import hashlib
import os
import socket
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import camera_ipc as ipc

WORKER = Path(__file__).with_name("camera_worker.py")
WORKER_CODES = frozenset(("busy", "cancelled", "expired", "timeout", "invalid_jpeg", "oversize", "sdk_error",
                          "protocol_error"))
LOCK_AFTER, LOCK_WINDOW_S = 3, 60.0


class CameraWorkerError(RuntimeError):
    """code: a worker code, or not_ready, busy, locked, closed, worker_died, timeout. retire: the process was dropped."""

    def __init__(self, code, detail="", sent=False, retire=False):
        RuntimeError.__init__(self, "%s: %s" % (code, detail) if detail else code)
        self.code, self.sent, self.retire = code, sent, retire


@dataclass(frozen=True)
class CameraCapture:
    """A frame the worker took for this permit. elapsed_ms: read request sent to validated bytes in hand."""
    jpeg: bytes
    sha256: str
    elapsed_ms: float
    rpc_ms: float  # the SDK call inside the worker
    ipc_ms: float  # elapsed_ms - rpc_ms, which includes the permit re-check round trip


class _Active(object):
    def __init__(self, permit_id):
        self.request_id, self.permit_id = uuid.uuid4().hex, permit_id
        self.cancelled, self.asked, self.sent_ns, self.go_ns = False, False, None, None


def _bounded(name, value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("%s must be an int in %d..%d, got %r" % (name, low, high, value))
    return value


def _worker_error(error, sent):
    if isinstance(error, socket.timeout):
        return CameraWorkerError("timeout", "no answer from the camera worker in time", sent, True)
    if isinstance(error, ipc.ProtocolError):
        return CameraWorkerError("protocol_error", str(error), sent, True)
    return CameraWorkerError("worker_died", repr(error), sent, True)


def _complete(jpeg):
    return jpeg.startswith(b"\xff\xd8") and jpeg.rstrip(b"\x00").endswith(b"\xff\xd9")


def _waited(proc, seconds):
    try:
        proc.wait(seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


class CameraWorkerClient(object):
    def __init__(self, *, network_interface, camera_python="/usr/bin/python3", worker_script=WORKER, domain=0,
                 warm_timeout_ms=5000, kill_grace_ms=250, frame_max_age_ms=1000, rpc_timeout_ms=500,
                 max_jpeg_bytes=5000000, env=None):
        if not isinstance(network_interface, str) or not network_interface.strip():
            raise ValueError("network_interface must not be empty")
        self.network_interface, self.camera_python, self.worker_script, self.env = (
            network_interface, str(camera_python), str(worker_script), env)
        self.domain = _bounded("domain", domain, 0, 232)
        self.warm_timeout_ms = _bounded("warm_timeout_ms", warm_timeout_ms, 500, 15000)
        self.kill_grace_ms = _bounded("kill_grace_ms", kill_grace_ms, 50, 1000)
        self.frame_max_age_ms = _bounded("frame_max_age_ms", frame_max_age_ms, 200, 3000)
        self.rpc_timeout_ms = _bounded("rpc_timeout_ms", rpc_timeout_ms, 1, 5000)
        self.max_jpeg_bytes = _bounded("max_jpeg_bytes", max_jpeg_bytes, 4, 16000000)
        self.state, self.generation, self.pid = "COLD", 0, None
        self._proc = self._sock = self._active = None
        self._failures = deque()
        self._lock, self._start_lock = threading.Lock(), threading.Lock()  # _lock covers state, _active and sends

    def start(self):
        """Blocking, at most warm_timeout_ms per start. Afterwards the state is WARM or this raised. Starts a new process
        when there is no live one; never rebuilds a client in one."""
        self._poll()
        with self._start_lock:
            with self._lock:
                if self.state == "STOPPED":
                    raise CameraWorkerError("closed")
                if self.state in ("WARM", "READING"):
                    return
                if self._locked():
                    raise CameraWorkerError("locked", "%d failures within %d s; the next start is allowed after that"
                                            % (LOCK_AFTER, LOCK_WINDOW_S))
                self.generation += 1
                generation, self.state = self.generation, "WARMING"
            mine, theirs = socket.socketpair()
            proc = None
            try:
                with theirs:
                    proc = subprocess.Popen(
                        [self.camera_python, "-u", self.worker_script, "--fd", str(theirs.fileno())],
                        pass_fds=(theirs.fileno(),), stdin=subprocess.DEVNULL, env=self.env)
                mine.settimeout(self.warm_timeout_ms / 1000.0)
                ipc.send_packet(mine, {"op": "warm", "generation": generation, "interface": self.network_interface,
                                       "domain": self.domain})
                header, _, _ = ipc.recv_packet(mine)
                if header["op"] == "error":
                    code = header.get("code")
                    raise CameraWorkerError(code if code in WORKER_CODES else "protocol_error",
                                            header.get("detail", ""), retire=True)
                if header["op"] != "ready" or header.get("generation") != generation or type(header.get("pid")) is not int:
                    raise ipc.ProtocolError("expected ready for generation %d" % generation)
                mine.settimeout(None)
            except BaseException as error:
                self._reap(proc, mine, polite=False)
                self._record_failure()
                raise error if isinstance(error, CameraWorkerError) else _worker_error(error, False)
            with self._lock:
                if self.state == "STOPPED":
                    self._reap(proc, mine, polite=False)
                    raise CameraWorkerError("closed")
                self._proc, self._sock, self.state, self.pid = proc, mine, "WARM", header["pid"]

    def read(self, permit, lease_fd, lease_id, turn_id, deadline_ns):
        info = os.fstat(lease_fd)  # a bad descriptor is the caller's bug and must not touch the worker
        self._poll()
        with self._lock:
            if self.state != "WARM":
                raise CameraWorkerError("busy" if self.state == "READING" else "not_ready", "worker is " + self.state)
            self.state = "READING"
            active = self._active = _Active(permit.permit_id)
            sock, generation = self._sock, self.generation
        request = {"op": "read", "generation": generation, "request_id": active.request_id, "turn_id": turn_id,
                   "permit_id": active.permit_id, "lease_id": lease_id, "deadline_ns": deadline_ns,
                   "timeout_ms": self.rpc_timeout_ms, "max_bytes": self.max_jpeg_bytes, "lock_dev": info.st_dev,
                   "lock_ino": info.st_ino}

        def dispatch():
            with self._lock:
                if active.cancelled:
                    raise CameraWorkerError("cancelled")
                active.sent_ns = time.monotonic_ns()
                ipc.send_packet(sock, request, fds=[lease_fd])

        try:
            permit.authorize_read(dispatch)
        except BaseException as error:
            if active.sent_ns is None:  # refused or cancelled first: nothing reached the worker
                self._finish(active)
                raise
            self._fail()
            raise _worker_error(error, True)
        refused = None
        try:
            while True:
                sock.settimeout(max(0.0, (deadline_ns - time.monotonic_ns()) / 1e9) + self.kill_grace_ms / 1000.0)
                header, jpeg, _ = ipc.recv_packet(sock, self.max_jpeg_bytes)
                if header["op"] != "ask":
                    break
                refused = self._grant(header, active, request, permit, sock) or refused
            capture = self._accept(header, jpeg, time.monotonic_ns(), active, request, permit)
        except (OSError, EOFError, ipc.ProtocolError) as error:  # silent, dead or lying worker: stop it
            self._fail()
            raise _worker_error(error, True)
        except CameraWorkerError as error:
            self._fail(count=error.code != "cancelled") if error.retire else self._finish(active)
            raise refused or error
        except BaseException:  # a revoked permit: the worker itself is fine
            self._finish(active)
            raise
        self._finish(active, ok=True)
        return capture

    def _grant(self, header, active, request, permit, sock):
        """The worker is about to call the SDK and asks for a fresh permit check. Return the refusal, if any."""
        if header.get("generation") != request["generation"] or header.get("request_id") != active.request_id or active.asked:
            raise ipc.ProtocolError("unexpected ask")
        active.asked = True

        def go():
            with self._lock:
                if active.cancelled:
                    raise CameraWorkerError("cancelled", "", True)
                active.go_ns = time.monotonic_ns()
                ipc.send_packet(sock, {"op": "go", "generation": request["generation"],
                                       "request_id": active.request_id})

        try:
            if not active.cancelled:  # otherwise the worker already has the cancel and will not go
                permit.authorize_read(go)
        except BaseException as error:
            self.cancel(active.permit_id)
            return error

    def _accept(self, header, jpeg, now, active, request, permit):
        if header.get("generation") != request["generation"] or header.get("request_id") != active.request_id:
            raise ipc.ProtocolError("answer for another request or generation")
        if header["op"] == "error":
            code = header.get("code")
            raise CameraWorkerError("cancelled" if active.cancelled else code if code in WORKER_CODES else
                                    "protocol_error", header.get("detail", ""), True, header.get("retire") is True)
        begin, end = header.get("rpc_begin_ns"), header.get("rpc_end_ns")
        if (header["op"] != "frame" or header.get("turn_id") != request["turn_id"]
                or header.get("permit_id") != active.permit_id or type(begin) is not int or type(end) is not int
                or active.go_ns is None or not active.go_ns <= begin <= end <= now
                or header.get("jpeg_bytes") != len(jpeg) or header.get("sha256") != hashlib.sha256(jpeg).hexdigest()):
            raise ipc.ProtocolError("frame does not match the request")
        if active.cancelled:  # the SDK call ran: drop the frame and the process
            raise CameraWorkerError("cancelled", "", True, True)
        if not _complete(jpeg):
            raise CameraWorkerError("invalid_jpeg", "", True)
        if now - end > self.frame_max_age_ms * 1000000 or end > request["deadline_ns"]:
            raise CameraWorkerError("expired", "the frame is too old", True)
        permit.check()
        elapsed, rpc = (now - active.sent_ns) / 1e6, (end - begin) / 1e6
        return CameraCapture(jpeg, header["sha256"], elapsed, rpc, elapsed - rpc)

    def cancel(self, permit_id):
        """Drop the answer to this permit's read. An SDK call already running finishes first, then the process is retired."""
        with self._lock:
            active = self._active
            if active is None or active.permit_id != permit_id or active.cancelled:
                return
            active.cancelled = True
            if active.sent_ns is not None:
                try:
                    ipc.send_packet(self._sock, {"op": "cancel", "generation": self.generation,
                                                 "request_id": active.request_id, "permit_id": permit_id})
                except OSError:
                    pass

    def close(self):
        with self._lock:
            proc, sock, self._proc, self._sock, self.state = self._proc, self._sock, None, None, "STOPPED"
            if sock is not None:
                try:
                    ipc.send_packet(sock, {"op": "shutdown", "generation": self.generation})
                except OSError:
                    pass
        self._reap(proc, sock, polite=True)

    def _finish(self, active, ok=False):
        with self._lock:
            if self._active is active:
                self._active = None
                if self.state == "READING":
                    self.state = "WARM"
            if ok:
                self._failures.clear()

    def _record_failure(self, count=True):
        with self._lock:
            if self.state != "STOPPED":
                self.state = "FAULT"
            if count:
                self._failures.append(time.monotonic())

    def _fail(self, count=True):
        """Retire the worker: stop it, wait for it and (unless it was only a cancel) count one failure."""
        with self._lock:
            proc, sock, self._proc, self._sock, self._active = self._proc, self._sock, None, None, None
        self._reap(proc, sock, polite=False)
        self._record_failure(count)

    def _poll(self):
        with self._lock:
            dead = self.state == "WARM" and self._proc is not None and self._proc.poll() is not None
        if dead:
            self._fail()

    def _locked(self):
        return sum(1 for at in self._failures if time.monotonic() - at < LOCK_WINDOW_S) >= LOCK_AFTER

    def restart_if_failed(self):
        """One try in the background to replace a retired process; it asks for no image. Call it once the camera lock of the
        failed read is closed: a process being started holds a copy of every open descriptor for a moment, lock included."""
        if self.state == "FAULT":
            threading.Thread(target=self._restart, daemon=True).start()

    def _restart(self):
        try:
            self.start()
        except CameraWorkerError:
            pass

    def _reap(self, proc, sock, polite):
        """Close our end, then make sure the process is gone: terminate, wait the grace, kill, wait."""
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        if proc is None:
            return
        grace = self.kill_grace_ms / 1000.0
        if polite and _waited(proc, grace):
            return
        proc.terminate()
        if not _waited(proc, grace):
            proc.kill()
            proc.wait()
