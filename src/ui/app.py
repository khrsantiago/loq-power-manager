"""GTK 4.6 / Libadwaita 1.1.7 Desktop App for LOQ Power Manager."""

import shutil
import threading
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

import backend
import config
import docker_mgr
import telemetry
from history import HistoryStore
from ui.chart import PowerChart


def _format_hours(hours: Optional[float]) -> str:
    if hours is None or hours <= 0:
        return "—"
    total_min = int(round(hours * 60))
    h, m = divmod(total_min, 60)
    if h == 0:
        return f"{m} min"
    return f"{h} h {m:02d} min"


class LoqPowerWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="LOQ Power Manager")
        self.set_default_size(820, 720)

        self.cfg = config.load_config()
        self.history = HistoryStore()
        self.live_sampler = telemetry.ProcessSampler()
        self.live_sampler.sample(top_n=10)  # prime baseline

        self._updating_ui = False
        self._docker_rows: List[Gtk.Widget] = []
        self._app_rows: List[Gtk.Widget] = []
        self._refresh_timer_id: Optional[int] = None
        self._docker_busy = False
        self._history_hours = 24.0
        self._apps_view = "live"  # live | bat_24h | all_24h
        self._last_live_procs: List[Dict[str, object]] = []
        self._live_tick = 0
        self._cached_nv_watts: Optional[float] = None

        self._build_ui()
        self._sync_controls_from_config()
        self._refresh_live()
        self._refresh_docker_async()
        self._refresh_history()

        self._refresh_timer_id = GLib.timeout_add_seconds(2, self._on_tick)
        self.connect("close-request", self._on_close_request)

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(root_box)
        self.set_content(self.toast_overlay)

        # HeaderBar + ViewSwitcherTitle (Adw 1.1 compatible)
        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        self.stack.set_vexpand(True)

        switcher_title = Adw.ViewSwitcherTitle()
        switcher_title.set_stack(self.stack)
        switcher_title.set_title("LOQ Power Manager")
        header.set_title_widget(switcher_title)

        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Refresh data")
        refresh_btn.connect("clicked", self._on_manual_refresh)
        header.pack_end(refresh_btn)

        root_box.append(header)
        root_box.append(self.stack)

        # Responsive bottom switcher bar
        switcher_bar = Adw.ViewSwitcherBar()
        switcher_bar.set_stack(self.stack)
        switcher_title.bind_property("title-visible", switcher_bar, "reveal", 0)
        root_box.append(switcher_bar)

        # 4 Pages
        p1 = self.stack.add_titled(self._build_power_page(), "power", "Power")
        p1.set_icon_name("battery-good-symbolic")

        p2 = self.stack.add_titled(self._build_docker_page(), "docker", "Docker")
        p2.set_icon_name("system-run-symbolic")

        p3 = self.stack.add_titled(self._build_history_page(), "history", "Usage")
        p3.set_icon_name("utilities-system-monitor-symbolic")

        p4 = self.stack.add_titled(self._build_settings_page(), "settings", "Settings")
        p4.set_icon_name("emblem-system-symbolic")

        self.stack.connect("notify::visible-child-name", self._on_page_changed)

    # ---------- Helpers ----------

    def _toast(self, message: str, timeout: int = 3) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)

    def _make_switch_row(self, title: str, subtitle: str, callback) -> tuple:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        sw = Gtk.Switch()
        sw.set_valign(Gtk.Align.CENTER)
        sw.connect("state-set", callback)
        row.add_suffix(sw)
        row.set_activatable_widget(sw)
        return row, sw

    def _run_bg(self, fn, on_done) -> None:
        def worker() -> None:
            result = fn()
            GLib.idle_add(on_done, result)

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Page 1: Power ----------

    def _build_power_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # Backend setup banner group (visible only if install.sh hasn't been run)
        self.setup_banner_group = Adw.PreferencesGroup()
        self.setup_banner_row = Adw.ActionRow(
            title="System setup pending",
            subtitle=f"Run in a terminal: sudo {config.PROJECT_DIR}/install.sh",
        )
        warn_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        self.setup_banner_row.add_prefix(warn_icon)
        self.setup_banner_group.add(self.setup_banner_row)
        self.setup_banner_group.set_visible(not backend.is_backend_ready())
        page.add(self.setup_banner_group)

        # Live telemetry group
        tel_group = Adw.PreferencesGroup(title="Live Status")
        self.row_power_state = Adw.ActionRow(title="Power and Battery", subtitle="Reading…")
        self.row_power_state.add_prefix(Gtk.Image.new_from_icon_name("battery-good-symbolic"))
        self.lbl_watts = Gtk.Label(label="— W")
        self.lbl_watts.add_css_class("title-2")
        self.row_power_state.add_suffix(self.lbl_watts)
        tel_group.add(self.row_power_state)

        self.row_cpu = Adw.ActionRow(title="Processor (CPU)", subtitle="Reading…")
        self.row_cpu.add_prefix(Gtk.Image.new_from_icon_name("cpu-symbolic"))
        self.lbl_cpu_temp = Gtk.Label(label="— °C")
        self.lbl_cpu_temp.add_css_class("heading")
        self.row_cpu.add_suffix(self.lbl_cpu_temp)
        tel_group.add(self.row_cpu)

        self.row_gpu = Adw.ActionRow(title="Graphics (iGPU / dGPU)", subtitle="Reading…")
        self.row_gpu.add_prefix(Gtk.Image.new_from_icon_name("video-display-symbolic"))
        self.lbl_gpu_status = Gtk.Label(label="—")
        self.row_gpu.add_suffix(self.lbl_gpu_status)
        tel_group.add(self.row_gpu)

        self.row_mem = Adw.ActionRow(title="Memory (RAM and Swap)", subtitle="Reading…")
        self.lbl_mem_pct = Gtk.Label(label="— %")
        self.row_mem.add_suffix(self.lbl_mem_pct)
        tel_group.add(self.row_mem)
        page.add(tel_group)

        # Power mode selector group
        mode_group = Adw.PreferencesGroup(
            title="Power Mode",
            description="Automatic mode switches seamlessly when plugging or unplugging the charger.",
        )
        self.mode_buttons: Dict[str, Gtk.CheckButton] = {}
        anchor: Optional[Gtk.CheckButton] = None
        modes = [
            ("auto", "Automatic (Recommended)", "Battery: power saver + Blue LED · AC: max CPU + White LED."),
            ("performance", "Max Performance", "Full CPU boost + EPP performance + Red LED (manual only)."),
            ("powersave", "Max Power Saver", "Capped CPU + EPP power + PCIe powersupersave + Blue LED."),
        ]
        for key, title, subtitle in modes:
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            rb = Gtk.CheckButton()
            if anchor is None:
                anchor = rb
            else:
                rb.set_group(anchor)
            rb.set_valign(Gtk.Align.CENTER)
            rb.connect("toggled", self._on_mode_toggled, key)
            row.add_prefix(rb)
            row.set_activatable_widget(rb)
            mode_group.add(row)
            self.mode_buttons[key] = rb
        page.add(mode_group)

        # Quick hardware toggles
        quick_group = Adw.PreferencesGroup(title="Lenovo Hardware Controls")

        # Fn+Q Thermal profile selector (requires loq_gamezone_wmi DKMS)
        self.row_thermal = Adw.ActionRow(
            title="Fn + Q Thermal Profile",
            subtitle="Auto uses Blue on battery and White on AC. Red is manual only.",
        )
        thermal_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        thermal_box.set_valign(Gtk.Align.CENTER)
        self.thermal_buttons: Dict[str, Gtk.ToggleButton] = {}
        t_anchor: Optional[Gtk.ToggleButton] = None
        for t_key, t_lbl in (("quiet", "Blue"), ("balanced", "White"), ("performance", "Red")):
            tb = Gtk.ToggleButton(label=t_lbl)
            if t_anchor is None:
                t_anchor = tb
            else:
                tb.set_group(t_anchor)
            tb.set_tooltip_text(
                {
                    "quiet": "Quiet (Blue LED)",
                    "balanced": "Balanced (White LED)",
                    "performance": "Performance (Red LED)",
                }[t_key]
            )
            tb.connect("toggled", self._on_thermal_toggled, t_key)
            thermal_box.append(tb)
            self.thermal_buttons[t_key] = tb
        self.row_thermal.add_suffix(thermal_box)
        quick_group.add(self.row_thermal)

        # Configurable charge limit ComboRow (80% native EC, 85-95% via Rust daemon)
        charge_labels = [label for _, label in config.CHARGE_LIMIT_PRESETS]
        self.combo_charge_quick = Adw.ComboRow(
            title="Battery Charge Limit",
            subtitle="80% uses native EC cutoff; 85–95% is software-regulated with 5% hysteresis.",
        )
        self.combo_charge_quick.set_model(Gtk.StringList.new(charge_labels))
        self.combo_charge_quick.connect("notify::selected", self._on_charge_limit_changed)
        quick_group.add(self.combo_charge_quick)

        row_bl, self.sw_backlight_quick = self._make_switch_row(
            "Turn off internal display backlight",
            "Useful when using only an external monitor or a damaged internal panel.",
            self._on_backlight_toggled,
        )
        quick_group.add(row_bl)
        page.add(quick_group)

        return page

    # ---------- Page 2: Docker ----------

    def _build_docker_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        policy_group = Adw.PreferencesGroup(
            title="Docker Policy on Battery",
            description="Containers marked 'On saver' are stopped or paused when entering power saver mode.",
        )
        row_mgr, self.sw_docker_manage = self._make_switch_row(
            "Manage Docker automatically",
            "Stops or pauses running containers on unplug and restores them on AC reconnect.",
            self._on_docker_manage_toggled,
        )
        policy_group.add(row_mgr)

        self.combo_docker_action = Adw.ComboRow(
            title="Action in power saver mode",
            subtitle="Stop frees RAM and reduces swap; Pause resumes faster.",
        )
        self.combo_docker_action.set_model(
            Gtk.StringList.new(["Stop (saves RAM & battery)", "Pause (fast resume)"])
        )
        self.combo_docker_action.connect("notify::selected", self._on_docker_action_changed)
        policy_group.add(self.combo_docker_action)

        actions_row = Adw.ActionRow(title="Manual actions", subtitle="Immediate control over managed containers")
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)

        btn_stop_all = Gtk.Button(label="Apply saver")
        btn_stop_all.connect("clicked", self._on_docker_apply_now)
        btn_restore = Gtk.Button(label="Resume")
        btn_restore.connect("clicked", self._on_docker_restore_now)
        btn_reload = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        btn_reload.set_tooltip_text("Refresh container list")
        btn_reload.connect("clicked", lambda _b: self._refresh_docker_async())

        btn_box.append(btn_stop_all)
        btn_box.append(btn_restore)
        btn_box.append(btn_reload)
        actions_row.add_suffix(btn_box)
        policy_group.add(actions_row)
        page.add(policy_group)

        self.docker_list_group = Adw.PreferencesGroup(
            title="Detected containers",
            description="Loading Docker containers…",
        )
        page.add(self.docker_list_group)
        return page

    # ---------- Page 3: Usage & History ----------

    def _build_history_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # Summary KPIs
        sum_group = Adw.PreferencesGroup(title="Period Summary")
        self.row_summary = Adw.ActionRow(
            title="Average power draw",
            subtitle="Waiting for data from the background monitor…",
        )
        sum_group.add(self.row_summary)

        # Range selector row
        range_row = Adw.ActionRow(title="Time window")
        range_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        range_box.set_valign(Gtk.Align.CENTER)
        self._range_buttons: Dict[float, Gtk.ToggleButton] = {}
        first_rb: Optional[Gtk.ToggleButton] = None
        for hrs, label in ((2.0, "2 h"), (12.0, "12 h"), (24.0, "24 h"), (168.0, "7 d")):
            tb = Gtk.ToggleButton(label=label)
            if first_rb is None:
                first_rb = tb
            else:
                tb.set_group(first_rb)
            if hrs == self._history_hours:
                tb.set_active(True)
            tb.connect("toggled", self._on_history_range_toggled, hrs)
            range_box.append(tb)
            self._range_buttons[hrs] = tb
        range_row.add_suffix(range_box)
        sum_group.add(range_row)
        page.add(sum_group)

        # Chart group
        chart_group = Adw.PreferencesGroup(title="Power Draw (W) and Battery (%) History")
        self.chart = PowerChart()
        chart_group.add(self.chart)
        page.add(chart_group)

        # Top apps group
        apps_group = Adw.PreferencesGroup(
            title="Top Consuming Apps",
            description="Grouped by process name (read-only /proc sampling, zero NVIDIA GPU wakeups).",
        )
        view_row = Adw.ActionRow(title="View")
        view_combo = Gtk.ComboBoxText()
        view_combo.append("live", "Live now")
        view_combo.append("bat_24h", "On battery (period)")
        view_combo.append("all_24h", "All (period)")
        view_combo.set_active_id("live")
        view_combo.set_valign(Gtk.Align.CENTER)
        view_combo.connect("changed", self._on_apps_view_changed)
        view_row.add_suffix(view_combo)
        apps_group.add(view_row)

        self.apps_list_group = Adw.PreferencesGroup()
        page.add(apps_group)
        page.add(self.apps_list_group)

        # Monitor service controls
        mon_group = Adw.PreferencesGroup(title="Background Monitor")
        row_mon, self.sw_monitor = self._make_switch_row(
            "Automatic logging every 60 s (Rust)",
            "Native Rust daemon storing samples in SQLite (7-day retention, ~1–2 MB RAM).",
            self._on_monitor_toggled,
        )
        mon_group.add(row_mon)

        clear_row = Adw.ActionRow(
            title="Local history",
            subtitle="Deletes all samples stored in history.db.",
        )
        btn_clear = Gtk.Button(label="Clear history")
        btn_clear.set_valign(Gtk.Align.CENTER)
        btn_clear.add_css_class("destructive-action")
        btn_clear.connect("clicked", self._on_clear_history)
        clear_row.add_suffix(btn_clear)
        mon_group.add(clear_row)
        page.add(mon_group)

        return page

    # ---------- Page 4: Settings ----------

    def _build_settings_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        cpu_group = Adw.PreferencesGroup(title="CPU on Battery")
        self.combo_bat_freq = Adw.ComboRow(
            title="Max CPU frequency on battery",
            subtitle="Capping turbo spikes saves battery without hurting day-to-day responsiveness.",
        )
        self.combo_bat_freq.set_model(Gtk.StringList.new([label for _, label in config.FREQ_PRESETS]))
        self.combo_bat_freq.connect("notify::selected", self._on_bat_freq_changed)
        cpu_group.add(self.combo_bat_freq)
        page.add(cpu_group)

        svc_group = Adw.PreferencesGroup(title="Optional Services on Battery")
        row_sync, self.sw_syncthing = self._make_switch_row(
            "Stop Syncthing on battery",
            "Stops syncthing on unplug and restarts it cleanly when AC is reconnected.",
            self._on_syncthing_toggled,
        )
        svc_group.add(row_sync)
        svc_group.set_visible(shutil.which("syncthing") is not None)
        page.add(svc_group)

        hw_group = Adw.PreferencesGroup(title="Hardware, Network, and Notifications")
        row_wifi, self.sw_wifi = self._make_switch_row(
            "Wi-Fi power saving (TLP)",
            "Enables WIFI_PWR_ON_BAT=on. Disable if you experience dropouts or hotspot issues.",
            self._on_wifi_toggled,
        )
        hw_group.add(row_wifi)

        row_bl, self.sw_backlight_settings = self._make_switch_row(
            "Turn off internal display backlight",
            "Sets brightness=0 and bl_power=4 (only for external-monitor or damaged-panel setups).",
            self._on_backlight_toggled,
        )
        hw_group.add(row_bl)

        self.combo_charge_settings = Adw.ComboRow(
            title="Battery Charge Limit",
            subtitle="80% native Lenovo EC; 85–95% regulated by loq-power-monitor (5% hysteresis).",
        )
        self.combo_charge_settings.set_model(
            Gtk.StringList.new([label for _, label in config.CHARGE_LIMIT_PRESETS])
        )
        self.combo_charge_settings.connect("notify::selected", self._on_charge_limit_changed)
        hw_group.add(self.combo_charge_settings)

        row_notif, self.sw_notif = self._make_switch_row(
            "Notifications on mode switch",
            "Shows a desktop notification when switching between Performance and Power Saver.",
            self._on_notif_toggled,
        )
        hw_group.add(row_notif)
        page.add(hw_group)

        # System installation status
        status_group = Adw.PreferencesGroup(
            title="System Status",
            description="Native Rust backend and monitor + TLP.",
        )
        self.row_sys_status = Adw.ActionRow(title="Components", subtitle="Checking…")
        status_group.add(self.row_sys_status)

        cmd_row = Adw.ActionRow(
            title="Install / repair backend",
            subtitle=f"sudo {config.PROJECT_DIR}/install.sh",
        )
        status_group.add(cmd_row)

        uninst_row = Adw.ActionRow(
            title="Uninstall system components",
            subtitle=f"sudo {config.PROJECT_DIR}/uninstall.sh",
        )
        status_group.add(uninst_row)
        page.add(status_group)

        return page

    # ---------- Config Sync ----------

    def _sync_controls_from_config(self) -> None:
        self._updating_ui = True
        try:
            mode = self.cfg.get("mode", "auto")
            if mode in self.mode_buttons:
                self.mode_buttons[mode].set_active(True)

            limit = int(self.cfg.get("charge_limit_pct", 80 if self.cfg.get("conservation_mode", True) else 100))
            limit_idx = 0
            for i, (val, _) in enumerate(config.CHARGE_LIMIT_PRESETS):
                if val == limit:
                    limit_idx = i
                    break
            self.combo_charge_quick.set_selected(limit_idx)
            self.combo_charge_settings.set_selected(limit_idx)

            bl_off = bool(self.cfg.get("internal_backlight_off", False))
            self.sw_backlight_quick.set_active(bl_off)
            self.sw_backlight_settings.set_active(bl_off)

            self.sw_docker_manage.set_active(bool(self.cfg.get("docker_manage_on_battery", True)))
            self.combo_docker_action.set_selected(0 if self.cfg.get("docker_action", "stop") == "stop" else 1)

            self.sw_syncthing.set_active(bool(self.cfg.get("syncthing_manage_on_battery", False)))
            self.sw_wifi.set_active(bool(self.cfg.get("wifi_power_save_on_bat", False)))
            self.sw_notif.set_active(bool(self.cfg.get("notifications_enabled", True)))
            self.sw_monitor.set_active(bool(self.cfg.get("monitor_enabled", True)))

            cur_freq = int(self.cfg.get("bat_max_freq_khz", 2400000))
            freq_idx = 1
            for i, (val, _) in enumerate(config.FREQ_PRESETS):
                if val == cur_freq:
                    freq_idx = i
                    break
            self.combo_bat_freq.set_selected(freq_idx)
        finally:
            self._updating_ui = False

    def _save_and_apply_async(self, apply_system: bool = True, notify_ok: Optional[str] = None) -> None:
        config.save_config(self.cfg)
        if not apply_system:
            if notify_ok:
                self._toast(notify_ok)
            return

        if not backend.is_backend_ready():
            self._toast("Saved. Run install.sh with sudo to apply to hardware.")
            return

        def done(res) -> bool:
            ok, msg = res
            if ok:
                if notify_ok:
                    self._toast(notify_ok)
                self._refresh_live()
            else:
                self._toast(f"Failed to apply: {msg}", timeout=5)
            return False

        self._run_bg(backend.apply_config, done)

    # ---------- Event Handlers ----------

    def _on_mode_toggled(self, btn: Gtk.CheckButton, mode: str) -> None:
        if self._updating_ui or not btn.get_active():
            return
        self.cfg["mode"] = mode
        config.save_config(self.cfg)
        if not backend.is_backend_ready():
            self._toast("Mode saved. Run install.sh with sudo to activate it.")
            return

        def done(res) -> bool:
            ok, msg = res
            if ok:
                labels = {"auto": "Automatic", "performance": "Max Performance", "powersave": "Max Power Saver"}
                self._toast(f"Mode switched to {labels.get(mode, mode)}")
                self._refresh_live()
                self._refresh_docker_async()
            else:
                self._toast(f"Error switching mode: {msg}", timeout=5)
            return False

        self._run_bg(lambda: backend.set_mode(mode), done)

    def _on_thermal_toggled(self, btn: Gtk.ToggleButton, profile: str) -> None:
        if self._updating_ui or not btn.get_active():
            return
        if not backend.is_backend_ready():
            self._toast("Run install.sh with sudo to enable Fn+Q control.")
            return

        labels = {"quiet": "Blue (Quiet)", "balanced": "White (Balanced)", "performance": "Red (Performance)"}

        def done(res) -> bool:
            ok, msg = res
            if ok:
                self._toast(f"Thermal profile: {labels.get(profile, profile)}")
                self._refresh_live()
            else:
                self._toast(f"Failed to switch thermal profile: {msg}", timeout=4)
            return False

        self._run_bg(lambda: backend.set_thermal(profile), done)

    def _on_charge_limit_changed(self, combo: Adw.ComboRow, _pspec) -> None:
        if self._updating_ui:
            return
        idx = combo.get_selected()
        if not (0 <= idx < len(config.CHARGE_LIMIT_PRESETS)):
            return
        limit = config.CHARGE_LIMIT_PRESETS[idx][0]
        self.cfg["charge_limit_pct"] = limit
        self.cfg["conservation_mode"] = limit <= 80
        self._updating_ui = True
        self.combo_charge_quick.set_selected(idx)
        self.combo_charge_settings.set_selected(idx)
        self._updating_ui = False
        config.save_config(self.cfg)

        if backend.is_backend_ready():
            def done(res) -> bool:
                ok, msg = res
                self._toast(f"Charge limit set to {limit}%" if ok else f"Error: {msg}")
                self._refresh_live()
                return False

            self._run_bg(lambda: backend.set_charge_limit(limit), done)
        else:
            self._toast("Saved (run install.sh to apply to hardware).")

    def _on_backlight_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["internal_backlight_off"] = bool(state)
        self._updating_ui = True
        self.sw_backlight_quick.set_active(bool(state))
        self.sw_backlight_settings.set_active(bool(state))
        self._updating_ui = False
        config.save_config(self.cfg)

        if backend.is_backend_ready():
            def done(res) -> bool:
                ok, msg = res
                self._toast("Internal backlight updated" if ok else f"Error: {msg}")
                self._refresh_live()
                return False

            self._run_bg(lambda: backend.set_backlight(bool(state)), done)
        else:
            self._toast("Saved (run install.sh to apply to backlight).")
        return False

    def _on_docker_manage_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["docker_manage_on_battery"] = bool(state)
        self._save_and_apply_async(apply_system=False, notify_ok="Docker policy updated")
        return False

    def _on_docker_action_changed(self, combo: Adw.ComboRow, _pspec) -> None:
        if self._updating_ui:
            return
        idx = combo.get_selected()
        self.cfg["docker_action"] = "stop" if idx == 0 else "pause"
        self._save_and_apply_async(apply_system=False, notify_ok="Docker action updated")

    def _on_docker_apply_now(self, _btn: Gtk.Button) -> None:
        if self._docker_busy:
            return
        self._docker_busy = True
        action = self.cfg.get("docker_action", "stop")
        excluded = list(self.cfg.get("docker_excluded_containers", []))
        self._toast("Applying power saver to containers…")

        def done(affected: List[str]) -> bool:
            self._docker_busy = False
            if affected:
                verb = "stopped" if action == "stop" else "paused"
                self._toast(f"{len(affected)} containers {verb}")
            else:
                self._toast("No running containers to manage")
            self._refresh_docker_async()
            return False

        self._run_bg(lambda: docker_mgr.apply_battery_policy(action, excluded), done)

    def _on_docker_restore_now(self, _btn: Gtk.Button) -> None:
        if self._docker_busy:
            return
        self._docker_busy = True
        self._toast("Resuming managed containers…")

        def done(restored: List[str]) -> bool:
            self._docker_busy = False
            if restored:
                self._toast(f"{len(restored)} containers resumed")
            else:
                self._toast("No containers pending resume")
            self._refresh_docker_async()
            return False

        self._run_bg(docker_mgr.restore_managed_containers, done)

    def _on_bat_freq_changed(self, combo: Adw.ComboRow, _pspec) -> None:
        if self._updating_ui:
            return
        idx = combo.get_selected()
        if 0 <= idx < len(config.FREQ_PRESETS):
            self.cfg["bat_max_freq_khz"] = config.FREQ_PRESETS[idx][0]
            self._save_and_apply_async(apply_system=True, notify_ok="Battery CPU frequency limit updated")

    def _on_syncthing_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["syncthing_manage_on_battery"] = bool(state)
        self._save_and_apply_async(apply_system=False, notify_ok="Syncthing setting saved")
        return False

    def _on_wifi_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["wifi_power_save_on_bat"] = bool(state)
        self._save_and_apply_async(apply_system=True, notify_ok="Wi-Fi power saving updated")
        return False

    def _on_notif_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["notifications_enabled"] = bool(state)
        self._save_and_apply_async(apply_system=False, notify_ok="Notifications updated")
        return False

    def _on_monitor_toggled(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._updating_ui:
            return False
        self.cfg["monitor_enabled"] = bool(state)
        config.save_config(self.cfg)
        if backend.is_monitor_unit_installed():
            def done(res) -> bool:
                ok, msg = res
                self._toast("Monitor updated" if ok else f"Warning: {msg}")
                return False

            self._run_bg(lambda: backend.set_monitor_service_enabled(bool(state)), done)
        else:
            self._toast("Preference saved (unit will be enabled by install.sh).")
        return False

    def _on_clear_history(self, _btn: Gtk.Button) -> None:
        self.history.clear_history()
        self._refresh_history()
        self._toast("History cleared")

    def _on_history_range_toggled(self, btn: Gtk.ToggleButton, hours: float) -> None:
        if btn.get_active():
            self._history_hours = hours
            self._refresh_history()

    def _on_apps_view_changed(self, combo: Gtk.ComboBoxText) -> None:
        active_id = combo.get_active_id()
        if active_id:
            self._apps_view = active_id
            self._refresh_apps_list()

    def _on_page_changed(self, stack: Adw.ViewStack, _pspec) -> None:
        name = stack.get_visible_child_name()
        if name == "docker":
            self._refresh_docker_async()
        elif name == "history":
            self._refresh_history()

    def _on_manual_refresh(self, _btn: Gtk.Button) -> None:
        self._refresh_live()
        page_name = self.stack.get_visible_child_name()
        if page_name == "docker":
            self._refresh_docker_async()
        elif page_name == "history":
            self._refresh_history()

    def _on_tick(self) -> bool:
        self._refresh_live()
        return True

    def _on_close_request(self, _win) -> bool:
        if self._refresh_timer_id is not None:
            GLib.source_remove(self._refresh_timer_id)
            self._refresh_timer_id = None
        return False

    # ---------- Refreshers ----------

    def _refresh_live(self) -> None:
        poll_nv = (self._live_tick % 5) == 0
        self._live_tick += 1
        snap = telemetry.get_snapshot(include_nvidia_smi=poll_nv)
        procs = self.live_sampler.sample(top_n=10)
        if procs:
            self._last_live_procs = procs

        ac = bool(snap["ac_online"])
        bat = snap["battery"]
        cpu = snap["cpu"]
        gpu = snap["gpu"]
        mem = snap["memory"]
        hw = snap["hardware"]

        self.setup_banner_group.set_visible(not bool(hw["helper_installed"]))

        # Battery row
        cap = bat["capacity"]
        status = bat["status"]
        pwr = bat["power_watts"]
        health = bat["health_pct"]
        cycles = bat["cycle_count"]
        eta = _format_hours(bat["est_hours"])
        src_str = "On AC Power" if ac else "On Battery"
        sub_parts = [src_str]
        if cap is not None:
            sub_parts.append(f"{cap}% ({status})")
        if eta != "—":
            sub_parts.append(f"≈ {eta}")
        if health is not None:
            sub_parts.append(f"Health {health}% · {cycles or 0} cycles")
        self.row_power_state.set_subtitle(" · ".join(sub_parts))
        self.lbl_watts.set_label(f"{pwr:.1f} W" if pwr is not None else "— W")

        # CPU row
        avg_mhz = cpu["avg_mhz"]
        max_mhz = cpu["scaling_max_mhz"]
        gov = cpu["governor"] or "—"
        epp = cpu["epp"] or "—"
        self.row_cpu.set_subtitle(
            f"Avg {avg_mhz or '—'} MHz (cap {max_mhz or '—'} MHz) · gov: {gov} · EPP: {epp}"
        )
        self.lbl_cpu_temp.set_label(f"{cpu['temp_c']:.0f} °C" if cpu["temp_c"] is not None else "— °C")

        # GPU row
        igpu_w = gpu["igpu_watts"]
        igpu_dpm = gpu["igpu_dpm_state"] or "—"
        nv_rt = gpu["nvidia_runtime_status"]
        if nv_rt == "active" and gpu["nvidia_watts"] is not None:
            self._cached_nv_watts = gpu["nvidia_watts"]
        elif nv_rt != "active":
            self._cached_nv_watts = None
        nv_w = self._cached_nv_watts
        nv_txt = f"dGPU active ({nv_w:.1f} W)" if (nv_rt == "active" and nv_w is not None) else f"dGPU {nv_rt}"
        self.row_gpu.set_subtitle(
            f"iGPU: {igpu_w:.2f} W ({igpu_dpm}) · {nv_txt}" if igpu_w is not None else f"iGPU: {igpu_dpm} · {nv_txt}"
        )
        self.lbl_gpu_status.set_label(gpu["nvidia_power_state"] or "—")

        # RAM / Swap row
        self.row_mem.set_subtitle(
            f"RAM: {mem['used_mb']:.0f} / {mem['total_mb']:.0f} MB · Swap: {mem['swap_used_mb']:.0f} / {mem['swap_total_mb']:.0f} MB"
            if mem["total_mb"]
            else "Unavailable"
        )
        self.lbl_mem_pct.set_label(f"{mem['pct']:.0f}%" if mem["pct"] is not None else "— %")

        # Sync Fn+Q thermal profile buttons from live kernel state
        thermal_sup = bool(hw.get("thermal_profile_supported"))
        thermal_cur = hw.get("thermal_profile")
        for key, tb in self.thermal_buttons.items():
            tb.set_sensitive(thermal_sup)
        if thermal_sup and thermal_cur in self.thermal_buttons:
            self._updating_ui = True
            self.thermal_buttons[str(thermal_cur)].set_active(True)
            self._updating_ui = False
            color_map = {"quiet": "Blue (Quiet)", "balanced": "White (Balanced)", "performance": "Red (Performance)"}
            self.row_thermal.set_subtitle(
                f"Active: {color_map.get(str(thermal_cur), thermal_cur)} · Auto uses Blue/White (Red is manual only)."
            )
        else:
            self.row_thermal.set_subtitle(
                f"Requires loq_gamezone_wmi DKMS module (run sudo {config.PROJECT_DIR}/install.sh)."
            )

        # System status on Settings page
        def _ok(flag: bool) -> str:
            return "✓" if flag else "✗"

        mon_ok = backend.get_monitor_service_active()
        self.row_sys_status.set_subtitle(
            f"TLP {_ok(bool(hw['tlp_installed']))} · Helper {_ok(bool(hw['helper_installed']))} · "
            f"Udev {_ok(bool(hw['udev_rule_installed']))} · Fn+Q WMI {_ok(thermal_sup)} · "
            f"S0ix {_ok(bool(hw['s0ix_configured']))} · Monitor {_ok(mon_ok)} · ASPM: {hw['pcie_aspm']}"
        )

        if self.stack.get_visible_child_name() == "history" and self._apps_view == "live":
            self._refresh_apps_list()

    def _refresh_docker_async(self) -> None:
        def fetch():
            containers, err = docker_mgr.list_containers()
            stats = docker_mgr.get_container_stats() if (not err and any(c["state"] == "running" for c in containers)) else {}
            return containers, stats, err

        def on_done(result) -> bool:
            containers, stats, err = result
            for row in self._docker_rows:
                self.docker_list_group.remove(row)
            self._docker_rows.clear()

            if err:
                self.docker_list_group.set_description(f"Docker unavailable: {err}")
                return False

            if not containers:
                self.docker_list_group.set_description("No containers found.")
                return False

            running_count = sum(1 for c in containers if c["state"] == "running")
            self.docker_list_group.set_description(
                f"{len(containers)} containers ({running_count} running). Check those managed in power saver mode."
            )

            excluded = set(self.cfg.get("docker_excluded_containers", []))
            for c in containers:
                name = c["name"]
                cstate = c["state"]
                project = c["project"]
                image = c["image"]
                st_info = stats.get(name)

                sub_parts = []
                if project:
                    sub_parts.append(f"Project: {project}")
                sub_parts.append(image)
                sub_parts.append(cstate.upper())
                if st_info:
                    sub_parts.append(f"CPU {st_info['cpu']} · {st_info['mem']}")

                row = Adw.ActionRow(title=name, subtitle=" · ".join(sub_parts))

                # Checkbox: managed in battery/power-save mode
                chk = Gtk.CheckButton(label="On saver")
                chk.set_active(name not in excluded)
                chk.set_valign(Gtk.Align.CENTER)
                chk.set_tooltip_text("When checked, this container is stopped or paused in power saver mode")
                chk.connect("toggled", self._on_container_policy_toggled, name)
                row.add_suffix(chk)

                # Switch: start / stop container directly
                sw = Gtk.Switch()
                sw.set_active(cstate == "running")
                sw.set_valign(Gtk.Align.CENTER)
                sw.set_tooltip_text("Start / Stop this container")
                sw.connect("state-set", self._on_container_switch, name, cstate)
                row.add_suffix(sw)

                self.docker_list_group.add(row)
                self._docker_rows.append(row)
            return False

        self._run_bg(fetch, on_done)

    def _on_container_policy_toggled(self, chk: Gtk.CheckButton, name: str) -> None:
        excluded = set(self.cfg.get("docker_excluded_containers", []))
        if chk.get_active():
            excluded.discard(name)
        else:
            excluded.add(name)
        self.cfg["docker_excluded_containers"] = sorted(excluded)
        config.save_config(self.cfg)

    def _on_container_switch(self, sw: Gtk.Switch, desired_running: bool, name: str, current_state: str) -> bool:
        sw.set_sensitive(False)

        def action():
            if desired_running:
                if current_state == "paused":
                    return docker_mgr.unpause_container(name)
                return docker_mgr.start_container(name)
            return docker_mgr.stop_container(name)

        def done(res) -> bool:
            ok, msg = res
            sw.set_sensitive(True)
            if ok:
                verb = "started" if desired_running else "stopped"
                self._toast(f"Container {name} {verb}")
            else:
                self._toast(f"Error with {name}: {msg}", timeout=4)
            self._refresh_docker_async()
            return False

        self._run_bg(action, done)
        return True  # Visual state updates on refresh after command finishes

    def _refresh_history(self) -> None:
        series = self.history.query_series(hours=self._history_hours)
        summary = self.history.query_summary(hours=self._history_hours)
        self.chart.set_series(series)

        cnt = int(summary["count"] or 0)
        if cnt == 0:
            self.row_summary.set_subtitle(
                "No samples in this period. Make sure the background monitor is active."
            )
        else:
            parts = [f"{cnt} samples"]
            if summary["bat_avg_w"] is not None:
                parts.append(f"Battery avg: {summary['bat_avg_w']:.1f} W (min {summary['bat_min_w']:.1f} / max {summary['bat_max_w']:.1f})")
            if summary["ac_avg_w"] is not None:
                parts.append(f"AC avg: {summary['ac_avg_w']:.1f} W")
            if summary["igpu_avg_w"] is not None:
                parts.append(f"iGPU: {summary['igpu_avg_w']:.2f} W")
            if summary["nv_active_pct"] is not None:
                parts.append(f"dGPU active: {summary['nv_active_pct']:.0f}%")
            self.row_summary.set_subtitle(" · ".join(parts))

        self._refresh_apps_list()

    def _refresh_apps_list(self) -> None:
        for row in self._app_rows:
            self.apps_list_group.remove(row)
        self._app_rows.clear()

        if self._apps_view == "live":
            items = self._last_live_procs[:10]
            if not items:
                r = Adw.ActionRow(title="Measuring processes…", subtitle="Wait 2 seconds.")
                self.apps_list_group.add(r)
                self._app_rows.append(r)
                return
            max_cpu = max([float(x["cpu_pct"]) for x in items] + [10.0])
            for p in items:
                row = Adw.ActionRow(
                    title=str(p["comm"]),
                    subtitle=f"{p['procs']} proc · RAM: {p['ram_mb']:.0f} MB",
                )
                bar = Gtk.ProgressBar()
                bar.set_valign(Gtk.Align.CENTER)
                bar.set_size_request(110, -1)
                bar.set_fraction(min(1.0, float(p["cpu_pct"]) / max_cpu))
                lbl = Gtk.Label(label=f"{p['cpu_pct']:.1f}%")
                lbl.set_width_chars(6)
                lbl.set_xalign(1.0)
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                box.append(bar)
                box.append(lbl)
                row.add_suffix(box)
                self.apps_list_group.add(row)
                self._app_rows.append(row)
        else:
            battery_only = self._apps_view == "bat_24h"
            items = self.history.query_top_apps(hours=self._history_hours, battery_only=battery_only, limit=10)
            if not items:
                label = "on battery" if battery_only else "in this period"
                r = Adw.ActionRow(
                    title="No historical records",
                    subtitle=f"Not enough samples {label} yet.",
                )
                self.apps_list_group.add(r)
                self._app_rows.append(r)
                return
            max_cpu = max([float(x["avg_cpu"]) for x in items] + [10.0])
            for p in items:
                row = Adw.ActionRow(
                    title=str(p["comm"]),
                    subtitle=f"Peak {p['peak_cpu']:.1f}% · Avg RAM {p['avg_ram_mb']:.0f} MB · seen {p['seen_pct']:.0f}% of time",
                )
                bar = Gtk.ProgressBar()
                bar.set_valign(Gtk.Align.CENTER)
                bar.set_size_request(110, -1)
                bar.set_fraction(min(1.0, float(p["avg_cpu"]) / max_cpu))
                lbl = Gtk.Label(label=f"{p['avg_cpu']:.1f}%")
                lbl.set_width_chars(6)
                lbl.set_xalign(1.0)
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                box.append(bar)
                box.append(lbl)
                row.add_suffix(box)
                self.apps_list_group.add(row)
                self._app_rows.append(row)


class LoqPowerApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=config.APP_ID)
        self._win: Optional[LoqPowerWindow] = None

    def do_activate(self) -> None:
        if not self._win:
            self._win = LoqPowerWindow(self)
        self._win.present()
