#!/usr/bin/env bash
# Cập nhật toàn bộ bản mới (HB_new) trên robot, gồm cả bộ điều khiển động cơ: robot phải DISARMED và đang được đỡ.
#   ./hb_new_full.sh [--dry-run] [--old-ok] [--operator-ready]        Xem docs/deploy.md
HB_DEPLOY_NAME=./hb_new_full.sh exec bash "$(dirname "${BASH_SOURCE[0]}")/integration/scripts/hb_deploy.sh" full "$@"
