"""Overview layout: old chart-only layouts are upgraded, everything can be arranged, input is checked."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import main as M  # noqa: E402
from app.config import DEFAULT_DASHBOARD  # noqa: E402


def test_layout_upgrade_and_arrange():
    (M.DATA_DIR / "users.json").unlink(missing_ok=True)
    with TestClient(M.app) as c:
        old = M.S.cfg.dashboard
        try:
            # a layout saved by an older version: charts only, with the old "wide" flag
            M.S.cfg.dashboard = [{"type": "power", "hours": 24, "wide": True}, {"type": "soc", "hours": 48}]
            M.S.cfg.dashboard_v = 1
            got = c.get("/api/dashboard").json()
            types = [i["type"] for i in got]
            assert types[:6] == ["tile_soc", "tile_solar", "tile_battery", "tile_grid", "tile_load", "tile_generator"]
            assert types[-2:] == ["power", "soc"] and got[-2]["size"] == "full"

            # anything can go anywhere: a chart before the tiles, the diagram last
            mine = [{"type": "forecast", "size": "full"}, {"type": "tile_soc"}, {"type": "power", "hours": 12, "size": "third", "tall": True},
                    {"type": "tile_grid"}, {"type": "flow", "size": "two-thirds"}]
            assert c.put("/api/dashboard", json=mine).status_code == 200
            got = c.get("/api/dashboard").json()
            assert [i["type"] for i in got] == ["forecast", "tile_soc", "power", "tile_grid", "flow"]
            assert got[2] == {"type": "power", "size": "third", "tall": True, "hours": 12}

            # tiles and panels appear once; unknown items are refused
            assert c.put("/api/dashboard", json=[{"type": "tile_soc"}, {"type": "tile_soc"}]).status_code == 200
            assert [i["type"] for i in c.get("/api/dashboard").json()] == ["tile_soc"]
            assert c.put("/api/dashboard", json=[{"type": "<script>"}]).status_code == 400
            assert c.put("/api/dashboard", json=[{"type": "power", "size": "huge", "hours": 99999}]).status_code == 200
            assert c.get("/api/dashboard").json() == [{"type": "power"}]
        finally:
            M.S.cfg.dashboard = old or DEFAULT_DASHBOARD
            M.S.cfg.dashboard_v = 1
            M.save_config(M.S.cfg)


def test_soc_limits_come_from_inverters():
    with TestClient(M.app) as c:
        import time

        for _ in range(40):
            if all(d.status == "online" for d in M.S.mgr.inverters()) and M.S.mgr.inverters():
                break
            time.sleep(0.5)
        for _ in range(40):
            sc = c.get("/api/state").json()["scales"]
            if sc["battery_reserve_source"] == "inverter":
                break
            time.sleep(0.5)
        assert sc["battery_reserve_source"] == "inverter"
        assert sc["soc_limits"] == {"ongrid_cutoff": 20, "offgrid_cutoff": 15, "charge_limit": 100}
        assert sc["battery_reserve"] == 20 and sc["battery_full"] == 100
