"""Hospital coordination: pre-alerts, bed data, specialty ranking, treatment updates, outcomes and feedback."""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from starlette.websockets import WebSocketDisconnect

from app.db import conn
from app.realtime import hub
from helpers import SOS, H, _STEPS, case_in_state, fresh_client, token

SECRET = "SECRET-PATIENT-DETAIL"


def three_hours_ago():
    return (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def run(c, advance_sec=0):
    r = c.post("/api/dev/escalation/run", json={"advance_sec": advance_sec}, headers=H(c, "admin"))
    assert r.status_code == 200, r.text


def alerts_of(c, case_id, kind):
    rows = c.get(f"/api/cases/{case_id}/alerts", headers=H(c, "admin")).json()
    return [a for a in rows if a["alert_type"] == kind]


def get(c, cid, user="asha"):
    return c.get(f"/api/cases/{cid}", headers=H(c, user)).json()


def events(c, cid, kind):
    return [e for e in get(c, cid)["events"] if e.get("kind") == kind]


def specialty_id(c, name):
    return next(s["id"] for s in c.get("/api/specialties", headers=H(c, "admin")).json() if s["name"] == name)


def advance(c, cid, state):
    """Drive an existing case to `state` as the dispatcher."""
    for reached, suffix, body in _STEPS:
        if get(c, cid)["status"] == state:
            return
        r = c.post(f"/api/cases/{cid}/{suffix}", json=body)
        if r.status_code != 200:
            continue
        if reached == state:
            return


def at_hospital_one(c):
    """A case with an ambulance assigned; the nearest hospital with beds (hospital 1, Jayanagar) was pre-alerted."""
    case = case_in_state(c, "AMBULANCE_ASSIGNED")
    assert case["hospital_id"] == 1
    return case


# ---------------------------------------------------------------- pre-alert lifecycle

def test_assigning_an_ambulance_sends_a_prealert_with_what_the_hospital_needs():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    nid = specialty_id(c, "Cardiac")
    assert c.post(f"/api/cases/{case['id']}/clinical", json={"needed_specialty_id": nid, "assessment_note": "Chest pain, sweating"}).status_code == 200
    c.post(f"/api/cases/{case['id']}/request-ambulance")
    done = c.post(f"/api/cases/{case['id']}/assign-ambulance", json={}).json()
    pre = done["prealert"]
    assert pre["status"] == "SENT" and pre["hospital_id"] == done["hospital_id"] == 1 and pre["sent_by"] == "dispatcher:asha"
    assert pre["priority"] == "HIGH" and pre["needed_specialty"] == "Cardiac" and pre["assessment_note"] == "Chest pain, sweating"
    assert pre["ambulance_code"] == done["ambulance_code"] and pre["eta_min"] > 0
    assert [e["note"] for e in events(c, case["id"], "PREALERT_SENT")] == [f"Pre-alert sent to {pre['hospital_name']}"]


def test_the_hospital_accepts_and_it_is_recorded_with_who_and_when():
    c = fresh_client()
    case = at_hospital_one(c)
    r = c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, "hosp-1"))
    assert r.status_code == 200
    pre = r.json()["prealert"]
    assert pre["status"] == "ACCEPTED" and pre["responded_by"] == "hospital:hosp-1" and pre["responded_at"]
    assert events(c, case["id"], "PREALERT_ACCEPTED")[0]["actor"] == "hospital:hosp-1"
    assert c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, "hosp-1")).status_code == 400   # answered already
    assert c.post(f"/api/cases/{case['id']}/prealert/decline", json={"reason": "NO_BEDS"}, headers=H(c, "hosp-1")).status_code == 400


def test_changing_hospital_cancels_the_old_prealert_and_sends_a_new_one():
    c = fresh_client()
    case = at_hospital_one(c)
    done = c.post(f"/api/cases/{case['id']}/assign-hospital", json={"hospital_id": 2}).json()
    assert done["hospital_id"] == 2 and done["prealert"]["hospital_id"] == 2 and done["prealert"]["status"] == "SENT"
    kinds = [e["kind"] for e in get(c, case["id"])["events"] if e.get("kind")]
    assert kinds == ["PREALERT_SENT", "PREALERT_CANCELLED", "PREALERT_SENT"]
    assert c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, "hosp-1")).status_code == 403   # no longer theirs
    assert c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, "hosp-2")).status_code == 200
    # choosing the same hospital again does not send another
    c.post(f"/api/cases/{case['id']}/assign-hospital", json={"hospital_id": 2})
    assert len(events(c, case["id"], "PREALERT_SENT")) == 2


def test_cancelling_the_case_cancels_the_prealert():
    c = fresh_client()
    case = at_hospital_one(c)
    assert c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED"}).status_code == 200
    row = conn().execute("SELECT status FROM hospital_prealerts WHERE case_id = ?", (case["id"],)).fetchone()
    assert row["status"] == "CANCELLED"


def test_a_hospital_cannot_answer_another_hospitals_prealert():
    c = fresh_client()
    case = at_hospital_one(c)
    for who in ("hosp-2", "hosp-7"):
        assert c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, who)).status_code == 403
        assert c.post(f"/api/cases/{case['id']}/prealert/decline", json={"reason": "NO_BEDS"}, headers=H(c, who)).status_code == 403
    assert get(c, case["id"])["prealert"]["status"] == "SENT"
    for who in ("asha", "vikram", "dr.rao", "auditor", "demo-app"):          # staff and other devices have no say either
        assert c.post(f"/api/cases/{case['id']}/prealert/accept", headers=H(c, who)).status_code == 403, who


def test_decline_clears_the_destination_alerts_dispatch_and_suggests_the_next_hospital():
    c = fresh_client()
    case = at_hospital_one(c)
    cid = case["id"]
    bad = c.post(f"/api/cases/{cid}/prealert/decline", json={"reason": "OTHER"}, headers=H(c, "hosp-1"))
    assert bad.status_code == 400                                              # "other" needs text
    assert c.post(f"/api/cases/{cid}/prealert/decline", json={"reason": "BOGUS"}, headers=H(c, "hosp-1")).status_code == 422
    done = c.post(f"/api/cases/{cid}/prealert/decline", json={"reason": "NO_BEDS", "note": SECRET}, headers=H(c, "hosp-1")).json()
    assert done["hospital_id"] is None and done["prealert"]["status"] == "DECLINED" and done["prealert"]["decline_reason"] == "NO_BEDS"
    assert done["hospital_suggestion"] and done["hospital_suggestion"]["id"] != 1
    [alert] = alerts_of(c, cid, "HOSPITAL_DECLINED")
    assert alert["open"] and alert["roles"] == ["DISPATCH"] and alert["severity"] == "CRITICAL"
    assert "no beds" in alert["message"] and done["hospital_suggestion"]["name"] in alert["message"] and SECRET not in alert["message"]
    assert c.get("/api/cases", headers=H(c, "hosp-1")).json() == []            # it is no longer their case
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "AMBULANCE_EN_ROUTE"}).status_code == 200
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "PATIENT_PICKED_UP"}).status_code == 400   # needs a destination
    opts = c.get(f"/api/cases/{cid}/hospital-options").json()
    assert opts["options"][-1]["id"] == 1 and opts["options"][-1]["declined"]    # the decliner goes last
    sent = c.post(f"/api/cases/{cid}/assign-hospital", json={"hospital_id": done["hospital_suggestion"]["id"]}).json()
    assert sent["prealert"]["status"] == "SENT" and sent["hospital_suggestion"] is None
    assert not alerts_of(c, cid, "HOSPITAL_DECLINED")[0]["open"]                # a new destination settles the alert


def test_no_response_within_the_timeout_raises_an_alert_that_clears_when_answered():
    c = fresh_client()
    case = at_hospital_one(c)
    cid = case["id"]
    assert c.get("/api/rules", headers=H(c, "admin")).json()["dispatch"]["hospital_response_timeout_min"] == 3
    run(c, 120)
    assert alerts_of(c, cid, "HOSPITAL_NO_RESPONSE") == []                      # 2 min: not yet
    run(c, 200)
    [alert] = alerts_of(c, cid, "HOSPITAL_NO_RESPONSE")
    assert alert["open"] and alert["roles"] == ["DISPATCH"] and "has not answered" in alert["message"]
    c.post(f"/api/cases/{cid}/prealert/accept", headers=H(c, "hosp-1"))
    assert not alerts_of(c, cid, "HOSPITAL_NO_RESPONSE")[0]["open"]
    # the timeout is a rule
    c2 = fresh_client()
    other = at_hospital_one(c2)
    assert c2.put("/api/admin/rules/dispatch", json={"hospital_response_timeout_min": 10}, headers=H(c2, "admin")).status_code == 200
    run(c2, 400)
    assert alerts_of(c2, other["id"], "HOSPITAL_NO_RESPONSE") == []


def test_the_new_alert_types_are_configurable_like_the_others():
    c = fresh_client()
    for kind in ("HOSPITAL_DECLINED", "HOSPITAL_NO_RESPONSE"):
        r = c.put(f"/api/admin/alert-settings/{kind}", json={"enabled": False, "roles": []}, headers=H(c, "admin"))
        assert r.status_code == 200, kind
    case = at_hospital_one(c)
    c.post(f"/api/cases/{case['id']}/prealert/decline", json={"reason": "NO_BEDS"}, headers=H(c, "hosp-1"))
    run(c, 600)
    assert alerts_of(c, case["id"], "HOSPITAL_DECLINED") == []


# ---------------------------------------------------------------- ranking by specialty, beds and ETA

def test_ranking_prefers_beds_then_specialty_then_eta_and_reports_a_gap():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid = case["id"]
    plain = c.get(f"/api/cases/{cid}/hospital-options").json()
    assert plain["needed_specialty"] is None and plain["options"][0]["id"] == 1 and plain["options"][0]["specialty_match"] is None
    assert plain["suggested"]["id"] == 1                                         # nearest with beds when nothing is needed
    etas = [o["eta_min"] for o in plain["options"]]
    assert etas == sorted(etas)

    neuro = specialty_id(c, "Neuro")
    assert c.post(f"/api/cases/{cid}/clinical", json={"needed_specialty_id": neuro}).status_code == 200
    ranked = c.get(f"/api/cases/{cid}/hospital-options").json()
    assert ranked["needed_specialty"] == "Neuro" and not ranked["no_specialty_match"]
    assert [o["id"] for o in ranked["options"] if o["specialty_match"]] == [2, 6]    # Koramangala before Malleshwaram: nearer
    assert ranked["options"][0]["id"] == 2 and ranked["suggested"]["id"] == 2
    assert all(o["specialty_match"] is False for o in ranked["options"][2:])
    assert {"beds_available", "bed_age_min", "beds_stale", "eta_min", "specialty_match"} <= set(ranked["options"][0])

    # the auto-choice at ambulance assignment follows the ranking
    c.post(f"/api/cases/{cid}/request-ambulance")
    assert c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()["hospital_id"] == 2


def test_with_no_specialty_match_it_says_so_and_falls_back_to_nearest_with_beds():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid = case["id"]
    neuro = specialty_id(c, "Neuro")
    c.post(f"/api/cases/{cid}/clinical", json={"needed_specialty_id": neuro})
    for hid in (2, 6):                                                           # the two neuro hospitals are full
        assert c.patch(f"/api/admin/hospitals/{hid}", json={"beds_available": 0}, headers=H(c, "admin")).status_code == 200
    opts = c.get(f"/api/cases/{cid}/hospital-options").json()
    assert opts["no_specialty_match"] is True and opts["suggested"]["id"] == 1
    assert [o["id"] for o in opts["options"][-2:]] == [2, 6]                     # no beds: last, even with the specialty
    c.post(f"/api/cases/{cid}/request-ambulance")
    assert c.post(f"/api/cases/{cid}/assign-ambulance", json={}).json()["hospital_id"] == 1


def test_clearing_the_needed_specialty_and_unknown_specialties():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid = case["id"]
    assert c.post(f"/api/cases/{cid}/clinical", json={"needed_specialty_id": 99999}).status_code == 404
    c.post(f"/api/cases/{cid}/clinical", json={"needed_specialty_id": specialty_id(c, "Trauma")})
    assert get(c, cid)["needed_specialty"] == "Trauma"
    c.post(f"/api/cases/{cid}/clinical", json={"assessment_note": "Fracture"})   # leaves the specialty alone
    assert get(c, cid)["needed_specialty"] == "Trauma" and get(c, cid)["assessment_note"] == "Fracture"
    c.post(f"/api/cases/{cid}/clinical", json={"needed_specialty_id": None})
    assert get(c, cid)["needed_specialty"] is None
    assert c.post(f"/api/cases/{cid}/clinical", json={}).status_code == 400


def test_the_bike_on_its_own_case_may_set_clinical_details_but_no_one_else_in_the_field():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid, bike = case["id"], case["bike_code"]
    body = {"needed_specialty_id": specialty_id(c, "Cardiac"), "assessment_note": "Suspected MI"}
    other = "B-JAY-2" if bike != "B-JAY-2" else "B-JAY-3"
    assert c.post(f"/api/cases/{cid}/clinical", json=body, headers=H(c, other)).status_code == 403
    assert c.post(f"/api/cases/{cid}/clinical", json=body, headers=H(c, bike)).status_code == 200
    assert events(c, cid, "CLINICAL")[0]["actor"] == f"bike:{bike}"
    for who in ("hosp-1", "demo-app", "vikram", "dr.rao"):
        assert c.post(f"/api/cases/{cid}/clinical", json=body, headers=H(c, who)).status_code == 403, who


# ---------------------------------------------------------------- bed data

def age_beds(hours: int) -> None:
    """Make hospital 1's bed count look `hours` old."""
    then = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE hospitals SET beds_updated_at = ? WHERE id = 1", (then,))

def test_the_hospital_updates_its_beds_and_old_counts_show_as_stale():
    c = fresh_client()
    fresh = next(h for h in c.get("/api/hospitals").json() if h["id"] == 1)
    assert fresh["beds_stale"] is False and fresh["bed_age_min"] < 5 and fresh["bed_stale_after_min"] == 120
    age_beds(hours=3)
    old = next(h for h in c.get("/api/hospitals").json() if h["id"] == 1)
    assert old["beds_stale"] is True and 170 < old["bed_age_min"] < 190

    assert c.post("/api/hospitals/1/beds", json={"beds_available": 2}, headers=H(c, "hosp-2")).status_code == 403   # not theirs
    r = c.post("/api/hospitals/1/beds", json={"beds_available": 2}, headers=H(c, "hosp-1"))
    assert r.status_code == 200 and r.json()["beds_available"] == 2 and r.json()["beds_stale"] is False
    assert c.post("/api/hospitals/1/beds", json={"beds_available": -1}, headers=H(c, "hosp-1")).status_code == 422
    for who in ("asha", "vikram", "B-JAY-1", "demo-app"):
        assert c.post("/api/hospitals/1/beds", json={"beds_available": 1}, headers=H(c, who)).status_code == 403, who
    # the stale age is a rule; an admin edit restarts the clock too
    age_beds(hours=3)
    assert c.put("/api/admin/rules/dispatch", json={"bed_stale_min": 600}, headers=H(c, "admin")).status_code == 200
    assert next(h for h in c.get("/api/hospitals").json() if h["id"] == 1)["beds_stale"] is False
    c.patch("/api/admin/hospitals/1", json={"beds_available": 9}, headers=H(c, "admin"))
    assert next(h for h in c.get("/api/hospitals").json() if h["id"] == 1)["bed_age_min"] < 5


# ---------------------------------------------------------------- treatment updates

def test_treatment_updates_come_only_from_the_destination_hospital_and_only_after_handover():
    c = fresh_client()
    case = case_in_state(c, "AT_HOSPITAL")
    cid = case["id"]
    url = f"/api/cases/{cid}/treatment"
    body = {"status": "ICU", "text": "Stabilised"}
    assert c.post(url, json=body, headers=H(c, "hosp-1")).status_code == 400            # not handed over yet
    c.post(f"/api/cases/{cid}/transition", json={"to": "HANDED_OVER"}, headers=H(c, "hosp-1"))
    assert c.post(url, json=body, headers=H(c, "hosp-2")).status_code == 403              # another hospital
    for who in ("asha", "vikram", "demo-app", "B-JAY-1"):  # the doctor may too (test_patient_record)
        assert c.post(url, json=body, headers=H(c, who)).status_code == 403, who
    assert c.post(url, json={"status": "WELL"}, headers=H(c, "hosp-1")).status_code == 422
    done = c.post(url, json=body, headers=H(c, "hosp-1")).json()
    c.post(url, json={"status": "DISCHARGED", "text": "Home"}, headers=H(c, "hosp-1"))
    updates = get(c, cid)["treatment_updates"]
    assert [(u["status"], u["text"], u["actor"]) for u in updates] == [("ICU", "Stabilised", "hospital:hosp-1"), ("DISCHARGED", "Home", "hospital:hosp-1")]
    assert done["treatment_updates"][0]["hospital_name"]
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "CLOSED", "outcome": "TRANSPORTED_DISCHARGED"}).status_code == 200
    assert c.post(url, json={"status": "DISCHARGED"}, headers=H(c, "hosp-1")).status_code == 200   # a late update after close


# ---------------------------------------------------------------- outcome and feedback

def test_closing_needs_an_outcome():
    c = fresh_client()
    case = case_in_state(c, "HANDED_OVER")
    url = f"/api/cases/{case['id']}/transition"
    assert c.post(url, json={"to": "CLOSED"}).status_code == 400
    assert c.post(url, json={"to": "CLOSED", "outcome": "FINE"}).status_code == 400
    assert c.post(url, json={"to": "CLOSED", "outcome": "OTHER"}).status_code == 400                       # other needs text
    assert get(c, case["id"])["status"] == "HANDED_OVER"
    done = c.post(url, json={"to": "CLOSED", "outcome": "OTHER", "outcome_note": "Moved to a care home"}).json()
    assert done["status"] == "CLOSED" and done["outcome"] == "OTHER" and done["outcome_note"] == "Moved to a care home"
    assert done["outcome_by"] == "dispatcher:asha" and done["outcome_at"]
    assert get(c, case["id"])["events"][-1]["note"].startswith("Outcome: other")
    # an outcome belongs to closing only
    other = case_in_state(c, "AT_HOSPITAL", sos={**SOS, "lat": 12.97, "lng": 77.75})
    assert c.post(f"/api/cases/{other['id']}/transition", json={"to": "HANDED_OVER", "outcome": "REFERRED"}).status_code == 400


def test_a_close_without_transport_defaults_to_treated_on_scene():
    c = fresh_client()
    a = case_in_state(c, "BIKE_ON_SCENE")
    assert c.post(f"/api/cases/{a['id']}/transition", json={"to": "CLOSED_NO_TRANSPORT"}).json()["outcome"] == "TREATED_ON_SCENE"
    b = case_in_state(c, "BIKE_ON_SCENE", sos={**SOS, "lat": 12.97, "lng": 77.75})
    assert c.post(f"/api/cases/{b['id']}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "TRANSPORTED_ADMITTED"}).status_code == 400
    assert c.post(f"/api/cases/{b['id']}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "REFUSED_CARE"}).json()["outcome"] == "REFUSED_CARE"


def test_feedback_from_dispatch_is_stored_with_who_and_when():
    c = fresh_client()
    case = case_in_state(c, "CLOSED")
    cid = case["id"]
    assert c.post(f"/api/cases/{cid}/feedback", json={"rating": 6}).status_code == 422
    assert c.post(f"/api/cases/{cid}/feedback", json={"rating": 0}).status_code == 422
    done = c.post(f"/api/cases/{cid}/feedback", json={"rating": 4, "comment": "Quick and kind"}).json()
    assert (done["feedback_rating"], done["feedback_comment"], done["feedback_by"]) == (4, "Quick and kind", "dispatcher:asha") and done["feedback_at"]
    assert events(c, cid, "FEEDBACK")[0]["note"] == "Feedback recorded: 4/5"
    open_case = c.post("/api/cases", json={**SOS, "lat": 12.97, "lng": 77.75}).json()
    assert c.post(f"/api/cases/{open_case['id']}/feedback", json={"rating": 5}).status_code == 400   # not closed yet
    for who in ("vikram", "dr.rao", "hosp-1", "B-JAY-1"):
        assert c.post(f"/api/cases/{cid}/feedback", json={"rating": 5}, headers=H(c, who)).status_code == 403, who


def test_the_user_app_can_rate_only_a_case_it_raised_and_gets_no_case_data_back():
    c = fresh_client()
    app = H(c, "demo-app")
    mine = c.post("/api/cases", json=SOS, headers=app).json()
    advance(c, mine["id"], "CLOSED")
    assert get(c, mine["id"])["status"] == "CLOSED"
    theirs = case_in_state(c, "CLOSED", sos={**SOS, "lat": 12.97, "lng": 77.75})                 # raised by the dispatcher
    assert c.post(f"/api/cases/{theirs['id']}/feedback", json={"rating": 5}, headers=app).status_code == 403
    r = c.post(f"/api/cases/{mine['id']}/feedback", json={"rating": 5, "comment": "Thank you"}, headers=app)
    assert r.status_code == 200 and set(r.json()) == {"ok", "rating", "feedback_at"}
    stored = get(c, mine["id"])
    assert stored["feedback_by"] == "user:demo-app" or stored["feedback_by"].endswith("demo-app")
    own = c.get(f"/api/cases/{mine['id']}", headers=app)                                         # the app reads its own case, customer fields only
    assert own.status_code == 200 and set(own.json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    assert c.get(f"/api/cases/{theirs['id']}", headers=app).status_code == 403


# ---------------------------------------------------------------- health data stays where it belongs

def test_health_details_never_appear_in_alerts_logs_or_broadcasts_to_unauthorised_roles(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    sent = []

    async def record(message, roles=None, **_):
        sent.append((message, roles))

    c = fresh_client()
    monkeypatch.setattr(hub, "broadcast", record)
    case = case_in_state(c, "BIKE_ON_SCENE", sos={**SOS, "priority": None})
    cid = case["id"]
    c.post(f"/api/cases/{cid}/clinical", json={"assessment_note": f"{SECRET}-assessment", "needed_specialty_id": specialty_id(c, "Cardiac")})
    c.post(f"/api/cases/{cid}/request-ambulance")
    c.post(f"/api/cases/{cid}/assign-ambulance", json={})
    c.post(f"/api/cases/{cid}/prealert/decline", json={"reason": "OTHER", "note": f"{SECRET}-decline"}, headers=H(c, "hosp-1"))
    c.post(f"/api/cases/{cid}/assign-hospital", json={"hospital_id": 2})
    for step in ("AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER"):
        c.post(f"/api/cases/{cid}/transition", json={"to": step}, headers=H(c, "hosp-2" if step == "HANDED_OVER" else "asha"))
    c.post(f"/api/cases/{cid}/treatment", json={"status": "ADMITTED", "text": f"{SECRET}-treatment"}, headers=H(c, "hosp-2"))
    c.post(f"/api/cases/{cid}/transition", json={"to": "CLOSED", "outcome": "OTHER", "outcome_note": f"{SECRET}-outcome"})
    c.post(f"/api/cases/{cid}/feedback", json={"rating": 3, "comment": f"{SECRET}-feedback"})
    run(c, 900)

    assert SECRET in str(get(c, cid))                                           # the case record itself does carry it
    # Alerts: every message, for every role that can read alerts, and the stored history
    history = c.get(f"/api/cases/{cid}/alerts", headers=H(c, "admin")).json()
    assert history and not any(SECRET in str(a) for a in history)
    for who in ("asha", "vikram", "admin", "dr.rao", "auditor"):
        assert SECRET not in str(c.get("/api/alerts", headers=H(c, who)).json()), who
    # Broadcasts: alert and bed messages are clean; anything with a case goes only to roles that may view cases
    assert any(m["type"] == "alert" for m, _ in sent)
    for message, _ in sent:
        if message["type"] in ("alert", "hospital", "responder", "stats", "config"):
            assert SECRET not in str(message), message["type"]
        if SECRET in str(message):
            assert message["type"] == "case"
    from app.realtime import MESSAGE_PERMISSION
    assert MESSAGE_PERMISSION["case"] == "cases.view"
    assert SECRET not in caplog.text
    # (the customer app's live feed carries only its own cases, in customer fields: see test_app_installs.py)
