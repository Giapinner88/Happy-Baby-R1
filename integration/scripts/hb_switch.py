#!/usr/bin/env python3
"""Run a second HB tree (HB_new) beside the original one, one at a time.

  sudo python3 ~/HB_new/integration/scripts/hb_switch.py install --operator-ready
                                            write /etc/hb_new and the hbnew_* units; starts nothing
  sudo hb-switch check                      run the new tree's own checks; the running version is untouched
  sudo hb-switch new --operator-ready       stop the original version, start the new one
  sudo hb-switch old --operator-ready       stop the new version, start the original one
  hb-switch status                          which version runs
  sudo hb-switch boot-on --operator-ready   from now on every boot ends in the new version (robot supported at every boot!)
  sudo hb-switch boot-off                   every boot stays on the original version again
  sudo hb-switch uninstall                  remove the hbnew_* units (HB_new and /etc/hb_new stay)

Quest teleop (hbnew_teleop_*) is installed when the original version has it and HB_new holds teleop/. It runs
the teleop code of HB_new with the original's Python env (outside HB, read-only in the service) and private copies
of runtime.env, the certificate and the key in /etc/hb_new/teleop.

The original tree (/home/unitree/HB), /etc/hb and the original units are never written. The new units see
HB_new as /home/unitree/HB and /etc/hb_new as /etc/hb (systemd BindPaths), so absolute paths in code and
config need no edits. Only one version may own the motors:
  * FLAG in /run says "new version". New units start only with it, original units only without it.
  * The original units get that condition from drop-ins in /run while the new version runs. They must be gone
    before the original starts: its preflight refuses a hb_high_level that has drop-ins.
  * No Conflicts=: a start attempt of a blocked original unit would still stop the new controller.
  * A reboot clears /run, so the original version always starts first. With boot-on, hbnew_boot.service then runs
    'hb-switch boot' once: the same switch as 'new', with the same checks and the same way back to the original.
"""
import argparse
import fcntl
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("HBSW_HOME", "/home/unitree"))
OLD, NEW = HOME / "HB", HOME / "HB_new"
RUNS, RUNS_NEW = HOME / "hb_assistant", HOME / "hb_assistant_new"
ETC = Path(os.environ.get("HBSW_ETC", "/etc"))
OLD_ETC, NEW_ETC = ETC / "hb", ETC / "hb_new"
UNIT_DIR = Path(os.environ.get("HBSW_UNIT_DIR", "/etc/systemd/system"))
RUN = Path(os.environ.get("HBSW_RUN", "/run"))
RUN_UNIT_DIR = Path(os.environ.get("HBSW_RUN_UNIT_DIR", "/run/systemd/system"))
SYSTEMCTL = os.environ.get("HBSW_SYSTEMCTL", "systemctl").split()
QWEN_HEALTH = os.environ.get("HBSW_QWEN_HEALTH", "http://127.0.0.1:23482/health")
RUN_USER = os.environ.get("HBSW_USER", "unitree")
TESTING = "HBSW_HOME" in os.environ
COMMAND = Path(os.environ.get("HBSW_COMMAND", "/usr/local/bin/hb-switch"))
SYSTEMD_RUN = os.environ.get("HBSW_SYSTEMD_RUN", "systemd-run").split()

FLAG = RUN / "hb_new_active"
SAVED = RUN / "hb_switch_old_units"
STATUS = RUN / "hb" / "status.env"
# The new version keeps three models on the GPU. At the full 918 MHz the detector alone raised the over-current counter of the
# computer (OC3); at 714 MHz the detector, the depth model and Qwen together raised none (2026-12-24). A reboot clears the limit.
GPU_MAX = Path(os.environ.get("HBSW_GPU_MAX", "/sys/class/devfreq/17000000.ga10b/max_freq"))
GPU_LIMIT_HZ = 714000000
GPU_SAVED = RUN / "hb_switch_gpu_max"
GUARD = "hb-switch-guard.conf"
VOICE_STATE = "hbnew_voice"     # the original version has no such folder; uninstall keeps it
VOICE_DROP_IN = "hbnew_voice.service.d"     # written by an update that does not run install again; says the same

# template -> new unit, in start order. The retired r1-p6-search stays with the original version.
# Quest templates live in teleop/systemd and are optional, see teleop_missing().
TELEOP = {"hb_teleop_cert": "hbnew_teleop_cert", "hb_teleop_runtime": "hbnew_teleop_runtime"}
UNITS = {
    "hb_integration": "hbnew_integration",
    "hb_high_level": "hbnew_high_level",
    "r1-p5-agent": "hbnew_agent",
    "hb_qwen": "hbnew_qwen",
    "hb_assistant": "hbnew_assistant",
    "hb_voice": "hbnew_voice",
    "hb_voice_presets": "hbnew_voice_presets",
    **TELEOP,
}
# Everything of the original version that can use the motors, microphone, speaker, camera or a shared port, or that
# starts such a unit (Quest wants hb_high_level). Stop order: clients first, the motor owner last.
OLD_UNITS = ["hb-stack.target"] + [name + ".service" for name in (
    "hb_teleop_runtime", "hb_voice", "hb_voice_presets", "hb_assistant", "hb_local_approach", "r1-p6-search",
    "hb_qwen", "r1-p5-agent", "hb_high_level", "hb_integration")]
NEW_UNITS = [name + ".service" for name in UNITS.values()]
TELEOP_UNITS = [name + ".service" for name in TELEOP.values()]
# Not in NEW_UNITS on purpose: a power log that fails must never block or undo a switch.
BOOT_UNIT = "hbnew_boot.service"
BOOT_DONE = RUN / "hb_new_boot_done"        # once per boot: after 'hb-switch old' the original stays until the next boot
LOG_NAME, LOG_UNIT = "hb_power_log", "hbnew_power_log.service"
TELEOP_ETC = "/etc/hb/teleop/"      # as the services see it


class SwitchError(RuntimeError):
    pass


def say(text):
    try:
        print("hb-switch: " + text, flush=True)
    except OSError:
        pass        # the SSH session is gone; the switch must still finish


def interrupted(*_):
    raise KeyboardInterrupt


def systemctl(*args, check=True):
    done = subprocess.run(SYSTEMCTL + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True)
    if check and done.returncode:
        raise SwitchError("systemctl %s: %s" % (" ".join(args), done.stdout.strip()))
    return done.stdout.strip()


def show(unit, key):
    return systemctl("show", unit, "-p", key, check=False).partition("=")[2]


def running(unit):
    return show(unit, "ActiveState") in ("active", "activating", "reloading", "deactivating")


# ---------------------------------------------------------------- robot state


def controllers():
    """PIDs of every run_r1, whichever tree or shell started it."""
    found = []
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() == "run_r1" and b"--preflight" not in (comm.parent / "cmdline").read_bytes():
                found.append(int(comm.parent.name))
        except OSError:
            pass
    return found


def disarmed(since=0.0):
    """True only for a fresh status that says DISARMED; a frozen or missing file is not proof.
    since (monotonic seconds) rejects a status left by the version that was just stopped."""
    try:
        status = dict(line.split("=", 1) for line in STATUS.read_text(encoding="utf-8", errors="replace").splitlines() if "=" in line)
        updated_ms = float(status["updated_monotonic_ms"])
        age_ms = time.monotonic() * 1000 - updated_ms
    except (OSError, KeyError, ValueError):
        return False
    return (0 <= age_ms < 2000 and updated_ms >= since * 1000 and status.get("high_alive") == "1" and status.get("high_armed") == "0"
            and status.get("high_state", "").startswith("DISARMED"))


def require_disarmed():
    if controllers() and not disarmed():
        raise SwitchError("the controller runs but does not report DISARMED; nothing was changed")


def wait(condition, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.2)
    raise SwitchError(what)


# ------------------------------------------------------------------- install


def interface():
    reader = NEW / "integration/scripts/config_reader.sh"
    done = subprocess.run(["bash", "-c", 'source "$1"; hb_config_get "$2" network_interface', "_", str(reader),
                           str(NEW / "controller/config/tuning.yaml")], stdout=subprocess.PIPE, universal_newlines=True)
    return done.stdout.strip() or "eth10"


def render(name, text, iface):
    """The repository's own unit template, renamed and pointed at the new tree."""
    for old, new in UNITS.items():
        text = re.sub(r"(?<![\w-])%s\.service" % re.escape(old), new + ".service", text)
    text = (text.replace("@HB_ROOT@", str(OLD)).replace("@RUN_USER@", RUN_USER).replace("@INTERFACE@", iface)
            .replace("@APPROACH_PYTHON@", str(OLD / "assistant/.venv/bin/python")))
    # systemd reads EnvironmentFile= and Condition...= outside the unit's mount namespace.
    text = re.sub(r"(?m)^(EnvironmentFile=-?)/etc/hb/", lambda m: m.group(1) + str(NEW_ETC) + "/", text)
    text = re.sub(r"(?m)^ConditionPathExists=.*\n", "", text)
    text = text.split("[Install]")[0].rstrip() + "\n"       # never started at boot
    text = text.replace("[Unit]\n", "[Unit]\nConditionPathExists=%s\n" % FLAG, 1)
    text = re.sub(r"(?m)^Description=", "Description=[HB_new] ", text)
    tree = "BindReadOnlyPaths" if "ProtectHome=read-only" in text or name == "hb_teleop_cert" else "BindPaths"
    extra = ["%s=%s:%s" % (tree, NEW, OLD), "BindReadOnlyPaths=%s:%s" % (NEW_ETC, OLD_ETC),
             "Environment=HB_HIGH_UNIT=%s.service" % UNITS["hb_high_level"]]
    if name == "hb_high_level":   # waist turn of the object search (WaistYawReceiver); the original stays without it
        extra.append("Environment=P4_WAIST_PORT=5574")
    if name == "hb_assistant":
        extra.append("BindPaths=%s:%s" % (RUNS_NEW, RUNS))
    if name == "hb_voice":
        extra.append("ReadWritePaths=-/run/hb-approach")    # camera lease shared with the assistant
        extra.append("StateDirectory=" + VOICE_STATE)       # /var/lib/hbnew_voice: the sound of the robot's own sentences, paid once
    if name == "hb_teleop_runtime":
        extra.append("Environment=HB_TELEOP_CERT_UNIT=%s.service" % TELEOP["hb_teleop_cert"])
    if name == "hb_teleop_cert":        # the only unit that writes config: the new version's certificate
        extra.append("BindPaths=%s:%s" % (NEW_ETC / "teleop", OLD_ETC / "teleop"))
    text = text.replace("[Service]\n", "[Service]\n" + "\n".join(extra) + "\n", 1)
    left = re.search(r"@[A-Z_]+@", text)
    if left:
        raise SwitchError("%s: unknown placeholder %s" % (name, left.group()))
    return text


def write(path, text, mode=0o644):
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(str(temporary), mode)
    os.replace(str(temporary), str(path))


def set_env(text, key, value):
    line = "%s=%s" % (key, value)
    text, count = re.subn(r"(?m)^%s=.*$" % key, line, text)
    return text if count else text.rstrip("\n") + "\n" + line + "\n"


def live_settings(sources):
    """{name: text} for /etc/hb_new/assistant from the texts of assistant/config: walking is switched on only here.
    Same values as install_assistant.sh enable. hb_new.sh uses this too, so that the repository's walk limit reaches the robot."""
    robot, profile = json.loads(sources["robot.json"]), json.loads(sources["approach.json"])
    robot["mode"] = "execute"
    profile["execute"] = profile["clear_corridor_confirmed"] = True
    profile["planner"]["corridor"]["operator_confirmed"] = True
    profile["gait_approach"]["execute_enabled"] = True
    out = {name: json.dumps(value, indent=2, ensure_ascii=False) + "\n" for name, value in (("robot.json", robot), ("approach.json", profile))}
    return dict(out, **{"adapter_argv.json": sources["adapter_argv.json"]})


def install_etc():
    """Private config of the new version. An existing stack.env is kept; the secrets are never printed."""
    (NEW_ETC / "assistant").mkdir(parents=True, exist_ok=True)
    stack = NEW_ETC / "stack.env"
    if not stack.exists():
        text = (OLD_ETC / "stack.env").read_text(encoding="utf-8")
        for key, value in (("R1_APPROACH_PORT", "5573"), ("R1_APPROACH_ALLOW_NONZERO", "1")):
            text = set_env(text, key, value)
        write(stack, text, 0o600)
    port = OLD_ETC / "approach_owner.port"
    if port.exists():
        shutil.copyfile(str(port), str(NEW_ETC / port.name))
    names = ("robot.json", "approach.json", "adapter_argv.json")
    for name, text in live_settings({name: (NEW / "assistant/config" / name).read_text(encoding="utf-8") for name in names}).items():
        write(NEW_ETC / "assistant" / name, text)
    write(NEW_ETC / "assistant_enabled", "")


# --------------------------------------------------------------------- Quest


def env_values(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def teleop_env():
    """The new version's runtime.env if it exists, else the original's."""
    new = NEW_ETC / "teleop/runtime.env"
    return new if new.exists() else OLD_ETC / "teleop/runtime.env"


def teleop_missing():
    """Why Quest cannot be installed in the new version, or None."""
    preflight = NEW / "teleop/scripts/robot_runtime_preflight.sh"
    if not preflight.exists():
        return "%s/teleop is not copied" % NEW
    if "HB_TELEOP_CERT_UNIT" not in preflight.read_text(encoding="utf-8"):
        return "%s/teleop is older than this script; copy the code again" % NEW
    if not teleop_env().exists():
        return "the original version has no Quest install (%s/teleop/runtime.env)" % OLD_ETC
    env = env_values(teleop_env())
    for key in ("HB_TELEOP_RUNTIME_CERT_FILE", "HB_TELEOP_RUNTIME_KEY_FILE"):
        if not env.get(key, TELEOP_ETC).startswith(TELEOP_ETC):
            return "%s in %s is outside %s, so it cannot be kept apart" % (key, teleop_env(), TELEOP_ETC)
    return None


def install_teleop():
    """Private runtime.env, certificate and key, so the Quest keeps the certificate it already accepted.
    Existing files are kept. The originals are only read."""
    user = pwd.getpwnam(RUN_USER)
    target = NEW_ETC / "teleop"
    target.mkdir(exist_ok=True)
    target.chmod(0o755)
    env = target / "runtime.env"
    if not env.exists():
        write(env, (OLD_ETC / "teleop/runtime.env").read_text(encoding="utf-8"), 0o640)
        os.chown(str(env), -1, user.pw_gid)
    pair = ("cert.pem", "key.pem")
    if not all((target / name).exists() for name in pair) and all((OLD_ETC / "teleop" / name).exists() for name in pair):
        for name in pair:       # a missing pair is generated by hbnew_teleop_cert
            write(target / name, (OLD_ETC / "teleop" / name).read_text(encoding="utf-8"), 0o600)
            os.chown(str(target / name), user.pw_uid, user.pw_gid)
    # The runtime unit needs this folder: it is its only writable place in the tree.
    for path in (NEW / "teleop/logs", NEW / "teleop/logs/robot_runtime"):
        path.mkdir(exist_ok=True)
        os.chown(str(path), user.pw_uid, user.pw_gid)


def install_power_log(iface):
    """Optional: any problem is only reported."""
    try:
        text = render(LOG_NAME, (NEW / "integration/systemd" / (LOG_NAME + ".service.in")).read_text(encoding="utf-8"), iface)
        user = pwd.getpwnam(RUN_USER)
        for path in (NEW / "integration/logs", NEW / "integration/logs/power"):
            path.mkdir(exist_ok=True)
            os.chown(str(path), user.pw_uid, user.pw_gid)
        write(UNIT_DIR / LOG_UNIT, text)
    except (SwitchError, OSError) as error:
        if (UNIT_DIR / LOG_UNIT).exists():
            (UNIT_DIR / LOG_UNIT).unlink()
        say("goes on without the power log: %s" % error)


def power_log(action):
    """start or stop, without waiting and without looking at the result."""
    if (UNIT_DIR / LOG_UNIT).exists():
        systemctl(action, "--no-block", LOG_UNIT, check=False)


def installed_units():
    return [unit for unit in NEW_UNITS if (UNIT_DIR / unit).exists()]


def quest_interface():
    return env_values(NEW_ETC / "teleop/runtime.env").get("HB_TELEOP_RUNTIME_HOST_INTERFACE", "wlan0")


def has_address(name):
    return bool(subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", name, "scope", "global"],
                               stdout=subprocess.PIPE, universal_newlines=True).stdout.strip())


def check_teleop(base):
    """Find a Quest problem while the running version is still up."""
    env = env_values(NEW_ETC / "teleop/runtime.env")
    python = env.get("HB_TELEOP_RUNTIME_PYTHON", "")
    if not os.access(python, os.X_OK):
        raise SwitchError("Quest Python is missing: %s" % (python or "HB_TELEOP_RUNTIME_PYTHON is not set"))
    if TESTING:
        return
    interface_name = quest_interface()
    if not has_address(interface_name):
        raise SwitchError("Quest needs an IPv4 address on %s; the running version was not touched" % interface_name)
    paths = "%s/teleop/src:%s/teleop/third_party/xr_teleoperate/teleop/televuer/src:%s" % (
        OLD, OLD, env.get("HB_TELEOP_RUNTIME_SDK_PYTHONPATH", ""))
    # Read-only home and no byte code: the Python env belongs to the original version.
    command = base + ["-p", "ProtectHome=read-only", "-p", "PrivateTmp=yes", "-E", "PYTHONDONTWRITEBYTECODE=1",
                      "-E", "MPLCONFIGDIR=/tmp", "-E", "PYTHONPATH=" + paths, python, "-c",
                      "import numpy, aiohttp, vuer, televuer, casadi, pinocchio, unitree_sdk2py"]
    if subprocess.run(command).returncode:
        raise SwitchError("Quest imports failed for the new version; the running version was not touched")


def install(refresh=False):
    """refresh: called by hb_new_full.sh, which restarts the changed units itself, also while the new version is selected."""
    if FLAG.exists() and not refresh:
        raise SwitchError("the new version is running; run 'hb-switch old' first")
    if not (NEW / "integration/systemd").is_dir():
        raise SwitchError("%s is missing; copy the code first" % NEW)
    iface = interface()
    no_quest = teleop_missing()
    units = {new: render(old, (NEW / ("teleop" if old in TELEOP else "integration") / "systemd" /
                               (old + ".service.in")).read_text(encoding="utf-8"), iface)
             for old, new in UNITS.items() if not (no_quest and old in TELEOP)}
    install_etc()
    user = pwd.getpwnam(RUN_USER)
    for path in (RUNS_NEW, RUNS_NEW / "runs"):
        path.mkdir(exist_ok=True)
        os.chown(str(path), user.pw_uid, user.pw_gid)
    if no_quest:
        for unit in TELEOP_UNITS:
            if (UNIT_DIR / unit).exists():
                (UNIT_DIR / unit).unlink()
        say("Quest is NOT installed in the new version: " + no_quest)
    else:
        install_teleop()
    for name, text in units.items():
        write(UNIT_DIR / (name + ".service"), text)
    install_power_log(iface)
    systemctl("daemon-reload")
    if not TESTING:     # a root-owned copy: sudo must not run a file that the robot user can edit
        temporary = str(COMMAND) + ".tmp"
        shutil.copyfile(str(Path(__file__).resolve()), temporary)
        os.chmod(temporary, 0o755)
        os.replace(temporary, str(COMMAND))
    say("installed; nothing was started. Next: hb-switch check")


def uninstall():
    if FLAG.exists():
        raise SwitchError("the new version is running; run 'hb-switch old' first")
    boot_off()
    power_log("stop")
    for unit in NEW_UNITS + [LOG_UNIT]:
        path = UNIT_DIR / unit
        if path.exists():
            path.unlink()
    shutil.rmtree(str(UNIT_DIR / VOICE_DROP_IN), ignore_errors=True)
    systemctl("daemon-reload")
    say("units removed; %s and %s are kept" % (NEW, NEW_ETC))


def runner(nice=0):
    """Runs a command as the services of the new version see the robot."""
    return SYSTEMD_RUN + (["-p", "Nice=%d" % nice] if nice else []) + [
        "--wait", "--pipe", "--quiet", "--collect", "-p", "User=" + RUN_USER,
        "-p", "SupplementaryGroups=audio", "-p", "BindPaths=%s:%s" % (NEW, OLD),
        "-p", "BindReadOnlyPaths=%s:%s" % (NEW_ETC, OLD_ETC), "-p", "EnvironmentFile=%s/stack.env" % NEW_ETC,
        "-E", "HB_HIGH_UNIT=%s.service" % UNITS["hb_high_level"], "-E", "HB_ROOT=" + str(OLD)]


def check():
    """The new tree's own checks, seen through the same redirect as its services. Sends no motor command."""
    quest = any((UNIT_DIR / unit).exists() for unit in TELEOP_UNITS)
    for unit in NEW_UNITS:
        if (quest or unit not in TELEOP_UNITS) and not (UNIT_DIR / unit).exists():
            raise SwitchError("%s is not installed; run 'hb-switch install'" % unit)
    base = runner()
    if quest:
        check_teleop(base)
    if TESTING:
        return
    for script in (["preflight.sh", "all"], ["install_assistant.sh", "check"]):
        if subprocess.run(base + ["/bin/bash", str(OLD / "integration/scripts" / script[0])] + script[1:]).returncode:
            raise SwitchError("%s failed for the new version; the running version was not touched" % script[0])
    say("check OK")


# -------------------------------------------------------------------- switch


def block_old():
    """Runtime-only drop-ins: they add a condition to the original units and vanish on reboot."""
    for unit in OLD_UNITS:
        if unit.endswith(".service") and show(unit, "LoadState") == "loaded":
            folder = RUN_UNIT_DIR / (unit + ".d")
            folder.mkdir(parents=True, exist_ok=True)
            write(folder / GUARD, "[Unit]\nConditionPathExists=!%s\n" % FLAG)
    systemctl("daemon-reload")
    FLAG.touch()


def unblock_old():
    for unit in OLD_UNITS:
        folder = RUN_UNIT_DIR / (unit + ".d")
        if (folder / GUARD).exists():
            (folder / GUARD).unlink()
            if not any(folder.iterdir()):
                folder.rmdir()
    if FLAG.exists():
        FLAG.unlink()
    systemctl("daemon-reload")


def stop(units):
    present = [unit for unit in units if show(unit, "LoadState") == "loaded"]
    if present:
        systemctl("stop", *present)
    alive = [unit for unit in present if running(unit)]
    if alive:
        raise SwitchError("still running: " + " ".join(alive))
    wait(lambda: not controllers(), 15, "a run_r1 process is still alive (PID %s); starting another controller "
         "would give the motors two owners" % ", ".join(map(str, controllers())))


def qwen_ready():
    try:
        with urllib.request.urlopen(QWEN_HEALTH, timeout=2) as reply:
            return reply.status == 200
    except OSError:
        return False


def limit_gpu():
    """Lower the GPU clock limit for the new version only; the value of the original version is kept in /run."""
    try:
        found = int(GPU_MAX.read_text())
        if not GPU_SAVED.exists():
            GPU_SAVED.write_text("%d\n" % found)
        if found > GPU_LIMIT_HZ:
            GPU_MAX.write_text("%d\n" % GPU_LIMIT_HZ)
        if int(GPU_MAX.read_text()) > GPU_LIMIT_HZ:
            raise OSError("the kernel did not take it")
    except (OSError, ValueError) as error:
        raise SwitchError("cannot limit the GPU clock (%s): %s" % (GPU_MAX, error))


def restore_gpu():
    """Give the original version its GPU clock back. Never in the way of starting it."""
    if not GPU_SAVED.exists():
        return
    try:
        GPU_MAX.write_text(GPU_SAVED.read_text())
        GPU_SAVED.unlink()
    except OSError as error:
        say("the GPU clock limit stays until the next reboot: %s" % error)


def start_new():
    """Quest is held to the same rule as the other units: if it does not stay up, the switch is undone."""
    units = installed_units()
    since = time.monotonic()
    for unit in units:
        systemctl("start", unit)
        if not running(unit):
            raise SwitchError("%s did not start; see: journalctl -u %s" % (unit, unit))
        if unit.startswith("hbnew_high_level"):
            wait(lambda: disarmed(since), 10 if TESTING else 60, "the new controller does not report DISARMED")
        elif unit.startswith("hbnew_qwen"):
            wait(qwen_ready, 120, "the vision model does not answer; see: journalctl -u hbnew_qwen")
    before = {unit: show(unit, "MainPID") for unit in units}
    time.sleep(1 if TESTING else 8)     # longer than every RestartSec=: a restart loop shows as a new PID
    bad = [unit for unit in units if show(unit, "ActiveState") != "active" or show(unit, "MainPID") != before[unit]]
    if bad:
        raise SwitchError("does not stay up: " + " ".join(bad))


def start_old():
    """Stop the new version, then start exactly the original units that ran before the switch."""
    power_log("stop")
    stop(NEW_UNITS)
    restore_gpu()
    unblock_old()
    units = SAVED.read_text().split() if SAVED.exists() else ["hb-stack.target"]
    since = time.monotonic()
    systemctl("start", *units)
    wait(lambda: disarmed(since), 90, "the original controller does not report DISARMED; see: journalctl -u hb_high_level")
    down = [unit for unit in units if not running(unit)]
    if down:
        raise SwitchError("the original version runs, but these units are down: " + " ".join(down))
    if SAVED.exists():
        SAVED.unlink()


def to_new():
    if FLAG.exists():
        raise SwitchError("already on the new version; see 'hb-switch status'")
    require_disarmed()
    check()
    active = [unit for unit in OLD_UNITS if running(unit)]
    if controllers() and "hb_high_level.service" not in active:
        raise SwitchError("a run_r1 runs outside hb_high_level; stop it first")
    require_disarmed()                  # the checks take a while
    SAVED.write_text("\n".join(active or ["hb-stack.target"]) + "\n")
    try:
        block_old()
        stop(OLD_UNITS)
        limit_gpu()
        power_log("start")      # first, so that it also sees the models load
        start_new()
    except (SwitchError, OSError, KeyboardInterrupt) as error:
        say("new version failed: %s" % (error or "interrupted"))
        if controllers() and not disarmed():
            raise SwitchError("the controller does not report DISARMED, so it was left alone. When it is safe: "
                              "hb-switch old --operator-ready")
        for name in (signal.SIGINT, signal.SIGTERM):
            signal.signal(name, signal.SIG_IGN)     # the way back must finish
        say("going back to the original version")
        start_old()
        raise SwitchError("the original version runs again")
    quest = "on" if set(TELEOP_UNITS) <= set(installed_units()) else "off (not installed)"
    after = "new" if (UNIT_DIR / BOOT_UNIT).exists() else "original"
    say("the NEW version runs, DISARMED. Quest is %s. The next boot selects the %s version" % (quest, after))


def to_old():
    if not FLAG.exists():
        raise SwitchError("the original version is already selected")
    require_disarmed()
    start_old()
    say("the ORIGINAL version runs, DISARMED")


def boot_on():
    missing = [unit for unit in NEW_UNITS if unit not in TELEOP_UNITS and not (UNIT_DIR / unit).exists()]
    if missing:
        raise SwitchError("%s is not installed; run 'hb-switch install'" % missing[0])
    # Type=simple: the boot does not wait for the switch. After=: the original units are up, so the way back is complete.
    write(UNIT_DIR / BOOT_UNIT, """[Unit]
Description=[HB_new] Select the new version once after boot
After=%s

[Service]
Type=simple
ExecStart=%s boot
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
""" % (" ".join(OLD_UNITS), COMMAND))
    systemctl("daemon-reload")
    systemctl("enable", BOOT_UNIT)
    say("every boot now ends in the NEW version. Keep the robot supported at every boot and do not arm it before the switch")


def boot_off():
    if (UNIT_DIR / BOOT_UNIT).exists():
        systemctl("disable", BOOT_UNIT)
        (UNIT_DIR / BOOT_UNIT).unlink()
        systemctl("daemon-reload")
    say("every boot stays on the original version")


def boot():
    """Run by hbnew_boot.service. Any problem leaves the original version running."""
    if BOOT_DONE.exists():
        raise SwitchError("already done in this boot; use 'hb-switch new'")
    BOOT_DONE.touch()
    if FLAG.exists():
        return
    wait(disarmed, 180, "the original controller does not report DISARMED; it stays selected")
    if not TESTING and any((UNIT_DIR / unit).exists() for unit in TELEOP_UNITS):
        name = quest_interface()        # Wi-Fi comes up late
        wait(lambda: has_address(name), 60, "no IPv4 address on %s, which Quest needs; the original stays" % name)
    to_new()


def status():
    say("selected: %s" % ("NEW " + str(NEW) if FLAG.exists() else "ORIGINAL " + str(OLD)))
    say("after a boot: %s" % ("NEW" if (UNIT_DIR / BOOT_UNIT).exists() else "ORIGINAL"))
    try:
        say("GPU clock limit: %d MHz" % (int(GPU_MAX.read_text()) // 1000000))
    except (OSError, ValueError):
        say("GPU clock limit: unknown")
    say("controller PIDs: %s, %s" % (controllers() or "none", "DISARMED" if disarmed() else "not confirmed DISARMED"))
    for unit in OLD_UNITS + NEW_UNITS + [LOG_UNIT]:
        if show(unit, "LoadState") == "loaded":
            print("  %-32s %s" % (unit, show(unit, "ActiveState")))
    if len(controllers()) > 1:
        raise SwitchError("more than one run_r1 is alive: press the E-stop and stop one")


def main():
    parser = argparse.ArgumentParser(description="Run HB or HB_new, one at a time")
    parser.add_argument("command", choices=["install", "check", "new", "old", "status", "boot-on", "boot-off", "boot",
                                            "uninstall"])
    parser.add_argument("--operator-ready", action="store_true",
                        help="the robot is supported and someone holds the E-stop")
    args = parser.parse_args()
    try:
        if args.command != "status" and os.geteuid() and not TESTING:
            raise SwitchError("%s needs sudo" % args.command)
        if args.command in ("install", "new", "old", "boot-on") and not args.operator_ready:
            raise SwitchError("%s needs --operator-ready: robot supported, clear area, someone at the E-stop"
                              % args.command)
        if args.command == "status":
            status()
            return 0
        with open(str(RUN / "hb_switch.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SwitchError("another hb-switch is running")
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, interrupted)
            {"install": install, "check": check, "new": to_new, "old": to_old, "uninstall": uninstall,
             "boot-on": boot_on, "boot-off": boot_off, "boot": boot}[args.command]()
    except SwitchError as error:
        print("hb-switch: ERROR: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
