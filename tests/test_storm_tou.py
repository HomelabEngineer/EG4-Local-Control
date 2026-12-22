"""Storm Mode time-of-use: pause the grid pre-charge in peak hours, keep solar for the battery."""
import asyncio
import datetime as dt
import os
import tempfile
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import main as M  # noqa: E402
from app.config import StormConfig  # noqa: E402
from app.evcc import evcc_values  # noqa: E402
from app.storm import Storm, in_peak  # noqa: E402

WEEKDAY_PEAK = [{"days": [0, 1, 2, 3, 4], "start": "16:00", "end": "21:00"}]
MON = dt.datetime(2026, 12, 21)  # a Monday


def at(day, hh, mm=0):
    return MON + dt.timedelta(days=day, hours=hh, minutes=mm)


def test_in_peak():
    assert in_peak(WEEKDAY_PEAK, at(0, 17)) == (True, at(0, 21))
    assert in_peak(WEEKDAY_PEAK, at(0, 16))[0] and not in_peak(WEEKDAY_PEAK, at(0, 21))[0]  # start in, end out
    assert not in_peak(WEEKDAY_PEAK, at(0, 15, 59))[0]
    assert not in_peak(WEEKDAY_PEAK, at(5, 17))[0]  # Saturday
    night = [{"days": [4], "start": "22:00", "end": "06:00"}]  # Friday night into Saturday
    assert in_peak(night, at(4, 23)) == (True, at(5, 6))
    assert in_peak(night, at(5, 3)) == (True, at(5, 6))  # carried over from Friday
    assert not in_peak(night, at(3, 23))[0] and not in_peak(night, at(6, 3))[0]
    assert not in_peak([{"days": [0], "start": "bad", "end": "x"}], at(0, 17))[0]


def make_storm(**cfg):
    calls = []

    async def apply(active, sc):
        calls.append(("reserve", active))

    async def charge(on, sc):
        calls.append(("charge", on))

    async def notify(*a):
        calls.append(("notify", a[0]))

    s = Storm(apply, notify, charge)
    s.state.update(active=False, charging=False, onset=None, manual=None)
    s.configure(StormConfig(**({"enabled": False, "precharge": True, "offpeak_only": True,
                                "peak_periods": WEEKDAY_PEAK} | cfg)))
    return s, calls


def test_charge_plan_and_urgency():
    s, _ = make_storm()
    assert s.charge_plan(at(0, 12)) == (True, "charging from the grid (off-peak)")
    ok, note = s.charge_plan(at(0, 17))
    assert not ok and "paused for peak hours until 9:00 PM" == note
    # storm due within the urgent window: charge during peak anyway
    s.state["onset"] = at(0, 18).timestamp()
    ok, note = s.charge_plan(at(0, 17))
    assert ok and "due in 60 min" in note
    s.state["onset"] = at(0, 20).timestamp()  # 3 h away, window is 2 h
    assert not s.charge_plan(at(0, 17))[0]
    s.cfg.peak_urgent_hours = 0  # never during peak
    s.state["onset"] = at(0, 16).timestamp()
    assert not s.charge_plan(at(0, 17))[0]
    s.cfg.offpeak_only = False
    assert s.charge_plan(at(0, 17)) == (True, "charging from the grid")
    s.cfg.precharge = False
    assert not s.charge_plan(at(0, 17))[0]


def test_pause_and_resume_around_peak(monkeypatch):
    s, calls = make_storm()
    clock = {"now": at(0, 15, 50)}
    import app.storm as storm_mod

    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    monkeypatch.setattr(storm_mod.dt, "datetime", FakeDT)

    async def run():
        await s._set(True, "Tornado Watch")  # off-peak: reserve + charge
        assert calls[:2] == [("reserve", True), ("charge", True)]
        clock["now"] = at(0, 16, 1)  # peak starts
        s._tou_next = 0
        await s.tou_tick()
        assert calls[-1] == ("charge", False) and "until 9:00 PM" in s.state["charge_note"]
        n = len(calls)
        s._tou_next = 0
        await s.tou_tick()  # still peak: nothing new
        assert len(calls) == n
        clock["now"] = at(0, 21, 0)  # peak over
        s._tou_next = 0
        await s.tou_tick()
        assert calls[-1] == ("charge", True)
        await s._set(False, "alerts ended")
        assert ("charge", False) in calls[-3:] and ("reserve", False) in calls[-3:]

    asyncio.run(run())

    # starting inside peak: the reserve goes up, the charge waits, and the alert says so
    s2, calls2 = make_storm(notify=True)
    clock["now"] = at(1, 17)
    asyncio.run(s2._set(True, "Severe Thunderstorm Warning"))
    assert ("reserve", True) in calls2 and ("charge", False) in calls2 and ("charge", True) not in calls2


def test_solar_first_and_evcc_values(monkeypatch):
    s, _ = make_storm(solar_first="peak")
    import app.storm as storm_mod

    class FakeDT(dt.datetime):
        now_val = at(0, 17)

        @classmethod
        def now(cls, tz=None):
            return cls.now_val

    monkeypatch.setattr(storm_mod.dt, "datetime", FakeDT)
    assert not s.solar_first_now(50)  # storm not active
    s.state["active"] = True
    assert s.solar_first_now(50)
    assert not s.solar_first_now(100)  # target reached: excess may go to evcc again
    FakeDT.now_val = at(0, 12)
    assert not s.solar_first_now(50)  # "peak" setting: only in peak hours
    s.cfg.solar_first = "always"
    assert s.solar_first_now(50)
    s.cfg.solar_first = "off"
    assert not s.solar_first_now(50)

    m = {"grid": -1500, "battery": 4000, "pv": 8000, "load": 2500, "soc": 60}
    normal = evcc_values(m, 300)
    assert normal["grid_power"] == -1800 and normal["battery_power"] == -4000
    held = evcc_values(m, 300, solar_first_headroom=8000)
    assert held["grid_power"] == 8000  # export hidden; the battery's spare room shows as import
    assert held["battery_power"] == 0 and held["probe_offset"] == 0 and held["solar_first"]
    assert held["grid_power_real"] == -1500
    dis = evcc_values({"grid": 200, "battery": -3000}, 0, solar_first_headroom=0)
    assert dis["battery_power"] == 3000 and dis["grid_power"] == 200


def test_evcc_grid_charge_paused():
    from app.evcc import BatteryMode

    events = []

    class Mgr:
        def inverters(self):
            class D:
                obj = object()
            return [D()]

        async def boost_start(self, d, kw, soc, mins, owner):
            events.append(("start", owner))

        async def boost_stop(self, d, owner):
            events.append(("stop", owner))

        async def release(self, owner, d):
            pass

    bm = BatteryMode(Mgr())
    bm.mode = 1

    async def run():
        await bm.suspend(True)
        await bm.set(3)  # evcc asks to grid-charge while Storm Mode holds solar for the battery
        assert ("start", "evcc") not in events and bm.mode == 3
        await bm.suspend(False)  # storm window over: evcc's request goes ahead
        assert events[-1] == ("start", "evcc")
        await bm.suspend(True)
        assert events[-1] == ("stop", "evcc")

    asyncio.run(run())


def test_api_validation(monkeypatch):
    monkeypatch.setattr(M, "_pro", lambda: True)  # Storm Mode is a supporter feature
    with TestClient(M.app) as c:
        old = M.S.cfg.storm
        try:
            r = c.put("/api/storm", json={"peak_periods": [{"days": [0, 1, 2, 3, 4], "start": "4:00", "end": "9:30"}],
                                          "offpeak_only": True, "solar_first": "peak"})
            assert r.status_code == 200, r.text
            d = c.get("/api/storm").json()
            assert d["config"]["peak_periods"] == [{"days": [0, 1, 2, 3, 4], "start": "04:00", "end": "09:30"}]
            assert "charge_plan" in d and "peak_now" in d and "solar_first_now" in d
            assert c.put("/api/storm", json={"peak_periods": [{"days": [], "start": "16:00", "end": "21:00"}]}).status_code == 400
            assert c.put("/api/storm", json={"peak_periods": [{"days": [1], "start": "16:00", "end": "16:00"}]}).status_code == 400
            assert c.put("/api/storm", json={"peak_periods": [{"days": [1], "start": "25:00", "end": "26:00"}]}).status_code == 400
            assert c.put("/api/storm", json={"solar_first": "sometimes"}).status_code == 400
            assert c.put("/api/storm", json={"peak_periods": [], "offpeak_only": True}).status_code == 400
        finally:
            M.S.cfg.storm = old
            M.save_config(M.S.cfg)


def test_charge_limits_and_release(monkeypatch):
    monkeypatch.setattr(M, "_pro", lambda: True)
    with TestClient(M.app) as c:
        for _ in range(40):
            if M.S.mgr.inverters() and all(d.snapshot for d in M.S.mgr.inverters()):
                break
            time.sleep(0.25)
        d = M.S.mgr.inverters()[0]
        c.portal.call(lambda: M.S.mgr.boost_start(d, 5, 90, 0, owner="storm"))
        c.portal.call(lambda: M.S.mgr.override("storm", d, 105, 80))
        r = c.get("/api/charge-limits").json()
        inv = r["inverters"][0]
        whats = {x["what"] for x in inv["limits"]}
        assert "Battery BMS charge current limit" in whats and "Inverter charge current (reg 101)" in whats
        assert len(r["holds"]) == 2
        x = c.post("/api/holds/release").json()
        assert x["ok"] and x["released"] == 2
        assert c.get("/api/charge-limits").json()["holds"] == []
        assert not M.S.mgr.boost and not M.S.mgr.overrides
