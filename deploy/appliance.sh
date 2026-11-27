#!/usr/bin/env bash
# Turns the Pi into a robot appliance: no desktop, no Raspberry Pi logos or boot text.
# Power on -> black screen with the Prim logo -> the robot screen (Chromium in cage).
#
#   sudo bash deploy/appliance.sh            # appliance mode
#   sudo bash deploy/appliance.sh --desktop  # back to the normal Raspberry Pi desktop
#
# Run after deploy/install.sh. Takes effect after a reboot. Maintenance is over SSH.
# Nothing is uninstalled: --desktop brings the desktop back as it was.
set -Eeuo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo bash $0 $*" >&2
  exit 1
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USER_NAME="${SUDO_USER:-$(stat -c %U "${ROOT}")}"
BOOT=/boot/firmware
CMDLINE="${BOOT}/cmdline.txt"
CONFIG="${BOOT}/config.txt"
SERVICE=/etc/systemd/system/prim-kiosk.service
CEC_RULE=/etc/udev/rules.d/90-prim-no-cec-pointer.rules
QUIET_ARGS="quiet splash loglevel=3 logo.nologo vt.global_cursor_default=0 consoleblank=0 systemd.show_status=false rd.systemd.show_status=false udev.log_level=3 plymouth.ignore-serial-consoles"

# cmdline.txt is a single line; edit it word by word.
cmdline_remove() { sed -i -E "s/(^| )$1( |$)/ /g; s/  +/ /g; s/^ //; s/ $//" "${CMDLINE}"; }
cmdline_add() { grep -qE "(^| )$1( |$)" "${CMDLINE}" || sed -i "1 s|\$| $1|" "${CMDLINE}"; }

if [ "${1:-}" = "--desktop" ]; then
  echo "== Back to the desktop"
  systemctl disable prim-kiosk.service 2>/dev/null || true
  rm -f "${SERVICE}" /etc/systemd/system/plymouth-quit.service.d/prim.conf "${CEC_RULE}"
  systemctl daemon-reload
  systemctl enable getty@tty1.service
  systemctl enable lightdm.service
  systemctl set-default graphical.target
  cmdline_remove "console=tty3"
  cmdline_add "console=tty1"
  sed -i '/^# Prim: no rainbow screen$/d; /^disable_splash=1$/d' "${CONFIG}"
  echo "Done. Reboot to get the desktop back (the Prim boot logo stays)."
  exit 0
fi

echo "== Packages"
apt-get install -y -qq cage plymouth plymouth-themes >/dev/null

echo "== Boot logo (Plymouth theme 'prim')"
THEME_DIR=/usr/share/plymouth/themes/prim
CHANGED=0
install -d "${THEME_DIR}"
for f in prim.plymouth prim.script logo.png; do
  if ! cmp -s "${ROOT}/deploy/boot/prim/${f}" "${THEME_DIR}/${f}"; then
    install -m 644 "${ROOT}/deploy/boot/prim/${f}" "${THEME_DIR}/"
    CHANGED=1
  fi
done
# -R rebuilds the initramfs so the logo shows from the very start of the boot (~1 min).
# Skipped when the theme is already in place and unchanged.
if [ "${CHANGED}" = 1 ] || [ "$(plymouth-set-default-theme)" != "prim" ]; then
  plymouth-set-default-theme -R prim
else
  echo "boot logo unchanged"
fi

echo "== No mouse pointer"
# The touch screen is touch-only, but the Pi's HDMI ports register as pointer devices
# (HDMI-CEC remote). cage draws a mouse pointer whenever any pointer device exists, so
# hide the CEC devices from libinput: with only touch, there is no pointer to draw.
cat > "${CEC_RULE}" <<'RULE'
# Prim robot: the HDMI-CEC remote inputs are not used; without them the screen has no mouse pointer.
SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="vc4-hdmi*", ENV{LIBINPUT_IGNORE_DEVICE}="1"
RULE
udevadm control --reload
udevadm trigger --subsystem-match=input --action=change
rm -rf /usr/share/icons/prim-blank  # earlier attempt (cursor theme), not needed

echo "== Quiet boot"
cp -n "${CMDLINE}" "${CMDLINE}.before-prim" || true
cp -n "${CONFIG}" "${CONFIG}.before-prim" || true
# Kernel and systemd messages go to tty3 (never shown) instead of the screen.
cmdline_remove "console=tty1"
cmdline_add "console=tty3"
for arg in ${QUIET_ARGS}; do cmdline_add "${arg}"; done
# No rainbow square from the firmware.
grep -q '^disable_splash=1' "${CONFIG}" || printf '\n# Prim: no rainbow screen\ndisable_splash=1\n' >> "${CONFIG}"

echo "== Robot screen instead of the desktop"
# Keep the logo on screen until the robot screen draws over it (no flash of console).
install -d /etc/systemd/system/plymouth-quit.service.d
cat > /etc/systemd/system/plymouth-quit.service.d/prim.conf <<'CONF'
[Service]
ExecStart=
ExecStart=-/usr/bin/plymouth quit --retain-splash
CONF

cat > "${SERVICE}" <<UNIT
[Unit]
Description=Prim robot screen (Chromium in cage, no desktop)
After=systemd-user-sessions.service plymouth-quit-wait.service stc-robot.service network-online.target
Wants=stc-robot.service
Conflicts=getty@tty1.service

[Service]
User=${USER_NAME}
# A real login session on tty1: gives Chromium the screen, input and the user's audio.
PAMName=login
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-fail
StandardOutput=journal
StandardError=journal
UtmpIdentifier=tty1
UtmpMode=user
Environment=XDG_SESSION_TYPE=wayland
# Wait (behind the boot logo) until the daemon answers, so the screen goes logo -> robot.
ExecStartPre=/bin/sh -c 'for i in \$(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:8000/api/robot/config && exit 0; sleep 1; done; exit 0'
# Through bash: a checkout from Windows may drop the executable bit.
ExecStart=/usr/bin/cage -s -- /bin/bash ${ROOT}/deploy/kiosk.sh
Restart=always
RestartSec=2
TimeoutStartSec=90

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl disable lightdm.service 2>/dev/null || true
systemctl disable getty@tty1.service 2>/dev/null || true
systemctl enable prim-kiosk.service
systemctl set-default multi-user.target

echo
echo "Done. Reboot to start as a robot: sudo reboot"
echo "Desktop again: sudo bash ${ROOT}/deploy/appliance.sh --desktop"
