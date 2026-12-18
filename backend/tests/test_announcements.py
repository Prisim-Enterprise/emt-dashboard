"""Announcements: the admin sends a message to the kinds of app he chooses, and only those apps get it.

Everything goes through the HTTP API. All text here is demo text.
"""

import json

from fastapi.testclient import TestClient

from app import config
from helpers import H, fresh_client

BIKE, AMBULANCE, HOSPITAL = "B-JAY-1", "AMB-01", "hosp-7"


def new_install(c: TestClient) -> dict:
    r = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={})
    assert r.status_code == 201, r.text
    return {"id": r.json()["install_id"], "token": r.json()["access_token"], "h": {"Authorization": f"Bearer {r.json()['access_token']}"}}


def send(c: TestClient, audiences: list[str], title: str = "Demo notice", body: str = "Demo message for the apps"):
    return c.post("/api/admin/announcements", json={"title": title, "body": body, "audiences": audiences})


def titles(c: TestClient, headers: dict) -> list[str]:
    r = c.get("/api/announcements", headers=headers)
    assert r.status_code == 200, r.text
    return [a["title"] for a in r.json()]


def inbox(c: TestClient, install: dict) -> list[dict]:
    return c.get("/api/app/v1/notifications", headers=install["h"]).json()["data"]


def test_an_announcement_reaches_only_the_apps_the_admin_chose():
    c = fresh_client("admin")
    install = new_install(c)
    made = send(c, ["BIKE", "USER_APP"], title="Bikes and customers")
    assert made.status_code == 201, made.text
    assert made.json()["audiences"] == ["USER_APP", "BIKE"] and made.json()["active"] is True
    assert made.json()["created_by"] == "admin:admin" and made.json()["customer_inboxes"] >= 1
    send(c, ["AMBULANCE"], title="Ambulances only")
    send(c, ["USER_APP", "BIKE", "AMBULANCE"], title="Everyone")

    assert titles(c, H(c, BIKE)) == ["Everyone", "Bikes and customers"]          # newest first
    assert titles(c, H(c, AMBULANCE)) == ["Everyone", "Ambulances only"]
    assert titles(c, install["h"]) == ["Everyone", "Bikes and customers"]
    assert c.get("/api/announcements", headers=H(c, HOSPITAL)).status_code == 403  # there is no hospital app
    assert titles(c, {}) == ["Everyone", "Ambulances only", "Bikes and customers"]  # the admin sees all current ones
    seen = c.get("/api/announcements", headers=H(c, BIKE)).json()[0]
    assert set(seen) == {"id", "title", "body", "created_at"}                    # an app is not told who else got it, or who sent it
    assert [a["title"] for a in c.get("/api/admin/announcements").json()] == ["Everyone", "Ambulances only", "Bikes and customers"]


def test_the_customer_app_gets_it_in_its_inbox():
    c = fresh_client("admin")
    a, b = new_install(c), new_install(c)
    blocked = new_install(c)
    assert c.post(f"/api/admin/installs/{blocked['id']}/block").status_code == 200
    made = send(c, ["USER_APP"], title="Service notice", body="Demo: bookings are closed on Sunday").json()
    assert made["customer_inboxes"] >= 2
    for install in (a, b):
        entries = inbox(c, install)
        assert [(e["type"], e["title"], e["body"], e["read"]) for e in entries] == [("general", "Service notice", "Demo: bookings are closed on Sunday", False)]
        assert entries[0]["route"] is None and entries[0]["announcement"] is True  # the app pops these up
    assert inbox(c, a)[0]["id"] != inbox(c, b)[0]["id"]                          # each install has its own copy to mark as read
    assert c.post(f"/api/admin/installs/{blocked['id']}/unblock").status_code == 200
    assert inbox(c, blocked) == []                                               # a blocked install got no copy
    send(c, ["BIKE"], title="For bikes")
    assert len(inbox(c, a)) == 1                                                 # not addressed to the customer app


def test_withdrawing_hides_it_from_the_apps_but_keeps_it_for_the_admin():
    c = fresh_client("admin")
    install = new_install(c)
    made = send(c, ["USER_APP", "BIKE"], title="Short lived").json()
    gone = c.post(f"/api/admin/announcements/{made['id']}/withdraw")
    assert gone.status_code == 200 and gone.json()["active"] is False and gone.json()["withdrawn_by"] == "admin:admin"
    assert titles(c, H(c, BIKE)) == [] and titles(c, install["h"]) == [] and inbox(c, install) == []
    listed = c.get("/api/admin/announcements").json()
    assert [(a["title"], a["active"]) for a in listed] == [("Short lived", False)]
    assert c.post(f"/api/admin/announcements/{made['id']}/withdraw").status_code == 200  # again: nothing more to do
    audit = [r for r in c.get("/api/admin/audit?limit=100").json() if r["entity"] == "announcement"]
    assert sorted(r["action"] for r in audit) == ["create", "withdraw"]
    assert c.post("/api/admin/announcements/99999/withdraw").status_code == 404


def test_bad_announcements_are_refused_and_only_the_admin_may_send():
    c = fresh_client("admin")
    assert send(c, []).status_code == 422
    assert send(c, ["DOCTORS"]).status_code == 422 and send(c, ["HOSPITAL"]).status_code == 422
    assert send(c, ["BIKE"], title="   ").status_code == 400
    assert send(c, ["BIKE"], body="x" * 2001).status_code == 422
    assert c.get("/api/admin/announcements").json() == []
    assert send(c, ["BIKE", "BIKE"]).json()["audiences"] == ["BIKE"]  # a repeat is harmless
    for who in ("asha", "vikram", "dr.rao", "auditor", BIKE, HOSPITAL):
        assert c.get("/api/admin/announcements", headers=H(c, who)).status_code == 403, who
        assert c.post("/api/admin/announcements", json={"title": "T", "body": "B", "audiences": ["BIKE"]}, headers=H(c, who)).status_code == 403, who
    for who in ("asha", "vikram", "dr.rao", "auditor"):
        assert c.get("/api/announcements", headers=H(c, who)).status_code == 403, who  # the app feed is for the apps


def _next(ws, kind: str) -> dict:
    for _ in range(10):
        message = json.loads(ws.receive_text())
        if message.get("type") == kind:
            return message
    raise AssertionError(f"no {kind} message")


def test_open_apps_get_it_live():
    c = fresh_client("admin")
    install = new_install(c)
    token = lambda who: H(c, who)["Authorization"].split()[1]
    with c.websocket_connect(f"/ws?token={token(BIKE)}") as bike, c.websocket_connect(f"/ws?token={token(AMBULANCE)}") as ambulance, \
            c.websocket_connect(f"/ws?token={install['token']}") as app:
        first = send(c, ["BIKE", "USER_APP"], title="Live one").json()
        got = _next(bike, "announcement")
        assert got["action"] == "new" and got["announcement"]["title"] == "Live one" and got["announcement"]["id"] == first["id"]
        note = _next(app, "notification")["notification"]
        assert note["title"] == "Live one" and note["type"] == "general"
        send(c, ["AMBULANCE"], title="For ambulances")
        assert _next(ambulance, "announcement")["announcement"]["title"] == "For ambulances"  # its first message: the bike one never came
        c.post(f"/api/admin/announcements/{first['id']}/withdraw")
        gone = _next(bike, "announcement")
        assert gone["action"] == "withdrawn" and gone["announcement"] == {"id": first["id"]}
