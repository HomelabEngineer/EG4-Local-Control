"""Supporter license: offline-verified Ed25519 keys.

Free (no key): monitoring — overview, power diagram, charts, forecast, device data,
battery details, GridBOSS live data, reading settings/registers, history import,
device setup, log.

Supporter (key): anything that changes equipment or acts on its own — controls, writing
settings / schedules / registers, GridBOSS port & generator control, automations, alerts,
Storm Mode, MQTT, evcc, API token, EG4 cloud firmware tools.

Key format:  EG4L1.<base64url(payload JSON)>.<base64url(Ed25519 signature of the payload part)>
payload:     {"v":1,"sub":"<github login>","tier":"supporter","iat":<unix>,"exp":<unix>|null,"kid":"<id>"}

Two ways to unlock:
  * "Sign in with GitHub" (github_sponsor.py): checks the sponsorship directly on GitHub —
    $10+/month while active, or a $100 one-time sponsorship for life. No server needed.
  * A license key (this file), e.g. permanent keys from eg4-license-generator/generate-key.sh.
Only the public key is in this program; it can verify keys but never create them.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import asdict, dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Replace with the contents of eg4-license-generator/keys/public_key.txt if you rotate keys.
PUBLIC_KEY = "GxU2DKibBDk4yLWqMEI3SX19tAHj50AW4AHr-eVxG9k"
SPONSOR_URL = "https://github.com/sponsors/HomelabEngineer"
# The license generator site ("get my key" page + automatic renewal). Can be set with the
# LICENSE_SERVER environment variable; renewed keys are still checked against PUBLIC_KEY.
CLAIM_URL = os.environ.get("LICENSE_SERVER", "").rstrip("/")
RENEW_BEFORE_DAYS = 10
PREFIX = "EG4L1."


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


@dataclass
class License:
    valid: bool = False
    login: str = ""
    tier: str = ""
    issued: int | None = None
    expires: int | None = None
    key_id: str = ""
    error: str = ""

    def public(self) -> dict:
        d = asdict(self)
        d["sponsor_url"] = SPONSOR_URL
        d["claim_url"] = CLAIM_URL
        return d


def verify(key: str, now: float | None = None) -> License:
    key = (key or "").strip().replace("\n", "").replace(" ", "")
    if not key:
        return License(error="no license key")
    if not key.startswith(PREFIX):
        return License(error="not an EG4 Local Control key")
    try:
        body, sig = key[len(PREFIX):].split(".")
        Ed25519PublicKey.from_public_bytes(_b64d(PUBLIC_KEY)).verify(_b64d(sig), body.encode())
        p = json.loads(_b64d(body))
    except InvalidSignature:
        return License(error="invalid key (signature does not match)")
    except Exception:  # noqa: BLE001
        return License(error="malformed key")
    lic = License(valid=True, login=str(p.get("sub", "")), tier=str(p.get("tier", "supporter")),
                  issued=p.get("iat"), expires=p.get("exp"), key_id=str(p.get("kid", "")))
    if p.get("v") != 1:
        lic.valid, lic.error = False, "unsupported key version"
    elif lic.expires and (now or time.time()) > lic.expires:
        lic.valid, lic.error = False, "key expired — renew it from the sponsor page"
    return lic


_LOG = logging.getLogger("eg4local.license")


def signed_payload(key: str) -> dict | None:
    """Payload of a correctly signed key, even if it has expired (used for renewal)."""
    key = (key or "").strip().replace("\n", "").replace(" ", "")
    if not key.startswith(PREFIX):
        return None
    try:
        body, sig = key[len(PREFIX):].split(".")
        Ed25519PublicKey.from_public_bytes(_b64d(PUBLIC_KEY)).verify(_b64d(sig), body.encode())
        return json.loads(_b64d(body))
    except Exception:  # noqa: BLE001
        return None


async def renew_if_due(key: str) -> str | None:
    """Ask the license server for a fresh key when this one expires soon. Returns the new key."""
    if not CLAIM_URL:
        return None
    p = signed_payload(key)
    if not p or not p.get("exp") or p["exp"] - time.time() > RENEW_BEFORE_DAYS * 86400:
        return None
    import aiohttp

    try:
        async with aiohttp.ClientSession() as s, s.post(f"{CLAIM_URL}/api/renew", json={"key": key},
                                                        timeout=aiohttp.ClientTimeout(total=20)) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                _LOG.warning("License renewal refused: %s", data.get("detail", r.status))
                return None
    except Exception as err:  # noqa: BLE001
        _LOG.warning("License renewal failed: %s", err)
        return None
    new = data.get("key", "")
    if new and new != key and verify(new).valid:
        _LOG.info("Supporter license renewed until %s", time.strftime("%Y-%m-%d", time.localtime(verify(new).expires or 0)))
        return new
    return None
