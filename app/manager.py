"""Device manager: connections, polling, snapshots and every write path."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import enum
import json
import logging
import time
from collections import deque
from typing import Any

from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.mid_device import MIDDevice
from pylxpweb.registers import HOLDING_BY_API_KEY
from pylxpweb.transports import (
    create_dongle_transport,
    create_modbus_transport,
    create_serial_transport,
)

from . import gridboss_map as gbm
from . import inverter_map as im
from .config import DATA_DIR, AppConfig, DeviceConfig
from .history import History

_LOGGER = logging.getLogger("eg4local")

GRIDBOSS_CODE = 50
SKIP_PROPS = {"is_local_only", "battery_bank", "parameters"}


class EventLog(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.events: deque[dict] = deque(maxlen=800)

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("pylxpweb") and record.levelno < logging.WARNING:
            return
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            msg = str(record.msg)
        self.events.append({
            "ts": record.created, "level": record.levelname,
            "source": record.name, "msg": msg[:1000],
        })


EVENTS = EventLog()


def _clean(v: Any) -> Any:
    if isinstance(v, enum.Enum):
        return v.value
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items() if k != "provenance"}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, float):
        return round(v, 3)
    return v


def _dc(obj: Any) -> dict | None:
    if obj is None or not dataclasses.is_dataclass(obj):
        return None
    d = dataclasses.asdict(obj)
    d.pop("provenance", None)
    return _clean(d)


def _props(obj: Any) -> dict:
    out = {}
    for name in dir(type(obj)):
        if name.startswith("_") or name in SKIP_PROPS:
            continue
        if not isinstance(getattr(type(obj), name, None), property):
            continue
        try:
            v = getattr(obj, name)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(v, enum.Enum):
            v = v.value
        if v is None or isinstance(v, (int, float, str, bool)):
            out[name] = _clean(v)
    return out


class Dev:
    def __init__(self, cfg: DeviceConfig) -> None:
        self.cfg = cfg
        self.obj: BaseInverter | MIDDevice | None = None
        self.transport: Any = None
        self.kind: str = cfg.kind
        self.status = "connecting"
        self.error = ""
        self.last_ok: float | None = None
        self.snapshot: dict = {}
        self.info: dict = {}
        self.lock = asyncio.Lock()
        self.polls = 0
        self.task: asyncio.Task | None = None
        self.wake = asyncio.Event()

    def public(self) -> dict:
        return {
            "id": self.cfg.id, "name": self.cfg.name or self.cfg.serial or self.cfg.host,
            "kind": self.kind, "status": self.status, "error": self.error,
            "last_ok": self.last_ok, "serial": self.cfg.serial,
            "transport": self.cfg.transport, "host": self.cfg.host,
            "info": self.info,
        }


class Manager:
    def __init__(self, cfg: AppConfig, history: History) -> None:
        self.cfg = cfg
        self.history = history
        self.devs: dict[str, Dev] = {}
        self._hist_task: asyncio.Task | None = None
        self.boost: dict[str, dict] = self._load_boost()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        for dc in self.cfg.devices:
            if not dc.enabled:
                continue
            dev = Dev(dc)
            self.devs[dc.id] = dev
            dev.task = asyncio.create_task(self._run(dev), name=f"dev-{dc.id}")
        self._hist_task = asyncio.create_task(self._history_loop())
        self._boost_task = asyncio.create_task(self._boost_watch())

    async def stop(self) -> None:
        for t in [d.task for d in self.devs.values()] + [self._hist_task, getattr(self, "_boost_task", None)]:
            if t:
                t.cancel()
        for d in self.devs.values():
            await self._close(d)
        self.devs.clear()

    async def reload(self, cfg: AppConfig) -> None:
        await self.stop()
        self.cfg = cfg
        await self.start()

    async def _close(self, dev: Dev) -> None:
        t = dev.transport
        dev.transport = None
        dev.obj = None
        if t is not None:
            try:
                await t.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def _make_transport(self, c: DeviceConfig) -> Any:
        if c.transport == "dongle":
            if not (c.host and c.dongle_serial and c.serial):
                raise ValueError("Dongle transport needs host, dongle serial and device serial")
            return create_dongle_transport(
                host=c.host, dongle_serial=c.dongle_serial, inverter_serial=c.serial,
                port=c.port or 8000, timeout=10.0,
            )
        if c.transport == "modbus":
            if not (c.host and c.serial):
                raise ValueError("Modbus transport needs host and device serial")
            return create_modbus_transport(
                host=c.host, serial=c.serial, port=c.port or 502, unit_id=c.unit_id, timeout=10.0,
            )
        if not (c.serial_port and c.serial):
            raise ValueError("Serial transport needs a serial port and device serial")
        return create_serial_transport(
            port=c.serial_port, serial=c.serial, baudrate=c.baudrate, unit_id=c.unit_id,
        )

    async def _connect(self, dev: Dev) -> None:
        c = dev.cfg
        dev.status = "connecting"
        t = self._make_transport(c)
        await t.connect()
        dev.transport = t
        code = 0
        try:
            code = (await t.read_parameters(19, 1)).get(19, 0)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: could not read device type: %s", c.name or c.serial, err)
        kind = c.kind
        if kind == "auto":
            kind = "gridboss" if code == GRIDBOSS_CODE else "inverter"
        dev.kind = kind
        if kind == "gridboss":
            dev.obj = await MIDDevice.from_transport(t)
        else:
            dev.obj = await BaseInverter.from_transport(t)
            try:
                pr = await t.read_parameters(107, 2)
                dev.info["parallel_number"] = pr.get(107)
                dev.info["parallel_phase"] = pr.get(108)
            except Exception:  # noqa: BLE001
                pass
        dev.info["device_type_code"] = code
        try:
            fw = await t.read_parameters(7, 4)
            chars = []
            for a in (7, 8):
                w = fw.get(a, 0)
                chars += [chr(w & 0xFF), chr(w >> 8)]
            dev.info["firmware"] = "".join(ch for ch in chars if ch.isprintable() and ch != "\0") + "-" + "".join(
                f"{fw.get(a, 0) & 0xFF:02X}{fw.get(a, 0) >> 8:02X}" for a in (9, 10)
            )
        except Exception:  # noqa: BLE001
            pass
        dev.info["model"] = getattr(dev.obj, "model", "")
        dev.info["family"] = _clean(getattr(dev.obj, "model_family", None)) if kind == "inverter" else "GridBOSS"
        _LOGGER.info("Connected %s (%s, %s) via %s %s", c.name or c.serial, kind, dev.info.get("model"), c.transport, c.host or c.serial_port)

    async def _run(self, dev: Dev) -> None:
        backoff = 5
        while True:
            try:
                if dev.obj is None:
                    async with dev.lock:
                        await self._connect(dev)
                    backoff = 5
                await self._poll(dev)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                dev.status = "error"
                dev.error = str(err) or type(err).__name__
                _LOGGER.warning("%s: %s", dev.cfg.name or dev.cfg.serial, dev.error)
                await self._close(dev)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
                continue
            dev.wake.clear()
            try:
                await asyncio.wait_for(dev.wake.wait(), timeout=max(3, self.cfg.poll_interval))
            except TimeoutError:
                pass

    async def _poll(self, dev: Dev) -> None:
        obj = dev.obj
        assert obj is not None
        async with dev.lock:
            if isinstance(obj, MIDDevice):
                await obj.refresh()
                snap = {"props": _props(obj), "runtime": _dc(getattr(obj, "_transport_runtime", None))}
                try:
                    r20 = (await dev.transport.read_parameters(20, 1)).get(20)
                    if r20 is not None:
                        snap["port_modes"] = {p: gbm.port_mode(r20, p) for p in gbm.PORTS}
                except Exception:  # noqa: BLE001
                    pass
            else:
                include = dev.polls % 6 == 0
                await obj.refresh(force=True, include_parameters=include)
                snap = {
                    "props": _props(obj),
                    "runtime": _dc(getattr(obj, "_transport_runtime", None)),
                    "energy": _dc(getattr(obj, "_transport_energy", None)),
                    "battery": _dc(getattr(obj, "_transport_battery", None)),
                }
                params = getattr(obj, "parameters", None)
                if isinstance(params, dict):
                    snap["parameters"] = _clean(params)
                elif dev.snapshot.get("parameters"):
                    snap["parameters"] = dev.snapshot["parameters"]
        dev.polls += 1
        dev.snapshot = snap
        if snap["props"].get("transport_link_down"):
            dev.status = "offline"
            dev.error = "link down"
        else:
            dev.status = "online"
            dev.error = ""
            dev.last_ok = time.time()

    def kick(self, dev: Dev) -> None:
        dev.wake.set()

    async def reconnect(self, dev: Dev) -> None:
        """Drop the link and let the poll loop open a fresh one."""
        async with dev.lock:
            await self._close(dev)
        dev.status = "connecting"
        dev.error = ""
        self.kick(dev)

    # ------------------------------------------------------------------ aggregates
    def inverters(self) -> list[Dev]:
        return [d for d in self.devs.values() if d.kind == "inverter"]

    def gridbosses(self) -> list[Dev]:
        return [d for d in self.devs.values() if d.kind == "gridboss"]

    def system(self) -> dict:
        invs = [d for d in self.inverters() if d.snapshot]
        gbs = [d for d in self.gridbosses() if d.snapshot]
        P = lambda d, k: (d.snapshot.get("props", {}).get(k) or 0)  # noqa: E731
        pv = sum(P(d, "pv_total_power") for d in invs)
        chg = sum(P(d, "battery_charge_power") for d in invs)
        dis = sum(P(d, "battery_discharge_power") for d in invs)
        caps, socs = [], []
        for d in invs:
            soc = P(d, "battery_soc")
            cap = ((d.snapshot.get("battery") or {}).get("max_capacity")) or 1
            socs.append(soc * cap)
            caps.append(cap)
        soc = round(sum(socs) / sum(caps), 1) if caps else None
        today = {k: round(sum(P(d, f"energy_today_{k}") for d in invs), 2)
                 for k in ("charging", "discharging", "import", "export", "usage")}
        today["pv"] = round(sum(P(d, "total_energy_today") for d in invs), 2)
        if gbs:
            # In GridBOSS systems the inverters' own grid registers are unreliable and the
            # GridBOSS "load" CT only covers the non-backup load port, so whole-home load
            # comes from the energy balance on the GridBOSS grid CT (same as pylxpweb /
            # eg4_web_monitor): load = PV + discharge - charge + grid import + generator.
            g = gbs[0]
            grid = P(g, "grid_power")
            gen = P(g, "generator_power")
            load = max(0.0, pv + dis - chg + grid + gen)
            smart = {p: (P(g, f"smart_load{p}_power")) for p in gbm.PORTS}
            gp = g.snapshot.get("props", {})
            if gp.get("e_to_user_today") is not None:
                today["import"] = round(gp.get("e_to_user_today") or 0, 2)
            if gp.get("e_to_grid_today") is not None:
                today["export"] = round(gp.get("e_to_grid_today") or 0, 2)
            today["usage"] = round(max(0.0, today["pv"] + today["discharging"] + today["import"]
                                       - today["charging"] - today["export"]), 2)
        else:
            grid = sum(P(d, "power_to_user") - P(d, "power_to_grid") for d in invs)
            gen = sum(P(d, "generator_power") for d in invs)
            balance = max(0.0, pv + dis - chg + grid + gen)
            load = sum(P(d, "consumption_power") for d in invs) or balance
            smart = {}
            if not today["usage"]:
                today["usage"] = round(max(0.0, today["pv"] + today["discharging"] + today["import"]
                                           - today["charging"] - today["export"]), 2)
        groups: dict[str, list[str]] = {}
        for d in self.inverters():
            key = str(d.info.get("parallel_number", "?"))
            groups.setdefault(key, []).append(d.cfg.id)
        return {
            "pv": pv, "battery": chg - dis, "battery_charge": chg, "battery_discharge": dis,
            "soc": soc, "grid": grid, "load": load, "generator": gen, "smart_ports": smart,
            "today": today, "has_gridboss": bool(gbs), "parallel_groups": groups,
            "online": sum(1 for d in self.devs.values() if d.status == "online"),
            "total": len(self.devs), "boost": self.boost, "ts": time.time(),
        }

    async def _history_loop(self) -> None:
        while True:
            await asyncio.sleep(max(10, self.cfg.poll_interval))
            try:
                s = self.system()
                if any(d.status == "online" for d in self.devs.values()):
                    self.history.add(s)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("history: %s", err)

    # ------------------------------------------------------------------ raw access
    def get(self, dev_id: str) -> Dev:
        dev = self.devs.get(dev_id)
        if dev is None:
            raise KeyError(f"unknown device {dev_id}")
        return dev

    def _require(self, dev: Dev) -> Any:
        if dev.transport is None or dev.obj is None:
            raise RuntimeError(f"{dev.cfg.name or dev.cfg.serial} is not connected ({dev.error or dev.status})")
        return dev.transport

    async def read_holding(self, dev: Dev, start: int, count: int) -> dict[int, int]:
        t = self._require(dev)
        out: dict[int, int] = {}
        async with dev.lock:
            a = start
            while a < start + count:
                n = min(40, start + count - a)
                out.update(await t.read_parameters(a, n))
                a += n
        return out

    async def read_input(self, dev: Dev, start: int, count: int) -> dict[int, int]:
        t = self._require(dev)
        out: dict[int, int] = {}
        async with dev.lock:
            a = start
            while a < start + count:
                n = min(40, start + count - a)
                vals = await t._read_input_registers(a, n)  # noqa: SLF001
                out.update({a + i: v for i, v in enumerate(vals)})
                a += n
        return out

    async def write_raw(self, dev: Dev, values: dict[int, int], *, verify: bool = True) -> dict[int, int]:
        t = self._require(dev)
        for a, v in values.items():
            if not 0 <= int(v) <= 0xFFFF or a < 0:
                raise ValueError(f"register {a}: value {v} out of range")
        async with dev.lock:
            # One register per frame (Modbus FC06). EG4 firmware rejects FC16
            # multi-register writes on several blocks (e.g. schedule registers),
            # so never batch. Order is preserved: callers rely on it.
            for a, v in values.items():
                ok = await t.write_parameters({int(a): int(v)})
                if ok is False:
                    raise RuntimeError(f"device rejected the write to register {a}")
            readback: dict[int, int] = {}
            if verify:
                for a in values:
                    readback.update(await t.read_parameters(int(a), 1))
        _LOGGER.info("%s: wrote %s", dev.cfg.name or dev.cfg.serial, {int(a): int(v) for a, v in values.items()})
        if verify:
            bad = {a: (v, readback.get(int(a))) for a, v in values.items() if readback.get(int(a)) != int(v)}
            if bad:
                _LOGGER.warning("%s: read-back mismatch %s (device may clamp or ignore)", dev.cfg.name, bad)
        if isinstance(dev.obj, BaseInverter):
            try:
                dev.obj._invalidate_parameters_cache()  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
        self.kick(dev)
        return readback

    async def write_named(self, dev: Dev, params: dict[str, Any]) -> None:
        t = self._require(dev)
        async with dev.lock:
            ok = await t.write_named_parameters(params)
        if ok is False:
            raise RuntimeError("device rejected the write")
        _LOGGER.info("%s: set %s", dev.cfg.name or dev.cfg.serial, params)
        if isinstance(dev.obj, BaseInverter):
            try:
                dev.obj._invalidate_parameters_cache()  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
        self.kick(dev)

    # ------------------------------------------------------------------ inverter settings
    async def inverter_settings(self, dev: Dev) -> list[dict]:
        t = self._require(dev)
        reg_map = im.mapping_for(t)
        addrs = list(reg_map) + list(im.SCHEDULE_REGS)
        raw: dict[int, int] = {}
        for start, count in im.read_blocks(addrs):
            try:
                raw.update(await self.read_holding(dev, start, count))
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("settings read %s+%s failed: %s", start, count, err)
        full_map = dict(reg_map)
        for a in im.SCHEDULE_REGS:
            full_map.setdefault(a, [f"SCHEDULE_{a}"])
        return im.build_settings(full_map, raw, getattr(t, "_is_bit_field_register", None))

    async def set_inverter_value(self, dev: Dev, addr: int, value: float) -> dict:
        raw = im.eng_to_raw(addr, value)
        t = self._require(dev)
        keys = im.mapping_for(t).get(addr, [])
        if keys:
            d = HOLDING_BY_API_KEY.get(keys[0])
            if d is not None and not d.writable:
                raise ValueError(f"register {addr} ({keys[0]}) is read-only")
            if (d is not None and int(d.scale) == 1 and addr not in im.SCALE_OVERRIDES and d.unit in ("A", "%", "min", "s")):
                if d.min_value is not None and raw < d.min_value or d.max_value is not None and raw > d.max_value:
                    raise ValueError(f"value must be between {d.min_value} and {d.max_value}")
        return await self.user_write(dev, addr, raw)

    async def set_time(self, dev: Dev, addr: int, value: str) -> dict:
        return await self.user_write(dev, addr, im.time_to_raw(value))

    async def user_write(self, dev: Dev, addr: int, raw: int) -> dict:
        """A setting change from a person or an automation. If the app is holding this register
        (Storm Mode reserve, evcc hold), the new value becomes the one restored when the hold
        ends, and the hold keeps winning until then (for "max" holds, the higher value wins)."""
        o = self.overrides.get(f"{dev.cfg.id}:{addr}")
        if not o or not o["owners"]:
            rb = await self.write_raw(dev, {addr: raw})
            return {"addr": addr, "raw": raw, "readback": rb.get(addr)}
        o["orig"] = int(raw)
        self._save_boost()
        held = max(o["owners"].values()) if o["policy"] == "max" else list(o["owners"].values())[-1]
        eff = max(held, int(raw)) if o["policy"] == "max" else held
        rb = await self.write_raw(dev, {addr: eff})
        owners = ", ".join(o["owners"])
        if eff != raw:
            _LOGGER.warning("%s: register %d set to %d, but %s is holding it at %d; %d applies when that ends",
                            dev.cfg.name, addr, raw, owners, eff, raw)
        return {"addr": addr, "raw": raw, "readback": rb.get(addr), "held_by": list(o["owners"]),
                "applied": eff, "after_hold": raw}

    async def enforce_overrides(self) -> list[str]:
        """Re-assert held registers that something outside the app changed (EG4 app or cloud,
        another tool, the inverter itself). The outside value becomes the one restored later."""
        fixed = []
        for key, o in list(self.overrides.items()):
            if not o["owners"]:
                continue
            dev_id, reg = key.rsplit(":", 1)
            d, reg = self.devs.get(dev_id), int(reg)
            if d is None or d.obj is None:
                continue
            eff = max(o["owners"].values()) if o["policy"] == "max" else list(o["owners"].values())[-1]
            try:
                cur = (await self.read_holding(d, reg, 1))[reg]
                if cur == eff:
                    continue
                o["orig"] = cur
                self._save_boost()
                await self.write_raw(d, {reg: eff})
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("%s: could not re-check held register %d: %s", d.cfg.name, reg, err)
                continue
            msg = f"{d.cfg.name}: register {reg} was changed to {cur} outside this app; set back to {eff} for {', '.join(o['owners'])}"
            _LOGGER.warning(msg)
            fixed.append(msg)
        return fixed

    # ------------------------------------------------------------------ GridBOSS settings
    async def gridboss_settings(self, dev: Dev) -> dict:
        raw: dict[int, int] = {}
        for start, count in gbm.READ_BLOCKS:
            try:
                raw.update(await self.read_holding(dev, start, count))
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("gridboss read %s+%s failed: %s", start, count, err)
        ports = []
        r20 = raw.get(gbm.REG_PORT_MODE)
        for p in gbm.PORTS:
            fields = []
            for key, f in gbm.FIELDS.items():
                if not f.group.startswith(f"port{p}:") or f.register not in raw:
                    continue
                fields.append({"key": key, "label": f.label, "unit": f.unit, "group": f.group.split(":")[1],
                               "kind": f.kind, "value": gbm.decode(f, raw[f.register]), "register": f.register})
            for group, label, reg in gbm.WINDOWS:
                if group.startswith(f"port{p}:") and reg in raw:
                    fields.append({"key": f"WIN_{reg}", "label": label, "unit": "", "group": group.split(":")[1],
                                   "kind": "time", "value": gbm.time_decode(raw[reg]), "register": reg})
            ports.append({"port": p, "mode": gbm.port_mode(r20, p) if r20 is not None else None, "fields": fields})
        gen = [{"label": lbl, "register": reg, "raw": raw.get(reg), "writable": w}
               for lbl, (reg, w) in gbm.GENERATOR_RAW.items()]
        return {"ports": ports, "generator": gen, "modes": gbm.PORT_MODES}

    async def gridboss_set(self, dev: Dev, key: str, value: Any) -> dict:
        if key.startswith("PORT_MODE_"):
            port = int(key.rsplit("_", 1)[1])
            cur = (await self.read_holding(dev, gbm.REG_PORT_MODE, 1))[gbm.REG_PORT_MODE]
            new = gbm.set_port_mode(cur, port, int(value))
            return {"readback": await self.write_raw(dev, {gbm.REG_PORT_MODE: new})}
        if key.startswith("WIN_"):
            reg = int(key[4:])
            if not any(r == reg for _g, _l, r in gbm.WINDOWS):
                raise ValueError("unknown window register")
            return {"readback": await self.write_raw(dev, {reg: gbm.time_encode(str(value))})}
        if key.startswith("GEN_"):
            reg = int(key[4:])
            allowed = {r for (r, w) in gbm.GENERATOR_RAW.values() if w}
            if reg not in allowed:
                raise ValueError("register not writable")
            return {"readback": await self.write_raw(dev, {reg: int(value)})}
        f = gbm.FIELDS.get(key)
        if f is None:
            raise ValueError(f"unknown GridBOSS field {key}")
        cur = (await self.read_holding(dev, f.register, 1))[f.register]
        return {"readback": await self.write_raw(dev, {f.register: gbm.encode(f, cur, value)})}

    # ------------------------------------------------------------------ AC charge boost
    # A boost can be held by several "owners" (manual, storm, evcc). It starts when the
    # first owner acquires it and the original settings are restored when the last
    # owner releases it.
    BOOST_REGS = [21, 66, 67, 68, 69, 70, 71, 72, 73, 120]
    BOOST_FILE = DATA_DIR / "boost.json"
    OVR_FILE = DATA_DIR / "overrides.json"

    def _load_boost(self) -> dict:
        try:
            b = json.loads(self.BOOST_FILE.read_text())
        except Exception:  # noqa: BLE001
            b = {}
        for v in b.values():
            v.setdefault("owners", ["manual"])
        try:
            self.overrides: dict[str, dict] = json.loads(self.OVR_FILE.read_text())
        except Exception:  # noqa: BLE001
            self.overrides = {}
        return b

    def _save_boost(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.BOOST_FILE.write_text(json.dumps(self.boost))
        self.OVR_FILE.write_text(json.dumps(self.overrides))

    async def boost_start(self, dev: Dev, power_kw: float, soc: int, minutes: int, owner: str = "manual") -> dict:
        """Force grid charging now: AC charge ON, window 00:00-23:59, power & SOC target."""
        cur = self.boost.get(dev.cfg.id)
        if cur:
            if owner not in cur["owners"]:
                cur["owners"].append(owner)
            if owner == "manual":
                cur["until"] = time.time() + minutes * 60 if minutes else None
            self._save_boost()
            return cur
        snap = await self.read_holding(dev, 21, 1)
        snap.update(await self.read_holding(dev, 66, 8))
        snap.update(await self.read_holding(dev, 120, 1))
        saved = {str(a): snap[a] for a in self.BOOST_REGS if a in snap}
        if len(saved) != len(self.BOOST_REGS):
            raise RuntimeError("could not read current settings; boost not started")
        self.boost[dev.cfg.id] = {"saved": saved, "until": time.time() + minutes * 60 if (minutes and owner == "manual") else None,
                                  "power_kw": power_kw, "soc": soc, "owners": [owner]}
        self._save_boost()
        # dict order = write order: configure first, enable AC charge last
        new = {
            66: im.eng_to_raw(66, power_kw), 67: max(1, min(101, int(soc))),
            68: 0x0000, 69: im.time_to_raw("23:59"), 70: 0, 71: 0, 72: 0, 73: 0,
            120: snap[120] & ~0x0E & 0xFFFF,  # AC charge type = Time
            21: snap[21] | (1 << 7),  # AC charge enable
        }
        await self.write_raw(dev, new)
        _LOGGER.info("%s: AC charge boost started by %s (%.1f kW to %d%%, %s)", dev.cfg.name, owner, power_kw, soc,
                     f"{minutes} min" if minutes and owner == "manual" else "until released")
        return self.boost[dev.cfg.id]

    async def boost_stop(self, dev: Dev, owner: str | None = None) -> None:
        """owner=None forces the boost off for everyone (UI stop button)."""
        b = self.boost.get(dev.cfg.id)
        if not b:
            return
        if owner is not None:
            if owner in b["owners"]:
                b["owners"].remove(owner)
            if b["owners"]:
                self._save_boost()
                return
        saved = {int(a): v for a, v in b["saved"].items()}
        cur21 = (await self.read_holding(dev, 21, 1))[21]
        # restore only the AC-charge bit of reg 21 so other toggles changed meanwhile survive
        saved[21] = (cur21 & ~(1 << 7)) | (saved[21] & (1 << 7))
        cur120 = (await self.read_holding(dev, 120, 1))[120]
        saved[120] = (cur120 & ~0x0E) | (saved[120] & 0x0E)
        # disable/restore the AC-charge bit first, then the rest
        ordered = {21: saved.pop(21)} | saved
        await self.write_raw(dev, ordered)
        self.boost.pop(dev.cfg.id, None)
        self._save_boost()
        _LOGGER.info("%s: AC charge boost stopped, settings restored", dev.cfg.name)

    async def _boost_watch(self) -> None:
        while True:
            await asyncio.sleep(15)
            for dev_id, b in list(self.boost.items()):
                dev = self.devs.get(dev_id)
                if dev is None or dev.obj is None:
                    continue
                if b.get("until") and time.time() >= b["until"]:
                    try:
                        b["until"] = None
                        await self.boost_stop(dev, "manual")
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.warning("boost restore failed for %s: %s (will retry)", dev.cfg.name, err)
                        b["until"] = time.time()

    # ------------------------------------------------------------------ register overrides
    # Temporary values owned by a feature (storm reserve, evcc hold). The original value
    # is restored when the last owner releases. Policy "max" = most conservative wins.
    async def override(self, owner: str, dev: Dev, reg: int, value: int, policy: str = "max") -> None:
        key = f"{dev.cfg.id}:{reg}"
        o = self.overrides.get(key)
        if o is None:
            cur = (await self.read_holding(dev, reg, 1))[reg]
            o = {"orig": cur, "owners": {}, "policy": policy}
            self.overrides[key] = o
        o["owners"][owner] = int(value)
        self._save_boost()
        eff = max(o["owners"].values()) if o["policy"] == "max" else int(value)
        await self.write_raw(dev, {reg: eff})

    async def release(self, owner: str, dev: Dev | None = None) -> None:
        for key, o in list(self.overrides.items()):
            dev_id, reg = key.rsplit(":", 1)
            if dev is not None and dev_id != dev.cfg.id:
                continue
            if owner not in o["owners"]:
                continue
            d = self.devs.get(dev_id)
            o["owners"].pop(owner)
            if d is None or d.obj is None:
                self._save_boost()
                continue  # restored later by retry_releases()
            if o["owners"]:
                eff = max(o["owners"].values()) if o["policy"] == "max" else list(o["owners"].values())[-1]
                await self.write_raw(d, {int(reg): eff})
            else:
                await self.write_raw(d, {int(reg): o["orig"]})
                self.overrides.pop(key)
            self._save_boost()

    async def retry_releases(self) -> None:
        """Restore originals whose owners are gone but whose device was offline."""
        for key, o in list(self.overrides.items()):
            if o["owners"]:
                continue
            dev_id, reg = key.rsplit(":", 1)
            d = self.devs.get(dev_id)
            if d is not None and d.obj is not None:
                try:
                    await self.write_raw(d, {int(reg): o["orig"]})
                    self.overrides.pop(key)
                    self._save_boost()
                except Exception:  # noqa: BLE001
                    pass

    def owned(self, owner: str) -> bool:
        return any(owner in o["owners"] for o in self.overrides.values()) or any(
            owner in b.get("owners", []) for b in self.boost.values())

    # ------------------------------------------------------------------ metrics for rules / mqtt
    def metrics(self) -> dict:
        s = self.system()
        invs = [d for d in self.inverters() if d.snapshot]
        gbs = [d for d in self.gridbosses() if d.snapshot]
        grid_down = None
        if gbs:
            p = gbs[0].snapshot.get("props", {})
            gv = p.get("grid_voltage") or 0
            grid_down = bool(p.get("is_off_grid")) or gv < 50
        elif invs:
            grid_down = all((d.snapshot.get("props", {}).get("grid_voltage_r") or 0) < 50 for d in invs)
        temps = [d.snapshot.get("props", {}).get("inverter_temperature") or 0 for d in invs]
        bat_t = [d.snapshot.get("props", {}).get("battery_temperature") or 0 for d in invs]
        now = time.localtime()
        return {
            "soc": s["soc"], "pv": s["pv"], "battery": s["battery"],
            "battery_charge": s["battery_charge"], "battery_discharge": s["battery_discharge"],
            "grid": s["grid"], "grid_import": max(s["grid"], 0), "grid_export": max(-s["grid"], 0),
            "load": s["load"], "generator": s["generator"], "grid_down": grid_down,
            "devices_online": s["online"], "devices_total": s["total"],
            "devices_offline": s["total"] - s["online"],
            "inverter_temp_max": max(temps) if temps else None,
            "battery_temp_max": max(bat_t) if bat_t else None,
            "pv_today": s["today"]["pv"], "import_today": s["today"]["import"], "export_today": s["today"]["export"],
            "hour": now.tm_hour, "minute": now.tm_min, "weekday": (now.tm_wday), "time": time.strftime("%H:%M"),
            "boost_active": bool(self.boost),
        }
