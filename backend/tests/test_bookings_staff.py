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


def test_a_cancelled_booking_stays_on_the_board_marked_cancelled():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        kept, gone = book(c, h), book(c, h, slot_index=1)
        assert c.post(f"/api/bookings/{gone['id']}/cancel", json={"reason": "Demo: customer asked"}).status_code == 200
        current = {x["id"]: x["status"] for x in c.get("/api/bookings", params={"scope": "current"}).json()}
        assert current == {kept["id"]: "confirmed", gone["id"]: "cancelled"}
        assert [x["id"] for x in c.get("/api/bookings").json()] == [kept["id"]]  # reminders still only use what is going ahead
    with clock_override(NOW + timedelta(days=3)):  # once its time has passed it is history, found under "all"
        assert c.get("/api/bookings", params={"scope": "current"}).json() == []


def test_the_calendar_asks_for_one_month_in_india_time():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW + timedelta(days=15)):  # 30 December: the two days either side of the month's end can be booked
        dec = book(c, h, day="2026-12-31")
        jan = book(c, h, day="2027-01-01")
        month = lambda m: [x["id"] for x in c.get("/api/bookings", params={"scope": "all", "month": m}).json()]
        assert month("2026-12") == [dec["id"]] and month("2027-01") == [jan["id"]] and month("2026-11") == []
        assert c.get("/api/bookings", params={"month": "2026-13"}).status_code == 400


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


def test_staff_see_why_the_customer_cancelled_and_who_cancelled():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        coded, other, silent, by_staff = (book(c, h, slot_index=i) for i in range(4))
        assert c.post(f"{P}/bookings/{coded['id']}/cancel", json={"reason": "wrongDetails"}, headers=h).status_code == 200
        r = c.post(f"{P}/bookings/{other['id']}/cancel", json={"reason": "other", "note": "  Relatives   are visiting "}, headers=h)
        assert r.status_code == 200 and "cancelReason" not in r.json()  # the customer's own view is unchanged
        assert c.post(f"{P}/bookings/{silent['id']}/cancel", headers=h).status_code == 200  # an older app sends no body
        assert c.post(f"/api/bookings/{by_staff['id']}/cancel", json={"reason": "Nurse unwell"}).status_code == 200

        rows = {b["id"]: b for b in c.get("/api/bookings", params={"scope": "current"}).json()}
        assert (rows[coded["id"]]["cancelledBy"], rows[coded["id"]]["cancelReason"]) == ("customer", "Wrong date, time or address")
        assert (rows[other["id"]]["cancelledBy"], rows[other["id"]]["cancelReason"]) == ("customer", "Other reason: Relatives are visiting")
        assert (rows[silent["id"]]["cancelledBy"], rows[silent["id"]]["cancelReason"]) == ("customer", None)
        assert (rows[by_staff["id"]]["cancelledBy"], rows[by_staff["id"]]["cancelReason"]) == ("staff", "Nurse unwell")

        # The history keeps the reason, never the customer's own words; their inbox does not repeat their reason back.
        events = c.get(f"/api/bookings/{other['id']}").json()["events"]
        assert [(e["action"], e["note"]) for e in events][-1] == ("CANCELLED", "Other reason")
        assert all("Relatives" not in n["body"] for n in c.get(f"{P}/notifications", headers=h).json()["data"])
        assert c.post(f"{P}/bookings/{coded['id']}/cancel", json={"note": "x" * 201}, headers=h).status_code == 422

        # Erasing the account removes the customer's words; a reason staff wrote stays.
        assert c.delete(f"{P}/me", headers=h).status_code == 200
        rows = {b["id"]: b for b in c.get("/api/bookings", params={"scope": "current"}).json()}
        assert rows[other["id"]]["cancelReason"] is None and rows[coded["id"]]["cancelReason"] is None
        assert rows[by_staff["id"]]["cancelReason"] == "Nurse unwell"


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


def test_open_dashboards_hear_about_booking_changes_and_the_app_only_its_own_inbox_entry():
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
        # the app hears no "booking" message, only its own new inbox entry
        first = json.loads(app_ws.receive_text())
        assert first["type"] == "notification" and first["notification"]["title"] == "Booking confirmed"
        # and its own cases: cancel a case of its own and the next thing it hears is that case
        sos = c.post("/api/cases", json={"lat": 12.926, "lng": 77.585, "source": "APP"}, headers=h).json()
        c.post(f"/api/cases/{sos['id']}/caller-cancel", headers=h)
        first = json.loads(app_ws.receive_text())
        assert first["type"] == "case"


def test_inbox_entries_reach_the_customers_open_feed_at_once_and_nobody_elses():
    c = fresh_client()
    h, other = install(c), install(c)
    tok = lambda hdr: hdr["Authorization"].split()[1]
    with c.websocket_connect(f"/ws?token={tok(h)}") as mine, c.websocket_connect(f"/ws?token={tok(other)}") as theirs, \
            c.websocket_connect(f"/ws?token={token(c, 'asha')}") as staff:
        with clock_override(NOW):
            b = book(c, h)
            got = json.loads(mine.receive_text())
            assert got["type"] == "notification"
            entry = got["notification"]
            assert entry == c.get(f"{P}/notifications", headers=h).json()["data"][0]  # the same shape as the inbox list
            assert entry["read"] is False and entry["route"] == f"/booking/{b['id']}"
            # staff assign someone: the customer hears that too, live
            assert c.post(f"/api/bookings/{b['id']}/assign", json={"name": "Nurse Demo"}).status_code == 200
            got = json.loads(mine.receive_text())
            assert got["type"] == "notification" and "Nurse Demo" in got["notification"]["body"]
            # the other install's own booking is the first and only entry it hears; it never got the first install's
            book(c, other, slot_index=1)
            got = json.loads(theirs.receive_text())
            assert got["type"] == "notification" and got["notification"]["title"] == "Booking confirmed"
            assert c.get(f"{P}/notifications", headers=other).json()["data"][0]["id"] == got["notification"]["id"]
        # staff never receive inbox entries: the last message they get is the "booking" one
        seen = []
        c.post(f"/api/cases", json={"lat": 12.926, "lng": 77.585, "source": "APP"}, headers=h)
        while True:
            m = json.loads(staff.receive_text())
            seen.append(m["type"])
            if m["type"] == "case":
                break
        assert "notification" not in seen
