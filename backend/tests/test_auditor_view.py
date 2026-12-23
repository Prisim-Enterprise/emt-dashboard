"""What a role without clinical view (the Auditor) sees of a case: no free text anyone typed, and only the area.

Everything goes through the HTTP API, except the pure masking rules at the end."""

import json

from app import privacy, realtime
from app import services as svc
from helpers import SOS, H, fresh_client

NEAR = {**SOS, "lat": SOS["lat"] + 0.0009}  # about 100 m away: suggested as a duplicate


def as_auditor(c, cid):
    r = c.get(f"/api/cases/{cid}", headers=H(c, "auditor"))
    assert r.status_code == 200, r.text
    return r.json()


def test_the_auditor_sees_the_area_and_the_steps_but_not_the_callers_words_or_typed_notes():
    c = fresh_client("asha")
    cid = c.post("/api/cases", json={**SOS, "lat": 12.926047, "lng": 77.585031}).json()["id"]
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH", "note": "Caller says he is diabetic"}).status_code == 200
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}).status_code == 200

    seen = as_auditor(c, cid)
    assert seen["description"] == "(hidden)" and "collapsed" not in json.dumps(seen)
    assert (seen["lat"], seen["lng"]) == (12.93, 77.59)  # about 1 km: the area, not the house
    notes = [e["note"] for e in seen["events"]]
    assert notes[0] == "SOS via APP" and notes[1] == "Note hidden" and notes[2].startswith("Assigned ")
    assert "diabetic" not in json.dumps(seen)

    full = c.get(f"/api/cases/{cid}", headers=H(c, "dr.rao")).json()  # clinical view: everything
    assert full["description"] == SOS["description"] and full["lat"] == 12.926047
    assert full["events"][1]["note"] == "Caller says he is diabetic"

    listed = next(x for x in c.get("/api/cases", headers=H(c, "auditor")).json() if x["id"] == cid)
    assert listed["description"] == "(hidden)" and listed["lng"] == 77.59


def test_a_suggested_duplicate_and_a_merged_case_hide_the_other_callers_words():
    c = fresh_client("asha")
    primary = c.post("/api/cases", json=SOS).json()["id"]
    dup = c.post("/api/cases", json={**NEAR, "description": "Man lying on the road"}).json()["id"]
    link = as_auditor(c, dup)["duplicate_links"][0]
    assert link["other_description"] == "(hidden)"

    assert c.post(f"/api/cases/{dup}/merge", json={"into_case_id": primary}).status_code == 200
    seen = as_auditor(c, primary)
    assert [m["description"] for m in seen["merged_cases"]] == ["(hidden)"]
    assert "lying on the road" not in json.dumps(seen)  # nor in the "additional caller" event
    assert as_auditor(c, dup)["events"][-1]["note"].startswith("Merged into ")  # a note the server wrote stays


def test_the_live_case_and_chat_messages_reach_the_auditor_masked():
    c = fresh_client("asha")
    cid = c.post("/api/cases", json=SOS).json()["id"]
    case = svc.get_case(cid)
    planned = dict(realtime.plan({"type": "case", "case": case}))
    auditor = planned["emt:staff:AUDITOR"]["case"]
    assert auditor["description"] == "(hidden)" and auditor["lat"] == round(SOS["lat"], 2)
    assert planned["emt:staff:DOCTOR"]["case"]["description"] == SOS["description"]

    chat = {"type": "chat", "case_id": cid, "message": {"id": 1, "kind": "TEXT", "sender_role": "DISPATCH", "text": "BP is low",
                                                         "call_with": None, "at": case["created_at"]}}
    planned = dict(realtime.plan(chat))
    assert planned["emt:staff:AUDITOR"]["message"]["text"] == "(hidden)"
    assert planned["emt:staff:AUDITOR"]["message"]["sender_role"] == "DISPATCH"
    assert planned["emt:staff:DOCTOR"]["message"]["text"] == "BP is low"


def test_the_masking_rules():
    assert privacy.CALLER_CANCEL_NOTE == svc.CALLER_CANCEL_NOTE
    note = privacy.redact_event_note
    assert note(None, "CANCELLED", f"{svc.CALLER_CANCEL_NOTE}: my father has chest pain", None) == svc.CALLER_CANCEL_NOTE
    for system in ("SOS via CALL", "Priority HIGH (confirms auto HIGH)", "Priority changed to CRITICAL (auto was HIGH)",
                   "Ambulance needed", "B-EC-1: no answer, reassigning", "A-EC-2 did not accept within 30 s; assignment withdrawn"):
        assert note(None, "TRIAGED", system, None) == system
    assert note(None, "ON_SCENE", "Patient vomiting", None) == "Note hidden"
    assert note("DOCTOR_DECISION", "TRIAGED", "Doctor's decision: send a bike", None) == "Doctor's decision: send a bike"
    seen = privacy.redact_case({"cancel_reason": "chest pain", "patient_photo": {"mime_type": "image/jpeg"}, "lat": None})
    assert seen == {"cancel_reason": "(hidden)", "patient_photo": None, "lat": None}
    assert privacy.redact_chat_message({"text": "x", "call_with": "the patient's son"})["call_with"] == "(hidden)"
