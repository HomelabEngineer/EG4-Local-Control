"""Storm Mode: NWS weather alerts for your ZIP code -> hold battery reserve, pre-charge.

While active:
  * on-grid discharge cut-off SOC (holding reg 105) is raised to `reserve_soc` on every
    inverter (original restored afterwards; most conservative value wins if another
    feature also holds it),
  * optionally a grid-charge boost to `precharge_soc` runs until the storm ends. With
    `offpeak_only`, that grid charge pauses during the utility's peak hours and resumes when
    they end, unless the storm is due within `peak_urgent_hours` (then it charges anyway),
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


def _minutes(hhmm: str) -> int:
    h, m = str(hhmm).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 24 and 0 <= m < 60) or h * 60 + m > 1440:
        raise ValueError(f"bad time {hhmm!r}")
    return h * 60 + m


def in_peak(periods: list[dict], now: dt.datetime | None = None) -> tuple[bool, dt.datetime | None]:
    """Is `now` (local time) inside a peak period? Returns (peak, when this peak period ends).
    Periods may cross midnight (start after end). Days: 0 = Monday ... 6 = Sunday."""
    now = now or dt.datetime.now()
    m = now.hour * 60 + now.minute
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for p in periods or []:
        try:
            s, e = _minutes(p["start"]), _minutes(p["end"])
        except (KeyError, ValueError):
            continue
        days = set(p.get("days") or range(7))
        if s == e:
            continue
        if s < e:
            if now.weekday() in days and s <= m < e:
                return True, midnight + dt.timedelta(minutes=e)
        else:  # overnight, e.g. 22:00-06:00
            if now.weekday() in days and m >= s:
                return True, midnight + dt.timedelta(days=1, minutes=e)
            if (now.weekday() - 1) % 7 in days and m < e:
                return True, midnight + dt.timedelta(minutes=e)
    return False, None


def _parse(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


class Storm:
    def __init__(self, apply: Callable[[bool, StormConfig], Awaitable[None]],
                 notify: Callable[[str, str, str], Awaitable[Any]],
                 charge: Callable[[bool, StormConfig], Awaitable[None]] | None = None) -> None:
        self.cfg = StormConfig()
        self.apply = apply  # battery reserve on/off
        self.charge = charge  # grid charge on/off (time-of-use aware)
        self.notify = notify
        self.state: dict = {"active": False, "manual": None, "alerts": [], "last_check": None,
                            "error": "", "active_since": None, "clear_after": None, "forecast": None}
        try:
            self.state.update(json.loads(STATE_FILE.read_text()))
        except Exception:  # noqa: BLE001
            pass
        self._next = 0.0
        self._tou_next = 0.0

    def configure(self, cfg: StormConfig) -> None:
        self.cfg = cfg
        self._next = 0.0
        self._tou_next = 0.0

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
                onsets = [o for o in (_parse(h.get("onset")) for h in hits) if o is not None]
                self.state["onset"] = min(onsets) if onsets else (time.time() if hits else None)
                if hits:
                    trigger_reason = ", ".join(sorted({h["event"] for h in hits}))
                fc = data["forecast"]
                if not trigger_reason and fc and self.cfg.forecast_thunder_pct and fc["pct"] >= self.cfg.forecast_thunder_pct:
                    trigger_reason = f"Thunderstorms forecast ({fc['pct']}% at {fc['time'][11:16]})"
                    self.state["onset"] = _parse(fc.get("time"))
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
        if active:
            await self._sync_charge(force=True)
        else:
            await self._charge(False)
            self.state["charge_note"] = ""
        self._save()
        _LOGGER.warning("Storm mode %s: %s", "ON" if active else "OFF", reason)
        if self.cfg.notify:
            if active:
                charge = ""
                if self.cfg.precharge:
                    charge = (f", pre-charging to {self.cfg.precharge_soc}% from grid." if self.state.get("charging")
                              else f". Grid pre-charge to {self.cfg.precharge_soc}% waits for off-peak hours: "
                                   f"{self.state.get('charge_note', '')}.")
                msg = f"{reason}. Holding {self.cfg.reserve_soc}% battery reserve" + (charge or ".")
            else:
                msg = f"{reason}. Normal battery settings restored."
            await self.notify("Storm mode " + ("ON" if active else "OFF"), msg, "warning" if active else "info")

    # ---------------------------------------------------------------- time-of-use grid charging
    def charge_plan(self, now: dt.datetime | None = None) -> tuple[bool, str]:
        """Should the storm pre-charge run right now? Returns (charge, explanation)."""
        c = self.cfg
        if not c.precharge:
            return False, "grid pre-charge is off"
        if not c.offpeak_only:
            return True, "charging from the grid"
        peak, until = in_peak(c.peak_periods, now)
        if not peak:
            return True, "charging from the grid (off-peak)"
        onset = self.state.get("onset")
        ts = (now or dt.datetime.now()).timestamp()
        if c.peak_urgent_hours > 0 and onset is not None and onset - ts <= c.peak_urgent_hours * 3600:
            due = "now" if onset <= ts else f"in {max(1, round((onset - ts) / 60))} min"
            return True, f"charging during peak hours: the storm is due {due}"
        return False, f"paused for peak hours until {until.strftime('%-I:%M %p') if until else 'they end'}"

    def solar_first_now(self, soc: float | None) -> bool:
        """Keep solar for the battery right now (evcc gets no excess)? Ends at the pre-charge target."""
        c = self.cfg
        if c.solar_first not in ("peak", "always") or not self.state.get("active"):
            return False
        if soc is not None and soc >= c.precharge_soc:
            return False
        return c.solar_first == "always" or in_peak(c.peak_periods)[0]

    async def _charge(self, on: bool) -> None:
        if self.charge is not None:
            await self.charge(on, self.cfg)
        self.state["charging"] = on

    async def _sync_charge(self, force: bool = False) -> None:
        want, note = self.charge_plan()
        self.state["charge_note"] = note
        if force or want != bool(self.state.get("charging")):
            await self._charge(want)
            if not force:
                _LOGGER.warning("Storm pre-charge %s: %s", "resumed" if want else "paused", note)

    async def tou_tick(self) -> None:
        """Every 30 s: start or pause the storm grid charge as peak hours begin and end."""
        if time.time() < self._tou_next:
            return
        self._tou_next = time.time() + 30
        if not self.state.get("active"):
            return
        try:
            await self._sync_charge()
            self._save()
        except Exception as err:  # noqa: BLE001
            self.state["error"] = f"could not change the storm pre-charge: {err}"
            _LOGGER.warning("Storm pre-charge change failed: %s", err)

    async def set_manual(self, mode: str | None) -> None:
        self.state["manual"] = mode  # "on", "off" or None (auto)
        self._next = 0
        self._save()
