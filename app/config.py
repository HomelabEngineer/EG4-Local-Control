"""Persistent configuration stored in $DATA_DIR/config.json."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_PATH = DATA_DIR / "config.json"


class DeviceConfig(BaseModel):
    id: str = Field(default_factory=lambda: secrets.token_hex(4))
    name: str = ""
    # auto = read register 19 and decide inverter vs GridBOSS
    kind: Literal["auto", "inverter", "gridboss"] = "auto"
    # dongle = stock EG4 WiFi/Ethernet dongle (TCP 8000, TLS-PSK auto-detected for ENC firmware)
    # modbus = RS485-to-Ethernet gateway (Modbus TCP, e.g. Waveshare)
    # serial = USB-RS485 adapter passed into the container
    transport: Literal["dongle", "modbus", "serial"] = "dongle"
    host: str = ""
    port: int | None = None
    unit_id: int = 1
    serial: str = ""  # inverter / GridBOSS serial number (10 digits)
    dongle_serial: str = ""  # datalog serial (BA/BC/DJ...)
    serial_port: str = ""  # /dev/ttyUSB0 for serial transport
    baudrate: int = 19200
    enabled: bool = True


class CloudConfig(BaseModel):
    enabled: bool = False
    username: str = ""
    password: str = ""
    base_url: str = "https://monitor.eg4electronics.com"


class MqttConfig(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    # Topic layout: <prefix>/total/pv_power/state, <prefix>/inverter_1/... (see mqtt_pub.py)
    prefix: str = "eg4local"
    allow_commands: bool = False  # accept <prefix>/command JSON (same body as /api/group)
    retain: bool = False


class EvccConfig(BaseModel):
    # Excess-solar probe: fake a little export to evcc when the battery is (nearly) full,
    # so evcc ramps the EV up and discovers PV that the inverter is currently curtailing.
    probe_enabled: bool = False
    probe_min_soc: int = 95
    probe_offset_w: int = 600
    probe_min_pv_w: int = 500
    import_tolerance_w: int = 150
    discharge_tolerance_w: int = 200
    cooldown_s: int = 120
    # batterymode 3 (charge) from evcc
    charge_power_kw: float = 10.0
    charge_soc: int = 100


class NotifyChannel(BaseModel):
    id: str = Field(default_factory=lambda: secrets.token_hex(4))
    name: str = ""
    type: Literal["webhook", "smtp", "gotify"] = "webhook"
    enabled: bool = True
    min_level: Literal["info", "warning", "critical"] = "info"
    # webhook
    url: str = ""
    method: str = "POST"
    headers: dict[str, str] = {}
    body_template: str = ""  # blank = default JSON
    # smtp
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_to: str = ""  # comma separated
    # gotify
    gotify_url: str = ""
    gotify_token: str = ""
    gotify_priority: int = 5


class StormConfig(BaseModel):
    enabled: bool = False
    zip_code: str = ""
    lat: float | None = None
    lon: float | None = None
    events: list[str] = [
        "Tornado Watch", "Tornado Warning", "Severe Thunderstorm Watch", "Severe Thunderstorm Warning",
        "Hurricane Watch", "Hurricane Warning", "Tropical Storm Watch", "Tropical Storm Warning",
        "Winter Storm Warning", "Ice Storm Warning", "Blizzard Warning", "High Wind Warning",
        "Extreme Wind Warning",
    ]
    lookahead_hours: int = 12  # alert onset within this window counts
    forecast_thunder_pct: int = 0  # 0 = off; else trigger on hourly forecast thunderstorm chance >= %
    reserve_soc: int = 80  # on-grid discharge cut-off while storm mode is active
    precharge: bool = True
    precharge_power_kw: float = 10.0
    precharge_soc: int = 100
    # time-of-use: only grid-charge outside the utility's peak hours (local time)
    offpeak_only: bool = False
    peak_periods: list[dict] = [{"days": [0, 1, 2, 3, 4], "start": "16:00", "end": "21:00"}]  # 0 = Monday
    peak_urgent_hours: float = 2.0  # charge during peak anyway when the storm is due within this (0 = never)
    # keep solar for the battery: evcc is sent no excess and can't grid-charge, until the target SOC
    solar_first: str = "off"  # off | peak (during peak hours) | always (whenever Storm Mode is on)
    hold_hours: float = 2.0  # stay active this long after the last alert ends
    notify: bool = True
    check_minutes: int = 10


class SolarArray(BaseModel):
    name: str = "Array 1"
    kwp: float = 0.0  # DC size in kW
    tilt: float = 25.0  # degrees from horizontal
    azimuth: float = 180.0  # compass degrees: 90 east, 180 south, 270 west


class SolarConfig(BaseModel):
    enabled: bool = False
    zip_code: str = ""  # blank = use the Storm Mode ZIP
    lat: float | None = None
    lon: float | None = None
    arrays: list[SolarArray] = [SolarArray()]
    performance_ratio: float = 0.82  # wiring, inverter, soiling, mismatch losses
    ac_limit_kw: float = 0.0  # clip to inverter limit (0 = none)
    auto_calibrate: bool = True


class TilesConfig(BaseModel):
    style: str = "text"  # overview top tiles: "text" or "gauge" (each browser can override)
    grid_amps: int = 200  # main service size; 200 A at 240 V = 48 kW
    grid_volts: int = 240
    generator_kw: float = 0.0  # generator rating (0 = not set)
    battery_kwh: float = 0.0  # usable battery size (0 = from the BMS: Ah x 51.2 V)
    battery_reserve: int = 20  # SOC where discharging stops, for "time left" estimates


# Everything on the Overview, in order. Tiles sit side by side; other items have a width
# (third / half / two-thirds / full) and can be "tall" (two rows high).
DEFAULT_TOP = [
    {"type": "tile_soc"}, {"type": "tile_solar"}, {"type": "tile_battery"}, {"type": "tile_grid"},
    {"type": "tile_load"}, {"type": "tile_generator"},
    {"type": "flow", "size": "half", "tall": True},
    {"type": "devices", "size": "half"},
    {"type": "ports", "size": "half"},
    {"type": "actions", "size": "full"},
]
DEFAULT_CHARTS = [
    {"type": "forecast", "size": "full"},
    {"type": "power", "hours": 24, "size": "full"},
    {"type": "battery", "hours": 24, "size": "half"},
    {"type": "soc", "hours": 48, "size": "half"},
]
DEFAULT_DASHBOARD = DEFAULT_TOP + DEFAULT_CHARTS
BLOCK_TYPES = {d["type"] for d in DEFAULT_TOP}
CHART_TYPES = {"forecast", "power", "battery", "soc", "pv", "grid", "load", "daily"}


class OIDCConfig(BaseModel):
    enabled: bool = False
    name: str = "Authentik"  # shown on the button: "Sign in with <name>"
    issuer: str = ""  # e.g. https://auth.example.com/application/o/eg4-local/
    client_id: str = ""
    client_secret: str = ""
    scopes: str = "openid profile email"
    base_url: str = ""  # public URL of this app if behind a proxy; empty = from the request
    auto_create: bool = True  # create a user on first SSO sign-in
    link_by_email: bool = False  # attach SSO to an existing user with the same verified e-mail
    default_role: str = "viewer"  # role for users not in a mapped group ("none" = refuse them)
    groups_claim: str = "groups"
    admin_groups: list[str] = []
    operator_groups: list[str] = []
    viewer_groups: list[str] = []
    sync_role: bool = True  # update the role from groups at every sign-in
    auto_redirect: bool = False  # login page goes straight to SSO
    single_logout: bool = False  # signing out here also ends the provider session


class AuthConfig(BaseModel):
    local_login: bool = True  # allow username + password sign-in
    session_days: int = 30
    api_token_role: str = "operator"  # role granted to the API token (evcc, scripts)
    mfa_policy: str = "off"  # two-factor for local sign-ins: off | admins | all
    mfa_sso: bool = False  # also ask for two-factor after SSO (leave off when the provider does it)
    oidc: OIDCConfig = OIDCConfig()


class AppConfig(BaseModel):
    devices: list[DeviceConfig] = []
    cloud: CloudConfig = CloudConfig()
    mqtt: MqttConfig = MqttConfig()
    evcc: EvccConfig = EvccConfig()
    notify: list[NotifyChannel] = []
    automations: list[dict] = []
    storm: StormConfig = StormConfig()
    solar: SolarConfig = SolarConfig()
    dashboard: list[dict] = DEFAULT_DASHBOARD
    dashboard_v: int = 1  # 2 = saved by a version where everything on the Overview can be arranged
    tiles: TilesConfig = TilesConfig()
    license_key: str = ""  # supporter license (Setup → License)
    github_token: str = ""  # "Sign in with GitHub" sponsor unlock (read:user)
    github_entitlement: dict = {}  # cached result of the last sponsorship check
    github_auth: dict = {}  # refresh token + expiry for expiring GitHub tokens
    api_token: str = ""  # Bearer token for evcc / scripts when a web password is set
    poll_interval: int = 10
    web_password: str = ""  # legacy shared password; migrated to an "admin" user on start
    auth: AuthConfig = AuthConfig()
    secret: str = Field(default_factory=lambda: secrets.token_hex(16))
    simulator: bool = False
    history_days: int = 3650  # imported history is kept as long as this


def load_config() -> AppConfig:
    if CONFIG_PATH.exists():
        cfg = AppConfig.model_validate_json(CONFIG_PATH.read_text())
    else:
        cfg = AppConfig()
    # Environment overrides (handy for docker-compose)
    if os.environ.get("WEB_PASSWORD") and not cfg.web_password:
        cfg.web_password = os.environ["WEB_PASSWORD"]
    if os.environ.get("SIMULATOR", "").lower() in ("1", "true", "yes"):
        cfg.simulator = True
    return cfg


def save_config(cfg: AppConfig) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg.model_dump(), indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)
