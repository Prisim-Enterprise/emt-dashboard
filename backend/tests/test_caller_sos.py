"""The caller's own SOS from the customer app: cancel, live location and photos. Through the HTTP API."""

from fastapi.testclient import TestClient

from app import config
from helpers import SOS, H, _STEPS, fresh_client

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PDF = b"%PDF-1.4\n"


def install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def app_sos(c: TestClient, h: dict) -> int:
    r = c.post("/api/cases", json=SOS, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def advance(c: TestClient, case_id: int, state: str) -> None:
    """Drive the case as the dispatcher until it reaches `state`."""
    for reached, suffix, body in _STEPS:
        r = c.post(f"/api/cases/{case_id}/{suffix}", json=body, headers=H(c, "asha"))
        assert r.status_code == 200, f"{suffix}: {r.text}"
        if reached == state:
            return
    raise AssertionError(state)


def staff_case(c: TestClient, case_id: int, user: str = "asha") -> dict:
    return c.get(f"/api/cases/{case_id}", headers=H(c, user)).json()


# ---------------------------------------------------------------- cancel

def test_caller_cancels_before_help_arrives_and_dispatch_sees_who_did_it():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "BIKE_EN_ROUTE")
    r = c.post(f"/api/cases/{cid}/caller-cancel", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "CANCELLED" and set(r.json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    last = staff_case(c, cid)["events"][-1]
    assert last["to_status"] == "CANCELLED" and last["actor"].startswith("user-app:") and "caller" in last["note"]
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=h).status_code == 409  # already over


def test_caller_cannot_cancel_once_a_responder_is_on_scene():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "AMBULANCE_REQUESTED")  # the bike reached the patient before the ambulance was asked for
    r = c.post(f"/api/cases/{cid}/caller-cancel", headers=h)
    assert r.status_code == 409 and "responder" in r.json()["detail"]


def test_only_the_install_that_raised_the_case_may_act_on_it():
    c = fresh_client()
    h, other = install(c), install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.93, "lng": 77.59}, headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("p.jpg", JPEG)}, headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=H(c, "asha")).status_code == 403  # staff use /transition


# ---------------------------------------------------------------- live location

def test_caller_location_reaches_the_dispatcher_until_someone_is_on_scene():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    r = c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.9301, "lng": 77.5899, "accuracy": 12}, headers=h)
    assert r.json() == {"ok": True}
    seen = staff_case(c, cid)
    assert (seen["caller_lat"], seen["caller_lng"], seen["caller_accuracy_m"]) == (12.9301, 77.5899, 12)
    assert seen["caller_located_at"]
    assert c.post(f"/api/cases/{cid}/caller-location", json={"lat": 1.0, "lng": 77.59}, headers=h).status_code == 422  # outside Bengaluru
    advance(c, cid, "BIKE_ON_SCENE")
    r = c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.95, "lng": 77.60}, headers=h)
    assert r.json() == {"ok": True, "ignored": True}
    assert staff_case(c, cid)["caller_lat"] == 12.9301


# ---------------------------------------------------------------- photos

def test_caller_photos_are_checked_capped_and_only_for_clinical_staff():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("doc.pdf", PDF)}, headers=h).status_code == 400
    for n in (1, 2, 3):
        r = c.post(f"/api/cases/{cid}/photos", files={"photo": (f"p{n}.jpg", JPEG)}, headers=h)
        assert r.status_code == 201 and r.json()["photo_count"] == n
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("p4.jpg", JPEG)}, headers=h).status_code == 409

    photos = staff_case(c, cid)["caller_photos"]
    assert len(photos) == 3 and photos[0]["mime_type"] == "image/jpeg"
    url = f"/api/cases/{cid}/photos/{photos[0]['id']}"
    got = c.get(url, headers=H(c, "asha"))
    assert got.status_code == 200 and got.content == JPEG
    assert c.get(url, headers=H(c, "auditor")).status_code == 403  # sees cases, but not health data
    assert "caller_photos" not in staff_case(c, cid, "auditor")
    assert c.get(url, headers=h).status_code == 403  # the app sends photos; it never reads them back
    assert c.get(f"/api/cases/{cid}/photos/99999", headers=H(c, "asha")).status_code == 404


# ---------------------------------------------------------------- who is coming

def test_caller_sees_the_crew_and_position_while_help_is_coming_and_only_the_code_after():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "BIKE_EN_ROUTE")
    bike = c.get(f"/api/cases/{cid}", headers=h).json()["bike"]
    assert bike["crew_name"].startswith("Demo crew ") and bike["contact_phone"] and bike["eta_min"] is not None
    assert bike["lat"] is not None and bike["lng"] is not None

    on_scene = c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"}, headers=H(c, "asha"))
    assert on_scene.status_code == 200  # arrived: still the crew to talk to, but no position or ETA
    bike = c.get(f"/api/cases/{cid}", headers=h).json()["bike"]
    assert bike["crew_name"] and (bike["lat"], bike["lng"], bike["eta_min"]) == (None, None, None)

    c.post(f"/api/cases/{cid}/transition", json={"to": "CLOSED_NO_TRANSPORT"}, headers=H(c, "asha"))
    assert c.get(f"/api/cases/{cid}", headers=h).json()["bike"] == {"code": bike["code"], "eta_min": None}


def test_the_admin_sets_the_crew_name_and_contact_number_on_a_vehicle():
    c = fresh_client()
    admin = H(c, "admin")
    rid = next(r["id"] for r in c.get("/api/responders", headers=admin).json() if r["code"] == "B-JAY-1")
    r = c.patch(f"/api/admin/responders/{rid}", json={"crew_name": "  Demo Rider  ", "contact_phone": "9000000002"}, headers=admin)
    assert r.status_code == 200, r.text
    got = next(x for x in c.get("/api/responders", headers=admin).json() if x["id"] == rid)
    assert (got["crew_name"], got["contact_phone"]) == ("Demo Rider", "9000000002")
    assert c.patch(f"/api/admin/responders/{rid}", json={"contact_phone": "call me"}, headers=admin).status_code == 422
    assert c.patch(f"/api/admin/responders/{rid}", json={"contact_phone": None}, headers=admin).status_code == 200
