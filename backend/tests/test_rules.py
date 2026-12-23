"""SLA and dispatch rules stored in the database, and the alert settings store."""

from datetime import datetime, timedelta, timezone

from app.db import conn
from helpers import SOS, fresh_client


def admin():
    return fresh_client("admin")


def _backdate(case_id: int, minutes: float) -> None:
    """Pretend the SOS arrived `minutes` ago. This is the one place these tests touch the database directly:
    there is no API to change history, and waiting minutes in a test is not an option."""
    then = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE cases SET created_at = ? WHERE id = ?", (then, case_id))


def test_rules_are_seeded_from_config_defaults():
    c = admin()
    rules = c.get("/api/rules").json()
    assert set(rules["sla"]) == {"CRITICAL", "HIGH", "NORMAL"}
    for priority in rules["sla"].values():
        assert priority == {"assign_min": 2.0, "on_scene_min": 8.0}          # config.py's SLA_* placeholders
    assert rules["dispatch"] == {"accept_timeout_sec": 60.0, "min_bikes_per_area": 3.0, "auto_reassign": 1.0,
                                 "duplicate_radius_m": 200.0, "duplicate_window_min": 10.0,
                                 "hospital_response_timeout_min": 3.0, "bed_stale_min": 120.0,
                                 "shift1_start_hour": 6.0, "shift2_start_hour": 14.0, "shift3_start_hour": 22.0,
                                 "max_open_sos_per_install": 1.0, "max_sos_per_hour_per_install": 5.0,
                                 "doctor_decision_timeout_sec": 0.0}


def test_sla_block_and_stats_use_the_rule_for_each_cases_priority():
    c = admin()
    for priority, assign, scene in (("CRITICAL", 1, 2), ("HIGH", 30, 60), ("NORMAL", 90, 120)):
        r = c.put(f"/api/admin/rules/sla/{priority}", json={"assign_min": assign, "on_scene_min": scene})
        assert r.status_code == 200 and r.json() == {"priority": priority, "assign_min": assign, "on_scene_min": scene}

    urgent = c.post("/api/cases", json={**SOS, "priority": "CRITICAL"}).json()
    routine = c.post("/api/cases", json={**SOS, "priority": "HIGH"}).json()
    plain = c.post("/api/cases", json=SOS).json()                                  # NORMAL until triaged
    for case in (urgent, routine, plain):
        _backdate(case["id"], 10)                                                 # all three are 10 minutes old

    sla = {n: c.get(f"/api/cases/{x['id']}").json()["sla"] for n, x in (("urgent", urgent), ("routine", routine), ("plain", plain))}
    assert (sla["urgent"]["assign_target_min"], sla["urgent"]["on_scene_target_min"]) == (1, 2)
    assert (sla["routine"]["assign_target_min"], sla["routine"]["on_scene_target_min"]) == (30, 60)
    assert (sla["plain"]["assign_target_min"], sla["plain"]["on_scene_target_min"]) == (90, 120)
    # Ten minutes in: only the critical case has breached its (stricter) targets.
    assert sla["urgent"]["assign_breached"] and sla["urgent"]["on_scene_breached"]
    assert not sla["routine"]["assign_breached"] and not sla["plain"]["assign_breached"]

    stats = c.get("/api/stats").json()
    assert stats["sla_breaches_active"] == 1
    assert stats["sla_targets"]["CRITICAL"] == {"assign_min": 1, "on_scene_min": 2}
    assert stats["sla_targets"]["NORMAL"] == {"assign_min": 90, "on_scene_min": 120}
    # The list endpoint the dashboard uses carries the same per-priority targets.
    listed = {x["id"]: x["sla"]["assign_target_min"] for x in c.get("/api/cases").json()}
    assert listed == {urgent["id"]: 1, routine["id"]: 30, plain["id"]: 90}

    # Re-prioritising moves the case onto the other rule; editing a rule takes effect at once.
    c.post(f"/api/cases/{urgent['id']}/triage", json={"priority": "NORMAL"})
    assert c.get(f"/api/cases/{urgent['id']}").json()["sla"]["assign_target_min"] == 90
    assert c.get("/api/stats").json()["sla_breaches_active"] == 0
    c.put("/api/admin/rules/sla/HIGH", json={"assign_min": 5, "on_scene_min": 8})
    assert c.get("/api/stats").json()["sla_breaches_active"] == 1                 # the HIGH case (10 min old) now breaches


def test_sla_rule_validation():
    c = admin()
    for body in ({"assign_min": 0, "on_scene_min": 5}, {"assign_min": -1, "on_scene_min": 5}, {"assign_min": 2},
                 {"assign_min": 2, "on_scene_min": 5000}, {"assign_min": "soon", "on_scene_min": 5}):
        assert c.put("/api/admin/rules/sla/HIGH", json=body).status_code == 422, body
    r = c.put("/api/admin/rules/sla/HIGH", json={"assign_min": 10, "on_scene_min": 5})
    assert r.status_code == 400 and "cannot be shorter" in r.json()["detail"]
    assert c.put("/api/admin/rules/sla/URGENT", json={"assign_min": 1, "on_scene_min": 2}).status_code == 422
    assert c.get("/api/rules").json()["sla"]["HIGH"] == {"assign_min": 2.0, "on_scene_min": 8.0}   # unchanged


def test_dispatch_settings_are_editable_and_validated():
    c = admin()
    r = c.put("/api/admin/rules/dispatch", json={"accept_timeout_sec": 90})
    assert r.status_code == 200 and r.json() == {"accept_timeout_sec": 90.0, "min_bikes_per_area": 3.0, "auto_reassign": 1.0,
                                 "duplicate_radius_m": 200.0, "duplicate_window_min": 10.0,
                                 "hospital_response_timeout_min": 3.0, "bed_stale_min": 120.0,
                                 "shift1_start_hour": 6.0, "shift2_start_hour": 14.0, "shift3_start_hour": 22.0,
                                 "max_open_sos_per_install": 1.0, "max_sos_per_hour_per_install": 5.0,
                                 "doctor_decision_timeout_sec": 0.0}  # partial update
    assert c.get("/api/rules").json()["dispatch"]["accept_timeout_sec"] == 90
    for body in ({}, {"accept_timeout_sec": 1}, {"accept_timeout_sec": 99999}, {"min_bikes_per_area": -1}, {"min_bikes_per_area": 99}):
        assert c.put("/api/admin/rules/dispatch", json=body).status_code == 422, body
    # The minimum feeds the coverage flag.
    assert "Jayanagar" not in c.get("/api/stats").json()["coverage_gaps"]
    c.put("/api/admin/rules/dispatch", json={"min_bikes_per_area": 4})            # every area has 3 bikes
    assert len(c.get("/api/stats").json()["coverage_gaps"]) == 10
    assert all(a["coverage_gap"] for a in c.get("/api/areas").json())


def test_alert_settings_store_and_validate():
    c = admin()
    alerts = {a["alert_type"]: a for a in c.get("/api/alert-settings").json()}
    assert set(alerts) == {"NEW_CRITICAL_SOS", "SLA_ASSIGN_BREACH", "SLA_ON_SCENE_BREACH", "NO_RESPONDER_AVAILABLE", "ACCEPT_TIMEOUT", "POSSIBLE_DUPLICATE",
                      "HOSPITAL_DECLINED", "HOSPITAL_NO_RESPONSE", "SOS_RATE_EXCEEDED",
                      "DOCTOR_DECISION_NEEDED", "DOCTOR_NO_RESPONSE", "AMBULANCE_NEEDED", "RESPONDER_SOS", "BIKE_DECLINED",
                                                  "AMBULANCE_LOCATION_OFF", "AMBULANCE_NOT_TRACKED"}
    assert alerts["NEW_CRITICAL_SOS"] == {
        "alert_type": "NEW_CRITICAL_SOS", "enabled": True, "roles": ["DISPATCH", "OPERATIONS"],
        "escalate_after_minutes": 2.0, "escalate_to_roles": ["OPERATIONS", "ADMIN"],   # placeholders
    }

    ok = c.put("/api/admin/alert-settings/SLA_ASSIGN_BREACH", json={"enabled": True, "roles": ["OPERATIONS", "ADMIN", "ADMIN"]})
    assert ok.status_code == 200 and ok.json()["roles"] == ["ADMIN", "OPERATIONS"]    # de-duplicated, sorted
    off = c.put("/api/admin/alert-settings/ACCEPT_TIMEOUT", json={"enabled": False, "roles": []})
    assert off.status_code == 200 and off.json()["enabled"] is False
    stored = {a["alert_type"]: a for a in c.get("/api/alert-settings").json()}
    assert stored["SLA_ASSIGN_BREACH"]["roles"] == ["ADMIN", "OPERATIONS"] and stored["ACCEPT_TIMEOUT"]["enabled"] is False

    assert c.put("/api/admin/alert-settings/SLA_ASSIGN_BREACH", json={"enabled": True, "roles": []}).status_code == 400   # nobody to tell
    assert c.put("/api/admin/alert-settings/SLA_ASSIGN_BREACH", json={"enabled": True, "roles": ["RESPONDER"]}).status_code == 422
    assert c.put("/api/admin/alert-settings/SLA_ASSIGN_BREACH", json={"enabled": True, "roles": ["CEO"]}).status_code == 422
    assert c.put("/api/admin/alert-settings/MADE_UP", json={"enabled": True, "roles": ["ADMIN"]}).status_code == 404
    assert c.put("/api/admin/alert-settings/SLA_ASSIGN_BREACH", json={"roles": ["ADMIN"]}).status_code == 422
    assert {a["alert_type"]: a for a in c.get("/api/alert-settings").json()}["SLA_ASSIGN_BREACH"]["roles"] == ["ADMIN", "OPERATIONS"]
