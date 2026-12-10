"""Who may do what: the role-by-endpoint matrix, per-record rules for device accounts, and route coverage."""

from dataclasses import dataclass
from typing import Callable

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.auth import FIELD_MOVES
from app.main import app
from app.permissions import PERMISSIONS, Role
from app.state_machine import TRANSITIONS, Status
from helpers import SOS, USERS, H, case_in_state, fresh_client, responder_ids

R = Role
EVERYONE = set(Role)
STAFF_READERS = {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR, R.AUDITOR}
LOC = {"lat": 12.93, "lng": 77.58}


@dataclass
class Row:
    name: str
    setup: str                      # state the case is driven to before each (fresh) attempt
    method: str
    path: Callable[[dict], str]
    body: dict | None
    allowed: set                    # every other role must get exactly 403


def to(status):
    return {"to": status}


ROWS = [
    Row("GET /me", "NEW", "GET", lambda x: "/api/me", None, EVERYONE),
    Row("GET /meta", "NEW", "GET", lambda x: "/api/meta", None, EVERYONE),
    Row("GET /areas", "NEW", "GET", lambda x: "/api/areas", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("GET /hospitals", "NEW", "GET", lambda x: "/api/hospitals", None,
        {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR, R.RESPONDER}),
    Row("GET /responders", "NEW", "GET", lambda x: "/api/responders", None,
        {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR, R.RESPONDER}),
    Row("GET /stats", "NEW", "GET", lambda x: "/api/stats", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("GET /cases", "NEW", "GET", lambda x: "/api/cases", None, EVERYONE - {R.USER_APP}),
    Row("GET /cases/{id}", "NEW", "GET", lambda x: f"/api/cases/{x['case']}", None, STAFF_READERS),
    Row("GET candidates", "NEW", "GET", lambda x: f"/api/cases/{x['case']}/candidates?type=BIKE", None,
        {R.ADMIN, R.DISPATCH}),
    Row("POST /cases (app SOS)", "NEW", "POST", lambda x: "/api/cases", SOS, {R.ADMIN, R.DISPATCH, R.USER_APP}),
    Row("POST /cases (phone call)", "NEW", "POST", lambda x: "/api/cases", {**SOS, "source": "CALL"},
        {R.ADMIN, R.DISPATCH}),
    Row("POST /cases (preset priority)", "NEW", "POST", lambda x: "/api/cases", {**SOS, "priority": "CRITICAL"},
        {R.ADMIN, R.DISPATCH}),
    Row("POST triage", "NEW", "POST", lambda x: f"/api/cases/{x['case']}/triage", {"priority": "HIGH"},
        {R.ADMIN, R.DISPATCH}),
    Row("POST assign-bike", "TRIAGED", "POST", lambda x: f"/api/cases/{x['case']}/assign-bike", {},
        {R.ADMIN, R.DISPATCH}),
    Row("POST request-ambulance", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/request-ambulance", None,
        {R.ADMIN, R.DISPATCH}),
    Row("POST assign-ambulance", "TRIAGED", "POST", lambda x: f"/api/cases/{x['case']}/assign-ambulance", {},
        {R.ADMIN, R.DISPATCH}),
    Row("POST assign-hospital", "NEW", "POST", lambda x: f"/api/cases/{x['case']}/assign-hospital",
        {"hospital_id": 2}, {R.ADMIN, R.DISPATCH, R.OPERATIONS}),
    Row("transition -> CANCELLED", "NEW", "POST", lambda x: f"/api/cases/{x['case']}/transition", to("CANCELLED"),
        {R.ADMIN, R.DISPATCH}),
    Row("transition -> HANDED_OVER", "AT_HOSPITAL", "POST", lambda x: f"/api/cases/{x['case']}/transition",
        to("HANDED_OVER"), {R.ADMIN, R.DISPATCH, R.OPERATIONS}),  # hosp-7 is not this case's hospital
    Row("transition -> CLOSED", "HANDED_OVER", "POST", lambda x: f"/api/cases/{x['case']}/transition", to("CLOSED"),
        {R.ADMIN, R.DISPATCH, R.OPERATIONS}),
    Row("POST another responder's location", "NEW", "POST", lambda x: f"/api/responders/{x['jay2']}/location", LOC,
        {R.ADMIN}),
    Row("POST another responder's status", "NEW", "POST", lambda x: f"/api/responders/{x['jay2']}/status",
        {"status": "OFFLINE"}, {R.ADMIN, R.DISPATCH}),
    Row("POST /dev/reset", "NEW", "POST", lambda x: "/api/dev/reset", None, {R.ADMIN}),
]


def _prepare(c, setup):
    assert c.post("/api/dev/reset", headers=H(c, USERS[R.ADMIN])).status_code == 200
    return {"case": case_in_state(c, setup)["id"], "jay2": responder_ids(c)["B-JAY-2"]}


@pytest.mark.parametrize("row", ROWS, ids=[r.name for r in ROWS])
def test_permission_matrix(row):
    """Every role against this endpoint: allowed roles succeed (2xx), every other role gets exactly 403."""
    c = fresh_client()
    ctx, dirty = None, True
    for role, username in USERS.items():
        if dirty:  # an allowed call may have changed the case, so start the next role from a clean state
            ctx, dirty = _prepare(c, row.setup), False
        r = c.request(row.method, row.path(ctx), json=row.body, headers=H(c, username))
        if role in row.allowed:
            assert 200 <= r.status_code < 300, f"{row.name}: {role.value} should be allowed, got {r.status_code} {r.text}"
            dirty = row.method != "GET"
        else:
            assert r.status_code == 403, f"{row.name}: {role.value} should be refused, got {r.status_code} {r.text}"


def test_admin_holds_every_permission_other_roles_never_do():
    assert PERMISSIONS[R.ADMIN] == {"*"}
    for role in set(Role) - {R.ADMIN}:
        assert "*" not in PERMISSIONS[role]
        assert "dev.reset" not in PERMISSIONS[role]


# ---------------------------------------------------------------- every route is guarded

PUBLIC = {("GET", "/api/health"), ("POST", "/api/auth/login")}


def test_every_api_route_requires_a_token():
    c = TestClient(app)  # no default credentials
    checked = 0
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        path = route.path.replace("{case_id}", "1").replace("{responder_id}", "1")
        for method in route.methods:
            if (method, route.path) in PUBLIC:
                continue
            r = c.request(method, path, json={})
            assert r.status_code == 401, f"{method} {route.path} answered {r.status_code} without a token"
            checked += 1
    assert checked >= 18  # guards against this test silently checking nothing


def test_the_only_open_endpoints_are_health_and_login():
    open_routes = set()
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api"):
            for method in route.methods:
                if not route.dependant.dependencies:
                    open_routes.add((method, route.path))
    assert open_routes == PUBLIC


def test_field_moves_are_real_state_machine_edges():
    for vehicle, moves in FIELD_MOVES.items():
        for current, targets in moves.items():
            assert targets <= TRANSITIONS[current], f"{vehicle}: {current} -> {targets - TRANSITIONS[current]}"
        forbidden = {Status.CANCELLED, Status.DUPLICATE, Status.HANDED_OVER, Status.CLOSED}
        assert not forbidden & {t for ts in moves.values() for t in ts}


# ---------------------------------------------------------------- device accounts: per-record rules

def test_a_responder_cannot_act_on_another_responders_case():
    c = fresh_client()
    ids = responder_ids(c)
    dispatch = H(c, "asha")
    cid = c.post("/api/cases", json=SOS, headers=dispatch).json()["id"]
    c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}, headers=dispatch)
    assigned = c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": ids["B-JAY-1"]}, headers=dispatch)
    assert assigned.status_code == 200

    me, other = H(c, "B-JAY-1"), H(c, "B-JAY-2")
    step = lambda hdr, status: c.post(f"/api/cases/{cid}/transition", json=to(status), headers=hdr)  # noqa: E731
    status_now = lambda: c.get(f"/api/cases/{cid}", headers=dispatch).json()["status"]  # noqa: E731

    # What each device can see: its own case only.
    assert [x["id"] for x in c.get("/api/cases", headers=me).json()] == [cid]
    assert c.get("/api/cases", headers=other).json() == []
    assert c.get(f"/api/cases/{cid}", headers=me).status_code == 200
    assert c.get(f"/api/cases/{cid}", headers=other).status_code == 403
    assert [r["code"] for r in c.get("/api/responders", headers=other).json()] == ["B-JAY-2"]  # itself only

    # The other bike cannot move the case, and the failed attempt changes nothing.
    assert step(other, "BIKE_EN_ROUTE").status_code == 403
    assert status_now() == "BIKE_ASSIGNED"

    # Nor can it post locations or status for the assigned bike; the assigned bike can post its own.
    assert c.post(f"/api/responders/{ids['B-JAY-1']}/location", json=LOC, headers=other).status_code == 403
    assert c.post(f"/api/responders/{ids['B-JAY-1']}/status", json={"status": "OFFLINE"}, headers=other).status_code == 403
    assert c.post(f"/api/responders/{ids['B-JAY-1']}/location", json=LOC, headers=me).status_code == 200
    assert c.post(f"/api/responders/{ids['B-JAY-2']}/location", json=LOC, headers=me).status_code == 403

    # The assigned bike moves its own case, and the audit trail names it.
    assert step(me, "BIKE_EN_ROUTE").status_code == 200
    assert c.get(f"/api/cases/{cid}", headers=dispatch).json()["events"][-1]["actor"] == "bike:B-JAY-1"

    # ...but only with moves that belong to a bike at this stage: no cancelling, no ambulance or hospital steps.
    for forbidden in ("CANCELLED", "DUPLICATE", "AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL",
                      "HANDED_OVER", "CLOSED", "AMBULANCE_REQUESTED", "TRIAGED"):
        assert step(me, forbidden).status_code == 403, forbidden
    assert status_now() == "BIKE_EN_ROUTE"

    assert step(me, "BIKE_ON_SCENE").status_code == 200
    assert step(me, "AMBULANCE_REQUESTED").status_code == 200  # the bike decides transport is needed


def test_ambulance_crew_and_bike_each_keep_to_their_own_phase():
    c = fresh_client()
    ids = responder_ids(c)
    dispatch = H(c, "asha")
    case = case_in_state(c, "AMBULANCE_REQUESTED")
    cid = case["id"]
    bike_user = case["bike_code"]  # a responder device's username is its code
    assert c.post(f"/api/cases/{cid}/assign-ambulance", json={"responder_id": ids["AMB-01"]}, headers=dispatch).status_code == 200

    bike, amb, other_amb = H(c, bike_user), H(c, "AMB-01"), H(c, "AMB-02")
    step = lambda hdr, status: c.post(f"/api/cases/{cid}/transition", json=to(status), headers=hdr)  # noqa: E731

    # The bike is still on the case, but accepting or declining the ambulance job is not its call.
    assert c.get("/api/cases", headers=bike).json()[0]["id"] == cid
    assert step(bike, "AMBULANCE_EN_ROUTE").status_code == 403
    assert step(bike, "AMBULANCE_REQUESTED").status_code == 403
    assert step(other_amb, "AMBULANCE_EN_ROUTE").status_code == 403   # a different ambulance
    assert c.get("/api/cases", headers=other_amb).json() == []

    assert step(amb, "AMBULANCE_EN_ROUTE").status_code == 200
    assert c.get(f"/api/cases/{cid}", headers=dispatch).json()["events"][-1]["actor"] == "ambulance:AMB-01"
    assert step(amb, "PATIENT_PICKED_UP").status_code == 200

    # Pickup frees the bike: it no longer sees or touches the case.
    assert c.get("/api/cases", headers=bike).json() == []
    assert c.get(f"/api/cases/{cid}", headers=bike).status_code == 403
    assert step(bike, "AT_HOSPITAL").status_code == 403

    assert step(amb, "AT_HOSPITAL").status_code == 200
    assert step(amb, "HANDED_OVER").status_code == 403  # the hospital confirms handover, not the crew
    assert step(amb, "CLOSED").status_code == 403


def test_hospital_confirms_handover_only_for_cases_routed_to_it():
    c = fresh_client()
    case = case_in_state(c, "AT_HOSPITAL")
    cid, hid = case["id"], case["hospital_id"]
    mine, other = H(c, f"hosp-{hid}"), H(c, f"hosp-{hid % 7 + 1}")
    step = lambda hdr, status: c.post(f"/api/cases/{cid}/transition", json=to(status), headers=hdr)  # noqa: E731

    assert [x["id"] for x in c.get("/api/cases", headers=mine).json()] == [cid]
    assert c.get("/api/cases", headers=other).json() == []
    assert c.get(f"/api/cases/{cid}", headers=mine).status_code == 200
    assert c.get(f"/api/cases/{cid}", headers=other).status_code == 403

    assert step(other, "HANDED_OVER").status_code == 403
    assert step(mine, "CLOSED").status_code == 403                 # closing belongs to operations / dispatch
    assert step(mine, "CANCELLED").status_code == 403
    assert step(mine, "HANDED_OVER").status_code == 200
    assert c.get(f"/api/cases/{cid}", headers=H(c, "asha")).json()["events"][-1]["actor"] == f"hospital:hosp-{hid}"
    assert step(H(c, "vikram"), "CLOSED").status_code == 200       # operations closes it


def test_hospital_handover_still_obeys_the_state_machine():
    c = fresh_client()
    case = case_in_state(c, "PATIENT_PICKED_UP")  # not at the hospital yet
    r = c.post(f"/api/cases/{case['id']}/transition", json=to("HANDED_OVER"), headers=H(c, f"hosp-{case['hospital_id']}"))
    assert r.status_code == 409 and "Cannot move case" in r.json()["detail"]  # allowed to try; the lifecycle says no


def test_user_app_can_only_raise_an_app_sos():
    c = fresh_client()
    app_user = H(c, "demo-app")
    r = c.post("/api/cases", json=SOS, headers=app_user)
    assert r.status_code == 201
    assert r.json()["source"] == "APP" and r.json()["events"][0]["actor"] == "user-app:demo-app"
    assert c.post("/api/cases", json={**SOS, "source": "CALL"}, headers=app_user).status_code == 403
    assert c.post("/api/cases", json={**SOS, "priority": "CRITICAL"}, headers=app_user).status_code == 403
    cid = r.json()["id"]
    assert c.get("/api/cases", headers=app_user).status_code == 403
    assert c.get(f"/api/cases/{cid}", headers=app_user).status_code == 403
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}, headers=app_user).status_code == 403
    assert c.post(f"/api/cases/{cid}/transition", json=to("CANCELLED"), headers=app_user).status_code == 403


def test_read_only_roles_cannot_change_anything():
    c = fresh_client()
    cid = case_in_state(c, "NEW")["id"]
    writes = [
        ("POST", f"/api/cases/{cid}/triage", {"priority": "HIGH"}),
        ("POST", f"/api/cases/{cid}/transition", to("CANCELLED")),
        ("POST", f"/api/cases/{cid}/assign-hospital", {"hospital_id": 1}),
        ("POST", "/api/cases", SOS),
    ]
    for user in ("dr.rao", "auditor"):
        for method, path, body in writes:
            assert c.request(method, path, json=body, headers=H(c, user)).status_code == 403, (user, path)
    # Doctors see cases but not the fleet or stats; auditors see both.
    assert c.get("/api/responders", headers=H(c, "dr.rao")).status_code == 403
    assert c.get("/api/responders", headers=H(c, "auditor")).status_code == 200
