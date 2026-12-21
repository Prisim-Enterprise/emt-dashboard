"""Attendance: person details first, check-in and check-out with photo and position, review, and the weekly summary."""

from datetime import datetime, timedelta, timezone

import pytest

from app import auth, config
from app.attendance import today
from app.db import conn
from helpers import DETAILS, H, fresh_client, responder_ids

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PHONE = "98450 66666"
NEAR = {"lat": 12.9250, "lng": 77.5938}  # Jayanagar
FAR = {"lat": 13.3409, "lng": 74.7421}   # another city, outside the service area


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def add(c, vehicle="B-JAY-1", phone=PHONE, name="Demo Rider", **extra):
    body = {"name": name, "phone": phone, "responder_id": responder_ids(c)[vehicle], **extra}
    r = c.post("/api/admin/riders", json=body, headers=H(c, "admin"))
    assert r.status_code == 201, r.text
    return r.json()


def sign_in(c, phone=PHONE):
    auth.reset_code_throttle()
    code = c.post("/api/auth/otp/request", json={"phone": phone}, headers={"Authorization": ""}).json()["dev_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}, headers={"Authorization": ""})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def mark(c, h, which="check-in", photo=JPEG, **position):
    return c.post(f"/api/me/attendance/{which}", files={"photo": ("me.jpg", photo)}, data=position, headers=h)


def shift_back(hours):
    """Move the open check-in into the past."""
    at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE attendance SET in_at = ? WHERE out_at IS NULL AND missed_check_out = 0", (at,))


# ---------------------------------------------------------------- person details

def test_nobody_works_before_their_details_are_entered(c):
    rider = add(c)
    assert rider["missing_details"] == ["ID proof", "driving licence"] and "cannot check in" in rider["warnings"][0]
    h = sign_in(c)
    assert c.get("/api/me/attendance", headers=h).json()["missing_details"] == ["ID proof", "driving licence"]
    r = mark(c, h, **NEAR)
    assert r.status_code == 409 and r.json()["code"] == "DETAILS_MISSING"
    online = lambda: c.post(f"/api/responders/{rider['responder_id']}/status", json={"status": "AVAILABLE"}, headers=h)  # noqa: E731
    assert online().status_code == 409 and online().json()["code"] == "DETAILS_MISSING"

    url, admin = f"/api/admin/riders/{rider['id']}", H(c, "admin")
    expired = c.patch(url, json={**DETAILS, "licence_expiry": "2020-01-01"}, headers=admin).json()
    assert expired["missing_details"] == ["driving licence (expired)"]
    assert mark(c, h, **NEAR).status_code == 409
    saved = c.patch(url, json=DETAILS, headers=admin).json()
    assert saved["missing_details"] == [] and saved["warnings"] == [] and saved["licence_no"] == "KA0120110012345"
    assert online().status_code == 200
    assert mark(c, h, **NEAR).status_code == 201


def test_a_paramedic_needs_no_driving_licence(c):
    medic = add(c, "AMB-02", crew_role="PARAMEDIC", id_type="PAN", id_number="abcde1234f")
    assert medic["missing_details"] == [] and medic["id_number"] == "ABCDE1234F"
    assert mark(c, sign_in(c), **NEAR).status_code == 201


@pytest.mark.parametrize("bad", [
    {"id_type": "AADHAAR", "id_number": "123412341234"},  # a whole Aadhaar number is never stored
    {"id_type": "PAN", "id_number": "12345"}, {"id_type": "PAN"}, {"id_number": "1234"},
    {"licence_no": "KA0120110012345"}, {"licence_no": "x", "licence_expiry": "2099-01-01"},
])
def test_wrong_details_are_refused(c, bad):
    rider = add(c)
    assert c.patch(f"/api/admin/riders/{rider['id']}", json=bad, headers=H(c, "admin")).status_code == 400


def test_identity_numbers_are_masked_in_the_audit_log(c):
    rider = add(c, **{**DETAILS, "id_type": "PAN", "id_number": "ABCDE1234F"})
    c.patch(f"/api/admin/riders/{rider['id']}", json={"licence_no": "KA0599999999999"}, headers=H(c, "admin"))
    log = c.get("/api/admin/audit?entity=rider", headers=H(c, "auditor")).text + c.get("/api/audit-log", headers=H(c, "auditor")).text
    assert "ABCDE1234F" not in log and "KA0120110012345" not in log and "KA0599999999999" not in log
    assert "234F" in log


# ---------------------------------------------------------------- check-in and check-out

def test_a_day_with_photo_and_position(c):
    rider = add(c, **DETAILS)
    h = sign_in(c)
    assert c.get("/api/me/attendance", headers=h).json()["open"] is None
    first = mark(c, h, **NEAR, accuracy_m=12)
    assert first.status_code == 201, first.text
    rec = first.json()
    assert rec["open"] and rec["day"] == today().isoformat() and rec["flags"] == [] and rec["check_in"]["distance_km"] < 5
    again = mark(c, h, **NEAR)  # the first answer was lost
    assert again.status_code == 200 and again.json()["id"] == rec["id"]

    shift_back(8)
    out = mark(c, h, "check-out", **NEAR)
    assert out.status_code == 200 and out.json()["hours"] == pytest.approx(8, abs=0.02) and not out.json()["open"]
    assert mark(c, h, "check-out", **NEAR).json()["code"] == "NOT_CHECKED_IN"

    day = c.get("/api/attendance", headers=H(c, "vikram")).json()
    assert [(r["name"], r["responder_code"], r["operator"]) for r in day] == [("Demo Rider", "B-JAY-1", "OWN")]
    for side in ("in", "out"):
        url = f"/api/attendance/{rec['id']}/photo/{side}"
        got = c.get(url, headers=H(c, "vikram"))
        assert got.status_code == 200 and got.content == JPEG and got.headers["content-type"] == "image/jpeg"
        assert c.get(url, headers=h).status_code == 403 and c.get(url, headers=H(c, "asha")).status_code == 403
    week = c.get("/api/attendance/week", headers=H(c, "vikram")).json()
    me = next(p for p in week["people"] if p["rider_id"] == rider["id"])
    assert me["days_present"] == 1 and me["hours"] == pytest.approx(8, abs=0.02) and me["to_review"] == 0
    assert datetime.fromisoformat(week["from"]).weekday() == 0 and len(week["days"]) == 7


def test_far_or_unknown_positions_are_accepted_and_flagged(c):
    add(c, **DETAILS)
    h = sign_in(c)
    assert mark(c, h, **FAR).json()["flags"] == ["FAR_IN"]
    out = mark(c, h, "check-out").json()
    assert out["flags"] == ["FAR_IN", "NO_LOCATION_OUT"] and out["needs_review"]


def test_bad_photos_and_half_positions_are_refused(c):
    add(c, **DETAILS)
    h = sign_in(c)
    assert mark(c, h, photo=b"%PDF-1.4", **NEAR).status_code == 400
    assert mark(c, h, photo=b"", **NEAR).status_code == 400
    assert mark(c, h, photo=JPEG + b"\x00" * (5 * 1024 * 1024), **NEAR).status_code == 400
    assert mark(c, h, lat=12.9).status_code == 422
    assert mark(c, h, lat="nan", lng=77.5).status_code == 422
    assert c.post("/api/me/attendance/check-in", headers=h).status_code == 422
    assert c.get("/api/attendance", headers=H(c, "admin")).json() == []
    assert not [f for f in (config.UPLOAD_DIR / "attendance").glob("*") if f.read_bytes()[:4] == b"%PDF"]


def test_a_vehicle_password_is_not_a_person(c):
    h = H(c, "B-JAY-1")
    assert c.get("/api/me/attendance", headers=h).json()["code"] == "NOT_A_PERSON"
    assert mark(c, h, **NEAR).json()["code"] == "NOT_A_PERSON" and mark(c, h, "check-out").status_code == 409


def test_a_forgotten_check_out_is_flagged_and_does_not_block_the_next_day(c):
    add(c, **DETAILS)
    h = sign_in(c)
    old = mark(c, h, **NEAR).json()
    shift_back(config.ATTENDANCE_MAX_HOURS + 1)
    assert c.get("/api/me/attendance", headers=h).json()["open"] is None
    assert mark(c, h, "check-out", **NEAR).status_code == 409
    new = mark(c, h, **NEAR)
    assert new.status_code == 201 and new.json()["id"] != old["id"]
    rows = {r["id"]: r for r in c.get("/api/attendance", headers=H(c, "admin")).json()}
    assert rows[old["id"]]["flags"] == ["NO_CHECK_OUT"] and rows[old["id"]]["hours"] is None and not rows[old["id"]]["open"]


# ---------------------------------------------------------------- review and week

def test_a_rejected_record_does_not_count_and_the_person_sees_why(c):
    rider = add(c, **DETAILS)
    h = sign_in(c)
    rec = mark(c, h, **FAR).json()
    url = f"/api/attendance/{rec['id']}/review"
    row = lambda: next(p for p in c.get("/api/attendance/week", headers=H(c, "admin")).json()["people"] if p["rider_id"] == rider["id"])  # noqa: E731
    assert row()["days_present"] == 1 and row()["to_review"] == 1
    assert c.post(url, json={"decision": "REJECTED"}, headers=H(c, "vikram")).status_code == 400
    assert c.post(url, json={"decision": "APPROVED"}, headers=H(c, "asha")).status_code == 403
    assert c.post(url, json={"decision": "REJECTED", "note": "Not in Bengaluru"}, headers=H(c, "vikram")).json()["reviewed_by"] == "operations:vikram"
    assert row()["days_present"] == 0 and row()["to_review"] == 0 and row()["rejected"] == 1
    mine = c.get("/api/me/attendance", headers=h).json()["recent"][0]
    assert mine["review"] == "REJECTED" and mine["review_note"] == "Not in Bengaluru" and "reviewed_by" not in mine
    assert c.post(url, json={"decision": "APPROVED"}, headers=H(c, "vikram")).status_code == 200
    assert row()["days_present"] == 1
    audit = c.get("/api/admin/audit?entity=attendance", headers=H(c, "auditor")).json()
    assert [a["after"]["review"] for a in audit] == ["APPROVED", "REJECTED"]


def test_the_week_is_monday_to_sunday_and_lists_people_who_never_came(c):
    add(c, **DETAILS)
    w = c.get("/api/attendance/week?day=2026-12-20", headers=H(c, "admin")).json()  # a Sunday
    assert (w["from"], w["to"]) == ("2026-12-14", "2026-12-20")
    assert [(p["name"], p["days_present"]) for p in w["people"]] == [("Demo Rider", 0)]
    assert c.get("/api/attendance?day=tomorrow", headers=H(c, "admin")).status_code == 400
