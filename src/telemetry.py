"""Pure /sys and /proc telemetry readers for Lenovo LOQ 15APH8.

Avoids waking the discrete NVIDIA GPU: nvidia-smi is NEVER invoked unless
explicitly requested AND the PCI runtime_status is already 'active'.
"""

import glob
import os
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Tuple

AC_ONLINE_PATH = "/sys/class/power_supply/ACAD/online"
BAT_DIR = "/sys/class/power_supply/BAT1"
NVIDIA_PCI_DIR = "/sys/bus/pci/devices/0000:01:00.0"
CONSERVATION_PATH = "/sys/bus/platform/drivers/ideapad_acpi/VPC2004:00/conservation_mode"
PLATFORM_PROFILE_PATH = "/sys/firmware/acpi/platform_profile"
BACKLIGHT_DIR = "/sys/class/backlight/nvidia_wmi_ec_backlight"
ASPM_PATH = "/sys/module/pcie_aspm/parameters/policy"
HELPER_PATH = "/usr/local/libexec/loq-power-helper"
S0IX_CONF_PATH = "/etc/modprobe.d/nvidia-power-management.conf"


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _read_int(path: str) -> Optional[int]:
    txt = _read_text(path)
    if txt is None:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def _find_hwmon_by_name(target_name: str) -> Optional[str]:
    for entry in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = _read_text(os.path.join(entry, "name"))
        if name == target_name:
            return entry
    return None


def _find_amdgpu_drm_device() -> Optional[str]:
    for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
        dev = os.path.join(card, "device")
        driver_link = os.path.join(dev, "driver")
        if os.path.islink(driver_link):
            driver_name = os.path.basename(os.path.realpath(driver_link))
            if driver_name == "amdgpu":
                return dev
    return None


def get_ac_online() -> bool:
    val = _read_int(AC_ONLINE_PATH)
    return val == 1


def get_battery_info() -> Dict[str, Optional[object]]:
    capacity = _read_int(os.path.join(BAT_DIR, "capacity"))
    status = _read_text(os.path.join(BAT_DIR, "status")) or "Unknown"
    power_uw = _read_int(os.path.join(BAT_DIR, "power_now"))
    energy_now_uwh = _read_int(os.path.join(BAT_DIR, "energy_now"))
    energy_full_uwh = _read_int(os.path.join(BAT_DIR, "energy_full"))
    energy_design_uwh = _read_int(os.path.join(BAT_DIR, "energy_full_design"))
    cycle_count = _read_int(os.path.join(BAT_DIR, "cycle_count"))

    power_watts = round(power_uw / 1_000_000.0, 2) if power_uw is not None else None
    energy_full_wh = round(energy_full_uwh / 1_000_000.0, 2) if energy_full_uwh else None
    energy_design_wh = round(energy_design_uwh / 1_000_000.0, 2) if energy_design_uwh else None
    health_pct = None
    if energy_full_uwh and energy_design_uwh:
        health_pct = round(min(100.0, (energy_full_uwh / energy_design_uwh) * 100.0), 1)

    est_hours = None
    if status == "Discharging" and power_uw and power_uw > 100_000:
        if energy_now_uwh is not None:
            est_hours = round(energy_now_uwh / power_uw, 2)
        elif energy_full_uwh and capacity is not None:
            est_hours = round((energy_full_uwh * (capacity / 100.0)) / power_uw, 2)
    elif status == "Charging" and power_uw and power_uw > 100_000 and energy_full_uwh:
        current_uwh = energy_now_uwh if energy_now_uwh is not None else energy_full_uwh * ((capacity or 0) / 100.0)
        remaining = max(0.0, energy_full_uwh - current_uwh)
        est_hours = round(remaining / power_uw, 2)

    return {
        "capacity": capacity,
        "status": status,
        "power_watts": power_watts,
        "energy_full_wh": energy_full_wh,
        "energy_design_wh": energy_design_wh,
        "health_pct": health_pct,
        "cycle_count": cycle_count,
        "est_hours": est_hours,
    }


def get_cpu_info() -> Dict[str, Optional[object]]:
    cur_freqs: List[int] = []
    for path in sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")):
        val = _read_int(path)
        if val is not None:
            cur_freqs.append(val)

    avg_mhz = round((sum(cur_freqs) / len(cur_freqs)) / 1000.0) if cur_freqs else None
    max_cur_mhz = round(max(cur_freqs) / 1000.0) if cur_freqs else None
    scaling_max_khz = _read_int("/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq")
    scaling_max_mhz = round(scaling_max_khz / 1000.0) if scaling_max_khz else None
    governor = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    epp = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference")

    temp_c = None
    k10 = _find_hwmon_by_name("k10temp")
    if k10:
        t_mc = _read_int(os.path.join(k10, "temp1_input"))
        if t_mc is not None:
            temp_c = round(t_mc / 1000.0, 1)

    return {
        "avg_mhz": avg_mhz,
        "max_cur_mhz": max_cur_mhz,
        "scaling_max_mhz": scaling_max_mhz,
        "governor": governor,
        "epp": epp,
        "temp_c": temp_c,
    }


def _query_nvidia_smi() -> Tuple[Optional[float], Optional[str], Optional[int]]:
    if not shutil.which("nvidia-smi"):
        return None, None, None
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=power.draw,pstate,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            shell=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None, None, None
        parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
        pwr = float(parts[0]) if len(parts) > 0 and parts[0] not in ("", "[N/A]", "N/A") else None
        pstate = parts[1] if len(parts) > 1 else None
        util = int(float(parts[2])) if len(parts) > 2 and parts[2] not in ("", "[N/A]", "N/A") else None
        return (round(pwr, 2) if pwr is not None else None), pstate, util
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None, None


def get_gpu_info(include_nvidia_smi: bool = False) -> Dict[str, Optional[object]]:
    igpu_watts = None
    igpu_busy = None
    igpu_dpm = None
    igpu_perf_level = None

    amd_hwmon = _find_hwmon_by_name("amdgpu")
    if amd_hwmon:
        p_uw = _read_int(os.path.join(amd_hwmon, "power1_average"))
        if p_uw is None:
            p_uw = _read_int(os.path.join(amd_hwmon, "power1_input"))
        if p_uw is not None:
            igpu_watts = round(p_uw / 1_000_000.0, 2)

    amd_dev = _find_amdgpu_drm_device()
    if amd_dev:
        igpu_busy = _read_int(os.path.join(amd_dev, "gpu_busy_percent"))
        igpu_dpm = _read_text(os.path.join(amd_dev, "power_dpm_state"))
        igpu_perf_level = _read_text(os.path.join(amd_dev, "power_dpm_force_performance_level"))

    nv_status = _read_text(os.path.join(NVIDIA_PCI_DIR, "power", "runtime_status")) or "unknown"
    nv_power_state = _read_text(os.path.join(NVIDIA_PCI_DIR, "power_state")) or "unknown"
    nv_watts = None
    nv_pstate = None
    nv_util = None
    if include_nvidia_smi and nv_status == "active":
        nv_watts, nv_pstate, nv_util = _query_nvidia_smi()

    return {
        "igpu_watts": igpu_watts,
        "igpu_busy_pct": igpu_busy,
        "igpu_dpm_state": igpu_dpm,
        "igpu_perf_level": igpu_perf_level,
        "nvidia_runtime_status": nv_status,
        "nvidia_power_state": nv_power_state,
        "nvidia_watts": nv_watts,
        "nvidia_pstate": nv_pstate,
        "nvidia_util_pct": nv_util,
    }


def get_memory_info() -> Dict[str, Optional[float]]:
    vals: Dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    key = parts[0].rstrip(":")
                    try:
                        vals[key] = int(parts[1])  # kB
                    except ValueError:
                        pass
    except OSError:
        return {
            "total_mb": None,
            "used_mb": None,
            "pct": None,
            "swap_total_mb": None,
            "swap_used_mb": None,
            "swap_pct": None,
        }

    mem_total = vals.get("MemTotal", 0)
    mem_avail = vals.get("MemAvailable", vals.get("MemFree", 0))
    mem_used = max(0, mem_total - mem_avail)
    swap_total = vals.get("SwapTotal", 0)
    swap_free = vals.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)

    return {
        "total_mb": round(mem_total / 1024.0, 0),
        "used_mb": round(mem_used / 1024.0, 0),
        "pct": round((mem_used / mem_total) * 100.0, 1) if mem_total else 0.0,
        "swap_total_mb": round(swap_total / 1024.0, 0),
        "swap_used_mb": round(swap_used / 1024.0, 0),
        "swap_pct": round((swap_used / swap_total) * 100.0, 1) if swap_total else 0.0,
    }


def get_active_aspm() -> str:
    txt = _read_text(ASPM_PATH) or ""
    for token in txt.split():
        if token.startswith("[") and token.endswith("]"):
            return token[1:-1]
    return txt or "unknown"


def get_hardware_flags() -> Dict[str, object]:
    cons_raw = _read_int(CONSERVATION_PATH)
    thermal_supported = os.path.exists(PLATFORM_PROFILE_PATH)
    thermal_profile = _read_text(PLATFORM_PROFILE_PATH) if thermal_supported else None
    bl_cur = _read_int(os.path.join(BACKLIGHT_DIR, "brightness"))
    bl_max = _read_int(os.path.join(BACKLIGHT_DIR, "max_brightness"))
    bl_power = _read_int(os.path.join(BACKLIGHT_DIR, "bl_power"))

    return {
        "conservation_mode": (cons_raw == 1) if cons_raw is not None else None,
        "thermal_profile_supported": thermal_supported,
        "thermal_profile": thermal_profile,
        "backlight_brightness": bl_cur,
        "backlight_max": bl_max,
        "backlight_power": bl_power,
        "pcie_aspm": get_active_aspm(),
        "tlp_installed": shutil.which("tlp") is not None,
        "helper_installed": os.path.exists(HELPER_PATH),
        "udev_rule_installed": os.path.exists("/etc/udev/rules.d/99-loq-power.rules"),
        "s0ix_configured": os.path.exists(S0IX_CONF_PATH),
    }


def get_snapshot(include_nvidia_smi: bool = False) -> Dict[str, object]:
    return {
        "ts": int(time.time()),
        "ac_online": get_ac_online(),
        "battery": get_battery_info(),
        "cpu": get_cpu_info(),
        "gpu": get_gpu_info(include_nvidia_smi=include_nvidia_smi),
        "memory": get_memory_info(),
        "hardware": get_hardware_flags(),
    }


class ProcessSampler:
    """Lightweight /proc-only per-app CPU% and RSS MB aggregator."""

    def __init__(self) -> None:
        self._clk_tck = float(os.sysconf("SC_CLK_TCK"))
        self._page_mb = os.sysconf("SC_PAGE_SIZE") / (1024.0 * 1024.0)
        self._prev_ticks: Dict[int, int] = {}
        self._prev_time: Optional[float] = None

    def _read_all_procs(self) -> Dict[int, Tuple[str, int, float]]:
        data: Dict[int, Tuple[str, int, float]] = {}
        try:
            entries = os.listdir("/proc")
        except OSError:
            return data

        for entry in entries:
            if not entry.isdigit():
                continue
            pid = int(entry)
            proc_dir = f"/proc/{pid}"
            try:
                with open(f"{proc_dir}/stat", "r", encoding="utf-8") as fh:
                    stat_line = fh.read()
                rparen = stat_line.rfind(")")
                if rparen == -1:
                    continue
                comm = stat_line[stat_line.find("(") + 1 : rparen]
                fields = stat_line[rparen + 2 :].split()
                if len(fields) < 13:
                    continue
                utime = int(fields[11])
                stime = int(fields[12])
                ticks = utime + stime
                with open(f"{proc_dir}/statm", "r", encoding="utf-8") as fh:
                    statm_fields = fh.read().split()
                rss_pages = int(statm_fields[1]) if len(statm_fields) >= 2 else 0
                rss_mb = rss_pages * self._page_mb
                # Prefer /proc/<pid>/comm for cleaner app names (still max 15 chars)
                comm_txt = _read_text(f"{proc_dir}/comm")
                if comm_txt:
                    comm = comm_txt
                data[pid] = (comm, ticks, rss_mb)
            except (OSError, ValueError, IndexError):
                continue
        return data

    def sample(self, top_n: int = 8) -> List[Dict[str, object]]:
        now = time.monotonic()
        current = self._read_all_procs()

        if self._prev_time is None:
            self._prev_time = now
            self._prev_ticks = {pid: info[1] for pid, info in current.items()}
            return []

        dt = max(0.1, now - self._prev_time)
        agg: Dict[str, List[float]] = {}  # comm -> [cpu_pct, ram_mb, proc_count]

        for pid, (comm, ticks, rss_mb) in current.items():
            prev_t = self._prev_ticks.get(pid)
            cpu_pct = 0.0
            if prev_t is not None and ticks >= prev_t:
                delta_sec = (ticks - prev_t) / self._clk_tck
                # Percentage of a single core (matches top/htop)
                cpu_pct = (delta_sec / dt) * 100.0
            entry = agg.get(comm)
            if entry is None:
                agg[comm] = [cpu_pct, rss_mb, 1.0]
            else:
                entry[0] += cpu_pct
                entry[1] += rss_mb
                entry[2] += 1.0

        self._prev_time = now
        self._prev_ticks = {pid: info[1] for pid, info in current.items()}

        results = [
            {
                "comm": comm,
                "cpu_pct": round(vals[0], 1),
                "ram_mb": round(vals[1], 1),
                "procs": int(vals[2]),
            }
            for comm, vals in agg.items()
        ]
        results.sort(key=lambda x: (x["cpu_pct"], x["ram_mb"]), reverse=True)
        return results[:top_n]
