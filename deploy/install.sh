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
  curl git nodejs npm "${CHROMIUM_PKG}"
sudo usermod -aG video,audio,dialout "${USER_NAME}"  # dialout: ESP32 base on /dev/ttyACM0

echo "== Python daemon"
# --system-site-packages so the apt picamera2 build is importable.
python3 -m venv --system-site-packages "${ROOT}/daemon/.venv"
"${ROOT}/daemon/.venv/bin/pip" install -q --upgrade pip
"${ROOT}/daemon/.venv/bin/pip" install -q -e "${ROOT}/daemon[vision]"
bash "${ROOT}/scripts/download-models.sh"

echo "== Config"
if [ ! -f "${ROOT}/config.toml" ]; then
  cp "${ROOT}/config.example.toml" "${ROOT}/config.toml"
  echo "Created config.toml: set stc_link.robot_token before use."
fi
chmod 600 "${ROOT}/config.toml"
# Optional: STC_ROBOT_TOKEN=rbt_... bash deploy/install.sh fills the robot token in.
if [ -n "${STC_ROBOT_TOKEN:-}" ]; then
  if [[ "${STC_ROBOT_TOKEN}" =~ ^rbt_[0-9a-fA-F]{64}$ ]]; then
    if grep -q '^robot_token = ' "${ROOT}/config.toml"; then
      sed -i "s|^robot_token = \".*\"|robot_token = \"${STC_ROBOT_TOKEN}\"|" "${ROOT}/config.toml"
    else
      # config.toml from before phase 2: add the key under [stc_link].
      sed -i "s|^\[stc_link\]$|[stc_link]\nrobot_token = \"${STC_ROBOT_TOKEN}\"|" "${ROOT}/config.toml"
    fi
    echo "robot_token set in config.toml"
  else
    echo "STC_ROBOT_TOKEN does not look like a robot token (rbt_ + 64 hex); set it in config.toml by hand." >&2
  fi
fi
# Old fallback: STC_KIOSK_TOKEN=... fills the kiosk token in (used only without a robot token).
if [ -n "${STC_KIOSK_TOKEN:-}" ]; then
  TOKEN="${STC_KIOSK_TOKEN##*/kiosk/}"   # accepts the full kiosk URL too
  if [[ "${TOKEN}" =~ ^[A-Za-z0-9._-]+$ ]]; then
    sed -i "s|^kiosk_token = \".*\"|kiosk_token = \"${TOKEN}\"|" "${ROOT}/config.toml"
    echo "kiosk_token set in config.toml"
  else
    echo "STC_KIOSK_TOKEN does not look like a kiosk token; set it in config.toml by hand." >&2
  fi
fi
mkdir -p "${HOME}/stc-robot-media"

echo "== UI"
# Vite 6 builds on the Node 18 that ships with Bookworm.
bash "${ROOT}/deploy/build-ui.sh"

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

echo "== Power button / shutdown"
# The screen's settings menu and the power button shut the Pi down through the daemon.
# Allow exactly these two commands without a password, nothing else.
SUDOERS_POWER=/etc/sudoers.d/stc-robot-power
echo "${USER_NAME} ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot" \
  | sudo tee "${SUDOERS_POWER}" >/dev/null
sudo chmod 440 "${SUDOERS_POWER}"
sudo visudo -cf "${SUDOERS_POWER}" >/dev/null
# GPIO26 (header pin 37) goes HIGH once the Pi has fully halted; the ESP32 watches it and
# only then opens the self-holding main relay (firmware: PIN_PI_HALTED).
BOOT_CONFIG=/boot/firmware/config.txt
if [ -f "${BOOT_CONFIG}" ] && ! grep -q '^dtoverlay=gpio-poweroff' "${BOOT_CONFIG}"; then
  printf '\n# STC robot: tell the ESP32 when it is safe to cut the power (GPIO26 high = halted)\ndtoverlay=gpio-poweroff,gpiopin=26\n' \
    | sudo tee -a "${BOOT_CONFIG}" >/dev/null
  echo "gpio-poweroff enabled on GPIO26 (takes effect after a reboot)"
fi

echo "== Wi-Fi from the touch screen"
# Lets the daemon (running as this user, outside a desktop session) manage Wi-Fi through
# NetworkManager. Scoped to NetworkManager actions and this one user.
sudo tee /etc/polkit-1/rules.d/50-stc-robot-network.rules >/dev/null <<RULES
polkit.addRule(function(action, subject) {
  if (action.id.indexOf("org.freedesktop.NetworkManager.") === 0 && subject.user === "${USER_NAME}") {
    return polkit.Result.YES;
  }
});
RULES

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
echo "  1. Edit ${ROOT}/config.toml and set stc_link.robot_token (unless STC_ROBOT_TOKEN was given)"
echo "  2. sudo systemctl restart stc-robot && reboot"
echo "  Logs: journalctl -u stc-robot -f"
