"""The doctor's body figure: marking where the patient is hurt, who may do it and who may see it."""

from helpers import H, case_in_state, fresh_client, responder_ids, token

SECRET = "SECRET-BODY-NOTE"


def marks_url(cid):
    return f"/api/cases/{cid}/body-marks"


def get(c, cid, user="dr.rao"):
    return c.get(f"/api/cases/{cid}", headers=H(c, user)).json()


def test_the_doctor_marks_body_areas_and_every_clinical_viewer_sees_them():
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ON_SCENE")["id"]
    r = c.post(marks_url(cid), json={"region": "CHEST_L", "finding": "PAIN", "note": "Crushing pain"}, headers=H(c, "dr.rao"))
    assert r.status_code == 200, r.text
    c.post(marks_url(cid), json={"region": "FOREARM_R", "finding": "SUSPECTED_FRACTURE"}, headers=H(c, "dr.rao"))
    for viewer in ("dr.rao", "asha", "vikram", "admin"):
        got = get(c, cid, viewer)["body_marks"]
        assert [(m["region"], m["finding"]) for m in got] == [("CHEST_L", "PAIN"), ("FOREARM_R", "SUSPECTED_FRACTURE")], viewer
    first = get(c, cid)["body_marks"][0]
    assert first["note"] == "Crushing pain" and first["actor"].endswith("dr.rao")


def test_only_the_doctor_and_admin_may_mark_or_remove():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    cid = case["id"]
    mark = c.post(marks_url(cid), json={"region": "HEAD", "finding": "WOUND"}, headers=H(c, "dr.rao")).json()["body_marks"][0]["id"]
    bike = next(code for code, rid in responder_ids(c).items() if rid == case["bike_id"])
    for who in ("asha", "vikram", "auditor", "demo-app", "hosp-1", bike):
        assert c.post(marks_url(cid), json={"region": "NECK", "finding": "PAIN"}, headers=H(c, who)).status_code == 403, who
        assert c.delete(f"{marks_url(cid)}/{mark}", headers=H(c, who)).status_code == 403, who
    assert [m["region"] for m in get(c, cid)["body_marks"]] == ["HEAD"]
    assert c.delete(f"{marks_url(cid)}/{mark}", headers=H(c, "admin")).status_code == 200


def test_removing_a_mark_takes_it_off_the_figure_and_logs_who_without_the_details():
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    dr = H(c, "dr.rao")
    mark = c.post(marks_url(cid), json={"region": "ABDOMEN_UPPER", "finding": "BLEEDING", "note": SECRET}, headers=dr).json()["body_marks"][0]["id"]
    assert c.delete(f"{marks_url(cid)}/{mark}", headers=dr).status_code == 200
    got = get(c, cid)
    assert got["body_marks"] == []
    assert c.delete(f"{marks_url(cid)}/{mark}", headers=dr).status_code == 400  # already removed
    assert c.delete(f"{marks_url(cid)}/999999", headers=dr).status_code == 404
    logged = [e for e in got["events"] if e.get("kind") == "BODY_MARK"]
    assert [e["note"] for e in logged] == ["Body area marked", "Body area mark removed"]
    assert all(e["actor"].endswith("dr.rao") for e in logged)
    assert not any(SECRET in (e["note"] or "") or "ABDOMEN" in (e["note"] or "") for e in got["events"])


def test_a_mark_from_another_case_cannot_be_removed_through_this_one():
    c = fresh_client()
    a = case_in_state(c, "TRIAGED")["id"]
    b = case_in_state(c, "TRIAGED", sos={"lat": 12.97, "lng": 77.59, "description": "Other", "source": "APP"})["id"]
    dr = H(c, "dr.rao")
    mark = c.post(marks_url(a), json={"region": "KNEE_L", "finding": "SWELLING"}, headers=dr).json()["body_marks"][0]["id"]
    assert c.delete(f"{marks_url(b)}/{mark}", headers=dr).status_code == 404
    assert len(get(c, a)["body_marks"]) == 1


def test_unknown_areas_and_findings_are_refused_and_closed_cases_are_locked():
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ON_SCENE")["id"]
    dr = H(c, "dr.rao")
    assert c.post(marks_url(cid), json={"region": "TAIL", "finding": "PAIN"}, headers=dr).status_code == 422
    assert c.post(marks_url(cid), json={"region": "HEAD", "finding": "ITCH"}, headers=dr).status_code == 422
    assert c.post(marks_url(cid), json={"region": "HEAD", "finding": "PAIN", "note": "x" * 301}, headers=dr).status_code == 422
    closed = case_in_state(c, "CLOSED")["id"]
    assert c.post(marks_url(closed), json={"region": "HEAD", "finding": "PAIN"}, headers=dr).status_code == 400


def _next_case_message(ws):
    while True:
        msg = ws.receive_json()
        if msg["type"] == "case":
            return msg


def test_the_auditor_never_sees_body_marks_in_reads_or_live_updates():
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ON_SCENE")["id"]
    assert "body_marks" not in get(c, cid, "auditor")
    with c.websocket_connect(f"/ws?token={token(c, 'auditor')}") as ws:
        c.post(marks_url(cid), json={"region": "CHEST_R", "finding": "BURN", "note": SECRET}, headers=H(c, "dr.rao"))
        msg = _next_case_message(ws)
    assert msg["case"]["id"] == cid and "body_marks" not in msg["case"]
    assert SECRET not in str(msg)


def test_a_new_mark_is_pushed_live_to_the_dispatcher():
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ON_SCENE")["id"]
    with c.websocket_connect(f"/ws?token={token(c, 'asha')}") as ws:
        c.post(marks_url(cid), json={"region": "FOOT_L", "finding": "WOUND"}, headers=H(c, "dr.rao"))
        msg = _next_case_message(ws)
    assert [m["region"] for m in msg["case"]["body_marks"]] == ["FOOT_L"]


def test_earlier_requests_from_the_same_number_carry_their_marked_areas():
    c = fresh_client()
    old = case_in_state(c, "BIKE_ON_SCENE", sos={"lat": 12.9716, "lng": 77.5946, "caller_phone": "9845011111"})
    c.post(marks_url(old["id"]), json={"region": "LOWER_LEG_L", "finding": "SUSPECTED_FRACTURE", "note": "Fell from a ladder"}, headers=H(c, "dr.rao"))
    gone = c.post(marks_url(old["id"]), json={"region": "HEAD", "finding": "PAIN"}, headers=H(c, "dr.rao")).json()["body_marks"][-1]["id"]
    c.delete(f"{marks_url(old['id'])}/{gone}", headers=H(c, "dr.rao"))
    now = c.post("/api/cases", json={"lat": 12.9716, "lng": 77.5946, "caller_phone": "+91 98450 11111"}, headers=H(c, "asha")).json()
    rows = c.get(f"/api/cases/{now['id']}/history", headers=H(c, "dr.rao")).json()
    assert [r["id"] for r in rows] == [old["id"]]
    marks = rows[0]["body_marks"]                                                # the removed mark is not repeated
    assert [(m["region"], m["finding"], m["note"]) for m in marks] == [("LOWER_LEG_L", "SUSPECTED_FRACTURE", "Fell from a ladder")]
    assert marks[0]["at"] and marks[0]["actor"].endswith("dr.rao")
    assert c.get(f"/api/cases/{now['id']}/history", headers=H(c, "auditor")).status_code == 403


def test_the_app_sends_the_injured_areas_with_the_sos_and_the_doctor_sees_them_on_the_figure():
    c = fresh_client()
    sos = {"lat": 12.9716, "lng": 77.5946, "emergency_type": "FALL_INJURY", "injured_regions": ["LOWER_LEG_L", "KNEE_L", "LOWER_LEG_L"]}
    r = c.post("/api/cases", json=sos, headers=H(c, "demo-app"))
    assert r.status_code == 201, r.text
    assert "body_marks" not in r.json() and "LOWER_LEG" not in r.text          # the app gets nothing clinical back
    cid = r.json()["id"]
    marks = get(c, cid)["body_marks"]
    assert [(m["region"], m["finding"], m["note"]) for m in marks] == [
        ("LOWER_LEG_L", "OTHER", "Reported by the caller"), ("KNEE_L", "OTHER", "Reported by the caller")]  # each area once
    assert all("demo-app" in m["actor"] for m in marks)                          # who said it: the caller, never a doctor
    assert "body_marks" not in get(c, cid, "auditor") or not get(c, cid, "auditor")["body_marks"]
    # the doctor confirms one with a finding of their own and removes the caller's guess
    assert c.delete(f"{marks_url(cid)}/{marks[1]['id']}", headers=H(c, "dr.rao")).status_code == 200
    c.post(marks_url(cid), json={"region": "LOWER_LEG_L", "finding": "SUSPECTED_FRACTURE"}, headers=H(c, "dr.rao"))
    assert [(m["region"], m["finding"]) for m in get(c, cid)["body_marks"]] == [("LOWER_LEG_L", "OTHER"), ("LOWER_LEG_L", "SUSPECTED_FRACTURE")]


def test_an_sos_without_injured_areas_has_no_marks_and_an_unknown_area_is_refused():
    c = fresh_client()
    plain = c.post("/api/cases", json={"lat": 12.9716, "lng": 77.5946}, headers=H(c, "demo-app")).json()
    assert get(c, plain["id"])["body_marks"] == []
    bad = c.post("/api/cases", json={"lat": 12.9716, "lng": 77.5946, "injured_regions": ["LEFT_LEG"]}, headers=H(c, "demo-app"))
    assert bad.status_code == 422
    many = c.post("/api/cases", json={"lat": 12.9716, "lng": 77.5946, "injured_regions": ["HEAD"] * 13}, headers=H(c, "demo-app"))
    assert many.status_code == 422
