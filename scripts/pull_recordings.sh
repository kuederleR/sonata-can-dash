#!/usr/bin/env bash
# Pull completed recording segments from the Jetson to this machine (run at home on LAN).
set -euo pipefail

JETSON_HOST="${JETSON_HOST:?Set JETSON_HOST to the Jetson hostname or IP}"
REMOTE_USER="${REMOTE_USER:-jetson}"
REMOTE_DIR="${REMOTE_DIR:-/mnt/ssd/sonata/recordings}"
LOCAL_DIR="${LOCAL_DIR:-./recordings-from-jetson}"

mkdir -p "$LOCAL_DIR"

rsync -a --partial --progress \
  --exclude='**/RECORDING' \
  "${REMOTE_USER}@${JETSON_HOST}:${REMOTE_DIR}/" \
  "${LOCAL_DIR}/"

echo "Pulled recordings to ${LOCAL_DIR}"