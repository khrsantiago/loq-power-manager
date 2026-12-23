//! Ultralight background power & app usage logger in native Rust.
//! Reads ONLY /sys and /proc — NEVER invokes nvidia-smi or docker.

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use loq_power_native::config::{
    clk_tck, install_signal_handler, page_size_bytes, read_i64, read_trimmed, AppConfig,
    AppState, AC_ONLINE_PATH, SIGINT, SIGTERM,
};
use loq_power_native::sqlite::{ProcUsage, Sample, SqliteDb};

const BAT_DIR: &str = "/sys/class/power_supply/BAT1";
const CONSERVATION_PATH: &str =
    "/sys/bus/platform/drivers/ideapad_acpi/VPC2004:00/conservation_mode";
const HELPER_PATH: &str = "/usr/local/libexec/loq-power-helper";
const NVIDIA_STATUS_PATH: &str = "/sys/bus/pci/devices/0000:01:00.0/power/runtime_status";

static RUNNING: AtomicBool = AtomicBool::new(true);

extern "C" fn handle_signal(_sig: i32) {
    RUNNING.store(false, Ordering::SeqCst);
}

fn find_hwmon_by_name(target: &str) -> Option<PathBuf> {
    let entries = fs::read_dir("/sys/class/hwmon").ok()?;
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    for path in paths {
        let name = read_trimmed(&path.join("name").to_string_lossy());
        if name.as_deref() == Some(target) {
            return Some(path);
        }
    }
    None
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn collect_cpu_avg_mhz() -> Option<f64> {
    let entries = fs::read_dir("/sys/devices/system/cpu").ok()?;
    let mut sum: u64 = 0;
    let mut count: u64 = 0;
    for entry in entries.flatten() {
        let fname = entry.file_name();
        let Some(name) = fname.to_str() else {
            continue;
        };
        if !(name.starts_with("cpu")
            && name.len() > 3
            && name[3..].bytes().all(|b| b.is_ascii_digit()))
        {
            continue;
        }
        let path = entry.path().join("cpufreq/scaling_cur_freq");
        if let Some(khz) = read_i64(&path.to_string_lossy()) {
            if khz > 0 {
                sum += khz as u64;
                count += 1;
            }
        }
    }
    if count == 0 {
        None
    } else {
        Some(((sum as f64 / count as f64) / 1000.0).round())
    }
}

fn collect_mem_pcts() -> (Option<f64>, Option<f64>) {
    let Ok(content) = fs::read_to_string("/proc/meminfo") else {
        return (None, None);
    };
    let mut mem_total = 0_u64;
    let mut mem_avail = None::<u64>;
    let mut mem_free = 0_u64;
    let mut swap_total = 0_u64;
    let mut swap_free = 0_u64;

    for line in content.lines() {
        let mut parts = line.split_whitespace();
        let (Some(key), Some(val_s)) = (parts.next(), parts.next()) else {
            continue;
        };
        let Ok(val) = val_s.parse::<u64>() else {
            continue;
        };
        match key {
            "MemTotal:" => mem_total = val,
            "MemAvailable:" => mem_avail = Some(val),
            "MemFree:" => mem_free = val,
            "SwapTotal:" => swap_total = val,
            "SwapFree:" => swap_free = val,
            _ => {}
        }
    }

    let avail = mem_avail.unwrap_or(mem_free);
    let ram_pct = if mem_total > 0 {
        let used = mem_total.saturating_sub(avail);
        Some(round1((used as f64 / mem_total as f64) * 100.0))
    } else {
        None
    };

    let swap_pct = if swap_total > 0 {
        let used = swap_total.saturating_sub(swap_free);
        Some(round1((used as f64 / swap_total as f64) * 100.0))
    } else {
        Some(0.0)
    };

    (ram_pct, swap_pct)
}

fn collect_sample() -> Sample {
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);

    let ac_online = read_trimmed(AC_ONLINE_PATH).as_deref() == Some("1");
    let bat_pct = read_i64(&format!("{BAT_DIR}/capacity")).map(|v| v as f64);
    let bat_watts = read_i64(&format!("{BAT_DIR}/power_now")).map(|uw| round2(uw as f64 / 1_000_000.0));

    let igpu_watts = find_hwmon_by_name("amdgpu").and_then(|dir| {
        let p = read_i64(&dir.join("power1_average").to_string_lossy())
            .or_else(|| read_i64(&dir.join("power1_input").to_string_lossy()));
        p.map(|uw| round2(uw as f64 / 1_000_000.0))
    });

    let cpu_temp = find_hwmon_by_name("k10temp").and_then(|dir| {
        read_i64(&dir.join("temp1_input").to_string_lossy()).map(|mc| round1(mc as f64 / 1000.0))
    });

    let cpu_mhz = collect_cpu_avg_mhz();
    let (ram_pct, swap_pct) = collect_mem_pcts();
    let nv_active = read_trimmed(NVIDIA_STATUS_PATH).as_deref() == Some("active");

    Sample {
        ts,
        ac_online,
        bat_pct,
        bat_watts,
        igpu_watts,
        cpu_temp,
        cpu_mhz,
        ram_pct,
        swap_pct,
        nv_active,
    }
}

struct ProcessSampler {
    clk_tck: f64,
    page_mb: f64,
    prev_ticks: HashMap<u32, u64>,
    prev_time: Option<Instant>,
}

impl ProcessSampler {
    fn new() -> Self {
        Self {
            clk_tck: clk_tck(),
            page_mb: page_size_bytes() / (1024.0 * 1024.0),
            prev_ticks: HashMap::new(),
            prev_time: None,
        }
    }

    fn read_all(&self) -> Vec<(u32, String, u64, f64)> {
        let mut out = Vec::new();
        let Ok(entries) = fs::read_dir("/proc") else {
            return out;
        };
        for entry in entries.flatten() {
            let fname = entry.file_name();
            let Some(name) = fname.to_str() else {
                continue;
            };
            if !name.bytes().all(|b| b.is_ascii_digit()) {
                continue;
            }
            let Ok(pid) = name.parse::<u32>() else {
                continue;
            };
            let proc_dir = entry.path();
            let Ok(stat) = fs::read_to_string(proc_dir.join("stat")) else {
                continue;
            };
            let (Some(lparen), Some(rparen)) = (stat.find('('), stat.rfind(')')) else {
                continue;
            };
            if rparen <= lparen || rparen + 2 >= stat.len() {
                continue;
            }
            let mut comm = stat[lparen + 1..rparen].to_string();
            let fields: Vec<&str> = stat[rparen + 2..].split_whitespace().collect();
            if fields.len() < 13 {
                continue;
            }
            let (Ok(utime), Ok(stime)) = (fields[11].parse::<u64>(), fields[12].parse::<u64>())
            else {
                continue;
            };
            let ticks = utime.saturating_add(stime);

            let rss_mb = fs::read_to_string(proc_dir.join("statm"))
                .ok()
                .and_then(|s| s.split_whitespace().nth(1)?.parse::<u64>().ok())
                .map(|pages| pages as f64 * self.page_mb)
                .unwrap_or(0.0);

            if let Some(c) = read_trimmed(&proc_dir.join("comm").to_string_lossy()) {
                if !c.is_empty() {
                    comm = c;
                }
            }
            out.push((pid, comm, ticks, rss_mb));
        }
        out
    }

    fn sample(&mut self, top_n: usize) -> Vec<ProcUsage> {
        let now = Instant::now();
        let current = self.read_all();

        let Some(prev_t) = self.prev_time else {
            self.prev_time = Some(now);
            self.prev_ticks = current.into_iter().map(|(pid, _, t, _)| (pid, t)).collect();
            return Vec::new();
        };

        let dt = now.duration_since(prev_t).as_secs_f64().max(0.1);
        let mut agg: HashMap<String, (f64, f64)> = HashMap::new();
        let mut next_ticks = HashMap::with_capacity(current.len());

        for (pid, comm, ticks, rss_mb) in current {
            let cpu_pct = match self.prev_ticks.get(&pid) {
                Some(&old) if ticks >= old => {
                    let delta_sec = (ticks - old) as f64 / self.clk_tck;
                    (delta_sec / dt) * 100.0
                }
                _ => 0.0,
            };
            next_ticks.insert(pid, ticks);
            let entry = agg.entry(comm).or_insert((0.0, 0.0));
            entry.0 += cpu_pct;
            entry.1 += rss_mb;
        }

        self.prev_time = Some(now);
        self.prev_ticks = next_ticks;

        let mut list: Vec<ProcUsage> = agg
            .into_iter()
            .map(|(comm, (cpu, ram))| ProcUsage {
                comm,
                cpu_pct: round1(cpu),
                ram_mb: round1(ram),
            })
            .collect();

        list.sort_by(|a, b| {
            b.cpu_pct
                .partial_cmp(&a.cpu_pct)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| {
                    b.ram_mb
                        .partial_cmp(&a.ram_mb)
                        .unwrap_or(std::cmp::Ordering::Equal)
                })
        });
        list.truncate(top_n);
        list
    }
}

fn ensure_profile_matches_ac(cfg_path: &str, state_path: &str) {
    let cfg = AppConfig::load(cfg_path);
    if cfg.mode != "auto" {
        return;
    }
    let ac_online = read_trimmed(AC_ONLINE_PATH).as_deref() == Some("1");
    let expected = if ac_online { "performance" } else { "powersave" };
    let st = AppState::load(state_path);
    if st.last_effective_profile.as_deref() != Some(expected) && Path::new(HELPER_PATH).exists() {
        let _ = Command::new("/usr/bin/sudo")
            .args(["-n", HELPER_PATH, "apply"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn main() {
    install_signal_handler(SIGINT, handle_signal);
    install_signal_handler(SIGTERM, handle_signal);

    let Ok(home) = env::var("HOME") else {
        eprintln!("[loq-power-monitor] HOME environment variable is not set.");
        std::process::exit(1);
    };
    let cfg_path = format!("{home}/.config/loq-power-manager/config.json");
    let state_path = format!("{home}/.local/share/loq-power-manager/state.json");
    let db_path = format!("{home}/.local/share/loq-power-manager/history.db");

    let mut db = match SqliteDb::open(Path::new(&db_path)) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("[loq-power-monitor] Failed to open SQLite {db_path}: {e}");
            std::process::exit(1);
        }
    };

    let mut sampler = ProcessSampler::new();
    let once = env::args().any(|a| a == "--once");

    if once {
        let _ = sampler.sample(8);
        thread::sleep(Duration::from_secs(1));
        let procs = sampler.sample(8);
        let sample = collect_sample();
        if let Err(e) = db.record_sample(&sample, &procs) {
            eprintln!("[loq-power-monitor] Failed to save sample: {e}");
            std::process::exit(1);
        }
        println!(
            "recorded ts={} ac={} bat_pct={:?} bat_watts={:?} igpu_watts={:?} cpu_temp={:?} top_procs={}",
            sample.ts,
            if sample.ac_online { 1 } else { 0 },
            sample.bat_pct,
            sample.bat_watts,
            sample.igpu_watts,
            sample.cpu_temp,
            procs.len()
        );
        return;
    }

    // Prime baseline ticks & check AC state consistency once at startup.
    let _ = sampler.sample(8);
    let mut last_ac = read_trimmed(AC_ONLINE_PATH).map(|s| s == "1");
    ensure_profile_matches_ac(&cfg_path, &state_path);

    while RUNNING.load(Ordering::SeqCst) {
        let cfg = AppConfig::load(&cfg_path);
        let interval = cfg.monitor_interval_sec.clamp(15, 600);

        for sec in 0..interval {
            if !RUNNING.load(Ordering::SeqCst) {
                break;
            }
            thread::sleep(Duration::from_secs(1));
            // Lightweight AC transition safety net (guards against udev/systemd coalescing
            // during rapid unplug/replug while Docker is stopping).
            if sec % 2 == 0 {
                let ac_now = read_trimmed(AC_ONLINE_PATH).map(|s| s == "1");
                if ac_now != last_ac {
                    last_ac = ac_now;
                    thread::sleep(Duration::from_secs(2));
                    if RUNNING.load(Ordering::SeqCst) {
                        ensure_profile_matches_ac(&cfg_path, &state_path);
                    }
                }
            }
        }
        if !RUNNING.load(Ordering::SeqCst) {
            break;
        }
        // Periodic consistency check once per monitor interval in case of missed transition.
        ensure_profile_matches_ac(&cfg_path, &state_path);

        let cfg = AppConfig::load(&cfg_path);
        let sample = collect_sample();

        // Software hysteresis check for configurable charge limits (85%, 90%, 95%).
        // Only invokes helper when conservation_mode actually needs to flip while on AC.
        if sample.ac_online && matches!(cfg.charge_limit_pct, 85 | 90 | 95) {
            if let (Some(cap), Some(cons)) = (
                sample.bat_pct.map(|v| v as i64),
                read_i64(CONSERVATION_PATH),
            ) {
                let limit = cfg.charge_limit_pct;
                let need_flip = (cap >= limit && cons == 0) || (cap <= (limit - 5) && cons == 1);
                if need_flip && Path::new(HELPER_PATH).exists() {
                    let _ = Command::new("/usr/bin/sudo")
                        .args(["-n", HELPER_PATH, "sync-charge-limit"])
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                }
            }
        }

        if !cfg.monitor_enabled {
            continue;
        }

        let procs = sampler.sample(8);
        if let Err(e) = db.record_sample(&sample, &procs) {
            eprintln!("[loq-power-monitor] sample error: {e}");
        }
    }
}
