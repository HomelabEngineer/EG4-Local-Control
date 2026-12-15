"""Two-factor sign-in: authenticator app codes, recovery codes, passkeys, policies.
Passkeys run against a software authenticator, so the real WebAuthn verification is exercised."""
import base64
import hashlib
import json
import os
import struct
import tempfile
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["SIMULATOR"] = "1"

import cbor2  # noqa: E402
import pytest  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main as M  # noqa: E402
from app import mfa as MF  # noqa: E402

BASE = "https://eg4.test"
PW = "correct horse 1"
b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
unb64u = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731


class SoftAuthenticator:
    """Minimal platform authenticator: ES256, 'none' attestation, user verified."""

    def __init__(self, origin=BASE, rp_id="eg4.test"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.origin, self.rp_id, self.count, self.user_handle = origin, rp_id, 0, b""

    def _cose(self):
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client_data(self, typ, challenge):
        return json.dumps({"type": typ, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()

    def create(self, opts):
        assert opts["rp"]["id"] == self.rp_id
        self.user_handle = unb64u(opts["user"]["id"])
        cd = self._client_data("webauthn.create", opts["challenge"])
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x45]) + struct.pack(">I", 0)
                + b"\0" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(att), "transports": ["internal"]},
                "clientExtensionResults": {}}

    def get(self, opts, cred_id=None):
        self.count += 1
        cd = self._client_data("webauthn.get", opts["challenge"])
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x05]) + struct.pack(">I", self.count)
        sig = self.key.sign(auth + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        cid = cred_id or self.cred_id
        return {"id": b64u(cid), "rawId": b64u(cid), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(auth), "signature": b64u(sig),
                             "userHandle": b64u(self.user_handle)}, "clientExtensionResults": {}}


@pytest.fixture()
def admin():
    (M.DATA_DIR / "users.json").unlink(missing_ok=True)
    with TestClient(M.app, base_url=BASE) as c:
        assert c.post("/api/users", json={"username": "admin", "password": PW}).status_code == 200
        yield c
        M.S.users.users = []
        M.S.users.save()
        M.S.cfg.auth = M.S.cfg.auth.__class__()
        M.save_config(M.S.cfg)


def client():
    return TestClient(M.app, base_url=BASE)


def login(c, user="admin", pw=PW):
    r = c.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return r.json()


def wait_next_step():
    time.sleep(MF.STEP - time.time() % MF.STEP + 0.05)


def test_totp_and_recovery(admin):
    # set up an authenticator app
    st = admin.post("/api/me/mfa/totp/start").json()
    assert st["uri"].startswith("otpauth://totp/") and st["qr"].startswith("data:image/svg+xml")
    secret = st["secret"].replace(" ", "")
    assert admin.post("/api/me/mfa/totp/confirm", json={"code": "000000" if MF.totp_now(secret) != "000000" else "111111"}).status_code == 400
    r = admin.post("/api/me/mfa/totp/confirm", json={"code": MF.totp_now(secret)})
    assert r.status_code == 200
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10 and admin.get("/api/me/mfa").json()["totp"]

    # password alone no longer signs in
    c = client()
    d = login(c)
    assert d["mfa"] and not d["ok"] and "totp" in d["methods"] and "recovery" in d["methods"]
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/login/mfa").json()["username"] == "admin"
    assert c.post("/api/login/mfa", json={"code": "12345"}).status_code == 401
    # the code used at setup can't be replayed; wait for a fresh one
    wait_next_step()
    assert c.post("/api/login/mfa", json={"code": MF.totp_now(secret)}).status_code == 200
    assert c.get("/api/state").status_code == 200
    a = c.get("/api/auth").json()
    assert a["ok"] and a["user"]["mfa"]["totp"]

    # same code again (replay) is refused on another sign-in
    c2 = client()
    login(c2)
    assert c2.post("/api/login/mfa", json={"code": MF.totp_now(secret)}).status_code == 401

    # recovery code works once
    c3 = client()
    login(c3)
    assert c3.post("/api/login/mfa", json={"code": codes[0].upper(), "recovery": True}).status_code == 200
    c4 = client()
    login(c4)
    assert c4.post("/api/login/mfa", json={"code": codes[0], "recovery": True}).status_code == 401

    # five wrong codes end the attempt
    c5 = client()
    login(c5)
    for _ in range(5):
        c5.post("/api/login/mfa", json={"code": "000001"})
    assert c5.post("/api/login/mfa", json={"code": MF.totp_now(secret)}).status_code == 429

    # new recovery codes replace the old ones
    new = admin.post("/api/me/mfa/recovery").json()["recovery_codes"]
    assert len(new) == 10 and admin.get("/api/me/mfa").json()["recovery_left"] == 10

    # removing the app turns two-factor off again
    assert admin.delete("/api/me/mfa/totp").status_code == 200
    assert login(client())["ok"]


def test_policy_setup_and_admin_reset(admin):
    assert admin.post("/api/users", json={"username": "olga", "password": PW, "role": "operator"}).status_code == 200
    assert admin.put("/api/auth/settings", json={"mfa_policy": "all"}).status_code == 200

    # required but not set up: a setup-only session that can do nothing else
    o = client()
    d = login(o, "olga")
    assert d["setup"] and not d["ok"]
    a = o.get("/api/auth").json()
    assert a["setup"] and not a["ok"] and a["mfa_required"]
    assert o.get("/api/state").status_code == 401
    assert o.get("/api/state").json().get("mfa_setup")
    assert "/login" in o.get("/").text

    st = o.post("/api/me/mfa/totp/start").json()
    secret = st["secret"].replace(" ", "")
    r = o.post("/api/me/mfa/totp/confirm", json={"code": MF.totp_now(secret)})
    assert r.status_code == 200 and r.json()["recovery_codes"]
    assert o.get("/api/state").status_code == 200  # session upgraded in place
    assert o.get("/api/auth").json()["ok"]

    # can't remove the last factor while required
    assert o.delete("/api/me/mfa/totp").status_code == 400

    # admin resets it (lost phone): olga is signed out and must set it up again
    uid = next(u["id"] for u in admin.get("/api/users").json()["users"] if u["username"] == "olga")
    assert admin.get("/api/users").json()["users"][1]["mfa"]["totp"]
    assert admin.post(f"/api/users/{uid}/mfa/reset").status_code == 200
    assert o.get("/api/state").status_code == 401
    assert login(client(), "olga")["setup"]

    # per-user requirement without a global policy
    admin.put("/api/auth/settings", json={"mfa_policy": "off"})
    assert login(client(), "olga")["ok"]
    admin.put(f"/api/users/{uid}", json={"mfa_required": True})
    assert login(client(), "olga")["setup"]
    # "admins" policy: an operator isn't affected, the admin is
    admin.put(f"/api/users/{uid}", json={"mfa_required": False})
    admin.put("/api/auth/settings", json={"mfa_policy": "admins"})
    assert login(client(), "olga")["ok"]
    assert login(client(), "admin")["setup"]
    assert admin.put("/api/auth/settings", json={"mfa_policy": "sometimes"}).status_code == 400


def test_passkeys(admin):
    kit = SoftAuthenticator()
    # register
    opts = admin.post("/api/me/mfa/passkey/options").json()
    assert opts["authenticatorSelection"]["residentKey"] == "required"
    r = admin.post("/api/me/mfa/passkey/verify", json={"credential": kit.create(opts), "name": "Test laptop"})
    assert r.status_code == 200, r.text
    assert r.json()["recovery_codes"]
    lst = admin.get("/api/me/mfa").json()["passkey_list"]
    assert lst[0]["name"] == "Test laptop"

    # replaying the registration fails (challenge cookie is single-use per request)
    assert admin.post("/api/me/mfa/passkey/verify", json={"credential": kit.create(opts)}).status_code == 400

    # password + passkey as second factor
    c = client()
    d = login(c)
    assert d["mfa"] and d["methods"] == ["passkey", "recovery"]
    o = c.post("/api/login/mfa/passkey/options").json()
    assert o["allowCredentials"][0]["id"] == b64u(kit.cred_id)
    assert c.post("/api/login/mfa/passkey/verify", json={"credential": kit.get(o)}).status_code == 200
    assert c.get("/api/state").status_code == 200

    # passwordless sign-in with the passkey
    assert client().get("/api/auth").json()["passkey_login"]
    p = client()
    o = p.post("/api/login/passkey/options").json()
    assert o["userVerification"] == "required" and not o.get("allowCredentials")
    assert p.post("/api/login/passkey/verify", json={"credential": kit.get(o)}).status_code == 200
    assert p.get("/api/auth").json()["method"] == "passkey"

    # a different (unregistered) key, a replayed assertion and a wrong origin are refused
    other = SoftAuthenticator()
    other.user_handle = b"x"
    x = client()
    o = x.post("/api/login/passkey/options").json()
    assert x.post("/api/login/passkey/verify", json={"credential": other.get(o)}).status_code == 401
    y = client()
    o = y.post("/api/login/passkey/options").json()
    good = kit.get(o)
    assert y.post("/api/login/passkey/verify", json={"credential": good}).status_code == 200
    z = client()
    z.post("/api/login/passkey/options")
    assert z.post("/api/login/passkey/verify", json={"credential": good}).status_code == 401  # old challenge
    evil = SoftAuthenticator(origin="https://evil.test")
    evil.key, evil.cred_id, evil.count = kit.key, kit.cred_id, kit.count + 5
    w = client()
    o = w.post("/api/login/passkey/options").json()
    assert w.post("/api/login/passkey/verify", json={"credential": evil.get(o)}).status_code == 401

    # rename and remove
    pid = lst[0]["id"]
    assert admin.put(f"/api/me/mfa/passkey/{pid}", json={"name": "Desk"}).status_code == 200
    assert admin.delete(f"/api/me/mfa/passkey/{pid}").status_code == 200
    assert admin.get("/api/me/mfa").json()["passkeys"] == 0

    # passkeys need HTTPS with a host name
    plain = TestClient(M.app, base_url="http://192.168.1.50:8080")
    assert "host name" in plain.get("/api/auth").json()["passkey_problem"]
