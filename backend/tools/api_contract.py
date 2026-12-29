"""Builds docs/API_CONTRACT.md from the real API.

The prose lives in this file; every request and response example comes from a scripted run against the actual
application (a fresh dev database, the HTTP API only, the same calls the field apps make). Nothing in an example is
typed by hand, so the document cannot drift from the behaviour without the test noticing.

    cd backend; ..\\.venv\\Scripts\\python.exe -m tools.gen_api_contract            (writes ../docs/API_CONTRACT.md)

`device_routes(role)` is also what tests/test_api_contract.py uses to check that every route a device role may call
is documented for that app.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC_PATH = ROOT / "docs" / "API_CONTRACT.md"


def _prepare_environment() -> None:
    """A throwaway dev database and secrets, set before the app is imported (the same idea as tests/conftest.py)."""
    os.environ["EMT_ENV"] = "dev"
    os.environ.setdefault("EMT_DB_PATH", os.path.join(tempfile.mkdtemp(), "contract.db"))
    os.environ.setdefault("EMT_JWT_SECRET", "contract-generator-only-" + "x" * 40)
    os.environ.setdefault("EMT_DEV_PASSWORD", "demo-password")
    os.environ.setdefault("EMT_DEV_APP_KEY", "demo-registration-key")
    os.environ["EMT_ESCALATION_INTERVAL_SEC"] = "0"
    os.environ["EMT_DOCTOR_DECISION_TIMEOUT_SEC"] = "0"  # as in tests/conftest.py: the examples follow the direct dispatch path
    os.environ.setdefault("EMT_SCRYPT_N", "16")
    os.environ["EMT_FIREBASE_PROJECT_ID"] = "demo-firebase-project"  # the run signs its own Firebase-shaped token


# ---------------------------------------------------------------- which routes a device role may call

def _first_guard(route):
    for dep in route.dependant.dependencies:
        if hasattr(dep.call, "permissions"):
            return ("perm", dep.call.permissions)
        if getattr(dep.call, "__name__", "") in ("current_user", "current_user_any"):
            return ("any", ())
    return None


def device_routes(role) -> list[tuple[str, str]]:
    """(method, path) of every guarded route this role may call, by its permissions (per-record rules still apply)."""
    from fastapi.routing import APIRoute

    from app.main import app
    from app.permissions import has_permission

    out = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        guard = _first_guard(route)
        if guard and (guard[0] == "any" or any(has_permission(role, p) for p in guard[1])):
            out += [(m, route.path) for m in sorted(route.methods)]
    return sorted(out, key=lambda r: (r[1], r[0]))


OPEN_ROUTES = {
    "USER_APP": [("POST", "/api/app/register"), ("GET", "/api/health")],
    "RESPONDER": [("POST", "/api/auth/login"), ("POST", "/api/auth/otp/request"), ("POST", "/api/auth/otp/verify"), ("POST", "/api/auth/firebase"),
                  ("GET", "/api/health")],
    "HOSPITAL": [("POST", "/api/auth/login"), ("GET", "/api/health")],
}


# ---------------------------------------------------------------- the recording

# A full case record has about sixty fields. In examples the main ones are shown and the rest are counted, so the
# document stays readable; the real response always has every field.
_CASE_KEEP = ("id", "code", "status", "priority", "description", "lat", "lng", "area", "bike_id", "bike_code", "ambulance_id", "ambulance_code",
              "hospital_id", "hospital_name", "created_at", "updated_at", "is_active", "patient", "vitals", "assessment_note", "prealert",
              "treatment_updates", "feedback_rating", "events")


def _trim(value):
    """Shorten a response for the document: long lists and strings are cut, a full case record is abridged, tokens are masked."""
    if isinstance(value, dict):
        if "events" in value and "status" in value and "code" in value:  # a full case record
            kept = {k: _trim(v) for k, v in value.items() if k in _CASE_KEEP and k != "events" and v not in (None, [], {})}
            kept["events"] = [_trim(value["events"][-1])] + ([f"... {len(value['events']) - 1} earlier"] if len(value["events"]) > 1 else [])  # the latest
            return {**kept, "...": f"{len(value) - len(kept)} more fields"}
        return {k: ("<jwt>" if k == "access_token" else _trim(v)) for k, v in value.items()}
    if isinstance(value, list):
        keep = [_trim(v) for v in value[:2]]
        return keep + ([f"... {len(value) - 2} more"] if len(value) > 2 else [])
    if isinstance(value, str) and len(value) > 160:
        return value[:157] + "..."
    return value


@dataclass
class Call:
    key: str
    who: str
    method: str
    path: str
    request: object
    status: int
    response: object

    def render(self) -> str:
        auth = "" if self.who == "anonymous" else "Authorization: Bearer <token>\n"
        body = f"Content-Type: application/json\n\n{json.dumps(self.request, indent=2)}\n" if self.request is not None else ""
        out = f"**Request**\n```http\n{self.method} {self.path}\n{auth}{body}```\n"
        shown = json.dumps(_trim(self.response), indent=2, ensure_ascii=False) if self.response is not None else None
        out += f"**Response** `{self.status}`\n" + (f"```json\n{shown}\n```\n" if shown else "")
        return out


@dataclass
class Recording:
    calls: dict[str, Call] = field(default_factory=dict)
    ws: dict[str, list[dict]] = field(default_factory=dict)  # app name -> every message its socket was sent, in order
    facts: dict = field(default_factory=dict)

    def __getitem__(self, key: str) -> Call:
        return self.calls[key]


class _FakeSocket:
    """Stands in for a connected WebSocket so the real hub's output can be read back in order."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def accept(self) -> None: ...

    async def send_text(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None: ...


def run_script() -> Recording:
    """One whole case through the public API, as the apps make the calls, plus the error cases each app must handle."""
    _prepare_environment()
    from fastapi.testclient import TestClient

    from app import auth, config, firebase_auth
    from app.main import app
    from app.realtime import hub
    from tools import firebase_test_token
    from app.security import read_token

    rec = Recording()
    c = TestClient(app)
    c.__enter__()
    tokens: dict[str, str] = {}
    sockets: dict[str, _FakeSocket] = {}

    def login(user: str) -> str:
        r = c.post("/api/auth/login", json={"username": user, "password": config.DEV_PASSWORD}, headers={})
        assert r.status_code == 200, r.text
        tokens[user] = r.json()["access_token"]
        return tokens[user]

    def call(key: str, who: str, method: str, path: str, body=None, expect: int | tuple = (200, 201), token: str | None = None):
        headers = {} if who == "anonymous" else {"Authorization": f"Bearer {token or tokens.get(who) or login(who)}"}
        r = c.request(method, path, json=body, headers=headers)
        want = expect if isinstance(expect, tuple) else (expect,)
        assert r.status_code in want, f"{key or path}: {method} {path} -> {r.status_code} {r.text}"
        payload = r.json() if r.content else None
        if key:
            rec.calls[key] = Call(key, "anonymous" if who == "anonymous" else who, method, path, body, r.status_code, payload)
        return payload

    def connect(name: str, token: str) -> None:
        """Open a live feed the way /ws does, but with a stand-in socket."""
        user, expires = auth.user_from_token(token)
        sock = sockets[name] = _FakeSocket()
        asyncio.run(hub.connect(sock, user.can, expires, user.role.value, user.responder_id if user.role.value == "RESPONDER" else None,
                                user.hospital_id if user.role.value == "HOSPITAL" else None, user.actor if user.role.value == "USER_APP" else None, user.id))

    login("admin")
    assert c.post("/api/dev/reset", headers={"Authorization": f"Bearer {tokens['admin']}"}).status_code == 200
    tokens.clear()
    for u in ("admin", "asha"):
        login(u)

    # --- customer app: register, then SOS
    reg = call("register", "anonymous", "POST", "/api/app/register", {"registration_key": config.DEV_APP_KEY}, 201)
    tokens["customer"] = reg["access_token"]
    connect("customer", reg["access_token"])
    call("refresh", "customer", "POST", "/api/auth/refresh")
    call("me_customer", "customer", "GET", "/api/me")
    sos_body = {"lat": 12.9260, "lng": 77.5850, "description": "Elderly man collapsed, struggling to breathe", "source": "APP", "emergency_type": "BREATHING_DIFFICULTY",
                "caller_name": "Test Caller", "caller_phone": "9000000000"}
    case_id = call("sos", "customer", "POST", "/api/cases", sos_body, 201)["id"]
    call("sos_attached", "customer", "POST", "/api/cases",
         {"lat": 12.9260, "lng": 77.5850, "description": "He is breathing but very pale", "source": "APP"}, 200)

    # --- dispatch answers; the first bike declines, the next accepts. The two nearest bikes (B-JAY-3, then B-JAY-2) and the nearest ambulance are
    # connected first, so their live feeds show what a real app would receive when the case is offered to it.
    connect("bike_declines", login("B-JAY-3"))
    connect("bike", login("B-JAY-2"))
    connect("ambulance", login("AMB-01"))
    connect("hospital", login("hosp-1"))
    call("", "asha", "POST", f"/api/cases/{case_id}/triage", {"priority": "HIGH"})
    bike1 = call("", "asha", "POST", f"/api/cases/{case_id}/assign-bike", {})["bike_code"]
    assert bike1 == "B-JAY-3", bike1
    call("me_responder", bike1, "GET", "/api/me")
    call("responder_cases", bike1, "GET", "/api/cases")
    call("responder_case", bike1, "GET", f"/api/cases/{case_id}")
    call("decline", bike1, "POST", f"/api/cases/{case_id}/transition", {"to": "TRIAGED", "note": "Vehicle puncture"})
    offer = call("", "asha", "GET", f"/api/cases/{case_id}")  # the decline handed it to the next nearest bike
    bike, rid = offer["bike_code"], offer["bike_id"]
    assert bike == "B-JAY-2", bike
    rec.facts["bike"] = bike
    call("accept", bike, "POST", f"/api/cases/{case_id}/transition", {"to": "BIKE_EN_ROUTE"})
    call("location", bike, "POST", f"/api/responders/{rid}/location", {"lat": 12.9275, "lng": 77.5862})
    call("on_scene", bike, "POST", f"/api/cases/{case_id}/transition", {"to": "BIKE_ON_SCENE"})
    call("patient", bike, "POST", f"/api/cases/{case_id}/patient", {"name": "Demo Patient", "age": 70, "sex": "M", "conditions": "Demo: hypertension"})
    call("vitals", bike, "POST", f"/api/cases/{case_id}/vitals", {"pulse": 112, "bp_systolic": 90, "bp_diastolic": 60, "spo2": 91, "avpu": "V"})
    call("err_400_responder", bike, "POST", f"/api/cases/{case_id}/vitals", {}, expect=400)
    cardiac = next(s["id"] for s in c.get("/api/specialties", headers={"Authorization": f"Bearer {tokens['asha']}"}).json() if s["name"] == "Cardiac")
    call("clinical", bike, "POST", f"/api/cases/{case_id}/clinical", {"assessment_note": "Suspected cardiac event, needs hospital", "needed_specialty_id": cardiac})
    call("chat_post", bike, "POST", f"/api/cases/{case_id}/chat", {"text": "On scene, patient conscious, preparing for transfer"})
    call("", "asha", "POST", f"/api/cases/{case_id}/chat", {"text": "Ambulance is being arranged, stay with the patient"})
    call("chat_get", bike, "GET", f"/api/cases/{case_id}/chat")
    call("chat_read", bike, "POST", f"/api/cases/{case_id}/chat/read")
    call("responders_list", bike, "GET", "/api/responders")
    call("hospitals_list", bike, "GET", "/api/hospitals")
    sent = c.post("/api/admin/announcements", headers={"Authorization": f"Bearer {tokens['admin']}"},
                  json={"title": "Demo: road closed near the base", "body": "Demo message. Use the service road until 6 pm.", "audiences": ["BIKE", "AMBULANCE"]})
    assert sent.status_code == 201, sent.text
    call("announcements", bike, "GET", "/api/announcements")
    call("customer_announcements", "customer", "GET", "/api/announcements")
    call("customer_case", "customer", "GET", f"/api/cases/{case_id}")
    call("customer_cases", "customer", "GET", "/api/cases")
    call("customer_patient", "customer", "POST", f"/api/cases/{case_id}/patient", {"allergies": "Demo: penicillin"})
    call("request_ambulance", bike, "POST", f"/api/cases/{case_id}/transition", {"to": "AMBULANCE_REQUESTED", "note": "Needs transport"})
    assigned = call("", "asha", "POST", f"/api/cases/{case_id}/assign-ambulance", {})
    ambulance, arid, hospital_id = assigned["ambulance_code"], assigned["ambulance_id"], assigned["hospital_id"]
    assert hospital_id == 1, hospital_id
    call("", "asha", "POST", f"/api/cases/{case_id}/chat", {"text": "Ambulance AMB-01 is on its way to you with a cardiac patient"})
    assert ambulance == "AMB-01", ambulance
    rec.facts["ambulance"] = ambulance
    call("me_ambulance", ambulance, "GET", "/api/me")
    call("ambulance_case", ambulance, "GET", f"/api/cases/{case_id}")
    call("ambulance_accept", ambulance, "POST", f"/api/cases/{case_id}/transition", {"to": "AMBULANCE_EN_ROUTE"})
    call("ambulance_location", ambulance, "POST", f"/api/responders/{arid}/location", {"lat": 12.9300, "lng": 77.5900})
    call("pickup", ambulance, "POST", f"/api/cases/{case_id}/transition", {"to": "PATIENT_PICKED_UP"})
    call("at_hospital", ambulance, "POST", f"/api/cases/{case_id}/transition", {"to": "AT_HOSPITAL"})
    hosp = f"hosp-{hospital_id}"
    call("prealert_accept", hosp, "POST", f"/api/cases/{case_id}/prealert/accept")
    call("handover", hosp, "POST", f"/api/cases/{case_id}/transition", {"to": "HANDED_OVER"})
    call("treatment", hosp, "POST", f"/api/cases/{case_id}/treatment", {"status": "ADMITTED", "text": "Admitted to cardiac care"})
    call("", "asha", "POST", f"/api/cases/{case_id}/transition", {"to": "CLOSED", "outcome": "TRANSPORTED_ADMITTED"})
    call("feedback", "customer", "POST", f"/api/cases/{case_id}/feedback", {"rating": 5, "comment": "Fast and kind. Thank you."})
    call("responder_status_no_note", bike, "POST", f"/api/responders/{rid}/status", {"status": "OFFLINE"}, expect=409)
    call("responder_status", bike, "POST", f"/api/responders/{rid}/status",
         {"status": "OFFLINE", "note": "Two cases today, fuel is low", "lat": 12.9301, "lng": 77.5812, "accuracy_m": 8})
    call("responder_status_back", bike, "POST", f"/api/responders/{rid}/status", {"status": "AVAILABLE", "lat": 12.9301, "lng": 77.5812, "accuracy_m": 8})
    call("my_duty", bike, "GET", "/api/me/duty")
    call("beds", hosp, "POST", f"/api/hospitals/{hospital_id}/beds", {"beds_available": 6})
    call("hospital_cases", hosp, "GET", "/api/cases")
    call("me_hospital", hosp, "GET", "/api/me")
    call("meta", "customer", "GET", "/api/meta")
    call("health", "anonymous", "GET", "/api/health")
    ok = c.post("/api/auth/login", json={"username": bike, "password": config.DEV_PASSWORD}, headers={})
    rec.calls["login"] = Call("login", "anonymous", "POST", "/api/auth/login", {"username": bike, "password": "<the account's password>"}, ok.status_code, ok.json())
    details = {"id_type": "AADHAAR", "id_number": "1234", "licence_no": "KA0120110012345", "licence_expiry": "2099-12-31"}
    call("", "admin", "POST", "/api/admin/riders", {"name": "Demo Rider", "phone": "9000000001", "responder_id": rid, **details}, 201)
    asked = call("otp_request", "anonymous", "POST", "/api/auth/otp/request", {"phone": "90000 00001"})
    tokens["rider"] = call("otp_verify", "anonymous", "POST", "/api/auth/otp/verify", {"phone": "90000 00001", "code": asked["dev_code"]})["access_token"]
    # Firebase sign-in: Google signs the real tokens; here a throwaway key stands in for Google's.
    fb_key = firebase_test_token.make_key()
    firebase_auth.set_keys([firebase_test_token.jwk(fb_key, "contract-key")])
    fb_token = firebase_test_token.id_token(fb_key, "contract-key", config.FIREBASE_PROJECT_ID, "+919000000001")
    signed_in = c.post("/api/auth/firebase", json={"id_token": fb_token}, headers={})
    assert signed_in.status_code == 200, signed_in.text
    rec.calls["firebase_login"] = Call("firebase_login", "anonymous", "POST", "/api/auth/firebase", {"id_token": "<the Firebase ID token>"},
                                       signed_in.status_code, signed_in.json())
    for side, at in (("in", {"lat": 12.9250, "lng": 77.5938, "accuracy_m": 12}), ("out", {"lat": 12.9250, "lng": 77.5938})):
        path = f"/api/me/attendance/check-{side}"
        got = c.post(path, files={"photo": ("me.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 64)}, data=at, headers={"Authorization": f"Bearer {tokens['rider']}"})
        assert got.status_code in (200, 201), got.text
        rec.calls[f"check_{side}"] = Call(f"check_{side}", "rider", "POST", path, None, got.status_code, got.json())
    call("my_attendance", "rider", "GET", "/api/me/attendance")
    got = c.post("/api/me/photo", files={"photo": ("me.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 64)}, headers={"Authorization": f"Bearer {tokens.get(bike) or login(bike)}"})
    assert got.status_code == 200, got.text
    rec.calls["my_photo"] = Call("my_photo", bike, "POST", "/api/me/photo", None, got.status_code, got.json())
    call("attendance_not_a_person", bike, "GET", "/api/me/attendance", expect=409)
    call("push_token", bike, "POST", "/api/me/push-token", {"token": "<the Firebase Installation ID>"})
    call("push_token_remove", bike, "POST", "/api/me/push-token/remove", {"token": "<the Firebase Installation ID>"})
    raised = call("sos_raise", bike, "POST", f"/api/responders/{rid}/sos", {"lat": 12.9352, "lng": 77.6245, "accuracy_m": 9, "note": "Crowd turning hostile"}, 201)
    call("sos_list", bike, "GET", f"/api/responders/{rid}/sos")
    call("sos_cancel", bike, "POST", f"/api/responders/{rid}/sos/{raised['id']}/cancel")
    call("assignments", bike, "GET", f"/api/responders/{rid}/assignments")
    call("change_password_bad", bike, "POST", "/api/me/password", {"current_password": "wrong", "new_password": "a-new-long-password"}, expect=400)

    # --- the errors every app must handle, each produced by a real call
    other = call("", "asha", "POST", "/api/cases", {**sos_body, "lat": 12.9698, "lng": 77.7500}, 201)["id"]
    call("err_401", "anonymous", "GET", "/api/cases", expect=401)
    call("err_401_bad_token", "customer", "GET", "/api/cases", expect=401, token="not-a-valid-token")
    call("err_403_customer", "customer", "GET", f"/api/cases/{other}", expect=403)
    call("err_403_responder", bike, "POST", f"/api/cases/{other}/vitals", {"pulse": 80}, expect=403)
    call("err_404", "customer", "GET", "/api/cases/999999", expect=404)
    call("err_422_customer", "customer", "POST", "/api/cases", {"lat": 40.0, "lng": 77.5850, "source": "APP"}, expect=422)
    call("err_422_responder", bike, "POST", f"/api/responders/{rid}/location", {"lat": "north", "lng": 77.6}, expect=422)
    open_id = call("", "customer", "POST", "/api/cases", {**sos_body, "lat": 12.9352, "lng": 77.6245}, 201)["id"]
    call("err_400_customer", "customer", "POST", f"/api/cases/{open_id}/feedback", {"rating": 5}, expect=400)
    # 409: the state machine refuses a move that is not an edge. A hospital may try handover for a case that is going to it;
    # while the ambulance has only been assigned, that is not an edge.
    call("", "asha", "POST", f"/api/cases/{other}/triage", {"priority": "HIGH"})
    call("", "asha", "POST", f"/api/cases/{other}/assign-bike", {})
    for step in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE"):
        call("", "asha", "POST", f"/api/cases/{other}/transition", {"to": step})
    call("", "asha", "POST", f"/api/cases/{other}/request-ambulance", {})
    to_hospital = call("", "asha", "POST", f"/api/cases/{other}/assign-ambulance", {})
    call("err_409", f"hosp-{to_hospital['hospital_id']}", "POST", f"/api/cases/{other}/transition", {"to": "HANDED_OVER"}, expect=409)
    for _ in range(config.MAX_FAILED_LOGINS):
        c.post("/api/auth/login", json={"username": "B-EC-2", "password": "wrong"}, headers={})
    call("err_429_login", "anonymous", "POST", "/api/auth/login", {"username": "B-EC-2", "password": "wrong"}, expect=429)
    auth.reset_registration_throttle()
    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        c.post("/api/app/register", json={"registration_key": "guess"}, headers={})
    call("err_429_register", "anonymous", "POST", "/api/app/register", {"registration_key": "guess"}, expect=429)
    auth.reset_registration_throttle()
    blocked = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={}).json()
    c.post(f"/api/admin/installs/{blocked['install_id']}/block", headers={"Authorization": f"Bearer {tokens['admin']}"})
    call("err_403_blocked", "customer", "GET", "/api/cases", expect=403, token=blocked["access_token"])

    # --- ambulance crew: a driver signs in by phone, starts a shift, does the vehicle check, goes on the board, ends the shift.
    # AMB-06 is not used by the case above.
    amb = next(r for r in call("", "admin", "GET", "/api/responders") if r["code"] == "AMB-06")
    call("crew_add", "admin", "POST", "/api/admin/riders", {"name": "Demo Driver", "phone": "9000000006", "responder_id": amb["id"], "crew_role": "DRIVER", **details}, 201)
    auth.reset_code_throttle()
    asked = call("", "anonymous", "POST", "/api/auth/otp/request", {"phone": "90000 00006"})
    tokens["crew"] = call("", "anonymous", "POST", "/api/auth/otp/verify", {"phone": "90000 00006", "code": asked["dev_code"]})["access_token"]
    call("crew_me_off", "crew", "GET", "/api/crew/me")
    call("crew_not_on_duty", "crew", "POST", f"/api/responders/{amb['id']}/status", {"status": "AVAILABLE"}, expect=409)
    shift = call("crew_start", "crew", "POST", "/api/crew/shift/start", {"odometer_km": 48210}, 201)
    tpl = call("crew_template", "crew", "GET", "/api/crew/checklist/template")
    items = [{"key": i["key"], "status": "ok", "value": 80 if i["input"] == "percent" else None} for i in tpl["items"]]
    call("crew_check_bad", "crew", "POST", "/api/crew/checklist", {"shift_id": shift["id"], "template_version": tpl["version"],
         "items": [{**i, "value": 30} if i["key"] == "oxygen" else i for i in items]}, 201)
    call("crew_not_ready", "crew", "POST", f"/api/responders/{amb['id']}/status", {"status": "AVAILABLE"}, expect=409)
    checked = call("crew_check", "crew", "POST", "/api/crew/checklist", {"shift_id": shift["id"], "template_version": tpl["version"],
                   "items": [{**i, "status": "notOk", "note": "Not cooling"} if i["key"] == "ac" else i for i in items]}, 201)
    call("crew_available", "crew", "POST", f"/api/responders/{amb['id']}/status", {"status": "AVAILABLE"})
    call("crew_shifts", "asha", "GET", "/api/crew/shifts?open_only=true")
    call("crew_checklist", "asha", "GET", f"/api/crew/checklists/{checked['id']}")
    call("crew_end", "crew", "POST", "/api/crew/shift/end", {"odometer_km": 48262, "note": "Oxygen refilled at base", "lat": 12.9301, "lng": 77.5812})

    for name, sock in sockets.items():
        rec.ws[name] = sock.sent
    rec.facts["case_id"] = case_id
    rec.facts["token_days"] = round((read_token(reg["access_token"])[1] - datetime.now(timezone.utc)).total_seconds() / 86400)
    c.__exit__(None, None, None)
    return rec


# ---------------------------------------------------------------- the document

def _msg(rec: Recording, app: str, kind: str, status: str | None = None, need: str | None = None) -> dict:
    """The first message of this type (and status) a socket was sent, from the recorded run."""
    for m in rec.ws[app]:
        if m["type"] != kind:
            continue
        if status and m.get("case", {}).get("status") != status:
            continue
        if need and not m.get("case", {}).get(need):
            continue
        return m
    raise KeyError(f"{app}: no {kind} {status}")


def _block(obj) -> str:
    return "```json\n" + json.dumps(_trim(obj), indent=2, ensure_ascii=False) + "\n```\n"


def _ep(rec: Recording, method: str, path: str, text: str, *keys: str) -> str:
    text = text.replace("OKJSON", '{"ok": true}')
    out = f"#### `{method} {path}`\n\n{text}\n\n"
    for k in keys:
        out += rec[k].render() + "\n"
    return out


def _errors(rec: Recording, rows: list[tuple[int, str, str | None]]) -> str:
    out = "| Code | When you get it | What to do |\n|---|---|---|\n"
    for code, when, do in rows:
        out += f"| `{code}` | {when} | {do} |\n"
    out += "\nReal examples of each, from the same run as everything above:\n\n"
    return out


def _example(rec: Recording, key: str, title: str) -> str:
    return f"*{title}*\n\n" + rec[key].render() + "\n"


def render(rec: Recording) -> str:
    from app import config
    from app.auth import FIELD_MOVES
    from app.emergency import DEFAULT_PRIORITY, EMERGENCY_LABEL
    from app.state_machine import TRANSITIONS

    types_table = "\n".join(f"| `{code}` | {label} | `{DEFAULT_PRIORITY[code]}` |" for code, label in EMERGENCY_LABEL.items())
    f = rec.facts
    case_id = f["case_id"]
    stale = config.STALE_LOCATION_SEC
    lifecycle = "\n".join(f"| `{a.value}` | {', '.join(f'`{b.value}`' for b in sorted(bs, key=lambda x: x.value))} |" for a, bs in TRANSITIONS.items())
    moves = ""
    for vehicle, table in FIELD_MOVES.items():
        for a, bs in table.items():
            moves += f"| {vehicle.lower()} | `{a.value}` | {', '.join(f'`{b.value}`' for b in sorted(bs, key=lambda x: x.value))} |\n"


    x1 = _ep(rec, "POST", "/api/app/register", f"Register this install. Returns the install's own device token, valid for about {f['token_days']} days. Store it securely (keychain or keystore) and use it for everything else. Call this once per install, not on every start. Errors: `403` for a wrong key or when registration is closed, `429` after too many wrong keys from one address.", "register")
    x2 = _ep(rec, "POST", "/api/auth/refresh", "Swap a still-valid token for a fresh one. Call it when `expires_at` is within a few days. If the token has already expired the call fails with `401` and the app must register again (a new install: its earlier cases are no longer listed for it, but the dashboard still has them).", "refresh")
    x3 = _ep(rec, "POST", "/api/cases", "Raise an SOS. `source` must be `APP` and `priority` must be left out (the rules or the dispatcher set it). Only `lat` and `lng` are required. `emergency_type` is optional (see section 0: it sets the case's starting priority). `patient` may carry the patient details (same fields as the patient endpoint). `injured_regions` is optional: the body areas the caller picked as hurt, at most 12, from `HEAD`, `FACE`, `NECK`, `CHEST_R`, `CHEST_L`, `ABDOMEN_UPPER`, `ABDOMEN_LOWER`, `PELVIS`, `UPPER_BACK`, `LOWER_BACK` and, each with `_R` or `_L` for the patient's own right or left, `SHOULDER`, `UPPER_ARM`, `FOREARM`, `HAND`, `THIGH`, `KNEE`, `LOWER_LEG`, `FOOT` (for example `LOWER_LEG_L`). The control room sees them on the patient's body figure as reported by the caller; an unknown name is `422`. They are ignored when the SOS joins an open one. The response contains only what the customer screen needs. If the install already has an open SOS the response is `200` with `attached: true` instead of `201`: see 1.2 step 5. Sending more than the allowed number of SOS in an hour never refuses an SOS; the dashboard flags it for a dispatcher and the response looks the same.", "sos", "sos_attached")
    x4 = _ep(rec, "GET", "/api/cases", "The cases this install created, newest first, in the customer view. `?scope=all` includes finished ones; the default is open cases only.", "customer_cases")
    x4a = _ep(rec, "GET", "/api/announcements", "The current announcements the admin sent to the customer app, newest first. The same announcements also arrive in the inbox (`GET /api/app/v1/notifications`, type `general`), so an app that shows the inbox needs nothing more.", "customer_announcements")
    x5 = _ep(rec, "GET", "/api/cases/{case_id}", "One case this install created, in the customer view. A case someone else created is `403`.", "customer_case")
    x6 = _ep(rec, "POST", "/api/cases/{case_id}/patient", "Add or change patient details on a case this install created, while it is open. Only the fields sent change. The reply is `OKJSON`: the app never gets the case record back.", "customer_patient")
    x7 = _ep(rec, "POST", "/api/cases/{case_id}/feedback", "Rate a case this install created, after it is closed. `rating` 1 to 5, optional `comment` (up to 1000 characters). Before closure: `400`.", "feedback")
    x7a = _ep(rec, "POST", "/api/cases/{case_id}/caller-cancel", "The caller cancels their own SOS. Optional JSON body `{\"reason\": \"...\"}` (up to 200 characters): the reason the caller chose, shown to the dispatcher; an empty body or `{}` still works. Allowed until a responder has reached the patient; after that, or once the case is over, `409` with a `detail` to show. The reply is the customer view with `status: CANCELLED`. The dispatcher sees the cancellation at once, marked as done by the caller, and the request stays on the dispatch board under \"Cancelled by caller\".")
    x7b = _ep(rec, "POST", "/api/cases/{case_id}/caller-location", "The caller's live position while they wait: `lat`, `lng` (inside Bengaluru) and optional `accuracy` in metres. Send it every 10 s or so after a move. Once a responder is on scene, or the case is over, the reply is `{\"ok\": true, \"ignored\": true}`: stop sending. The dispatcher's map shows it as the caller's position, separate from the SOS location.")
    x7c = _ep(rec, "POST", "/api/cases/{case_id}/photos", "A photo of the scene or injury: multipart field `photo`, JPG or PNG (checked by content), 5 MB, at most 3 per case (`409` after that), only while the case is open. Reply `201` with `photo_count`. The app can never read photos back; only staff with clinical view and the hospital on the case can, never a bike or an ambulance (`GET /api/cases/{case_id}/photos/{photo_id}`).")
    x8 = _ep(rec, "GET", "/api/me", "Who this token is: the install's account, its role and its permissions. Useful to check a stored token still works.", "me_customer")
    x9 = _ep(rec, "POST", "/api/me/password", "Not used by installs (they have no password). It exists on the API for every account type.")
    x10 = _ep(rec, "GET", "/api/meta", "The status and priority names and the lifecycle table (section 0), so the app need not hard-code them.", "meta")
    x11 = _ep(rec, "GET", "/api/health", "Open. `OKJSON` when the API is up. No token needed.", "health")
    x12 = _errors(rec, [
    (400, "Feedback before the case is closed; other rule violations.", "Show the `detail`; do not retry unchanged."),
    (401, "Missing, bad or expired token.", "Refresh while valid; otherwise register again."),
    (403, "A case that is not this install's; or the install has been blocked.", "Do not retry. For a block, show a call-the-emergency-number message."),
    (404, "The case id does not exist.", "Drop it from the screen."),
    (409, "Not returned to this app today: it makes no lifecycle moves. Keep a generic handler.", "Re-read the case."),
    (422, "A field is missing or out of range (for example a position outside Bengaluru).", "Fix the request."),
    (429, "Too many wrong registration keys from one address.", "Wait for `Retry-After` seconds. A correct app never sees this."),
])
    x13 = _example(rec, "err_400_customer", "400: feedback before the case is closed")
    x14 = _example(rec, "err_401", "401: no token")
    x15 = _example(rec, "err_401_bad_token", "401: a bad or expired token")
    x16 = _example(rec, "err_403_customer", "403: a case this install did not create")
    x17 = _example(rec, "err_403_blocked", "403: a blocked install")
    x18 = _example(rec, "err_404", "404: unknown case")
    x19 = _example(rec, "err_422_customer", "422: a position outside Bengaluru")
    x20 = _example(rec, "err_429_register", "429: too many wrong registration keys")
    x21 = _block(_msg(rec, "customer", "case", need="bike"))
    x22 = _ep(rec, "POST", "/api/auth/login", "Sign in. The token lasts 12 hours. After 5 wrong passwords in a row the account is locked for 5 minutes (`429` with `Retry-After`). After 30 failed sign-ins from one address within 10 minutes that address waits (`429` with `Retry-After`). A deactivated account gets the same `401` as a wrong password.", "login")
    x61 = _ep(rec, "POST", "/api/auth/otp/request", "Ask for a rider's one-time code by SMS. The answer is the same for a number that is not registered. A code lasts 5 minutes and 5 wrong tries; a new one replaces it. At most one per 30 seconds and 5 per hour for one number (`429` with `Retry-After`). `400`: not a mobile number. `503`: no SMS service is set up, so use the bike code and password. `dev_code` exists only on a development server without SMS.", "otp_request")
    x62 = _ep(rec, "POST", "/api/auth/otp/verify", "Sign in with that code. The answer has the same shape as `login`: the rider acts as their bike (`actor`, `responder_id`), and `user.rider` says who it is. Ambulance crew sign in the same way and act as their ambulance (section 3.4). `401`: wrong or expired code. The token stops working (`401`) as soon as an admin deactivates the rider or moves them to another vehicle.", "otp_verify")
    x68 = _ep(rec, "POST", "/api/auth/firebase", "Sign in with a Firebase phone sign-in. The app signs in by phone through Firebase Authentication (Firebase sends the SMS and checks the code), asks Firebase for the ID token (`getIdToken`) and sends it here. The answer has the same shape as `otp/verify`. The server checks that the token was signed by Google for EMT's Firebase project, is unexpired, comes from a phone sign-in, and that the code was entered at most 30 days ago; the phone number is read from the token, never from the request. While the dashboard token (12 hours) can still be refreshed, use `POST /api/auth/refresh`; after that, send a fresh ID token here again, so the crew gets a new SMS about once in 30 days. `401`: the token is not acceptable or the sign-in is older than 30 days: sign out of Firebase and ask for a new code. `403`: the number is not an active rider or crew member with a vehicle login. `429` with `Retry-After`: 20 refused sign-ins from one address in 10 minutes. `503`: the server has no Firebase project set (`EMT_FIREBASE_PROJECT_ID`).", "firebase_login")
    x63 = _ep(rec, "POST", "/api/me/push-token", "Ask for a push message on this phone when your vehicle is offered a case, so a closed app can be woken. `token` is the Firebase Installation ID of the app (`onRegistered`), not the older registration token. Call it after each sign-in and whenever Firebase changes it. The message says only that there is an emergency and its priority (`data`: `type` `offer`, `case_id`); read the case from the API. Android channel `emergency_push`, sound `offer_alarm`, tag `offer`. `enabled` is `false` while the server has no Firebase project.", "push_token")
    x64 = _ep(rec, "POST", "/api/me/push-token/remove", "No more push messages to this phone. Call it before signing out.", "push_token_remove")
    x65 = _ep(rec, "POST", "/api/responders/{responder_id}/sos", "The rider or crew is in danger. Dispatch gets a critical `RESPONDER_SOS` alert at once, with the vehicle, the rider, the case it is on and the position. Send `lat`/`lng` (and `accuracy_m`) when the phone has a fix; leave both out when it has none and the vehicle's last known position is used: an SOS is never refused for its position. `note` is optional (300 characters). One open SOS per vehicle: pressing again answers `200` with the same SOS and only updates its position. `status` is `SENT`, then `ACKNOWLEDGED` (the control room has seen it: `acknowledged_by`, `acknowledged_at`), then `RESOLVED` (`resolved_by`, `resolution`). EMT's own vehicles only: a partner ambulance (`operator` `PARTNER`) gets `403` and nothing is recorded; its crew calls the control room. Each change also arrives on the live feed as an `sos` message (section 2.5). `GET /api/meta` gives `control_room_phone` (or `null`) for a \"Call control room\" button.", "sos_raise")
    x66 = _ep(rec, "GET", "/api/responders/{responder_id}/sos", "This vehicle's SOS history, newest first (50 at most).", "sos_list")
    x67 = _ep(rec, "POST", "/api/responders/{responder_id}/sos/{sos_id}/cancel", "The crew is safe after all, or pressed SOS by mistake: closes the SOS and its alert (`resolution` \"Cancelled by the crew\").", "sos_cancel")
    x68a = _ep(rec, "GET", "/api/responders/{responder_id}/assignments", "This vehicle's mission history, newest first: one row per assignment, from the offer until the vehicle was released, the same on any phone. Times and how it ended only: no patient, caller or clinical data (`emergency_type` is added only for staff with clinical view). `limit` 1 to 200, default 50; page back with `before_id`, the last row's `assignment_id`. Another vehicle's history is `403`.\n\n`result`: `ACTIVE` (still on it), `HANDED_OVER` (patient picked up by the ambulance; for an ambulance, handed over at the hospital), `CLOSED_ON_SCENE` (with `outcome`), `DECLINED` (the vehicle said no), `WITHDRAWN` (no answer in time, or dispatch took it back), `CANCELLED` (cancelled or a duplicate), `ENDED` (anything else). `completed` is true for `HANDED_OVER` and `CLOSED_ON_SCENE`. `on_scene_at` is for bikes only; times are `null` when that step did not happen during this assignment.", "assignments")
    x69 = _ep(rec, "GET", "/api/me/attendance", "Attendance belongs to a person, so it needs a phone sign-in; a vehicle's password gets `409 NOT_A_PERSON`. `missing_details` lists what the dashboard team must still enter (ID proof, and a valid driving licence for riders and drivers); while it is not empty, checking in and going `AVAILABLE` are refused with `409 DETAILS_MISSING`. `open` is the current check-in or `null`; `recent` the last 14 records, with `review` (`APPROVED`, `REJECTED` or `null`) and `review_note`.", "my_attendance", "attendance_not_a_person")
    x69a = _ep(rec, "POST", "/api/me/attendance/check-in", f"Start work. `multipart/form-data`: `photo` (a selfie, JPG or PNG, 5 MB) and, when the phone has a position, `lat`, `lng` and `accuracy_m`. Never refused for the place: more than {config.ATTENDANCE_FAR_KM:g} km from the vehicle's area, or no position, only adds to `flags` (`FAR_IN`, `NO_LOCATION_IN`, and the same with `_OUT`) for operations to review. Already checked in answers `200` with that record, so it is safe to repeat. `day` is the India-time date; a night shift belongs to the day it started.", "check_in")
    x69b = _ep(rec, "POST", "/api/me/attendance/check-out", f"End work: the same fields. `409 NOT_CHECKED_IN` when there is nothing open. A check-in left open for more than {config.ATTENDANCE_MAX_HOURS} hours counts as a forgotten check-out (`NO_CHECK_OUT`, `hours` `null`) and the next check-in starts a new record.", "check_out")
    x69c = _ep(rec, "POST", "/api/me/photo", "Add or replace the profile photo, so the dashboard team can see who has the vehicle. `multipart/form-data` with one field, `photo` (JPG or PNG, 4 MB). After a phone sign-in the photo is the person's own: the driver and the paramedic of one ambulance, or two riders of one bike, each keep theirs, and admins see it under Riders and crew. A bike signed in with its password keeps one photo for the account, which admins see in the account's profile.", "my_photo")
    x69d = _ep(rec, "GET", "/api/me/photo", "The photo itself, as the image file: the person's after a phone sign-in, otherwise the account's. `404` when there is none yet.")
    x70 = _ep(rec, "GET", "/api/crew/me", "Who is signed in (`crew`: name and `crew_role`), their ambulance (`vehicle`) and their open shift (`shift`, `null` off duty).", "crew_me_off")
    x71 = _ep(rec, "POST", "/api/crew/shift/start", "Go on duty in your ambulance, with the odometer reading if the app has it. Pressing it again answers `200` with the same open shift. A crew member moved to another ambulance since gets a new shift there; the old one ends.", "crew_start")
    x72 = _ep(rec, "GET", "/api/crew/checklist/template", "The vehicle check for this ambulance: each item's `key`, `label`, `group`, whether it is `required`, its `input` (`check`, `percent`, `number`) and `min_acceptable`. An ALS ambulance also checks its ventilator. `version` goes up when the list changes.", "crew_template")
    x73 = _ep(rec, "POST", "/api/crew/checklist", "Send the answers (`status` `ok`, `notOk` or `notApplicable`; `value` for levels; `note`). Every required item needs an answer (`400` names the missing ones); an old `template_version` is `409 VERSION_CONFLICT`. The server decides `readiness`: a required item not OK or under its minimum makes it `NOT_READY`, an optional item not OK `READY_WITH_WARNINGS`; `problems` lists the items. A `NOT_READY` check takes an available ambulance off the board. Repeat the check after fixing something.", "crew_check_bad", "crew_check")
    x74 = _ep(rec, "POST", "/api/responders/{responder_id}/status", "For crew signed in by phone, `AVAILABLE` needs an open shift and a latest check that is not `NOT_READY`:", "crew_not_on_duty", "crew_not_ready", "crew_available")
    x75 = _ep(rec, "POST", "/api/crew/shift/end", "Go off duty. `note` is required: a few words about the shift (`409 NOTE_NEEDED` without it); send `lat`, `lng` and `accuracy_m` too when the phone has a position. When nobody of the ambulance's crew is left on duty it goes `OFFLINE` and its shift record ends with this note and position. Refused during a trip (`409 ON_TRIP`): finish the trip first.", "crew_end")
    x76 = _ep(rec, "GET", "/api/crew/shifts", "For the dashboard (dispatch, operations, auditors), not the app: shifts newest first, each with its latest check (`?open_only=true`, `?responder_id=`). `GET /api/crew/checklists/{checklist_id}` gives one check's answers.", "crew_shifts", "crew_checklist")
    x23 = _ep(rec, "POST", "/api/auth/refresh", "Swap a still-valid token for a fresh one, for example every few hours or at the start of each shift. After it expires, sign in again with the password.")
    x24 = _ep(rec, "GET", "/api/me", "Who this token is. For a responder `responder_id` is the vehicle you act for.", "me_responder")
    x25 = _ep(rec, "POST", "/api/me/password", "Change your own password (required after the first sign-in or an admin reset). Minimum 12 characters, different from the current one. A wrong current password counts towards the lockout.", "change_password_bad")
    x26 = _ep(rec, "GET", "/api/meta", "Status and priority names and the lifecycle table.", "meta")
    x27 = _ep(rec, "POST", "/api/responders/{responder_id}/location", "Report this vehicle's position. Only your own `responder_id` is accepted. How often: see section 0.", "location")
    x27b = _ep(rec, "POST", "/api/responders/{responder_id}/location-status", 'Say whether this vehicle can be located: `{"state": "OFF"}` when location, or the app\'s permission to use it, is switched off on the phone; `NO_FIX` when it is on but has no position; `OK` when it works again. Send it when the state changes. Only your own `responder_id`. While an ambulance must be tracked (from accepting a case until the hospital takes the patient over), `OFF` raises the `AMBULANCE_LOCATION_OFF` alert for dispatch at once, naming the crew member, and `OFF` and `OK` go in the case\'s history. Separately, an ambulance that sends no position for 2 minutes in that time raises `AMBULANCE_NOT_TRACKED`. Answer: OKJSON.')
    x28 = _ep(rec, "POST", "/api/responders/{responder_id}/status", "Go on shift (`AVAILABLE`) or off shift (`OFFLINE`). Only your own vehicle. A vehicle on a case cannot go offline. The dashboard keeps a shift record of it for operations: send `lat`, `lng` and `accuracy_m` when the phone has a position (anywhere on earth; never refused for the place), and with `OFFLINE` a `note` of at least 3 characters about the shift, which the crew must write before they can end it (`409 NOTE_NEEDED` without it). The time is the server's.", "responder_status_no_note", "responder_status", "responder_status_back")
    x28a = _ep(rec, "GET", "/api/me/duty", "This vehicle's shift records: `open` (null when offline) and the last 14, newest first. Each has `start` and `end` with the time, the position and its distance from the centre of the vehicle's area, the `hours` and the `note`. `end_reason` is `ENDED_BY_CREW`, or says who else took the vehicle offline (`SET_OFFLINE_BY_STAFF`, `VEHICLE_DEACTIVATED`, `APP_DISCONNECTED`, `VEHICLE_NOT_READY`).", "my_duty")
    x29 = _ep(rec, "GET", "/api/responders", "A responder device gets a list holding only its own record (position, status, current case).", "responders_list")
    x30 = _ep(rec, "GET", "/api/hospitals", "The hospitals, their beds and specialties (read only), for showing where a patient is going.", "hospitals_list")
    x30a = _ep(rec, "GET", "/api/announcements", "The current announcements the admin sent to your kind of app (a bike sees those for the biker app, an ambulance those for the ambulance app), newest first. Read it when the app opens. While the live feed is open a new one arrives as `{\"type\": \"announcement\", \"action\": \"new\", \"announcement\": {...}}`, and `\"action\": \"withdrawn\"` with only the `id` means: stop showing it.", "announcements")
    x31 = _ep(rec, "GET", "/api/cases", "The case you are on, as a list of zero or one. Use it after reconnecting.", "responder_cases")
    x32b = _ep(rec, "GET", "/api/cases/{case_id}/patient-photo", "The patient's photo from the caller's family profile (raw JPG or PNG), copied when the SOS was raised, so the crew can recognise them. The case has `patient_photo` (`mime_type`, `size_bytes`, `at`) when there is one, else `null` (and this route is `404`). Only while you are on the case.")
    x32a = _ep(rec, "GET", "/api/cases/{case_id}/photos/{photo_id}", "A photo the caller added from the customer app (raw JPG or PNG). The case lists them in `caller_photos` (`id`, `mime_type`, `size_bytes`, `at`). For staff with clinical view and the hospital on the case. Not for any vehicle (decided 28 Dec 2026): a bike or an ambulance gets `403` here, and `caller_photos` is always `[]` in what it is sent.")
    x32 = _ep(rec, "GET", "/api/cases/{case_id}", "The full case you are on: caller and patient details, vitals, assessment, timeline, chat. Only while you are assigned to it; anything else is `403`.", "responder_case")
    x33 = _ep(rec, "POST", "/api/cases/{case_id}/transition", "Move the case along the lifecycle. A rider may make only the moves in the table below; any other target is `403`, an edge the lifecycle does not have is `409`.", "decline", "accept", "on_scene", "request_ambulance")
    x34 = _ep(rec, "POST", "/api/cases/{case_id}/vitals", "Record one vitals reading for the case you are on. Every field is optional but at least one measurement is needed (`400` otherwise); blood pressure needs both values. `taken_at` is when it was measured (default now, never more than 5 minutes ahead). Units: temperature in °C, glucose in mg/dL, `avpu` one of A, V, P, U.", "vitals", "err_400_responder")
    x35 = _ep(rec, "POST", "/api/cases/{case_id}/patient", "Add or change patient details on the case you are on. Only the fields sent change.", "patient")
    x36 = _ep(rec, "POST", "/api/cases/{case_id}/clinical", "Your on-scene assessment and the specialty the patient needs (`needed_specialty_id`, from the specialty list; `null` clears it). Dispatch uses it to pick the hospital. The assessment is four fields, each up to 1000 characters: `care_condition`, `care_first_aid`, `care_treatment`, `care_notes` (since 28 Dec 2026). Send only the ones that changed; an empty one is cleared. `assessment_note` is then built from them (\"Condition: ...\", one line per filled field) for whoever reads one text. Sending `assessment_note` itself (up to 1000 characters) still works and clears the four fields; both in one request is `400`.", "clinical")
    x37 = _ep(rec, "GET", "/api/cases/{case_id}/chat", "The case's team thread. A responder can read and post only while assigned to the case.", "chat_get")
    x38 = _ep(rec, "POST", "/api/cases/{case_id}/chat", "Post a text message (1 to 1000 characters) to everyone on the case. Text only, no editing or deleting.", "chat_post")
    x39 = _ep(rec, "POST", "/api/cases/{case_id}/chat/read", "Mark the thread read up to now (moves your unread marker).", "chat_read")
    x40 = _ep(rec, "GET", "/api/health", "Open. `OKJSON` when the API is up.", "health")
    x41 = _errors(rec, [
    (400, "A rule refuses it: an empty vitals reading, a wrong current password, a deactivated vehicle.", "Show the `detail`; fix and resend."),
    (401, "Missing, bad or expired token.", "Sign in again (refresh earlier to avoid it)."),
    (403, "Not your case or your vehicle; a move your role may not make, which is also what you get when dispatch has already moved the case on; a temporary password not yet changed.", "Re-read the case with `GET /api/cases` and carry on from its real state."),
    (404, "Unknown case or responder id.", "Drop it."),
    (409, "The lifecycle has no such edge from the case's current status (shown below with the hospital portal's example, the one account type that can reach it today). A rider's own moves are checked against its status first, so a rider normally gets `403` instead.", "Re-read the case."),
    (422, "A field is missing or out of range.", "Fix the request."),
    (429, "Five wrong passwords: the account is locked.", "Wait for `Retry-After` seconds."),
])
    x42 = _example(rec, "err_400_responder", "400: a vitals reading with no measurement")
    x43 = _example(rec, "err_401", "401: no token")
    x44 = _example(rec, "err_403_responder", "403: a case this vehicle is not on")
    x45 = _example(rec, "err_404", "404: unknown case")
    x46 = _example(rec, "err_409", "409: a move the lifecycle does not allow (hospital portal call)")
    x47 = _example(rec, "err_422_responder", "422: a bad coordinate")
    x48 = _example(rec, "err_429_login", "429: the account is locked")
    x49 = _block(_msg(rec, "bike", "case", "BIKE_ASSIGNED"))
    x50 = _block(_msg(rec, "bike", "chat"))
    x51 = _block(_msg(rec, "ambulance", "case", "AMBULANCE_ASSIGNED"))
    x52 = _example(rec, "ambulance_accept", "Accept")
    x53 = _example(rec, "ambulance_location", "Location")
    x54 = _example(rec, "pickup", "Pickup")
    x55 = _example(rec, "at_hospital", "Arrived")
    x56 = _example(rec, "prealert_accept", "Accept a pre-alert")
    x57 = _example(rec, "handover", "Hand over")
    x58 = _example(rec, "treatment", "A treatment update")
    x59 = _example(rec, "beds", "Update free beds")
    x60 = _block(_msg(rec, "hospital", "chat"))
    d = f"""# EMT Central Dashboard: API contract for the field apps

This is the contract between the dashboard's API and the three apps that send it data: the **customer app** (the SOS app),
the **rider (bike) app** and the **ambulance app**. A short reference for the **hospital portal** is at the end, because it
uses the same API.

> **This file is generated.** Every request and response below was produced by calling the real API
> (`backend/tools/gen_api_contract.py` drives one whole case through the public HTTP API on a fresh demo database).
> Do not edit it by hand: change the API or `backend/tools/api_contract.py` and regenerate. A test fails if a route a device
> role may call is missing from the section for that app. All people, phones and clinical values in the examples are demo data.

## 0. Conventions every app follows

* **Base URL:** `https://<dashboard host>/api` for requests and `wss://<dashboard host>/ws` for the live feed. JSON in and out
  (`Content-Type: application/json`). The examples show paths relative to the host (`POST /api/cases`).
* **Authentication:** `Authorization: Bearer <access_token>` on every call except the open ones (`GET /api/health`,
  `POST /api/auth/login`, `POST /api/app/register`). How each app gets its token is in its own section.
* **Times** are UTC ISO-8601 strings with milliseconds, for example `2026-12-11T08:09:08.645+00:00`. The dashboard shows India time.
  Apps send times (only `taken_at` on a vitals reading) in ISO-8601 with an offset.
* **Coordinates** are decimal degrees, WGS84. The API rejects points outside the Bengaluru box (latitude 12.70 to 13.25, longitude 77.30 to 77.90) with `422`.
* **Errors** are `{{"detail": "<text for a person>"}}`. A `422` carries a list: `{{"detail": [{{"loc": ["body", "lat"], "msg": "..."}}]}}`.
* **Who you are** is always taken from your token. No call accepts an actor, a user name or a role from the body. Everything you do is
  written to the case's audit trail under your account.
* **Nothing is retried for you.** Calls that change a case are not idempotent: if a call times out, read the case (`GET /api/cases/{{id}}`)
  before sending it again.

### Status codes every app must handle

| Code | Meaning in this API |
|---|---|
| `400` | The request is understood but refused by a rule (feedback before the case is closed, a vitals reading with no measurement, a wrong current password). The `detail` says why. Do not retry unchanged. |
| `401` | No token, a bad token, or an expired one. Refresh it (`POST /api/auth/refresh`) while it is still valid; once it has expired, sign in again (customer app: register again). |
| `403` | You are signed in but may not do this: a case that is not yours, a move your role may not make, or (customer app) a blocked install. Any field app also gets `403` with `This app has been disconnected by the control room` after an admin disconnects it (sign-in included); show that message and stop calling until the control room connects it again. Do not retry. |
| `404` | The case, responder or hospital does not exist. |
| `409` | The case's lifecycle does not allow that move from its current status. Read the case and decide again. |
| `422` | The body failed validation (a missing or out-of-range field). Fix the request. |
| `429` | Too many wrong passwords (the account is locked for a few minutes) or too many wrong registration keys (the address waits). Honour the `Retry-After` header (seconds). |

### The case lifecycle

A case only ever moves along these edges (`backend/app/state_machine.py` is the single definition). `CLOSED`, `CLOSED_NO_TRANSPORT`,
`CANCELLED` and `DUPLICATE` are final.

| From | May go to |
|---|---|
{lifecycle}

The full table is also served by `GET /api/meta` (`transitions`).

### Location updates

Only the rider and ambulance apps send positions: `POST /api/responders/{{id}}/location`. The dashboard marks a position **stale after {stale} seconds**
without an update and ranks stale responders last when it looks for the nearest one, so send **at least every 30 seconds while the app is online**.
Recommended: **every 5 seconds while en route** (to the scene or to the hospital) and **every 15 seconds otherwise** while on shift.
There is no server-side rate limit today. (The 5 s and 15 s figures are my recommendation and are to be confirmed with operations;
the {stale} s stale limit is a setting in `backend/app/config.py`.) The customer app sends its position once, inside the SOS, and never again.

### Emergency type (optional, on every SOS)

An SOS may carry `emergency_type`, one of the codes below (anything else is a `422`). It is optional: send it when the person has said what is wrong
(the customer app's picker, or the call-taker's phone dialog on the dashboard). When it is sent, the dashboard sets the case's starting `priority`
from its rule table (the **suggested priority** column shows the shipped defaults, which an admin can change on the Rules page; they are placeholders until operations confirms them),
records that as an `AUTO_PRIORITY` event by `system:priority-rules`, and alerts dispatch at once if it is `CRITICAL`. A dispatcher still confirms or changes it. With no type the case
starts at `NORMAL` and waits for a dispatcher, exactly as before. The type is health information: only the dispatch, operations and doctor roles and the responder on the case ever see it; the customer app never gets it back.
The current list is also served by `GET /api/meta` (`emergency_types`: `code` and `label`).

| `emergency_type` | Label | Suggested priority (default) |
|---|---|---|
{types_table}

---

## 1. Customer app (role `USER_APP`)

### 1.1 Signing in and refreshing the token

There is **no username or password**. Each install registers once with a **registration key** that the dashboard admin sets
(Admin > App installs). The key is shared by the app builds, so keep it in the app's configuration, not in the open.

{x1}
{x2}
An admin can **block** an install. From then on every call from it, including `refresh` and the live feed, is refused with `403` and the detail
`This app install has been blocked`; show the customer a message to call the emergency number instead.

### 1.2 Order of calls through a case

1. `POST /api/app/register` once, at first launch. Keep the token.
2. `POST /api/cases` when the customer presses SOS. Send the position (and an optional description, emergency type, caller name and phone). The response is the customer view of the new case: keep its `id` and `code`.
3. Open the live feed `wss://.../ws?token=<token>` and show each `case` message: `NEW` → `TRIAGED` (priority set) → `BIKE_ASSIGNED` (a bike `code` and `eta_min` appear) → `BIKE_EN_ROUTE` → `BIKE_ON_SCENE` → `AMBULANCE_ASSIGNED` (ambulance `code` and `eta_min`) → `AMBULANCE_EN_ROUTE` → `PATIENT_PICKED_UP` → `AT_HOSPITAL` → `HANDED_OVER` → `CLOSED`.
   If the feed drops, call `GET /api/cases/{{id}}` for the current state, then reconnect.
4. While the case is open the customer may add what they know: `POST /api/cases/{{id}}/patient` (name, age, conditions, allergies, any field optional).
5. A second SOS while one is open does **not** create a second case: it is added to the open one (`200`, `"attached": true`, with a `message` to show). Do not retry it as a new emergency.
6. After `CLOSED` (or `CLOSED_NO_TRANSPORT`) the app may send `POST /api/cases/{{id}}/feedback` (a rating 1 to 5 and a comment).

### 1.3 Endpoints the customer app may call

{x3}
{x4}
{x4a}
{x5}
{x6}
{x7}
{x7a}
{x7b}
{x7c}
{x8}
{x9}
{x10}
{x11}
### 1.4 Errors the customer app must handle

{x12}{x13}{x14}{x15}{x16}{x17}{x18}{x19}{x20}
### 1.5 Live updates

Connect to `wss://<host>/ws?token=<token>` (the token goes in the query string because browsers and many mobile socket libraries cannot set headers on a WebSocket).
The app receives **`case` messages, only for cases its install created, and only the customer fields**, and **`notification` messages, only for its own inbox**
(section "Customer app"). It never receives chat, alerts, responders, stats, hospital beds or configuration messages. The server sends nothing else and ignores anything the app sends (a periodic ping text is fine as a keep-alive).

A `case` message when a bike has been assigned:

{x21}
Fields: `type` (always `case`); `case.id`; `case.code` (the code to read out to the caller); `case.status` (section 0); `case.priority` (`CRITICAL`, `HIGH` or `NORMAL`; it starts from the emergency type's rule, or `NORMAL` with no type, and a dispatcher may change it);
`case.created_at`; `case.bike` and `case.ambulance`, each `null` or `{{"code", "eta_min"}}`. `eta_min` is a straight-line estimate in minutes and becomes `null` once that vehicle has reached the scene or the patient is on board.

The feed ends with close code **4401** (token missing, bad or expired: refresh or register again) or **4403** (not allowed: the install is blocked). Reconnect with a back-off of a few seconds.
Nothing is replayed after a reconnect, so call `GET /api/cases` once when the feed reopens.

{HOSTED_FEED}

### 1.6 What the customer app can never see

* Any case another install, a call-taker or a dispatcher created, in any call or on the live feed.
* Caller or patient details of any case (including its own: it sent them, the API never returns them), clinical data, vitals, the case history or timeline, chat, internal notes.
* Which hospital the patient is going to, or anything about a responder beyond the vehicle on its own case. While its case is open, each assigned
  vehicle (`bike`, `ambulance`) carries `code`, `eta_min`, `crew_name`, `contact_phone` and `registration_no`, plus `lat` and `lng` until that vehicle
  has arrived (then `null`). Once the case is over only `code` and `eta_min` (null) remain.
* Priorities set by others beyond the case's own `priority` field, SLA figures, alerts, other cases' duplicates, reports, the audit log, master data, other installs.

### 1.7 Customer data beyond the SOS (`/api/app/v1`)

Profile, consent, "Delete my data", medical records, bookings, payments, notifications and push devices. These follow the customer app's own
contract (EMT USER APP repo, `docs/API_CONTRACT.md` sections 2, 3, 5, 6 and 7) path for path, so the app's `API_BASE_URL` is `<dashboard>/api/app/v1`.
Same install token as above. Only `USER_APP` accounts may call them (staff get `403`), and each install sees only its own data. Field names are camelCase,
times are UTC with a zone (a time without one is refused), lists are `{{ "data": [...] }}`, and errors carry `message` (shown to the user) next to `detail`.
Tests: `backend/tests/test_customer_app.py`, `backend/tests/test_supabase_sign_in.py`.

| Area | Endpoints (all under `/api/app/v1`) |
|---|---|
| Phone sign-in | `POST /auth/supabase` `{{ "accessToken": "<Supabase Auth access token>" }}`, sent with the install's own token, after the app signs in by phone OTP through Supabase Auth. The token is checked against the project's public keys (ES256, `EMT_SUPABASE_URL`; nothing secret on this server). Returns `{{ install_id, access_token, token_type, expires_at, phone, switched }}`: use that `access_token` from then on, for REST, `/ws` and SOS alike. A first sign-in claims the install it comes from (what was saved before signing in stays); the same person on another phone gets their own account back (`switched: true`); another person on a phone that is already someone's gets a new account. A refused token: `403`; not set up: `503`. On sign-out the app drops the token and registers again. Bookings then carry the verified number |
| Account | `DELETE /me` erases the install's profile, consent, records, inbox and devices, removes personal details from its bookings, unlinks the phone sign-in, and switches the install off (its token stops working). SOS cases stay. `GET`, `PUT` and `DELETE /me/consent`; every change is kept in a consent log |
| Profile | `GET /me/patients`, `PUT /me/patients/{{id}}`, `DELETE /me/patients/{{id}}`; the same for `/me/emergency-contacts` (at most 5, 10-digit mobiles) and `/me/addresses`. Ids come from the phone; `PUT` is create-or-replace and `DELETE` succeeds if already gone. A family member's photo: `PUT /me/patients/{{id}}/photo` (multipart `photo`, JPG or PNG checked by content, 1 MB, create-or-replace), `GET` (raw image, `404` if none), `DELETE`; deleting the patient or the account deletes it. An SOS with `patient_ref` (that family member's id) gets a copy of the photo for the crew (`GET /api/cases/{{id}}/patient-photo`, clinical view and the responder or hospital on the case only) |
| Records | `GET /records`; `POST /records` (multipart `id, patientId, type, title, documentDate, notes, file`; create-or-return by id; JPG, PNG or PDF checked by content; 10 MB); `GET /records/{{id}}/file`; `PATCH /records/{{id}}` (sharing consent, logged, or an edit); `DELETE /records/{{id}}` |
| Services | `GET /services`: `{{ data: [{{ option, category, priceInr, priceUnit: "visit\|day", durationMinutes, active, updatedAt }}] }}`, every service in display order, paused ones too (`active: false`, the app hides them). Staff change prices and pause services on the Bookings page (`GET /api/services`, `PUT /api/services/{{option}}` `{{ priceInr?, active? }}`, permission `services.manage`: Admin and Operations; audited) |
| Bookings | `GET /bookings/slots?option=&date=` (the day in IST; fixed windows, at least an hour ahead, a week at most; empty for a paused service), `POST /bookings` (price copied from the current catalog; `expectedPriceInr`, if sent, must match it or `409`; a paused service: `409`; later price changes never touch a booking), `GET /bookings`, `PATCH /bookings/{{id}}` (reschedule), `POST /bookings/{{id}}/cancel` (no change within 2 hours of the start: `409`), `POST /bookings/{{id}}/payment/order`, `POST /bookings/{{id}}/payment/verify`, `POST /bookings/{{id}}/feedback` `{{ rating: 1-5, comment? }}` (once, after the visit is over; otherwise `409`; returns the booking). A booking carries `feedback: {{ rating, comment, at }}` or `null`; staff see it on the Bookings page |
| Inbox | `GET /notifications` (newest first; booking, payment and SOS events add entries). SOS entries (`type: "sos"`): received, responder on the way, responder arrived, ambulance on the way, on the way to hospital, reached the hospital, completed, cancelled, joined with another report; never clinical detail or the hospital's name; `route` is `/tracking/{{case id}}` while open and `/cases/{{case id}}` once over. An assignment the crew has not accepted yet adds none. When a visit ends, "How was our service?" asks for a rating, once (not for funeral services), `POST /notifications/{{id}}/read`, `POST /notifications/read-all`. Each new entry is also sent at once on the install's live feed (`/ws`) as `{{ "type": "notification", "notification": {{ id, type, createdAt, title, body, route, read }} }}`, the same shape as the list. Nothing is replayed: load the list after every (re)connect |
| Push | `POST /me/devices` (upsert), `DELETE /me/devices/{{token}}` |

**Doctors' side (dashboard).** `GET /api/patients?q=&case_id=&page=`, `GET /api/patients/{{install}}/{{patient}}`, `.../photo` and `GET /api/patients/{{install}}/records/{{id}}/file` need `patients.view` (doctors and admins). They show customers whose consent version is 2 or later, and only documents whose `sharedWithDoctorsAt` is set; anything else is `404`. Every profile or document opened is in the audit log (`PATIENT_ACCESS`). Files answer `503` while the file storage is unreachable: try again later.

Not yet: confirmed prices (the starting ones in `config.SERVICE_CATALOG` are placeholders until operations sets the real ones on the Bookings page), Razorpay orders, webhooks and refunds (only test payments,
and only in dev), sending push (needs the Firebase server credentials), encryption of stored files.

---

## 2. Rider (bike) app (role `RESPONDER`, vehicle type `BIKE`)

The rider app and the ambulance app use the same account type (`RESPONDER`) and the same endpoints. This section is the full reference; section 3 lists the
ambulance app's endpoints and what differs. A responder account is bound to **one** bike (or ambulance): it can read and change only that vehicle and the case it is on.

### 2.1 Signing in and refreshing the token

Apps cannot sign up. The dashboard team creates one login per vehicle on **Admin > Fleet > Create login** (the username is the vehicle code, for example
`{f['bike']}`) and gives the username and password to the crew. A vehicle login keeps that password, also after an admin resets it (the old one stops
working at once). Only a person's account is forced to change a temporary password: then every other call returns `403` with the header
`X-Must-Change-Password: 1` until `POST /api/me/password` succeeds; an app should still handle that answer.

{x22}
A **rider** can sign in with their phone number instead, once the admin has added them on **Admin > Riders** and put them on a bike:

{x61}
{x62}
Or with a **Firebase phone sign-in**, where Firebase sends the SMS instead of this server:

{x68}
{x23}
### 2.2 Order of calls through a case

1. **Start of shift:** sign in, `GET /api/me` (note `responder_id`), open the live feed (2.5), `POST /api/responders/{{responder_id}}/status` `{{"status": "AVAILABLE"}}`, start sending locations.
2. **Offered a case:** the live feed delivers a `case` message with `status` `BIKE_ASSIGNED` and `bike_id` equal to your `responder_id` (or poll `GET /api/cases`). You have the accept timeout (60 s by default, an admin setting) to answer; after that the dispatcher system takes the case back. If you decline (move it to `TRIAGED`), the answer shows the case as `TRIAGED` with no bike: it has left you, and the system offers it to the next nearest bike.
3. **Accept or decline:** accept with `POST /api/cases/{{id}}/transition` `{{"to": "BIKE_EN_ROUTE"}}`; decline with `{{"to": "TRIAGED"}}` and a `note`. A declined case goes back to dispatch and is offered to the next bike; you are not offered it again.
4. **On scene:** `{{"to": "BIKE_ON_SCENE"}}`.
5. **Assessment:** `POST .../vitals` (repeat as often as readings change), `POST .../patient`, `POST .../clinical` (assessment note and the specialty the patient needs), and `POST .../chat` to talk to dispatch, the doctor and the hospital.
6. **Treated here:** `{{"to": "CLOSED_NO_TRANSPORT"}}`. **Needs transport:** `{{"to": "AMBULANCE_REQUESTED"}}`. Dispatch assigns an ambulance and a hospital; you stay with the patient until the ambulance has picked them up.
7. The rest (ambulance en route, pickup, at hospital, handover, closure) is done by the ambulance crew, the hospital and dispatch (sections 3 and 4). Your feed keeps showing the case.

### 2.3 Endpoints the rider app may call

Not for bike riders: `GET /api/crew/me`, `POST /api/crew/shift/start`, `POST /api/crew/shift/end`, `GET /api/crew/checklist/template` and
`POST /api/crew/checklist` are for ambulance crew (section 3.4). A bike rider calling them gets `409` with `code` `NOT_CREW`.

{x24}
{x25}
{x63}
{x64}
{x65}
{x66}
{x67}
{x68a}
{x69}
{x69a}
{x69b}
{x69c}
{x69d}
{x26}
{x27}
{x27b}
{x28}

{x28a}
{x29}
{x30}
{x30a}
{x31}
{x32}
{x32a}
{x32b}
{x33}
Moves a field app may make (`backend/app/auth.py`, `FIELD_MOVES`):

| Vehicle | When the case is | You may move it to |
|---|---|---|
{moves}
{x34}
{x35}
{x36}
{x37}
{x38}
{x39}
{x40}
### 2.4 Errors the rider app must handle

{x41}{x42}{x43}{x44}{x45}{x46}{x47}{x48}
### 2.5 Live updates

Connect to `wss://<host>/ws?token=<token>`. A responder device receives:

* `case` messages **in full** (the whole case record, including caller, patient, vitals and timeline, because the rider treats the patient) for the case where `bike_id` or `ambulance_id` is its own vehicle;
* `chat` messages for that case.

Nothing else: no other cases, no responders, stats, alerts, hospital beds or configuration. The offer arrives as a `case` message with `status` `BIKE_ASSIGNED`:

{x49}
A chat message from dispatch:

{x50}
Fields: `type`; for `case` the `case` object (the same record `GET /api/cases/{{id}}` returns; `status`, `bike_id`, `ambulance_id`, `hospital_id`, `lat`/`lng`, `events` and so on); for `chat`: `case_id`, `message` (`id`, `kind` `TEXT` or `CALL`, `sender_actor`, `sender_name`, `sender_role`, `text`, `at`) and the ids `bike_id`, `ambulance_id`, `hospital_id` the server used to route it.
A case a dispatcher takes away from you (a timeout, a reassignment) simply stops arriving; confirm with `GET /api/cases`.
An `sos` message (`sos`: the same object `POST .../sos` returns) arrives whenever your vehicle's SOS is raised, acknowledged by the control room or resolved.
Close codes: **4401** (token missing, bad or expired), **4403** (not allowed: a temporary password has not been changed). Nothing is replayed after a reconnect: call `GET /api/cases` when the feed reopens.

{HOSTED_FEED}

### 2.6 What the rider app can never see

* Any case it is not assigned to, and the list of all cases, other responders (position, status or phone), stats, alerts, reports, the audit log, master data, users.
* Another vehicle's chat, or a case's chat once it is not assigned to it.
* Configuration rules (SLA targets, timeouts), other hospitals' beds beyond the read-only hospital list.
* Once the bike is released (at patient pickup) it stops receiving that case's live messages, and reading the case or its chat answers `403`. The same holds for an ambulance after handover.

---

## 3. Ambulance app (role `RESPONDER`, vehicle type `AMBULANCE`)

Same account type, same sign-in and token refresh as section 2.1 (the username is the ambulance code, for example `{f['ambulance']}`), same live feed as 2.5,
same locations as section 0. The endpoints it may call are exactly the rider app's, listed here; the descriptions and examples are in section 2.3.

**What a crew does not get (decided 23 Dec 2026).** Every answer and live message to an ambulance has the caller's and the patient's identity blanked: `caller_name`, `caller_phone`, `patient_name`, `patient_phone` and `patient_photo` are `null` (also in duplicate links and merged cases), an additional caller's history line reads "Additional caller (name and phone hidden)", and `GET /api/cases/{{id}}/patient-photo` is `403`. The medical details stay (age, sex, conditions, allergies, vitals, notes) and so does the exact pickup place. No vehicle, bike or ambulance, gets the caller's photos (decided 28 Dec 2026): `caller_photos` is `[]` and `GET /api/cases/{{id}}/photos/{{photo_id}}` is `403`. The bike rider on scene briefs the crew. Chat text is not filtered: staff must not type phone numbers there.

| Endpoint | Used for |
|---|---|
| `POST /api/auth/login` | Sign in (section 2.1) |
| `POST /api/auth/otp/request`, `POST /api/auth/otp/verify` | Sign-in by phone code: a DRIVER or PARAMEDIC an admin put on this ambulance (section 3.4) |
| `POST /api/auth/firebase` | The same sign-in when Firebase sends the SMS and checks the code (section 2.1) |
| `POST /api/auth/refresh` | Refresh the token |
| `POST /api/me/push-token`, `POST /api/me/push-token/remove` | Push messages about offers on this phone |
| `GET /api/me` | Who this token is; `responder_id` is the ambulance |
| `GET /api/realtime/token` | Token and channels for the hosted live feed (section 2.5) |
| `POST /api/me/password` | Change the password |
| `GET /api/meta` | Status names, the lifecycle and `control_room_phone` |
| `GET /api/health` | Is the API up |
| `POST /api/responders/{{responder_id}}/location` | Position, every 5 s while en route |
| `POST /api/responders/{{responder_id}}/location-status` | Location switched off on the phone, no fix, or working again: while on a case, off alerts dispatch |
| `POST /api/responders/{{responder_id}}/status` | On or off the board; crew signed in by phone only during their shift and after a passed vehicle check |
| `GET /api/crew/me` | The crew member, their ambulance and their open shift (section 3.4) |
| `POST /api/crew/shift/start`, `POST /api/crew/shift/end` | Start and end the shift (section 3.4) |
| `GET /api/crew/checklist/template`, `POST /api/crew/checklist` | The vehicle check (section 3.4) |
| `POST /api/responders/{{responder_id}}/sos` | The crew is in danger: alerts dispatch at once |
| `GET /api/responders/{{responder_id}}/sos` | Its SOS history and whether each was acknowledged |
| `POST /api/responders/{{responder_id}}/sos/{{sos_id}}/cancel` | The crew is safe: closes its SOS |
| `GET /api/responders/{{responder_id}}/assignments` | Its mission history: times and how each case ended (see 2.3) |
| `GET /api/me/duty` | Its shift records: when and where it went online and offline (see 2.3) |
| `GET /api/me/attendance` | The signed-in person's attendance and missing details (see 2.3) |
| `POST /api/me/photo`, `GET /api/me/photo` | The profile photo (the person's after a phone sign-in, otherwise the account's), which admins see on the dashboard (see 2.3) |
| `POST /api/me/attendance/check-in`, `POST /api/me/attendance/check-out` | Start and end the working day with a photo and position (see 2.3) |
| `GET /api/responders` | Its own record only |
| `GET /api/hospitals` | Destination hospital, beds and specialties (read only) |
| `GET /api/announcements` | The admin's current announcements for the ambulance app |
| `GET /api/cases` | The case it is on |
| `GET /api/cases/{{case_id}}` | The full case (patient, vitals, assessment, destination hospital) |
| `GET /api/cases/{{case_id}}/photos/{{photo_id}}` | A photo the caller added from the app: `403` for a vehicle since 28 Dec 2026 |
| `GET /api/cases/{{case_id}}/patient-photo` | The patient's photo from the caller's family profile (`404` if none) |
| `POST /api/cases/{{case_id}}/transition` | Accept, decline, pick up, arrive |
| `POST /api/cases/{{case_id}}/vitals` | Vitals during transport |
| `POST /api/cases/{{case_id}}/patient` | Patient details |
| `POST /api/cases/{{case_id}}/clinical` | Assessment (four fields, or one note) and needed specialty |
| `GET /api/cases/{{case_id}}/chat` | Read the case thread |
| `POST /api/cases/{{case_id}}/chat` | Post to the case thread |
| `POST /api/cases/{{case_id}}/chat/read` | Mark the thread read |

### 3.1 Order of calls through a case

1. **Start of shift:** as 2.2 step 1. A crew member signed in by phone first starts the shift and does the vehicle check (section 3.4).
2. **Offered a case:** a `case` message with `status` `AMBULANCE_ASSIGNED` and `ambulance_id` equal to your `responder_id` (the case carries `hospital_id` and the hospital's name: that is where you are going):

{x51}
3. **Accept or decline:** `{{"to": "AMBULANCE_EN_ROUTE"}}` accepts; `{{"to": "AMBULANCE_REQUESTED"}}` declines (the case goes back to dispatch for another ambulance).

{x52}4. **Locations** every 5 seconds from now on.

{x53}5. **Patient on board:** `{{"to": "PATIENT_PICKED_UP"}}`. Vitals during transport with `POST .../vitals`.

{x54}6. **Arrived at the hospital:** `{{"to": "AT_HOSPITAL"}}`. The hospital has been sent a pre-alert; it takes the patient over and records the handover (section 4); dispatch closes the case.

{x55}### 3.2 Errors the ambulance app must handle

Exactly those in 2.4. An ambulance may make only the moves in the `ambulance` rows of the table in 2.3; anything else is `403`.

### 3.3 What the ambulance app can never see

Exactly what 2.6 lists, for the case it is on. Its live feed carries the case from the moment it is assigned.

### 3.4 Crew shifts and the vehicle check

An admin adds each crew member on **Admin > Riders** with `crew_role` `DRIVER` or `PARAMEDIC` and puts them on an ambulance (`responder_id`); the ambulance
needs an app login (**Fleet > Create login**). They sign in with their phone (`POST /api/auth/otp/request`, then `/verify`, or `POST /api/auth/firebase`, as in 2.1) and act as the
ambulance. The driver and the paramedic of one ambulance each have their own shift. A sign-in with the ambulance's password is not a person: it has
no shift and is not held by these rules (the simulator signs in that way). Errors here are `409` with a `code`: `NOT_CREW` (a bike rider, a password
sign-in, or a crew member an admin moved since), `SHIFT_CLOSED`, `CHECKLIST_INCOMPLETE`, `VEHICLE_NOT_READY`, `VERSION_CONFLICT`, `ON_TRIP`.
Staff see the shifts live: a `crew_shift` message on the dashboard's feed (not sent to devices).

{x70}
{x71}
{x72}
{x73}
{x74}
{x75}
{x76}

---

## 4. Hospital portal (reference; not one of the three apps)

A hospital account (`hosp-<id>` in the demo) is bound to one hospital. It reads only cases going to its hospital and answers pre-alerts. These are its endpoints; the three
apps above never call them.

| Endpoint | Used for |
|---|---|
| `POST /api/auth/login`, `POST /api/auth/refresh`, `GET /api/me`, `POST /api/me/password`, `GET /api/meta`, `GET /api/health` | As for the other apps |
| `GET /api/cases` | The cases routed to this hospital |
| `GET /api/realtime/token` | Token and channels for the hosted live feed (its channel is `emt:hospital:<id>`; steps in section 2.5) |
| `GET /api/cases/{{case_id}}` | One such case, in full (it receives the patient) |
| `GET /api/cases/{{case_id}}/photos/{{photo_id}}` | A photo the caller added from the app: `403` for a vehicle since 28 Dec 2026 |
| `GET /api/cases/{{case_id}}/patient-photo` | The patient's photo from the caller's family profile (`404` if none) |
| `POST /api/cases/{{case_id}}/prealert/accept` | Accept the pre-alert (the ambulance is on its way) |
| `POST /api/cases/{{case_id}}/prealert/decline` | Decline it (`reason`: `NO_BEDS`, `NO_SPECIALIST` or `OTHER`); dispatch picks another hospital |
| `POST /api/cases/{{case_id}}/transition` | Only `HANDED_OVER`, only for its own cases |
| `POST /api/cases/{{case_id}}/treatment` | Treatment updates after handover (`UNDER_TREATMENT`, `ADMITTED`, `ICU`, `REFERRED`, `DISCHARGED`) |
| `POST /api/hospitals/{{hospital_id}}/beds` | The current number of free beds |
| `GET /api/cases/{{case_id}}/chat`, `POST /api/cases/{{case_id}}/chat`, `POST /api/cases/{{case_id}}/chat/read` | The case thread, while the case is going to this hospital |

{x56}{x57}{x58}{x59}
Its live feed carries only `chat` messages for cases going to it:

{x60}
---

## 5. Where the data goes

Everything an app sends is a row in the case's audit trail under the app's own account (`user-app:install-xxxxxxxx`, `bike:B-JAY-2`, `ambulance:AMB-01`, `hospital:hosp-1`), so the dashboard can show who did what and when,
and the reports (turnaround per stage, SLA, resource use, hospitals, outcomes and feedback) are built from those rows. The recorded run above was case `{case_id}` of this demo database.
"""
    return d


HOSTED_FEED = """**In the hosted system the feed comes from Supabase Realtime, not `/ws`.** The hosted API runs as serverless functions, which cannot hold a
socket, so it publishes the same messages (same JSON, same filtering) to private Realtime channels. To listen:

1. `GET /api/realtime/token` with your bearer token returns `{"token": "<jwt>", "expires_in": 300, "topics": ["emt:..."]}`. `topics` is the list of channels
   you may join (your own and no others: `emt:responder:<id>` for a responder device, `emt:hospital:<id>` for a hospital, `emt:install:<actor>` for a
   customer install). `403` means this account has no live feed (blocked install, temporary password still to change); `401` means sign in again.
2. Open `wss://<project>.supabase.co/realtime/v1/websocket?apikey=<publishable key>&vsn=1.0.0` and, for each topic, send a `phx_join` on
   `realtime:<topic>` with `config: {"broadcast": {"self": false}, "presence": {"key": ""}, "private": true}` and `access_token: <token>`. A Supabase Realtime
   client library does the same with `realtime.setAuth(<token>)` and `channel(<topic>, {config: {private: true}})`. The publishable key is public by design;
   an app never holds any other Supabase key.
3. Each message arrives as the Broadcast event `emt` whose payload is the message described in this section.
4. Before the token expires (about 4 minutes in) call `GET /api/realtime/token` again and send the new token on each channel as an `access_token` event. A channel
   whose token expires without renewal is closed. Revoking an account (blocking an install, deactivating a user) takes effect within the 5-minute token life.
5. If a join fails (for example right after a brand-new project starts), wait a few seconds and join again with a fresh token. Nothing is replayed after a
   reconnect: reload with `GET /api/cases`."""


def write_document(path: Path = DOC_PATH) -> str:
    text = render(run_script())
    path.write_text(text, encoding="utf-8", newline="\n")
    return text
