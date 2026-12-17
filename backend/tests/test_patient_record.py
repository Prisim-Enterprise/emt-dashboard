"""Patient record, vitals, doctor guidance, case history and who may see clinical data (roadmap item 6)."""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.realtime import Hub
from helpers import SOS, H, case_in_state, fresh_client, responder_ids, token

SECRET = "SECRET-PATIENT-DETAIL"
PATIENT = {"name": "Demo Patient", "age": 64, "sex": "M", "conditions": f"{SECRET}-conditions",
           "allergies": f"{SECRET}-allergies", "phone": "9000000001"}
CLINICAL_VIEWERS = ("asha", "vikram", "dr.rao", "admin")


def get(c, cid, user="asha"):
    return c.get(f"/api/cases/{cid}", headers=H(c, user)).json()


def code_of(c, responder_id):
    return next(code for code, rid in responder_ids(c).items() if rid == responder_id)


def on_scene(c, **sos):
    case = case_in_state(c, "BIKE_ON_SCENE", sos={**SOS, **sos})
    return case, code_of(c, case["bike_id"])


# ---------------------------------------------------------------- patient details

def test_dispatch_the_assigned_responder_and_the_own_user_app_may_set_patient_details():
    c = fresh_client()
    case, bike = on_scene(c)
    cid = case["id"]
    url = f"/api/cases/{cid}/patient"
    assert c.post(url, json={"name": "Demo Patient", "age": 64}, headers=H(c, "asha")).status_code == 200
    assert c.post(url, json={"sex": "M", "conditions": "Diabetes"}, headers=H(c, bike)).status_code == 200
    got = get(c, cid)
    assert (got["patient_name"], got["patient_age"], got["patient_sex"], got["patient_conditions"]) == ("Demo Patient", 64, "M", "Diabetes")
    # fields that were not sent are left alone; a field can be cleared with null
    c.post(url, json={"age": None, "age_approx": True}, headers=H(c, "asha"))
    got = get(c, cid)
    assert got["patient_name"] == "Demo Patient" and got["patient_age"] is None and got["patient_age_approx"] == 1
    # who recorded it is in the timeline, without copying the values
    notes = [(e["actor"], e["note"]) for e in got["events"] if e.get("kind") == "PATIENT"]
    assert notes and all("Demo" not in n for _, n in notes) and any(a.endswith(bike) for a, _ in notes)


def test_nobody_else_may_set_patient_details():
    c = fresh_client()
    case, bike = on_scene(c)
    url = f"/api/cases/{case['id']}/patient"
    other_bike = next(code for code in responder_ids(c) if code.startswith("B-") and code != bike)
    for who in ("vikram", "dr.rao", "auditor", "hosp-1", "demo-app", other_bike):   # demo-app did not raise this case
        assert c.post(url, json={"name": "X"}, headers=H(c, who)).status_code == 403, who
    assert get(c, case["id"])["patient_name"] is None


def test_the_user_app_sends_patient_details_with_the_sos_and_can_add_them_to_its_own_case_only():
    c = fresh_client()
    app = H(c, "demo-app")
    mine = c.post("/api/cases", json={**SOS, "patient": PATIENT}, headers=app)
    assert mine.status_code == 201
    mid = mine.json()["id"]
    got = get(c, mid)
    assert (got["patient_name"], got["patient_age"], got["patient_sex"], got["patient_phone"]) == ("Demo Patient", 64, "M", "9000000001")
    assert c.post(f"/api/cases/{mid}/patient", json={"allergies": "None known"}, headers=app).json() == {"ok": True}  # no case data back
    theirs = case_in_state(c, "NEW")
    assert c.post(f"/api/cases/{theirs['id']}/patient", json={"name": "X"}, headers=app).status_code == 403


def test_an_unknown_patient_is_normal_and_bad_values_are_refused():
    c = fresh_client()
    case = case_in_state(c, "NEW")
    assert get(c, case["id"])["patient_name"] is None
    url = f"/api/cases/{case['id']}/patient"
    for bad in ({"age": 121}, {"age": -1}, {"sex": "X"}, {"phone": "abc"}, {"name": "x" * 500}):
        assert c.post(url, json=bad).status_code == 422, bad
    closed = case_in_state(c, "CLOSED")
    assert c.post(f"/api/cases/{closed['id']}/patient", json={"name": "Late"}).status_code == 400


# ---------------------------------------------------------------- vitals

def test_vitals_come_only_from_the_assigned_responder_and_show_newest_first_with_the_recorder():
    c = fresh_client()
    case, bike = on_scene(c)
    cid = case["id"]
    url = f"/api/cases/{cid}/vitals"
    now = datetime.now(timezone.utc)
    first = {"pulse": 90, "bp_systolic": 120, "bp_diastolic": 80, "spo2": 96, "taken_at": (now - timedelta(minutes=5)).isoformat()}
    second = {"pulse": 110, "resp_rate": 22, "temperature_c": 38.4, "avpu": "V", "glucose_mgdl": 140}
    assert c.post(url, json=first, headers=H(c, bike)).status_code == 200
    assert c.post(url, json=second, headers=H(c, bike)).status_code == 200
    rows = get(c, cid)["vitals"]
    assert [r["pulse"] for r in rows] == [110, 90]                            # newest first
    assert rows[0]["avpu"] == "V" and rows[0]["temperature_c"] == 38.4 and rows[0]["actor"].endswith(bike)
    assert rows[1]["bp_systolic"] == 120 and rows[1]["taken_at"] < rows[0]["taken_at"]
    other_bike = next(code for code in responder_ids(c) if code.startswith("B-") and code != bike)
    for who in ("asha", "vikram", "dr.rao", "auditor", "hosp-1", "demo-app", other_bike):
        assert c.post(url, json={"pulse": 70}, headers=H(c, who)).status_code == 403, who
    assert len(get(c, cid)["vitals"]) == 2


def test_the_ambulance_records_vitals_during_transit_and_bad_readings_are_refused():
    c = fresh_client()
    case = case_in_state(c, "PATIENT_PICKED_UP")
    amb = code_of(c, case["ambulance_id"])
    url = f"/api/cases/{case['id']}/vitals"
    assert c.post(url, json={"pulse": 100, "spo2": 94}, headers=H(c, amb)).status_code == 200
    bike = code_of(c, case["bike_id"])
    assert c.post(url, json={"pulse": 100}, headers=H(c, bike)).status_code == 403          # the bike was released at pickup
    for bad in ({}, {"pulse": 5}, {"spo2": 101}, {"avpu": "X"}, {"bp_systolic": 120}, {"temperature_c": 60}):
        assert c.post(url, json=bad, headers=H(c, amb)).status_code in (400, 422), bad
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    assert c.post(url, json={"pulse": 90, "taken_at": future}, headers=H(c, amb)).status_code == 400


# ---------------------------------------------------------------- doctor: guidance and treatment

def test_guidance_and_treatment_updates_come_only_from_the_doctor_and_admin():
    c = fresh_client()
    case = case_in_state(c, "HANDED_OVER")
    cid = case["id"]
    g, t = f"/api/cases/{cid}/guidance", f"/api/cases/{cid}/treatment"
    bike = code_of(c, case["bike_id"])
    for who in ("asha", "vikram", "auditor", "demo-app", bike):
        assert c.post(g, json={"text": "Keep warm"}, headers=H(c, who)).status_code == 403, who
        assert c.post(t, json={"status": "ICU", "text": "x"}, headers=H(c, who)).status_code == 403, who
    assert c.post(g, json={"text": "   "}, headers=H(c, "dr.rao")).status_code == 400
    assert c.post(g, json={"text": ""}, headers=H(c, "dr.rao")).status_code == 422
    assert c.post(g, json={"text": "Keep the airway open"}, headers=H(c, "dr.rao")).status_code == 200
    assert c.post(g, json={"text": "Second note"}, headers=H(c, "admin")).status_code == 200
    assert c.post(t, json={"status": "ICU", "text": "Stabilised"}, headers=H(c, "dr.rao")).status_code == 200
    got = get(c, cid, "dr.rao")
    assert [x["text"] for x in got["guidance"]] == ["Keep the airway open", "Second note"]
    assert got["guidance"][0]["actor"].endswith("dr.rao")
    assert got["treatment_updates"][-1]["text"] == "Stabilised"
    assert next(x for x in c.get("/api/cases", headers=H(c, "dr.rao")).json() if x["id"] == cid)["guidance_count"] == 2


def test_the_doctor_can_open_any_open_case_but_cannot_dispatch_assign_merge_close_or_change_master_data():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid = case["id"]
    dr = H(c, "dr.rao")
    assert c.get(f"/api/cases/{cid}", headers=dr).status_code == 200
    assert c.get("/api/cases", headers=dr).status_code == 200
    posts = [
        (f"/api/cases/{cid}/triage", {"priority": "LOW"}), (f"/api/cases/{cid}/assign-bike", {}),
        (f"/api/cases/{cid}/request-ambulance", {}), (f"/api/cases/{cid}/assign-ambulance", {}),
        (f"/api/cases/{cid}/assign-hospital", {"hospital_id": 1}),
        (f"/api/cases/{cid}/transition", {"to": "CLOSED", "outcome": "OTHER"}),
        (f"/api/cases/{cid}/transition", {"to": "CANCELLED"}),
        (f"/api/cases/{cid}/duplicates/merge", {"into_id": cid}), (f"/api/cases/{cid}/reassign", {}),
        ("/api/cases", SOS), ("/api/hospitals", {"name": "X"}), ("/api/rules", {}),
    ]
    for path, body in posts:
        assert c.post(path, json=body, headers=dr).status_code in (403, 404, 405), path
    assert get(c, cid)["status"] == "BIKE_ON_SCENE"


def test_guidance_reaches_the_assigned_responder_live_but_not_another_responder():
    c = fresh_client()
    case, bike = on_scene(c)
    cid = case["id"]
    with c.websocket_connect(f"/ws?token={token(c, bike)}") as ws:
        assert c.post(f"/api/cases/{cid}/guidance", json={"text": f"{SECRET}-guidance"}, headers=H(c, "dr.rao")).status_code == 200
        msg = ws.receive_json()
    assert msg["type"] == "case" and msg["case"]["id"] == cid
    assert [g["text"] for g in msg["case"]["guidance"]] == [f"{SECRET}-guidance"]

    async def scenario():
        class Sock:
            def __init__(self): self.sent = []
            async def accept(self): ...
            async def send_text(self, data): self.sent.append(json.loads(data))
            async def close(self, code): ...

        hub, soon = Hub(), datetime.now(timezone.utc) + timedelta(hours=1)
        mine, other, staff = Sock(), Sock(), Sock()
        await hub.connect(mine, lambda p: p == "cases.view_scoped", soon, "RESPONDER", 7)
        await hub.connect(other, lambda p: p == "cases.view_scoped", soon, "RESPONDER", 8)
        await hub.connect(staff, lambda p: True, soon, "DISPATCH")
        await hub.broadcast({"type": "case", "case": {"id": 1, "bike_id": 7, "ambulance_id": None, "guidance": [{"text": "x"}]}})
        await hub.broadcast({"type": "stats"})
        assert [m["type"] for m in mine.sent] == ["case"] and other.sent == []   # responders get only their own case
        assert [m["type"] for m in staff.sent] == ["case", "stats"]

    asyncio.run(scenario())


# ---------------------------------------------------------------- case history

def test_case_history_matches_earlier_cases_by_caller_phone_or_patient_phone():
    c = fresh_client()
    old1 = case_in_state(c, "CLOSED", sos={**SOS, "caller_phone": "+91 98450 11111"})
    old2 = c.post("/api/cases", json={**SOS, "caller_phone": "9845022222", "patient": {"phone": "98450 11111"}}).json()
    c.post(f"/api/cases/{old2['id']}/transition", json={"to": "CANCELLED"})
    unrelated = c.post("/api/cases", json={**SOS, "caller_phone": "9000099999"}).json()
    now = c.post("/api/cases", json={**SOS, "caller_phone": "9845011111"}).json()
    rows = c.get(f"/api/cases/{now['id']}/history", headers=H(c, "dr.rao")).json()
    assert {r["id"] for r in rows} == {old1["id"], old2["id"]} and unrelated["id"] not in {r["id"] for r in rows}
    row = next(r for r in rows if r["id"] == old1["id"])
    assert row["priority"] == "HIGH" and row["outcome"] == "TRANSPORTED_ADMITTED" and row["created_at"] and row["code"]
    assert "98450" not in str(rows)                                              # numbers are not repeated in the list
    assert c.get(f"/api/cases/{unrelated['id']}/history", headers=H(c, "asha")).json() == []


def test_case_history_is_hidden_from_roles_without_clinical_view():
    c = fresh_client()
    case = case_in_state(c, "NEW", sos={**SOS, "caller_phone": "9845011111"})
    for who in CLINICAL_VIEWERS:
        assert c.get(f"/api/cases/{case['id']}/history", headers=H(c, who)).status_code == 200, who
    for who in ("auditor", "demo-app", "hosp-1", "B-JAY-1"):
        assert c.get(f"/api/cases/{case['id']}/history", headers=H(c, who)).status_code == 403, who


# ---------------------------------------------------------------- the auditor and other roles without clinical view

def full_case(c):
    case, bike = on_scene(c, caller_name="Ravi Kumar", caller_phone="9845011111", patient=PATIENT)
    cid = case["id"]
    c.post(f"/api/cases/{cid}/vitals", json={"pulse": 99}, headers=H(c, bike))
    c.post(f"/api/cases/{cid}/clinical", json={"assessment_note": f"{SECRET}-assessment"})
    c.post(f"/api/cases/{cid}/guidance", json={"text": f"{SECRET}-guidance"}, headers=H(c, "dr.rao"))
    return cid, bike


def test_the_auditor_sees_the_case_with_name_and_phone_masked_and_no_clinical_fields():
    c = fresh_client()
    cid, _ = full_case(c)
    full = get(c, cid, "asha")
    assert full["patient_name"] == "Demo Patient" and full["vitals"] and full["guidance"] and full["caller_phone"] == "9845011111"
    for who in ("auditor",):
        seen = get(c, cid, who)
        assert seen["id"] == cid and seen["events"] and seen["status"] == "BIKE_ON_SCENE"       # the case and timeline remain
        assert seen["patient_name"] == "D•••" and seen["caller_name"] == "R•••"
        assert seen["patient_phone"].startswith("•") and seen["patient_phone"].endswith("01")
        assert seen["caller_phone"].endswith("11") and "9845" not in seen["caller_phone"]
        assert seen["patient_age"] is None and seen["patient_sex"] is None and seen["patient_conditions"] is None
        assert seen["assessment_note"] is None and "vitals" not in seen and "guidance" not in seen
        assert SECRET not in json.dumps(seen) and "Demo Patient" not in json.dumps(seen) and "9845011111" not in json.dumps(seen)
        listed = next(x for x in c.get("/api/cases", headers=H(c, who)).json() if x["id"] == cid)
        assert SECRET not in json.dumps(listed) and listed["caller_phone"] != "9845011111"
    for who in CLINICAL_VIEWERS:                                                   # everyone else with clinical view sees all
        assert get(c, cid, who)["patient_conditions"] == f"{SECRET}-conditions", who


def test_the_auditor_receives_masked_cases_over_the_live_feed():
    c = fresh_client()
    case, bike = on_scene(c, caller_phone="9845011111", patient=PATIENT)
    with c.websocket_connect(f"/ws?token={token(c, 'auditor')}") as aud, c.websocket_connect(f"/ws?token={token(c, 'dr.rao')}") as doc:
        c.post(f"/api/cases/{case['id']}/vitals", json={"pulse": 99}, headers=H(c, bike))
        c.post(f"/api/cases/{case['id']}/guidance", json={"text": f"{SECRET}-guidance"}, headers=H(c, "dr.rao"))
        def cases(ws):
            out = []
            while len(out) < 2:
                m = ws.receive_json()
                if m["type"] == "case":
                    out.append(m)
            return out

        masked, masked2 = cases(aud)
        full, full2 = cases(doc)
    assert SECRET not in json.dumps([masked, masked2]) and "9845011111" not in json.dumps([masked, masked2])
    assert masked2["case"]["patient_name"] == "D•••" and "guidance" not in masked2["case"]
    assert full2["case"]["guidance"][0]["text"] == f"{SECRET}-guidance" and full2["case"]["patient_name"] == "Demo Patient"


def test_the_hub_redacts_case_messages_for_clients_without_clinical_view():
    async def scenario():
        class Sock:
            def __init__(self): self.sent = []
            async def accept(self): ...
            async def send_text(self, data): self.sent.append(json.loads(data))
            async def close(self, code): ...

        hub, soon = Hub(), datetime.now(timezone.utc) + timedelta(hours=1)
        clinical, plain = Sock(), Sock()
        await hub.connect(clinical, lambda p: True, soon, "DOCTOR")
        await hub.connect(plain, lambda p: p != "clinical.view", soon, "AUDITOR")
        case = {"id": 1, "patient_name": "Demo Patient", "patient_conditions": "X", "caller_phone": "9845011111", "vitals": [{"pulse": 1}],
                "guidance": [{"text": "g"}], "treatment_updates": [{"text": "t"}], "events": []}
        await hub.broadcast({"type": "case", "case": case})
        assert clinical.sent[0]["case"] == case                                   # untouched for the doctor
        got = plain.sent[0]["case"]
        assert got["patient_name"] == "D•••" and got["patient_conditions"] is None and got["caller_phone"].endswith("11")
        assert not {"vitals", "guidance", "treatment_updates"} & set(got)
        assert case["patient_name"] == "Demo Patient"                             # the original is not modified

    asyncio.run(scenario())


# ---------------------------------------------------------------- health data stays where it belongs

def test_patient_details_vitals_and_guidance_never_appear_in_alerts_logs_or_restricted_broadcasts(monkeypatch, caplog):
    from app.realtime import hub
    caplog.set_level(logging.DEBUG)
    sent = []

    async def record(message, roles=None, **_):
        sent.append((message, roles))

    c = fresh_client()
    monkeypatch.setattr(hub, "broadcast", record)
    case, bike = on_scene(c, patient={**PATIENT, "name": f"{SECRET}-name"})
    cid = case["id"]
    c.post(f"/api/cases/{cid}/patient", json={"conditions": f"{SECRET}-more"}, headers=H(c, bike))
    c.post(f"/api/cases/{cid}/vitals", json={"pulse": 99, "avpu": "A"}, headers=H(c, bike))
    c.post(f"/api/cases/{cid}/guidance", json={"text": f"{SECRET}-guidance"}, headers=H(c, "dr.rao"))
    c.post("/api/dev/escalation/run", json={"advance_sec": 900}, headers=H(c, "admin"))
    assert SECRET in str(get(c, cid))
    history = c.get(f"/api/cases/{cid}/alerts", headers=H(c, "admin")).json()
    assert not any(SECRET in str(a) for a in history)
    for who in ("asha", "vikram", "admin", "dr.rao", "auditor"):
        assert SECRET not in str(c.get("/api/alerts", headers=H(c, who)).json()), who
    for message, _ in sent:
        if message["type"] != "case":
            assert SECRET not in str(message), message["type"]
    assert SECRET not in caplog.text
    # the same details, read as the auditor, are gone
    monkeypatch.undo()
    assert SECRET not in json.dumps(get(c, cid, "auditor")) and SECRET not in json.dumps(c.get("/api/cases", headers=H(c, "auditor")).json())


# ---------------------------------------------------------------- the customer app sees only what its screen needs

def test_the_sos_response_to_the_user_app_has_only_the_customer_screen_fields():
    c = fresh_client()
    app = H(c, "demo-app")
    r = c.post("/api/cases", json={**SOS, "caller_name": "Ravi Kumar", "caller_phone": "9845011111", "patient": PATIENT}, headers=app)
    assert r.status_code == 201
    assert set(r.json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    assert r.json()["status"] == "NEW" and r.json()["bike"] is None and r.json()["ambulance"] is None
    assert "Ravi" not in r.text and "9845011111" not in r.text and "Demo Patient" not in r.text and SECRET not in r.text
    # once a bike is coming: its code, ETA, crew, contact number, registration and position (decided 15 Dec 2026)
    case = case_in_state(c, "BIKE_EN_ROUTE")
    view = __import__("app.services", fromlist=["x"]).customer_view(get(c, case["id"]))
    assert set(view["bike"]) == {"code", "eta_min", "crew_name", "contact_phone", "registration_no", "lat", "lng"}
    assert view["ambulance"] is None
    # an earlier case from the same phone is not leaked, and the app still cannot read case records
    c.post("/api/cases", json={**SOS, "caller_phone": "9845011111"}, headers=app)
    again = c.post("/api/cases", json={**SOS, "caller_phone": "9845011111"}, headers=app).json()
    assert "duplicate" not in json.dumps(again) and "history" not in json.dumps(again)
    own = c.get(f"/api/cases/{again['id']}", headers=app)  # the app reads its own cases, with the customer fields only
    assert own.status_code == 200 and set(own.json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    assert c.get(f"/api/cases/{case['id']}", headers=app).status_code == 403  # a case somebody else raised
    assert all(set(x) == set(own.json()) for x in c.get("/api/cases", headers=app).json())
