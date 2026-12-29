"""Decided 28 Dec 2026: no vehicle, bike or ambulance, sees the caller's photos of the scene or the injury; and the
responder's assessment is four fields (condition, first aid, treatment, notes) instead of one text."""

import pytest

from app import realtime
from helpers import H, fresh_client
from test_caller_sos import JPEG, advance, app_sos, install


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def with_photo(c, state="AMBULANCE_EN_ROUTE") -> dict:
    """A case from the customer app with one photo, driven by dispatch to `state`, as dispatch sees it."""
    app = install(c)
    cid = app_sos(c, app)
    assert c.post(f"/api/cases/{cid}/photos", files={"photo": ("p.jpg", JPEG)}, headers=app).status_code == 201
    advance(c, cid, state)
    return c.get(f"/api/cases/{cid}", headers=H(c, "asha")).json()


# ---------------------------------------------------------------- photos


def test_no_vehicle_sees_or_opens_the_callers_photos(c):
    case = with_photo(c)
    [photo] = case["caller_photos"]
    url = f"/api/cases/{case['id']}/photos/{photo['id']}"
    for vehicle in (case["bike_code"], case["ambulance_code"]):
        h = H(c, vehicle)
        assert c.get(f"/api/cases/{case['id']}", headers=h).json()["caller_photos"] == [], vehicle
        assert all(x.get("caller_photos", []) == [] for x in c.get("/api/cases", headers=h).json()), vehicle
        assert c.get(url, headers=h).status_code == 403, vehicle
    assert c.get(url, headers=H(c, "asha")).status_code == 200, "dispatch still opens them"


def test_the_live_feed_sends_vehicles_no_photos(c):
    case = with_photo(c)
    sent = dict(realtime.plan({"type": "case", "case": case}))
    for rid in (case["bike_id"], case["ambulance_id"]):
        assert sent[realtime.responder_topic(rid)]["case"]["caller_photos"] == []
    assert len(sent[realtime.staff_topic("DISPATCH")]["case"]["caller_photos"]) == 1


def test_the_rider_still_sees_who_the_patient_is(c):
    case = with_photo(c)
    seen = c.get(f"/api/cases/{case['id']}", headers=H(c, case["bike_code"])).json()
    assert seen["caller_phone"] == case["caller_phone"], "only the photos are taken away from the bike"


# ---------------------------------------------------------------- the assessment in four fields


def clinical(c, case, body, who=None):
    return c.post(f"/api/cases/{case['id']}/clinical", json=body, headers=H(c, who or case["bike_code"]))


def test_each_part_of_the_assessment_is_its_own_field_and_the_note_is_built_from_them(c):
    case = with_photo(c, "BIKE_ON_SCENE")
    r = clinical(c, case, {"care_condition": "Conscious, chest pain", "care_treatment": "Aspirin 300 mg"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["care_condition"], got["care_first_aid"], got["care_treatment"], got["care_notes"]) == ("Conscious, chest pain", None, "Aspirin 300 mg", None)
    assert got["assessment_note"] == "Condition: Conscious, chest pain\nTreatment: Aspirin 300 mg"

    # Only the fields sent change; an emptied field drops out of the note.
    got = clinical(c, case, {"care_first_aid": "Recovery position", "care_condition": " "}).json()
    assert (got["care_condition"], got["care_first_aid"], got["care_treatment"]) == (None, "Recovery position", "Aspirin 300 mg")
    assert got["assessment_note"] == "First aid: Recovery position\nTreatment: Aspirin 300 mg"
    notes = [e["note"] for e in got["events"] if e["kind"] == "CLINICAL"]
    assert notes[-1] == "Assessment updated: condition, first aid" and "Aspirin" not in " ".join(notes), "the text stays off the timeline"


def test_each_field_takes_1000_characters(c):
    case = with_photo(c, "BIKE_ON_SCENE")
    long = "x" * 1000
    got = clinical(c, case, {"care_condition": long, "care_treatment": long}).json()
    assert len(got["care_treatment"]) == 1000 and len(got["assessment_note"]) > 2000
    assert clinical(c, case, {"care_notes": "x" * 1001}).status_code == 422


def test_one_free_note_still_works_and_clears_the_fields(c):
    case = with_photo(c, "BIKE_ON_SCENE")
    clinical(c, case, {"care_condition": "Breathing"})
    got = clinical(c, case, {"assessment_note": "Written as one text"}).json()
    assert (got["assessment_note"], got["care_condition"]) == ("Written as one text", None)
    assert clinical(c, case, {"assessment_note": "x", "care_notes": "y"}).status_code == 400


def test_the_fields_are_health_data(c):
    case = with_photo(c, "BIKE_ON_SCENE")
    clinical(c, case, {"care_treatment": "Aspirin 300 mg"})
    seen = c.get(f"/api/cases/{case['id']}", headers=H(c, "auditor")).json()
    assert seen.get("care_treatment") is None and seen.get("assessment_note") is None
    assert c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()["care_treatment"] == "Aspirin 300 mg"
