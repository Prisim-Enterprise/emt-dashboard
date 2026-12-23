"""Ambulance crews (decided 23 Dec 2026): they never see who the caller and the patient are, only the medical details and
the pickup place; and from accepting a case until the hospital takes the patient over, the ambulance must stay visible.
Turning location off, or going quiet for two minutes, raises an alert for dispatch."""

import pytest

from app import realtime
from helpers import SOS, H, case_in_state, fresh_client
from test_crew import add_crew, sign_in

CALLER = {**SOS, "caller_name": "Meena Rao", "caller_phone": "+919845012345"}
PATIENT = {"name": "Ramesh Rao", "age": 67, "sex": "M", "conditions": "Diabetes", "allergies": "Penicillin", "phone": "+919845067890"}


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def on_the_way(c, state="AMBULANCE_EN_ROUTE"):
    """A case with a known caller and patient and a second caller, whose ambulance is in `state`."""
    case = case_in_state(c, "BIKE_ON_SCENE", sos=CALLER)
    dispatch = H(c, "asha")
    assert c.post(f"/api/cases/{case['id']}/patient", json=PATIENT, headers=dispatch).status_code == 200
    assert c.post(f"/api/cases/{case['id']}/callers", json={"caller_name": "Suresh", "caller_phone": "+919845011111"}, headers=dispatch).status_code == 200
    steps = ["AMBULANCE_REQUESTED", "AMBULANCE_ASSIGNED", "AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER"]
    for step in steps[: steps.index(state) + 1]:
        suffix, body = {"AMBULANCE_REQUESTED": ("request-ambulance", {}), "AMBULANCE_ASSIGNED": ("assign-ambulance", {})}.get(step, ("transition", {"to": step}))
        r = c.post(f"/api/cases/{case['id']}/{suffix}", json=body, headers=dispatch)
        assert r.status_code == 200, f"{step}: {r.text}"
    return r.json()


def identity(case: dict) -> dict:
    return {k: case[k] for k in ("caller_name", "caller_phone", "patient_name", "patient_phone")}


def alerts(c, kind):
    return [a for a in c.get("/api/alerts", headers=H(c, "asha")).json() if a["alert_type"] == kind]


def run(c, advance_sec):
    r = c.post("/api/dev/escalation/run", json={"advance_sec": advance_sec}, headers=H(c, "admin"))
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- privacy


def test_an_ambulance_sees_the_medical_details_but_not_who_the_caller_and_patient_are(c):
    case = on_the_way(c)
    ambulance, bike = H(c, case["ambulance_code"]), H(c, case["bike_code"])

    seen = c.get(f"/api/cases/{case['id']}", headers=ambulance).json()
    assert identity(seen) == dict.fromkeys(identity(seen))
    assert (seen["patient_age"], seen["patient_sex"], seen["patient_conditions"], seen["patient_allergies"]) == (67, "M", "Diabetes", "Penicillin")
    assert (seen["lat"], seen["lng"]) == (SOS["lat"], SOS["lng"]), "the exact pickup place"
    second = [e for e in seen["events"] if e["kind"] == "ADDITIONAL_CALLER"]
    assert second and all("Suresh" not in e["note"] and "11111" not in e["note"] for e in second)
    listed = c.get("/api/cases", headers=ambulance).json()
    assert [identity(x) for x in listed] == [dict.fromkeys(identity(seen))]
    assert "+919845012345" not in c.get(f"/api/cases/{case['id']}", headers=ambulance).text

    # The bike on scene and the dispatcher still see everything.
    for who in (bike, H(c, "asha")):
        full = c.get(f"/api/cases/{case['id']}", headers=who).json()
        assert identity(full) == {"caller_name": "Meena Rao", "caller_phone": "+919845012345", "patient_name": "Ramesh Rao", "patient_phone": "+919845067890"}


def test_an_ambulance_may_not_open_the_patients_photo(c):
    case = on_the_way(c)
    assert c.get(f"/api/cases/{case['id']}/patient-photo", headers=H(c, case["ambulance_code"])).status_code == 403
    assert c.get(f"/api/cases/{case['id']}/patient-photo", headers=H(c, case["bike_code"])).status_code == 404  # allowed; none added


def test_the_live_feed_gives_the_ambulance_the_case_without_names_and_phones(c):
    case = on_the_way(c)
    full = c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()
    sent = dict(realtime.plan({"type": "case", "case": full}))
    to_ambulance = sent[realtime.responder_topic(case["ambulance_id"])]["case"]
    to_bike = sent[realtime.responder_topic(case["bike_id"])]["case"]
    assert identity(to_ambulance) == dict.fromkeys(identity(to_ambulance)) and to_ambulance["patient_allergies"] == "Penicillin"
    assert to_bike["caller_phone"] == "+919845012345"
    assert sent[realtime.staff_topic("DISPATCH")]["case"]["caller_phone"] == "+919845012345"


# ---------------------------------------------------------------- tracking


def test_turning_location_off_tells_dispatch_who_did_it(c):
    case = on_the_way(c)
    add_crew(c, vehicle=case["ambulance_code"], name="Ravi Kumar")
    driver = sign_in(c)
    report = lambda state: c.post(f"/api/responders/{case['ambulance_id']}/location-status", json={"state": state}, headers=driver)  # noqa: E731

    assert report("OFF").status_code == 200
    [alert] = alerts(c, "AMBULANCE_LOCATION_OFF")
    assert alert["severity"] == "CRITICAL" and "Ravi Kumar (driver)" in alert["message"] and case["ambulance_code"] in alert["message"]
    assert report("OFF").status_code == 200 and len(alerts(c, "AMBULANCE_LOCATION_OFF")) == 1, "told once until someone reads it"
    assert report("OK").status_code == 200
    notes = [e["note"] for e in c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()["events"] if e["kind"] == "LOCATION"]
    assert notes == [f"{case['ambulance_code']}: location turned off (Ravi Kumar (driver))", f"{case['ambulance_code']}: location is on again (Ravi Kumar (driver))"]

    # Read by dispatch, then turned off again: a new alert.
    assert c.post(f"/api/alerts/{alert['id']}/acknowledge", headers=H(c, "asha")).status_code == 200
    run(c, 0)
    assert report("OFF").status_code == 200
    assert [a["id"] != alert["id"] for a in alerts(c, "AMBULANCE_LOCATION_OFF")] == [True]


def test_location_off_raises_nothing_outside_a_trip_or_from_a_bike(c):
    case = on_the_way(c, "AMBULANCE_ASSIGNED")  # not accepted yet
    assert c.post(f"/api/responders/{case['ambulance_id']}/location-status", json={"state": "OFF"}, headers=H(c, case["ambulance_code"])).status_code == 200
    assert c.post(f"/api/responders/{case['bike_id']}/location-status", json={"state": "OFF"}, headers=H(c, case["bike_code"])).status_code == 200
    assert alerts(c, "AMBULANCE_LOCATION_OFF") == []
    other = c.post(f"/api/responders/{case['bike_id']}/location-status", json={"state": "OFF"}, headers=H(c, case["ambulance_code"]))
    assert other.status_code == 403, "only for its own vehicle"
    assert c.post(f"/api/responders/{case['ambulance_id']}/location-status", json={"state": "MAYBE"}, headers=H(c, case["ambulance_code"])).status_code == 422


def test_an_ambulance_that_goes_quiet_for_two_minutes_raises_an_alert_until_it_is_heard_again(c):
    case = on_the_way(c)
    run(c, 60)
    assert alerts(c, "AMBULANCE_NOT_TRACKED") == []
    run(c, 130)
    [alert] = alerts(c, "AMBULANCE_NOT_TRACKED")
    assert alert["severity"] == "CRITICAL" and case["ambulance_code"] in alert["message"] and case["code"] in alert["message"]

    position = {"lat": SOS["lat"], "lng": SOS["lng"]}
    assert c.post(f"/api/responders/{case['ambulance_id']}/location", json=position, headers=H(c, case["ambulance_code"])).status_code == 200
    run(c, 0)
    assert alerts(c, "AMBULANCE_NOT_TRACKED") == [], "heard again"
    run(c, 130)
    assert len(alerts(c, "AMBULANCE_NOT_TRACKED")) == 1, "quiet again: a new alert"


def test_no_tracking_alert_once_the_hospital_has_taken_the_patient_over(c):
    case = on_the_way(c, "HANDED_OVER")
    run(c, 300)
    assert alerts(c, "AMBULANCE_NOT_TRACKED") == []
    assert c.post(f"/api/responders/{case['ambulance_id']}/location-status", json={"state": "OFF"}, headers=H(c, case["ambulance_code"])).status_code == 200
    assert alerts(c, "AMBULANCE_LOCATION_OFF") == []
