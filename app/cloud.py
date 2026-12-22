"""Optional EG4 cloud link — used ONLY for things that physically live in the cloud.

EG4 hosts the firmware images and pushes them through the dongle, so inverter and
GridBOSS firmware updates (and the dongle online-status list) need an EG4 account.
Everything else in this app runs over the local network.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from pylxpweb import LuxpowerClient

from .config import CloudConfig

_LOGGER = logging.getLogger(__name__)


def _dump(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, list):
        return [_dump(o) for o in obj]
    return obj


def normalize_dongle(r: dict) -> dict:
    """Keep every field EG4 sends; coerce the ones the UI relies on, tolerating blanks."""
    out = dict(r)
    for k in ("serverId", "plantId"):
        v = r.get(k)
        try:
            out[k] = int(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            out[k] = None
    lost = r.get("lost")
    out["lost"] = lost.lower() == "true" if isinstance(lost, str) else bool(lost)
    out["datalogSn"] = str(r.get("datalogSn") or "")
    out["datalogTypeText"] = r.get("datalogTypeText") or r.get("datalogType") or ""
    out["lastUpdateTime"] = r.get("lastUpdateTime") or ""
    return out


class CloudLink:
    def __init__(self) -> None:
        self.cfg: CloudConfig | None = None
        self.client: LuxpowerClient | None = None
        self.error: str = ""
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg and self.cfg.enabled and self.cfg.username and self.cfg.password)

    async def configure(self, cfg: CloudConfig) -> None:
        await self.close()
        self.cfg = cfg
        self.error = ""

    async def _get(self) -> LuxpowerClient:
        async with self._lock:
            if not self.enabled:
                raise RuntimeError("EG4 cloud account not configured (Setup → Cloud).")
            if self.client is None:
                assert self.cfg is not None
                client = LuxpowerClient(
                    username=self.cfg.username,
                    password=self.cfg.password,
                    base_url=self.cfg.base_url,
                )
                await client.__aenter__()
                self.client = client
            return self.client

    async def close(self) -> None:
        if self.client is not None:
            try:
                await self.client.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
            self.client = None

    async def test(self) -> dict:
        try:
            c = await self._get()
            plants = await c.api.plants.get_plants()
            self.error = ""
            return {"ok": True, "plants": _dump(plants.rows) if hasattr(plants, "rows") else _dump(plants)}
        except Exception as err:  # noqa: BLE001
            self.error = str(err)
            await self.close()
            return {"ok": False, "error": str(err)}

    async def firmware_check(self, serial: str) -> dict:
        c = await self._get()
        out: dict[str, Any] = {"serial": serial}
        try:
            out["check"] = _dump(await c.api.firmware.check_firmware_updates(serial))
        except Exception as err:  # noqa: BLE001
            out["check_error"] = str(err)
        try:
            out["eligibility"] = _dump(await c.api.firmware.check_update_eligibility(serial))
        except Exception as err:  # noqa: BLE001
            out["eligibility_error"] = str(err)
        return out

    async def firmware_status(self) -> dict:
        c = await self._get()
        return _dump(await c.api.firmware.get_firmware_update_status())

    async def firmware_start(self, serial: str, fast: bool = False) -> bool:
        c = await self._get()
        return bool(await c.api.firmware.start_firmware_update(serial, try_fast_mode=fast))

    async def dongles(self) -> list[dict]:
        """All dongles on the account. Read raw: EG4 sometimes sends fields the library's
        strict model rejects (e.g. serverId as an empty string), which would fail the whole list."""
        api = await self._get()
        await api._ensure_authenticated()
        rows: list[dict] = []
        page = 1
        while True:
            resp = await api._request("POST", "/WManage/web/config/datalog/list",
                                      data={"page": page, "rows": 30, "plantId": -1,
                                            "searchType": "serialNum", "searchText": ""})
            batch = (resp or {}).get("rows") or []
            rows += [normalize_dongle(r) for r in batch if isinstance(r, dict)]
            total = (resp or {}).get("total") or 0
            if not batch or len(rows) >= total or page >= 20:
                break
            page += 1
        return rows

    async def dongle_status(self, datalog_sn: str) -> dict:
        c = await self._get()
        return _dump(await c.api.devices.get_dongle_status(datalog_sn))

    async def quick_discharge(self, serial: str, start: bool) -> bool:
        """Quick discharge has no known local register — cloud only."""
        c = await self._get()
        if start:
            r = await c.api.control.start_quick_discharge(serial)
        else:
            r = await c.api.control.stop_quick_discharge(serial)
        return bool(getattr(r, "success", r))
