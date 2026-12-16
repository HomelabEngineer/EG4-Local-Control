"""Users, roles, sessions and OpenID Connect single sign-on.

* Users live in /data/users.json (0600). Passwords are hashed with scrypt.
* Three roles: viewer (read only), operator (use controls), admin (everything).
* Sessions are HMAC-signed cookies. Each user has a session version; bumping it signs
  that user out everywhere (password change, disable, "sign out everywhere").
* OIDC: authorization code flow with PKCE, state and nonce. The ID token signature is
  checked against the provider's JWKS. Works with Authentik, Keycloak, Authelia,
  Pocket ID, Zitadel, Google, Entra ID and other standard providers.

While no users exist, login is not required (same as before). Creating the first admin
turns login on. Set AUTH_DISABLED=1 to bypass login if you lock yourself out, or reset a
password from the shell:  docker exec -it eg4-local python -m app.auth reset-password <user>
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import aiohttp

_LOGGER = logging.getLogger(__name__)

ROLES = ("viewer", "operator", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}
SESSION_COOKIE = "eg4l_s"
OIDC_COOKIE = "eg4l_oidc"
ALLOWED_ALGS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]


def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def role_ok(have: str | None, need: str) -> bool:
    return have in RANK and RANK[have] >= RANK[need]


# ---------------------------------------------------------------------- passwords
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2**14, 8, 1
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${b64e(salt)}${b64e(dk)}"


def check_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=b64d(salt), n=int(n), r=int(r), p=int(p), dklen=len(b64d(dk)))
        return hmac.compare_digest(got, b64d(dk))
    except Exception:  # noqa: BLE001 - malformed hash
        return False


# ---------------------------------------------------------------------- signed tokens
def sign(secret: str, data: dict) -> str:
    body = b64e(json.dumps(data, separators=(",", ":")).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{b64e(mac)}"


def unsign(secret: str, token: str) -> dict | None:
    try:
        body, mac = token.split(".")
        want = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(want, b64d(mac)):
            return None
        data = json.loads(b64d(body))
        if data.get("exp", 0) < time.time():
            return None
        return data
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------- user store
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")


class UserStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.users: list[dict] = []
        self.load()

    def _mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except FileNotFoundError:
            return 0.0

    def refresh(self) -> None:
        """Pick up edits made outside the app (the reset-password CLI)."""
        if self._mtime() != self.mtime:
            self.load()

    def load(self) -> None:
        self.mtime = self._mtime()
        try:
            self.users = json.loads(self.path.read_text()).get("users", [])
        except FileNotFoundError:
            self.users = []
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Could not read %s: %s", self.path, err)
            raise

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": self.users}, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        self.mtime = self._mtime()

    # lookups
    def get(self, uid: str) -> dict | None:
        return next((u for u in self.users if u["id"] == uid), None)

    def by_name(self, name: str) -> dict | None:
        n = name.strip().lower()
        return next((u for u in self.users if u["username"].lower() == n), None)

    def by_sso(self, iss: str, sub: str) -> dict | None:
        return next((u for u in self.users if u.get("sso_iss") == iss and u.get("sso_sub") == sub), None)

    def by_email(self, email: str) -> dict | None:
        e = email.strip().lower()
        return next((u for u in self.users if (u.get("email") or "").lower() == e), None) if e else None

    @property
    def active(self) -> bool:
        """Login is required once at least one user exists."""
        return bool(self.users)

    def admins(self) -> list[dict]:
        return [u for u in self.users if u["role"] == "admin" and not u.get("disabled")]

    # changes
    def unique_name(self, want: str) -> str:
        base = re.sub(r"[^A-Za-z0-9._@+-]", "", want)[:60] or "user"
        name, i = base, 2
        while self.by_name(name):
            name, i = f"{base}{i}", i + 1
        return name

    def create(self, username: str, role: str, password: str = "", name: str = "", email: str = "",
               sso_iss: str = "", sso_sub: str = "") -> dict:
        if not USERNAME_RE.match(username or ""):
            raise ValueError("Usernames can use letters, numbers and . _ @ + - (up to 64).")
        if self.by_name(username):
            raise ValueError(f"User {username} already exists")
        if role not in ROLES:
            raise ValueError("Unknown role")
        if password and len(password) < 8:
            raise ValueError("Passwords need at least 8 characters")
        u = {"id": uuid.uuid4().hex[:12], "username": username, "name": name or username, "email": email,
             "role": role, "pw": hash_password(password) if password else "", "sso_iss": sso_iss,
             "sso_sub": sso_sub, "disabled": False, "sv": 1, "created": int(time.time()), "last_login": 0,
             "last_method": ""}
        self.users.append(u)
        self.save()
        return u

    def update(self, uid: str, **ch: Any) -> dict:
        u = self.get(uid)
        if not u:
            raise KeyError("unknown user")
        new_role = ch.get("role", u["role"])
        new_dis = bool(ch.get("disabled", u.get("disabled")))
        if new_role not in ROLES:
            raise ValueError("Unknown role")
        if u["role"] == "admin" and not u.get("disabled") and (new_role != "admin" or new_dis) and len(self.admins()) <= 1:
            raise ValueError("This is the only admin. Make someone else an admin first.")
        if "username" in ch and ch["username"] != u["username"]:
            if not USERNAME_RE.match(ch["username"] or "") or self.by_name(ch["username"]):
                raise ValueError("That username is invalid or taken")
            u["username"] = ch["username"]
        for k in ("name", "email"):
            if k in ch:
                u[k] = str(ch[k] or "")[:200]
        u["role"] = new_role
        if new_dis != bool(u.get("disabled")):
            u["disabled"] = new_dis
            u["sv"] = u.get("sv", 1) + 1
        if ch.get("password"):
            if len(ch["password"]) < 8:
                raise ValueError("Passwords need at least 8 characters")
            u["pw"] = hash_password(ch["password"])
            u["sv"] = u.get("sv", 1) + 1
        if ch.get("clear_password"):
            u["pw"] = ""
        if ch.get("unlink_sso"):
            u["sso_iss"] = u["sso_sub"] = ""
        if "mfa_required" in ch:
            u["mfa_required"] = bool(ch["mfa_required"])
        if ch.get("reset_mfa"):
            for k in ("totp", "totp_pending", "passkeys", "recovery"):
                u.pop(k, None)
            u["sv"] = u.get("sv", 1) + 1
        self.save()
        return u

    def delete(self, uid: str) -> None:
        u = self.get(uid)
        if not u:
            raise KeyError("unknown user")
        if u["role"] == "admin" and not u.get("disabled") and len(self.admins()) <= 1:
            raise ValueError("You can't delete the only admin.")
        self.users.remove(u)
        self.save()

    def bump(self, uid: str) -> None:
        u = self.get(uid)
        if u:
            u["sv"] = u.get("sv", 1) + 1
            self.save()

    def touch(self, u: dict, method: str) -> None:
        u["last_login"], u["last_method"] = int(time.time()), method
        self.save()


def public(u: dict) -> dict:
    return {k: u.get(k) for k in ("id", "username", "name", "email", "role", "disabled", "created", "last_login",
                                  "last_method")} | {
        "has_password": bool(u.get("pw")), "sso": bool(u.get("sso_sub")),
        "mfa": {"totp": bool((u.get("totp") or {}).get("secret")), "passkeys": len(u.get("passkeys") or []),
                "recovery_left": len(u.get("recovery") or []), "required": bool(u.get("mfa_required"))}}


# ---------------------------------------------------------------------- login throttling
class Throttle:
    """Slow down password guessing: `limit` failures for a key within 10 minutes locks it for 10 minutes."""

    def __init__(self, limit: int = 5, window: int = 600) -> None:
        self.limit, self.window = limit, window
        self.fails: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        now = time.time()
        lst = [t for t in self.fails.get(key, []) if now - t < self.window]
        self.fails[key] = lst
        return lst

    def blocked(self, *keys: str) -> bool:
        return any(len(self._recent(k)) >= self.limit for k in keys if k)

    def fail(self, *keys: str) -> None:
        for k in keys:
            if k:
                self._recent(k).append(time.time())

    def ok(self, *keys: str) -> None:
        for k in keys:
            self.fails.pop(k, None)


# ---------------------------------------------------------------------- OIDC
class OIDCError(Exception):
    pass


_DISCOVERY: dict[str, tuple[float, dict]] = {}
_JWKS: dict[str, tuple[float, dict]] = {}


async def _get_json(url: str, **kw) -> dict:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(url, **kw) as r:
            if r.status != 200:
                raise OIDCError(f"{url} returned HTTP {r.status}")
            return await r.json(content_type=None)


async def discover(issuer: str, force: bool = False) -> dict:
    issuer = issuer.strip()
    if not issuer:
        raise OIDCError("No issuer URL set")
    hit = _DISCOVERY.get(issuer)
    if hit and not force and time.time() - hit[0] < 3600:
        return hit[1]
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        doc = await _get_json(url)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise OIDCError(f"Can't reach {url}: {err}") from err
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri", "issuer"):
        if not doc.get(k):
            raise OIDCError(f"Discovery document has no {k}")
    _DISCOVERY[issuer] = (time.time(), doc)
    return doc


async def _jwks(uri: str, force: bool = False) -> dict:
    hit = _JWKS.get(uri)
    if hit and not force and time.time() - hit[0] < 3600:
        return hit[1]
    doc = await _get_json(uri)
    _JWKS[uri] = (time.time(), doc)
    return doc


def pkce_pair() -> tuple[str, str]:
    verifier = b64e(secrets.token_bytes(48))
    return verifier, b64e(hashlib.sha256(verifier.encode()).digest())


def auth_url(disc: dict, client_id: str, redirect_uri: str, scopes: str, state: str, nonce: str,
             challenge: str, prompt: str = "") -> str:
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
         "scope": scopes or "openid profile email", "state": state, "nonce": nonce,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    if prompt:
        q["prompt"] = prompt
    sep = "&" if "?" in disc["authorization_endpoint"] else "?"
    return disc["authorization_endpoint"] + sep + urlencode(q)


async def exchange(disc: dict, client_id: str, client_secret: str, code: str, redirect_uri: str,
                   verifier: str) -> dict:
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "code_verifier": verifier, "client_id": client_id}
    methods = disc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    auth = None
    if client_secret:
        if "client_secret_basic" in methods or "client_secret_post" not in methods:
            auth = aiohttp.BasicAuth(client_id, client_secret)
        else:
            data["client_secret"] = client_secret
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.post(disc["token_endpoint"], data=data, auth=auth, headers={"Accept": "application/json"}) as r:
            body = await r.json(content_type=None)
            if r.status != 200:
                raise OIDCError(f"Token exchange failed: {body.get('error_description') or body.get('error') or r.status}")
            return body


async def verify_id_token(disc: dict, id_token: str, client_id: str, nonce: str, client_secret: str = "") -> dict:
    import jwt  # PyJWT

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as err:
        raise OIDCError(f"Bad ID token: {err}") from err
    alg = header.get("alg")
    if alg in ("HS256", "HS384", "HS512"):
        # Signed with the client secret (Authentik does this when the provider has no signing key).
        # Allowed by OIDC for confidential clients; a signing key (RS256) is still the better setup.
        if not client_secret:
            raise OIDCError(f"The ID token is signed with {alg}, which needs the client secret. "
                            "Add it, or pick a signing key in your provider.")
        key = client_secret.encode()
    elif alg not in ALLOWED_ALGS:
        raise OIDCError(f"ID token algorithm {alg} isn't allowed. Use RS256 or ES256 signing in your provider.")
    else:
        kid = header.get("kid")
        for attempt in (0, 1):  # refetch once in case the provider rotated keys
            keys = (await _jwks(disc["jwks_uri"], force=bool(attempt))).get("keys", [])
            match = [k for k in keys if (not kid or k.get("kid") == kid) and k.get("use", "sig") == "sig"]
            if match:
                break
        else:
            raise OIDCError("No matching signing key in the provider's JWKS")
        key = jwt.PyJWK(match[0], algorithm=alg)
    try:
        claims = jwt.decode(id_token, key=key, algorithms=[alg], audience=client_id, issuer=disc["issuer"],
                            leeway=120, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError as err:
        raise OIDCError(f"ID token rejected: {err}") from err
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise OIDCError("ID token nonce mismatch")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") not in (None, client_id):
        raise OIDCError("ID token azp mismatch")
    return claims


async def userinfo(disc: dict, access_token: str) -> dict:
    if not disc.get("userinfo_endpoint") or not access_token:
        return {}
    try:
        return await _get_json(disc["userinfo_endpoint"], headers={"Authorization": f"Bearer {access_token}"})
    except Exception as err:  # noqa: BLE001 - optional
        _LOGGER.info("userinfo failed: %s", err)
        return {}


def groups_of(claims: dict, claim: str) -> list[str]:
    v: Any = claims
    for part in (claim or "groups").split("."):  # allow nested claims like realm_access.roles
        v = v.get(part) if isinstance(v, dict) else None
    if isinstance(v, str):
        return [g.strip() for g in re.split(r"[,\s]+", v) if g.strip()]
    if isinstance(v, list):
        return [str(g) for g in v]
    return []


def role_from_groups(groups: list[str], oc: Any) -> tuple[str | None, bool]:
    """Returns (role or None to deny, whether a group mapping decided it)."""
    gl = {g.lower() for g in groups}

    def hit(lst: list[str]) -> bool:
        return any(x.strip().lower() in gl for x in lst if x.strip())

    if hit(oc.admin_groups):
        return "admin", True
    if hit(oc.operator_groups):
        return "operator", True
    if hit(oc.viewer_groups):
        return "viewer", True
    return (None if oc.default_role == "none" else oc.default_role), False


def safe_next(nxt: str | None) -> str:
    """Only allow local paths after login (no open redirects)."""
    if not nxt or not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or nxt.startswith("/auth/"):
        return "/"
    return nxt


# ---------------------------------------------------------------------- CLI (break-glass)
def _cli() -> None:
    from .config import DATA_DIR

    store = UserStore(DATA_DIR / "users.json")
    args = sys.argv[1:]
    if args[:1] == ["list"]:
        for u in store.users:
            print(f"{u['username']:24} {u['role']:9} {'disabled' if u.get('disabled') else ''}")
        return
    if args[:1] == ["reset-password"] and len(args) == 2:
        import getpass

        u = store.by_name(args[1])
        pw = getpass.getpass(f"New password for {args[1]}: ")
        if u:
            store.update(u["id"], password=pw, disabled=False)
        else:
            store.create(args[1], "admin", password=pw)
        print(f"Password set for {args[1]}. You can sign in now.")
        return
    if args[:1] == ["reset-mfa"] and len(args) == 2:
        u = store.by_name(args[1])
        if not u:
            print(f"No user {args[1]}")
            return
        store.update(u["id"], reset_mfa=True)
        print(f"Two-factor sign-in removed for {args[1]}. They can sign in with their password and set it up again.")
        return
    print("usage: python -m app.auth list | reset-password <username> | reset-mfa <username>")


if __name__ == "__main__":
    _cli()
