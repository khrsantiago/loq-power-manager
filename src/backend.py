"""Interface to the privileged helper and user systemd monitor service."""

import os
import shutil
import subprocess
from typing import Tuple

from config import HELPER_PATH, MONITOR_SERVICE_NAME, PROJECT_DIR


def is_backend_ready() -> bool:
    return os.path.exists(HELPER_PATH) and os.access(HELPER_PATH, os.X_OK)


def run_helper(*args: str, timeout: int = 35) -> Tuple[bool, str]:
    if not is_backend_ready():
        return (
            False,
            f"System backend is not installed. Run: sudo {PROJECT_DIR}/install.sh",
        )
    if not shutil.which("sudo"):
        return False, "sudo is not available."
    try:
        res = subprocess.run(
            ["sudo", "-n", HELPER_PATH, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        if res.returncode != 0:
            msg = res.stderr.strip() or res.stdout.strip() or "Error executing loq-power-helper."
            return False, msg
        return True, res.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def apply_config() -> Tuple[bool, str]:
    return run_helper("apply")


def set_mode(mode: str) -> Tuple[bool, str]:
    return run_helper("set-mode", mode)


def set_conservation(enabled: bool) -> Tuple[bool, str]:
    return run_helper("set-conservation", "1" if enabled else "0")


def set_thermal(profile: str) -> Tuple[bool, str]:
    return run_helper("set-thermal", profile)


def set_charge_limit(limit_pct: int) -> Tuple[bool, str]:
    return run_helper("set-charge-limit", str(int(limit_pct)))


def set_backlight(off: bool) -> Tuple[bool, str]:
    return run_helper("set-backlight", "off" if off else "on")


def get_monitor_service_active() -> bool:
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", MONITOR_SERVICE_NAME],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        return res.returncode == 0 and res.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def is_monitor_unit_installed() -> bool:
    return os.path.exists(
        os.path.expanduser(f"~/.config/systemd/user/{MONITOR_SERVICE_NAME}")
    )


def set_monitor_service_enabled(enabled: bool) -> Tuple[bool, str]:
    if not is_monitor_unit_installed():
        return False, "User systemd unit is not installed yet (run install.sh)."
    action = "enable" if enabled else "disable"
    try:
        res = subprocess.run(
            ["systemctl", "--user", action, "--now", MONITOR_SERVICE_NAME],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
        )
        if res.returncode != 0:
            return False, res.stderr.strip() or f"Error toggling {MONITOR_SERVICE_NAME}"
        return True, "OK"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
