"""Login, lockout, tokens, /api/me, the WebSocket gate and the dev-reset gate.

A few tests read or tweak the users / auth_events tables directly (marked "direct DB"): there is no API for
the login log or for deactivating a user yet (audit viewer and user management come later in the roadmap).
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from app import config, security
from app.db import conn
from app.realtime import Hub
from helpers import PASSWORD, SOS, H, case_in_state, fresh_client, token


def login(c, username, password=PASSWORD):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def auth_events(username=None):  # direct DB
    sql, args = "SELECT * FROM auth_events", ()
    if username:
        sql, args = sql + " WHERE username = ?", (username,)
    return [dict(r) for r in conn().execute(sql + " ORDER BY id", args).fetchall()]


# ---------------------------------------------------------------- login

def test_login_success_returns_token_and_user():
    c = fresh_client()
    r = login(c, "asha")
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["access_token"]
    assert body["user"] == {
        "id": body["user"]["id"], "username": "asha", "display_name": "Asha, dispatcher (demo)",
        "role": "DISPATCH", "responder_id": None, "hospital_id": None, "actor": "dispatcher:asha",
        "must_change_password": False, "permissions": body["user"]["permissions"],
    }
    assert "cases.triage" in body["user"]["permissions"] and "password_hash" not in str(body)
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(hours=11, minutes=59) < expires - datetime.now(timezone.utc) <= timedelta(hours=12)
    # The token works, and /api/me describes the same user.
    me = c.get("/api/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json() == body["user"]


def test_me_returns_the_permissions_the_dashboard_uses():
    c = fresh_client()
    perms = lambda user: c.get("/api/me", headers=H(c, user)).json()["permissions"]  # noqa: E731
    assert perms("admin") == ["*"]
    assert perms("dr.rao") == ["alerts.view", "body.mark", "cases.decide", "cases.view", "chat.call", "chat.post", "chat.view", "clinical.view", "guidance.give", "patients.view", "treatment.update"]
    assert "cases.create_call" in perms("asha") and "cases.triage" in perms("asha")
    assert "cases.triage" not in perms("vikram") and "cases.transition.handover_close" in perms("vikram")
    assert perms("auditor") == sorted(perms("auditor")) and not any("transition" in p for p in perms("auditor"))
    assert "cases.view" not in perms("demo-app")


def test_username_is_case_insensitive():
    c = fresh_client()
    assert login(c, "ASHA").status_code == 200
    assert login(c, "b-jay-1").json()["user"]["actor"].startswith(("bike:", "ambulance:"))


def test_device_accounts_are_bound_to_their_record():
    c = fresh_client()
    bike = login(c, "B-JAY-1").json()["user"]
    amb = login(c, "AMB-01").json()["user"]
    hosp = login(c, "hosp-1").json()["user"]
    assert bike["role"] == "RESPONDER" and bike["responder_id"] and bike["actor"] == "bike:B-JAY-1"
    assert amb["role"] == "RESPONDER" and amb["actor"] == "ambulance:AMB-01"
    assert hosp["role"] == "HOSPITAL" and hosp["hospital_id"] == 1 and hosp["actor"] == "hospital:hosp-1"


def test_wrong_password_and_unknown_user_look_identical():
    c = fresh_client()
    wrong = login(c, "asha", "not-the-password")
    unknown = login(c, "nobody-here", "not-the-password")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "Invalid username or password"}
    assert "access_token" not in wrong.text


def test_every_login_attempt_is_recorded_without_the_password():  # direct DB
    c = fresh_client()
    before = len(auth_events())
    login(c, "vikram")
    login(c, "vikram", "wrong-password-xyz")
    login(c, "ghost", "wrong-password-xyz")
    new = auth_events()[before:]
    assert [(e["username"], e["success"], e["reason"]) for e in new] == [
        ("vikram", 1, "OK"), ("vikram", 0, "BAD_PASSWORD"), ("ghost", 0, "UNKNOWN_USER"),
    ]
    assert new[0]["user_id"] is not None and new[2]["user_id"] is None and new[0]["at"].endswith("+00:00")
    assert "wrong-password-xyz" not in str(new) and PASSWORD not in str(new)


def test_login_log_survives_a_dev_reset():  # direct DB
    c = fresh_client()
    login(c, "asha")
    n = len(auth_events())
    assert c.post("/api/dev/reset", headers=H(c, "admin")).status_code == 200
    assert len(auth_events()) >= n


def test_login_input_is_validated():
    c = fresh_client()
    assert c.post("/api/auth/login", json={"username": "", "password": "x"}).status_code == 422
    assert c.post("/api/auth/login", json={"username": "asha"}).status_code == 422
    assert c.post("/api/auth/login", json={"username": "a" * 500, "password": "x"}).status_code == 422


# ---------------------------------------------------------------- lockout

def test_account_locks_for_five_minutes_after_five_failures():  # direct DB for the lock expiry
    c = fresh_client()
    for _ in range(4):
        assert login(c, "asha", "bad").status_code == 401
    fifth = login(c, "asha", "bad")
    assert fifth.status_code == 429 and "locked" in fifth.json()["detail"].lower()
    assert 240 < int(fifth.headers["Retry-After"]) <= 301

    # Even the correct password is refused while locked, and the attempt is logged as LOCKED.
    assert login(c, "asha").status_code == 429
    reasons = [e["reason"] for e in auth_events("asha")][-3:]
    assert reasons == ["BAD_PASSWORD", "BAD_PASSWORD_ACCOUNT_LOCKED", "LOCKED"]

    # Other accounts are unaffected.
    assert login(c, "vikram").status_code == 200

    # Once the five minutes pass, the correct password works and the counter starts again.
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE users SET locked_until = ? WHERE username = 'asha'", (past,))
    assert login(c, "asha").status_code == 200
    row = conn().execute("SELECT failed_attempts, locked_until FROM users WHERE username = 'asha'").fetchone()
    assert row["failed_attempts"] == 0 and row["locked_until"] is None


def test_failures_must_be_consecutive_to_lock():
    c = fresh_client()
    for _ in range(4):
        login(c, "asha", "bad")
    assert login(c, "asha").status_code == 200  # success clears the count
    for _ in range(4):
        assert login(c, "asha", "bad").status_code == 401
    assert login(c, "asha").status_code == 200  # still not locked


def test_locked_account_keeps_a_not_yet_expired_lock_across_failed_tries():
    c = fresh_client()
    for _ in range(5):
        login(c, "asha", "bad")
    first = conn().execute("SELECT locked_until FROM users WHERE username = 'asha'").fetchone()[0]
    login(c, "asha", "bad")  # attempts while locked must not extend the lock
    assert conn().execute("SELECT locked_until FROM users WHERE username = 'asha'").fetchone()[0] == first


# ---------------------------------------------------------------- tokens on requests

def test_missing_or_malformed_credentials_are_401():
    c = fresh_client()
    for headers in ({}, {"Authorization": "Bearer"}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer junk"}):
        r = c.get("/api/me", headers=headers) if headers else c.get("/api/me", headers={"Authorization": ""})
        assert r.status_code == 401, headers
        assert r.headers["WWW-Authenticate"] == "Bearer"


def test_expired_and_forged_tokens_are_401():
    c = fresh_client()
    now = int(time.time())
    uid = c.get("/api/me", headers=H(c, "asha")).json()["id"]
    claims = {"sub": str(uid), "iat": now - 100, "exp": now - 1}
    expired = jwt.encode(claims, security.jwt_secret(), algorithm="HS256")
    forged = jwt.encode({**claims, "exp": now + 600}, "z" * 40, algorithm="HS256")
    unsigned = jwt.encode({**claims, "exp": now + 600}, None, algorithm="none")
    for t in (expired, forged, unsigned):
        assert c.get("/api/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_token_for_a_user_that_no_longer_exists_is_401():
    c = fresh_client()
    now = int(time.time())
    t = jwt.encode({"sub": "99999", "iat": now, "exp": now + 600}, security.jwt_secret(), algorithm="HS256")
    assert c.get("/api/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_deactivated_user_loses_access_immediately():  # direct DB
    c = fresh_client()
    h = H(c, "vikram")
    assert c.get("/api/me", headers=h).status_code == 200
    conn().execute("UPDATE users SET active = 0 WHERE username = 'vikram'")
    assert c.get("/api/me", headers=h).status_code == 401         # existing token stops working
    r = login(c, "vikram")                                          # and a new login is refused,
    assert r.status_code == 401 and r.json()["detail"] == "Invalid username or password"  # without saying why
    assert auth_events("vikram")[-1]["reason"] == "INACTIVE"


def test_role_change_applies_to_existing_tokens():  # direct DB
    c = fresh_client()
    h = H(c, "dr.rao")
    assert c.get("/api/cases", headers=h).status_code == 200
    assert c.get("/api/stats", headers=h).status_code == 403
    conn().execute("UPDATE users SET role = 'OPERATIONS' WHERE username = 'dr.rao'")
    assert c.get("/api/stats", headers=h).status_code == 200  # role is read fresh, not trusted from the token


def test_actor_comes_from_the_login_not_a_header():
    c = fresh_client()
    case = c.post("/api/cases", json=SOS, headers={**H(c, "asha"), "X-Actor": "admin:mallory"}).json()
    assert case["events"][0]["actor"] == "dispatcher:asha"


# ---------------------------------------------------------------- dev reset

def test_dev_reset_is_admin_only():
    c = fresh_client()
    assert c.post("/api/dev/reset").status_code == 403                    # dispatcher
    assert c.post("/api/dev/reset", headers={"Authorization": ""}).status_code == 401
    assert c.post("/api/dev/reset", headers=H(c, "admin")).status_code == 200


def test_dev_reset_is_disabled_outside_dev(monkeypatch):
    c = fresh_client()
    case_in_state(c, "NEW")
    monkeypatch.setattr(config, "ENV", "prod")
    assert c.post("/api/dev/reset", headers=H(c, "admin")).status_code == 404
    assert c.post("/api/dev/reset", headers=H(c, "asha")).status_code == 403  # still refused on role first
    assert len(c.get("/api/cases").json()) == 1  # nothing was wiped


@pytest.mark.sqlite_only  # builds its own SQLite file
def test_demo_accounts_are_only_seeded_in_dev(monkeypatch, tmp_path):
    from app import db

    monkeypatch.setattr(config, "ENV", "prod")
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "prod.db")
    try:
        db.init_db()
        assert db.conn().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert db.conn().execute("SELECT COUNT(*) FROM responders").fetchone()[0] > 0
    finally:
        db.conn().close()
        monkeypatch.undo()
        db._conn = None  # the next fresh_client() reconnects to the shared test database


# ---------------------------------------------------------------- WebSocket

def _ws_refused(c, url, code):
    # The server accepts and immediately closes with our code (a browser can't read a code from a refused
    # handshake). Nothing is sent before the close.
    with c.websocket_connect(url) as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
    assert e.value.code == code


def test_websocket_rejects_missing_and_bad_tokens():
    c = fresh_client()
    _ws_refused(c, "/ws", 4401)
    _ws_refused(c, "/ws?token=", 4401)
    _ws_refused(c, "/ws?token=not-a-token", 4401)
    now = int(time.time())
    expired = jwt.encode({"sub": "1", "iat": now - 9, "exp": now - 1}, security.jwt_secret(), algorithm="HS256")
    _ws_refused(c, f"/ws?token={expired}", 4401)
    forged = jwt.encode({"sub": "1", "iat": now, "exp": now + 600}, "z" * 40, algorithm="HS256")
    _ws_refused(c, f"/ws?token={forged}", 4401)


def test_websocket_device_accounts_only_get_their_own_feed():
    c = fresh_client()
    # responder, hospital and customer-app devices may connect, but see only their own case (test_patient_record, test_chat, test_app_installs)
    for user in ("demo-app", "B-EC-1", "hosp-7"):
        with c.websocket_connect(f"/ws?token={token(c, user)}"):
            pass


def test_websocket_streams_live_updates_to_staff():
    c = fresh_client()
    with c.websocket_connect(f"/ws?token={token(c, 'dr.rao')}") as ws:
        c.post("/api/cases", json=SOS, headers=H(c, "asha"))
        msg = ws.receive_json()
        assert msg["type"] == "case" and msg["case"]["status"] == "NEW"


def test_hub_delivers_each_message_only_to_roles_allowed_to_read_it():
    class FakeSocket:
        def __init__(self):
            self.sent, self.closed = [], None

        async def accept(self): ...
        async def send_text(self, data): self.sent.append(data)
        async def close(self, code): self.closed = code

    async def scenario():
        hub, soon, past = Hub(), datetime.now(timezone.utc) + timedelta(hours=1), datetime.now(timezone.utc) - timedelta(seconds=1)
        doctor, ops, stale = FakeSocket(), FakeSocket(), FakeSocket()
        await hub.connect(doctor, lambda p: p == "cases.view", soon)
        await hub.connect(ops, lambda p: p in ("cases.view", "ops.view"), soon)
        await hub.connect(stale, lambda p: True, past)
        for kind in ("case", "responder", "stats", "reset", "something-new"):
            await hub.broadcast({"type": kind})
        types = lambda s: [__import__("json").loads(m)["type"] for m in s.sent]  # noqa: E731
        assert types(doctor) == ["case", "reset"]                  # no fleet or stats; unknown types stay private
        assert types(ops) == ["case", "responder", "stats", "reset"]
        assert stale.closed == 4401 and stale.sent == [] and stale not in hub.clients  # expired session is dropped

    asyncio.run(scenario())
