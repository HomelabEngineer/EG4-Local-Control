"""'Sign in with GitHub' supporter unlock — no license server needed.

How it works (all on GitHub):
  1. The user signs in with GitHub's *device flow* (shows a code, they enter it at
     github.com/login/device). Scope: read:user only. Needs just the OAuth App's
     public client ID — no secret, no callback URL, no server.
  2. The app asks GitHub which sponsorships the signed-in user has towards SPONSORABLE:
       * active monthly sponsorship >= MIN_MONTHLY_USD   -> unlocked, re-checked twice a day
       * one-time sponsorship       >= LIFETIME_USD      -> unlocked for good (remembered)
  3. GitHub only reports one-time sponsors for 30 days. A scheduled GitHub Action in your
     repo keeps a signed list of lifetime supporters (hashed logins) that the app reads
     from raw.githubusercontent.com, so a lifetime unlock survives reinstalls forever.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import licensing

_LOG = logging.getLogger("eg4local.github")

SPONSORABLE = os.environ.get("GITHUB_SPONSORABLE", "HomelabEngineer")
# OAuth App client ID (public, not a secret). Device Flow must be enabled on that app.
# Paste yours into DEFAULT_CLIENT_ID so every build has it; GITHUB_CLIENT_ID overrides it.
DEFAULT_CLIENT_ID = ""
CLIENT_ID = (os.environ.get("GITHUB_CLIENT_ID") or DEFAULT_CLIENT_ID).strip()
MIN_MONTHLY_USD = int(os.environ.get("SPONSOR_MIN_MONTHLY_USD", "10"))
LIFETIME_USD = int(os.environ.get("SPONSOR_LIFETIME_USD", "100"))
LIFETIME_LIST_URL = os.environ.get(
    "LIFETIME_LIST_URL",
    f"https://raw.githubusercontent.com/{SPONSORABLE}/eg4-local-licenses/main/lifetime.json",
)
RECHECK_HOURS = 12
OFFLINE_GRACE_DAYS = 7  # monthly unlock survives this long without reaching GitHub


def login_hash(login: str) -> str:
    return hashlib.sha256(f"eg4l:{login.strip().lower()}".encode()).hexdigest()


async def start_device_flow() -> dict:
    if not CLIENT_ID:
        raise RuntimeError("GitHub sign-in is not configured (GITHUB_CLIENT_ID)")
    async with aiohttp.ClientSession() as s, s.post(
        "https://github.com/login/device/code", data={"client_id": CLIENT_ID, "scope": "read:user"},
        headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=20),
    ) as r:
        d = await r.json(content_type=None)
    if "device_code" not in d:
        raise RuntimeError(d.get("error_description") or d.get("error") or "GitHub refused the request")
    return d


async def poll_device_flow(device_code: str) -> dict:
    """Returns {"token": ...} or {"pending": True, "slow_down": bool} or raises."""
    async with aiohttp.ClientSession() as s, s.post(
        "https://github.com/login/oauth/access_token",
        data={"client_id": CLIENT_ID, "device_code": device_code,
              "grant_type": "urn:ietf:params:oauth:grant-type:device_code"},
        headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=20),
    ) as r:
        d = await r.json(content_type=None)
    if d.get("access_token"):
        return {"token": d["access_token"], "auth": _auth_record(d)}
    err = d.get("error", "")
    if err in ("authorization_pending", "slow_down"):
        return {"pending": True, "slow_down": err == "slow_down"}
    raise RuntimeError({"expired_token": "The code expired — start again.",
                        "access_denied": "Sign-in was cancelled."}.get(err, d.get("error_description") or err))


def _auth_record(d: dict) -> dict:
    """Refresh data for expiring tokens (GitHub Apps, and all new OAuth apps from 2027).
    Non-expiring tokens come without a refresh token and keep working as before."""
    now = time.time()
    if not d.get("refresh_token"):
        return {}
    return {"refresh": d["refresh_token"], "expires": now + int(d.get("expires_in") or 28800),
            "refresh_expires": now + int(d.get("refresh_token_expires_in") or 15897600)}


async def refresh_token(refresh: str) -> dict:
    """Swap a refresh token for a new access + refresh token pair. Device-flow tokens need
    no client secret. Each refresh token works once; the new one must be saved right away."""
    async with aiohttp.ClientSession() as s, s.post(
        "https://github.com/login/oauth/access_token",
        data={"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": refresh},
        headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=20),
    ) as r:
        d = await r.json(content_type=None)
    if d.get("access_token"):
        return {"token": d["access_token"], "auth": _auth_record(d)}
    err = d.get("error", "")
    if err in ("bad_refresh_token", "unauthorized_client", "incorrect_client_credentials"):
        raise PermissionError("GitHub sign-in expired or was revoked — sign in again")
    raise RuntimeError(d.get("error_description") or err or "GitHub refused the token refresh")


async def sponsorship(token: str) -> dict:
    """The signed-in user's login and sponsorship of SPONSORABLE."""
    q = """query { viewer { login sponsorshipsAsSponsor(first: 100) { nodes {
             isActive isOneTimePayment tier { monthlyPriceInDollars isOneTime }
             sponsorable { ... on User { login } } } } } }"""
    async with aiohttp.ClientSession() as s, s.post(
        "https://api.github.com/graphql", json={"query": q},
        headers={"Authorization": f"Bearer {token}", "User-Agent": "eg4-local-control"},
        timeout=aiohttp.ClientTimeout(total=20),
    ) as r:
        if r.status == 401:
            raise PermissionError("GitHub sign-in expired or was revoked — sign in again")
        d = await r.json(content_type=None)
    if d.get("errors"):
        raise RuntimeError("; ".join(e.get("message", "") for e in d["errors"]))
    v = d["data"]["viewer"]
    out = {"login": v["login"], "monthly_usd": 0, "active_monthly": False, "one_time_usd": 0}
    for n in v["sponsorshipsAsSponsor"]["nodes"]:
        if ((n.get("sponsorable") or {}).get("login") or "").lower() != SPONSORABLE.lower():
            continue
        t = n.get("tier") or {}
        usd = int(t.get("monthlyPriceInDollars") or 0)
        if n.get("isOneTimePayment") or t.get("isOneTime"):
            out["one_time_usd"] = max(out["one_time_usd"], usd)
        elif n.get("isActive", True):
            out["active_monthly"] = True
            out["monthly_usd"] = max(out["monthly_usd"], usd)
    return out


async def lifetime_hashes() -> set[str]:
    """Signed list maintained by the GitHub Action. Signature checked with the app's PUBLIC_KEY."""
    async with aiohttp.ClientSession() as s, s.get(LIFETIME_LIST_URL, timeout=aiohttp.ClientTimeout(total=20)) as r:
        if r.status == 404:
            return set()
        r.raise_for_status()
        doc = json.loads(await r.text())
    payload = doc["payload"].encode()
    sig = base64.urlsafe_b64decode(doc["sig"] + "=" * (-len(doc["sig"]) % 4))
    pub = base64.urlsafe_b64decode(licensing.PUBLIC_KEY + "=" * (-len(licensing.PUBLIC_KEY) % 4))
    Ed25519PublicKey.from_public_bytes(pub).verify(sig, payload)  # raises if tampered
    data = json.loads(base64.urlsafe_b64decode(payload + b"=" * (-len(payload) % 4)))
    return set(data.get("hashes", []))


async def evaluate(token: str, prev: dict | None) -> dict:
    """Return the entitlement record stored in config (github_entitlement)."""
    prev = prev or {}
    now = time.time()
    rec = {"checked": now, "login": prev.get("login", ""), "kind": prev.get("kind", ""),
           "valid": False, "detail": "", "last_ok": prev.get("last_ok")}
    s = await sponsorship(token)
    rec["login"] = s["login"]
    lifetime = prev.get("kind") == "lifetime" and prev.get("login", "").lower() == s["login"].lower()
    if not lifetime and s["one_time_usd"] >= LIFETIME_USD:
        lifetime = True
    if not lifetime:
        try:
            lifetime = login_hash(s["login"]) in await lifetime_hashes()
        except Exception as err:  # noqa: BLE001
            _LOG.debug("lifetime list unavailable: %s", err)
    if lifetime:
        rec.update(valid=True, kind="lifetime", detail="lifetime supporter", last_ok=now)
    elif s["active_monthly"] and s["monthly_usd"] >= MIN_MONTHLY_USD:
        rec.update(valid=True, kind="monthly", detail=f"${s['monthly_usd']}/month sponsor", last_ok=now)
    else:
        rec["kind"] = ""
        if s["active_monthly"]:
            rec["detail"] = f"${s['monthly_usd']}/month is below the ${MIN_MONTHLY_USD}/month tier"
        elif s["one_time_usd"]:
            rec["detail"] = f"one-time ${s['one_time_usd']} is below the ${LIFETIME_USD} lifetime tier"
        else:
            rec["detail"] = f"no sponsorship of @{SPONSORABLE} found"
    return rec


def signed_out_record(prev: dict | None, detail: str) -> dict:
    """GitHub no longer accepts the sign-in. Keep what was unlocked (lifetime stays; monthly
    gets the normal grace period from the last good check) and ask the user to sign in again."""
    prev = dict(prev or {})
    prev.update(checked=time.time(), needs_signin=True, detail=detail)
    return prev


def still_valid(rec: dict | None) -> bool:
    """Use the cached result between checks (and offline, within the grace period)."""
    if not rec or not rec.get("valid"):
        return False
    if rec.get("kind") == "lifetime":
        return True
    return time.time() - (rec.get("last_ok") or 0) < OFFLINE_GRACE_DAYS * 86400
