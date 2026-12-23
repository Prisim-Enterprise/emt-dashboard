"""Customer-app installs: registration, own-case access, blocking, SOS abuse limits and the customer's live feed.

Everything goes through the HTTP API. The shared `demo-app` account is a dev convenience and is not used here
except where a test says so.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import config, escalation
from app.db import clock_override, conn
from helpers import SOS, H, fresh_client, responder_ids, table_columns

KEY = config.DEV_APP_KEY
CUSTOMER_FIELDS = {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
SECRET = "SECRET-INSTALL-DATA"


def register(c: TestClient, key: str = KEY):
    return c.post("/api/app/register", json={"registration_key": key}, headers={})


def new_install(c: TestClient) -> dict:
    r = register(c)
    assert r.status_code == 201, r.text
    return {"id": r.json()["install_id"], "h": {"Authorization": f"Bearer {r.json()['access_token']}"}, **r.json()}


def sos(c: TestClient, install: dict, **extra):
    return c.post("/api/cases", json={**SOS, **extra}, headers=install["h"])


def audit_rows(c: TestClient, entity: str) -> list[dict]:
    return [r for r in c.get("/api/admin/audit?limit=100", headers=H(c, "admin")).json() if r["entity"] == entity]


# ---------------------------------------------------------------- registration

def test_an_install_registers_once_with_the_key_and_gets_its_own_token():
    c = fresh_client()
    r = register(c)
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"install_id", "access_token", "token_type", "expires_at"} and body["token_type"] == "bearer"
    assert datetime.fromisoformat(body["expires_at"]) - datetime.now(timezone.utc) > timedelta(days=100)  # long-lived: the app registers once
    h = {"Authorization": f"Bearer {body['access_token']}"}
    me = c.get("/api/me", headers=h).json()
    assert me["role"] == "USER_APP" and me["actor"].startswith("user-app:install-")
    assert "password_hash" not in json.dumps(me)
    # a second install is a different account
    other = new_install(c)
    assert other["install_id"] != body["install_id"]
    assert c.get("/api/me", headers=other["h"]).json()["actor"] != me["actor"]
    # it has no password: nobody can log in as it, whatever they try
    for pw in ("!", "change-me-dev", "x" * 20):
        assert c.post("/api/auth/login", json={"username": me["username"], "password": pw}, headers={}).status_code == 401
    # the SOS carries the install's actor, and the case remembers who created it
    case = sos(c, {"h": h}).json()
    events = c.get(f"/api/cases/{case['id']}", headers=H(c, "asha")).json()["events"]
    assert events[0]["actor"] == me["actor"]


def test_a_wrong_or_missing_registration_key_is_refused_and_logged():
    c = fresh_client()
    for key in ("wrong-key", KEY + "x", KEY.upper()):
        assert register(c, key).status_code == 403
    assert c.post("/api/app/register", json={}, headers={}).status_code == 422
    assert c.post("/api/app/register", json={"registration_key": ""}, headers={}).status_code == 422
    failed = c.get("/api/audit-log", params={"type": "LOGIN_FAILED"}, headers=H(c, "auditor")).json()["items"]
    assert [i["actor"] for i in failed].count("app-register") == 3
    assert "wrong-key" not in json.dumps(failed)  # the attempted key is never written down


def test_too_many_wrong_keys_from_one_address_are_throttled():
    c = fresh_client()
    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        assert register(c, "guess").status_code == 403
    r = register(c, "guess")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert register(c).status_code == 429  # even the right key waits: the throttle is on the address
    assert c.post("/api/dev/reset", headers=H(c, "admin")).status_code == 200  # a dev reset clears it
    assert register(c).status_code == 201


def test_the_admin_sets_the_registration_key_and_it_is_stored_hashed_and_audited():
    c = fresh_client("admin")
    assert c.get("/api/admin/app").json() == {"registration_key_set": True}
    assert c.put("/api/admin/app/registration-key", json={"key": "too-short"}).status_code == 422
    new_key = "a-brand-new-registration-key"
    assert c.put("/api/admin/app/registration-key", json={"key": new_key}).json() == {"registration_key_set": True}
    assert register(c, KEY).status_code == 403          # the old key stops working for new installs
    assert register(c, new_key).status_code == 201
    stored = conn().execute("SELECT value FROM app_config WHERE key = 'registration_key_hash'").fetchone()["value"]
    assert new_key not in stored and stored.startswith("scrypt$")
    rows = audit_rows(c, "app_registration_key")
    assert rows and rows[0]["actor"] == "admin:admin" and new_key not in json.dumps(rows) and KEY not in json.dumps(rows)
    for who in ("asha", "vikram", "auditor", "demo-app"):
        assert c.put("/api/admin/app/registration-key", json={"key": "another-registration-key"}, headers=H(c, who)).status_code == 403


def test_with_no_key_set_nobody_can_register():
    c = fresh_client("admin")
    conn().execute("DELETE FROM app_config WHERE key = 'registration_key_hash'")
    assert c.get("/api/admin/app").json() == {"registration_key_set": False}
    r = register(c)
    assert r.status_code == 403 and "not open" in r.json()["detail"]


def test_a_token_can_be_refreshed_before_it_runs_out():
    c = fresh_client()
    app = new_install(c)
    r = c.post("/api/auth/refresh", headers=app["h"])
    assert r.status_code == 200 and r.json()["token_type"] == "bearer"
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert c.get("/api/me", headers=fresh).status_code == 200
    assert datetime.fromisoformat(r.json()["expires_at"]) - datetime.now(timezone.utc) > timedelta(days=100)
    staff = c.post("/api/auth/refresh", headers=H(c, "asha")).json()
    assert datetime.fromisoformat(staff["expires_at"]) - datetime.now(timezone.utc) < timedelta(hours=13)  # staff keep the short lifetime
    assert c.post("/api/auth/refresh", headers={"Authorization": ""}).status_code == 401
    assert c.post("/api/auth/refresh", headers={"Authorization": "Bearer nonsense"}).status_code == 401


# ---------------------------------------------------------------- an install reads only what it created

def test_an_install_sees_only_its_own_cases_and_only_the_customer_fields():
    c = fresh_client()
    a, b = new_install(c), new_install(c)
    mine = sos(c, a, caller_name="Ravi Kumar", caller_phone="9845011111", description=SECRET).json()
    theirs = sos(c, b, lat=12.9698, lng=77.7500).json()
    other = c.post("/api/cases", json={**SOS, "lat": 12.9352, "lng": 77.6245}, headers=H(c, "asha")).json()  # dispatcher's own
    own = c.get(f"/api/cases/{mine['id']}", headers=a["h"])
    assert own.status_code == 200 and set(own.json()) == CUSTOMER_FIELDS and own.json()["code"] == mine["code"]
    assert "Ravi" not in own.text and "9845011111" not in own.text and SECRET not in own.text
    assert [x["id"] for x in c.get("/api/cases", headers=a["h"]).json()] == [mine["id"]]
    assert [x["id"] for x in c.get("/api/cases", headers=b["h"]).json()] == [theirs["id"]]
    for cid in (theirs["id"], other["id"]):
        assert c.get(f"/api/cases/{cid}", headers=a["h"]).status_code == 403
    assert c.get("/api/cases/99999", headers=a["h"]).status_code == 404
    # nothing else on the API is reachable
    for method, path in (("GET", f"/api/cases/{mine['id']}/chat"), ("GET", f"/api/cases/{mine['id']}/history"), ("GET", "/api/alerts"), ("GET", "/api/responders"),
                         ("GET", "/api/stats"), ("GET", "/api/reports/tat"), ("GET", "/api/audit-log"), ("GET", "/api/admin/installs"), ("GET", "/api/hospitals"),
                         ("POST", f"/api/cases/{mine['id']}/triage"), ("POST", f"/api/cases/{mine['id']}/vitals"), ("POST", f"/api/cases/{mine['id']}/chat")):
        assert c.request(method, path, json={"priority": "HIGH", "text": "x"}, headers=a["h"]).status_code == 403, (method, path)
    # patient details and feedback only for a case it created
    assert c.post(f"/api/cases/{mine['id']}/patient", json={"name": "Demo Patient"}, headers=a["h"]).status_code == 200
    assert c.post(f"/api/cases/{theirs['id']}/patient", json={"name": "Demo Patient"}, headers=a["h"]).status_code == 403
    assert c.post(f"/api/cases/{theirs['id']}/feedback", json={"rating": 5}, headers=a["h"]).status_code == 403


# ---------------------------------------------------------------- admin: the installs list and blocking

def test_the_admin_sees_installs_and_can_block_and_unblock_one():
    c = fresh_client("admin")
    a, b = new_install(c), new_install(c)
    sos(c, a)
    c.get("/api/me", headers=a["h"])
    listed = {i["id"]: i for i in c.get("/api/admin/installs").json()}
    assert set(listed[a["id"]]) == {"id", "name", "created_at", "last_seen_at", "sos_count", "blocked_at", "blocked_by", "blocked"}
    assert listed[a["id"]]["sos_count"] == 1 and listed[a["id"]]["last_seen_at"] and listed[a["id"]]["blocked"] is False
    assert listed[b["id"]]["sos_count"] == 0 and listed[b["id"]]["last_seen_at"] is None
    assert "password" not in json.dumps(listed) and "token" not in json.dumps(listed)
    assert a["id"] not in [u["id"] for u in c.get("/api/admin/users").json()]  # they have their own page, not the staff list
    # block
    blocked = c.post(f"/api/admin/installs/{a['id']}/block")
    assert blocked.status_code == 200 and blocked.json()["blocked"] is True and blocked.json()["blocked_by"] == "admin:admin"
    for method, path in (("GET", "/api/me"), ("GET", "/api/cases"), ("POST", "/api/cases"), ("POST", "/api/auth/refresh")):
        r = c.request(method, path, json=SOS, headers=a["h"])
        assert r.status_code == 403 and "blocked" in r.json()["detail"], (method, path)
    with c.websocket_connect(f"/ws?token={a['access_token']}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
    assert e.value.code == 4403
    assert sos(c, b).status_code == 201                      # other installs are untouched
    assert [r["action"] for r in audit_rows(c, "app_install")] == ["block"]
    assert c.post(f"/api/admin/installs/{a['id']}/block").json()["blocked"] is True and len(audit_rows(c, "app_install")) == 1  # again: no second audit row
    # unblock
    assert c.post(f"/api/admin/installs/{a['id']}/unblock").json()["blocked"] is False
    assert c.get("/api/me", headers=a["h"]).status_code == 200
    assert c.post("/api/admin/installs/99999/block").status_code == 404
    for who in ("asha", "vikram", "auditor", "dr.rao", "demo-app", "B-EC-1", "hosp-7"):
        assert c.get("/api/admin/installs", headers=H(c, who)).status_code == 403, who
        assert c.post(f"/api/admin/installs/{b['id']}/block", headers=H(c, who)).status_code == 403, who


def test_blocking_ends_an_open_live_feed_at_once():
    c = fresh_client("admin")
    a = new_install(c)
    with c.websocket_connect(f"/ws?token={a['access_token']}") as ws:
        assert c.post(f"/api/admin/installs/{a['id']}/block").status_code == 200
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
    assert e.value.code == 4403


# ---------------------------------------------------------------- SOS abuse limits

def case_events(c, cid):
    return c.get(f"/api/cases/{cid}", headers=H(c, "asha")).json()["events"]


def test_a_second_sos_while_one_is_open_joins_the_open_case():
    c = fresh_client()
    a = new_install(c)
    first = sos(c, a)
    assert first.status_code == 201 and first.json()["attached"] is False
    second = sos(c, a, description="Still here, he is not breathing well", caller_name="Ravi", caller_phone="9845011111")
    assert second.status_code == 200
    body = second.json()
    assert body["attached"] is True and body["id"] == first.json()["id"] and "already have an open emergency" in body["message"]
    assert set(body) == CUSTOMER_FIELDS | {"attached", "message"}
    assert [x["id"] for x in c.get("/api/cases", headers=H(c, "asha")).json()] == [first.json()["id"]]   # still one case
    extra = [e for e in case_events(c, first.json()["id"]) if e["kind"] == "ADDITIONAL_CALLER"]
    assert len(extra) == 1 and extra[0]["actor"] == c.get("/api/me", headers=a["h"]).json()["actor"] and "not breathing well" in extra[0]["note"]
    # another install is not affected
    b = new_install(c)
    assert sos(c, b).status_code == 201
    assert next(i for i in c.get("/api/admin/installs", headers=H(c, "admin")).json() if i["id"] == a["id"])["sos_count"] == 2
    # once the case is over, the next SOS is a new case
    assert c.post(f"/api/cases/{first.json()['id']}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200
    third = sos(c, a)
    assert third.status_code == 201 and third.json()["id"] != first.json()["id"] and third.json()["attached"] is False


def test_the_open_sos_limit_is_a_rule_and_zero_means_no_limit():
    c = fresh_client()
    a = new_install(c)
    admin = H(c, "admin")
    assert c.put("/api/admin/rules/dispatch", json={"max_open_sos_per_install": 2}, headers=admin).status_code == 200
    made = [sos(c, a) for _ in range(3)]
    assert [r.status_code for r in made] == [201, 201, 200]
    assert made[2].json()["id"] in (made[0].json()["id"], made[1].json()["id"])   # joined one of its open cases
    assert c.put("/api/admin/rules/dispatch", json={"max_open_sos_per_install": 0}, headers=admin).status_code == 200
    assert [sos(c, a).status_code for _ in range(2)] == [201, 201]
    assert c.put("/api/admin/rules/dispatch", json={"max_open_sos_per_install": -1}, headers=admin).status_code == 422
    assert c.put("/api/admin/rules/dispatch", json={"max_sos_per_hour_per_install": 1000}, headers=admin).status_code == 422
    rules = c.get("/api/rules", headers=admin).json()["dispatch"]
    assert rules["max_open_sos_per_install"] == 0 and rules["max_sos_per_hour_per_install"] == 5


def test_beyond_the_hourly_limit_the_sos_is_still_created_but_flagged_and_dispatch_is_alerted():
    c = fresh_client()
    a = new_install(c)
    admin = H(c, "admin")
    assert c.put("/api/admin/rules/dispatch", json={"max_open_sos_per_install": 0, "max_sos_per_hour_per_install": 2}, headers=admin).status_code == 200
    made = [sos(c, a) for _ in range(3)]
    assert [r.status_code for r in made] == [201, 201, 201]                          # never dropped
    assert len({r.json()["id"] for r in made}) == 3
    assert "flag" not in json.dumps(made[2].json()).lower() and "limit" not in json.dumps(made[2].json()).lower()  # the customer is not told
    third = made[2].json()["id"]
    flagged = [e for e in case_events(c, third) if e["kind"] == "SOS_RATE_EXCEEDED"]
    assert len(flagged) == 1 and "3 SOS in the last hour (limit 2)" in flagged[0]["note"]
    assert not [e for e in case_events(c, made[0].json()["id"]) if e["kind"] == "SOS_RATE_EXCEEDED"]
    alerts = [x for x in c.get("/api/alerts", headers=H(c, "asha")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"]
    assert len(alerts) == 1 and alerts[0]["case_id"] == third and alerts[0]["roles"] == ["DISPATCH"] and alerts[0]["severity"] == "WARNING"
    assert not [x for x in c.get("/api/alerts", headers=H(c, "vikram")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"]   # dispatch only, until it escalates
    assert sos(c, a).status_code == 201                                                # and the next one is flagged too
    assert len([x for x in c.get("/api/alerts", headers=H(c, "asha")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"]) == 2
    # closing the case clears its alert
    assert c.post(f"/api/cases/{third}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200
    escalation.run_once()
    assert third not in [x["case_id"] for x in c.get("/api/alerts", headers=H(c, "asha")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"]


def test_the_hourly_count_covers_one_hour_and_one_install_and_attached_sos_count_too():
    c = fresh_client()
    a, b = new_install(c), new_install(c)
    admin = H(c, "admin")
    assert c.put("/api/admin/rules/dispatch", json={"max_sos_per_hour_per_install": 2}, headers=admin).status_code == 200   # one open SOS at a time
    long_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    with clock_override(long_ago):
        old = sos(c, a)
        assert old.status_code == 201
    assert c.post(f"/api/cases/{old.json()['id']}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200
    first = sos(c, a)
    assert first.status_code == 201
    second = sos(c, a)                                  # joins the open case, and counts as the 2nd this hour
    third = sos(c, a)                                   # the 3rd this hour: beyond the limit of 2
    assert (second.status_code, third.status_code) == (200, 200)
    kinds = [e["kind"] for e in case_events(c, first.json()["id"])]
    assert kinds.count("ADDITIONAL_CALLER") == 2 and kinds.count("SOS_RATE_EXCEEDED") == 1   # the SOS from two hours ago did not count
    assert sos(c, b).status_code == 201
    assert [x["case_id"] for x in c.get("/api/alerts", headers=H(c, "asha")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"] == [first.json()["id"]]


def test_the_alert_can_be_switched_off_and_the_case_is_still_flagged():
    c = fresh_client()
    a = new_install(c)
    admin = H(c, "admin")
    c.put("/api/admin/rules/dispatch", json={"max_open_sos_per_install": 0, "max_sos_per_hour_per_install": 1}, headers=admin)
    assert c.put("/api/admin/alert-settings/SOS_RATE_EXCEEDED", json={"enabled": False, "roles": ["DISPATCH"]}, headers=admin).status_code == 200
    sos(c, a)
    r = sos(c, a)
    assert r.status_code == 201
    assert [e for e in case_events(c, r.json()["id"]) if e["kind"] == "SOS_RATE_EXCEEDED"]
    assert not [x for x in c.get("/api/alerts", headers=H(c, "asha")).json() if x["alert_type"] == "SOS_RATE_EXCEEDED"]


def test_install_data_is_only_what_each_sos_already_carries():
    c = fresh_client()
    a = new_install(c)
    sos(c, a)
    cols = set(table_columns("app_installs"))
    assert cols == {"user_id", "created_at", "last_seen_at", "sos_count", "blocked_at", "blocked_by"}      # no device, ip or location columns
    assert set(table_columns("install_sos")) == {"id", "install_id", "at", "case_id", "attached"}
    user = conn().execute("SELECT username, display_name FROM users WHERE id = ?", (a["id"],)).fetchone()
    assert user["display_name"] == "App install" and user["username"].startswith("install-")


# ---------------------------------------------------------------- the customer's live feed

def read_until(ws, done):
    """Messages until one satisfies `done` (the last one is included)."""
    out = []
    while True:
        m = ws.receive_json()
        out.append(m)
        if done(m):
            return out


def test_the_customer_feed_carries_only_its_own_cases_in_customer_fields():
    c = fresh_client()
    a, b = new_install(c), new_install(c)
    ids = responder_ids(c)
    asha, doctor = H(c, "asha"), H(c, "dr.rao")
    with c.websocket_connect(f"/ws?token={a['access_token']}") as wa, c.websocket_connect(f"/ws?token={b['access_token']}") as wb:
        theirs = sos(c, b, caller_phone="9845022222", description=f"{SECRET}-theirs").json()
        mine = sos(c, a, caller_name="Ravi Kumar", caller_phone="9845011111", description=f"{SECRET}-mine",
                   patient={"name": "Demo Patient", "conditions": f"{SECRET}-cond"}).json()
        other = c.post("/api/cases", json={**SOS, "lat": 12.9352, "lng": 77.6245, "description": f"{SECRET}-dispatch"}, headers=asha).json()
        # activity on all three cases: triage, assign, chat, guidance, assessment, an alert, a responder moving
        for cid in (mine["id"], theirs["id"], other["id"]):
            c.post(f"/api/cases/{cid}/triage", json={"priority": "HIGH"}, headers=asha)
        for cid in (mine["id"], theirs["id"], other["id"]):
            c.post(f"/api/cases/{cid}/chat", json={"text": f"{SECRET}-chat"}, headers=asha)
            c.post(f"/api/cases/{cid}/guidance", json={"text": f"{SECRET}-guidance"}, headers=doctor)
            c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=asha)
        c.post(f"/api/cases/{mine['id']}/clinical", json={"assessment_note": f"{SECRET}-assessment"}, headers=asha)
        c.put("/api/admin/rules/dispatch", json={"bed_stale_min": 100}, headers=H(c, "admin"))
        c.post(f"/api/responders/{ids['B-EC-1']}/location", json={"lat": 12.9, "lng": 77.6}, headers=H(c, "B-EC-1"))
        # the sentinel: its own case is cancelled, so the feed ends with a message we can recognise
        assert c.post(f"/api/cases/{mine['id']}/transition", json={"to": "CANCELLED"}, headers=asha).status_code == 200
        got_a = read_until(wa, lambda m: m["type"] == "case" and m["case"]["status"] == "CANCELLED")
        assert c.post(f"/api/cases/{theirs['id']}/transition", json={"to": "CANCELLED"}, headers=asha).status_code == 200
        got_b = read_until(wb, lambda m: m["type"] == "case" and m["case"]["status"] == "CANCELLED")
    for got, own in ((got_a, mine), (got_b, theirs)):
        assert got and {m["type"] for m in got} == {"case", "notification"}                  # no chat, alert, responder, stats, config, hospital
        cases = [m["case"] for m in got if m["type"] == "case"]
        assert {x["id"] for x in cases} == {own["id"]}                                      # only its own case
        assert all(set(x) == CUSTOMER_FIELDS for x in cases)
        assert {m["notification"]["route"] for m in got if m["type"] == "notification"} == {f"/tracking/{own['id']}"}  # and its own inbox
        text = json.dumps(got)
        for leaked in (SECRET, "9845011111", "9845022222", "Ravi", "Demo Patient", "caller", "patient", "vitals", "guidance", "hospital", "created_by", "events"):
            assert leaked not in text, leaked
    got_a = [m for m in got_a if m["type"] == "case"]
    assert any(m["case"]["bike"] for m in got_a)                       # the assigned bike shows: code, ETA, crew and contact
    open_bike = {"code", "eta_min", "crew_name", "contact_phone", "registration_no", "lat", "lng"}
    assert all(set(m["case"]["bike"]) == open_bike for m in got_a if m["case"]["bike"] and m["case"]["status"] != "CANCELLED")
    assert got_a[-1]["case"]["status"] == "CANCELLED"


def test_the_customer_feed_needs_a_valid_token():
    c = fresh_client()
    a = new_install(c)
    for url in ("/ws", "/ws?token=nonsense"):
        with c.websocket_connect(url) as ws:
            with pytest.raises(WebSocketDisconnect) as e:
                ws.receive_text()
        assert e.value.code == 4401
    with c.websocket_connect(f"/ws?token={a['access_token']}"):
        pass


def test_waiting_is_not_extended_by_attempts_made_while_throttled():
    c = fresh_client()
    base = conn().execute("SELECT COALESCE(MAX(id), 0) AS n FROM auth_events").fetchone()["n"]  # the log outlives resets: look only at this test's rows
    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        assert register(c, "guess").status_code == 403
    first = register(c, "guess")
    waits = [int(first.headers["retry-after"])]
    for _ in range(5):  # a client that keeps hammering
        r = register(c, "guess")
        assert r.status_code == 429
        waits.append(int(r.headers["retry-after"]))
    assert max(waits) <= config.REGISTRATION_WINDOW_MIN * 60 and waits == sorted(waits, reverse=True)  # only ever shrinks
    reasons = [i["reason"] for i in conn().execute("SELECT reason FROM auth_events WHERE username = 'app-register' AND id > ?", (base,)).fetchall()]
    assert reasons.count("REGISTRATION_THROTTLED") == 6 and reasons.count("BAD_REGISTRATION_KEY") == config.REGISTRATION_FAILS_PER_IP


def test_the_limit_is_counted_in_the_shared_log_so_a_restart_does_not_forget_it():
    from app import auth

    c = fresh_client()
    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        assert register(c, "guess").status_code == 403
    auth_memory = getattr(auth, "_reg_failures", None)
    assert auth_memory is None  # no per-process memory is left to forget
    assert register(c).status_code == 429


def test_wrong_keys_age_out_of_the_window():
    c = fresh_client()
    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        assert register(c, "guess").status_code == 403
    assert register(c).status_code == 429
    old = (datetime.now(timezone.utc) - timedelta(minutes=config.REGISTRATION_WINDOW_MIN + 1)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE auth_events SET at = ? WHERE username = 'app-register'", (old,))
    assert register(c).status_code == 201


def test_a_forged_client_address_header_is_ignored_outside_vercel(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    c = fresh_client()
    for n in range(config.REGISTRATION_FAILS_PER_IP):  # each guess claims to come from somewhere new
        assert c.post("/api/app/register", json={"registration_key": "guess"}, headers={"x-vercel-forwarded-for": f"203.0.113.{n}"}).status_code == 403
    r = c.post("/api/app/register", json={"registration_key": "guess"}, headers={"x-vercel-forwarded-for": "198.51.100.7", "x-forwarded-for": "198.51.100.8"})
    assert r.status_code == 429  # the real connection address was counted every time


def test_on_vercel_each_customer_address_has_its_own_limit_and_a_correct_key_works_from_another_address(monkeypatch):
    c = fresh_client()
    monkeypatch.setenv("VERCEL", "1")  # after start-up: a dev server refuses to start on Vercel (test_production_config.py)
    base = conn().execute("SELECT COALESCE(MAX(id), 0) AS n FROM auth_events").fetchone()["n"]  # the log outlives resets: look only at this test's rows

    def attempt(key, ip):
        return c.post("/api/app/register", json={"registration_key": key}, headers={"x-vercel-forwarded-for": ip})

    for _ in range(config.REGISTRATION_FAILS_PER_IP):
        assert attempt("guess", "203.0.113.5").status_code == 403
    assert attempt("guess", "203.0.113.5").status_code == 429
    assert attempt(KEY, "203.0.113.5").status_code == 429  # the attacker's address waits ...
    assert attempt(KEY, "198.51.100.9").status_code == 201  # ... and nobody else is affected
    assert attempt(KEY, "198.51.100.9, 10.0.0.1").status_code == 201  # the first address in the list is the client's
    ips = {r["ip"] for r in conn().execute("SELECT ip FROM auth_events WHERE id > ? AND (username = 'app-register' OR reason = 'APP_REGISTERED')", (base,)).fetchall()}
    assert {"203.0.113.5", "198.51.100.9"} <= ips and "testclient" not in ips  # the proxy's own address is never what is counted


def test_the_throttle_reset_marker_never_appears_in_the_audit_feed_as_a_sign_in():
    c = fresh_client()  # its dev reset writes the markers
    c.post("/api/auth/otp/request", json={"phone": "9000000001"}, headers={"Authorization": ""})  # counted as CODE_ASKED
    for reason in ("REGISTRATION_THROTTLE_RESET", "THROTTLE_RESET", "CODE_ASKED"):
        assert conn().execute("SELECT COUNT(*) AS n FROM auth_events WHERE reason = ?", (reason,)).fetchone()["n"] >= 1
    for kind in (None, "LOGIN", "LOGIN_FAILED"):
        feed = json.dumps(c.get("/api/audit-log", params={"type": kind} if kind else {}, headers=H(c, "auditor")).json())
        assert "THROTTLE_RESET" not in feed and "CODE_ASKED" not in feed
    shown = c.get("/api/audit-log", params={"type": "LOGIN", "actor": "app-register"}, headers=H(c, "auditor")).json()
    assert shown["total"] == 0 and shown["items"] == []  # the count leaves it out too
