"""Storm Mode's reserve must survive automations, Settings changes and outside writes."""
import os
import tempfile
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import main as M  # noqa: E402


def reg(c, d, r):
    return c.portal.call(lambda: M.S.mgr.read_holding(d, r, 1))[r]


def test_automation_cannot_undercut_storm_reserve(monkeypatch):
    monkeypatch.setattr(M, "_pro", lambda: True)
    with TestClient(M.app) as c:
        for _ in range(40):
            if M.S.mgr.inverters() and all(d.obj for d in M.S.mgr.inverters()):
                break
            time.sleep(0.25)
        d = M.S.mgr.inverters()[0]
        mgr = M.S.mgr
        c.portal.call(lambda: mgr.write_raw(d, {105: 20}))
        c.portal.call(lambda: mgr.override("storm", d, 105, 80))
        assert reg(c, d, 105) == 80

        # the 7 AM automation sets the cut-off to 10%, the same way the Settings page does
        res = c.portal.call(lambda: M._set(d, {"type": "value", "addr": 105, "value": 10}))
        assert res["held_by"] == ["storm"] and res["applied"] == 80 and res["after_hold"] == 10
        assert reg(c, d, 105) == 80
        # a higher value than the hold still goes through
        c.portal.call(lambda: M._set(d, {"type": "value", "addr": 105, "value": 90}))
        assert reg(c, d, 105) == 90
        c.portal.call(lambda: M._set(d, {"type": "value", "addr": 105, "value": 10}))

        # something outside the app (EG4 app, cloud) writes 15%: put back within a minute
        c.portal.call(lambda: mgr.write_raw(d, {105: 15}))
        fixed = c.portal.call(mgr.enforce_overrides)
        assert fixed and reg(c, d, 105) == 80

        # storm ends: the latest outside/automation value is what comes back
        c.portal.call(lambda: mgr.release("storm", d))
        assert reg(c, d, 105) == 15


def test_storm_reapplies_missing_hold(monkeypatch):
    monkeypatch.setattr(M, "_pro", lambda: True)
    with TestClient(M.app) as c:
        for _ in range(40):
            if M.S.mgr.inverters() and all(d.obj for d in M.S.mgr.inverters()):
                break
            time.sleep(0.25)
        st = M.S.storm.state.copy()
        try:
            M.S.storm.state["active"] = True
            M.S.storm.cfg.reserve_soc = 75
            c.post("/api/holds/release")
            c.portal.call(M._storm_ensure)
            for d in M.S.mgr.inverters():
                assert reg(c, d, 105) == 75
        finally:
            M.S.storm.state.update(st)
            c.portal.call(lambda: M.S.mgr.release("storm"))
