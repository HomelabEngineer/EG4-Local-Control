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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from . import auth as A
from . import mfa as MF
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
    users: Any = None
    soc_limits: dict = {}
    soc_limits_t: float = 0.0
    throttle: Any = None
    throttle_ip: Any = None
    mfa_fails: dict = {}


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


_GH_LOCK = asyncio.Lock()


async def _github_token(force: bool = False) -> str:
    """Current GitHub access token, refreshed first when it has expired (or is about to)."""
    auth = S.cfg.github_auth or {}
    if not auth.get("refresh") or (not force and time.time() < auth.get("expires", 0) - 600):
        return S.cfg.github_token
    async with _GH_LOCK:  # refresh tokens are single-use: never refresh twice at once
        auth = S.cfg.github_auth or {}
        if not force and time.time() < auth.get("expires", 0) - 600:
            return S.cfg.github_token  # another task refreshed while we waited
        r = await ghs.refresh_token(auth["refresh"])
        await _save_part(github_token=r["token"], github_auth=r["auth"])
        _LOGGER.info("GitHub sign-in renewed")
        return r["token"]


async def _github_recheck() -> None:
    if not S.cfg.github_token:
        return
    prev = S.cfg.github_entitlement
    try:
        try:
            rec = await ghs.evaluate(await _github_token(), prev)
        except PermissionError:
            if not (S.cfg.github_auth or {}).get("refresh"):
                raise
            rec = await ghs.evaluate(await _github_token(force=True), prev)  # expired early: refresh, retry
    except PermissionError as err:
        _LOGGER.warning("GitHub sponsorship check: %s", err)
        rec = ghs.signed_out_record(prev, str(err))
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
            else:
                await S.mgr.release("storm", d)
        except Exception as err:  # noqa: BLE001
            errors.append(f"{d.cfg.name}: {err}")
    if errors:
        raise RuntimeError("; ".join(errors))


async def _storm_ensure() -> None:
    """While Storm Mode is on, every connected inverter must carry its reserve hold, e.g. after
    one came back online or the holds were released by hand."""
    if not S.storm.state.get("active"):
        return
    sc = S.storm.cfg
    for d in S.mgr.inverters():
        o = S.mgr.overrides.get(f"{d.cfg.id}:105")
        if d.obj is not None and (o is None or o["owners"].get("storm") != int(sc.reserve_soc)):
            await S.mgr.override("storm", d, 105, int(sc.reserve_soc), "max")
            _LOGGER.warning("%s: Storm Mode reserve %d%% re-applied", d.cfg.name, sc.reserve_soc)


async def _storm_charge(on: bool, sc: StormConfig) -> None:
    """Storm pre-charge from the grid, started and paused around peak hours by Storm Mode."""
    errors = []
    for d in S.mgr.inverters():
        try:
            if on:
                if d.obj is None:
                    raise RuntimeError("not connected")
                await S.mgr.boost_start(d, sc.precharge_power_kw, sc.precharge_soc, 0, owner="storm")
            else:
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
        if time.time() - S.soc_limits_t > (600 if S.soc_limits else 30):  # SOC limits for the battery tile
            S.soc_limits_t = time.time()
            asyncio.create_task(_refresh_soc_limits())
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
            sf = S.storm.solar_first_now(m.get("soc"))
            headroom = None
            if sf:  # Storm Mode keeps solar for the battery: evcc sees no spare solar
                bat_max = _scales().get("battery") or 0
                # a small steady import is enough for evcc to step solar charging down and stop;
                # more would only distort evcc's import statistics
                headroom = min(1000.0, max(0.0, bat_max - max(m.get("battery") or 0, 0)))
                off = 0
                S.probe.offset, S.probe.state = 0, "paused"
                S.probe.reason = "Storm Mode is keeping solar for the battery"
            S.evcc = evcc_values(m, off, headroom)
            m["evcc_probe_offset"] = off
            m["storm_solar_first"] = sf
            if sf != S.bmode.suspended:
                try:
                    await S.bmode.suspend(sf)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Could not change the evcc charge for Storm Mode: %s", err)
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
                ("storm-tou", lambda: S.storm.tou_tick()),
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
            if _pro():
                try:
                    await _storm_ensure()
                    await S.mgr.enforce_overrides()
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("hold check failed: %s", err)


@asynccontextmanager
async def lifespan(app: FastAPI):
    S.cfg = load_config()
    S.users = A.UserStore(DATA_DIR / "users.json")
    S.throttle = A.Throttle(5)  # per username + IP
    S.throttle_ip = A.Throttle(30)  # per IP (everyone may share a reverse proxy's IP)
    S.mfa_fails = {}
    if S.cfg.web_password and not S.users.active:  # old single shared password → an "admin" user
        u = S.users.create("admin", "admin")
        u["pw"] = A.hash_password(S.cfg.web_password)  # keep the old password even if it's short
        S.users.save()
        _LOGGER.warning("Converted the old web password into user 'admin' (same password).")
    S.cfg.web_password = ""
    if AUTH_BYPASS:
        _LOGGER.warning("AUTH_DISABLED is set: anyone who can reach this app has full admin access.")
    save_config(S.cfg)
    S.cloud = CloudLink()
    S.mgr = Manager(_effective(S.cfg), History(DATA_DIR / "history.db", S.cfg.history_days))
    S.notifier = Notifier()
    S.engine = Engine(_rule_action)
    S.storm = Storm(_storm_apply, lambda t, msg, lvl: S.notifier.send(t, msg, lvl), _storm_charge)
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
AUTH_BYPASS = os.environ.get("AUTH_DISABLED", "").lower() in ("1", "true", "yes")
PUBLIC_API = {"/api/auth", "/api/login", "/api/logout"}
# (method, regex, role). First match wins; GETs default to viewer, everything else to admin.
ROLE_RULES = [
    ("*", r"^/api/me/", "viewer"),
    ("GET", r"^/api/(config|integrations|users|auth/settings)$", "admin"),
    ("GET", r"^/api/(users/|cloud/|firmware|import/)", "admin"),
    ("GET", r"^/api/devices/[^/]+/backup$", "admin"),
    ("GET", r"^/api/(automations|evcc)$", "operator"),
    ("POST", r"^/api/devices/[^/]+/(set|action)$", "operator"),
    ("POST", r"^/api/group$", "operator"),
    ("POST", r"^/api/holds/release$", "operator"),
    ("POST", r"^/api/automations/[^/]+/run$", "operator"),
    ("POST", r"^/api/storm/(manual|check)$", "operator"),
    ("POST", r"^/api/evcc/", "operator"),
    ("POST", r"^/api/(forecast/refresh|sim/grid)$", "operator"),
    ("PUT", r"^/api/(dashboard|automations|storm)$", "operator"),
]


def _required_role(method: str, path: str) -> str:
    import re as _re

    for m, rx, role in ROLE_RULES:
        if (m == "*" or m == method) and _re.match(rx, path):
            return role
    return "viewer" if method in ("GET", "HEAD") else "admin"


def _secure(request: Request) -> bool:
    return (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"


def _base_url(request: Request) -> str:
    oc = S.cfg.auth.oidc
    if oc.base_url.strip():
        return oc.base_url.strip().rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def _who(request: Request) -> tuple[dict | None, str, str, dict | None]:
    """(user, role, method, session) for this request. role "" means not signed in."""
    if AUTH_BYPASS or not S.users.active:
        return None, "admin", "open", None
    tok = S.cfg.api_token
    if tok:
        given = request.query_params.get("token") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if given and hmac.compare_digest(given, tok):
            return None, S.cfg.auth.api_token_role, "token", None
    sess = A.unsign(S.cfg.secret, request.cookies.get(A.SESSION_COOKIE, ""))
    if sess:
        u = S.users.get(sess.get("u", ""))
        if u and not u.get("disabled") and u.get("sv", 1) == sess.get("v"):
            if sess.get("s"):  # signed in, but must set up two-factor before doing anything else
                return u, "", "setup", sess
            return u, u["role"], sess.get("m", "pw"), sess
    return None, "", "", None


def _set_session(resp, request: Request, u: dict, method: str, setup: bool = False) -> None:
    days = max(1, min(int(S.cfg.auth.session_days or 30), 365))
    now = int(time.time())
    life = 1800 if setup else days * 86400
    data = {"u": u["id"], "v": u.get("sv", 1), "m": method, "iat": now, "exp": now + life}
    if setup:
        data["s"] = 1
    resp.set_cookie(A.SESSION_COOKIE, A.sign(S.cfg.secret, data), max_age=life, httponly=True, samesite="lax",
                    secure=_secure(request), path="/")


# ---------------------------------------------------------------------- two-factor gate
MFA_TICKET = "eg4l_mfa"
WA_COOKIE = "eg4l_wa"


def _mfa_required(u: dict) -> bool:
    pol = S.cfg.auth.mfa_policy
    return bool(u.get("mfa_required")) or pol == "all" or (pol == "admins" and u.get("role") == "admin")


def _mfa_gate(u: dict, method: str) -> str:
    """none | challenge (ask for a code or passkey) | setup (must enrol first)."""
    if method == "sso" and not S.cfg.auth.mfa_sso:
        return "none"  # the identity provider handles two-factor
    if MF.has_mfa(u):
        return "challenge"
    return "setup" if _mfa_required(u) else "none"


def _finish_login(resp, request: Request, u: dict, method: str) -> str:
    """Set the right cookie for a user who passed the first factor. Returns the gate."""
    gate = _mfa_gate(u, method)
    if gate == "challenge":
        resp.set_cookie(MFA_TICKET, A.sign(S.cfg.secret, {"u": u["id"], "v": u.get("sv", 1), "m": method,
                                                          "n": __import__("secrets").token_hex(8),
                                                          "exp": int(time.time()) + 300}),
                        max_age=300, httponly=True, samesite="lax", secure=_secure(request), path="/api/login")
    elif gate == "setup":
        _set_session(resp, request, u, method, setup=True)
    else:
        _set_session(resp, request, u, method)
        S.users.touch(u, {"pw": "password", "sso": "sso", "passkey": "passkey"}.get(method, method))
    return gate


def _ticket(request: Request) -> tuple[dict, dict]:
    t = A.unsign(S.cfg.secret, request.cookies.get(MFA_TICKET, ""))
    u = S.users.get(t["u"]) if t else None
    if not t or not u or u.get("disabled") or u.get("sv", 1) != t.get("v"):
        raise HTTPException(401, "Your sign-in step expired. Start again.")
    if S.mfa_fails.get(t["n"], 0) >= 5:
        raise HTTPException(429, "Too many wrong codes. Start the sign-in again.")
    return t, u


def _mfa_done(request: Request, t: dict, u: dict) -> JSONResponse:
    S.mfa_fails.pop(t["n"], None)
    r = JSONResponse({"ok": True, "recovery_left": len(u.get("recovery") or [])})
    _set_session(r, request, u, t.get("m", "pw"))
    r.delete_cookie(MFA_TICKET, path="/api/login")
    S.users.touch(u, {"pw": "password", "sso": "sso"}.get(t.get("m"), t.get("m", "")) + " + 2FA")
    _LOGGER.info("%s passed two-factor sign-in", u["username"])
    return r


def _rp(request: Request) -> tuple[str, str, str]:
    return MF.rp_for(_base_url(request))


def _wa_set(resp, request: Request, challenge: bytes, purpose: str, uid: str = "") -> None:
    resp.set_cookie(WA_COOKIE, A.sign(S.cfg.secret, {"c": A.b64e(challenge), "p": purpose, "u": uid,
                                                     "exp": int(time.time()) + 300}),
                    max_age=300, httponly=True, samesite="strict", secure=_secure(request), path="/api")


def _wa_get(request: Request, purpose: str, uid: str = "") -> bytes:
    d = A.unsign(S.cfg.secret, request.cookies.get(WA_COOKIE, ""))
    if not d or d.get("p") != purpose or (uid and d.get("u") != uid):
        raise HTTPException(400, "The passkey request expired. Try again.")
    return A.b64d(d["c"])


@app.middleware("http")
async def auth_mw(request: Request, call_next):
    p = request.url.path
    S.users.refresh()
    if p in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        role = _who(request)[1]
        if not role:
            return (JSONResponse({"detail": "login required"}, status_code=401) if p == "/openapi.json"
                    else RedirectResponse(f"/login?next={p}", status_code=303))
        if not A.role_ok(role, "admin"):
            return JSONResponse({"detail": "The API docs are for admins."}, status_code=403)
    if p.startswith("/api/") and p not in PUBLIC_API and not p.startswith("/api/login/"):
        user, role, method, sess = _who(request)
        need = _required_role(request.method, p)
        if method == "setup" and p.startswith("/api/me/mfa"):
            request.state.user, request.state.role, request.state.method = user, "", "setup"
            return await call_next(request)
        if not role:
            if method == "setup":
                return JSONResponse({"detail": "Set up two-factor sign-in first.", "mfa_setup": True}, status_code=401)
            return JSONResponse({"detail": "login required"}, status_code=401)
        if not A.role_ok(role, need):
            return JSONResponse({"detail": f"Your account ({role}) can't do this. It needs the {need} role."},
                                status_code=403)
        request.state.user, request.state.role, request.state.method = user, role, method
        if _needs_pro(request.method, p) and not _pro():
            return JSONResponse({"detail": LICENSE_MSG, "license_required": True}, status_code=402)
    else:
        sess = None
    resp = await call_next(request)
    if sess and not sess.get("s") and sess.get("exp", 0) - time.time() < S.cfg.auth.session_days * 86400 / 2:
        u = S.users.get(sess["u"])
        if u:
            _set_session(resp, request, u, sess.get("m", "pw"))  # sliding renewal
    if p.startswith("/static/"):
        # versioned URLs (?v=...) may be cached forever; anything else must revalidate,
        # so browsers / reverse proxies never keep serving an old UI after an update
        resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable"
                                         if request.query_params.get("v") else "no-cache")
    elif p.startswith("/api/") or p.startswith("/auth/") or p == "/login":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _sso_public() -> dict:
    oc = S.cfg.auth.oidc
    on = bool(oc.enabled and oc.issuer and oc.client_id)
    return {"enabled": on, "name": oc.name or "SSO", "auto_redirect": on and oc.auto_redirect}


@app.get("/api/auth")
async def auth_status(request: Request):
    user, role, method, _ = _who(request)
    local = S.cfg.auth.local_login or not _sso_public()["enabled"]
    rp_problem = _rp(request)[2]
    return {"required": S.users.active and not AUTH_BYPASS, "ok": bool(role), "role": role or None,
            "method": method or None, "user": A.public(user) if user else None, "bypass": AUTH_BYPASS,
            "first_run": not S.users.active, "local_login": local, "setup": method == "setup",
            "mfa_required": bool(user and _mfa_required(user)),
            "passkey_login": local and not rp_problem and any(u.get("passkeys") for u in S.users.users),
            "passkey_problem": rp_problem, "sso": _sso_public(), "version": __version__}


@app.post("/api/login")
async def login(request: Request, body: dict = Body(...)):
    if not S.users.active or AUTH_BYPASS:
        return {"ok": True}
    if not S.cfg.auth.local_login and _sso_public()["enabled"]:
        raise HTTPException(403, f"Password sign-in is turned off. Use {S.cfg.auth.oidc.name or 'SSO'}.")
    name = str(body.get("username", "")).strip()
    ip = request.client.host if request.client else ""
    pair = f"{ip}|{name.lower()}"
    if S.throttle.blocked(pair) or S.throttle_ip.blocked(ip):
        raise HTTPException(429, "Too many failed sign-ins. Wait 10 minutes and try again.")
    u = S.users.by_name(name)
    if not u or u.get("disabled") or not u.get("pw") or not A.check_password(str(body.get("password", "")), u["pw"]):
        S.throttle.fail(pair)
        S.throttle_ip.fail(ip)
        _LOGGER.warning("Failed sign-in for %r from %s", name, ip)
        await asyncio.sleep(1)
        raise HTTPException(401, "Wrong username or password")
    S.throttle.ok(pair)
    gate = _mfa_gate(u, "pw")
    r = JSONResponse({"ok": gate == "none", "mfa": gate == "challenge", "setup": gate == "setup",
                      "methods": MF.methods(u) if gate == "challenge" else []})
    _finish_login(r, request, u, "pw")
    _LOGGER.info("%s entered the right password%s", u["username"],
                 {"challenge": "; asking for two-factor", "setup": "; must set up two-factor"}.get(gate, ""))
    return r


# ---------------------------------------------------------------------- second step of sign-in
@app.get("/api/login/mfa")
async def login_mfa_info(request: Request):
    t, u = _ticket(request)
    return {"username": u["username"], "methods": MF.methods(u), "passkey_problem": _rp(request)[2]}


@app.post("/api/login/mfa")
async def login_mfa(request: Request, body: dict = Body(...)):
    t, u = _ticket(request)
    code = str(body.get("code", "")).strip()
    ok = False
    if body.get("recovery"):
        ok = MF.use_recovery_code(u, code)
        if ok:
            S.users.save()
            _LOGGER.warning("%s used a recovery code (%d left)", u["username"], len(u.get("recovery") or []))
    elif (u.get("totp") or {}).get("secret"):
        step = MF.check_totp(u["totp"]["secret"], code, u["totp"].get("last", -1))
        if step is not None:
            u["totp"]["last"] = step
            S.users.save()
            ok = True
    if not ok:
        S.mfa_fails[t["n"]] = S.mfa_fails.get(t["n"], 0) + 1
        _LOGGER.warning("Wrong two-factor code for %s", u["username"])
        await asyncio.sleep(1)
        raise HTTPException(401, "That code didn't work." if not body.get("recovery") else "That recovery code didn't work.")
    return _mfa_done(request, t, u)


@app.post("/api/login/mfa/passkey/options")
async def login_mfa_pk_options(request: Request):
    t, u = _ticket(request)
    rp_id, _, problem = _rp(request)
    if problem:
        raise HTTPException(400, problem)
    opts, ch = MF.authentication_options(rp_id, u)
    r = JSONResponse(json.loads(opts))
    _wa_set(r, request, ch, "mfa", u["id"])
    return r


@app.post("/api/login/mfa/passkey/verify")
async def login_mfa_pk_verify(request: Request, body: dict = Body(...)):
    t, u = _ticket(request)
    rp_id, origin, _ = _rp(request)
    ch = _wa_get(request, "mfa", u["id"])
    cred = body.get("credential") or {}
    owner, pk = MF.find_passkey([u], str(cred.get("id", "")))
    if not pk:
        S.mfa_fails[t["n"]] = S.mfa_fails.get(t["n"], 0) + 1
        raise HTTPException(401, "That passkey isn't registered to this account.")
    try:
        pk["count"] = MF.verify_authentication(cred, ch, rp_id, origin, pk, require_uv=False)
    except Exception as err:  # noqa: BLE001
        S.mfa_fails[t["n"]] = S.mfa_fails.get(t["n"], 0) + 1
        raise HTTPException(401, f"Passkey check failed: {err}") from err
    pk["last_used"] = int(time.time())
    S.users.save()
    r = _mfa_done(request, t, u)
    r.delete_cookie(WA_COOKIE, path="/api")
    return r


# ---------------------------------------------------------------------- sign in with only a passkey
@app.post("/api/login/passkey/options")
async def login_pk_options(request: Request):
    rp_id, _, problem = _rp(request)
    if problem:
        raise HTTPException(400, problem)
    if not (S.cfg.auth.local_login or not _sso_public()["enabled"]):
        raise HTTPException(403, "Local sign-in is turned off.")
    opts, ch = MF.authentication_options(rp_id, None)
    r = JSONResponse(json.loads(opts))
    _wa_set(r, request, ch, "login")
    return r


@app.post("/api/login/passkey/verify")
async def login_pk_verify(request: Request, body: dict = Body(...)):
    ip = request.client.host if request.client else ""
    if S.throttle_ip.blocked(ip):
        raise HTTPException(429, "Too many failed sign-ins. Wait 10 minutes and try again.")
    if not (S.cfg.auth.local_login or not _sso_public()["enabled"]):
        raise HTTPException(403, "Local sign-in is turned off.")
    rp_id, origin, _ = _rp(request)
    ch = _wa_get(request, "login")
    cred = body.get("credential") or {}
    u, pk = MF.find_passkey(S.users.users, str(cred.get("id", "")))
    if not pk or u.get("disabled"):
        S.throttle_ip.fail(ip)
        raise HTTPException(401, "This passkey isn't registered here.")
    try:
        # user verification (PIN / biometrics) is required, so the passkey counts as two factors
        pk["count"] = MF.verify_authentication(cred, ch, rp_id, origin, pk, require_uv=True)
    except Exception as err:  # noqa: BLE001
        S.throttle_ip.fail(ip)
        raise HTTPException(401, f"Passkey check failed: {err}") from err
    pk["last_used"] = int(time.time())
    S.users.save()
    r = JSONResponse({"ok": True})
    _set_session(r, request, u, "passkey")
    r.delete_cookie(WA_COOKIE, path="/api")
    S.users.touch(u, "passkey")
    _LOGGER.info("%s signed in with a passkey", u["username"])
    return r


# ---------------------------------------------------------------------- my two-factor settings
def _me(request: Request) -> dict:
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(400, "Only signed-in users have two-factor settings.")
    return u


def _first_factor_added(request: Request, resp_body: dict, u: dict) -> JSONResponse:
    """After adding a factor: hand out recovery codes once, and lift a setup-only session."""
    if not u.get("recovery"):
        codes, hashes = MF.new_recovery_codes(u["id"])
        u["recovery"] = hashes
        resp_body["recovery_codes"] = codes
    S.users.save()
    r = JSONResponse(resp_body | {"ok": True})
    if getattr(request.state, "method", "") == "setup":
        sess = A.unsign(S.cfg.secret, request.cookies.get(A.SESSION_COOKIE, "")) or {}
        _set_session(r, request, u, sess.get("m", "pw"))
        S.users.touch(u, "password + 2FA set up")
        _LOGGER.info("%s set up two-factor sign-in", u["username"])
    return r


def _check_can_remove(u: dict, removing: str) -> None:
    left_totp = bool((u.get("totp") or {}).get("secret")) and removing != "totp"
    left_pk = len(u.get("passkeys") or []) - (1 if removing == "passkey" else 0) > 0
    if _mfa_required(u) and not (left_totp or left_pk):
        raise HTTPException(400, "Two-factor sign-in is required for your account. Add another method first.")


@app.get("/api/me/mfa")
async def my_mfa(request: Request):
    u = _me(request)
    rp_problem = _rp(request)[2]
    return MF.summary(u) | {"required": _mfa_required(u), "passkey_problem": rp_problem,
                            "passkey_list": [{k: p.get(k) for k in ("id", "name", "created", "last_used")}
                                             for p in u.get("passkeys") or []]}


@app.post("/api/me/mfa/totp/start")
async def my_totp_start(request: Request):
    u = _me(request)
    secret = MF.new_secret()
    u["totp_pending"] = {"secret": secret, "exp": int(time.time()) + 900}
    S.users.save()
    uri = MF.otpauth_uri(secret, u["username"])
    return {"secret": MF.pretty_secret(secret), "uri": uri, "qr": MF.qr_svg(uri), "issuer": MF.ISSUER,
            "account": u["username"]}


@app.post("/api/me/mfa/totp/confirm")
async def my_totp_confirm(request: Request, body: dict = Body(...)):
    u = _me(request)
    pend = u.get("totp_pending") or {}
    if not pend or pend.get("exp", 0) < time.time():
        raise HTTPException(400, "Setup expired. Start again.")
    step = MF.check_totp(pend["secret"], str(body.get("code", "")))
    if step is None:
        await asyncio.sleep(1)
        raise HTTPException(400, "That code didn't match. Check the time on your phone and try the next code.")
    u["totp"] = {"secret": pend["secret"], "last": step, "added": int(time.time())}
    u.pop("totp_pending", None)
    return _first_factor_added(request, {}, u)


@app.delete("/api/me/mfa/totp")
async def my_totp_delete(request: Request):
    u = _me(request)
    _check_can_remove(u, "totp")
    u.pop("totp", None)
    if not MF.has_mfa(u):
        u.pop("recovery", None)
    S.users.save()
    _LOGGER.info("%s removed their authenticator app", u["username"])
    return {"ok": True}


@app.post("/api/me/mfa/passkey/options")
async def my_pk_options(request: Request):
    u = _me(request)
    rp_id, _, problem = _rp(request)
    if problem:
        raise HTTPException(400, problem)
    opts, ch = MF.registration_options(rp_id, u)
    r = JSONResponse(json.loads(opts))
    _wa_set(r, request, ch, "reg", u["id"])
    return r


@app.post("/api/me/mfa/passkey/verify")
async def my_pk_verify(request: Request, body: dict = Body(...)):
    u = _me(request)
    rp_id, origin, _ = _rp(request)
    ch = _wa_get(request, "reg", u["id"])
    try:
        pk = MF.verify_registration(body.get("credential") or {}, ch, rp_id, origin, str(body.get("name") or ""))
    except Exception as err:  # noqa: BLE001
        raise HTTPException(400, f"Passkey registration failed: {err}") from err
    if MF.find_passkey(S.users.users, pk["id"])[1]:
        raise HTTPException(400, "That passkey is already registered.")
    u.setdefault("passkeys", []).append(pk)
    _LOGGER.info("%s added passkey %r", u["username"], pk["name"])
    r = _first_factor_added(request, {"passkey": {k: pk[k] for k in ("id", "name", "created")}}, u)
    r.delete_cookie(WA_COOKIE, path="/api")
    return r


@app.put("/api/me/mfa/passkey/{pid}")
async def my_pk_rename(pid: str, request: Request, body: dict = Body(...)):
    u = _me(request)
    pk = next((p for p in u.get("passkeys") or [] if p["id"] == pid), None)
    if not pk:
        raise HTTPException(404, "unknown passkey")
    pk["name"] = str(body.get("name") or "Passkey").strip()[:60]
    S.users.save()
    return {"ok": True}


@app.delete("/api/me/mfa/passkey/{pid}")
async def my_pk_delete(pid: str, request: Request):
    u = _me(request)
    if not any(p["id"] == pid for p in u.get("passkeys") or []):
        raise HTTPException(404, "unknown passkey")
    _check_can_remove(u, "passkey")
    u["passkeys"] = [p for p in u["passkeys"] if p["id"] != pid]
    if not MF.has_mfa(u):
        u.pop("recovery", None)
    S.users.save()
    return {"ok": True}


@app.post("/api/me/mfa/recovery")
async def my_recovery(request: Request):
    u = _me(request)
    if not MF.has_mfa(u):
        raise HTTPException(400, "Set up an authenticator app or passkey first.")
    codes, hashes = MF.new_recovery_codes(u["id"])
    u["recovery"] = hashes
    S.users.save()
    return {"recovery_codes": codes}


@app.post("/api/logout")
async def logout(request: Request):
    _, _, method, _ = _who(request)
    target = "/login?logged_out=1"
    oc = S.cfg.auth.oidc
    if method == "sso" and oc.single_logout and _sso_public()["enabled"]:
        try:
            disc = await A.discover(oc.issuer)
            if disc.get("end_session_endpoint"):
                q = {"client_id": oc.client_id, "post_logout_redirect_uri": _base_url(request) + target}
                hint = request.cookies.get("eg4l_idt")
                if hint:
                    q["id_token_hint"] = hint
                from urllib.parse import urlencode

                target = disc["end_session_endpoint"] + ("&" if "?" in disc["end_session_endpoint"] else "?") + urlencode(q)
        except A.OIDCError as err:
            _LOGGER.info("single logout skipped: %s", err)
    r = JSONResponse({"ok": True, "redirect": target})
    r.delete_cookie(A.SESSION_COOKIE, path="/")
    r.delete_cookie("eg4l_idt", path="/api/logout")
    r.delete_cookie("eg4l", path="/")  # legacy cookie
    return r


@app.post("/api/me/password")
async def my_password(request: Request, body: dict = Body(...)):
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(400, "Only signed-in users have a password here.")
    if u.get("pw") and not A.check_password(str(body.get("current", "")), u["pw"]):
        await asyncio.sleep(1)
        raise HTTPException(400, "Your current password is wrong")
    try:
        u = S.users.update(u["id"], password=str(body.get("new", "")))
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    r = JSONResponse({"ok": True})
    _set_session(r, request, u, request.state.method)  # stay signed in here; other sessions end
    return r


@app.post("/api/me/logout-all")
async def my_logout_all(request: Request):
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(400, "Not signed in as a user")
    S.users.bump(u["id"])
    r = JSONResponse({"ok": True, "redirect": "/login?logged_out=1"})
    r.delete_cookie(A.SESSION_COOKIE, path="/")
    return r


# ---------------------------------------------------------------------- users (admin)
@app.get("/api/users")
async def users_list():
    return {"users": [A.public(u) for u in S.users.users], "roles": list(A.ROLES)}


@app.post("/api/users")
async def users_create(request: Request, body: dict = Body(...)):
    first = not S.users.active
    role = "admin" if first else str(body.get("role", "viewer"))
    if first and not body.get("password"):
        raise HTTPException(400, "The first admin needs a password.")
    try:
        u = S.users.create(str(body.get("username", "")).strip(), role, password=str(body.get("password", "")),
                           name=str(body.get("name", "")).strip(), email=str(body.get("email", "")).strip())
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    if body.get("mfa_required"):
        u = S.users.update(u["id"], mfa_required=True)
    _LOGGER.warning("User %s created (%s)%s", u["username"], role, " — login is now required" if first else "")
    r = JSONResponse({"ok": True, "user": A.public(u), "first": first})
    if first:
        _set_session(r, request, u, "pw")
    return r


@app.put("/api/users/{uid}")
async def users_update(uid: str, request: Request, body: dict = Body(...)):
    me = getattr(request.state, "user", None)
    allowed = {k: body[k] for k in ("username", "name", "email", "role", "disabled", "password", "clear_password",
                                    "unlink_sso", "mfa_required") if k in body}
    if me and me["id"] == uid and (allowed.get("disabled") or allowed.get("role", "admin") != "admin"):
        raise HTTPException(400, "You can't disable yourself or remove your own admin role.")
    try:
        u = S.users.update(uid, **allowed)
    except KeyError:
        raise HTTPException(404, "unknown user") from None
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    _LOGGER.info("User %s updated", u["username"])
    return {"ok": True, "user": A.public(u)}


@app.delete("/api/users/{uid}")
async def users_delete(uid: str, request: Request):
    me = getattr(request.state, "user", None)
    if me and me["id"] == uid:
        raise HTTPException(400, "You can't delete your own account.")
    try:
        S.users.delete(uid)
    except KeyError:
        raise HTTPException(404, "unknown user") from None
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    return {"ok": True}


@app.post("/api/users/{uid}/mfa/reset")
async def users_mfa_reset(uid: str):
    try:
        u = S.users.update(uid, reset_mfa=True)
    except KeyError:
        raise HTTPException(404, "unknown user") from None
    _LOGGER.warning("Two-factor sign-in reset for %s", u["username"])
    return {"ok": True, "user": A.public(u)}


@app.post("/api/users/{uid}/logout")
async def users_logout(uid: str):
    S.users.bump(uid)
    return {"ok": True}


# ---------------------------------------------------------------------- auth settings (admin)
@app.get("/api/auth/settings")
async def auth_settings_get(request: Request):
    a = S.cfg.auth.model_dump()
    if a["oidc"]["client_secret"]:
        a["oidc"]["client_secret"] = MASK
    return {"settings": a, "redirect_uri": _base_url(request) + "/auth/oidc/callback",
            "roles": list(A.ROLES), "bypass": AUTH_BYPASS}


@app.put("/api/auth/settings")
async def auth_settings_put(request: Request, body: dict = Body(...)):
    from .config import AuthConfig

    cur = S.cfg.auth.model_dump()
    oc = body.get("oidc") or {}
    if oc.get("client_secret") == MASK:
        oc["client_secret"] = cur["oidc"]["client_secret"]
    for k in ("admin_groups", "operator_groups", "viewer_groups"):
        if isinstance(oc.get(k), str):
            oc[k] = [g.strip() for g in oc[k].replace("\n", ",").split(",") if g.strip()]
    if oc.get("default_role") not in (*A.ROLES, "none", None):
        raise HTTPException(400, "Unknown default role")
    if body.get("api_token_role") not in (*A.ROLES, None):
        raise HTTPException(400, "Unknown API token role")
    if body.get("mfa_policy") not in ("off", "admins", "all", None):
        raise HTTPException(400, "Unknown two-factor policy")
    try:
        new = AuthConfig.model_validate(cur | body | {"oidc": cur["oidc"] | oc})
    except Exception as err:  # noqa: BLE001
        raise HTTPException(400, str(err)) from err
    sso_on = new.oidc.enabled and new.oidc.issuer and new.oidc.client_id
    if not new.local_login and not sso_on:
        raise HTTPException(400, "Turn on single sign-on before turning off password sign-in.")
    if not new.local_login and getattr(request.state, "method", "") != "sso":
        raise HTTPException(400, "Sign in once with single sign-on before turning off password sign-in, "
                                 "so you know it works.")
    await _save_part(auth=new)
    _LOGGER.info("Sign-in settings saved")
    return await auth_settings_get(request)


@app.post("/api/auth/oidc/test")
async def oidc_test(body: dict = Body(default={})):
    issuer = (body.get("issuer") or S.cfg.auth.oidc.issuer).strip()
    try:
        d = await A.discover(issuer, force=True)
    except A.OIDCError as err:
        raise HTTPException(400, str(err)) from err
    warn = []
    if d.get("issuer", "").rstrip("/") != issuer.rstrip("/"):
        warn.append(f"The provider says its issuer is {d.get('issuer')} — use exactly that.")
    if "S256" not in (d.get("code_challenge_methods_supported") or ["S256"]):
        warn.append("The provider doesn't list PKCE S256 support.")
    return {"ok": True, "issuer": d.get("issuer"), "authorization_endpoint": d.get("authorization_endpoint"),
            "end_session": bool(d.get("end_session_endpoint")), "warnings": warn}


# ---------------------------------------------------------------------- OIDC sign-in
def _login_error(msg: str) -> RedirectResponse:
    from urllib.parse import quote

    _LOGGER.warning("SSO sign-in failed: %s", msg)
    return RedirectResponse(f"/login?error={quote(msg)}", status_code=303)


@app.get("/auth/oidc/start")
async def oidc_start(request: Request, next: str = "/"):
    oc = S.cfg.auth.oidc
    if not _sso_public()["enabled"]:
        return _login_error("Single sign-on isn't set up")
    try:
        disc = await A.discover(oc.issuer)
    except A.OIDCError as err:
        return _login_error(str(err))
    import secrets as _s

    state, nonce = _s.token_urlsafe(24), _s.token_urlsafe(24)
    verifier, challenge = A.pkce_pair()
    redirect_uri = _base_url(request) + "/auth/oidc/callback"
    url = A.auth_url(disc, oc.client_id, redirect_uri, oc.scopes, state, nonce, challenge)
    r = RedirectResponse(url, status_code=303)
    r.set_cookie(A.OIDC_COOKIE, A.sign(S.cfg.secret, {"s": state, "n": nonce, "c": verifier, "r": redirect_uri,
                                                      "next": A.safe_next(next), "exp": int(time.time()) + 600}),
                 max_age=600, httponly=True, samesite="lax", secure=_secure(request), path="/auth/oidc")
    return r


@app.get("/auth/oidc/callback")
async def oidc_callback(request: Request):
    oc = S.cfg.auth.oidc
    q = request.query_params
    if q.get("error"):
        return _login_error(q.get("error_description") or q.get("error"))
    st = A.unsign(S.cfg.secret, request.cookies.get(A.OIDC_COOKIE, ""))
    if not st or not q.get("state") or not hmac.compare_digest(st["s"], q.get("state", "")):
        return _login_error("The sign-in request expired or came from another browser. Try again.")
    if not _sso_public()["enabled"]:
        return _login_error("Single sign-on isn't set up")
    try:
        disc = await A.discover(oc.issuer)
        tok = await A.exchange(disc, oc.client_id, oc.client_secret, q.get("code", ""), st["r"], st["c"])
        if not tok.get("id_token"):
            raise A.OIDCError("The provider returned no ID token. Is the 'openid' scope set?")
        claims = await A.verify_id_token(disc, tok["id_token"], oc.client_id, st["n"], oc.client_secret)
        claims = (await A.userinfo(disc, tok.get("access_token", ""))) | claims  # ID token wins on conflicts
    except A.OIDCError as err:
        return _login_error(str(err))
    except Exception as err:  # noqa: BLE001
        return _login_error(f"{type(err).__name__}: {err}")
    iss, sub = claims["iss"], str(claims["sub"])
    email = str(claims.get("email") or "")
    verified = claims.get("email_verified") in (True, "true")
    uname = str(claims.get("preferred_username") or (email.split("@")[0] if email else "") or claims.get("nickname") or sub)
    disp = str(claims.get("name") or uname)
    groups = A.groups_of(claims, oc.groups_claim)
    role, by_group = A.role_from_groups(groups, oc)
    any_groups = bool(oc.admin_groups or oc.operator_groups or oc.viewer_groups)

    u = S.users.by_sso(iss, sub)
    if not u and oc.link_by_email and email and verified:
        u = S.users.by_email(email)
        if u:
            u["sso_iss"], u["sso_sub"] = iss, sub
            S.users.save()
            _LOGGER.warning("Linked SSO account %s to existing user %s by e-mail", email, u["username"])
    if not u:
        if not oc.auto_create:
            return _login_error(f"There's no account here for {email or uname}. Ask an admin to add you.")
        if role is None:
            return _login_error(f"{email or uname} isn't in a group that's allowed to use this app.")
        try:
            u = S.users.create(S.users.unique_name(uname), role, name=disp, email=email, sso_iss=iss, sso_sub=sub)
        except ValueError as err:
            return _login_error(str(err))
        _LOGGER.warning("Created user %s (%s) from %s", u["username"], role, oc.name or "SSO")
    else:
        if u.get("disabled"):
            return _login_error(f"The account {u['username']} is disabled.")
        if oc.sync_role and (by_group or oc.default_role == "none" or any_groups):
            if role is None:
                return _login_error(f"{email or uname} isn't in a group that's allowed to use this app.")
            if role != u["role"]:
                try:
                    S.users.update(u["id"], role=role)
                    _LOGGER.info("%s's role set to %s from groups", u["username"], role)
                except ValueError as err:
                    _LOGGER.warning("Kept %s's role: %s", u["username"], err)
        ch = {k: v for k, v in (("name", disp), ("email", email)) if v and u.get(k) != v}
        if ch:
            S.users.update(u["id"], **ch)
    from urllib.parse import quote as _q

    nxt = st.get("next") or "/"
    r = RedirectResponse(nxt, status_code=303)
    gate = _finish_login(r, request, u, "sso")
    if gate == "challenge":
        r.headers["location"] = f"/login?mfa=1&next={_q(nxt)}"
    elif gate == "setup":
        r.headers["location"] = f"/login?setup=1&next={_q(nxt)}"
    _LOGGER.info("%s signed in (%s)%s", u["username"], oc.name or "SSO", "" if gate == "none" else f"; two-factor {gate}")
    r.delete_cookie(A.OIDC_COOKIE, path="/auth/oidc")
    if oc.single_logout and len(tok["id_token"]) < 3500:
        r.set_cookie("eg4l_idt", tok["id_token"], httponly=True, samesite="lax", secure=_secure(request),
                     path="/api/logout", max_age=S.cfg.auth.session_days * 86400)
    return r


@app.get("/login")
async def login_page():
    html = _versioned((STATIC / "login.html").read_text())
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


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
SOC_REGS = {105: "ongrid_cutoff", 125: "offgrid_cutoff", 227: "charge_limit"}


async def _refresh_soc_limits() -> None:
    """Read the discharge cut-offs and charge limit from each inverter (holding regs 105, 125, 227)."""
    for d in S.mgr.inverters():
        if d.status != "online":
            continue
        try:
            got = {}
            for reg in SOC_REGS:  # single-register reads: some firmware rejects reads spanning gaps
                got.update(await S.mgr.read_holding(d, reg, 1))
            S.soc_limits[d.cfg.id] = {name: got.get(reg) for reg, name in SOC_REGS.items()} | {"t": time.time()}
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("SOC limits from %s: %s", d.cfg.name, err)


def _soc_limits() -> dict:
    """System-wide values: the highest cut-off and lowest charge limit (parallel units should match)."""
    vals = [v for k, v in S.soc_limits.items() if S.mgr.devs.get(k) is not None]
    def pick(key, fn):
        xs = [v[key] for v in vals if isinstance(v.get(key), int) and 0 <= v[key] <= 101]
        return fn(xs) if xs else None
    chg = pick("charge_limit", min)
    return {"ongrid_cutoff": pick("ongrid_cutoff", max), "offgrid_cutoff": pick("offgrid_cutoff", max),
            "charge_limit": None if chg is None else min(chg, 100)}


def _scales() -> dict:
    """Full-scale values (watts) for the overview gauges, from the user's own equipment."""
    t = S.cfg.tiles
    grid_w = max(1, t.grid_amps or 200) * max(1, t.grid_volts or 240)
    invs = [d for d in S.mgr.inverters() if d.snapshot]
    # PV: the array sizes entered for the solar forecast (DC kWp), capped by the AC limit if set
    kwp = sum(a.kwp or 0 for a in S.cfg.solar.arrays)
    if kwp and S.cfg.solar.ac_limit_kw:
        kwp = min(kwp, S.cfg.solar.ac_limit_kw)
    pv_w, pv_src = (kwp * 1000, "forecast") if kwp > 0 else (max(1, len(invs)) * 10000, "estimate")
    # battery: what the BMS allows (current limit x voltage), summed over inverters
    bat_w, bms_ah = 0.0, 0.0
    for d in invs:
        bms_ah += (d.snapshot.get("battery") or {}).get("max_capacity") or 0
        b = d.snapshot.get("battery") or {}
        amps = max(b.get("bms_charge_current_limit") or 0, b.get("bms_discharge_current_limit") or 0)
        volts = b.get("voltage") or d.snapshot.get("props", {}).get("battery_voltage") or 51.2
        bat_w += amps * volts if amps else 12800  # FlexBOSS: about 250 A at 51.2 V
    bms_kwh = round(bms_ah * 51.2 / 1000, 1)  # EG4 lithium packs: 51.2 V nominal
    kwh, kwh_src = (t.battery_kwh, "setting") if t.battery_kwh > 0 else (bms_kwh, "bms")
    lim = _soc_limits()
    grid_down = bool((S.metrics or {}).get("grid_down"))
    cutoff = lim["offgrid_cutoff"] if grid_down else lim["ongrid_cutoff"]
    reserve, reserve_src = (cutoff, "inverter") if cutoff is not None else (t.battery_reserve, "setting")
    return {"pv": round(pv_w), "pv_source": pv_src, "grid": grid_w, "load": grid_w,
            "battery_kwh": kwh or None, "battery_kwh_source": kwh_src, "battery_kwh_bms": bms_kwh or None,
            "battery_reserve": max(0, min(95, reserve)), "battery_reserve_source": reserve_src,
            "battery_full": lim["charge_limit"] or 100, "soc_limits": lim, "grid_down": grid_down,
            "battery": round(bat_w) or 12800, "generator": round((t.generator_kw or 0) * 1000) or None,
            "style": t.style if t.style in ("text", "gauge") else "text",
            "grid_amps": t.grid_amps, "grid_volts": t.grid_volts}


@app.put("/api/tiles")
async def tiles_put(body: dict = Body(...)):
    from .config import TilesConfig

    if body.get("style") not in (None, "text", "gauge"):
        raise HTTPException(400, "style must be text or gauge")
    try:
        t = TilesConfig.model_validate(S.cfg.tiles.model_dump() | {k: v for k, v in body.items() if v is not None})
    except Exception as err:  # noqa: BLE001
        raise HTTPException(400, str(err)) from err
    if not 0 <= t.battery_kwh <= 2000 or not 0 <= t.battery_reserve <= 95:
        raise HTTPException(400, "Battery size must be 0-2000 kWh and the reserve 0-95 %.")
    if not 30 <= t.grid_amps <= 2000 or t.grid_volts not in (120, 208, 220, 230, 240, 277, 400, 480):
        raise HTTPException(400, "Check the service size: 30-2000 A at a standard voltage such as 240 V.")
    await _save_part(tiles=t)
    return _scales()



# ---------------------------------------------------------------------- charge limits
CHARGE_REGS = {21: 1, 64: 4, 101: 1, 120: 1, 227: 1}


def _w(a, v):
    return round(a * v) if a and v else None


@app.get("/api/charge-limits")
async def charge_limits():
    """Why is the battery charging at this rate? Every limit we can see, per inverter."""
    out = []
    for d in S.mgr.inverters():
        if not d.snapshot:
            continue
        b = d.snapshot.get("battery") or {}
        p = d.snapshot.get("props") or {}
        v = b.get("voltage") or p.get("battery_voltage") or 51.2
        charging = b.get("charge_power") if b.get("charge_power") is not None else p.get("battery_charge_power")
        regs: dict[int, int] = {}
        err = ""
        for start, n in CHARGE_REGS.items():
            try:
                regs.update(await S.mgr.read_holding(d, start, n))
            except Exception as e:  # noqa: BLE001
                err = str(e)
        temps = [x for x in (b.get("min_cell_temperature"), b.get("temperature")) if isinstance(x, (int, float))]
        lim = []
        bms_a = b.get("bms_charge_current_limit")
        if bms_a is not None:
            lim.append({"what": "Battery BMS charge current limit", "amps": bms_a, "watts": _w(bms_a, v),
                        "note": "set by the batteries (temperature, state of charge, number of packs)"})
        if 101 in regs:
            lim.append({"what": "Inverter charge current (reg 101)", "amps": regs[101], "watts": _w(regs[101], v),
                        "note": "Settings: Charge current"})
        if 64 in regs:
            lim.append({"what": "Charge power % (reg 64)", "percent": regs[64],
                        "note": "Settings: Charge power percent; below 100 limits charging"})
        if 66 in regs:
            lim.append({"what": "AC charge power (reg 66)", "watts": regs[66] * 100,
                        "note": "only while AC (grid) charge is on", "ac_charge_on": bool(regs.get(21, 0) & 0x80)})
        if 227 in regs:
            lim.append({"what": "System charge SOC limit (reg 227)", "percent": regs[227]})
        # the limit that matches what the battery is doing now
        binding = None
        if charging and charging > 500:
            near = [x for x in lim if x.get("watts") and abs(x["watts"] - charging) <= max(400, 0.1 * charging)
                    and not (x["what"].startswith("AC") and not x.get("ac_charge_on"))]
            if near:
                binding = min(near, key=lambda x: abs(x["watts"] - charging))["what"]
        hints = []
        if temps and min(temps) < 15:
            hints.append(f"The BMS reports {min(temps):.0f}°C. Lithium batteries cut their charge current when cold; "
                         "if that doesn't match the battery's own app or display, the reading may be off.")
        soc = b.get("soc") or p.get("battery_soc")
        if soc is not None and regs.get(227) and soc >= regs[227] - 1:
            hints.append("The battery is at the system charge SOC limit.")
        elif soc is not None and soc >= 90:
            hints.append(f"At {soc}% the BMS tapers charging as the battery fills.")
        if b.get("allow_charge") is False and not (charging and charging > 200):
            hints.append("The BMS is currently not allowing charge.")
        if regs.get(64) is not None and regs[64] < 100:
            hints.append(f"Charge power percent is {regs[64]}%.")
        out.append({"id": d.cfg.id, "name": d.cfg.name, "charging_w": charging, "voltage": v, "soc": soc,
                    "cell_temp_min": min(temps) if temps else None, "battery_count": b.get("battery_count"),
                    "temp": b.get("temperature"), "cell_temp_lo": b.get("min_cell_temperature"),
                    "cell_temp_hi": b.get("max_cell_temperature"), "max_ah": b.get("max_capacity"),
                    "limits": lim, "binding": binding, "hints": hints, "error": err,
                    "packs": [{"serial": x.get("serial_number"), "limit_a": x.get("charge_current_limit"),
                               "temp_min": x.get("min_cell_temperature"), "soc": x.get("soc")}
                              for x in (b.get("batteries") or []) if isinstance(x, dict)]})
    holds = []
    for dev_id, bo in S.mgr.boost.items():
        dv = S.mgr.devs.get(dev_id)
        holds.append({"device": dv.cfg.name if dv else dev_id, "what": f"AC charge boost {bo.get('power_kw')} kW to {bo.get('soc')}%",
                      "owners": bo.get("owners", [])})
    for key, o in S.mgr.overrides.items():
        dev_id, reg = key.rsplit(":", 1)
        dv = S.mgr.devs.get(dev_id)
        holds.append({"device": dv.cfg.name if dv else dev_id, "what": f"reg {reg}: original {o['orig']}",
                      "owners": [f"{k} ({v})" for k, v in o["owners"].items()] or ["restore pending"]})
    return {"inverters": out, "holds": holds, "storm": {"active": S.storm.state.get("active"),
            "charging": S.storm.state.get("charging"), "solar_first": bool((S.metrics or {}).get("storm_solar_first"))}}


@app.post("/api/holds/release")
async def holds_release():
    """Put back everything the app is holding: boosts and register overrides, for every owner."""
    _require_pro()
    done, errs = 0, []
    for dev_id in list(S.mgr.boost):
        d = S.mgr.devs.get(dev_id)
        if d and d.obj:
            try:
                await S.mgr.boost_stop(d)
                done += 1
            except Exception as e:  # noqa: BLE001
                errs.append(f"{d.cfg.name}: {e}")
    for key, o in list(S.mgr.overrides.items()):
        for owner in list(o["owners"]):
            try:
                await S.mgr.release(owner)
                done += 1
            except Exception as e:  # noqa: BLE001
                errs.append(f"{key}: {e}")
    await S.mgr.retry_releases()
    _LOGGER.warning("all app holds released by user (%d, errors: %s)", done, errs)
    return {"ok": not errs, "released": done, "errors": errs}

@app.get("/api/state")
async def state():
    return {
        "system": S.mgr.system(),
        "scales": _scales(),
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
    res = await _guard(S.mgr.user_write(d, int(body["addr"]), int(body["value"])))
    return {"ok": True, "readback": {res["addr"]: res["readback"]}, "held_by": res.get("held_by"),
            "applied": res.get("applied")}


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
    c.pop("github_auth", None)
    c.pop("auth", None)  # managed under /api/auth/settings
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
    body["github_auth"] = cur["github_auth"]
    body["auth"] = cur["auth"]
    body["web_password"] = ""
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
                       "needs_signin": bool(gh.get("needs_signin")), "last_ok": gh.get("last_ok"),
                       "grace_days": ghs.OFFLINE_GRACE_DAYS,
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
    await _save_part(github_token=r["token"], github_auth=r.get("auth") or {}, github_entitlement=rec)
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
    await _save_part(github_token="", github_auth={}, github_entitlement={})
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
    from .storm import in_peak

    peak, until = in_peak(S.cfg.storm.peak_periods)
    plan = S.storm.charge_plan()
    return {"state": S.storm.state, "config": S.cfg.storm.model_dump(), "events": ALL_EVENTS,
            "peak_now": peak, "peak_until": until.strftime("%H:%M") if until else None,
            "charge_plan": {"charge": plan[0], "note": plan[1]},
            "solar_first_now": S.storm.solar_first_now((S.metrics or {}).get("soc"))}


@app.put("/api/storm")
async def put_storm(body: dict = Body(...)):
    cur = S.cfg.storm.model_dump()
    if body.get("zip_code", cur["zip_code"]) != cur["zip_code"] and body.get("lat") == cur["lat"]:
        body["lat"] = body["lon"] = None  # re-geocode a new ZIP
    if "peak_periods" in body:
        from .storm import _minutes

        clean = []
        for p in body["peak_periods"] or []:
            try:
                start, end = _minutes(p.get("start", "")), _minutes(p.get("end", ""))
            except (ValueError, AttributeError):
                raise HTTPException(400, "Peak hours need a start and end time like 16:00.") from None
            days = sorted({int(d) for d in p.get("days") or [] if str(d).isdigit() and 0 <= int(d) <= 6})
            if start == end or not days:
                raise HTTPException(400, "Each peak period needs at least one day and different start and end times.")
            clean.append({"days": days, "start": f"{start // 60:02d}:{start % 60:02d}", "end": f"{end // 60:02d}:{end % 60:02d}"})
        body["peak_periods"] = clean
    if body.get("solar_first") not in (None, "off", "peak", "always"):
        raise HTTPException(400, "solar_first must be off, peak or always")
    if body.get("offpeak_only") and not body.get("peak_periods", cur["peak_periods"]):
        raise HTTPException(400, "Add your peak hours before turning on off-peak charging.")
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
            "token": S.cfg.api_token, "auth_required": S.users.active and not AUTH_BYPASS}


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


def _dashboard_layout(items: list) -> list:
    """Upgrade layouts saved before everything on the Overview could be arranged: those held only
    charts, so put the standard tiles, diagram and cards in front of them."""
    from .config import BLOCK_TYPES, DEFAULT_TOP

    items = [dict(i) for i in items if isinstance(i, dict) and i.get("type")]
    if S.cfg.dashboard_v < 2 and not any(i["type"] in BLOCK_TYPES for i in items):
        for i in items:  # old "wide" flag becomes a size
            if "size" not in i and "wide" in i:
                i["size"] = "full" if i.pop("wide") else "half"
        items = [dict(d) for d in DEFAULT_TOP] + items
    return items


@app.get("/api/dashboard")
async def dashboard():
    return _dashboard_layout(S.cfg.dashboard)


@app.put("/api/dashboard")
async def put_dashboard(body: list = Body(...)):
    from .config import BLOCK_TYPES, CHART_TYPES

    clean, seen = [], set()
    for i in body[:60]:
        if not isinstance(i, dict) or i.get("type") not in BLOCK_TYPES | CHART_TYPES:
            raise HTTPException(400, f"Unknown item: {i!r:.60}")
        if i["type"] in BLOCK_TYPES:
            if i["type"] in seen:
                continue  # tiles and panels appear once
            seen.add(i["type"])
        item = {"type": i["type"]}
        if i.get("size") in ("third", "half", "two-thirds", "full"):
            item["size"] = i["size"]
        if i.get("tall"):
            item["tall"] = True
        for k, lo, hi in (("hours", 1, 8760), ("days", 1, 365)):
            if isinstance(i.get(k), int) and lo <= i[k] <= hi:
                item[k] = i[k]
        if isinstance(i.get("title"), str) and i["title"].strip():
            item["title"] = i["title"].strip()[:60]
        clean.append(item)
    await _save_part(dashboard=clean, dashboard_v=2)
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
async def index(request: Request):
    from fastapi.responses import HTMLResponse

    if not _who(request)[1]:  # keep the #/page part of the URL through the login
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width"><script>'
                            'location.replace("/login?next="+encodeURIComponent(location.pathname+location.search+location.hash))'
                            '</script><noscript><meta http-equiv="refresh" content="0;url=/login"></noscript>',
                            headers={"Cache-Control": "no-store"})
    html = _versioned((STATIC / "index.html").read_text())
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
