"""evcc support: meter values, excess-solar probe and battery mode control.

The probe problem
-----------------
When the batteries are full (or nearly), the inverter throttles its MPPTs down to
whatever the house + battery can absorb. evcc then sees grid ≈ 0 W with no export and
can't know more PV is available, so the EV never ramps up.

The probe
---------
While SOC ≥ probe_min_soc, PV ≥ probe_min_pv_w, grid import and battery discharge are
both within tolerance and there is no real export already, the *evcc grid value* is
reported `probe_offset_w` lower than reality (a small fake export). evcc ramps the
charger up by about that amount, the inverter un-throttles to cover it, and the probe
keeps nudging upward one step per evcc cycle.

As soon as the extra load is served by the grid (import > tolerance) or by the battery
(discharge > tolerance), the offset drops to 0 immediately and stays 0 for `cooldown_s`.
evcc then sees the real import/discharge and steps the charger back down. Result: the
EV tracks the PV ceiling without pulling from grid or battery for more than one evcc cycle.
"""

from __future__ import annotations

import json
import logging
import math
import time
from typing import Any

from .config import DATA_DIR, EvccConfig

_LOGGER = logging.getLogger("eg4local.evcc")
MODE_FILE = DATA_DIR / "evcc_mode.json"


class Probe:
    def __init__(self) -> None:
        self.cfg = EvccConfig()
        self.offset = 0
        self.state = "off"
        self.reason = ""
        self.cooldown_until = 0.0
        self.last: dict = {}

    def configure(self, cfg: EvccConfig) -> None:
        self.cfg = cfg
        if not cfg.probe_enabled:
            self.offset, self.state, self.reason = 0, "off", "disabled"

    def update(self, m: dict) -> int:
        c = self.cfg
        now = time.time()
        if not c.probe_enabled:
            self.offset, self.state = 0, "off"
            return 0
        soc, pv = m.get("soc"), m.get("pv") or 0
        imp, exp = m.get("grid_import") or 0, m.get("grid_export") or 0
        dis = m.get("battery_discharge") or 0
        if m.get("grid_down"):
            self.offset, self.state, self.reason = 0, "idle", "grid down"
        elif imp > c.import_tolerance_w or dis > c.discharge_tolerance_w:
            if self.offset:
                _LOGGER.info("evcc probe backing off: import %s W, battery discharge %s W", imp, dis)
                self.cooldown_until = now + c.cooldown_s
            self.offset, self.state = 0, "backoff"
            self.reason = f"import {imp:.0f} W / discharge {dis:.0f} W — evcc must step down"
        elif now < self.cooldown_until:
            self.offset, self.state = 0, "cooldown"
            self.reason = f"waiting {self.cooldown_until - now:.0f}s before probing again"
        elif soc is None or soc < c.probe_min_soc:
            self.offset, self.state, self.reason = 0, "idle", f"SOC {soc}% < {c.probe_min_soc}%"
        elif pv < c.probe_min_pv_w:
            self.offset, self.state, self.reason = 0, "idle", f"PV {pv:.0f} W < {c.probe_min_pv_w} W"
        elif exp >= c.probe_offset_w:
            self.offset, self.state, self.reason = 0, "idle", "real export visible — no probe needed"
        else:
            self.offset, self.state = c.probe_offset_w, "probing"
            self.reason = f"offering {c.probe_offset_w} W extra to evcc"
        self.last = {"grid_real": m.get("grid"), "grid_evcc": (m.get("grid") or 0) - self.offset}
        return self.offset

    def status(self) -> dict:
        return {"enabled": self.cfg.probe_enabled, "offset": self.offset, "state": self.state,
                "reason": self.reason, **self.last}


def evcc_values(m: dict, offset: int, solar_first_headroom: float | None = None) -> dict:
    """Values in evcc's sign conventions (grid + import, battery + discharge).

    With `solar_first_headroom` (Storm Mode keeping solar for the battery), evcc is shown no
    spare solar: no export, no battery charging, and whatever more the battery could still
    take shows as grid import. So evcc won't start, and will step down, solar charging.
    """
    grid = m.get("grid") or 0
    bat = m.get("battery") or 0  # + charge / - discharge
    out = {
        "grid_power": round(grid - offset),
        "grid_power_real": round(grid),
        "pv_power": round(m.get("pv") or 0),
        "battery_power": round(-bat),
        "battery_soc": m.get("soc"),
        "load_power": round(m.get("load") or 0),
        "probe_offset": offset,
        "solar_first": solar_first_headroom is not None,
    }
    if solar_first_headroom is not None:
        out["grid_power"] = round(max(grid, 0) + max(solar_first_headroom, 0))
        out["battery_power"] = round(max(-bat, 0))  # report discharge only, never charging
        out["probe_offset"] = 0
    return out


class BatteryMode:
    """evcc batterymode: 1 normal, 2 hold (no discharge), 3 charge (from grid)."""

    def __init__(self, mgr: Any) -> None:
        self.mgr = mgr
        self.cfg = EvccConfig()
        self.suspended = False  # Storm Mode is keeping the battery charge to itself
        try:
            self.mode = int(json.loads(MODE_FILE.read_text()).get("mode", 1))
        except Exception:  # noqa: BLE001
            self.mode = 1

    def configure(self, cfg: EvccConfig) -> None:
        self.cfg = cfg

    async def set(self, mode: int) -> None:
        if mode not in (1, 2, 3):
            raise ValueError("batterymode must be 1 (normal), 2 (hold) or 3 (charge)")
        if mode == self.mode:
            return
        invs = [d for d in self.mgr.inverters() if d.obj is not None]
        # leave previous mode
        for d in invs:
            await self.mgr.release("evcc", d)
            await self.mgr.boost_stop(d, "evcc")
        if mode == 2:
            for d in invs:
                soc = (d.snapshot.get("props") or {}).get("battery_soc") or 0
                await self.mgr.override("evcc", d, 105, max(5, min(100, math.ceil(soc))), "max")
        elif mode == 3:
            if self.suspended:
                _LOGGER.info("evcc 'charge' noted but not started: Storm Mode is keeping solar for the battery")
            else:
                for d in invs:
                    await self.mgr.boost_start(d, self.cfg.charge_power_kw, self.cfg.charge_soc, 0, owner="evcc")
        self.mode = mode
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        MODE_FILE.write_text(json.dumps({"mode": mode}))
        _LOGGER.info("evcc battery mode -> %s", {1: "normal", 2: "hold", 3: "charge"}[mode])

    async def suspend(self, on: bool) -> None:
        """Pause (or resume) an evcc grid charge while Storm Mode keeps solar for the battery."""
        if on == self.suspended:
            return
        self.suspended = on
        if self.mode != 3:
            return
        for d in [d for d in self.mgr.inverters() if d.obj is not None]:
            if on:
                await self.mgr.boost_stop(d, "evcc")
            else:
                await self.mgr.boost_start(d, self.cfg.charge_power_kw, self.cfg.charge_soc, 0, owner="evcc")
        _LOGGER.info("evcc 'charge' %s by Storm Mode", "paused" if on else "resumed")


def evcc_yaml(prefix: str, http_base: str, token: str, battery_kwh: float | None) -> dict[str, str]:
    """Ready-to-paste evcc.yaml snippets (batterymode uses evcc's switch/case form)."""
    cap = f"\n    capacity: {battery_kwh:g} # kWh" if battery_kwh else "\n    capacity: 28.6 # kWh — set your bank size"
    q = f"?token={token}" if token else ""

    def mqtt_case(n: int, label: str) -> str:
        return f"""      - case: {n} # {label}
        set:
          source: mqtt
          topic: {prefix}/evcc/batterymode/set
          payload: "{n}"
"""

    def http_case(n: int, label: str) -> str:
        return f"""      - case: {n} # {label}
        set:
          source: http
          method: POST
          uri: {http_base}/api/evcc/batterymode/{n}{q}
"""

    mqtt = f"""# --- evcc.yaml : EG4 Local Control via MQTT ---------------------------------
mqtt:
  broker: <your-broker-ip>:1883
  # user: ...
  # password: ...

meters:
  - name: eg4_grid
    type: custom
    power:
      source: mqtt
      topic: {prefix}/evcc/grid_power/state      # + import / - export (includes probe offset)
      timeout: 60s
  - name: eg4_pv
    type: custom
    power:
      source: mqtt
      topic: {prefix}/evcc/pv_power/state
      timeout: 60s
  - name: eg4_battery
    type: custom
    power:
      source: mqtt
      topic: {prefix}/evcc/battery_power/state   # + discharge / - charge
      timeout: 60s
    soc:
      source: mqtt
      topic: {prefix}/evcc/battery_soc/state{cap}
    batterymode:                                  # optional: evcc may hold or grid-charge the bank
      source: switch
      switch:
{mqtt_case(1, "normal")}{mqtt_case(2, "hold (no discharge)")}{mqtt_case(3, "charge from grid")}
site:
  title: Home
  meters:
    grid: eg4_grid
    pv: [eg4_pv]
    battery: [eg4_battery]
"""
    http = f"""# --- evcc.yaml : EG4 Local Control via HTTP (no broker needed) --------------
meters:
  - name: eg4_grid
    type: custom
    power:
      source: http
      uri: {http_base}/api/evcc{q}
      jq: .grid_power                            # includes probe offset
  - name: eg4_pv
    type: custom
    power:
      source: http
      uri: {http_base}/api/evcc{q}
      jq: .pv_power
  - name: eg4_battery
    type: custom
    power:
      source: http
      uri: {http_base}/api/evcc{q}
      jq: .battery_power
    soc:
      source: http
      uri: {http_base}/api/evcc{q}
      jq: .battery_soc{cap}
    batterymode:
      source: switch
      switch:
{http_case(1, "normal")}{http_case(2, "hold (no discharge)")}{http_case(3, "charge from grid")}
site:
  title: Home
  meters:
    grid: eg4_grid
    pv: [eg4_pv]
    battery: [eg4_battery]
"""
    return {"mqtt": mqtt, "http": http}
