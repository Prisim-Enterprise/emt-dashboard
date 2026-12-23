"""What a production start-up refuses, and the headers the hosted API sends."""

import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app


@pytest.fixture()
def production(monkeypatch):
    monkeypatch.setattr(config, "ENV", "prod")
    monkeypatch.setattr(config, "CORS_ORIGINS", ["https://dashboard.example.org"])
    monkeypatch.setattr(config, "DATABASE_URL", "")


def test_production_needs_an_https_dashboard_origin(production, monkeypatch):
    config.validate_production()  # a proper https origin passes
    for bad in ([], ["*"], ["http://dashboard.example.org"], ["https://ok.example.org", "http://localhost:5173"]):
        monkeypatch.setattr(config, "CORS_ORIGINS", bad)
        with pytest.raises(RuntimeError, match="EMT_CORS_ORIGINS"):
            config.validate_production()


def test_a_hosted_function_without_a_database_url_refuses_to_start(production, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")  # Vercel sets this; its disk is read-only, so the SQLite file cannot be used
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        config.validate_production()
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://u@h:6543/postgres")
    with pytest.raises(RuntimeError, match="SUPABASE_SECRET_KEY"):  # customers' documents would be lost with the function's disk
        config.validate_production()
    monkeypatch.setattr(config, "SUPABASE_URL", "https://test-project.supabase.invalid")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "test-only")
    config.validate_production()


def test_dev_has_no_production_checks(monkeypatch):
    monkeypatch.setattr(config, "CORS_ORIGINS", [])
    config.validate_production()  # EMT_ENV=dev in tests: nothing is checked


def test_a_hosted_server_refuses_dev_mode(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")  # dev mode would skip every check above and send sign-in codes in replies
    with pytest.raises(RuntimeError, match="EMT_ENV=dev"):
        config.validate_production()


def test_the_api_sends_security_headers_and_only_the_dashboard_origin_is_allowed():
    c = TestClient(app)
    r = c.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "strict-transport-security" not in r.headers  # dev: plain http locally
    allowed = c.options("/api/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    denied = c.options("/api/health", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in denied.headers


def test_production_adds_strict_transport_security(production):
    r = TestClient(app).get("/api/health")
    assert "max-age=" in r.headers["strict-transport-security"]
