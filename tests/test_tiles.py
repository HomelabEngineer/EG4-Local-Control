"""Overview gauge scales: grid service size, PV from the solar forecast, battery from BMS limits."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import main as M  # noqa: E402
from app.config import SolarArray, TilesConfig  # noqa: E402


def test_scales_and_tile_settings():
    (M.DATA_DIR / "users.json").unlink(missing_ok=True)
    with TestClient(M.app) as c:
        old_solar, old_tiles = M.S.cfg.solar.model_copy(deep=True), M.S.cfg.tiles
        try:
            M.S.cfg.tiles = TilesConfig()
            M.S.cfg.solar.arrays = [SolarArray(kwp=0)]
            sc = c.get("/api/state").json()["scales"]
            assert sc["grid"] == 48000 and sc["load"] == 48000  # 200 A x 240 V default
            assert sc["pv_source"] == "estimate" and sc["style"] == "text"
            assert sc["battery"] > 0

            # PV max follows the solar forecast arrays (capped by the AC limit)
            M.S.cfg.solar.arrays = [SolarArray(kwp=9.6), SolarArray(kwp=6.4)]
            sc = c.get("/api/state").json()["scales"]
            assert sc["pv"] == 16000 and sc["pv_source"] == "forecast"
            M.S.cfg.solar.ac_limit_kw = 12
            assert c.get("/api/state").json()["scales"]["pv"] == 12000

            # settings
            r = c.put("/api/tiles", json={"style": "gauge", "grid_amps": 400, "grid_volts": 240, "generator_kw": 22})
            assert r.status_code == 200, r.text
            sc = c.get("/api/state").json()["scales"]
            assert sc["style"] == "gauge" and sc["grid"] == 96000 and sc["generator"] == 22000
            # battery size: from the BMS (Ah x 51.2 V) unless entered
            import time

            for _ in range(40):  # wait for the simulated inverters' first battery reading
                sc = c.get("/api/state").json()["scales"]
                if sc["battery_kwh_bms"]:
                    break
                time.sleep(0.5)
            assert sc["battery_kwh_source"] == "bms" and sc["battery_kwh"] == sc["battery_kwh_bms"] > 0
            assert c.put("/api/tiles", json={"battery_kwh": 59.2, "battery_reserve": 10}).status_code == 200
            sc = c.get("/api/state").json()["scales"]
            assert sc["battery_kwh"] == 59.2 and sc["battery_kwh_source"] == "setting"
            # the inverter's own cut-off wins; the stored value is only a fallback while it can't be read
            saved = dict(M.S.soc_limits)
            M.S.soc_limits.clear()
            sc = c.get("/api/state").json()["scales"]
            assert sc["battery_reserve"] == 10 and sc["battery_reserve_source"] == "setting"
            inv = M.S.mgr.inverters()[0].cfg.id
            M.S.soc_limits[inv] = {"ongrid_cutoff": 25, "offgrid_cutoff": 12, "charge_limit": 95}
            M.S.soc_limits_t = time.time()  # keep the background read from replacing it mid-test
            try:
                sc = c.get("/api/state").json()["scales"]
                assert sc["battery_reserve"] == 25 and sc["battery_reserve_source"] == "inverter" and sc["battery_full"] == 95
            finally:
                M.S.soc_limits.clear()
                M.S.soc_limits.update(saved)
            assert c.put("/api/tiles", json={"battery_reserve": 99}).status_code == 400
            assert c.put("/api/tiles", json={"style": "dial"}).status_code == 400
            assert c.put("/api/tiles", json={"grid_amps": 5}).status_code == 400
        finally:
            M.S.cfg.solar, M.S.cfg.tiles = old_solar, old_tiles
            M.save_config(M.S.cfg)
