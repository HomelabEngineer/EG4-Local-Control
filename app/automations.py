"""Rule engine for automations.

A rule is either
  * condition-triggered: all/any conditions true for `for_seconds` -> run `actions`
    once; when they stop being true -> run `clear_actions` (optional), or
  * scheduled: at HH:MM on the selected weekdays -> run `actions`.

Rule JSON (stored in config.automations):
{
  "id": "...", "name": "Grid outage", "enabled": true,
  "trigger": "condition" | "schedule",
  "match": "all" | "any",
  "conditions": [{"metric": "grid_down", "op": "==", "value": true}],
  "for_seconds": 30,
  "window": {"start": "06:00", "end": "22:00"},          # optional, condition rules
  "schedule": {"time": "17:00", "days": [0,1,2,3,4,5,6]}, # schedule rules (0 = Monday)
  "cooldown_s": 300,
  "actions": [...], "clear_actions": [...]
}
Action types:
  {"type": "notify", "title": "...", "message": "SOC {soc}%", "level": "warning", "channels": []}
  {"type": "webhook", "url": "...", "method": "POST", "body": "{...}"}
  {"type": "set", "target": "all" | "<device id>", "kind": "value"|"bit"|"time", "addr": 105, "key": "...", "value": 30}
  {"type": "action", "target": "all" | "<device id>", "action": "quick_charge_start", "minutes": 60, ...}
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Awaitable, Callable

import aiohttp

from .notify import render

_LOGGER = logging.getLogger("eg4local.automation")

OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b, "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}

METRICS = {
    "soc": "Battery SOC (%)", "pv": "Solar power (W)", "battery": "Battery power (W, + charge)",
    "battery_charge": "Battery charge power (W)", "battery_discharge": "Battery discharge power (W)",
    "grid": "Grid power (W, + import)", "grid_import": "Grid import (W)", "grid_export": "Grid export (W)",
    "load": "Home load (W)", "generator": "Generator power (W)", "grid_down": "Grid outage (true/false)",
    "devices_offline": "Devices offline (count)", "inverter_temp_max": "Hottest inverter (°C)",
    "battery_temp_max": "Hottest battery (°C)", "pv_today": "Solar today (kWh)",
    "import_today": "Grid import today (kWh)", "export_today": "Export today (kWh)",
    "storm_active": "Storm mode active (true/false)", "boost_active": "Grid-charge boost active (true/false)",
    "forecast_today_kwh": "Solar forecast today (kWh)", "forecast_remaining_kwh": "Solar forecast remaining today (kWh)",
    "forecast_tomorrow_kwh": "Solar forecast tomorrow (kWh)",
    "hour": "Hour of day (0-23)", "weekday": "Weekday (0 = Mon)",
}


def _coerce(v: Any) -> Any:
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("true", "on", "yes"):
            return True
        if low in ("false", "off", "no"):
            return False
        try:
            return float(v)
        except ValueError:
            return v
    return v


def _in_window(win: dict | None, now: str) -> bool:
    if not win or not win.get("start") or not win.get("end"):
        return True
    s, e = win["start"], win["end"]
    return s <= now < e if s <= e else (now >= s or now < e)


class Engine:
    def __init__(self, run_action: Callable[[dict, dict], Awaitable[Any]]) -> None:
        self.rules: list[dict] = []
        self.state: dict[str, dict] = {}
        self.run_action = run_action  # (action, metrics) -> awaitable
        self.log: list[dict] = []

    def configure(self, rules: list[dict]) -> None:
        for r in rules:
            r.setdefault("id", secrets.token_hex(4))
        self.rules = rules
        self.state = {r["id"]: self.state.get(r["id"], {}) for r in rules}

    def _eval(self, rule: dict, m: dict) -> bool:
        res = []
        for c in rule.get("conditions", []):
            v = m.get(c.get("metric"))
            want = _coerce(c.get("value"))
            if v is None:
                res.append(False)
                continue
            try:
                res.append(OPS[c.get("op", "==")](v, want))
            except TypeError:
                res.append(False)
        if not res:
            return False
        return all(res) if rule.get("match", "all") == "all" else any(res)

    async def tick(self, m: dict) -> None:
        now = time.time()
        hhmm = time.strftime("%H:%M")
        today = time.strftime("%Y-%m-%d")
        wd = time.localtime().tm_wday
        for rule in self.rules:
            if not rule.get("enabled", True):
                continue
            st = self.state.setdefault(rule["id"], {})
            try:
                if rule.get("trigger") == "schedule":
                    sch = rule.get("schedule", {})
                    days = sch.get("days") or list(range(7))
                    if sch.get("time") == hhmm and wd in days and st.get("last_day") != f"{today} {hhmm}":
                        st["last_day"] = f"{today} {hhmm}"
                        await self._fire(rule, rule.get("actions", []), m, "scheduled")
                    continue
                ok = self._eval(rule, m) and _in_window(rule.get("window"), hhmm)
                if ok:
                    st.setdefault("since", now)
                    if (not st.get("active") and now - st["since"] >= float(rule.get("for_seconds", 0))
                            and now - st.get("last_fired", 0) >= float(rule.get("cooldown_s", 0))):
                        st["active"] = True
                        st["last_fired"] = now
                        await self._fire(rule, rule.get("actions", []), m, "triggered")
                else:
                    st.pop("since", None)
                    if st.get("active"):
                        st["active"] = False
                        if rule.get("clear_actions"):
                            await self._fire(rule, rule["clear_actions"], m, "cleared")
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Automation '%s' failed: %s", rule.get("name"), err)

    async def _fire(self, rule: dict, actions: list[dict], m: dict, why: str) -> None:
        _LOGGER.info("Automation '%s' %s", rule.get("name"), why)
        vals = {**m, "rule": rule.get("name", ""), "event": why}
        results = []
        for a in actions:
            try:
                r = await self.run_action(a, vals)
                results.append({"type": a.get("type"), "ok": True, "result": str(r)[:200]})
            except Exception as err:  # noqa: BLE001
                results.append({"type": a.get("type"), "ok": False, "error": str(err)})
                _LOGGER.warning("Automation '%s' action %s failed: %s", rule.get("name"), a.get("type"), err)
        self.log.append({"ts": time.time(), "rule": rule.get("name"), "event": why, "results": results})
        self.log = self.log[-300:]

    async def run_now(self, rule_id: str, m: dict) -> list[dict]:
        rule = next((r for r in self.rules if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError("unknown rule")
        await self._fire(rule, rule.get("actions", []), m, "run manually")
        return self.log[-1]["results"]


async def http_webhook(action: dict, vals: dict) -> int:
    body = render(action.get("body", ""), vals) if action.get("body") else None
    async with aiohttp.ClientSession() as s, s.request(
        action.get("method", "POST"), render(action["url"], vals), data=body,
        headers={"Content-Type": "application/json"} if body and body.lstrip().startswith("{") else None,
        timeout=aiohttp.ClientTimeout(total=20),
    ) as r:
        if r.status >= 400:
            raise RuntimeError(f"HTTP {r.status}")
        return r.status

