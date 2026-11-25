#!/usr/bin/env bash
# Installs the robot on Raspberry Pi OS (Bookworm, desktop, 64-bit) on a Pi 5.
# Run as the desktop user (not root) from the repo root:  bash deploy/install.sh
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USER_NAME="$(id -un)"

if [ "$(id -u)" -eq 0 ]; then
  echo "Run as the desktop user, not root (sudo is used where needed)." >&2
  exit 1
fi

echo "== System packages"
sudo apt-get update -qq
CHROMIUM_PKG="chromium"
apt-cache show chromium >/dev/null 2>&1 || CHROMIUM_PKG="chromium-browser"
sudo apt-get install -y -qq python3-venv python3-picamera2 fonts-noto-core fonts-noto-ui-core \
  curl "${CHROMIUM_PKG}"
sudo usermod -aG video,audio "${USER_NAME}"

echo "== Python daemon"
# --system-site-packages so the apt picamera2 build is importable.
python3 -m venv --system-site-packages "${ROOT}/daemon/.venv"
"${ROOT}/daemon/.venv/bin/pip" install -q --upgrade pip
"${ROOT}/daemon/.venv/bin/pip" install -q -e "${ROOT}/daemon[vision]"
bash "${ROOT}/scripts/download-models.sh"

echo "== Config"
if [ ! -f "${ROOT}/config.toml" ]; then
  cp "${ROOT}/config.example.toml" "${ROOT}/config.toml"
  echo "Created config.toml: set stc_link.kiosk_token before use."
fi
chmod 600 "${ROOT}/config.toml"
mkdir -p "${HOME}/stc-robot-media"

echo "== UI"
if [ ! -f "${ROOT}/ui/dist/index.html" ]; then
  if command -v node >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 20 ]; then
    (cd "${ROOT}/ui" && npx --yes pnpm@10.19.0 install --frozen-lockfile && npx --yes pnpm@10.19.0 build)
  else
    echo "ui/dist is missing and Node 20+ is not installed." >&2
    echo "Build on your PC (cd ui && pnpm install && pnpm build) and copy ui/dist to the Pi." >&2
    exit 1
  fi
fi

echo "== Daemon service"
sudo tee /etc/systemd/system/stc-robot.service >/dev/null <<UNIT
[Unit]
Description=STC Robot daemon (signage, presence, live agent bridge)
After=network-online.target
Wants=network-online.target

[Service]
User=${USER_NAME}
WorkingDirectory=${ROOT}
ExecStart=${ROOT}/daemon/.venv/bin/python -m stc_robot --config ${ROOT}/config.toml
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now stc-robot.service

echo "== Kiosk autostart"
chmod +x "${ROOT}/deploy/kiosk.sh"
# labwc is the default compositor on current Bookworm images; wayfire on older ones.
mkdir -p "${HOME}/.config/labwc"
AUTOSTART="${HOME}/.config/labwc/autostart"
touch "${AUTOSTART}"
grep -q "stc-robot/deploy/kiosk.sh\|${ROOT}/deploy/kiosk.sh" "${AUTOSTART}" \
  || echo "${ROOT}/deploy/kiosk.sh &" >> "${AUTOSTART}"
if [ -f "${HOME}/.config/wayfire.ini" ] && ! grep -q "kiosk.sh" "${HOME}/.config/wayfire.ini"; then
  printf '\n[autostart]\nstc_robot = %s/deploy/kiosk.sh\n' "${ROOT}" >> "${HOME}/.config/wayfire.ini"
fi

# Keep the screen on.
if command -v raspi-config >/dev/null; then
  sudo raspi-config nonint do_blanking 1 || true
fi

echo
echo "Done. Next:"
echo "  1. Edit ${ROOT}/config.toml and set stc_link.kiosk_token"
echo "  2. sudo systemctl restart stc-robot && reboot"
echo "  Logs: journalctl -u stc-robot -f"
