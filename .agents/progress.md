(The replacement for the old changelog/context)

# Project Status (Updated: December 23, 2026)

**Current Release State (v1.0 — Verified End-to-End):**
* **Hybrid Native Architecture:**
  * Zero-crate Rust `loq-power-helper` & `loq-power-monitor` (linking only system `libc` + `libsqlite3`, 8/8 unit tests pass).
  * Optional C DKMS module `loq-gamezone-wmi/1.0` (`kmod/loq_gamezone_wmi.c`) exposing `/sys/firmware/acpi/platform_profile` (`quiet` = Blue, `balanced` = White, `performance` = Red) for Lenovo GameZone WMI laptops.
  * On-demand Python 3.10 + GTK 4.6 + Libadwaita 1.1.7 + Cairo desktop app with 4 tabs (*Power*, *Docker*, *Usage*, *Settings*).
* **Verified Hardware Results (Lenovo LOQ 15APH8, Ubuntu 22.04.5 LTS, kernel `6.8`):**
  * Unplug transition: **~4–5 s** (`powersave`, EPP `power`, `2400 MHz` cap, `quiet` / Blue LED, iGPU `low`, ASPM `powersupersave`, 41/41 PCI `auto`, parallel Docker stop, optional Syncthing stop).
  * Replug transition: **~2 s** (`performance`, EPP `performance`, max clock unlocked, `balanced` / White LED, iGPU `performance/auto`, ASPM `default`, parallel Docker start, optional Syncthing restart via `systemd-run --user`, desktop notification via `runuser` + `/usr/bin/env`).
  * Observed idle/light battery draw reduced from **~20.9 W** to **~13.0–14.2 W** (even with an external HDMI monitor wired to the RTX 4050).
  * NVIDIA S0ix (`NVreg_EnableS0ixPowerManagement=1`, `NVreg_PreserveVideoMemoryAllocations=1`) confirmed **Enabled** post-reboot.
  * Background Rust daemon RAM usage: **~1.4–1.9 MB**.
* **Public Repository Preparation:**
  * Removed all hardcoded usernames, hostnames, container names, and personal hardware stats.
  * Changed safe defaults for new users (`internal_backlight_off: false`, `syncthing_manage_on_battery: false`); Syncthing settings hide automatically when `syncthing` is not installed.
  * `install.sh` auto-detects GameZone WMI, NVIDIA, and Cargo toolchain (`--rebuild` supported), installs both Rust binaries to `/usr/local/libexec/`, and substitutes `@PROJECT_DIR@` in the `.desktop` entry.
  * Added GPL-2.0 `LICENSE` and comprehensive `.gitignore`.

**Future Enhancement Ideas:**
* Support additional Linux distros or newer kernels where mainline `lenovo-wmi-gamezone` is already built in (skip DKMS cleanly when `/sys/firmware/acpi/platform_profile` already exists).
* Optional English/Spanish UI localization (`gettext`).
* Optional packaging (`.deb` / GitHub Releases prebuilt binaries).
