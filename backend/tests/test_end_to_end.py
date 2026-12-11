"""One whole case through the public HTTP API only, with every role of the blueprint's flow:
a registered customer install, dispatch, a bike, an ambulance, a hospital and a doctor.
"""

from datetime import datetime, timedelta, timezone

from app import config
from helpers import SOS, H, fresh_client


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_a_case_from_the_customer_sos_to_the_closed_report():
    c = fresh_client()
    admin, dispatch, doctor = H(c, "admin"), H(c, "asha"), H(c, "dr.rao")

    # 1. the customer app registers once and sends an SOS
    reg = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={})
    assert reg.status_code == 201
    customer = bearer(reg.json()["access_token"])
    first = c.post("/api/cases", json=SOS, headers=customer)
    assert first.status_code == 201
    case = first.json()
    cid, code = case["id"], case["code"]
    assert case["status"] == "NEW" and not case.get("attached")

    # 2. a second SOS from the same install is attached to the open case as another caller
    again = c.post("/api/cases", json={**SOS, "description": "He is pale and sweating"}, headers=customer)
    assert again.status_code == 200 and again.json()["attached"] is True and again.json()["id"] == cid
    assert len([x for x in c.get("/api/cases", headers=admin).json() if x["id"] == cid]) == 1
    assert [x["code"] for x in c.get("/api/cases", headers=customer).json()] == [code]

    # 3. dispatch triages and offers the nearest bike; the bike accepts
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}, headers=dispatch).status_code == 200
    offer = c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=dispatch).json()
    bike, bike_id = offer["bike_code"], offer["bike_id"]
    bike_h = H(c, bike)
    assert offer["status"] == "BIKE_ASSIGNED"
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"}, headers=bike_h).status_code == 200
    assert c.post(f"/api/responders/{bike_id}/location", json={"lat": 12.9265, "lng": 77.5855}, headers=bike_h).status_code == 200
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"}, headers=bike_h).status_code == 200

    # 4. the rider records the patient and vitals; the doctor gives guidance
    assert c.post(f"/api/cases/{cid}/patient", json={"name": "Demo Patient", "age": 70, "sex": "M"}, headers=bike_h).status_code == 200
    vit = c.post(f"/api/cases/{cid}/vitals", json={"pulse": 112, "bp_systolic": 90, "bp_diastolic": 60, "spo2": 91, "avpu": "V"}, headers=bike_h)
    assert vit.status_code in (200, 201), vit.text
    assert c.post(f"/api/cases/{cid}/guidance", json={"text": "Keep him seated, oxygen if available"}, headers=doctor).status_code in (200, 201)

    # 5. ambulance requested, assigned and accepted
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "AMBULANCE_REQUESTED", "note": "Needs transport"}, headers=bike_h).status_code == 200
    asg = c.post(f"/api/cases/{cid}/assign-ambulance", json={}, headers=dispatch).json()
    amb, hospital_id = asg["ambulance_code"], asg["hospital_id"]
    amb_h, hosp_h = H(c, amb), H(c, f"hosp-{hospital_id}")
    assert asg["status"] == "AMBULANCE_ASSIGNED"
    for to in ("AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL"):
        r = c.post(f"/api/cases/{cid}/transition", json={"to": to}, headers=amb_h)
        assert r.status_code == 200, (to, r.text)

    # 6. the hospital accepts the pre-alert, takes the handover and records treatment
    assert c.post(f"/api/cases/{cid}/prealert/accept", headers=hosp_h).status_code == 200
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "HANDED_OVER"}, headers=hosp_h).status_code == 200
    assert c.post(f"/api/cases/{cid}/treatment", json={"status": "ADMITTED", "text": "Admitted to cardiac care"}, headers=hosp_h).status_code in (200, 201)

    # 7. dispatch closes with an outcome; the customer app can then send feedback
    closed = c.post(f"/api/cases/{cid}/transition", json={"to": "CLOSED", "outcome": "TRANSPORTED_ADMITTED"}, headers=dispatch)
    assert closed.status_code == 200 and closed.json()["status"] == "CLOSED"
    fb = c.post(f"/api/cases/{cid}/feedback", json={"rating": 5, "comment": "Fast and kind"}, headers=customer)
    assert fb.status_code in (200, 201), fb.text
    mine = c.get(f"/api/cases/{cid}", headers=customer).json()
    assert mine["status"] == "CLOSED"

    # 8. the case is in the turnaround report and in the audit log, under each app's own account
    today = datetime.now(timezone.utc).date()
    span = {"from": (today - timedelta(days=1)).isoformat(), "to": (today + timedelta(days=1)).isoformat()}
    tat = c.get("/api/reports/tat", params=span, headers=H(c, "vikram")).json()
    stages = {r["stage"]: r for t in tat["tables"] for r in t["rows"] if "stage" in r}
    assert stages["SOS to closure"]["cases"] == 1
    assert stages["At hospital to handed over"]["cases"] == 1

    log = c.get("/api/audit-log", params={**span, "case_code": code, "page_size": 200}, headers=H(c, "auditor")).json()
    actors = {i["actor"] for i in log["items"]}
    install_actor = next(a for a in actors if a.startswith("user-app:install-"))
    assert {"dispatcher:asha", f"bike:{bike}", f"ambulance:{amb}", f"hospital:hosp-{hospital_id}", install_actor} <= actors
    events = [(i["detail"]["to"], i["detail"]["kind"]) for i in log["items"] if i["type"] == "CASE_EVENT"]
    assert ("CLOSED", "FEEDBACK") in events and any(to == "HANDED_OVER" for to, _ in events) and any(to == "CLOSED" for to, _ in events)
