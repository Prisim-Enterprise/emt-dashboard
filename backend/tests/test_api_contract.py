"""docs/API_CONTRACT.md must cover every route a device role may call, and must not drift from the real API."""

import re

import pytest

from app.permissions import Role
from tools.api_contract import DOC_PATH, OPEN_ROUTES, device_routes

DOC = DOC_PATH.read_text(encoding="utf-8")


def section(prefix: str) -> str:
    """The text of the top-level section whose heading starts with `## <prefix>`, up to the next `## `."""
    m = re.search(rf"^## {re.escape(prefix)}.*?(?=^## |\Z)", DOC, re.S | re.M)
    assert m, f"section {prefix} is missing from docs/API_CONTRACT.md"
    return m.group(0)


def missing(text: str, routes) -> list[str]:
    return [f"{m} {p}" for m, p in routes if f"`{m} {p}`" not in text]


def routes_for(role: Role, key: str):
    return sorted(set(device_routes(role)) | set(OPEN_ROUTES[key]))


def test_customer_app_section_covers_every_route_an_install_may_call():
    assert missing(section("1."), routes_for(Role.USER_APP, "USER_APP")) == []


@pytest.mark.parametrize("prefix", ["2.", "3."])
def test_rider_and_ambulance_sections_cover_every_responder_route(prefix):
    assert missing(section(prefix), routes_for(Role.RESPONDER, "RESPONDER")) == []


def test_hospital_section_covers_every_hospital_route():
    assert missing(section("4."), routes_for(Role.HOSPITAL, "HOSPITAL")) == []


def test_document_has_no_unfilled_markers_and_no_secrets():
    for marker in ("TODO", "FIXME", "{x", "<placeholder>", "Traceback"):
        assert marker not in DOC, marker
    # tokens in examples are masked
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.", DOC)


def test_every_app_section_documents_the_required_topics():
    for prefix in ("1.", "2.", "3."):
        text = section(prefix)
        assert "refresh" in text.lower()
        if prefix != "3.":  # the ambulance app points at the rider app's feed description
            assert "WebSocket" in text or "/ws" in text
    assert "409" in section("2.") and "429" in DOC and "422" in DOC and "404" in DOC and "400" in DOC


def test_every_emergency_type_and_its_default_priority_is_in_the_document():
    from app.emergency import DEFAULT_PRIORITY

    assert "emergency_type" in section("0.") and "emergency_type" in section("1.")
    for code, priority in DEFAULT_PRIORITY.items():
        assert f"| `{code}` |" in DOC and priority in DOC
    assert "Known gap" not in DOC
