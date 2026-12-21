"""Failed sign-ins are limited per address, and the interactive API pages are served in dev only."""

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI

from app import config, main
from app.db import conn
from helpers import PASSWORD, fresh_client


def login(c, username, password=PASSWORD):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def test_many_failed_sign_ins_from_one_address_make_that_address_wait():
    c = fresh_client()
    for n in range(config.LOGIN_FAILS_PER_IP):  # guessing across names that do not exist locks no account
        assert login(c, f"nobody-{n}", "wrong-password").status_code == 401
    r = login(c, "asha")  # even the right password waits now
    assert r.status_code == 429 and "network" in r.json()["detail"]
    assert 1 <= int(r.headers["retry-after"]) <= config.LOGIN_WINDOW_MIN * 60
    reasons = [x["reason"] for x in conn().execute("SELECT reason FROM auth_events WHERE username = 'asha' ORDER BY id DESC LIMIT 1").fetchall()]
    assert reasons == ["LOGIN_THROTTLED"]
    assert login(c, "asha").status_code == 429  # a refused attempt does not lock the account either

    old = (datetime.now(timezone.utc) - timedelta(minutes=config.LOGIN_WINDOW_MIN + 1)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE auth_events SET at = ? WHERE reason = 'UNKNOWN_USER'", (old,))  # direct DB: the window passes
    assert login(c, "asha").status_code == 200


def test_ordinary_mistakes_stay_below_the_address_limit():
    c = fresh_client()
    for _ in range(3):
        assert login(c, "asha", "wrong-password").status_code == 401
    assert login(c, "asha").status_code == 200


def test_the_api_pages_are_served_in_dev_only(monkeypatch):
    assert main.docs_settings() == {}
    monkeypatch.setattr(config, "ENV", "prod")
    hosted = FastAPI(**main.docs_settings())
    paths = {r.path for r in hosted.routes}
    assert not paths & {"/docs", "/redoc", "/openapi.json"}
