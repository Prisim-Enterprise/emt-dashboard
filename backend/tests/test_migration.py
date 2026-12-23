"""A database created by the previous version (division and specialties as text columns) is upgraded in place at
startup, keeping every row. The upgraded database is then checked through the HTTP API."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.permissions import Role
from app.security import hash_password
from helpers import PASSWORD

# The schema as it was before master data (tables copied from the previous version of db.py).
OLD_SCHEMA = f"""
CREATE TABLE areas (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, division TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL);
CREATE TABLE hospitals (id INTEGER PRIMARY KEY, name TEXT NOT NULL, area_id INTEGER NOT NULL REFERENCES areas(id),
    lat REAL NOT NULL, lng REAL NOT NULL, beds_available INTEGER NOT NULL DEFAULT 0, specialties TEXT NOT NULL DEFAULT '');
CREATE TABLE responders (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, type TEXT NOT NULL CHECK (type IN ('BIKE', 'AMBULANCE')),
    area_id INTEGER NOT NULL REFERENCES areas(id), lat REAL NOT NULL, lng REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'BUSY', 'OFFLINE')),
    current_case_id INTEGER REFERENCES cases(id), last_seen TEXT NOT NULL);
CREATE TABLE cases (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, status TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'NORMAL',
    source TEXT NOT NULL DEFAULT 'APP', caller_name TEXT, caller_phone TEXT, description TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL, lng REAL NOT NULL, area_id INTEGER REFERENCES areas(id), bike_id INTEGER REFERENCES responders(id),
    ambulance_id INTEGER REFERENCES responders(id), hospital_id INTEGER REFERENCES hospitals(id),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT);
CREATE TABLE case_events (id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), at TEXT NOT NULL,
    from_status TEXT, to_status TEXT NOT NULL, actor TEXT NOT NULL, note TEXT);
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    responder_id INTEGER REFERENCES responders(id), hospital_id INTEGER REFERENCES hospitals(id),
    failed_attempts INTEGER NOT NULL DEFAULT 0, locked_until TEXT, created_at TEXT NOT NULL, last_login_at TEXT);
CREATE TABLE auth_events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, username TEXT NOT NULL, user_id INTEGER,
    success INTEGER NOT NULL, reason TEXT NOT NULL, ip TEXT);
"""

TS = "2026-01-05T10:00:00.000+00:00"


def make_old_database() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.executescript(OLD_SCHEMA)
    c.executemany("INSERT INTO areas (id, name, division, lat, lng) VALUES (?, ?, ?, ?, ?)", [
        (1, "Jayanagar", "South", 12.925, 77.5838), (2, "Koramangala", "South", 12.9352, 77.6245),
        (3, "Hebbal", "North", 13.0358, 77.597), (4, "Odd Area", "Cantonment", 12.98, 77.60),
    ])
    c.executemany("INSERT INTO hospitals (id, name, area_id, lat, lng, beds_available, specialties) VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (1, "Old Hospital One", 1, 12.93, 77.58, 6, "Trauma,Cardiac,General"),
        (2, "Old Hospital Two", 3, 13.04, 77.59, 2, " Neuro , General,,"),    # untidy text survives the conversion
        (3, "Old Hospital Three", 2, 12.93, 77.62, 0, ""),
    ])
    c.executemany("INSERT INTO responders (id, code, type, area_id, lat, lng, status, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
        (1, "B-OLD-1", "BIKE", 1, 12.93, 77.58, "AVAILABLE", TS), (2, "B-OLD-2", "BIKE", 1, 12.93, 77.59, "BUSY", TS),
        (3, "AMB-OLD", "AMBULANCE", 2, 12.93, 77.62, "AVAILABLE", TS),
    ])
    c.execute("INSERT INTO cases (id, code, status, priority, lat, lng, area_id, bike_id, hospital_id, created_at, updated_at) "
              "VALUES (1, 'EMT-260105-0001', 'BIKE_ASSIGNED', 'CRITICAL', 12.926, 77.585, 1, 2, 1, ?, ?)", (TS, TS))
    c.execute("UPDATE responders SET current_case_id = 1 WHERE id = 2")
    c.execute("INSERT INTO case_events (case_id, at, from_status, to_status, actor, note) VALUES (1, ?, NULL, 'NEW', 'user-app:demo-app', 'SOS')", (TS,))
    c.execute("INSERT INTO users (id, username, display_name, password_hash, role, created_at) VALUES (1, 'oldadmin', 'Old Admin', ?, ?, ?)",
              (hash_password(PASSWORD), Role.ADMIN.value, TS))
    c.execute("INSERT INTO auth_events (at, username, user_id, success, reason) VALUES (?, 'oldadmin', 1, 1, 'OK')", (TS,))
    return c


@pytest.fixture()
def old_db(monkeypatch):
    old = make_old_database()
    monkeypatch.setattr(db, "_conn", old)        # the app now talks to the old-shaped database
    yield old
    old.close()


def test_old_database_is_upgraded_in_place_without_losing_data(old_db):
    with TestClient(app) as c:                   # startup runs init_db -> migrate
        token = c.post("/api/auth/login", json={"username": "oldadmin", "password": PASSWORD}).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        assert c.get("/api/me", headers=h).json()["role"] == "ADMIN"           # existing users and hashes untouched

        # Divisions were created from the distinct division text, and every area kept its division.
        divisions = {d["name"] for d in c.get("/api/divisions", headers=h).json()}
        assert divisions == {"South", "North", "Cantonment"}
        areas = {a["name"]: a["division"] for a in c.get("/api/areas", headers=h).json()}
        assert areas == {"Jayanagar": "South", "Koramangala": "South", "Hebbal": "North", "Odd Area": "Cantonment"}

        # Hospitals kept their data; specialties text became rows (blanks and spaces cleaned up).
        hospitals = {x["name"]: x for x in c.get("/api/hospitals", headers=h).json()}
        assert hospitals["Old Hospital One"]["beds_available"] == 6
        assert hospitals["Old Hospital One"]["specialties"] == "Cardiac,General,Trauma"
        assert [s["name"] for s in hospitals["Old Hospital Two"]["specialty_list"]] == ["General", "Neuro"]
        assert hospitals["Old Hospital Three"]["specialty_list"] == [] and hospitals["Old Hospital Three"]["specialties"] == ""
        assert all(x["active"] == 1 and x["partner"] == 0 and x["phone"] is None for x in hospitals.values())
        assert {s["name"] for s in c.get("/api/specialties", headers=h).json()} == {"Trauma", "Cardiac", "General", "Neuro"}

        # Fleet and cases are intact, with the new fields defaulted.
        fleet = {r["code"]: r for r in c.get("/api/responders", headers=h).json()}
        assert set(fleet) == {"B-OLD-1", "B-OLD-2", "AMB-OLD"} and fleet["B-OLD-2"]["status"] == "BUSY"
        assert all(r["active"] == 1 and r["operator"] == "OWN" and r["registration_no"] is None for r in fleet.values())
        case = c.get("/api/cases/1", headers=h).json()
        assert case["code"] == "EMT-260105-0001" and case["bike_code"] == "B-OLD-2" and case["hospital_name"] == "Old Hospital One"
        assert case["area"] == "Jayanagar" and case["ward_id"] is None and len(case["events"]) == 1
        # It uses the rule for its priority (CRITICAL), which was seeded from the defaults.
        assert case["sla"]["assign_target_min"] == 2.0

        # The legacy columns are gone, the audit/login history stays, and the new rules exist.
        assert "division" not in {r[1] for r in old_db.execute("PRAGMA table_info(areas)")}
        assert "specialties" not in {r[1] for r in old_db.execute("PRAGMA table_info(hospitals)")}
        assert old_db.execute("SELECT COUNT(*) FROM auth_events").fetchone()[0] >= 1
        assert c.get("/api/rules", headers=h).json()["sla"]["HIGH"] == {"assign_min": 2.0, "on_scene_min": 8.0}
        assert len(c.get("/api/alert-settings", headers=h).json()) == 16
        assert c.get("/api/users" if False else "/api/admin/users", headers=h).json()[0]["must_change_password"] is False

        # The upgraded database accepts the new features.
        ward = c.post("/api/admin/wards", json={"area_id": 1, "name": "W1", "number": 1}, headers=h)
        assert ward.status_code == 201
        new_area = c.post("/api/admin/areas", json={"name": "Brand New", "division_id": 1, "lat": 12.9, "lng": 77.6}, headers=h)
        assert new_area.status_code == 201                                      # the dropped NOT NULL column no longer blocks inserts
        assert c.post("/api/admin/hospitals", json={"name": "H4", "area_id": 1, "lat": 12.93, "lng": 77.58, "specialty_ids": [1]}, headers=h).status_code == 201


def test_migration_is_idempotent(old_db):
    with TestClient(app):
        pass
    snapshot = {t: old_db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("areas", "divisions", "hospital_specialties", "specialties", "sla_rules")}
    with TestClient(app):                         # a second start changes nothing and does not fail
        pass
    again = {t: old_db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in snapshot}
    assert again == snapshot and snapshot["divisions"] == 3 and snapshot["sla_rules"] == 3


def test_a_failed_migration_rolls_back_completely(old_db, monkeypatch):
    original = db._add_column

    def boom(c, table, column, ddl):
        if column == "partner_id":                # fail late, after the earlier steps have already run
            raise RuntimeError("simulated failure")
        return original(c, table, column, ddl)

    old_db.executescript(db.SCHEMA)               # what init_db does before migrating: the new tables are created
    old_db.executescript(db.AUTH_SCHEMA)
    monkeypatch.setattr(db, "_add_column", boom)
    with pytest.raises(RuntimeError):
        db.migrate(old_db)
    assert "division" in {r[1] for r in old_db.execute("PRAGMA table_info(areas)")}        # nothing half-converted
    assert old_db.execute("SELECT COUNT(*) FROM divisions").fetchone()[0] == 0
    assert old_db.execute("SELECT COUNT(*) FROM areas").fetchone()[0] == 4


def test_the_old_sla_breach_alert_setting_becomes_the_two_new_types():
    """A database from the previous version has one SLA_BREACH setting; its choices carry over to both new types."""
    old = make_old_database()
    old.executescript(
        "CREATE TABLE alert_settings (alert_type TEXT PRIMARY KEY, enabled INTEGER NOT NULL, roles TEXT NOT NULL);"
        "INSERT INTO alert_settings VALUES ('SLA_BREACH', 0, '[\"AUDITOR\"]'), ('ACCEPT_TIMEOUT', 1, '[\"DISPATCH\"]');"
    )
    old.executescript(db.SCHEMA)
    old.executescript(db.AUTH_SCHEMA)
    db.migrate(old)
    db.migrate(old)                                   # and again: idempotent
    rows = {r["alert_type"]: dict(r) for r in old.execute("SELECT * FROM alert_settings")}
    assert "SLA_BREACH" not in rows
    for kind in ("SLA_ASSIGN_BREACH", "SLA_ON_SCENE_BREACH"):
        assert rows[kind]["enabled"] == 0 and rows[kind]["roles"] == '["AUDITOR"]'      # the admin's choice is kept
    assert rows["ACCEPT_TIMEOUT"]["escalate_after_minutes"] == 2 and rows["ACCEPT_TIMEOUT"]["escalate_to_roles"] == '["OPERATIONS","ADMIN"]'
    db.seed_rules(old)
    assert set(r for r in rows) | {"NEW_CRITICAL_SOS", "NO_RESPONDER_AVAILABLE", "POSSIBLE_DUPLICATE",
                                                  "HOSPITAL_DECLINED", "HOSPITAL_NO_RESPONSE", "SOS_RATE_EXCEEDED",
                                                  "DOCTOR_DECISION_NEEDED", "DOCTOR_NO_RESPONSE", "AMBULANCE_NEEDED", "RESPONDER_SOS", "BIKE_DECLINED",
                                                  "AMBULANCE_LOCATION_OFF", "AMBULANCE_NOT_TRACKED"} == {
        r[0] for r in old.execute("SELECT alert_type FROM alert_settings")}


# These build their own SQLite databases (or rely on the SQLite file); the PostgreSQL run skips them.
import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.sqlite_only
