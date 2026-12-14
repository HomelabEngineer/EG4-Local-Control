"""MQTT publisher: per-system / per-device topics + evcc topics + commands.

Topics (prefix default "eg4local"):
  <p>/status                                   online / offline (retained, LWT)
  <p>/total/<metric>/state                     pv_power, battery_power (+charge/-discharge), grid_power
                                               (+import/-export), load_power, battery_state_of_charge,
                                               pv_energy, grid_energy_in, grid_energy_out, load_energy,
                                               battery_energy_in, battery_energy_out, grid_down ...
  <p>/inverter_<n>/<metric>/state              per inverter
  <p>/gridboss_<n>/<metric>/state              per GridBOSS
  <p>/battery_<n>_<m>/<metric>/state           per battery module (inverter n, module m)
  <p>/evcc/<grid_power|pv_power|battery_power|battery_soc|probe_offset>/state   evcc sign conventions
  <p>/state                                    whole system as JSON
Subscribed:
  <p>/evcc/batterymode/set                     1 normal, 2 hold, 3 charge
  <p>/command                                  JSON like POST /api/group (only if allow_commands)
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from typing import Any, Awaitable, Callable

import aiomqtt

from .config import MqttConfig

_LOGGER = logging.getLogger("eg4local.mqtt")


class MqttLink:
    def __init__(self, on_batterymode: Callable[[int], Awaitable[Any]],
                 on_command: Callable[[dict], Awaitable[Any]]) -> None:
        self.cfg = MqttConfig()
        self.on_batterymode = on_batterymode
        self.on_command = on_command
        self.client: aiomqtt.Client | None = None
        self.connected = False
        self.error = ""
        self.sent = 0
        self._task: asyncio.Task | None = None

    async def configure(self, cfg: MqttConfig) -> None:
        self.cfg = cfg
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        self.connected = False
        if cfg.enabled and cfg.host:
            self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        c = self.cfg
        p = c.prefix.strip("/") or "eg4local"
        while True:
            try:
                tls = ssl.create_default_context() if c.tls else None
                async with aiomqtt.Client(
                    hostname=c.host, port=c.port, username=c.username or None, password=c.password or None,
                    tls_context=tls, identifier=f"eg4-local-{p}",
                    will=aiomqtt.Will(f"{p}/status", "offline", retain=True),
                ) as client:
                    self.client = client
                    self.connected = True
                    self.error = ""
                    _LOGGER.info("MQTT connected to %s:%s (prefix %s)", c.host, c.port, p)
                    await client.publish(f"{p}/status", "online", retain=True)
                    await client.subscribe(f"{p}/evcc/batterymode/set")
                    if c.allow_commands:
                        await client.subscribe(f"{p}/command")
                    async for msg in client.messages:
                        await self._handle(p, str(msg.topic), msg.payload)
            except asyncio.CancelledError:
                self.connected = False
                raise
            except Exception as err:  # noqa: BLE001
                self.connected = False
                self.client = None
                self.error = str(err)
                _LOGGER.warning("MQTT: %s (retrying in 10s)", err)
                await asyncio.sleep(10)

    async def _handle(self, p: str, topic: str, payload: Any) -> None:
        text = payload.decode() if isinstance(payload, (bytes, bytearray)) else str(payload)
        try:
            if topic == f"{p}/evcc/batterymode/set":
                await self.on_batterymode(int(float(text)))
                if self.client:
                    await self.client.publish(f"{p}/evcc/batterymode/state", text.strip(), retain=True)
            elif topic == f"{p}/command" and self.cfg.allow_commands:
                res = await self.on_command(json.loads(text))
                if self.client:
                    await self.client.publish(f"{p}/command/response", json.dumps(res, default=str))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("MQTT command on %s failed: %s", topic, err)
            if self.client:
                await self.client.publish(f"{p}/command/response", json.dumps({"ok": False, "error": str(err)}))

    async def publish(self, topics: dict[str, Any], state: dict) -> None:
        if not (self.connected and self.client):
            return
        p = self.cfg.prefix.strip("/") or "eg4local"
        try:
            for t, v in topics.items():
                if v is None:
                    continue
                if isinstance(v, bool):
                    v = "true" if v else "false"
                await self.client.publish(f"{p}/{t}/state", str(v), retain=self.cfg.retain)
            await self.client.publish(f"{p}/state", json.dumps(state, default=str), retain=self.cfg.retain)
            self.sent += 1
        except Exception as err:  # noqa: BLE001
            self.error = str(err)

    def status(self) -> dict:
        return {"enabled": self.cfg.enabled, "connected": self.connected, "error": self.error,
                "published": self.sent, "prefix": self.cfg.prefix}


def build_topics(mgr: Any, m: dict, evcc_vals: dict) -> dict[str, Any]:
    s = mgr.system()
    t: dict[str, Any] = {
        "total/pv_power": round(s["pv"]), "total/battery_power": round(s["battery"]),
        "total/grid_power": round(s["grid"]), "total/load_power": round(s["load"]),
        "total/generator_power": round(s["generator"] or 0),
        "total/battery_state_of_charge": s["soc"],
        "total/pv_energy": s["today"]["pv"], "total/grid_energy_in": s["today"]["import"],
        "total/grid_energy_out": s["today"]["export"], "total/load_energy": s["today"]["usage"],
        "total/battery_energy_in": s["today"]["charging"], "total/battery_energy_out": s["today"]["discharging"],
        "total/grid_down": m.get("grid_down"), "total/devices_online": s["online"],
        "total/storm_mode": m.get("storm_active"),
        "total/pv_forecast_today": m.get("forecast_today_kwh"),
        "total/pv_forecast_remaining": m.get("forecast_remaining_kwh"),
        "total/pv_forecast_tomorrow": m.get("forecast_tomorrow_kwh"),
    }
    for k, v in evcc_vals.items():
        t[f"evcc/{k}"] = v
    for n, d in enumerate(mgr.inverters(), 1):
        p = (d.snapshot or {}).get("props") or {}
        if not p:
            continue
        pre = f"inverter_{n}"
        for key, src in (("pv_power", "pv_total_power"), ("pv_power_1", "pv1_power"), ("pv_power_2", "pv2_power"),
                         ("pv_power_3", "pv3_power"), ("pv_voltage_1", "pv1_voltage"), ("pv_voltage_2", "pv2_voltage"),
                         ("pv_voltage_3", "pv3_voltage"), ("battery_voltage", "battery_voltage"),
                         ("battery_state_of_charge", "battery_soc"), ("battery_power", "battery_power"),
                         ("load_power", "consumption_power"), ("grid_voltage", "grid_voltage_r"),
                         ("grid_frequency", "grid_frequency"), ("temperature", "inverter_temperature"),
                         ("battery_temperature", "battery_temperature"), ("device_mode", "status_text"),
                         ("eps_power", "eps_power")):
            if p.get(src) is not None:
                t[f"{pre}/{key}"] = p[src]
        t[f"{pre}/grid_power"] = round((p.get("power_to_user") or 0) - (p.get("power_to_grid") or 0))
        t[f"{pre}/serial_number"] = d.cfg.serial
        bat = (d.snapshot or {}).get("battery") or {}
        for b in bat.get("batteries") or []:
            bp = f"battery_{n}_{(b.get('battery_index') or 0) + 1}"
            for key in ("soc", "soh", "voltage", "current", "cycle_count", "max_cell_voltage",
                        "min_cell_voltage", "max_cell_temperature", "min_cell_temperature"):
                if b.get(key) is not None:
                    t[f"{bp}/{key}"] = b[key]
    for n, d in enumerate(mgr.gridbosses(), 1):
        p = (d.snapshot or {}).get("props") or {}
        pre = f"gridboss_{n}"
        for key in ("grid_power", "load_power", "grid_voltage", "grid_frequency", "ups_power", "generator_power",
                    "grid_l1_power", "grid_l2_power", "load_l1_power", "load_l2_power", "is_off_grid",
                    "smart_load1_power", "smart_load2_power", "smart_load3_power", "smart_load4_power"):
            if p.get(key) is not None:
                t[f"{pre}/{key}"] = p[key]
    return t
