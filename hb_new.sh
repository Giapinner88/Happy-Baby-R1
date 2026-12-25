#!/usr/bin/env bash
# Cập nhật bản mới (HB_new) trên robot mà KHÔNG đụng bộ điều khiển động cơ: robot đang ARMED và đang đứng vẫn chạy được.
#   ./hb_new.sh [--dry-run] [--old-ok]        Xem docs/deploy.md
HB_DEPLOY_NAME=./hb_new.sh exec bash "$(dirname "${BASH_SOURCE[0]}")/integration/scripts/hb_deploy.sh" part "$@"

