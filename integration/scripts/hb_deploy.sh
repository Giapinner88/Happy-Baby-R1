#!/usr/bin/env bash
# Shared start of ./hb_new.sh and ./hb_new_full.sh, on Linux and in Git Bash on Windows: finds Python 3.9+ and the robot.
#   hb_deploy.sh part|full [options]     hb_deploy.sh find: only prints the robot's address
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$HERE" in
    /home/unitree/HB/*|/home/unitree/HB_new/*) echo "Lệnh này chạy từ máy có thư mục dự án, không chạy trên robot." >&2; exit 2 ;;
esac

if [[ "${1:-}" == find ]]; then
    # One round without questions: an address that asks for a password could be anybody's machine on this network.
    export HB_DEPLOY_INTERACTIVE_SSH=0 HB_ROBOT_SCAN_ONCE=1
    # shellcheck source=integration/scripts/find_robot.sh
    source "$HERE/find_robot.sh"
    find_robot >&2
    printf '%s\n' "$ROBOT"
    exit 0
fi

native() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi; }
for python in "${HB_DEPLOY_PYTHON:-}" python3 python "py -3"; do
    [[ -n "$python" ]] || continue
    # shellcheck disable=SC2086
    if $python -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
        if [[ -t 0 && -t 1 ]]; then export HB_DEPLOY_TTY=1; else export HB_DEPLOY_TTY=0; fi
        export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
        HB_DEPLOY_BASH="$(native "$BASH")"
        [[ -n "${HB_DEPLOY_SSH:-}" ]] || HB_DEPLOY_SSH="$(native "$(command -v ssh)")"
        export HB_DEPLOY_BASH HB_DEPLOY_SSH
        # shellcheck disable=SC2086
        exec $python "$(native "$HERE/hb_deploy.py")" "$@"
    fi
done
echo "Cần Python 3.9 trở lên trên máy này." >&2
exit 2
