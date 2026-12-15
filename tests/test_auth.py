"""Users, roles and OpenID Connect sign-in: python -m pytest tests/test_auth.py"""
import os
import tempfile
import time
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

import jwt  # noqa: E402
import pytest  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth as A  # noqa: E402
from app import main as M  # noqa: E402

ISS = "https://idp.test/application/o/eg4/"
PW = "correct horse 1"


class FakeIdP:
    """Signs real RS256 ID tokens; the app fetches discovery/JWKS/userinfo through a patched HTTP helper."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwks = {"keys": [jwk | {"kid": "k1", "use": "sig", "alg": "RS256"}]}
        self.claims = {}
        self.nonce = None
        self.tamper = False
        self.hs256 = False

    def disc(self):
        return {"issuer": ISS, "authorization_endpoint": "https://idp.test/authorize",
                "token_endpoint": "https://idp.test/token", "jwks_uri": "https://idp.test/jwks",
                "userinfo_endpoint": "https://idp.test/userinfo", "end_session_endpoint": "https://idp.test/end",
                "code_challenge_methods_supported": ["S256"]}

    async def get_json(self, url, **kw):
        if url.endswith("/.well-known/openid-configuration"):
            return self.disc()
        if url.endswith("/jwks"):
            return self.jwks
        if url.endswith("/userinfo"):
            return {"sub": self.claims.get("sub"), "name": "From Userinfo"}
        raise A.OIDCError(f"unexpected {url}")

    async def exchange(self, disc, client_id, secret, code, redirect_uri, verifier):
        assert secret == "s3cret" * 6 and code == "the-code" and len(verifier) > 40
        now = int(time.time())
        c = {"iss": ISS, "aud": client_id, "iat": now, "exp": now + 300, "nonce": self.nonce} | self.claims
        if self.hs256:  # Authentik without a signing key
            tok = jwt.encode(c, "s3cret" * 6, algorithm="HS256")
        else:
            tok = jwt.encode(c, self.key, algorithm="RS256", headers={"kid": "k1"})
        if self.tamper:
            tok = tok[:-4] + ("AAAA" if not tok.endswith("AAAA") else "BBBB")
        return {"id_token": tok, "access_token": "at"}


@pytest.fixture()
def env(monkeypatch):
    idp = FakeIdP()
    monkeypatch.setattr(A, "_get_json", idp.get_json)
    monkeypatch.setattr(A, "exchange", idp.exchange)
    A._DISCOVERY.clear()
    A._JWKS.clear()
    users = M.DATA_DIR / "users.json"
    users.unlink(missing_ok=True)
    with TestClient(M.app) as admin:
        yield admin, idp
        # leave the shared data dir open for the other tests
        M.S.users.users = []
        M.S.users.save()
        M.S.cfg.auth = M.S.cfg.auth.__class__()
        M.save_config(M.S.cfg)


def client():
    return TestClient(M.app)


def sso_login(c, idp, claims, nxt="/#/controls"):
    idp.claims = claims
    r = c.get(f"/auth/oidc/start?next={nxt.replace('#', '%23')}", follow_redirects=False)
    assert r.status_code == 303, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["eg4-local"]
    idp.nonce = q["nonce"][0]
    return c.get(f"/auth/oidc/callback?code=the-code&state={q['state'][0]}", follow_redirects=False)


def test_users_roles_and_sso(env):
    admin, idp = env

    # first run: open, then the first admin turns sign-in on and stays signed in
    a = admin.get("/api/auth").json()
    assert a["first_run"] and a["ok"] and not a["required"]
    r = admin.post("/api/users", json={"username": "admin", "password": PW})
    assert r.status_code == 200 and r.json()["first"]
    a = admin.get("/api/auth").json()
    assert a["required"] and a["ok"] and a["role"] == "admin"

    anon = client()
    assert anon.get("/api/state").status_code == 401
    assert "/login?next=" in anon.get("/").text
    assert anon.get("/login").status_code == 200
    assert anon.get("/openapi.json").status_code == 401
    assert "/login" in anon.get("/docs", follow_redirects=False).headers["location"]
    assert admin.get("/openapi.json").status_code == 200
    assert anon.post("/api/login", json={"username": "admin", "password": "nope"}).status_code == 401
    assert anon.post("/api/login", json={"username": "ADMIN", "password": PW}).status_code == 200
    assert anon.get("/api/state").status_code == 200

    # throttling
    t = client()
    for _ in range(5):
        t.post("/api/login", json={"username": "ghost", "password": "x"})
    assert t.post("/api/login", json={"username": "ghost", "password": "x"}).status_code == 429

    # roles
    for name, role in (("vic", "viewer"), ("olga", "operator")):
        assert admin.post("/api/users", json={"username": name, "password": PW, "role": role}).status_code == 200
    v, o = client(), client()
    assert v.post("/api/login", json={"username": "vic", "password": PW}).status_code == 200
    assert o.post("/api/login", json={"username": "olga", "password": PW}).status_code == 200
    assert v.get("/api/state").status_code == 200
    assert v.get("/api/config").status_code == 403
    assert v.post("/api/devices/sim1/action", json={"action": "refresh"}).status_code == 403
    assert o.post("/api/devices/sim1/action", json={"action": "refresh"}).status_code != 403
    assert o.get("/api/config").status_code == 403
    assert o.put("/api/config", json={}).status_code == 403
    assert o.get("/api/users").status_code == 403
    assert v.post("/api/me/password", json={"current": PW, "new": "another pass 2"}).status_code == 200

    # last-admin and self protection
    me = admin.get("/api/auth").json()["user"]["id"]
    assert admin.delete(f"/api/users/{me}").status_code == 400
    assert admin.put(f"/api/users/{me}", json={"role": "viewer"}).status_code == 400

    # disabling signs the user out immediately
    vid = next(u["id"] for u in admin.get("/api/users").json()["users"] if u["username"] == "vic")
    assert admin.put(f"/api/users/{vid}", json={"disabled": True}).status_code == 200
    assert v.get("/api/state").status_code == 401

    # API token gets the configured role
    tok = admin.post("/api/token")
    if tok.status_code == 200:  # needs a supporter license in this build
        bearer = {"Authorization": f"Bearer {tok.json()['token']}"}
        assert client().get("/api/state", headers=bearer).status_code == 200
        assert client().put("/api/config", json={}, headers=bearer).status_code == 403

    # ---- OIDC
    s = admin.put("/api/auth/settings", json={"oidc": {
        "enabled": True, "issuer": ISS, "client_id": "eg4-local", "client_secret": "s3cret" * 6, "name": "Authentik",
        "admin_groups": "eg4-admins", "operator_groups": "eg4-ops", "default_role": "viewer"}})
    assert s.status_code == 200, s.text
    assert s.json()["settings"]["oidc"]["client_secret"] == M.MASK
    assert s.json()["redirect_uri"] == "http://testserver/auth/oidc/callback"
    assert admin.post("/api/auth/oidc/test", json={}).json()["ok"]
    assert client().get("/api/auth").json()["sso"] == {"enabled": True, "name": "Authentik", "auto_redirect": False}

    # new user auto-created with the admin role from the group, lands on the page they asked for
    j = client()
    r = sso_login(j, idp, {"sub": "u-jane", "email": "jane@x.test", "email_verified": True,
                            "preferred_username": "jane", "name": "Jane Doe", "groups": ["eg4-admins"]})
    assert r.status_code == 303 and r.headers["location"] == "/#/controls", r.headers.get("location")
    a = j.get("/api/auth").json()
    assert a["user"]["username"] == "jane" and a["role"] == "admin" and a["method"] == "sso"
    assert a["user"]["name"] == "Jane Doe"  # ID token claims win over userinfo

    # group removed at the provider → role follows on next sign-in
    r = sso_login(client(), idp, {"sub": "u-jane", "preferred_username": "jane", "groups": ["eg4-ops"]})
    assert r.status_code == 303
    jane = next(u for u in admin.get("/api/users").json()["users"] if u["username"] == "jane")
    assert jane["role"] == "operator"

    # HS256 tokens signed with the client secret work too
    idp.hs256 = True
    r = sso_login(client(), idp, {"sub": "u-jane", "groups": ["eg4-ops"]})
    assert r.status_code == 303 and r.headers["location"].startswith("/#"), r.headers["location"]
    idp.hs256 = False

    # forged / mismatched tokens are refused
    idp.tamper = True
    r = sso_login(client(), idp, {"sub": "u-evil", "preferred_username": "evil"})
    assert "/login?error=" in r.headers["location"]
    idp.tamper = False
    c = client()
    idp.claims = {"sub": "u-x"}
    r = c.get("/auth/oidc/start", follow_redirects=False)
    idp.nonce = "wrong-nonce"
    q = parse_qs(urlparse(r.headers["location"]).query)
    r = c.get(f"/auth/oidc/callback?code=the-code&state={q['state'][0]}", follow_redirects=False)
    assert "nonce" in r.headers["location"]
    r = client().get("/auth/oidc/callback?code=the-code&state=forged", follow_redirects=False)
    assert "/login?error=" in r.headers["location"]

    # open redirect blocked
    r = sso_login(client(), idp, {"sub": "u-jane", "groups": ["eg4-ops"]}, nxt="//evil.example")
    assert r.headers["location"] == "/"

    # SSO users with an authenticator app: skipped by default (provider handles it), asked when mfa_sso is on
    from app import mfa as MF

    jane = next(u for u in M.S.users.users if u["username"] == "jane")
    jane["totp"] = {"secret": MF.new_secret(), "last": -1}
    M.S.users.save()
    r = sso_login(client(), idp, {"sub": "u-jane", "groups": ["eg4-ops"]})
    assert r.headers["location"].startswith("/#")
    admin.put("/api/auth/settings", json={"mfa_sso": True})
    sc = client()
    r = sso_login(sc, idp, {"sub": "u-jane", "groups": ["eg4-ops"]})
    assert r.headers["location"].startswith("/login?mfa=1"), r.headers["location"]
    assert sc.get("/api/state").status_code == 401
    assert sc.post("/api/login/mfa", json={"code": MF.totp_now(jane["totp"]["secret"])}).status_code == 200
    assert sc.get("/api/auth").json()["method"] == "sso"
    admin.put("/api/auth/settings", json={"mfa_sso": False})
    jane.pop("totp")
    M.S.users.save()

    # "none" default role refuses people outside the mapped groups
    admin.put("/api/auth/settings", json={"oidc": {"default_role": "none"}})
    r = sso_login(client(), idp, {"sub": "u-stranger", "preferred_username": "stranger", "groups": []})
    assert "allowed" in r.headers["location"]

    # turning off passwords needs a working SSO session first
    assert admin.put("/api/auth/settings", json={"local_login": False}).status_code == 400
    j2 = client()
    sso_login(j2, idp, {"sub": "u-jane", "groups": ["eg4-admins"]})
    assert j2.put("/api/auth/settings", json={"local_login": False, "oidc": {"auto_redirect": True}}).status_code == 200
    assert client().post("/api/login", json={"username": "admin", "password": PW}).status_code == 403
    assert client().get("/api/auth").json()["sso"]["auto_redirect"] is True

    # logout with single logout sends the browser to the provider's end-session endpoint
    j2.put("/api/auth/settings", json={"oidc": {"single_logout": True}})
    j3 = client()
    sso_login(j3, idp, {"sub": "u-jane", "groups": ["eg4-admins"]})
    out = j3.post("/api/logout").json()
    assert out["redirect"].startswith("https://idp.test/end?") and "id_token_hint=" in out["redirect"]
    assert j3.get("/api/state").status_code == 401


def test_legacy_password_migrates(env):
    admin, _ = env
    M.S.users.users = []
    M.S.users.save()
    M.S.cfg.web_password = "abc"  # short legacy passwords keep working
    M.save_config(M.S.cfg)
    with TestClient(M.app) as c:
        assert c.get("/api/auth").json()["required"]
        assert c.post("/api/login", json={"username": "admin", "password": "abc"}).status_code == 200
        assert M.S.cfg.web_password == ""
