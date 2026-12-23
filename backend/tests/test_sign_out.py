"""Ending a token before it expires: signing out, and an admin's password reset. Through the HTTP API."""

import time

import jwt
import pytest

from app import config, security
from app.db import conn
from helpers import DETAILS, PASSWORD, H, fresh_client, responder_ids


@pytest.fixture
def c():
    client = fresh_client("admin")
    yield client
    client.__exit__(None, None, None)


def sign_in(c, username, password=PASSWORD):
    r = c.post("/api/auth/login", json={"username": username, "password": password}, headers={"Authorization": ""})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def me(c, headers):
    return c.get("/api/me", headers=headers).status_code


def test_signing_out_ends_that_token_and_no_other(c):
    base = conn().execute("SELECT COALESCE(MAX(id), 0) AS n FROM auth_events").fetchone()["n"]  # the log outlives resets
    first, second = sign_in(c, "asha"), sign_in(c, "asha")  # the same person on two computers
    r = c.post("/api/auth/logout", headers=first)
    assert r.status_code == 200 and r.json() == {"ok": True, "revoked": True}
    assert me(c, first) == 401 and c.post("/api/auth/refresh", headers=first).status_code == 401
    assert me(c, second) == 200
    with pytest.raises(Exception):
        with c.websocket_connect(f"/ws?token={first['Authorization'].split()[1]}") as ws:
            ws.receive_json()
    assert sign_in(c, "asha")  # signing in again works
    assert conn().execute("SELECT COUNT(*) FROM auth_events WHERE id > ? AND reason = 'SIGNED_OUT' AND username = 'asha'", (base,)).fetchone()[0] == 1


def test_a_customer_install_signs_out_too(c):
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={"Authorization": ""})
    install = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert me(c, install) == 200
    assert c.post("/api/auth/logout", headers=install).status_code == 200
    assert me(c, install) == 401


def test_an_admin_password_reset_ends_the_sessions_signed_in_with_the_old_password(c):
    users = {u["username"]: u["id"] for u in c.get("/api/admin/users").json()}
    old = sign_in(c, "dr.rao")
    temp = c.post(f"/api/admin/users/{users['dr.rao']}/reset-password").json()["temporary_password"]
    assert me(c, old) == 401  # whoever had the old password is out at once
    assert me(c, sign_in(c, "dr.rao", temp)) == 200
    # changing your own password keeps your session (the dashboard goes on with the same token)
    fresh = sign_in(c, "dr.rao", temp)
    assert c.post("/api/me/password", json={"current_password": temp, "new_password": "a-new-password-123"}, headers=fresh).status_code == 200
    assert me(c, fresh) == 200


def test_a_vehicle_reset_does_not_take_a_rider_off_a_mission(c):
    users = {u["username"]: u["id"] for u in c.get("/api/admin/users").json()}
    bike = responder_ids(c)["B-JAY-1"]
    assert c.post("/api/admin/riders", json={"name": "Test Rider", "phone": "98765 43210", "responder_id": bike, **DETAILS}).status_code == 201
    code = c.post("/api/auth/otp/request", json={"phone": "98765 43210"}, headers={"Authorization": ""}).json()["dev_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": "98765 43210", "code": code}, headers={"Authorization": ""})
    rider = {"Authorization": f"Bearer {r.json()['access_token']}"}
    vehicle = sign_in(c, "B-JAY-1")
    assert c.post(f"/api/admin/users/{users['B-JAY-1']}/reset-password").status_code == 200
    assert me(c, vehicle) == 401  # signed in with the vehicle's old password
    assert me(c, rider) == 200    # signed in with a phone code: the password was never used


def test_a_token_from_before_tokens_were_named_still_works_until_it_expires(c):
    asha = c.get("/api/me", headers=H(c, "asha")).json()["id"]
    now = int(time.time())
    older = jwt.encode({"sub": str(asha), "iat": now, "exp": now + 600}, security.jwt_secret(), algorithm=security.ALGORITHM)
    headers = {"Authorization": f"Bearer {older}"}
    assert me(c, headers) == 200
    r = c.post("/api/auth/logout", headers=headers)
    assert r.status_code == 200 and r.json()["revoked"] is False


def test_tokens_carry_an_id_and_the_account_version():
    token, _ = security.make_token(7, version=3)
    claims = security.read_claims(token)
    assert claims.user_id == 7 and claims.version == 3 and claims.jti and claims.rider_id is None
    assert security.read_claims(security.make_token(7)[0]).jti != claims.jti
