"""Phone sign-in through Firebase: the app swaps the Firebase ID token (RS256) for this server's token.
Tokens are signed here with a test key installed in place of Google's; nothing goes to the network."""

import time

import pytest

from app import auth, config
from app import firebase_auth as fb
from app.db import conn
from helpers import H, fresh_client, responder_ids
from tools.firebase_test_token import b64, id_token, jwk, make_key, sign

KID = "test-key-1"
PROJECT = config.FIREBASE_PROJECT_ID
PHONE = "+919845011111"
_KEY = make_key()
_OTHER = make_key()
NO_TOKEN = {"Authorization": ""}


@pytest.fixture(autouse=True)
def _keys():
    fb.set_keys([jwk(_KEY, KID)])
    auth.reset_firebase_throttle()


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def add_crew(c, vehicle="AMB-02", phone="98450 11111", role="DRIVER", name="Demo Driver"):
    body = {"name": name, "phone": phone, "responder_id": responder_ids(c)[vehicle], "crew_role": role}
    r = c.post("/api/admin/riders", json=body, headers=H(c, "admin"))
    assert r.status_code == 201, r.text
    return r.json()


def token(phone=PHONE, key=_KEY, kid=KID, **over):
    return id_token(key, kid, PROJECT, phone, **over)


def sign_in(c, id_token_text):
    return c.post("/api/auth/firebase", json={"id_token": id_token_text}, headers=NO_TOKEN)


def auth_events():  # direct DB: the sign-in log has no API of its own (the same way tests/test_auth.py reads it)
    return [dict(r) for r in conn().execute("SELECT * FROM auth_events ORDER BY id").fetchall()]


# ---------------------------------------------------------------- signing in

def test_a_registered_driver_signs_in_as_their_ambulance(c):
    rider = add_crew(c)
    r = sign_in(c, token())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer" and body["must_change_password"] is False
    assert body["user"]["role"] == "RESPONDER" and body["user"]["responder_id"] == responder_ids(c)["AMB-02"]
    assert body["user"]["rider"]["id"] == rider["id"]
    h = {"Authorization": f"Bearer {body['access_token']}"}
    me = c.get("/api/crew/me", headers=h)
    assert me.status_code == 200, me.text
    assert c.post("/api/auth/refresh", headers=h).status_code == 200


def test_the_answer_has_the_same_shape_as_the_code_sign_in(c):
    add_crew(c)
    auth.reset_code_throttle()
    code = c.post("/api/auth/otp/request", json={"phone": "98450 11111"}, headers=NO_TOKEN).json()["dev_code"]
    by_code = c.post("/api/auth/otp/verify", json={"phone": "98450 11111", "code": code}, headers=NO_TOKEN).json()
    by_firebase = sign_in(c, token()).json()
    assert set(by_firebase) == set(by_code) and by_firebase["user"] == by_code["user"]


def test_a_number_nobody_registered_is_refused(c):
    r = sign_in(c, token("+919000012345"))
    assert r.status_code == 403 and "not registered" in r.json()["detail"]


def test_a_deactivated_rider_is_refused_and_their_token_stops_working(c):
    rider = add_crew(c)
    first = sign_in(c, token())
    h = {"Authorization": f"Bearer {first.json()['access_token']}"}
    r = c.post(f"/api/admin/riders/{rider['id']}/deactivate", headers=H(c, "admin"))
    assert r.status_code == 200, r.text
    assert sign_in(c, token()).status_code == 403
    assert c.get("/api/me", headers=h).status_code == 401


# ---------------------------------------------------------------- tokens that must not work

@pytest.mark.parametrize("over", [
    {"aud": "another-project"},
    {"iss": "https://securetoken.google.com/another-project"},
    {"iss": f"https://accounts.google.com/{PROJECT}"},
    {"exp": int(time.time()) - 600},
    {"iat": int(time.time()) + 600},
    {"auth_time": int(time.time()) + 600},
    {"auth_time": int(time.time()) - (config.FIREBASE_LOGIN_MAX_AGE_DAYS * 86400 + 600)},
    {"auth_time": "now"},
    {"exp": True},
    {"sub": ""},
    {"phone_number": None},
    {"phone_number": "12"},
    {"firebase": {"sign_in_provider": "password"}},
    {"firebase": {"sign_in_provider": "anonymous"}},
    {"firebase": "phone"},
])
def test_a_token_with_a_wrong_claim_is_refused(c, over):
    add_crew(c)
    r = sign_in(c, token(**over))
    assert r.status_code == 401, r.text


def test_a_sign_in_from_within_the_last_thirty_days_still_works(c):
    add_crew(c)
    almost = int(time.time()) - (config.FIREBASE_LOGIN_MAX_AGE_DAYS * 86400 - 600)
    assert sign_in(c, token(auth_time=almost)).status_code == 200


def test_a_token_signed_with_another_key_is_refused(c):
    add_crew(c)
    assert sign_in(c, token(key=_OTHER)).status_code == 401           # our key id, somebody else's key
    assert sign_in(c, token(key=_OTHER, kid="unknown")).status_code == 401


def test_a_changed_or_broken_token_is_refused(c):
    add_crew(c)
    head, body, sig = token().split(".")
    other_body = token("+919000012345").split(".")[1]
    for bad in (f"{head}.{other_body}.{sig}", f"{head}.{body}.{sig[:-4]}AAAA", f"{head}.{body}.", f"{head}.{body}",
                "not-a-token-at-all-not-a-token", f"{head}.{body}.{b64(b'x' * 256)}", f"{head}.{body}.{b64(bytes(256))}",
                f"{head}.{body}.{b64(b'\xff' * 256)}"):
        assert sign_in(c, bad).status_code == 401, bad


def test_an_unsigned_or_differently_signed_token_is_refused(c):
    add_crew(c)
    now = int(time.time())
    claims = {"iss": f"https://securetoken.google.com/{PROJECT}", "aud": PROJECT, "sub": "u", "auth_time": now, "iat": now,
              "exp": now + 3600, "phone_number": PHONE, "firebase": {"sign_in_provider": "phone"}}
    for alg in ("none", "HS256", "RS512"):
        assert sign_in(c, sign(_KEY, KID, claims, alg=alg)).status_code == 401, alg


def test_a_short_signing_key_is_never_trusted(c):
    add_crew(c)
    weak = make_key(1024)
    fb.set_keys([jwk(weak, "weak")])
    assert sign_in(c, token(key=weak, kid="weak")).status_code == 401


def test_a_dashboard_token_is_not_a_firebase_token(c):
    add_crew(c)
    ours = sign_in(c, token()).json()["access_token"]
    assert sign_in(c, ours).status_code == 401


# ---------------------------------------------------------------- server set-up, limits and the log

def test_without_a_firebase_project_the_sign_in_is_off(c, monkeypatch):
    add_crew(c)
    monkeypatch.setattr(config, "FIREBASE_PROJECT_ID", "")
    r = sign_in(c, token())
    assert r.status_code == 503 and "not set up" in r.json()["detail"]


def test_many_refused_sign_ins_from_one_address_are_slowed_down(c, monkeypatch):
    add_crew(c)
    monkeypatch.setattr(config, "FIREBASE_FAILS_PER_IP", 3)
    for _ in range(3):
        assert sign_in(c, token(aud="another-project")).status_code == 401
    r = sign_in(c, token())
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    auth.reset_firebase_throttle()
    assert sign_in(c, token()).status_code == 200


def test_good_sign_ins_are_not_counted_against_the_address(c, monkeypatch):
    add_crew(c)
    monkeypatch.setattr(config, "FIREBASE_FAILS_PER_IP", 3)
    for _ in range(6):
        assert sign_in(c, token()).status_code == 200


def test_every_outcome_is_in_the_sign_in_log_without_the_token(c):
    add_crew(c)
    good = token()
    sign_in(c, good)
    sign_in(c, token(aud="another-project"))
    sign_in(c, token("+919000012345"))
    rows = auth_events()
    reasons = [e["reason"] for e in rows]
    assert {"FIREBASE_OK", "FIREBASE_BAD_TOKEN", "FIREBASE_UNKNOWN_PHONE"} <= set(reasons)
    assert good not in str(rows) and good.split(".")[2] not in str(rows)


def test_the_body_is_checked(c):
    assert c.post("/api/auth/firebase", json={}, headers=NO_TOKEN).status_code == 422
    assert c.post("/api/auth/firebase", json={"id_token": "x" * 9000}, headers=NO_TOKEN).status_code == 422
