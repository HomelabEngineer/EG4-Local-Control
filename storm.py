"""Storm Mode: NWS weather alerts for your ZIP code -> hold battery reserve, pre-charge.

While active:
  * on-grid discharge cut-off SOC (holding reg 105) is raised to `reserve_soc` on every
    inverter (original restored afterwards; most conservative value wins if another
    feature also holds it),
  * optionally a grid-charge boost to `precharge_soc` runs until the storm ends,
  * alerts are sent on start / end.
Data: api.weather.gov (US only, free, no key). ZIP -> lat/lon via zippopotam.us.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Any, Awaitable, Callable

import aiohttp

from .config import DATA_DIR, StormConfig

_LOGGER = logging.getLogger("eg4local.storm")
UA = {"User-Agent": "eg4-local-control (self-hosted solar controller)", "Accept": "application/geo+json"}
STATE_FILE = DATA_DIR / "storm.json"

ALL_EVENTS = [
    "Tornado Watch", "Tornado Warning", "Severe Thunderstorm Watch", "Severe Thunderstorm Warning",
    "Hurricane Watch", "Hurricane Warning", "Tropical Storm Watch", "Tropical Storm Warning",
    "Storm Surge Watch", "Storm Surge Warning", "Extreme Wind Warning", "High Wind Watch", "High Wind Warning",
    "Wind Advisory", "Winter Storm Watch", "Winter Storm Warning", "Ice Storm Warning", "Blizzard Warning",
    "Winter Weather Advisory", "Flash Flood Watch", "Flash Flood Warning", "Flood Watch", "Flood Warning",
    "Red Flag Warning", "Fire Weather Watch", "Extreme Heat Warning", "Excessive Heat Warning",
    "Special Weather Statement",
]


def _parse(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


class Storm:
    def __init__(self, apply: Callable[[bool, StormConfig], Awaitable[None]],
                 notify: Callable[[str, str, str], Awaitable[Any]]) -> None:
        self.cfg = StormConfig()
        self.apply = apply
        self.notify = notify
        self.state: dict = {"active": False, "manual": None, "alerts": [], "last_check": None,
                            "error": "", "active_since": None, "clear_after": None, "forecast": None}
        try:
            self.state.update(json.loads(STATE_FILE.read_text()))
        except Exception:  # noqa: BLE001
            pass
        self._next = 0.0

    def configure(self, cfg: StormConfig) -> None:
        self.cfg = cfg
        self._next = 0.0

    def _save(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(self.state))

    async def locate(self) -> tuple[float, float]:
        c = self.cfg
        if c.lat is not None and c.lon is not None:
            return c.lat, c.lon
        if not c.zip_code:
            raise ValueError("set a ZIP code (or latitude/longitude)")
        async with aiohttp.ClientSession() as s, s.get(f"https://api.zippopotam.us/us/{c.zip_code.strip()[:5]}",
                                                       timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                raise ValueError(f"ZIP {c.zip_code} not found")
            p = (await r.json())["places"][0]
            c.lat, c.lon = round(float(p["latitude"]), 4), round(float(p["longitude"]), 4)
            self.state["place"] = f"{p['place name']}, {p['state abbreviation']}"
            return c.lat, c.lon

    async def fetch(self) -> dict:
        lat, lon = await self.locate()
        out: dict[str, Any] = {"alerts": [], "forecast": None}
        async with aiohttp.ClientSession(headers=UA) as s:
            async with s.get("https://api.weather.gov/alerts/active", params={"point": f"{lat},{lon}"},
                             timeout=aiohttp.ClientTimeout(total=20)) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
            for f in data.get("features", []):
                p = f.get("properties", {})
                out["alerts"].append({
                    "event": p.get("event"), "headline": p.get("headline"), "severity": p.get("severity"),
                    "onset": p.get("onset") or p.get("effective"), "ends": p.get("ends") or p.get("expires"),
                    "area": p.get("areaDesc"),
                })
            if self.cfg.forecast_thunder_pct:
                async with s.get(f"https://api.weather.gov/points/{lat},{lon}", timeout=aiohttp.ClientTimeout(total=20)) as r:
                    r.raise_for_status()
                    hourly = (await r.json(content_type=None))["properties"]["forecastHourly"]
                async with s.get(hourly, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    r.raise_for_status()
                    periods = (await r.json(content_type=None))["properties"]["periods"]
                horizon = time.time() + self.cfg.lookahead_hours * 3600
                best = None
                for p in periods:
                    st = _parse(p.get("startTime")) or 0
                    if st > horizon:
                        break
                    if "thunder" in (p.get("shortForecast") or "").lower():
                        pop = (p.get("probabilityOfPrecipitation") or {}).get("value") or 0
                        if best is None or pop > best["pct"]:
                            best = {"pct": pop, "time": p.get("startTime"), "text": p.get("shortForecast")}
                out["forecast"] = best
        return out

    def _matching(self, alerts: list[dict]) -> list[dict]:
        wanted = {e.lower() for e in self.cfg.events}
        horizon = time.time() + self.cfg.lookahead_hours * 3600
        res = []
        for a in alerts:
            if (a.get("event") or "").lower() not in wanted:
                continue
            onset = _parse(a.get("onset"))
            if onset is not None and onset > horizon:
                continue
            res.append(a)
        return res

    async def tick(self, grid_down: bool | None) -> None:
        if time.time() < self._next:
            return
        self._next = time.time() + max(2, self.cfg.check_minutes) * 60
        if not self.cfg.enabled and self.state.get("manual") is None:
            if self.state["active"]:
                await self._set(False, "Storm mode disabled")
            return
        trigger_reason = ""
        if self.cfg.enabled:
            try:
                data = await self.fetch()
                self.state["alerts"] = data["alerts"]
                self.state["forecast"] = data["forecast"]
                self.state["error"] = ""
                self.state["last_check"] = time.time()
                hits = self._matching(data["alerts"])
                if hits:
                    trigger_reason = ", ".join(sorted({h["event"] for h in hits}))
                fc = data["forecast"]
                if not trigger_reason and fc and self.cfg.forecast_thunder_pct and fc["pct"] >= self.cfg.forecast_thunder_pct:
                    trigger_reason = f"Thunderstorms forecast ({fc['pct']}% at {fc['time'][11:16]})"
            except Exception as err:  # noqa: BLE001
                self.state["error"] = str(err)
                _LOGGER.warning("Storm check failed: %s", err)
                self._save()
                return  # keep current state on errors
        manual = self.state.get("manual")
        if manual == "on":
            want, reason = True, "manually activated"
        elif manual == "off":
            want, reason = False, "manually deactivated"
        elif trigger_reason:
            want, reason = True, trigger_reason
            self.state["clear_after"] = None
        elif self.state["active"]:
            ca = self.state.get("clear_after")
            if ca is None:
                self.state["clear_after"] = time.time() + self.cfg.hold_hours * 3600
                want, reason = True, "holding after alerts ended"
            else:
                want, reason = time.time() < ca, "alerts ended"
        else:
            want, reason = False, ""
        self.state["reason"] = reason
        if want != self.state["active"]:
            try:
                await self._set(want, reason)
            except Exception as err:  # noqa: BLE001
                self.state["error"] = f"could not apply storm settings: {err}"
                _LOGGER.warning("Storm mode change failed (retrying in 1 min): %s", err)
                self._next = time.time() + 60
        self._save()

    async def _set(self, active: bool, reason: str) -> None:
        await self.apply(active, self.cfg)
        self.state["active"] = active
        self.state["active_since"] = time.time() if active else None
        self.state["clear_after"] = None if active else self.state.get("clear_after")
        self._save()
        _LOGGER.warning("Storm mode %s: %s", "ON" if active else "OFF", reason)
        if self.cfg.notify:
            if active:
                msg = (f"{reason}. Holding {self.cfg.reserve_soc}% battery reserve"
                       + (f", pre-charging to {self.cfg.precharge_soc}% from grid." if self.cfg.precharge else "."))
            else:
                msg = f"{reason}. Normal battery settings restored."
            await self.notify("Storm mode " + ("ON" if active else "OFF"), msg, "warning" if active else "info")

    async def set_manual(self, mode: str | None) -> None:
        self.state["manual"] = mode  # "on", "off" or None (auto)
        self._next = 0
        self._save()
