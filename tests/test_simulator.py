"""End-to-end smoke test against the built-in simulator: python -m pytest tests/"""
import asyncio
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["SIMULATOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import licensing  # noqa: E402
from app.main import app  # noqa: E402


def _test_key() -> str:
    """Sign a key with a throw-away keypair and make the app trust it."""
    import base64
    import json
    import time

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    k = Ed25519PrivateKey.generate()
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    licensing.PUBLIC_KEY = b64(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    body = b64(json.dumps({"v": 1, "sub": "tester", "tier": "supporter", "iat": int(time.time()), "exp": None,
                           "kid": "t"}).encode())
    return licensing.PREFIX + body + "." + b64(k.sign(body.encode()))


KEY = _test_key()


def _unlock(c) -> None:
    assert c.post("/api/devices/sim1/set", json={"type": "value", "addr": 66, "value": 7.5}).status_code == 402
    assert c.put("/api/license", json={"key": KEY}).json()["pro"]


def test_end_to_end():
    with TestClient(app) as c:
        for _ in range(40):
            s = c.get("/api/state").json()
            if s["system"]["online"] == 3:
                break
            asyncio.run(asyncio.sleep(0.5))
        assert s["system"]["online"] == 3
        assert s["system"]["has_gridboss"]
        sy = s["system"]
        # with a GridBOSS, home load = PV - battery charge + grid import + generator (energy balance)
        assert abs(sy["load"] - max(0, sy["pv"] - sy["battery"] + sy["grid"] + sy["generator"])) < 1
        _unlock(c)
        st = c.get("/api/devices/sim1/settings").json()["settings"]
        assert any(e["addr"] == 66 and e["unit"] == "kW" for e in st)
        r = c.post("/api/devices/sim1/set", json={"type": "value", "addr": 66, "value": 7.5}).json()
        assert r["result"]["readback"] == 75
        assert c.post("/api/devices/sim1/set", json={"type": "value", "addr": 66, "value": 50}).status_code == 400
        r = c.post("/api/group", json={"op": "action", "action": "boost_start", "power_kw": 9, "soc": 90, "minutes": 5}).json()
        assert r["ok"], r
        regs = c.get("/api/devices/sim2/registers?start=66&count=2").json()["values"]
        assert regs[0]["value"] == 90 and regs[1]["value"] == 90
        assert c.post("/api/group", json={"op": "action", "action": "boost_stop"}).json()["ok"]
        regs = c.get("/api/devices/sim2/registers?start=66&count=2").json()["values"]
        assert regs[0]["value"] == 120
        assert c.post("/api/devices/sim1/action", json={"action": "quick_charge_start", "minutes": 20}).json()["ok"]
        gb = c.get("/api/devices/sim3/settings").json()
        assert gb["ports"][0]["mode"] == 1
        assert c.post("/api/devices/sim3/set", json={"key": "PORT_MODE_4", "value": 2}).json()["ok"]
        # restart writes only reg 11 bit 7; GridBOSS can't be restarted; reconnect brings a device back
        assert c.post("/api/devices/sim1/action", json={"action": "reboot"}).json()["ok"]
        assert c.get("/api/devices/sim1/registers?start=11&count=1").json()["values"][0]["value"] == 128
        assert c.post("/api/devices/sim3/action", json={"action": "reboot"}).status_code == 400
        assert c.post("/api/devices/sim3/action", json={"action": "reconnect"}).json()["ok"]
        for _ in range(40):
            if c.get("/api/state").json()["system"]["online"] == 3:
                break
            asyncio.run(asyncio.sleep(0.5))
        assert c.get("/api/state").json()["system"]["online"] == 3


def test_automations_storm_evcc_import():
    import time as _t

    with TestClient(app) as c:
        for _ in range(40):
            if c.get("/api/state").json()["system"]["online"] == 3:
                break
            _t.sleep(0.5)
        c.put("/api/license", json={"key": KEY})
        rules = [{"id": "r1", "name": "outage", "trigger": "condition", "for_seconds": 0,
                  "conditions": [{"metric": "grid_down", "op": "==", "value": "true"}],
                  "actions": [{"type": "set", "target": "all", "kind": "value", "addr": 125, "value": 25}],
                  "clear_actions": [{"type": "set", "target": "all", "kind": "value", "addr": 125, "value": 15}]}]
        assert c.put("/api/automations", json=rules).json()["ok"]
        c.post("/api/sim/grid", json={"down": True})
        reg = lambda dev, a: c.get(f"/api/devices/{dev}/registers?start={a}&count=1").json()["values"][0]["value"]  # noqa: E731
        for _ in range(40):
            if reg("sim1", 125) == 25:
                break
            _t.sleep(0.5)
        assert reg("sim1", 125) == 25 and reg("sim2", 125) == 25
        c.post("/api/sim/grid", json={"down": False})
        for _ in range(40):
            if reg("sim1", 125) == 15:
                break
            _t.sleep(0.5)
        assert reg("sim1", 125) == 15
        # storm + evcc hold share reg 105: highest wins, original restored at the end
        orig = reg("sim1", 105)
        c.post("/api/storm/manual", json={"mode": "on"})
        assert reg("sim1", 105) == 80
        c.post("/api/evcc/batterymode/2")
        assert reg("sim1", 105) >= 80
        c.post("/api/evcc/batterymode/1")
        c.post("/api/storm/manual", json={"mode": "off"})
        assert reg("sim1", 105) == orig
        c.post("/api/storm/manual", json={"mode": "auto"})
        # history CSV import
        csv = "name,time,mean_combined\nPV power,1700000000,5000\nPV power,1700000060,5100\n"
        r = c.post("/api/import/csv", content=csv).json()
        assert r["ok"] and r["samples"] == 2


def test_free_mode_reads_work_writes_locked():
    with TestClient(app) as c:
        c.delete("/api/license")
        assert c.get("/api/state").json()["license"]["pro"] is False
        assert c.get("/api/history").status_code == 200
        assert c.get("/api/forecast").status_code == 200
        assert c.post("/api/group", json={"op": "action", "action": "refresh"}).status_code == 402
        assert c.put("/api/automations", json=[]).status_code == 402
        assert c.get("/api/evcc").status_code == 402
        bad = KEY[:-4] + "AAAA"
        assert c.put("/api/license", json={"key": bad}).status_code == 400


def test_github_sponsor_unlock(monkeypatch):
    from app import github_sponsor as ghs

    async def start():
        return {"device_code": "dc", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
                "interval": 5, "expires_in": 900}

    calls = {"n": 0}

    async def poll(code):
        calls["n"] += 1
        return {"pending": True} if calls["n"] == 1 else {"token": "gho_test"}

    async def spons(token):
        return {"login": "fan10", "monthly_usd": 10, "active_monthly": True, "one_time_usd": 0}

    monkeypatch.setattr(ghs, "CLIENT_ID", "Iv1.test")
    monkeypatch.setattr(ghs, "start_device_flow", start)
    monkeypatch.setattr(ghs, "poll_device_flow", poll)
    monkeypatch.setattr(ghs, "sponsorship", spons)
    with TestClient(app) as c:
        c.delete("/api/license")
        assert c.get("/api/license").json()["pro"] is False
        assert c.post("/api/license/github/start").json()["user_code"] == "ABCD-1234"
        assert c.post("/api/license/github/poll", json={"device_code": "dc"}).json().get("pending")
        r = c.post("/api/license/github/poll", json={"device_code": "dc"}).json()
        assert r["pro"] and r["github"]["kind"] == "monthly" and r["github"]["login"] == "fan10"
        assert "github_token" not in c.get("/api/config").json()
        assert c.post("/api/storm/manual", json={"mode": "auto"}).status_code == 200
        assert c.delete("/api/license/github").json()["pro"] is False
