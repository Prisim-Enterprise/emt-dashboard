"""The escalation pass when nothing is happening. Hosted it runs every 5 seconds around the clock, and every row it reads
from the database is paid for (egress), so a quiet system must cost a few numbers per pass, and any open case or
unresolved alert must still get the full pass at once."""

import asyncio

import pytest

from app import escalation
from app import services as svc
from app.customer_api import customer_chores
from app.db import conn, is_postgres
from helpers import SOS, H, case_in_state, fresh_client, responder_ids

pytestmark = pytest.mark.skipif(is_postgres(), reason="counts statements with SQLite's trace hook")

WATCHED_CASES, WATCHED_ALERTS = "SELECT c.id, c.code, c.status", "SELECT id, alert_type, case_id, stage"  # what a busy pass reads
CASE_LIST, VEHICLE_LIST, ALERT_LIST, AREA_LIST = "SELECT c.*", "SELECT r.*", "SELECT al.*", "SELECT a.*"  # whole rows


def traced(work) -> list[str]:
    """The SQL statements `work` sends."""
    seen: list[str] = []
    conn().set_trace_callback(seen.append)
    try:
        work()
    finally:
        conn().set_trace_callback(None)
    return [" ".join(s.split()) for s in seen]


def a_pass() -> list[str]:
    return traced(escalation.run_once)


def is_light(statements: list[str]) -> bool:
    lists = any(mark in s for s in statements for mark in (CASE_LIST, VEHICLE_LIST, ALERT_LIST, AREA_LIST, WATCHED_CASES, WATCHED_ALERTS))
    writes = any(s.startswith(("INSERT", "UPDATE", "DELETE")) for s in statements)
    return not lists and not writes and len(statements) <= 5


def test_a_quiet_system_reads_three_small_things_and_writes_nothing():
    fresh_client()
    escalation.run_once()
    statements = a_pass()
    assert is_light(statements), statements
    reads = [s for s in statements if s.startswith("SELECT")]
    assert len(reads) == 3 and not any("*" in s.replace("COUNT(*)", "") for s in reads), reads  # counts and ids, no whole rows


def test_an_open_coverage_gap_that_does_not_change_costs_no_more():
    c = fresh_client()
    jay = responder_ids(c)["B-JAY-1"]
    assert c.post(f"/api/responders/{jay}/status", json={"status": "OFFLINE"}).status_code == 200
    opened = a_pass()
    assert sum(s.startswith("INSERT INTO coverage_gaps") for s in opened) == 1
    assert "Jayanagar" in c.get("/api/stats").json()["coverage_gaps"]
    assert is_light(a_pass())                                                    # still open, nothing new to record
    assert c.post(f"/api/responders/{jay}/status", json={"status": "AVAILABLE"}).status_code == 200
    closed = a_pass()
    assert sum(s.startswith("UPDATE coverage_gaps SET ended_at") for s in closed) == 1
    assert is_light(a_pass())


def test_the_lowest_count_of_a_gap_is_still_tracked():
    c = fresh_client()
    ids = responder_ids(c)
    for code in ("B-JAY-1", "B-JAY-2"):
        assert c.post(f"/api/responders/{ids[code]}/status", json={"status": "OFFLINE"}).status_code == 200
        escalation.run_once()
    rows = [dict(r) for r in conn().execute("SELECT min_required, lowest_available, ended_at FROM coverage_gaps")]
    assert rows == [{"min_required": 3, "lowest_available": 1, "ended_at": None}]


def test_an_open_case_gets_the_full_pass_and_a_closed_one_lets_it_rest_again():
    c = fresh_client()
    escalation.run_once()
    case = c.post("/api/cases", json=SOS).json()
    busy = a_pass()
    assert any(WATCHED_CASES in s for s in busy) and any("status = 'AVAILABLE'" in s for s in busy)
    assert c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED", "note": "Test over"}).status_code == 200
    escalation.run_once()   # resolves what the case had raised
    escalation.run_once()
    assert is_light(a_pass())


def test_a_pass_with_open_cases_reads_no_whole_rows_of_cases_vehicles_or_alerts():
    # Found on 29 Dec: one forgotten open request cost 21 KB per pass, about 360 MB of egress a day.
    c = fresh_client()
    offered = case_in_state(c, "BIKE_ASSIGNED")
    c.post("/api/cases", json=SOS)
    escalation.run_once()
    busy = a_pass()
    whole = [s for s in busy if any(mark in s for mark in (CASE_LIST, VEHICLE_LIST, ALERT_LIST, AREA_LIST, "SELECT * FROM case_events"))]
    assert not whole, whole
    assert sum(WATCHED_CASES in s for s in busy) == 1          # once per pass, not twice
    assert offered["id"] in {r["id"] for r in svc.cases_awaiting_accept()}


def test_what_the_pass_and_the_counters_read_agrees_with_the_full_lists():
    c = fresh_client()
    for state in ("NEW", "TRIAGED", "BIKE_ASSIGNED", "BIKE_ON_SCENE", "AMBULANCE_REQUESTED", "AMBULANCE_EN_ROUTE"):
        case_in_state(c, state)
    refused = case_in_state(c, "AMBULANCE_EN_ROUTE")
    hospital = c.get("/api/hospitals").json()[0]["id"]
    assert c.post(f"/api/cases/{refused['id']}/assign-hospital", json={"hospital_id": hospital}).status_code == 200
    conn().execute("UPDATE hospital_prealerts SET status = 'DECLINED', decline_reason = 'NO_BEDS' WHERE case_id = ?", (refused["id"],))
    conn().execute("UPDATE cases SET hospital_id = NULL WHERE id = ?", (refused["id"],))
    free = next(r["id"] for r in c.get("/api/responders").json() if r["type"] == "BIKE" and r["status"] == "AVAILABLE")
    assert c.post(f"/api/responders/{free}/status", json={"status": "OFFLINE"}).status_code == 200
    escalation.run_once()
    # Minutes that run on (sla) are compared by their fixed parts.
    fixed = lambda k, v: {x: v[x] for x in ("assigned_at", "on_scene_at", "assign_target_min", "on_scene_target_min")} if k == "sla" else v  # noqa: E731
    full, watched = svc.list_cases("active"), svc.list_cases("active", watch=True)
    assert len(full) == 7 and next(x for x in full if x["id"] == refused["id"])["hospital_suggestion"]
    for f, w in zip(full, watched, strict=True):
        assert {k: fixed(k, v) for k, v in w.items()} == {k: fixed(k, f[k]) for k in w}
    waiting = [x["id"] for x in full if x["status"] in ("BIKE_ASSIGNED", "AMBULANCE_ASSIGNED")]
    assert [x["id"] for x in svc.cases_awaiting_accept()] == waiting
    fleet = svc.list_responders()
    count = lambda t, s: {r["id"] for r in fleet if r["type"] == t and r["status"] == s}  # noqa: E731
    assert svc.available_responder_ids() == {t: count(t, "AVAILABLE") for t in ("BIKE", "AMBULANCE")}
    assert svc.fleet_counts() == {t: {s: len(count(t, s)) for s in ("AVAILABLE", "BUSY", "OFFLINE")} for t in ("BIKE", "AMBULANCE")}
    assert [a["id"] for a in svc.open_alert_states()] == [a["id"] for a in svc.open_alerts()] != []


def test_the_nearest_vehicles_come_with_all_details_but_details_are_read_for_those_only():
    c = fresh_client()
    case = case_in_state(c, "TRIAGED")
    seen: list[dict] = []
    statements = traced(lambda: seen.extend(svc.candidates(case["id"], "BIKE")))
    everything = {r["id"]: r for r in svc.list_responders()}
    assert len(seen) == 5 and [r["eta_min"] for r in seen] == sorted(r["eta_min"] for r in seen)
    for r in seen:
        assert r["type"] == "BIKE" and r["status"] == "AVAILABLE" and r["already_tried"] is False
        assert set(everything[r["id"]]) <= set(r) and r["area"] == everything[r["id"]]["area"]
    assert not any(CASE_LIST in s for s in statements)
    details = [s for s in statements if VEHICLE_LIST in s]
    assert len(details) == 1 and "WHERE r.id IN" in details[0]
    assert c.get("/api/cases/999999/candidates?type=BIKE").status_code == 404


def test_an_alert_without_a_case_keeps_the_pass_awake_until_it_is_resolved():
    c = fresh_client()
    escalation.run_once()
    bike = H(c, "B-JAY-1")
    me = c.get("/api/me", headers=bike).json()
    sos = c.post(f"/api/responders/{me['responder_id']}/sos", json={}, headers=bike)
    assert sos.status_code == 201, sos.text
    assert any(WATCHED_ALERTS in s for s in a_pass())
    assert any(WATCHED_ALERTS in s for s in a_pass())    # nobody has dealt with it: still watched
    assert c.post(f"/api/responders/{me['responder_id']}/sos/{sos.json()['id']}/cancel", headers=bike).status_code == 200
    escalation.run_once()
    assert is_light(a_pass())


def test_the_customer_app_chores_read_no_whole_bookings_when_nothing_is_due():
    fresh_client()
    statements = traced(lambda: asyncio.run(customer_chores()))
    assert len(statements) == 2 and not any("b.*" in s for s in statements), statements
