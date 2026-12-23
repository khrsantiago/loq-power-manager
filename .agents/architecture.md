(Technical and design rules)

# Architecture Rules

1. **System & Background Layer (Rust — `rust/`):**
   - **Zero external Cargo crates:** `[dependencies]` in `rust/Cargo.toml` MUST stay empty. Only link system `libc` and system `-lsqlite3` (via `rust/build.rs`).
   - Keep `json.rs`, `config.rs`, and `sqlite.rs` self-contained and covered by unit tests (`cargo test`).
   - **`loq-power-helper` (root, `/usr/local/libexec/loq-power-helper`):**
     - Must enforce `geteuid() == 0` and hold `flock(LOCK_EX)` on `/run/loq-power-helper.lock`.
     - Must validate all CLI args and every field from `config.json` against strict whitelists; container names must match `^[a-zA-Z0-9][a-zA-Z0-9_.-]*$` (len <= 128).
     - `atomic_write` MUST reject symlinked parent directories or targets and use `fchmod(fd, 0o644)` + `fchown(fd, uid, gid)` directly on the open file descriptor before `rename`.
     - Never pass untrusted input through a shell (`Command::new` with direct args only).
     - Pass `XDG_RUNTIME_DIR` and `DBUS_SESSION_BUS_ADDRESS` via `/usr/bin/env` *after* `runuser -u <user> --` so both `systemd-run --user` (Syncthing) and `notify-send` work cleanly.
     - Stop/start Docker containers in parallel batches (`docker stop -t 3 ...`, `docker start ...`, `docker pause/unpause ...`) and re-read `ACAD/online` before exiting `apply_policy` (loop up to 2 attempts).
     - Thermal profile (`platform_profile`) policy: `auto` -> `balanced` (AC) / `quiet` (BAT); `powersave` -> `quiet`; `performance` -> `performance`.
     - Manage Docker and optional Syncthing ONLY on actual `last_effective_profile` transitions.
   - **`loq-power-monitor` (user service, `/usr/local/libexec/loq-power-monitor`):**
     - NEVER invoke `nvidia-smi` or `docker` during telemetry collection.
     - Discover `k10temp` and `amdgpu` hwmon directories dynamically by scanning `/sys/class/hwmon/hwmon*/name`.
     - Run a lightweight AC mismatch safety check (read `ACAD/online` every 2s, wait 2s on transition, call `sudo -n /usr/local/libexec/loq-power-helper apply` ONLY if `mode == "auto"` and `last_effective_profile` disagrees).
     - For `charge_limit_pct` in `{85, 90, 95}` while on AC, invoke `sudo -n /usr/local/libexec/loq-power-helper sync-charge-limit` ONLY when a hysteresis flip is actually needed (`cap >= limit && cons == 0` or `cap <= limit - 5 && cons == 1`).

2. **Kernel Module (C DKMS — `kmod/loq_gamezone_wmi.c`):**
   - Optional; only installed when WMI GUID `"887B54E3-DDDC-4B2C-8B88-68A26A8835D0"` (`\_SB_.GZFD.WMAA`) and DKMS/kernel headers are present.
   - Method IDs: `0x2C` (`SetSmartFanMode`), `0x2D` (`GetSmartFanMode`); values: `1 = quiet` (Blue), `2 = balanced` (White), `3 = performance` (Red).
   - Must handle both `ACPI_TYPE_INTEGER` and `ACPI_TYPE_BUFFER` outputs and always `kfree(out.pointer)`.
   - Must use kernel 6.8+ `wmi_driver` signatures (`probe(struct wmi_device *, const void *)`, `void remove(struct wmi_device *)`) and serialize WMI calls with `struct mutex`.

3. **Desktop GUI (Python — `src/`, `bin/loq-power-manager`):**
   - **MUST use `#!/usr/bin/python3`** (system Python 3.10). NEVER use `#!/usr/bin/env python3`, to avoid conda/pyenv/asdf Python installations missing `gi`/`cairo`.
   - **GTK 4.6+ / Libadwaita 1.1.7 compatibility:** Avoid Adw 1.4+ widgets (`Adw.SwitchRow`, `Adw.SpinRow`, `Adw.ToolbarView`, `Adw.NavigationView`, `Adw.AlertDialog`) so it runs natively on Ubuntu 22.04 LTS.
   - Throttle `nvidia-smi` polling in the GUI to every 10s (every 5th 2s tick) and NEVER invoke it unless `/sys/bus/pci/devices/0000:01:00.0/power/runtime_status == "active"`.
   - Hide optional integrations (e.g. Syncthing switch) when their binary is not installed (`shutil.which`).
   - Run all `docker` and `sudo` calls on background threads (`threading.Thread` + `GLib.idle_add`).

4. **Shared Data Contracts (Must Stay in Sync):**
   - **`~/.config/loq-power-manager/config.json`:** `mode`, `bat_max_freq_khz`, `conservation_mode`, `charge_limit_pct`, `internal_backlight_off` (default `false`), `wifi_power_save_on_bat` (default `false`), `docker_manage_on_battery` (default `true`), `docker_action` (`"stop"`/`"pause"`), `docker_excluded_containers`, `syncthing_manage_on_battery` (default `false`), `monitor_enabled`, `monitor_interval_sec`, `notifications_enabled`.
   - **`~/.local/share/loq-power-manager/state.json`:** `last_effective_profile`, `auto_managed_containers`, `auto_managed_docker_action`, `syncthing_stopped_by_us`.
   - **`~/.local/share/loq-power-manager/history.db` (SQLite WAL, 7-day retention):**
     - `samples(ts INTEGER PRIMARY KEY, ac_online INTEGER, bat_pct REAL, bat_watts REAL, igpu_watts REAL, cpu_temp REAL, cpu_mhz REAL, ram_pct REAL, swap_pct REAL, nv_active INTEGER)`
     - `proc_samples(ts INTEGER, comm TEXT, cpu_pct REAL, ram_mb REAL)` with index `idx_proc_ts`.

5. **System Integration (`config/`, `systemd/`, `install.sh`):**
   - Never hardcode usernames or repo paths; require non-root `SUDO_USER` and substitute `@PROJECT_DIR@` into `.desktop` during installation.
   - Avoid `systemctl list-unit-files | grep -q` under `set -euo pipefail` (causes `SIGPIPE`/141); use `systemctl list-unit-files <unit> --no-legend`.
   - Keep `-o DPkg::Lock::Timeout=60` on `apt-get` calls.
   - `config/99-loq-power.rules` must use `ACTION=="change", SUBSYSTEM=="power_supply", ENV{POWER_SUPPLY_TYPE}=="Mains", RUN+="/usr/bin/systemctl start --no-block loq-power-apply.service"`.
   - `systemd/loq-power-apply.service` must declare `After=multi-user.target tlp.service docker.service systemd-backlight@backlight:nvidia_wmi_ec_backlight.service` to avoid ordering cycles with `tlp.service`.
   - `/etc/sudoers.d/loq-power-manager` MUST explicitly whitelist each allowed helper command + argument and be validated with `visudo -cf` before installing.
