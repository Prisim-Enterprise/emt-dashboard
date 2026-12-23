"""Attendance: each person checks in and out in their app with a photo and their position.

A check-in is never refused for where it was made: it is stored with its distance from the vehicle's area, and one that
looks wrong is flagged for operations to approve or reject. What does stop a check-in is a person whose details
(ID proof, driving licence) the dashboard team has not entered yet, or whose licence has expired.

Days are India-time days; a night shift belongs to the day it started. Weeks run Monday to Sunday.
Photos of staff are personal data: they are kept in the private file store (files.py, under attendance/) and only shown
with attendance.view.
"""

import secrets
from datetime import date, datetime, timedelta, timezone

from . import config, files
from .customer import IST, _forget_file, sniff_mime
from .db import now_iso, parse_iso
from .geo import haversine_km
from .master import audit
from .services import BadRequest, Conflict, NotFound, _all, _one, _tx, conn, get_rider

MAX_PHOTO_BYTES = 5 * 1024 * 1024

_SELECT = (
    "SELECT t.*, d.name, r.code AS responder_code, r.operator, p.name AS partner_name, a.name AS area "
    "FROM attendance t JOIN riders d ON d.id = t.rider_id JOIN responders r ON r.id = t.responder_id "
    "JOIN areas a ON a.id = r.area_id LEFT JOIN ambulance_partners p ON p.id = r.partner_id"
)


def today() -> date:
    return datetime.now(IST).date()


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _person(rider_id: int | None, responder_id: int | None) -> dict:
    rider = get_rider(rider_id) if rider_id else None
    if not rider:
        raise Conflict("NOT_A_PERSON", "Sign in with your phone number to mark attendance. The vehicle's password does not say who you are.")
    if not rider["active"] or rider["responder_id"] != responder_id:
        raise Conflict("NOT_A_PERSON", "You are no longer on this vehicle. Sign in again.")
    return rider


def _overdue(row: dict) -> bool:
    """Checked in, never out, and too long ago to still be at work."""
    return row["out_at"] is None and datetime.now(timezone.utc) - parse_iso(row["in_at"]) > timedelta(hours=config.ATTENDANCE_MAX_HOURS)


def _side(row: dict, side: str) -> dict | None:
    if row[f"{side}_at"] is None:
        return None
    return {k: row[f"{side}_{k}"] for k in ("at", "lat", "lng", "accuracy_m", "distance_km")}


def _out(row: dict) -> dict:
    missed = bool(row["missed_check_out"]) or _overdue(row)
    flags = []
    for side in ("in", "out"):
        if row[f"{side}_at"] is None:
            continue
        if row[f"{side}_lat"] is None:
            flags.append(f"NO_LOCATION_{side.upper()}")
        elif row[f"{side}_distance_km"] > config.ATTENDANCE_FAR_KM:
            flags.append(f"FAR_{side.upper()}")
    if missed:
        flags.append("NO_CHECK_OUT")
    hours = round((parse_iso(row["out_at"]) - parse_iso(row["in_at"])).total_seconds() / 3600, 2) if row["out_at"] else None
    return {
        **{k: row[k] for k in ("id", "rider_id", "name", "crew_role", "responder_id", "responder_code", "operator", "partner_name",
                               "area", "day", "review", "review_note", "reviewed_by", "reviewed_at")},
        "check_in": _side(row, "in"),
        "check_out": _side(row, "out"),
        "open": row["out_at"] is None and not missed,
        "hours": hours,
        "flags": flags,
        "needs_review": bool(flags) and row["review"] is None,
    }


def get(attendance_id: int) -> dict:
    row = _one(_SELECT + " WHERE t.id = ?", (attendance_id,))
    if not row:
        raise NotFound(f"Attendance {attendance_id} not found")
    return _out(row)


def _open_row(rider_id: int) -> dict | None:
    return _one(_SELECT + " WHERE t.rider_id = ? AND t.out_at IS NULL AND t.missed_check_out = 0", (rider_id,))


# ---------------------------------------------------------------- the person's own app

def mine(rider_id: int | None, responder_id: int | None) -> dict:
    """The signed-in person, what still stops them from checking in, their open check-in and the last 14 records."""
    rider = _person(rider_id, responder_id)
    current = _open_row(rider["id"])
    rows = _all(_SELECT + " WHERE t.rider_id = ? ORDER BY t.id DESC LIMIT 14", (rider["id"],))
    return {
        "person": {"id": rider["id"], "name": rider["name"], "crew_role": rider["crew_role"]},
        "missing_details": rider["missing_details"],
        "open": _out(current) if current and not _overdue(current) else None,
        "recent": [_own(_out(r)) for r in rows],
    }


def _own(record: dict) -> dict:
    """What the person sees of a record: not who reviewed it."""
    return {k: v for k, v in record.items() if k != "reviewed_by"}


async def _store_photo(data: bytes) -> tuple[str, str]:
    """Checks the photo and puts it in the file store, outside any transaction (a slow upload must not hold one open)."""
    if not data:
        raise BadRequest("The photo is empty")
    if len(data) > MAX_PHOTO_BYTES:
        raise BadRequest("The photo is larger than 5 MB")
    mime = sniff_mime(data[:16])
    if mime not in ("image/jpeg", "image/png"):
        raise BadRequest("Only JPG or PNG photos can be used")
    stored = secrets.token_hex(16)
    await files.put(_path(stored), data, mime)  # storage down: files.Unavailable, answered as 503 by main.py
    return stored, mime


def _path(stored: str) -> str:
    return f"attendance/{stored}"


def _distance(rider: dict, lat: float | None, lng: float | None) -> float | None:
    if lat is None or lng is None:
        return None
    area = _one("SELECT a.lat, a.lng FROM responders r JOIN areas a ON a.id = r.area_id WHERE r.id = ?", (rider["responder_id"],))
    return round(haversine_km(lat, lng, area["lat"], area["lng"]), 2)


async def check_in(rider_id: int | None, responder_id: int | None, photo: bytes, lat: float | None, lng: float | None,
             accuracy_m: float | None) -> tuple[dict, bool]:
    """Returns (record, new). Already checked in: that record again, so a repeat after a lost answer changes nothing."""
    rider = _person(rider_id, responder_id)
    if rider["missing_details"]:
        raise Conflict("DETAILS_MISSING", "You cannot check in yet. Ask the dashboard team to update: " + ", ".join(rider["missing_details"]) + ".")
    current = _open_row(rider["id"])
    if current and not _overdue(current):
        return _own(_out(current)), False
    stored, mime = await _store_photo(photo)
    try:
        with _tx():
            current = _open_row(rider["id"])  # again, now that nobody else can write
            if current and not _overdue(current):
                _forget_file(_path(stored))
                return _own(_out(current)), False
            if current:  # forgot to check out last time: that record stays, flagged, without hours
                conn().execute("UPDATE attendance SET missed_check_out = 1 WHERE id = ?", (current["id"],))
            cur = conn().execute(
                "INSERT INTO attendance (rider_id, responder_id, crew_role, day, in_at, in_lat, in_lng, in_accuracy_m, in_distance_km, in_photo, in_mime) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rider["id"], rider["responder_id"], rider["crew_role"], today().isoformat(), now_iso(), lat, lng, accuracy_m, _distance(rider, lat, lng), stored, mime),
            )
    except BaseException:
        _forget_file(_path(stored))  # purge_files() removes it
        raise
    return _own(get(cur.lastrowid)), True


async def check_out(rider_id: int | None, responder_id: int | None, photo: bytes, lat: float | None, lng: float | None,
              accuracy_m: float | None) -> dict:
    rider = _person(rider_id, responder_id)
    current = _open_row(rider["id"])
    if not current or _overdue(current):
        raise Conflict("NOT_CHECKED_IN", "You are not checked in")
    stored, mime = await _store_photo(photo)
    try:
        with _tx():
            done = conn().execute(
                "UPDATE attendance SET out_at = ?, out_lat = ?, out_lng = ?, out_accuracy_m = ?, out_distance_km = ?, out_photo = ?, out_mime = ? "
                "WHERE id = ? AND out_at IS NULL AND missed_check_out = 0",
                (now_iso(), lat, lng, accuracy_m, _distance(rider, lat, lng), stored, mime, current["id"]),
            )
            if not done.rowcount:
                raise Conflict("NOT_CHECKED_IN", "You are not checked in")
    except BaseException:
        _forget_file(_path(stored))  # purge_files() removes it
        raise
    return _own(get(current["id"]))


# ---------------------------------------------------------------- the dashboard

def _day(text: str | None) -> date:
    if not text:
        return today()
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise BadRequest("Dates must look like 2026-12-31") from e


def for_day(day: str | None) -> list[dict]:
    """Everyone's records of one day, first check-in first."""
    return [_out(r) for r in _all(_SELECT + " WHERE t.day = ? ORDER BY t.in_at, t.id", (_day(day).isoformat(),))]


def week(day: str | None) -> dict:
    """The week (Monday to Sunday) around `day`: per person the days present and the hours. Rejected records do not
    count. `to_review` is how many flagged ones nobody has decided on yet; `day_roles` is the role they worked in each day
    (the day's first check-in)."""
    start = monday(_day(day))
    days = [(start + timedelta(days=n)).isoformat() for n in range(7)]
    records: dict[int, list[dict]] = {}
    for r in _all(_SELECT + " WHERE t.day BETWEEN ? AND ? ORDER BY t.id", (days[0], days[-1])):
        records.setdefault(r["rider_id"], []).append(_out(r))
    people = _all(
        "SELECT d.id AS rider_id, d.name, d.crew_role, d.active, r.code AS responder_code, r.operator, p.name AS partner_name "
        "FROM riders d JOIN responders r ON r.id = d.responder_id LEFT JOIN ambulance_partners p ON p.id = r.partner_id ORDER BY d.name, d.id"
    )
    out = []
    for p in people:
        mine_ = records.get(p["rider_id"], [])
        if not p["active"] and not mine_:
            continue
        counted = [r for r in mine_ if r["review"] != "REJECTED"]
        day_roles = {r["day"]: r["crew_role"] for r in reversed(counted)}
        present = sorted(day_roles)
        out.append({
            **p, "days": present, "day_roles": day_roles, "days_present": len(present),
            "hours": round(sum(r["hours"] or 0 for r in counted), 2),
            "to_review": sum(r["needs_review"] for r in mine_), "rejected": len(mine_) - len(counted),
        })
    return {"from": days[0], "to": days[-1], "days": days, "people": out}


def review(attendance_id: int, decision: str, note: str | None, actor: str) -> dict:
    note = (note or "").strip() or None
    if decision == "REJECTED" and not note:
        raise BadRequest("Say why it is rejected: the person sees this note")
    with _tx():
        before = get(attendance_id)
        conn().execute(
            "UPDATE attendance SET review = ?, review_note = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            (decision, note, actor, now_iso(), attendance_id),
        )
        after = get(attendance_id)
        short = lambda r: {k: r[k] for k in ("rider_id", "day", "flags", "review", "review_note")}  # noqa: E731
        audit(actor, "attendance", attendance_id, "review", short(before), short(after))
    return after


async def photo(attendance_id: int, side: str) -> tuple[bytes, str]:
    row = _one("SELECT * FROM attendance WHERE id = ?", (attendance_id,))
    if not row or not row[f"{side}_photo"]:
        raise NotFound("Photo not found")
    try:
        return await files.get(_path(row[f"{side}_photo"])), row[f"{side}_mime"]
    except files.Missing:
        raise NotFound("The photo file is missing") from None
