"""A vehicle's mission history (GET /api/responders/{id}/assignments): every way an assignment ends, newest first,
paged, without patient data, and only the vehicle itself or operations staff may read it."""

from helpers import SOS, H, fresh_client, responder_ids

BIKE = "B-JAY-1"


def offer(c, ids, bike=BIKE) -> int:
    """A new case with a caller name and emergency type, triaged and offered to `bike` by the dispatcher."""
    case = c.post("/api/cases", json={**SOS, "emergency_type": "CHEST_PAIN", "caller_name": "Demo Caller"}, headers=H(c, "asha")).json()
    assert c.post(f"/api/cases/{case['id']}/triage", json={"priority": "HIGH"}, headers=H(c, "asha")).status_code == 200
    r = c.post(f"/api/cases/{case['id']}/assign-bike", json={"responder_id": ids[bike]}, headers=H(c, "asha"))
    assert r.status_code == 200, r.text
    return case["id"]


def move(c, case_id, who, to, **body):
    r = c.post(f"/api/cases/{case_id}/transition", json={"to": to, **body}, headers=H(c, who))
    assert r.status_code == 200, r.text


def history(c, ids, who=BIKE, code=BIKE, **params):
    r = c.get(f"/api/responders/{ids[code]}/assignments", params=params, headers=H(c, who))
    assert r.status_code == 200, r.text
    return r.json()


def test_every_way_a_mission_ends_newest_first():
    c = fresh_client()
    ids = responder_ids(c)

    declined = offer(c, ids)
    move(c, declined, BIKE, "TRIAGED", note="Puncture")

    withdrawn = offer(c, ids)
    assert c.post(f"/api/cases/{withdrawn}/reassign", headers=H(c, "asha")).status_code == 200

    closed = offer(c, ids)
    move(c, closed, BIKE, "BIKE_EN_ROUTE")
    move(c, closed, BIKE, "BIKE_ON_SCENE")
    move(c, closed, BIKE, "CLOSED_NO_TRANSPORT", outcome="TREATED_ON_SCENE")

    handed = offer(c, ids)
    move(c, handed, BIKE, "BIKE_EN_ROUTE")
    move(c, handed, BIKE, "BIKE_ON_SCENE")
    move(c, handed, BIKE, "AMBULANCE_REQUESTED")
    amb = c.post(f"/api/cases/{handed}/assign-ambulance", json={}, headers=H(c, "asha"))
    assert amb.status_code == 200, amb.text
    move(c, handed, "asha", "AMBULANCE_EN_ROUTE")
    move(c, handed, "asha", "PATIENT_PICKED_UP")

    active = offer(c, ids)
    move(c, active, BIKE, "BIKE_EN_ROUTE")

    rows = history(c, ids)
    assert [(r["case_id"], r["result"]) for r in rows] == [
        (active, "ACTIVE"), (handed, "HANDED_OVER"), (closed, "CLOSED_ON_SCENE"), (withdrawn, "WITHDRAWN"), (declined, "DECLINED"),
    ]
    by_case = {r["case_id"]: r for r in rows}
    assert [r["completed"] for r in rows] == [False, True, True, False, False]

    done = by_case[closed]
    assert done["outcome"] == "TREATED_ON_SCENE" and done["priority"] == "HIGH" and done["case_code"]
    assert done["offered_at"] <= done["accepted_at"] <= done["on_scene_at"] <= done["ended_at"]
    assert done["picked_up_at"] is None

    over = by_case[handed]
    assert over["picked_up_at"] and over["on_scene_at"] <= over["picked_up_at"] <= over["ended_at"] and over["outcome"] is None
    assert by_case[active]["ended_at"] is None and by_case[active]["accepted_at"]
    assert by_case[declined]["accepted_at"] is None

    # The ambulance's own history: still on the case, which only ends for it at the hospital.
    amb_code = amb.json()["ambulance_code"]
    amb_rows = history(c, ids, who="admin", code=amb_code)
    assert [(r["case_id"], r["result"], r["on_scene_at"]) for r in amb_rows] == [(handed, "ACTIVE", None)]
    assert amb_rows[0]["accepted_at"] and amb_rows[0]["picked_up_at"]


def test_pages_back_with_before_id():
    c = fresh_client()
    ids = responder_ids(c)
    cases = []
    for _ in range(3):
        cases.append(offer(c, ids))
        move(c, cases[-1], BIKE, "TRIAGED")

    first = history(c, ids, limit=2)
    assert [r["case_id"] for r in first] == [cases[2], cases[1]]
    rest = history(c, ids, limit=2, before_id=first[-1]["assignment_id"])
    assert [r["case_id"] for r in rest] == [cases[0]]
    assert history(c, ids, before_id=rest[-1]["assignment_id"]) == []
    assert c.get(f"/api/responders/{ids[BIKE]}/assignments", params={"limit": 0}, headers=H(c, BIKE)).status_code == 422
    assert c.get(f"/api/responders/{ids[BIKE]}/assignments", params={"limit": 201}, headers=H(c, BIKE)).status_code == 422


def test_no_patient_data_and_emergency_type_only_with_clinical_view():
    c = fresh_client()
    ids = responder_ids(c)
    case = offer(c, ids)
    move(c, case, BIKE, "BIKE_EN_ROUTE")
    move(c, case, BIKE, "BIKE_ON_SCENE")
    assert c.post(f"/api/cases/{case}/patient", json={"name": "Demo Patient", "age": 50}, headers=H(c, BIKE)).status_code == 200
    move(c, case, BIKE, "CLOSED_NO_TRANSPORT", outcome="TREATED_ON_SCENE")

    for who in (BIKE, "auditor", "asha"):
        row = history(c, ids, who=who)[0]
        text = str(row)
        assert "Demo Patient" not in text and "Demo Caller" not in text and SOS["description"] not in text
        assert not {"lat", "lng", "caller_phone", "description", "patient_name"} & set(row)
        assert ("emergency_type" in row) == (who == "asha")  # dispatch has clinical view; the bike and the auditor do not
    assert history(c, ids, who="asha")[0]["emergency_type"] == "CHEST_PAIN"


def test_a_vehicle_sees_only_its_own_history():
    c = fresh_client()
    ids = responder_ids(c)
    offer(c, ids)
    assert c.get(f"/api/responders/{ids[BIKE]}/assignments", headers=H(c, "B-JAY-2")).status_code == 403
    assert c.get(f"/api/responders/{ids[BIKE]}/assignments", headers=H(c, "demo-app")).status_code == 403
    assert c.get("/api/responders/99999/assignments", headers=H(c, "admin")).status_code == 404
    assert history(c, ids, who="B-JAY-2", code="B-JAY-2") == []
