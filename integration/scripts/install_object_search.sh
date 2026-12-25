#!/usr/bin/env bash
# Prepare the canonical search runtime. Does not stop or restart motor owners.
set -euo pipefail
HB_ROOT="${HB_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
APP="$HB_ROOT/object_search"
[[ -f "$APP/manifest.json" ]] || { echo "object_search bundle missing" >&2; exit 1; }
[[ -f "$APP/experiments/r1_object_grounding/p6_onboard/requirements-py38.txt" ]] || exit 1
[[ -f "$HB_ROOT/assistant/app/agent/robot_agent.py" ]] || { echo "assistant/ missing (r1-p5-agent runs from it); run ./hb_new.sh on the workstation" >&2; exit 1; }
if [[ "$EUID" -ne 0 ]]; then
    if [[ ! -x "$APP/.venv/bin/python" ]]; then
        python3 -m venv "$APP/.venv"
    fi
    # Ubuntu 20.04 creates the venv with pip 20.0, which does not see the ARM build of onnxruntime 1.19.
    "$APP/.venv/bin/python" -m pip install --upgrade "pip>=23,<26"
    "$APP/.venv/bin/python" -m pip install -r "$APP/experiments/r1_object_grounding/p6_onboard/requirements-py38.txt"
else
    [[ -x "$APP/.venv/bin/python" ]] || { echo "Build the venv as unitree first" >&2; exit 1; }
fi
"$APP/.venv/bin/python" "$APP/experiments/r1_object_grounding/p6_onboard/preflight.py" --bundle-only
if [[ "${1:-}" != "--install-units" ]]; then
    echo "Runtime prepared. Pass --install-units to render services after reviewing existing drop-ins."
    exit 0
fi
# This changes the original version on the robot. HB_new uses hb-switch instead (docs/side-by-side.md).
[[ "$(readlink -f "${BASH_SOURCE[0]:-}")" != /home/unitree/HB_new/* ]] || { echo "--install-units would change the original version; use hb-switch" >&2; exit 2; }
[[ "$EUID" -eq 0 ]] || { echo "--install-units requires sudo" >&2; exit 1; }
if [[ -e /etc/systemd/system/r1-p6-search.service.d/body-turn.conf ]]; then
    echo "Legacy body-turn.conf overrides canonical ExecStart; move it aside after review." >&2
    exit 1
fi
for name in r1-p5-agent r1-p6-search; do
    sed "s|@HB_ROOT@|$HB_ROOT|g" "$HB_ROOT/integration/systemd/$name.service.in" \
        > "/etc/systemd/system/$name.service"
    chmod 0644 "/etc/systemd/system/$name.service"
done
install -d -m 0755 /etc/systemd/system/r1-p6-search.service.d
# Search no longer blocks Quest: r1-p5-agent uses run_r1's assist_udp_port, Quest teleop_udp_port.
rm -f /etc/systemd/system/hb_teleop_runtime.service.d/object-search-mode.conf
install -m 0644 "$APP/runtime/p6-search-mode.conf" /etc/systemd/system/r1-p6-search.service.d/object-search-mode.conf
systemctl daemon-reload
touch /etc/hb/object_search_enabled
echo "Units rendered. When DISARMED, enable search (Quest keeps working):"
echo "sudo bash $APP/runtime/runtime_mode.sh search  # quest = disable search"
