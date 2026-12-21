"""Removing the demo data a new database starts with: admin only, typed confirmation, one way. Through the HTTP API."""

from app import config
from helpers import SOS, H, fresh_client, responder_ids


def test_only_an_admin_removes_demo_data_and_only_with_the_typed_word():
    c = fresh_client()
    for user in ("asha", "vikram", "dr.rao", "auditor"):
        assert c.post("/api/admin/demo-data/remove", json={"confirm": "REMOVE"}, headers=H(c, user)).status_code == 403
    assert c.post("/api/admin/demo-data/remove", json={"confirm": "remove"}, headers=H(c, "admin")).status_code == 400
    assert c.get("/api/admin/demo-data", headers=H(c, "admin")).json()["hospitals"] == 7  # nothing went


def test_a_request_with_a_responder_on_scene_has_to_be_closed_by_hand_first():
    c = fresh_client()
    admin = H(c, "admin")
    cid = c.post("/api/cases", json=SOS).json()["id"]
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}).status_code == 200
    assert c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": responder_ids(c)["B-JAY-1"]}).status_code == 200
    for to in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE"):
        assert c.post(f"/api/cases/{cid}/transition", json={"to": to}).status_code == 200
    code = c.get(f"/api/cases/{cid}").json()["code"]
    assert c.get("/api/admin/demo-data", headers=admin).json()["blocking"] == [code]
    r = c.post("/api/admin/demo-data/remove", json={"confirm": "REMOVE"}, headers=admin)
    assert r.status_code == 400 and code in r.json()["detail"]
    assert c.get("/api/admin/demo-data", headers=admin).json()["hospitals"] == 7 and c.get(f"/api/cases/{cid}").json()["status"] == "BIKE_ON_SCENE"  # nothing changed


def test_demo_data_and_test_requests_go_and_real_records_stay():
    c = fresh_client()
    admin = H(c, "admin")
    area = c.get("/api/areas", headers=admin).json()[0]["id"]
    # a real hospital and a real vehicle entered by the admin (still demo-marked text here: no real data in tests)
    real_h = c.post("/api/admin/hospitals", json={"name": "Test Real Hospital", "area_id": area, "lat": 12.93, "lng": 77.58, "beds_available": 2, "phone": "080-0000-0002"}, headers=admin)
    assert real_h.status_code in (200, 201), real_h.text
    real_v = c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-REAL-1", "area_id": area, "crew_name": "Test crew", "contact_phone": "080-0000-0003"}, headers=admin)
    assert real_v.status_code in (200, 201), real_v.text
    # a test request that went as far as a demo bike, plus an app install's own
    cid = c.post("/api/cases", json=SOS).json()["id"]
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}).status_code == 200
    assert c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": responder_ids(c)["B-JAY-1"]}).status_code == 200
    app = {"Authorization": f"Bearer {c.post('/api/app/register', json={'registration_key': config.DEV_APP_KEY}).json()['access_token']}"}
    assert c.post("/api/cases", json=SOS, headers=app).status_code == 201

    before = c.get("/api/admin/demo-data", headers=admin).json()
    assert before["hospitals"] == 7 and before["vehicles"] >= 30 and before["partners"] == 1 and before["requests"] == 2 and before["open_requests"] == 2

    r = c.post("/api/admin/demo-data/remove", json={"confirm": "REMOVE"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["left"] == {"hospitals": 0, "vehicles": 0, "partners": 0, "logins": 0, "requests": 0, "open_requests": 0, "blocking": []}
    # the requests are off every screen but kept on record like any deleted request, with their history
    gone = c.get("/api/admin/requests/deleted", headers=admin).json()
    assert len(gone) == 2 and {g["delete_reason"] for g in gone} == {"Demo data removed"} and {g["status"] for g in gone} == {"CANCELLED"}

    assert [h["name"] for h in c.get("/api/hospitals", headers=admin).json()] == ["Test Real Hospital"]
    assert [v["code"] for v in c.get("/api/responders", headers=admin).json()] == ["B-REAL-1"]
    assert c.get("/api/cases?scope=all", headers=admin).json() == []
    assert len(c.get("/api/areas", headers=admin).json()) == 10  # areas stay: a request needs one
    assert c.get("/api/me", headers=admin).status_code == 200 and c.get("/api/me", headers=app).status_code == 200  # staff and installs stay

    # the system still works afterwards: a new SOS is accepted and the real bike can be offered
    again = c.post("/api/cases", json=SOS, headers=app)
    assert again.status_code == 201, again.text
