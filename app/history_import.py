"""Import power history from Solar Assistant (its InfluxDB 1.x database "solar_assistant")
or from a CSV file.

Solar Assistant reads the inverters only, so GridBOSS values are not in its history —
imported grid / load are the inverter-side values.

InfluxDB: measurements named "PV power", "Battery power", "Grid power", "Load power" and
"Battery state of charge" are read; a total field "combined" is used when present,
otherwise per-inverter fields ("inverter_1", "inverter_2", ...) are summed (SOC averaged).

CSV: either InfluxDB CLI output (`influx -format csv`, columns name,time,<fields>) or any
CSV with a time column plus PV / battery / grid / load / SOC columns.

Sign conventions: battery + charge / - discharge, grid + import / - export.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import re
import time
from typing import Any, Callable

import aiohttp

_LOGGER = logging.getLogger("eg4local.import")

MEASUREMENTS = {
    "PV power": "pv", "Battery power": "battery", "Grid power": "grid",
    "Load power": "load", "Battery state of charge": "soc",
}


def classify(name: str) -> str | None:
    n = name.lower().replace("_", " ")
    if any(x in n for x in ("hourly", "energy", "voltage", "current", "temperature", "frequency", "daily")):
        return None
    if "state of charge" in n or re.search(r"\bsoc\b", n):
        return "soc"
    if "pv" in n or "solar" in n:
        return "pv"
    if "battery" in n:
        return "battery"
    if "grid" in n:
        return "grid"
    if "load" in n or "consumption" in n:
        return "load"
    return None


def parse_time(v: str) -> int | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        x = float(v)
        if x > 1e17:
            x /= 1e9
        elif x > 1e14:
            x /= 1e6
        elif x > 1e11:
            x /= 1e3
        return int(x)
    except ValueError:
        pass
    try:
        d = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        if d.tzinfo is None:
            return int(time.mktime(d.timetuple()))
        return int(d.timestamp())
    except ValueError:
        return None


def _value(cols: list[str], row: list[Any], kind: str) -> float | None:
    """Pick 'combined' if present, else sum (or average for SOC) of per-inverter fields."""
    vals = dict(zip(cols, row, strict=False))
    for k in ("mean_combined", "combined"):
        if vals.get(k) not in (None, ""):
            return float(vals[k])
    parts = [float(v) for k, v in vals.items() if re.search(r"inverter_\d+|battery_\d+", k) and v not in (None, "")]
    if not parts:
        parts = [float(v) for k, v in vals.items() if k not in ("time", "name", "tags") and v not in (None, "")
                 and re.fullmatch(r"-?\d+(\.\d+)?(e-?\d+)?", str(v))]
    if not parts:
        return None
    return sum(parts) / len(parts) if kind == "soc" else sum(parts)


def _put(rows: dict[int, dict], ts: int, kind: str, v: float | None) -> None:
    if v is None:
        return
    b = ts - ts % 60
    rows.setdefault(b, {})[kind] = round(v, 1)


def parse_csv(text: str) -> dict[int, dict]:
    rows: dict[int, dict] = {}
    reader = csv.reader(io.StringIO(text))
    header: list[str] | None = None
    timecols = ("time", "timestamp", "date", "datetime")
    for rec in reader:
        if not rec or all(not x.strip() for x in rec):
            header = None
            continue
        if any(c.strip().lower() in timecols for c in rec):
            header = [c.strip() for c in rec]
            continue
        if header is None:
            continue
        low = [h.lower() for h in header]
        tcol = next((i for i, h in enumerate(low) if h in ("time", "timestamp", "date", "datetime")), 0)
        ts = parse_time(rec[tcol])
        if ts is None:
            continue
        if low and low[0] == "name":  # influx CLI CSV: name,time,field1,field2...
            kind = MEASUREMENTS.get(rec[0]) or classify(rec[0])
            if kind:
                _put(rows, ts, kind, _value(header, rec, kind))
            continue
        for i, h in enumerate(header):  # wide CSV
            if i == tcol:
                continue
            kind = classify(h)
            if kind and rec[i].strip() not in ("", "null", "None"):
                try:
                    _put(rows, ts, kind, float(rec[i]))
                except ValueError:
                    pass
    return rows


async def from_influx(host: str, port: int, db: str, user: str, password: str, start: int, end: int,
                      progress: Callable[[float, str], None]) -> dict[int, dict]:
    rows: dict[int, dict] = {}
    url = f"http://{host}:{port}/query"
    day = 86400
    total = max(1, (end - start) // day + 1)
    auth = {"u": user, "p": password} if user else {}
    async with aiohttp.ClientSession() as s:
        for i, t0 in enumerate(range(start, end, day)):
            t1 = min(end, t0 + day)
            q = ";".join(
                f'SELECT mean(*) FROM "{m}" WHERE time >= {t0}s AND time < {t1}s GROUP BY time(1m) fill(none)'
                for m in MEASUREMENTS
            )
            async with s.get(url, params={"db": db, "q": q, "epoch": "s", **auth},
                             timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status != 200:
                    raise RuntimeError(f"InfluxDB HTTP {r.status}: {(await r.text())[:200]}")
                data = await r.json(content_type=None)
            for res, kind in zip(data.get("results", []), MEASUREMENTS.values(), strict=False):
                if res.get("error"):
                    raise RuntimeError(res["error"])
                for series in res.get("series", []) or []:
                    cols = series["columns"]
                    for row in series["values"]:
                        _put(rows, int(row[0]), kind, _value(cols, row, kind))
            progress((i + 1) / total, time.strftime("%Y-%m-%d", time.localtime(t0)))
    return rows
