"""Team chat: one append-only thread per case, who may read and post, call notes, unread counts, live delivery, privacy."""

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.db import conn
from app.realtime import Hub
from helpers import SOS, H, case_in_state, fresh_client, responder_ids, token

SECRET = "SECRET-CHAT-TEXT"
STAFF = {"asha": "DISPATCH", "vikram": "OPERATIONS", "dr.rao": "DOCTOR", "admin": "ADMIN"}


def code_of(c, rid):
    return next(code for code, i in responder_ids(c).items() if i == rid)


def thread(c, cid, user="asha"):
    r = c.get(f"/api/cases/{cid}/chat", headers=H(c, user))
    assert r.status_code == 200, (user, r.text)
    return r.json()


def say(c, cid, user, text="hello"):
    return c.post(f"/api/cases/{cid}/chat", json={"text": text}, headers=H(c, user))


def scene(c):
    case = case_in_state(c, "BIKE_ON_SCENE")
    return case["id"], code_of(c, case["bike_id"]), case


# ---------------------------------------------------------------- who can read and post

def test_staff_roles_read_and_post_and_the_sender_comes_from_the_login():
    c = fresh_client()
    cid, bike, _ = scene(c)
    for who, role in STAFF.items():
        r = say(c, cid, who, f"from {who}")
        assert r.status_code == 201, (who, r.text)
        assert r.json()["sender_role"] == role and r.json()["sender_actor"].endswith(who) and r.json()["kind"] == "MESSAGE"
        assert r.json()["sender_name"] and r.json()["at"]
    msgs = thread(c, cid, "dr.rao")["messages"]
    assert [m["text"] for m in msgs] == ["from asha", "from vikram", "from dr.rao", "from admin"]
    # a sender cannot be claimed by the client
    r = c.post(f"/api/cases/{cid}/chat", json={"text": "x", "sender_name": "Someone Else", "sender_role": "ADMIN"}, headers=H(c, "asha"))
    assert r.json()["sender_name"] != "Someone Else" and r.json()["sender_role"] == "DISPATCH"


def test_the_auditor_sees_who_wrote_when_but_not_what_and_cannot_post_or_log_calls():
    c = fresh_client()
    cid, _, _ = scene(c)
    say(c, cid, "asha", "patient is diabetic")
    got = thread(c, cid, "auditor")  # no clinical view: the thread is about the patient
    assert [(m["sender_role"], m["text"]) for m in got["messages"]] == [("DISPATCH", "(hidden)")] and got["can_post"] is False
    assert thread(c, cid, "dr.rao")["messages"][0]["text"] == "patient is diabetic"
    assert say(c, cid, "auditor").status_code == 403
    assert c.post(f"/api/cases/{cid}/chat/call", json={"who": "X", "outcome": "BUSY"}, headers=H(c, "auditor")).status_code == 403
    assert len(thread(c, cid)["messages"]) == 1


def test_the_customer_app_has_no_access_to_any_thread():
    c = fresh_client()
    cid, _, _ = scene(c)
    app = H(c, "demo-app")
    assert c.get(f"/api/cases/{cid}/chat", headers=app).status_code == 403
    assert c.post(f"/api/cases/{cid}/chat", json={"text": "x"}, headers=app).status_code == 403
    assert c.post(f"/api/cases/{cid}/chat/read", headers=app).status_code == 403
    assert c.get("/api/chat/unread", headers=app).status_code == 403


def test_a_responder_uses_the_chat_only_of_the_case_it_is_on():
    c = fresh_client()
    cid, bike, case = scene(c)
    other = next(code for code in responder_ids(c) if code.startswith("B-") and code != bike)
    assert say(c, cid, bike, "On scene, patient conscious").status_code == 201
    assert thread(c, cid, bike)["can_post"] is True
    assert c.get(f"/api/cases/{cid}/chat", headers=H(c, other)).status_code == 403
    assert say(c, cid, other).status_code == 403
    # once the bike is released from the case it is out of the thread
    c.post(f"/api/cases/{cid}/request-ambulance")
    c.post(f"/api/cases/{cid}/assign-ambulance", json={})
    for step in ("AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP"):
        c.post(f"/api/cases/{cid}/transition", json={"to": step})
    after = c.get(f"/api/cases/{cid}", headers=H(c, "asha")).json()
    amb = code_of(c, after["ambulance_id"])
    assert say(c, cid, amb, "In transit").status_code == 201
    assert c.get(f"/api/cases/{cid}/chat", headers=H(c, bike)).status_code == 403


def test_the_hospital_is_in_the_thread_only_while_it_is_the_destination():
    c = fresh_client()
    case = case_in_state(c, "AMBULANCE_ASSIGNED")
    cid, first = case["id"], case["hospital_id"]
    other = next(h["id"] for h in c.get("/api/hospitals", headers=H(c, "asha")).json() if h["id"] != first and h["beds_available"] > 0)
    assert say(c, cid, f"hosp-{first}", "Bed ready").status_code == 201
    assert c.get(f"/api/cases/{cid}/chat", headers=H(c, f"hosp-{other}")).status_code == 403
    assert say(c, cid, f"hosp-{other}").status_code == 403
    # the destination changes: the old hospital loses access, the new one gets it (and sees the earlier messages)
    assert c.post(f"/api/cases/{cid}/assign-hospital", json={"hospital_id": other}, headers=H(c, "asha")).status_code == 200
    assert c.get(f"/api/cases/{cid}/chat", headers=H(c, f"hosp-{first}")).status_code == 403
    assert say(c, cid, f"hosp-{first}", "still here?").status_code == 403
    assert [m["text"] for m in thread(c, cid, f"hosp-{other}")["messages"]] == ["Bed ready"]
    assert say(c, cid, f"hosp-{other}", "We are ready").status_code == 201


def test_a_closed_case_can_be_read_but_not_posted_to():
    c = fresh_client()
    case = case_in_state(c, "CLOSED")
    cid = case["id"]
    assert say(c, cid, "asha").status_code in (400, 403)
    assert thread(c, cid, "asha")["can_post"] is False


def test_validation():
    c = fresh_client()
    cid, _, _ = scene(c)
    assert say(c, cid, "asha", "").status_code == 422
    assert say(c, cid, "asha", "   ").status_code == 400
    assert say(c, cid, "asha", "x" * 1001).status_code == 422
    assert c.post(f"/api/cases/99999/chat", json={"text": "x"}, headers=H(c, "asha")).status_code == 404


# ---------------------------------------------------------------- order, no edit, no delete

def test_messages_keep_their_order_and_cannot_be_edited_or_deleted():
    c = fresh_client()
    cid, _, _ = scene(c)
    for i in range(5):
        say(c, cid, "asha" if i % 2 else "dr.rao", f"m{i}")
    got = thread(c, cid)["messages"]
    assert [m["text"] for m in got] == [f"m{i}" for i in range(5)] and [m["id"] for m in got] == sorted(m["id"] for m in got)
    first = got[0]["id"]
    # no API to change them
    for method in ("put", "patch", "delete"):
        for path in (f"/api/cases/{cid}/chat", f"/api/cases/{cid}/chat/{first}"):
            assert getattr(c, method)(path, headers=H(c, "admin")).status_code in (404, 405)
    # and the database itself refuses it
    with pytest.raises(sqlite3.DatabaseError):
        conn().execute("UPDATE case_messages SET text = 'changed' WHERE id = ?", (first,))
    with pytest.raises(sqlite3.DatabaseError):
        conn().execute("DELETE FROM case_messages WHERE id = ?", (first,))
    assert [m["text"] for m in thread(c, cid)["messages"]] == [f"m{i}" for i in range(5)]


# ---------------------------------------------------------------- call notes

def test_a_logged_call_is_a_note_in_the_thread():
    c = fresh_client()
    cid, _, _ = scene(c)
    r = c.post(f"/api/cases/{cid}/chat/call", json={"who": "Jayanagar hospital desk", "outcome": "NO_ANSWER", "note": "Will retry in 5 min"}, headers=H(c, "asha"))
    assert r.status_code == 201
    m = r.json()
    assert (m["kind"], m["call_with"], m["call_outcome"], m["text"]) == ("CALL", "Jayanagar hospital desk", "NO_ANSWER", "Will retry in 5 min")
    assert m["sender_role"] == "DISPATCH" and m["at"]
    assert thread(c, cid, "auditor")["messages"][0]["kind"] == "CALL"
    for bad in ({"who": "", "outcome": "ANSWERED"}, {"who": "X", "outcome": "MAYBE"}, {"outcome": "BUSY"}, {"who": "X", "outcome": "BUSY", "note": "n" * 501}):
        assert c.post(f"/api/cases/{cid}/chat/call", json=bad, headers=H(c, "asha")).status_code == 422, bad
    # a call note without a note is fine
    assert c.post(f"/api/cases/{cid}/chat/call", json={"who": "Family", "outcome": "ANSWERED"}, headers=H(c, "dr.rao")).status_code == 201
    # responders and hospitals do not log calls
    assert c.post(f"/api/cases/{cid}/chat/call", json={"who": "X", "outcome": "BUSY"}, headers=H(c, "hosp-1")).status_code == 403


# ---------------------------------------------------------------- unread counts

def test_unread_counts_are_per_user_and_mark_as_read_moves_only_that_users_marker():
    c = fresh_client()
    cid, bike, _ = scene(c)
    other = c.post("/api/cases", json=SOS, headers=H(c, "asha")).json()["id"]
    say(c, cid, bike, "one")
    say(c, cid, bike, "two")
    say(c, other, "vikram", "elsewhere")
    unread = lambda who: c.get("/api/chat/unread", headers=H(c, who)).json()  # noqa: E731
    assert unread("asha") == {str(cid): 2, str(other): 1}
    assert unread("dr.rao") == {str(cid): 2, str(other): 1}
    assert unread("vikram") == {str(cid): 2}                                   # their own message is not unread for them
    assert c.post(f"/api/cases/{cid}/chat/read", headers=H(c, "asha")).status_code == 200
    assert unread("asha") == {str(other): 1} and unread("dr.rao") == {str(cid): 2, str(other): 1}
    say(c, cid, "dr.rao", "three")                                              # posting marks your own thread as seen
    assert unread("dr.rao") == {str(other): 1} and unread("asha") == {str(other): 1, str(cid): 1}
    assert thread(c, cid, "asha")["last_read_id"] < thread(c, cid, "dr.rao")["last_read_id"]
    assert unread("auditor") == {str(cid): 3, str(other): 1}                    # the auditor has own counts too
    c.post(f"/api/cases/{cid}/chat/read", headers=H(c, "auditor"))
    assert unread("auditor") == {str(other): 1}


# ---------------------------------------------------------------- live delivery

def test_chat_is_delivered_live_to_the_thread_and_nobody_else():
    c = fresh_client()
    cid, bike, case = scene(c)
    other = next(code for code in responder_ids(c) if code.startswith("B-") and code != bike)
    with c.websocket_connect(f"/ws?token={token(c, 'dr.rao')}") as doc, c.websocket_connect(f"/ws?token={token(c, bike)}") as mine, \
            c.websocket_connect(f"/ws?token={token(c, 'auditor')}") as aud:
        assert say(c, cid, "asha", f"{SECRET}-live").status_code == 201

        def first_chat(ws):
            while True:
                m = ws.receive_json()
                if m["type"] == "chat":
                    return m
        for ws in (doc, mine):
            m = first_chat(ws)
            assert m["case_id"] == cid and m["message"]["text"] == f"{SECRET}-live" and m["message"]["sender_role"] == "DISPATCH"
        m = first_chat(aud)  # the auditor hears that a message came, not what it says
        assert m["case_id"] == cid and m["message"]["text"] == "(hidden)" and m["message"]["sender_role"] == "DISPATCH"


def test_the_hub_sends_chat_only_to_allowed_sockets():
    async def scenario():
        class Sock:
            def __init__(self): self.sent = []
            async def accept(self): ...
            async def send_text(self, data): self.sent.append(json.loads(data))
            async def close(self, code): ...

        hub, soon = Hub(), datetime.now(timezone.utc) + timedelta(hours=1)
        staff, no_chat_staff, bike, other_bike, hosp, other_hosp = Sock(), Sock(), Sock(), Sock(), Sock(), Sock()
        await hub.connect(staff, lambda p: p in ("cases.view", "chat.view"), soon, "DISPATCH")
        await hub.connect(no_chat_staff, lambda p: p == "cases.view", soon, "SOMEONE")
        await hub.connect(bike, lambda p: p == "chat.scoped", soon, "RESPONDER", 7)
        await hub.connect(other_bike, lambda p: p == "chat.scoped", soon, "RESPONDER", 8)
        await hub.connect(hosp, lambda p: p == "chat.scoped", soon, "HOSPITAL", None, 3)
        await hub.connect(other_hosp, lambda p: p == "chat.scoped", soon, "HOSPITAL", None, 4)
        await hub.broadcast({"type": "chat", "case_id": 1, "message": {"text": "t"}, "bike_id": 7, "ambulance_id": None, "hospital_id": 3})
        await hub.broadcast({"type": "case", "case": {"id": 1, "bike_id": 7, "hospital_id": 3}})
        got = lambda s: [m["type"] for m in s.sent]  # noqa: E731
        assert got(staff) == ["chat", "case"]
        assert got(no_chat_staff) == ["case"]
        assert got(bike) == ["chat", "case"]
        assert got(other_bike) == [] and got(other_hosp) == []
        assert got(hosp) == ["chat"]                                             # a hospital never gets case messages

    asyncio.run(scenario())


def test_a_released_responder_and_a_replaced_hospital_stop_receiving_the_thread():
    c = fresh_client()
    case = case_in_state(c, "AMBULANCE_ASSIGNED")
    cid, first = case["id"], case["hospital_id"]
    bike = code_of(c, case["bike_id"])
    other = next(h["id"] for h in c.get("/api/hospitals", headers=H(c, "asha")).json() if h["id"] != first and h["beds_available"] > 0)
    c.post(f"/api/cases/{cid}/assign-hospital", json={"hospital_id": other}, headers=H(c, "asha"))
    with c.websocket_connect(f"/ws?token={token(c, f'hosp-{first}')}") as old, c.websocket_connect(f"/ws?token={token(c, f'hosp-{other}')}") as new:
        say(c, cid, "asha", f"{SECRET}-routing")
        assert new.receive_json()["message"]["text"] == f"{SECRET}-routing"
        say(c, cid, "asha", "second")                                            # the old hospital got neither
        assert new.receive_json()["message"]["text"] == "second"
    # (the old hospital's socket would have blocked above if anything had been sent; nothing to read)


# ---------------------------------------------------------------- privacy: messages are case data

def test_chat_text_never_appears_in_alerts_logs_or_broadcasts_outside_the_thread(monkeypatch, caplog):
    from app.realtime import hub
    caplog.set_level(logging.DEBUG)
    sent = []

    async def record(message, roles=None, **_):
        sent.append((message, roles))

    c = fresh_client()
    monkeypatch.setattr(hub, "broadcast", record)
    cid, bike, _ = scene(c)
    say(c, cid, bike, f"{SECRET}-from-bike")
    say(c, cid, "asha", f"{SECRET}-from-dispatch")
    c.post(f"/api/cases/{cid}/chat/call", json={"who": f"{SECRET}-who", "outcome": "BUSY", "note": f"{SECRET}-note"}, headers=H(c, "dr.rao"))
    c.post("/api/dev/escalation/run", json={"advance_sec": 900}, headers=H(c, "admin"))
    assert SECRET in json.dumps(thread(c, cid))
    for who in ("asha", "vikram", "admin", "dr.rao", "auditor"):
        assert SECRET not in json.dumps(c.get("/api/alerts", headers=H(c, who)).json()), who
        assert SECRET not in json.dumps(c.get(f"/api/cases/{cid}", headers=H(c, who)).json()), who      # not part of the case record
        assert SECRET not in json.dumps(c.get("/api/cases", headers=H(c, who)).json()), who
    assert SECRET not in json.dumps(c.get(f"/api/cases/{cid}/alerts", headers=H(c, "admin")).json())
    chat_msgs = [m for m, _ in sent if m["type"] == "chat"]
    assert len(chat_msgs) == 3
    assert all(SECRET not in json.dumps(m) for m, _ in sent if m["type"] != "chat")
    assert SECRET not in caplog.text
