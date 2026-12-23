# LOQ Power Manager

A **native hybrid power-management suite** and desktop application for **Lenovo LOQ / Legion** laptops (tested on **LOQ 15APH8** with AMD Ryzen `amd-pstate-epp` + Radeon iGPU + NVIDIA dGPU) running **Ubuntu 22.04 LTS** (adaptable to other Lenovo / Linux systems).

* **Maximum battery life on battery** and **maximum performance on AC power**.
* **System & background layer in Rust** (zero external crates — links only system `libc` + `libsqlite3`, **~1–2 MB RAM**).
* **Desktop GUI in Python + GTK 4 + Libadwaita** (runs only while the window is open; **0 Python processes in the background**).
* **Software `Fn + Q` thermal profile control** via an optional minimal DKMS kernel module (`loq_gamezone_wmi`).

---

## Features

* **Automatic AC / Battery switching (`udev` + `systemd` + TLP):**
  * **On Battery (auto):** CPU `powersave`, EPP `power`, configurable max frequency (`2.0` / `2.4` / `3.0 GHz` / unlimited), AMD iGPU `low`, PCIe ASPM `powersupersave`, Runtime PM `auto`, and `Fn + Q` **Blue (`quiet`)**.
  * **On AC (auto):** CPU `performance`, EPP `performance`, full max clock, AMD iGPU `performance/auto`, PCIe ASPM `default`, Runtime PM `on`, and `Fn + Q` **White (`balanced`)**.
  * **Red (`performance`):** **manual only** (*Red* button, *Max Performance* mode, or physical `Fn + Q` key).
* **Configurable Battery Charge Limit (`80%`, `85%`, `90%`, `95%`, `100%`):**
  * `80%` uses native EC firmware cutoff (`conservation_mode=1`).
  * `85%`, `90%`, and `95%` are regulated automatically by `loq-power-monitor` with a **5% hysteresis** band while plugged in. *(Note: LOQ/Legion EC firmware does not support thresholds below ~80%).*
* **Dynamic Docker Container Management:**
  * Dynamically lists all your containers (`docker ps -a`).
  * Individual Start/Stop switches plus a per-container **"On saver"** checkbox (`stop` or `pause` in parallel when switching to battery, and restore only the containers stopped by the system when reconnecting AC).
* **Ultralight Historical Power Monitor (zero NVIDIA wakeups):**
  * Records samples every 60 s into SQLite (`~/.local/share/loq-power-manager/history.db`, 7-day retention) reading exclusively from `/sys` and `/proc`.
  * Native Cairo timeline chart (battery/AC draw in Watts and battery %) over `2 h / 12 h / 24 h / 7 d` windows + top resource-consuming apps ranked from `/proc`.
* **Optional Integrations:**
  * **Syncthing:** shown in *Settings* only if `syncthing` is installed (disabled by default).
  * **Turn off internal display backlight:** disabled by default; useful if using only an external monitor or a damaged internal panel.
  * **Wi-Fi Power Saving (TLP):** opt-in toggle without modifying any existing `/etc/modprobe.d/` files.
  * **Desktop notifications:** notifies on AC/battery profile transitions (can be disabled in *Settings*).

---

## Requirements

* **OS:** Ubuntu 22.04 LTS (or derivative with `systemd`, `tlp`, `python3`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`).
* **For first-time build:** [Rust (`rustup` / `cargo`)](https://rustup.rs). The installer automatically installs `libsqlite3-dev` and `pkg-config` if missing.
* **Optional (for software `Fn + Q` control):** `dkms` and `linux-headers-$(uname -r)` (with Secure Boot disabled, or self-signed modules). If unavailable or your laptop lacks the GameZone WMI device, `install.sh` skips it cleanly.

---

## Quick Start

```bash
git clone https://github.com/khrsantiago/loq-power-manager.git
cd loq-power-manager
sudo ./install.sh
```

> **What `install.sh` does:**
> 1. Disables conflicting power daemons (`auto-cpufreq` / `thermald`).
> 2. Installs `tlp` (plus `libsqlite3-dev` / `pkg-config` when building Rust binaries).
> 3. Builds `loq-power-helper` and `loq-power-monitor` in Rust (zero external crates) and installs them to `/usr/local/libexec/`.
> 4. If GameZone WMI + DKMS are detected, builds and loads `loq-gamezone-wmi/1.0`.
> 5. Configures NVIDIA S0ix (if an NVIDIA GPU is present), base TLP rules, `udev` rule, `systemd` units, and an explicit `sudoers` whitelist validated with `visudo -cf`.
> 6. Installs the **LOQ Power Manager** desktop launcher and applies the initial power profile.

> **Note on `apt` / `packagekitd`:** If GNOME Software is holding the `dpkg` lock while downloading updates, `install.sh` waits up to 60 s. If it remains locked:
> ```bash
> sudo systemctl stop packagekit && sudo ./install.sh
> ```

If your laptop has an NVIDIA GPU, **reboot once** after installing so `NVreg_EnableS0ixPowerManagement=1` and `NVreg_PreserveVideoMemoryAllocations=1` take effect.

---

## Usage

* Open **LOQ Power Manager** from your application menu, or run:
  ```bash
  ./bin/loq-power-manager
  ```
* The 4 tabs:
  1. **Power:** live telemetry, mode selector (`Automatic` / `Max Performance` / `Max Power Saver`), `Fn + Q` buttons (`Blue` / `White` / `Red`), battery charge limit, and internal backlight toggle.
  2. **Docker:** automatic policy (`Stop` / `Pause`), manual batch actions, and per-container controls.
  3. **Usage:** period summary stats, Cairo chart, and top apps by CPU/RAM.
  4. **Settings:** battery CPU max clock, optional integrations (Syncthing, TLP Wi-Fi power saving, notifications), background logger toggle, and system component status.

---

## Updating & Testing

```bash
git pull
sudo ./install.sh --rebuild
```

Run Rust unit tests manually:

```bash
cd rust && cargo test
```

## Uninstalling

```bash
sudo ./uninstall.sh
```

Keeps the repository directory and user history intact. To also remove TLP or re-enable `auto-cpufreq`:

```bash
sudo apt remove tlp
# or
sudo systemctl enable --now auto-cpufreq.service
```

---

## Useful Diagnostics

```bash
# Quick backend status (passwordless via sudoers whitelist)
sudo -n /usr/local/libexec/loq-power-helper status

# Rust background monitor status and RAM usage
systemctl --user status loq-power-monitor.service --no-pager

# DKMS Fn+Q module status and active thermal profile
dkms status | grep loq
cat /sys/firmware/acpi/platform_profile

# NVIDIA S0ix status (after reboot)
cat /proc/driver/nvidia/gpus/0000:01:00.0/power

# Recent AC / Battery transition logs
journalctl -u loq-power-apply.service -n 20 --no-pager
```

---

## Security

* **Zero external crates** in Rust (`[dependencies]` is empty) and zero `pip`/`npm`/PPA dependencies.
* **Minimal `sudoers` rule:** explicitly whitelists exact subcommands and arguments for `/usr/local/libexec/loq-power-helper`, validated with `visudo -cf`.
* **Symlink / TOCTOU protection:** Rust `atomic_write` checks `symlink_metadata` and applies `fchmod`/`fchown` directly on the open file descriptor before renaming.
* **Unprivileged monitor:** `loq-power-monitor` runs as a user service and reads only `/sys` and `/proc`.

---

## Project Structure

```text
loq-power-manager/
├── assets/         # .desktop template (@PROJECT_DIR@ substituted during install)
├── bin/            # Python GUI launcher (compiled Rust binaries are gitignored)
├── config/         # Base TLP 1.5 config, udev rule, NVIDIA S0ix, default-config.json
├── kmod/           # Optional DKMS kernel module loq_gamezone_wmi
├── rust/           # Zero-dependency Rust workspace (helper + monitor)
├── src/            # Python modules for the on-demand GTK 4 / Libadwaita GUI
├── systemd/        # loq-power-apply.service and loq-power-monitor.service
├── install.sh      # Automated installer
├── uninstall.sh    # Clean uninstaller
├── AGENTS.md       # AI agent context (with .agents/ and CLAUDE.md)
├── LICENSE         # GNU GPL v3.0
└── README.md
```

## License

This project is licensed under the **GNU General Public License v3.0** ([LICENSE](LICENSE)).
The optional Linux kernel module in `kmod/loq_gamezone_wmi.c` is dual-compatible under `GPL-2.0-or-later`.
