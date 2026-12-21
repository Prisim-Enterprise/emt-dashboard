"""Weekly pay: days present times the daily rate of the role the person worked in that day, plus a bonus for good ratings.

Rates are kept with the day they start, so a new rate never changes what an earlier day was worth. A day counts once
however many check-ins it has, and rejected attendance does not count. The rating is the average of what callers gave
the cases the person's vehicle took while they were checked in. An average of config.PAY_BONUS_MIN_RATING or more earns the weekly bonus, the same for every role.
"""

from datetime import date, timedelta

from . import attendance, config, crew
from .db import now_iso, parse_iso
from .master import audit
from .services import BadRequest, _all, _one, _tx, conn


def rates() -> list[dict]:
    """Every rate, per role, newest start first."""
    return _all("SELECT crew_role, from_day, rate_inr, set_by, set_at FROM pay_rates ORDER BY crew_role, from_day DESC")


def set_rate(crew_role: str, rate_inr: int, from_day: date, actor: str) -> dict:
    """A role's daily rate from this day on. Earlier weeks are closed once the role has a rate: they may be paid already."""
    monday = attendance.monday(attendance.today())
    with _tx():
        started = _one("SELECT MIN(from_day) AS day FROM pay_rates WHERE crew_role = ?", (crew_role,))["day"]
        if started and from_day < monday:
            raise BadRequest(f"from_day: choose {monday.isoformat()} or later. Earlier weeks keep the rate they had")
        key = (crew_role, from_day.isoformat())
        before = _one("SELECT crew_role, from_day, rate_inr FROM pay_rates WHERE crew_role = ? AND from_day = ?", key)
        conn().execute(
            "INSERT INTO pay_rates (crew_role, from_day, rate_inr, set_by, set_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (crew_role, from_day) DO UPDATE SET rate_inr = excluded.rate_inr, set_by = excluded.set_by, set_at = excluded.set_at",
            (*key, rate_inr, actor, now_iso()),
        )
        after = {"crew_role": crew_role, "from_day": key[1], "rate_inr": rate_inr}
        if after != before:
            audit(actor, "pay_rate", crew_role, "update" if before else "create", before, after)
    return after


def bonuses() -> list[dict]:
    """Every weekly bonus amount, newest start first."""
    return _all("SELECT from_week, bonus_inr, set_by, set_at FROM pay_bonuses ORDER BY from_week DESC")


def set_bonus(bonus_inr: int, from_day: date, actor: str) -> dict:
    """The bonus from the week `from_day` is in. Earlier weeks are closed once there is a bonus, as for the rates."""
    this_week, start = attendance.monday(attendance.today()), attendance.monday(from_day)
    with _tx():
        if start < this_week and _one("SELECT 1 AS x FROM pay_bonuses LIMIT 1"):
            raise BadRequest(f"from_day: choose {this_week.isoformat()} or later. Earlier weeks keep the bonus they had")
        before = _one("SELECT from_week, bonus_inr FROM pay_bonuses WHERE from_week = ?", (start.isoformat(),))
        conn().execute(
            "INSERT INTO pay_bonuses (from_week, bonus_inr, set_by, set_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (from_week) DO UPDATE SET bonus_inr = excluded.bonus_inr, set_by = excluded.set_by, set_at = excluded.set_at",
            (start.isoformat(), bonus_inr, actor, now_iso()),
        )
        after = {"from_week": start.isoformat(), "bonus_inr": bonus_inr}
        if after != before:
            audit(actor, "pay_bonus", after["from_week"], "update" if before else "create", before, after)
    return after


def _rate_on(all_rates: list[dict], crew_role: str, day: str) -> int | None:
    return next((r["rate_inr"] for r in all_rates if r["crew_role"] == crew_role and r["from_day"] <= day), None)


def _ratings(first: str, last: str) -> dict[int, list[int]]:
    """Per person: the ratings of the cases their vehicle accepted while they were checked in, each case once."""
    rated = _all(
        "SELECT ra.responder_id, c.id AS case_id, c.feedback_rating AS rating, MIN(e.at) AS accepted_at "
        "FROM cases c JOIN responder_assignments ra ON ra.case_id = c.id JOIN responders r ON r.id = ra.responder_id "
        "JOIN case_events e ON e.case_id = c.id AND e.at >= ra.started_at AND (ra.ended_at IS NULL OR e.at <= ra.ended_at) "
        "AND e.to_status = CASE r.type WHEN 'BIKE' THEN 'BIKE_EN_ROUTE' ELSE 'AMBULANCE_EN_ROUTE' END "
        "WHERE c.feedback_rating IS NOT NULL AND EXISTS (SELECT 1 FROM attendance t WHERE t.responder_id = ra.responder_id "
        "AND t.day BETWEEN ? AND ?) GROUP BY ra.id, ra.responder_id, c.id, c.feedback_rating",
        (first, last),
    )
    found: dict[int, dict[int, int]] = {}
    for t in _all(
        "SELECT rider_id, responder_id, in_at, out_at FROM attendance WHERE day BETWEEN ? AND ? AND COALESCE(review, '') != 'REJECTED'", (first, last),
    ):
        start = parse_iso(t["in_at"])
        end = parse_iso(t["out_at"]) if t["out_at"] else start + timedelta(hours=config.ATTENDANCE_MAX_HOURS)
        for c in rated:
            if c["responder_id"] == t["responder_id"] and start <= parse_iso(c["accepted_at"]) <= end:
                found.setdefault(t["rider_id"], {})[c["case_id"]] = c["rating"]
    return {rider: list(cases.values()) for rider, cases in found.items()}


def week(day: str | None) -> dict:
    """Pay per person for the Monday-to-Sunday week around `day`. `pay_inr` includes the bonus; it is None while a
    rate it needs is not set. `bonus_inr` at the top is the week's bonus amount, None when none was ever set for it."""
    w = attendance.week(day)
    all_rates = rates()
    ratings = _ratings(w["from"], w["to"])
    bonus = next((b["bonus_inr"] for b in bonuses() if b["from_week"] <= w["from"]), None)
    people = []
    for p in w["people"]:
        worked: dict[tuple[str, int | None], int] = {}
        for d in p["days"]:
            role = p["day_roles"][d]
            key = (role, _rate_on(all_rates, role, d))
            worked[key] = worked.get(key, 0) + 1
        mine = ratings.get(p["rider_id"], [])
        # Judged on the exact average, not the rounded one that is shown.
        earned = bool(mine) and sum(mine) >= config.PAY_BONUS_MIN_RATING * len(mine)
        extra = (bonus or 0) if earned else 0
        people.append({
            **p,
            "lines": [{"crew_role": role, "rate_inr": rate, "days": n} for (role, rate), n in worked.items()],
            "pay_inr": None if any(rate is None for _, rate in worked) else sum(rate * n for (_, rate), n in worked.items()) + extra,
            "bonus_earned": earned,
            "bonus_inr": extra,
            "rating": round(sum(mine) / len(mine), 2) if mine else None,
            "rated_cases": len(mine),
        })
    today = attendance.today().isoformat()
    return {
        "from": w["from"], "to": w["to"], "ended": w["to"] < today, "people": people,
        "bonus_inr": bonus, "bonus_min_rating": config.PAY_BONUS_MIN_RATING,
        "total_inr": sum(p["pay_inr"] or 0 for p in people),
        "missing_rates": [r for r in crew.ROLES if any(x["crew_role"] == r and x["rate_inr"] is None for p in people for x in p["lines"])],
    }
