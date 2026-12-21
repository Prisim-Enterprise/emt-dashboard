"""Admin > Connected apps: see the field apps, disconnect one with a reason, connect it again; every change is logged."""

from app import config
from app.db import conn
from helpers import PASSWORD, H, fresh_client, responder_ids

URL = "/api/admin/connected-apps"


def apps(c):
    r = c.get(URL, headers=H(c, "admin"))
    assert r.status_code == 200
    return r.json()


def find(c, name):
    return next(a for a in apps(c)["apps"] if a["name"] == name)


def test_the_list_shows_user_bike_and_ambulance_apps_but_no_staff():
    c = fresh_client()
    body = apps(c)
    kinds = {a["app"] for a in body["apps"]}
    assert kinds == {"USER", "BIKER", "AMBULANCE"}
    names = {a["name"] for a in body["apps"]}
    assert "demo-app" in names and "B-JAY-2" in names and not names & {"admin", "asha", "dr.rao"}
    assert all(a["disconnected"] is False for a in body["apps"]) and body["log"] == []


def test_only_an_admin_may_look_or_change():
    c = fresh_client()
    app_id = find(c, "B-JAY-2")["id"]
    for who in ("asha", "dr.rao", "B-JAY-2", "demo-app"):
        assert c.get(URL, headers=H(c, who)).status_code == 403
        assert c.post(f"{URL}/{app_id}/disconnect", json={"reason": "not allowed to do this"}, headers=H(c, who)).status_code == 403
        assert c.post(f"{URL}/{app_id}/connect", headers=H(c, who)).status_code == 403
    assert find(c, "B-JAY-2")["disconnected"] is False


def test_a_reason_is_needed_to_disconnect():
    c = fresh_client()
    app_id = find(c, "B-JAY-2")["id"]
    admin = H(c, "admin")
    assert c.post(f"{URL}/{app_id}/disconnect", headers=admin).status_code == 422
    assert c.post(f"{URL}/{app_id}/disconnect", json={"reason": ""}, headers=admin).status_code == 422
    assert c.post(f"{URL}/{app_id}/disconnect", json={"reason": "   x  "}, headers=admin).status_code == 400
    assert find(c, "B-JAY-2")["disconnected"] is False and apps(c)["log"] == []


def test_a_disconnected_crew_app_is_refused_everywhere_until_connected_again():
    c = fresh_client()
    admin, bike = H(c, "admin"), H(c, "B-JAY-2")
    rid = responder_ids(c)["B-JAY-2"]
    assert c.post(f"/api/responders/{rid}/status", json={"status": "AVAILABLE"}, headers=bike).status_code == 200
    app_id = find(c, "B-JAY-2")["id"]

    r = c.post(f"{URL}/{app_id}/disconnect", json={"reason": "Phone reported lost by the rider"}, headers=admin)
    assert r.status_code == 200
    out = r.json()
    assert out["disconnected"] and out["disconnect_reason"] == "Phone reported lost by the rider" and out["disconnected_by"] == "admin:admin"

    refused = c.get("/api/me", headers=bike)  # the token it already holds
    assert refused.status_code == 403 and refused.json()["detail"] == "This app has been disconnected by the control room"
    again = c.post("/api/auth/login", json={"username": "B-JAY-2", "password": PASSWORD})  # signing in again does not help
    assert again.status_code == 403 and "disconnected" in again.json()["detail"]
    vehicle = next(v for v in c.get("/api/responders", headers=admin).json() if v["id"] == rid)
    assert vehicle["status"] == "OFFLINE"  # dispatch is not offered a vehicle nobody can answer for
    assert c.post(f"{URL}/{app_id}/disconnect", json={"reason": "a second time"}, headers=admin).status_code == 400

    assert c.post(f"{URL}/{app_id}/connect", headers=admin).json()["disconnected"] is False
    assert c.get("/api/me", headers=bike).status_code == 200
    assert c.post("/api/auth/login", json={"username": "B-JAY-2", "password": PASSWORD}).status_code == 200
    assert c.post(f"{URL}/{app_id}/connect", headers=admin).status_code == 400

    log = apps(c)["log"]
    assert [(e["action"], e["name"], e["app"], e["actor"], e["reason"]) for e in log] == [
        ("CONNECT", "B-JAY-2", "BIKER", "admin:admin", None),
        ("DISCONNECT", "B-JAY-2", "BIKER", "admin:admin", "Phone reported lost by the rider"),
    ]
    audit = conn().execute("SELECT action, actor FROM config_audit WHERE entity = 'app_connection' ORDER BY id").fetchall()  # direct DB
    assert [(a["action"], a["actor"]) for a in audit] == [("disconnect", "admin:admin"), ("connect", "admin:admin")]
    reasons = [e["reason"] for e in conn().execute("SELECT reason FROM auth_events WHERE username = 'B-JAY-2' ORDER BY id").fetchall()]
    assert "APP_DISCONNECTED" in reasons


def test_a_user_app_install_can_be_disconnected_and_connected():
    c = fresh_client()
    admin, phone = H(c, "admin"), H(c, "demo-app")
    app_id = find(c, "demo-app")["id"]
    assert c.get("/api/cases", headers=phone).status_code == 200
    assert c.post(f"{URL}/{app_id}/disconnect", json={"reason": "Repeated false SOS requests"}, headers=admin).status_code == 200
    r = c.get("/api/cases", headers=phone)
    assert r.status_code == 403 and "disconnected" in r.json()["detail"]
    assert c.post(f"{URL}/{app_id}/connect", headers=admin).status_code == 200
    assert c.get("/api/cases", headers=phone).status_code == 200


def test_an_install_blocked_on_the_old_page_shows_as_disconnected_and_can_be_connected_here():
    c = fresh_client()
    admin = H(c, "admin")
    reg = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={}).json()
    phone = {"Authorization": f"Bearer {reg['access_token']}"}
    app_id = reg["install_id"]
    assert c.post(f"/api/admin/installs/{app_id}/block", headers=admin).status_code == 200
    row = next(a for a in apps(c)["apps"] if a["id"] == app_id)
    assert row["disconnected"] is True and row["app"] == "USER" and row["registered_at"]
    assert c.post(f"{URL}/{app_id}/connect", headers=admin).status_code == 200
    assert c.get("/api/cases", headers=phone).status_code == 200


def test_a_crew_on_a_request_cannot_be_disconnected():
    c = fresh_client()
    admin = H(c, "admin")
    rid = responder_ids(c)["B-JAY-2"]
    case = c.post("/api/cases", json={"lat": 12.9260, "lng": 77.5850, "description": "demo test request", "source": "APP"}, headers=admin).json()
    conn().execute("UPDATE responders SET current_case_id = ?, status = 'BUSY' WHERE id = ?", (case["id"], rid))  # direct DB: the bike is on this request
    r = c.post(f"{URL}/{find(c, 'B-JAY-2')['id']}/disconnect", json={"reason": "Phone reported lost"}, headers=admin)
    assert r.status_code == 400 and case["code"] in r.json()["detail"]


def test_staff_accounts_cannot_be_disconnected_here():
    c = fresh_client()
    staff = conn().execute("SELECT id FROM users WHERE username = 'asha'").fetchone()["id"]  # direct DB
    assert c.post(f"{URL}/{staff}/disconnect", json={"reason": "not a field app"}, headers=H(c, "admin")).status_code == 404


def test_details_show_who_has_the_user_app_without_clinical_data():
    c = fresh_client()
    admin = H(c, "admin")
    reg = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={}).json()
    phone = {"Authorization": f"Bearer {reg['access_token']}"}
    app_id = reg["install_id"]
    P = "/api/app/v1/me/patients"
    assert c.put(f"{P}/p0", json={"name": "Demo Child", "relation": "child"}, headers=phone).status_code == 200
    assert c.put(f"{P}/p1", json={"name": "Demo Holder", "relation": "self", "bloodGroup": "B+", "allergies": ["demo allergy"]}, headers=phone).status_code == 200
    conn().execute(  # direct DB: the number a phone sign-in would have verified
        "INSERT INTO customer_accounts (supabase_user_id, install_id, phone, created_at, last_login_at) VALUES ('demo-uid', ?, '+910000000001', ?, ?)",
        (app_id, "2026-12-01T00:00:00.000+00:00", "2026-12-02T00:00:00.000+00:00"))

    row = next(a for a in apps(c)["apps"] if a["id"] == app_id)
    assert row["owner_name"] == "Demo Holder" and row["phone"] == "+910000000001"

    r = c.get(f"{URL}/{app_id}", headers=admin)
    assert r.status_code == 200
    d = r.json()
    assert d["app"] == "USER" and d["user"]["owner_name"] == "Demo Holder" and d["user"]["phone"] == "+910000000001"
    assert d["user"]["family_profiles"] == 2 and d["user"]["bookings"] == 0 and d["user"]["sos_sent"] == 0
    assert "B+" not in r.text and "demo allergy" not in r.text and "Demo Child" not in r.text  # identity only


def test_details_show_the_crew_member_and_vehicle_for_a_crew_login():
    c = fresh_client()
    admin = H(c, "admin")
    app_id = find(c, "B-JAY-2")["id"]
    assert c.put(f"/api/admin/users/{app_id}/profile", json={"phone": "+910000000002", "licence_number": "DEMO-LIC-1"}, headers=admin).status_code == 200
    d = c.get(f"{URL}/{app_id}", headers=admin).json()
    assert d["app"] == "BIKER" and d["crew"]["vehicle"]["code"] == "B-JAY-2"
    assert d["crew"]["profile"]["phone"] == "+910000000002" and d["crew"]["profile"]["licence_number"] == "DEMO-LIC-1"
    assert find(c, "B-JAY-2")["phone"] == "+910000000002"


def test_details_are_for_admins_only_and_not_for_staff_accounts():
    c = fresh_client()
    app_id = find(c, "B-JAY-2")["id"]
    for who in ("asha", "dr.rao", "B-JAY-2", "demo-app"):
        assert c.get(f"{URL}/{app_id}", headers=H(c, who)).status_code == 403
    staff = conn().execute("SELECT id FROM users WHERE username = 'asha'").fetchone()["id"]  # direct DB
    assert c.get(f"{URL}/{staff}", headers=H(c, "admin")).status_code == 404
