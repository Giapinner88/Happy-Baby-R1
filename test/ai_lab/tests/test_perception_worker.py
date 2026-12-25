"""T034: the worker boundary with a fake model, a real process and a real socket. No picture and no model."""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, ROOT)
from hybrid import perception as P  # noqa: E402
from hybrid.evidence import Ledger, Rejected  # noqa: E402

FRAME = np.zeros((48, 64, 3), np.uint8)
LARGE = np.zeros((1080, 1920, 3), np.uint8)  # more than a socket buffer holds

FAKE = r'''
import os, select, socket, sys, time
sys.path.insert(0, sys.argv[1])
from hybrid.perception import Reading, _pack, serve
mode, log, fd = sys.argv[2], sys.argv[3], int(sys.argv[4])
first = not os.path.exists(log)
open(log, "a").close()
if mode.startswith("once:"):  # only the first process misbehaves
    mode = mode[5:] if first else "ok"
sock = socket.socket(fileno=fd)
if mode == "die_before":  # gone while the picture is still on its way
    sock.sendall(_pack({"op": "ready"}))
    select.select([sock], [], [])
    os._exit(3)

def load():
    if mode == "slow_load":
        time.sleep(1.5)
    def run(kind, shape, payload, stop):
        with open(log, "a") as out:
            out.write("%d %s %d\n" % (os.getpid(), kind, len(payload)))
        if mode == "die_after":
            os._exit(3)
        if mode == "hang":
            time.sleep(60)
        if mode == "slow":
            time.sleep(1)
        if mode == "slow_first" and sum(1 for _ in open(log)) == 1:
            time.sleep(1)
        if mode == "wait_cancel":
            while not stop():
                time.sleep(.01)
            open(log + ".stopped", "w").close()
            return Reading(None, "cancelled")
        if mode == "crash":
            raise RuntimeError("model broke")
        return Reading(3 if kind == "people" else 2, "clear", .9, "fake")
    return run

serve(sock, load)
'''


@pytest.fixture
def workers(tmp_path):
    made = []
    (tmp_path / "tmp").mkdir()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(tmp_path / "tmp"))

    def make(mode="ok", warm=True, **options):
        options.setdefault("margin_s", .2)  # this host is busy, the tests are not about milliseconds
        worker = P.Worker([sys.executable, "-c", FAKE, ROOT, mode, str(tmp_path / "log")], env=env, **options)
        made.append(worker)
        if warm:
            assert worker.warm(20)
        return worker

    yield make
    for worker in made:
        worker.close()
    assert list((tmp_path / "tmp").iterdir()) == []  # no picture went to disk
    assert {p.name for p in tmp_path.iterdir()} <= {"tmp", "log", "log.stopped"}


def turn():
    ledger = Ledger("s1")
    ledger.begin()
    return ledger


def picture(ledger, grant="g", frame="f1"):
    """A grant, and the capture side asking before it takes the frame."""
    ledger.grant(grant, ["capture", "process", "local"])
    ledger.ask("camera", "observation", budget_s=30, grant=grant, frame=frame)
    return grant, frame


def read(worker, ledger, kind="people", grant="g", frame="f1", budget_s=10, image=FRAME):
    picture(ledger, grant, frame)
    return worker.read(ledger, kind, grant, frame, image, ledger.clock(), budget_s=budget_s)


def collect(worker, ledger, seconds=10):
    got, end = [], time.monotonic() + seconds
    while worker._pending and time.monotonic() < end:
        got += worker.collect(ledger, .02)
    return got + worker.collect(ledger)


def reaped(pid):
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    return False


def received(tmp_path):
    return (tmp_path / "log").read_text().split("\n")[:-1]


def codes(ledger):
    return [c for _, _, c in ledger.refused]


def test_one_process_serves_one_request_after_another(workers, tmp_path):
    worker, ledger = workers(), turn()
    first = read(worker, ledger)
    pid = worker.process.pid
    second = read(worker, ledger, "fingers", "g2", "f2")
    assert (first.value.amount, second.value.amount, second.value.unit) == (3, 2, "ngón")
    assert worker.process.pid == pid and worker.starts == 1 and ledger.usable() == [first, second]
    assert len(received(tmp_path)) == 2


@pytest.mark.parametrize("mode,image", [("once:die_before", LARGE), ("once:die_after", FRAME)])
def test_a_dead_worker_is_one_failed_evidence_and_a_new_process_for_the_next(workers, tmp_path, mode, image):
    worker, ledger = workers(mode), turn()
    pid = worker.process.pid
    evidence = read(worker, ledger, image=image)
    assert (evidence.state, evidence.reason) == ("failed", "worker_died") and ledger.usable() == [evidence]
    assert worker.process is None and reaped(pid)
    after = read(worker, ledger, grant="g2", frame="f2", image=image)
    assert after.value.amount == 3 and worker.starts == 2 and worker.process.pid != pid
    # the first frame was never sent again
    assert len(received(tmp_path)) == (1 if mode.endswith("before") else 2)


def test_a_worker_that_died_while_idle_is_replaced_before_the_frame_leaves(workers):
    worker, ledger = workers(), turn()
    worker.process.kill()
    worker.process.wait()
    assert read(worker, ledger).value.amount == 3 and worker.starts == 2


def test_a_slow_worker_fails_within_the_budget_and_stays(workers, tmp_path):
    """One late answer killed the process, and the models were loaded again while the computer was busy."""
    worker, ledger = workers("slow_first"), turn()
    pid = worker.process.pid
    start = time.monotonic()
    evidence = read(worker, ledger, budget_s=.6)
    assert time.monotonic() - start < .6 and (evidence.state, evidence.reason) == ("failed", "timeout")
    assert not worker.free and not worker.warm(.01)  # who cannot wait goes elsewhere
    after = read(worker, ledger, "fingers", "g2", "f2")
    assert after.value.unit == "ngón" and after.value.amount == 2 and ledger.usable() == [evidence, after]  # not the 3 of the late one
    assert worker.free and worker.process.pid == pid and worker.starts == 1 and len(received(tmp_path)) == 2


@pytest.mark.parametrize("over", ["forgotten", "timeout"])
def test_a_late_answer_is_never_the_answer_of_the_next_conversation(workers, over):
    """Each ledger gives its requests the same names again."""
    worker, ledger = workers("slow_first"), turn()
    if over == "timeout":
        read(worker, ledger, budget_s=.5)
    else:
        picture(ledger)
        worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=10)
    worker.forget()
    other = turn()
    picture(other)
    link = worker.submit(other, "fingers", "g", "f1", FRAME, other.clock(), budget_s=10)
    assert [(e.link, e.value.amount) for e in collect(worker, other)] == [(link, 2)] and worker.starts == 1


def test_a_hung_worker_is_replaced_and_costs_nobody_time(workers, tmp_path):
    worker, ledger = workers("once:hang", hung_s=2), turn()
    pid = worker.process.pid
    evidence = read(worker, ledger, budget_s=1)
    assert (evidence.state, evidence.reason) == ("failed", "timeout") and worker.process.pid == pid
    time.sleep(1.2)
    start = time.monotonic()
    assert not worker.warm(.01) and time.monotonic() - start < .5 and worker.process is None and reaped(pid)
    assert read(worker, ledger, grant="g2", frame="f2").value.amount == 3
    assert worker.starts == 2 and len(received(tmp_path)) == 2


def test_a_worker_that_rested_long_does_not_hang(workers):
    worker, ledger = workers("slow", hung_s=2), turn()
    time.sleep(2.2)
    assert read(worker, ledger).value.amount == 3 and worker.starts == 1


def test_a_hung_worker_nobody_collected_from_is_replaced_at_the_next_request(workers):
    worker, ledger = workers("once:hang", hung_s=1), turn()
    picture(ledger)
    worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=1)
    time.sleep(1.2)
    assert read(worker, ledger, grant="g2", frame="f2").value.amount == 3 and worker.starts == 2


def test_a_late_result_is_refused_by_the_ledger(workers):
    worker, ledger = workers("slow"), turn()
    picture(ledger)
    worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=.5)
    time.sleep(2.5)  # it answered long ago, after the deadline
    assert worker.collect(ledger) == [] and ledger.usable() == [] and codes(ledger) == ["late"]
    assert worker.starts == 1


def test_a_cancelled_request_stops_the_work(workers, tmp_path):
    worker, ledger = workers("wait_cancel"), turn()
    picture(ledger)
    link = worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=30)
    time.sleep(.3)
    assert worker.collect(ledger) == []
    worker.cancel(link.request)
    (evidence,) = collect(worker, ledger)
    assert evidence.state == "cancelled" and evidence.value is None and (tmp_path / "log.stopped").exists()


@pytest.mark.parametrize("stop", ["cancel", "revise", "revoke"])
def test_read_gives_up_when_the_turn_moves_on(workers, tmp_path, stop):
    worker, ledger = workers("wait_cancel"), turn()
    inner = worker.collect

    def moves_on(book, wait_s=0.0):
        got = inner(book, wait_s)
        book.revoke("g") if stop == "revoke" else getattr(book, stop)()
        return got

    worker.collect = moves_on
    start = time.monotonic()
    assert read(worker, ledger, budget_s=30) is None and time.monotonic() - start < 10
    worker.collect = inner
    assert collect(worker, ledger) == [] and ledger.usable() == []
    assert (tmp_path / "log.stopped").exists() and worker.starts == 1  # stopped, not killed


def test_two_requests_at_once(workers):
    worker, ledger = workers("slow_first"), turn()
    picture(ledger)
    now = ledger.clock()
    a = worker.submit(ledger, "people", "g", "f1", FRAME, now, budget_s=10)
    b = worker.submit(ledger, "fingers", "g", "f1", FRAME, now, budget_s=10)  # a second source of the same frame
    got = {e.link.request: e.value.amount for e in collect(worker, ledger)}
    assert got == {a.request: 3, b.request: 2}


def test_a_queued_request_that_runs_out_of_time_does_not_kill_the_worker(workers, tmp_path):
    worker, ledger = workers("slow_first"), turn()
    picture(ledger)
    now = ledger.clock()
    slow = worker.submit(ledger, "people", "g", "f1", FRAME, now, budget_s=10)
    short = worker.submit(ledger, "fingers", "g", "f1", FRAME, now, budget_s=.5)
    got = {e.link.request: e.state for e in collect(worker, ledger)}
    assert got == {slow.request: "ready", short.request: "failed"} and worker.starts == 1
    assert len(received(tmp_path)) == 1  # the frame whose time was over never reached the model


def test_a_cancel_that_came_too_late_does_not_stop_a_later_request_of_the_same_name(workers):
    worker, ledger = workers(), turn()
    picture(ledger)
    link = worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=10)
    time.sleep(1)  # answered, not yet collected
    worker.cancel(link.request)
    collect(worker, ledger)
    other = turn()  # a new ledger starts its numbering again
    assert read(worker, other).value.amount == 3 and worker.starts == 1


def test_read_keeps_the_answer_to_another_request(workers):
    worker, ledger = workers(), turn()
    picture(ledger)
    other = worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=10)
    mine = worker.read(ledger, "fingers", "g", "f1", FRAME, ledger.clock(), budget_s=10)
    assert mine.value.amount == 2 and [e.link.request for e in collect(worker, ledger)] == [other.request]


def test_a_worker_still_loading_is_not_killed(workers):
    worker, ledger = workers("slow_load", warm=False), turn()
    early = read(worker, ledger, budget_s=.6)
    pid = worker.process.pid
    assert (early.state, early.reason) == ("failed", "not_ready")
    assert read(worker, ledger, grant="g2", frame="f2").value.amount == 3
    assert worker.process.pid == pid and worker.starts == 1


def test_a_worker_that_never_loads_is_retired(workers):
    worker, ledger = workers("slow_load", warm=False, start_limit_s=.3), turn()
    evidence = read(worker, ledger)
    assert (evidence.state, evidence.reason) == ("failed", "not_ready") and worker.process is None


def test_a_model_error_is_failed_evidence_and_the_worker_stays(workers):
    worker, ledger = workers("crash"), turn()
    evidence = read(worker, ledger)
    assert (evidence.state, evidence.reason) == ("failed", "detector_error:RuntimeError")
    assert read(worker, ledger, grant="g2", frame="f2").state == "failed" and worker.starts == 1


def test_revoked_before_the_frame_leaves(workers, tmp_path):
    worker, ledger = workers(warm=False), turn()
    ledger.grant("g", ["capture", "process"])
    ledger.revoke("g")
    with pytest.raises(Rejected, match="grant"):
        worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock())
    assert worker.starts == 0 and not (tmp_path / "log").exists()


@pytest.mark.parametrize("when", ["sent", "answered"])
def test_revoked_after_the_frame_left(workers, when):
    worker, ledger = workers(), turn()
    picture(ledger)
    worker.submit(ledger, "people", "g", "f1", FRAME, ledger.clock(), budget_s=10)
    if when == "answered":
        time.sleep(1)  # the answer waits in the socket
    ledger.revoke("g")
    assert collect(worker, ledger) == [] and ledger.usable() == [] and codes(ledger) == ["unknown"]


def test_revoked_after_the_answer_was_accepted(workers):
    worker, ledger = workers(), turn()
    assert read(worker, ledger) and ledger.usable()
    ledger.revoke("g")
    assert ledger.usable() == []


def test_a_broken_frame_never_reaches_a_process(workers):
    worker, ledger = workers(warm=False), turn()
    evidence = read(worker, ledger, image=np.zeros((8, 8), np.uint8))
    assert (evidence.state, evidence.reason) == ("failed", "bad_frame") and worker.starts == 0


def test_close_reaps_the_process(workers):
    worker = workers()
    pid = worker.process.pid
    worker.close()
    assert reaped(pid) and worker.process is None


def test_the_real_command_points_at_this_module():
    words = P.command("yolo.onnx", "pose.onnx", 3)
    assert words[0] == sys.executable and words[-3:] == ["yolo.onnx", "pose.onnx", "3"] and ROOT in words[2]
