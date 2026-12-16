"""GitHub sponsor sign-in with expiring tokens: refresh, rotation, and not locking on failure."""
import asyncio
import os
import tempfile
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import github_sponsor as ghs  # noqa: E402
from app import main as M  # noqa: E402


class FakeGitHub:
    def __init__(self):
        self.valid_tokens = {"tok-1"}
        self.refresh_calls = []
        self.live_refresh = "ref-1"
        self.n = 1
        self.sponsor = {"login": "fan10", "monthly_usd": 10, "active_monthly": True, "one_time_usd": 0}
        self.refresh_revoked = False

    async def poll(self, code):
        return {"token": "tok-1", "auth": {"refresh": "ref-1", "expires": time.time() + 28800,
                                           "refresh_expires": time.time() + 15897600}}

    async def refresh(self, rt):
        self.refresh_calls.append(rt)
        await asyncio.sleep(0.05)
        if self.refresh_revoked or rt != self.live_refresh:  # refresh tokens are single-use
            raise PermissionError("GitHub sign-in expired or was revoked — sign in again")
        self.n += 1
        new_tok, self.live_refresh = f"tok-{self.n}", f"ref-{self.n}"
        self.valid_tokens = {new_tok}  # the old access token stops working
        return {"token": new_tok, "auth": {"refresh": self.live_refresh, "expires": time.time() + 28800,
                                          "refresh_expires": time.time() + 15897600}}

    async def sponsorship(self, token):
        if token not in self.valid_tokens:
            raise PermissionError("GitHub sign-in expired or was revoked — sign in again")
        return dict(self.sponsor)

    async def lifetime(self):
        return set()


@pytest.fixture()
def gh(monkeypatch):
    f = FakeGitHub()
    monkeypatch.setattr(ghs, "CLIENT_ID", "Iv23.test")
    monkeypatch.setattr(ghs, "poll_device_flow", f.poll)
    monkeypatch.setattr(ghs, "refresh_token", f.refresh)
    monkeypatch.setattr(ghs, "sponsorship", f.sponsorship)
    monkeypatch.setattr(ghs, "lifetime_hashes", f.lifetime)
    (M.DATA_DIR / "users.json").unlink(missing_ok=True)
    with TestClient(M.app) as c:
        c.delete("/api/license")
        c.delete("/api/license/github")
        r = c.post("/api/license/github/poll", json={"device_code": "dc"}).json()
        assert r["pro"] and r["github"]["kind"] == "monthly"
        assert M.S.cfg.github_auth["refresh"] == "ref-1"
        assert "github_auth" not in c.get("/api/config").json()
        yield c, f
        c.delete("/api/license/github")


def expire_access_token():
    M.S.cfg.github_auth = {**M.S.cfg.github_auth, "expires": time.time() - 60}


def test_expired_token_is_refreshed(gh):
    c, f = gh
    expire_access_token()
    f.valid_tokens = {"never"}  # the old one no longer works; only a refreshed one will
    r = c.post("/api/license/github/recheck").json()
    assert r["pro"] and r["github"]["valid"] and not r["github"]["needs_signin"]
    assert f.refresh_calls == ["ref-1"]
    assert M.S.cfg.github_token == "tok-2" and M.S.cfg.github_auth["refresh"] == "ref-2"
    # a day of rechecks keeps renewing with the newest refresh token
    for _ in range(3):
        expire_access_token()
        assert c.post("/api/license/github/recheck").json()["github"]["valid"]
    assert f.refresh_calls == ["ref-1", "ref-2", "ref-3", "ref-4"]


def test_token_rejected_before_expiry_is_refreshed_once(gh):
    c, f = gh
    f.valid_tokens = {"something-else"}  # GitHub rotated it early
    r = c.post("/api/license/github/recheck").json()
    assert r["github"]["valid"] and f.refresh_calls == ["ref-1"]


def test_concurrent_checks_refresh_only_once(gh):
    c, f = gh
    expire_access_token()

    async def both():
        await asyncio.gather(M._github_recheck(), M._github_recheck(), M._github_recheck())

    asyncio.run(both())
    assert f.refresh_calls == ["ref-1"]  # a second refresh would burn the single-use token
    assert M.S.cfg.github_entitlement["valid"]


def test_revoked_sign_in_keeps_unlock_within_grace(gh):
    c, f = gh
    expire_access_token()
    f.refresh_revoked = True
    r = c.post("/api/license/github/recheck").json()
    g = r["github"]
    assert g["needs_signin"] and g["valid"] and r["pro"]  # monthly: still unlocked (grace period)
    assert "sign in again" in g["detail"]
    # signing in again clears it
    f.refresh_revoked = False
    f.live_refresh = "ref-1"
    f.valid_tokens = {"tok-1"}
    r = c.post("/api/license/github/poll", json={"device_code": "dc"}).json()
    assert r["github"]["valid"] and not r["github"]["needs_signin"]


def test_revoked_monthly_locks_after_grace_but_lifetime_never(gh):
    c, f = gh
    expire_access_token()
    f.refresh_revoked = True
    M.S.cfg.github_entitlement = {**M.S.cfg.github_entitlement, "last_ok": time.time() - 8 * 86400}
    r = c.post("/api/license/github/recheck").json()
    assert r["github"]["needs_signin"] and not r["github"]["valid"]
    M.S.cfg.github_entitlement = {**M.S.cfg.github_entitlement, "kind": "lifetime", "valid": True}
    r = c.post("/api/license/github/recheck").json()
    assert r["github"]["needs_signin"] and r["github"]["valid"] and r["pro"]


def test_non_expiring_token_needs_no_refresh(gh):
    c, f = gh
    M.S.cfg.github_auth = {}  # classic OAuth app token
    assert c.post("/api/license/github/recheck").json()["github"]["valid"]
    assert f.refresh_calls == []
