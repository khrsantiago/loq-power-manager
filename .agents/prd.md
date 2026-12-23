(Product requirements)

# PRD: LOQ Power Manager

**Objective (Outcome):**
Maximize battery life when unplugged and deliver full performance when plugged into AC power, with transparent control from a lightweight native desktop app and minimal external dependencies.

**Acceptance Criteria:**
1. **Automatic AC / Battery profiles:**
   - **On Battery (auto):** CPU `powersave`, EPP `power`, configurable max frequency (default `2.4 GHz`), AMD iGPU `low`, PCIe ASPM `powersupersave`, Runtime PM `auto`, and Lenovo thermal profile **Blue (`quiet`)** when `loq_gamezone_wmi` is loaded.
   - **On AC (auto):** CPU `performance`, EPP `performance`, unlocked max frequency, AMD iGPU `performance/auto`, PCIe ASPM `default`, Runtime PM `on`, and Lenovo thermal profile **White (`balanced`)**.
   - **Red thermal profile (`performance`):** **manual only** (*Red* button, *Max Performance* mode, or physical `Fn + Q` key), never triggered automatically on AC reconnect.
2. **Reliable bidirectional transitions:** Even during rapid unplug/replug cycles while Docker is stopping, the system must always converge to the real `ACAD/online` state.
3. **Configurable charge limit (`80%`, `85%`, `90%`, `95%`, `100%`):**
   - `80%` uses native EC `conservation_mode=1`.
   - `100%` uses `conservation_mode=0`.
   - `85%`, `90%`, `95%` are software-regulated by `loq-power-monitor` with a 5% hysteresis band while on AC. *(EC hardware limitation: thresholds below ~80% are not supported).*
4. **Dynamic Docker control (and optional Syncthing):**
   - Dynamically lists all current and future containers (`docker ps -a`), supports per-container Start/Stop switches and an "On saver" toggle (`stop` or `pause`).
   - On AC reconnect, restores only containers/services that were stopped by the power manager.
   - **Syncthing** management is **optional** (disabled by default and hidden in the UI when `syncthing` is not installed).
5. **Internal display backlight toggle (optional):** Disabled by default (`internal_backlight_off: false`) so functional displays are never blanked; helpful when using only an external monitor or a damaged internal panel.
6. **Lightweight hybrid architecture:**
   - System/background layer runs in **Rust** (~1–2 MB RAM, 0 NVIDIA GPU wakeups from the monitor).
   - **Python + GTK 4 / Libadwaita** GUI consumes resources only while open (**0 Python processes in the background**).
7. **Historical power logging:** Save 60 s samples to SQLite (7-day retention) with wattage, battery %, iGPU wattage, CPU temp, dGPU active flag, and top 8 apps from `/proc`.

**Escalation Rules:**
* **Do not modify Wi-Fi `/etc/modprobe.d/` files** without explicit user confirmation.
* **Do not add external dependencies** (`pip`, `npm`, Cargo crates, external PPAs) without asking the user first.
* **Do not execute general `sudo` commands** or remove system packages without presenting the exact command for the user to approve/run.
* If any change to `loq_gamezone_wmi.c` or `nvidia-power-management.conf` causes kernel or suspend errors, stop and report before modifying additional modules.
