"""Built-in Modbus TCP simulator: two FlexBOSS21 inverters + one GridBOSS.

Lets you try the whole web UI (and lets the test-suite run) without hardware.
Enable with SIMULATOR=1; it listens on 127.0.0.1:5020 with unit ids 1, 2 (FlexBOSS21)
and 3 (GridBOSS). Writes from the UI change the simulated behaviour (quick
charge, AC charge, forced discharge, standby, SOC limits...).
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time

import struct

_LOGGER = logging.getLogger(__name__)

SIM_PORT = 5020
FLEXBOSS_CODE = 10284
GRIDBOSS_CODE = 50

SIM_DEVICES = [
    {"unit": 1, "serial": "5200000001", "kind": "inverter"},
    {"unit": 2, "serial": "5200000002", "kind": "inverter"},
    {"unit": 3, "serial": "4500000003", "kind": "gridboss"},
]


class _Block:
    """Plain register block. ``values[addr + 1]`` holds register ``addr``."""

    def __init__(self, size: int) -> None:
        self.values = [0] * (size + 2)

    def get(self, addr: int, count: int) -> list[int] | None:
        if addr < 0 or addr + count + 1 > len(self.values):
            return None
        return self.values[addr + 1 : addr + 1 + count]

    def set(self, addr: int, vals: list[int]) -> bool:
        if addr < 0 or addr + len(vals) + 1 > len(self.values):
            return False
        for n, v in enumerate(vals):
            self.values[addr + 1 + n] = v & 0xFFFF
        return True


def _serial_words(serial: str) -> list[int]:
    s = serial.encode().ljust(10, b"\0")[:10]
    return [s[i] | (s[i + 1] << 8) for i in range(0, 10, 2)]


class SimInverter:
    def __init__(self, unit: int, serial: str) -> None:
        self.unit = unit
        self.serial = serial
        self.hr = _Block(1000)
        self.ir = _Block(5200)
        self.soc = 55.0 + unit * 7
        self.e_today = {k: 0.0 for k in ("pv", "chg", "dis", "imp", "exp", "load")}
        self.e_total = {k: 1000.0 * unit for k in ("pv", "chg", "dis", "imp", "exp", "load")}
        h = self.hr.values
        # pymodbus blocks are 1-based internally; index = address + 1
        def sethr(addr, val):
            h[addr + 1] = val & 0xFFFF
        sethr(0, 0x4B46)  # model words (arbitrary)
        sethr(2, 26); sethr(3, 12); sethr(4, 13)
        sethr(7, 0x4146); sethr(8, 0x4241); sethr(9, 0x2525); sethr(10, 0x0019)
        sethr(15, unit); sethr(19, FLEXBOSS_CODE)
        sethr(21, (1 << 0) | (1 << 9) | (1 << 15))  # EPS on, power on, feed-in on
        sethr(64, 100); sethr(65, 100); sethr(66, 120); sethr(67, 100)
        sethr(68, 0x0002); sethr(69, 0x0006)  # AC charge 02:00-06:00
        sethr(74, 150); sethr(75, 100); sethr(82, 100); sethr(83, 20)
        sethr(99, 560); sethr(100, 480); sethr(101, 200); sethr(102, 200)
        sethr(103, 2000); sethr(104, 2000); sethr(105, 20); sethr(107, 1); sethr(108, 0)
        sethr(110, 1 << 7); sethr(125, 15); sethr(158, 480); sethr(159, 540); sethr(160, 20)
        sethr(161, 90); sethr(169, 480); sethr(179, (1 << 3)); sethr(227, 100); sethr(228, 576)
        self._sethr = sethr

    def hreg(self, addr: int) -> int:
        return self.hr.values[addr + 1]

    def tick(self, dt: float, grid_down: bool = False) -> dict:
        now = time.localtime()
        hour = now.tm_hour + now.tm_min / 60
        sun = max(0.0, math.sin((hour - 6.5) / 13 * math.pi))
        pv = int(sun * 9000 * (0.85 + random.random() * 0.15) / 3) * 3
        load = int(1200 + 900 * random.random() + (1500 if 17 < hour < 21 else 0))
        f21 = self.hreg(21)
        standby = not (f21 >> 9) & 1
        quick = self.hreg(233) & 1
        ac_chg = (f21 >> 7) & 1
        forced_dis = (f21 >> 10) & 1
        chg_limit = self.hreg(227) or 100
        cut = self.hreg(105) or 10
        batt = pv - load  # +charge / -discharge
        if quick or (ac_chg and self._in_window(68, hour)):
            batt = (self.hreg(66) or 120) * 100
        if forced_dis:
            batt = -(self.hreg(82) or 50) * 100
        if standby:
            batt = 0; pv = 0
        if batt > 0 and self.soc >= chg_limit:
            batt = 0
        if batt < 0 and self.soc <= cut:
            batt = 0
        batt = max(-12000, min(12000, batt))
        if grid_down:  # off-grid: battery balances, no grid charging
            batt = max(pv - load, -12000) if self.soc > cut or pv >= load else 0
        grid = 0 if grid_down else load + batt - pv  # +import
        self.soc = max(0.0, min(100.0, self.soc + batt * dt / 3600 / 15000 * 100))
        for k, v in (("pv", pv), ("chg", max(batt, 0)), ("dis", max(-batt, 0)),
                     ("imp", max(grid, 0)), ("exp", max(-grid, 0)), ("load", load)):
            self.e_today[k] += v * dt / 3600 / 1000
            self.e_total[k] += v * dt / 3600 / 1000
        i = self.ir.values
        def setir(addr, val):
            i[addr + 1] = int(val) & 0xFFFF
        def setir32(addr, val):
            v = int(val)
            setir(addr, v & 0xFFFF); setir(addr + 1, v >> 16)
        setir(0, 0 if standby else (0x10 if pv > 0 else 0x40))
        p1, p2, p3 = pv // 3, pv // 3, pv - 2 * (pv // 3)
        setir(1, 3800 if pv else 0); setir(2, 3750 if pv else 0); setir(3, 3700 if pv else 0)
        setir(7, p1); setir(8, p2); setir(9, p3)
        vbat = 500 + int(self.soc * 0.4)
        setir(4, vbat); setir(5, int(self.soc) | (99 << 8))
        setir(10, max(batt, 0)); setir(11, max(-batt, 0))
        setir(12, 0 if grid_down else 2405); setir(13, 0 if grid_down else 1202)
        setir(14, 0 if grid_down else 1203); setir(15, 0 if grid_down else 6000)
        setir(16, max(pv - max(batt, 0), 0)); setir(17, max(batt - pv, 0))
        setir(20, 2400); setir(23, 6000); setir(24, load // 3); setir(25, load // 3)
        setir(26, max(-grid, 0)); setir(27, max(grid, 0))
        for n in (28, 29, 30):  # PV1-3 energy today: split the total across the three strings
            setir(n, self.e_today["pv"] * 10 / 3)
        setir(31, self.e_today["load"] * 10); setir(33, self.e_today["chg"] * 10)
        setir(34, self.e_today["dis"] * 10); setir(36, self.e_today["exp"] * 10)
        setir(37, self.e_today["imp"] * 10); setir(38, 3800); setir(39, 3790)
        setir32(40, self.e_total["pv"] * 10 / 3); setir32(46, self.e_total["load"] * 10)
        setir32(50, self.e_total["chg"] * 10); setir32(52, self.e_total["dis"] * 10)
        setir32(56, self.e_total["exp"] * 10); setir32(58, self.e_total["imp"] * 10)
        setir(64, 41); setir(65, 38); setir(66, 37); setir(67, 24)
        setir(80, 2); setir(81, 2000); setir(82, 2000); setir(83, 568); setir(84, 480)
        setir(96, 3); setir(97, 840); setir(98, batt * 10 // max(vbat // 10, 1))
        setir(101, 3350); setir(102, 3310); setir(103, 260); setir(104, 230); setir(106, 112)
        setir(113, 1)
        for n, w in enumerate(_serial_words(self.serial)):
            setir(115 + n, w)
        # three battery modules at 5002 + 30*n
        for b in range(3):
            base = 5002 + 30 * b
            setir(base + 0, 0xC003); setir(base + 1, 280); setir(base + 2, 568)
            setir(base + 3, 1000); setir(base + 4, 1000); setir(base + 5, 480)
            setir(base + 6, vbat * 10 + b * 3); setir(base + 7, batt * 10 // 3 // max(vbat // 10, 1))
            setir(base + 8, int(self.soc) + b - 1 | (98 << 8)); setir(base + 9, 110 + b)
            setir(base + 10, 260 + b * 5); setir(base + 11, 230); setir(base + 12, 3352 - b)
            setir(base + 13, 3308 + b); setir(base + 14, 0x0305); setir(base + 15, 0x0C02)
            setir(base + 16, 0x0212)
            sn = f"BAT{self.unit}{b:06d}".encode().ljust(14, b"\0")
            for k in range(7):
                setir(base + 17 + k, sn[2 * k] | (sn[2 * k + 1] << 8))
        setir(127, 1201); setir(128, 1199); setir(129, load // 6); setir(130, load // 6)
        return {"pv": pv, "batt": batt, "grid": grid, "load": load}

    def _in_window(self, base: int, hour: float) -> bool:
        for w in range(3):
            s, e = self.hreg(base + 2 * w), self.hreg(base + 2 * w + 1)
            sh, sm, eh, em = s & 0xFF, s >> 8, e & 0xFF, e >> 8
            start, end = sh + sm / 60, eh + em / 60
            if start != end and start <= hour < end:
                return True
        return False


class SimGridBoss:
    def __init__(self, unit: int, serial: str) -> None:
        self.unit = unit
        self.serial = serial
        self.hr = _Block(2200)
        self.ir = _Block(400)
        h = self.hr.values
        def sethr(addr, val):
            h[addr + 1] = val & 0xFFFF
        sethr(19, GRIDBOSS_CODE); sethr(7, 0x4149); sethr(8, 0x4241); sethr(9, 0x1616)
        sethr(20, 0x0009)  # port1 smart load, port2 AC couple
        sethr(229, 0x0101)
        sethr(230, 90 | (40 << 8)); sethr(242, 95 | (60 << 8))
        self.e = 0.0

    def tick(self, inv: list[dict], dt: float, grid_down: bool = False) -> None:
        pv = sum(x["pv"] for x in inv); grid = sum(x["grid"] for x in inv)
        load = sum(x["load"] for x in inv)
        i = self.ir.values
        def setir(addr, val):
            i[addr + 1] = int(val) & 0xFFFF
        for a in (1, 4, 5, 2, 6, 7):
            setir(a, 0 if grid_down and a in (1, 4, 5) else (2402 if a in (1, 2) else 1201))
        setir(10, abs(grid) // 24); setir(11, abs(grid) // 24)
        setir(12, load // 24); setir(13, load // 24)
        setir(26, grid // 2); setir(27, grid - grid // 2)
        setir(28, load // 2); setir(29, load - load // 2)
        setir(32, load // 2); setir(33, load - load // 2)
        sl = 450 + random.randint(0, 50)
        setir(34, sl); setir(35, sl)
        setir(36, pv // 20); setir(37, pv // 20)
        self.e += load * dt / 3600 / 1000
        setir(42, self.e * 5); setir(43, self.e * 5)
        setir(128, 0 if grid_down else 6000); setir(129, 6000)
        gen_on = self.hr.values[225 + 1] == 1
        setir(3, 2401 if gen_on else 0); setir(8, 1200 if gen_on else 0); setir(9, 1201 if gen_on else 0)
        setir(30, 3500 if gen_on else 0); setir(31, 3450 if gen_on else 0)
        setir(14, 290 if gen_on else 0); setir(15, 288 if gen_on else 0); setir(130, 6002 if gen_on else 0)


class Simulator:
    def __init__(self) -> None:
        self.invs = [SimInverter(d["unit"], d["serial"]) for d in SIM_DEVICES if d["kind"] == "inverter"]
        g = next(d for d in SIM_DEVICES if d["kind"] == "gridboss")
        self.gb = SimGridBoss(g["unit"], g["serial"])
        self.grid_down = False
        self.units = {inv.unit: inv for inv in self.invs}
        self.units[self.gb.unit] = self.gb
        self.server: asyncio.base_events.Server | None = None
        self._task: asyncio.Task | None = None

    async def start(self, host: str = "127.0.0.1", port: int = SIM_PORT) -> None:
        self._step(1.0)
        self.server = await asyncio.start_server(self._client, host, port)
        self._task = asyncio.create_task(self._loop())
        _LOGGER.info("Simulator listening on %s:%s", host, port)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Minimal Modbus TCP server: FC 3, 4, 6, 16."""
        try:
            while True:
                head = await reader.readexactly(7)
                tid, pid, length, unit = struct.unpack(">HHHB", head)
                pdu = await reader.readexactly(length - 1)
                fc = pdu[0]
                dev = self.units.get(unit)
                resp: bytes
                if dev is None:
                    resp = bytes([fc | 0x80, 0x0B])
                elif fc in (3, 4):
                    addr, count = struct.unpack(">HH", pdu[1:5])
                    block = dev.hr if fc == 3 else dev.ir
                    vals = block.get(addr, count) if 1 <= count <= 125 else None
                    if vals is None:
                        resp = bytes([fc | 0x80, 0x02])
                    else:
                        resp = bytes([fc, 2 * count]) + struct.pack(f">{count}H", *vals)
                elif fc == 6:
                    addr, val = struct.unpack(">HH", pdu[1:5])
                    resp = pdu[:5] if dev.hr.set(addr, [val]) else bytes([fc | 0x80, 0x02])
                elif fc == 16:
                    addr, count, nbytes = struct.unpack(">HHB", pdu[1:6])
                    vals = list(struct.unpack(f">{count}H", pdu[6 : 6 + nbytes]))
                    resp = pdu[:5] if dev.hr.set(addr, vals) else bytes([fc | 0x80, 0x02])
                else:
                    resp = bytes([fc | 0x80, 0x01])
                writer.write(struct.pack(">HHHB", tid, pid, len(resp) + 1, unit) + resp)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def _step(self, dt: float) -> None:
        res = [inv.tick(dt, self.grid_down) for inv in self.invs]
        self.gb.tick(res, dt, self.grid_down)

    async def _loop(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(2)
            now = time.monotonic()
            # accelerate energy accounting x30 so changes are visible
            self._step((now - last) * 30)
            last = now

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self.server:
            self.server.close()


def simulator_device_configs() -> list[dict]:
    return [
        {
            "id": f"sim{d['unit']}",
            "name": ("Sim FlexBOSS21 #%d" % d["unit"]) if d["kind"] == "inverter" else "Sim GridBOSS",
            "kind": "auto",
            "transport": "modbus",
            "host": "127.0.0.1",
            "port": SIM_PORT,
            "unit_id": d["unit"],
            "serial": d["serial"],
            "enabled": True,
        }
        for d in SIM_DEVICES
    ]
