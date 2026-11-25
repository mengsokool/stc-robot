#!/usr/bin/env bash
# Pulls the latest code on the Pi and restarts everything.
# Run from the repo root as the desktop user:  bash deploy/update.sh
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

git pull --ff-only
"${ROOT}/daemon/.venv/bin/pip" install -q -e "${ROOT}/daemon[vision]"
bash "${ROOT}/scripts/download-models.sh"
bash "${ROOT}/deploy/build-ui.sh"

sudo systemctl restart stc-robot.service
# kiosk.sh relaunches Chromium when it exits, which also reloads the new UI.
pkill -f "stc-robot-kiosk" || true

echo "Updated to $(git log -1 --format='%h %s')"
