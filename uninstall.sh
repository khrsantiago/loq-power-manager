#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Run this script with sudo:" >&2
  echo "  sudo $0" >&2
  exit 1
fi

if [[ -z "${SUDO_USER:-}" || "${SUDO_USER}" == "root" ]]; then
  echo "ERROR: Run this script via 'sudo ./uninstall.sh' from your regular user account (not direct root)." >&2
  exit 1
fi

TARGET_USER="${SUDO_USER}"
TARGET_UID="$(id -u "${TARGET_USER}")"
TARGET_HOME="$(getent passwd "${TARGET_USER}" | cut -d: -f6)"

echo "==> Uninstalling LOQ Power Manager system components..."

if [[ -S "/run/user/${TARGET_UID}/bus" ]]; then
  runuser -u "${TARGET_USER}" -- env XDG_RUNTIME_DIR="/run/user/${TARGET_UID}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${TARGET_UID}/bus" \
    systemctl --user disable --now loq-power-monitor.service 2>/dev/null || true
fi
rm -f "${TARGET_HOME}/.config/systemd/user/loq-power-monitor.service"
rm -f "${TARGET_HOME}/.local/share/applications/loq-power-manager.desktop"

systemctl disable --now loq-power-apply.service 2>/dev/null || true
rm -f /etc/systemd/system/loq-power-apply.service
rm -f /etc/udev/rules.d/99-loq-power.rules
rm -f /etc/sudoers.d/loq-power-manager
rm -f /usr/local/libexec/loq-power-helper /usr/local/libexec/loq-power-monitor
rm -f /etc/tlp.d/10-loq-power-base.conf /etc/tlp.d/20-loq-power-user.conf
rm -f /etc/modprobe.d/nvidia-power-management.conf
rm -rf /etc/loq-power-manager
rmmod loq_gamezone_wmi 2>/dev/null || true
if command -v dkms >/dev/null 2>&1; then
  dkms remove -m loq-gamezone-wmi -v 1.0 --all 2>/dev/null || true
fi
rm -rf /usr/src/loq-gamezone-wmi-1.0 /etc/modules-load.d/loq-gamezone-wmi.conf

udevadm control --reload-rules 2>/dev/null || true
systemctl daemon-reload

echo "==> Done. Project directory and user history have been preserved."
echo "    (TLP remains installed; to remove it as well: sudo apt remove tlp)"
echo "    (To re-enable auto-cpufreq: sudo systemctl enable --now auto-cpufreq.service)"
