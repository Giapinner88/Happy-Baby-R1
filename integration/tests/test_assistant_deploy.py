#!/usr/bin/env python3
"""voice/ and assistant/ are deployed separately: enable, preflight and rollback must not leave a silent mix."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_robot_steps import FAKE_SYSTEMCTL

HB_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = HB_ROOT / "integration" / "scripts"


def function(script, name):
    return re.search(r"^%s\(\) \{.*?^\}$" % name, (SCRIPTS / script).read_text(), re.M | re.S).group(0)


def bash(code, **env):
    return subprocess.run(["bash", "-euo", "pipefail", "-c", code], env={**os.environ, **env}, text=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


class AssistantDeployTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_enable_replaces_a_running_old_service_before_voice(self):
        body = function("install_assistant.sh", "enable")
        gates = [body.index(gate) for gate in ("need_root enable", "--operator-ready", "    disarmed\n")]
        self.assertEqual(gates, sorted(gates))
        self.assertLess(gates[-1], body.index("systemctl daemon-reload"))
        systemctl, units = self.root / "systemctl", self.root / "units"
        units.mkdir()
        systemctl.write_text(FAKE_SYSTEMCTL)
        systemctl.chmod(0o755)
        (self.root / "sync").write_text("#!/bin/sh\n")
        (self.root / "sync").chmod(0o755)
        curl = self.root / "curl"
        curl.write_text("#!/bin/sh\n")
        curl.chmod(0o755)
        for unit in ("hb_assistant", "hb_voice"):
            (units / f"{unit}.pid").write_text("100")
            (units / f"{unit}.active").touch()
        tail = body[body.index("    systemctl daemon-reload"):body.rindex("}")]
        done = bash(function("install_assistant.sh", "wait_qwen") + "\n" + tail, PATH=f"{self.root}:{os.environ['PATH']}", SIM_UNITS=str(units))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual((units / "hb_assistant.pid").read_text().strip(), "101")
        calls = (units / "calls.log").read_text().splitlines()
        self.assertIn("enable hb_qwen hb_assistant", calls)
        self.assertLess(calls.index("restart hb_qwen"), calls.index("restart hb_assistant"))
        self.assertLess(calls.index("restart hb_assistant"), calls.index("restart hb_voice"))

    def preflight(self, voice, assistant, enabled=True):
        marker = self.root / "enabled"
        marker.touch() if enabled else marker.unlink(missing_ok=True)
        files = {"voice/hb_voice/__init__.py": voice, "assistant/runtime/r1_assistant/voice.py": assistant,
                 "assistant/overlay/sitecustomize.py": ""}
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        code = function("preflight.sh", "check_assistant_interface").replace("/etc/hb/assistant_enabled", str(marker))
        return bash(code + "\nfail() { echo \"FAIL $*\"; exit 1; }; ok() { echo \"ok $*\"; }\ncheck_assistant_interface",
                    HB_ROOT=str(self.root), VOICE_DIR=str(self.root / "voice"), HB_ASSISTANT_ROOT="")

    def test_preflight_refuses_a_mix_of_voice_and_assistant(self):
        voice = (HB_ROOT / "voice/hb_voice/__init__.py").read_text()
        assistant = (HB_ROOT / "assistant/runtime/r1_assistant/voice.py").read_text()
        same = self.preflight(voice, assistant)
        self.assertEqual(same.returncode, 0, same.stdout)
        self.assertIn("ok voice and assistant interface=", same.stdout)
        for pair in ((voice, "# old\n"), ("# old\n", assistant), ("# old\n", "# old\n"),
                     (voice, "VOICE_INTERFACE = 99\n")):
            done = self.preflight(*pair)
            self.assertEqual(done.returncode, 1)
            self.assertIn("deploy both, ./hb deploy assistant then ./hb deploy voice", done.stdout)
        self.assertEqual(self.preflight(voice, "# old\n", enabled=False).returncode, 0)

    def test_rollback_says_that_the_assistant_stays_behind(self):
        stubs = """
hb_info() { :; }; report() { :; }; step() { shift; STEP_RC=0; STEP_TEXT="$("$@")"; }
impact() { echo "impact $1 $2"; }; text_get() { sed -n "s/^$1=//p" <<<"$2" | head -n 1; }
probe() { text_get "$1" "$PROBE"; }
robot() { case "$1" in probe) echo high=disarmed; echo "assistant_enabled=$ENABLED" ;;
  latest-backup) echo backup=b; echo "member=$MEMBER" ;; esac; }
"""
        code = stubs + function("deploy_stack.sh", "cmd_rollback") + "\ncmd_rollback"
        warned = lambda enabled, member: "KHÔNG có assistant/" in bash(code, ENABLED=enabled, MEMBER=member).stdout
        self.assertTrue(warned("1", "voice/hb_voice"))
        self.assertFalse(warned("0", "voice/hb_voice"))
        self.assertFalse(warned("1", "teleop/x"))


if __name__ == "__main__":
    unittest.main()
