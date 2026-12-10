"""End-to-end checks of the case lifecycle through the HTTP API, on a throwaway database."""

import os
import tempfile

os.environ["EMT_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

SOS = {"lat": 12.9260, "lng": 77.5850, "description": "Elderly man collapsed", "source": "APP"}


def client():
    c = TestClient(app)
    c.__enter__()  # runs lifespan -> init_db
    c.post("/api/dev/reset")
    return c


def responder(c, rid):
    return next(r for r in c.get("/api/responders").json() if r["id"] == rid)


def beds(c, hid):
    return next(h for h in c.get("/api/hospitals").json() if h["id"] == hid)["beds_available"]


def test_full_flow_with_ambulance():
    c = client()
    case = c.post("/api/cases", json=SOS).json()
    assert case["status"] == "NEW" and case["area"] == "Jayanagar"
    cid = case["id"]

    # Can't assign before triage.
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}).status_code == 400
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}).json()["status"] == "TRIAGED"

    cands = c.get(f"/api/cases/{cid}/candidates?type=BIKE").json()
    assert cands and cands[0]["area"] == "Jayanagar"
    case = c.post(f"/api/cases/{cid}/assign-bike", json={}).json()
    assert case["status"] == "BIKE_ASSIGNED" and case["bike_code"] == cands[0]["code"]
    bike_id = case["bike_id"]
    assert responder(c, bike_id)["status"] == "BUSY"

    for to in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE", "AMBULANCE_REQUESTED"):
        r = c.post(f"/api/cases/{cid}/transition", json={"to": to}, headers={"X-Actor": "bike:test"})
        assert r.status_code == 200, r.text

    case = c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()
    assert case["status"] == "AMBULANCE_ASSIGNED" and case["ambulance_code"] and case["hospital_id"]
    beds_before = beds(c, case["hospital_id"])

    for to in ("AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER", "CLOSED"):
        r = c.post(f"/api/cases/{cid}/transition", json={"to": to})
        assert r.status_code == 200, r.text

    case = c.get(f"/api/cases/{cid}").json()
    assert case["status"] == "CLOSED" and case["closed_at"]
    assert [e["to_status"] for e in case["events"]][:3] == ["NEW", "TRIAGED", "BIKE_ASSIGNED"]
    assert case["events"][3]["actor"] == "bike:test"
    assert case["sla"]["on_scene_at"] is not None
    assert responder(c, bike_id)["status"] == "AVAILABLE"
    assert responder(c, case["ambulance_id"])["status"] == "AVAILABLE"
    assert beds(c, case["hospital_id"]) == beds_before - 1
    assert c.get("/api/stats").json()["closed_today"] == 1


def test_invalid_transition_rejected():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    r = c.post(f"/api/cases/{cid}/transition", json={"to": "AT_HOSPITAL"})
    assert r.status_code == 409 and "Cannot move case" in r.json()["detail"]


def test_bike_decline_returns_to_triaged_and_frees_bike():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    c.post(f"/api/cases/{cid}/triage", json={"priority": "NORMAL"})
    bike_id = c.post(f"/api/cases/{cid}/assign-bike", json={}).json()["bike_id"]
    case = c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED", "note": "declined"}).json()
    assert case["status"] == "TRIAGED" and case["bike_id"] is None
    assert responder(c, bike_id)["status"] == "AVAILABLE"


def test_critical_direct_ambulance_and_out_of_city_rejected():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    c.post(f"/api/cases/{cid}/triage", json={"priority": "CRITICAL"})
    case = c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()
    assert case["status"] == "AMBULANCE_ASSIGNED" and case["bike_id"] is None
    assert c.post("/api/cases", json={**SOS, "lat": 19.07, "lng": 72.87}).status_code == 422  # Mumbai
