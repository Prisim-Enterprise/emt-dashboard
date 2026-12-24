"""The Operations overview: totals, this week's requests, fleet counts and recent status changes, through the HTTP API."""

from helpers import H, case_in_state, fresh_client


def test_the_overview_counts_requests_and_lists_recent_changes_without_patient_details():
    c = fresh_client("admin")
    empty = c.get("/api/overview").json()
    assert empty["totals"] == {"total": 0, "today": 0, "in_progress": 0, "closed": 0}
    assert len(empty["week"]) == 7 and empty["today"] in [d["day"] for d in empty["week"]] and empty["recent"] == []

    open_case, closed = case_in_state(c, "BIKE_ASSIGNED"), case_in_state(c, "CLOSED")
    gone = case_in_state(c, "NEW")
    assert c.post(f"/api/cases/{gone['id']}/transition", json={"to": "CANCELLED", "note": "demo"}, headers=H(c, "asha")).status_code == 200
    assert c.post(f"/api/cases/{gone['id']}/delete", json={"reason": "Demo test request"}).status_code == 200

    o = c.get("/api/overview", headers=H(c, "dr.rao")).json()                      # the doctor sees it too
    assert o["totals"] == {"total": 2, "today": 2, "in_progress": 1, "closed": 1}  # the deleted request is not counted
    assert sum(d["count"] for d in o["week"]) == 2 and next(d for d in o["week"] if d["day"] == o["today"])["count"] == 2
    assert o["bikes"]["BUSY"] >= 1 and set(o["bikes"]) == {"AVAILABLE", "BUSY", "OFFLINE"} and set(o["ambulances"]) == set(o["bikes"])
    codes = {r["code"] for r in o["recent"]}
    assert codes <= {open_case["code"], closed["code"]} and closed["code"] in codes and gone["code"] not in codes
    assert o["recent"][0]["code"] == closed["code"] and o["recent"][0]["to_status"] == "CLOSED"
    assert set(o["recent"][0]) == {"id", "case_id", "code", "at", "from_status", "to_status", "actor_kind", "area"}  # no names, notes or phones
    assert "asha" not in str(o["recent"]) and ":" not in o["recent"][0]["actor_kind"]


def test_field_devices_and_the_customer_app_cannot_read_it():
    c = fresh_client("admin")
    for who in ("B-JAY-1", "demo-app"):
        assert c.get("/api/overview", headers=H(c, who)).status_code == 403, who


def test_hourly_and_priority_counts_the_7_day_trend_and_response_times():
    from datetime import datetime, timedelta, timezone

    from app.db import clock_override

    c = fresh_client("admin")
    with clock_override(datetime.now(timezone.utc) - timedelta(days=10)):   # a request ten days ago
        old = case_in_state(c, "NEW")
        assert c.post(f"/api/cases/{old['id']}/transition", json={"to": "CANCELLED", "note": "demo"}, headers=H(c, "asha")).status_code == 200
    case_in_state(c, "CLOSED")
    case_in_state(c, "NEW")

    o = c.get("/api/overview").json()
    assert o["totals"]["today"] == 2 and o["last_7_days"] == 2 and o["previous_7_days"] == 1
    assert len(o["hours"]) == 24 and sum(o["hours"]) == 2
    assert set(o["today_by_priority"]) == {"CRITICAL", "HIGH", "NORMAL"} and sum(o["today_by_priority"].values()) == 2
    m = o["metrics"]
    assert set(m) == {"response_min", "on_scene_min", "to_hospital_min"}
    assert m["response_min"] is not None and m["response_min"] >= 0 and m["on_scene_min"] is not None
