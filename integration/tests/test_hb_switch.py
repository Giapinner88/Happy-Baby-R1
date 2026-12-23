"""hb_switch.py: unit rendering from the real templates, and full switches with a real systemd --user manager."""
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "integration/scripts/hb_switch.py"
TEMPLATES = ROOT / "integration/systemd"
spec = importlib.util.spec_from_file_location("hb_switch", str(SCRIPT))
hb_switch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb_switch)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.units = {new: hb_switch.render(old, (TEMPLATES / (old + ".service.in")).read_text(encoding="utf-8"), "eth10")
                      for old, new in hb_switch.UNITS.items()}

    def test_no_new_unit_names_an_original_unit(self):
        for name, text in self.units.items():
            for old in hb_switch.OLD_UNITS:
                self.assertIsNone(re.search(r"(?<![\w-])" + re.escape(old), text), (name, old))

    def test_never_starts_at_boot_and_never_conflicts(self):
        for name, text in self.units.items():
            self.assertNotIn("[Install]", text, name)
            self.assertNotIn("WantedBy", text, name)
            self.assertNotIn("Conflicts=", text, name)
            self.assertEqual(re.findall(r"(?m)^Condition.*$", text), ["ConditionPathExists=/run/hb_new_active"], name)

    def test_every_unit_is_redirected_and_reads_its_own_secrets(self):
        for name, text in self.units.items():
            self.assertRegex(text, r"(?m)^Bind(ReadOnly)?Paths=/home/unitree/HB_new:/home/unitree/HB$", name)
            self.assertIn("BindReadOnlyPaths=/etc/hb_new:/etc/hb\n", text, name)
            for line in re.findall(r"(?m)^EnvironmentFile=.*$", text):
                self.assertIn("/etc/hb_new/", line, name)

    def test_sandbox_of_the_templates_is_kept(self):
        for old, new in hb_switch.UNITS.items():
            source = (TEMPLATES / (old + ".service.in")).read_text(encoding="utf-8")
            for key in ("ProtectHome", "ProtectSystem", "NoNewPrivileges", "PrivateTmp", "MemoryMax"):
                self.assertEqual(re.findall("(?m)^%s=.*$" % key, source), re.findall("(?m)^%s=.*$" % key, self.units[new]))

    def test_every_original_template_is_blocked_or_known(self):
        known = {unit.rsplit(".", 1)[0] for unit in hb_switch.OLD_UNITS}
        for path in TEMPLATES.glob("*.in"):
            self.assertIn(path.name.rsplit(".", 2)[0], known)


def user_manager():
    if os.name != "posix" or not shutil.which("systemd-run"):
        return False
    os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    if subprocess.run(["systemctl", "--user", "show", "-p", "Version"], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode or subprocess.run(["pgrep", "-x", "run_r1"],
                                                                             stdout=subprocess.DEVNULL).returncode == 0:
        return False
    listed = subprocess.run(["systemctl", "--user", "list-unit-files", "--no-legend"] + hb_switch.OLD_UNITS + hb_switch.NEW_UNITS,
                            stdout=subprocess.PIPE, universal_newlines=True).stdout
    return not listed.strip()


INTEGRATION = """#!/bin/bash
while :; do
  alive=0; pgrep -x run_r1 >/dev/null && alive=1
  read -r up _ </proc/uptime
  [ -e "$T/frozen" ] || { printf 'high_alive=%s\\nhigh_armed=%s\\nhigh_state=%s\\nupdated_monotonic_ms=%s\\n' $alive \\
    "$([ -e $T/armed ] && echo 1 || echo 0)" "$([ -e $T/armed ] && echo WALK || echo DISARMED__chờ)" \\
    "$(python3 -c 'import time;print(int(time.monotonic()*1000))')" >"$T/run/hb/s"; mv "$T/run/hb/s" "$T/run/hb/status.env"; }
  sleep 0.2
done
"""


@unittest.skipUnless(user_manager(), "needs a systemd user manager without HB units and no run_r1 process")
class SwitchTest(unittest.TestCase):
    """Dummy services; the controller is a copy of sleep(1) named run_r1, so real PIDs and real unit states count."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="hbsw."))
        self.home, self.etc, self.run_dir = self.t / "home", self.t / "etc", self.t / "run"
        self.units = Path.home() / ".config/systemd/user"
        self.made_units = not self.units.exists()
        self.units.mkdir(parents=True, exist_ok=True)
        self.dropins = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd/user"
        (self.run_dir / "hb").mkdir(parents=True)
        (self.etc / "hb").mkdir(parents=True)
        (self.etc / "hb/stack.env").write_text("SECRET=keep\nR1_APPROACH_ALLOW_NONZERO=0\n")
        (self.home / "hb_assistant").mkdir(parents=True)
        for tree in ("HB", "HB_new"):
            base = self.home / tree
            (base / "bin").mkdir(parents=True)
            shutil.copy("/bin/sleep", str(base / "bin/run_r1"))
            (base / "bin/integration").write_text("#!/bin/bash\nT=%s\n" % self.t + INTEGRATION.split("\n", 1)[1])
            (base / "bin/integration").chmod(0o755)
            (base / "name").write_text(tree)
        self.old_tree = self.snapshot(self.home / "HB")
        self.old_etc = self.snapshot(self.etc / "hb")
        new = self.home / "HB_new"
        for name in ("integration/systemd", "integration/scripts", "assistant/config", "controller/config"):
            (new / name).mkdir(parents=True)
        shutil.copy(str(ROOT / "integration/scripts/config_reader.sh"), str(new / "integration/scripts"))
        (new / "controller/config/tuning.yaml").write_text("network_interface: eth9\n")
        (new / "assistant/config/robot.json").write_text('{"mode": "shadow"}')
        (new / "assistant/config/approach.json").write_text('{"planner": {"corridor": {}}, "gait_approach": {}}')
        (new / "assistant/config/adapter_argv.json").write_text("[]")
        for name in list(hb_switch.UNITS) + ["hb_teleop_runtime"]:
            template = self.template(name)
            (new / "integration/systemd" / (name + ".service.in")).write_text(template)
            if name != "hb_qwen":
                (self.units / (name + ".service")).write_text(template.replace("@HB_ROOT@", str(self.home / "HB")))
        (self.units / "hb-stack.target").write_text(
            "[Unit]\nWants=" + " ".join(n + ".service" for n in hb_switch.UNITS if n not in ("hb_qwen", "hb_assistant")))
        self.old_units = self.snapshot(self.units)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        self.server.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = dict(os.environ, HBSW_HOME=str(self.home), HBSW_ETC=str(self.etc), HBSW_RUN=str(self.run_dir),
                        HBSW_UNIT_DIR=str(self.units), HBSW_RUN_UNIT_DIR=str(self.dropins),
                        HBSW_SYSTEMCTL="systemctl --user", HBSW_USER=os.environ.get("USER") or os.getlogin(),
                        HBSW_QWEN_HEALTH="http://127.0.0.1:%d/" % self.server.server_port)
        self.ctl("daemon-reload")
        self.ctl("start", "hb-stack.target", "hb_assistant", "hb_teleop_runtime")
        self.until(lambda: "DISARMED" in self.status_text())

    def template(self, name):
        command = {"hb_integration": "@HB_ROOT@/bin/integration", "hb_high_level": "@HB_ROOT@/bin/run_r1 600"}.get(
            name, "/bin/bash -c 'cp @HB_ROOT@/name %s/saw-%s; exec sleep 600'" % (self.t, name))
        wants = "" if name == "hb_integration" else "Wants=hb_integration.service\n"
        if name == "hb_teleop_runtime":
            wants = "Wants=hb_high_level.service\n"
        if name == "r1-p5-agent":
            wants = "Requires=hb_high_level.service\nAfter=hb_high_level.service\n"
        return "[Unit]\nDescription=x\n%s[Service]\nPrivateUsers=yes\nExecStart=%s\nRestart=on-failure\n" \
               "RestartSec=0.3\n\n[Install]\nWantedBy=default.target\n" % (wants, command)

    def tearDown(self):
        names = [n + ".service" for n in hb_switch.UNITS] + hb_switch.NEW_UNITS + ["hb_teleop_runtime.service", "hb-stack.target"]
        self.ctl("stop", *names)
        for name in names:
            if (self.units / name).exists():
                (self.units / name).unlink()
            shutil.rmtree(str(self.dropins / (name + ".d")), ignore_errors=True)
        self.ctl("daemon-reload")
        self.ctl("reset-failed", *names)
        if self.made_units:
            self.units.rmdir()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(str(self.t))

    @staticmethod
    def snapshot(folder):
        return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def ctl(self, *args):
        return subprocess.run(["systemctl", "--user"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True).stdout.strip()

    def active(self, unit):
        return self.ctl("is-active", unit) == "active"

    def pid(self, unit):
        return self.ctl("show", "-p", "MainPID", "--value", unit)

    def status_text(self):
        path = self.run_dir / "hb/status.env"
        return path.read_text() if path.exists() else ""

    def until(self, condition):
        end = time.time() + 15
        while not condition():
            self.assertLess(time.time(), end, "timeout")
            time.sleep(0.1)

    def switch(self, command, ok=True):
        done = subprocess.run(["python3", str(SCRIPT), command, "--operator-ready"], env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        self.assertEqual(done.returncode == 0, ok, done.stdout)
        self.assertNotIn("keep", done.stdout.replace("are kept", ""))      # the secret's value
        return done.stdout

    def assert_original_runs(self):
        for unit in ("hb_high_level", "hb_voice", "hb_assistant", "hb_teleop_runtime", "r1-p5-agent", "hb_integration"):
            self.assertTrue(self.active(unit), unit)
        self.assertFalse([u for u in hb_switch.NEW_UNITS if self.active(u)])
        self.assertEqual(self.ctl("show", "-p", "DropInPaths", "--value", "hb_high_level"), "")
        self.assertEqual(len(hb_switch.controllers()), 1)

    def assert_original_files_untouched(self):
        self.assertEqual(self.snapshot(self.home / "HB"), self.old_tree)
        self.assertEqual(self.snapshot(self.etc / "hb"), self.old_etc)
        now = self.snapshot(self.units)
        self.assertEqual({k: now.get(k) for k in self.old_units}, self.old_units)

    def test_round_trip_and_blocking(self):
        self.switch("install")
        stack = self.etc / "hb_new/stack.env"
        self.assertEqual(stack.stat().st_mode & 0o777, 0o600)
        self.assertIn("SECRET=keep", stack.read_text())
        self.assertIn("R1_APPROACH_ALLOW_NONZERO=1", stack.read_text())
        self.assertEqual(json.loads((self.etc / "hb_new/assistant/robot.json").read_text())["mode"], "execute")
        self.assert_original_runs()
        for _ in range(2):
            self.switch("new")
            self.until(lambda: (self.t / "saw-hb_voice").read_text() == "HB_new")
            self.assertEqual(len(hb_switch.controllers()), 1)
            self.assertFalse(self.active("hb_high_level"))
            before = self.pid("hbnew_high_level")
            self.ctl("start", "hb-stack.target", "hb_teleop_runtime", "hb_assistant")
            self.ctl("restart", "hb_high_level", "r1-p5-agent")
            time.sleep(1)
            self.assertEqual(self.pid("hbnew_high_level"), before)
            self.assertEqual(len(hb_switch.controllers()), 1)
            self.switch("old")
            self.until(lambda: (self.t / "saw-hb_voice").read_text() == "HB")
            self.assert_original_runs()
        self.assertFalse(self.active("hbnew_high_level"))
        self.ctl("start", "hbnew_high_level")
        self.assertFalse(self.active("hbnew_high_level"))       # refused in the original mode
        self.assert_original_files_untouched()

    def test_armed_or_stale_status_changes_nothing(self):
        self.switch("install")
        before = self.pid("hb_high_level")
        for mark, seconds in (("armed", 1), ("frozen", 2.5)):
            (self.t / mark).touch()
            time.sleep(seconds)
            self.assertIn("nothing was changed", self.switch("new", ok=False))
            self.assertEqual(self.pid("hb_high_level"), before)
            (self.t / mark).unlink()
            time.sleep(1)
        self.switch("new")
        new = self.pid("hbnew_high_level")
        (self.t / "armed").touch()
        time.sleep(1)
        self.assertIn("nothing was changed", self.switch("old", ok=False))
        self.assertEqual(self.pid("hbnew_high_level"), new)
        (self.t / "armed").unlink()
        time.sleep(1)
        self.switch("old")
        self.assert_original_runs()

    def test_broken_new_version_returns_to_the_original(self):
        for name in ("hb_high_level", "hb_voice"):
            template = self.home / "HB_new/integration/systemd" / (name + ".service.in")
            good = template.read_text()
            template.write_text(re.sub("ExecStart=.*", "ExecStart=/bin/false", good))
            self.switch("install")
            self.assertIn("the original version runs again", self.switch("new", ok=False))
            self.assert_original_runs()
            template.write_text(good)
        self.assert_original_files_untouched()


if __name__ == "__main__":
    unittest.main()
