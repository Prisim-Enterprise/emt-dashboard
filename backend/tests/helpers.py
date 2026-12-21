"""Shared test helpers. Everything goes through the HTTP API, except where a test says otherwise."""

import os

from fastapi.testclient import TestClient

from app.db import conn, is_postgres
from app.main import app
from app.permissions import Role

PASSWORD = os.environ["EMT_DEV_PASSWORD"]

SOS = {"lat": 12.9260, "lng": 77.5850, "description": "Elderly man collapsed", "source": "APP"}

# One demo account per role. The responder and hospital accounts are far from the SOS used in tests
# (Jayanagar), so they are never the ones assigned or routed to unless a test arranges it.
USERS = {
    Role.ADMIN: "admin",
    Role.DISPATCH: "asha",
    Role.OPERATIONS: "vikram",
    Role.DOCTOR: "dr.rao",
    Role.AUDITOR: "auditor",
    Role.USER_APP: "demo-app",
    Role.RESPONDER: "B-EC-1",
    Role.HOSPITAL: "hosp-7",
}


def token(c: TestClient, username: str, password: str = PASSWORD) -> str:
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def H(c: TestClient, username: str) -> dict:
    """Authorization header for a demo account."""
    return {"Authorization": f"Bearer {token(c, username)}"}


def fresh_client(default_user: str = "asha") -> TestClient:
    """A client on a freshly reset database, authenticated as `default_user` unless a call overrides it."""
    c = TestClient(app)
    c.__enter__()  # runs lifespan -> init_db
    assert c.post("/api/dev/reset", headers=H(c, "admin")).status_code == 200
    c.headers.update(H(c, default_user))
    return c


def responder_ids(c: TestClient) -> dict[str, int]:
    return {r["code"]: r["id"] for r in c.get("/api/responders", headers=H(c, "admin")).json()}


# Demo person details: without them nobody may check in or go online.
DETAILS = {"id_type": "AADHAAR", "id_number": "1234", "licence_no": "KA01 20110012345", "licence_expiry": "2099-12-31"}


# Each step: (status reached, endpoint suffix, body). All performed by the dispatcher.
_STEPS = [
    ("TRIAGED", "triage", {"priority": "HIGH"}),
    ("BIKE_ASSIGNED", "assign-bike", {}),
    ("BIKE_EN_ROUTE", "transition", {"to": "BIKE_EN_ROUTE"}),
    ("BIKE_ON_SCENE", "transition", {"to": "BIKE_ON_SCENE"}),
    ("AMBULANCE_REQUESTED", "request-ambulance", {}),
    ("AMBULANCE_ASSIGNED", "assign-ambulance", {}),
    ("AMBULANCE_EN_ROUTE", "transition", {"to": "AMBULANCE_EN_ROUTE"}),
    ("PATIENT_PICKED_UP", "transition", {"to": "PATIENT_PICKED_UP"}),
    ("AT_HOSPITAL", "transition", {"to": "AT_HOSPITAL"}),
    ("HANDED_OVER", "transition", {"to": "HANDED_OVER"}),
    ("CLOSED", "transition", {"to": "CLOSED", "outcome": "TRANSPORTED_ADMITTED"}),
]


def case_in_state(c: TestClient, state: str = "NEW", sos: dict | None = None) -> dict:
    """Create a case and drive it (as the dispatcher) to `state`. Returns the case."""
    dispatch = H(c, USERS[Role.DISPATCH])
    case = c.post("/api/cases", json=sos or SOS, headers=dispatch).json()
    if state == "NEW":
        return case
    for reached, suffix, body in _STEPS:
        r = c.post(f"/api/cases/{case['id']}/{suffix}", json=body, headers=dispatch)
        assert r.status_code == 200, f"{suffix}: {r.text}"
        case = r.json()
        if reached == state:
            return case
    raise AssertionError(f"unknown state {state}")


def table_columns(table: str) -> dict[str, bool]:
    """Column name -> whether an INSERT has to supply it, on SQLite and on PostgreSQL."""
    if not is_postgres():
        return {r["name"]: bool(r["notnull"] and r["dflt_value"] is None and not r["pk"]) for r in conn().execute(f"PRAGMA table_info({table})")}
    rows = conn().execute(
        "SELECT column_name, is_nullable, column_default, is_identity FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    return {r["column_name"]: r["is_nullable"] == "NO" and r["column_default"] is None and r["is_identity"] == "NO" for r in rows}


def insert_many(table: str, columns: list[str], rows: list[tuple], chunk: int = 500) -> None:
    """Multi-row INSERTs: thousands of single-row ones over a network take hours."""
    one = "(" + ",".join("?" * len(columns)) + ")"
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES {','.join([one] * len(part))}"
        conn().execute(sql, [value for row in part for value in row])


def query_plan(sql: str, args: tuple) -> str:
    prefix = "EXPLAIN " if is_postgres() else "EXPLAIN QUERY PLAN "
    return " ".join(str(tuple(r)) for r in conn().execute(prefix + sql, args).fetchall())
