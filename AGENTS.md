(The unified entry point)

# Main Project Context
**LOQ Power Manager** is a native hybrid power-management suite and desktop app for **Lenovo LOQ / Legion** laptops (tested on **LOQ 15APH8**, AMD Ryzen `amd-pstate-epp` + Radeon iGPU + NVIDIA dGPU) running **Ubuntu 22.04 LTS** (kernel `6.8`, adaptable to newer kernels and similar hardware).

**Tech Stack:**
* **System & Background Layer (Rust, zero external crates):**
  * `rust/src/bin/loq_power_helper.rs` (privileged root helper installed to `/usr/local/libexec/loq-power-helper` with explicit `sudoers` whitelist)
  * `rust/src/bin/loq_power_monitor.rs` (user systemd daemon installed to `/usr/local/libexec/loq-power-monitor`, linking only system `libsqlite3`, ~1–2 MB RAM)
* **Kernel Module (C, DKMS — optional):** `kmod/loq_gamezone_wmi.c` (`loq-gamezone-wmi/1.0`, exposes `/sys/firmware/acpi/platform_profile` for Lenovo `Fn+Q` modes when GameZone WMI GUID `887B54E3-DDDC-4B2C-8B88-68A26A8835D0` is present)
* **Desktop GUI (on-demand only, zero Python in background):** System Python 3.10 (`/usr/bin/python3`) + GTK 4.6 + Libadwaita 1.1.7 + Cairo
* **OS Power Backend:** Native Ubuntu TLP `1.5.0` + `systemd` + `udev`

**Key Commands:**
* Test & build Rust binaries: `cd rust && cargo test && cargo build --release`
* Install updated Rust binaries locally: `install -m 0755 rust/target/release/loq-power-{helper,monitor} bin/`
* Install / update system components: `sudo ./install.sh` (pass `--rebuild` to force Rust rebuild)
* Update only root helper: `sudo install -o root -g root -m 0755 bin/loq-power-helper /usr/local/libexec/loq-power-helper`
* Check current hardware status: `sudo -n /usr/local/libexec/loq-power-helper status`
* Launch desktop app: `./bin/loq-power-manager`
* Uninstall system components: `sudo ./uninstall.sh`

**Routing for the Agent:**
* For product requirements and escalation rules, read `.agents/prd.md`.
* For technical rules, security invariants, and compatibility constraints, read `.agents/architecture.md`.
* To see current state, completed milestones, and next ideas, read `.agents/progress.md`.
* For repeatable development and deployment workflows, read `.agents/skills.md`.

**Operating Rules for AI Agents:**
* **Testing Space (`.agent_scratch/`):** If you need to create test scripts, temporary patches, temporary JSON output files, or any other disposable file to validate logic, you must create them **exclusively inside the `.agent_scratch/` folder**.
* **Mandatory Cleanup:** Once you finish your tests or have resolved the assigned task, it is your responsibility to delete the files you have generated inside `.agent_scratch/` to keep the workspace clean. This folder is already ignored in `.gitignore`.
* **No interactive `sudo`:** Only `sudo -n /usr/local/libexec/loq-power-helper <whitelisted-args>` runs passwordless. Provide exact commands for the user to run in another terminal for any other privileged action.
