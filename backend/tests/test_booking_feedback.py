"""The customer rates a home visit, ambulance or funeral service after it is over. Through the HTTP API."""

from datetime import timedelta

from app import customer
from app.db import clock_override
from helpers import H, fresh_client
from test_bookings_staff import ADDRESS, NOW, P, book, inbox, install

AFTER = NOW + timedelta(days=1, hours=12)  # the booked visit (16 Dec) has ended


def rate(c, h, booking_id, rating=4, comment=None):
    return c.post(f"{P}/bookings/{booking_id}/feedback", json={"rating": rating, "comment": comment}, headers=h)


def test_a_finished_visit_is_rated_once_and_staff_see_it():
    c = fresh_client()
    h, other = install(c), install(c)
    with clock_override(NOW):
        b = book(c, h)
        assert b["feedback"] is None
        assert rate(c, h, b["id"]).status_code == 409  # not over yet
    with clock_override(AFTER):
        assert rate(c, h, b["id"], 6).status_code == 422 and rate(c, h, b["id"], 0).status_code == 422
        assert rate(c, other, b["id"]).status_code == 404
        assert rate(c, H(c, "asha"), b["id"]).status_code == 403  # staff cannot rate for the customer
        r = rate(c, h, b["id"], 4, "  Very kind nurse ")
        assert r.status_code == 200, r.text
        assert (r.json()["feedback"]["rating"], r.json()["feedback"]["comment"]) == (4, "Very kind nurse")
        assert rate(c, h, b["id"], 4, "Very kind nurse").status_code == 200  # the same send twice
        assert rate(c, h, b["id"], 1).status_code == 409
        staff = c.get(f"/api/bookings/{b['id']}").json()
        assert staff["feedback"]["comment"] == "Very kind nurse"
        rated = [e for e in staff["events"] if e["action"] == "FEEDBACK"]
        assert len(rated) == 1 and rated[0]["note"] == "4/5"


def test_a_cancelled_booking_cannot_be_rated_and_is_not_asked_about():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
        assert c.post(f"{P}/bookings/{b['id']}/cancel", headers=h).status_code == 200
    with clock_override(AFTER):
        assert rate(c, h, b["id"]).status_code == 409
        assert customer.ask_for_feedback() == 0


def test_the_inbox_asks_once_after_the_visit():
    c = fresh_client()
    h, rated = install(c), install(c)
    with clock_override(NOW):
        b, b2 = book(c, h), book(c, rated)
        assert customer.ask_for_feedback() == 0
    with clock_override(AFTER):
        assert rate(c, rated, b2["id"]).status_code == 200  # rated before being asked
        assert customer.ask_for_feedback() == 1
        assert customer.ask_for_feedback() == 0
        first = c.get(f"{P}/notifications", headers=h).json()["data"][0]
        assert (first["title"], first["route"]) == ("How was our service?", f"/booking/{b['id']}")
        assert "How was our service?" not in inbox(c, rated)


def test_old_visits_and_funeral_services_are_not_asked_about():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        book(c, h)
        slot = c.get(f"{P}/bookings/slots", params={"option": "hearseVan", "date": "2026-12-16"}, headers=h).json()["data"][0]
        r = c.post(f"{P}/bookings", headers=h, json={
            "option": "hearseVan", "patientName": "Demo Name", "address": ADDRESS, "slot": slot, "paymentMode": "payLater"})
        assert r.status_code == 200, r.text
    with clock_override(AFTER + timedelta(days=5)):
        assert customer.ask_for_feedback() == 0
    with clock_override(AFTER):
        assert customer.ask_for_feedback() == 1  # the home visit only
        assert rate(c, h, r.json()["id"], 5).status_code == 200  # still possible on the booking's page


def test_delete_my_data_erases_the_comment_but_keeps_the_rating():
    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        b = book(c, h)
    with clock_override(AFTER):
        rate(c, h, b["id"], 2, "Personal remark")
        assert c.delete(f"{P}/me", headers=h).status_code == 200
        staff = c.get(f"/api/bookings/{b['id']}")
        assert staff.json()["feedback"]["rating"] == 2 and "Personal remark" not in staff.text
