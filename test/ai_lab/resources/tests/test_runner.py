"""Runner logic with a fake card and small CPU children. No GPU is touched."""
import csv
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import runner  # noqa: E402

MIB = runner.MIB


class FakeCard:
    """Children claim GPU memory by writing MiB to a file named after their PID."""
    uuid, name, label = "GPU-fake", "fake", "gpu9"

    def __init__(self, claims, free=24000 * MIB, base=100 * MIB, uuid=None):
        self.claims, self.free, self.base = claims, free, base
        self.app_uuid = uuid or self.uuid
        self.broken = False

    def read(self):
        if self.broken and list(self.claims.iterdir()):
            raise runner.SamplerError("gone")
        apps = [(self.app_uuid, int(p.name), int(p.read_text() or 0) * MIB)
                for p in self.claims.iterdir() if Path("/proc", p.name).exists()]
        apps.append((self.uuid, 1, None))  # a stranger we may not inspect
        return runner.Reading(self.base + sum(a[2] or 0 for a in apps), self.free, apps)


PRELUDE = """
import os, signal, subprocess, sys, time
def claim(mib):
    path = os.path.join(os.environ["CLAIMS"], str(os.getpid()))
    open(path, "w").write(str(mib))
"""


@pytest.fixture
def lab(tmp_path, monkeypatch):
    claims = tmp_path / "claims"
    claims.mkdir()
    monkeypatch.setenv("CLAIMS", str(claims))

    def go(code, card=None, timeout=10, profile="edge_4gb", **kw):
        return runner.run([sys.executable, "-c", PRELUDE + code], profile, card or FakeCard(claims),
                          timeout, tmp_path / "out", "case", **kw)
    go.claims, go.tmp = claims, tmp_path
    return go


def alive(pid):
    try:
        return Path("/proc", str(pid), "stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


def pids(lab):
    return [int(p.name) for p in lab.claims.iterdir()]


def test_pass_records_peak_baseline_and_no_identity(lab):
    folder, s = lab("claim(700); x = bytearray(50 << 20); time.sleep(.7)")
    assert (s["verdict"], s["exit_code"], s["enforcement"]) == ("PASS", 0, "observed_only")
    assert s["peak"]["gpu_job_bytes"] == 700 * MIB
    assert s["baseline"]["gpu_used_bytes"] == 100 * MIB
    assert s["peak"]["gpu_card_used_bytes"] == 800 * MIB
    assert s["peak"]["host_rss_bytes"] > 50 * MIB and s["peak"]["host_pss_bytes"] > 50 * MIB
    assert s["cleanup"]["gpu_back_to_baseline"] is True
    rows = list(csv.DictReader(open(folder / "resources.csv")))
    assert [r["phase"] for r in rows[:4]] == ["baseline"] * 3 + ["run"]
    text = (folder / "summary.json").read_text() + (folder / "resources.csv").read_text()
    for secret in (str(Path.home()), os.uname().nodename, "GPU-fake", str(lab.tmp)):
        assert secret not in text
    assert json.loads((folder / "summary.json").read_text()) == s
    assert lab("pass")[0] != folder


def test_breach_stops_only_the_job(lab):
    bystander = subprocess.Popen(["sleep", "30"])
    try:
        _, s = lab("claim(100); time.sleep(.5); claim(5000); time.sleep(30)")
        assert (s["verdict"], s["reasons"]) == ("FAIL", ["budget_breach"])
        assert s["exit_code"] == -signal.SIGTERM and s["wall_s"] < 5
        assert not any(map(alive, pids(lab)))
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


def test_timeout_removes_detached_and_stubborn_grandchildren(lab):
    # The middle process exits, so the grandchild is orphaned, in its own session, ignoring TERM.
    _, s = lab("""
grandchild = '''
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(os.path.join(os.environ["CLAIMS"], str(os.getpid())), "w").write("250")
time.sleep(60)
'''
middle = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', sys.argv[1]], start_new_session=True)"
subprocess.run([sys.executable, "-c", middle, grandchild])
time.sleep(60)
""", timeout=1.5)
    assert (s["verdict"], s["reasons"]) == ("FAIL", ["timeout"])
    assert s["peak"]["gpu_job_bytes"] == 250 * MIB  # still attributed after being orphaned
    assert s["cleanup"]["survivors"] == 0
    assert len(pids(lab)) == 1 and not alive(pids(lab)[0])


def test_nonzero_exit_and_leftover_child(lab):
    _, s = lab("""
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
sys.exit(7)""")
    assert (s["verdict"], s["reasons"], s["exit_code"]) == ("FAIL", ["nonzero_exit"], 7)
    assert s["cleanup"]["stopped_by_runner"] == 1 and s["cleanup"]["survivors"] == 0


@pytest.mark.parametrize("profile,free", [("edge_4gb", 4300), ("full_24gb", 12000)])
def test_skip_never_launches(lab, profile, free):
    _, s = lab("claim(1)", card=FakeCard(lab.claims, free=free * MIB), profile=profile)
    assert (s["verdict"], s["exit_code"]) == ("SKIP_RESOURCE", None)
    assert pids(lab) == []


def test_peak_is_simultaneous_not_summed(lab):
    _, s = lab("""
one = "claim(3000); time.sleep(.8); claim(0); time.sleep(1.6)"
two = "claim(0); time.sleep(1.3); claim(3000); time.sleep(.8)"
prelude = '''%s'''
for c in [subprocess.Popen([sys.executable, "-c", prelude + x]) for x in (one, two)]:
    c.wait()
""" % PRELUDE)
    assert s["verdict"] == "PASS"  # 6000 MiB summed would exceed 4 GiB
    assert s["peak"]["gpu_job_bytes"] == 3000 * MIB
    assert s["not_simultaneous_for_comparison"]["sum_of_per_process_gpu_peaks_bytes"] == 6000 * MIB


def test_gpu_and_host_peaks_combined_on_one_timeline(lab):
    _, s = lab("x = bytearray(400 << 20); time.sleep(.6); del x; claim(400); time.sleep(.6)")
    together = s["peak"]["gpu_plus_pss_simultaneous_bytes"]
    assert together < s["not_simultaneous_for_comparison"]["gpu_peak_plus_pss_peak_bytes"] - 300 * MIB


def test_wrong_gpu_and_lost_sampler_fail_closed(lab):
    _, s = lab("claim(10); time.sleep(30)", card=FakeCard(lab.claims, uuid="GPU-other"))
    assert s["reasons"] == ["wrong_gpu"]
    card = FakeCard(lab.claims)
    card.broken = True
    for p in lab.claims.iterdir():
        p.unlink()
    _, s = lab("claim(10); time.sleep(30)", card=card)
    assert s["reasons"] == ["sampler_lost"] and s["wall_s"] < 5


def test_cap_only_lowers_and_child_cap_is_recorded(lab):
    code = """
import json
json.dump({"allocator_cap_bytes": int(os.environ["HB_RESOURCE_BUDGET_BYTES"]) // 2},
          open(os.environ["HB_RESOURCE_CHILD_REPORT"], "w"))"""
    _, s = lab(code, cap_bytes=512 * MIB)
    assert s["allocator_cap_bytes_declared_by_child"] == 256 * MIB
    assert s["enforcement"] == "observed_only"
    with pytest.raises(ValueError):
        lab("pass", cap_bytes=5 << 30)


def test_missing_program_fails(tmp_path):
    claims = tmp_path / "claims"
    claims.mkdir()
    _, s = runner.run(["/no/such/program"], "edge_4gb", FakeCard(claims), 5, tmp_path / "out", "case")
    assert (s["verdict"], s["reasons"]) == ("FAIL", ["launch_failed"])


def test_hangup_of_the_runner_cleans_up(lab):
    script = """
import sys; sys.path[:0] = [%r, %r]
import runner, test_runner
from pathlib import Path
code = test_runner.PRELUDE + "claim(5); time.sleep(60)"
_, s = runner.run([sys.executable, "-c", code], "edge_4gb",
                  test_runner.FakeCard(Path(%r)), 60, %r, "case")
print(s["reasons"])
""" % (str(HERE), str(HERE / "tests"), str(lab.claims), str(lab.tmp / "out"))
    p = subprocess.Popen([sys.executable, "-B", "-c", script], stdout=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10
    while not pids(lab) and time.monotonic() < deadline:
        time.sleep(.05)
    time.sleep(.3)
    p.send_signal(signal.SIGHUP)
    assert p.communicate(timeout=15)[0].strip() == "['interrupted_SIGHUP']"
    assert not any(map(alive, pids(lab)))
