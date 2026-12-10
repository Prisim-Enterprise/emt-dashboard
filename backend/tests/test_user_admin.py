"""User administration (ADMIN) and the password-change flow."""

import json

from fastapi.testclient import TestClient

from app.main import app
from helpers import PASSWORD, H, fresh_client

NEW_PW = "a-brand-new-password"


def admin():
    return fresh_client("admin")


def login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def user_id(c, username):
    return next(u["id"] for u in c.get("/api/admin/users").json() if u["username"] == username)


def bearer(c, username, password=PASSWORD):
    r = login(c, username, password)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---------------------------------------------------------------- management

def test_list_create_change_role_deactivate():
    c = admin()
    users = c.get("/api/admin/users").json()
    assert {u["username"] for u in users} >= {"admin", "asha", "vikram", "dr.rao", "auditor", "B-JAY-1", "hosp-1"}
    assert all("password_hash" not in u and "failed_attempts" not in u for u in users)        # never exposed

    made = c.post("/api/admin/users", json={"username": "priya", "display_name": "Priya", "role": "DISPATCH", "password": "temporary-pass-123"})
    assert made.status_code == 201
    assert made.json()["must_change_password"] is True and "temporary_password" not in made.json()  # the admin chose it
    assert "password_hash" not in made.json()
    generated = c.post("/api/admin/users", json={"username": "ravi", "display_name": "Ravi", "role": "AUDITOR"})
    assert generated.status_code == 201 and len(generated.json()["temporary_password"]) >= 12    # generated, shown once

    assert c.post("/api/admin/users", json={"username": "PRIYA", "display_name": "Dup", "role": "DOCTOR"}).status_code == 400  # duplicate
    assert c.post("/api/admin/users", json={"username": "x", "display_name": "Bad", "role": "DOCTOR"}).status_code == 422       # bad name
    assert c.post("/api/admin/users", json={"username": "hospx", "display_name": "H", "role": "HOSPITAL"}).status_code == 422     # staff only
    assert c.post("/api/admin/users", json={"username": "shortpw", "display_name": "S", "role": "DOCTOR", "password": "short"}).status_code == 422

    uid = made.json()["id"]
    changed = c.patch(f"/api/admin/users/{uid}", json={"role": "OPERATIONS", "display_name": "Priya K"})
    assert changed.status_code == 200 and changed.json()["role"] == "OPERATIONS" and changed.json()["display_name"] == "Priya K"
    asha = user_id(c, "asha")
    assert c.patch(f"/api/admin/users/{asha}", json={"role": "RESPONDER"}).status_code == 422                 # not a staff role
    assert c.patch(f"/api/admin/users/{user_id(c, 'B-JAY-1')}", json={"role": "DISPATCH"}).status_code == 400  # devices keep theirs
    assert c.patch("/api/admin/users/99999", json={"role": "DOCTOR"}).status_code == 404

    # Deactivate: the user can no longer sign in, and an existing token stops working at once.
    token = bearer(c, "vikram")
    assert c.get("/api/me", headers=token).status_code == 200
    assert c.post(f"/api/admin/users/{user_id(c, 'vikram')}/deactivate").json()["active"] is False
    assert c.get("/api/me", headers=token).status_code == 401
    assert login(c, "vikram", PASSWORD).status_code == 401
    assert c.post(f"/api/admin/users/{user_id(c, 'vikram')}/activate").json()["active"] is True
    assert login(c, "vikram", PASSWORD).status_code == 200


def test_an_admin_cannot_deactivate_themselves_or_the_last_active_admin():
    c = admin()
    me = user_id(c, "admin")
    r = c.post(f"/api/admin/users/{me}/deactivate")
    assert r.status_code == 400 and "your own account" in r.json()["detail"]

    # With a second admin in place, the first still can't be removed by themselves...
    c.post("/api/admin/users", json={"username": "admin2", "display_name": "Second", "role": "ADMIN", "password": "second-admin-pass"})
    assert c.post(f"/api/admin/users/{me}/deactivate").status_code == 400
    # ...but can retire the other admin.
    second = user_id(c, "admin2")
    assert c.post(f"/api/admin/users/{second}/deactivate").status_code == 200

    # Now 'admin' is the last active admin: they cannot demote or deactivate themselves.
    r = c.patch(f"/api/admin/users/{me}", json={"role": "DISPATCH"})
    assert r.status_code == 400 and "last active admin" in r.json()["detail"]
    assert c.post(f"/api/admin/users/{me}/deactivate").status_code == 400
    assert c.get("/api/admin/users", headers=H(c, "admin")).status_code == 200      # still an admin, still signed in

    # Bring the second admin back, give them their own session (after the forced password change), and the
    # roles can then move: demoting the first admin is allowed because another active admin remains.
    c.post(f"/api/admin/users/{second}/activate")
    h2 = bearer(c, "admin2", "second-admin-pass")
    assert c.post("/api/me/password", json={"current_password": "second-admin-pass", "new_password": NEW_PW}, headers=h2).status_code == 200
    assert c.patch(f"/api/admin/users/{me}", json={"role": "DISPATCH"}, headers=h2).status_code == 200
    # The remaining admin cannot demote themselves: they are now the last one.
    assert c.patch(f"/api/admin/users/{second}", json={"role": "DOCTOR"}, headers=h2).status_code == 400
    # Leave the shared test database usable: give 'admin' its role back (fresh_client needs an admin to reset).
    assert c.patch(f"/api/admin/users/{me}", json={"role": "ADMIN"}, headers=h2).status_code == 200


# ---------------------------------------------------------------- password reset and forced change

def test_admin_reset_forces_a_password_change_before_anything_else_works():
    c = admin()
    asha = user_id(c, "asha")
    reset = c.post(f"/api/admin/users/{asha}/reset-password")
    assert reset.status_code == 200
    temp = reset.json()["temporary_password"]
    assert len(temp) >= 12 and reset.json()["user"]["must_change_password"] is True

    assert login(c, "asha", PASSWORD).status_code == 401                       # the old password is gone
    r = login(c, "asha", temp)
    assert r.status_code == 200
    assert r.json()["must_change_password"] is True and r.json()["user"]["must_change_password"] is True  # login reports it
    token = {"Authorization": f"Bearer {r.json()['access_token']}"}

    # Until the password is changed, only /me and /me/password work.
    me = c.get("/api/me", headers=token)
    assert me.status_code == 200 and me.json()["must_change_password"] is True
    blocked = c.get("/api/cases", headers=token)
    assert blocked.status_code == 403 and "change your temporary password" in blocked.json()["detail"]
    assert blocked.headers["x-must-change-password"] == "1"
    assert c.post("/api/cases", json={"lat": 12.93, "lng": 77.58}, headers=token).status_code == 403
    with c.websocket_connect(f"/ws?token={token['Authorization'].split()[1]}") as ws:   # no live feed either
        try:
            ws.receive_text()
            raise AssertionError("socket stayed open")
        except Exception as e:  # WebSocketDisconnect with code 4403
            assert getattr(e, "code", None) == 4403

    def change(current, new):
        return c.post("/api/me/password", json={"current_password": current, "new_password": new}, headers=token)

    assert change("wrong-current-password", NEW_PW).status_code == 400          # wrong current password
    assert change(temp, "short").status_code == 400                             # too short
    assert change(temp, temp).status_code == 400                                # unchanged
    done = change(temp, NEW_PW)
    assert done.status_code == 200 and done.json()["must_change_password"] is False

    assert c.get("/api/cases", headers=token).status_code == 200                # the same token works now
    assert login(c, "asha", temp).status_code == 401
    after = login(c, "asha", NEW_PW)
    assert after.status_code == 200 and after.json()["must_change_password"] is False


def test_a_new_user_made_by_an_admin_must_change_the_password_at_first_login():
    c = admin()
    c.post("/api/admin/users", json={"username": "newbie", "display_name": "N", "role": "DOCTOR", "password": "initial-temp-pass"})
    r = login(c, "newbie", "initial-temp-pass")
    assert r.json()["must_change_password"] is True
    token = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert c.get("/api/cases", headers=token).status_code == 403
    assert c.post("/api/me/password", json={"current_password": "initial-temp-pass", "new_password": NEW_PW}, headers=token).status_code == 200
    assert c.get("/api/cases", headers=token).status_code == 200


def test_anyone_can_change_their_own_password_and_it_needs_the_current_one():
    c = fresh_client("vikram")
    h = H(c, "vikram")
    assert c.post("/api/me/password", json={"current_password": "nope", "new_password": NEW_PW}, headers=h).status_code == 400
    assert c.post("/api/me/password", json={"current_password": PASSWORD, "new_password": NEW_PW}, headers=h).status_code == 200
    assert login(c, "vikram", PASSWORD).status_code == 401
    assert login(c, "vikram", NEW_PW).status_code == 200
    # Without a token there is nothing to change.
    assert TestClient(app).post("/api/me/password", json={"current_password": "a", "new_password": "b"}).status_code == 401


def test_repeated_wrong_current_passwords_lock_the_account_like_login_does():
    c = fresh_client("vikram")
    h = H(c, "vikram")
    codes = [c.post("/api/me/password", json={"current_password": "bad", "new_password": NEW_PW}, headers=h).status_code for _ in range(5)]
    assert codes == [400, 400, 400, 400, 429]


# ---------------------------------------------------------------- audit never holds secrets

def test_user_changes_are_audited_without_passwords_or_hashes():
    c = admin()
    made = c.post("/api/admin/users", json={"username": "audited", "display_name": "A", "role": "DOCTOR", "password": "very-secret-temp-1"})
    uid = made.json()["id"]
    temp = c.post(f"/api/admin/users/{uid}/reset-password").json()["temporary_password"]
    c.patch(f"/api/admin/users/{uid}", json={"role": "AUDITOR"})
    c.post(f"/api/admin/users/{uid}/deactivate")

    rows = c.get(f"/api/admin/audit?entity=user&entity_id={uid}").json()
    assert [r["action"] for r in rows] == ["deactivate", "update", "reset_password", "create"]
    assert all(r["actor"] == "admin:admin" for r in rows)
    reset = rows[2]
    assert reset["before"]["must_change_password"] is True and reset["after"]["must_change_password"] is True
    update = rows[1]
    assert update["before"]["role"] == "DOCTOR" and update["after"]["role"] == "AUDITOR"

    everything = json.dumps(c.get("/api/admin/audit?limit=500").json())
    for secret in ("very-secret-temp-1", temp, "scrypt$", "password_hash", PASSWORD):
        assert secret not in everything, f"{secret!r} leaked into the audit log"
