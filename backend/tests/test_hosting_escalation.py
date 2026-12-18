"""The hosted escalation endpoint: POST /api/internal/escalate, called by Supabase pg_cron through pg_net every 5 seconds.

It opens only with the shared secret in X-Escalation-Secret (never a user token), runs one pass, and is safe to overlap:
a pass takes a PostgreSQL advisory lock, a second concurrent call answers {"skipped": true}, and a pass is idempotent
so a repeated call never raises an alert twice or reassigns a case twice.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, escalation, services as svc
from app.main import app
from helpers import SOS, H, case_in_state, fresh_client

SECRET = "test-escalation-secret-" + "z" * 24


@pytest.fixture()
def secret(monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECRET", SECRET)
    return SECRET


def call(c, secret: str | None = SECRET, **headers):
    h = dict(headers)
    if secret is not None:
        h["X-Escalation-Secret"] = secret
    return c.post("/api/internal/escalate", headers=h)


def test_it_needs_the_secret_and_a_user_token_never_opens_it(secret):
    c = fresh_client("admin")
    anonymous = TestClient(app)
    assert call(anonymous, None).status_code == 401
    assert call(anonymous, "wrong-secret").status_code == 401
    assert call(anonymous, SECRET[:-1]).status_code == 401
    assert anonymous.post("/api/internal/escalate", headers=H(c, "admin")).status_code == 401  # an admin's token is not the secret
    assert anonymous.post("/api/internal/escalate", headers={"Authorization": f"Bearer {SECRET}"}).status_code == 401
    ok = call(anonymous)
    assert ok.status_code == 200 and ok.json()["skipped"] is False


def test_with_no_secret_configured_it_is_closed_to_everyone(monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECRET", "")
    c = TestClient(app)
    assert call(c, "").status_code == 401 and call(c, "anything").status_code == 401 and call(c, None).status_code == 401


def test_a_cron_pass_produces_the_accept_timeout_alert_once_and_reassigns_once(secret, monkeypatch):
    c = fresh_client("admin")
    case = case_in_state(c, "BIKE_ASSIGNED")
    cid, tried = case["id"], case["bike_id"]
    anonymous = TestClient(app)

    assert call(anonymous).json()["cases"] == []  # inside the timeout: nothing yet
    later = datetime.now(timezone.utc) + timedelta(seconds=61)
    monkeypatch.setattr(escalation, "clock", lambda: later)

    first = call(anonymous).json()
    assert first["skipped"] is False and first["cases"] == [cid]
    assert [a["type"] for a in first["alerts"]] == ["ACCEPT_TIMEOUT"]
    after = c.get(f"/api/cases/{cid}").json()
    assert after["bike_id"] not in (None, tried)  # offered to someone else
    reassigned_to = after["bike_id"]

    again = call(anonymous).json()  # the next cron tick, same moment: nothing more happens
    assert again["cases"] == [] and again["alerts"] == []
    assert c.get(f"/api/cases/{cid}").json()["bike_id"] == reassigned_to
    alerts = [a for a in c.get(f"/api/cases/{cid}/alerts").json() if a["alert_type"] == "ACCEPT_TIMEOUT"]
    assert len(alerts) == 1  # no duplicate alert


def test_a_second_overlapping_call_does_nothing(secret, monkeypatch):
    c = TestClient(app)

    class Busy:
        acquired = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(svc, "exclusive", Busy)
    monkeypatch.setattr(escalation, "run_once", lambda *a, **k: pytest.fail("a pass ran although another one holds the lock"))
    assert call(c).json() == {"skipped": True}


def test_the_loop_tick_also_yields_to_a_running_pass(monkeypatch):
    import asyncio

    class Busy:
        acquired = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(svc, "exclusive", Busy)
    monkeypatch.setattr(escalation, "run_once", lambda *a, **k: pytest.fail("ran while locked"))
    assert not asyncio.run(escalation.tick())


@pytest.mark.sqlite_only
def test_exclusive_is_one_transaction_and_nested_transactions_join_it():
    c = fresh_client("admin")
    case = c.post("/api/cases", json=SOS).json()
    with pytest.raises(RuntimeError):
        with svc.exclusive() as lock:
            assert lock.acquired
            with svc._tx():  # nested: joins the outer transaction
                svc.conn().execute("UPDATE cases SET description = 'changed inside' WHERE id = ?", (case["id"],))
            raise RuntimeError("the pass failed")
    assert svc._tx.depth == 0
    assert c.get(f"/api/cases/{case['id']}").json()["description"] == SOS["description"]  # all of it rolled back


@pytest.mark.pg_only
def test_the_pass_commits_as_it_goes_and_only_an_open_transaction_is_rolled_back():
    """On PostgreSQL the pass holds its lock on a second connection, so that nobody waits for the whole pass: what it has
    finished stays finished, and the piece that failed is rolled back."""
    c = fresh_client("admin")
    one, two = (c.post("/api/cases", json=SOS).json() for _ in range(2))
    with pytest.raises(RuntimeError):
        with svc.exclusive() as lock:
            assert lock.acquired
            with svc._tx():
                svc.conn().execute("UPDATE cases SET description = 'changed first' WHERE id = ?", (one["id"],))
            with svc._tx():
                svc.conn().execute("UPDATE cases SET description = 'changed second' WHERE id = ?", (two["id"],))
                raise RuntimeError("the pass failed")
    assert svc._tx.depth == 0
    assert c.get(f"/api/cases/{one['id']}").json()["description"] == "changed first"
    assert c.get(f"/api/cases/{two['id']}").json()["description"] == SOS["description"]
    with svc.exclusive() as again:
        assert again.acquired


def test_the_schedule_also_asks_for_ratings_and_survives_a_failure(secret, monkeypatch):
    """Hosted there are no loops: the customer app's chores ride on this call, and must never break the escalation."""
    from app import customer
    from app.db import clock_override
    from test_booking_feedback import AFTER
    from test_bookings_staff import NOW, book, inbox, install

    c = fresh_client()
    h = install(c)
    with clock_override(NOW):
        book(c, h)
    with clock_override(AFTER):
        with monkeypatch.context() as m:
            m.setattr(customer, "ask_for_feedback", lambda: 1 / 0)
            assert call(c).status_code == 200
        assert "How was our service?" not in inbox(c, h)
        assert call(c).status_code == 200 and call(c).status_code == 200
        assert inbox(c, h).count("How was our service?") == 1
