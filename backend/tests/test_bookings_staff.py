"""The staff side of customer bookings: list, assign, mark paid at the visit, cancel. Through the HTTP API."""

import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import config
from app.db import clock_override
from helpers import H, fresh_client, token

P = "/api/app/v1"
NOW = datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc)  # 10:00 in India
ADDRESS = {"id": "a1", "label": "home", "addressLine": "12, 4th Cross, Demo Layout", "lat": 12.97, "lng": 77.64}


def install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def book(c: TestClient, h: dict, mode: str = "payLater", slot_index: int = 0, day: str = "2026-12-16") -> dict:
    slot = c.get(f"{P}/bookings/slots", params={"option": "injection", "date": day}, headers=h).json()["data"][slot_index]
    body = {"option": "injection", "patientId": "p1", "patientName": "Demo Patient", "address": ADDRESS, "slot": slot,
            "paymentMode": mode, "notes": "Ring twice", "contactPhone": "+91 90000 00003"}
    r = c.post(f"{P}/bookings", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def inbox(c: TestClient, h: dict) -> list[str]:
    return [n["title"] for n in c.get(f"{P}/notifications", headers=h).json()["data"]]


def test_staff_see_upcoming_bookings_with_the_customer_number_and_history():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
        listed = c.get("/api/bookings").json()
        assert [x["id"] for x in listed] == [b["id"]]
        row = listed[0]
        assert (row["contactPhone"], row["kind"], row["patientName"], row["notes"]) == ("9000000003", "nurseVisit", "Demo Patient", "Ring twice")
        assert c.get("/api/bookings", params={"day": "2026-12-16"}).json()[0]["id"] == b["id"]
        assert c.get("/api/bookings", params={"day": "2026-12-17"}).json() == []
        detail = c.get(f"/api/bookings/{b['id']}").json()
        assert [e["action"] for e in detail["events"]] == ["CREATED"] and detail["events"][0]["actor"].startswith("user-app:")
    with clock_override(NOW + timedelta(days=3)):  # over: no longer upcoming, still in "all"
        assert c.get("/api/bookings").json() == []
        assert c.get("/api/bookings", params={"scope": "all"}).json()[0]["status"] == "completed"


def test_assigning_staff_tells_the_customer_and_shows_in_the_app():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
        r = c.post(f"/api/bookings/{b['id']}/assign", json={"name": "Demo Nurse", "phone": "9000000004"})
        assert r.status_code == 200, r.text
        assert (r.json()["assignedTo"], r.json()["assignedPhone"]) == ("Demo Nurse", "9000000004")
        assert c.get(f"{P}/bookings", headers=h).json()["data"][0]["assignedTo"] == "Demo Nurse"
        assert inbox(c, h)[0] == "Staff assigned"
        c.post(f"/api/bookings/{b['id']}/assign", json={"name": "Another Nurse"})
        assert inbox(c, h)[0] == "Staff changed"
        events = c.get(f"/api/bookings/{b['id']}").json()["events"]
        assert [e["action"] for e in events] == ["CREATED", "ASSIGNED", "ASSIGNED"] and events[1]["actor"] == "dispatcher:asha"


def test_cash_collected_at_the_visit_is_marked_paid_once_and_a_cancel_says_refund_by_hand():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
        assert c.post(f"/api/bookings/{b['id']}/mark-paid", json={"method": "cheque"}).status_code == 422
        r = c.post(f"/api/bookings/{b['id']}/mark-paid", json={"method": "cash"})
        assert r.status_code == 200 and r.json()["paymentStatus"] == "paid"
        assert c.get(f"{P}/bookings", headers=h).json()["data"][0]["payment"]["method"] == "cash"
        assert c.post(f"/api/bookings/{b['id']}/mark-paid", json={"method": "upi"}).status_code == 409
        out = c.post(f"/api/bookings/{b['id']}/cancel", json={"reason": "Nurse unwell, we will call to rebook"}).json()
        assert out["status"] == "cancelled" and out["paymentStatus"] == "paid"  # cash is refunded by hand, not online
        assert [e["action"] for e in out["events"]][-2:] == ["CANCELLED", "REFUND_BY_HAND"]
        assert "Nurse unwell" in c.get(f"{P}/notifications", headers=h).json()["data"][0]["body"]


def test_staff_cancel_of_an_online_payment_starts_the_refund_and_ignores_the_two_hour_rule():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h, mode="payNow")
        order = c.post(f"{P}/bookings/{b['id']}/payment/order", headers=h).json()
        c.post(f"{P}/bookings/{b['id']}/payment/verify", json={"razorpay_payment_id": "pay_1", "razorpay_order_id": order["orderId"]}, headers=h)
    start = datetime.fromisoformat(b["slot"]["start"])
    with clock_override(start - timedelta(minutes=30)):  # too late for the customer, not for staff
        assert c.post(f"{P}/bookings/{b['id']}/cancel", headers=h).status_code == 409
        assert c.post(f"/api/bookings/{b['id']}/cancel", json={"reason": " "}).status_code == 400
        out = c.post(f"/api/bookings/{b['id']}/cancel", json={"reason": "No ambulance free"}).json()
        assert out["paymentStatus"] == "refundInitiated" and [e["action"] for e in out["events"]][-1] == "REFUND_STARTED"
        assert c.post(f"/api/bookings/{b['id']}/assign", json={"name": "X"}).status_code == 409


def test_only_dispatch_operations_and_admin_handle_bookings():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
    for user in ("asha", "vikram", "admin"):
        assert c.get("/api/bookings", headers=H(c, user)).status_code == 200
    for user in ("dr.rao", "auditor", "B-EC-1", "hosp-7"):
        assert c.get("/api/bookings", headers=H(c, user)).status_code == 403
        assert c.post(f"/api/bookings/{b['id']}/assign", json={"name": "X"}, headers=H(c, user)).status_code == 403
    assert c.get("/api/bookings", headers=h).status_code == 403  # the app has its own /api/app/v1/bookings
    assert c.get("/api/bookings/nope").status_code == 404


def test_open_dashboards_hear_about_booking_changes_and_the_app_does_not():
    c = fresh_client()
    h = install(c)
    app_token = h["Authorization"].split()[1]
    with c.websocket_connect(f"/ws?token={token(c, 'asha')}") as staff, c.websocket_connect(f"/ws?token={app_token}") as app_ws:
        with clock_override(NOW):
            b = book(c, h)
        while True:
            msg = json.loads(staff.receive_text())
            if msg["type"] == "booking":
                break
        assert msg == {"type": "booking", "id": b["id"]}
        # the app's feed carries its own cases only: cancel a case of its own and the first thing it hears is that case
        sos = c.post("/api/cases", json={"lat": 12.926, "lng": 77.585, "source": "APP"}, headers=h).json()
        c.post(f"/api/cases/{sos['id']}/caller-cancel", headers=h)
        first = json.loads(app_ws.receive_text())
        assert first["type"] == "case"
