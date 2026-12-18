"""Hosted live updates: who gets which message on which Supabase Realtime channel, the short-lived token that lets a client
join exactly those channels, and the publisher. No network: Supabase is replaced by a mock transport.

The audience rules must be the same as the in-process hub's (test_live_view.py): `test_plan_matches_the_hub_for_every_audience`
runs both on the same messages and compares who receives what.
"""

import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import config, realtime, services as svc
from app.main import app
from app.permissions import Role, has_permission
from helpers import SOS, H, fresh_client

STAFF = [r for r in Role if r not in (Role.USER_APP, Role.RESPONDER, Role.HOSPITAL)]


def _public_key():
    jwk = json.loads(config.REALTIME_JWT_PRIVATE_JWK)
    d = int.from_bytes(base64.urlsafe_b64decode(jwk["d"] + "=" * (-len(jwk["d"]) % 4)), "big")
    return ec.derive_private_key(d, ec.SECP256R1()).public_key(), jwk["kid"]


def _scenario():
    """A customer-raised case with a named patient and a bike assigned. Returns (client, case dict)."""
    c = fresh_client()
    case = c.post("/api/cases", json=SOS, headers=H(c, "demo-app")).json()
    assert c.post(f"/api/cases/{case['id']}/patient", json={"name": "Ravi Kumar", "age": 54}).status_code == 200
    assert c.post(f"/api/cases/{case['id']}/triage", json={"priority": "HIGH"}).status_code == 200
    assert c.post(f"/api/cases/{case['id']}/assign-bike", json={}).status_code == 200
    return c, svc.get_case(case["id"])


# ---------------------------------------------------------------- the audience of each message

def test_a_case_reaches_staff_by_role_and_hides_clinical_data_from_the_auditor():
    c, case = _scenario()
    planned = dict(realtime.plan({"type": "case", "case": case}, on_case=svc.responders_on_case(case)))
    staff = {t for t in planned if t.startswith("emt:staff:")}
    assert staff == {f"emt:staff:{r.value}" for r in STAFF}  # every staff role may read cases
    assert planned["emt:staff:ADMIN"]["case"]["patient_name"] == "Ravi Kumar"
    assert planned["emt:staff:DISPATCH"]["case"]["patient_age"] == 54
    auditor = json.dumps(planned["emt:staff:AUDITOR"])  # no clinical-view: masked name, no age
    assert "Ravi Kumar" not in auditor and planned["emt:staff:AUDITOR"]["case"]["patient_age"] is None


def test_a_responder_only_gets_the_case_while_it_is_on_it():
    c, case = _scenario()
    bike = case["bike_id"]
    on = dict(realtime.plan({"type": "case", "case": case}, on_case={bike}))
    assert realtime.responder_topic(bike) in on and on[realtime.responder_topic(bike)]["case"]["id"] == case["id"]
    released = dict(realtime.plan({"type": "case", "case": case}, on_case=set()))  # the case still names the bike, it has moved on
    assert not any(t.startswith("emt:responder:") for t in released)
    assert not any(t.startswith("emt:hospital:") for t in released)


def test_the_customer_install_gets_its_own_case_in_the_customer_view_only():
    c, case = _scenario()
    planned = dict(realtime.plan({"type": "case", "case": case}, on_case=svc.responders_on_case(case)))
    mine = planned[realtime.install_topic("user-app:demo-app")]
    assert set(mine["case"]) == {"id", "code", "status", "priority", "created_at", "bike", "ambulance"}
    assert "Ravi Kumar" not in json.dumps(mine)
    # a case a dispatcher raised belongs to no install: no install channel at all
    other = svc.get_case(c.post("/api/cases", json={**SOS, "source": "CALL"}).json()["id"])
    assert not any(t.startswith("emt:install:") for t, _ in realtime.plan({"type": "case", "case": other}))


def test_chat_goes_to_staff_with_chat_the_responders_on_the_case_and_the_destination_hospital():
    message = {"type": "chat", "case_id": 1, "message": {"text": "hi"}, "bike_id": 4, "ambulance_id": None, "hospital_id": 3}
    topics = {t for t, _ in realtime.plan(message)}
    assert topics == {f"emt:staff:{r.value}" for r in STAFF if has_permission(r, "chat.view")} | {"emt:responder:4", "emt:hospital:3"}


def test_alerts_reach_only_the_recipient_roles_and_stats_only_ops_roles():
    alert = {"type": "alert", "event": "created", "alert": {"id": 1}}
    assert {t for t, _ in realtime.plan(alert, roles=["DISPATCH"])} == {"emt:staff:DISPATCH"}
    assert {t for t, _ in realtime.plan(alert, roles=["DISPATCH", "DOCTOR", "ADMIN"])} == {"emt:staff:DISPATCH", "emt:staff:DOCTOR", "emt:staff:ADMIN"}
    stats = {t for t, _ in realtime.plan({"type": "stats", "stats": {}})}
    assert stats == {f"emt:staff:{r.value}" for r in STAFF if has_permission(r, "ops.view")} and "emt:staff:DOCTOR" not in stats


def test_an_sos_reaches_staff_who_see_alerts_and_only_the_vehicle_that_raised_it():
    topics = {t for t, _ in realtime.plan({"type": "sos", "sos": {"id": 1, "responder_id": 4}})}
    assert topics == {f"emt:staff:{r.value}" for r in STAFF if has_permission(r, "alerts.view")} | {"emt:responder:4"}
    shift = {t for t, _ in realtime.plan({"type": "crew_shift", "shift": {"id": 1, "responder_id": 4}})}
    assert shift == {f"emt:staff:{r.value}" for r in STAFF if has_permission(r, "crew.view")}


def test_an_unknown_message_type_is_admin_only():
    assert {t for t, _ in realtime.plan({"type": "brand-new"})} == {"emt:staff:ADMIN"}


class _Socket:
    def __init__(self):
        self.sent: list[dict] = []

    async def accept(self): ...

    async def send_text(self, data: str):
        self.sent.append(json.loads(data))

    async def close(self, code: int = 1000): ...


def test_plan_matches_the_hub_for_every_audience():
    c, case = _scenario()
    bike, expires = case["bike_id"], datetime.now(timezone.utc) + timedelta(hours=1)
    messages = [
        ({"type": "case", "case": case}, dict(on_case=svc.responders_on_case(case))),
        ({"type": "case", "case": case}, dict(on_case=set())),
        ({"type": "chat", "case_id": case["id"], "message": {"text": "x"}, "bike_id": bike, "ambulance_id": None, "hospital_id": 7}, {}),
        ({"type": "alert", "event": "created", "alert": {"id": 9}}, dict(roles=["DISPATCH", "OPERATIONS"])),
        ({"type": "stats", "stats": {"open": 1}}, {}), ({"type": "responder", "responder": {"id": bike}}, {}),
        ({"type": "config", "entity": "areas", "action": "update", "id": 1}, {}), ({"type": "hospital", "hospital": {"id": 7}}, {}),
        ({"type": "reset"}, {}), ({"type": "something-new"}, {}),
        # ambulance and rider work: an SOS goes to staff who see alerts and to the vehicle that raised it, a shift to staff only
        ({"type": "sos", "sos": {"id": 1, "responder_id": bike}}, {}), ({"type": "sos", "sos": {"id": 2, "responder_id": bike + 1}}, {}),
        ({"type": "crew_shift", "shift": {"id": 1, "responder_id": bike}}, {}),
    ]

    async def run():
        hub = realtime.Hub()
        sockets: dict[str, _Socket] = {}
        for role in STAFF:
            sockets[realtime.staff_topic(role.value)] = ws = _Socket()
            await hub.connect(ws, lambda p, r=role: has_permission(r, p), expires, role.value)
        for topic, kwargs in (
            (realtime.responder_topic(bike), dict(role="RESPONDER", responder_id=bike)),
            (realtime.hospital_topic(7), dict(role="HOSPITAL", hospital_id=7)),
            (realtime.install_topic("user-app:demo-app"), dict(role="USER_APP", customer_actor="user-app:demo-app")),
            (realtime.install_topic("user-app:someone-else"), dict(role="USER_APP", customer_actor="user-app:someone-else")),
        ):
            sockets[topic] = ws = _Socket()
            await hub.connect(ws, lambda p: False, expires, **kwargs)
        for message, kwargs in messages:
            for s in sockets.values():
                s.sent.clear()
            await hub.broadcast(message, **kwargs)
            actual = {t: s.sent for t, s in sockets.items() if s.sent}
            planned: dict[str, list] = {}
            for topic, payload in realtime.plan(message, **kwargs):
                if topic in sockets:  # a channel nobody here listens to (an install that is not connected) has no socket
                    planned.setdefault(topic, []).append(json.loads(json.dumps(payload, default=str)))
            assert actual == planned, f"{message['type']}: the hub and the channel plan disagree"

    asyncio.run(run())


# ---------------------------------------------------------------- the token

def test_every_role_gets_a_five_minute_token_listing_only_its_own_channels():
    c = fresh_client()
    public, kid = _public_key()
    from helpers import responder_ids

    expected = {
        "admin": ["emt:staff:ADMIN"], "asha": ["emt:staff:DISPATCH"], "vikram": ["emt:staff:OPERATIONS"], "dr.rao": ["emt:staff:DOCTOR"],
        "auditor": ["emt:staff:AUDITOR"], "demo-app": ["emt:install:user-app:demo-app"], "hosp-7": ["emt:hospital:7"],
        "B-EC-1": [f"emt:responder:{responder_ids(c)['B-EC-1']}"],
    }
    for username, topics in expected.items():
        r = c.get("/api/realtime/token", headers=H(c, username))
        assert r.status_code == 200, (username, r.text)
        body = r.json()
        assert body["topics"] == topics and body["expires_in"] == 300
        claims = jwt.decode(body["token"], public, algorithms=["ES256"], audience="authenticated")
        assert claims["topics"] == topics and claims["role"] == "authenticated" and claims["exp"] - claims["iat"] == 300
        assert jwt.get_unverified_header(body["token"])["kid"] == kid
        assert set(claims) == {"aud", "role", "sub", "iat", "exp", "topics"}  # nothing about the user beyond an opaque id


def test_a_token_needs_a_login_and_a_configured_key(monkeypatch):
    c = fresh_client()
    assert TestClient(app).get("/api/realtime/token").status_code == 401
    monkeypatch.setattr(config, "REALTIME_JWT_PRIVATE_JWK", "")
    assert c.get("/api/realtime/token", headers=H(c, "admin")).status_code == 503


def test_a_deactivated_user_or_blocked_install_gets_no_new_token():
    c = fresh_client()
    admin = H(c, "admin")
    install = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}).json()
    headers = {"Authorization": f"Bearer {install['access_token']}"}
    assert c.get("/api/realtime/token", headers=headers).status_code == 200
    assert c.post(f"/api/admin/installs/{install['install_id']}/block", headers=admin).status_code == 200
    assert c.get("/api/realtime/token", headers=headers).status_code == 403  # revoked: the next token request is refused

    asha = H(c, "asha")
    asha_id = next(u["id"] for u in c.get("/api/admin/users", headers=admin).json() if u["username"] == "asha")
    assert c.post(f"/api/admin/users/{asha_id}/deactivate", headers=admin).status_code == 200
    assert c.get("/api/realtime/token", headers=asha).status_code == 401


def test_a_token_expires_after_five_minutes():
    c = fresh_client()
    from app.auth import _to_user

    asha = svc.find_user("asha")
    issued = realtime.mint_token(_to_user(asha), now=datetime.now(timezone.utc) - timedelta(seconds=301))
    public, _ = _public_key()
    with pytest.raises(jwt.ExpiredSignatureError):
        jwt.decode(issued["token"], public, algorithms=["ES256"], audience="authenticated")


# ---------------------------------------------------------------- the publisher

class _Supabase:
    """Stands in for the Realtime REST API and records what the server sent."""

    def __init__(self, status: int = 202):
        self.requests: list[httpx.Request] = []
        self.status = status
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json={})

    def messages(self) -> list[dict]:
        return [m for r in self.requests for m in json.loads(r.content)["messages"]]


@pytest.fixture()
def supabase(monkeypatch):
    fake = _Supabase()
    monkeypatch.setattr(config, "SUPABASE_URL", "https://example-ref.supabase.co")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "sb_secret_test_value_only")
    monkeypatch.setattr(realtime.broadcaster, "backoff", 0)
    realtime.broadcaster.set_client(fake.client)
    yield fake
    realtime.broadcaster.set_client(None)


def test_an_api_change_is_published_to_private_channels_with_the_server_key_only(supabase):
    c = fresh_client()
    supabase.requests.clear()
    created = c.post("/api/cases", json=SOS).json()
    assert supabase.requests, "the new case was not published"
    for r in supabase.requests:
        assert str(r.url) == "https://example-ref.supabase.co/realtime/v1/api/broadcast"
        assert r.headers["apikey"] == "sb_secret_test_value_only" and "authorization" not in r.headers  # the key stays on the server
    sent = supabase.messages()
    assert all(m["private"] is True and m["event"] == "emt" for m in sent)
    case_topics = {m["topic"] for m in sent if m["payload"]["type"] == "case"}
    assert case_topics == {f"emt:staff:{r.value}" for r in STAFF}
    assert all(m["payload"]["case"]["code"] == created["code"] for m in sent if m["payload"]["type"] == "case")


def test_a_failing_publish_never_fails_the_api_call(supabase):
    c = fresh_client()

    def attempts(status: int) -> set[int]:
        """How many times each distinct publish was tried."""
        supabase.status = status
        supabase.requests.clear()
        r = c.post("/api/cases", json={**SOS, "lat": 12.95 + status / 100000})
        assert r.status_code == 201 and r.json()["code"]  # saved and answered whatever Supabase says
        counts: dict[bytes, int] = {}
        for req in supabase.requests:
            counts[req.content] = counts.get(req.content, 0) + 1
        assert counts
        return set(counts.values())

    assert attempts(202) == {1}
    assert attempts(500) == {3}  # a server error is retried (three attempts per publish) before giving up
    assert attempts(401) == {1}  # a refusal (wrong key) is not retried


def test_without_supabase_settings_nothing_is_published():
    assert realtime.broadcaster.enabled is False


# ---------------------------------------------------------------- the customer app on a hosted server

def test_an_inbox_entry_is_published_to_its_own_install_only(supabase):
    from app import customer
    from app.customer_api import send_new_notifications
    from test_bookings_staff import install

    c = fresh_client()
    mine, _other = install(c), install(c)
    me = c.get("/api/me", headers=mine).json()
    customer.take_new_notifications()  # drop what signing up may have written
    supabase.requests.clear()
    customer.notify(svc.find_user(me["username"])["id"], "booking", "A title", "A body", "/booking/x")
    asyncio.run(send_new_notifications())
    sent = [m for m in supabase.messages() if m["payload"]["type"] == "notification"]
    assert [m["topic"] for m in sent] == [realtime.install_topic(f"user-app:{me['username']}")]
    assert sent[0]["private"] is True and sent[0]["payload"]["notification"]["title"] == "A title"


def test_booking_and_patient_changes_reach_only_staff_who_may_read_them():
    for kind, permission in (("booking", "bookings.view"), ("patient", "patients.view")):
        topics = {t for t, _ in realtime.plan({"type": kind})}
        assert topics == {f"emt:staff:{r.value}" for r in STAFF if has_permission(r, permission)}
