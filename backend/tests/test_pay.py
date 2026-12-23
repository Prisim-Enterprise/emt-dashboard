"""Weekly pay: days present times the role's rate of that day, with the average rating beside it. Amounts are test values."""

from datetime import timedelta

import pytest

from app.attendance import monday, today
from app.db import conn
from helpers import DETAILS, H, fresh_client, responder_ids
from test_attendance import NEAR, PHONE, add, mark, sign_in


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def rate(c, role, inr, from_day):
    return c.put(f"/api/pay/rates/{role}", json={"rate_inr": inr, "from_day": str(from_day)}, headers=H(c, "admin"))


def pay(c, rider, day=None):
    w = c.get("/api/pay/week", params={"day": str(day)} if day else {}, headers=H(c, "admin")).json()
    return w, next(p for p in w["people"] if p["rider_id"] == rider["id"])


def worked(rider, day, role="RIDER", review=None):
    """A finished eight-hour day, written directly: the API only records today."""
    at = f"{day}T04:00:00.000+00:00"
    out = f"{day}T12:00:00.000+00:00"
    conn().execute(
        "INSERT INTO attendance (rider_id, responder_id, crew_role, day, in_at, in_photo, in_mime, out_at, review) VALUES (?, ?, ?, ?, ?, 'x', 'image/jpeg', ?, ?)",
        (rider["id"], rider["responder_id"], role, str(day), at, out, review),
    )


LAST = monday(today()) - timedelta(days=7)


def test_days_present_times_the_rate_of_the_role(c):
    rider = add(c, **DETAILS)
    worked(rider, LAST)
    worked(rider, LAST)  # twice in one day is one day
    worked(rider, LAST + timedelta(days=1))
    worked(rider, LAST + timedelta(days=2), review="REJECTED")
    w, p = pay(c, rider, LAST)
    assert p["pay_inr"] is None and w["missing_rates"] == ["RIDER"]
    assert rate(c, "RIDER", 700, LAST).status_code == 200
    w, p = pay(c, rider, LAST)
    assert p["pay_inr"] == 1400 and p["lines"] == [{"crew_role": "RIDER", "rate_inr": 700, "days": 2}]
    assert w["total_inr"] == 1400 and w["missing_rates"] == [] and w["ended"]
    assert pay(c, rider)[1]["pay_inr"] == 0  # nobody came this week: nothing to pay


def test_a_new_rate_or_role_leaves_earlier_days_as_they_were(c):
    rider = add(c, vehicle="AMB-02", crew_role="DRIVER", **DETAILS)
    rate(c, "DRIVER", 900, LAST)
    rate(c, "PARAMEDIC", 1200, LAST)
    worked(rider, LAST, "DRIVER")
    worked(rider, LAST + timedelta(days=1), "PARAMEDIC")
    assert pay(c, rider, LAST)[1]["pay_inr"] == 2100
    r = c.patch(f"/api/admin/riders/{rider['id']}", json={"crew_role": "PARAMEDIC"}, headers=H(c, "admin"))
    assert r.status_code == 200
    assert rate(c, "DRIVER", 5000, today()).status_code == 200
    assert pay(c, rider, LAST)[1]["pay_inr"] == 2100
    refused = rate(c, "DRIVER", 5000, LAST)
    assert refused.status_code == 400 and refused.json()["detail"].startswith("from_day")
    log = c.get("/api/admin/audit?entity=pay_rate", headers=H(c, "auditor")).json()
    assert {a["after"]["rate_inr"] for a in log} == {900, 1200, 5000}


@pytest.mark.parametrize("inr", [0, -5, 10.5])
def test_wrong_rates_are_refused(c, inr):
    assert rate(c, "RIDER", inr, today()).status_code == 422


def test_the_check_in_keeps_the_role_of_that_day(c):
    rider = add(c, **DETAILS)
    mark(c, sign_in(c, PHONE), **NEAR)
    rate(c, "RIDER", 700, today())
    assert pay(c, rider)[1]["lines"] == [{"crew_role": "RIDER", "rate_inr": 700, "days": 1}]


def rated_case(c, day, hour, rating, accepted=True):
    """A case offered to B-JAY-1 at this UTC hour and rated afterwards."""
    at = f"{day}T{hour:02}"
    sos = c.post("/api/cases", json={"lat": 12.9260, "lng": 77.5850, "description": "Test", "source": "APP"}).json()
    conn().execute("UPDATE cases SET feedback_rating = ? WHERE id = ?", (rating, sos["id"]))
    conn().execute("INSERT INTO responder_assignments (responder_id, case_id, started_at, ended_at) VALUES (?, ?, ?, ?)",
                   (responder_ids(c)["B-JAY-1"], sos["id"], f"{at}:00:00.000+00:00", f"{at}:40:00.000+00:00"))
    conn().execute("INSERT INTO case_events (case_id, at, to_status, actor) VALUES (?, ?, ?, 'bike:B-JAY-1')",
                   (sos["id"], f"{at}:01:00.000+00:00", "BIKE_EN_ROUTE" if accepted else "TRIAGED"))


def bonus(c, inr, from_day):
    return c.put("/api/pay/bonus", json={"bonus_inr": inr, "from_day": str(from_day)}, headers=H(c, "admin"))


def test_the_rating_is_of_cases_accepted_while_checked_in(c):
    """Accepted at work counts; declined, or accepted outside the working hours, does not."""
    rider = add(c, **DETAILS)
    worked(rider, LAST)
    assert pay(c, rider, LAST)[1]["rating"] is None
    rated_case(c, LAST, 5, 5)
    rated_case(c, LAST, 6, 4)
    rated_case(c, LAST, 7, 1, accepted=False)
    rated_case(c, LAST, 15, 1)  # after the check-out
    p = pay(c, rider, LAST)[1]
    assert (p["rating"], p["rated_cases"]) == (4.5, 2)


def test_an_average_of_four_and_a_half_earns_the_weekly_bonus_once(c):
    rider = add(c, **DETAILS)
    rate(c, "RIDER", 700, LAST)
    worked(rider, LAST)
    worked(rider, LAST + timedelta(days=1))
    rated_case(c, LAST, 5, 5)
    rated_case(c, LAST, 6, 4)
    w, p = pay(c, rider, LAST)
    assert p["bonus_earned"] and w["bonus_inr"] is None and p["pay_inr"] == 1400  # no amount set yet
    assert bonus(c, 500, LAST + timedelta(days=3)).json()["from_week"] == str(LAST)
    w, p = pay(c, rider, LAST)
    assert (p["bonus_inr"], p["pay_inr"], w["total_inr"]) == (500, 1900, 1900)
    rated_case(c, LAST, 7, 4)  # 4.33
    p = pay(c, rider, LAST)[1]
    assert (p["bonus_earned"], p["bonus_inr"], p["pay_inr"]) == (False, 0, 1400)


def test_just_under_four_and_a_half_or_no_rating_earns_nothing(c):
    rider = add(c, **DETAILS)
    rate(c, "RIDER", 700, LAST)
    bonus(c, 500, LAST)
    worked(rider, LAST)
    assert pay(c, rider, LAST)[1]["pay_inr"] == 700  # no rating
    for hour, stars in zip(range(4, 12), [5, 5, 5, 4, 4, 4, 4, 4]):
        rated_case(c, LAST, hour, stars)
    assert pay(c, rider, LAST)[1]["bonus_inr"] == 0  # 4.375


def test_a_changed_bonus_leaves_earlier_weeks_alone(c):
    rider = add(c, **DETAILS)
    rate(c, "RIDER", 700, LAST)
    worked(rider, LAST)
    rated_case(c, LAST, 5, 5)
    bonus(c, 500, LAST)
    assert bonus(c, 0, today()).status_code == 200
    assert pay(c, rider, LAST)[1]["bonus_inr"] == 500
    assert bonus(c, 900, LAST).status_code == 400
    assert bonus(c, -1, today()).status_code == 422
    log = c.get("/api/admin/audit?entity=pay_bonus", headers=H(c, "auditor")).json()
    assert [a["after"]["bonus_inr"] for a in log] == [0, 500]
