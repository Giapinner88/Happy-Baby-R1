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
TELEOP_TEMPLATES = ROOT / "teleop/systemd"
PREFLIGHT = ROOT / "teleop/scripts/robot_runtime_preflight.sh"


def source_of(name):
    folder = TELEOP_TEMPLATES if name in hb_switch.TELEOP else TEMPLATES
    return (folder / (name + ".service.in")).read_text(encoding="utf-8")
spec = importlib.util.spec_from_file_location("hb_switch", str(SCRIPT))
hb_switch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb_switch)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.units = {new: hb_switch.render(old, source_of(old), "eth10") for old, new in hb_switch.UNITS.items()}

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

    def test_only_the_new_voice_has_a_folder_that_a_boot_keeps(self):
        for name, text in self.units.items():
            self.assertEqual(re.findall("(?m)^StateDirectory=.*$", text), ["StateDirectory=hbnew_voice"] if name == "hbnew_voice" else [], name)

    def test_sandbox_of_the_templates_is_kept(self):
        for old, new in hb_switch.UNITS.items():
            source = source_of(old)
            for key in ("ProtectHome", "ProtectSystem", "NoNewPrivileges", "PrivateTmp", "MemoryMax"):
                self.assertEqual(re.findall("(?m)^%s=.*$" % key, source), re.findall("(?m)^%s=.*$" % key, self.units[new]))

    def test_every_original_template_is_blocked_or_known(self):
        known = {unit.rsplit(".", 1)[0] for unit in hb_switch.OLD_UNITS} | {hb_switch.LOG_NAME}     # new version only
        for path in TEMPLATES.glob("*.in"):
            self.assertIn(path.name.rsplit(".", 2)[0], known)
        # The original certificate unit is left alone: it uses no motor or port.
        for path in TELEOP_TEMPLATES.glob("*.in"):
            self.assertIn(path.name.rsplit(".", 2)[0], known | {"hb_teleop_cert"})

    def test_the_power_log_is_no_part_of_the_switch(self):
        text = hb_switch.render(hb_switch.LOG_NAME, source_of(hb_switch.LOG_NAME), "eth9")
        self.assertNotIn(hb_switch.LOG_UNIT, hb_switch.NEW_UNITS)
        self.assertNotRegex(text, r"(?m)^(Wants|Requires|After|Before|BindsTo|Conflicts|WantedBy)=")
        self.assertIn("ConditionPathExists=/run/hb_new_active\n", text)
        self.assertIn("BindReadOnlyPaths=/home/unitree/HB_new:/home/unitree/HB\n", text)
        self.assertIn("CPUQuota=5%\n", text)
        self.assertIn("--interface eth9\n", text)

    def test_only_the_new_motor_owner_takes_waist_commands(self):
        for name, text in self.units.items():
            self.assertEqual("Environment=P4_WAIST_PORT=5574\n" in text, name == "hbnew_high_level", name)
        self.assertNotIn("P4_WAIST_PORT", source_of("hb_high_level"))

    def test_quest_uses_its_own_certificate_and_the_new_controller(self):
        cert, runtime = self.units["hbnew_teleop_cert"], self.units["hbnew_teleop_runtime"]
        self.assertIn("BindPaths=/etc/hb_new/teleop:/etc/hb/teleop\n", cert)
        self.assertIn("BindReadOnlyPaths=/home/unitree/HB_new:/home/unitree/HB\n", cert)
        self.assertIn("BindReadOnlyPaths=/home/unitree/HB_new:/home/unitree/HB\n", runtime)
        self.assertIn("EnvironmentFile=/etc/hb_new/teleop/runtime.env\n", runtime)
        self.assertIn("Environment=HB_HIGH_UNIT=hbnew_high_level.service\n", runtime)
        self.assertIn("Environment=HB_TELEOP_CERT_UNIT=hbnew_teleop_cert.service\n", runtime)
        self.assertRegex(runtime, r"(?m)^Wants=.*hbnew_teleop_cert\.service hbnew_high_level\.service$")

    @unittest.skipUnless(os.name == "posix", "needs bash")
    def test_preflight_waits_for_the_units_of_its_own_version(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "systemctl"
            fake.write_text("#!/bin/sh\nexit 1\n")
            fake.chmod(0o755)
            base = {"PATH": folder + os.pathsep + os.environ["PATH"], "HOME": folder}
            for extra, names in (({}, ("hb_high_level", "hb_teleop_cert")),
                                 ({"HB_HIGH_UNIT": "hbnew_high_level.service",
                                   "HB_TELEOP_CERT_UNIT": "hbnew_teleop_cert.service"},
                                  ("hbnew_high_level", "hbnew_teleop_cert"))):
                done = subprocess.run(["bash", str(PREFLIGHT)], env=dict(base, **extra), stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
                self.assertEqual(done.returncode, 1, done.stdout)
                for name in names:
                    self.assertIn("dependency=%s.service not ready" % name, done.stdout)


class GpuLimitTest(unittest.TestCase):
    """The GPU clock limit belongs to the new version only."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="hbgpu."))
        self.addCleanup(shutil.rmtree, str(self.t))
        for name, value in (("GPU_MAX", self.t / "max_freq"), ("GPU_SAVED", self.t / "saved")):
            self.addCleanup(setattr, hb_switch, name, getattr(hb_switch, name))
            setattr(hb_switch, name, value)

    def test_limited_and_given_back(self):
        hb_switch.GPU_MAX.write_text("918000000\n")
        hb_switch.limit_gpu()
        self.assertEqual(int(hb_switch.GPU_MAX.read_text()), hb_switch.GPU_LIMIT_HZ)
        hb_switch.limit_gpu()       # a second start must not take the limit for the original value
        hb_switch.restore_gpu()
        self.assertEqual(int(hb_switch.GPU_MAX.read_text()), 918000000)
        self.assertFalse(hb_switch.GPU_SAVED.exists())

    def test_a_lower_limit_of_the_original_is_not_raised(self):
        hb_switch.GPU_MAX.write_text("510000000\n")
        hb_switch.limit_gpu()
        self.assertEqual(int(hb_switch.GPU_MAX.read_text()), 510000000)
        hb_switch.restore_gpu()
        self.assertEqual(int(hb_switch.GPU_MAX.read_text()), 510000000)

    def test_no_limit_means_no_new_version_but_the_way_back_is_free(self):
        with self.assertRaises(hb_switch.SwitchError):
            hb_switch.limit_gpu()
        hb_switch.restore_gpu()
        hb_switch.GPU_SAVED.write_text("918000000\n")
        hb_switch.GPU_MAX.mkdir()       # cannot be written
        hb_switch.restore_gpu()


@unittest.skipUnless(os.name == "posix", "needs bash and symlinks")
class OneLineScriptTest(unittest.TestCase):
    """hb_new_start and hb_new_stop, with a fake sudo and hb-switch on PATH."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="hbone."))
        self.addCleanup(shutil.rmtree, str(self.t))
        self.fake("sudo", 'echo "sudo $*" >>"$T/calls"; exec "$@"')
        self.fake("hb-switch", 'if [ "$1" = status ]; then echo "hb-switch: selected: $(cat "$T/selected")"; exit 0; fi\n'
                               'echo "$*" >>"$T/switched"; exit "${CODE:-0}"')

    def fake(self, name, body):
        (self.t / name).write_text("#!/bin/sh\n" + body + "\n")
        (self.t / name).chmod(0o755)

    def run_script(self, name, selected, code=0):
        (self.t / "selected").write_text(selected)
        for log in ("calls", "switched"):
            (self.t / log).write_text("")
        link = self.t / ("link_" + name)        # through a symlink, from another directory
        if not link.exists():
            link.symlink_to(ROOT / name)
        env = dict(os.environ, T=str(self.t), CODE=str(code), PATH="%s:%s" % (self.t, os.environ["PATH"]))
        done = subprocess.run(["bash", str(link)], cwd=str(self.t), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
        return done.returncode, done.stdout, (self.t / "calls").read_text(), (self.t / "switched").read_text()

    def test_start_and_stop(self):
        for name, selected, command in (("hb_new_start", "ORIGINAL", "new"), ("hb_new_stop", "NEW", "old")):
            for code in (0, 7):
                got, out, calls, switched = self.run_script(name, selected, code)
                self.assertEqual(got, code, out)
                self.assertEqual(calls, "sudo hb-switch %s --operator-ready\n" % command)
                self.assertEqual(switched, "%s --operator-ready\n" % command)
                self.assertIn("E-stop", out)
                self.assertIn("selected:", out)

    def test_already_selected_does_nothing(self):
        for name, selected in (("hb_new_start", "NEW"), ("hb_new_stop", "ORIGINAL")):
            got, out, calls, switched = self.run_script(name, selected)
            self.assertEqual((got, calls, switched), (0, "", ""), out)
            self.assertIn("không làm gì", out)


def user_manager():
    if os.name != "posix" or not shutil.which("systemd-run"):
        return False
    os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    if subprocess.run(["systemctl", "--user", "show", "-p", "Version"], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode or subprocess.run(["pgrep", "-x", "run_r1"],
                                                                             stdout=subprocess.DEVNULL).returncode == 0:
        return False
    listed = subprocess.run(["systemctl", "--user", "list-unit-files", "--no-legend", "hb_teleop_cert.service"]
                            + hb_switch.OLD_UNITS + hb_switch.NEW_UNITS,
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
        (self.etc / "hb/teleop").mkdir()
        (self.etc / "hb/teleop/runtime.env").write_text(
            "MARK=HB\nHB_TELEOP_RUNTIME_PYTHON=/bin/true\nHB_TELEOP_RUNTIME_CERT_FILE=/etc/hb/teleop/cert.pem\n"
            "HB_TELEOP_RUNTIME_KEY_FILE=/etc/hb/teleop/key.pem\n")
        (self.etc / "hb/teleop/cert.pem").write_text("CERT\n")
        (self.etc / "hb/teleop/key.pem").write_text("keep-key\n")
        for tree in ("HB", "HB_new"):
            base = self.home / tree
            (base / "bin").mkdir(parents=True)
            shutil.copy("/bin/sleep", str(base / "bin/run_r1"))
            (base / "bin/integration").write_text("#!/bin/bash\nT=%s\n" % self.t + INTEGRATION.split("\n", 1)[1])
            (base / "bin/integration").chmod(0o755)
            (base / "name").write_text(tree)
            (base / "teleop/logs/robot_runtime").mkdir(parents=True)
        self.old_tree = self.snapshot(self.home / "HB")
        self.old_etc = self.snapshot(self.etc / "hb")
        new = self.home / "HB_new"
        shutil.rmtree(str(new / "teleop"))      # as copied: install must create the log folder
        for name in ("integration/systemd", "integration/scripts", "assistant/config", "controller/config",
                     "teleop/systemd", "teleop/scripts"):
            (new / name).mkdir(parents=True)
        shutil.copy(str(PREFLIGHT), str(new / "teleop/scripts"))
        shutil.copy(str(ROOT / "integration/scripts/config_reader.sh"), str(new / "integration/scripts"))
        (new / "controller/config/tuning.yaml").write_text("network_interface: eth9\n")
        (new / "assistant/config/robot.json").write_text('{"mode": "shadow"}')
        (new / "assistant/config/approach.json").write_text('{"planner": {"corridor": {}}, "gait_approach": {}}')
        (new / "assistant/config/adapter_argv.json").write_text("[]")
        for name in hb_switch.UNITS:
            template = self.template(name)
            self.template_path(name).write_text(template)
            if name != "hb_qwen":
                (self.units / (name + ".service")).write_text(
                    template.replace("@HB_ROOT@", str(self.home / "HB")).replace("=/etc/hb/", "=%s/" % (self.etc / "hb")))
        (self.units / "hb-stack.target").write_text(
            "[Unit]\nWants=" + " ".join(n + ".service" for n in hb_switch.UNITS if n not in ("hb_qwen", "hb_assistant")))
        self.old_units = self.snapshot(self.units)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        self.server.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.gpu = self.t / "max_freq"
        self.gpu.write_text("918000000\n")
        self.env = dict(os.environ, HBSW_HOME=str(self.home), HBSW_ETC=str(self.etc), HBSW_RUN=str(self.run_dir),
                        HBSW_UNIT_DIR=str(self.units), HBSW_RUN_UNIT_DIR=str(self.dropins),
                        HBSW_SYSTEMCTL="systemctl --user", HBSW_USER=os.environ.get("USER") or os.getlogin(),
                        HBSW_QWEN_HEALTH="http://127.0.0.1:%d/" % self.server.server_port, HBSW_GPU_MAX=str(self.gpu))
        self.ctl("daemon-reload")
        self.ctl("start", "hb-stack.target", "hb_assistant", "hb_teleop_runtime")
        self.until(lambda: "DISARMED" in self.status_text())

    def template_path(self, name):
        folder = "teleop" if name in hb_switch.TELEOP else "integration"
        return self.home / "HB_new" / folder / "systemd" / (name + ".service.in")

    def template(self, name):
        if name == "hb_teleop_cert":        # writes beside the certificate, as refresh_robot_cert.sh does
            return "[Unit]\nDescription=x\n[Service]\nType=oneshot\nRemainAfterExit=yes\nPrivateUsers=yes\n" \
                   "ExecStart=/bin/bash -c 'cat @HB_ROOT@/name >%s/etc/hb/teleop/refreshed'\n" % self.t
        if name == "hb_teleop_runtime":     # sandboxed like the real unit: only the log folder of the tree is writable
            return "[Unit]\nDescription=x\nWants=hb_teleop_cert.service hb_high_level.service\n" \
                   "After=hb_teleop_cert.service hb_high_level.service\n[Service]\nPrivateUsers=yes\n" \
                   "ProtectHome=read-only\nProtectSystem=strict\nReadWritePaths=%s @HB_ROOT@/teleop/logs\n" \
                   "EnvironmentFile=/etc/hb/teleop/runtime.env\n" \
                   "ExecStart=/bin/bash -c 'cp @HB_ROOT@/name %s/saw-%s; echo \"$MARK\" >%s/mark; " \
                   "cp @HB_ROOT@/name @HB_ROOT@/teleop/logs/robot_runtime/ran && exec sleep 600'\n" \
                   "Restart=on-failure\nRestartSec=0.3\n" % (self.t, self.t, name, self.t)
        command = {"hb_integration": "@HB_ROOT@/bin/integration", "hb_high_level": "@HB_ROOT@/bin/run_r1 600"}.get(
            name, "/bin/bash -c 'cp @HB_ROOT@/name %s/saw-%s; exec sleep 600'" % (self.t, name))
        wants = "" if name == "hb_integration" else "Wants=hb_integration.service\n"
        if name == "r1-p5-agent":
            wants = "Requires=hb_high_level.service\nAfter=hb_high_level.service\n"
        return "[Unit]\nDescription=x\n%s[Service]\nPrivateUsers=yes\nExecStart=%s\nRestart=on-failure\n" \
               "RestartSec=0.3\n\n[Install]\nWantedBy=default.target\n" % (wants, command)

    def tearDown(self):
        names = [n + ".service" for n in hb_switch.UNITS] + hb_switch.NEW_UNITS + ["hb-stack.target", hb_switch.LOG_UNIT, hb_switch.BOOT_UNIT]
        self.ctl("disable", hb_switch.BOOT_UNIT)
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
        self.assertNotIn("keep", done.stdout.replace("are kept", ""))      # the secrets' values
        return done.stdout

    def assert_original_runs(self):
        self.assertEqual(self.gpu.read_text(), "918000000\n")
        for unit in ("hb_high_level", "hb_voice", "hb_assistant", "hb_teleop_runtime", "r1-p5-agent", "hb_integration"):
            self.assertTrue(self.active(unit), unit)
        self.assertFalse([u for u in hb_switch.NEW_UNITS if self.active(u)])
        self.assertEqual(self.ctl("show", "-p", "DropInPaths", "--value", "hb_high_level"), "")
        self.assertEqual(len(hb_switch.controllers()), 1)

    def assert_original_files_untouched(self):
        log = "teleop/logs/robot_runtime/ran"      # the only write: the original Quest's own log
        now_tree = self.snapshot(self.home / "HB")
        self.assertEqual(now_tree.pop(log, b"HB"), b"HB")
        self.assertEqual(now_tree, {k: v for k, v in self.old_tree.items() if k != log})
        now_etc = self.snapshot(self.etc / "hb")
        self.assertEqual(now_etc.pop("teleop/refreshed", b"HB"), b"HB")     # written only by the original's cert unit
        self.assertEqual(now_etc, self.old_etc)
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
            self.assertEqual(self.gpu.read_text(), "714000000\n")
            self.until(lambda: (self.t / "saw-hb_voice").read_text() == "HB_new")
            self.assertEqual(len(hb_switch.controllers()), 1)
            self.assertFalse(self.active("hb_high_level"))
            self.assertTrue(self.active("hbnew_teleop_runtime"))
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

    def test_power_log_runs_with_the_new_version_and_its_failure_changes_nothing(self):
        # The real unit and script. A user manager cannot set the user or the capability, and needs PrivateUsers for the mounts.
        template = re.sub("(?m)^(User=|Ambient|CapabilityB).*\n", "", source_of(hb_switch.LOG_NAME)).replace(
            "[Service]\n", "[Service]\nPrivateUsers=yes\n")
        path = self.template_path(hb_switch.LOG_NAME)
        path.write_text(template)
        shutil.copy(str(ROOT / "integration/scripts/power_log.py"), str(self.home / "HB_new/integration/scripts"))
        logs = self.home / "HB_new/integration/logs/power"
        self.assertNotIn("without the power log", self.switch("install"))
        self.switch("new")
        self.assertTrue(self.active(hb_switch.LOG_UNIT))
        self.switch("old")
        self.until(lambda: not self.active(hb_switch.LOG_UNIT))
        (log,) = logs.iterdir()
        self.assertTrue(log.read_text().endswith("# stop\n"))
        self.assertGreater(len(log.read_text().splitlines()), 20)     # the test switch lasts about 1.5 s
        self.assert_original_runs()
        for broken in (re.sub("ExecStart=.*", "ExecStart=/bin/false", template),
                       re.sub("ExecStart=.*", "ExecStart=/bin/bash -c 'trap \"\" TERM; while :; do sleep 1; done'", template)):
            path.write_text(broken)
            self.switch("install")
            self.assertIn("the NEW version runs", self.switch("new"))
            self.switch("old")
            self.assert_original_runs()
            # Without its unit file systemd forgets the 3 s limit, so let the stuck one end first.
            self.until(lambda: self.ctl("is-active", hb_switch.LOG_UNIT) in ("inactive", "failed"))
        path.unlink()
        self.assertIn("goes on without the power log", self.switch("install"))
        self.assertFalse((self.units / hb_switch.LOG_UNIT).exists())
        self.assert_original_files_untouched()

    def test_quest_follows_the_selected_version(self):
        self.assertNotIn("NOT installed", self.switch("install"))
        private = self.etc / "hb_new/teleop"
        self.assertEqual((private / "key.pem").stat().st_mode & 0o777, 0o600)
        self.assertEqual((private / "cert.pem").read_text(), "CERT\n")
        env = private / "runtime.env"
        env.write_text(env.read_text().replace("MARK=HB", "MARK=HB_new"))
        self.switch("install")                  # keeps the operator's runtime.env
        self.assertIn("Quest is on", self.switch("new"))
        self.until(lambda: (self.t / "mark").read_text() == "HB_new\n")
        self.assertTrue(self.active("hbnew_teleop_runtime"))
        self.assertFalse(self.active("hb_teleop_runtime"))
        self.until(lambda: (self.home / "HB_new/teleop/logs/robot_runtime/ran").read_text() == "HB_new")
        self.assertEqual((private / "refreshed").read_text(), "HB_new")
        self.assertEqual((self.etc / "hb/teleop/refreshed").read_text(), "HB")
        (self.t / "mark").unlink()
        self.switch("old")
        self.until(lambda: (self.t / "mark").read_text() == "HB\n")
        self.assert_original_runs()
        self.assertFalse(self.active("hbnew_teleop_runtime"))
        self.assertFalse(self.active("hbnew_teleop_cert"))

    def test_broken_quest_returns_to_the_original(self):
        for name in ("hb_teleop_cert", "hb_teleop_runtime"):
            good = self.template_path(name).read_text()
            self.template_path(name).write_text(re.sub("ExecStart=.*", "ExecStartPre=/bin/false\nExecStart=/bin/true", good))
            self.switch("install")
            self.assertIn("the original version runs again", self.switch("new", ok=False))
            self.assert_original_runs()
            self.template_path(name).write_text(good)
        self.switch("install")
        env = self.etc / "hb_new/teleop/runtime.env"
        env.write_text(env.read_text().replace("/bin/true", "/nonexistent/python"))
        before = self.pid("hb_high_level")
        self.assertIn("Quest Python is missing", self.switch("new", ok=False))
        self.assertEqual(self.pid("hb_high_level"), before)     # found before anything was stopped

    def test_without_quest_in_the_original_the_new_version_runs_without_it(self):
        self.switch("install")
        self.assertTrue((self.units / "hbnew_teleop_runtime.service").exists())
        env = self.etc / "hb_new/teleop/runtime.env"
        good = env.read_text()
        env.write_text(good.replace("=/etc/hb/teleop/key.pem", "=/somewhere/key.pem"))
        self.assertIn("outside /etc/hb/teleop/", self.switch("install"))
        env.unlink()
        (self.etc / "hb/teleop/runtime.env").rename(self.t / "aside")
        self.assertIn("Quest is NOT installed", self.switch("install"))
        self.assertFalse((self.units / "hbnew_teleop_runtime.service").exists())
        self.assertIn("Quest is off", self.switch("new"))
        (self.t / "aside").rename(self.etc / "hb/teleop/runtime.env")
        self.switch("old")
        self.assert_original_runs()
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

    def test_boot_selects_the_new_version_once(self):
        self.switch("install")
        self.assertIn("after a boot: ORIGINAL", self.switch("status"))
        self.switch("boot-on")
        self.assertIn("after a boot: NEW", self.switch("status"))
        self.assertEqual(self.ctl("is-enabled", hb_switch.BOOT_UNIT), "enabled")
        self.assert_original_runs()                 # nothing switched yet
        self.assertIn("next boot selects the new", self.switch("boot"))
        self.assertTrue(self.active("hbnew_high_level"))
        self.switch("old")                          # hb_new_stop: the original stays for the rest of this boot
        self.assertIn("already done in this boot", self.switch("boot", ok=False))
        self.assert_original_runs()
        (self.run_dir / "hb_new_boot_done").unlink()        # the next boot, with a broken new version
        template = self.home / "HB_new/integration/systemd/hb_voice.service.in"
        template.write_text(re.sub("ExecStart=.*", "ExecStart=/bin/false", template.read_text()))
        self.switch("install")
        self.assertIn("the original version runs again", self.switch("boot", ok=False))
        self.assert_original_runs()
        self.switch("boot-off")
        self.assertFalse((self.units / hb_switch.BOOT_UNIT).exists())
        self.assertNotEqual(self.ctl("is-enabled", hb_switch.BOOT_UNIT), "enabled")
        self.assert_original_files_untouched()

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
