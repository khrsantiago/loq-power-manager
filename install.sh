#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Run this script with sudo:" >&2
  echo "  sudo $0" >&2
  exit 1
fi

if [[ -z "${SUDO_USER:-}" || "${SUDO_USER}" == "root" ]]; then
  echo "ERROR: Run this script via 'sudo ./install.sh' from your regular user account (not direct root)." >&2
  exit 1
fi

REBUILD=0
if [[ "${1:-}" == "--rebuild" ]]; then
  REBUILD=1
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER}"
TARGET_UID="$(id -u "${TARGET_USER}")"
TARGET_GID="$(id -g "${TARGET_USER}")"
TARGET_HOME="$(getent passwd "${TARGET_USER}" | cut -d: -f6)"

echo "==> Installing LOQ Power Manager for user: ${TARGET_USER} (uid=${TARGET_UID})"
echo "    Project directory: ${PROJECT_DIR}"

echo "==> [1/10] Disabling conflicting power daemons (auto-cpufreq / thermald)"
if [[ -n "$(systemctl list-unit-files auto-cpufreq.service --no-legend 2>/dev/null)" ]]; then
  systemctl stop auto-cpufreq.service 2>/dev/null || true
  systemctl disable auto-cpufreq.service 2>/dev/null || true
fi
if [[ -f /opt/auto-cpufreq/override.pickle ]]; then
  rm -f /opt/auto-cpufreq/override.pickle
  echo "    Removed /opt/auto-cpufreq/override.pickle"
fi
if [[ -n "$(systemctl list-unit-files thermald.service --no-legend 2>/dev/null)" ]]; then
  systemctl stop thermald.service 2>/dev/null || true
  systemctl disable thermald.service 2>/dev/null || true
fi
systemctl mask power-profiles-daemon.service 2>/dev/null || true

echo "==> [2/10] Installing native Ubuntu dependencies (TLP)"
apt-get -o DPkg::Lock::Timeout=60 update -qq
PKGS=(tlp)
if [[ "${REBUILD}" -eq 1 || ! -x "${PROJECT_DIR}/bin/loq-power-helper" || ! -x "${PROJECT_DIR}/bin/loq-power-monitor" ]]; then
  if ! dpkg -s libsqlite3-dev >/dev/null 2>&1; then
    PKGS+=(libsqlite3-dev)
  fi
  if ! dpkg -s pkg-config >/dev/null 2>&1; then
    PKGS+=(pkg-config)
  fi
fi
DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 install -y "${PKGS[@]}"
systemctl enable tlp.service

echo "==> [3/10] Checking / building Rust binaries (zero external crates)"
if [[ "${REBUILD}" -eq 1 || ! -x "${PROJECT_DIR}/bin/loq-power-helper" || ! -x "${PROJECT_DIR}/bin/loq-power-monitor" ]]; then
  CARGO_BIN=""
  if [[ -x "${TARGET_HOME}/.cargo/bin/cargo" ]]; then
    CARGO_BIN="${TARGET_HOME}/.cargo/bin/cargo"
  elif command -v cargo >/dev/null 2>&1; then
    CARGO_BIN="$(command -v cargo)"
  fi
  if [[ -z "${CARGO_BIN}" ]]; then
    echo "ERROR: 'cargo' (Rust) was not found to build loq-power-helper and loq-power-monitor." >&2
    echo "       Install Rust (https://rustup.rs) and run again: sudo $0" >&2
    exit 1
  fi
  runuser -u "${TARGET_USER}" -- env HOME="${TARGET_HOME}" PATH="${TARGET_HOME}/.cargo/bin:/usr/local/bin:/usr/bin:/bin" \
    "${CARGO_BIN}" build --release --manifest-path "${PROJECT_DIR}/rust/Cargo.toml"
  install -o "${TARGET_UID}" -g "${TARGET_GID}" -m 0755 "${PROJECT_DIR}/rust/target/release/loq-power-helper" "${PROJECT_DIR}/bin/loq-power-helper"
  install -o "${TARGET_UID}" -g "${TARGET_GID}" -m 0755 "${PROJECT_DIR}/rust/target/release/loq-power-monitor" "${PROJECT_DIR}/bin/loq-power-monitor"
else
  echo "    Binaries already present in bin/ (pass 'sudo ./install.sh --rebuild' to rebuild)."
fi

echo "==> [4/10] Installing DKMS kernel module loq_gamezone_wmi (Fn+Q control)"
if [[ -d "/sys/bus/wmi/devices/887B54E3-DDDC-4B2C-8B88-68A26A8835D0" ]]; then
  if command -v dkms >/dev/null 2>&1 && [[ -d "/lib/modules/$(uname -r)/build" ]]; then
    rmmod loq_gamezone_wmi 2>/dev/null || true
    if dkms status -m loq-gamezone-wmi -v 1.0 2>/dev/null | grep -q loq-gamezone-wmi; then
      dkms remove -m loq-gamezone-wmi -v 1.0 --all 2>/dev/null || true
    fi
    rm -rf /usr/src/loq-gamezone-wmi-1.0
    mkdir -p /usr/src/loq-gamezone-wmi-1.0
    install -m 0644 "${PROJECT_DIR}/kmod/loq_gamezone_wmi.c" "${PROJECT_DIR}/kmod/Makefile" "${PROJECT_DIR}/kmod/dkms.conf" /usr/src/loq-gamezone-wmi-1.0/
    dkms add -m loq-gamezone-wmi -v 1.0
    dkms build -m loq-gamezone-wmi -v 1.0
    dkms install -m loq-gamezone-wmi -v 1.0 --force
    echo "loq_gamezone_wmi" > /etc/modules-load.d/loq-gamezone-wmi.conf
    modprobe loq_gamezone_wmi || echo "    WARNING: Could not load loq_gamezone_wmi yet (check Secure Boot status)."
  else
    echo "    WARNING: dkms or linux-headers-$(uname -r) not available; skipping software Fn+Q control."
  fi
else
  echo "    GameZone WMI device not detected; skipping loq_gamezone_wmi."
fi

echo "==> [5/10] Installing base TLP config and NVIDIA S0ix settings"
mkdir -p /etc/tlp.d
install -m 0644 "${PROJECT_DIR}/config/10-loq-power-base.conf" /etc/tlp.d/10-loq-power-base.conf
if [[ -d /proc/driver/nvidia ]]; then
  install -m 0644 "${PROJECT_DIR}/config/nvidia-power-management.conf" /etc/modprobe.d/nvidia-power-management.conf
else
  echo "    NVIDIA GPU not detected; skipping nvidia-power-management.conf."
fi

echo "==> [6/10] Writing /etc/loq-power-manager/env and initial user config"
mkdir -p /etc/loq-power-manager
cat > /etc/loq-power-manager/env <<EOF
TARGET_USER=${TARGET_USER}
TARGET_UID=${TARGET_UID}
TARGET_GID=${TARGET_GID}
TARGET_HOME=${TARGET_HOME}
PROJECT_DIR=${PROJECT_DIR}
EOF
chmod 0644 /etc/loq-power-manager/env

USER_CFG_DIR="${TARGET_HOME}/.config/loq-power-manager"
USER_DATA_DIR="${TARGET_HOME}/.local/share/loq-power-manager"
mkdir -p "${USER_CFG_DIR}" "${USER_DATA_DIR}"
if [[ ! -f "${USER_CFG_DIR}/config.json" ]]; then
  install -m 0644 "${PROJECT_DIR}/config/default-config.json" "${USER_CFG_DIR}/config.json"
fi
chown -R "${TARGET_UID}:${TARGET_GID}" "${USER_CFG_DIR}" "${USER_DATA_DIR}"

echo "==> [7/10] Installing Rust binaries to /usr/local/libexec and sudoers rule"
mkdir -p /usr/local/libexec
install -o root -g root -m 0755 "${PROJECT_DIR}/bin/loq-power-helper" /usr/local/libexec/loq-power-helper
install -o root -g root -m 0755 "${PROJECT_DIR}/bin/loq-power-monitor" /usr/local/libexec/loq-power-monitor

SUDOERS_TMP="$(mktemp)"
cat > "${SUDOERS_TMP}" <<EOF
${TARGET_USER} ALL=(root) NOPASSWD: /usr/local/libexec/loq-power-helper apply, \
    /usr/local/libexec/loq-power-helper set-mode auto, \
    /usr/local/libexec/loq-power-helper set-mode performance, \
    /usr/local/libexec/loq-power-helper set-mode powersave, \
    /usr/local/libexec/loq-power-helper set-thermal quiet, \
    /usr/local/libexec/loq-power-helper set-thermal balanced, \
    /usr/local/libexec/loq-power-helper set-thermal performance, \
    /usr/local/libexec/loq-power-helper set-charge-limit 80, \
    /usr/local/libexec/loq-power-helper set-charge-limit 85, \
    /usr/local/libexec/loq-power-helper set-charge-limit 90, \
    /usr/local/libexec/loq-power-helper set-charge-limit 95, \
    /usr/local/libexec/loq-power-helper set-charge-limit 100, \
    /usr/local/libexec/loq-power-helper sync-charge-limit, \
    /usr/local/libexec/loq-power-helper set-conservation 0, \
    /usr/local/libexec/loq-power-helper set-conservation 1, \
    /usr/local/libexec/loq-power-helper set-backlight on, \
    /usr/local/libexec/loq-power-helper set-backlight off, \
    /usr/local/libexec/loq-power-helper status
EOF
visudo -cf "${SUDOERS_TMP}"
install -o root -g root -m 0440 "${SUDOERS_TMP}" /etc/sudoers.d/loq-power-manager
rm -f "${SUDOERS_TMP}"

echo "==> [8/10] Installing udev rule and systemd AC/Battery service"
install -m 0644 "${PROJECT_DIR}/config/99-loq-power.rules" /etc/udev/rules.d/99-loq-power.rules
install -m 0644 "${PROJECT_DIR}/systemd/loq-power-apply.service" /etc/systemd/system/loq-power-apply.service
udevadm control --reload-rules
systemctl daemon-reload
systemctl enable loq-power-apply.service

echo "==> [9/10] Installing user monitor unit (Rust) and desktop launcher"
chmod +x "${PROJECT_DIR}/bin/loq-power-manager"
USER_SYSD_DIR="${TARGET_HOME}/.config/systemd/user"
USER_APPS_DIR="${TARGET_HOME}/.local/share/applications"
mkdir -p "${USER_SYSD_DIR}" "${USER_APPS_DIR}"
install -m 0644 "${PROJECT_DIR}/systemd/loq-power-monitor.service" "${USER_SYSD_DIR}/loq-power-monitor.service"
sed "s|@PROJECT_DIR@|${PROJECT_DIR}|g" "${PROJECT_DIR}/assets/loq-power-manager.desktop" > "${USER_APPS_DIR}/loq-power-manager.desktop"
chmod 0644 "${USER_APPS_DIR}/loq-power-manager.desktop"
chown -R "${TARGET_UID}:${TARGET_GID}" "${TARGET_HOME}/.config/systemd" "${USER_APPS_DIR}/loq-power-manager.desktop"

if [[ -S "/run/user/${TARGET_UID}/bus" ]]; then
  runuser -u "${TARGET_USER}" -- env XDG_RUNTIME_DIR="/run/user/${TARGET_UID}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${TARGET_UID}/bus" \
    systemctl --user daemon-reload || true
  runuser -u "${TARGET_USER}" -- env XDG_RUNTIME_DIR="/run/user/${TARGET_UID}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${TARGET_UID}/bus" \
    systemctl --user enable --now loq-power-monitor.service || true
  runuser -u "${TARGET_USER}" -- env XDG_RUNTIME_DIR="/run/user/${TARGET_UID}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${TARGET_UID}/bus" \
    systemctl --user restart loq-power-monitor.service || true
else
  echo "    (No active user dbus session detected; monitor will start on next login)"
fi

echo "==> [10/10] Applying initial power profile"
/usr/local/libexec/loq-power-helper apply || true
/usr/local/libexec/loq-power-helper status || true

echo ""
echo "Installation complete."
echo " - Launch 'LOQ Power Manager' from your application menu or run:"
echo "     ${PROJECT_DIR}/bin/loq-power-manager"
echo " - If you have an NVIDIA GPU, reboot once to enable"
echo "   NVreg_EnableS0ixPowerManagement=1 and NVreg_PreserveVideoMemoryAllocations=1."
