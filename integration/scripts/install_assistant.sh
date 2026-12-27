#!/usr/bin/env bash
# Voice assistant tasks on HB's own services: find + face + approach + re-find, camera consent gate.
#   bash install_assistant.sh prepare                      # as unitree, once: HB/assistant/.venv
#   bash install_assistant.sh pin                          # as unitree: pin vision/look-at config to HB's walk_policy
#   bash install_assistant.sh check                        # as unitree: files, envs, vision models, policy pin, owner, voice hook
#   bash install_assistant.sh check-code                   # check without loading a model: light enough for a standing robot
#   sudo bash install_assistant.sh enable --operator-ready  # DISARMED + supported: render config, start
#   sudo bash install_assistant.sh disable                 # DISARMED: back to hb_local_approach / object_search voice
# Self-contained: everything runs from /home/unitree/HB (code, venv, vision models) plus HB's own services; it does not
# use /home/unitree/r1_assistant and refuses to enable while that experimental stack is active.
# enable: hb_high_level accepts nonzero approach commands (R1_APPROACH_PORT/ALLOW_NONZERO in stack.env),
# hb_local_approach is stopped (same camera/instance locks), hb_voice loads assistant/overlay (run_voice.sh).
# Code comes from VLA (scripts/interaction/export_r1_assistant_hb.py); do not edit assistant/ here.
set -euo pipefail
HB_ROOT="${HB_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
APP="$HB_ROOT/assistant"
ETC=/etc/hb/assistant
MARKER=/etc/hb/assistant_enabled
STACK_ENV=/etc/hb/stack.env
TMPFILES=/etc/tmpfiles.d/hb-approach.conf
VENV="$APP/.venv"
APPROACH_PYTHON="${APPROACH_PYTHON:-$VENV/bin/python}"
RUN_USER="${RUN_USER:-unitree}"
die() { echo "install_assistant: $*" >&2; exit 1; }
need_root() {    # only enable and disable, which change the original's units
    [[ "$(readlink -f "${BASH_SOURCE[0]}")" != /home/unitree/HB_new/* ]] || die "$1 would change the original version; use hb-switch"
    [[ "$EUID" -eq 0 ]] || die "$1 requires sudo"
}
disarmed() {
    grep -qx 'high_armed=0' /run/hb/status.env 2>/dev/null || die "owner must be DISARMED and the robot supported per SOP"
}

as_run_user() {  # the services run as this user; its ~/.local holds unitree_sdk2py, which root does not see
    if [[ "$EUID" -eq 0 ]]; then
        runuser -u "$RUN_USER" -- env "HOME=$(getent passwd "$RUN_USER" | cut -d: -f6)" "$@"
    else
        "$@"
    fi
}

render_agent_unit() {
    sed "s|@HB_ROOT@|$HB_ROOT|g" "$HB_ROOT/integration/systemd/r1-p5-agent.service.in"
}

verify_vision_models() {  # Qwen finds and confirms, YOLO proposes, DuplexTurn ends a hands-free turn
    (cd "$APP/models" && sha256sum --quiet -c "$APP/config/models.sha256") \
        || die "put the files of assistant/config/models.sha256 in $APP/models (docs/assistant.md 4.2)"
    "$APP/models/qwen/llama-server" --version >/dev/null 2>&1 \
        || die "$APP/models/qwen/llama-server missing or not built for this robot (docs/assistant.md 4.2)"
}

wait_qwen() {  # the model takes a while to load; without it every search fails
    local try
    for try in $(seq "${1:-90}"); do
        curl -sf --max-time 2 http://127.0.0.1:23482/health >/dev/null && return 0
        sleep 1
    done
    die "hb_qwen does not answer; see: journalctl -u hb_qwen"
}

# The vision/look-at pipeline refuses a policy that differs from the one it was pinned to. HB's selected walk_policy
# (controller/config/locomotion.yaml) can change with any ./hb_new_full.sh, so pin to whatever this robot's HB selects.
pin_policy() {  # pin_policy [--verify]
    python3 - "$HB_ROOT" "$APP/app" "${1:-}" <<'PY'
import hashlib, json, os, sys
from pathlib import Path
hb, app, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]

def values(path):
    out = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.split("#", 1)[0].partition(":")
        if sep:
            out[key.strip()] = value.strip().strip("\"'")
    return out

selected = values(hb / "controller/config/locomotion.yaml")["walk_policy"]
bundle = hb / "controller/policies/locomotion" / selected
meta = values(bundle / "policy.yaml")
digest = hashlib.sha256((bundle / "policy.onnx").read_bytes()).hexdigest()
if digest != meta.get("sha256") or not meta.get("contract"):
    sys.exit("walk policy %s: policy.onnx hash/contract do not match its policy.yaml" % selected)
pin = {"policy_bundle": selected, "policy_contract": meta["contract"], "policy_sha256": digest}
stale = []
for name in ("experiments/r1_target_control/config.json", "agent/target_control/config.json"):
    path = app / name
    config = json.loads(path.read_text())
    if any(config.get(k) != v for k, v in pin.items()):
        stale.append(name)
        if mode != "--verify":
            config.update(pin)
            tmp = path.with_suffix(".json.tmp")
            with open(tmp, "w") as handle:
                json.dump(config, handle, indent=2, ensure_ascii=False); handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
            os.replace(tmp, path)
if mode == "--verify" and stale:
    sys.exit("vision config pinned to a different walk policy than this HB selects (%s): run install_assistant.sh pin" % selected)
print("policy pin: %s%s" % (selected, " (updated)" if stale and mode != "--verify" else ""))
PY
}

prepare() {
    [[ "$EUID" -ne 0 ]] || die "run prepare as the robot user, not root"
    [[ -f "$APP/EXPORT.json" ]] || die "assistant/ bundle missing; run ./hb_new.sh on the workstation first"
    if [[ ! -x "$VENV/bin/python" ]]; then
        # Jetson system packages (NumPy, OpenCV, TensorRT) are used on purpose; the system pip is not touched.
        python3 -m venv --system-site-packages "$VENV"
    fi
    "$VENV/bin/python" -c 'import numpy, cv2, tensorrt' || die "numpy/cv2/tensorrt not importable from $VENV"
    echo "prepare OK: $VENV"
}

check_models() {    # the model files, and that each one runs
    verify_vision_models
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$APP/app/experiments/r1_object_grounding/p4_search" "$HB_ROOT/object_search/.venv/bin/python" -c \
        'import sys, front_gate; front_gate.Yolo26Detector(sys.argv[1])._get_session()' "$APP/models/yolo26n/yolo.onnx" \
        || die "YOLO does not load in the object_search venv (onnxruntime); run install_object_search.sh as unitree"
    [[ -f "$APP/models/yolo26n/yolo.engine" ]] || echo "note: no yolo.engine, YOLO runs on the CPU (docs/side-by-side.md)" >&2
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HB_ROOT/voice" "$HB_ROOT/voice/.venv/bin/python" -c \
        'import sys; from hb_voice.turn_judge import TurnJudge; assert TurnJudge(sys.argv[1]).complete(bytes(32000)) is not None' \
        "$APP/models/duplexturn-nano/duplexturn_nano_eou_int8.onnx" >/dev/null || die "the turn model does not run in the voice venv"
    HB_YOLOE_WORDS="$APP/models/yoloe26m" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HB_ROOT/voice" "$HB_ROOT/voice/.venv/bin/python" -c \
        'import sys; from hb_voice import local_look; look = local_look.worker(); ok = look is None or look.warm(60); look and look.close(); sys.exit(not ok)' \
        || die "the models in voice/models that count fingers and read numbers do not run in the voice venv"
}

check() {   # check [--code]
    [[ -f "$APP/EXPORT.json" && -f "$APP/bin/r1-assistant" ]] || die "assistant/ bundle missing; export it from VLA"
    [[ -x "$APPROACH_PYTHON" ]] || die "approach Python missing: $APPROACH_PYTHON (run: bash install_assistant.sh prepare)"
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$APP/app:$APP/app/experiments/r1_object_grounding/p6_robot_local" "$APPROACH_PYTHON" -c \
        'import cv2, numpy; from ai_modules.vision.feature_target import FeatureTarget' \
        || die "perception modules do not import with $APPROACH_PYTHON"
    for profile in "$APP/config/approach.json" "$ETC/approach.json"; do   # the second one is rewritten by enable
        [[ -r "$profile" ]] || continue
        PYTHONDONTWRITEBYTECODE=1 "$APPROACH_PYTHON" -c \
            'import sys, json; sys.path[:0] = sys.argv[2:]; import runtime; runtime.validate_config(json.load(open(sys.argv[1])))' \
            "$profile" "$APP/app" "$APP/app/experiments/r1_object_grounding/p6_robot_local" >/dev/null \
            || { [[ "$profile" == "$ETC/"* ]] && echo "WARNING: $profile is wrong, no walk begins until it is written again" >&2; } \
            || die "$profile is wrong"
    done
    pin_policy --verify || die "policy pin out of date"
    # The owner build must contain the approach receiver (HB develop controller has it; an old build does not).
    grep -aq R1_APPROACH_ALLOW_NONZERO "$HB_ROOT/controller/build/run_r1" 2>/dev/null \
        || die "controller/build/run_r1 lacks the approach receiver; run ./hb_new_full.sh on the workstation"
    # Search moves the head/arms on run_r1's own assist port; Quest keeps teleop_udp_port (no shared sender).
    grep -aq assist_udp_port "$HB_ROOT/controller/build/run_r1" 2>/dev/null \
        || die "controller/build/run_r1 lacks the search arm/head port (assist_udp_port); run ./hb_new_full.sh on the workstation"
    python3 - "$HB_ROOT" <<'PY' || die "search agent port does not match controller assist_udp_port"
import json, sys
from pathlib import Path
hb = Path(sys.argv[1])
cfg = {}
for line in (hb / "controller/config/gestures.yaml").read_text().splitlines():
    key, sep, value = line.split("#", 1)[0].partition(":")
    if sep: cfg[key.strip()] = value.strip()
assert cfg.get("assist_enabled") == "true", "assist_enabled is not true in controller/config/gestures.yaml"
port = int(cfg.get("assist_udp_port", "5561"))
for name in ("assistant/app/agent/target_control/config.json", "assistant/app/experiments/r1_target_control/config.json"):
    got = json.loads((hb / name).read_text())["udp_port"]
    assert got == port, "%s udp_port=%s, controller assist_udp_port=%s" % (name, got, port)
PY
    # r1-p5-agent runs with the system Python: the DDS SDK for encoders and camera, numpy for the arm correction.
    (cd "$APP/app/agent" && as_run_user env PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -c \
        'import robot_agent, vision_geometry, unitree_sdk2py.core.channel, unitree_sdk2py.go2.video.video_client') \
        || die "/usr/bin/python3 cannot import what r1-p5-agent needs (numpy, unitree_sdk2py)"
    [[ -x "$HB_ROOT/object_search/.venv/bin/python" ]] || die "object_search venv missing (search uses it); run install_object_search.sh"
    [[ -x "$HB_ROOT/voice/.venv/bin/python" ]] || die "voice venv missing"
    [[ "${1:-}" == --code ]] || check_models
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HB_ROOT/voice" "$HB_ROOT/voice/.venv/bin/python" -c \
        'from hb_voice.local_talk import LocalTalk; LocalTalk()' >/dev/null || die "KB002 or a file in voice/config/events does not load"
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$APP/runtime:$APP/app" "$APPROACH_PYTHON" -c \
        'import r1_assistant.service, r1_assistant.backends; from r1_assistant.config import load; load("'"$APP"'/config/robot.json")' \
        || die "assistant runtime does not import"
    PYTHONDONTWRITEBYTECODE=1 R1_ASSISTANT_VOICE=1 R1_P5_VOICE_ENABLED=0 \
        PYTHONPATH="$APP/overlay:$APP/runtime:$HB_ROOT/voice" "$HB_ROOT/voice/.venv/bin/python" -c \
        "from hb_voice.vision_tools import VisionToolController; c=VisionToolController(network_interface='lo'); \
assert {'find_and_point','approach_object','cancel_task','task_status'} <= {t.name for t in c.tools}" \
        || die "voice extension check failed (on an interface mismatch: install both from the same folder with ./hb_new.sh)"
    echo "assistant check OK"
}

set_env() {  # set_env KEY VALUE in stack.env (mode 600 kept)
    if grep -q "^$1=" "$STACK_ENV"; then sed -i "s|^$1=.*|$1=$2|" "$STACK_ENV"; else echo "$1=$2" >> "$STACK_ENV"; fi
}

enable() {
    need_root enable
    [[ "${1:-}" == --operator-ready ]] || die "enable requires --operator-ready: supported robot, clear area, E-stop operator per SOP"
    disarmed
    if [[ -e /etc/r1-assistant/enabled || -e /etc/systemd/system/hb_voice.service.d/r1-assistant.conf ]] \
       || systemctl is-active --quiet hb_r1_assistant 2>/dev/null || systemctl is-enabled --quiet hb_r1_assistant 2>/dev/null; then
        die "the experimental r1_assistant stack is installed; run its rollback first (r1_assistant/releases/*/bin/r1-assistant rollback --activation \$(cat /etc/r1-assistant/enabled))"
    fi
    systemctl is-active --quiet r1-p5-agent || die "r1-p5-agent is not running: select search mode first (sudo bash $HB_ROOT/object_search/runtime/runtime_mode.sh search)"
    pin_policy
    check
    render_agent_unit > /etc/systemd/system/r1-p5-agent.service
    chmod 0644 /etc/systemd/system/r1-p5-agent.service
    install -d -m 0755 "$ETC" /home/unitree/hb_assistant/runs
    chown "$RUN_USER:$RUN_USER" /home/unitree/hb_assistant /home/unitree/hb_assistant/runs
    python3 - "$APP/config" "$ETC" <<'PY'
import json, os, sys
src, dst = sys.argv[1], sys.argv[2]
robot = json.load(open(os.path.join(src, "robot.json"))); robot["mode"] = "execute"
profile = json.load(open(os.path.join(src, "approach.json")))
profile["execute"] = profile["clear_corridor_confirmed"] = True
profile["planner"]["corridor"]["operator_confirmed"] = True
profile["gait_approach"]["execute_enabled"] = True
for name, value in (("robot.json", robot), ("approach.json", profile)):
    path = os.path.join(dst, name); tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False); handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
    os.replace(tmp, path)
PY
    install -m 0644 "$APP/config/adapter_argv.json" "$ETC/adapter_argv.json"
    systemctl is-enabled hb_local_approach >/dev/null 2>&1 && echo enabled > "$ETC/local_approach.state" || echo disabled > "$ETC/local_approach.state"
    [[ -f "$STACK_ENV.assistant.bak" ]] || cp -p "$STACK_ENV" "$STACK_ENV.assistant.bak"
    set_env R1_APPROACH_PORT 5573
    set_env R1_APPROACH_ALLOW_NONZERO 1
    sed -e "s|@HB_ROOT@|$HB_ROOT|g" -e "s|@RUN_USER@|$RUN_USER|g" -e "s|@APPROACH_PYTHON@|$APPROACH_PYTHON|g" \
        "$HB_ROOT/integration/systemd/hb_assistant.service.in" > /etc/systemd/system/hb_assistant.service
    sed -e "s|@HB_ROOT@|$HB_ROOT|g" -e "s|@RUN_USER@|$RUN_USER|g" \
        "$HB_ROOT/integration/systemd/hb_qwen.service.in" > /etc/systemd/system/hb_qwen.service
    chmod 0644 /etc/systemd/system/hb_assistant.service /etc/systemd/system/hb_qwen.service
    # hb_voice's sandbox (ProtectSystem=strict) only makes /run/hb-approach writable if it exists when hb_voice
    # starts. After a reboot hb_voice can start before hb_assistant creates it, leaving the camera lease read-only
    # ("Read-only file system: /run/hb-approach/camera.lock"). Create it at boot, before any service.
    printf 'd /run/hb-approach 0755 %s %s -\n' "$RUN_USER" "$RUN_USER" > "$TMPFILES"
    systemd-tmpfiles --create "$TMPFILES"
    install -d -m 0755 /etc/systemd/system/hb_voice.service.d
    printf '[Service]\n# Camera lease file shared with hb_assistant.\nReadWritePaths=-/run/hb-approach\n' \
        > /etc/systemd/system/hb_voice.service.d/assistant.conf
    systemctl disable --now hb_local_approach >/dev/null 2>&1 || true
    touch "$MARKER"
    sync
    systemctl daemon-reload
    systemctl restart hb_high_level
    systemctl restart r1-p5-agent       # the maintained agent; r1-p6-search requires it and restarts with it
    systemctl enable hb_qwen hb_assistant
    systemctl restart hb_qwen
    wait_qwen
    systemctl restart hb_assistant  # not enable --now: that leaves an old process running with the old code
    systemctl restart hb_voice
    sync
    echo "assistant enabled; arm with R2+A (walk) and give a voice command"
}

disable() {
    need_root disable
    disarmed
    rm -f "$MARKER"
    systemctl disable --now hb_assistant hb_qwen >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/hb_voice.service.d/assistant.conf "$TMPFILES"
    set_env R1_APPROACH_ALLOW_NONZERO 0
    if [[ "$(cat "$ETC/local_approach.state" 2>/dev/null)" == enabled ]]; then systemctl enable --now hb_local_approach || true; fi
    sync
    systemctl daemon-reload
    systemctl restart hb_high_level
    systemctl restart hb_voice
    sync
    echo "assistant disabled"
}

case "${1:-check}" in
    check) check ;;
    check-code) check --code ;;
    enable) shift; enable "$@" ;;
    disable) disable ;;
    prepare) prepare ;;
    pin) [[ "$EUID" -ne 0 ]] || die "run pin as the robot user, not root"; pin_policy ;;
    *) die "usage: install_assistant.sh prepare | pin | check | check-code | enable --operator-ready | disable" ;;
esac
