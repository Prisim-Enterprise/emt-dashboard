"""Who may do what: the role-by-endpoint matrix, per-record rules for device accounts, and route coverage."""

import re
from dataclasses import dataclass
from typing import Callable

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import config
from app.auth import FIELD_MOVES
from app.main import app
from app.permissions import PERMISSIONS, Role
from app.state_machine import TRANSITIONS, Status
from helpers import SOS, USERS, H, case_in_state, fresh_client, responder_ids

R = Role
EVERYONE = set(Role)
STAFF_READERS = {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR, R.AUDITOR}
MASTER_VIEWERS = {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}  # master.view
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
    return {"to": status, "outcome": "REFERRED"} if status == "CLOSED" else {"to": status}


ROWS = [
    Row("GET /me", "NEW", "GET", lambda x: "/api/me", None, EVERYONE),
    Row("GET /meta", "NEW", "GET", lambda x: "/api/meta", None, EVERYONE),
    Row("GET /realtime/token", "NEW", "GET", lambda x: "/api/realtime/token", None, EVERYONE),
    Row("GET /areas", "NEW", "GET", lambda x: "/api/areas", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("GET /hospitals", "NEW", "GET", lambda x: "/api/hospitals", None,
        {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR, R.RESPONDER}),
    Row("GET /responders", "NEW", "GET", lambda x: "/api/responders", None,
        {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR, R.RESPONDER}),
    Row("GET /stats", "NEW", "GET", lambda x: "/api/stats", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("GET /cases", "NEW", "GET", lambda x: "/api/cases", None, EVERYONE),
    Row("GET /overview", "NEW", "GET", lambda x: "/api/overview", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR, R.AUDITOR}),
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
    Row("POST doctor-decision", "NEW", "POST", lambda x: f"/api/cases/{x['case']}/doctor-decision", {"vehicle": "BIKE", "priority": "HIGH"},
        {R.ADMIN, R.DOCTOR}),
    Row("POST assign-bike", "TRIAGED", "POST", lambda x: f"/api/cases/{x['case']}/assign-bike", {},
        {R.ADMIN, R.DISPATCH}),
    Row("GET cases/nearby", "NEW", "GET", lambda x: "/api/cases/nearby?lat=12.926&lng=77.585", None, {R.ADMIN, R.DISPATCH}),
    # ---- hospital coordination (roadmap item 5). hosp-7 is not the case's hospital, so only an admin may answer for it.
    Row("GET hospital-options", "BIKE_ON_SCENE", "GET", lambda x: f"/api/cases/{x['case']}/hospital-options", None,
        {R.ADMIN, R.DISPATCH, R.OPERATIONS}),
    Row("POST prealert/accept", "AMBULANCE_ASSIGNED", "POST", lambda x: f"/api/cases/{x['case']}/prealert/accept", None, {R.ADMIN}),
    Row("POST prealert/decline", "AMBULANCE_ASSIGNED", "POST", lambda x: f"/api/cases/{x['case']}/prealert/decline",
        {"reason": "NO_BEDS"}, {R.ADMIN}),
    Row("POST clinical", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/clinical", {"assessment_note": "x"},
        {R.ADMIN, R.DISPATCH}),
    Row("POST treatment", "HANDED_OVER", "POST", lambda x: f"/api/cases/{x['case']}/treatment", {"status": "ADMITTED"}, {R.ADMIN, R.DOCTOR}),
    Row("POST patient", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/patient", {"name": "Demo Patient"}, {R.ADMIN, R.DISPATCH}),
    Row("POST vitals", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/vitals", {"pulse": 80}, {R.ADMIN}),
    Row("POST guidance", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/guidance", {"text": "Keep the airway open"}, {R.ADMIN, R.DOCTOR}),
    Row("POST body-marks", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/body-marks",
        {"region": "CHEST_L", "finding": "PAIN"}, {R.ADMIN, R.DOCTOR}),  # DELETE: see test_body_marks.py
    Row("GET history", "NEW", "GET", lambda x: f"/api/cases/{x['case']}/history", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR}),
    Row("GET chat", "BIKE_ON_SCENE", "GET", lambda x: f"/api/cases/{x['case']}/chat", None, STAFF_READERS),
    Row("POST chat", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/chat", {"text": "hello"}, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR}),
    Row("POST chat/call", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/chat/call",
        {"who": "Hospital desk", "outcome": "ANSWERED", "note": "bed ready"}, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.DOCTOR}),
    Row("POST chat/read", "BIKE_ON_SCENE", "POST", lambda x: f"/api/cases/{x['case']}/chat/read", None, STAFF_READERS),
    Row("GET chat/unread", "NEW", "GET", lambda x: "/api/chat/unread", None, STAFF_READERS),
    Row("GET reports/tat", "NEW", "GET", lambda x: "/api/reports/tat", None, {R.ADMIN, R.OPERATIONS, R.AUDITOR}),
    Row("GET reports/sla csv", "NEW", "GET", lambda x: "/api/reports/sla?format=csv", None, {R.ADMIN, R.OPERATIONS, R.AUDITOR}),
    Row("GET reports/outcomes", "NEW", "GET", lambda x: "/api/reports/outcomes", None, {R.ADMIN, R.OPERATIONS, R.AUDITOR}),
    Row("GET audit-log", "NEW", "GET", lambda x: "/api/audit-log", None, {R.ADMIN, R.AUDITOR}),
    Row("GET audit-log csv", "NEW", "GET", lambda x: "/api/audit-log?format=csv", None, {R.ADMIN, R.AUDITOR}),
    Row("POST auth/refresh", "NEW", "POST", lambda x: "/api/auth/refresh", None, EVERYONE),
    Row("POST auth/logout", "NEW", "POST", lambda x: "/api/auth/logout", None, EVERYONE),
    Row("POST me/push-token", "NEW", "POST", lambda x: "/api/me/push-token", {"token": "x" * 40}, {R.ADMIN, R.RESPONDER}),
    Row("POST me/push-token/remove", "NEW", "POST", lambda x: "/api/me/push-token/remove", {"token": "x" * 40}, {R.ADMIN, R.RESPONDER}),
    Row("GET admin/riders", "NEW", "GET", lambda x: "/api/admin/riders", None, {R.ADMIN}),
    Row("POST admin/riders", "NEW", "POST", lambda x: "/api/admin/riders",
        {"name": "Matrix", "phone": "9000000001", "responder_id": 1}, {R.ADMIN}),
    Row("GET admin/app", "NEW", "GET", lambda x: "/api/admin/app", None, {R.ADMIN}),
    Row("PUT admin/app/registration-key", "NEW", "PUT", lambda x: "/api/admin/app/registration-key", {"key": "a-new-registration-key"}, {R.ADMIN}),
    Row("GET admin/installs", "NEW", "GET", lambda x: "/api/admin/installs", None, {R.ADMIN}),
    Row("POST admin/installs/{id}/block", "NEW", "POST", lambda x: f"/api/admin/installs/{x['install']}/block", None, {R.ADMIN}),
    Row("POST admin/installs/{id}/unblock", "NEW", "POST", lambda x: f"/api/admin/installs/{x['install']}/unblock", None, {R.ADMIN}),
    Row("POST hospitals/{id}/beds", "NEW", "POST", lambda x: "/api/hospitals/1/beds", {"beds_available": 3}, {R.ADMIN}),
    Row("POST feedback", "CLOSED", "POST", lambda x: f"/api/cases/{x['case']}/feedback", {"rating": 5}, {R.ADMIN, R.DISPATCH}),
    Row("POST callers", "NEW", "POST", lambda x: f"/api/cases/{x['case']}/callers", {"description": "again"}, {R.ADMIN, R.DISPATCH}),
    Row("POST reassign", "BIKE_ASSIGNED", "POST", lambda x: f"/api/cases/{x['case']}/reassign", None, {R.ADMIN, R.DISPATCH}),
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
    # ---- customer app (/api/app/v1): app installs only, never staff
    Row("GET /bookings (staff)", "NEW", "GET", lambda x: "/api/bookings", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS}),
    Row("GET /patients (doctors)", "NEW", "GET", lambda x: "/api/patients", None, {R.ADMIN, R.DOCTOR}),
    Row("GET /app/v1/me/patients", "NEW", "GET", lambda x: "/api/app/v1/me/patients", None, {R.USER_APP}),
    Row("PUT /app/v1/me/patients/{id}", "NEW", "PUT", lambda x: "/api/app/v1/me/patients/p1",
        {"name": "Demo", "relation": "self"}, {R.USER_APP}),
    Row("GET /app/v1/bookings", "NEW", "GET", lambda x: "/api/app/v1/bookings", None, {R.USER_APP}),
    # POST /app/v1/bookings/{id}/feedback needs a finished visit, so its role checks are in test_booking_feedback
    Row("GET /app/v1/services", "NEW", "GET", lambda x: "/api/app/v1/services", None, {R.USER_APP}),
    # GET of a photo is 404 until one is uploaded, so its role checks are in test_caller_sos / test_customer_app
    Row("DELETE /app/v1/me/patients/{id}/photo", "NEW", "DELETE", lambda x: "/api/app/v1/me/patients/p1/photo", None, {R.USER_APP}),
    Row("GET /services (staff)", "NEW", "GET", lambda x: "/api/services", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS}),
    Row("PUT /services/{option}", "NEW", "PUT", lambda x: "/api/services/injection", {"priceInr": 450},
        {R.ADMIN, R.OPERATIONS}),
    Row("GET /app/v1/records", "NEW", "GET", lambda x: "/api/app/v1/records", None, {R.USER_APP}),
    Row("GET /app/v1/notifications", "NEW", "GET", lambda x: "/api/app/v1/notifications", None, {R.USER_APP}),
    # ---- master data, rules, users (roadmap item 2)
    Row("GET /divisions", "NEW", "GET", lambda x: "/api/divisions", None, MASTER_VIEWERS),
    Row("GET /wards", "NEW", "GET", lambda x: "/api/wards", None, MASTER_VIEWERS),
    Row("GET /specialties", "NEW", "GET", lambda x: "/api/specialties", None, MASTER_VIEWERS),
    Row("GET /doctors", "NEW", "GET", lambda x: "/api/doctors", None, MASTER_VIEWERS),
    Row("GET /partners", "NEW", "GET", lambda x: "/api/partners", None, MASTER_VIEWERS),
    Row("GET /rules", "NEW", "GET", lambda x: "/api/rules", None, MASTER_VIEWERS),
    Row("GET /alert-settings", "NEW", "GET", lambda x: "/api/alert-settings", None, MASTER_VIEWERS),
    Row("GET /areas?include_inactive", "NEW", "GET", lambda x: "/api/areas?include_inactive=true", None, MASTER_VIEWERS),
    Row("GET /hospitals?include_inactive", "NEW", "GET", lambda x: "/api/hospitals?include_inactive=true", None, MASTER_VIEWERS),
    Row("GET /responders?include_inactive", "NEW", "GET", lambda x: "/api/responders?include_inactive=true", None, MASTER_VIEWERS),
    Row("GET /admin/audit", "NEW", "GET", lambda x: "/api/admin/audit", None, {R.ADMIN, R.AUDITOR}),
    Row("GET /admin/users", "NEW", "GET", lambda x: "/api/admin/users", None, {R.ADMIN}),
    Row("GET /alerts", "NEW", "GET", lambda x: "/api/alerts", None, STAFF_READERS),
    Row("GET /cases/{id}/alerts", "NEW", "GET", lambda x: f"/api/cases/{x['case']}/alerts", None, STAFF_READERS),
    # Acknowledging needs alerts.ack AND being a recipient: the alert went to DISPATCH and OPERATIONS, not to ADMIN yet.
    Row("POST /alerts/{id}/acknowledge", "NEW", "POST", lambda x: f"/api/alerts/{x['alert']}/acknowledge", None,
        {R.DISPATCH, R.OPERATIONS}),
    Row("POST /dev/escalation/run", "NEW", "POST", lambda x: "/api/dev/escalation/run", {"advance_sec": 0}, {R.ADMIN}),
    Row("POST /admin/divisions", "NEW", "POST", lambda x: "/api/admin/divisions", {"name": "Matrix"}, {R.ADMIN}),
    Row("POST /admin/areas", "NEW", "POST", lambda x: "/api/admin/areas",
        {"name": "Matrixville", "division_id": 1, "lat": 12.9, "lng": 77.6}, {R.ADMIN}),
    Row("POST /admin/wards", "NEW", "POST", lambda x: "/api/admin/wards", {"area_id": 1, "name": "W", "number": 7}, {R.ADMIN}),
    Row("POST /admin/specialties", "NEW", "POST", lambda x: "/api/admin/specialties", {"name": "Matrix"}, {R.ADMIN}),
    Row("PATCH /admin/hospitals/{id}", "NEW", "PATCH", lambda x: "/api/admin/hospitals/1", {"beds_available": 5}, {R.ADMIN}),
    Row("POST /admin/hospitals/{id}/deactivate", "NEW", "POST", lambda x: "/api/admin/hospitals/1/deactivate", None, {R.ADMIN}),
    Row("POST /admin/doctors", "NEW", "POST", lambda x: "/api/admin/doctors",
        {"name": "Dr M", "hospital_id": 1, "specialty_id": 1}, {R.ADMIN}),
    Row("POST /admin/partners", "NEW", "POST", lambda x: "/api/admin/partners", {"name": "Matrix Partner"}, {R.ADMIN}),
    Row("POST /admin/responders", "NEW", "POST", lambda x: "/api/admin/responders",
        {"type": "BIKE", "code": "B-MX-1", "area_id": 1}, {R.ADMIN}),
    Row("POST /admin/responders/{id}/deactivate", "NEW", "POST", lambda x: f"/api/admin/responders/{x['jay2']}/deactivate",
        None, {R.ADMIN}),
    Row("PUT /admin/rules/sla/{priority}", "NEW", "PUT", lambda x: "/api/admin/rules/sla/HIGH",
        {"assign_min": 3, "on_scene_min": 9}, {R.ADMIN}),
    Row("PUT /admin/rules/priority/{type}", "NEW", "PUT", lambda x: "/api/admin/rules/priority/CHEST_PAIN", {"priority": "HIGH"}, {R.ADMIN}),
    Row("PUT /admin/rules/dispatch", "NEW", "PUT", lambda x: "/api/admin/rules/dispatch", {"accept_timeout_sec": 45}, {R.ADMIN}),
    Row("PUT /admin/alert-settings/{type}", "NEW", "PUT", lambda x: "/api/admin/alert-settings/SLA_ASSIGN_BREACH",
        {"enabled": True, "roles": ["ADMIN"]}, {R.ADMIN}),
    Row("POST /admin/users", "NEW", "POST", lambda x: "/api/admin/users",
        {"username": "matrix.user", "display_name": "M", "role": "DOCTOR"}, {R.ADMIN}),
    Row("PATCH /admin/users/{id}", "NEW", "PATCH", lambda x: "/api/admin/users/2", {"display_name": "Renamed"}, {R.ADMIN}),
    Row("GET /admin/users/{id}/profile", "NEW", "GET", lambda x: "/api/admin/users/2/profile", None, {R.ADMIN}),
    Row("GET /admin/users/{id}/requests", "NEW", "GET", lambda x: "/api/admin/users/2/requests", None, {R.ADMIN}),
    Row("PUT /admin/users/{id}/profile", "NEW", "PUT", lambda x: "/api/admin/users/2/profile", {"designation": "Demo"}, {R.ADMIN}),
    Row("POST own SOS", "NEW", "POST", lambda x: f"/api/responders/{x['ec1']}/sos", {"lat": 12.85, "lng": 77.66}, {R.ADMIN, R.RESPONDER}),
    Row("POST another vehicle's SOS", "NEW", "POST", lambda x: f"/api/responders/{x['jay2']}/sos", {}, {R.ADMIN}),
    Row("GET own SOS history", "NEW", "GET", lambda x: f"/api/responders/{x['ec1']}/sos", None, {R.ADMIN, R.RESPONDER}),
    Row("POST cancel own SOS", "NEW", "POST", lambda x: f"/api/responders/{x['ec1']}/sos/{x['sos']}/cancel", None, {R.ADMIN, R.RESPONDER}),
    Row("GET own mission history", "NEW", "GET", lambda x: f"/api/responders/{x['ec1']}/assignments", None,
        {r for r in R if "ops.view" in PERMISSIONS[r] or "*" in PERMISSIONS[r]} | {R.RESPONDER}),
    Row("GET another vehicle's mission history", "NEW", "GET", lambda x: f"/api/responders/{x['jay2']}/assignments", None,
        {r for r in R if "ops.view" in PERMISSIONS[r] or "*" in PERMISSIONS[r]}),
    Row("GET /sos", "NEW", "GET", lambda x: "/api/sos", None, {r for r in R if "alerts.view" in PERMISSIONS[r] or "*" in PERMISSIONS[r]}),
    Row("POST /sos/{id}/resolve", "NEW", "POST", lambda x: f"/api/sos/{x['sos']}/resolve", {"resolution": "Rider safe"}, {R.DISPATCH, R.OPERATIONS}),
    # The person's own endpoints (attendance.self) answer 409 NOT_A_PERSON to a vehicle's password: see test_attendance.py.
    Row("GET /attendance", "NEW", "GET", lambda x: "/api/attendance", None, {R.ADMIN, R.OPERATIONS}),
    Row("GET /pay/week", "NEW", "GET", lambda x: "/api/pay/week", None, {R.ADMIN}),
    Row("GET /pay/bonus", "NEW", "GET", lambda x: "/api/pay/bonus", None, {R.ADMIN}),
    Row("PUT /pay/bonus", "NEW", "PUT", lambda x: "/api/pay/bonus", {"bonus_inr": 1, "from_day": "2099-01-01"}, {R.ADMIN}),
    Row("GET /pay/rates", "NEW", "GET", lambda x: "/api/pay/rates", None, {R.ADMIN}),
    Row("PUT /pay/rates", "NEW", "PUT", lambda x: "/api/pay/rates/RIDER", {"rate_inr": 1, "from_day": "2099-01-01"}, {R.ADMIN}),
    Row("GET /attendance/week", "NEW", "GET", lambda x: "/api/attendance/week", None, {R.ADMIN, R.OPERATIONS}),
    Row("GET /duty", "NEW", "GET", lambda x: "/api/duty", None, {R.ADMIN, R.OPERATIONS}),
    Row("GET /records", "NEW", "GET", lambda x: "/api/records", None, {R.ADMIN}),
    Row("GET /records/{id}", "NEW", "GET", lambda x: f"/api/records/{x['case']}", None, {R.ADMIN}),
    Row("GET /records/export", "NEW", "GET", lambda x: "/api/records/export", None, {R.ADMIN}),
    Row("POST /records/{id}/printed", "NEW", "POST", lambda x: f"/api/records/{x['case']}/printed", None, {R.ADMIN}),
    Row("GET /roster/week", "NEW", "GET", lambda x: "/api/roster/week", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("GET /roster/now", "NEW", "GET", lambda x: "/api/roster/now", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    Row("POST /roster/copy-week", "NEW", "POST", lambda x: "/api/roster/copy-week", {"day": "2099-01-05"}, {R.ADMIN, R.OPERATIONS}),
    # PUT /roster/{day}/{rider_id} needs a person on a vehicle: its roles are checked in test_roster.py, and GET /me/roster
    # (attendance.self) answers 409 NOT_A_PERSON to a vehicle's password like the other personal endpoints.
    Row("GET /me/duty", "NEW", "GET", lambda x: "/api/me/duty", None, {R.RESPONDER}),
    # GET and POST /me/photo (responders.self) are the account's own photo: see test_profile_photo.py.
    Row("GET /admin/users/{id}/photo", "NEW", "GET", lambda x: f"/api/admin/users/{x['ec1_user']}/photo", None, {R.ADMIN}),
    Row("GET /crew/shifts", "NEW", "GET", lambda x: "/api/crew/shifts", None, {R.ADMIN, R.DISPATCH, R.OPERATIONS, R.AUDITOR}),
    # The crew's own endpoints (crew.duty) answer 409 NOT_CREW to a vehicle's password sign-in, so they are checked in test_crew.py.
    Row("POST /admin/responders/{id}/login", "NEW", "POST", lambda x: f"/api/admin/responders/{x['spare']}/login", None, {R.ADMIN}),
    Row("POST /admin/users/{id}/reset-password", "NEW", "POST", lambda x: "/api/admin/users/2/reset-password", None, {R.ADMIN}),
    Row("POST /admin/users/{id}/deactivate", "NEW", "POST", lambda x: "/api/admin/users/2/deactivate", None, {R.ADMIN}),
    Row("GET /admin/requests", "NEW", "GET", lambda x: "/api/admin/requests", None, {R.ADMIN}),
    Row("GET /admin/requests/deleted", "NEW", "GET", lambda x: "/api/admin/requests/deleted", None, {R.ADMIN}),
    Row("POST /cases/{id}/delete", "CLOSED", "POST", lambda x: f"/api/cases/{x['case']}/delete", {"reason": "Demo test request"}, {R.ADMIN}),
    Row("POST /cases/{id}/restore", "CLOSED", "POST", lambda x: f"/api/cases/{x['deleted']}/restore", {"reason": "Deleted by mistake"}, {R.ADMIN}),
    Row("GET /admin/role-permissions", "NEW", "GET", lambda x: "/api/admin/role-permissions", None, {R.ADMIN}),
    Row("GET /admin/demo-data", "NEW", "GET", lambda x: "/api/admin/demo-data", None, {R.ADMIN}),
    Row("GET /admin/connected-apps", "NEW", "GET", lambda x: "/api/admin/connected-apps", None, {R.ADMIN}),
    Row("GET /admin/connected-apps/{id}", "NEW", "GET", lambda x: f"/api/admin/connected-apps/{x['install']}", None, {R.ADMIN}),
    Row("POST /admin/connected-apps/{id}/disconnect", "NEW", "POST", lambda x: f"/api/admin/connected-apps/{x['install']}/disconnect", {"reason": "matrix test reason"}, {R.ADMIN}),
    Row("PUT /admin/role-permissions/{role}", "NEW", "PUT", lambda x: "/api/admin/role-permissions/AUDITOR", {"permission": "bookings.view", "granted": True}, {R.ADMIN}),
    Row("POST /admin/role-permissions/{role}/reset", "NEW", "POST", lambda x: "/api/admin/role-permissions/AUDITOR/reset", None, {R.ADMIN}),
    Row("GET /admin/announcements", "NEW", "GET", lambda x: "/api/admin/announcements", None, {R.ADMIN}),
    Row("POST /admin/announcements", "NEW", "POST", lambda x: "/api/admin/announcements",
        {"title": "Demo", "body": "Demo message", "audiences": ["BIKE"]}, {R.ADMIN}),
    Row("POST /admin/announcements/{id}/withdraw", "NEW", "POST", lambda x: f"/api/admin/announcements/{x['announcement']}/withdraw", None, {R.ADMIN}),
    Row("GET /announcements", "NEW", "GET", lambda x: "/api/announcements", None, {R.ADMIN, R.USER_APP, R.RESPONDER}),
]


def _prepare(c, setup):
    assert c.post("/api/dev/reset", headers=H(c, USERS[R.ADMIN])).status_code == 200
    case = case_in_state(c, setup)["id"]
    c.post("/api/cases", json={**SOS, "source": "CALL", "priority": "CRITICAL"}, headers=H(c, USERS[R.DISPATCH]))  # raises an alert
    alert = c.get("/api/alerts", headers=H(c, USERS[R.DISPATCH])).json()[0]["id"]
    install = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}).json()["install_id"]
    announcement = c.post("/api/admin/announcements", json={"title": "Demo", "body": "Demo message", "audiences": ["BIKE"]}, headers=H(c, USERS[R.ADMIN])).json()["id"]
    spare = c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-NOLOGIN-1", "area_id": 1}, headers=H(c, USERS[R.ADMIN])).json()["id"]
    ec1 = responder_ids(c)["B-EC-1"]
    sos = c.post(f"/api/responders/{ec1}/sos", json={"lat": 12.85, "lng": 77.66}, headers=H(c, USERS[R.RESPONDER])).json()["id"]
    photo = c.post("/api/me/photo", files={"photo": ("me.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 64)}, headers=H(c, USERS[R.RESPONDER]))
    assert photo.status_code == 200, photo.text
    ec1_user = c.get("/api/me", headers=H(c, USERS[R.RESPONDER])).json()["id"]
    deleted = c.post("/api/cases", json=SOS, headers=H(c, USERS[R.DISPATCH])).json()["id"]  # a request the admin deleted
    assert c.post(f"/api/cases/{deleted}/transition", json={"to": "CANCELLED", "note": "demo"}, headers=H(c, USERS[R.DISPATCH])).status_code == 200
    assert c.post(f"/api/cases/{deleted}/delete", json={"reason": "Demo test request"}, headers=H(c, USERS[R.ADMIN])).status_code == 200
    return {"case": case, "jay2": responder_ids(c)["B-JAY-2"], "alert": alert, "install": install, "announcement": announcement, "spare": spare,
            "ec1": ec1, "sos": sos, "ec1_user": ec1_user, "deleted": deleted}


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

PUBLIC = {("GET", "/api/health"), ("POST", "/api/auth/login"), ("POST", "/api/app/register"),
          ("POST", "/api/auth/otp/request"), ("POST", "/api/auth/otp/verify"), ("POST", "/api/auth/firebase")}


def test_every_api_route_requires_a_token():
    c = TestClient(app)  # no default credentials
    checked = 0
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        path = re.sub(r"\{[^}]+\}", "1", route.path)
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
    assert c.get(f"/api/cases/{r.json()['id']}", headers=H(c, "asha")).json()["events"][0]["actor"] == "user-app:demo-app"  # the app itself gets only the customer fields
    assert c.post("/api/cases", json={**SOS, "source": "CALL"}, headers=app_user).status_code == 403
    assert c.post("/api/cases", json={**SOS, "priority": "CRITICAL"}, headers=app_user).status_code == 403
    cid = r.json()["id"]
    assert [x["id"] for x in c.get("/api/cases", headers=app_user).json()] == [cid]  # only its own, customer fields
    assert set(c.get(f"/api/cases/{cid}", headers=app_user).json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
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


# ---------------------------------------------------------------- every admin route, not just the sampled ones

def test_every_admin_write_route_is_admin_only_and_every_master_read_needs_master_view():
    """The matrix above samples each kind of endpoint; this sweeps *all* routes so a new admin endpoint can't be
    added without a guard. Writes under /api/admin: ADMIN only (audit read excepted). Master reads: master.view."""
    c = fresh_client()
    tokens = {role: H(c, username) for role, username in USERS.items()}
    admin_routes = reads = 0
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        for method in route.methods:
            if route.path.startswith("/api/admin/") and not (method == "GET" and route.path == "/api/admin/audit"):
                admin_routes += 1
                for role, hdr in tokens.items():
                    if role != R.ADMIN:
                        r = c.request(method, path, json={}, headers=hdr)
                        assert r.status_code == 403, f"{role.value} {method} {route.path} -> {r.status_code}"
            elif method == "GET" and route.path in {"/api/divisions", "/api/wards", "/api/specialties", "/api/doctors",
                                                    "/api/partners", "/api/rules", "/api/alert-settings"}:
                reads += 1
                for role, hdr in tokens.items():
                    expect = 200 if role in MASTER_VIEWERS else 403
                    assert c.get(path, headers=hdr).status_code == expect, f"{role.value} GET {route.path}"
    assert admin_routes >= 40 and reads == 7  # guards against this test silently checking nothing


def test_new_permissions_belong_to_the_intended_roles_only():
    for permission in ("master.manage", "rules.manage", "users.manage", "records.view"):
        holders = {role for role in Role if permission in PERMISSIONS[role]}
        assert holders == set(), f"{permission} must be reachable through ADMIN's '*' only, not granted to {holders}"
    assert {role for role in Role if "master.view" in PERMISSIONS[role]} == MASTER_VIEWERS - {R.ADMIN}
    assert {role for role in Role if "config.audit_view" in PERMISSIONS[role]} == {R.AUDITOR}
    assert {role for role in Role if "alerts.view" in PERMISSIONS[role]} == STAFF_READERS - {R.ADMIN}
    assert {role for role in Role if "alerts.ack" in PERMISSIONS[role]} == {R.DISPATCH, R.OPERATIONS}  # auditors and doctors only read
