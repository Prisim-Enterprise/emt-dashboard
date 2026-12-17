"""Customer-app data beyond the SOS (/api/app/v1): profile, consent, erasure, records, bookings, payments,
notifications and devices. Everything goes through the HTTP API, as the app would call it."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import config
from app.db import clock_override
from helpers import H, fresh_client

P = "/api/app/v1"
IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc)  # 10:00 in India
PDF = b"%PDF-1.4\n% demo document, not a real report\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

PATIENT = {"name": "Demo Patient", "relation": "self", "gender": "male", "dateOfBirth": "1990-04-01", "bloodGroup": "B+",
           "allergies": ["Penicillin"], "conditions": [], "medicines": []}
ADDRESS = {"id": "a1", "label": "home", "addressLine": "12, 4th Cross, Demo Layout", "landmark": None, "lat": 12.97, "lng": 77.64}


def install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def upload(c, h, record_id="r1", data=PDF, name="report.pdf", **fields):
    form = {"id": record_id, "patientId": "p1", "type": "labReport", "title": "Blood test", "documentDate": "2026-12-10", **fields}
    return c.post(f"{P}/records", data=form, files={"file": (name, data, "application/octet-stream")}, headers=h)


# ---------------------------------------------------------------- access

def test_only_app_installs_may_use_customer_endpoints_and_each_sees_its_own_data():
    c = fresh_client()
    a, b = install(c), install(c)
    assert c.put(f"{P}/me/patients/p1", json=PATIENT, headers=a).status_code == 200
    assert c.get(f"{P}/me/patients", headers=b).json() == {"data": []}
    assert c.get(f"{P}/me/patients", headers=H(c, "admin")).status_code == 403  # staff have no customer data
    assert c.get(f"{P}/me/patients", headers=H(c, "asha")).status_code == 403
    r = c.get(f"{P}/me/patients", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401 and r.json()["message"]


# ---------------------------------------------------------------- profile

def test_profile_items_are_create_or_replace_and_deletes_are_idempotent():
    c = fresh_client()
    h = install(c)
    for _ in range(2):  # the phone may send the same write twice
        r = c.put(f"{P}/me/patients/p1", json=PATIENT, headers=h)
        assert r.status_code == 200 and r.json()["id"] == "p1"
    c.put(f"{P}/me/patients/p1", json={**PATIENT, "bloodGroup": "O+"}, headers=h)
    assert [p["bloodGroup"] for p in c.get(f"{P}/me/patients", headers=h).json()["data"]] == ["O+"]

    assert c.put(f"{P}/me/addresses/a1", json=ADDRESS, headers=h).status_code == 200
    assert c.get(f"{P}/me/addresses", headers=h).json()["data"][0]["addressLine"].startswith("12, 4th")
    for _ in range(2):
        assert c.delete(f"{P}/me/addresses/a1", headers=h).status_code == 200
    assert c.get(f"{P}/me/addresses", headers=h).json() == {"data": []}


def test_contacts_are_checked_and_capped_at_five():
    c = fresh_client()
    h = install(c)
    bad = c.put(f"{P}/me/emergency-contacts/c0", json={"name": "X", "phone": "12345"}, headers=h)
    assert bad.status_code == 400 and "10-digit" in bad.json()["message"]
    for i in range(5):
        assert c.put(f"{P}/me/emergency-contacts/c{i}", json={"name": f"C{i}", "phone": f"98765432{i}0"}, headers=h).status_code == 200
    assert c.put(f"{P}/me/emergency-contacts/c9", json={"name": "Six", "phone": "9876543299"}, headers=h).status_code == 409
    assert c.put(f"{P}/me/emergency-contacts/c1", json={"name": "Edited", "phone": "9876543210"}, headers=h).status_code == 200


def test_consent_is_stored_and_withdrawn():
    c = fresh_client()
    h = install(c)
    assert c.get(f"{P}/me/consent", headers=h).json() == {}
    assert c.put(f"{P}/me/consent", json={"version": "1", "acceptedAt": "2026-12-11"}, headers=h).status_code == 400  # no zone
    r = c.put(f"{P}/me/consent", json={"version": "1", "acceptedAt": "2026-12-11T10:00:00+05:30"}, headers=h)
    assert r.status_code == 200 and r.json()["acceptedAt"].startswith("2026-12-11T04:30:00")
    assert c.get(f"{P}/me/consent", headers=h).json()["version"] == "1"
    assert c.delete(f"{P}/me/consent", headers=h).status_code == 200
    assert c.get(f"{P}/me/consent", headers=h).json() == {}


def test_delete_my_data_erases_everything_and_ends_the_install():
    c = fresh_client()
    h = install(c)
    c.put(f"{P}/me/patients/p1", json=PATIENT, headers=h)
    c.put(f"{P}/me/consent", json={"version": "1", "acceptedAt": "2026-12-11T04:30:00Z"}, headers=h)
    assert upload(c, h).status_code == 200
    assert c.delete(f"{P}/me", headers=h).status_code == 200
    assert c.get(f"{P}/me/patients", headers=h).status_code == 401  # the token no longer works
    assert not any((config.UPLOAD_DIR / "records").glob("*/r1-*"))
    fresh = install(c)
    assert c.get(f"{P}/records", headers=fresh).json() == {"data": []}


# ---------------------------------------------------------------- medical records

def test_record_upload_is_create_or_return_and_the_file_comes_back():
    c = fresh_client()
    h = install(c)
    first = upload(c, h)
    assert first.status_code == 200, first.text
    rec = first.json()
    assert rec["mimeType"] == "application/pdf" and rec["sizeBytes"] == len(PDF) and rec["sharedWithDoctorsAt"] is None
    again = upload(c, h, title="A different title")  # an offline retry with the same id
    assert again.json() == rec
    assert len(c.get(f"{P}/records", headers=h).json()["data"]) == 1
    f = c.get(f"{P}/records/r1/file", headers=h)
    assert f.status_code == 200 and f.content == PDF
    assert c.get(f"{P}/records/r1/file", headers=install(c)).status_code == 404  # someone else's record


def test_record_files_are_checked_by_content():
    c = fresh_client()
    h = install(c)
    assert upload(c, h, "x1", data=b"MZ\x90\x00 not a document", name="report.pdf").status_code == 400
    assert upload(c, h, "x2", data=PNG, name="photo.png").json()["mimeType"] == "image/png"
    assert upload(c, h, "x3", type="selfie").status_code == 400
    assert upload(c, h, "x4", documentDate="11/12/2026").status_code == 400
    big = b"%PDF" + b"0" * config.MAX_RECORD_BYTES
    assert upload(c, h, "x5", data=big).status_code == 400


def test_record_edit_sharing_and_delete():
    c = fresh_client()
    h = install(c)
    upload(c, h)
    shared = c.patch(f"{P}/records/r1", json={"sharedWithDoctors": True}, headers=h).json()
    assert shared["sharedWithDoctorsAt"] is not None
    assert c.patch(f"{P}/records/r1", json={"sharedWithDoctors": False}, headers=h).json()["sharedWithDoctorsAt"] is None
    edit = {"patientId": "p2", "type": "prescription", "title": "Renamed", "documentDate": "2026-12-01", "notes": None}
    out = c.patch(f"{P}/records/r1", json=edit, headers=h).json()
    assert (out["patientId"], out["type"], out["title"], out["documentDate"]) == ("p2", "prescription", "Renamed", "2026-12-01")
    for _ in range(2):  # already gone still succeeds
        assert c.delete(f"{P}/records/r1", headers=h).status_code == 200
    assert c.get(f"{P}/records/r1/file", headers=h).status_code == 404


# ---------------------------------------------------------------- patient photos

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def test_patient_photo_is_create_or_replace_checked_and_private_to_the_install():
    c = fresh_client()
    h = install(c)
    url = f"{P}/me/patients/p1/photo"
    assert c.get(url, headers=h).status_code == 404
    assert c.put(url, files={"photo": ("p.jpg", JPEG)}, headers=h).status_code == 200
    assert c.get(url, headers=h).content == JPEG
    assert c.put(url, files={"photo": ("p.png", PNG)}, headers=h).status_code == 200  # replace
    got = c.get(url, headers=h)
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    assert c.put(url, files={"photo": ("doc.pdf", PDF)}, headers=h).status_code == 400
    assert c.put(url, files={"photo": ("big.jpg", JPEG + b"\x00" * (1024 * 1024))}, headers=h).status_code == 400
    assert c.put(f"{P}/me/patients/bad%20id/photo", files={"photo": ("p.jpg", JPEG)}, headers=h).status_code == 400
    assert c.get(url, headers=install(c)).status_code == 404  # another install's patient p1 is someone else
    assert c.get(url, headers=H(c, "admin")).status_code == 403  # staff never read it here
    assert c.delete(url, headers=h).status_code == 200 and c.delete(url, headers=h).status_code == 200
    assert c.get(url, headers=h).status_code == 404


def test_deleting_a_patient_or_the_account_removes_the_photo():
    c = fresh_client()
    h = install(c)
    for pid in ("gone-1", "kept-2"):
        c.put(f"{P}/me/patients/{pid}", json={**PATIENT, "name": f"Demo {pid}"}, headers=h)
        c.put(f"{P}/me/patients/{pid}/photo", files={"photo": ("p.jpg", JPEG)}, headers=h)
    c.delete(f"{P}/me/patients/gone-1", headers=h)
    assert c.get(f"{P}/me/patients/gone-1/photo", headers=h).status_code == 404
    assert c.get(f"{P}/me/patients/kept-2/photo", headers=h).status_code == 200
    folder = config.UPLOAD_DIR / "patients"
    assert not any(folder.rglob("gone-1.img")) and any(folder.rglob("kept-2.img"))
    assert c.delete(f"{P}/me", headers=h).status_code == 200
    assert not any(folder.rglob("kept-2.img"))  # "Delete my data" removes the files too


# ---------------------------------------------------------------- bookings

def _slot(c, h, option="generalPhysician", day="2026-12-16"):
    r = c.get(f"{P}/bookings/slots", params={"option": option, "date": day}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _book(c, h, slot, mode="payLater"):
    body = {"option": "generalPhysician", "patientId": "p1", "patientName": "Demo Patient", "address": ADDRESS,
            "slot": slot, "paymentMode": mode, "notes": None}
    return c.post(f"{P}/bookings", json=body, headers=h)


def test_slots_follow_india_time_and_the_lead_time():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        today = _slot(c, h, day="2026-12-15")
        tomorrow = _slot(c, h)
        assert _slot(c, h, day="2026-12-30") == []  # more than a week ahead
        assert c.get(f"{P}/bookings/slots", params={"option": "spaDay", "date": "2026-12-16"}, headers=h).status_code == 400
    starts = [datetime.fromisoformat(s["start"]).astimezone(IST).hour for s in tomorrow]
    assert starts == [8, 10, 12, 14, 16, 18]
    assert datetime.fromisoformat(today[0]["start"]).astimezone(IST).hour == 12  # 10:00 now + 1 h lead, 2 h windows
    assert tomorrow[0]["start"] == "2026-12-16T02:30:00.000+00:00"  # 08:00 IST, sent in UTC


def test_booking_price_comes_from_the_server_and_slots_are_checked():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        slot = _slot(c, h)[0]
        r = _book(c, h, slot)
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["priceInr"] == config.SERVICE_CATALOG["generalPhysician"][1]
        assert b["status"] == "confirmed" and b["paymentStatus"] == "pending" and b["reference"].startswith("EMT-BK-")
        off_grid = {"start": "2026-12-16T03:00:00Z", "end": "2026-12-16T05:00:00Z"}
        assert _book(c, h, off_grid).status_code == 409
        assert _book(c, h, {"start": "2026-12-16T08:00:00", "end": "2026-12-16T10:00:00"}).status_code == 400  # no zone
        assert [x["id"] for x in c.get(f"{P}/bookings", headers=h).json()["data"]] == [b["id"]]
        assert c.get(f"{P}/bookings", headers=install(c)).json() == {"data": []}
    with clock_override(NOW + timedelta(days=3)):
        assert c.get(f"{P}/bookings", headers=h).json()["data"][0]["status"] == "completed"


def test_services_list_every_service_with_its_price_in_display_order():
    c = fresh_client()
    data = c.get(f"{P}/services", headers=install(c)).json()["data"]
    assert [s["option"] for s in data] == list(config.SERVICE_CATALOG)
    gp = data[0]
    assert gp == {"option": "generalPhysician", "category": "doctorVisit", "priceInr": config.SERVICE_CATALOG["generalPhysician"][1],
                  "priceUnit": "visit", "durationMinutes": 45, "active": True, "updatedAt": None}
    freezer = next(s for s in data if s["option"] == "freezerBox")
    assert freezer["priceUnit"] == "day" and freezer["durationMinutes"] == 1440


def test_staff_price_change_applies_to_new_bookings_only_and_is_audited():
    c = fresh_client()
    h = install(c)
    ops = H(c, "vikram")
    with clock_override(NOW):
        slots = _slot(c, h)
        old = _book(c, h, slots[0]).json()
        r = c.put("/api/services/generalPhysician", json={"priceInr": 899}, headers=ops)
        assert r.status_code == 200 and r.json()["priceInr"] == 899, r.text
        assert c.get(f"{P}/services", headers=h).json()["data"][0]["priceInr"] == 899
        new = _book(c, h, slots[1]).json()
        assert new["priceInr"] == 899
        assert next(b for b in c.get(f"{P}/bookings", headers=h).json()["data"] if b["id"] == old["id"])["priceInr"] == 799
        moved = c.patch(f"{P}/bookings/{old['id']}", json={"slot": slots[2]}, headers=h).json()
        assert moved["priceInr"] == 799  # rescheduling keeps the price it was booked at
    assert c.put("/api/services/generalPhysician", json={"priceInr": 0}, headers=ops).status_code == 422
    assert c.put("/api/services/spaDay", json={"priceInr": 100}, headers=ops).status_code == 404
    assert c.put("/api/services/generalPhysician", json={}, headers=ops).status_code == 422
    audit = c.get("/api/admin/audit", params={"entity": "service"}, headers=H(c, "admin")).json()
    assert len(audit) == 1 and audit[0]["entity_id"] == "generalPhysician" and "vikram" in audit[0]["actor"]


def test_a_changed_price_is_refused_when_the_app_showed_the_old_one():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        slot = _slot(c, h)[0]
        c.put("/api/services/generalPhysician", json={"priceInr": 899}, headers=H(c, "admin"))
        body = {"option": "generalPhysician", "patientId": "p1", "patientName": "Demo Patient", "address": ADDRESS,
                "slot": slot, "paymentMode": "payLater", "notes": None}
        stale = c.post(f"{P}/bookings", json={**body, "expectedPriceInr": 799}, headers=h)
        assert stale.status_code == 409 and "899" in stale.json()["detail"]
        assert c.get(f"{P}/bookings", headers=h).json() == {"data": []}
        ok = c.post(f"{P}/bookings", json={**body, "expectedPriceInr": 899}, headers=h)
        assert ok.status_code == 200 and ok.json()["priceInr"] == 899


def test_a_paused_service_has_no_slots_and_cannot_be_booked_but_existing_bookings_stay():
    c = fresh_client()
    h = install(c)
    admin = H(c, "admin")
    with clock_override(NOW):
        slots = _slot(c, h)
        b = _book(c, h, slots[0]).json()
        assert c.put("/api/services/generalPhysician", json={"active": False}, headers=admin).json()["active"] is False
        assert next(s for s in c.get(f"{P}/services", headers=h).json()["data"] if s["option"] == "generalPhysician")["active"] is False
        assert _slot(c, h) == []
        assert _book(c, h, slots[1]).status_code == 409
        assert c.patch(f"{P}/bookings/{b['id']}", json={"slot": slots[2]}, headers=h).status_code == 200
        assert c.get(f"{P}/bookings", headers=h).json()["data"][0]["status"] == "confirmed"
        c.put("/api/services/generalPhysician", json={"active": True}, headers=admin)
        assert _slot(c, h) == slots


def test_reschedule_and_cancel_follow_the_two_hour_rule():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        slots = _slot(c, h)
        b = _book(c, h, slots[0]).json()
        moved = c.patch(f"{P}/bookings/{b['id']}", json={"slot": slots[2]}, headers=h)
        assert moved.status_code == 200 and moved.json()["slot"]["start"] == slots[2]["start"]
    with clock_override(datetime.fromisoformat(slots[2]["start"]) - timedelta(minutes=90)):
        r = c.post(f"{P}/bookings/{b['id']}/cancel", headers=h)
        assert r.status_code == 409 and "call support" in r.json()["message"]
    with clock_override(NOW):
        cancelled = c.post(f"{P}/bookings/{b['id']}/cancel", headers=h).json()
        assert cancelled["status"] == "cancelled" and cancelled["cancelledAt"]
        assert c.post(f"{P}/bookings/{b['id']}/cancel", headers=h).json()["status"] == "cancelled"  # repeat is fine


def test_test_payment_then_cancel_starts_a_refund():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = _book(c, h, _slot(c, h)[0], mode="payNow").json()
        order = c.post(f"{P}/bookings/{b['id']}/payment/order", headers=h).json()
        assert order["orderId"].startswith("mock_") and order["amountPaise"] == b["priceInr"] * 100
        wrong = {"razorpay_payment_id": "pay_1", "razorpay_order_id": "mock_order_other"}
        assert c.post(f"{P}/bookings/{b['id']}/payment/verify", json=wrong, headers=h).status_code == 400
        ok = {"razorpay_payment_id": "pay_1", "razorpay_order_id": order["orderId"], "method": "upi"}
        paid = c.post(f"{P}/bookings/{b['id']}/payment/verify", json=ok, headers=h).json()
        assert paid["paymentStatus"] == "paid" and paid["payment"]["receiptNumber"].startswith("EMT-RC-")
        assert c.post(f"{P}/bookings/{b['id']}/payment/order", headers=h).status_code == 409  # already paid
        refund = c.post(f"{P}/bookings/{b['id']}/cancel", headers=h).json()
        assert refund["paymentStatus"] == "refundInitiated" and refund["payment"]["refundId"]
    with clock_override(NOW + timedelta(days=config.REFUND_SETTLE_DAYS)):
        assert c.get(f"{P}/bookings", headers=h).json()["data"][0]["paymentStatus"] == "refunded"


# ---------------------------------------------------------------- notifications and devices

def test_booking_events_reach_the_inbox_and_can_be_read():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = _book(c, h, _slot(c, h)[0]).json()
        c.post(f"{P}/bookings/{b['id']}/cancel", headers=h)
    inbox = c.get(f"{P}/notifications", headers=h).json()["data"]
    assert [n["title"] for n in inbox] == ["Booking cancelled", "Booking confirmed"]
    assert inbox[0]["route"] == f"/booking/{b['id']}" and not inbox[0]["read"]
    assert c.post(f"{P}/notifications/{inbox[1]['id']}/read", headers=h).status_code == 200
    assert [n["read"] for n in c.get(f"{P}/notifications", headers=h).json()["data"]] == [False, True]
    assert c.post(f"{P}/notifications/read-all", headers=h).status_code == 200
    assert all(n["read"] for n in c.get(f"{P}/notifications", headers=h).json()["data"])
    assert c.post(f"{P}/notifications/{inbox[0]['id']}/read", headers=install(c)).status_code == 404


def test_push_devices_register_and_unregister():
    c = fresh_client()
    h = install(c)
    body = {"token": "fcm-demo-token-123", "platform": "android", "appEnv": "dev"}
    assert c.post(f"{P}/me/devices", json=body, headers=h).status_code == 200
    assert c.post(f"{P}/me/devices", json=body, headers=h).status_code == 200  # upsert
    assert c.delete(f"{P}/me/devices/fcm-demo-token-123", headers=h).status_code == 200
