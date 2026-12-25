#!/usr/bin/env python3
"""voice/ and assistant/ depend on each other: enable and preflight must not leave a silent mix."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HB_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = HB_ROOT / "integration" / "scripts"

FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
U="$SIM_UNITS"; quiet=0; cmd=""; units=(); prop=""
for a in "$@"; do
  case "$a" in
    --quiet) quiet=1 ;; --value|--no-pager|--job-mode=*) ;;
    -p) prop=next ;;
    *) if [[ "$prop" == next ]]; then prop="$a"
       elif [[ -z "$cmd" ]]; then cmd="$a"
       else units+=("${a%.service}"); fi ;;
  esac
done
echo "$*" >>"$U/calls.log"
case "$cmd" in
  is-active) rc=0; for u in "${units[@]}"; do [[ -f "$U/$u.active" ]] || rc=3; done; exit $rc ;;
  is-enabled) exit 1 ;;
  show) u="${units[0]}"
    case "$prop" in
      MainPID) if [[ -f "$U/$u.active" ]]; then cat "$U/$u.pid"; else echo 0; fi ;;
      ActiveEnterTimestamp) cat "$U/$u.ts" 2>/dev/null || echo "" ;;
    esac ;;
  restart) for u in "${units[@]}"; do
      echo $(( $(cat "$U/$u.pid" 2>/dev/null || echo 100) + 1 )) >"$U/$u.pid"
      date '+%a %Y-%m-%d %H:%M:%S %Z' >"$U/$u.ts"; touch "$U/$u.active"; done ;;
esac
exit 0
"""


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
            self.assertIn("install both from the same folder with ./hb_new.sh (docs/deploy.md)", done.stdout)
        self.assertEqual(self.preflight(voice, "# old\n", enabled=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
