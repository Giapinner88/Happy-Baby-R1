"""S2b: the voice camera tool and the assistant overlay read through the warm camera worker; with the flag off nothing changes.

Everything runs a real worker process against a fake SDK (speed/bench_s2b.py), with the real overlay `capture` or the
controller's own, a real flock on a lock file and the real permit; only the assistant's HTTP calls and the Realtime client
are doubles."""
import asyncio
import fcntl
import gc
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "test" / "ai_lab"), str(ROOT / "voice"), str(ROOT / "assistant" / "runtime")]
from speed import bench_camera, bench_s2b as lab  # noqa: E402
from hb_voice import vision_tools  # noqa: E402
from hb_voice.config import VoiceConfig, VoiceConfigError  # noqa: E402

TUNING = ROOT / "voice" / "config" / "tuning.yaml"
SMALL = dict(init_ms=0, ctor_ms=0, rpc_ms=40, camera_timeout_s=0.1, jpeg=bench_camera.sized_jpeg(64 * 1024))
UNAVAILABLE = "camera_unavailable"
ATTACHED = "image_attached"


def scenario(tmp_path, body, **options):
    """Run `await body(world)` on a fresh World; the worker is warm unless worker=False or warm=False."""
    options = dict(SMALL, **options)
    warm = options.pop("warm", True)
    gc.collect()
    fds = bench_camera.open_fds()

    async def main():
        world = lab.World(tmp_path, **options)
        try:
            if world.client is not None and warm:
                await world.start()
            return await body(world)
        finally:
            leaked = await world.close()
            assert not leaked, leaked

    result = asyncio.run(main())
    assert bench_camera.open_fds() == fds
    return result


def nothing_happened(turn):
    assert (turn.status, turn.sdk, turn.probes, turn.images) == (UNAVAILABLE, 0, 0, [])


# --- configuration ---------------------------------------------------------------------------------------------------

def load(tmp_path, extra="", jpeg_limit=5000000):
    text = TUNING.read_text().replace("max_jpeg_bytes: 5000000", "max_jpeg_bytes: %d" % jpeg_limit)
    text = text.replace("  prefetch_ttl_s: 15.0\n", "  prefetch_ttl_s: 15.0\n" + extra, 1)
    path = tmp_path / "tuning.yaml"
    path.write_text(text)
    env = {"OPENAI_API_KEY": "sk-test-only", "ELEVENLABS_API_KEY": "x", "ELEVENLABS_VOICE_ID": "y",
           "UNITREE_NETWORK_INTERFACE": "eth10", "ALSA_DEVICE": "plughw:CARD=Audio,DEV=0", "ALSA_SAMPLE_RATE": "48000"}
    with patch.dict(os.environ, env, clear=True):
        return VoiceConfig.load(path)


def test_worker_is_off_by_default_and_the_keys_are_optional(tmp_path):
    config = load(tmp_path)
    assert (config.camera_worker_enabled, config.camera_worker_warm_timeout_ms, config.camera_worker_kill_grace_ms,
            config.camera_worker_frame_max_age_ms) == (False, 5000, 250, 1000)
    assert "worker_enabled" not in TUNING.read_text()  # the checked-in tuning is untouched
    on = load(tmp_path, "  worker_enabled: true\n  worker_warm_timeout_ms: 500\n  worker_kill_grace_ms: 1000\n"
                        "  worker_frame_max_age_ms: 3000\n")
    assert (on.camera_worker_enabled, on.camera_worker_warm_timeout_ms, on.camera_worker_kill_grace_ms,
            on.camera_worker_frame_max_age_ms) == (True, 500, 1000, 3000)


@pytest.mark.parametrize("key, value", [
    ("worker_enabled", '"false"'), ("worker_enabled", "1"), ("worker_enabled", "null"),
    ("worker_warm_timeout_ms", "499"), ("worker_warm_timeout_ms", "15001"), ("worker_warm_timeout_ms", "5000.0"),
    ("worker_warm_timeout_ms", '"5000"'), ("worker_warm_timeout_ms", "true"),
    ("worker_kill_grace_ms", "49"), ("worker_kill_grace_ms", "1001"), ("worker_kill_grace_ms", "0.25"),
    ("worker_frame_max_age_ms", "199"), ("worker_frame_max_age_ms", "3001"), ("worker_frame_max_age_ms", "[]")])
def test_worker_settings_are_checked_before_anything_starts(tmp_path, key, value):
    with pytest.raises(VoiceConfigError, match=key):
        load(tmp_path, "  %s: %s\n" % (key, value))


def test_a_jpeg_limit_the_worker_cannot_carry_is_refused_only_when_the_worker_is_on(tmp_path):
    assert load(tmp_path, "  worker_enabled: false\n", 20_000_000).camera_max_jpeg_bytes == 20_000_000
    assert load(tmp_path, "  worker_enabled: true\n", 16_000_000).camera_max_jpeg_bytes == 16_000_000
    with pytest.raises(VoiceConfigError, match="max_jpeg_bytes"):
        load(tmp_path, "  worker_enabled: true\n", 16_000_001)


def test_the_app_builds_the_worker_client_it_imports(tmp_path):
    """The limits the tuning file allows are all limits the client accepts, as run_bot passes them."""
    from hb_voice import app, camera_client
    assert app.CameraWorkerClient is camera_client.CameraWorkerClient
    for warm, grace, age, jpeg in ((500, 50, 200, 4), (15000, 1000, 3000, 16_000_000)):
        config = load(tmp_path, "  worker_enabled: true\n  worker_warm_timeout_ms: %d\n  worker_kill_grace_ms: %d\n"
                                "  worker_frame_max_age_ms: %d\n" % (warm, grace, age), jpeg_limit=jpeg)
        for timeout_s in (0.05, 5.0):  # the ends of camera.capture_timeout_s
            client = camera_client.CameraWorkerClient(
                network_interface=config.network_interface, camera_python=config.camera_python,
                warm_timeout_ms=config.camera_worker_warm_timeout_ms, kill_grace_ms=config.camera_worker_kill_grace_ms,
                frame_max_age_ms=config.camera_worker_frame_max_age_ms, rpc_timeout_ms=round(timeout_s * 1000),
                max_jpeg_bytes=config.camera_max_jpeg_bytes)
            assert (client.warm_timeout_ms, client.max_jpeg_bytes) == (warm, jpeg)


# --- the old path ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode, base_lock", [("overlay", False), ("base", False), ("base", True)])
def test_old_probe_unchanged(tmp_path, mode, base_lock):
    """Flag off: no worker object, the probe answers every call, the new code is never entered."""
    async def body(world):
        assert world.vision._camera_worker is None
        await world.vision.start_camera_worker()  # no-ops
        await world.vision.close_camera_worker()
        seen = []
        for _ in range(3):
            with patch.object(vision_tools.VisionToolController, "_capture_authorized",
                              side_effect=AssertionError("worker path entered")):
                turn = await world.turn()
            seen.append((turn.status, turn.sdk, turn.probes, turn.images == [world.jpeg]))
        assert seen == [(ATTACHED, 0, 1, True)] * 3 and world.tempdirs == 3
        assert vision_tools.CameraCapture(b"", 0.0, "").worker_ipc_ms == 0.0
    scenario(tmp_path, body, worker=False, mode=mode, base_lock=base_lock, camera_timeout_s=0.5)


def test_prefetch_still_works_without_the_worker(tmp_path):
    async def body(world):
        world.activate()
        assert world.vision.prefetch() is True and world.vision._prefetch_task is not None
        await world.until(lambda: world.counts()["probe"] == 1)
        await asyncio.wait({world.vision._prefetch_task}, timeout=5)
        assert world.vision._prefetch_task.result().jpeg == world.jpeg
    scenario(tmp_path, body, worker=False, mode="base", base_lock=False)


# --- the new path ----------------------------------------------------------------------------------------------------

def test_worker_one_base64(tmp_path):
    async def body(world):
        real, sizes = vision_tools.base64.b64encode, []

        def counting(data, *args, **kwargs):
            sizes.append(len(data))
            return real(data, *args, **kwargs)
        with patch.object(vision_tools.base64, "b64encode", counting):
            turn = await world.turn()
        big = [size for size in sizes if size >= len(world.jpeg)]
        assert turn.status == ATTACHED and len(turn.images) == 1 and len(big) == 1 and big[0] == len(turn.images[0])
        assert turn.result["jpeg_bytes"] == len(turn.images[0]) and turn.sdk == 1 and turn.probes == 0
        world.vision._latency_tracker = tracker = Mock()
        await world.turn()
        assert tracker.camera_capture.call_args.kwargs["subprocess_ms"] == 0.0  # no process was started for this frame
    scenario(tmp_path, body, worker=True)


def test_worker_no_prefetch(tmp_path):
    async def body(world):
        assert world.vision.prefetch() is False and world.vision._prefetch_task is None
        await asyncio.sleep(0.1)
        assert world.counts() == {"sdk": 0, "probe": 0, "acquire": 0, "release": 0}
        assert world.tempdirs == 0
    scenario(tmp_path, body, worker=True)


def test_warm_path_makes_no_jpeg_directory_and_the_probe_path_does(tmp_path):
    async def body(world):
        for _ in range(10):
            turn = await world.turn()
            assert (turn.status, turn.sdk, turn.probes, turn.shot is not None) == (ATTACHED, 1, 0, True)
        assert world.tempdirs == 0
    scenario(tmp_path / "worker", body, worker=True)

    async def legacy(world):
        for _ in range(3):
            assert (await world.turn()).status == ATTACHED
        assert world.tempdirs == 3
    scenario(tmp_path / "legacy", legacy, worker=False)


def test_worker_overlay_exclusive(tmp_path):
    """Two calls of one turn at once: two leases, two reads, never together; the lock is held during each read."""
    async def body(world):
        before = world.counts()["sdk"]
        turn = await world.turn(calls=2)
        assert turn.statuses == [ATTACHED] * 2 and (turn.sdk, turn.probes) == (2, 0)
        assert sorted(image_shot(image) for image in turn.images) == [before + 1, before + 2]
        order = [path for path, _ in world.events]
        assert order == ["/camera/acquire", "/camera/release"] * 2
        (acquire1, release1, acquire2, release2), (first, second) = [t for _, t in world.events], world.rpcs()[-2:]
        assert acquire1 < first[0] <= first[1] < release1 <= acquire2 < second[0] <= second[1] < release2
        assert world.audit() == {"rpcs": 2, "overlapping": 0, "unlocked": 0}
        with open(world.lock, "a") as handle:  # neither our lease nor the worker's copy is left holding the lock
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle, fcntl.LOCK_UN)
        with open(world.lock, "a") as other:  # somebody else owns the camera: nothing is read, the lease is returned
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            refused = await world.turn()
        nothing_happened(refused)
        assert refused.acquires == refused.releases == 1
        again = await world.turn()
        assert (again.status, again.sdk) == (ATTACHED, 1) and world.client.state == "WARM"
    scenario(tmp_path, body, worker=True, mode="overlay")


def image_shot(image):
    return int(lab.SHOT.search(image[:64]).group(1))


def test_worker_without_overlay_fails_closed(tmp_path):
    """The base capture has a lock only when approach_tools provides one: without it the worker is never asked."""
    async def without(world):
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, turn.images == [world.jpeg]) == (ATTACHED, 0, 1, True)
        assert world.client.state == "WARM" and world.camera.counts().get("GetImageSample") is None
    scenario(tmp_path / "a", without, worker=True, mode="base", base_lock=False)

    async def with_lock(world):
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, turn.acquires) == (ATTACHED, 1, 0, 0)
        assert world.audit() == {"rpcs": 1, "overlapping": 0, "unlocked": 0}
        fd = os.open(world.lock, os.O_RDWR)  # somebody else holds the camera: no worker, no probe
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            nothing_happened(await world.turn())
        finally:
            os.close(fd)
        assert (await world.turn()).status == ATTACHED
    scenario(tmp_path / "b", with_lock, worker=True, mode="base", base_lock=True)


@pytest.mark.parametrize("mode", ["overlay", "base"])
def test_barge_in_while_waiting_lease(tmp_path, mode):
    async def body(world):
        if mode == "overlay":
            world.hold.clear()  # the assistant is slow to answer /camera/acquire

            async def during(task):
                await world.until(lambda: world.counts()["acquire"] == 1)
                began = time.monotonic()
                task.cancel()
                world.vision.stop_captures()  # CameraConsent.open_turn: the person spoke again
                await asyncio.wait({task}, timeout=1)
                assert task.cancelled() and time.monotonic() - began < 0.2
                world.hold.set()
        else:
            await world.vision._capture_lock.acquire()  # another capture owns the camera

            async def during(task):
                await asyncio.sleep(0.02)
                began = time.monotonic()
                task.cancel()
                world.vision.stop_captures()
                await asyncio.wait({task}, timeout=1)
                assert task.cancelled() and time.monotonic() - began < 0.2
                world.vision._capture_lock.release()
        turn = await world.turn(during=during)
        assert turn.cancelled
        await world.until(lambda: not world.vision._capture_lock.locked())
        await world.until(lambda: world.counts()["acquire"] == world.counts()["release"])
        assert world.counts()["sdk"] == 0 and world.counts()["probe"] == 0 and not turn.images
        following = await world.turn()
        assert (following.status, following.sdk, following.probes) == (ATTACHED, 1, 0)
    scenario(tmp_path, body, worker=True, mode=mode)


@pytest.mark.parametrize("how", ["before_queue", "at_request", "at_go", "during_rpc"])
def test_no_image_after_revoke(tmp_path, how):
    async def body(world):
        pid, calls = world.client.pid, world.counts()["sdk"]
        if how == "before_queue":
            turn = await world.turn(revoke_first=True)
        elif how == "during_rpc":
            async def during(task):
                await world.until(lambda: world.counts()["sdk"] > calls)
                world.vision.stop_captures()
            turn = await world.turn(during=during)
        else:
            turn = await world.turn(permit=world.permit({"at_request": 1, "at_go": 2}[how]))
        assert (turn.status, turn.probes, turn.images) == (UNAVAILABLE, 0, [])
        assert turn.sdk == (1 if how == "during_rpc" else 0)  # an RPC already granted ends, its frame is dropped
        assert world.client.state == "WARM" and world.client.pid == pid  # a stop is not a worker fault
        again = await world.turn()
        assert (again.status, again.sdk, again.probes) == (ATTACHED, 1, 0) and again.shot == world.counts()["sdk"]
    scenario(tmp_path, body, worker=True)


@pytest.mark.parametrize("mode, code", [("timeout", "timeout"), ("raise", "sdk_error"), ("transport", "sdk_error")])
def test_a_sent_read_that_fails_never_falls_back_to_the_probe(tmp_path, mode, code):
    async def body(world):
        first = world.client.pid
        world.modes_next(mode)
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, turn.images) == (UNAVAILABLE, 1, 0, [])
        assert world.client.state == "FAULT" and world.client.generation == 1
        later = await world.turn()  # the worker is gone: the first read of the next turn uses the old probe
        assert (later.status, later.sdk, later.probes, later.images == [world.jpeg]) == (ATTACHED, 0, 1, True)
        await world.until(lambda: world.client.state == "WARM")  # and starts one new process in the background
        assert world.client.generation == 2 and world.client.pid != first
        warm = await world.turn()
        assert (warm.status, warm.sdk, warm.probes) == (ATTACHED, 1, 0)
        assert world.camera.counts()["VideoClient"] == 2 and world.audit()["overlapping"] == 0
    scenario(tmp_path, body, worker=True)


def test_a_bad_jpeg_is_read_again_in_the_same_turn_and_attempts_are_limited(tmp_path):
    async def body(world):
        pid, calls = world.client.pid, world.counts()["sdk"]
        world.modes_next("short")
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, len(turn.images)) == (ATTACHED, 2, 0, 1)
        assert turn.shot == calls + 2 and world.client.pid == pid
        world.modes_next("short", "short", "short")
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, turn.images) == (UNAVAILABLE, 3, 0, [])
        assert world.client.pid == pid and world.client.state == "WARM"
    scenario(tmp_path, body, worker=True, attempts=3)


@pytest.mark.parametrize("mode", ["overlay", "base"])
def test_a_cold_or_failed_worker_leaves_the_probe_in_charge(tmp_path, mode):
    async def cold(world):
        assert world.client.state == "COLD"
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes, turn.images == [world.jpeg]) == (ATTACHED, 0, 1, True)
        assert world.client.state == "COLD" and world.camera.counts().get("VideoClient") is None
        await world.start()
        warm = await world.turn()
        assert (warm.status, warm.sdk, warm.probes) == (ATTACHED, 1, 0)
    scenario(tmp_path / "cold", cold, worker=True, warm=False, mode=mode)

    async def broken(world):
        world.client.camera_python = str(tmp_path / "no-such-python")
        await world.vision.start_camera_worker()  # logs a warning and returns
        assert world.client.state == "FAULT"
        turn = await world.turn()
        assert (turn.status, turn.sdk, turn.probes) == (ATTACHED, 0, 1)
    scenario(tmp_path / "broken", broken, worker=True, warm=False, mode=mode)


def test_closing_while_the_worker_is_still_warming_leaves_no_process(tmp_path):
    async def body(world):
        task = asyncio.create_task(world.vision.start_camera_worker())
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await world.vision.close_camera_worker()
        await world.vision.close_camera_worker()  # twice is fine
        await world.until(lambda: world.camera.counts().get("VideoClient") == 1, 5)
        await world.until(lambda: not [c for c in world.camera.calls("VideoClient") if bench_camera.alive(c["pid"])], 5)
        assert world.client.state == "STOPPED"
    scenario(tmp_path, body, worker=True, warm=False, init_ms=700)


# --- 200 mixed turns -------------------------------------------------------------------------------------------------

async def cycle(world, log):
    """Thirteen turns of eleven kinds. Every turn is checked against what it was allowed to do."""
    overlay = world.mode == "overlay"
    leases = 1 if overlay else 0

    async def turn(**kwargs):
        got = await world.turn(**kwargs)
        log.append(got)
        return got

    async def expect(kind, got, *, sdk, probes=0, images=0, status=ATTACHED):
        assert (got.status, got.sdk, got.probes, len(got.images)) == (status, sdk, probes, images), kind

    async def worker_ok(kind, **kwargs):
        before, pid = world.counts()["sdk"], world.client.pid
        got = await turn(**kwargs)
        await expect(kind, got, sdk=1, images=1)
        assert got.shot == before + 1 and world.client.pid == pid and got.acquires == got.releases == leases, kind

    async def after(kind, got, *, sdk):
        await expect(kind, got, sdk=sdk, status=UNAVAILABLE)
        assert got.acquires == got.releases or not overlay

    await worker_ok("ok")

    got = await turn(revoke_first=True)
    await expect("stop_before_start", got, sdk=0, status=UNAVAILABLE)
    assert got.acquires == 0

    await world.vision._capture_lock.acquire()

    async def release_later(task):
        await asyncio.sleep(0.02)
        world.vision.stop_captures()
        world.vision._capture_lock.release()
    await after("stop_waiting_queue", await turn(during=release_later), sdk=0)

    await after("revoke_at_request", await turn(permit=world.permit(1)), sdk=0)
    await after("revoke_at_go", await turn(permit=world.permit(2)), sdk=0)

    calls = world.counts()["sdk"]

    async def revoke_in_rpc(task):
        await world.until(lambda: world.counts()["sdk"] > calls)
        world.vision.stop_captures()
    await after("revoke_during_rpc", await turn(during=revoke_in_rpc), sdk=1)

    calls = world.counts()["sdk"]

    async def barge_in(task):
        await world.until(lambda: world.counts()["sdk"] > calls)
        began = time.monotonic()
        task.cancel()
        world.vision.stop_captures()
        await asyncio.wait({task}, timeout=1)
        assert task.cancelled() and time.monotonic() - began < 0.2
        assert world.vision._capture_lock.locked()  # the camera is still the abandoned capture's
    got = await turn(during=barge_in)
    await world.until(lambda: not world.vision._capture_lock.locked())
    await world.until(lambda: world.counts()["acquire"] == world.counts()["release"])
    assert (got.cancelled, got.images, world.counts()["sdk"] - calls) == (True, [], 1)
    assert len(world.camera.calls("GetImageSampleEnd")) == world.counts()["sdk"]  # lock freed only after the read ended

    before = world.counts()["sdk"]
    world.modes_next("short")
    got = await turn()
    await expect("short_then_ok", got, sdk=2, images=1)
    assert got.shot == before + 2

    for fault in ("timeout", "raise"):
        world.modes_next(fault)
        await expect(fault, await turn(), sdk=1, status=UNAVAILABLE)
        assert world.client.state == "FAULT"
        got = await turn()  # the retired worker is not asked again; the old probe answers this turn
        await expect(fault + "_fallback", got, sdk=0, probes=1, images=1)
        assert got.images[0] == world.jpeg
        await world.until(lambda: world.client.state == "WARM")
        if fault == "timeout":
            await worker_ok("ok_after_restart")


def test_mixed_turns_200(tmp_path):
    """Two worlds, the real overlay capture and the base capture, 8 cycles each: 13 turns per cycle, 208 in all."""
    cycles = 8
    gc.collect()
    fds = bench_camera.open_fds()

    async def main():
        worlds = [lab.World(tmp_path / name, worker=True, mode=name, **SMALL) for name in ("overlay", "base")]
        logs, leaked = {world: [] for world in worlds}, []
        try:
            for world in worlds:
                await world.start()
            for _ in range(cycles):
                for world in worlds:
                    await cycle(world, logs[world])
        finally:
            for world in worlds:
                leaked += await world.close()
        return worlds, logs, leaked

    worlds, logs, leaked = asyncio.run(main())
    assert not leaked and bench_camera.open_fds() == fds
    assert sum(len(log) for log in logs.values()) >= 200
    for world in worlds:
        turns = logs[world]
        assert len(turns) == 13 * cycles
        audit = world.audit()
        assert audit["overlapping"] == 0 and audit["unlocked"] == 0  # no RPC outside the lock, none on top of another
        assert audit["rpcs"] == 8 * cycles == sum(t.sdk for t in turns)  # exactly the reads that were allowed
        assert sum(len(t.images) for t in turns) == 5 * cycles  # one picture per turn that was meant to get one
        assert sum(t.probes for t in turns) == 2 * cycles == world.camera.counts()["probe"]
        assert world.tempdirs == 2 * cycles  # only the two probe fallbacks of each cycle made a JPEG directory
        assert world.client.generation == 1 + 2 * cycles and world.camera.counts()["VideoClient"] == 1 + 2 * cycles
