"""Bike and ambulance app logins are made by the dashboard team (Fleet page), never by the apps themselves."""

import json

from app.db import conn
from helpers import H, fresh_client, responder_ids


def new_vehicle(c, code, type_="BIKE", **extra):
    body = {"type": type_, "code": code, "area_id": 1, **extra}
    r = c.post("/api/admin/responders", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_admin_creates_a_vehicle_login_that_the_app_can_use_straight_away():
    c = fresh_client("admin")
    vid = new_vehicle(c, "B-NEW-1")

    r = c.post(f"/api/admin/responders/{vid}/login")
    assert r.status_code == 201, r.text
    made, password = r.json()["user"], r.json()["temporary_password"]
    assert made["username"] == "B-NEW-1" and made["role"] == "RESPONDER" and made["responder_id"] == vid
    assert made["display_name"] == "B-NEW-1 bike app" and made["active"] is True
    assert made["must_change_password"] is False  # the team keeps this password; the crew is handed it
    assert len(password) >= 12

    login = c.post("/api/auth/login", json={"username": "B-NEW-1", "password": password}, headers={"Authorization": ""})
    assert login.status_code == 200, login.text
    token = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = c.get("/api/me", headers=token).json()
    assert me["responder_id"] == vid and me["actor"] == "bike:B-NEW-1"
    assert c.post(f"/api/responders/{vid}/status", json={"status": "AVAILABLE"}, headers=token).status_code == 200


def test_an_ambulance_login_is_named_after_the_ambulance():
    c = fresh_client("admin")
    vid = new_vehicle(c, "AMB-77", "AMBULANCE", ambulance_level="BLS", operator="OWN")
    r = c.post(f"/api/admin/responders/{vid}/login")
    assert r.status_code == 201, r.text
    assert r.json()["user"]["display_name"] == "AMB-77 ambulance app"
    me = c.post("/api/auth/login", json={"username": "AMB-77", "password": r.json()["temporary_password"]}, headers={"Authorization": ""}).json()
    assert me["user"]["actor"] == "ambulance:AMB-77"


def test_one_login_per_vehicle_and_none_for_an_inactive_or_missing_vehicle():
    c = fresh_client("admin")
    jay1 = responder_ids(c)["B-JAY-1"]  # demo data already gives it a login
    r = c.post(f"/api/admin/responders/{jay1}/login")
    assert r.status_code == 400 and "already has an app login ('B-JAY-1')" in r.json()["detail"]

    vid = new_vehicle(c, "B-OFF-1")
    assert c.post(f"/api/admin/responders/{vid}/deactivate").status_code == 200
    r = c.post(f"/api/admin/responders/{vid}/login")
    assert r.status_code == 400 and "inactive" in r.json()["detail"]

    assert c.post("/api/admin/responders/99999/login").status_code == 404


def test_staff_admin_still_cannot_make_device_accounts_on_the_users_page():
    c = fresh_client("admin")
    r = c.post("/api/admin/users", json={"username": "x-dev", "display_name": "X", "role": "RESPONDER"})
    assert r.status_code in (400, 422)


def test_resetting_a_vehicle_login_does_not_force_a_change_but_a_person_must_change():
    c = fresh_client("admin")
    users = {u["username"]: u["id"] for u in c.get("/api/admin/users").json()}

    bike = c.post(f"/api/admin/users/{users['B-JAY-1']}/reset-password").json()
    assert bike["user"]["must_change_password"] is False
    login = c.post("/api/auth/login", json={"username": "B-JAY-1", "password": bike["temporary_password"]}, headers={"Authorization": ""})
    assert login.status_code == 200
    assert c.get("/api/cases", headers={"Authorization": f"Bearer {login.json()['access_token']}"}).status_code == 200

    person = c.post(f"/api/admin/users/{users['asha']}/reset-password").json()
    assert person["user"]["must_change_password"] is True


def test_the_new_login_is_audited_without_the_password():
    c = fresh_client("admin")
    vid = new_vehicle(c, "B-AUD-1")
    r = c.post(f"/api/admin/responders/{vid}/login").json()
    password, uid = r["temporary_password"], r["user"]["id"]
    rows = c.get(f"/api/admin/audit?entity=user&entity_id={uid}").json()
    assert [r["action"] for r in rows] == ["create"] and rows[0]["actor"] == "admin:admin"
    text = json.dumps(rows)
    assert password not in text and "password_hash" not in text


def test_only_user_admins_can_make_vehicle_logins():
    c = fresh_client("admin")
    vid = new_vehicle(c, "B-PERM-1")
    for who in ("asha", "vikram", "dr.rao", "auditor", "B-JAY-1"):
        assert c.post(f"/api/admin/responders/{vid}/login", headers=H(c, who)).status_code == 403


def test_admin_may_choose_the_password_of_a_vehicle_login():
    c = fresh_client("admin")
    vid = new_vehicle(c, "B-NEW-7")
    assert c.post(f"/api/admin/responders/{vid}/login", json={"password": "too-short"}).status_code == 422
    chosen = "demo-chosen-password-1"
    r = c.post(f"/api/admin/responders/{vid}/login", json={"password": chosen})
    assert r.status_code == 201, r.text
    assert r.json()["temporary_password"] == chosen and r.json()["user"]["must_change_password"] is False
    assert c.post("/api/auth/login", json={"username": "B-NEW-7", "password": chosen}, headers={"Authorization": ""}).status_code == 200
    assert chosen not in str([dict(x) for x in conn().execute("SELECT * FROM config_audit").fetchall()])  # never in the change log


def test_admin_may_choose_the_password_when_resetting_any_account():
    c = fresh_client("admin")
    users = {u["username"]: u["id"] for u in c.get("/api/admin/users").json()}
    chosen = "demo-reset-password-1"
    assert c.post(f"/api/admin/users/{users['B-JAY-1']}/reset-password", json={"password": "short"}).status_code == 422
    bike = c.post(f"/api/admin/users/{users['B-JAY-1']}/reset-password", json={"password": chosen}).json()
    assert bike["temporary_password"] == chosen and bike["user"]["must_change_password"] is False
    assert c.post("/api/auth/login", json={"username": "B-JAY-1", "password": chosen}, headers={"Authorization": ""}).status_code == 200
    person = c.post(f"/api/admin/users/{users['asha']}/reset-password", json={"password": chosen}).json()
    assert person["temporary_password"] == chosen and person["user"]["must_change_password"] is True
    signed = c.post("/api/auth/login", json={"username": "asha", "password": chosen}, headers={"Authorization": ""})
    assert signed.status_code == 200 and signed.json()["must_change_password"] is True
    assert chosen not in str([dict(x) for x in conn().execute("SELECT * FROM config_audit").fetchall()])  # never in the change log
