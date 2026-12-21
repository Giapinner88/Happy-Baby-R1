"""S2a: camera worker, its packets and its client, run as real processes against a fake SDK."""
import ast
import fcntl
import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LAB = ROOT / "test" / "ai_lab"
VOICE = ROOT / "voice"
sys.path[:0] = [str(LAB), str(VOICE)]
from speed import bench_camera as lab, fakes  # noqa: E402
from hb_voice import camera_client, camera_ipc, camera_worker  # noqa: E402
from hb_voice.camera_client import CameraWorkerClient, CameraWorkerError  # noqa: E402

WORKER = VOICE / "hb_voice" / "camera_worker.py"
JPEG = b"\xff\xd8" + b"x" * 100 + b"\xff\xd9"
SECOND = 10 ** 9


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.002)


@pytest.fixture
def make(tmp_path):
    """make(**fake_sdk_options) -> (client factory, fake camera). Every client made is closed at the end."""
    clients = []

    def factory(**options):
        directory = tmp_path / ("sdk%d" % len(clients))
        directory.mkdir()
        camera = lab.FakeCamera(directory, **options)

        def new(**kwargs):
            client = CameraWorkerClient(network_interface="lo", camera_python=sys.executable, env=camera.env, **kwargs)
            clients.append(client)
            return client
        return new, camera
    yield factory
    for client in clients:
        client.close()


def read(client, fd, turn=1, ms=2000, permit=None):
    return client.read(permit or lab.Permit(), fd, "lease", turn, time.monotonic_ns() + ms * 1000000)


def lease_fd(tmp_path):
    return lab.lease(tmp_path / "lease.lock")


def test_warm_has_zero_video_calls():
    """200 warm-and-stop cycles of the worker loop with the speed lab's own FakeSdk: no client, no image stream."""
    sdk = fakes.FakeSdk(fakes.DelayProfile(sdk_init_ms=0))
    with sdk.install_modules():
        for generation in range(1, 201):
            mine, theirs = socket.socketpair()
            thread = threading.Thread(target=camera_worker.serve, args=(theirs,))
            thread.start()
            camera_ipc.send_packet(mine, {"op": "warm", "generation": generation, "interface": "lo", "domain": 0})
            header = camera_ipc.recv_packet(mine)[0]
            assert header["op"] == "ready" and header["generation"] == generation and header["close_api"] is False
            if generation % 2:
                camera_ipc.send_packet(mine, {"op": "shutdown"})
            mine.close()  # the other half just goes away
            thread.join(5)
            assert not thread.is_alive()
            theirs.close()
    assert sdk.count("ChannelFactoryInitialize") == 200
    for name in ("VideoClient", "VideoClient.Init", "GetImageSample", "ChannelSubscriber", "LowState.Init"):
        assert sdk.count(name) == 0, name


def test_read_returns_a_checked_frame(make, tmp_path):
    new, camera = make(rpc_ms=40, jpeg=lab.sized_jpeg(200 * 1024))
    client = new()
    client.start()
    assert client.state == "WARM" and client.close_api is True and client.generation == 1
    assert set(camera.counts()) == {"ChannelFactoryInitialize"}
    with lease_fd(tmp_path) as fd:
        capture = read(client, fd)
    assert capture.jpeg == camera.jpeg and capture.sha256 == hashlib.sha256(camera.jpeg).hexdigest()
    assert 40 <= capture.rpc_ms < 200 and capture.elapsed_ms >= capture.rpc_ms
    assert [c["name"] for c in camera.calls()] == ["ChannelFactoryInitialize", "VideoClient", "SetTimeout", "Init",
                                                   "GetImageSample", "Close"]
    assert client.state == "WARM"


def test_revoke_before_read(make, tmp_path):
    new, camera = make()
    client = new()
    client.start()
    permit = lab.Permit()
    permit.revoke()
    with lease_fd(tmp_path) as fd:
        with pytest.raises(lab.Stopped):
            read(client, fd, permit=permit)
        assert camera.counts() == {"ChannelFactoryInitialize": 1}
        client.cancel(permit.permit_id)  # nothing to cancel: no effect
        assert read(client, fd).jpeg == camera.jpeg  # the worker is still good for the next permit


def test_cancel_during_rpc(make, tmp_path):
    new, camera = make(rpc_ms=300, fail_first=1)  # without the cancel the second attempt would read again
    client = new(attempts=3)
    client.start()
    permit, outcome = lab.Permit(), {}

    def reader(fd):
        begin = time.monotonic()
        try:
            read(client, fd, permit=permit)
        except Exception as error:
            outcome["error"] = error
        outcome["seconds"] = time.monotonic() - begin

    with lease_fd(tmp_path) as fd:
        thread = threading.Thread(target=reader, args=(fd,))
        thread.start()
        wait_for(lambda: camera.counts().get("GetImageSample"))
        permit.revoke()
        client.cancel(permit.permit_id)
        thread.join(5)
        assert isinstance(outcome["error"], CameraWorkerError) and outcome["error"].code == "cancelled"
        assert outcome["error"].sent and outcome["seconds"] >= 0.25  # it waited for the SDK call to end
        assert camera.counts()["GetImageSample"] == 1 and camera.counts()["Close"] == 1
        assert client.state == "WARM"
        assert read(client, fd).jpeg == camera.jpeg


PARENT = textwrap.dedent('''
    import fcntl, os, sys, time
    sys.path[:0] = sys.argv[1:3]
    from hb_voice.camera_client import CameraWorkerClient
    from speed.bench_camera import Permit
    client = CameraWorkerClient(network_interface="lo", camera_python=sys.executable, env=dict(os.environ))
    client.start()
    fd = os.open(sys.argv[3], os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    print(client.pid, flush=True)
    client.read(Permit(), fd, "lease", 1, time.monotonic_ns() + 10 * 10 ** 9)
''')


def test_parent_death_keeps_flock(make, tmp_path):
    new, camera = make(rpc_ms=800)
    lock = tmp_path / "parent.lock"
    parent = subprocess.Popen([sys.executable, "-c", PARENT, str(LAB), str(VOICE), str(lock)], env=camera.env,
                              stdout=subprocess.PIPE, text=True)
    pid = None
    try:
        pid = int(parent.stdout.readline())
        wait_for(lambda: camera.counts().get("GetImageSample"))
        parent.kill()
        parent.wait()
        other = os.open(str(lock), os.O_RDWR)
        try:
            assert lab.alive(pid)
            with pytest.raises(BlockingIOError):  # the parent is gone, the worker still holds the camera lock
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            wait_for(lambda: not lab.alive(pid))  # EOF on the socket: it finishes the call and leaves
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(other)
    finally:
        parent.kill()
        parent.stdout.close()
        if pid and lab.alive(pid):
            os.kill(pid, signal.SIGKILL)
    assert camera.counts()["GetImageSample"] == 1


def test_worker_crash_generation(make, tmp_path):
    new, camera = make(rpc_ms=400)
    client = new()
    client.start()
    assert client.generation == 1

    def crash(wait=True):
        proc = client._proc
        os.kill(proc.pid, signal.SIGKILL)
        if wait:
            proc.wait(5)

    def warm_as(generation):
        wait_for(lambda: client.state == "WARM" and client.generation == generation)

    with lease_fd(tmp_path) as fd:
        crash()  # idle death: the next read finds it, sends nothing, and a restart starts in the background
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd, turn=1)
        assert (error.value.code, error.value.sent) == ("not_ready", False) and camera.counts().get("Init") is None
        warm_as(2)
        assert read(client, fd, turn=2).jpeg == camera.jpeg
        errors = []  # death inside the SDK call: the read fails, and this turn gets no second shot

        def doomed():
            try:
                read(client, fd, turn=3)
            except CameraWorkerError as caught:
                errors.append(caught)
        reader = threading.Thread(target=doomed)
        reader.start()
        wait_for(lambda: camera.counts().get("GetImageSample") == 2)
        crash(wait=False)
        reader.join(5)
        assert [(e.code, e.sent) for e in errors] == [("worker_died", True)] and client.state == "FAILED"
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd, turn=3)
        assert (error.value.code, error.value.sent) == ("not_ready", False)
        time.sleep(0.3)
        assert client.state == "FAILED" and client.generation == 2  # same turn: no restart
        with pytest.raises(CameraWorkerError):
            read(client, fd, turn=4)  # the next turn restarts it, once
        warm_as(3)
        crash()
        with pytest.raises(CameraWorkerError):
            read(client, fd, turn=5)
        warm_as(4)
        crash()  # the third failure in a row within 60 s
        with pytest.raises(CameraWorkerError):
            read(client, fd, turn=6)
        time.sleep(0.3)
        assert client.state == "FAILED" and client.generation == 4
        with pytest.raises(CameraWorkerError) as error:
            client.start()
        assert error.value.code == "locked"


FAKE_WORKER = textwrap.dedent('''
    import hashlib, os, signal, socket, sys, time
    sys.path.insert(0, os.environ["FAKE_WORKER_IPC"])
    import camera_ipc as ipc
    mode = os.environ["FAKE_WORKER_MODE"]
    sock = socket.socket(fileno=int(sys.argv[2]))
    warm = ipc.recv_packet(sock)[0]
    ipc.send_packet(sock, {"op": "ready", "generation": warm["generation"], "pid": os.getpid(), "close_api": True})
    JPEG = b"\\xff\\xd8" + b"x" * 100 + b"\\xff\\xd9"
    if mode == "hang_deaf":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    request = ipc.recv_packet(sock)[0]
    now = time.monotonic_ns()
    jpeg = JPEG
    frame = {"op": "frame", "generation": request["generation"], "request_id": request["request_id"],
             "turn_id": request["turn_id"], "permit_id": request["permit_id"], "rpc_begin_ns": now,
             "rpc_end_ns": now, "jpeg_bytes": len(jpeg), "sha256": hashlib.sha256(jpeg).hexdigest()}
    if mode in ("hang", "hang_deaf"):
        time.sleep(60)
    elif mode == "slow_send":
        time.sleep(0.4)
    elif mode == "stale_generation":
        frame["generation"] = 0
    elif mode == "other_request":
        frame["request_id"] = "someone-else"
    elif mode == "other_turn":
        frame["turn_id"] = 99
    elif mode == "other_permit":
        frame["permit_id"] = "someone-else"
    elif mode == "bad_sha":
        frame["sha256"] = "0" * 64
    elif mode == "before_grant":
        frame["rpc_begin_ns"] = now - 5 * 10 ** 9
    elif mode == "future":
        frame["rpc_end_ns"] = now + 60 * 10 ** 9
    elif mode == "short_jpeg":
        jpeg = JPEG[:-2]
        frame.update(jpeg_bytes=len(jpeg), sha256=hashlib.sha256(jpeg).hexdigest())
    elif mode == "oversize":
        frame["jpeg_bytes"] = 10 ** 8
    elif mode == "garbage":
        sock.sendall(b"\\x00\\x00\\x00\\x05{nope")
        time.sleep(60)
    elif mode == "die":
        os._exit(3)
    elif mode == "unknown_op":
        frame["op"] = "dance"
    ipc.send_packet(sock, frame, jpeg if frame["jpeg_bytes"] == len(jpeg) else b"")
    time.sleep(60)
''')


@pytest.fixture
def fake_worker(tmp_path, monkeypatch):
    clients, script = [], tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER)
    monkeypatch.setenv("FAKE_WORKER_IPC", str(VOICE / "hb_voice"))

    def new(mode, **kwargs):
        monkeypatch.setenv("FAKE_WORKER_MODE", mode)
        client = CameraWorkerClient(network_interface="lo", camera_python=sys.executable, worker_script=script,
                                    **kwargs)
        clients.append(client)
        client.start()
        return client
    yield new
    for client in clients:
        client.close()


@pytest.mark.parametrize("mode", ["stale_generation", "other_request", "other_turn", "other_permit", "bad_sha",
                                  "before_grant", "future", "oversize", "garbage", "die", "unknown_op"])
def test_malformed_packet(fake_worker, tmp_path, mode):
    """Anything the worker says that does not fit this request is dropped, and the worker is stopped."""
    client = fake_worker(mode, kill_grace_ms=50)
    proc = client._proc
    with lease_fd(tmp_path) as fd:
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd)
    assert error.value.sent and error.value.code in ("protocol_error", "worker_died")
    assert (mode == "die") == (error.value.code == "worker_died")
    assert client.state == "FAILED" and proc.poll() is not None  # stopped and reaped


def test_expired_frame(fake_worker, make, tmp_path):
    # arrived too late for frame_max_age_ms: refused, the worker stays
    client = fake_worker("slow_send", frame_max_age_ms=200)
    with lease_fd(tmp_path) as fd:
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd)
    assert (error.value.code, error.value.sent) == ("expired", True) and client.state == "WARM"
    client.close()  # this stand-in never closes the lock descriptor it was sent; the real worker does
    # the SDK call outlives the deadline: no frame, the call was made. A deadline already gone: no call at all.
    new, camera = make(rpc_ms=150)
    client = new()
    client.start()
    with lease_fd(tmp_path) as fd:
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd, ms=60)
        assert error.value.code == "expired" and camera.counts()["GetImageSample"] == 1
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd, ms=-5)
        assert error.value.code == "expired" and camera.counts()["GetImageSample"] == 1
        assert camera.counts()["VideoClient"] == camera.counts()["Close"] == 1


def test_short_jpeg_is_not_returned(fake_worker, tmp_path):
    client = fake_worker("short_jpeg")
    with lease_fd(tmp_path) as fd:
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd)
    assert error.value.code == "invalid_jpeg" and client.state == "WARM"


def test_silent_worker_is_terminated_then_killed(fake_worker, tmp_path):
    client = fake_worker("hang_deaf", kill_grace_ms=100)  # ignores SIGTERM
    proc = client._proc
    with lease_fd(tmp_path) as fd:
        begin = time.monotonic()
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd, ms=100)
    assert (error.value.code, error.value.sent) == ("timeout", True)
    assert proc.returncode == -signal.SIGKILL and client.state == "FAILED"
    assert time.monotonic() - begin < 0.8  # deadline 100 + grace 100 + grace 100 + kill


@pytest.fixture
def raw_worker(make):
    """The real worker process, spoken to by hand over a socket. Yields spawn() -> (socket, process, camera)."""
    started = []

    def spawn():
        _, camera = make()
        mine, theirs = socket.socketpair()
        with theirs:
            proc = subprocess.Popen([sys.executable, "-u", str(WORKER), "--fd", str(theirs.fileno())],
                                    pass_fds=(theirs.fileno(),), env=camera.env, stdin=subprocess.DEVNULL)
        mine.settimeout(5)
        started.append((mine, proc))
        return mine, proc, camera
    yield spawn
    for mine, proc in started:
        mine.close()
        proc.kill()
        proc.wait()


def warmed(mine, generation=1):
    camera_ipc.send_packet(mine, {"op": "warm", "generation": generation, "interface": "lo", "domain": 0})
    assert camera_ipc.recv_packet(mine)[0]["op"] == "ready"


def test_worker_rejects_malformed_requests(raw_worker, tmp_path):
    """Bad requests get an error and no camera call; the worker stays up."""
    mine, proc, camera = raw_worker()
    camera_ipc.send_packet(mine, {"op": "read", "generation": 1})
    assert camera_ipc.recv_packet(mine)[0]["code"] == "protocol_error"  # read before warm
    warmed(mine)
    good = {"op": "read", "generation": 1, "request_id": "r", "turn_id": 1, "permit_id": "p", "lease_id": "l",
            "deadline_ns": time.monotonic_ns() + 5 * SECOND, "timeout_ms": 500, "attempts": 1, "max_bytes": 1000}
    with lab.lease(tmp_path / "w.lock") as fd, open(os.devnull) as null:
        cases = [({"op": "dance"}, ()), (good, ()), (good, (null.fileno(),)), (good, (fd, fd)),
                 (dict(good, turn_id="1"), (fd,)), (dict(good, turn_id=True), (fd,)), (dict(good, attempts=9), (fd,)),
                 (dict(good, max_bytes=2), (fd,)), (dict(good, generation=2), (fd,)), (dict(good, request_id=""), (fd,)),
                 (dict(good, lease_id=7), (fd,)), (dict(good, timeout_ms=0), (fd,))]
        for header, fds in cases:
            camera_ipc.send_packet(mine, header, fds=fds)
            reply = camera_ipc.recv_packet(mine)[0]
            assert reply["op"] == "error" and reply["code"] == "protocol_error", (header, reply)
        assert proc.poll() is None
        camera_ipc.send_packet(mine, good, fds=(fd,))  # the same request, now complete, is fine
        assert camera_ipc.recv_packet(mine, 1000)[0]["op"] == "frame"
        camera_ipc.send_packet(mine, dict(good, request_id="r3"), fds=(fd,))  # permit_id p is used up
        assert camera_ipc.recv_packet(mine)[0]["code"] == "protocol_error"
    assert camera.counts() == {"ChannelFactoryInitialize": 1, "VideoClient": 1, "SetTimeout": 1, "Init": 1,
                               "GetImageSample": 1, "Close": 1}  # only the one good request touched the camera


@pytest.mark.parametrize("garbage", [b"\x00\x00\x00\x00", b"\x00\x00\x20\x00", b"\x00\x00\x00\x03abc",
                                     b"\x00\x00\x00\x02[]", b"\x00\x00\x00\x13{\"v\":2,\"op\":\"read\"}"])
def test_worker_stops_when_framing_is_lost(raw_worker, garbage):
    mine, proc, camera = raw_worker()
    warmed(mine)
    mine.sendall(garbage)
    assert camera_ipc.recv_packet(mine)[0]["code"] == "protocol_error"
    assert proc.wait(5) == 0
    assert camera.counts() == {"ChannelFactoryInitialize": 1}


def test_packets_round_trip_and_refuse_garbage():
    mine, theirs = socket.socketpair()
    with mine, theirs:
        camera_ipc.send_packet(mine, {"op": "frame", "jpeg_bytes": 3}, b"abc", fds=[0, 1])
        header, payload, fds = camera_ipc.recv_packet(theirs, 3)
        assert header == {"op": "frame", "jpeg_bytes": 3, "v": 1} and payload == b"abc" and len(fds) == 2
        for fd in fds:
            os.close(fd)
        with pytest.raises(camera_ipc.ProtocolError):
            camera_ipc.send_packet(mine, {"op": "x", "pad": "y" * 5000})
        camera_ipc.send_packet(mine, {"op": "frame", "jpeg_bytes": 4}, b"abcd")
        with pytest.raises(camera_ipc.ProtocolError):
            camera_ipc.recv_packet(theirs, 3)  # larger than the caller allows
    mine, theirs = socket.socketpair()
    with mine, theirs:
        mine.shutdown(socket.SHUT_WR)
        with pytest.raises(EOFError):
            camera_ipc.recv_packet(theirs)


def cancel_when_called(client, camera, permit, calls):
    wait_for(lambda: camera.counts().get("GetImageSample", 0) > calls)
    permit.revoke()
    client.cancel(permit.permit_id)


def test_mixed_cases_200(make, tmp_path):
    """200 permits of five kinds on one worker: every outcome right, the SDK called exactly when allowed."""
    new, camera = make(rpc_ms=60)
    client = new()
    client.start()
    seen, not_a_lock = [], os.open(os.devnull, os.O_RDONLY)  # not a regular file: the worker refuses it
    with lease_fd(tmp_path) as fd:
        for case in range(200):
            kind, permit, canceller = case % 5, lab.Permit(), None
            if kind == 1:
                permit.revoke()
            if kind == 2:
                canceller = threading.Thread(target=cancel_when_called, args=(
                    client, camera, permit, camera.counts().get("GetImageSample", 0)))
                canceller.start()
            try:
                read(client, not_a_lock if kind == 4 else fd, case, ms=-5 if kind == 3 else 2000, permit=permit)
                seen.append("frame")
            except lab.Stopped:
                seen.append("stopped")
            except CameraWorkerError as error:
                seen.append(error.code)
            if canceller:
                canceller.join(5)
    os.close(not_a_lock)
    want = {0: "frame", 1: "stopped", 2: "cancelled", 3: "expired", 4: "protocol_error"}
    assert seen == [want[i % 5] for i in range(200)]
    counts = camera.counts()
    assert counts["GetImageSample"] == 80 and counts["VideoClient"] == counts["Close"] == 80  # kinds 0 and 2 only
    assert client.state == "WARM" and client.generation == 1


def test_start_stop_100_times_leaves_nothing(make):
    new, camera = make()
    fds_before, pids = lab.open_fds(), []
    for _ in range(100):
        client = new()
        client.start()
        pids.append(client.pid)
        client.close()
    assert not [pid for pid in pids if lab.alive(pid)] and lab.open_fds() == fds_before
    assert camera.counts() == {"ChannelFactoryInitialize": 100}  # warming never touched a camera client


def test_unclosable_sdk_client_is_never_created(make, tmp_path):
    """The real unitree VideoClient has no Close(): the worker refuses, and the old probe stays allowed."""
    new, camera = make(close=False)
    client = new()
    client.start()
    assert client.close_api is False
    with lease_fd(tmp_path) as fd:
        with pytest.raises(CameraWorkerError) as error:
            read(client, fd)
    assert (error.value.code, error.value.sent) == ("sdk_error", False) and camera.counts().get("VideoClient") is None


def test_warm_failures_are_errors_without_camera_calls(make, monkeypatch):
    new, camera = make(init_ms=3000)
    client = new(warm_timeout_ms=500)
    begin = time.monotonic()
    with pytest.raises(CameraWorkerError) as error:
        client.start()
    assert error.value.code == "timeout" and time.monotonic() - begin < 2 and client.state == "FAILED"
    monkeypatch.setenv("PYTHONPATH", "")  # no SDK to import at all
    client = CameraWorkerClient(network_interface="lo", camera_python=sys.executable)
    with pytest.raises(CameraWorkerError) as error:
        client.start()
    assert error.value.code == "sdk_error" and "unitree_sdk2py" in str(error.value) and client.state == "FAILED"
    assert camera.counts().get("VideoClient") is None


def test_config_is_checked_before_anything_starts():
    bad = [dict(warm_timeout_ms=499), dict(warm_timeout_ms=15001), dict(warm_timeout_ms="5000"),
           dict(warm_timeout_ms=True), dict(kill_grace_ms=49), dict(kill_grace_ms=1001), dict(frame_max_age_ms=199),
           dict(frame_max_age_ms=3001), dict(frame_max_age_ms=1000.0), dict(attempts=0), dict(rpc_timeout_ms=0)]
    for options in bad:
        with pytest.raises(ValueError):
            CameraWorkerClient(network_interface="lo", **options)
    with pytest.raises(ValueError):
        CameraWorkerClient(network_interface=" ")
    client = CameraWorkerClient(network_interface="lo")
    assert (client.warm_timeout_ms, client.kill_grace_ms, client.frame_max_age_ms, client.state) == (
        5000, 250, 1000, "COLD")


def test_python38_worker_syntax():
    banned = ("send_fds", "recv_fds", "removeprefix", "removesuffix", "functools.cache", "to_thread", "zoneinfo",
              "math.lcm", "graphlib", "str | None", "list[", "dict[", "tuple[")
    for name in ("camera_worker.py", "camera_ipc.py"):
        source = (VOICE / "hb_voice" / name).read_text()
        ast.parse(source, filename=name, feature_version=(3, 8))
        assert not [word for word in banned if word in source], name
        modules = {n.module or "" for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)}
        assert not {m for m in modules if m.startswith("hb_voice") or "pipecat" in m}, name
        assert "pipecat" not in source
    python38 = shutil.which("python3.8")
    if python38:
        subprocess.run([python38, "-m", "py_compile", str(VOICE / "hb_voice" / "camera_worker.py"),
                        str(VOICE / "hb_voice" / "camera_ipc.py")], check=True)
