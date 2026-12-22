import asyncio

from app.cloud import CloudLink, normalize_dongle

ROWS = [{"datalogSn": "BA12345678", "plantId": 123, "plantName": "Home", "endUserAccount": "x",
         "datalogType": "WLAN", "datalogTypeText": "WLAN", "createDate": "2025-06-19",
         "lost": False, "serverId": "", "lastUpdateTime": "2026-12-22 11:20:00"},
        {"datalogSn": "BA87654321", "plantId": "", "lost": "true", "serverId": "7"}]


def test_normalize_blank_server_id():
    a, b = (normalize_dongle(r) for r in ROWS)
    assert a["serverId"] is None and a["plantId"] == 123 and a["lost"] is False and a["datalogTypeText"] == "WLAN"
    assert b["serverId"] == 7 and b["plantId"] is None and b["lost"] is True and b["lastUpdateTime"] == ""


def test_dongles_reads_raw_and_pages():
    calls = []

    class Api:
        async def _ensure_authenticated(self):
            pass

        async def _request(self, method, path, data):
            calls.append(data["page"])
            return {"total": 2, "rows": ROWS[data["page"] - 1:data["page"]]}

    link = CloudLink.__new__(CloudLink)

    async def get():
        return Api()

    link._get = get
    rows = asyncio.run(link.dongles())
    assert [r["datalogSn"] for r in rows] == ["BA12345678", "BA87654321"] and calls == [1, 2]
