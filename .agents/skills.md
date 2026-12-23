(Agent workflows and processes)

# Workflows (Skills)

* **If you modify Rust code (`rust/`):**
  1. Keep `[dependencies]` empty in `rust/Cargo.toml`.
  2. Run `cd rust && cargo test && cargo build --release`.
  3. Install binaries locally:
     `install -m 0755 rust/target/release/loq-power-helper rust/target/release/loq-power-monitor bin/`
  4. Ask the user to update `/usr/local/libexec/` and restart the daemon:
     `sudo install -o root -g root -m 0755 bin/loq-power-helper bin/loq-power-monitor /usr/local/libexec/ && systemctl --user restart loq-power-monitor.service`

* **If you add a new `loq-power-helper` subcommand or argument:**
  1. Add strict validation in `rust/src/bin/loq_power_helper.rs`.
  2. Add the wrapper function in `src/backend.py`.
  3. Add the exact command+arg entry to `/etc/sudoers.d/loq-power-manager` inside `install.sh` and validate the template with `/usr/sbin/visudo -cf` using a temp file inside `.agent_scratch/`.

* **If you modify the kernel module (`kmod/loq_gamezone_wmi.c`):**
  1. Test-compile cleanly against running headers: `make -C kmod && modinfo kmod/loq_gamezone_wmi.ko`.
  2. Clean build artifacts so DKMS receives a clean tree: `make -C kmod clean`.
  3. Instruct the user to re-run `sudo ./install.sh` to rebuild/reinstall DKMS `loq-gamezone-wmi/1.0`.

* **If you modify Python GUI files (`src/`, `bin/loq-power-manager`):**
  1. Use `/usr/bin/python3` ONLY (never `env python3`) and strictly GTK 4.6 / Libadwaita 1.1.7 widgets.
  2. Run `/usr/bin/python3 -m py_compile` on all modified files.
  3. Run a non-interactive smoke test verifying all 4 pages (`power`, `docker`, `history`, `settings`) instantiate and exit cleanly with code `0`.

* **If you modify `config.json`, `state.json`, or SQLite (`history.db`) schemas:**
  Update BOTH sides in lockstep:
  - Config/State: `rust/src/config.rs` + `src/config.py` + `config/default-config.json`.
  - SQLite: `rust/src/sqlite.rs` + `src/history.py`.
  Verify end-to-end by running `bin/loq-power-monitor --once` and reading the new row back with Python `HistoryStore`.

* **If you modify `install.sh` or `uninstall.sh`:**
  1. Always run `bash -n install.sh uninstall.sh`.
  2. Never use `cmd | grep -q` under `set -euo pipefail` (risk of `SIGPIPE`/141).
  3. Keep `DPkg::Lock::Timeout=60` on `apt-get` commands.
  4. Never hardcode usernames, home directories, or absolute repo paths.
