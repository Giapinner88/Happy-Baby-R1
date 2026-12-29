"""./hb_new.sh and ./hb_new_full.sh, really run from a small git folder against a fake robot: a temporary folder with stand-ins for ssh, sudo,
systemctl and systemd-run. The fake systemctl follows Requires= and Wants=, so a forgotten --job-mode=ignore-dependencies starts the controller."""
import http.server
import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "integration/scripts"
sys.path.insert(0, str(SCRIPTS))
import hb_deploy  # noqa: E402
import hb_deploy_robot as robot_side  # noqa: E402

UNITS = ("integration", "high_level", "agent", "qwen", "assistant", "voice", "voice_presets")
# A unit is a file with its process number; 0 means stopped.
SYSTEMCTL = r"""#!/bin/bash
job=replace; args=()
for a in "$@"; do case "$a" in --job-mode=*) job="${a#*=}" ;; -p) ;; *) args+=("$a") ;; esac; done
cmd="${args[0]}"; unit="${args[1]%.service}"; U="$T/units"
number() { cat "$U/$1" 2>/dev/null || echo 0; }
[ "$cmd" = show ] || echo "$*" >>"$T/calls"
begin() {
  if [ "$job" != ignore-dependencies ]; then      # what systemd does without the option
    case "$1" in hbnew_agent|hbnew_voice) [ "$(number hbnew_high_level)" != 0 ] || { echo "PULLED high_level" >>"$T/calls"; echo 1 >"$U/hbnew_high_level"; } ;; esac
  fi
  [ -e "$T/run/hb_new_active" ] || return 0
  case "$1" in
    hbnew_voice) grep -qs BROKEN "$NEW/voice/hb_voice/app.py" && return 1 ;;
    hbnew_high_level) grep -qs BROKEN_START "$NEW/controller/config/gestures.yaml" && return 1 ;;
  esac
  n=$(( $(cat "$T/pid" 2>/dev/null || echo 100) + 1 )); echo $n >"$T/pid"; echo $n >"$U/$1"
}
case "$cmd" in
  show) p="$(number "$unit")"; s=active; [ "$p" != 0 ] || s=inactive
        case "${args[2]}" in ActiveState) echo "ActiveState=$s" ;; MainPID) echo "MainPID=$p" ;; LoadState) echo LoadState=loaded ;; esac ;;
  stop) echo 0 >"$U/$unit" ;;
  start|restart) [ "$cmd" = start ] || echo 0 >"$U/$unit"; begin "$unit" || { echo "$unit failed"; exit 1; } ;;
esac
exit 0
"""
SUDO = r"""#!/bin/bash
stdin=0; ask=1
while [[ "${1:-}" == -* ]]; do case "$1" in -S) stdin=1 ;; -n) ask=0 ;; -p) shift ;; --) shift; break ;; esac; shift; done
if [ ! -e "$T/no_password" ]; then
  [ $ask = 1 ] && [ $stdin = 1 ] || exit 1
  IFS= read -r word; [ "$word" = "mat khau" ] || exit 1
fi
[ "$1" = true ] || echo "sudo $1" >>"$T/connections"
exec "$@"
"""
SSH = r"""#!/bin/bash
echo ssh >>"$T/connections"
echo "chao mung den robot"          # what a login script may print
exec bash -c "${@: -1}"
"""
SYSTEMD_RUN = r"""#!/bin/bash
echo "systemd-run $*" >>"$T/isolated"
while [[ "$1" != /bin/bash ]]; do shift; done
script="${2/#$HOME_DIR\/HB\//$HOME_DIR/HB_new/}"; shift 2
HB_ROOT="$NEW" exec bash "$script" "$@"
"""
CHECK = r"""#!/bin/bash
echo "$(basename "$0") $*" >>"$T/checks"
if grep -qs NEEDS_NEW_CONTROLLER "$NEW/voice/hb_voice/app.py" && ! grep -qs NEW_API "$NEW/controller/src/main.cpp"; then echo "voice needs NEW_API"; exit 1; fi
"""
BUILD = r"""#!/bin/bash
set -e
echo "build $1 jobs=$JOBS" >>"$T/builds"
case "$1" in high) d=controller; b=run_r1 ;; voice) d=voice/unitree_bridge; b=r1_bridge ;; integration) d=integration; b=hb_integration ;; esac
cd "$HB_ROOT/$d"
mkdir -p build
echo "half built" >build/$b
! grep -rqs BUILD_ERROR --include=*.cpp . || { echo "error: BUILD_ERROR"; exit 2; }
cat $(find . -path ./build -prune -o -name '*.cpp' -print | sort) >build/$b
find . -path ./build -prune -o -type f \( -name '*.cpp' -o -name CMakeLists.txt \) -print0 | sort -z | xargs -0 -r sha256sum >build/.hb_source_sha256
"""
# Stands for `settings.py changed OLD NEW`: none, live, voice, or exit 2.
SETTINGS = r'''import sys
def read(path):
    out = {}
    for line in open(path, encoding="utf-8"):
        name, equals, value = line.split("#", 1)[0].partition("=")
        if equals:
            out[name.strip()] = value.strip()
    if "sai" in out.values():
        print("dòng 1: giá trị sai", file=sys.stderr)
        sys.exit(2)
    return out
if sys.argv[1:] == ["env"]:
    import os
    new = read(os.environ["HB_VOICE_SETTINGS"])
    print("HB_LINE_SET=" + (new.get("bo_cau") or "mac_dinh"))
    print("HB_VOICE_VOLUME=" + (new.get("am_luong") or "100"))
if sys.argv[1:2] == ["changed"]:
    old, new = read(sys.argv[2]), read(sys.argv[3])
    keys = {key for key in {*old, *new} if old.get(key, "") != new.get(key, "")}
    if new.get("am_luong") == "77":
        print("Tốn tiền: 230 câu", file=sys.stderr)
    print("none" if not keys else "live" if keys == {"bo_cau"} else "voice")
'''
# How hb_switch.py left the units and the live walk settings on the robot.
INSTALLED = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
import hb_switch as H
pc = Path(sys.argv[1])
for old, new in H.UNITS.items():
    source = pc / ("teleop" if "teleop" in old else "integration") / "systemd" / (old + ".service.in")
    (H.UNIT_DIR / (new + ".service")).write_text(H.render(old, source.read_text(), "eth9"))
names = [path.name for path in (pc / "assistant/config").glob("*.json")]
for name, text in H.live_settings({name: (pc / "assistant/config" / name).read_text() for name in names}).items():
    (H.NEW_ETC / "assistant" / name).write_text(text)
"""
VOICE, HIGH = "hbnew_voice", "hbnew_high_level"
APP, TUNING = "voice/hb_voice/app.py", "controller/config/gestures.yaml"


@unittest.skipUnless(os.name == "posix", "the fake robot needs Linux")
class Fake(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="hbdep."))
        self.addCleanup(shutil.rmtree, str(self.t))
        self.pc, self.home, self.etc = self.t / "may", self.t / "home", self.t / "etc"
        self.new = self.home / "HB_new"
        self.env = dict(os.environ, T=str(self.t), NEW=str(self.new), HOME_DIR=str(self.home), HOME=str(self.t),
                        HB_DEPLOY_SSH=str(self.t / "bin/ssh"), PATH="%s:%s" % (self.t / "bin", os.environ["PATH"]), ROBOT="unitree@robot",
                        HB_DEPLOY_PYTHON=sys.executable, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@a",
                        GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@a",
                        HBSW_HOME=str(self.home), HBSW_ETC=str(self.etc), HBSW_RUN=str(self.t / "run"), HBSW_UNIT_DIR=str(self.t / "system"),
                        HBSW_RUN_UNIT_DIR=str(self.t / "run/system"), HBSW_SYSTEMCTL=str(self.t / "bin/systemctl"),
                        HBSW_SYSTEMD_RUN=str(self.t / "bin/systemd-run"), HBSW_COMMAND=str(self.t / "hb-switch"),
                        HBSW_USER=subprocess.check_output(["id", "-un"], text=True).strip())
        self.env.pop("SSH_OPTS", None)
        for name, text in (("ssh", SSH), ("sudo", SUDO), ("systemctl", SYSTEMCTL), ("systemd-run", SYSTEMD_RUN)):
            self.write(self.t / "bin" / name, text, 0o755)
        self.make_folder()
        self.make_robot()
        self.busy = False
        owner = self

        class Tasks(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if not owner.on("hbnew_assistant") or owner.busy is None:
                    return self.send_error(503)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"active": owner.busy}).encode())

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tasks)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.env["HBSW_TASKS"] = "http://127.0.0.1:%d/status" % server.server_port
        self.armed, self.ended = False, threading.Event()
        thread = threading.Thread(target=self.coordinator, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.ended.set)

    # ---- the two sides
    @staticmethod
    def write(path, text, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        path.chmod(mode)

    def make_folder(self):
        for name in ("hb_deploy.sh", "hb_deploy.py", "hb_deploy_robot.py", "hb_switch.py", "find_robot.sh", "config_reader.sh"):
            self.write(self.pc / "integration/scripts" / name, (SCRIPTS / name).read_bytes(), 0o755 if name.endswith(".sh") else 0o644)
        for name in ("hb_new.sh", "hb_new_full.sh"):
            self.write(self.pc / name, (ROOT / name).read_bytes(), 0o755)
        for folder in ("integration/systemd", "teleop/systemd"):
            for path in (ROOT / folder).glob("*.in"):
                self.write(self.pc / folder / path.name, path.read_bytes())
        for name in robot_side.LIVE:
            self.write(self.pc / "assistant/config" / name, (ROOT / "assistant/config" / name).read_bytes())
        for name, text in {
                APP: "print(1)\n", "voice/hb_voice/old.py": "old\n", "voice/hb_voice/settings.py": SETTINGS, robot_side.CONF: "bo_cau =\nam_luong =\n",
                "voice/tests/test_x.py": "test\n", "voice/unitree_bridge/bridge.cpp": "bridge\n", "voice/uv.lock": "lock\n",
                "voice_presets/app.py": "presets\n", "assistant/app/agent/robot_agent.py": "agent\n", "assistant/app/walk.py": "walk\n",
                "assistant/runtime/r1_assistant/service.py": "service\n", "object_search/server.py": "search\n", "controller/README.md": "x\n",
                "controller/src/main.cpp": "main\n", TUNING: "a: 1\n", "controller/config/tuning.yaml": "network_interface: eth9\n",
                "controller/policies/p/policy.onnx": b"\x00\r\n policy", "integration/src/main.cpp": "coordinator\n",
                "integration/config/model_manifest.conf": "MODEL=1\n", "teleop/src/run.py": "quest\n", "hb": "#!/bin/bash\n",
                ".gitignore": "build/\n*.log\n__pycache__/\n", "docs/x.md": "docs\n"}.items():
            self.write(self.pc / name, text, 0o755 if name == "hb" else 0o644)
        for name, text in (("preflight.sh", CHECK), ("install_assistant.sh", CHECK), ("build_on_robot.sh", BUILD)):
            self.write(self.pc / "integration/scripts" / name, text, 0o755)
        self.git("init", "-q", "-b", "main")
        self.commit("one")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=str(self.pc), env=self.env, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    def commit(self, text):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD")

    def make_robot(self):
        shutil.copytree(str(self.pc), str(self.new), ignore=shutil.ignore_patterns(".git", "hb_new.sh", "hb_new_full.sh", "docs", "tests"))
        for name, text in {"home/HB/voice/hb_voice/app.py": "original\n", "home/HB/controller/build/run_r1": "original\n", "etc/hb/giong_noi.conf": "x = 1\n",
                           "etc/hb/stack.env": "OPENAI_API_KEY=private\n", "etc/hb/assistant/approach.json": "{}\n",
                           "home/HB_new/voice/.venv/bin/python": "venv\n", "home/HB_new/assistant/models/qwen/model.gguf": "model\n",
                           "home/HB_new/voice/logs/a.log": "log\n", "home/HB_new/voice/.env": "secret\n", "home/HB_new/voice/mine.py": "made on the robot\n",
                           "etc/hb_new/stack.env": "OPENAI_API_KEY=private_new\n", "etc/hb_new/giong_noi.conf": "bo_cau =\nam_luong =\n"}.items():
            self.write(self.t / name, text)
        for part in ("high", "voice", "integration"):
            subprocess.run(["bash", str(self.new / "integration/scripts/build_on_robot.sh"), part], check=True,
                           env=dict(self.env, HB_ROOT=str(self.new), JOBS="1"))
        for path in ("units", "run/hb", "system", "run/system", "etc/hb_new/assistant"):
            (self.t / path).mkdir(parents=True, exist_ok=True)
        self.write(self.t / "no_password", "")
        self.write(self.t / "run/hb_new_active", "")
        subprocess.run([sys.executable, "-c", INSTALLED, str(self.pc), str(SCRIPTS)], check=True, env=self.env)
        for number, unit in enumerate(UNITS):
            self.write(self.t / "units" / ("hbnew_" + unit), str(number + 10))
        self.original = self.tree(self.home / "HB"), self.tree(self.etc / "hb")

    def coordinator(self):
        while not self.ended.wait(.1):
            high = self.on(HIGH)
            (self.t / "run/hb/s").write_text("high_alive=%d\nhigh_armed=%d\nhigh_state=%s\nupdated_monotonic_ms=%d\n" % (
                high, high and self.armed, "WALK" if self.armed else "DISARMED", time.monotonic() * 1000))
            (self.t / "run/hb/s").replace(self.t / "run/hb/status.env")

    # ---- helpers
    @staticmethod
    def tree(folder):
        return {str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino) for p in folder.rglob("*") if p.is_file()}

    def pid(self, unit):
        path = self.t / "units" / unit
        return path.read_text().strip() if path.exists() else "0"

    def on(self, unit):
        return self.pid(unit) not in ("0", "")

    def off(self, unit):
        (self.t / "units" / unit).write_text("0")

    def log(self, name):
        path = self.t / name
        return path.read_text() if path.exists() else ""

    def edit(self, name, text):
        self.write(self.pc / name, text, 0o755 if name.endswith(".sh") else 0o644)

    def on_robot(self, name):
        return (self.new / name).read_text()

    def deploy(self, *args, command="hb_new.sh", code=0):
        for name in ("calls", "checks", "builds", "connections", "isolated"):
            (self.t / name).write_text("")
        done = subprocess.run(["bash", str(self.pc / command), *args], cwd=str(self.t), env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout)
        for secret in ("private", "mat khau"):
            self.assertNotIn(secret, done.stdout)
        self.assertEqual((self.tree(self.home / "HB"), self.tree(self.etc / "hb")), self.original, "the original version was touched")
        self.assertNotRegex(self.log("calls"), r"(?m)\bhb_|r1-p5")
        self.assertNotIn("PULLED", self.log("calls"))
        return done.stdout

    def full(self, *args, code=0):
        return self.deploy("--operator-ready", *args, command="hb_new_full.sh", code=code)

    def first(self):
        """The first deploy: only the record is new."""
        return self.deploy("--old-ok")

    def verbs(self):
        """[(verb, unit)] in their order."""
        return re.findall(r"(?m)^--job-mode=ignore-dependencies (\w+) (\w+)\.service$", self.log("calls"))

    def record(self):
        return json.loads((self.new / ".hb_deploy.json").read_text())


class PartTest(Fake):
    def test_first_run_asks_and_keeps_what_belongs_to_the_robot(self):
        self.edit(APP, "print(2)\n")
        self.write(self.new / "object_search/server.py", "edited on the robot\n")
        out = self.deploy(code=1)
        self.assertIn("Lần đầu", out)
        self.assertIn("--old-ok", out)
        self.assertIn("có thể đã sửa ngay trên robot, sẽ ghi đè (có bản lưu): object_search/server.py", out)
        self.assertEqual(self.on_robot(APP), "print(1)\n")
        self.assertFalse((self.new / ".hb_deploy.json").exists())
        mine = [n for n in self.tree(self.new) if robot_side.robot_only(n) or n == "voice/mine.py"]
        before = {n: self.on_robot(n) for n in mine}
        self.first()
        self.assertEqual(self.on_robot(APP), "print(2)\n")
        self.assertEqual({n: self.on_robot(n) for n in mine}, before)
        self.assertGreater(len(mine), 5)
        record = self.record()
        self.assertEqual((record["commit"], record["modified"]), (self.git("rev-parse", "HEAD"), True))
        self.assertNotIn("voice/mine.py", record["files"])
        self.assertIn(TUNING, record["files"])
        backup, = (self.home / "HB_new_backups").iterdir()
        self.assertEqual((backup / "cu" / str(self.new).lstrip("/") / "object_search/server.py").read_text(), "edited on the robot\n")
        self.assertIn("Không có gì để cài", self.deploy())

    def test_settings_only_is_one_connection_without_build_or_check(self):
        self.first()
        for text, restarted in (("bo_cau = nghe_an\nam_luong =\n", []), ("bo_cau = nghe_an\nam_luong = 80\n", [("restart", VOICE)]),
                                ("# note\nbo_cau = nghe_an\nam_luong = 80\n", [])):
            self.edit(robot_side.CONF, text)
            out = self.deploy()
            self.assertEqual((self.etc / "hb_new/giong_noi.conf").read_text(), text)
            self.assertEqual(self.on_robot(robot_side.CONF), text)
            self.assertEqual(self.verbs(), restarted, out)
            self.assertEqual((self.log("checks"), self.log("builds")), ("", ""))
            self.assertEqual(self.log("connections").count("ssh"), 1)
            self.assertNotIn("daemon-reload", self.log("calls"))
        self.edit(robot_side.CONF, "am_luong = sai\n")
        out = self.deploy(code=1)
        self.assertIn("giá trị sai", out)
        self.assertEqual(self.log("connections"), "")       # found before the robot is called

    def test_a_paid_change_is_said_before_the_password(self):
        self.first()
        self.edit(robot_side.CONF, "am_luong = 77\n")
        out = self.deploy()
        self.assertLess(out.index("Tốn tiền: 230 câu"), out.index("gửi 1 tệp"))

    def test_settings_that_override_stack_env_are_shown_and_asked_once(self):
        stack = self.etc / "hb_new/stack.env"
        stack.write_text("OPENAI_API_KEY=private_new\nexport HB_LINE_SET='nghe_an'\nHB_VOICE_VOLUME=100.0\nHB_OTHER=private\n")
        (self.etc / "hb_new/giong_noi.conf").unlink()       # until now stack.env decided
        out = self.deploy("--old-ok", code=1)
        self.assertIn("HB_LINE_SET: nghe_an thành mac_dinh", out)
        self.assertIn("--settings-ok", out)
        self.assertNotIn("HB_VOICE_VOLUME", out)            # 100 and 100.0 are the same
        self.assertFalse((self.etc / "hb_new/giong_noi.conf").exists())
        self.assertFalse((self.home / "HB_new_backups").exists())
        self.deploy("--old-ok", "--settings-ok")
        self.assertEqual(self.verbs(), [("restart", VOICE)])    # the file equals the defaults, but the service used stack.env
        self.assertEqual((self.etc / "hb_new/giong_noi.conf").stat().st_mode & 0o777, 0o644)
        self.edit(APP, "print(2)\n")
        self.assertIn("HB_LINE_SET: nghe_an thành mac_dinh", self.deploy())     # said again, not asked again
        stack.write_text("HB_VOICE_VOLUME=30\n")
        self.edit(APP, "print(3)\n")
        self.assertIn("HB_VOICE_VOLUME: 30 thành 100", self.deploy(code=1))      # a new difference is a new question
        self.assertEqual(self.on_robot(APP), "print(2)\n")
        self.assertIn("HB_VOICE_VOLUME: 30 thành 100", self.deploy("--dry-run"))

    def test_the_settings_file_is_replaced_in_one_step(self):
        self.first()
        path = self.etc / "hb_new/giong_noi.conf"
        missing, ended = [], threading.Event()

        def watch():                                        # the service looks at the file all the time
            while not ended.is_set():
                try:
                    if not path.read_text().endswith("\n"):
                        missing.append("half")
                except OSError as error:
                    missing.append(str(error))
        thread = threading.Thread(target=watch)
        thread.start()
        try:
            inode = path.stat().st_ino
            self.edit(robot_side.CONF, "bo_cau = nghe_an\nam_luong =\n" + "# x\n" * 5000)
            self.deploy()
        finally:
            ended.set()
            thread.join()
        self.assertEqual(missing, [])
        self.assertNotEqual(path.stat().st_ino, inode)

    def test_each_part_restarts_only_its_own_services(self):
        self.first()
        high = self.pid(HIGH)
        for name, units, checks, builds in (
                (APP, {"voice"}, {"preflight.sh voice", "install_assistant.sh check-code"}, ""),
                ("voice/unitree_bridge/bridge.cpp", {"voice", "voice_presets"},
                 {"preflight.sh voice", "preflight.sh presets", "install_assistant.sh check-code"}, "build voice jobs=2\n"),
                ("voice_presets/app.py", {"voice_presets"}, {"preflight.sh presets"}, ""),
                ("assistant/app/walk.py", {"agent", "assistant"}, {"install_assistant.sh check-code"}, ""),
                ("assistant/runtime/r1_assistant/service.py", {"assistant", "voice"}, {"preflight.sh voice", "install_assistant.sh check-code"}, ""),
                ("object_search/server.py", set(), set(), ""),
                ("integration/src/main.cpp", {"integration"}, {"preflight.sh integration"}, "build integration jobs=2\n")):
            self.armed = True               # a standing robot
            self.edit(name, "new\n")
            out = self.deploy()
            self.assertEqual(self.on_robot(name), "new\n")
            self.assertEqual(set(self.verbs()), {("restart", "hbnew_" + unit) for unit in units}, name + out)
            self.assertEqual(set(self.log("checks").split("\n")) - {""}, checks, name)
            self.assertEqual(self.log("builds"), builds, name)
            self.assertEqual(self.pid(HIGH), high)
            self.assertIn("không bị đụng tới", out)
        self.assertEqual((self.new / "integration/build/hb_integration").read_text(), "new\n")

    def test_a_stopped_controller_is_never_started(self):
        self.first()
        self.off(HIGH)
        for name in (APP, "assistant/app/agent/robot_agent.py"):
            self.edit(name, "new\n")
            self.deploy()
            self.assertFalse(self.on(HIGH))
        self.off(VOICE)                     # and what a person stopped stays stopped
        self.edit(APP, "newer\n")
        self.deploy()
        self.assertFalse(self.on(VOICE))
        self.assertEqual(self.verbs(), [])

    def test_a_model_is_sent_with_its_sum_and_stays_when_another_machine_has_none(self):
        name, model = "voice/models/zipformer-vi/encoder.int8.onnx", b"\x00 model" * 1000
        self.edit(".gitignore", (self.pc / ".gitignore").read_text() + "voice/models/\n")
        self.edit("voice/config/models.sha256", "%s  zipformer-vi/encoder.int8.onnx\n" % hashlib.sha256(model).hexdigest())
        self.commit("sums")
        self.first()
        self.assertFalse((self.new / name).exists())
        self.edit(name, model[1:])
        out = self.deploy("--dry-run")
        self.assertIn("Không có gì để cài", out)
        self.edit(APP, "print(7)\n")
        self.assertIn("KHÔNG gửi, trên robot giữ nguyên: " + name, self.deploy("--dry-run"))
        self.edit(name, model)
        out = self.deploy("--dry-run")
        self.assertIn("Mô hình gửi lên: " + name, out)
        self.assertFalse((self.new / name).exists())
        self.deploy()
        self.assertEqual((self.new / name).read_bytes(), model)
        self.assertEqual(self.verbs(), [("restart", VOICE)])
        self.assertIn("Không có gì để cài", self.deploy())
        (self.pc / name).unlink()
        self.edit(APP, "print(8)\n")
        self.deploy()
        self.assertEqual(((self.new / name).read_bytes(), self.on_robot(APP)), (model, "print(8)\n"))

    def test_controller_part_is_held_back_and_named(self):
        self.first()
        commit = self.record()["commit"]
        held = {TUNING: "a: 2\n", "integration/scripts/preflight.sh": CHECK + "# new\n", "teleop/src/run.py": "quest 2\n",
                "integration/systemd/hb_voice.service.in": (ROOT / "integration/systemd/hb_voice.service.in").read_text() + "# new\n",
                "integration/config/model_manifest.conf": "MODEL=2\n"}
        for name, text in held.items():
            self.edit(name, text)
        (self.pc / "controller/policies/p/policy.onnx").unlink()
        self.edit(APP, "print(3)\n")
        self.commit("two")
        before = {name: self.on_robot(name) for name in held}
        units = self.tree(self.t / "system")
        out = self.deploy()
        self.assertEqual({name: self.on_robot(name) for name in held}, before)
        self.assertTrue((self.new / "controller/policies/p/policy.onnx").exists())
        self.assertEqual(self.tree(self.t / "system"), units)
        self.assertEqual(self.on_robot(APP), "print(3)\n")
        for text in ("./hb_new_full.sh", "bộ điều khiển (", "Quest: 1 tệp", "dịch vụ hệ thống: 1 tệp", "không thấy hết"):
            self.assertIn(text, out)
        record = self.record()
        self.assertNotEqual(record["commit"], commit)
        self.assertEqual(record["controller"]["commit"], commit)
        self.assertIn("vẫn là bản " + commit[:10], self.deploy())
        self.full()             # and the full command brings the rest, the deletion too
        self.assertEqual({name: self.on_robot(name) for name in held}, held)
        self.assertFalse((self.new / "controller/policies/p").exists())
        self.assertEqual(self.record()["controller"]["commit"], record["commit"])

    def test_code_that_needs_the_new_controller_is_put_back_and_said(self):
        self.first()
        self.edit(APP, "NEEDS_NEW_CONTROLLER\n")
        self.edit("controller/src/main.cpp", "NEW_API\n")
        out = self.deploy(code=3)
        self.assertEqual(self.on_robot(APP), "print(1)\n")
        self.assertEqual(self.verbs(), [])
        for text in ("voice needs NEW_API", "Không dịch vụ nào bị khởi động lại", "./hb_new_full.sh"):
            self.assertIn(text, out)
        self.assertFalse((self.new / ".hb_deploy_pending.json").exists())
        self.full()
        self.assertEqual(self.on_robot(APP), "NEEDS_NEW_CONTROLLER\n")

    def test_a_voice_that_does_not_start_brings_the_old_one_back(self):
        self.first()
        self.edit(APP, "BROKEN\n")
        self.edit("voice/hb_voice/added.py", "x\n")
        (self.pc / "voice/hb_voice/old.py").unlink()
        self.edit(robot_side.CONF, "am_luong = 5\n")
        high, record = self.pid(HIGH), self.record()
        out = self.deploy(code=3)
        self.assertIn("HỎNG", out)
        self.assertIn("Đã trả lại đúng bản trước", out)
        self.assertEqual((self.on_robot(APP), self.on_robot("voice/hb_voice/old.py")), ("print(1)\n", "old\n"))
        self.assertFalse((self.new / "voice/hb_voice/added.py").exists())
        self.assertEqual((self.etc / "hb_new/giong_noi.conf").read_text(), "bo_cau =\nam_luong =\n")
        self.assertTrue(self.on(VOICE))
        self.assertEqual((self.pid(HIGH), self.record()), (high, record))

    def test_a_failed_build_brings_program_and_source_back(self):
        self.first()
        binary = self.new / "voice/unitree_bridge/build/r1_bridge"
        self.edit("voice/unitree_bridge/bridge.cpp", "BUILD_ERROR\n")
        self.assertIn("BUILD_ERROR", self.deploy(code=3))
        self.assertEqual((binary.read_text(), self.on_robot("voice/unitree_bridge/bridge.cpp")), ("bridge\n", "bridge\n"))
        self.assertEqual(self.verbs(), [])

    def test_refuses_during_a_task_and_when_nobody_answers(self):
        self.first()
        self.edit(APP, "print(9)\n")
        for busy, words in ((True, "đang làm một việc"), (None, "không trả lời")):
            self.busy = busy
            self.assertIn(words, self.deploy(code=1))
            self.assertIn("Lúc này sẽ từ chối", self.deploy("--dry-run"))
            self.assertEqual((self.on_robot(APP), self.verbs()), ("print(1)\n", []))

    def test_deleted_files_go_only_when_a_deploy_brought_them(self):
        self.first()
        (self.pc / "voice/hb_voice/old.py").unlink()
        self.assertIn("voice/hb_voice/old.py (xóa)", self.deploy())
        self.assertFalse((self.new / "voice/hb_voice/old.py").exists())
        self.assertTrue((self.new / "voice/mine.py").exists())

    def test_walk_limit_reaches_the_live_file_without_a_stop(self):
        self.first()
        source = self.pc / "assistant/config/approach.json"
        profile = json.loads(source.read_text())
        found = re.search(r'"max_total_commanded_m": ([\d.]+)', source.read_text()).group(1)
        source.write_text(source.read_text().replace('"max_total_commanded_m": ' + found, '"max_total_commanded_m": 4.5'))
        self.armed, high = True, self.pid(HIGH)
        out = self.deploy()
        self.assertIn("GIỚI HẠN ĐI: %s m thành 4.5 m" % found, out)
        live = json.loads((self.etc / "hb_new/assistant/approach.json").read_text())
        self.assertIn('"max_total_commanded_m": 4.5', json.dumps(live))
        self.assertEqual([live["execute"], live["clear_corridor_confirmed"], live["planner"]["corridor"]["operator_confirmed"],
                          live["gait_approach"]["execute_enabled"]], [True] * 4)
        self.assertFalse(profile["execute"])
        self.assertIn(("restart", "hbnew_assistant"), self.verbs())
        self.assertEqual(self.pid(HIGH), high)
        # Only the live file was changed on the robot: it is written again, and only its reader restarts.
        (self.etc / "hb_new/assistant/approach.json").write_text(json.dumps(live).replace("4.5", "3.0"))
        self.assertIn("3.0 m thành 4.5 m", self.deploy())
        self.assertEqual(self.verbs(), [("restart", "hbnew_assistant")])

    def test_untracked_secret_and_crlf(self):
        self.first()
        self.edit(APP, b"print(4)\r\nprint(5)\r\n")
        self.edit("voice/hb_voice/fresh.py", b"new\r\n")
        never = ("voice/hb_voice/photo.jpg", "voice/hb_voice/api_key.txt", "voice/x.env", "voice/hb_voice/run.log", "voice/tests/test_y.py")
        for name in never:
            self.edit(name, "x\n")
        out = self.deploy()
        self.assertEqual((self.new / APP).read_bytes(), b"print(4)\nprint(5)\n")
        self.assertEqual((self.new / "voice/hb_voice/fresh.py").read_bytes(), b"new\n")
        self.assertIn("vẫn gửi: voice/hb_voice/fresh.py", out)
        self.assertIn("KHÔNG gửi: voice/hb_voice/photo.jpg", out)
        for name in never + ("voice/tests", "docs", ".git", "hb_new.sh"):
            self.assertFalse((self.new / name).exists(), name)
        self.edit(APP, "KEY = 'sk-%s'\n" % ("a" * 30))
        out = self.deploy(code=1)
        self.assertIn("khóa bí mật", out)
        self.assertNotIn("aaaa", out)

    def test_a_link_out_of_the_new_version_is_refused(self):
        self.first()
        (self.new / "voice_presets").rename(self.t / "aside")
        (self.home / "HB/voice_presets").mkdir()
        (self.new / "voice_presets").symlink_to(self.home / "HB/voice_presets")
        self.edit("voice_presets/app.py", "changed\n")
        self.assertIn("không được ghi ra ngoài bản mới", self.deploy(code=1))
        self.assertEqual(list((self.home / "HB/voice_presets").iterdir()), [])

    def test_a_hard_link_of_the_original_keeps_its_content(self):
        self.first()
        (self.new / APP).unlink()
        os.link(str(self.home / "HB" / APP), str(self.new / APP))
        self.deploy()
        self.assertEqual(self.on_robot(APP), "print(1)\n")

    def test_the_cache_that_quest_writes_at_its_start_is_no_change(self):
        cache = "teleop/third_party/x/teleop/robot_control/r1_a5_model_cache.pkl"
        self.edit(cache, b"from git")
        self.commit("cache")
        self.first()
        (self.new / cache).parent.mkdir(parents=True, exist_ok=True)
        (self.new / cache).write_bytes(b"made on the robot")
        self.edit("voice/hb_voice/new.py", "x = 1\n")
        for deploy in (self.deploy, self.full):
            self.assertNotIn("r1_a5_model_cache", deploy())
            self.assertEqual((self.new / cache).read_bytes(), b"made on the robot")

    def test_dry_run_changes_nothing(self):
        self.edit(APP, "print(7)\n")
        self.edit(TUNING, "a: 7\n")
        before = self.tree(self.t / "home"), self.tree(self.t / "etc"), self.tree(self.t / "system")
        for command in ("hb_new.sh", "hb_new_full.sh"):
            out = self.deploy("--dry-run", command=command)
            self.assertIn("Chưa đổi gì trên robot", out)
            self.assertIn(APP, out)
            self.assertEqual((self.tree(self.t / "home"), self.tree(self.t / "etc"), self.tree(self.t / "system")), before)
            self.assertEqual((self.log("calls"), self.log("connections")), ("", "ssh\n"))

    def test_one_deploy_at_a_time(self):
        import fcntl
        self.first()
        self.edit(APP, "print(8)\n")
        with open(str(self.t / "run/hb_switch.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("khác đang chạy", self.deploy(code=1))
        self.assertEqual(self.on_robot(APP), "print(1)\n")

    def test_keeps_five_backups_and_only_its_own(self):
        self.first()
        top = self.home / "HB_new_backups"
        self.write(top / "mine/file", "x")
        self.write(top / "hbdeploy_note/file", "no state file")
        for number in range(6):
            self.write(top / ("hbdeploy_2020010%d-000000" % number) / "state.json", "{}")
        self.edit(APP, "print(8)\n")
        self.deploy()
        self.assertTrue((top / "mine/file").exists() and (top / "hbdeploy_note/file").exists())
        self.assertEqual(len(list(top.glob("hbdeploy_2*"))), 5)

    def test_work_cut_off_after_the_files_is_finished_next_time(self):
        self.first()
        self.write(self.new / ".hb_deploy_pending.json", json.dumps({"units": [VOICE], "build": []}))
        self.deploy()
        self.assertEqual(self.verbs(), [("restart", VOICE)])
        self.assertFalse((self.new / ".hb_deploy_pending.json").exists())

    def test_when_the_new_version_is_off_only_files_change(self):
        for unit in UNITS:
            self.off("hbnew_" + unit)
        (self.t / "run/hb_new_active").rename(self.t / "run/aside")
        self.write(self.t / "units/hb_high_level", "5")         # the original runs
        self.edit(APP, "print(6)\n")
        self.edit(robot_side.CONF, "am_luong = 5\n")
        out = self.first()
        self.assertIn("hb_new_start", out)
        self.assertEqual((self.on_robot(APP), self.log("calls")), ("print(6)\n", ""))
        self.edit(TUNING, "a: 6\n")
        self.full()
        self.assertEqual((self.on_robot(TUNING), self.log("calls")), ("a: 6\n", ""))

    def test_sparse_checkout_does_not_delete(self):
        self.edit("controller/policies/p/policy.onnx", b"\x00 newer policy")
        self.edit("hb", "#!/bin/bash\n# newer\n")
        self.commit("two")
        self.git("update-index", "--chmod=+x", "hb")
        (self.pc / "hb").chmod(0o755)
        self.git("commit", "-q", "-m", "three")
        self.git("sparse-checkout", "init", "--cone")
        self.git("sparse-checkout", "set", "voice", "integration", "assistant", "teleop", "object_search", "voice_presets")
        self.assertFalse((self.pc / "controller").exists())
        self.git("config", "core.filemode", "false")
        (self.pc / "hb").chmod(0o644)                           # as on Windows; git keeps the right to run
        self.first()
        self.assertTrue(os.access(str(self.new / "hb"), os.X_OK))
        self.assertIn("newer", self.on_robot("hb"))
        self.full()
        self.assertEqual((self.new / "controller/policies/p/policy.onnx").read_bytes(), b"\x00 newer policy")
        self.assertTrue((self.new / "controller/src/main.cpp").exists())


class VersionTest(Fake):
    def refused(self, words):
        out = self.deploy(code=1)
        self.assertIn(words, out)
        self.assertIn("--old-ok", out)

    def test_older_unknown_and_foreign_work_ask_first(self):
        old = self.git("rev-parse", "HEAD")
        self.edit(APP, "print(2)\n")
        self.commit("two")
        self.first()
        self.git("checkout", "-q", old)
        self.refused("CŨ hơn robot")
        self.assertEqual(self.on_robot(APP), "print(2)\n")
        self.git("checkout", "-q", "-b", "other")
        self.edit(APP, "print(3)\n")
        self.commit("three")
        self.refused("không nằm trong nhánh")
        path = self.new / ".hb_deploy.json"
        record = self.record()
        path.write_text(json.dumps(dict(record, commit="1" * 40)))
        self.refused("máy này không có")
        path.write_text(json.dumps(dict(record, commit=self.git("rev-parse", "HEAD"), modified=True, machine="x")))
        self.refused("một máy khác")
        self.deploy("--old-ok")
        self.assertEqual(self.on_robot(APP), "print(3)\n")
        self.edit(APP, "print(4)\n")
        self.commit("four")
        self.deploy()               # newer than the robot: no question


class FullTest(Fake):
    def test_needs_disarmed_and_a_held_robot(self):
        self.first()
        self.edit(TUNING, "a: 2\n")
        self.armed = True
        time.sleep(.4)
        self.assertIn("chưa báo DISARMED", self.full(code=1))
        self.armed = False
        time.sleep(.4)
        self.assertIn("--operator-ready", self.deploy(command="hb_new_full.sh", code=1))
        self.assertEqual((self.on_robot(TUNING), self.verbs()), ("a: 1\n", []))

    def test_configuration_restarts_the_controller_without_a_build(self):
        self.first()
        self.edit(TUNING, "a: 2\n")
        high, voice = self.pid(HIGH), self.pid(VOICE)
        self.full()
        self.assertEqual(self.on_robot(TUNING), "a: 2\n")
        self.assertEqual(self.verbs(), [("stop", "hbnew_assistant"), ("stop", "hbnew_agent"), ("stop", HIGH), ("start", HIGH),
                                        ("start", "hbnew_agent"), ("start", "hbnew_assistant")])
        self.assertEqual((self.log("builds"), self.pid(VOICE)), ("", voice))
        self.assertNotEqual(self.pid(HIGH), high)
        self.assertIn("preflight.sh all", self.log("checks"))
        self.assertIn("install_assistant.sh check\n", self.log("checks"))
        self.assertIn("BindPaths=%s:%s" % (self.new, self.home / "HB"), self.log("isolated"))

    def test_changed_sources_are_built(self):
        self.first()
        self.edit("controller/src/main.cpp", "main 2\n")
        self.full()
        self.assertRegex(self.log("builds"), r"^build high jobs=\d+\n$")
        self.assertEqual((self.new / "controller/build/run_r1").read_text(), "main 2\n")

    def test_only_the_voice_changed(self):
        self.first()
        self.edit(APP, "print(2)\n")
        high = self.pid(HIGH)
        self.full()
        self.assertEqual((self.verbs(), self.pid(HIGH)), ([("restart", VOICE)], high))

    def test_a_controller_that_does_not_start_brings_everything_back(self):
        self.first()
        self.edit(TUNING, "BROKEN_START\n")
        self.edit("controller/src/main.cpp", "main 2\n")
        out = self.full(code=3)
        self.assertIn("Đã trả lại đúng bản trước", out)
        self.assertEqual((self.on_robot(TUNING), (self.new / "controller/build/run_r1").read_text()), ("a: 1\n", "main\n"))
        for unit in UNITS:
            self.assertTrue(self.on("hbnew_" + unit), unit)

    def test_a_robot_that_never_had_the_new_version(self):
        self.new.rename(self.t / "aside")
        (self.etc / "hb_new").rename(self.t / "aside_etc")
        (self.t / "system").rename(self.t / "aside_units")
        (self.t / "run/hb_new_active").rename(self.t / "run/aside")
        for unit in UNITS:
            self.off("hbnew_" + unit)
        (self.t / "system").mkdir()
        self.assertIn("docs/side-by-side.md", self.full("--old-ok", code=1))
        self.new.mkdir()
        self.full("--old-ok")
        self.assertEqual((self.new / "controller/build/run_r1").read_text(), "main\n")
        self.assertIn("OPENAI_API_KEY=private", (self.etc / "hb_new/stack.env").read_text())
        self.assertTrue((self.etc / "hb_new/giong_noi.conf").exists() and (self.t / "system/hbnew_high_level.service").exists())
        self.assertFalse([verb for verb in self.verbs() if verb[0] != "stop"])
        self.write(self.new / "voice/.venv/bin/python", "venv\n")          # the real build makes it
        self.assertIn("Không có gì để cài", self.full())

    def test_units_are_written_and_only_changed_ones_restart(self):
        self.first()
        name = "integration/systemd/hb_voice.service.in"
        self.edit(name, (self.pc / name).read_text().replace("RestartSec=5", "RestartSec=4"))
        self.full()
        self.assertIn("RestartSec=4", (self.t / "system/hbnew_voice.service").read_text())
        self.assertIn("daemon-reload", self.log("calls"))
        self.assertIn(("restart", VOICE), self.verbs())
        self.assertFalse([p.name for p in (self.t / "system").iterdir() if not p.name.startswith("hbnew_")])
        self.edit(name, (self.pc / name).read_text().replace("RestartSec=4", "RestartSec=3"))
        self.full()
        self.assertEqual(self.verbs(), [("restart", VOICE)])
        self.edit(name, (self.pc / name).read_text().replace("RestartSec=3", "RestartSec=2"))
        self.edit(APP, "BROKEN\n")
        self.full(code=3)
        self.assertIn("RestartSec=3", (self.t / "system/hbnew_voice.service").read_text())


class TerminalTest(Fake):
    def talk(self, answers):
        """Runs the command in a real terminal and types the answers when their question appears."""
        import pty
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.t))
            os.execvpe("bash", ["bash", str(self.pc / "hb_new.sh")], self.env)
        out, seen, end = "", 0, time.time() + 40
        while time.time() < end:
            if not select.select([terminal], [], [], 1)[0]:
                continue
            try:
                part = os.read(terminal, 4096)
            except OSError:
                break
            if not part:
                break
            out += part.decode("utf-8", "replace")
            if answers and answers[0][0] in out[seen:]:
                seen = len(out)
                time.sleep(.3)
                os.write(terminal, (answers.pop(0)[1] + "\n").encode())
        os.close(terminal)
        return os.waitpid(pid, 0)[1] >> 8, out

    def test_question_and_password(self):
        (self.t / "no_password").rename(self.t / "aside")
        self.edit(APP, "print(2)\n")
        code, out = self.talk([("Gõ co", "khong")])
        self.assertEqual((code, self.on_robot(APP)), (1, "print(1)\n"), out)
        code, out = self.talk([("Gõ co", "co"), ("Mật khẩu sudo", "sai"), ("Sai mật khẩu", "mat khau")])
        self.assertEqual((code, self.on_robot(APP)), (0, "print(2)\n"), out)
        self.assertNotIn("mat khau", out)
        for path in self.t.rglob("*"):
            if path.is_file() and path != self.t / "bin/sudo":
                self.assertNotIn(b"mat khau", path.read_bytes(), path)
        self.edit(APP, "print(3)\n")
        self.assertIn("không có ai", self.deploy(code=1))      # nobody to type the password: nothing changes
        self.assertEqual(self.on_robot(APP), "print(2)\n")


@unittest.skipUnless((ROOT / robot_side.CONF).exists(), "this tree has no settings file")
class RealSettingsTest(Fake):
    """With the repository's own settings.py and giong_noi.conf."""

    def make_folder(self):
        super().make_folder()
        for name in ("voice/hb_voice/settings.py", robot_side.CONF):
            self.write(self.pc / name, (ROOT / name).read_bytes())
        self.commit("real settings")

    def change(self, name, value):
        text = re.sub(r"(?m)^%s = .*$" % name, "%s = %s" % (name, value), (self.pc / robot_side.CONF).read_text(encoding="utf-8"))
        self.edit(robot_side.CONF, text)

    def test_first_install_then_live_restart_paid_and_wrong(self):
        (self.etc / "hb_new/giong_noi.conf").unlink()
        (self.etc / "hb_new/stack.env").write_text("OPENAI_API_KEY=private_new\nELEVENLABS_API_KEY=private_too\nHB_DIALOGUE=openai\nHB_BARGE_IN=0\n"
                                                   "HB_TTS_VOICE=truc_ly\n")
        out = self.deploy("--old-ok", code=1)
        self.assertIn("HB_BARGE_IN: 0 thành 1\n  HB_DIALOGUE: openai thành kb002", out)
        self.assertNotIn("HB_TTS_VOICE", out)
        self.deploy("--old-ok", "--settings-ok")
        self.assertEqual(self.verbs(), [("restart", VOICE)])
        self.change("bo_cau", "nghe_an")
        self.assertIn("không khởi động lại gì", self.deploy())
        self.assertEqual((self.verbs(), self.log("checks"), self.log("connections").count("ssh")), ([], "", 1))
        self.change("nguong_nghe", "300")
        self.deploy()
        self.assertEqual((self.verbs(), self.log("checks")), ([("restart", VOICE)], ""))
        self.change("giong_doc", "cedar")
        out = self.deploy("--dry-run")
        self.assertIn("Tốn tiền", out)
        self.assertIn("bộ nghe_an dùng được với giọng truc_ly", out)
        self.change("giong_doc", "khong_co")
        out = self.deploy(code=1)
        self.assertIn(robot_side.CONF + " dòng", out)
        self.assertEqual(self.log("connections"), "")


class RuleTest(unittest.TestCase):
    """The rules on the real repository."""

    def test_services_are_reached_only_through_the_guard(self):
        source = (SCRIPTS / "hb_deploy_robot.py").read_text(encoding="utf-8")
        self.assertIn('H.systemctl("--job-mode=ignore-dependencies"', source.split("    def service(", 1)[1].split("\n    # ----", 1)[0])
        self.assertEqual(source.count('H.systemctl("--job-mode'), 1)
        self.assertEqual(set(re.findall(r'H\.systemctl\("([^"]+)"', source)), {"--job-mode=ignore-dependencies", "daemon-reload", "reset-failed"})

    def test_the_sentences_belong_to_both_services(self):
        for name in ("sayings.py", "__init__.py"):
            self.assertEqual(robot_side.effect("voice/hb_voice/" + name)[0], {robot_side.ASSISTANT, robot_side.VOICE}, name)
        self.assertEqual(robot_side.effect("voice/hb_voice/waiting.py")[0], {robot_side.VOICE})

    def test_what_the_controller_needs_at_its_start_is_held_back(self):
        unit = (ROOT / "integration/systemd/hb_high_level.service.in").read_text(encoding="utf-8")
        scripts = set(re.findall(r"integration/scripts/([\w.]+)", unit))
        for name in list(scripts):
            scripts |= set(re.findall(r'source "\$INTEGRATION_DIR/scripts/([\w.]+)"', (SCRIPTS / name).read_text(encoding="utf-8")))
        self.assertGreater(len(scripts), 3)
        for name in scripts:
            self.assertEqual(robot_side.group("integration/scripts/" + name), "controller", name)
        for name in ("controller/policies/x/policy.onnx", "integration/config/model_manifest.conf", "integration/systemd/x.in", "teleop/a.py"):
            self.assertTrue(robot_side.group(name), name)
        for name in ("voice/a.py", "assistant/a.py", "integration/scripts/run_voice.sh", "object_search/a.py", "voice_presets/a.py"):
            self.assertFalse(robot_side.group(name), name)

    def test_no_secret_test_or_robot_file_is_sent(self):
        for name in ("voice/.env", "voice/a.env", "teleop/cert.pem", "teleop/key.pem", "voice/tests/a.py", "controller/build/run_r1", "voice/.venv/bin/python",
                     "assistant/models/x", "voice/a.pyc", "controller/policies/x/model_1.pt", "teleop/logs/a.txt",
                     "teleop/third_party/x/teleop/robot_control/r1_a5_model_cache.pkl"):
            self.assertTrue(hb_deploy.Folder.skipped(name), name)
        for name in ("integration/scripts/build_on_robot.sh", "integration/config/stack.env.example", "controller/policies/x/policy.onnx",
                     "controller/thirdparty/onnxruntime_aarch64/lib/libonnxruntime.so.1.22.0"):
            self.assertFalse(hb_deploy.Folder.skipped(name), name)


if __name__ == "__main__":
    unittest.main()
