"""The shift roster: who is planned to work which shift on which day, and how that compares with who checked in.

The three shifts are the ones the reports use (Rules page, India-time start hours; placeholders 06-14, 14-22, 22-06).
Each runs to the next one's start and the third goes past midnight: like attendance, a shift belongs to the day it
starts. A shift that is over is history and is not changed. The plan names the person only; their vehicle is the one
they are on now (Admin > Riders and crew).
"""

from datetime import date, datetime, time, timedelta, timezone

from . import config
from . import crew as crew_rules
from .customer import IST
from .db import now_iso, parse_iso
from .master import audit
from .reports import shifts as _shift_table
from .services import BadRequest, Conflict, NotFound, _all, _one, _tx, conn, min_bikes_per_area

SHIFTS = (1, 2, 3)
HORIZON_DAYS = 14  # how far ahead a person's own app shows their shifts

_PEOPLE = (
    "SELECT d.id AS rider_id, d.name, d.crew_role, d.active, d.responder_id, d.id_type, d.id_number, d.licence_no, d.licence_expiry, "
    "r.code AS responder_code, r.type AS responder_type, r.active AS vehicle_active, r.operator, r.area_id, "
    "p.name AS partner_name, a.name AS area "
    "FROM riders d JOIN responders r ON r.id = d.responder_id JOIN areas a ON a.id = r.area_id "
    "LEFT JOIN ambulance_partners p ON p.id = r.partner_id"
)
_ORDER = " ORDER BY CASE r.type WHEN 'BIKE' THEN 0 ELSE 1 END, a.name, r.code, d.name, d.id"


def now() -> datetime:
    """India time now (follows db.clock_override, so tests can set the time)."""
    return parse_iso(now_iso()).astimezone(IST)


def _day(text: str | None) -> date:
    if not text:
        return now().date()
    try:
        day = date.fromisoformat(text)
    except ValueError as e:
        raise BadRequest("Dates must look like 2026-12-31") from e
    if not 2000 <= day.year <= 2100:  # far outside any plan, and the week around 9999-12-31 does not exist
        raise BadRequest("Pick a date between 2000 and 2100")
    return day


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def table() -> list[dict]:
    """The three shifts: number, name ("06:00-14:00") and India-time start and end hours."""
    return [{"n": n, **s} for n, s in zip(SHIFTS, _shift_table())]


def window(day: date, shift: dict) -> tuple[datetime, datetime]:
    """When one shift of one day starts and ends (India time). One that ends at or before its start ends the next day."""
    midnight = datetime.combine(day, time(0), IST)
    start, end = midnight + timedelta(hours=shift["start"]), midnight + timedelta(hours=shift["end"])
    return start, end if end > start else end + timedelta(days=1)


def _short(person: dict) -> dict:
    """A person as the roster shows them: no ID or licence numbers, only what is still missing."""
    out = {k: person[k] for k in ("rider_id", "name", "crew_role", "active", "responder_id", "responder_code", "responder_type",
                                  "operator", "partner_name", "area")}
    out["missing_details"] = crew_rules.missing_details(person, now().date().isoformat())
    return out


# ---------------------------------------------------------------- the week

def week(day_text: str | None) -> dict:
    """The Monday-to-Sunday week around the day: per person the shifts planned each day, and per day and shift how many
    bikes and ambulances are covered and which areas have fewer bikes than the minimum (Rules page). People who no
    longer work are listed only when they were planned that week."""
    start = monday(_day(day_text))
    days = [(start + timedelta(days=n)).isoformat() for n in range(7)]
    entries = _all("SELECT day, shift, rider_id FROM roster WHERE day BETWEEN ? AND ? ORDER BY day, shift", (days[0], days[-1]))
    plan: dict[int, dict[str, list[int]]] = {}
    for e in entries:
        plan.setdefault(e["rider_id"], {}).setdefault(e["day"], []).append(e["shift"])
    people = []
    for p in _all(_PEOPLE + _ORDER):
        if not (p["active"] and p["vehicle_active"]) and p["rider_id"] not in plan:
            continue
        people.append({**_short(p), "plan": plan.get(p["rider_id"], {}), "area_id": p["area_id"]})

    need = min_bikes_per_area()
    by_id = {p["rider_id"]: p for p in people}
    # The areas a planner can fill: active ones that have at least one active bike.
    areas = _all("SELECT DISTINCT a.id, a.name FROM areas a JOIN responders r ON r.area_id = a.id "
                 "WHERE a.active = 1 AND r.active = 1 AND r.type = 'BIKE' ORDER BY a.name")
    cover: dict[str, dict[str, dict]] = {}
    for d in days:
        cover[d] = {}
        for n in SHIFTS:
            on = [by_id[e["rider_id"]] for e in entries if e["day"] == d and e["shift"] == n and e["rider_id"] in by_id]
            bikes = {p["responder_id"]: p["area_id"] for p in on if p["responder_type"] == "BIKE"}
            ambulances = {p["responder_id"] for p in on if p["responder_type"] == "AMBULANCE"}
            per_area: dict[int, int] = {}
            for area_id in bikes.values():
                per_area[area_id] = per_area.get(area_id, 0) + 1
            short = [{"area": a["name"], "have": per_area.get(a["id"], 0), "need": need} for a in areas if per_area.get(a["id"], 0) < need]
            cover[d][str(n)] = {"bikes": len(bikes), "ambulances": len(ambulances), "short": short}
    for p in people:
        del p["area_id"]
    today = now().date().isoformat()
    return {"from": days[0], "to": days[-1], "days": days, "today": today, "shifts": table(), "min_bikes_per_area": need,
            "people": people, "cover": cover, "over": _over(days)}


def _over(days: list[str]) -> dict[str, list[int]]:
    """Per day of the week, the shifts that are already over (they cannot be changed)."""
    t, at = table(), now()
    return {d: [s["n"] for s in t if window(date.fromisoformat(d), s)[1] <= at] for d in days}


# ---------------------------------------------------------------- planning

def _planned(rider_id: int, day: date) -> list[int]:
    return [r["shift"] for r in _all("SELECT shift FROM roster WHERE rider_id = ? AND day = ? ORDER BY shift", (rider_id, day.isoformat()))]


def _names(shifts: list[int], t: list[dict]) -> list[str]:
    return [t[n - 1]["name"] for n in shifts]


def _no_break(rider_id: int, day: date, wanted: list[int], t: list[dict]) -> str | None:
    """Two or more shifts one after the other with no rest between them, one of them on this day (night then morning
    counts too): the hours, as a warning."""
    spans = []
    for d in (day - timedelta(days=1), day, day + timedelta(days=1)):
        for n in (wanted if d == day else _planned(rider_id, d)):
            spans.append((*window(d, t[n - 1]), d == day))
    spans.sort()
    longest, run, touches = 0.0, None, False
    for start, end, today in spans:
        if run and start <= run[1]:
            run = (run[0], max(run[1], end))
            touches = touches or today
            joined = True
        else:
            run, touches, joined = (start, end), today, False
        if joined and touches:
            longest = max(longest, (run[1] - run[0]).total_seconds() / 3600)
    return f"{longest:g} hours without a break" if longest else None


def set_day(rider_id: int, day_text: str, shifts: list[int], actor: str) -> dict:
    """Plan one person's shifts on one day: exactly the shifts given (none removes them). Shifts that are already over
    cannot be added or removed. Returns the plan and warnings (details still missing, no break between shifts)."""
    day, wanted, t = _day(day_text), sorted(set(shifts)), table()
    if any(n not in SHIFTS for n in wanted):
        raise BadRequest("A shift is 1, 2 or 3")
    with _tx():
        person = _one(_PEOPLE + " WHERE d.id = ?", (rider_id,))
        if not person:
            raise NotFound(f"Person {rider_id} not found")
        before = _planned(rider_id, day)
        added = [n for n in wanted if n not in before]
        at = now()
        for n in sorted(set(before) ^ set(wanted)):
            if window(day, t[n - 1])[1] <= at:
                raise Conflict("SHIFT_OVER", f"The {t[n - 1]['name']} shift on {day:%d %b} is over and cannot be changed.")
        if added and not person["active"]:
            raise Conflict("NOT_WORKING", f"{person['name']} no longer works here. Turn them back on in Admin > Riders and crew first.")
        if added and not person["vehicle_active"]:
            raise Conflict("VEHICLE_INACTIVE", f"{person['name']}'s vehicle {person['responder_code']} is switched off. Move them to another vehicle first.")
        if before != wanted:
            c, stamp = conn(), now_iso()
            for n in before:
                if n not in wanted:
                    c.execute("DELETE FROM roster WHERE rider_id = ? AND day = ? AND shift = ?", (rider_id, day.isoformat(), n))
            for n in added:
                c.execute("INSERT INTO roster (day, shift, rider_id, created_by, created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                          (day.isoformat(), n, rider_id, actor, stamp))
            what = lambda s: {"name": person["name"], "day": day.isoformat(), "shifts": _names(s, t)}  # noqa: E731
            audit(actor, "roster", rider_id, "plan", what(before), what(wanted))
    warnings = []
    missing = crew_rules.missing_details(person, at.date().isoformat())
    if wanted and missing:
        warnings.append(f"{person['name']} cannot check in until the dashboard team enters: {', '.join(missing)}.")
    if wanted and (long := _no_break(rider_id, day, wanted, t)):
        warnings.append(f"{person['name']} would work {long}.")
    return {"rider_id": rider_id, "day": day.isoformat(), "shifts": wanted, "changed": before != wanted, "warnings": warnings}


def copy_week(day_text: str, actor: str) -> dict:
    """Copy the week before into the week around the day. A person-day that already has a plan is left as it is, and so
    is any shift that is over; people who no longer work, or whose vehicle is switched off, are not copied."""
    target = monday(_day(day_text))
    source = target - timedelta(days=7)
    t, at = table(), now()
    rows = _all(
        "SELECT o.day, o.shift, o.rider_id FROM roster o JOIN riders d ON d.id = o.rider_id JOIN responders r ON r.id = d.responder_id "
        "WHERE o.day BETWEEN ? AND ? AND d.active = 1 AND r.active = 1 ORDER BY o.day, o.shift, o.rider_id",
        (source.isoformat(), (source + timedelta(days=6)).isoformat()),
    )
    copied = skipped = 0
    with _tx():
        taken = {(r["day"], r["rider_id"]) for r in _all(
            "SELECT DISTINCT day, rider_id FROM roster WHERE day BETWEEN ? AND ?", (target.isoformat(), (target + timedelta(days=6)).isoformat()))}
        for r in rows:
            day = date.fromisoformat(r["day"]) + timedelta(days=7)
            if (day.isoformat(), r["rider_id"]) in taken or window(day, t[r["shift"] - 1])[1] <= at:
                skipped += 1
                continue
            conn().execute("INSERT INTO roster (day, shift, rider_id, created_by, created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                           (day.isoformat(), r["shift"], r["rider_id"], actor, now_iso()))
            copied += 1
        if copied:
            audit(actor, "roster", None, "copy_week", {"from": source.isoformat()}, {"to": target.isoformat(), "copied": copied, "skipped": skipped})
    return {"from": source.isoformat(), "to": target.isoformat(), "copied": copied, "skipped": skipped}


# ---------------------------------------------------------------- on shift now

def _current(at: datetime, t: list[dict]) -> tuple[date, dict, datetime, datetime]:
    """The shift running at `at`: yesterday's night shift until it ends, else today's."""
    for d in (at.date() - timedelta(days=1), at.date()):
        for s in t:
            start, end = window(d, s)
            if start <= at < end:
                return d, s, start, end
    raise RuntimeError("the three shifts do not cover the whole day")  # they always do: each runs to the next start


def on_shift_now() -> dict:
    """The shift running now and the one after it: who is planned and, for the current one, whether they checked in.

    Status per planned person: CHECKED_IN (checked in and not out), CHECKED_OUT (checked out since the shift started),
    LATE (not checked in and the shift started more than ROSTER_LATE_MIN minutes ago) or DUE. `unplanned`: people
    checked in now who are not on this shift's plan."""
    t, at = table(), now()
    day, shift, start, end = _current(at, t)
    after = end + timedelta(minutes=1)
    next_day, next_shift, next_start, _ = _current(after, t)
    checked_in = {r["rider_id"]: r["in_at"] for r in _all(
        "SELECT rider_id, in_at FROM attendance WHERE out_at IS NULL AND missed_check_out = 0 AND in_at >= ?",
        (_utc(at - timedelta(hours=config.ATTENDANCE_MAX_HOURS)),))}
    checked_out = {r["rider_id"]: r["out_at"] for r in _all(
        "SELECT rider_id, MAX(out_at) AS out_at FROM attendance WHERE out_at >= ? GROUP BY rider_id", (_utc(start),))}
    late_at = start + timedelta(minutes=config.ROSTER_LATE_MIN)

    def planned(d: date, n: int) -> list[dict]:
        return [_short(p) for p in _all(_PEOPLE + " JOIN roster o ON o.rider_id = d.id WHERE o.day = ? AND o.shift = ?" + _ORDER, (d.isoformat(), n))]

    people = []
    for p in planned(day, shift["n"]):
        if p["rider_id"] in checked_in:
            status, since = "CHECKED_IN", checked_in[p["rider_id"]]
        elif p["rider_id"] in checked_out:
            status, since = "CHECKED_OUT", checked_out[p["rider_id"]]
        else:
            status, since = ("LATE" if at >= late_at else "DUE"), None
        people.append({**p, "status": status, "since": since})
    on_plan = {p["rider_id"] for p in people}
    unplanned = [{**_short(p), "since": checked_in[p["rider_id"]]} for p in _all(_PEOPLE + _ORDER)
                 if p["rider_id"] in checked_in and p["rider_id"] not in on_plan]
    return {
        "day": day.isoformat(), "shift": shift, "starts": start.isoformat(), "ends": end.isoformat(),
        "late_after_min": config.ROSTER_LATE_MIN, "planned": people, "unplanned": unplanned,
        "next": {"day": next_day.isoformat(), "shift": next_shift, "starts": next_start.isoformat(), "planned": planned(next_day, next_shift["n"])},
    }


def _utc(at: datetime) -> str:
    """As timestamps are stored (db.now_iso), so they compare as text."""
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds")


# ---------------------------------------------------------------- the person's own app

def mine(rider_id: int | None, responder_id: int | None) -> dict:
    """The signed-in person's planned shifts that are not over yet, for the next two weeks, first first."""
    from .attendance import _person

    rider = _person(rider_id, responder_id)
    t, at = table(), now()
    first = at.date() - timedelta(days=1)  # yesterday's night shift may still be running
    rows = _all("SELECT day, shift FROM roster WHERE rider_id = ? AND day BETWEEN ? AND ? ORDER BY day, shift",
                (rider["id"], first.isoformat(), (at.date() + timedelta(days=HORIZON_DAYS - 1)).isoformat()))
    out = []
    for r in rows:
        start, end = window(date.fromisoformat(r["day"]), t[r["shift"] - 1])
        if end > at:
            out.append({"day": r["day"], "shift": r["shift"], "name": t[r["shift"] - 1]["name"], "starts": start.isoformat(),
                        "ends": end.isoformat(), "now": start <= at})
    return {"person": {"id": rider["id"], "name": rider["name"], "crew_role": rider["crew_role"]},
            "vehicle": rider["responder_code"], "shifts": out}
