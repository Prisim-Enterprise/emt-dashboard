"""An error nothing handles still reaches the dashboard as a readable 500 with the cross-origin headers."""

from app import services as svc
from helpers import H, fresh_client


def test_an_unhandled_error_is_a_json_500_the_browser_may_read(monkeypatch):
    c = fresh_client()

    def boom(*a, **k):
        raise RuntimeError("secret detail that must not leak")

    monkeypatch.setattr(svc, "list_responders", boom)
    r = c.get("/api/responders", headers={**H(c, "admin"), "Origin": "http://localhost:5173"})
    assert r.status_code == 500
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "RuntimeError" in r.json()["detail"] and "secret detail" not in r.text
