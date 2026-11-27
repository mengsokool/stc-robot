#!/usr/bin/env bash
# Renders deploy/boot/logo.html to deploy/boot/prim/logo.png (transparent background)
# with headless Chromium. Needs the UI's node_modules (for the font): run after build-ui.sh.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BROWSER="$(command -v chromium || command -v chromium-browser)"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
"${BROWSER}" --headless=new --disable-gpu --hide-scrollbars --user-data-dir="${TMP}" \
  --default-background-color=00000000 --window-size=800,640 --virtual-time-budget=3000 \
  --screenshot="${HERE}/prim/logo.png" "file://${HERE}/logo.html" 2>/dev/null
echo "wrote ${HERE}/prim/logo.png"
