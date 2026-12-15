"""Two-factor sign-in: authenticator apps (TOTP, RFC 6238), passkeys (WebAuthn) and recovery codes.

Data lives on the user record in users.json:
  totp       {"secret": base32, "last": last accepted 30 s step}   (replay protection)
  passkeys   [{"id", "pk", "count", "name", "created", "last_used", "transports"}]
  recovery   [sha256 of each unused recovery code]
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import quote, urlparse

from .auth import b64d, b64e

ISSUER = "EG4 Local Control"
STEP = 30
DIGITS = 6


# ---------------------------------------------------------------------- TOTP
def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 10**DIGITS
    return str(code).zfill(DIGITS)


def totp_now(secret: str, at: float | None = None) -> str:
    return _hotp(secret, int((at or time.time()) // STEP))


def check_totp(secret: str, code: str, last: int = -1, window: int = 1) -> int | None:
    """Returns the matched time step (to store as `last`), or None. Rejects reused codes."""
    code = "".join(c for c in str(code) if c.isdigit())
    if len(code) != DIGITS:
        return None
    now = int(time.time() // STEP)
    for step in range(now - window, now + window + 1):
        if step > last and hmac.compare_digest(_hotp(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, username: str, issuer: str = ISSUER) -> str:
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}"


def qr_svg(text: str) -> str:
    import segno

    return segno.make(text, error="m").svg_data_uri(scale=6, border=2, dark="#0d1117", light="#ffffff")


def pretty_secret(secret: str) -> str:
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


# ---------------------------------------------------------------------- recovery codes
def _norm(code: str) -> str:
    return "".join(c for c in str(code).lower() if c.isalnum())


def _hash_code(uid: str, code: str) -> str:
    return hashlib.sha256(f"eg4l-rc:{uid}:{_norm(code)}".encode()).hexdigest()


def new_recovery_codes(uid: str, n: int = 10) -> tuple[list[str], list[str]]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes
    codes = ["".join(secrets.choice(alphabet) for _ in range(5)) + "-" + "".join(secrets.choice(alphabet) for _ in range(5))
             for _ in range(n)]
    return codes, [_hash_code(uid, c) for c in codes]


def use_recovery_code(u: dict, code: str) -> bool:
    h = _hash_code(u["id"], code)
    for stored in list(u.get("recovery") or []):
        if hmac.compare_digest(stored, h):
            u["recovery"].remove(stored)
            return True
    return False


# ---------------------------------------------------------------------- status helpers
def has_mfa(u: dict) -> bool:
    return bool((u.get("totp") or {}).get("secret") or u.get("passkeys"))


def methods(u: dict) -> list[str]:
    m = []
    if (u.get("totp") or {}).get("secret"):
        m.append("totp")
    if u.get("passkeys"):
        m.append("passkey")
    if u.get("recovery"):
        m.append("recovery")
    return m


def summary(u: dict) -> dict:
    return {"totp": bool((u.get("totp") or {}).get("secret")), "passkeys": len(u.get("passkeys") or []),
            "recovery_left": len(u.get("recovery") or []), "required": bool(u.get("mfa_required"))}


# ---------------------------------------------------------------------- passkeys (WebAuthn)
def rp_for(base_url: str) -> tuple[str, str, str]:
    """(rp_id, origin, problem). Browsers only allow passkeys on HTTPS (or localhost) with a host name."""
    p = urlparse(base_url)
    host = p.hostname or ""
    origin = f"{p.scheme}://{p.netloc}"
    problem = ""
    if not host or host.replace(".", "").isdigit() or ":" in host:
        problem = "Passkeys need a host name (for example eg4.example.com), not an IP address."
    elif p.scheme != "https" and host != "localhost" and not host.endswith(".localhost"):
        problem = "Passkeys need HTTPS. Open the app through your HTTPS reverse proxy."
    return host, origin, problem


def registration_options(rp_id: str, u: dict) -> tuple[str, bytes]:
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                          ResidentKeyRequirement, UserVerificationRequirement)

    opts = generate_registration_options(
        rp_id=rp_id, rp_name=ISSUER, user_id=u["id"].encode(), user_name=u["username"],
        user_display_name=u.get("name") or u["username"],
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.PREFERRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=b64d(p["id"])) for p in u.get("passkeys") or []])
    return options_to_json(opts), opts.challenge


def verify_registration(credential: dict, challenge: bytes, rp_id: str, origin: str, name: str) -> dict:
    from webauthn import verify_registration_response

    v = verify_registration_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                                     expected_origin=origin)
    transports = (credential.get("response") or {}).get("transports") or []
    return {"id": b64e(v.credential_id), "pk": b64e(v.credential_public_key), "count": v.sign_count,
            "name": (name or "Passkey").strip()[:60], "created": int(time.time()), "last_used": 0,
            "transports": [t for t in transports if isinstance(t, str)][:6]}


def authentication_options(rp_id: str, u: dict | None) -> tuple[str, bytes]:
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorTransport, PublicKeyCredentialDescriptor,
                                          UserVerificationRequirement)

    allow = None
    if u is not None:
        allow = []
        for p in u.get("passkeys") or []:
            tr = []
            for t in p.get("transports") or []:
                try:
                    tr.append(AuthenticatorTransport(t))
                except ValueError:
                    pass
            allow.append(PublicKeyCredentialDescriptor(id=b64d(p["id"]), transports=tr or None))
    opts = generate_authentication_options(
        rp_id=rp_id, allow_credentials=allow,
        # signing in with only a passkey must prove the user (PIN / biometrics)
        user_verification=UserVerificationRequirement.REQUIRED if u is None else UserVerificationRequirement.PREFERRED)
    return options_to_json(opts), opts.challenge


def find_passkey(users: list[dict], cred_id: str) -> tuple[dict | None, dict | None]:
    for u in users:
        for p in u.get("passkeys") or []:
            if hmac.compare_digest(p["id"], cred_id):
                return u, p
    return None, None


def verify_authentication(credential: dict, challenge: bytes, rp_id: str, origin: str, pk: dict,
                          require_uv: bool) -> int:
    from webauthn import verify_authentication_response

    v = verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                                       expected_origin=origin, credential_public_key=b64d(pk["pk"]),
                                       credential_current_sign_count=int(pk.get("count") or 0),
                                       require_user_verification=require_uv)
    return v.new_sign_count


def cred_json(credential: dict) -> str:
    return json.dumps(credential)
