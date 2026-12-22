"""Shift records: every time a bike or ambulance goes online, until it goes offline again.

Going online in the field app opens a record with the time (the server's clock) and the phone's position. Ending the
shift in the app closes it with the time, the position and the short note the crew must write. A vehicle taken offline
by someone else (dispatch, an admin, a failed vehicle check) closes it too, with the reason instead of a note.

A position is never refused for where it is: the record carries its distance from the centre of the vehicle's area and
operations judge it. Days are India-time days; a night shift belongs to the day it started.
"""

from datetime import date, datetime, timedelta, timezone

from .db import conn, now_iso, parse_iso
from .geo import haversine_km

IST = timezone(timedelta(hours=5, minutes=30))
NOTE_MIN = 3
NOTE_MAX = 300

# Why a record ended.
BY_CREW = "ENDED_BY_CREW"
BY_STAFF = "SET_OFFLINE_BY_STAFF"
DEACTIVATED = "VEHICLE_DEACTIVATED"
DISCONNECTED = "APP_DISCONNECTED"
NOT_READY = "VEHICLE_NOT_READY"

_SELECT = (
    "SELECT d.*, r.code AS responder_code, r.type AS responder_type, a.name AS area, a.lat AS area_lat, a.lng AS area_lng, "
    "p.name AS person, p.crew_role FROM duty_logs d JOIN responders r ON r.id = d.responder_id "
    "JOIN areas a ON a.id = r.area_id LEFT JOIN riders p ON p.id = d.rider_id"
)


class NoteNeeded(ValueError):
    """The crew tried to end the shift without the note."""

    def __init__(self) -> None:
        super().__init__("Write a short note about your shift to end it.")


def today() -> date:
    return datetime.now(IST).date()


def clean_note(note: str | None) -> str:
    """The note as stored. Raises NoteNeeded when it says nothing."""
    text = " ".join((note or "").split())
    if len(text) < NOTE_MIN:
        raise NoteNeeded()
    return text[:NOTE_MAX]


def _all(sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def _side(row: dict, side: str) -> dict | None:
    at = row[f"{side}ed_at"]
    if at is None:
        return None
    lat, lng = row[f"{side}_lat"], row[f"{side}_lng"]
    distance = None if lat is None or lng is None else round(haversine_km(lat, lng, row["area_lat"], row["area_lng"]), 2)
    return {"at": at, "by": row[f"{side}ed_by"], "lat": lat, "lng": lng, "accuracy_m": row[f"{side}_accuracy_m"], "distance_km": distance}


def _out(row: dict) -> dict:
    end = parse_iso(row["ended_at"]) if row["ended_at"] else datetime.now(timezone.utc)
    return {
        **{k: row[k] for k in ("id", "responder_id", "responder_code", "responder_type", "area", "rider_id", "person", "crew_role", "day")},
        "start": _side(row, "start"),
        "end": _side(row, "end"),
        "open": row["ended_at"] is None,
        "hours": round((end - parse_iso(row["started_at"])).total_seconds() / 3600, 2),
        "end_reason": row["end_reason"],
        "note": row["end_note"],
    }


def is_open(responder_id: int) -> bool:
    return bool(conn().execute("SELECT 1 FROM duty_logs WHERE responder_id = ? AND ended_at IS NULL", (responder_id,)).fetchone())


def start(responder_id: int, actor: str, rider_id: int | None = None, lat: float | None = None, lng: float | None = None,
          accuracy_m: float | None = None) -> None:
    """The vehicle went online. Already on record as online: nothing changes (a repeat after a lost answer)."""
    if is_open(responder_id):
        return
    now = now_iso()
    conn().execute(
        "INSERT INTO duty_logs (responder_id, rider_id, day, started_at, started_by, start_lat, start_lng, start_accuracy_m) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (responder_id, rider_id, parse_iso(now).astimezone(IST).date().isoformat(), now, actor, lat, lng, accuracy_m),
    )


def end(responder_id: int, actor: str, reason: str, note: str | None = None, lat: float | None = None, lng: float | None = None,
        accuracy_m: float | None = None) -> None:
    """The vehicle went offline. Nothing on record as online: nothing changes."""
    conn().execute(
        "UPDATE duty_logs SET ended_at = ?, ended_by = ?, end_reason = ?, end_note = ?, end_lat = ?, end_lng = ?, end_accuracy_m = ? "
        "WHERE responder_id = ? AND ended_at IS NULL",
        (now_iso(), actor, reason, note, lat, lng, accuracy_m, responder_id),
    )


def for_day(day: date) -> list[dict]:
    """Every vehicle's records that started on one India-time day, and the ones still open from before it; first start first."""
    rows = _all(_SELECT + " WHERE d.day = ? OR (d.ended_at IS NULL AND d.day < ?) ORDER BY d.started_at, d.id", (day.isoformat(), day.isoformat()))
    return [_out(r) for r in rows]


def mine(responder_id: int) -> dict:
    """For the vehicle's own app: the open record (null when offline) and its last 14."""
    rows = [_out(r) for r in _all(_SELECT + " WHERE d.responder_id = ? ORDER BY d.id DESC LIMIT 14", (responder_id,))]
    return {"open": next((r for r in rows if r["open"]), None), "recent": rows}
