"""Duplicate SOS detection, merging, dismissal and attaching a phone caller to an existing case."""

from datetime import datetime, timedelta, timezone

import pytest

from app.db import conn
from helpers import SOS, H, fresh_client, responder_ids

NEAR = {**SOS, "lat": SOS["lat"] + 0.0009}      # about 100 m north of SOS
FAR = {**SOS, "lat": SOS["lat"] + 0.0030}       # about 333 m north: outside the default 200 m


def client():
    return fresh_client("asha")


def new_case(c, where=SOS, **extra):
    r = c.post("/api/cases", json={**where, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def detail(c, cid):
    return c.get(f"/api/cases/{cid}").json()


def events(c, cid, kind):
    return [e for e in detail(c, cid)["events"] if e["kind"] == kind]


def alerts(c, cid, kind="POSSIBLE_DUPLICATE"):
    return [a for a in c.get(f"/api/cases/{cid}/alerts").json() if a["alert_type"] == kind]


def backdate(case_id, minutes):
    then = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE cases SET created_at = ? WHERE id = ?", (then, case_id))


def triage(c, cid, priority):
    assert c.post(f"/api/cases/{cid}/triage", json={"priority": priority}).status_code == 200


# ---------------------------------------------------------------- detection

def test_a_new_case_near_an_open_one_is_flagged_with_distance_and_time():
    c = client()
    first = new_case(c)
    second = new_case(c, NEAR, description="Man collapsed near the bus stop", caller_name="Meera")
    assert first["duplicate_suggestions"] == 0 and second["duplicate_suggestions"] == 1
    [link] = detail(c, second["id"])["duplicate_links"]
    assert link["other_case_id"] == first["id"] and link["other_code"] == first["code"] and link["status"] == "SUGGESTED"
    assert 90 <= link["distance_m"] <= 110 and link["minutes_apart"] < 1
    assert detail(c, first["id"])["duplicate_suggestions"] == 0                        # the older case is not flagged
    [alert] = alerts(c, second["id"])
    assert alert["open"] and alert["severity"] == "WARNING" and alert["roles"] == ["DISPATCH"]
    assert first["code"] in alert["message"] and "m," in alert["message"]
    assert next(x for x in c.get("/api/cases").json() if x["id"] == second["id"])["duplicate_suggestions"] == 1   # the list carries the badge


def test_no_suggestion_outside_the_radius_or_the_time_window_or_for_closed_cases():
    c = client()
    old = new_case(c)
    assert new_case(c, FAR)["duplicate_suggestions"] == 0                              # 333 m away
    backdate(old["id"], 20)
    assert new_case(c, NEAR)["duplicate_suggestions"] == 0                             # 20 minutes earlier: outside 10
    fresh = new_case(c, {**SOS, "lat": SOS["lat"] + 0.02, "lng": SOS["lng"] + 0.02})
    assert c.post(f"/api/cases/{fresh['id']}/transition", json={"to": "CANCELLED"}).status_code == 200
    near_cancelled = {**fresh, "lat": fresh["lat"] + 0.0005}
    assert new_case(c, near_cancelled)["duplicate_suggestions"] == 0                   # the other one is closed


def test_the_radius_and_window_are_rules_that_can_be_changed():
    c = client()
    admin = H(c, "admin")
    a = new_case(c)
    assert new_case(c, FAR)["duplicate_suggestions"] == 0
    assert c.put("/api/admin/rules/dispatch", json={"duplicate_radius_m": 500}, headers=admin).status_code == 200
    assert c.get("/api/rules").json()["dispatch"]["duplicate_radius_m"] == 500
    assert new_case(c, FAR)["duplicate_suggestions"] >= 1                              # 333 m is inside 500 m now
    backdate(a["id"], 30)
    c.put("/api/admin/rules/dispatch", json={"duplicate_window_min": 60}, headers=admin)
    third = new_case(c, NEAR)
    assert a["id"] in [link["other_case_id"] for link in detail(c, third["id"])["duplicate_links"]]
    for bad in ({"duplicate_radius_m": 5}, {"duplicate_radius_m": 99999}, {"duplicate_window_min": 0}):
        assert c.put("/api/admin/rules/dispatch", json=bad, headers=admin).status_code == 422, bad


def test_the_possible_duplicate_alert_can_be_disabled_like_any_other():
    c = client()
    off = c.put("/api/admin/alert-settings/POSSIBLE_DUPLICATE", json={"enabled": False, "roles": []}, headers=H(c, "admin"))
    assert off.status_code == 200
    new_case(c)
    second = new_case(c, NEAR)
    assert second["duplicate_suggestions"] == 1 and alerts(c, second["id"]) == []      # still flagged, just no alert


# ---------------------------------------------------------------- merge

def test_merge_marks_the_duplicate_releases_its_bike_and_adds_the_caller_to_the_primary():
    c = client()
    primary = new_case(c)
    triage(c, primary["id"], "HIGH")
    dup = new_case(c, NEAR, description="Man lying on the road", caller_name="Meera", caller_phone="9000000001")
    triage(c, dup["id"], "HIGH")
    bike = c.post(f"/api/cases/{dup['id']}/assign-bike", json={}).json()["bike_id"]
    assert next(r for r in c.get("/api/responders").json() if r["id"] == bike)["status"] == "BUSY"
    active_before = c.get("/api/stats").json()["active"]

    r = c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": primary["id"]})
    assert r.status_code == 200
    merged = r.json()
    assert merged["id"] == primary["id"] and merged["priority"] == "HIGH" and merged["priority_offer"] is None

    gone = detail(c, dup["id"])
    assert gone["status"] == "DUPLICATE" and gone["duplicate_of"] == primary["id"] and gone["duplicate_of_code"] == primary["code"]
    assert not gone["is_active"] and gone["events"][-1]["actor"] == "dispatcher:asha"
    assert next(x for x in c.get("/api/responders").json() if x["id"] == bike)["status"] == "AVAILABLE"   # released
    [mine] = events(c, dup["id"], "MERGED_INTO")
    assert mine["ref_case_id"] == primary["id"] and mine["ref_case_code"] == primary["code"] and mine["to_status"] == "DUPLICATE"

    [theirs] = events(c, primary["id"], "ADDITIONAL_CALLER")
    assert theirs["ref_case_id"] == dup["id"] and theirs["ref_case_code"] == dup["code"]
    assert "Meera" in theirs["note"] and "9000000001" in theirs["note"] and "Man lying on the road" in theirs["note"]
    assert detail(c, primary["id"])["status"] == "TRIAGED"                              # the primary is otherwise untouched
    assert [m["id"] for m in detail(c, primary["id"])["merged_cases"]] == [dup["id"]]
    link = detail(c, dup["id"])["duplicate_links"][0]
    assert link["status"] == "MERGED" and link["resolved_by"] == "dispatcher:asha"

    # excluded from the active cases and the KPIs, and its alert is settled
    assert dup["id"] not in [x["id"] for x in c.get("/api/cases").json()]
    assert c.get("/api/stats").json()["active"] == active_before - 1
    assert not alerts(c, dup["id"])[0]["open"]
    assert c.get("/api/alerts", headers=H(c, "asha")).json() == []


def test_merge_releases_a_directly_dispatched_ambulance_too():
    c = client()
    primary = new_case(c)
    dup = new_case(c, NEAR)
    triage(c, dup["id"], "CRITICAL")
    amb = c.post(f"/api/cases/{dup['id']}/assign-ambulance", json={}).json()["ambulance_id"]
    assert c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": primary["id"]}).status_code == 200
    assert next(x for x in c.get("/api/responders").json() if x["id"] == amb)["status"] == "AVAILABLE"


def test_a_merge_never_lowers_the_primary_priority_and_offers_to_raise_it():
    c = client()
    primary = new_case(c)
    triage(c, primary["id"], "NORMAL")
    higher = new_case(c, NEAR)
    triage(c, higher["id"], "CRITICAL")
    first = c.post(f"/api/cases/{higher['id']}/merge", json={"into_case_id": primary["id"]}).json()
    assert first["priority"] == "NORMAL" and first["priority_offer"] == {"from": "NORMAL", "to": "CRITICAL"}   # offered, not applied
    assert events(c, primary["id"], "PRIORITY_RAISED") == []

    second = new_case(c, NEAR)
    triage(c, second["id"], "CRITICAL")
    raised = c.post(f"/api/cases/{second['id']}/merge", json={"into_case_id": primary["id"], "raise_priority": True}).json()
    assert raised["priority"] == "CRITICAL" and raised["priority_offer"] is None
    assert len(events(c, primary["id"], "PRIORITY_RAISED")) == 1

    lower = new_case(c, NEAR)
    triage(c, lower["id"], "NORMAL")
    kept = c.post(f"/api/cases/{lower['id']}/merge", json={"into_case_id": primary["id"], "raise_priority": True}).json()
    assert kept["priority"] == "CRITICAL" and kept["priority_offer"] is None            # lower duplicate: never lowers


def test_merge_is_refused_where_it_makes_no_sense():
    c = client()
    primary, dup = new_case(c), new_case(c, NEAR)
    assert c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": dup["id"]}).status_code == 400   # into itself
    assert c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": 99999}).status_code == 404
    assert c.post("/api/cases/99999/merge", json={"into_case_id": primary["id"]}).status_code == 404
    assert c.post(f"/api/cases/{dup['id']}/transition", json={"to": "CANCELLED"}).status_code == 200
    assert c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": primary["id"]}).status_code == 400   # already closed
    other = new_case(c, NEAR)
    assert c.post(f"/api/cases/{primary['id']}/transition", json={"to": "CANCELLED"}).status_code == 200
    assert c.post(f"/api/cases/{other['id']}/merge", json={"into_case_id": primary['id']}).status_code == 400  # primary closed


def test_a_case_a_responder_has_reached_cannot_be_merged_away():
    c = client()
    primary = new_case(c)
    busy = new_case(c, NEAR)
    triage(c, busy["id"], "HIGH")
    c.post(f"/api/cases/{busy['id']}/assign-bike", json={})
    for to in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE"):
        assert c.post(f"/api/cases/{busy['id']}/transition", json={"to": to}).status_code == 200
    r = c.post(f"/api/cases/{busy['id']}/merge", json={"into_case_id": primary["id"]})
    assert r.status_code == 400 and "already reached" in r.json()["detail"]
    assert c.post(f"/api/cases/{busy['id']}/request-ambulance").status_code == 200
    assert c.post(f"/api/cases/{busy['id']}/transition", json={"to": "DUPLICATE"}).status_code == 400   # nor by the override menu


def test_duplicate_is_reachable_from_an_assigned_state_through_the_state_machine():
    c = client()
    case = new_case(c)
    triage(c, case["id"], "HIGH")
    c.post(f"/api/cases/{case['id']}/assign-bike", json={})
    r = c.post(f"/api/cases/{case['id']}/transition", json={"to": "DUPLICATE"})
    assert r.status_code == 200 and r.json()["status"] == "DUPLICATE"


# ---------------------------------------------------------------- dismissal

def test_not_a_duplicate_is_recorded_with_who_and_when_and_resolves_the_alert():
    c = client()
    first = new_case(c)
    second = new_case(c, NEAR)
    assert alerts(c, second["id"])[0]["open"]
    r = c.post(f"/api/cases/{second['id']}/duplicates/{first['id']}/dismiss")
    assert r.status_code == 200 and r.json()["duplicate_suggestions"] == 0 and r.json()["status"] == "NEW"
    [link] = detail(c, second["id"])["duplicate_links"]
    assert link["status"] == "DISMISSED" and link["resolved_by"] == "dispatcher:asha" and link["resolved_at"]
    [event] = events(c, second["id"], "NOT_DUPLICATE")
    assert event["actor"] == "dispatcher:asha" and event["ref_case_id"] == first["id"] and first["code"] in event["note"]
    assert not alerts(c, second["id"])[0]["open"]
    assert c.post(f"/api/cases/{second['id']}/duplicates/{first['id']}/dismiss").status_code == 400    # already settled
    assert c.post(f"/api/cases/{second['id']}/duplicates/99999/dismiss").status_code == 404
    assert c.post(f"/api/cases/{second['id']}/merge", json={"into_case_id": first["id"]}).status_code == 200  # can still merge later


def test_the_alert_stays_open_until_every_suggestion_is_settled():
    c = client()
    a, b = new_case(c), new_case(c, NEAR)
    third = new_case(c, {**SOS, "lat": SOS["lat"] + 0.0005})
    assert third["duplicate_suggestions"] == 2
    c.post(f"/api/cases/{third['id']}/duplicates/{a['id']}/dismiss")
    assert alerts(c, third["id"])[0]["open"]
    c.post(f"/api/cases/{third['id']}/duplicates/{b['id']}/dismiss")
    assert not alerts(c, third["id"])[0]["open"]


# ---------------------------------------------------------------- a phone caller joins an existing case

def test_a_phone_caller_can_be_attached_to_an_existing_case_without_creating_one():
    c = client()
    case = new_case(c, description="Road accident")
    total = len(c.get("/api/cases?scope=all").json())
    nearby = c.get(f"/api/cases/nearby?lat={NEAR['lat']}&lng={NEAR['lng']}").json()
    assert [n["id"] for n in nearby] == [case["id"]] and 90 <= nearby[0]["distance_m"] <= 110
    assert nearby[0]["description"] == "Road accident"
    assert c.get(f"/api/cases/nearby?lat={FAR['lat']}&lng={FAR['lng']}").json() == []

    r = c.post(f"/api/cases/{case['id']}/callers", json={"caller_name": "Ravi", "caller_phone": "9000000002", "description": "Two vehicles"})
    assert r.status_code == 200
    [event] = events(c, case["id"], "ADDITIONAL_CALLER")
    assert event["actor"] == "dispatcher:asha" and "Ravi" in event["note"] and "9000000002" in event["note"] and "Two vehicles" in event["note"]
    assert len(c.get("/api/cases?scope=all").json()) == total                         # no new case
    assert c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED"}).status_code == 200
    assert c.post(f"/api/cases/{case['id']}/callers", json={"description": "late"}).status_code == 400   # closed
    assert c.post("/api/cases/99999/callers", json={}).status_code == 404


# ---------------------------------------------------------------- who may do what

@pytest.mark.parametrize("who,allowed", [("asha", True), ("admin", True), ("vikram", False), ("dr.rao", False), ("auditor", False),
                                         ("demo-app", False), ("B-JAY-1", False), ("hosp-1", False)])
def test_only_dispatch_and_admin_handle_duplicates(who, allowed):
    c = client()
    a, b = new_case(c), new_case(c, NEAR)
    hdr = H(c, who)
    ok = lambda r: r.status_code == (200 if allowed else 403)  # noqa: E731
    assert ok(c.post(f"/api/cases/{b['id']}/duplicates/{a['id']}/dismiss", headers=hdr))
    assert ok(c.post(f"/api/cases/{b['id']}/callers", json={"description": "x"}, headers=hdr))
    assert ok(c.post(f"/api/cases/{b['id']}/merge", json={"into_case_id": a["id"]}, headers=hdr))
    nearby = c.get(f"/api/cases/nearby?lat={SOS['lat']}&lng={SOS['lng']}", headers=hdr)
    assert nearby.status_code == (200 if allowed else 403)
    if not allowed:
        assert detail(c, b["id"])["status"] == "NEW" and detail(c, b["id"])["duplicate_suggestions"] == 1   # nothing changed


def test_possible_duplicate_alerts_are_only_sent_to_dispatch_by_default():
    c = client()
    new_case(c)
    second = new_case(c, NEAR)
    aid = alerts(c, second["id"])[0]["id"]
    assert [a["id"] for a in c.get("/api/alerts", headers=H(c, "asha")).json()] == [aid]
    for other in ("vikram", "admin", "dr.rao", "auditor"):
        assert c.get("/api/alerts", headers=H(c, other)).json() == [], other
    assert responder_ids(c)                                                              # (fixture sanity)
