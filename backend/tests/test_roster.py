"""The shift roster: planning a person's shifts, the week's cover, copying a week, who is on shift now, and a person's own
shifts in their app. The clock is fixed (db.clock_override) so the tests do not depend on the hour they run at."""

from datetime import datetime, timedelta, timezone

import pytest

from app import auth
from app.db import clock_override, conn
from helpers import DETAILS, H, fresh_client, responder_ids

IST = timezone(timedelta(hours=5, minutes=30))
WED = datetime(2027, 1, 6, 10, 0, tzinfo=IST)  # Wednesday 10:00 India time: the morning shift (06:00-14:00) is running
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
NEAR = {"lat": 12.9250, "lng": 77.5938}  # Jayanagar


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)
    # The sign-ins made while the clock was moved are stamped in the future, and the sign-in log survives a reset (it is
    # an audit trail): left there, they would make later tests' sign-in limits count from 2027.
    conn().execute("DELETE FROM auth_events WHERE at > ?", (datetime.now(timezone.utc).isoformat(timespec="milliseconds"),))


def at(when: datetime):
    return clock_override(when.astimezone(timezone.utc))


def add(c, vehicle, phone, name, details=True, **extra):
    body = {"name": name, "phone": phone, "responder_id": responder_ids(c)[vehicle], **(DETAILS if details else {}), **extra}
    r = c.post("/api/admin/riders", json=body, headers=H(c, "admin"))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def plan(c, rider, day, shifts, user="vikram"):
    return c.put(f"/api/roster/{day}/{rider}", json={"shifts": shifts}, headers=H(c, user))


def week(c, day="2027-01-06"):
    r = c.get(f"/api/roster/week?day={day}", headers=H(c, "asha"))
    assert r.status_code == 200, r.text
    return r.json()


def sign_in(c, phone):
    auth.reset_code_throttle()
    code = c.post("/api/auth/otp/request", json={"phone": phone}, headers={"Authorization": ""}).json()["dev_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}, headers={"Authorization": ""})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_plan_a_week_and_see_its_cover(c):
    with at(WED):
        asha, ravi = add(c, "B-JAY-1", "98450 70001", "Demo Asha"), add(c, "B-JAY-2", "98450 70002", "Demo Ravi")
        medic = add(c, "AMB-02", "98450 70003", "Demo Medic", crew_role="PARAMEDIC")
        for rider in (asha, ravi, medic):
            assert plan(c, rider, "2027-01-07", [1]).status_code == 200
        assert plan(c, asha, "2027-01-08", [3, 3]).json()["shifts"] == [3]  # the same shift twice is once

        w = week(c)
        assert (w["from"], w["to"], w["today"]) == ("2027-01-04", "2027-01-10", "2027-01-06")
        assert [s["name"] for s in w["shifts"]] == ["06:00-14:00", "14:00-22:00", "22:00-06:00"]
        people = {p["name"]: p for p in w["people"]}
        assert people["Demo Asha"]["plan"] == {"2027-01-07": [1], "2027-01-08": [3]}
        assert people["Demo Medic"]["responder_type"] == "AMBULANCE" and "id_number" not in people["Demo Medic"]
        thursday = w["cover"]["2027-01-07"]["1"]
        assert (thursday["bikes"], thursday["ambulances"]) == (2, 1)
        jayanagar = next(s for s in thursday["short"] if s["area"] == "Jayanagar")
        assert (jayanagar["have"], jayanagar["need"]) == (2, w["min_bikes_per_area"]) == (2, 3)
        assert w["cover"]["2027-01-07"]["2"]["bikes"] == 0
        assert w["over"]["2027-01-05"] == [1, 2, 3] and w["over"]["2027-01-06"] == [] and w["over"]["2027-01-07"] == []

        # Taking someone off: an empty list. Each real change is in the admin log with who made it.
        assert plan(c, ravi, "2027-01-07", []).json()["changed"] is True
        assert plan(c, ravi, "2027-01-07", []).json()["changed"] is False
        assert week(c)["cover"]["2027-01-07"]["1"]["bikes"] == 1
    rows = conn().execute("SELECT actor, action, before, after FROM config_audit WHERE entity = 'roster' ORDER BY id").fetchall()
    assert len(rows) == 5 and len({r["actor"] for r in rows}) == 1 and rows[0]["actor"].endswith(":vikram")
    assert '"06:00-14:00"' in rows[-1]["before"] and '"shifts": []' in rows[-1]["after"]


def test_a_shift_that_is_over_cannot_change(c):
    with at(datetime(2027, 1, 6, 15, 0, tzinfo=IST)):  # the afternoon shift is running
        rider = add(c, "B-JAY-1", "98450 70011", "Demo Rider")
        r = plan(c, rider, "2027-01-06", [1])
        assert r.status_code == 409 and r.json()["code"] == "SHIFT_OVER"
        assert plan(c, rider, "2027-01-05", [3]).json()["code"] == "SHIFT_OVER"
        assert plan(c, rider, "2027-01-06", [2, 3]).status_code == 200  # the running one may still be added
    with at(datetime(2027, 1, 7, 2, 0, tzinfo=IST)):  # past midnight: yesterday's night shift is still running
        assert plan(c, rider, "2027-01-06", [3]).json()["code"] == "SHIFT_OVER"  # the afternoon one is over: it stays
        assert plan(c, rider, "2027-01-06", [2]).status_code == 200  # the running night one can still be taken off (sent home)


def test_warnings_when_details_are_missing_or_there_is_no_break(c):
    with at(WED):
        rider = add(c, "B-JAY-1", "98450 70021", "Demo New", details=False)
        r = plan(c, rider, "2027-01-07", [1]).json()
        assert r["warnings"] == ["Demo New cannot check in until the dashboard team enters: ID proof, driving licence."]
        c.patch(f"/api/admin/riders/{rider}", json=DETAILS, headers=H(c, "admin"))
        assert plan(c, rider, "2027-01-07", [1, 2]).json()["warnings"] == ["Demo New would work 16 hours without a break."]
        assert plan(c, rider, "2027-01-07", [1, 3]).json()["warnings"] == []  # a gap between them
        r = plan(c, rider, "2027-01-08", [1]).json()  # Thursday's night shift runs into Friday's morning
        assert r["warnings"] == ["Demo New would work 16 hours without a break."]


def test_only_planners_plan_and_people_who_left_are_not_planned(c):
    with at(WED):
        rider = add(c, "B-JAY-1", "98450 70031", "Demo Rider")
        for user, code in (("asha", 403), ("dr.rao", 403), ("auditor", 403), ("admin", 200), ("vikram", 200)):
            assert plan(c, rider, "2027-01-07", [1], user).status_code == code, user
        assert plan(c, 9999, "2027-01-07", [1]).status_code == 404
        assert plan(c, rider, "2027-01-07", [4]).status_code == 400
        assert plan(c, rider, "9999-12-31", [1]).status_code == 400 and plan(c, rider, "31-12-2027", [1]).status_code == 400
        assert c.get("/api/roster/week?day=9999-12-31", headers=H(c, "vikram")).status_code == 400
        assert c.post(f"/api/admin/riders/{rider}/deactivate", headers=H(c, "admin")).status_code == 200
        r = plan(c, rider, "2027-01-08", [1])
        assert r.status_code == 409 and r.json()["code"] == "NOT_WORKING", r.text
        assert plan(c, rider, "2027-01-07", []).status_code == 200  # taking them off still works
        assert all(p["rider_id"] != rider for p in week(c)["people"])  # left, and nothing planned: not listed


def test_copy_last_week(c):
    with at(datetime(2026, 12, 30, 9, 0, tzinfo=IST)):  # the Wednesday before
        a, b = add(c, "B-JAY-1", "98450 70041", "Demo A"), add(c, "B-JAY-2", "98450 70042", "Demo B")
        plan(c, a, "2026-12-30", [1]), plan(c, a, "2027-01-01", [2]), plan(c, b, "2027-01-03", [3])
    with at(WED):
        plan(c, b, "2027-01-10", [1])  # already planned this Sunday: copying leaves it as it is
        r = c.post("/api/roster/copy-week", json={"day": "2027-01-06"}, headers=H(c, "vikram")).json()
        # Wednesday's morning shift is running, so it is copied; nothing earlier this week was planned.
        assert (r["from"], r["to"], r["copied"], r["skipped"]) == ("2026-12-28", "2027-01-04", 2, 1)
        people = {p["name"]: p["plan"] for p in week(c)["people"]}
        assert people["Demo A"] == {"2027-01-06": [1], "2027-01-08": [2]} and people["Demo B"] == {"2027-01-10": [1]}
        again = c.post("/api/roster/copy-week", json={"day": "2027-01-06"}, headers=H(c, "vikram")).json()
        assert again["copied"] == 0
        assert c.post("/api/roster/copy-week", json={"day": "2027-01-06"}, headers=H(c, "asha")).status_code == 403


def test_who_is_on_shift_now(c):
    with at(datetime(2027, 1, 6, 6, 10, tzinfo=IST)):  # ten minutes into the morning shift
        here = add(c, "B-JAY-1", "98450 70051", "Demo Here")
        late = add(c, "B-JAY-2", "98450 70052", "Demo Late")
        extra = add(c, "B-EC-1", "98450 70053", "Demo Extra")
        after = add(c, "AMB-02", "98450 70054", "Demo After", crew_role="PARAMEDIC")
        for rider in (here, late):
            plan(c, rider, "2027-01-06", [1])
        plan(c, after, "2027-01-06", [2])
        now = c.get("/api/roster/now", headers=H(c, "asha")).json()
        assert (now["day"], now["shift"]["name"], now["late_after_min"]) == ("2027-01-06", "06:00-14:00", 15)
        assert {p["name"]: p["status"] for p in now["planned"]} == {"Demo Here": "DUE", "Demo Late": "DUE"}
        assert [p["name"] for p in now["next"]["planned"]] == ["Demo After"] and now["next"]["shift"]["n"] == 2
        for phone in ("98450 70051", "98450 70053"):
            r = c.post("/api/me/attendance/check-in", files={"photo": ("me.jpg", JPEG)}, data=NEAR, headers=sign_in(c, phone))
            assert r.status_code == 201, r.text
    with at(datetime(2027, 1, 6, 6, 30, tzinfo=IST)):
        now = c.get("/api/roster/now", headers=H(c, "vikram")).json()
        assert {p["name"]: p["status"] for p in now["planned"]} == {"Demo Here": "CHECKED_IN", "Demo Late": "LATE"}
        assert [p["name"] for p in now["unplanned"]] == ["Demo Extra"]
        c.post("/api/me/attendance/check-out", files={"photo": ("me.jpg", JPEG)}, data=NEAR, headers=sign_in(c, "98450 70051"))
        now = c.get("/api/roster/now", headers=H(c, "vikram")).json()
        assert {p["name"]: p["status"] for p in now["planned"]}["Demo Here"] == "CHECKED_OUT"
    with at(datetime(2027, 1, 7, 1, 0, tzinfo=IST)):  # after midnight it is still Wednesday's night shift
        now = c.get("/api/roster/now", headers=H(c, "vikram")).json()
        assert (now["day"], now["shift"]["n"], now["next"]["day"], now["next"]["shift"]["n"]) == ("2027-01-06", 3, "2027-01-07", 1)
    assert c.get("/api/roster/now", headers=H(c, "dr.rao")).status_code == 403


def test_a_person_sees_their_own_shifts(c):
    with at(datetime(2027, 1, 6, 23, 0, tzinfo=IST)):
        rider = add(c, "B-JAY-1", "98450 70061", "Demo Rider")
        other = add(c, "B-JAY-2", "98450 70062", "Demo Other")
        plan(c, rider, "2027-01-06", [3]), plan(c, rider, "2027-01-08", [1]), plan(c, rider, "2027-01-30", [1]), plan(c, other, "2027-01-07", [1])
        r = c.get("/api/me/roster", headers=sign_in(c, "98450 70061"))
        assert r.status_code == 200, r.text
        mine = r.json()
        assert mine["person"]["name"] == "Demo Rider" and mine["vehicle"] == "B-JAY-1"
        assert [(s["day"], s["shift"], s["now"]) for s in mine["shifts"]] == [("2027-01-06", 3, True), ("2027-01-08", 1, False)]
        assert mine["shifts"][0]["starts"].startswith("2027-01-06T22:00") and mine["shifts"][0]["ends"].startswith("2027-01-07T06:00")
        vehicle = c.get("/api/me/roster", headers=H(c, "B-EC-1"))  # a vehicle's password does not say who
        assert vehicle.status_code == 409 and vehicle.json()["code"] == "NOT_A_PERSON"
