"""Small SQLite history store for charts (power samples + daily energy)."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path


class History:
    def __init__(self, path: Path, keep_days: int = 60) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        self.keep_days = keep_days
        with self.lock:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS samples(
                  ts INTEGER PRIMARY KEY, pv REAL, battery REAL, grid REAL, load REAL, soc REAL);
                CREATE TABLE IF NOT EXISTS daily(
                  day TEXT PRIMARY KEY, pv REAL, charging REAL, discharging REAL,
                  import REAL, export REAL, usage REAL);
                """
            )
        self._last_prune = 0.0

    def add(self, s: dict) -> None:
        ts = int(time.time())
        t = s.get("today", {})
        day = time.strftime("%Y-%m-%d")
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)",
                (ts, s["pv"], s["battery"], s["grid"], s["load"], s["soc"]),
            )
            # counters reset at midnight on the device; keep the day's maximum
            self.db.execute(
                """INSERT INTO daily VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(day) DO UPDATE SET
                   pv=max(pv,excluded.pv), charging=max(charging,excluded.charging),
                   discharging=max(discharging,excluded.discharging), import=max(import,excluded.import),
                   export=max(export,excluded.export), usage=max(usage,excluded.usage)""",
                (day, t.get("pv", 0), t.get("charging", 0), t.get("discharging", 0),
                 t.get("import", 0), t.get("export", 0), t.get("usage", 0)),
            )
            if ts - self._last_prune > 3600:
                self.db.execute("DELETE FROM samples WHERE ts < ?", (ts - self.keep_days * 86400,))
                self._last_prune = ts
            self.db.commit()

    def samples(self, hours: float = 24, points: int = 600) -> list[list]:
        since = int(time.time() - hours * 3600)
        bucket = max(1, int(hours * 3600 / points))
        with self.lock:
            rows = self.db.execute(
                """SELECT (ts/?)*? AS b, avg(pv), avg(battery), avg(grid), avg(load), avg(soc)
                   FROM samples WHERE ts >= ? GROUP BY b ORDER BY b""",
                (bucket, bucket, since),
            ).fetchall()
        return [[r[0]] + [round(x, 1) if x is not None else None for x in r[1:]] for r in rows]

    def daily(self, days: int = 30) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM daily ORDER BY day DESC LIMIT ?", (days,)
            ).fetchall()
        keys = ["day", "pv", "charging", "discharging", "import", "export", "usage"]
        return [dict(zip(keys, r, strict=False)) for r in reversed(rows)]

    # ------------------------------------------------------------------ imports
    def import_samples(self, rows: dict[int, dict]) -> int:
        """rows: ts -> {pv, battery, grid, load, soc}. Never overwrites live samples."""
        data = [(ts, r.get("pv"), r.get("battery"), r.get("grid"), r.get("load"), r.get("soc"))
                for ts, r in sorted(rows.items())]
        with self.lock:
            cur = self.db.executemany("INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?)", data)
            self.db.commit()
            return cur.rowcount if cur.rowcount is not None else len(data)

    def import_daily(self, rows: dict[int, dict], overwrite: bool = False) -> int:
        """Integrate power samples (W) into daily kWh and store days that are missing."""
        days: dict[str, dict] = {}
        last_ts = None
        last = None
        for ts in sorted(rows):
            r = rows[ts]
            if last is not None:
                dt_h = min(ts - last_ts, 300) / 3600
                d = days.setdefault(time.strftime("%Y-%m-%d", time.localtime(last_ts)),
                                    {"pv": 0.0, "charging": 0.0, "discharging": 0.0, "import": 0.0, "export": 0.0, "usage": 0.0})
                b, g = last.get("battery") or 0, last.get("grid") or 0
                d["pv"] += (last.get("pv") or 0) * dt_h / 1000
                d["charging"] += max(b, 0) * dt_h / 1000
                d["discharging"] += max(-b, 0) * dt_h / 1000
                d["import"] += max(g, 0) * dt_h / 1000
                d["export"] += max(-g, 0) * dt_h / 1000
                d["usage"] += (last.get("load") or 0) * dt_h / 1000
            last_ts, last = ts, r
        n = 0
        with self.lock:
            for day, v in days.items():
                vals = (day, *(round(v[k], 2) for k in ("pv", "charging", "discharging", "import", "export", "usage")))
                sql = "INSERT OR REPLACE" if overwrite else "INSERT OR IGNORE"
                cur = self.db.execute(f"{sql} INTO daily VALUES(?,?,?,?,?,?,?)", vals)
                n += cur.rowcount or 0
            self.db.commit()
        return n

    def range(self) -> dict:
        with self.lock:
            a = self.db.execute("SELECT min(ts), max(ts), count(*) FROM samples").fetchone()
            b = self.db.execute("SELECT min(day), max(day), count(*) FROM daily").fetchone()
        return {"samples_from": a[0], "samples_to": a[1], "samples": a[2], "days_from": b[0], "days_to": b[1], "days": b[2]}
