"""Ambulance crew: phone sign-in as DRIVER or PARAMEDIC, shifts, the vehicle check, and going on the board."""

import pytest

from app import auth
from app.permissions import Role
from helpers import DETAILS, USERS, H, case_in_state, fresh_client, responder_ids

DRIVER_PHONE = "98450 11111"
MEDIC_PHONE = "98450 22222"


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def add_crew(c, vehicle="AMB-02", phone=DRIVER_PHONE, role="DRIVER", name="Demo Driver"):
    body = {"name": name, "phone": phone, "responder_id": responder_ids(c)[vehicle], "crew_role": role, **DETAILS}
    r = c.post("/api/admin/riders", json=body, headers=H(c, "admin"))
    assert r.status_code == 201, r.text
    return r.json()


def sign_in(c, phone=DRIVER_PHONE):
    auth.reset_code_throttle()
    code = c.post("/api/auth/otp/request", json={"phone": phone}, headers={"Authorization": ""}).json()["dev_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}, headers={"Authorization": ""})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def answers(tpl, **override):
    """Every item OK (levels full), then the overrides: key=(status, value)."""
    out = []
    for item in tpl["items"]:
        status, value = override.get(item["key"], ("ok", 100 if item["input"] == "percent" else None))
        out.append({"key": item["key"], "status": status, "value": value})
    return out


def start(c, h, km=1200):
    r = c.post("/api/crew/shift/start", json={"odometer_km": km}, headers=h)
    assert r.status_code in (200, 201), r.text
    return r.json()


def check(c, h, shift, **override):
    tpl = c.get("/api/crew/checklist/template", headers=h).json()
    return c.post("/api/crew/checklist", json={"shift_id": shift["id"], "template_version": tpl["version"], "items": answers(tpl, **override)}, headers=h)


def go(c, h, vehicle, status="AVAILABLE"):
    return c.post(f"/api/responders/{vehicle}/status", json={"status": status}, headers=h)


# ---------------------------------------------------------------- roles in the rider admin

def test_crew_roles_belong_on_the_right_vehicle(c):
    driver = add_crew(c)
    assert driver["crew_role"] == "DRIVER" and driver["responder_code"] == "AMB-02"
    ids = responder_ids(c)
    admin = H(c, "admin")
    bad = c.post("/api/admin/riders", json={"name": "X", "phone": "98450 33333", "responder_id": ids["B-JAY-1"], "crew_role": "PARAMEDIC"}, headers=admin)
    assert bad.status_code == 400 and "not an ambulance" in bad.json()["detail"]
    rider = c.post("/api/admin/riders", json={"name": "Y", "phone": "98450 44444", "responder_id": ids["AMB-02"]}, headers=admin)
    assert rider.status_code == 400 and "not a bike" in rider.json()["detail"]  # no role given: a bike rider, as before
    assert c.patch(f"/api/admin/riders/{driver['id']}", json={"crew_role": "RIDER"}, headers=admin).status_code == 400
    moved = c.patch(f"/api/admin/riders/{driver['id']}", json={"crew_role": "PARAMEDIC"}, headers=admin)
    assert moved.status_code == 200 and moved.json()["crew_role"] == "PARAMEDIC"


def test_a_bike_rider_or_a_vehicle_password_is_not_crew(c):
    ids = responder_ids(c)
    c.post("/api/admin/riders", json={"name": "Bike Rider", "phone": "98450 55555", "responder_id": ids["B-JAY-1"]}, headers=H(c, "admin"))
    for h in (sign_in(c, "98450 55555"), H(c, "AMB-02")):
        r = c.get("/api/crew/me", headers=h)
        assert r.status_code == 409 and r.json()["code"] == "NOT_CREW"
    # The vehicle's own password sign-in (the simulator) still goes on the board without a shift.
    assert go(c, H(c, "AMB-02"), ids["AMB-02"]).json()["status"] == "AVAILABLE"


# ---------------------------------------------------------------- shift and check

def test_a_whole_shift(c):
    add_crew(c)
    h = sign_in(c)
    amb = responder_ids(c)["AMB-02"]
    me = c.get("/api/crew/me", headers=h).json()
    assert me["crew"]["name"] == "Demo Driver" and me["crew"]["crew_role"] == "DRIVER"
    assert me["vehicle"]["code"] == "AMB-02" and me["shift"] is None

    refused = go(c, h, amb)
    assert refused.status_code == 409 and refused.json()["code"] == "SHIFT_CLOSED"
    r = c.post("/api/crew/shift/start", json={"odometer_km": 1200}, headers=h)
    assert r.status_code == 201
    shift = r.json()
    assert shift["open"] and shift["responder_code"] == "AMB-02" and shift["odometer_start_km"] == 1200 and shift["checklist"] is None
    again = c.post("/api/crew/shift/start", json={}, headers=h)
    assert again.status_code == 200 and again.json()["id"] == shift["id"]  # pressed twice: still one shift

    refused = go(c, h, amb)
    assert refused.status_code == 409 and refused.json()["code"] == "CHECKLIST_INCOMPLETE"
    done = check(c, h, shift)
    assert done.status_code == 201 and done.json()["readiness"] == "READY" and done.json()["problems"] == []
    assert go(c, h, amb).json()["status"] == "AVAILABLE"
    assert c.get("/api/crew/me", headers=h).json()["shift"]["checklist"]["readiness"] == "READY"

    staff = c.get("/api/crew/shifts?open_only=true").json()  # the dispatcher sees who is on duty
    assert [(s["crew_name"], s["crew_role"], s["responder_code"], s["checklist"]["readiness"]) for s in staff] == [
        ("Demo Driver", "DRIVER", "AMB-02", "READY")
    ]

    ended = c.post("/api/crew/shift/end", json={"odometer_km": 1265, "note": "Shift done"}, headers=h)
    assert ended.status_code == 200 and not ended.json()["open"] and ended.json()["odometer_end_km"] == 1265
    assert ended.json()["end_reason"] == "ENDED_BY_CREW"
    assert c.get("/api/responders").json()  # still readable
    assert {r["code"]: r["status"] for r in c.get("/api/responders").json()}["AMB-02"] == "OFFLINE"  # nobody left on duty
    again = c.post("/api/crew/shift/end", json={"note": "Shift done"}, headers=h)
    assert again.status_code == 409 and again.json()["code"] == "SHIFT_CLOSED"


def test_the_server_decides_readiness(c):
    add_crew(c)
    h = sign_in(c)
    amb = responder_ids(c)["AMB-02"]
    shift = start(c, h)
    tpl = c.get("/api/crew/checklist/template", headers=h).json()
    assert "ventilator" not in {i["key"] for i in tpl["items"]}  # AMB-02 is BLS

    warn = check(c, h, shift, ac=("notOk", None))  # optional item
    assert warn.json()["readiness"] == "READY_WITH_WARNINGS" and warn.json()["problems"] == ["ac"]
    assert go(c, h, amb).json()["status"] == "AVAILABLE"

    low = check(c, h, shift, oxygen=("ok", 30))  # under the minimum of a required item
    assert low.json()["readiness"] == "NOT_READY" and low.json()["problems"] == ["oxygen"]
    assert {r["code"]: r["status"] for r in c.get("/api/responders").json()}["AMB-02"] == "OFFLINE"  # taken off the board
    refused = go(c, h, amb)
    assert refused.status_code == 409 and refused.json()["code"] == "VEHICLE_NOT_READY" and "oxygen" in refused.json()["detail"]

    assert check(c, h, shift).json()["readiness"] == "READY"
    assert go(c, h, amb).json()["status"] == "AVAILABLE"


def test_a_check_must_be_whole_current_and_for_the_open_shift(c):
    add_crew(c)
    h = sign_in(c)
    shift = start(c, h)
    tpl = c.get("/api/crew/checklist/template", headers=h).json()
    partial = [a for a in answers(tpl) if a["key"] != "aed"]
    r = c.post("/api/crew/checklist", json={"shift_id": shift["id"], "template_version": tpl["version"], "items": partial}, headers=h)
    assert r.status_code == 400 and "aed" in r.json()["detail"]
    r = c.post("/api/crew/checklist", json={"shift_id": shift["id"], "template_version": tpl["version"] - 1, "items": answers(tpl)}, headers=h)
    assert r.status_code == 409 and r.json()["code"] == "VERSION_CONFLICT"
    c.post("/api/crew/shift/end", json={"note": "Shift done"}, headers=h)
    r = check(c, h, shift)
    assert r.status_code == 409 and r.json()["code"] == "SHIFT_CLOSED"


def test_an_als_ambulance_checks_its_ventilator(c):
    add_crew(c, vehicle="AMB-01")
    h = sign_in(c)
    tpl = c.get("/api/crew/checklist/template", headers=h).json()
    assert next(i for i in tpl["items"] if i["key"] == "ventilator")["required"] is True


def test_driver_and_paramedic_share_the_ambulance(c):
    add_crew(c)
    add_crew(c, phone=MEDIC_PHONE, role="PARAMEDIC", name="Demo Paramedic")
    driver, medic = sign_in(c), sign_in(c, MEDIC_PHONE)
    amb = responder_ids(c)["AMB-02"]
    s1, s2 = start(c, driver), start(c, medic)
    assert s1["id"] != s2["id"]
    assert check(c, driver, s1).json()["readiness"] == "READY"
    assert go(c, driver, amb).json()["status"] == "AVAILABLE"
    c.post("/api/crew/shift/end", json={"note": "Shift done"}, headers=medic)
    assert {r["code"]: r["status"] for r in c.get("/api/responders").json()}["AMB-02"] == "AVAILABLE"  # the driver is still on duty


def test_no_shift_end_during_a_trip(c):
    add_crew(c)
    h = sign_in(c)
    amb = responder_ids(c)["AMB-02"]
    shift = start(c, h)
    check(c, h, shift)
    go(c, h, amb)
    case = case_in_state(c, "AMBULANCE_REQUESTED")
    assigned = c.post(f"/api/cases/{case['id']}/assign-ambulance", json={"responder_id": amb})
    assert assigned.status_code == 200 and assigned.json()["ambulance_code"] == "AMB-02"
    r = c.post("/api/crew/shift/end", json={"note": "Shift done"}, headers=h)
    assert r.status_code == 409 and r.json()["code"] == "ON_TRIP"


def test_deactivating_or_moving_crew_ends_their_shift(c):
    driver = add_crew(c)
    h = sign_in(c)
    shift = start(c, h)
    admin = H(c, "admin")
    moved = c.patch(f"/api/admin/riders/{driver['id']}", json={"responder_id": responder_ids(c)["AMB-04"]}, headers=admin)
    assert moved.status_code == 200
    old = next(s for s in c.get("/api/crew/shifts").json() if s["id"] == shift["id"])
    assert not old["open"] and old["end_reason"] == "MOVED_TO_OTHER_VEHICLE"


CREW_ROUTES = [("GET", "/api/crew/me"), ("POST", "/api/crew/shift/start"), ("POST", "/api/crew/shift/end"),
               ("GET", "/api/crew/checklist/template"), ("POST", "/api/crew/checklist")]


def test_only_responder_devices_reach_the_crew_endpoints(c):
    """Every role but a responder device (and admin) is refused; a responder that is not crew gets 409 NOT_CREW."""
    body = {"shift_id": 1, "template_version": 1, "items": []}
    for role, username in USERS.items():
        for method, path in CREW_ROUTES:
            r = c.request(method, path, json=body if method == "POST" else None, headers=H(c, username))
            if role in (Role.ADMIN, Role.RESPONDER):
                assert r.status_code == 409 and r.json()["code"] == "NOT_CREW", (role, path, r.text)
            else:
                assert r.status_code == 403, (role, path, r.status_code)
    assert c.get("/api/crew/checklists/999", headers=H(c, "vikram")).status_code == 404
    assert c.get("/api/crew/checklists/999", headers=H(c, "B-EC-1")).status_code == 403
