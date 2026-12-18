"""The doctor's step: a new case goes to the doctor first, who sets the priority and decides bike or ambulance; dispatch
then assigns that vehicle. With no decision in time the case is forwarded to dispatch.

The rest of the suite runs with the step switched off (conftest sets the wait to 0); these tests switch it on.
"""

from helpers import H, SOS, fresh_client

WAIT = 60


def client():
    c = fresh_client("asha")
    assert c.put("/api/admin/rules/dispatch", json={"doctor_decision_timeout_sec": WAIT}, headers=H(c, "admin")).status_code == 200
    return c


def run(c, advance_sec=0):
    r = c.post("/api/dev/escalation/run", json={"advance_sec": advance_sec}, headers=H(c, "admin"))
    assert r.status_code == 200, r.text
    return r.json()


def alert_types(c, user):
    return {a["alert_type"] for a in c.get("/api/alerts", headers=H(c, user)).json()}


def decide(c, cid, vehicle, priority="HIGH", user="dr.rao", **more):
    return c.post(f"/api/cases/{cid}/doctor-decision", json={"vehicle": vehicle, "priority": priority, **more}, headers=H(c, user))


def test_new_case_waits_for_the_doctor_and_dispatch_cannot_triage():
    c = client()
    case = c.post("/api/cases", json=SOS).json()
    assert case["status"] == "NEW" and case["doctor_wait_until"] and case["doctor_decision"] is None
    r = c.post(f"/api/cases/{case['id']}/triage", json={"priority": "HIGH"})
    assert r.status_code == 400 and "with the doctor" in r.json()["detail"]
    run(c)
    assert "DOCTOR_DECISION_NEEDED" in alert_types(c, "dr.rao")
    assert "DOCTOR_DECISION_NEEDED" not in alert_types(c, "asha")  # the doctor's alert, not dispatch's


def test_doctor_decides_a_bike_and_dispatch_must_send_a_bike():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    done = decide(c, cid, "BIKE", "HIGH", note="Demo: conscious, breathing, minor bleeding")
    assert done.status_code == 200, done.text
    case = done.json()
    assert case["status"] == "TRIAGED" and case["priority"] == "HIGH"
    assert case["doctor_decision"] == "BIKE" and case["doctor_decision_by"] == "doctor:dr.rao" and case["doctor_wait_until"] is None
    assert "DOCTOR_DECISION_NEEDED" not in alert_types(c, "dr.rao")

    r = c.post(f"/api/cases/{cid}/assign-ambulance", json={})
    assert r.status_code == 400 and "doctor decided a bike" in r.json()["detail"]
    assert c.post(f"/api/cases/{cid}/request-ambulance").status_code == 400
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}).json()["status"] == "BIKE_ASSIGNED"
    # Once the bike is with the patient, the bike-first path to an ambulance still works.
    for to in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE", "AMBULANCE_REQUESTED"):
        assert c.post(f"/api/cases/{cid}/transition", json={"to": to}).status_code == 200
    assert c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()["status"] == "AMBULANCE_ASSIGNED"


def test_doctor_decides_an_ambulance_for_any_priority():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    assert decide(c, cid, "AMBULANCE", "NORMAL").json()["doctor_decision"] == "AMBULANCE"
    r = c.post(f"/api/cases/{cid}/assign-bike", json={})
    assert r.status_code == 400 and "doctor decided an ambulance" in r.json()["detail"]
    case = c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()
    assert case["status"] == "AMBULANCE_ASSIGNED" and case["ambulance_code"] and case["hospital_id"]


def test_the_timeline_says_who_decided_but_not_the_doctors_note():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    decide(c, cid, "AMBULANCE", "CRITICAL", note="Demo note: chest pain, sweating")
    case = c.get(f"/api/cases/{cid}").json()
    event = next(e for e in case["events"] if e["kind"] == "DOCTOR_DECISION")
    assert event["actor"] == "doctor:dr.rao" and event["note"] == "Doctor's decision: send an ambulance"
    assert case["doctor_decision_note"] == "Demo note: chest pain, sweating"
    assert all("chest pain" not in (e["note"] or "") for e in case["events"])
    # The auditor has no clinical view: the decision is visible, the doctor's words are not.
    seen = c.get(f"/api/cases/{cid}", headers=H(c, "auditor")).json()
    assert seen["doctor_decision"] == "AMBULANCE" and not seen.get("doctor_decision_note")


def test_the_doctor_can_change_the_decision_until_someone_is_assigned():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    decide(c, cid, "BIKE", "NORMAL")
    changed = decide(c, cid, "AMBULANCE", "CRITICAL").json()
    assert changed["doctor_decision"] == "AMBULANCE" and changed["priority"] == "CRITICAL"
    assert [e["note"] for e in changed["events"] if e["kind"] == "DOCTOR_DECISION"][-1] == "Doctor's decision: send an ambulance (changed)"
    c.post(f"/api/cases/{cid}/assign-ambulance", json={})
    late = decide(c, cid, "BIKE")
    assert late.status_code == 400 and "before a responder is assigned" in late.json()["detail"]


def test_no_decision_in_time_forwards_the_case_to_dispatch():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    run(c, WAIT - 10)
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}).status_code == 400  # still the doctor's
    assert cid in run(c, WAIT + 1)["cases"]
    case = c.get(f"/api/cases/{cid}").json()
    assert case["status"] == "NEW" and case["doctor_forwarded_at"] and case["doctor_wait_until"] is None
    assert [e["kind"] for e in case["events"]].count("DOCTOR_TIMEOUT") == 1
    assert "DOCTOR_NO_RESPONSE" in alert_types(c, "asha")
    assert "DOCTOR_DECISION_NEEDED" not in alert_types(c, "dr.rao")
    run(c, WAIT + 30)  # a second pass changes nothing
    assert [e["kind"] for e in c.get(f"/api/cases/{cid}").json()["events"]].count("DOCTOR_TIMEOUT") == 1

    # Dispatch now decides as before: priority, then the vehicle of their choice.
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}).json()["status"] == "TRIAGED"
    assert "DOCTOR_NO_RESPONSE" not in alert_types(c, "asha")
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}).json()["status"] == "BIKE_ASSIGNED"


def test_a_late_decision_still_binds_dispatch_before_anyone_is_assigned():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    run(c, WAIT + 1)
    c.post(f"/api/cases/{cid}/triage", json={"priority": "NORMAL"})
    assert decide(c, cid, "AMBULANCE", "HIGH").json()["priority"] == "HIGH"
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}).status_code == 400


def test_only_a_doctor_or_admin_decides_and_the_body_is_checked():
    c = client()
    cid = c.post("/api/cases", json=SOS).json()["id"]
    for user in ("asha", "vikram", "auditor", "B-JAY-1", "hosp-1", "demo-app"):
        assert decide(c, cid, "BIKE", user=user).status_code == 403, user
    assert decide(c, cid, "HELICOPTER").status_code == 422
    assert decide(c, cid, "BIKE", "URGENT").status_code == 422
    assert decide(c, cid, "BIKE", user="admin").status_code == 200


def test_the_step_can_be_switched_off_with_a_wait_of_zero():
    c = client()
    assert c.put("/api/admin/rules/dispatch", json={"doctor_decision_timeout_sec": 0}, headers=H(c, "admin")).status_code == 200
    case = c.post("/api/cases", json=SOS).json()
    assert case["doctor_wait_until"] is None
    assert c.post(f"/api/cases/{case['id']}/triage", json={"priority": "HIGH"}).status_code == 200
    assert c.put("/api/admin/rules/dispatch", json={"doctor_decision_timeout_sec": -1}, headers=H(c, "admin")).status_code == 422
