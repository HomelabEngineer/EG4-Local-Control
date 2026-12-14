"""Solar production forecast from array size, orientation and location.

Weather: Open-Meteo (free, no key). For every array we request the hourly
global *tilted* irradiance for that array's tilt/azimuth, then
    P = kWp × GTI/1000 × performance_ratio × (1 + γ·(T_cell − 25))
    T_cell ≈ T_air + 0.03·GTI       (NOCT-style approximation, γ = −0.35 %/°C)
summed over arrays and clipped to the AC/PV limit. Open-Meteo radiation values
are the mean of the *preceding* hour, so each value is energy for (t-1h, t].

Auto-calibration: the forecast is multiplied by a factor learned from your own
history (90th percentile of actual / predicted over the last 21 days). The high
percentile is used because curtailment on full-battery days only ever lowers
actual production.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from typing import Any

import aiohttp

from .config import DATA_DIR, SolarConfig

_LOGGER = logging.getLogger("eg4local.forecast")
CACHE = DATA_DIR / "forecast.json"
OPEN_METEO = os.environ.get("OPEN_METEO_URL", "https://api.open-meteo.com/v1/forecast")
WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "drizzle",
       53: "drizzle", 55: "drizzle", 61: "rain", 63: "rain", 65: "heavy rain", 71: "snow", 73: "snow", 75: "heavy snow",
       80: "showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers", 95: "thunderstorm",
       96: "thunderstorm", 99: "thunderstorm"}


async def geocode_zip(zip_code: str) -> tuple[float, float, str]:
    async with aiohttp.ClientSession() as s, s.get(f"https://api.zippopotam.us/us/{zip_code.strip()[:5]}",
                                                   timeout=aiohttp.ClientTimeout(total=15)) as r:
        if r.status != 200:
            raise ValueError(f"ZIP {zip_code} not found")
        p = (await r.json())["places"][0]
        return round(float(p["latitude"]), 4), round(float(p["longitude"]), 4), f"{p['place name']}, {p['state abbreviation']}"


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class Forecast:
    def __init__(self, db_path) -> None:
        self.cfg = SolarConfig()
        self.data: dict[str, Any] = {}
        self.error = ""
        self.place = ""
        self._next = 0.0
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS forecast_daily(day TEXT PRIMARY KEY, predicted REAL)")
            self.db.commit()
        try:
            cached = json.loads(CACHE.read_text())
            self.data, self.place = cached.get("data", {}), cached.get("place", "")
        except Exception:  # noqa: BLE001
            pass

    def configure(self, cfg: SolarConfig, fallback_zip: str = "", fallback_lat=None, fallback_lon=None) -> None:
        self.cfg = cfg
        self.fallback = (fallback_zip, fallback_lat, fallback_lon)
        self._next = 0.0

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled and any(a.kwp > 0 for a in self.cfg.arrays)

    async def _location(self) -> tuple[float, float]:
        c = self.cfg
        if c.lat is not None and c.lon is not None:
            return c.lat, c.lon
        z, flat, flon = getattr(self, "fallback", ("", None, None))
        if not c.zip_code and flat is not None and flon is not None:
            return flat, flon
        zip_code = c.zip_code or z
        if not zip_code:
            raise ValueError("set a ZIP code (Solar forecast settings) or latitude/longitude")
        c.lat, c.lon, self.place = await geocode_zip(zip_code)
        return c.lat, c.lon

    async def refresh(self) -> None:
        lat, lon = await self._location()
        series: dict[int, dict] = {}
        async with aiohttp.ClientSession() as s:
            for i, arr in enumerate(a for a in self.cfg.arrays if a.kwp > 0):
                params = {
                    "latitude": lat, "longitude": lon, "timezone": "auto", "past_days": 1, "forecast_days": 3,
                    "hourly": "global_tilted_irradiance,temperature_2m,cloud_cover,weather_code",
                    "tilt": arr.tilt, "azimuth": (arr.azimuth % 360) - 180,  # compass 180 (south) -> Open-Meteo 0
                    "timeformat": "unixtime",
                }
                async with s.get(OPEN_METEO, params=params,
                                 timeout=aiohttp.ClientTimeout(total=25)) as r:
                    if r.status != 200:
                        raise RuntimeError(f"Open-Meteo HTTP {r.status}: {(await r.text())[:200]}")
                    h = (await r.json())["hourly"]
                for t, g, temp, cc, wc in zip(h["time"], h["global_tilted_irradiance"], h["temperature_2m"],
                                              h["cloud_cover"], h["weather_code"], strict=False):
                    g = g or 0.0
                    tcell = (temp if temp is not None else 20) + 0.03 * g
                    kw = arr.kwp * g / 1000 * self.cfg.performance_ratio * (1 - 0.0035 * (tcell - 25))
                    e = series.setdefault(int(t), {"kw": 0.0, "cloud": cc, "code": wc})
                    e["kw"] += max(kw, 0.0)
                    if i == 0:
                        e["cloud"], e["code"] = cc, wc
        lim = self.cfg.ac_limit_kw or 0
        curve = [{"ts": t, "kw": round(min(v["kw"], lim) if lim else v["kw"], 3), "cloud": v["cloud"], "code": v["code"]}
                 for t, v in sorted(series.items())]
        self.data = {"curve": curve, "fetched": time.time(), "lat": lat, "lon": lon}
        # store raw daily predictions (energy for (t-1h, t] belongs to the day of t-1h)
        days: dict[str, float] = {}
        for p in curve:
            days[_day(p["ts"] - 1800)] = days.get(_day(p["ts"] - 1800), 0.0) + p["kw"]
        with self.lock:
            for d, kwh in days.items():
                if d <= _day(time.time()):  # only past/today values become calibration evidence
                    self.db.execute("INSERT OR REPLACE INTO forecast_daily VALUES(?,?)", (d, round(kwh, 2)))
            self.db.commit()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({"data": self.data, "place": self.place}))
        _LOGGER.info("Solar forecast updated: today %.1f kWh raw", days.get(_day(time.time()), 0))

    async def tick(self) -> None:
        if not self.enabled or time.time() < self._next:
            return
        self._next = time.time() + 1800
        try:
            await self.refresh()
            self.error = ""
        except Exception as err:  # noqa: BLE001
            self.error = str(err) or type(err).__name__
            self._next = time.time() + 300
            _LOGGER.warning("Solar forecast failed: %s", err)

    def calibration(self, actual_by_day: dict[str, float]) -> tuple[float, int]:
        if not self.cfg.auto_calibrate:
            return 1.0, 0
        with self.lock:
            rows = self.db.execute("SELECT day, predicted FROM forecast_daily ORDER BY day DESC LIMIT 22").fetchall()
        today = _day(time.time())
        ratios = []
        for d, pred in rows:
            act = actual_by_day.get(d)
            if d == today or not act or not pred or pred < 2:
                continue
            r = act / pred
            if 0.3 < r < 1.6:
                ratios.append(r)
        if len(ratios) < 3:
            return 1.0, len(ratios)
        ratios.sort()
        p90 = ratios[min(len(ratios) - 1, int(math.ceil(0.9 * len(ratios))) - 1)]
        return round(max(0.6, min(1.4, p90)), 3), len(ratios)

    def summary(self, pv_today_actual: float, actual_by_day: dict[str, float]) -> dict:
        out: dict[str, Any] = {"enabled": self.enabled, "error": self.error, "place": self.place,
                               "fetched": self.data.get("fetched")}
        curve = self.data.get("curve") or []
        if not curve:
            return out
        k, n = self.calibration(actual_by_day)
        now = time.time()
        today, tomorrow = _day(now), _day(now + 86400)
        yesterday = _day(now - 86400)
        tot = {yesterday: 0.0, today: 0.0, tomorrow: 0.0}
        remaining = 0.0
        for p in curve:
            start, end = p["ts"] - 3600, p["ts"]
            e = p["kw"] * k
            d = _day(start + 1800)
            if d in tot:
                tot[d] += e
            if d == today and end > now:
                remaining += e * min(1.0, (end - max(start, now)) / 3600)
        out.update({
            "calibration": k, "calibration_days": n,
            "today_predicted": round(tot[today], 1),
            "today_generated": round(pv_today_actual or 0, 1),
            "today_remaining": round(remaining, 1),
            "tomorrow_predicted": round(tot[tomorrow], 1),
            "yesterday_actual": actual_by_day.get(yesterday),
            "yesterday_predicted": round(tot[yesterday], 1),
            "curve": [{"ts": p["ts"] - 1800, "kw": round(p["kw"] * k, 3), "cloud": p["cloud"],
                       "sky": WMO.get(p["code"], "")} for p in curve
                      if _day(p["ts"] - 1800) in (today, tomorrow)],
            "now_condition": next((WMO.get(p["code"], "") for p in curve if p["ts"] >= now), ""),
            "peak_kw_today": round(max((p["kw"] * k for p in curve if _day(p["ts"] - 1800) == today), default=0), 2),
        })
        return out

