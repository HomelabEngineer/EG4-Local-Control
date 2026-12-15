"""EG4 Local Control — FastAPI entry point."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import hashlib
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .cloud import CloudLink
from .config import DATA_DIR, AppConfig, DeviceConfig, load_config, save_config
from .automations import METRICS, OPS, Engine, http_webhook
from .config import SolarConfig, StormConfig
from .evcc import BatteryMode, Probe, evcc_values, evcc_yaml
from .history import History
from . import github_sponsor as ghs
from . import licensing
from .manager import EVENTS, Manager, _clean
from .mqtt_pub import MqttLink, build_topics
from .notify import Notifier, render
from .history_import import from_influx, parse_csv
from .simulator import Simulator, simulator_device_configs
from .solar_forecast import Forecast
from .storm import ALL_EVENTS, Storm

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger().addHandler(EVENTS)
_LOGGER = logging.getLogger("eg4local")

STATIC = Path(__file__).parent / "static"
MASK = "••••••••"
GEN_REMOTE_REG = 225  # MIDBOX_HOLD_GEN_REMOTE_CTRL on the GridBOSS
# Luxpower/EG4 Modbus protocol: holding reg 11 "ResetSetting"; bit 7 = InvReboot (restart inverter).
# The other bits of reg 11 are reset commands, so only ever write exactly this value.
REBOOT_REG, REBOOT_VALUE = 11, 1 << 7


class State:
    cfg: AppConfig
    mgr: Manager
    cloud: CloudLink
    sim: Simulator | None = None
    notifier: Notifier
    engine: Engine
    storm: Storm
    probe: Probe
    bmode: BatteryMode
    mqtt: MqttLink
    forecast: Forecast
    metrics: dict = {}
    evcc: dict = {}
    import_job: dict = {}
    dev_sig: str = ""
    lic: licensing.License = licensing.License()
    lic_checked: float = 0.0
    import_task: Any = None


S = State()


def _effective(cfg: AppConfig) -> AppConfig:
    """Config actually run: simulator devices are injected when enabled."""
    if not cfg.simulator:
        return cfg
    eff = cfg.model_copy(deep=True)
    known = {d.id for d in eff.devices}
    eff.devices += [DeviceConfig(**d) for d in simulator_device_configs() if d["id"] not in known]
    return eff


async def _apply(cfg: AppConfig) -> None:
    if cfg.simulator and S.sim is None:
        S.sim = Simulator()
        await S.sim.start()
    elif not cfg.simulator and S.sim is not None:
        await S.sim.stop()
        S.sim = None
    await S.cloud.configure(cfg.cloud)
    # only reconnect devices when something device-related changed
    sig = json.dumps([[d.model_dump() for d in _effective(cfg).devices], cfg.poll_interval, cfg.simulator])
    if sig != S.dev_sig:
        S.dev_sig = sig
        await S.mgr.reload(_effective(cfg))
    S.mgr.history.keep_days = cfg.history_days
    S.notifier.configure(cfg.notify)
    S.engine.configure(cfg.automations)
    S.storm.configure(cfg.storm)
    S.forecast.configure(cfg.solar, cfg.storm.zip_code, cfg.storm.lat, cfg.storm.lon)
    S.probe.configure(cfg.evcc)
    S.bmode.configure(cfg.evcc)
    S.lic_checked = 0
    pro = _pro()
    await S.mqtt.configure(cfg.mqtt if pro else cfg.mqtt.model_copy(update={"enabled": False}))
    if not pro:
        S.probe.configure(cfg.evcc.model_copy(update={"probe_enabled": False}))


# ---------------------------------------------------------------------- license
def _pro() -> bool:
    """Supporter features unlocked? Re-verified every minute so expiry is noticed."""
    if time.time() - S.lic_checked > 60:
        S.lic = licensing.verify(S.cfg.license_key)
        S.lic_checked = time.time()
    return S.lic.valid or ghs.still_valid(S.cfg.github_entitlement)


async def _github_recheck() -> None:
    if not S.cfg.github_token:
        return
    try:
        rec = await ghs.evaluate(S.cfg.github_token, S.cfg.github_entitlement)
    except PermissionError as err:
        rec = {**S.cfg.github_entitlement, "valid": False, "detail": str(err), "checked": time.time()}
    except Exception as err:  # noqa: BLE001 - offline: keep the cached result (grace period)
        _LOGGER.info("GitHub sponsorship check failed, using cached result: %s", err)
        return
    if rec != S.cfg.github_entitlement:
        await _save_part(github_entitlement=rec)


LICENSE_MSG = "This is a supporter feature. Add a license key under Setup → License."
PRO_ROUTES = [  # (method, regex) of endpoints that change equipment or run automation
    ("POST", r"^/api/devices/[^/]+/set$"), ("POST", r"^/api/group$"), ("POST", r"^/api/devices/[^/]+/registers$"),
    ("*", r"^/api/cloud/"), ("*", r"^/api/firmware"), ("PUT", r"^/api/automations$"),
    ("POST", r"^/api/automations/[^/]+/run$"), ("POST", r"^/api/notify/test$"), ("PUT", r"^/api/storm$"),
    ("POST", r"^/api/storm/"), ("GET", r"^/api/evcc$"), ("POST", r"^/api/evcc/"), ("POST", r"^/api/token$"),
]
PRO_SECTIONS = ("mqtt", "evcc", "notify", "automations", "storm", "cloud", "api_token")


def _needs_pro(method: str, path: str) -> bool:
    import re as _re

    return any((m == "*" or m == method) and _re.match(rx, path) for m, rx in PRO_ROUTES)


def _require_pro() -> None:
    if not _pro():
        raise HTTPException(402, LICENSE_MSG)


# ---------------------------------------------------------------------- services
async def _storm_apply(active: bool, sc: StormConfig) -> None:
    errors = []
    for d in S.mgr.inverters():
        try:
            if d.obj is None:
                raise RuntimeError("not connected")
            if active:
                await S.mgr.override("storm", d, 105, int(sc.reserve_soc), "max")
                if sc.precharge:
                    await S.mgr.boost_start(d, sc.precharge_power_kw, sc.precharge_soc, 0, owner="storm")
            else:
                await S.mgr.release("storm", d)
                await S.mgr.boost_stop(d, "storm")
        except Exception as err:  # noqa: BLE001
            errors.append(f"{d.cfg.name}: {err}")
    if errors:
        raise RuntimeError("; ".join(errors))


async def _rule_action(a: dict, vals: dict) -> Any:
    t = a.get("type")
    if t == "notify":
        return await S.notifier.send(render(a.get("title") or "{rule}", vals), render(a.get("message", ""), vals),
                                     a.get("level", "info"), a.get("channels") or None, {"metrics": S.metrics})
    if t == "webhook":
        return await http_webhook(a, vals)
    if t == "storm":
        return await S.storm.set_manual({"on": "on", "off": "off"}.get(a.get("mode")))
    tgt = a.get("target", "all")
    if tgt == "all":
        ids = [d.cfg.id for d in S.mgr.inverters()]
    elif tgt == "gridboss":
        ids = [d.cfg.id for d in S.mgr.gridbosses()]
    else:
        ids = [tgt]
    out = {}
    for i in ids:
        d = _dev(i)
        if t == "set":
            body = {"type": a.get("kind", "value"), "key": a.get("key"), "addr": a.get("addr"), "value": a.get("value")}
            out[i] = await _set(d, body)
        elif t == "action":
            out[i] = await _action(d, {k: v for k, v in a.items() if k not in ("type", "target")})
        else:
            raise ValueError(f"unknown action type {t}")
    return out


def _forecast_summary() -> dict:
    if not S.forecast.enabled and not S.forecast.data:
        return {"enabled": False}
    actual = {d["day"]: d["pv"] for d in S.mgr.history.daily(40)}
    today_pv = S.mgr.system()["today"]["pv"]
    return S.forecast.summary(today_pv, actual)


async def _services() -> None:
    n = 0
    while True:
        await asyncio.sleep(5)
        n += 1
        try:
            m = S.mgr.metrics()
            m["storm_active"] = bool(S.storm.state.get("active"))
            fc = _forecast_summary()
            m["forecast_today_kwh"] = fc.get("today_predicted")
            m["forecast_remaining_kwh"] = fc.get("today_remaining")
            m["forecast_tomorrow_kwh"] = fc.get("tomorrow_predicted")
            if not any(d.status == "online" for d in S.mgr.devs.values()):
                m["grid_down"] = None  # unknown: don't let rules fire on stale data
            off = S.probe.update(m)
            S.evcc = evcc_values(m, off)
            m["evcc_probe_offset"] = off
            S.metrics = m
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("metrics: %s", err)
            continue
        pro = _pro()
        if not pro and S.mqtt.cfg.enabled:  # license lapsed while running
            await _apply(S.cfg)
        jobs = [("forecast", lambda: S.forecast.tick())]
        if pro:
            jobs += [
                ("mqtt", lambda: S.mqtt.publish(build_topics(S.mgr, m, S.evcc), {"system": S.mgr.system(), "metrics": m})),
                ("automations", lambda: S.engine.tick(m)),
                ("storm", lambda: S.storm.tick(m.get("grid_down"))),
            ]
        elif S.storm.state.get("active"):
            jobs.append(("storm", lambda: S.storm._set(False, "supporter license not active")))  # noqa: SLF001
        for name, fn in jobs:
            try:
                await fn()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("%s: %s", name, err)
        if n % (ghs.RECHECK_HOURS * 720) == 2:  # GitHub sponsorship re-check
            await _github_recheck()
        if n % 4320 == 1:  # at start-up, then every 6 hours
            try:
                newkey = await licensing.renew_if_due(S.cfg.license_key)
                if newkey:
                    await _save_part(license_key=newkey)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("license renewal: %s", err)
        if n % 12 == 0:
            try:
                await S.mgr.retry_releases()
            except Exception:  # noqa: BLE001
                pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    S.cfg = load_config()
    save_config(S.cfg)
    S.cloud = CloudLink()
    S.mgr = Manager(_effective(S.cfg), History(DATA_DIR / "history.db", S.cfg.history_days))
    S.notifier = Notifier()
    S.engine = Engine(_rule_action)
    S.storm = Storm(_storm_apply, lambda t, msg, lvl: S.notifier.send(t, msg, lvl))
    S.probe = Probe()
    S.forecast = Forecast(DATA_DIR / "history.db")
    S.bmode = BatteryMode(S.mgr)
    S.mqtt = MqttLink(lambda mode: S.bmode.set(mode), lambda body: group(body))
    S.dev_sig = ""
    await _apply(S.cfg)
    svc = asyncio.create_task(_services())
    _LOGGER.info("EG4 Local Control %s started with %d device(s)", __version__, len(S.mgr.devs))
    yield
    svc.cancel()
    await S.mqtt.configure(S.mqtt.cfg.model_copy(update={"enabled": False}))
    await S.mgr.stop()
    await S.cloud.close()
    if S.sim:
        await S.sim.stop()
        S.sim = None


app = FastAPI(title="EG4 Local Control", version=__version__, lifespan=lifespan)


# ---------------------------------------------------------------------- auth
def _token() -> str:
    return hmac.new(S.cfg.secret.encode(), S.cfg.web_password.encode(), hashlib.sha256).hexdigest()


def _authed(request: Request) -> bool:
    if not S.cfg.web_password:
        return True
    tok = S.cfg.api_token
    if tok:
        given = request.query_params.get("token") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if given and hmac.compare_digest(given, tok):
            return True
    return hmac.compare_digest(request.cookies.get("eg4l", ""), _token())


@app.middleware("http")
async def auth_mw(request: Request, call_next):
    p = request.url.path
    if p.startswith("/api/") and p not in ("/api/auth", "/api/login") and not _authed(request):
        return JSONResponse({"detail": "login required"}, status_code=401)
    if p.startswith("/api/") and _needs_pro(request.method, p) and not _pro():
        return JSONResponse({"detail": LICENSE_MSG, "license_required": True}, status_code=402)
    resp = await call_next(request)
    if p.startswith("/static/"):
        # versioned URLs (?v=...) may be cached forever; anything else must revalidate,
        # so browsers / reverse proxies never keep serving an old UI after an update
        resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable"
                                         if request.query_params.get("v") else "no-cache")
    elif p.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/auth")
async def auth(request: Request):
    return {"required": bool(S.cfg.web_password), "ok": _authed(request), "version": __version__}


@app.post("/api/login")
async def login(body: dict = Body(...)):
    if not S.cfg.web_password or hmac.compare_digest(str(body.get("password", "")), S.cfg.web_password):
        r = JSONResponse({"ok": True})
        if S.cfg.web_password:
            r.set_cookie("eg4l", _token(), httponly=True, samesite="strict", max_age=86400 * 365)
        return r
    await asyncio.sleep(1)
    raise HTTPException(401, "wrong password")


@app.post("/api/logout")
async def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie("eg4l")
    return r


# ---------------------------------------------------------------------- helpers
def _dev(dev_id: str):
    try:
        return S.mgr.get(dev_id)
    except KeyError:
        raise HTTPException(404, "unknown device") from None


async def _guard(coro):
    try:
        return await coro
    except HTTPException:
        raise
    except (ValueError, KeyError) as err:
        raise HTTPException(400, str(err)) from err
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("request failed: %s", err)
        raise HTTPException(502, str(err) or type(err).__name__) from err


# ---------------------------------------------------------------------- state
@app.get("/api/state")
async def state():
    return {
        "system": S.mgr.system(),
        "devices": [d.public() | {"snapshot": d.snapshot} for d in S.mgr.devs.values()],
        "cloud": {"enabled": S.cloud.enabled, "error": S.cloud.error},
        "simulator": S.cfg.simulator,
        "license": _license_status(),
    }


@app.get("/api/devices/{dev_id}")
async def device(dev_id: str):
    d = _dev(dev_id)
    return d.public() | {"snapshot": d.snapshot}


@app.get("/api/devices/{dev_id}/settings")
async def settings(dev_id: str):
    d = _dev(dev_id)
    if d.kind == "gridboss":
        return {"kind": "gridboss", **(await _guard(S.mgr.gridboss_settings(d)))}
    return {"kind": "inverter", "settings": await _guard(S.mgr.inverter_settings(d))}


async def _set(d, body: dict) -> Any:
    t = body.get("type")
    if d.kind == "gridboss":
        return await S.mgr.gridboss_set(d, str(body["key"]), body.get("value"))
    if t == "bit":
        return await S.mgr.write_named(d, {str(body["key"]): body["value"]})
    if t == "value":
        return await S.mgr.set_inverter_value(d, int(body["addr"]), float(body["value"]))
    if t == "time":
        return await S.mgr.set_time(d, int(body["addr"]), str(body["value"]))
    raise ValueError("type must be bit, value or time")


@app.post("/api/devices/{dev_id}/set")
async def set_value(dev_id: str, body: dict = Body(...)):
    d = _dev(dev_id)
    res = await _guard(_set(d, body))
    return {"ok": True, "result": _clean(res) if res is not None else None}


async def _action(d, body: dict) -> Any:
    a = body.get("action")
    if a == "reconnect":
        await S.mgr.reconnect(d)
        _LOGGER.warning("%s: reconnect requested", d.cfg.name)
        return True
    obj = d.obj
    if obj is None:
        raise RuntimeError(f"{d.cfg.name} is not connected")
    if a == "reboot":
        if d.kind != "inverter":
            raise ValueError("Only inverters support a remote restart. Use Reconnect for the GridBOSS or a dongle.")
        if S.mgr.metrics().get("grid_down") and not body.get("force"):
            raise ValueError("The grid is down. Restarting an inverter now cuts power to the backed-up loads. "
                             "Tick 'restart anyway' to do it.")
        _LOGGER.warning("%s: RESTART requested (reg %s = %s)", d.cfg.name, REBOOT_REG, REBOOT_VALUE)
        try:
            await S.mgr.write_raw(d, {REBOOT_REG: REBOOT_VALUE}, verify=False)
        except Exception as err:  # noqa: BLE001 - the link often drops as the inverter goes down
            _LOGGER.info("%s: link dropped after restart command (%s)", d.cfg.name, err)

        async def _later():
            await asyncio.sleep(8)
            await S.mgr.reconnect(d)
        asyncio.create_task(_later())
        return {"restarting": True}
    if a == "refresh":
        S.mgr.kick(d)
        return True
    if a in ("generator_start", "generator_stop"):
        if d.kind != "gridboss":
            raise ValueError("generator start/stop is a GridBOSS action")
        rb = await S.mgr.write_raw(d, {GEN_REMOTE_REG: 1 if a == "generator_start" else 0})
        _LOGGER.warning("%s: generator remote %s (reg %s read back %s)", d.cfg.name,
                        "START" if a == "generator_start" else "STOP", GEN_REMOTE_REG, rb.get(GEN_REMOTE_REG))
        return {"remote_ctrl": rb.get(GEN_REMOTE_REG)}
    if d.kind != "inverter":
        raise ValueError(f"action {a} is only for inverters")
    if a == "quick_charge_start":
        minutes = int(body.get("minutes") or 0) or None
        async with d.lock:
            ok = await obj.enable_quick_charge(minutes)
        S.mgr.kick(d)
        if not ok:
            raise RuntimeError("inverter rejected quick charge start")
        _LOGGER.info("%s: quick charge started (%s)", d.cfg.name, f"{minutes} min" if minutes else "firmware default")
        return ok
    if a == "quick_charge_stop":
        async with d.lock:
            ok = await obj.disable_quick_charge()
        S.mgr.kick(d)
        _LOGGER.info("%s: quick charge stopped", d.cfg.name)
        return ok
    if a == "boost_start":
        return await S.mgr.boost_start(d, float(body.get("power_kw", 10)), int(body.get("soc", 100)),
                                       int(body.get("minutes", 0)))
    if a == "boost_stop":
        return await S.mgr.boost_stop(d)
    if a in ("quick_discharge_start", "quick_discharge_stop"):
        return await S.cloud.quick_discharge(d.cfg.serial, a.endswith("start"))
    raise ValueError(f"unknown action {a}")


@app.post("/api/devices/{dev_id}/action")
async def action(dev_id: str, body: dict = Body(...)):
    d = _dev(dev_id)
    if body.get("action") != "refresh":
        _require_pro()
    return {"ok": True, "result": _clean(await _guard(_action(d, body)))}


@app.post("/api/group")
async def group(body: dict = Body(...)):
    """Apply an action or a setting to several inverters at once (parallel systems)."""
    ids = body.get("ids") or [d.cfg.id for d in S.mgr.inverters()]
    op = body.get("op", "action")
    results = {}

    async def one(i: str):
        d = _dev(i)
        try:
            r = await (_action(d, body) if op == "action" else _set(d, body))
            results[i] = {"ok": True, "result": _clean(r)}
        except Exception as err:  # noqa: BLE001
            results[i] = {"ok": False, "error": str(err) or type(err).__name__}

    await asyncio.gather(*(one(i) for i in ids))
    return {"ok": all(r["ok"] for r in results.values()), "results": results}


@app.get("/api/devices/{dev_id}/registers")
async def registers(dev_id: str, space: str = "holding", start: int = 0, count: int = 40):
    d = _dev(dev_id)
    count = max(1, min(count, 200))
    if space == "input":
        vals = await _guard(S.mgr.read_input(d, start, count))
    else:
        vals = await _guard(S.mgr.read_holding(d, start, count))
    names: dict[int, list[str]] = {}
    if d.transport is not None and space == "holding" and d.kind == "inverter":
        try:
            names = {a: k for a, k in d.transport._resolve_register_mappings()[0].items()}  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
    from .inverter_map import SCHEDULE_REGS, SCHEDULES

    def label(a: int) -> list[str]:
        if d.kind == "inverter" and space == "holding" and a in SCHEDULE_REGS:
            fam, win, edge = SCHEDULE_REGS[a]
            return [f"{SCHEDULES[fam][0]} window {win} {edge} (hour lo / minute hi)"]
        return names.get(a, [])

    return {"space": space, "values": [{"addr": a, "value": v, "names": label(a)} for a, v in sorted(vals.items())]}


@app.post("/api/devices/{dev_id}/registers")
async def write_register(dev_id: str, body: dict = Body(...)):
    if not body.get("confirm"):
        raise HTTPException(400, "raw writes need confirm=true")
    d = _dev(dev_id)
    rb = await _guard(S.mgr.write_raw(d, {int(body["addr"]): int(body["value"])}))
    return {"ok": True, "readback": rb}


@app.get("/api/devices/{dev_id}/backup")
async def backup(dev_id: str):
    """Dump every holding register 0-399 (and GridBOSS 2099-2104) as a settings backup."""
    d = _dev(dev_id)
    vals: dict[int, int] = {}
    ranges = [(0, 400)] + ([(2099, 6)] if d.kind == "gridboss" else [(500, 224)])
    for start, count in ranges:
        for s in range(start, start + count, 40):
            try:
                vals.update(await S.mgr.read_holding(d, s, min(40, start + count - s)))
            except Exception:  # noqa: BLE001
                pass
    body = {"device": d.public(), "taken": time.strftime("%Y-%m-%d %H:%M:%S"), "holding": vals}
    fname = f"eg4-backup-{d.cfg.serial or d.cfg.id}-{time.strftime('%Y%m%d-%H%M')}.json"
    return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ---------------------------------------------------------------------- history / events
@app.get("/api/history")
async def history(hours: float = 24):
    return {"cols": ["ts", "pv", "battery", "grid", "load", "soc"], "rows": S.mgr.history.samples(hours)}


@app.get("/api/daily")
async def daily(days: int = 30):
    return S.mgr.history.daily(days)


@app.get("/api/events")
async def events():
    return list(EVENTS.events)[-400:]


# ---------------------------------------------------------------------- config
SECRETS = [("cloud", "password"), ("mqtt", "password")]
CH_SECRETS = ("smtp_password", "gotify_token")


@app.get("/api/config")
async def get_config():
    c = S.cfg.model_dump()
    c.pop("secret", None)
    for sec, key in SECRETS:
        if c[sec][key]:
            c[sec][key] = MASK
    for ch in c["notify"]:
        for k in CH_SECRETS:
            if ch.get(k):
                ch[k] = MASK
    c["web_password"] = MASK if c["web_password"] else ""
    c.pop("license_key", None)
    c.pop("github_token", None)
    return c


@app.put("/api/config")
async def put_config(body: dict = Body(...)):
    cur = S.cfg.model_dump()
    for sec, key in SECRETS:
        if isinstance(body.get(sec), dict) and body[sec].get(key) == MASK:
            body[sec][key] = cur[sec][key]
    old_ch = {c["id"]: c for c in cur["notify"]}
    for ch in body.get("notify", []) or []:
        for k in CH_SECRETS:
            if ch.get(k) == MASK:
                ch[k] = old_ch.get(ch.get("id"), {}).get(k, "")
    if body.get("web_password") == MASK:
        body["web_password"] = cur["web_password"]
    body["secret"] = cur["secret"]
    body["license_key"] = cur["license_key"]
    body["github_token"] = cur["github_token"]
    body["github_entitlement"] = cur["github_entitlement"]
    if not _pro():
        for k in PRO_SECTIONS:
            body[k] = cur[k]
    try:
        new = AppConfig.model_validate(cur | body)
    except Exception as err:  # noqa: BLE001
        raise HTTPException(400, str(err)) from err
    S.cfg = new
    save_config(new)
    await _apply(new)
    _LOGGER.info("Configuration saved (%d devices)", len(new.devices))
    return {"ok": True}


@app.post("/api/test-device")
async def test_device(body: dict = Body(...)):
    from pylxpweb.transports.discovery import discover_device_info

    cfg = DeviceConfig.model_validate(body)
    t = S.mgr._make_transport(cfg)  # noqa: SLF001

    async def go():
        await t.connect()
        try:
            info = await discover_device_info(t)
            return dataclasses.asdict(info)
        finally:
            await t.disconnect()

    try:
        return {"ok": True, "info": _clean(await asyncio.wait_for(go(), 30))}
    except Exception as err:  # noqa: BLE001
        return {"ok": False, "error": str(err) or type(err).__name__}


@app.post("/api/scan")
async def scan(body: dict = Body(...)):
    from pylxpweb.scanner import NetworkScanner, ScanConfig

    cfg = ScanConfig(ip_range=str(body.get("range", "")), timeout=0.6)
    found = []
    try:
        async for r in NetworkScanner(cfg).scan():
            found.append(_clean(dataclasses.asdict(r)) | {"label": r.display_label()})
    except Exception as err:  # noqa: BLE001
        raise HTTPException(400, str(err)) from err
    return found


# ---------------------------------------------------------------------- cloud / firmware
@app.get("/api/cloud/test")
async def cloud_test():
    return await S.cloud.test()


@app.get("/api/firmware")
async def firmware():
    out = []
    for d in S.mgr.devs.values():
        if not d.cfg.serial:
            continue
        try:
            out.append({"id": d.cfg.id, "name": d.public()["name"], "local_firmware": d.info.get("firmware")}
                       | await S.cloud.firmware_check(d.cfg.serial))
        except Exception as err:  # noqa: BLE001
            out.append({"id": d.cfg.id, "serial": d.cfg.serial, "error": str(err)})
    return out


@app.get("/api/firmware/status")
async def firmware_status():
    return await _guard(S.cloud.firmware_status())


@app.post("/api/firmware/{serial}/start")
async def firmware_start(serial: str, body: dict = Body(default={})):
    if not body.get("confirm"):
        raise HTTPException(400, "confirm=true required")
    ok = await _guard(S.cloud.firmware_start(serial, bool(body.get("fast"))))
    _LOGGER.warning("Firmware update requested for %s via EG4 cloud: %s", serial, ok)
    return {"ok": ok}


@app.get("/api/cloud/dongles")
async def dongles():
    return await _guard(S.cloud.dongles())


# ---------------------------------------------------------------------- license endpoints
def _license_status() -> dict:
    pro = _pro()
    gh = S.cfg.github_entitlement or {}
    return {"pro": pro, **S.lic.public(),
            "github": {"configured": bool(ghs.CLIENT_ID), "signed_in": bool(S.cfg.github_token),
                       "login": gh.get("login", ""), "kind": gh.get("kind", ""), "valid": ghs.still_valid(gh),
                       "detail": gh.get("detail", ""), "checked": gh.get("checked"),
                       "min_monthly": ghs.MIN_MONTHLY_USD, "lifetime": ghs.LIFETIME_USD,
                       "sponsorable": ghs.SPONSORABLE}}


@app.get("/api/license")
async def license_get():
    return _license_status()


@app.post("/api/license/github/start")
async def github_start():
    d = await _guard(ghs.start_device_flow())
    return {k: d.get(k) for k in ("device_code", "user_code", "verification_uri", "interval", "expires_in")}


@app.post("/api/license/github/poll")
async def github_poll(body: dict = Body(...)):
    r = await _guard(ghs.poll_device_flow(str(body.get("device_code", ""))))
    if r.get("pending"):
        return r
    rec = await _guard(ghs.evaluate(r["token"], {}))
    await _save_part(github_token=r["token"], github_entitlement=rec)
    S.lic_checked = 0
    _LOGGER.info("GitHub sign-in as %s: %s", rec.get("login"), rec.get("detail"))
    return {"done": True, **_license_status()}


@app.post("/api/license/github/recheck")
async def github_recheck():
    await _github_recheck()
    S.lic_checked = 0
    return _license_status()


@app.delete("/api/license/github")
async def github_signout():
    await _save_part(github_token="", github_entitlement={})
    S.lic_checked = 0
    return _license_status()


@app.put("/api/license")
async def license_put(body: dict = Body(...)):
    key = str(body.get("key", "")).strip()
    lic = licensing.verify(key)
    if not lic.valid:
        raise HTTPException(400, lic.error)
    await _save_part(license_key=key)
    _LOGGER.info("Supporter license activated for %s", lic.login or "?")
    return {"pro": True, **lic.public()}


@app.delete("/api/license")
async def license_delete():
    await _save_part(license_key="")
    return {"pro": False}


# ---------------------------------------------------------------------- automations & alerts
async def _save_part(**parts: Any) -> None:
    new = AppConfig.model_validate(S.cfg.model_copy(update=parts).model_dump())
    S.cfg = new
    save_config(new)
    await _apply(new)


@app.get("/api/automations")
async def automations():
    return {"rules": S.cfg.automations, "metrics": METRICS, "ops": list(OPS), "values": S.metrics,
            "state": S.engine.state,
            "devices": [{"id": d.cfg.id, "name": d.public()["name"], "kind": d.kind} for d in S.mgr.devs.values()],
            "channels": [{"id": c.id, "name": c.name, "type": c.type} for c in S.cfg.notify]}


@app.put("/api/automations")
async def put_automations(body: list = Body(...)):
    await _save_part(automations=body)
    return {"ok": True}


@app.post("/api/automations/{rule_id}/run")
async def run_rule(rule_id: str):
    return {"ok": True, "results": await _guard(S.engine.run_now(rule_id, dict(S.metrics)))}


@app.get("/api/automations/log")
async def rule_log():
    return {"rules": S.engine.log[-200:], "alerts": S.notifier.history[-200:]}


@app.post("/api/notify/test")
async def notify_test(body: dict = Body(...)):
    ids = [body["id"]] if body.get("id") else None
    res = await S.notifier.send("Test alert", body.get("message") or "EG4 Local Control test notification",
                                body.get("level", "critical"), ids, {"metrics": S.metrics})
    return {"ok": bool(res) and all(v == "ok" for v in res.values()), "results": res}


# ---------------------------------------------------------------------- storm mode
@app.get("/api/storm")
async def storm():
    return {"state": S.storm.state, "config": S.cfg.storm.model_dump(), "events": ALL_EVENTS}


@app.put("/api/storm")
async def put_storm(body: dict = Body(...)):
    cur = S.cfg.storm.model_dump()
    if body.get("zip_code", cur["zip_code"]) != cur["zip_code"] and body.get("lat") == cur["lat"]:
        body["lat"] = body["lon"] = None  # re-geocode a new ZIP
    await _save_part(storm=StormConfig.model_validate(cur | body))
    return {"ok": True}


@app.post("/api/storm/manual")
async def storm_manual(body: dict = Body(...)):
    mode = body.get("mode")
    await S.storm.set_manual(mode if mode in ("on", "off") else None)
    await S.storm.tick(S.metrics.get("grid_down"))
    return {"ok": True, "state": S.storm.state}


@app.post("/api/storm/check")
async def storm_check():
    S.storm._next = 0  # noqa: SLF001
    await S.storm.tick(S.metrics.get("grid_down"))
    return {"ok": True, "state": S.storm.state}


# ---------------------------------------------------------------------- MQTT / evcc
@app.get("/api/integrations")
async def integrations(request: Request):
    base = str(request.base_url).rstrip("/")
    cap = None
    try:
        ah = sum(((d.snapshot.get("battery") or {}).get("max_capacity") or 0) for d in S.mgr.inverters())
        v = next(((d.snapshot.get("battery") or {}).get("voltage") for d in S.mgr.inverters()
                  if d.snapshot.get("battery")), 51.2)
        cap = round(ah * (v or 51.2) / 1000, 1) if ah else None
    except Exception:  # noqa: BLE001
        pass
    return {"mqtt": S.mqtt.status(), "probe": S.probe.status(), "batterymode": S.bmode.mode, "evcc": S.evcc,
            "yaml": evcc_yaml(S.cfg.mqtt.prefix or "eg4local", base, S.cfg.api_token, cap),
            "token": S.cfg.api_token, "auth_required": bool(S.cfg.web_password)}


@app.get("/api/evcc")
async def evcc_get():
    return S.evcc


@app.post("/api/evcc/batterymode/{mode}")
async def evcc_mode(mode: int):
    await _guard(S.bmode.set(mode))
    return {"ok": True, "mode": S.bmode.mode}


@app.post("/api/token")
async def new_token():
    import secrets as _s

    await _save_part(api_token=_s.token_urlsafe(24))
    return {"token": S.cfg.api_token}


# ---------------------------------------------------------------------- Solar Assistant history import (InfluxDB / CSV)
@app.get("/api/import/status")
async def import_status():
    return {"job": S.import_job, "range": S.mgr.history.range()}


@app.post("/api/import/influx")
async def import_influx(body: dict = Body(...)):
    if S.import_job.get("running"):
        raise HTTPException(409, "an import is already running")
    import datetime as _dt

    def ts(d: str) -> int:
        return int(time.mktime(_dt.date.fromisoformat(d).timetuple()))

    try:
        start, end = ts(body["start"]), ts(body["end"]) + 86400
    except (KeyError, ValueError) as err:
        raise HTTPException(400, "start and end dates are required (YYYY-MM-DD)") from err
    if end <= start:
        raise HTTPException(400, "end must be after start")
    S.import_job = {"running": True, "progress": 0.0, "day": "", "error": "", "samples": 0, "days": 0}

    def prog(p: float, day: str) -> None:
        S.import_job.update(progress=round(p, 3), day=day)

    async def job():
        try:
            rows = await from_influx(body.get("host", ""), int(body.get("port") or 8086),
                                     body.get("db") or "solar_assistant", body.get("user", ""),
                                     body.get("password", ""), start, end, prog)
            S.import_job["samples"] = S.mgr.history.import_samples(rows)
            S.import_job["days"] = S.mgr.history.import_daily(rows, bool(body.get("overwrite")))
            _LOGGER.info("Solar Assistant history import: %s samples, %s days", S.import_job["samples"], S.import_job["days"])
        except Exception as err:  # noqa: BLE001
            S.import_job["error"] = str(err) or type(err).__name__
            _LOGGER.warning("Solar Assistant history import failed: %s", err)
        finally:
            S.import_job["running"] = False

    S.import_task = asyncio.create_task(job())
    return {"ok": True}


@app.post("/api/import/csv")
async def import_csv(request: Request, overwrite: bool = False):
    raw = await request.body()
    if len(raw) > 300 * 1024 * 1024:
        raise HTTPException(413, "file too large (300 MB max)")
    rows = await asyncio.to_thread(parse_csv, raw.decode("utf-8", errors="replace"))
    if not rows:
        raise HTTPException(400, "no usable rows found (need a time column plus PV/battery/grid/load/SOC values)")
    n = S.mgr.history.import_samples(rows)
    d = S.mgr.history.import_daily(rows, overwrite)
    _LOGGER.info("CSV import: %s samples, %s days", n, d)
    return {"ok": True, "samples": n, "days": d, "from": min(rows), "to": max(rows), "parsed": len(rows)}


# ---------------------------------------------------------------------- simulator helpers
@app.post("/api/sim/grid")
async def sim_grid(body: dict = Body(...)):
    if not S.sim:
        raise HTTPException(400, "simulator not running")
    S.sim.grid_down = bool(body.get("down"))
    return {"ok": True, "grid_down": S.sim.grid_down}


# ---------------------------------------------------------------------- solar forecast & dashboard
@app.get("/api/forecast")
async def forecast():
    out = _forecast_summary()
    out["config"] = S.cfg.solar.model_dump()
    midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    hours = (time.time() - midnight) / 3600
    rows = S.mgr.history.samples(max(hours, 0.1), points=int(hours * 12) + 2)
    out["actual"] = [[r[0], r[1]] for r in rows if r[0] >= midnight]
    return out


@app.put("/api/solar")
async def put_solar(body: dict = Body(...)):
    cur = S.cfg.solar.model_dump()
    if body.get("zip_code", cur["zip_code"]) != cur["zip_code"] and body.get("lat") == cur["lat"]:
        body["lat"] = body["lon"] = None
    await _save_part(solar=SolarConfig.model_validate(cur | body))
    return {"ok": True}


@app.post("/api/forecast/refresh")
async def forecast_refresh():
    S.forecast._next = 0  # noqa: SLF001
    await S.forecast.tick()
    return {"ok": not S.forecast.error, "error": S.forecast.error}


@app.get("/api/generator")
async def generator():
    out = []
    for d in S.mgr.gridbosses():
        p = (d.snapshot or {}).get("props") or {}
        item = {"id": d.cfg.id, "name": d.public()["name"], "status": d.status,
                "power": p.get("generator_power"), "voltage": p.get("generator_voltage"),
                "frequency": p.get("generator_frequency"),
                "l1": p.get("generator_l1_power"), "l2": p.get("generator_l2_power")}
        if d.obj is not None:
            try:
                regs = await S.mgr.read_holding(d, 224, 5)
                item.update(remote_ctrl=regs.get(225), volt_soc_enable=regs.get(224), warmup=regs.get(226),
                            cooldown=regs.get(227), auto_off=regs.get(228))
            except Exception as err:  # noqa: BLE001
                item["error"] = str(err)
        out.append(item)
    return out


@app.get("/api/dashboard")
async def dashboard():
    return S.cfg.dashboard


@app.put("/api/dashboard")
async def put_dashboard(body: list = Body(...)):
    await _save_part(dashboard=body)
    return {"ok": True}


# ---------------------------------------------------------------------- static
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _asset_version() -> str:
    """Hash of every static file: changes whenever the UI changes."""
    import hashlib

    h = hashlib.sha256(__version__.encode())
    for f in sorted(STATIC.rglob("*")):
        if f.is_file():
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


ASSET_V = _asset_version()


def _versioned(text: str) -> str:
    import re

    return re.sub(r'(/static/[\w./-]+\.(?:js|css|png|webmanifest))(?!\?)', rf"\1?v={ASSET_V}", text)


@app.get("/sw.js")
async def service_worker():
    body = (STATIC / "sw.js").read_text().replace("__ASSET_V__", ASSET_V)
    from fastapi.responses import Response

    return Response(_versioned(body), media_type="text/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/")
async def index():
    from fastapi.responses import HTMLResponse

    html = _versioned((STATIC / "index.html").read_text())
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
