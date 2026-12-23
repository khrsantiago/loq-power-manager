//! Minimal, safe RAII wrapper around system libsqlite3 (-lsqlite3).

use std::ffi::{c_char, c_double, c_int, c_void, CStr, CString};
use std::fs;
use std::path::Path;
use std::ptr;

const SQLITE_OK: c_int = 0;
const SQLITE_DONE: c_int = 101;
const RETENTION_SECONDS: i64 = 7 * 24 * 3600;

#[repr(C)]
struct Sqlite3Opaque {
    _private: [u8; 0],
}

#[repr(C)]
struct Sqlite3StmtOpaque {
    _private: [u8; 0],
}

extern "C" {
    fn sqlite3_open(filename: *const c_char, pp_db: *mut *mut Sqlite3Opaque) -> c_int;
    fn sqlite3_close(db: *mut Sqlite3Opaque) -> c_int;
    fn sqlite3_busy_timeout(db: *mut Sqlite3Opaque, ms: c_int) -> c_int;
    fn sqlite3_exec(
        db: *mut Sqlite3Opaque,
        sql: *const c_char,
        callback: Option<extern "C" fn(*mut c_void, c_int, *mut *mut c_char, *mut *mut c_char) -> c_int>,
        arg: *mut c_void,
        errmsg: *mut *mut c_char,
    ) -> c_int;
    fn sqlite3_free(ptr: *mut c_void);
    fn sqlite3_prepare_v2(
        db: *mut Sqlite3Opaque,
        z_sql: *const c_char,
        n_byte: c_int,
        pp_stmt: *mut *mut Sqlite3StmtOpaque,
        pz_tail: *mut *const c_char,
    ) -> c_int;
    fn sqlite3_bind_int64(stmt: *mut Sqlite3StmtOpaque, idx: c_int, val: i64) -> c_int;
    fn sqlite3_bind_double(stmt: *mut Sqlite3StmtOpaque, idx: c_int, val: c_double) -> c_int;
    fn sqlite3_bind_text(
        stmt: *mut Sqlite3StmtOpaque,
        idx: c_int,
        text: *const c_char,
        n: c_int,
        destructor: isize,
    ) -> c_int;
    fn sqlite3_bind_null(stmt: *mut Sqlite3StmtOpaque, idx: c_int) -> c_int;
    fn sqlite3_step(stmt: *mut Sqlite3StmtOpaque) -> c_int;
    fn sqlite3_reset(stmt: *mut Sqlite3StmtOpaque) -> c_int;
    fn sqlite3_clear_bindings(stmt: *mut Sqlite3StmtOpaque) -> c_int;
    fn sqlite3_finalize(stmt: *mut Sqlite3StmtOpaque) -> c_int;
    fn sqlite3_errmsg(db: *mut Sqlite3Opaque) -> *const c_char;
}

// SQLITE_TRANSIENT tells SQLite to copy text immediately.
const SQLITE_TRANSIENT: isize = -1;

#[derive(Debug, Clone)]
pub struct Sample {
    pub ts: i64,
    pub ac_online: bool,
    pub bat_pct: Option<f64>,
    pub bat_watts: Option<f64>,
    pub igpu_watts: Option<f64>,
    pub cpu_temp: Option<f64>,
    pub cpu_mhz: Option<f64>,
    pub ram_pct: Option<f64>,
    pub swap_pct: Option<f64>,
    pub nv_active: bool,
}

#[derive(Debug, Clone)]
pub struct ProcUsage {
    pub comm: String,
    pub cpu_pct: f64,
    pub ram_mb: f64,
}

pub struct SqliteDb {
    db: *mut Sqlite3Opaque,
    write_count: u64,
}

struct Statement<'a> {
    db: &'a SqliteDb,
    stmt: *mut Sqlite3StmtOpaque,
}

impl Drop for SqliteDb {
    fn drop(&mut self) {
        if !self.db.is_null() {
            unsafe {
                let _ = sqlite3_close(self.db);
            }
            self.db = ptr::null_mut();
        }
    }
}

impl<'a> Drop for Statement<'a> {
    fn drop(&mut self) {
        if !self.stmt.is_null() {
            unsafe {
                let _ = sqlite3_finalize(self.stmt);
            }
            self.stmt = ptr::null_mut();
        }
    }
}

impl<'a> Statement<'a> {
    fn bind_opt_f64(&self, idx: c_int, val: Option<f64>) -> Result<(), String> {
        let rc = match val {
            Some(v) if v.is_finite() => unsafe { sqlite3_bind_double(self.stmt, idx, v) },
            _ => unsafe { sqlite3_bind_null(self.stmt, idx) },
        };
        if rc != SQLITE_OK {
            return Err(self.db.last_err());
        }
        Ok(())
    }

    fn bind_i64(&self, idx: c_int, val: i64) -> Result<(), String> {
        let rc = unsafe { sqlite3_bind_int64(self.stmt, idx, val) };
        if rc != SQLITE_OK {
            return Err(self.db.last_err());
        }
        Ok(())
    }

    fn bind_text(&self, idx: c_int, val: &str) -> Result<(), String> {
        let rc = unsafe {
            sqlite3_bind_text(
                self.stmt,
                idx,
                val.as_ptr() as *const c_char,
                val.len() as c_int,
                SQLITE_TRANSIENT,
            )
        };
        if rc != SQLITE_OK {
            return Err(self.db.last_err());
        }
        Ok(())
    }

    fn step_done(&self) -> Result<(), String> {
        let rc = unsafe { sqlite3_step(self.stmt) };
        if rc != SQLITE_DONE {
            return Err(self.db.last_err());
        }
        Ok(())
    }

    fn reset(&self) {
        unsafe {
            let _ = sqlite3_reset(self.stmt);
            let _ = sqlite3_clear_bindings(self.stmt);
        }
    }
}

impl SqliteDb {
    pub fn open(path: &Path) -> Result<Self, String> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("create_dir_all failed: {e}"))?;
        }
        let c_path = CString::new(path.to_string_lossy().as_bytes())
            .map_err(|_| "invalid db path".to_string())?;
        let mut db_ptr: *mut Sqlite3Opaque = ptr::null_mut();
        let rc = unsafe { sqlite3_open(c_path.as_ptr(), &mut db_ptr) };
        if rc != SQLITE_OK || db_ptr.is_null() {
            if !db_ptr.is_null() {
                unsafe {
                    let _ = sqlite3_close(db_ptr);
                }
            }
            return Err(format!("sqlite3_open failed with code {rc}"));
        }
        let db = Self {
            db: db_ptr,
            write_count: 0,
        };
        unsafe {
            let _ = sqlite3_busy_timeout(db.db, 5000);
        }
        db.init_schema()?;
        Ok(db)
    }

    fn last_err(&self) -> String {
        unsafe {
            let ptr = sqlite3_errmsg(self.db);
            if ptr.is_null() {
                "unknown sqlite error".to_string()
            } else {
                CStr::from_ptr(ptr).to_string_lossy().into_owned()
            }
        }
    }

    pub fn exec(&self, sql: &str) -> Result<(), String> {
        let c_sql = CString::new(sql).map_err(|_| "invalid sql".to_string())?;
        let mut errmsg: *mut c_char = ptr::null_mut();
        let rc = unsafe { sqlite3_exec(self.db, c_sql.as_ptr(), None, ptr::null_mut(), &mut errmsg) };
        if rc != SQLITE_OK {
            let msg = if !errmsg.is_null() {
                let s = unsafe { CStr::from_ptr(errmsg).to_string_lossy().into_owned() };
                unsafe { sqlite3_free(errmsg as *mut c_void) };
                s
            } else {
                self.last_err()
            };
            return Err(msg);
        }
        Ok(())
    }

    fn prepare(&self, sql: &str) -> Result<Statement<'_>, String> {
        let c_sql = CString::new(sql).map_err(|_| "invalid sql".to_string())?;
        let mut stmt_ptr: *mut Sqlite3StmtOpaque = ptr::null_mut();
        let rc = unsafe {
            sqlite3_prepare_v2(self.db, c_sql.as_ptr(), -1, &mut stmt_ptr, ptr::null_mut())
        };
        if rc != SQLITE_OK || stmt_ptr.is_null() {
            return Err(self.last_err());
        }
        Ok(Statement {
            db: self,
            stmt: stmt_ptr,
        })
    }

    fn init_schema(&self) -> Result<(), String> {
        self.exec("PRAGMA journal_mode=WAL;")?;
        self.exec(
            "CREATE TABLE IF NOT EXISTS samples (
                ts INTEGER PRIMARY KEY,
                ac_online INTEGER,
                bat_pct REAL,
                bat_watts REAL,
                igpu_watts REAL,
                cpu_temp REAL,
                cpu_mhz REAL,
                ram_pct REAL,
                swap_pct REAL,
                nv_active INTEGER
            );",
        )?;
        self.exec(
            "CREATE TABLE IF NOT EXISTS proc_samples (
                ts INTEGER,
                comm TEXT,
                cpu_pct REAL,
                ram_mb REAL
            );",
        )?;
        self.exec("CREATE INDEX IF NOT EXISTS idx_proc_ts ON proc_samples(ts);")?;
        Ok(())
    }

    pub fn record_sample(&mut self, sample: &Sample, procs: &[ProcUsage]) -> Result<(), String> {
        let should_prune = self.write_count % 60 == 0;
        self.exec("BEGIN IMMEDIATE;")?;
        let res = (|| -> Result<(), String> {
            let s_stmt = self.prepare(
                "INSERT OR REPLACE INTO samples
                 (ts, ac_online, bat_pct, bat_watts, igpu_watts, cpu_temp, cpu_mhz, ram_pct, swap_pct, nv_active)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            )?;
            s_stmt.bind_i64(1, sample.ts)?;
            s_stmt.bind_i64(2, if sample.ac_online { 1 } else { 0 })?;
            s_stmt.bind_opt_f64(3, sample.bat_pct)?;
            s_stmt.bind_opt_f64(4, sample.bat_watts)?;
            s_stmt.bind_opt_f64(5, sample.igpu_watts)?;
            s_stmt.bind_opt_f64(6, sample.cpu_temp)?;
            s_stmt.bind_opt_f64(7, sample.cpu_mhz)?;
            s_stmt.bind_opt_f64(8, sample.ram_pct)?;
            s_stmt.bind_opt_f64(9, sample.swap_pct)?;
            s_stmt.bind_i64(10, if sample.nv_active { 1 } else { 0 })?;
            s_stmt.step_done()?;

            if !procs.is_empty() {
                let del_stmt = self.prepare("DELETE FROM proc_samples WHERE ts = ?;")?;
                del_stmt.bind_i64(1, sample.ts)?;
                del_stmt.step_done()?;

                let p_stmt = self.prepare(
                    "INSERT INTO proc_samples (ts, comm, cpu_pct, ram_mb) VALUES (?, ?, ?, ?);",
                )?;
                for p in procs.iter().take(8) {
                    p_stmt.bind_i64(1, sample.ts)?;
                    p_stmt.bind_text(2, &p.comm)?;
                    p_stmt.bind_opt_f64(3, Some(p.cpu_pct))?;
                    p_stmt.bind_opt_f64(4, Some(p.ram_mb))?;
                    p_stmt.step_done()?;
                    p_stmt.reset();
                }
            }

            if should_prune {
                let cutoff = sample.ts - RETENTION_SECONDS;
                let prune_s = self.prepare("DELETE FROM samples WHERE ts < ?;")?;
                prune_s.bind_i64(1, cutoff)?;
                prune_s.step_done()?;

                let prune_p = self.prepare("DELETE FROM proc_samples WHERE ts < ?;")?;
                prune_p.bind_i64(1, cutoff)?;
                prune_p.step_done()?;
            }
            Ok(())
        })();

        match res {
            Ok(()) => {
                self.write_count += 1;
                self.exec("COMMIT;")
            }
            Err(e) => {
                let _ = self.exec("ROLLBACK;");
                Err(e)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn sqlite_round_trip() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("loq_test_{nanos}.db"));
        let mut db = SqliteDb::open(&path).expect("open db");
        let sample = Sample {
            ts: 1_700_000_000,
            ac_online: false,
            bat_pct: Some(85.0),
            bat_watts: Some(11.2),
            igpu_watts: Some(3.4),
            cpu_temp: Some(42.5),
            cpu_mhz: Some(1800.0),
            ram_pct: Some(55.0),
            swap_pct: Some(10.0),
            nv_active: false,
        };
        let procs = vec![ProcUsage {
            comm: "brave".to_string(),
            cpu_pct: 18.5,
            ram_mb: 1200.0,
        }];
        db.record_sample(&sample, &procs).expect("record sample");
        drop(db);
        let _ = fs::remove_file(&path);
        let _ = fs::remove_file(format!("{}-wal", path.display()));
        let _ = fs::remove_file(format!("{}-shm", path.display()));
    }
}
