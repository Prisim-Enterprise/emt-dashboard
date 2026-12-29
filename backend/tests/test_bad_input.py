"""Junk from a phone or a browser never turns into a server error (crash test, 28 Dec: 10,188 junk requests to every route)."""

from helpers import H, fresh_client


def _install(c):
    r = c.post("/api/app/register", json={"registration_key": "dev-registration-key"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_an_sos_with_a_nul_character_in_its_text_is_still_raised():
    """PostgreSQL cannot store NUL in text; a phone that sends one must not lose the SOS."""
    c = fresh_client()
    r = c.post("/api/cases", headers=_install(c), json={
        "lat": 12.95, "lng": 77.60, "source": "APP", "description": "chest pain\u0000 help", "caller_name": "Demo\u0000 caller",
    })
    assert r.status_code == 201, r.text
    case = c.get(f"/api/cases/{r.json()['id']}", headers=H(c, "asha")).json()
    assert case["description"].replace("\u0000", "") == "chest pain help"


def test_json_nested_thousands_of_levels_deep_is_a_bad_request_not_a_server_error():
    c = fresh_client()
    deep = b"[" * 5000 + b"]" * 5000
    for path, headers in (("/api/cases", _install(c)), ("/api/auth/login", {}), ("/api/app/register", {})):
        r = c.post(path, content=deep, headers={**headers, "Content-Type": "application/json"})
        assert r.status_code == 400, (path, r.status_code, r.text)
        assert "nested too deeply" in r.json()["detail"]
    assert c.get("/api/health").status_code == 200


def test_a_database_that_cannot_be_reached_is_try_again_not_a_server_error(monkeypatch):
    """Crash test, 28 Dec: with the database stopped for 15 s, every request answered 500 "unexpected error". It is a 503
    with Retry-After, like a busy server, so the apps retry; the server itself recovers once the database is back."""
    import pg8000

    from app import services

    c = fresh_client("asha")
    for failure in (pg8000.exceptions.InterfaceError("network error"),
                    pg8000.exceptions.DatabaseError({"S": "FATAL", "C": "57P03", "M": "the database system is shutting down"}),
                    pg8000.exceptions.DatabaseError({"S": "ERROR", "C": "53300", "M": "too many connections"})):
        def down(*a, failure=failure, **k):
            raise failure
        monkeypatch.setattr(services, "list_cases", down)
        r = c.get("/api/cases")
        assert r.status_code == 503 and r.headers["Retry-After"] == "2", (failure, r.status_code, r.text)
        assert "try again" in r.json()["detail"]
    monkeypatch.undo()
    assert c.get("/api/cases").status_code == 200  # back to normal at once


def test_an_ordinary_programming_error_is_still_a_500(monkeypatch):
    from app import services

    c = fresh_client("asha")
    monkeypatch.setattr(services, "list_cases", lambda *a, **k: 1 / 0)
    r = c.get("/api/cases")
    assert r.status_code == 500 and "ZeroDivisionError" in r.json()["detail"]


def test_an_exported_cell_never_runs_as_a_formula():
    from app.reports import _cell

    for text in ("=1+1", "+1+cmd", "-1+cmd", "@SUM(1)", "\t=1+1", "\r=1+1", "\n=1+1"):
        assert _cell(text).startswith("'"), repr(text)
    assert _cell("-12.5") == "-12.5" and _cell("Demo note") == "Demo note"
