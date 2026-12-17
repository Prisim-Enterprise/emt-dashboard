"""Phone sign-in: the customer app swaps a Supabase Auth access token (ES256) for this server's token.
Tokens are signed here with a test key installed as the project's JWKS; nothing goes to the network."""

import base64
import hashlib
import json
import time

import ecdsa
import pytest
from ecdsa.util import sigencode_string
from fastapi.testclient import TestClient

from app import config
from app import supabase_auth as supa
from helpers import fresh_client

KID = "test-key-1"
_SK = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p, hashfunc=hashlib.sha256)
_OTHER = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p, hashfunc=hashlib.sha256)
ISS = f"{config.LOGIN_SUPABASE_URL}/auth/v1"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _jwk(sk: ecdsa.SigningKey, kid: str) -> dict:
    point = sk.get_verifying_key().to_string()
    return {"kty": "EC", "crv": "P-256", "alg": "ES256", "kid": kid, "x": _b64(point[:32]), "y": _b64(point[32:])}


def supa_token(sub: str = "user-a", phone: str = "919876543210", sk: ecdsa.SigningKey = _SK, kid: str = KID, **over) -> str:
    now = int(time.time())
    claims = {"iss": ISS, "aud": "authenticated", "role": "authenticated", "sub": sub, "phone": phone,
              "iat": now, "exp": now + 3600, **over}
    head = _b64(json.dumps({"alg": "ES256", "kid": kid, "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = sk.sign(f"{head}.{body}".encode(), hashfunc=hashlib.sha256, sigencode=sigencode_string)
    return f"{head}.{body}.{_b64(sig)}"


@pytest.fixture(autouse=True)
def _keys():
    supa.set_keys([_jwk(_SK, KID)])


def install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def sign_in(c: TestClient, h: dict, token: str) -> tuple[int, dict, dict]:
    r = c.post("/api/app/v1/auth/supabase", json={"accessToken": token}, headers=h)
    return r.status_code, r.json(), {"Authorization": f"Bearer {r.json().get('access_token')}"}


PATIENT = {"name": "Ravi", "relation": "self", "allergies": [], "conditions": [], "medicines": []}


def test_first_sign_in_keeps_this_phones_data_and_the_number():
    c = fresh_client()
    h = install(c)
    assert c.put("/api/app/v1/me/patients/p1", json=PATIENT, headers=h).status_code == 200
    status, body, h2 = sign_in(c, h, supa_token())
    assert status == 200, body
    assert body["phone"] == "9876543210" and body["switched"] is False
    assert [p["id"] for p in c.get("/api/app/v1/me/patients", headers=h2).json()["data"]] == ["p1"]


def test_same_person_on_a_new_phone_gets_their_account_back():
    c = fresh_client()
    _, first, h_a = sign_in(c, install(c), supa_token())
    c.put("/api/app/v1/me/patients/p1", json=PATIENT, headers=h_a)
    status, body, h_b = sign_in(c, install(c), supa_token())  # a second install, same person
    assert status == 200 and body["switched"] is True and body["install_id"] == first["install_id"]
    assert [p["id"] for p in c.get("/api/app/v1/me/patients", headers=h_b).json()["data"]] == ["p1"]


def test_another_person_on_a_shared_phone_gets_an_account_of_their_own():
    c = fresh_client()
    h = install(c)
    _, a, h_a = sign_in(c, h, supa_token("user-a"))
    c.put("/api/app/v1/me/patients/p1", json=PATIENT, headers=h_a)
    status, b, h_b = sign_in(c, h_a, supa_token("user-b", phone="919000000001"))
    assert status == 200 and b["install_id"] != a["install_id"] and b["phone"] == "9000000001"
    assert c.get("/api/app/v1/me/patients", headers=h_b).json()["data"] == []


@pytest.mark.parametrize("token", [
    supa_token(sk=_OTHER),                          # signed with a key that is not the project's
    supa_token(kid="unknown-key"),
    supa_token(exp=int(time.time()) - 120),         # expired
    supa_token(iss="https://evil.example/auth/v1"),  # another project
    supa_token(aud="something-else"),
    supa_token(role="anon"),                        # the publishable key's own token, no person behind it
    "not.a.token-at-all-xxxxxxxx",
])
def test_bad_tokens_are_refused(token):
    c = fresh_client()
    h = install(c)
    r = c.post("/api/app/v1/auth/supabase", json={"accessToken": token}, headers=h)
    assert r.status_code == 403, r.text
    assert "message" in r.json()


def test_needs_an_install_token_and_staff_cannot_use_it():
    from helpers import H
    c = fresh_client()
    bad = {"Authorization": "Bearer nope"}
    assert c.post("/api/app/v1/auth/supabase", json={"accessToken": supa_token()}, headers=bad).status_code == 401
    assert c.post("/api/app/v1/auth/supabase", json={"accessToken": supa_token()}, headers=H(c, "admin")).status_code == 403


def test_off_when_no_project_is_configured(monkeypatch):
    monkeypatch.setattr(config, "LOGIN_SUPABASE_URL", "")
    c = fresh_client()
    r = c.post("/api/app/v1/auth/supabase", json={"accessToken": supa_token()}, headers=install(c))
    assert r.status_code == 503


def test_delete_my_data_unlinks_the_number_so_it_starts_fresh():
    c = fresh_client()
    _, first, h_a = sign_in(c, install(c), supa_token())
    c.put("/api/app/v1/me/patients/p1", json=PATIENT, headers=h_a)
    assert c.delete("/api/app/v1/me", headers=h_a).status_code == 200
    status, again, h_new = sign_in(c, install(c), supa_token())
    assert status == 200 and again["install_id"] != first["install_id"]
    assert c.get("/api/app/v1/me/patients", headers=h_new).json()["data"] == []


def test_booking_carries_the_verified_number_not_the_typed_one():
    from helpers import H
    from test_customer_app import ADDRESS, NOW, P, _slot
    from app.db import clock_override
    c = fresh_client()
    _, _, h = sign_in(c, install(c), supa_token(phone="919876543210"))
    with clock_override(NOW):
        slot = _slot(c, h)[0]
        body = {"option": "generalPhysician", "patientId": None, "patientName": "Demo Patient", "address": ADDRESS,
                "slot": slot, "paymentMode": "payLater", "notes": None, "contactPhone": "+91 90000 00003"}
        r = c.post(f"{P}/bookings", json=body, headers=h)
        assert r.status_code in (200, 201), r.text
        staff = c.get(f"/api/bookings/{r.json()['id']}", headers=H(c, "asha"))
    assert staff.json()["contactPhone"] == "9876543210"
