"""Builds the full inverter settings model from pylxpweb's register maps.

Every holding register that pylxpweb can name (the same HOLD_*/FUNC_*/BIT_* keys the
EG4 portal uses) is exposed. Bit-field registers become toggles / selectors, schedule
registers become time pickers and value registers become numbers.

Scaling policy (safety first): a value is only shown/edited in engineering units when
the scale is confirmed (SCALE_OVERRIDES, from pylxpweb's live-verified constants).
Everything else is edited as the raw register value, with the definition's
interpretation shown as a hint.
"""

from __future__ import annotations

import re
from typing import Any

from pylxpweb.constants.registers import BIT_FIELD_LAYOUT
from pylxpweb.registers import HOLDING_BY_API_KEY

PLACEHOLDER_RE = re.compile(r"FUNC_\d+_BIT\d+")

# address -> (divisor, unit, min_eng, max_eng). Source: pylxpweb constants/registers.py
SCALE_OVERRIDES: dict[int, tuple[int, str, float, float]] = {
    66: (10, "kW", 0, 15),  # AC charge power, 100 W units
    74: (10, "kW", 0, 15),  # Forced / PV charge power
    82: (10, "kW", 0, 25.5),  # Forced discharge power
    99: (10, "V", 40, 60),  # Battery max charge voltage
    100: (10, "V", 38, 56),  # Off-grid end-of-discharge voltage
    158: (10, "V", 38, 60),  # AC charge start voltage
    159: (10, "V", 38, 60),  # AC charge end voltage
    169: (10, "V", 38, 56),  # On-grid end-of-discharge voltage
    206: (10, "kW", 0, 25.5),  # Grid peak shaving power 1
    208: (10, "V", 38, 60),  # Grid peak shaving voltage 1
    228: (10, "V", 40, 60),  # System charge voltage limit
}
PERCENT_REGS = {64, 65, 67, 75, 83, 105, 125, 160, 161, 207, 227}

ENUMS: dict[str, dict[int, str]] = {
    "BIT_AC_CHARGE_TYPE": {0: "Time", 1: "SOC/Voltage", 2: "Time + SOC/Voltage"},
    "BIT_DISCHG_CONTROL_TYPE": {0: "SOC", 1: "Voltage", 2: "SOC + Voltage"},
    "BIT_ON_GRID_EOD_TYPE": {0: "Voltage", 1: "SOC"},
    "BIT_GENERATOR_CHARGE_TYPE": {0: "Voltage", 1: "SOC"},
}

# Schedule families: name -> (base register, number of windows). 2 regs per window
# (start, end); each register packs hour in the low byte, minute in the high byte.
SCHEDULES: dict[str, tuple[str, int, int]] = {
    "ac_charge": ("AC Charge (grid charging)", 68, 3),
    "forced_charge": ("Forced / PV Charge priority", 76, 3),
    "forced_discharge": ("Forced Discharge", 84, 3),
    "ac_first": ("AC First (off-grid models)", 152, 3),
    "peak_shaving": ("Grid Peak Shaving", 209, 2),
    "generator": ("Generator Charge", 256, 2),
    "off_grid": ("Off-Grid", 269, 3),
}
SCHEDULE_REGS: dict[int, tuple[str, int, str]] = {}
for _k, (_lbl, _base, _n) in SCHEDULES.items():
    for _w in range(_n):
        SCHEDULE_REGS[_base + 2 * _w] = (_k, _w + 1, "start")
        SCHEDULE_REGS[_base + 2 * _w + 1] = (_k, _w + 1, "end")

CATEGORY_LABELS = {
    "function": "Functions & modes",
    "battery": "Battery",
    "power": "Power & charging",
    "grid": "Grid",
    "schedule": "Schedules",
    "generator": "Generator",
    "system": "System",
    "output": "Output / EPS",
    "reactive": "Reactive power",
    "other": "Other",
}


def pretty(key: str) -> str:
    k = re.sub(r"^(_12K_|SNA_|OFF_GRID_)?(HOLD_|FUNC_|BIT_)", "", key)
    return k.replace("_", " ").title().replace("Soc", "SOC").replace("Ac ", "AC ").replace("Pv", "PV").replace("Eps", "EPS")


def _category(keys: list[str], addr: int) -> str:
    for k in keys:
        d = HOLDING_BY_API_KEY.get(k)
        if d is not None:
            return d.category.value
    if addr in SCHEDULE_REGS:
        return "schedule"
    if any(k.startswith(("FUNC_", "BIT_")) for k in keys):
        return "function"
    return "other"


def mapping_for(transport: Any) -> dict[int, list[str]]:
    reg_map, _ = transport._resolve_register_mappings()  # noqa: SLF001
    return reg_map


def read_blocks(addresses: list[int], size: int = 40) -> list[tuple[int, int]]:
    blocks: list[tuple[int, int]] = []
    for a in sorted(set(addresses)):
        if blocks and a < blocks[-1][0] + size:
            start = blocks[-1][0]
            blocks[-1] = (start, max(blocks[-1][1], a - start + 1))
        else:
            blocks.append((a, 1))
    return blocks


def build_settings(reg_map: dict[int, list[str]], raw: dict[int, int], is_bits_fn=None) -> list[dict]:
    """Return a list of setting entries for the UI."""
    out: list[dict] = []
    for addr in sorted(reg_map):
        keys = reg_map[addr]
        if addr not in raw:
            continue
        value = raw[addr]
        cat = _category(keys, addr)
        if is_bits_fn is not None:
            is_bits = bool(is_bits_fn(keys))
        else:
            is_bits = len(keys) > 1 or keys[0] in BIT_FIELD_LAYOUT
        if addr in SCHEDULE_REGS:
            fam, win, edge = SCHEDULE_REGS[addr]
            out.append({
                "addr": addr, "type": "time", "category": "schedule", "keys": keys,
                "label": f"{SCHEDULES[fam][0]} — window {win} {edge}",
                "schedule": fam, "window": win, "edge": edge, "raw": value,
                "value": f"{value & 0xFF:02d}:{(value >> 8) & 0xFF:02d}", "writable": True,
            })
            continue
        if is_bits:
            fields = []
            for idx, key in enumerate(keys):
                off, width = BIT_FIELD_LAYOUT.get(key, (idx, 1))
                v = (value >> off) & ((1 << width) - 1)
                d = HOLDING_BY_API_KEY.get(key)
                fields.append({
                    "key": key, "offset": off, "width": width,
                    "value": bool(v) if width == 1 else v,
                    "options": ENUMS.get(key),
                    "label": pretty(key), "description": d.description if d else "",
                    "placeholder": bool(PLACEHOLDER_RE.fullmatch(key)),
                    "writable": not PLACEHOLDER_RE.fullmatch(key),
                })
            out.append({"addr": addr, "type": "bits", "category": cat, "keys": keys,
                        "label": f"Register {addr}", "raw": value, "fields": fields, "writable": True})
            continue
        key = keys[0]
        d = HOLDING_BY_API_KEY.get(key)
        entry: dict[str, Any] = {
            "addr": addr, "type": "number", "category": cat, "keys": keys, "key": key,
            "label": pretty(key), "description": d.description if d else "", "raw": value,
            "writable": bool(d.writable) if d else True,
        }
        if addr in SCALE_OVERRIDES:
            div, unit, lo, hi = SCALE_OVERRIDES[addr]
            entry.update(scale=div, unit=unit, min=lo, max=hi, value=round(value / div, 2), confirmed=True)
        elif addr in PERCENT_REGS:
            entry.update(scale=1, unit="%", min=0, max=101, value=value, confirmed=True)
        elif d is not None and int(d.scale) == 1 and d.unit in ("A", "%", "min", "s"):
            entry.update(scale=1, unit=d.unit, value=value, confirmed=True,
                         min=d.min_value if d.min_value is not None else 0,
                         max=d.max_value if d.max_value is not None else 65535)
        else:
            hint = ""
            if d is not None and int(d.scale) > 1:
                hint = f"≈ {value / int(d.scale):g} {d.unit} (scale /{int(d.scale)}, unverified)"
            elif d is not None and d.unit:
                hint = f"{d.unit}"
            entry.update(scale=1, unit="raw", min=0, max=65535, value=value, confirmed=False, hint=hint)
        out.append(entry)
    return out


def eng_to_raw(addr: int, value: float) -> int:
    if addr in SCALE_OVERRIDES:
        div, _unit, lo, hi = SCALE_OVERRIDES[addr]
        if not lo <= float(value) <= hi:
            raise ValueError(f"value must be between {lo} and {hi}")
        return int(round(float(value) * div))
    if addr in PERCENT_REGS:
        v = int(value)
        if not 0 <= v <= 101:
            raise ValueError("percent must be 0-101")
        return v
    v = int(value)
    if not 0 <= v <= 0xFFFF:
        raise ValueError("raw value must be 0-65535")
    return v


def time_to_raw(value: str) -> int:
    h, m = (int(x) for x in value.split(":")[:2])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("time must be HH:MM")
    return h | (m << 8)
