#!/usr/bin/env bash
# Opens the robot UI full-screen in Chromium once the daemon answers.
# Started from the desktop session's autostart (see install.sh).
set -Euo pipefail

URL="${STC_ROBOT_URL:-http://127.0.0.1:8000}"

for _ in $(seq 1 60); do
  curl -fsS -o /dev/null "${URL}/api/robot/config" && break
  sleep 1
done

BROWSER="$(command -v chromium || command -v chromium-browser)"
PROFILE="${HOME}/.cache/stc-robot-kiosk"
# Under cage (appliance.sh) there is no X server: talk Wayland directly.
PLATFORM=()
[ -n "${WAYLAND_DISPLAY:-}" ] && PLATFORM=(--ozone-platform=wayland)

# One kiosk at a time, even if the autostart fires twice.
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/stc-robot-kiosk.lock"
flock -n 9 || exit 0

# Relaunch Chromium whenever it exits (crash, or deploy/update.sh reloading the UI).
while true; do
  # Clear the "Chromium didn't shut down correctly" flag after power cuts.
  sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"Crashed"/"exit_type":"Normal"/' \
    "${PROFILE}/Default/Preferences" 2>/dev/null || true

  # --disable-features SideBySide/SplitView/TouchDrag*: a finger dragging a poster to the
  #   screen edge opened it beside the page (split view) and left the kiosk split in two.
  # --autoplay-policy: the agent must speak without a tap first.
  # --use-fake-ui-for-media-stream: auto-allows the microphone prompt for this local page.
  # --password-store=basic: with auto-login the keyring is locked, and Chromium would
  #   otherwise pop an "Unlock Keyring" password prompt over the kiosk at every boot.
  "${BROWSER}" \
    --user-data-dir="${PROFILE}" \
    "${PLATFORM[@]}" \
    --kiosk "${URL}/?kiosk" \
    --noerrdialogs \
    --password-store=basic \
    --disable-infobars \
    --disable-session-crashed-bubble \
    --disable-features=Translate,TranslateUI,SideBySide,SplitView,TouchDragAndContextMenu,TouchDragOnShortPress \
    --overscroll-history-navigation=0 \
    --disable-pinch \
    --check-for-update-interval=31536000 \
    --autoplay-policy=no-user-gesture-required \
    --use-fake-ui-for-media-stream || true
  sleep 2
done
