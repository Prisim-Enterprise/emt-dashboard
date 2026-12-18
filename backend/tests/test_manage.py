"""The `python -m app.manage create-user` command: the way to create the first admin in production."""

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, db, manage
from app.main import app
from helpers import fresh_client, responder_ids

PW = "a-long-enough-password-1"


def run(monkeypatch, *argv, passwords=(PW, PW)):
    """Run the CLI, answering the getpass prompts with `passwords`."""
    answers = iter(passwords)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    return manage.main(["create-user", *argv])


def no_prompt(monkeypatch):
    def fail(prompt=""):
        raise AssertionError("asked for a password when it should have refused first")

    monkeypatch.setattr("getpass.getpass", fail)


def login(c, username, password=PW):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def test_creates_a_user_who_can_log_in_in_production_mode(monkeypatch, capsys):
    c = fresh_client()
    monkeypatch.setattr(config, "ENV", "prod")  # the command must not depend on dev mode
    assert run(monkeypatch, "--username", "priya.k", "--role", "ADMIN", "--display-name", "Priya K") == 0
    out = capsys.readouterr()
    assert "Created user 'priya.k' with role ADMIN" in out.out
    assert PW not in out.out + out.err  # the password is never echoed

    r = login(c, "priya.k")
    assert r.status_code == 200
    me = c.get("/api/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert (me["role"], me["display_name"], me["actor"], me["permissions"]) == ("ADMIN", "Priya K", "admin:priya.k", ["*"])


def test_password_is_asked_twice_with_getpass_and_stored_hashed(monkeypatch):
    c = fresh_client()
    prompts = []
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": prompts.append(prompt) or next(answers))
    assert manage.main(["create-user", "--username", "omar", "--role", "dispatch"]) == 0  # role is case-insensitive
    assert prompts == ["Password: ", "Repeat password: "]
    stored = db.conn().execute("SELECT password_hash, display_name FROM users WHERE username = 'omar'").fetchone()
    assert stored["password_hash"].startswith("scrypt$") and PW not in stored["password_hash"]
    assert stored["display_name"] == "omar"  # defaults to the username
    assert login(c, "omar").status_code == 200


def test_duplicate_usernames_are_refused_before_asking_for_a_password(monkeypatch, capsys):
    c = fresh_client()
    assert run(monkeypatch, "--username", "priya.k", "--role", "ADMIN") == 0
    no_prompt(monkeypatch)
    for dup in ("priya.k", "PRIYA.K", "asha"):  # same name, different case, and a demo account
        assert manage.main(["create-user", "--username", dup, "--role", "AUDITOR"]) == 1
        assert "already exists" in capsys.readouterr().err
    token = login(c, "priya.k").json()["access_token"]  # original untouched
    assert c.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()["role"] == "ADMIN"


@pytest.mark.parametrize("answers, message", [
    ((PW, "a-different-password-2"), "do not match"),
    (("short", "short"), "at least 12"),
    (("", ""), "at least 12"),
])
def test_bad_passwords_create_nothing(monkeypatch, capsys, answers, message):
    c = fresh_client()
    assert run(monkeypatch, "--username", "nina", "--role", "DOCTOR", passwords=answers) == 1
    assert message in capsys.readouterr().err
    assert login(c, "nina", answers[0]).status_code in (401, 422)  # 422: an empty password never reaches the check
    assert db.conn().execute("SELECT COUNT(*) FROM users WHERE username = 'nina'").fetchone()[0] == 0


@pytest.mark.parametrize("name", ["ab", "has space", "semi;colon", "-leading", "x" * 81])
def test_bad_usernames_are_refused(monkeypatch, capsys, name):
    fresh_client()
    no_prompt(monkeypatch)
    assert manage.main(["create-user", f"--username={name}", "--role", "ADMIN"]) == 1
    assert "username must be" in capsys.readouterr().err


def test_there_is_no_way_to_pass_the_password_as_an_argument():
    for flag in ("--password", "--pw"):
        with pytest.raises(SystemExit) as e:
            manage.main(["create-user", "--username", "zed", "--role", "ADMIN", flag, "x"])
        assert e.value.code == 2
    with pytest.raises(SystemExit):
        manage.main(["create-user", "--username", "zed", "--role", "NOT_A_ROLE"])


def test_device_accounts_need_a_valid_link(monkeypatch, capsys):
    c = fresh_client()
    no_prompt(monkeypatch)
    bad = [
        (["--role", "RESPONDER"], "add --responder-id"),
        (["--role", "HOSPITAL"], "add --hospital-id"),
        (["--role", "ADMIN", "--responder-id", "1"], "only for RESPONDER"),
        (["--role", "ADMIN", "--hospital-id", "1"], "only for HOSPITAL"),
    ]
    for extra, message in bad:
        assert manage.main(["create-user", "--username", "dev1", *extra]) == 1
        assert message in capsys.readouterr().err
    # Linked to something that doesn't exist: refused after the prompts, nothing created.
    assert run(monkeypatch, "--username", "dev1", "--role", "RESPONDER", "--responder-id", "99999") == 1
    assert "not found" in capsys.readouterr().err
    assert run(monkeypatch, "--username", "dev1", "--role", "HOSPITAL", "--hospital-id", "99999") == 1
    assert "not found" in capsys.readouterr().err
    assert login(c, "dev1").status_code == 401

    # Valid links work and the device is bound to its record.
    rid = responder_ids(c)["B-JAY-2"]
    assert run(monkeypatch, "--username", "bike-two", "--role", "RESPONDER", "--responder-id", str(rid)) == 0
    assert run(monkeypatch, "--username", "hosp-two", "--role", "HOSPITAL", "--hospital-id", "2") == 0
    bike, hosp = login(c, "bike-two").json()["user"], login(c, "hosp-two").json()["user"]
    assert (bike["role"], bike["responder_id"], bike["actor"]) == ("RESPONDER", rid, "bike:B-JAY-2")
    assert (hosp["role"], hosp["hospital_id"], hosp["actor"]) == ("HOSPITAL", 2, "hospital:hosp-two")


def test_first_admin_on_a_brand_new_production_database(monkeypatch, tmp_path, capsys):
    """The real bootstrap: empty database, EMT_ENV=prod. No demo accounts exist, then the CLI makes the admin."""
    monkeypatch.setattr(config, "ENV", "prod")
    monkeypatch.setattr(config, "CORS_ORIGINS", ["https://dashboard.example.org"])  # production refuses to start without one
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "prod.db")
    try:
        assert run(monkeypatch, "--username", "first.admin", "--role", "ADMIN") == 0
        with TestClient(app) as c:  # starts the API the way production does (secret from env, no seeding of users)
            assert login(c, "asha", "change-me-dev").status_code == 401 and login(c, "admin", PW).status_code == 401
            r = login(c, "first.admin")
            assert r.status_code == 200 and r.json()["user"]["role"] == "ADMIN"
            assert c.post("/api/dev/reset", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).status_code == 404
        assert db.conn().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    finally:
        db.conn().close()
        monkeypatch.undo()
        db._conn = None  # the next fresh_client() reconnects to the shared test database


def test_module_entry_point_runs():
    backend = Path(__file__).resolve().parent.parent
    r = subprocess.run([sys.executable, "-m", "app.manage", "create-user", "--help"], cwd=backend,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--role" in r.stdout and "--password" not in r.stdout


# These build their own SQLite databases (or rely on the SQLite file); the PostgreSQL run skips them.
import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.sqlite_only
