"""Lightweight SQLite history storage for power draw and top app usage."""

import os
import sqlite3
import time
from typing import Dict, List, Optional

from config import HISTORY_DB_PATH

RETENTION_SECONDS = 7 * 24 * 3600  # Keep 7 days of 60s samples (~10k rows)


class HistoryStore:
    def __init__(self, db_path: str = HISTORY_DB_PATH) -> None:
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._write_count = 0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS samples (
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
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS proc_samples (
                    ts INTEGER,
                    comm TEXT,
                    cpu_pct REAL,
                    ram_mb REAL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_proc_ts ON proc_samples(ts)"
            )
            conn.commit()

    def record_sample(self, snapshot: Dict[str, object], top_procs: List[Dict[str, object]]) -> None:
        ts = int(snapshot.get("ts") or time.time())
        ac_online = 1 if snapshot.get("ac_online") else 0
        bat = snapshot.get("battery") or {}
        cpu = snapshot.get("cpu") or {}
        gpu = snapshot.get("gpu") or {}
        mem = snapshot.get("memory") or {}
        nv_active = 1 if gpu.get("nvidia_runtime_status") == "active" else 0

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO samples
                (ts, ac_online, bat_pct, bat_watts, igpu_watts, cpu_temp, cpu_mhz, ram_pct, swap_pct, nv_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    ac_online,
                    bat.get("capacity"),
                    bat.get("power_watts"),
                    gpu.get("igpu_watts"),
                    cpu.get("temp_c"),
                    cpu.get("avg_mhz"),
                    mem.get("pct"),
                    mem.get("swap_pct"),
                    nv_active,
                ),
            )
            if top_procs:
                conn.execute("DELETE FROM proc_samples WHERE ts = ?", (ts,))
                conn.executemany(
                    "INSERT INTO proc_samples (ts, comm, cpu_pct, ram_mb) VALUES (?, ?, ?, ?)",
                    [
                        (ts, str(p["comm"]), float(p["cpu_pct"]), float(p["ram_mb"]))
                        for p in top_procs[:8]
                    ],
                )

            self._write_count += 1
            if self._write_count % 60 == 1:
                cutoff = ts - RETENTION_SECONDS
                conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
                conn.execute("DELETE FROM proc_samples WHERE ts < ?", (cutoff,))
            conn.commit()

    def query_series(self, hours: float = 24.0) -> List[Dict[str, object]]:
        since = int(time.time() - hours * 3600)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ts, ac_online, bat_pct, bat_watts, igpu_watts, cpu_temp, cpu_mhz, ram_pct, swap_pct, nv_active
                FROM samples
                WHERE ts >= ?
                ORDER BY ts ASC
                """,
                (since,),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_summary(self, hours: float = 24.0) -> Dict[str, Optional[float]]:
        since = int(time.time() - hours * 3600)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS count,
                    AVG(CASE WHEN ac_online = 0 AND bat_watts > 0 THEN bat_watts END) AS bat_avg_w,
                    MIN(CASE WHEN ac_online = 0 AND bat_watts > 0 THEN bat_watts END) AS bat_min_w,
                    MAX(CASE WHEN ac_online = 0 AND bat_watts > 0 THEN bat_watts END) AS bat_max_w,
                    AVG(CASE WHEN ac_online = 1 AND bat_watts > 0 THEN bat_watts END) AS ac_avg_w,
                    AVG(igpu_watts) AS igpu_avg_w,
                    AVG(nv_active) * 100.0 AS nv_active_pct
                FROM samples
                WHERE ts >= ?
                """,
                (since,),
            ).fetchone()
        if not row:
            return {"count": 0, "bat_avg_w": None, "bat_min_w": None, "bat_max_w": None, "ac_avg_w": None, "igpu_avg_w": None, "nv_active_pct": None}
        return {
            "count": int(row["count"] or 0),
            "bat_avg_w": round(row["bat_avg_w"], 2) if row["bat_avg_w"] is not None else None,
            "bat_min_w": round(row["bat_min_w"], 2) if row["bat_min_w"] is not None else None,
            "bat_max_w": round(row["bat_max_w"], 2) if row["bat_max_w"] is not None else None,
            "ac_avg_w": round(row["ac_avg_w"], 2) if row["ac_avg_w"] is not None else None,
            "igpu_avg_w": round(row["igpu_avg_w"], 2) if row["igpu_avg_w"] is not None else None,
            "nv_active_pct": round(row["nv_active_pct"], 1) if row["nv_active_pct"] is not None else None,
        }

    def query_top_apps(self, hours: float = 24.0, battery_only: bool = True, limit: int = 10) -> List[Dict[str, object]]:
        since = int(time.time() - hours * 3600)
        where_clause = "s.ts >= ? AND s.ac_online = 0" if battery_only else "s.ts >= ?"
        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS n FROM samples s WHERE {where_clause}", (since,)
            ).fetchone()
            total_samples = max(1, int(total_row["n"] or 0)) if total_row else 1

            rows = conn.execute(
                f"""
                SELECT
                    p.comm AS comm,
                    AVG(p.cpu_pct) AS avg_cpu,
                    MAX(p.cpu_pct) AS peak_cpu,
                    AVG(p.ram_mb) AS avg_ram_mb,
                    COUNT(*) AS hits
                FROM proc_samples p
                JOIN samples s ON s.ts = p.ts
                WHERE {where_clause}
                GROUP BY p.comm
                ORDER BY (AVG(p.cpu_pct) * COUNT(*)) DESC, AVG(p.ram_mb) DESC
                LIMIT ?
                """,
                (since, limit),
            ).fetchall()

        return [
            {
                "comm": r["comm"],
                "avg_cpu": round(float(r["avg_cpu"] or 0.0), 1),
                "peak_cpu": round(float(r["peak_cpu"] or 0.0), 1),
                "avg_ram_mb": round(float(r["avg_ram_mb"] or 0.0), 0),
                "hits": int(r["hits"] or 0),
                "seen_pct": round((int(r["hits"] or 0) / total_samples) * 100.0, 0),
            }
            for r in rows
        ]

    def clear_history(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM proc_samples")
            conn.execute("DELETE FROM samples")
            conn.commit()
