"""The caller's own SOS from the customer app: cancel, live location and photos. Through the HTTP API."""

from fastapi.testclient import TestClient

from app import config
from helpers import SOS, H, _STEPS, fresh_client, responder_ids

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PDF = b"%PDF-1.4\n"


def install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def app_sos(c: TestClient, h: dict) -> int:
    r = c.post("/api/cases", json=SOS, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def advance(c: TestClient, case_id: int, state: str) -> None:
    """Drive the case as the dispatcher until it reaches `state`."""
    for reached, suffix, body in _STEPS:
        r = c.post(f"/api/cases/{case_id}/{suffix}", json=body, headers=H(c, "asha"))
        assert r.status_code == 200, f"{suffix}: {r.text}"
        if reached == state:
            return
    raise AssertionError(state)


def staff_case(c: TestClient, case_id: int, user: str = "asha") -> dict:
    return c.get(f"/api/cases/{case_id}", headers=H(c, user)).json()


# ---------------------------------------------------------------- cancel

def test_caller_cancels_before_help_arrives_and_dispatch_sees_who_did_it():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "BIKE_EN_ROUTE")
    r = c.post(f"/api/cases/{cid}/caller-cancel", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "CANCELLED" and set(r.json()) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    last = staff_case(c, cid)["events"][-1]
    assert last["to_status"] == "CANCELLED" and last["actor"].startswith("user-app:") and "caller" in last["note"]
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=h).status_code == 409  # already over


def test_a_request_the_caller_cancelled_stays_on_the_board_with_the_reason():
    c = fresh_client()
    h = install(c)
    with_reason, no_reason, by_staff, still_open = (app_sos(c, install(c)) for _ in range(4))
    del still_open
    mine = app_sos(c, h)
    assert c.post(f"/api/cases/{mine}/caller-cancel", json={"reason": "  Pressed it   by mistake "}, headers=h).status_code == 200
    assert c.post(f"/api/cases/{mine}/caller-cancel", json={"reason": "x" * 201}, headers=h).status_code in (409, 422)
    del with_reason, no_reason
    other = install(c)
    plain = app_sos(c, other)
    assert c.post(f"/api/cases/{plain}/caller-cancel", json={}, headers=other).status_code == 200
    assert c.post(f"/api/cases/{by_staff}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200

    listed = c.get("/api/cases?scope=caller_cancelled", headers=H(c, "asha"))
    assert listed.status_code == 200, listed.text
    rows = {r["id"]: r for r in listed.json()}
    assert set(rows) == {mine, plain}  # not the one dispatch cancelled, not the open ones
    assert rows[mine]["cancelled_by_caller"] and rows[mine]["cancel_reason"] == "Pressed it by mistake"
    assert rows[plain]["cancelled_by_caller"] and rows[plain]["cancel_reason"] is None
    assert mine not in {r["id"] for r in c.get("/api/cases?scope=active", headers=H(c, "asha")).json()}  # active stays active only

    one = staff_case(c, mine)
    assert one["cancelled_by_caller"] and one["cancel_reason"] == "Pressed it by mistake"
    assert one["events"][-1]["note"] == "Cancelled by the caller in the app: Pressed it by mistake"
    assert staff_case(c, by_staff)["cancelled_by_caller"] is False and staff_case(c, by_staff)["cancel_reason"] is None

    # the app's own list is unchanged in shape and never shows another install's request
    own = c.get("/api/cases?scope=caller_cancelled", headers=h)
    assert own.status_code == 200 and all("cancel_reason" not in r for r in own.json()) and plain not in {r["id"] for r in own.json()}


def test_a_reason_code_from_the_app_is_shown_as_words_with_the_callers_note():
    c = fresh_client()
    h = install(c)
    coded = app_sos(c, h)
    assert c.post(f"/api/cases/{coded}/caller-cancel", json={"reason": "sentByMistake"}, headers=h).status_code == 200
    assert staff_case(c, coded)["cancel_reason"] == "Sent by mistake"
    h2 = install(c)
    other = app_sos(c, h2)
    assert c.post(f"/api/cases/{other}/caller-cancel", json={"reason": "other", "note": " Found   a taxi "}, headers=h2).status_code == 200
    assert staff_case(c, other)["cancel_reason"] == "Other reason: Found a taxi"
    h3 = install(c)
    long_note = app_sos(c, h3)
    assert c.post(f"/api/cases/{long_note}/caller-cancel", json={"reason": "other", "note": "x" * 201}, headers=h3).status_code == 422


def test_a_long_cancel_reason_is_refused():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/caller-cancel", json={"reason": "x" * 201}, headers=h).status_code == 422
    assert staff_case(c, cid)["status"] != "CANCELLED"


def test_caller_cannot_cancel_once_a_responder_is_on_scene():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "AMBULANCE_REQUESTED")  # the bike reached the patient before the ambulance was asked for
    r = c.post(f"/api/cases/{cid}/caller-cancel", headers=h)
    assert r.status_code == 409 and "responder" in r.json()["detail"]


def test_only_the_install_that_raised_the_case_may_act_on_it():
    c = fresh_client()
    h, other = install(c), install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.93, "lng": 77.59}, headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("p.jpg", JPEG)}, headers=other).status_code == 403
    assert c.post(f"/api/cases/{cid}/caller-cancel", headers=H(c, "asha")).status_code == 403  # staff use /transition


# ---------------------------------------------------------------- live location

def test_caller_location_reaches_the_dispatcher_until_someone_is_on_scene():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    r = c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.9301, "lng": 77.5899, "accuracy": 12}, headers=h)
    assert r.json() == {"ok": True}
    seen = staff_case(c, cid)
    assert (seen["caller_lat"], seen["caller_lng"], seen["caller_accuracy_m"]) == (12.9301, 77.5899, 12)
    assert seen["caller_located_at"]
    assert c.post(f"/api/cases/{cid}/caller-location", json={"lat": 1.0, "lng": 77.59}, headers=h).status_code == 422  # outside Bengaluru
    advance(c, cid, "BIKE_ON_SCENE")
    r = c.post(f"/api/cases/{cid}/caller-location", json={"lat": 12.95, "lng": 77.60}, headers=h)
    assert r.json() == {"ok": True, "ignored": True}
    assert staff_case(c, cid)["caller_lat"] == 12.9301


# ---------------------------------------------------------------- photos

def test_caller_photos_are_checked_capped_and_only_for_clinical_staff():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("doc.pdf", PDF)}, headers=h).status_code == 400
    for n in (1, 2, 3):
        r = c.post(f"/api/cases/{cid}/photos", files={"photo": (f"p{n}.jpg", JPEG)}, headers=h)
        assert r.status_code == 201 and r.json()["photo_count"] == n
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("p4.jpg", JPEG)}, headers=h).status_code == 409

    photos = staff_case(c, cid)["caller_photos"]
    assert len(photos) == 3 and photos[0]["mime_type"] == "image/jpeg"
    url = f"/api/cases/{cid}/photos/{photos[0]['id']}"
    got = c.get(url, headers=H(c, "asha"))
    assert got.status_code == 200 and got.content == JPEG
    assert c.get(url, headers=H(c, "auditor")).status_code == 403  # sees cases, but not health data
    assert "caller_photos" not in staff_case(c, cid, "auditor")
    assert c.get(url, headers=h).status_code == 403  # the app sends photos; it never reads them back
    assert c.get(f"/api/cases/{cid}/photos/99999", headers=H(c, "asha")).status_code == 404


# ---------------------------------------------------------------- the patient's profile photo

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def test_the_patients_profile_photo_is_copied_onto_the_sos_for_clinical_staff():
    c = fresh_client()
    h = install(c)
    P = "/api/app/v1/me/patients"
    assert c.put(f"{P}/p1", json={"name": "Demo Patient", "relation": "self"}, headers=h).status_code == 200
    assert c.put(f"{P}/p1/photo", files={"photo": ("p.jpg", JPEG)}, headers=h).status_code == 200
    r = c.post("/api/cases", json={**SOS, "patient_ref": "p1"}, headers=h)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert set(r.json()) >= {"id", "code", "status"} and "patient_photo" not in r.json()  # the app gets no clinical data back

    case = staff_case(c, cid)
    assert case["patient_photo"]["mime_type"] == "image/jpeg" and case["patient_photo"]["size_bytes"] == len(JPEG)
    url = f"/api/cases/{cid}/patient-photo"
    got = c.get(url, headers=H(c, "asha"))
    assert got.status_code == 200 and got.content == JPEG
    assert c.get(url, headers=H(c, "auditor")).status_code == 403  # sees cases, but not health data
    assert c.get(url, headers=H(c, "B-EC-1")).status_code == 403   # a responder not on this case (far away, not sent)
    assert c.get(url, headers=h).status_code == 403                 # the app never reads it back from the case

    # The bike sent to this case sees it, so the crew can recognise the patient.
    advance(c, cid, "BIKE_ASSIGNED")
    bike_id = staff_case(c, cid)["bike_id"]
    bike = next(code for code, rid in responder_ids(c).items() if rid == bike_id)
    assert c.get(url, headers=H(c, bike)).content == JPEG

    # A copy: changing or deleting the profile photo later doesn't change the case.
    c.put(f"{P}/p1/photo", files={"photo": ("p.png", PNG)}, headers=h)
    c.delete(f"{P}/p1", headers=h)
    assert c.get(url, headers=H(c, "asha")).content == JPEG


def test_an_sos_without_a_photo_or_for_an_unknown_patient_has_none():
    c = fresh_client()
    h = install(c)
    plain = app_sos(c, h)
    assert staff_case(c, plain)["patient_photo"] is None
    assert c.get(f"/api/cases/{plain}/patient-photo", headers=H(c, "asha")).status_code == 404
    other = install(c)
    c.put("/api/app/v1/me/patients/p9/photo", files={"photo": ("p.jpg", JPEG)}, headers=other)
    r = c.post("/api/cases", json={**SOS, "patient_ref": "p9", "lat": 12.99, "lng": 77.70}, headers=install(c))
    assert staff_case(c, r.json()["id"])["patient_photo"] is None  # another install's patient is never used
    assert c.post("/api/cases", json={**SOS, "patient_ref": "../x"}, headers=h).status_code == 422


# ---------------------------------------------------------------- who is coming

def test_caller_sees_the_crew_and_position_while_help_is_coming_and_only_the_code_after():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    advance(c, cid, "BIKE_EN_ROUTE")
    bike = c.get(f"/api/cases/{cid}", headers=h).json()["bike"]
    assert bike["crew_name"].startswith("Demo crew ") and bike["contact_phone"] and bike["eta_min"] is not None
    assert bike["lat"] is not None and bike["lng"] is not None

    on_scene = c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"}, headers=H(c, "asha"))
    assert on_scene.status_code == 200  # arrived: still the crew to talk to, but no position or ETA
    bike = c.get(f"/api/cases/{cid}", headers=h).json()["bike"]
    assert bike["crew_name"] and (bike["lat"], bike["lng"], bike["eta_min"]) == (None, None, None)

    c.post(f"/api/cases/{cid}/transition", json={"to": "CLOSED_NO_TRANSPORT"}, headers=H(c, "asha"))
    assert c.get(f"/api/cases/{cid}", headers=h).json()["bike"] == {"code": bike["code"], "eta_min": None}


def test_the_admin_sets_the_crew_name_and_contact_number_on_a_vehicle():
    c = fresh_client()
    admin = H(c, "admin")
    rid = next(r["id"] for r in c.get("/api/responders", headers=admin).json() if r["code"] == "B-JAY-1")
    r = c.patch(f"/api/admin/responders/{rid}", json={"crew_name": "  Demo Rider  ", "contact_phone": "9000000002"}, headers=admin)
    assert r.status_code == 200, r.text
    got = next(x for x in c.get("/api/responders", headers=admin).json() if x["id"] == rid)
    assert (got["crew_name"], got["contact_phone"]) == ("Demo Rider", "9000000002")
    assert c.patch(f"/api/admin/responders/{rid}", json={"contact_phone": "call me"}, headers=admin).status_code == 422
    assert c.patch(f"/api/admin/responders/{rid}", json={"contact_phone": None}, headers=admin).status_code == 200


# ---------------------------------------------------------------- the caller's inbox

def inbox(c: TestClient, h: dict) -> list[dict]:
    """Oldest first."""
    return c.get("/api/app/v1/notifications", headers=h).json()["data"][::-1]


def test_each_step_of_an_sos_goes_to_the_callers_inbox_without_clinical_or_hospital_detail():
    c = fresh_client()
    h, other = install(c), install(c)
    cid = app_sos(c, h)
    advance(c, cid, "CLOSED")
    got = inbox(c, h)
    assert [n["title"] for n in got] == [
        "SOS received", "Responder on the way", "Responder has arrived", "Ambulance on the way", "On the way to hospital",
        "Reached the hospital", "Emergency completed",
    ]
    assert {n["type"] for n in got} == {"sos"}
    assert [n["route"] for n in got] == [f"/tracking/{cid}"] * 6 + [f"/cases/{cid}"]
    case = staff_case(c, cid)
    codes = {r["id"]: r["code"] for r in c.get("/api/responders", headers=H(c, "admin")).json()}
    assert codes[case["bike_id"]] in got[1]["body"] and codes[case["ambulance_id"]] in got[3]["body"]
    text = " ".join(n["title"] + n["body"] for n in got)
    hospitals = [x["name"] for x in c.get("/api/hospitals", headers=H(c, "admin")).json()]
    assert hospitals and not any(name in text for name in hospitals)
    assert inbox(c, other) == []


def test_cancelled_and_merged_sos_tell_the_caller():
    c = fresh_client()
    h, other = install(c), install(c)
    cid = app_sos(c, h)
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "CANCELLED", "note": "Prank call, internal note"}, headers=H(c, "asha")).status_code == 200
    last = inbox(c, h)[-1]
    assert (last["title"], last["route"]) == ("SOS cancelled", f"/cases/{cid}") and "internal" not in last["body"]
    first, second = app_sos(c, h), app_sos(c, other)
    assert c.post(f"/api/cases/{second}/merge", json={"into_case_id": first}, headers=H(c, "asha")).status_code == 200
    assert inbox(c, other)[-1]["title"] == "SOS joined with another report"
    assert inbox(c, h)[-1]["title"] == "SOS received"  # the case it was joined to is not touched


def test_a_second_sos_joining_the_open_one_and_a_refused_step_add_no_entry():
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    assert c.post("/api/cases", json=SOS, headers=h).status_code == 200  # attached
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "AT_HOSPITAL"}, headers=H(c, "asha")).status_code >= 400
    assert [n["title"] for n in inbox(c, h)] == ["SOS received"]


def test_sos_entries_arrive_live():
    c = fresh_client()
    h = install(c)
    with c.websocket_connect(f"/ws?token={h['Authorization'].split()[1]}") as ws:
        cid = app_sos(c, h)
        advance(c, cid, "BIKE_EN_ROUTE")
        titles = []
        while len(titles) < 2:
            m = ws.receive_json()
            if m["type"] == "notification":
                titles.append(m["notification"]["title"])
    assert titles == ["SOS received", "Responder on the way"]


def test_after_delete_my_data_the_case_goes_on_but_writes_nothing_to_the_erased_inbox():
    from app.db import conn
    c = fresh_client()
    h = install(c)
    cid = app_sos(c, h)
    assert c.delete("/api/app/v1/me", headers=h).status_code == 200
    advance(c, cid, "BIKE_ON_SCENE")
    assert conn().execute("SELECT COUNT(*) FROM customer_notifications").fetchone()[0] == 0
