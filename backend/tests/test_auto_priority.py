"""Automatic prioritisation: an emergency type on the SOS sets the starting priority from the rule table, in the same
transaction as the case; the dispatcher confirms or changes it; rule edits are audited and apply to the next case."""

import json
import sqlite3

import pytest

from app import services
from app.db import conn
from app.emergency import DEFAULT_PRIORITY, EMERGENCY_LABEL
from helpers import SOS, H, fresh_client

SECRET = "SECRET-EMERGENCY-DESC"


def sos(c, user="asha", **extra):
    r = c.post("/api/cases", json={**SOS, **extra}, headers=H(c, user))
    assert r.status_code in (200, 201), r.text
    return r.json()


def events(c, cid, user="admin"):
    return c.get(f"/api/cases/{cid}", headers=H(c, user)).json()["events"]


def of_kind(c, cid, kind, user="admin"):
    return [e for e in events(c, cid, user) if e.get("kind") == kind]


def alerts(c, cid):
    return [a for a in c.get("/api/alerts", headers=H(c, "asha")).json() if a["case_id"] == cid and a["alert_type"] == "NEW_CRITICAL_SOS"]


def rule_audit(c):
    return c.get("/api/admin/audit?entity=priority_rule", headers=H(c, "admin")).json()


def test_the_list_has_twelve_types_and_each_default_is_the_agreed_priority():
    assert set(DEFAULT_PRIORITY) == set(EMERGENCY_LABEL) and len(EMERGENCY_LABEL) == 12
    critical = {"NOT_BREATHING", "UNCONSCIOUS", "CHEST_PAIN", "SEVERE_BLEEDING", "STROKE_SIGNS"}
    high = {"BREATHING_DIFFICULTY", "ROAD_ACCIDENT", "SEIZURE", "BURNS", "PREGNANCY"}
    assert {t for t, p in DEFAULT_PRIORITY.items() if p == "CRITICAL"} == critical
    assert {t for t, p in DEFAULT_PRIORITY.items() if p == "HIGH"} == high
    assert {t for t, p in DEFAULT_PRIORITY.items() if p == "NORMAL"} == {"FALL_INJURY", "OTHER"}
    c = fresh_client()
    assert c.get("/api/rules").json()["priority"] == DEFAULT_PRIORITY
    meta = c.get("/api/meta").json()["emergency_types"]
    assert [m["code"] for m in meta] == list(EMERGENCY_LABEL) and all(m["label"] for m in meta)


@pytest.mark.parametrize("etype,expected", sorted(DEFAULT_PRIORITY.items()))
def test_each_type_sets_its_suggested_priority_with_a_system_event_naming_the_rule(etype, expected):
    c = fresh_client()
    case = sos(c, emergency_type=etype)
    assert case["priority"] == expected and case["status"] == "NEW"                  # still waiting for the dispatcher to confirm
    full = c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()
    assert full["emergency_type"] == etype and full["auto_priority"] == expected
    [event] = of_kind(c, case["id"], "AUTO_PRIORITY")
    assert event["actor"] == "system:priority-rules"
    assert event["to_status"] == "NEW" and event["from_status"] == "NEW"
    assert f"Auto: {expected}" in event["note"] and EMERGENCY_LABEL[etype].lower() in event["note"] and "Rule:" in event["note"]


def test_a_case_without_a_type_stays_for_manual_triage_as_before():
    c = fresh_client()
    case = sos(c)
    full = c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()
    assert full["priority"] == "NORMAL" and full["status"] == "NEW" and full["auto_priority"] is None and full["emergency_type"] is None
    assert of_kind(c, case["id"], "AUTO_PRIORITY") == []
    assert alerts(c, case["id"]) == []


def test_an_unknown_type_is_refused_and_a_preset_priority_from_the_call_taker_wins():
    c = fresh_client()
    assert c.post("/api/cases", json={**SOS, "emergency_type": "HICCUPS"}, headers=H(c, "asha")).status_code == 422
    case = sos(c, emergency_type="CHEST_PAIN", priority="NORMAL", source="CALL")
    full = c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()
    assert full["priority"] == "NORMAL" and full["auto_priority"] is None and full["emergency_type"] == "CHEST_PAIN"
    assert of_kind(c, case["id"], "AUTO_PRIORITY") == []


def test_every_case_with_a_type_has_its_auto_priority_event_with_no_gap():
    """The case row, its first event and its AUTO_PRIORITY event are written in one transaction."""
    c = fresh_client()
    ids = [sos(c, emergency_type=t, lat=12.90 + i * 0.01)["id"] for i, t in enumerate(DEFAULT_PRIORITY)]
    rows = conn().execute(
        "SELECT c.id, c.auto_priority, (SELECT COUNT(*) FROM case_events e WHERE e.case_id = c.id AND e.kind = 'AUTO_PRIORITY') AS n, "
        "(SELECT e.at FROM case_events e WHERE e.case_id = c.id AND e.kind = 'AUTO_PRIORITY') AS at, c.created_at "
        "FROM cases c WHERE c.emergency_type IS NOT NULL"
    ).fetchall()
    assert {r["id"] for r in rows} == set(ids)
    assert all(r["auto_priority"] and r["n"] == 1 and r["at"] == r["created_at"] for r in rows)   # same instant as the case
    # and no auto event exists for a case that has no auto priority
    assert conn().execute("SELECT COUNT(*) FROM case_events WHERE kind = 'AUTO_PRIORITY' AND case_id NOT IN (SELECT id FROM cases WHERE auto_priority IS NOT NULL)").fetchone()[0] == 0


def test_if_the_event_cannot_be_written_no_case_is_created(monkeypatch):
    real = services._event

    def failing(case_id, from_s, to_s, actor, note, at, kind=None, ref=None):
        if kind == "AUTO_PRIORITY":
            raise sqlite3.OperationalError("disk full")
        return real(case_id, from_s, to_s, actor, note, at, kind, ref)

    c = fresh_client()
    monkeypatch.setattr(services, "_event", failing)
    r = c.post("/api/cases", json={**SOS, "emergency_type": "CHEST_PAIN"}, headers=H(c, "asha"))
    assert r.status_code == 500 and "disk full" not in r.text  # an unexpected error is a plain 500, without its detail
    monkeypatch.setattr(services, "_event", real)
    assert conn().execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0          # rolled back: no case without its event


def test_an_auto_critical_case_raises_the_critical_alert_at_once_and_a_high_one_does_not():
    c = fresh_client()
    hot, warm = sos(c, emergency_type="CHEST_PAIN"), sos(c, emergency_type="BURNS", lat=12.95)
    [alert] = alerts(c, hot["id"])
    assert alert["severity"] == "CRITICAL" and alert["roles"] == ["DISPATCH", "OPERATIONS"]
    assert "chest" not in json.dumps(alert).lower()                                   # the alert never carries the health detail
    assert alerts(c, warm["id"]) == []


def test_the_dispatcher_confirms_or_changes_the_suggestion_and_it_is_recorded_with_their_name():
    c = fresh_client()
    keep, change = sos(c, emergency_type="CHEST_PAIN"), sos(c, emergency_type="CHEST_PAIN", lat=12.95)
    r = c.post(f"/api/cases/{keep['id']}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))
    assert r.status_code == 200 and r.json()["status"] == "TRIAGED" and r.json()["priority"] == "CRITICAL"
    [confirmed] = of_kind(c, keep["id"], "PRIORITY_CONFIRMED")
    assert confirmed["actor"] == "dispatcher:asha" and confirmed["to_status"] == "TRIAGED"

    r = c.post(f"/api/cases/{change['id']}/triage", json={"priority": "HIGH"}, headers=H(c, "asha"))
    assert r.json()["priority"] == "HIGH" and r.json()["auto_priority"] == "CRITICAL"       # the suggestion stays on record
    [changed] = of_kind(c, change["id"], "PRIORITY_OVERRIDE")
    assert changed["actor"] == "dispatcher:asha" and "CRITICAL" in changed["note"] and "HIGH" in changed["note"]
    # a later change is recorded the same way, through the same path, under the name of whoever made it
    c.post(f"/api/cases/{change['id']}/triage", json={"priority": "NORMAL"}, headers=H(c, "admin"))
    later = of_kind(c, change["id"], "PRIORITY_OVERRIDE")
    assert [e["actor"] for e in later] == ["dispatcher:asha", "admin:admin"] and later[-1]["from_status"] == later[-1]["to_status"] == "TRIAGED"
    # the suggestion itself never moved
    row = conn().execute("SELECT priority, auto_priority FROM cases WHERE id = ?", (change["id"],)).fetchone()
    assert (row["priority"], row["auto_priority"]) == ("NORMAL", "CRITICAL")


def test_a_rule_change_is_audited_and_applies_to_the_next_case_only():
    c = fresh_client()
    before = sos(c, emergency_type="FALL_INJURY")
    assert before["priority"] == "NORMAL"
    r = c.put("/api/admin/rules/priority/FALL_INJURY", json={"priority": "HIGH"}, headers=H(c, "admin"))
    assert r.status_code == 200 and r.json() == {"emergency_type": "FALL_INJURY", "priority": "HIGH"}
    after = sos(c, emergency_type="FALL_INJURY", lat=12.95)
    assert after["priority"] == "HIGH"
    assert c.get(f"/api/cases/{before['id']}", headers=H(c, "asha")).json()["priority"] == "NORMAL"      # earlier cases keep theirs
    [entry] = rule_audit(c)
    assert entry["actor"] == "admin:admin" and entry["action"] == "update" and str(entry["entity_id"]) == "FALL_INJURY"
    assert entry["before"]["priority"] == "NORMAL" and entry["after"]["priority"] == "HIGH"
    [event] = of_kind(c, after["id"], "AUTO_PRIORITY")                                                   # the event names the rule that applied
    assert "Fall / injury = HIGH" in event["note"]
    c.put("/api/admin/rules/priority/FALL_INJURY", json={"priority": "HIGH"}, headers=H(c, "admin"))     # the same value again: nothing to audit
    assert len(rule_audit(c)) == 1
    assert c.put("/api/admin/rules/priority/FALL_INJURY", json={"priority": "URGENT"}, headers=H(c, "admin")).status_code == 422
    assert c.put("/api/admin/rules/priority/NOPE", json={"priority": "HIGH"}, headers=H(c, "admin")).status_code == 422


def test_only_the_admin_changes_the_rules_and_dispatch_may_read_them():
    c = fresh_client()
    for user in ("asha", "vikram", "dr.rao", "auditor", "B-EC-1", "hosp-7", "demo-app"):
        assert c.put("/api/admin/rules/priority/OTHER", json={"priority": "HIGH"}, headers=H(c, user)).status_code == 403, user
    assert c.get("/api/rules", headers=H(c, "asha")).json()["priority"]["OTHER"] == "NORMAL"


def test_the_customer_app_can_send_a_type_but_never_sees_it_back_and_the_auditor_does_not_either():
    c = fresh_client()
    reg = c.post("/api/app/register", json={"registration_key": "dev-registration-key"}, headers={})
    install = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    r = c.post("/api/cases", json={**SOS, "emergency_type": "CHEST_PAIN", "description": SECRET}, headers=install)
    assert r.status_code == 201 and r.json()["priority"] == "CRITICAL"                           # priority is a customer-screen field
    text = json.dumps(r.json()) + json.dumps(c.get("/api/cases", headers=install).json())
    assert "CHEST" not in text.upper() and "emergency" not in text and "auto" not in text
    cid = r.json()["id"]
    audit = c.get(f"/api/cases/{cid}", headers=H(c, "auditor")).json()
    assert audit["emergency_type"] is None
    [event] = [e for e in audit["events"] if e["kind"] == "AUTO_PRIORITY"]
    assert "chest" not in event["note"].lower()
    feed = c.get("/api/audit-log", params={"case_code": r.json()["code"], "page_size": 100}, headers=H(c, "auditor")).json()
    assert "chest" not in json.dumps(feed).lower()
    assert c.get(f"/api/cases/{cid}", headers=H(c, "asha")).json()["emergency_type"] == "CHEST_PAIN"


def test_the_volume_report_counts_auto_prioritised_cases_and_how_often_dispatch_changed_them():
    c = fresh_client()
    a, b, d = (sos(c, emergency_type="CHEST_PAIN", lat=12.90), sos(c, emergency_type="BURNS", lat=12.93), sos(c, emergency_type="OTHER", lat=12.96))
    manual = sos(c, lat=12.99)
    c.post(f"/api/cases/{a['id']}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))   # confirmed
    c.post(f"/api/cases/{b['id']}/triage", json={"priority": "CRITICAL"}, headers=H(c, "asha"))   # changed (suggested HIGH)
    c.post(f"/api/cases/{manual['id']}/triage", json={"priority": "HIGH"}, headers=H(c, "asha"))  # no suggestion to compare with
    rep = c.get("/api/reports/volume", headers=H(c, "vikram")).json()                            # default period: the last seven days
    table = next(t for t in rep["tables"] if t["name"] == "prioritisation")
    got = {r["measure"]: r for r in table["rows"]}
    assert got["Cases created (share of all cases)"]["cases"] == 4
    assert got["Prioritised automatically (of all cases)"]["cases"] == 3
    assert got["Confirmed by dispatch, unchanged (of auto)"]["cases"] == 1
    assert got["Changed by dispatch (of auto)"]["cases"] == 1 and got["Changed by dispatch (of auto)"]["share_pct"] == pytest.approx(33.3, abs=0.1)
    assert got["Not yet reviewed by dispatch (of auto)"]["cases"] == 1
    assert got["No emergency type, triaged by hand (of all cases)"]["cases"] == 1
    assert d["priority"] == "NORMAL"
    assert "chest" not in json.dumps(rep).lower() and "burns" not in json.dumps(rep).lower()       # counts only, never the types
    csv = c.get("/api/reports/volume", params={"format": "csv", "table": "prioritisation"}, headers=H(c, "vikram"))
    assert csv.status_code == 200 and "Changed by dispatch" in csv.text
