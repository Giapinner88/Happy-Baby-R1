#!/usr/bin/env bash
# Copy the committed code (and, on request, the model files) to /home/unitree/HB_new on the robot. Never writes to
# /home/unitree/HB, never builds, never touches a service. Run it on a machine with the full repository (train).
#   ROBOT=unitree@<ip> bash integration/scripts/copy_hb_new.sh [--dry-run]
#   ROBOT=unitree@<ip> MODELS=<dir laid out as in assistant/config/models.sha256> bash ... copy_hb_new.sh
# SSH_OPTS adds ssh options, for example a port.
set -euo pipefail
HB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROBOT="${ROBOT:?set ROBOT=unitree@<ip>}"
DEST=/home/unitree/HB_new       # fixed on purpose
SSH="ssh ${SSH_OPTS:-}"
DRY=()
case "${1:-}" in
    --dry-run) DRY=(--dry-run --itemize-changes) ;;
    "") ;;
    *) echo "usage: copy_hb_new.sh [--dry-run]" >&2; exit 2 ;;
esac
cd "$HB_ROOT"
[[ "$(git config core.sparseCheckout || true)" != true ]] || { echo "sparse checkout: run this on train" >&2; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "commit your changes first" >&2; exit 1; }
if [[ -n "${MODELS:-}" ]]; then
    (cd "$MODELS" && sha256sum --quiet -c "$HB_ROOT/assistant/config/models.sha256")
fi
$SSH "$ROBOT" '[ ! -L /home/unitree/HB_new ] && [ ! -e /run/hb_new_active ]' \
    || { echo "HB_new is running (hb-switch old first), is a link, or the robot is unreachable" >&2; exit 1; }
STAGE="$(mktemp -d /tmp/hb-new.XXXXXX)"
chmod 755 "$STAGE"      # rsync gives this mode to the folder on the robot
trap 'rm -rf -- "$STAGE"' EXIT
git archive HEAD hb hb_new_start hb_new_stop Makefile assistant controller integration object_search teleop voice voice_presets | tar -x -C "$STAGE"
git log -1 --format='%H %cI %s' > "$STAGE/COMMIT"
# Content comparison without mtimes, as in deploy_stack.sh. Whatever the robot builds or downloads stays.
rsync -rlpz --checksum --no-times --delete-delay "${DRY[@]}" -e "$SSH" \
    --exclude 'build/' --exclude '.venv/' --exclude '__pycache__/' --exclude 'logs/' \
    --exclude '/assistant/models/' --exclude '/tools/' --exclude '/object_search/data/runs/' \
    --exclude '/controller/thirdparty/onnxruntime/' --exclude '/controller/thirdparty/onnxruntime_aarch64/lib/libonnxruntime.so*' \
    "$STAGE/" "$ROBOT:$DEST/"
rsync -rlpz --checksum --no-times "${DRY[@]}" -e "$SSH" --include='libonnxruntime.so*' --exclude='*' \
    "$STAGE/controller/thirdparty/onnxruntime_aarch64/lib/" "$ROBOT:$DEST/controller/thirdparty/onnxruntime_aarch64/lib/"
if [[ -n "${MODELS:-}" ]]; then
    awk '{print $2}' assistant/config/models.sha256 |
        rsync -rL --partial --checksum "${DRY[@]}" -e "$SSH" --files-from=- "$MODELS/" "$ROBOT:$DEST/assistant/models/"
fi
echo "copied $(cut -c1-10 "$STAGE/COMMIT") to $ROBOT:$DEST ${1:-}"
