#!/usr/bin/env bash
# Run one trial with loopback as the only network interface and a private /run.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exec unshare -rnm --kill-child --pid --fork --mount-proc bash -c '
  ip link set lo up
  ip link set lo multicast on
  ip route add 224.0.0.0/4 dev lo
  mount -t tmpfs tmpfs /run
  mkdir -p /run/hb /run/hb-approach
  export HB_SIM_NETNS=1 PYTHONDONTWRITEBYTECODE=1
  exec "$0" "$@"' "${PYTHON:-python3}" "$here/trial.py" "$@"
