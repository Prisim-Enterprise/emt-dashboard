"""Shift records: going online stores the time and the phone's position; ending the shift needs the crew's note."""

import pytest

from helpers import H, fresh_client, responder_ids
from test_crew import add_crew, answers, sign_in

HERE = {"lat": 12.9301, "lng": 77.5812, "accuracy_m": 9.5}
THERE = {"lat": 12.9512, "lng": 77.6003}


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def status(c, vehicle, to, who=None, **more):
    return c.post(f"/api/responders/{responder_ids(c)[vehicle]}/status", json={"status": to, **more}, headers=H(c, who or vehicle))


def records(c, vehicle):
    return [r for r in c.get("/api/duty", headers=H(c, "vikram")).json() if r["responder_code"] == vehicle]


def test_going_online_stores_time_and_position_and_the_end_needs_a_note(c):
    assert status(c, "B-JAY-1", "OFFLINE", who="asha").status_code == 200  # the seed starts it online, with no record
    assert records(c, "B-JAY-1") == []

    assert status(c, "B-JAY-1", "AVAILABLE", **HERE).status_code == 200
    assert status(c, "B-JAY-1", "AVAILABLE", **THERE).status_code == 200  # a repeat after a lost answer: no second record
    (r,) = records(c, "B-JAY-1")
    assert r["open"] and r["end"] is None and r["note"] is None and r["responder_type"] == "BIKE"
    assert r["start"]["by"] == "bike:B-JAY-1" and r["start"]["at"]
    assert {k: r["start"][k] for k in HERE} == HERE and r["start"]["distance_km"] is not None

    for note in (None, "", "  ", "ok"):
        refused = status(c, "B-JAY-1", "OFFLINE", note=note, **THERE)
        assert refused.status_code == 409 and refused.json()["code"] == "NOTE_NEEDED", note
    assert records(c, "B-JAY-1")[0]["open"]
    assert c.get("/api/responders", headers=H(c, "asha")).json()[0]  # still readable
    assert {x["code"]: x["status"] for x in c.get("/api/responders", headers=H(c, "asha")).json()}["B-JAY-1"] == "AVAILABLE"

    assert status(c, "B-JAY-1", "OFFLINE", note="  Two cases,\n fuel is low  ", **THERE).status_code == 200
    (r,) = records(c, "B-JAY-1")
    assert not r["open"] and r["note"] == "Two cases, fuel is low" and r["end_reason"] == "ENDED_BY_CREW"
    assert r["end"]["lat"] == THERE["lat"] and r["end"]["lng"] == THERE["lng"] and r["end"]["by"] == "bike:B-JAY-1"
    assert r["hours"] >= 0
    assert status(c, "B-JAY-1", "OFFLINE").status_code == 200  # already offline: the repeat needs no note

    mine = c.get("/api/me/duty", headers=H(c, "B-JAY-1")).json()
    assert mine["open"] is None and [x["id"] for x in mine["recent"]] == [r["id"]]
    assert status(c, "B-JAY-1", "AVAILABLE").status_code == 200  # no position: stored all the same
    mine = c.get("/api/me/duty", headers=H(c, "B-JAY-1")).json()
    assert mine["open"]["start"]["lat"] is None and len(mine["recent"]) == 2


def test_a_vehicle_online_before_shift_records_existed_also_needs_the_note(c):
    refused = status(c, "B-JAY-1", "OFFLINE")
    assert refused.status_code == 409 and refused.json()["code"] == "NOTE_NEEDED"
    assert status(c, "B-JAY-1", "OFFLINE", note="End of day").status_code == 200


def test_dispatch_takes_a_vehicle_offline_without_a_note_and_its_position_is_not_the_phones(c):
    status(c, "B-JAY-1", "OFFLINE", who="asha")
    assert status(c, "B-JAY-1", "AVAILABLE", who="asha", **HERE).status_code == 200
    (r,) = records(c, "B-JAY-1")
    assert r["start"]["by"] == "dispatcher:asha" and r["start"]["lat"] is None
    assert status(c, "B-JAY-1", "OFFLINE", who="asha").status_code == 200
    (r,) = records(c, "B-JAY-1")
    assert not r["open"] and r["end_reason"] == "SET_OFFLINE_BY_STAFF" and r["note"] is None


def test_deactivating_a_vehicle_ends_its_record(c):
    status(c, "B-JAY-1", "OFFLINE", who="asha")
    status(c, "B-JAY-1", "AVAILABLE", **HERE)
    assert c.post(f"/api/admin/responders/{responder_ids(c)['B-JAY-1']}/deactivate", headers=H(c, "admin")).status_code == 200
    (r,) = records(c, "B-JAY-1")
    assert not r["open"] and r["end_reason"] == "VEHICLE_DEACTIVATED"


def test_half_a_position_and_a_bad_day_are_refused(c):
    assert status(c, "B-JAY-1", "AVAILABLE", lat=12.93).status_code == 422
    assert c.get("/api/duty?day=yesterday", headers=H(c, "vikram")).status_code == 422
    assert c.get("/api/duty?day=2020-01-01", headers=H(c, "vikram")).json() == [
        r for r in c.get("/api/duty", headers=H(c, "vikram")).json() if r["open"]
    ]
    assert c.get("/api/me/duty", headers=H(c, "asha")).status_code == 403


def test_ambulance_crew_end_their_shift_with_a_note_and_the_ambulance_record_carries_it(c):
    add_crew(c)
    h = sign_in(c)
    amb = responder_ids(c)["AMB-02"]
    c.post(f"/api/responders/{amb}/status", json={"status": "OFFLINE"}, headers=H(c, "asha"))
    shift = c.post("/api/crew/shift/start", json={}, headers=h).json()
    tpl = c.get("/api/crew/checklist/template", headers=h).json()
    c.post("/api/crew/checklist", json={"shift_id": shift["id"], "template_version": tpl["version"], "items": answers(tpl)}, headers=h)
    assert c.post(f"/api/responders/{amb}/status", json={"status": "AVAILABLE", **HERE}, headers=h).status_code == 200
    (r,) = records(c, "AMB-02")
    assert r["open"] and r["person"] == "Demo Driver" and r["crew_role"] == "DRIVER" and r["start"]["lat"] == HERE["lat"]

    refused = c.post("/api/crew/shift/end", json={}, headers=h)
    assert refused.status_code == 409 and refused.json()["code"] == "NOTE_NEEDED"
    ended = c.post("/api/crew/shift/end", json={"note": "Oxygen refilled at base", **THERE}, headers=h)
    assert ended.status_code == 200 and ended.json()["end_note"] == "Oxygen refilled at base"
    (r,) = records(c, "AMB-02")
    assert not r["open"] and r["note"] == "Oxygen refilled at base" and r["end"]["lat"] == THERE["lat"]
