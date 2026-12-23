"""The escalation pass when nothing is happening. Hosted it runs every 5 seconds around the clock, and every row it reads
from the database is paid for (egress), so a quiet system must cost a few numbers per pass, and any open case or
unresolved alert must still get the full pass at once."""

import asyncio

import pytest

from app import escalation
from app.customer_api import customer_chores
from app.db import conn, is_postgres
from helpers import SOS, H, fresh_client, responder_ids

pytestmark = pytest.mark.skipif(is_postgres(), reason="counts statements with SQLite's trace hook")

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
    lists = any(mark in s for s in statements for mark in (CASE_LIST, VEHICLE_LIST, ALERT_LIST, AREA_LIST))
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
    assert any(CASE_LIST in s for s in busy) and any(VEHICLE_LIST in s for s in busy)
    assert c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED", "note": "Test over"}).status_code == 200
    escalation.run_once()   # resolves what the case had raised
    escalation.run_once()
    assert is_light(a_pass())


def test_an_alert_without_a_case_keeps_the_pass_awake_until_it_is_resolved():
    c = fresh_client()
    escalation.run_once()
    bike = H(c, "B-JAY-1")
    me = c.get("/api/me", headers=bike).json()
    sos = c.post(f"/api/responders/{me['responder_id']}/sos", json={}, headers=bike)
    assert sos.status_code == 201, sos.text
    assert any(ALERT_LIST in s for s in a_pass())
    assert any(ALERT_LIST in s for s in a_pass())    # nobody has dealt with it: still watched
    assert c.post(f"/api/responders/{me['responder_id']}/sos/{sos.json()['id']}/cancel", headers=bike).status_code == 200
    escalation.run_once()
    assert is_light(a_pass())


def test_the_customer_app_chores_read_no_whole_bookings_when_nothing_is_due():
    fresh_client()
    statements = traced(lambda: asyncio.run(customer_chores()))
    assert len(statements) == 2 and not any("b.*" in s for s in statements), statements
