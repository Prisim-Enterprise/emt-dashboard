"""Rider sign-in with a phone code, the rider admin, and push messages. SMS and Firebase are faked at the HTTP level."""

import json
import time
from datetime import datetime, timezone

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.websockets import WebSocketDisconnect

from app import auth, config, push, sms
from app.db import conn
from helpers import DETAILS, H, SOS, case_in_state, fresh_client, responder_ids

PHONE = "98765 43210"


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def add_rider(c, bike="B-JAY-1", phone=PHONE, name="Test Rider"):
    r = c.post("/api/admin/riders", json={"name": name, "phone": phone, "responder_id": responder_ids(c)[bike], **DETAILS}, headers=H(c, "admin"))
    assert r.status_code == 201, r.text
    return r.json()


def ask(c, phone=PHONE):
    return c.post("/api/auth/otp/request", json={"phone": phone}, headers={"Authorization": ""})


def verify(c, code, phone=PHONE):
    return c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}, headers={"Authorization": ""})


def sign_in(c, phone=PHONE):
    auth.reset_code_throttle()
    r = verify(c, ask(c, phone).json()["dev_code"], phone)
    assert r.status_code == 200, r.text
    return r.json()


def bearer(session):
    return {"Authorization": f"Bearer {session['access_token']}"}


def other(code):
    return f"{(int(code) + 1) % 10**6:06d}"


def wait_for(test, sec=5):
    end = time.monotonic() + sec
    while not test():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


# ---------------------------------------------------------------- sign-in

def test_a_rider_signs_in_and_acts_as_the_bike(c):
    rider = add_rider(c)
    assert rider["phone"] == "+919876543210" and rider["responder_code"] == "B-JAY-1" and rider["warnings"] == []
    s = sign_in(c, "+91 98765-43210")
    assert s["user"]["actor"] == "bike:B-JAY-1" and s["user"]["rider"] == {"id": rider["id"], "name": "Test Rider"}
    assert s["must_change_password"] is False
    h = bearer(s)
    assert [r["code"] for r in c.get("/api/responders", headers=h).json()] == ["B-JAY-1"]
    assert c.get("/api/stats", headers=h).status_code == 403
    fresh = c.post("/api/auth/refresh", headers=h).json()
    assert c.get("/api/me", headers=bearer(fresh)).json()["rider"]["name"] == "Test Rider"  # a renewed token is still this rider's
    assert "rider" not in c.get("/api/me", headers=H(c, "B-JAY-1")).json()


def test_a_code_works_once_and_not_after_five_wrong_tries(c):
    add_rider(c)
    code = ask(c).json()["dev_code"]
    assert verify(c, other(code)).status_code == 401
    assert verify(c, code).status_code == 200
    assert verify(c, code).status_code == 401
    auth.reset_code_throttle()
    code = ask(c).json()["dev_code"]
    assert {verify(c, other(code)).status_code for _ in range(config.OTP_MAX_TRIES)} == {401}
    assert verify(c, code).status_code == 401


def test_a_new_code_replaces_the_old_one_and_an_old_code_expires(c):
    add_rider(c)
    first = ask(c).json()["dev_code"]
    auth.reset_code_throttle()
    second = ask(c).json()["dev_code"]
    if first != second:
        assert verify(c, first).status_code == 401
    conn().execute("UPDATE rider_codes SET expires_at = '2020-01-01T00:00:00.000+00:00'")
    assert verify(c, second).status_code == 401


def test_codes_are_limited_the_same_way_for_known_and_unknown_numbers(c):
    add_rider(c)
    for phone in (PHONE, "9000000001"):
        assert ask(c, phone).status_code == 200
        again = ask(c, phone)
        assert again.status_code == 429 and 0 < int(again.headers["Retry-After"]) <= config.OTP_RESEND_SEC
        asker = auth.code_asker(auth.svc.normalize_phone(phone))  # earlier codes this hour, as another instance logged them
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")  # after the fixture's reset marker
        for _ in range(config.OTP_PER_PHONE_PER_HOUR):
            conn().execute("INSERT INTO auth_events (at, username, user_id, success, reason, ip) VALUES (?, ?, NULL, 1, ?, ?)",
                           (at, asker, auth.CODE_ASKED, "10.0.0.9"))
        late = ask(c, phone)
        assert late.status_code == 429 and int(late.headers["Retry-After"]) > 3000


def test_the_sign_in_log_counts_codes_without_keeping_the_number(c):
    assert ask(c, "9000000001").status_code == 200  # nobody has this number: it may be a stranger's
    names = [r["username"] for r in conn().execute("SELECT username FROM auth_events").fetchall()]
    assert auth.code_asker(auth.svc.normalize_phone("9000000001")) in names and not any("9000000001" in n for n in names)


def test_many_wrong_codes_from_one_network_are_refused_for_every_number(c, monkeypatch):
    add_rider(c)
    monkeypatch.setattr(config, "OTP_BAD_CODES_PER_IP_PER_HOUR", 3)
    code = ask(c).json()["dev_code"]
    for number in ("9000000001", "9000000002", "9000000003"):  # guessing across numbers, one try each
        assert verify(c, "000000", number).status_code == 401
    r = verify(c, code)  # even the right code: the address is refused before any code is checked
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 3000
    auth.reset_code_throttle()
    assert verify(c, code).status_code == 200


def test_without_sms_only_dev_shows_the_code(c, monkeypatch):
    add_rider(c)
    monkeypatch.setattr(config, "ENV", "prod")
    r = ask(c)
    assert r.status_code == 503 and "dev_code" not in r.text


def test_sms_request_and_an_answer_that_reveals_nothing(c, monkeypatch):
    rider = add_rider(c)
    sent, reply = [], {"type": "success", "message": "x"}

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=reply)

    monkeypatch.setattr(config, "MSG91_AUTH_KEY", "key")
    monkeypatch.setattr(config, "MSG91_TEMPLATE_ID", "tpl")
    monkeypatch.setattr(sms, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    known, unknown = ask(c), ask(c, "9000000001")
    assert known.status_code == unknown.status_code == 200 and known.json() == unknown.json()
    wait_for(lambda: sent)
    body = json.loads(sent[0].content)
    assert len(sent) == 1 and sent[0].headers["authkey"] == "key" and body["template_id"] == "tpl"
    assert body["recipients"][0]["mobiles"] == "919876543210"
    code = body["recipients"][0]["otp"]
    assert verify(c, code).status_code == 200

    def reasons():
        return [r["reason"] for r in conn().execute("SELECT reason FROM auth_events WHERE username = ?", (f"rider:{rider['id']}",))]
    wait_for(lambda: "CODE_SENT" in reasons())
    reply["type"] = "error"  # refused, although the HTTP status is 200
    auth.reset_code_throttle()
    ask(c)
    wait_for(lambda: "CODE_SMS_FAILED" in reasons())
    assert code not in json.dumps([dict(r) for r in conn().execute("SELECT * FROM auth_events")])


def test_bad_numbers_are_refused(c):
    for phone in ("12345", "0801234567", "+91 12345 67890", "call me", "+0123456789"):
        assert ask(c, phone).status_code == 400, phone


def test_deactivating_or_moving_a_rider_ends_the_session_at_once(c):
    rider = add_rider(c)
    admin, url = H(c, "admin"), f"/api/admin/riders/{rider['id']}"
    s = sign_in(c)
    with c.websocket_connect(f"/ws?token={s['access_token']}") as ws:
        assert c.patch(url, json={"name": "New Name"}, headers=admin).status_code == 200  # a corrected name changes nothing
        assert c.get("/api/me", headers=bearer(s)).json()["rider"]["name"] == "New Name"
        assert c.patch(url, json={"responder_id": responder_ids(c)["B-JAY-2"]}, headers=admin).status_code == 200
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4401
    assert c.get("/api/me", headers=bearer(s)).status_code == 401
    s = sign_in(c)
    assert s["user"]["actor"] == "bike:B-JAY-2"
    assert c.post(f"{url}/deactivate", headers=admin).status_code == 200
    assert c.get("/api/me", headers=bearer(s)).status_code == 401
    auth.reset_code_throttle()
    assert "dev_code" not in ask(c).json()


def test_a_pending_password_change_of_the_bike_does_not_hold_up_a_rider(c):
    add_rider(c)
    conn().execute("UPDATE users SET must_change_password = 1 WHERE username = 'B-JAY-1'")
    assert c.get("/api/cases", headers=bearer(sign_in(c))).status_code == 200


def test_rider_admin_rules(c):
    admin, ids = H(c, "admin"), responder_ids(c)
    add_rider(c)

    def post(**kw):
        return c.post("/api/admin/riders", json={"name": "X", "phone": "9000000002", "responder_id": ids["B-JAY-1"], **kw}, headers=admin)
    assert post(phone="09876543210").status_code == 400  # the same phone, written differently
    assert post(responder_id=ids["AMB-01"]).status_code == 400
    assert post(responder_id=99999).status_code == 404
    conn().execute("UPDATE users SET active = 0 WHERE username = 'B-JAY-2'")
    assert "cannot sign in" in post(responder_id=ids["B-JAY-2"]).json()["warnings"][0]
    assert len(c.get("/api/admin/riders", headers=admin).json()) == 2
    assert c.get("/api/admin/audit?entity=rider", headers=admin).json()[-1]["action"] == "create"


# ---------------------------------------------------------------- push

TOKEN = "phone-token-" + "x" * 20


@pytest.fixture
def firebase(c, tmp_path, monkeypatch):
    """Push switched on, with Google faked. `.sent` holds the messages; `.status` is what Firebase answers."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    path = tmp_path / "account.json"
    path.write_text(json.dumps({"project_id": "demo", "client_email": "x@demo", "token_uri": "https://oauth2.googleapis.com/token", "private_key": key}))

    class Fake:
        sent: list = []
        status = 200
        logins = 0

    fake = Fake()
    fake.sent = []

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            fake.logins += 1
            return httpx.Response(200, json={"access_token": "google", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer google" and request.url.path == "/v1/projects/demo/messages:send"
        fake.sent.append(json.loads(request.content)["message"])
        return httpx.Response(fake.status, json={})

    monkeypatch.setattr(config, "FCM_CREDENTIALS", str(path))
    monkeypatch.setattr(push, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    push._told.clear()
    push.check()
    yield fake
    monkeypatch.setattr(config, "FCM_CREDENTIALS", "")
    push.check()


def register(c, headers, token=TOKEN):
    r = c.post("/api/me/push-token", json={"token": token}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def offer(c, bike="B-JAY-1"):
    case = case_in_state(c, "TRIAGED", {**SOS, "description": "SECRET-DETAIL", "caller_name": "SECRET-NAME"})
    r = c.post(f"/api/cases/{case['id']}/assign-bike", json={"responder_id": responder_ids(c)[bike]})
    assert r.status_code == 200, r.text
    return case["id"]


def settle():
    wait_for(lambda: not push._tasks)


def test_one_push_per_offer_without_case_details(c, firebase):
    assert register(c, H(c, "B-JAY-1")) == {"ok": True, "enabled": True}
    case_id = offer(c)
    c.post(f"/api/cases/{case_id}/patient", json={"name": "SECRET-PATIENT"})  # a change while the offer waits: no second push
    settle()
    assert len(firebase.sent) == 1
    m = firebase.sent[0]
    assert m["fid"] == TOKEN and m["android"]["priority"] == "HIGH" and m["android"]["ttl"] == "60s"
    assert m["data"] == {"type": "offer", "case_id": str(case_id)} and "High" in m["notification"]["title"]
    assert "SECRET" not in json.dumps(m) and "Jayanagar" not in json.dumps(m)

    # Declined, then offered to the same bike again: that is a new offer.
    assert c.put("/api/admin/rules/dispatch", json={"auto_reassign": False}, headers=H(c, "admin")).status_code == 200  # the dispatcher reassigns by hand here
    c.post(f"/api/cases/{case_id}/transition", json={"to": "TRIAGED"}, headers=H(c, "B-JAY-1"))
    c.post(f"/api/cases/{case_id}/assign-bike", json={"responder_id": responder_ids(c)["B-JAY-1"]})
    settle()
    assert len(firebase.sent) == 2 and firebase.logins == 1


def test_an_automatic_reassignment_also_pushes(c, firebase):
    ids = responder_ids(c)
    for code in ids:
        if code.startswith("B-") and code != "B-JAY-1":
            register(c, H(c, code), f"{code}-{'x' * 20}")
    offer(c)
    assert firebase.sent == []
    c.post("/api/dev/escalation/run", json={"advance_sec": 90}, headers=H(c, "admin"))
    settle()
    assert len(firebase.sent) == 1


def test_who_gets_a_push(c, firebase):
    rider = add_rider(c)
    register(c, bearer(sign_in(c)))
    register(c, H(c, "B-JAY-2"), "other-bike-" + "x" * 20)
    offer(c)
    settle()
    assert [m["fid"] for m in firebase.sent] == [TOKEN]
    # The rider now rides another bike: the old one's offers are not theirs any more.
    ids = responder_ids(c)
    c.patch(f"/api/admin/riders/{rider['id']}", json={"responder_id": ids["B-JAY-3"]}, headers=H(c, "admin"))
    assert auth.svc.push_tokens(ids["B-JAY-1"]) == [] == auth.svc.push_tokens(ids["B-JAY-3"])


def test_signing_out_and_removing_the_app_end_the_pushes(c, firebase):
    ids, h = responder_ids(c), H(c, "B-JAY-1")
    register(c, h)
    c.post("/api/me/push-token/remove", json={"token": TOKEN}, headers=H(c, "B-JAY-2"))  # not their phone
    assert auth.svc.push_tokens(ids["B-JAY-1"]) == [TOKEN]
    c.post("/api/me/push-token/remove", json={"token": TOKEN}, headers=h)
    assert auth.svc.push_tokens(ids["B-JAY-1"]) == []
    register(c, h)
    firebase.status = 404
    offer(c)
    settle()
    assert auth.svc.push_tokens(ids["B-JAY-1"]) == []


def test_a_firebase_failure_never_disturbs_dispatch(c, firebase):
    register(c, H(c, "B-JAY-1"))
    firebase.status = 403
    case_id = offer(c)
    settle()
    assert len(firebase.sent) == 1 and c.get(f"/api/cases/{case_id}").json()["status"] == "BIKE_ASSIGNED"


def test_push_off_by_default_and_a_bad_key_file_stops_the_start(c, tmp_path, monkeypatch):
    assert register(c, H(c, "B-JAY-1"))["enabled"] is False
    bad = tmp_path / "bad.json"
    bad.write_text('{"private_key": "SECRET"}')
    monkeypatch.setattr(config, "FCM_CREDENTIALS", str(bad))
    with pytest.raises(RuntimeError) as e:
        push.check()
    assert "SECRET" not in str(e.value)


# ---------------------------------------------------------------- push on a host without a disk (Vercel)

def test_serverless_sends_the_push_before_answering_and_only_once_across_instances(c, firebase, monkeypatch):
    """A function may be frozen once it has answered, and each instance has its own memory."""
    register(c, H(c, "B-JAY-1"))
    monkeypatch.setattr(config, "SERVERLESS", True)
    case_id = offer(c)
    assert len(firebase.sent) == 1 and not push._tasks  # sent within the request: nothing is left for afterwards
    # Another instance sees the same open offer: "already told" is on the assignment, not in this process's memory.
    push._told.clear()
    c.post(f"/api/cases/{case_id}/patient", json={"name": "Demo"})
    assert len(firebase.sent) == 1
    told = conn().execute("SELECT pushed_at FROM responder_assignments WHERE case_id = ?", (case_id,)).fetchone()["pushed_at"]
    assert told is not None


def test_the_key_can_be_given_as_text_for_a_host_without_files(c, firebase, monkeypatch):
    account = open(config.FCM_CREDENTIALS, encoding="utf-8").read()
    monkeypatch.setattr(config, "FCM_CREDENTIALS", "")
    assert not push.configured()
    monkeypatch.setattr(config, "FCM_CREDENTIALS_JSON", account)
    push.check()
    register(c, H(c, "B-JAY-1"))
    offer(c)
    settle()
    assert len(firebase.sent) == 1
    monkeypatch.setattr(config, "FCM_CREDENTIALS_JSON", "{not json")
    with pytest.raises(RuntimeError) as e:
        push.check()
    assert "EMT_FCM_CREDENTIALS_JSON" in str(e.value) and "not json" not in str(e.value)
    monkeypatch.setattr(config, "FCM_CREDENTIALS_JSON", "")
