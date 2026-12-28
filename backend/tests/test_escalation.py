"""Accept timeouts, automatic reassignment, alerts and their escalation.

The escalation pass is driven through POST /api/dev/escalation/run with `advance_sec`, which moves the clock forward
instead of sleeping. Everything else goes through the public API.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import db, escalation
from app.db import conn
from helpers import SOS, H, case_in_state, fresh_client, responder_ids

CRITICAL_CALL = {**SOS, "source": "CALL", "priority": "CRITICAL"}
ELSEWHERE = {"lat": 12.9698, "lng": 77.7500, "source": "APP"}   # far from SOS, so it is not a possible duplicate of it


def admin():
    return fresh_client("admin")


def run(c, advance_sec=0):
    r = c.post("/api/dev/escalation/run", json={"advance_sec": advance_sec}, headers=H(c, "admin"))
    assert r.status_code == 200, r.text
    return r.json()


def alerts_of(c, case_id, kind=None):
    rows = c.get(f"/api/cases/{case_id}/alerts", headers=H(c, "admin")).json()
    return [a for a in rows if kind is None or a["alert_type"] == kind]


def case(c, case_id):
    return c.get(f"/api/cases/{case_id}", headers=H(c, "admin")).json()


def set_dispatch(c, **body):
    assert c.put("/api/admin/rules/dispatch", json=body, headers=H(c, "admin")).status_code == 200


# ---------------------------------------------------------------- accept timeout and reassignment

def test_timeout_withdraws_the_assignment_and_reassigns_to_someone_who_has_not_been_tried():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    cid, tried = first["id"], first["bike_id"]

    assert run(c, 30)["cases"] == []                        # inside the 60 s timeout: nothing happens
    assert case(c, cid)["bike_id"] == tried

    assert run(c, 61)["cases"] == [cid]
    after = case(c, cid)
    assert after["status"] == "BIKE_ASSIGNED" and after["bike_id"] not in (None, tried)   # a different bike now
    withdrawn, reassigned = after["events"][-2:]
    assert (withdrawn["from_status"], withdrawn["to_status"], withdrawn["actor"]) == ("BIKE_ASSIGNED", "TRIAGED", "system:escalation")
    assert "did not accept within 60 s" in withdrawn["note"]
    assert (reassigned["to_status"], reassigned["actor"]) == ("BIKE_ASSIGNED", "system:escalation")
    freed = {r["id"]: r for r in c.get("/api/responders", headers=H(c, "admin")).json()}[tried]
    assert freed["status"] == "AVAILABLE" and freed["current_case_id"] is None            # released, not stuck BUSY

    [alert] = alerts_of(c, cid, "ACCEPT_TIMEOUT")
    assert alert["open"] and alert["severity"] == "WARNING" and alert["roles"] == ["DISPATCH"]

    # The dispatcher's candidate list says who was already tried, and lists them last.
    cands = c.get(f"/api/cases/{cid}/candidates?type=BIKE", headers=H(c, "asha")).json()
    assert {x["id"] for x in cands if x["already_tried"]} == {tried}                       # flagged, still selectable

    # The new bike accepts: the timeout alert has done its job and resolves.
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"}, headers=H(c, after["bike_code"])).status_code == 200
    run(c)
    assert not alerts_of(c, cid, "ACCEPT_TIMEOUT")[0]["open"]


def test_each_timeout_excludes_everyone_already_tried():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    seen = [first["bike_id"]]
    for round_ in range(1, 4):
        run(c, 61 * round_)   # each reassignment is stamped with the pass's clock, so the clock keeps moving on
        seen.append(case(c, first["id"])["bike_id"])
    assert len(set(seen)) == len(seen)                      # nobody was offered the case twice


def test_ambulance_timeout_goes_back_to_ambulance_requested_and_reassigns():
    c = admin()
    first = case_in_state(c, "AMBULANCE_ASSIGNED")
    run(c, 61)
    after = case(c, first["id"])
    assert after["status"] == "AMBULANCE_ASSIGNED" and after["ambulance_id"] != first["ambulance_id"]
    assert after["hospital_id"] == first["hospital_id"]     # the destination is kept
    assert after["events"][-2]["to_status"] == "AMBULANCE_REQUESTED"


def test_with_auto_reassign_off_the_case_is_left_for_the_dispatcher():
    c = admin()
    set_dispatch(c, auto_reassign=False)
    assert c.get("/api/rules").json()["dispatch"]["auto_reassign"] == 0
    first = case_in_state(c, "BIKE_ASSIGNED")
    run(c, 61)
    after = case(c, first["id"])
    assert after["status"] == "TRIAGED" and after["bike_id"] is None and after["needs_dispatcher"]
    assert after["events"][-1]["actor"] == "system:escalation"
    assert alerts_of(c, first["id"], "ACCEPT_TIMEOUT")[0]["open"]
    # the dispatcher can still assign by hand, even the one that ignored it
    assert c.post(f"/api/cases/{first['id']}/assign-bike", json={"responder_id": first["bike_id"]}, headers=H(c, "asha")).status_code == 200


def test_the_accept_timeout_comes_from_the_rules_table():
    c = admin()
    set_dispatch(c, accept_timeout_sec=120)
    first = case_in_state(c, "BIKE_ASSIGNED")
    assert run(c, 100)["cases"] == []
    assert run(c, 121)["cases"] == [first["id"]]


# ---------------------------------------------------------------- no responder

def _only_bikes_available(c, keep: int):
    """Take every bike offline except the first `keep`, through the public API."""
    bikes = sorted((r for r in c.get("/api/responders", headers=H(c, "admin")).json() if r["type"] == "BIKE"), key=lambda r: r["code"])
    for i, b in enumerate(bikes):
        status = "AVAILABLE" if i < keep else "OFFLINE"
        assert c.post(f"/api/responders/{b['id']}/status", json={"status": status}, headers=H(c, "admin")).status_code == 200
    return [b["id"] for b in bikes[:keep]]


def test_no_responder_available_alert_raises_once_and_resolves_when_one_appears():
    c = admin()
    ids = _only_bikes_available(c, keep=0)
    new = c.post("/api/cases", json=SOS, headers=H(c, "asha")).json()
    c.post(f"/api/cases/{new['id']}/triage", json={"priority": "HIGH"}, headers=H(c, "asha"))   # runs a pass
    [alert] = alerts_of(c, new["id"], "NO_RESPONDER_AVAILABLE")
    assert alert["open"] and alert["severity"] == "CRITICAL" and alert["roles"] == ["DISPATCH", "OPERATIONS"]
    run(c), run(c)
    assert len(alerts_of(c, new["id"], "NO_RESPONDER_AVAILABLE")) == 1                   # not once per pass

    bike = next(r["id"] for r in c.get("/api/responders", headers=H(c, "admin")).json() if r["type"] == "BIKE")
    c.post(f"/api/responders/{bike}/status", json={"status": "AVAILABLE"}, headers=H(c, "admin"))
    run(c)
    assert not alerts_of(c, new["id"], "NO_RESPONDER_AVAILABLE")[0]["open"]
    assert ids == []


def test_after_a_timeout_with_nobody_untried_left_the_dispatcher_is_alerted():
    c = admin()
    [only] = _only_bikes_available(c, keep=1)
    first = case_in_state(c, "BIKE_ASSIGNED")
    assert first["bike_id"] == only
    run(c, 61)
    after = case(c, first["id"])
    assert after["status"] == "TRIAGED" and after["bike_id"] is None                      # the one bike already tried
    assert alerts_of(c, first["id"], "ACCEPT_TIMEOUT")[0]["open"]
    [none_left] = alerts_of(c, first["id"], "NO_RESPONDER_AVAILABLE")
    assert none_left["open"] and "1 already tried" in none_left["message"]


# ---------------------------------------------------------------- SLA breaches

def _backdate(case_id: int, minutes: float) -> None:
    then = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE cases SET created_at = ? WHERE id = ?", (then, case_id))


def test_sla_breach_alerts_are_created_once_and_resolve_when_the_condition_clears():
    c = admin()
    triaged = case_in_state(c, "TRIAGED")
    cid = triaged["id"]
    _backdate(cid, 10)                                       # targets are 2 min to assign, 8 to reach the scene
    run(c), run(c), run(c)
    assert [a["open"] for a in alerts_of(c, cid, "SLA_ASSIGN_BREACH")] == [True]
    assert [a["open"] for a in alerts_of(c, cid, "SLA_ON_SCENE_BREACH")] == [True]

    assert c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha")).status_code == 200
    run(c)
    assert [a["open"] for a in alerts_of(c, cid, "SLA_ASSIGN_BREACH")] == [False]         # assigned: resolved
    assert [a["open"] for a in alerts_of(c, cid, "SLA_ON_SCENE_BREACH")] == [True]        # not on scene yet

    for step in ("BIKE_EN_ROUTE", "BIKE_ON_SCENE"):
        c.post(f"/api/cases/{cid}/transition", json={"to": step}, headers=H(c, "asha"))
    run(c)
    assert [a["open"] for a in alerts_of(c, cid, "SLA_ON_SCENE_BREACH")] == [False]
    assert len(alerts_of(c, cid, "SLA_ASSIGN_BREACH")) == 1                               # still just the one


def test_closing_a_case_resolves_its_alerts():
    c = admin()
    cid = case_in_state(c, "TRIAGED")["id"]
    _backdate(cid, 10)
    run(c)
    assert all(a["open"] for a in alerts_of(c, cid))
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200
    run(c)
    assert alerts_of(c, cid) and not any(a["open"] for a in alerts_of(c, cid))


# ---------------------------------------------------------------- settings, escalation, acknowledgement

def test_disabled_alert_types_are_not_created():
    c = admin()
    off = c.put("/api/admin/alert-settings/NEW_CRITICAL_SOS", json={"enabled": False, "roles": []}, headers=H(c, "admin"))
    assert off.status_code == 200
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    run(c)
    assert alerts_of(c, cid, "NEW_CRITICAL_SOS") == []
    assert c.get("/api/alerts", headers=H(c, "asha")).json() == []


def test_a_critical_sos_alerts_the_configured_roles_at_once():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]      # no waiting for the next pass
    [alert] = alerts_of(c, cid, "NEW_CRITICAL_SOS")
    assert alert["roles"] == ["DISPATCH", "OPERATIONS"] and alert["severity"] == "CRITICAL" and alert["escalation_level"] == 0
    assert alert["case_code"] and alert["message"]
    # roles are respected on the read side
    assert [a["id"] for a in c.get("/api/alerts", headers=H(c, "asha")).json()] == [alert["id"]]
    assert [a["id"] for a in c.get("/api/alerts", headers=H(c, "vikram")).json()] == [alert["id"]]
    for other in ("admin", "dr.rao", "auditor"):
        assert c.get("/api/alerts", headers=H(c, other)).json() == [], other
    # assigning does not clear it for the dispatcher until... the case leaves TRIAGED
    c.post(f"/api/cases/{cid}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))
    c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha"))
    run(c)
    assert c.get("/api/alerts", headers=H(c, "asha")).json() == []                          # resolved: gone from the open list


def test_an_unacknowledged_alert_escalates_after_the_delay_and_adds_roles():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    assert run(c, 60)["alerts"] == []                                                     # one minute: not yet
    out = run(c, 121)
    assert [(a["event"], a["type"]) for a in out["alerts"]] == [("updated", "NEW_CRITICAL_SOS")]
    [alert] = alerts_of(c, cid, "NEW_CRITICAL_SOS")
    assert alert["escalation_level"] == 1 and alert["roles"] == ["ADMIN", "DISPATCH", "OPERATIONS"]
    assert [a["id"] for a in c.get("/api/alerts", headers=H(c, "admin")).json()] == [alert["id"]]   # admin sees it now
    assert run(c, 600)["alerts"] == []                                                     # and it escalates only once


def test_acknowledging_stops_escalation_and_records_who():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    [alert] = alerts_of(c, cid, "NEW_CRITICAL_SOS")
    r = c.post(f"/api/alerts/{alert['id']}/acknowledge", headers=H(c, "asha"))
    assert r.status_code == 200 and r.json()["acknowledged_by"] == "dispatcher:asha" and r.json()["acknowledged_at"]
    stamp = r.json()["acknowledged_at"]
    again = c.post(f"/api/alerts/{alert['id']}/acknowledge", headers=H(c, "vikram"))
    assert again.status_code == 200 and again.json()["acknowledged_by"] == "dispatcher:asha" and again.json()["acknowledged_at"] == stamp
    assert run(c, 3600)["alerts"] == []                                                    # acknowledged: no escalation
    assert alerts_of(c, cid, "NEW_CRITICAL_SOS")[0]["escalation_level"] == 0


def test_only_recipients_with_the_right_permission_can_acknowledge():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    aid = alerts_of(c, cid)[0]["id"]
    assert c.post(f"/api/alerts/{aid}/acknowledge", headers=H(c, "admin")).status_code == 403    # not sent to ADMIN yet
    assert c.post(f"/api/alerts/{aid}/acknowledge", headers=H(c, "auditor")).status_code == 403  # read only
    assert c.post(f"/api/alerts/{aid}/acknowledge", headers=H(c, "dr.rao")).status_code == 403
    assert c.post("/api/alerts/99999/acknowledge", headers=H(c, "asha")).status_code == 404
    run(c, 121)                                                                            # escalated to ADMIN
    assert c.post(f"/api/alerts/{aid}/acknowledge", headers=H(c, "admin")).json()["acknowledged_by"].startswith("admin")


def test_alert_history_for_a_case_includes_resolved_alerts_and_is_staff_only():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    c.post(f"/api/cases/{cid}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))
    c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha"))
    run(c)
    assert [(a["alert_type"], a["open"]) for a in alerts_of(c, cid)] == [("NEW_CRITICAL_SOS", False)]
    assert c.get(f"/api/cases/{cid}/alerts", headers=H(c, "dr.rao")).status_code == 200
    assert c.get(f"/api/cases/{cid}/alerts", headers=H(c, "B-JAY-1")).status_code == 403
    assert c.get("/api/cases/99999/alerts", headers=H(c, "asha")).status_code == 404


def test_alert_settings_carry_the_escalation_fields():
    c = admin()
    ok = c.put("/api/admin/alert-settings/ACCEPT_TIMEOUT", headers=H(c, "admin"),
               json={"enabled": True, "roles": ["DISPATCH"], "escalate_after_minutes": 0.5, "escalate_to_roles": ["AUDITOR"]})
    assert ok.status_code == 200 and ok.json()["escalate_after_minutes"] == 0.5 and ok.json()["escalate_to_roles"] == ["AUDITOR"]
    left_out = c.put("/api/admin/alert-settings/ACCEPT_TIMEOUT", json={"enabled": True, "roles": ["DISPATCH"]}, headers=H(c, "admin"))
    assert left_out.json()["escalate_after_minutes"] == 0.5                                # not sent: unchanged
    bad = lambda **b: c.put("/api/admin/alert-settings/ACCEPT_TIMEOUT", json={"enabled": True, "roles": ["DISPATCH"], **b}, headers=H(c, "admin"))  # noqa: E731
    assert bad(escalate_after_minutes=0).status_code == 422
    assert bad(escalate_to_roles=["RESPONDER"]).status_code == 422
    audit = c.get("/api/admin/audit?entity=alert_setting", headers=H(c, "admin")).json()
    assert audit and "escalate_to_roles" in str(audit[0]["after"])


# Minutes counted from "now" on every read: they move by themselves while a slow database is being asked, stored state does not.
_LIVE_TIMERS = ("elapsed_min", "assign_min", "on_scene_min")


def _everything_stored(c) -> dict:
    """Every row a pass can touch, plus the case list as the API shows it (without the live timers)."""
    listed = c.get("/api/cases?scope=all", headers=H(c, "admin")).json()
    for case in listed:
        case["sla"] = {k: v for k, v in case["sla"].items() if k not in _LIVE_TIMERS}
    tables = ("cases", "case_events", "alerts", "responder_assignments", "case_tried_responders", "responders")
    rows = {t: [dict(r) for r in conn().execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall()] for t in tables}
    return {"api": listed, **rows}


def test_the_pass_is_safe_to_run_twice():
    c = admin()
    case_in_state(c, "BIKE_ASSIGNED")
    c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha"))
    first = run(c, 200)
    assert first["cases"] and first["alerts"]
    snapshot = _everything_stored(c)
    assert run(c, 200) == {"cases": [], "alerts": []}                                      # nothing left to do
    assert _everything_stored(c) == snapshot


def test_run_once_takes_an_injected_clock_and_needs_no_http():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    assert not escalation.run_once(datetime.now(timezone.utc))
    later = escalation.run_once(datetime.now(timezone.utc) + timedelta(seconds=90))
    assert first["id"] in later.cases and any(e == "created" and a["alert_type"] == "ACCEPT_TIMEOUT" for e, a in later.alerts)


# ---------------------------------------------------------------- live delivery

def _messages_until(ws, is_sentinel):
    out = []
    while True:
        m = ws.receive_json()
        if is_sentinel(m):
            return out
        out.append(m)


def test_alert_messages_reach_only_clients_whose_role_is_a_recipient():
    c = admin()
    tok = lambda user: H(c, user)["Authorization"].split()[1]  # noqa: E731
    with c.websocket_connect(f"/ws?token={tok('asha')}") as dispatcher, \
         c.websocket_connect(f"/ws?token={tok('vikram')}") as operations, \
         c.websocket_connect(f"/ws?token={tok('dr.rao')}") as doctor, \
         c.websocket_connect(f"/ws?token={tok('auditor')}") as auditor, \
         c.websocket_connect(f"/ws?token={tok('admin')}") as boss:
        crit = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()
        marker = c.post("/api/cases", json={**ELSEWHERE, "description": "marker"}, headers=H(c, "asha")).json()   # ordered after the alert
        is_marker = lambda m: m["type"] == "case" and m["case"]["id"] == marker["id"]  # noqa: E731
        got = {name: [m for m in _messages_until(ws, is_marker) if m["type"] == "alert"]
               for name, ws in (("dispatcher", dispatcher), ("operations", operations), ("doctor", doctor), ("auditor", auditor), ("admin", boss))}
        assert [m["alert"]["case_id"] for m in got["dispatcher"]] == [crit["id"]] and got["dispatcher"][0]["event"] == "created"
        assert [m["alert"]["case_id"] for m in got["operations"]] == [crit["id"]]
        assert got["doctor"] == [] and got["auditor"] == [] and got["admin"] == []             # not recipients

        run(c, 121)                                                                            # escalation adds ADMIN
        marker2 = c.post("/api/cases", json={**ELSEWHERE, "description": "marker 2"}, headers=H(c, "asha")).json()
        is_marker2 = lambda m: m["type"] == "case" and m["case"]["id"] == marker2["id"]  # noqa: E731
        boss_alerts = [m for m in _messages_until(boss, is_marker2) if m["type"] == "alert"]
        assert [(m["event"], m["alert"]["escalation_level"]) for m in boss_alerts] == [("updated", 1)]
        assert [m["alert"]["escalation_level"] for m in _messages_until(dispatcher, is_marker2) if m["type"] == "alert"] == [1]
        assert [m for m in _messages_until(doctor, is_marker2) if m["type"] == "alert"] == []


# ---------------------------------------------------------------- declined and no-answer responders are tried too

def _tried(c, case_id):
    cands = c.get(f"/api/cases/{case_id}/candidates?type=BIKE", headers=H(c, "asha")).json()
    return {x["id"]: x["tried_reason"] for x in cands if x["already_tried"]}


def test_a_bike_that_declines_hands_the_case_to_the_next_nearest_bike():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    cid, bike = first["id"], first["bike_id"]
    r = c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED", "note": "Vehicle fault"}, headers=H(c, first["bike_code"]))
    assert r.status_code == 200 and r.json()["status"] == "TRIAGED" and r.json()["bike_id"] is None  # its own answer: the case has left it
    after = case(c, cid)
    assert after["status"] == "BIKE_ASSIGNED" and after["bike_id"] not in (None, bike)  # offered to someone else at once
    assert after["events"][-1]["actor"] == "system:escalation" and "declined" in after["events"][-1]["note"]
    assert _tried(c, cid) == {bike: "DECLINED"}
    freed = next(x for x in c.get("/api/responders", headers=H(c, "asha")).json() if x["id"] == bike)
    assert freed["status"] == "AVAILABLE" and freed["current_case_id"] is None
    assert c.get(f"/api/cases/{cid}", headers=H(c, first["bike_code"])).status_code == 403  # no longer its case
    second = c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED"}, headers=H(c, after["bike_code"]))  # the next one declines too
    assert second.status_code == 200
    third = case(c, cid)
    assert third["status"] == "BIKE_ASSIGNED" and third["bike_id"] not in (bike, after["bike_id"])


def test_a_decline_waits_for_the_dispatcher_when_no_other_bike_is_free_or_the_setting_is_off():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    conn().execute("UPDATE responders SET status = 'OFFLINE' WHERE type = 'BIKE' AND id <> ?", (first["bike_id"],))  # direct DB: nobody else is on duty
    r = c.post(f"/api/cases/{first['id']}/transition", json={"to": "TRIAGED"}, headers=H(c, first["bike_code"]))
    assert r.status_code == 200
    left = case(c, first["id"])
    assert left["status"] == "TRIAGED" and left["bike_id"] is None and left["needs_dispatcher"]

    c = admin()
    set_dispatch(c, auto_reassign=False)
    first = case_in_state(c, "BIKE_ASSIGNED")
    c.post(f"/api/cases/{first['id']}/transition", json={"to": "TRIAGED"}, headers=H(c, first["bike_code"]))
    assert case(c, first["id"])["status"] == "TRIAGED"


def test_a_bike_that_declines_is_recorded_as_declined_and_never_auto_picked_again():
    c = admin()
    set_dispatch(c, auto_reassign=False)  # the dispatcher assigns by hand in this test
    first = case_in_state(c, "BIKE_ASSIGNED")
    cid, bike = first["id"], first["bike_id"]
    r = c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED", "note": "Vehicle fault"}, headers=H(c, first["bike_code"]))
    assert r.status_code == 200 and r.json()["status"] == "TRIAGED"
    assert _tried(c, cid) == {bike: "DECLINED"}                                              # flagged, with the reason
    again = c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha")).json()    # "nearest" skips the decliner
    assert again["bike_id"] not in (None, bike)
    manual = c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED"}, headers=H(c, "asha")).json()   # dispatcher override
    assert manual["status"] == "TRIAGED"
    assert _tried(c, cid) == {bike: "DECLINED", again["bike_id"]: "NO_ANSWER"}


def test_an_ambulance_that_declines_is_recorded_and_skipped():
    c = admin()
    first = case_in_state(c, "AMBULANCE_ASSIGNED")
    cid, amb = first["id"], first["ambulance_id"]
    r = c.post(f"/api/cases/{cid}/transition", json={"to": "AMBULANCE_REQUESTED"}, headers=H(c, first["ambulance_code"]))
    assert r.status_code == 200
    cands = c.get(f"/api/cases/{cid}/candidates?type=AMBULANCE", headers=H(c, "asha")).json()
    assert [(x["id"], x["tried_reason"]) for x in cands if x["already_tried"]] == [(amb, "DECLINED")]
    assert c.post(f"/api/cases/{cid}/assign-ambulance", json={}, headers=H(c, "asha")).json()["ambulance_id"] != amb


def test_the_dispatchers_no_answer_reassign_withdraws_and_offers_the_next_nearest():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    cid, bike = first["id"], first["bike_id"]
    r = c.post(f"/api/cases/{cid}/reassign", headers=H(c, "asha"))
    assert r.status_code == 200
    after = r.json()
    assert after["status"] == "BIKE_ASSIGNED" and after["bike_id"] not in (None, bike)
    withdrawn = [e for e in c.get(f"/api/cases/{cid}", headers=H(c, "admin")).json()["events"] if e["to_status"] == "TRIAGED"][-1]
    assert withdrawn["actor"] == "dispatcher:asha" and "no answer" in withdrawn["note"]
    assert _tried(c, cid) == {bike: "NO_ANSWER"}
    freed = {x["id"]: x for x in c.get("/api/responders", headers=H(c, "admin")).json()}[bike]
    assert freed["status"] == "AVAILABLE"
    # only a case that is waiting for an answer can be reassigned
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"}, headers=H(c, after["bike_code"])).status_code == 200
    assert c.post(f"/api/cases/{cid}/reassign", headers=H(c, "asha")).status_code == 400


def test_reassign_with_nobody_left_leaves_the_case_waiting():
    c = admin()
    [only] = _only_bikes_available(c, keep=1)
    first = case_in_state(c, "BIKE_ASSIGNED")
    assert first["bike_id"] == only
    r = c.post(f"/api/cases/{first['id']}/reassign", headers=H(c, "asha"))
    assert r.status_code == 200 and r.json()["status"] == "TRIAGED" and r.json()["bike_id"] is None


def test_a_timeout_is_recorded_with_its_own_reason():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    run(c, 61)
    assert _tried(c, first["id"]) == {first["bike_id"]: "TIMED_OUT"}


def test_reassign_needs_the_assign_permission():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    for user in ("vikram", "dr.rao", "auditor", first["bike_code"]):
        assert c.post(f"/api/cases/{first['id']}/reassign", headers=H(c, user)).status_code == 403, user


# ---------------------------------------------------------------- the bike reports that an ambulance is needed

def test_a_bike_asking_for_an_ambulance_alerts_dispatch_until_one_is_assigned():
    c = admin()
    on_scene = case_in_state(c, "BIKE_ON_SCENE")
    cid, bike = on_scene["id"], on_scene["bike_code"]
    run(c)
    assert alerts_of(c, cid, "AMBULANCE_NEEDED") == []                                    # still assessing
    report = {"to": "AMBULANCE_REQUESTED", "note": "Head injury (demo)"}
    assert c.post(f"/api/cases/{cid}/transition", json=report, headers=H(c, bike)).status_code == 200
    run(c)
    run(c)
    [alert] = alerts_of(c, cid, "AMBULANCE_NEEDED")                                       # once, not at every pass
    assert alert["open"] and alert["severity"] == "CRITICAL" and alert["roles"] == ["DISPATCH"]
    assert bike in alert["message"] and "Head injury" not in alert["message"]             # no clinical details in alerts

    given = c.post(f"/api/cases/{cid}/assign-ambulance", json={}, headers=H(c, "asha")).json()
    run(c)
    assert not alerts_of(c, cid, "AMBULANCE_NEEDED")[0]["open"]

    # The crew declines: dispatch has to act again.
    assert c.post(f"/api/cases/{cid}/transition", json={"to": "AMBULANCE_REQUESTED"}, headers=H(c, given["ambulance_code"])).status_code == 200
    run(c)
    assert [a["open"] for a in alerts_of(c, cid, "AMBULANCE_NEEDED")].count(True) == 1


def test_an_ambulance_requested_without_a_bike_raises_no_bike_report():
    c = admin()
    cid = c.post("/api/cases", json=CRITICAL_CALL, headers=H(c, "asha")).json()["id"]
    c.post(f"/api/cases/{cid}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))
    assert c.post(f"/api/cases/{cid}/request-ambulance", headers=H(c, "asha")).status_code == 200
    run(c)
    assert alerts_of(c, cid, "AMBULANCE_NEEDED") == []


def test_every_open_case_is_listed_however_many_newer_ones_there_are():
    c = admin()
    first = c.post("/api/cases", json=SOS, headers=H(c, "asha")).json()["id"]
    row = dict(conn().execute("SELECT * FROM cases WHERE id = ?", (first,)).fetchone())
    for i in range(205):
        new = {**row, "id": None, "code": f"EMT-DEMO-{i}", "created_at": f"2099-01-01T00:00:00.{i:03d}+00:00"}
        conn().execute(f"INSERT INTO cases ({','.join(new)}) VALUES ({','.join('?' * len(new))})", tuple(new.values()))
    listed = [x["id"] for x in c.get("/api/cases", headers=H(c, "asha")).json()]
    assert first in listed and len(listed) == 206


# ---------------------------------------------------------------- dispatch reads why a bike declined

def _declined_alerts(c):
    return [a for a in c.get("/api/alerts", headers=H(c, "asha")).json() if a["alert_type"] == "BIKE_DECLINED"]


def test_dispatch_is_told_why_a_bike_declined_until_someone_has_read_it():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    cid = first["id"]
    c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED", "note": "  Bike   fault "}, headers=H(c, first["bike_code"]))
    (a,) = _declined_alerts(c)
    assert a["message"] == f"{first['bike_code']} declined {first['code']} in {first['area']}: Bike fault"
    assert a["roles"] == ["DISPATCH"] and a["severity"] == "WARNING" and a["case_id"] == cid

    second = case(c, cid)  # handed to the next bike, which declines without saying why
    c.post(f"/api/cases/{cid}/transition", json={"to": "TRIAGED"}, headers=H(c, second["bike_code"]))
    assert [x["message"].split(": ")[1] for x in _declined_alerts(c)] == ["Bike fault", "no reason given"]

    escalation.run_once()
    assert len(_declined_alerts(c)) == 2  # the case moving on does not hide them
    assert c.post(f"/api/alerts/{a['id']}/acknowledge", headers=H(c, "asha")).status_code == 200
    escalation.run_once()
    assert [x["message"].split(": ")[1] for x in _declined_alerts(c)] == ["no reason given"]


def test_a_rider_who_says_they_are_on_another_incident_is_checked_against_the_dashboard():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    c.post(f"/api/cases/{first['id']}/transition", json={"to": "TRIAGED", "note": "Handling another incident"}, headers=H(c, first["bike_code"]))
    (a,) = _declined_alerts(c)
    assert a["message"].endswith(": Handling another incident. The dashboard shows no other case for this bike.")


def test_a_dispatcher_taking_a_case_back_from_a_bike_is_not_a_decline():
    c = admin()
    first = case_in_state(c, "BIKE_ASSIGNED")
    assert c.post(f"/api/cases/{first['id']}/transition", json={"to": "TRIAGED", "note": "Wrong bike"}, headers=H(c, "asha")).status_code == 200
    assert _declined_alerts(c) == []


# ---------------------------------------------------------------- cost of a pass

def test_a_pass_over_many_open_cases_does_not_ask_the_database_again_for_every_case_and_alert(monkeypatch):
    """A pass with nothing new to do reads the cases once, not one alert setting, refused insert and lock check per case:
    it runs after every SOS, and with a hundred open cases it used to hold the API for two seconds (load test, 28 Dec)."""
    c = admin()
    n = 30
    ids = []
    for i in range(n):  # critical calls spread over the city, so none is a possible duplicate of another
        body = {**CRITICAL_CALL, "lat": 12.86 + i * 0.008, "lng": 77.50 + (i % 5) * 0.05}
        r = c.post("/api/cases", json=body, headers=H(c, "asha"))
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    run(c, 0)
    before = sum(len(alerts_of(c, cid)) for cid in ids)
    assert before >= n  # every critical SOS has its alert

    statements = []
    if db.is_postgres():
        from app import pg
        execute = pg.PgConnection.execute

        def counted(self, sql, args=()):
            statements.append(sql)
            return execute(self, sql, args)
        monkeypatch.setattr(pg.PgConnection, "execute", counted)
    else:
        conn().set_trace_callback(statements.append)
    try:
        assert [a for a in run(c, 1)["alerts"] if a["event"] == "created"] == []
    finally:
        monkeypatch.undo()
        if not db.is_postgres():
            conn().set_trace_callback(None)
    assert sum(len(alerts_of(c, cid)) for cid in ids) == before
    refused = [s for s in statements if s.lstrip().upper().startswith("INSERT INTO ALERTS")]
    settings = [s for s in statements if "FROM alert_settings" in s]
    assert refused == []  # alerts the cases already have are not offered to the database again
    assert len(settings) <= 12  # one read per alert type at most, not one per case
    assert len(statements) < 4 * n, len(statements)
