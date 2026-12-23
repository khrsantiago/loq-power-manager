//! Shared configuration, state, validation, atomic file I/O, and minimal libc helpers.

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::io::AsRawFd;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::json::{self, JsonValue};

pub const ENV_FILE: &str = "/etc/loq-power-manager/env";
pub const LOCK_FILE: &str = "/run/loq-power-helper.lock";
pub const AC_ONLINE_PATH: &str = "/sys/class/power_supply/ACAD/online";

pub const VALID_MODES: &[&str] = &["auto", "performance", "powersave"];
pub const VALID_THERMAL_MODES: &[&str] = &["quiet", "balanced", "performance"];
pub const VALID_CHARGE_LIMITS: &[i64] = &[80, 85, 90, 95, 100];
pub const VALID_DOCKER_ACTIONS: &[&str] = &["stop", "pause"];
pub const VALID_BAT_FREQS: &[i64] = &[0, 2_000_000, 2_400_000, 3_000_000];

// Linux x86_64 constants
const LOCK_EX: i32 = 2;
const SC_CLK_TCK: i32 = 2;
const SC_PAGESIZE: i32 = 30;
pub const SIGINT: i32 = 2;
pub const SIGTERM: i32 = 15;

extern "C" {
    fn geteuid() -> u32;
    fn fchown(fd: i32, owner: u32, group: u32) -> i32;
    fn fchmod(fd: i32, mode: u32) -> i32;
    fn flock(fd: i32, operation: i32) -> i32;
    fn sysconf(name: i32) -> i64;
    fn signal(signum: i32, handler: extern "C" fn(i32)) -> usize;
}

pub fn is_root() -> bool {
    unsafe { geteuid() == 0 }
}

pub fn current_uid() -> u32 {
    unsafe { geteuid() }
}

pub fn clk_tck() -> f64 {
    let v = unsafe { sysconf(SC_CLK_TCK) };
    if v > 0 { v as f64 } else { 100.0 }
}

pub fn page_size_bytes() -> f64 {
    let v = unsafe { sysconf(SC_PAGESIZE) };
    if v > 0 { v as f64 } else { 4096.0 }
}

pub fn install_signal_handler(signum: i32, handler: extern "C" fn(i32)) {
    unsafe {
        let _ = signal(signum, handler);
    }
}

pub struct FileLock {
    _file: File,
}

impl FileLock {
    pub fn acquire(path: &str) -> io::Result<Self> {
        if let Some(parent) = Path::new(path).parent() {
            let _ = fs::create_dir_all(parent);
        }
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .open(path)?;
        let rc = unsafe { flock(file.as_raw_fd(), LOCK_EX) };
        if rc != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { _file: file })
    }
}

pub fn is_valid_container_name(name: &str) -> bool {
    if name.is_empty() || name.len() > 128 {
        return false;
    }
    let mut chars = name.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphanumeric() => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-'))
}

pub fn read_trimmed(path: &str) -> Option<String> {
    fs::read_to_string(path).ok().map(|s| s.trim().to_string())
}

pub fn read_i64(path: &str) -> Option<i64> {
    read_trimmed(path)?.parse::<i64>().ok()
}

pub fn write_sysfs(path: &str, value: &str) -> bool {
    fs::write(path, format!("{value}\n")).is_ok()
}

pub fn atomic_write(path: &Path, content: &str, owner: Option<(u32, u32)>) -> io::Result<()> {
    let dir = path
        .parent()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "path has no parent"))?;

    // Refuse symlinked parent directory or target file to prevent symlink attacks when running as root.
    match fs::symlink_metadata(dir) {
        Ok(meta) => {
            if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
                return Err(io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "refusing to write into symlink or non-directory parent",
                ));
            }
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            fs::create_dir_all(dir)?;
            if let Some((uid, gid)) = owner {
                let d = File::open(dir)?;
                unsafe {
                    let _ = fchown(d.as_raw_fd(), uid, gid);
                }
            }
        }
        Err(e) => return Err(e),
    }

    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "refusing to overwrite symlink target",
            ));
        }
    }

    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_name = format!(
        ".tmp_{}_{}_{}",
        std::process::id(),
        nanos,
        path.file_name().and_then(|n| n.to_str()).unwrap_or("file")
    );
    let tmp_path = dir.join(tmp_name);

    let result = (|| -> io::Result<()> {
        let mut fh = OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&tmp_path)?;
        let fd = fh.as_raw_fd();
        fh.write_all(content.as_bytes())?;
        fh.sync_all()?;
        if unsafe { fchmod(fd, 0o644) } != 0 {
            return Err(io::Error::last_os_error());
        }
        if let Some((uid, gid)) = owner {
            if unsafe { fchown(fd, uid, gid) } != 0 {
                return Err(io::Error::last_os_error());
            }
        }
        drop(fh);
        fs::rename(&tmp_path, path)?;
        Ok(())
    })();

    if result.is_err() {
        let _ = fs::remove_file(&tmp_path);
    }
    result
}

#[derive(Debug, Clone)]
pub struct TargetEnv {
    pub user: String,
    pub uid: u32,
    pub gid: u32,
    pub home: String,
}

impl TargetEnv {
    pub fn load() -> Self {
        let mut map = BTreeMap::new();
        if let Ok(content) = fs::read_to_string(ENV_FILE) {
            for line in content.lines() {
                let t = line.trim();
                if t.is_empty() || t.starts_with('#') {
                    continue;
                }
                if let Some((k, v)) = t.split_once('=') {
                    map.insert(k.trim().to_string(), v.trim().to_string());
                }
            }
        }
        let user = map
            .get("TARGET_USER")
            .cloned()
            .or_else(|| std::env::var("SUDO_USER").ok())
            .or_else(|| std::env::var("USER").ok())
            .unwrap_or_default();
        let uid = map
            .get("TARGET_UID")
            .and_then(|s| s.parse::<u32>().ok())
            .unwrap_or(0);
        let gid = map
            .get("TARGET_GID")
            .and_then(|s| s.parse::<u32>().ok())
            .unwrap_or(uid);
        let home = map
            .get("TARGET_HOME")
            .cloned()
            .or_else(|| std::env::var("HOME").ok())
            .unwrap_or_else(|| format!("/home/{user}"));
        Self {
            user,
            uid,
            gid,
            home,
        }
    }

    pub fn config_path(&self) -> String {
        format!("{}/.config/loq-power-manager/config.json", self.home)
    }

    pub fn state_path(&self) -> String {
        format!("{}/.local/share/loq-power-manager/state.json", self.home)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct AppConfig {
    pub mode: String,
    pub bat_max_freq_khz: i64,
    pub conservation_mode: bool,
    pub charge_limit_pct: i64,
    pub internal_backlight_off: bool,
    pub wifi_power_save_on_bat: bool,
    pub docker_manage_on_battery: bool,
    pub docker_action: String,
    pub docker_excluded_containers: Vec<String>,
    pub syncthing_manage_on_battery: bool,
    pub monitor_enabled: bool,
    pub monitor_interval_sec: u64,
    pub notifications_enabled: bool,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            mode: "auto".to_string(),
            bat_max_freq_khz: 2_400_000,
            conservation_mode: true,
            charge_limit_pct: 80,
            internal_backlight_off: false,
            wifi_power_save_on_bat: false,
            docker_manage_on_battery: true,
            docker_action: "stop".to_string(),
            docker_excluded_containers: Vec::new(),
            syncthing_manage_on_battery: false,
            monitor_enabled: true,
            monitor_interval_sec: 60,
            notifications_enabled: true,
        }
    }
}

impl AppConfig {
    pub fn from_json(val: &JsonValue) -> Self {
        let mut cfg = Self::default();
        let Some(obj) = val.as_object() else {
            return cfg;
        };

        if let Some(m) = obj.get("mode").and_then(JsonValue::as_str) {
            if VALID_MODES.contains(&m) {
                cfg.mode = m.to_string();
            }
        }
        if let Some(freq) = obj.get("bat_max_freq_khz").and_then(JsonValue::as_i64) {
            if VALID_BAT_FREQS.contains(&freq) {
                cfg.bat_max_freq_khz = freq;
            }
        }
        if let Some(b) = obj.get("conservation_mode").and_then(JsonValue::as_bool) {
            cfg.conservation_mode = b;
        }
        if let Some(limit) = obj.get("charge_limit_pct").and_then(JsonValue::as_i64) {
            if VALID_CHARGE_LIMITS.contains(&limit) {
                cfg.charge_limit_pct = limit;
            }
        } else {
            // Backward-compatible fallback when charge_limit_pct is missing
            cfg.charge_limit_pct = if cfg.conservation_mode { 80 } else { 100 };
        }
        if let Some(b) = obj.get("internal_backlight_off").and_then(JsonValue::as_bool) {
            cfg.internal_backlight_off = b;
        }
        if let Some(b) = obj.get("wifi_power_save_on_bat").and_then(JsonValue::as_bool) {
            cfg.wifi_power_save_on_bat = b;
        }
        if let Some(b) = obj.get("docker_manage_on_battery").and_then(JsonValue::as_bool) {
            cfg.docker_manage_on_battery = b;
        }
        if let Some(a) = obj.get("docker_action").and_then(JsonValue::as_str) {
            if VALID_DOCKER_ACTIONS.contains(&a) {
                cfg.docker_action = a.to_string();
            }
        }
        if let Some(arr) = obj.get("docker_excluded_containers").and_then(JsonValue::as_array) {
            let mut excl: Vec<String> = arr
                .iter()
                .filter_map(JsonValue::as_str)
                .filter(|s| is_valid_container_name(s))
                .map(|s| s.to_string())
                .collect();
            excl.sort();
            excl.dedup();
            cfg.docker_excluded_containers = excl;
        }
        if let Some(b) = obj.get("syncthing_manage_on_battery").and_then(JsonValue::as_bool) {
            cfg.syncthing_manage_on_battery = b;
        }
        if let Some(b) = obj.get("monitor_enabled").and_then(JsonValue::as_bool) {
            cfg.monitor_enabled = b;
        }
        if let Some(sec) = obj.get("monitor_interval_sec").and_then(JsonValue::as_i64) {
            cfg.monitor_interval_sec = sec.clamp(15, 600) as u64;
        }
        if let Some(b) = obj.get("notifications_enabled").and_then(JsonValue::as_bool) {
            cfg.notifications_enabled = b;
        }
        cfg
    }

    pub fn load(path: &str) -> Self {
        match fs::read_to_string(path).ok().and_then(|s| json::parse(&s).ok()) {
            Some(v) => Self::from_json(&v),
            None => Self::default(),
        }
    }

    pub fn update_field_on_disk(
        path: &str,
        key: &str,
        value: JsonValue,
        owner: Option<(u32, u32)>,
    ) -> io::Result<()> {
        let mut map = fs::read_to_string(path)
            .ok()
            .and_then(|s| json::parse(&s).ok())
            .and_then(|v| match v {
                JsonValue::Object(m) => Some(m),
                _ => None,
            })
            .unwrap_or_default();
        map.insert(key.to_string(), value);
        let text = JsonValue::Object(map).to_pretty_string();
        atomic_write(Path::new(path), &text, owner)
    }
}

#[derive(Debug, Clone, Default)]
pub struct AppState {
    pub last_effective_profile: Option<String>,
    pub auto_managed_containers: Vec<String>,
    pub auto_managed_docker_action: Option<String>,
    pub syncthing_stopped_by_us: bool,
}

impl AppState {
    pub fn load(path: &str) -> Self {
        let Some(content) = fs::read_to_string(path).ok() else {
            return Self::default();
        };
        let Some(val) = json::parse(&content).ok() else {
            return Self::default();
        };
        let Some(obj) = val.as_object() else {
            return Self::default();
        };

        let last_effective_profile = obj
            .get("last_effective_profile")
            .and_then(JsonValue::as_str)
            .filter(|s| matches!(*s, "performance" | "powersave"))
            .map(|s| s.to_string());

        let auto_managed_containers = obj
            .get("auto_managed_containers")
            .and_then(JsonValue::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(JsonValue::as_str)
                    .filter(|s| is_valid_container_name(s))
                    .map(|s| s.to_string())
                    .collect()
            })
            .unwrap_or_default();

        let auto_managed_docker_action = obj
            .get("auto_managed_docker_action")
            .and_then(JsonValue::as_str)
            .filter(|s| VALID_DOCKER_ACTIONS.contains(s))
            .map(|s| s.to_string());

        let syncthing_stopped_by_us = obj
            .get("syncthing_stopped_by_us")
            .and_then(JsonValue::as_bool)
            .unwrap_or(false);

        Self {
            last_effective_profile,
            auto_managed_containers,
            auto_managed_docker_action,
            syncthing_stopped_by_us,
        }
    }

    pub fn save(&self, path: &str, owner: Option<(u32, u32)>) -> io::Result<()> {
        let mut map = BTreeMap::new();
        map.insert(
            "last_effective_profile".to_string(),
            match &self.last_effective_profile {
                Some(s) => JsonValue::Str(s.clone()),
                None => JsonValue::Null,
            },
        );
        map.insert(
            "auto_managed_containers".to_string(),
            JsonValue::Array(
                self.auto_managed_containers
                    .iter()
                    .map(|s| JsonValue::Str(s.clone()))
                    .collect(),
            ),
        );
        map.insert(
            "auto_managed_docker_action".to_string(),
            match &self.auto_managed_docker_action {
                Some(s) => JsonValue::Str(s.clone()),
                None => JsonValue::Null,
            },
        );
        map.insert(
            "syncthing_stopped_by_us".to_string(),
            JsonValue::Bool(self.syncthing_stopped_by_us),
        );
        let text = JsonValue::Object(map).to_pretty_string();
        atomic_write(Path::new(path), &text, owner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sysconf_sanity() {
        assert!(clk_tck() > 0.0);
        assert!(page_size_bytes() >= 4096.0);
    }

    #[test]
    fn container_name_validation() {
        assert!(is_valid_container_name("web"));
        assert!(is_valid_container_name("app_postgres-1.2"));
        assert!(!is_valid_container_name(""));
        assert!(!is_valid_container_name("-flag"));
        assert!(!is_valid_container_name("bad;rm -rf /"));
        assert!(!is_valid_container_name("bad space"));
    }

    #[test]
    fn atomic_write_refuses_symlinks() {
        use std::os::unix::fs::symlink;
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("loq_sym_test_{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        let real_file = dir.join("real.txt");
        fs::write(&real_file, "original").unwrap();
        let link_file = dir.join("link.txt");
        symlink(&real_file, &link_file).unwrap();

        let err = atomic_write(&link_file, "overwritten", None).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
        assert_eq!(fs::read_to_string(&real_file).unwrap(), "original");

        let link_dir = std::env::temp_dir().join(format!("loq_symdir_test_{nanos}"));
        symlink(&dir, &link_dir).unwrap();
        let err2 = atomic_write(&link_dir.join("new.txt"), "data", None).unwrap_err();
        assert_eq!(err2.kind(), io::ErrorKind::PermissionDenied);

        let _ = fs::remove_file(&link_dir);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn config_sanitization() {
        let raw = json::parse(
            r#"{
                "mode": "invalid_mode",
                "bat_max_freq_khz": 999999,
                "docker_action": "kill",
                "docker_excluded_containers": ["redis", ";bad", "worker", "redis"],
                "monitor_interval_sec": 3
            }"#,
        )
        .unwrap();
        let cfg = AppConfig::from_json(&raw);
        assert_eq!(cfg.mode, "auto");
        assert_eq!(cfg.bat_max_freq_khz, 2_400_000);
        assert_eq!(cfg.docker_action, "stop");
        assert_eq!(cfg.docker_excluded_containers, vec!["redis", "worker"]);
        assert_eq!(cfg.monitor_interval_sec, 15);
    }

    #[test]
    fn charge_limit_sanitization_and_fallback() {
        let with_limit = json::parse(r#"{ "charge_limit_pct": 90, "conservation_mode": false }"#).unwrap();
        assert_eq!(AppConfig::from_json(&with_limit).charge_limit_pct, 90);

        let bad_limit = json::parse(r#"{ "charge_limit_pct": 63 }"#).unwrap();
        assert_eq!(AppConfig::from_json(&bad_limit).charge_limit_pct, 80);

        let legacy_off = json::parse(r#"{ "conservation_mode": false }"#).unwrap();
        assert_eq!(AppConfig::from_json(&legacy_off).charge_limit_pct, 100);

        let legacy_on = json::parse(r#"{ "conservation_mode": true }"#).unwrap();
        assert_eq!(AppConfig::from_json(&legacy_on).charge_limit_pct, 80);
    }
}
