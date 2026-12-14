"""GridBOSS (MIDBOX) smart-port and generator holding-register layout.

Ported from the MIT-licensed eg4_web_monitor project
(custom_components/eg4_web_monitor/const/midbox.py, (c) JoyfulHouse Real Estate LLC),
where every field was pinned against a live GridBOSS with before/after register
captures of portal changes. See that file for the evidence trail.

Register layout (n = smart port 1-4):
    20             2 bits at 2(n-1)   Smart port mode (0 Unused, 1 Smart Load, 2 AC Couple)
    229            bit n-1            Smart Load enable
                   bit n+3            Grid Always On
                   bit n+7            AC Couple enable
                   bit n+11           Use power shedding
    229+n          lo / hi byte       Smart Load start / end SOC (%)
    232+2n, +1     word /10           Smart Load start / end voltage (V)
    241+n          lo / hi byte       AC Couple start / end SOC (%)
    244+2n, +1     word /10           AC Couple start / end voltage (V)
    253+n          word /10           Shedding start PV power (kW)
    257+n          lo / hi byte       Shedding start / end SOC (%)
    260+2n, +1     word /10           Shedding start / end voltage (V)
    270+6(n-1)..   6 words            Smart Load windows S1,E1,S2,E2,S3,E3 (lo=hour, hi=minute)
    294+6(n-1)..   6 words            AC Couple windows
    2101           bit n              Smart Load based on: 1 = SOC/Volt, 0 = Time
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

PORTS = (1, 2, 3, 4)
REG_PORT_MODE = 20
REG_FUNCTIONS = 229
REG_BASE_ON = 2101

PORT_MODES = {0: "Unused", 1: "Smart Load", 2: "AC Couple"}

# Blocks covering every field (<= 40 registers each, the dongle's safe size).
READ_BLOCKS: tuple[tuple[int, int], ...] = (
    (20, 1),
    (194, 35),
    (229, 40),
    (269, 40),
    (309, 9),
    (REG_BASE_ON, 1),
)

Kind = Literal["flag", "bit", "lo", "hi", "word"]


@dataclass(frozen=True)
class Field:
    register: int
    kind: Kind
    bit: int = 0
    divisor: int = 1
    label: str = ""
    unit: str = ""
    group: str = ""
    writable: bool = True


def _build() -> dict[str, Field]:
    f: dict[str, Field] = {}
    for p in PORTS:
        g_sl, g_ac, g_sh = f"port{p}:smart_load", f"port{p}:ac_couple", f"port{p}:shedding"
        f[f"FUNC_SMART_LOAD_EN_{p}"] = Field(229, "flag", bit=p - 1, label="Smart Load enable", group=g_sl)
        f[f"FUNC_SMART_LOAD_GRID_ON_{p}"] = Field(229, "flag", bit=p + 3, label="Grid always on", group=g_sl)
        f[f"FUNC_AC_COUPLE_EN_{p}"] = Field(229, "flag", bit=p + 7, label="AC Couple enable", group=g_ac)
        f[f"FUNC_SHEDDING_MODE_EN_{p}"] = Field(229, "flag", bit=p + 11, label="Use power shedding", group=g_sh)
        f[f"BIT_SMART_LOAD_BASE_ON_{p}"] = Field(REG_BASE_ON, "bit", bit=p, label="Based on SOC/Volt (1) or Time (0)", group=g_sl)
        f[f"MIDBOX_HOLD_SL_START_SOC_{p}"] = Field(229 + p, "lo", label="Smart Load start SOC", unit="%", group=g_sl)
        f[f"MIDBOX_HOLD_SL_END_SOC_{p}"] = Field(229 + p, "hi", label="Smart Load end SOC", unit="%", group=g_sl)
        f[f"MIDBOX_HOLD_SL_START_VOLT_{p}"] = Field(232 + 2 * p, "word", divisor=10, label="Smart Load start voltage", unit="V", group=g_sl)
        f[f"MIDBOX_HOLD_SL_END_VOLT_{p}"] = Field(233 + 2 * p, "word", divisor=10, label="Smart Load end voltage", unit="V", group=g_sl)
        f[f"MIDBOX_HOLD_AC_START_SOC_{p}"] = Field(241 + p, "lo", label="AC Couple start SOC", unit="%", group=g_ac)
        f[f"MIDBOX_HOLD_AC_END_SOC_{p}"] = Field(241 + p, "hi", label="AC Couple end SOC", unit="%", group=g_ac)
        f[f"MIDBOX_HOLD_AC_START_VOLT_{p}"] = Field(244 + 2 * p, "word", divisor=10, label="AC Couple start voltage", unit="V", group=g_ac)
        f[f"MIDBOX_HOLD_AC_END_VOLT_{p}"] = Field(245 + 2 * p, "word", divisor=10, label="AC Couple end voltage", unit="V", group=g_ac)
        f[f"MIDBOX_HOLD_SL_START_PV_P_{p}"] = Field(253 + p, "word", divisor=10, label="Shedding start PV power", unit="kW", group=g_sh)
        f[f"MIDBOX_HOLD_SL_PS_START_SOC_{p}"] = Field(257 + p, "lo", label="Shedding start SOC", unit="%", group=g_sh)
        f[f"MIDBOX_HOLD_SL_PS_END_SOC_{p}"] = Field(257 + p, "hi", label="Shedding end SOC", unit="%", group=g_sh)
        f[f"MIDBOX_HOLD_SL_PS_START_VOLT_{p}"] = Field(260 + 2 * p, "word", divisor=10, label="Shedding start voltage", unit="V", group=g_sh)
        f[f"MIDBOX_HOLD_SL_PS_END_VOLT_{p}"] = Field(261 + 2 * p, "word", divisor=10, label="Shedding end voltage", unit="V", group=g_sh)
    return f


FIELDS: dict[str, Field] = _build()

# Time windows: (group, label, register) — each register packs hour (lo) / minute (hi)
WINDOWS: list[tuple[str, str, int]] = []
for _p in PORTS:
    for _w in (1, 2, 3):
        WINDOWS.append((f"port{_p}:smart_load", f"Smart Load window {_w} start", 270 + 6 * (_p - 1) + 2 * (_w - 1)))
        WINDOWS.append((f"port{_p}:smart_load", f"Smart Load window {_w} end", 271 + 6 * (_p - 1) + 2 * (_w - 1)))
        WINDOWS.append((f"port{_p}:ac_couple", f"AC Couple window {_w} start", 294 + 6 * (_p - 1) + 2 * (_w - 1)))
        WINDOWS.append((f"port{_p}:ac_couple", f"AC Couple window {_w} end", 295 + 6 * (_p - 1) + 2 * (_w - 1)))

# Generator registers: names from the cloud; local scaling unverified, so raw only.
# Register 225 (remote generator start) is deliberately read-only: it can start a generator.
GENERATOR_RAW: dict[str, tuple[int, bool]] = {
    "Generator charge start voltage (raw)": (194, True),
    "Generator charge end voltage (raw)": (195, True),
    "Generator charge start SOC (raw)": (196, True),
    "Generator charge end SOC (raw)": (197, True),
    "Max generator charge battery current (raw)": (198, True),
    "Generator volt/SOC enable (raw)": (224, True),
    "Generator remote control (use Controls → Generator)": (225, False),
    "Generator warm-up time (raw)": (226, True),
    "Generator cool-down time (raw)": (227, True),
    "Generator remote auto turn-off time (raw)": (228, True),
}


def decode(field: Field, raw: int) -> Any:
    if field.kind == "flag":
        return bool((raw >> field.bit) & 1)
    if field.kind == "bit":
        return (raw >> field.bit) & 1
    if field.kind == "lo":
        return raw & 0xFF
    if field.kind == "hi":
        return (raw >> 8) & 0xFF
    return raw if field.divisor == 1 else round(raw / field.divisor, 1)


def encode(field: Field, raw: int, value: Any) -> int:
    if field.kind in ("flag", "bit"):
        mask = 1 << field.bit
        return (raw | mask) if bool(value) else (raw & ~mask & 0xFFFF)
    if field.kind in ("lo", "hi"):
        b = int(value)
        if not 0 <= b <= 0xFF:
            raise ValueError(f"value {value!r} out of range 0-255")
        return (raw & 0xFF00) | b if field.kind == "lo" else (raw & 0x00FF) | (b << 8)
    word = int(math.floor(float(value) * field.divisor + 0.5))
    if not 0 <= word <= 0xFFFF:
        raise ValueError(f"value {value!r} out of range")
    return word


def port_mode(raw20: int, port: int) -> int:
    return (raw20 >> (2 * (port - 1))) & 0b11


def set_port_mode(raw20: int, port: int, mode: int) -> int:
    if mode not in PORT_MODES:
        raise ValueError("mode must be 0, 1 or 2")
    shift = 2 * (port - 1)
    return (raw20 & ~(0b11 << shift) & 0xFFFF) | (mode << shift)


def time_decode(raw: int) -> str:
    return f"{raw & 0xFF:02d}:{(raw >> 8) & 0xFF:02d}"


def time_encode(value: str) -> int:
    h, m = (int(x) for x in value.split(":")[:2])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("time must be HH:MM")
    return h | (m << 8)
