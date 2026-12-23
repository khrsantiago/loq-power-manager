"""Configuration and state persistence helpers for LOQ Power Manager."""

import json
import os
import tempfile
from typing import Any, Dict

APP_ID = "com.loq.PowerManager"
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.expanduser("~/.config/loq-power-manager")
DATA_DIR = os.path.expanduser("~/.local/share/loq-power-manager")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
HISTORY_DB_PATH = os.path.join(DATA_DIR, "history.db")
HELPER_PATH = "/usr/local/libexec/loq-power-helper"
MONITOR_SERVICE_NAME = "loq-power-monitor.service"

VALID_MODES = ("auto", "performance", "powersave")
VALID_THERMAL_MODES = ("quiet", "balanced", "performance")
VALID_DOCKER_ACTIONS = ("stop", "pause")

CHARGE_LIMIT_PRESETS = [
    (80, "80% (Maximum Lifespan — Native Firmware)"),
    (85, "85% (High Conservation — Software)"),
    (90, "90% (Balanced — Software)"),
    (95, "95% (Near Full — Software)"),
    (100, "100% (No Charge Limit)"),
]
VALID_CHARGE_LIMITS = {pct for pct, _ in CHARGE_LIMIT_PRESETS}

FREQ_PRESETS = [
    (2000000, "2.0 GHz (Ultra Power Saver)"),
    (2400000, "2.4 GHz (Balanced)"),
    (3000000, "3.0 GHz (Responsive)"),
    (0, "Unlimited (Max Clock)"),
]
VALID_FREQ_VALUES = {freq for freq, _ in FREQ_PRESETS}

DEFAULT_CONFIG: Dict[str, Any] = {
    "mode": "auto",
    "bat_max_freq_khz": 2400000,
    "conservation_mode": True,
    "charge_limit_pct": 80,
    "internal_backlight_off": False,
    "wifi_power_save_on_bat": False,
    "docker_manage_on_battery": True,
    "docker_action": "stop",
    "docker_excluded_containers": [],
    "syncthing_manage_on_battery": False,
    "monitor_enabled": True,
    "monitor_interval_sec": 60,
    "notifications_enabled": True,
}

DEFAULT_STATE: Dict[str, Any] = {
    "last_effective_profile": None,
    "auto_managed_containers": [],
    "auto_managed_docker_action": None,
    "syncthing_stopped_by_us": False,
}


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def sanitize_config(raw: Any) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    if raw.get("mode") in VALID_MODES:
        cfg["mode"] = raw["mode"]

    freq = raw.get("bat_max_freq_khz")
    if isinstance(freq, int) and not isinstance(freq, bool) and freq in VALID_FREQ_VALUES:
        cfg["bat_max_freq_khz"] = freq

    for key in (
        "conservation_mode",
        "internal_backlight_off",
        "wifi_power_save_on_bat",
        "docker_manage_on_battery",
        "syncthing_manage_on_battery",
        "monitor_enabled",
        "notifications_enabled",
    ):
        val = raw.get(key)
        if isinstance(val, bool):
            cfg[key] = val

    limit = raw.get("charge_limit_pct")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit in VALID_CHARGE_LIMITS:
        cfg["charge_limit_pct"] = limit
    else:
        cfg["charge_limit_pct"] = 80 if cfg["conservation_mode"] else 100

    if raw.get("docker_action") in VALID_DOCKER_ACTIONS:
        cfg["docker_action"] = raw["docker_action"]

    excl = raw.get("docker_excluded_containers")
    if isinstance(excl, list):
        cfg["docker_excluded_containers"] = sorted(
            {str(item) for item in excl if isinstance(item, str) and item.strip()}
        )

    interval = raw.get("monitor_interval_sec")
    if isinstance(interval, int) and not isinstance(interval, bool):
        cfg["monitor_interval_sec"] = max(15, min(600, interval))

    return cfg


def load_config(path: str = CONFIG_PATH) -> Dict[str, Any]:
    if not os.path.exists(path):
        return dict(DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return sanitize_config(json.load(fh))
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg: Dict[str, Any], path: str = CONFIG_PATH) -> Dict[str, Any]:
    clean = sanitize_config(cfg)
    _atomic_write_json(path, clean)
    return clean


def load_state(path: str = STATE_PATH) -> Dict[str, Any]:
    st = dict(DEFAULT_STATE)
    if not os.path.exists(path):
        return st
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            st.update(raw)
    except (OSError, json.JSONDecodeError):
        pass
    return st


def save_state(st: Dict[str, Any], path: str = STATE_PATH) -> None:
    _atomic_write_json(path, st)
