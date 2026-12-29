"""Business operations behind every API call. Each change to a case goes through _move()."""

import hmac
import json
import logging
import re
import secrets
import sqlite3
from functools import lru_cache
from datetime import datetime, timedelta, timezone

import time

from . import config, permissions
from . import crew as crew_rules
from . import duty
from .db import conn, is_postgres, lock_conn, now_iso, parse_iso
from .emergency import AUTO_ACTOR, EMERGENCY_LABEL
from .geo import eta_minutes, haversine_km, point_in_boundary
from .state_machine import (
    BUCKETS,
    NEEDS_DISPATCHER,
    RELEASES_AMBULANCE,
    RELEASES_BIKE,
    TERMINAL,
    Priority,
    Status,
    bucket_of,
    check,
)

S = Status


log = logging.getLogger("emt.services")


class NotFound(LookupError):
    pass


class Unavailable(RuntimeError):
    """No responder / hospital can take the job right now."""


class Busy(Unavailable):
    """The write lock was not free in time (another change is running). Answered like Unavailable, and logged."""


class BadRequest(ValueError):
    pass


# ---------------------------------------------------------------- reads

def _one(sql: str, args: tuple = ()) -> dict | None:
    row = conn().execute(sql, args).fetchone()
    return dict(row) if row else None


def _all(sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def _case_rules() -> dict:
    """The rules every case list needs: SLA targets per priority and the dispatch settings."""
    return {
        "sla": {
            r["priority"]: {"assign_min": r["assign_min"], "on_scene_min": r["on_scene_min"]}
            for r in _all("SELECT priority, assign_min, on_scene_min FROM sla_rules")
        },
        "dispatch": {r["key"]: r["value"] for r in _all("SELECT key, value FROM settings")},
    }


def load_rules() -> dict:
    """The editable rules, read from the database: _case_rules() and the starting priority per emergency type."""
    return {
        **_case_rules(),
        "priority": {r["emergency_type"]: r["priority"] for r in _all("SELECT emergency_type, priority FROM priority_rules")},
    }


def min_bikes_per_area() -> int:
    row = _one("SELECT value FROM settings WHERE key = 'min_bikes_per_area'")
    return int(row["value"]) if row else config.MIN_BIKES_PER_AREA


def list_areas(include_inactive: bool = False) -> list[dict]:
    areas = _all(
        "SELECT a.*, d.name AS division FROM areas a JOIN divisions d ON d.id = a.division_id "
        + ("" if include_inactive else "WHERE a.active = 1 ")
        + "ORDER BY d.name, a.name"
    )
    counts = {
        r["area_id"]: r
        for r in _all(
            "SELECT area_id, SUM(CASE WHEN status='AVAILABLE' THEN 1 ELSE 0 END) AS available, COUNT(*) AS total "
            "FROM responders WHERE type='BIKE' AND active = 1 GROUP BY area_id"
        )
    }
    minimum = min_bikes_per_area()
    for a in areas:
        c = counts.get(a["id"], {"available": 0, "total": 0})
        a["bikes_available"] = c["available"] or 0
        a["bikes_total"] = c["total"]
        a["coverage_gap"] = a["active"] == 1 and a["bikes_available"] < minimum
    return areas


_HOSPITAL_SELECT = "SELECT h.*, a.name AS area FROM hospitals h JOIN areas a ON a.id = h.area_id"


def _with_specialties(hospitals: list[dict]) -> list[dict]:
    """Add the hospital's specialties from the specialties tables. `specialties` stays a comma string so existing
    screens keep working; `specialty_list` and `specialty_ids` are the structured form."""
    by_hospital: dict[int, list[dict]] = {h["id"]: [] for h in hospitals}
    for r in _all(
        "SELECT hs.hospital_id, s.id, s.name FROM hospital_specialties hs JOIN specialties s ON s.id = hs.specialty_id "
        "ORDER BY s.name"
    ):
        if r["hospital_id"] in by_hospital:
            by_hospital[r["hospital_id"]].append({"id": r["id"], "name": r["name"]})
    for h in hospitals:
        items = by_hospital[h["id"]]
        h["specialty_list"] = items
        h["specialty_ids"] = [i["id"] for i in items]
        h["specialties"] = ",".join(i["name"] for i in items)
    return hospitals


def _with_bed_age(hospitals: list[dict]) -> list[dict]:
    """How old each bed count is, and whether that is past the stale limit (a rule). Unknown age counts as stale."""
    limit = dispatch_setting("bed_stale_min", config.BED_STALE_MIN)
    now = datetime.now(timezone.utc)
    for h in hospitals:
        h["bed_age_min"] = round((now - parse_iso(h["beds_updated_at"])).total_seconds() / 60, 1) if h.get("beds_updated_at") else None
        h["beds_stale"] = h["bed_age_min"] is None or h["bed_age_min"] > limit
        h["bed_stale_after_min"] = limit
    return hospitals


def list_hospitals(include_inactive: bool = False) -> list[dict]:
    where = "" if include_inactive else " WHERE h.active = 1"
    return _with_bed_age(_with_specialties(_all(_HOSPITAL_SELECT + where + " ORDER BY h.name")))


def get_hospital(hospital_id: int) -> dict:
    h = _one(_HOSPITAL_SELECT + " WHERE h.id = ?", (hospital_id,))
    if not h:
        raise NotFound(f"Hospital {hospital_id} not found")
    return _with_bed_age(_with_specialties([h]))[0]


def require_active_hospital(hospital_id: int) -> dict:
    h = get_hospital(hospital_id)
    if not h["active"]:
        raise BadRequest(f"{h['name']} is deactivated and cannot receive patients")
    return h


def _enrich_responder(r: dict) -> dict:
    age = (datetime.now(timezone.utc) - parse_iso(r["last_seen"])).total_seconds()
    r["location_age_sec"] = int(age)
    r["stale"] = age > config.STALE_LOCATION_SEC
    return r


_RESPONDER_SELECT = (
    "SELECT r.*, a.name AS area, c.code AS case_code, p.name AS partner FROM responders r "
    "JOIN areas a ON a.id = r.area_id LEFT JOIN cases c ON c.id = r.current_case_id "
    "LEFT JOIN ambulance_partners p ON p.id = r.partner_id"
)


def list_responders(include_inactive: bool = False) -> list[dict]:
    where = "" if include_inactive else " WHERE r.active = 1"
    return [_enrich_responder(r) for r in _all(_RESPONDER_SELECT + where + " ORDER BY r.type, r.code")]


def available_responder_ids() -> dict[str, set[int]]:
    """The free vehicles in the active fleet, by type: ids only, for the escalation pass (it runs every 5 seconds)."""
    out: dict[str, set[int]] = {"BIKE": set(), "AMBULANCE": set()}
    for r in _all("SELECT id, type FROM responders WHERE active = 1 AND status = 'AVAILABLE'"):
        out[r["type"]].add(r["id"])
    return out


def fleet_counts() -> dict[str, dict[str, int]]:
    """How many vehicles of the active fleet are in each status: {"BIKE": {"AVAILABLE": n, ...}, "AMBULANCE": ...}."""
    out = {t: {"AVAILABLE": 0, "BUSY": 0, "OFFLINE": 0} for t in ("BIKE", "AMBULANCE")}
    for r in _all("SELECT type, status, COUNT(*) AS n FROM responders WHERE active = 1 GROUP BY type, status"):
        if r["status"] in out[r["type"]]:
            out[r["type"]][r["status"]] = r["n"]
    return out


def get_responder(responder_id: int) -> dict:
    r = _one(_RESPONDER_SELECT + " WHERE r.id = ?", (responder_id,))
    if not r:
        raise NotFound(f"Responder {responder_id} not found")
    return _enrich_responder(r)


_CASE_SELECT = (
    "SELECT c.*, a.name AS area, w.name AS ward, w.number AS ward_number, "
    "b.code AS bike_code, m.code AS ambulance_code, h.name AS hospital_name, dp.code AS duplicate_of_code, "
    "sp.name AS needed_specialty "
    "FROM cases c LEFT JOIN specialties sp ON sp.id = c.needed_specialty_id LEFT JOIN cases dp ON dp.id = c.duplicate_of LEFT JOIN areas a ON a.id = c.area_id LEFT JOIN wards w ON w.id = c.ward_id "
    "LEFT JOIN responders b ON b.id = c.bike_id LEFT JOIN responders m ON m.id = c.ambulance_id "
    "LEFT JOIN hospitals h ON h.id = c.hospital_id"
)


# The same case with only what the escalation pass, the counters and _decorate/_attach_prealerts look at. The pass reads
# every open case every 5 seconds around the clock, and the whole row (about 60 columns) was most of what it cost.
_CASE_WATCH_SELECT = (
    "SELECT c.id, c.code, c.status, c.priority, c.description, c.lat, c.lng, c.created_at, c.closed_at, c.bike_id, c.ambulance_id, "
    "c.hospital_id, c.needed_specialty_id, c.doctor_decision, c.doctor_forwarded_at, a.name AS area, b.code AS bike_code, "
    "m.code AS ambulance_code, sp.name AS needed_specialty "
    "FROM cases c LEFT JOIN specialties sp ON sp.id = c.needed_specialty_id LEFT JOIN areas a ON a.id = c.area_id "
    "LEFT JOIN responders b ON b.id = c.bike_id LEFT JOIN responders m ON m.id = c.ambulance_id"
)


def _minutes(start: str, end: str | None) -> float:
    end_dt = parse_iso(end) if end else datetime.now(timezone.utc)
    return round((end_dt - parse_iso(start)).total_seconds() / 60, 1)


def _sla(case: dict, events: list[dict], rules: dict) -> dict:
    # Targets come from the database rules, for the case's own priority.
    target = rules["sla"].get(case["priority"]) or rules["sla"]["NORMAL"]
    first = lambda statuses: next((e["at"] for e in events if e["to_status"] in statuses), None)  # noqa: E731
    assigned_at = first({S.BIKE_ASSIGNED.value, S.AMBULANCE_ASSIGNED.value})
    on_scene_at = first({S.BIKE_ON_SCENE.value, S.PATIENT_PICKED_UP.value})
    stop = case["closed_at"]
    tracked = case["status"] not in (S.CANCELLED.value, S.DUPLICATE.value)
    assign_min = _minutes(case["created_at"], assigned_at or stop)
    on_scene_min = _minutes(case["created_at"], on_scene_at or stop)
    return {
        "elapsed_min": _minutes(case["created_at"], stop),
        "assigned_at": assigned_at,
        "on_scene_at": on_scene_at,
        "assign_min": assign_min,
        "on_scene_min": on_scene_min,
        "assign_target_min": target["assign_min"],
        "on_scene_target_min": target["on_scene_min"],
        "assign_breached": tracked and assign_min > target["assign_min"],
        "on_scene_breached": tracked and on_scene_min > target["on_scene_min"],
    }


def _doctor_wait_until(case: dict, settings: dict) -> str | None:
    """Until when a new case is the doctor's to decide; after that it is dispatch's. None: it is not waiting for the doctor
    (the doctor decided, it was forwarded, someone already triaged it, or the doctor step is switched off)."""
    if case["status"] != S.NEW.value or case.get("doctor_decision") or case.get("doctor_forwarded_at"):
        return None
    timeout = float(settings.get("doctor_decision_timeout_sec", config.DOCTOR_DECISION_TIMEOUT_SEC))
    if timeout <= 0:
        return None
    return (parse_iso(case["created_at"]) + timedelta(seconds=timeout)).isoformat(timespec="milliseconds")


CALLER_CANCEL_NOTE = "Cancelled by the caller in the app"  # the event note; ": <reason>" follows when the caller gave one


def _decorate(case: dict, events: list[dict], include_events: bool, rules: dict | None = None) -> dict:
    status = Status(case["status"])
    case["bucket"] = bucket_of(status)
    case["is_active"] = status not in TERMINAL
    case["needs_dispatcher"] = status in NEEDS_DISPATCHER
    case["doctor_wait_until"] = _doctor_wait_until(case, (rules or load_rules())["dispatch"])
    case["sla"] = _sla(case, events, rules or load_rules())
    # A request the caller cancelled in the app: the board keeps showing it, with the reason the caller chose.
    cancel = next((e for e in reversed(events) if e["to_status"] == S.CANCELLED.value), None) if status == S.CANCELLED else None
    by_caller = bool(cancel and str(cancel["actor"]).startswith("user-app:"))
    case["cancelled_by_caller"] = by_caller
    case["cancel_reason"] = (cancel["note"] or "")[len(CALLER_CANCEL_NOTE) + 2:].strip() or None if by_caller and (cancel["note"] or "").startswith(CALLER_CANCEL_NOTE + ": ") else None
    if include_events:
        case["events"] = events
    return case


def get_case(case_id: int, include_events: bool = True) -> dict:
    case = _one(_CASE_SELECT + " WHERE c.id = ? AND c.deleted_at IS NULL", (case_id,))  # a deleted request is gone for everyone
    if not case:
        raise NotFound(f"Case {case_id} not found")
    events = _all("SELECT e.*, rc.code AS ref_case_code FROM case_events e LEFT JOIN cases rc ON rc.id = e.ref_case_id "
                  "WHERE e.case_id = ? ORDER BY e.at, e.id", (case_id,))
    case = _decorate(case, events, include_events)
    case["duplicate_suggestions"] = len([link for link in duplicate_links(case_id) if link["status"] == "SUGGESTED"])
    _attach_prealerts([case])
    if include_events:
        case["treatment_updates"] = _all(
            "SELECT t.id, t.hospital_id, h.name AS hospital_name, t.status, t.text, t.actor, t.at FROM treatment_updates t "
            "JOIN hospitals h ON h.id = t.hospital_id WHERE t.case_id = ? ORDER BY t.at, t.id", (case_id,))
        case["vitals"] = _all("SELECT * FROM case_vitals WHERE case_id = ? ORDER BY taken_at DESC, id DESC", (case_id,))  # newest first
        case["guidance"] = _all("SELECT id, actor, text, at FROM case_guidance WHERE case_id = ? ORDER BY at, id", (case_id,))
        case["body_marks"] = _all(  # the marks on the figure now; removed ones stay in the table for the record
            "SELECT id, region, finding, note, actor, at FROM case_body_marks WHERE case_id = ? AND removed_at IS NULL ORDER BY at, id", (case_id,))
        case["caller_photos"] = _all("SELECT id, mime_type, size_bytes, at FROM case_photos WHERE case_id = ? ORDER BY id", (case_id,))
        case["patient_photo"] = _one("SELECT mime_type, size_bytes, at FROM case_patient_photos WHERE case_id = ?", (case_id,))
        case["duplicate_links"] = duplicate_links(case_id)
        case["merged_cases"] = _all("SELECT id, code, caller_name, caller_phone, description, created_at FROM cases WHERE duplicate_of = ? AND deleted_at IS NULL ORDER BY created_at", (case_id,))
    return case


def list_cases(scope: str = "active", limit: int = 200, hospital_id: int | None = None, watch: bool = False) -> list[dict]:
    """Newest first. `limit` applies to the history only: every open case is always listed, or an emergency that is still
    running would drop off the dispatchers' screen once enough newer ones arrive. `watch`: only the columns of
    _CASE_WATCH_SELECT, for work that repeats all day; never for an answer to a client."""
    select = _CASE_WATCH_SELECT if watch else _CASE_SELECT
    where: list[str] = ["c.deleted_at IS NULL"]
    args: list = []
    if scope == "active":
        where.append(f"c.status NOT IN ({','.join('?' * len(TERMINAL))})")
        args += [s.value for s in TERMINAL]
    elif scope == "caller_cancelled":  # cancelled lately; the caller's own cancellations are picked out below
        since = datetime.now(timezone.utc) - timedelta(hours=config.CALLER_CANCELLED_STAY_HOURS)
        where += ["c.status = ?", "c.closed_at >= ?"]
        args += [S.CANCELLED.value, since.isoformat(timespec="milliseconds")]
    if hospital_id is not None:  # a hospital device only sees cases routed to it
        where.append("c.hospital_id = ?")
        args.append(hospital_id)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    # Open cases are never cut off. No "LIMIT -1" for that: SQLite reads it as "no limit", PostgreSQL refuses it (2201W).
    if scope == "active":
        rows = _all(select + clause + " ORDER BY c.created_at DESC", tuple(args))
    else:
        rows = _all(select + clause + " ORDER BY c.created_at DESC LIMIT ?", (*args, limit))
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    events: dict[int, list[dict]] = {i: [] for i in ids}
    for e in _all(
        f"SELECT case_id, to_status, actor, note, at FROM case_events WHERE case_id IN ({','.join('?' * len(ids))}) ORDER BY at, id", tuple(ids)
    ):
        events[e["case_id"]].append(e)
    rules = _case_rules()  # once per list, not once per case
    suggested = {
        r["case_id"]: r["n"]
        for r in _all(
            f"SELECT case_id, COUNT(*) AS n FROM case_duplicate_links WHERE status = 'SUGGESTED' AND case_id IN ({','.join('?' * len(ids))}) GROUP BY case_id",
            tuple(ids),
        )
    }
    out = [_decorate(r, events[r["id"]], include_events=False, rules=rules) for r in rows]
    if scope == "caller_cancelled":
        out = [r for r in out if r["cancelled_by_caller"]]
    for r in out:
        r["duplicate_suggestions"] = suggested.get(r["id"], 0)
    guided = {
        r["case_id"]: r["n"]
        for r in _all(f"SELECT case_id, COUNT(*) AS n FROM case_guidance WHERE case_id IN ({','.join('?' * len(ids))}) GROUP BY case_id", tuple(ids))
    }
    for r in out:
        r["guidance_count"] = guided.get(r["id"], 0)
    _attach_prealerts(out)
    return out


def candidates(case_id: int, responder_type: str, limit: int = 5, skip_tried: bool = False) -> list[dict]:
    """Available responders of a type, nearest (by estimated ETA) first. Responders that already failed to accept
    this case are marked `already_tried` and listed after the others (or left out with skip_tried).
    A request page asks for this again and again, so positions are read for the whole free fleet, and details only for
    the few vehicles that are returned."""
    if responder_type not in config.SPEED_KMH:
        raise BadRequest("type must be BIKE or AMBULANCE")
    case = _one("SELECT lat, lng FROM cases WHERE id = ? AND deleted_at IS NULL", (case_id,))
    if not case:
        raise NotFound(f"Case {case_id} not found")
    tried = tried_reasons(case_id)
    out = []
    for r in _all("SELECT id, lat, lng, last_seen FROM responders WHERE active = 1 AND type = ? AND status = 'AVAILABLE' ORDER BY code", (responder_type,)):
        _enrich_responder(r)
        r["already_tried"] = r["id"] in tried
        r["tried_reason"] = tried.get(r["id"])  # DECLINED, TIMED_OUT or NO_ANSWER
        if skip_tried and r["already_tried"]:
            continue
        d = haversine_km(case["lat"], case["lng"], r["lat"], r["lng"])
        r["distance_km"] = round(d, 2)
        r["eta_min"] = eta_minutes(d, responder_type)
        out.append(r)
    # Nearest first, tried ones flagged in place (the dispatcher decides whether to try them again); stale GPS goes
    # last because its position, and so its ETA, can't be trusted.
    out.sort(key=lambda r: (r["stale"], r["eta_min"]))
    out = out[:limit]
    if not out:
        return []
    details = {r["id"]: r for r in _all(_RESPONDER_SELECT + f" WHERE r.id IN ({','.join('?' * len(out))})", tuple(r["id"] for r in out))}
    return [{**details[r["id"]], **r} for r in out if r["id"] in details]


# ---------------------------------------------------------------- writes

@lru_cache(maxsize=512)
def _parsed_boundary(text: str) -> dict:
    return json.loads(text)


def locate(lat: float, lng: float) -> tuple[int, int | None]:
    """(area_id, ward_id) for a point. If an active ward with a boundary contains it, that ward and its area win.
    Otherwise the nearest active area centre, with no ward (the behaviour before wards had outlines)."""
    for w in _all(
        "SELECT w.id, w.area_id, w.boundary FROM wards w JOIN areas a ON a.id = w.area_id "
        "WHERE w.active = 1 AND a.active = 1 AND w.boundary IS NOT NULL ORDER BY w.number"
    ):
        if point_in_boundary(lat, lng, _parsed_boundary(w["boundary"])):
            return w["area_id"], w["id"]
    areas = _all("SELECT id, lat, lng FROM areas WHERE active = 1") or _all("SELECT id, lat, lng FROM areas")
    return min(areas, key=lambda a: haversine_km(lat, lng, a["lat"], a["lng"]))["id"], None


def _event(case_id: int, from_s: str | None, to_s: str, actor: str, note: str | None, at: str,
           kind: str | None = None, ref_case_id: int | None = None) -> None:
    conn().execute(
        "INSERT INTO case_events (case_id, at, from_status, to_status, actor, note, kind, ref_case_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (case_id, at, from_s, to_s, actor, note, kind, ref_case_id),
    )


def _tell_caller(case: dict, status: S) -> None:
    """The new status goes to the caller's inbox in the customer app."""
    from . import customer  # imported here: customer builds on this module
    customer.notify_sos(case, status.value)


def _release(responder_id: int | None) -> None:
    if responder_id:
        conn().execute(
            "UPDATE responder_assignments SET ended_at = ? WHERE responder_id = ? AND ended_at IS NULL", (now_iso(), responder_id)
        )
        conn().execute(
            "UPDATE responders SET status = 'AVAILABLE', current_case_id = NULL WHERE id = ?", (responder_id,)
        )


def _start_assignment(responder_id: int, case_id: int) -> None:
    """For the resource-use report: the responder is on this case from now until _release."""
    conn().execute("INSERT INTO responder_assignments (responder_id, case_id, started_at) VALUES (?, ?, ?)", (responder_id, case_id, now_iso()))


def anything_to_watch() -> bool:
    """Is there an open case or an unresolved alert? Asked first by every escalation pass: when there is neither, the pass
    has nothing to time out, raise, resolve or escalate, and reads nothing else. One row of two numbers, because the
    hosted pass runs every 5 seconds and every row it reads is paid for (database egress)."""
    marks = ",".join("?" * len(TERMINAL))
    row = _one(
        f"SELECT (SELECT COUNT(*) FROM cases WHERE deleted_at IS NULL AND status NOT IN ({marks})) AS cases, "
        "(SELECT COUNT(*) FROM alerts WHERE resolved_at IS NULL) AS alerts",
        tuple(s.value for s in TERMINAL),
    )
    return bool(row["cases"] or row["alerts"])


def _coverage_now(minimum: int) -> list[dict]:
    """The active areas that are below the minimum of available bikes or still have an open gap: a few numbers each
    (not the areas themselves, whose boundaries are large). Empty when every area is covered and no gap is open."""
    return _all(
        "SELECT x.area_id, x.available, x.gap_id, x.lowest FROM ("
        "SELECT a.id AS area_id, g.id AS gap_id, g.lowest_available AS lowest, "
        "(SELECT COUNT(*) FROM responders r WHERE r.area_id = a.id AND r.type = 'BIKE' AND r.active = 1 AND r.status = 'AVAILABLE') AS available "
        "FROM areas a LEFT JOIN coverage_gaps g ON g.area_id = a.id AND g.ended_at IS NULL WHERE a.active = 1"
        ") x WHERE x.available < ? OR x.gap_id IS NOT NULL ORDER BY x.area_id, x.gap_id",
        (minimum,),
    )


def _coverage_changes(rows: list[dict], minimum: int) -> list[tuple[str, tuple]]:
    """What record_coverage has to write for these rows, as (sql, args)."""
    ts = now_iso()
    out: list[tuple[str, tuple]] = []
    for r in rows:
        if r["available"] < minimum:
            if r["gap_id"] is None:
                out.append(("INSERT INTO coverage_gaps (area_id, started_at, min_required, lowest_available) VALUES (?, ?, ?, ?)",
                            (r["area_id"], ts, minimum, r["available"])))
            elif r["available"] < r["lowest"]:
                out.append(("UPDATE coverage_gaps SET lowest_available = ? WHERE id = ?", (r["available"], r["gap_id"])))
        elif r["gap_id"] is not None:
            out.append(("UPDATE coverage_gaps SET ended_at = ? WHERE id = ?", (ts, r["gap_id"])))
    return out


def record_coverage() -> None:
    """Open a coverage_gaps row when an active area drops below the minimum number of available bikes, track the lowest
    count while it lasts, and close it when the area is back at the minimum. Called by every escalation pass, so the
    usual case (nothing changed since the last pass) is one small read and no transaction."""
    minimum = min_bikes_per_area()
    if not _coverage_changes(_coverage_now(minimum), minimum):
        return
    with _tx():
        for sql, args in _coverage_changes(_coverage_now(minimum), minimum):  # read again, now that nobody else can write
            conn().execute(sql, args)


def _move(case: dict, target: Status, actor: str, note: str | None = None, *, event_kind: str | None = None,
          event_ref: int | None = None, **fields) -> None:
    """Validate and apply one status transition plus its side effects. Caller manages the transaction.
    `event_kind` / `event_ref` label the logged event (for example MERGED_INTO another case)."""
    current = Status(case["status"])
    check(current, target)
    ts = now_iso()
    sets = {"status": target.value, "updated_at": ts, **fields}
    if target in TERMINAL:
        sets["closed_at"] = ts
    if target in RELEASES_BIKE and case["bike_id"]:
        _release(case["bike_id"])
        if target == S.TRIAGED:  # bike declined: clear it so another can be assigned
            sets["bike_id"] = None
    if target in RELEASES_AMBULANCE and case["ambulance_id"]:
        _release(case["ambulance_id"])
        if target == S.AMBULANCE_REQUESTED:  # ambulance declined
            sets["ambulance_id"] = None
    if target == S.HANDED_OVER and case["hospital_id"]:
        conn().execute(
            "UPDATE hospitals SET beds_available = CASE WHEN beds_available > 0 THEN beds_available - 1 ELSE 0 END WHERE id = ?", (case["hospital_id"],)
        )
    if target in (S.CANCELLED, S.DUPLICATE, S.CLOSED_NO_TRANSPORT):  # nobody is coming to the hospital after all
        _cancel_live_prealerts(case["id"], ts, actor)
    cols = ", ".join(f"{k} = ?" for k in sets)
    conn().execute(f"UPDATE cases SET {cols} WHERE id = ?", (*sets.values(), case["id"]))
    _event(case["id"], current.value, target.value, actor, note, ts, event_kind, event_ref)
    _tell_caller({**case, **sets}, target)


# PostgreSQL advisory-lock keys.
ESCALATION_LOCK = 7_243_002  # held for a whole escalation pass, only ever tried (never waited for)
WRITE_LOCK = 7_243_003       # held by every transaction that reads, decides and then writes


class _tx:
    """One database transaction. Re-entrant: inside another _tx it joins the outer transaction, which commits or rolls back
    as a whole.

    On PostgreSQL every instance has its own connection, so the transaction first takes one lock shared by all writers and
    released at COMMIT / ROLLBACK. Read and validate *after* entering it: what was read before may be stale. SQLite (one
    process, one connection) needs no lock.

    Order, which rules out deadlocks: the escalation lock (only tried) before the write lock; a writer never takes the
    escalation lock; single statements outside a transaction (GPS positions, last-seen, login counters) take no advisory
    lock and hold nothing while they wait."""

    depth = 0

    def __enter__(self):
        if _tx.depth == 0:
            c = conn()
            c.execute("BEGIN IMMEDIATE")
            if is_postgres():
                _lock_writes(c)
        _tx.depth += 1

    def __exit__(self, exc_type, *_):
        _tx.depth -= 1
        if _tx.depth == 0:
            conn().execute("ROLLBACK" if exc_type else "COMMIT")


def _ms(seconds: float) -> str:
    return str(int(seconds * 1000))


def _lock_writes(c) -> None:
    """Take the write lock, and in the same round trip set this transaction's limits on the server (set_config(..., true) is
    SET LOCAL: it lasts until COMMIT / ROLLBACK, so it also works behind the transaction pooler, which keeps no session state)."""
    try:
        c.execute(
            "SELECT set_config('lock_timeout', ?, true), set_config('statement_timeout', ?, true), "
            "set_config('idle_in_transaction_session_timeout', ?, true), pg_advisory_xact_lock(?)",
            (_ms(config.PG_LOCK_WAIT_SEC), _ms(config.PG_STATEMENT_TIMEOUT_SEC), _ms(config.PG_IDLE_IN_TX_SEC), WRITE_LOCK),
        )
    except Exception as e:
        c.execute("ROLLBACK")
        if e.args and isinstance(e.args[0], dict) and e.args[0].get("C") == "55P03":  # lock_not_available
            raise Busy("The system is busy with another change; try again") from e
        raise


class LockLost(RuntimeError):
    """The escalation lock is no longer held (its connection was cut): the pass must stop at once and write nothing more."""


class exclusive:
    """Run the body only if no other instance is running the escalation pass. A second caller does not wait; `acquired` is
    False and it should do nothing.

    On PostgreSQL the lock is transaction-scoped (pg_try_advisory_xact_lock) on a connection of its own, so it is safe
    behind the Supabase transaction pooler, a crashed instance cannot leave it held, and the pass can commit its work case
    by case: nobody waits for the whole pass. On SQLite (one process) it is always acquired and the body is one transaction."""

    acquired = False

    def __enter__(self):
        if not is_postgres():
            self._tx = _tx()
            self._tx.__enter__()
            self.acquired = True
            return self
        c = lock_conn()
        c.execute("BEGIN")
        try:
            # this connection idles while the pass works on the other one; if the whole instance vanishes, the server frees the lock
            self._generation = c.generation
            self.acquired = bool(c.execute(
                "SELECT set_config('idle_in_transaction_session_timeout', ?, true), pg_try_advisory_xact_lock(?) AS ok",
                (_ms(config.PG_PASS_LOCK_IDLE_SEC), ESCALATION_LOCK),
            ).fetchone()["ok"])
        except BaseException:
            c.execute("ROLLBACK")
            raise
        return self

    def check(self) -> None:
        """Raise LockLost unless this pass still holds the lock. The lock lives exactly as long as its transaction on its own
        connection, so a statement that still works there proves it is held; a server that cut the session makes it fail."""
        if not is_postgres():
            return
        c = lock_conn()
        if c.generation != self._generation or not c.in_transaction:  # a later pass's connection is not ours
            raise LockLost("The escalation lock was lost")
        try:
            c.execute("SELECT 1")
        except Exception as e:
            raise LockLost("The escalation lock was lost") from e

    def __exit__(self, exc_type, *_):
        if not is_postgres():
            self._tx.__exit__(exc_type)
            return
        try:
            lock_conn().execute("COMMIT")
        except Exception:  # the connection went, and the lock with it; the pass's work is already committed
            log.warning("could not release the escalation lock cleanly", exc_info=True)


# The note on a body mark that came with the SOS (the caller's own choice of area, not a doctor's finding).
REPORTED_BY_CALLER = "Reported by the caller"


def create_case(data: dict, actor: str) -> dict:
    """Create the case, its first event and (when the SOS names an emergency type and no priority was preset) the automatic
    priority with its AUTO_PRIORITY event, all in one transaction: there is never a case with an auto priority and no event for it.
    A case with no type stays at NORMAL and waits for manual triage."""
    ts = now_iso()
    priority = data.get("priority")
    etype = data.get("emergency_type")
    etype = etype.value if hasattr(etype, "value") else etype
    auto = None
    if etype and not priority:
        row = _one("SELECT priority FROM priority_rules WHERE emergency_type = ?", (etype,))
        auto = row["priority"] if row else None
    area_id, ward_id = locate(data["lat"], data["lng"])
    with _tx():
        cur = conn().execute(
            "INSERT INTO cases (code, status, priority, source, caller_name, caller_phone, description, lat, lng, "
            "area_id, ward_id, created_at, updated_at, created_by, emergency_type, auto_priority) "
            "VALUES ('pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                S.NEW.value,
                priority or auto or Priority.NORMAL.value,
                data.get("source", "APP"),
                data.get("caller_name"),
                data.get("caller_phone"),
                data.get("description", ""),
                data["lat"],
                data["lng"],
                area_id,
                ward_id,
                ts,
                ts,
                actor,
                etype,
                auto,
            ),
        )
        case_id = cur.lastrowid
        code = f"EMT-{datetime.now(timezone.utc):%y%m%d}-{case_id:04d}"
        conn().execute("UPDATE cases SET code = ? WHERE id = ?", (code, case_id))
        _event(case_id, None, S.NEW.value, actor, f"SOS via {data.get('source', 'APP')}", ts)
        _tell_caller({"id": case_id, "created_by": actor}, S.NEW)
        if auto:
            label = EMERGENCY_LABEL[etype]
            _event(case_id, S.NEW.value, S.NEW.value, AUTO_ACTOR, f"Auto: {auto} ({label.lower()}). Rule: {label} = {auto}", ts, "AUTO_PRIORITY")
        if data.get("patient"):
            _write_patient(case_id, data["patient"])
        for region in dict.fromkeys(getattr(r, "value", r) for r in data.get("injured_regions") or []):  # each area once, in order
            conn().execute(
                "INSERT INTO case_body_marks (case_id, region, finding, note, actor, at) VALUES (?, ?, 'OTHER', ?, ?, ?)",
                (case_id, region, REPORTED_BY_CALLER, actor, ts),
            )
        _detect_duplicates(case_id, data["lat"], data["lng"], ts)
    return get_case(case_id)


def responders_on_case(case: dict) -> set[int]:
    """The bike and ambulance that are on this case right now. A released one is still named on the case (bike_id, ambulance_id keep
    the history) but its current case has moved on, so it is not in this set: the live feed and the chat use it to stop sending."""
    return {rid for rid in (case.get("bike_id"), case.get("ambulance_id")) if rid and get_responder(rid)["current_case_id"] == case["id"]}


DECISION_VEHICLES = {"BIKE": "a bike", "AMBULANCE": "an ambulance"}


def _doctor_wait_left(case: dict) -> int:
    """Seconds a new case still belongs to the doctor (0: dispatch may act)."""
    until = case.get("doctor_wait_until")
    if not until:
        return 0
    left = (parse_iso(until) - parse_iso(now_iso())).total_seconds()
    return max(0, int(left + 0.999))


def triage(case_id: int, priority: Priority, actor: str, note: str | None = None, *, by_doctor: bool = False) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        forwarded = {}
        if case["status"] == S.NEW.value and not by_doctor:
            left = _doctor_wait_left(case)
            if left:
                raise BadRequest(f"This case is with the doctor. It comes to dispatch in {left} s if no decision is made")
            if case.get("doctor_wait_until"):  # the time is up and the escalation pass has not marked it yet
                forwarded = {"doctor_forwarded_at": now_iso()}
        auto = case.get("auto_priority")  # what the rules suggested, if anything; the dispatcher's choice is recorded against it
        kind = None if not auto else ("PRIORITY_CONFIRMED" if priority.value == auto else "PRIORITY_OVERRIDE")
        if case["status"] == S.NEW.value:
            default = f"Priority {priority.value}" + ("" if not auto else f" (confirms auto {auto})" if kind == "PRIORITY_CONFIRMED" else f" (changed from auto {auto})")
            _move(case, S.TRIAGED, actor, note or default, priority=priority.value, event_kind=kind, **forwarded)
        elif case["is_active"]:  # re-prioritise without changing status
            suffix = f" (auto was {auto})" if auto and kind == "PRIORITY_OVERRIDE" else ""
            conn().execute("UPDATE cases SET priority = ?, updated_at = ? WHERE id = ?", (priority.value, now_iso(), case_id))
            _event(case_id, case["status"], case["status"], actor, f"Priority changed to {priority.value}{suffix}", now_iso(), kind)
        else:
            raise BadRequest("Case is closed")
    return get_case(case_id)


def doctor_decide(case_id: int, vehicle: str, priority: Priority, actor: str, note: str | None = None) -> dict:
    """The doctor's decision after calling the caller: the priority, and whether a bike or an ambulance goes. Dispatch then
    assigns that vehicle. Possible until a responder is assigned, so the doctor can also change it (no bike free, new
    information). The doctor's note is health data: it is kept on the case, never in the timeline."""
    if vehicle not in DECISION_VEHICLES:
        raise BadRequest("vehicle must be BIKE or AMBULANCE")
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] not in (S.NEW.value, S.TRIAGED.value):
            raise BadRequest("The decision can only be made before a responder is assigned" if case["is_active"] else "Case is closed")
        ts = now_iso()
        conn().execute(
            "UPDATE cases SET doctor_decision = ?, doctor_decision_by = ?, doctor_decision_at = ?, doctor_decision_note = ?, updated_at = ? WHERE id = ?",
            (vehicle, actor, ts, (note or "").strip() or None, ts, case_id),
        )
        if case["status"] == S.NEW.value or case["priority"] != priority.value:
            triage(case_id, priority, actor, by_doctor=True)
        changed = " (changed)" if case.get("doctor_decision") and case["doctor_decision"] != vehicle else ""
        _event(case_id, S.TRIAGED.value, S.TRIAGED.value, actor, f"Doctor's decision: send {DECISION_VEHICLES[vehicle]}{changed}", now_iso(), "DOCTOR_DECISION")
    return get_case(case_id)


def forward_to_dispatch(case_id: int, at: str, actor: str) -> bool:
    """No doctor's decision in time: the case becomes dispatch's to triage and assign. True if this call did it."""
    with _tx():
        case = get_case(case_id, include_events=False)
        until = case.get("doctor_wait_until")
        if not until or parse_iso(at) < parse_iso(until):
            return False  # decided, triaged or forwarded meanwhile
        conn().execute("UPDATE cases SET doctor_forwarded_at = ?, updated_at = ? WHERE id = ?", (at, at, case_id))
        waited = (parse_iso(until) - parse_iso(case["created_at"])).total_seconds()
        _event(case_id, S.NEW.value, S.NEW.value, actor, f"No doctor's decision in {waited:g} s: forwarded to dispatch", at, "DOCTOR_TIMEOUT")
    return True


def _pick_responder(case_id: int, responder_type: str, responder_id: int | None) -> dict:
    if responder_id is None:
        options = candidates(case_id, responder_type, limit=1, skip_tried=True)  # never re-offer one that ignored it
        if not options:
            tried = len(tried_responders(case_id))
            raise Unavailable(f"No {responder_type.lower()} is available" + (f" ({tried} already tried for this case)" if tried else ""))
        return options[0]
    r = get_responder(responder_id)
    if r["type"] != responder_type:
        raise BadRequest(f"Responder {r['code']} is not a {responder_type.lower()}")
    if not r["active"]:
        raise BadRequest(f"{r['code']} is deactivated")
    if r["status"] != "AVAILABLE":
        raise Unavailable(f"{r['code']} is {r['status'].lower()}")
    return r


def assign_bike(case_id: int, responder_id: int | None, actor: str, note: str | None = None) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] == S.NEW.value:
            raise BadRequest("Set a priority (triage) before assigning")
        if case["status"] == S.TRIAGED.value and case.get("doctor_decision") == "AMBULANCE":
            raise BadRequest("The doctor decided an ambulance for this case")
        bike = _pick_responder(case_id, "BIKE", responder_id)
        _move(case, S.BIKE_ASSIGNED, actor, note or f"Assigned {bike['code']}", bike_id=bike["id"])
        conn().execute("UPDATE responders SET status = 'BUSY', current_case_id = ? WHERE id = ?", (case_id, bike["id"]))
        _start_assignment(bike["id"], case_id)
    return get_case(case_id)


def request_ambulance(case_id: int, actor: str, note: str | None = None) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] == S.TRIAGED.value and case.get("doctor_decision") == "BIKE":
            raise BadRequest("The doctor decided a bike for this case")
        _move(case, S.AMBULANCE_REQUESTED, actor, note or "Ambulance needed")
    return get_case(case_id)


def assign_ambulance(case_id: int, responder_id: int | None, hospital_id: int | None, actor: str, note: str | None = None) -> dict:
    refused = None
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] == S.TRIAGED.value:  # straight to an ambulance: the doctor's decision, or dispatch's own without one
            request_ambulance(case_id, actor, "Direct ambulance dispatch")
            case = get_case(case_id, include_events=False)
        try:
            amb = _pick_responder(case_id, "AMBULANCE", responder_id)
            if hospital_id is not None:
                require_active_hospital(hospital_id)
            if hospital_id is None and case["hospital_id"] is None:
                hospital_id = choose_hospital(case_id)["id"]  # best by free beds, specialty match, then ETA
        except (BadRequest, Unavailable, NotFound) as e:
            refused = e  # raised after the commit: a direct dispatch that finds no ambulance still leaves the request standing
        else:
            _move(case, S.AMBULANCE_ASSIGNED, actor, note or f"Assigned {amb['code']}", ambulance_id=amb["id"])
            conn().execute("UPDATE responders SET status = 'BUSY', current_case_id = ? WHERE id = ?", (case_id, amb["id"]))
            _start_assignment(amb["id"], case_id)
            _set_destination(case, hospital_id or case["hospital_id"], actor)
    if refused:
        raise refused
    return get_case(case_id)


def assign_hospital(case_id: int, hospital_id: int, actor: str) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        require_active_hospital(hospital_id)
        _set_destination(case, hospital_id, actor)
    return get_case(case_id)


# Assignment states need a responder, so they go through assign_* instead.
_GENERIC_FORBIDDEN = {S.BIKE_ASSIGNED, S.AMBULANCE_ASSIGNED, S.TRIAGED}


def transition(case_id: int, target: Status, actor: str, note: str | None = None,
               outcome: str | None = None, outcome_note: str | None = None) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        fields, note = _outcome_fields(target, actor, note, outcome, outcome_note)
        # TRIAGED by hand is only a withdrawal from BIKE_ASSIGNED. From NEW it is triage; from anywhere else the state
        # machine refuses it with a 409, which is also what someone acting on a case that has since moved on gets.
        if target in _GENERIC_FORBIDDEN and not (target == S.TRIAGED and case["status"] != S.NEW.value):
            raise BadRequest(f"Use the dedicated endpoint to move a case to {target.value}")
        if target == S.PATIENT_PICKED_UP and not case["hospital_id"]:
            raise BadRequest("Choose a destination hospital before pickup")
        if target == S.DUPLICATE:
            _require_no_care_yet(case)
        status = Status(case["status"])
        if status in _WITHDRAW and target == _WITHDRAW[status][0]:
            # Going back from an assigned state means this responder is not taking the case: remember it. A responder's own
            # app declining is DECLINED; anyone else moving it back (a dispatcher override) is NO_ANSWER.
            _record_tried(case, "DECLINED" if actor.startswith(("bike:", "ambulance:")) else "NO_ANSWER")
        _move(case, target, actor, note, **fields)
    return get_case(case_id)


def reassign(case_id: int, actor: str) -> dict:
    """The dispatcher's "no answer: reassign". Withdraws the current assignment (the responder is recorded as NO_ANSWER and
    released) and offers the case to the next nearest responder that has not been tried. If nobody is left the case waits,
    back in TRIAGED / AMBULANCE_REQUESTED, and the caller sees that from the returned status."""
    with _tx():
        case = get_case(case_id, include_events=False)
        status = Status(case["status"])
        if status not in _WITHDRAW:
            raise BadRequest("Only a case that is waiting for a responder to accept can be reassigned")
        target, column, role = _WITHDRAW[status]
        code = get_responder(case[column])["code"]
        _record_tried(case, "NO_ANSWER")
        _move(case, target, actor, f"{code}: no answer, reassigning")
        try:
            if role == "BIKE":
                assign_bike(case_id, None, actor, "Reassigned after no answer")
            else:
                assign_ambulance(case_id, None, None, actor, "Reassigned after no answer")
        except Unavailable:
            pass  # nobody left: the withdrawal stands
    return get_case(case_id)


def update_location(responder_id: int, lat: float, lng: float) -> dict:
    if not get_responder(responder_id)["active"]:
        raise BadRequest("This responder is deactivated")
    conn().execute("UPDATE responders SET lat = ?, lng = ?, last_seen = ? WHERE id = ?", (lat, lng, now_iso(), responder_id))
    return get_responder(responder_id)


def set_responder_status(responder_id: int, status: str, actor: str = "system", by_crew: bool = False, rider_id: int | None = None,
                         lat: float | None = None, lng: float | None = None, accuracy_m: float | None = None,
                         note: str | None = None) -> dict:
    """Puts a vehicle online or offline and keeps its shift record (duty.py). `by_crew`: its own app asked, so the
    position is the phone's and going offline needs the crew's note (duty.NoteNeeded without one)."""
    with _tx():
        r = get_responder(responder_id)
        if not r["active"]:
            raise BadRequest(f"{r['code']} is deactivated")
        if status not in ("AVAILABLE", "OFFLINE"):
            raise BadRequest("status must be AVAILABLE or OFFLINE")
        if r["status"] == "BUSY":
            raise BadRequest(f"{r['code']} is on case {r['case_code']}")
        if status == "AVAILABLE":
            duty.start(responder_id, actor, rider_id, lat, lng, accuracy_m)
        elif by_crew and (r["status"] != "OFFLINE" or duty.is_open(responder_id)):  # already offline: a repeat needs no note
            duty.end(responder_id, actor, duty.BY_CREW, duty.clean_note(note), lat, lng, accuracy_m)
        else:
            duty.end(responder_id, actor, duty.BY_STAFF)
        conn().execute("UPDATE responders SET status = ? WHERE id = ?", (status, responder_id))
    return get_responder(responder_id)


# ---------------------------------------------------------------- duplicate SOS detection and merging

def _distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return haversine_km(lat1, lng1, lat2, lng2) * 1000


def _open_cases_near(lat: float, lng: float, at: datetime, exclude_id: int | None = None) -> list[dict]:
    """Open (not closed, cancelled or merged) cases within the duplicate radius whose SOS arrived within the time window of
    `at`, nearest first. Each carries `distance_m` and `minutes_apart`."""
    radius = dispatch_setting("duplicate_radius_m", 200)
    window = dispatch_setting("duplicate_window_min", 10)
    marks = ",".join("?" * len(TERMINAL))
    found = []
    for o in _all(f"SELECT * FROM cases WHERE status NOT IN ({marks})", tuple(s.value for s in TERMINAL)):
        if o["id"] == exclude_id:
            continue
        distance = _distance_m(lat, lng, o["lat"], o["lng"])
        minutes = abs((at - parse_iso(o["created_at"])).total_seconds()) / 60
        if distance <= radius and minutes <= window:
            found.append({**o, "distance_m": round(distance, 1), "minutes_apart": round(minutes, 1)})
    return sorted(found, key=lambda o: o["distance_m"])


def _detect_duplicates(case_id: int, lat: float, lng: float, created_at: str) -> None:
    """Store a suggestion for every open case near the new one. Called inside create_case's transaction."""
    for o in _open_cases_near(lat, lng, parse_iso(created_at), exclude_id=case_id):
        conn().execute(
            "INSERT INTO case_duplicate_links (case_id, other_case_id, distance_m, minutes_apart, created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (case_id, o["id"], o["distance_m"], o["minutes_apart"], created_at),
        )


def nearby_cases(lat: float, lng: float) -> list[dict]:
    """For the phone-call dialog: open cases that this caller might be reporting."""
    keep = ("id", "code", "status", "priority", "description", "caller_name", "caller_phone", "created_at", "lat", "lng", "source", "distance_m", "minutes_apart")
    return [{k: o[k] for k in keep} for o in _open_cases_near(lat, lng, datetime.now(timezone.utc))]


def duplicate_links(case_id: int) -> list[dict]:
    """This case's suggestions (and how each was settled), with the other case's details for a side-by-side view."""
    return _all(
        "SELECT l.id, l.other_case_id, l.distance_m, l.minutes_apart, l.status, l.created_at, l.resolved_by, l.resolved_at, "
        "o.code AS other_code, o.status AS other_status, o.priority AS other_priority, o.description AS other_description, "
        "o.caller_name AS other_caller_name, o.caller_phone AS other_caller_phone, o.created_at AS other_created_at, o.source AS other_source "
        "FROM case_duplicate_links l JOIN cases o ON o.id = l.other_case_id WHERE l.case_id = ? AND o.deleted_at IS NULL ORDER BY l.distance_m, l.id",
        (case_id,),
    )


def suggested_links(case_id: int) -> list[dict]:
    return [link for link in duplicate_links(case_id) if link["status"] == "SUGGESTED"]


_PRIORITY_RANK = {"NORMAL": 0, "HIGH": 1, "CRITICAL": 2}


def _require_no_care_yet(case: dict) -> None:
    """A case is merged away only before a responder has reached the patient: after that it is real work, not a double."""
    if _one("SELECT 1 AS x FROM case_events WHERE case_id = ? AND to_status IN ('BIKE_ON_SCENE', 'PATIENT_PICKED_UP')", (case["id"],)):
        raise BadRequest("A responder has already reached this case, so it cannot be marked as a duplicate")


def _caller_line(c: dict) -> str:
    who = c.get("caller_name") or "unknown caller"
    phone = f", phone {c['caller_phone']}" if c.get("caller_phone") else ""
    text = f". {c['description']}" if c.get("description") else ""
    return f"Additional caller: {who}{phone}{text}"


def merge_case(case_id: int, into_id: int, actor: str, raise_priority: bool = False) -> dict:
    """Mark a case as a duplicate of another open case. The duplicate goes to DUPLICATE through the state machine (its
    responders are released), the primary gets an "Additional caller" event with the caller's details, and both
    timelines point at each other. The primary's priority is never lowered; with `raise_priority` it is raised to the
    duplicate's when that is higher. Returns the primary case, plus what priority change was on offer."""
    if case_id == into_id:
        raise BadRequest("A case cannot be merged into itself")
    with _tx():
        dup = get_case(case_id, include_events=False)
        primary = get_case(into_id, include_events=False)
        if not dup["is_active"]:
            raise BadRequest("This case is already closed")
        if not primary["is_active"]:
            raise BadRequest(f"{primary['code']} is closed, so nothing can be merged into it")
        _require_no_care_yet(dup)
        higher = _PRIORITY_RANK[dup["priority"]] > _PRIORITY_RANK[primary["priority"]]
        ts = now_iso()
        _move(
            dup, S.DUPLICATE, actor, f"Merged into {primary['code']}: same incident",
            event_kind="MERGED_INTO", event_ref=into_id, duplicate_of=into_id,
        )
        _event(into_id, primary["status"], primary["status"], actor, f"{_caller_line(dup)} (merged from {dup['code']})", ts,
               "ADDITIONAL_CALLER", case_id)
        if higher and raise_priority:
            conn().execute("UPDATE cases SET priority = ?, updated_at = ? WHERE id = ?", (dup["priority"], ts, into_id))
            _event(into_id, primary["status"], primary["status"], actor,
                   f"Priority raised from {primary['priority']} to {dup['priority']} (merged {dup['code']})", ts, "PRIORITY_RAISED", case_id)
        conn().execute(
            "INSERT INTO case_duplicate_links (case_id, other_case_id, distance_m, minutes_apart, status, created_at, resolved_by, resolved_at) "
            "VALUES (?, ?, ?, ?, 'MERGED', ?, ?, ?) ON CONFLICT(case_id, other_case_id) DO UPDATE SET "
            "status = 'MERGED', resolved_by = excluded.resolved_by, resolved_at = excluded.resolved_at",
            (case_id, into_id, _distance_m(dup["lat"], dup["lng"], primary["lat"], primary["lng"]),
             abs((parse_iso(dup["created_at"]) - parse_iso(primary["created_at"])).total_seconds()) / 60, ts, actor, ts),
        )
    result = get_case(into_id)
    result["priority_offer"] = {"from": primary["priority"], "to": dup["priority"]} if higher and not raise_priority else None
    return result


def dismiss_duplicate(case_id: int, other_id: int, actor: str) -> dict:
    """"Not a duplicate": settle one suggestion. Who and when are kept on the link and in the case's timeline."""
    with _tx():
        link = _one("SELECT * FROM case_duplicate_links WHERE case_id = ? AND other_case_id = ?", (case_id, other_id))
        if not link:
            raise NotFound("No such duplicate suggestion")
        if link["status"] != "SUGGESTED":
            raise BadRequest(f"This suggestion was already settled ({link['status'].lower()})")
        case = get_case(case_id, include_events=False)
        other = get_case(other_id, include_events=False)
        ts = now_iso()
        conn().execute("UPDATE case_duplicate_links SET status = 'DISMISSED', resolved_by = ?, resolved_at = ? WHERE id = ?", (actor, ts, link["id"]))
        _event(case_id, case["status"], case["status"], actor, f"Not a duplicate of {other['code']}", ts, "NOT_DUPLICATE", other_id)
    return get_case(case_id)


def add_caller(case_id: int, actor: str, name: str | None, phone: str | None, description: str) -> dict:
    """A further caller reports an incident that is already a case: record them on it instead of creating a new case."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("This case is already closed")
        line = _caller_line({"caller_name": name, "caller_phone": phone, "description": description})
        _event(case_id, case["status"], case["status"], actor, line + " (phone call)", now_iso(), "ADDITIONAL_CALLER")
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (now_iso(), case_id))
    return get_case(case_id)


# ---------------------------------------------------------------- tried responders, accept timeout, alerts

def tried_reasons(case_id: int) -> dict[int, str]:
    """Responders that were offered this case and are not to be offered it again, with why: DECLINED (they said no),
    TIMED_OUT (the accept timeout ran out) or NO_ANSWER (the dispatcher gave up waiting)."""
    return {r["responder_id"]: r["reason"] for r in _all("SELECT responder_id, reason FROM case_tried_responders WHERE case_id = ?", (case_id,))}


def tried_responders(case_id: int) -> set[int]:
    return set(tried_reasons(case_id))


# Withdrawing an assignment: the state the case goes back to, and which column held the responder.
_WITHDRAW = {S.BIKE_ASSIGNED: (S.TRIAGED, "bike_id", "BIKE"), S.AMBULANCE_ASSIGNED: (S.AMBULANCE_REQUESTED, "ambulance_id", "AMBULANCE")}


def _record_tried(case: dict, reason: str, at: str | None = None) -> None:
    """Remember the responder currently assigned as tried on this case. Caller manages the transaction."""
    _, column, _ = _WITHDRAW[Status(case["status"])]
    if case[column]:
        conn().execute(
            "INSERT INTO case_tried_responders (case_id, responder_id, reason, at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(case_id, responder_id) DO UPDATE SET reason = excluded.reason, at = excluded.at",
            (case["id"], case[column], reason, at or now_iso()),
        )


def dispatch_setting(key: str, default: float) -> float:
    row = _one("SELECT value FROM settings WHERE key = ?", (key,))
    return float(row["value"]) if row else default


def cases_awaiting_accept() -> list[dict]:
    """The open cases offered to a vehicle that has not accepted yet, newest first: id, code and status only."""
    return _all("SELECT id, code, status FROM cases WHERE deleted_at IS NULL AND status IN (?, ?) ORDER BY created_at DESC",
                (S.BIKE_ASSIGNED.value, S.AMBULANCE_ASSIGNED.value))


def assigned_since(case_id: int, status: str) -> str | None:
    """When the case last entered an assigned state (the start of the accept timer)."""
    row = _one("SELECT MAX(at) AS at FROM case_events WHERE case_id = ? AND to_status = ?", (case_id, status))
    return row["at"] if row and row["at"] else None


def expire_assignment(case_id: int, actor: str, at: str, timeout: timedelta | None = None) -> dict | None:
    """The assigned responder did not accept in time: remember them as tried, withdraw the assignment (the case goes
    back to TRIAGED / AMBULANCE_REQUESTED, the responder is released) and log it as `actor`. Does nothing, and returns
    None, if the case has already moved on, so running the escalation loop twice cannot withdraw twice; with `timeout`, also
    if the current assignment is younger than that (a dispatcher has just replaced the one the caller saw)."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] == S.BIKE_ASSIGNED.value:
            responder_id, target, role = case["bike_id"], S.TRIAGED, "BIKE"
        elif case["status"] == S.AMBULANCE_ASSIGNED.value:
            responder_id, target, role = case["ambulance_id"], S.AMBULANCE_REQUESTED, "AMBULANCE"
        else:
            return None
        if timeout is not None:
            since = assigned_since(case_id, case["status"])
            if since is None or parse_iso(at) - parse_iso(since) < timeout:
                return None
        code = get_responder(responder_id)["code"]
        conn().execute(
            "INSERT INTO case_tried_responders (case_id, responder_id, reason, at) VALUES (?, ?, 'TIMED_OUT', ?) "
            "ON CONFLICT(case_id, responder_id) DO UPDATE SET reason = excluded.reason, at = excluded.at",
            (case_id, responder_id, at),
        )
        sec = dispatch_setting("accept_timeout_sec", config.ACCEPT_TIMEOUT_SEC)
        _move(case, target, actor, f"{code} did not accept within {sec:g} s; assignment withdrawn")
    return {"case_id": case_id, "role": role, "responder_id": responder_id, "responder_code": code}


_ALERT_SELECT = (
    "SELECT al.*, c.code AS case_code, c.priority AS case_priority, a.name AS area FROM alerts al "
    "LEFT JOIN cases c ON c.id = al.case_id LEFT JOIN areas a ON a.id = c.area_id"
)


def _alert(row: dict) -> dict:
    row["roles"] = json.loads(row["roles"])
    row["open"] = row["resolved_at"] is None
    return row


def get_alert(alert_id: int) -> dict:
    row = _one(_ALERT_SELECT + " WHERE al.id = ?", (alert_id,))
    if not row:
        raise NotFound(f"Alert {alert_id} not found")
    return _alert(row)


def alert_keys(case_ids: list[int]) -> set[tuple[str, int, int]]:
    """The (type, case, stage) of every alert these cases already have, open or resolved: the key create_alert() refuses
    twice. One read for a whole escalation pass instead of one refused insert per case and alert type."""
    if not case_ids:
        return set()
    rows = _all(f"SELECT alert_type, case_id, stage FROM alerts WHERE case_id IN ({','.join('?' * len(case_ids))})", tuple(case_ids))
    return {(r["alert_type"], r["case_id"], r["stage"]) for r in rows}


def open_alert_states() -> list[dict]:
    """The open alerts, oldest first, with only what the escalation pass decides on (it runs every 5 seconds)."""
    return _all("SELECT id, alert_type, case_id, stage, created_at, acknowledged_at, escalation_level FROM alerts "
                "WHERE resolved_at IS NULL ORDER BY created_at, id")


def open_alerts() -> list[dict]:
    return [_alert(r) for r in _all(_ALERT_SELECT + " WHERE al.resolved_at IS NULL ORDER BY al.created_at, al.id")]


def alerts_for_user(role: str) -> list[dict]:
    """The open alerts this role is a recipient of."""
    return [a for a in open_alerts() if role in a["roles"]]


def alerts_for_case(case_id: int) -> list[dict]:
    return [_alert(r) for r in _all(_ALERT_SELECT + " WHERE al.case_id = ? ORDER BY al.created_at, al.id", (case_id,))]


def alert_setting(alert_type: str) -> dict | None:
    row = _one("SELECT * FROM alert_settings WHERE alert_type = ?", (alert_type,))
    if not row:
        return None
    return {
        "enabled": bool(row["enabled"]), "roles": json.loads(row["roles"]),
        "escalate_after_minutes": row["escalate_after_minutes"], "escalate_to_roles": json.loads(row["escalate_to_roles"]),
    }


def other_open_case_of_bike(bike_id: int, case_id: int) -> bool:
    """Is this bike on another case that is still open?"""
    marks = ",".join("?" * len(TERMINAL))
    return bool(_one(f"SELECT 1 AS x FROM cases WHERE bike_id = ? AND id <> ? AND status NOT IN ({marks})",
                     (bike_id, case_id, *(s.value for s in TERMINAL))))


def create_alert(alert_type: str, case_id: int | None, stage: int, severity: str, message: str, roles: list[str], at: str) -> dict | None:
    """Insert an alert unless one with the same (type, case, stage) already exists, open or resolved. Returns the new
    alert, or None when it was a duplicate: this is what makes the loop safe to run again and again."""
    cur = conn().execute(
        "INSERT INTO alerts (alert_type, case_id, stage, severity, message, roles, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (alert_type, case_id, stage, severity, message, json.dumps(sorted(set(roles))), at),
    )
    return get_alert(cur.lastrowid) if cur.rowcount else None


def resolve_alert(alert_id: int, at: str) -> dict:
    conn().execute("UPDATE alerts SET resolved_at = ? WHERE id = ? AND resolved_at IS NULL", (at, alert_id))
    return get_alert(alert_id)


def escalate_alert(alert_id: int, extra_roles: list[str], at: str) -> dict:
    a = get_alert(alert_id)
    roles = sorted(set(a["roles"]) | set(extra_roles))
    conn().execute(
        "UPDATE alerts SET roles = ?, escalation_level = escalation_level + 1, escalated_at = ? WHERE id = ?",
        (json.dumps(roles), at, alert_id),
    )
    return get_alert(alert_id)


def acknowledge_alert(alert_id: int, actor: str) -> tuple[dict, bool]:
    """Mark an alert acknowledged. Returns (alert, changed); a second acknowledgement changes nothing."""
    with _tx():
        a = get_alert(alert_id)
        if a["acknowledged_at"]:
            return a, False
        conn().execute("UPDATE alerts SET acknowledged_by = ?, acknowledged_at = ? WHERE id = ?", (actor, now_iso(), alert_id))
        return get_alert(alert_id), True


# ---------------------------------------------------------------- responder SOS (the rider or crew is in danger)

_SOS_SELECT = (
    "SELECT s.*, r.code AS responder_code, r.type AS responder_type, ri.name AS rider_name, c.code AS case_code, "
    "al.acknowledged_at, al.acknowledged_by, al.escalation_level FROM responder_sos s "
    "JOIN responders r ON r.id = s.responder_id LEFT JOIN riders ri ON ri.id = s.rider_id "
    "LEFT JOIN cases c ON c.id = s.case_id LEFT JOIN alerts al ON al.id = s.alert_id"
)


def _sos(row: dict) -> dict:
    row["open"] = row["resolved_at"] is None
    row["status"] = "RESOLVED" if row["resolved_at"] else "ACKNOWLEDGED" if row["acknowledged_at"] else "SENT"
    return row


def get_sos(sos_id: int) -> dict:
    row = _one(_SOS_SELECT + " WHERE s.id = ?", (sos_id,))
    if not row:
        raise NotFound(f"SOS {sos_id} not found")
    return _sos(row)


# How a vehicle's part in a case ended, by the status the case moved to when the vehicle was released
# (RELEASES_BIKE / RELEASES_AMBULANCE). TRIAGED and AMBULANCE_REQUESTED are DECLINED or WITHDRAWN, decided by who moved it.
_ASSIGNMENT_RESULT = {
    S.PATIENT_PICKED_UP.value: "HANDED_OVER",
    S.HANDED_OVER.value: "HANDED_OVER",
    S.CLOSED_NO_TRANSPORT.value: "CLOSED_ON_SCENE",
    S.CANCELLED.value: "CANCELLED",
    S.DUPLICATE.value: "CANCELLED",
}
_GIVEN_BACK = {S.TRIAGED.value, S.AMBULANCE_REQUESTED.value}


def responder_assignments(responder_id: int, limit: int = 50, before_id: int | None = None,
                          with_emergency_type: bool = False) -> list[dict]:
    """A vehicle's missions, newest first: one row per assignment (offer until release), with when it was accepted,
    reached the scene and ended, and how it ended. No patient data; `emergency_type` only when asked for (clinical view).
    `before_id` pages back: pass the last row's `assignment_id`."""
    r = get_responder(responder_id)
    me = f"{'bike' if r['type'] == 'BIKE' else 'ambulance'}:{r['code']}"
    rows = _all(
        "SELECT ra.id AS assignment_id, ra.case_id, c.code AS case_code, c.priority, c.emergency_type, c.outcome, "
        "a.name AS area, w.name AS ward, ra.started_at, ra.ended_at FROM responder_assignments ra "
        "JOIN cases c ON c.id = ra.case_id LEFT JOIN areas a ON a.id = c.area_id LEFT JOIN wards w ON w.id = c.ward_id "
        "WHERE ra.responder_id = ?" + (" AND ra.id < ?" if before_id is not None else "") + " ORDER BY ra.id DESC LIMIT ?",
        (responder_id, *([before_id] if before_id is not None else []), limit),
    )
    events: dict[int, list[dict]] = {}
    ids = sorted({row["case_id"] for row in rows})
    if ids:
        for e in _all(f"SELECT case_id, at, from_status, to_status, actor FROM case_events WHERE case_id IN ({','.join('?' * len(ids))}) "
                      "ORDER BY at, id", tuple(ids)):
            if e["from_status"] != e["to_status"]:  # a note on the case (priority rules, a hospital pre-alert), not a step
                events.setdefault(e["case_id"], []).append(e)
    accepted = S.BIKE_EN_ROUTE.value if r["type"] == "BIKE" else S.AMBULANCE_EN_ROUTE.value
    offered = S.BIKE_ASSIGNED.value if r["type"] == "BIKE" else S.AMBULANCE_ASSIGNED.value
    releases = {s.value for s in (RELEASES_BIKE if r["type"] == "BIKE" else RELEASES_AMBULANCE)}
    out = []
    for row in rows:
        # The events of this assignment: after its offer, until the event that released the vehicle. Taken by their
        # order, not by the clock: an offer, its release and the next offer can carry the same millisecond.
        of_case = events.get(row["case_id"], [])
        start = max((i for i, e in enumerate(of_case) if e["to_status"] == offered and e["at"] <= row["started_at"]), default=None)
        mine = []
        for e in of_case[start + 1:] if start is not None else []:
            mine.append(e)
            if e["to_status"] in releases:
                break
        if start is None:  # the vehicle joined without an offer of its own (an ambulance sent while the case was moving on)
            mine = [e for e in of_case if e["at"] >= row["started_at"] and (row["ended_at"] is None or e["at"] <= row["ended_at"])]

        def first(status: str) -> str | None:
            return next((e["at"] for e in mine if e["to_status"] == status), None)

        if row["ended_at"] is None:
            result = "ACTIVE"
        elif not mine:
            result = "ENDED"
        elif mine[-1]["to_status"] in _GIVEN_BACK:
            result = "DECLINED" if mine[-1]["actor"] == me else "WITHDRAWN"
        else:
            result = _ASSIGNMENT_RESULT.get(mine[-1]["to_status"], "ENDED")
        item = {
            "assignment_id": row["assignment_id"],
            "case_id": row["case_id"],
            "case_code": row["case_code"],
            "priority": row["priority"],
            "area": row["area"],
            "ward": row["ward"],
            "offered_at": row["started_at"],
            "accepted_at": first(accepted),
            "on_scene_at": first(S.BIKE_ON_SCENE.value) if r["type"] == "BIKE" else None,
            "picked_up_at": first(S.PATIENT_PICKED_UP.value),
            "ended_at": row["ended_at"],
            "result": result,
            "completed": result in ("HANDED_OVER", "CLOSED_ON_SCENE"),
            "outcome": row["outcome"] if result == "CLOSED_ON_SCENE" else None,
        }
        if with_emergency_type:
            item["emergency_type"] = row["emergency_type"]
        out.append(item)
    return out


def list_sos(responder_id: int | None = None, open_only: bool = False, limit: int = 100) -> list[dict]:
    where, args = [], []
    if responder_id is not None:
        where.append("s.responder_id = ?")
        args.append(responder_id)
    if open_only:
        where.append("s.resolved_at IS NULL")
    sql = _SOS_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.id DESC LIMIT ?"
    return [_sos(r) for r in _all(sql, (*args, limit))]


def sos_is_open(sos_id: int) -> bool:
    return _one("SELECT id FROM responder_sos WHERE id = ? AND resolved_at IS NULL", (sos_id,)) is not None


def raise_sos(responder_id: int, rider_id: int | None, actor: str, lat: float | None, lng: float | None,
              accuracy_m: float | None, note: str | None) -> tuple[dict, dict | None]:
    """Record an SOS and alert dispatch. Returns (sos, alert). A vehicle has one open SOS at a time: pressing again
    only updates its position and returns it with alert None. Never refused for a missing position: the vehicle's
    last known one is used instead."""
    r = get_responder(responder_id)
    with _tx():
        open_ = _one("SELECT id FROM responder_sos WHERE responder_id = ? AND resolved_at IS NULL ORDER BY id DESC LIMIT 1", (responder_id,))
        if open_:
            if lat is not None and lng is not None:
                conn().execute("UPDATE responder_sos SET lat = ?, lng = ?, accuracy_m = ? WHERE id = ?", (lat, lng, accuracy_m, open_["id"]))
            return get_sos(open_["id"]), None
        phone_fix = lat is not None and lng is not None
        if not phone_fix:
            lat, lng, accuracy_m = r["lat"], r["lng"], None
        at = now_iso()
        cur = conn().execute(
            "INSERT INTO responder_sos (responder_id, rider_id, raised_by, case_id, lat, lng, accuracy_m, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (responder_id, rider_id, actor, r["current_case_id"], lat, lng, accuracy_m, note, at),
        )
        sos_id = cur.lastrowid
        rider = _one("SELECT name FROM riders WHERE id = ?", (rider_id,)) if rider_id else None
        who = r["code"] + (f" ({rider['name']})" if rider else "")
        where = f"{lat:.5f}, {lng:.5f}" + ("" if phone_fix else " (last known position)")
        text = f"SOS from {who}" + (f" on {r['case_code']}" if r["case_code"] else "") + f" at {where}" + (f". {note}" if note else "")
        setting = alert_setting("RESPONDER_SOS")
        roles = setting["roles"] if setting and setting["roles"] else ["DISPATCH", "OPERATIONS"]  # never silenced
        alert = create_alert("RESPONDER_SOS", r["current_case_id"], sos_id, "CRITICAL", text, roles, at)
        conn().execute("UPDATE responder_sos SET alert_id = ? WHERE id = ?", (alert["id"], sos_id))
    return get_sos(sos_id), alert


def resolve_sos(sos_id: int, actor: str, resolution: str) -> tuple[dict, dict | None]:
    """Close an SOS and its alert. Returns (sos, resolved alert); closing one already closed changes nothing."""
    s = get_sos(sos_id)
    if not s["open"]:
        return s, None
    with _tx():
        at = now_iso()
        conn().execute(
            "UPDATE responder_sos SET resolved_at = ?, resolved_by = ?, resolution = ? WHERE id = ? AND resolved_at IS NULL",
            (at, actor, resolution, sos_id),
        )
        alert = resolve_alert(s["alert_id"], at) if s["alert_id"] else None
    return get_sos(sos_id), alert


# ---------------------------------------------------------------- users and the login log

_USER_SELECT = (
    "SELECT u.*, r.code AS responder_code, r.type AS responder_type, i.blocked_at AS install_blocked_at, d.at AS disconnected_at FROM users u "
    "LEFT JOIN responders r ON r.id = u.responder_id LEFT JOIN app_installs i ON i.user_id = u.id "
    "LEFT JOIN app_disconnects d ON d.user_id = u.id"
)


# ---------------------------------------------------------------- role permissions (the admin's changes)

_role_overrides: tuple[float, dict[str, dict[str, bool]]] | None = None  # (read at, {role: {permission: granted}})


def role_overrides() -> dict[str, dict[str, bool]]:
    """The admin's changes to the role table, read from the database at most every ROLE_PERMISSIONS_CACHE_SEC."""
    global _role_overrides
    now = time.monotonic()
    if _role_overrides is None or now - _role_overrides[0] >= config.ROLE_PERMISSIONS_CACHE_SEC:
        out: dict[str, dict[str, bool]] = {}
        for r in _all("SELECT role, permission, granted FROM role_permission_overrides"):
            out.setdefault(r["role"], {})[r["permission"]] = bool(r["granted"])
        _role_overrides = (now, out)
    return _role_overrides[1]


def forget_role_overrides() -> None:
    """Read them again on the next check (after a change on this instance, or a dev reset)."""
    global _role_overrides
    _role_overrides = None


permissions.set_overrides_source(role_overrides)


def get_user(user_id: int) -> dict | None:
    return _one(_USER_SELECT + " WHERE u.id = ?", (user_id,))


def find_user(username: str) -> dict | None:
    return _one(_USER_SELECT + " WHERE LOWER(u.username) = LOWER(?)", (username,))  # usernames are unique ignoring case


def create_user(
    username: str, display_name: str, password_hash: str, role: str,
    responder_id: int | None = None, hospital_id: int | None = None,
) -> dict:
    """Insert a user. Refuses a duplicate username (case-insensitive) and a link to a record that doesn't exist."""
    with _tx():
        if responder_id is not None:
            get_responder(responder_id)  # NotFound if there is no such responder
        if hospital_id is not None and not _one("SELECT id FROM hospitals WHERE id = ?", (hospital_id,)):
            raise NotFound(f"Hospital {hospital_id} not found")
        try:
            cur = conn().execute(
                "INSERT INTO users (username, display_name, password_hash, role, responder_id, hospital_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (username, display_name, password_hash, role, responder_id, hospital_id, now_iso()),
            )
        except sqlite3.IntegrityError as e:
            if "username" in str(e):
                raise BadRequest(f"A user named '{username}' already exists") from e
            raise BadRequest(f"Rejected by the database: {e}") from e
    return get_user(cur.lastrowid)


def set_password(user_id: int, password_hash: str, must_change: bool, end_sessions: bool = False) -> None:
    """Replace a user's password hash. Clears any lockout; `must_change` forces a new password at next use.
    `end_sessions`: every token signed in with the old password stops working (an admin reset)."""
    conn().execute(
        "UPDATE users SET password_hash = ?, must_change_password = ?, password_changed_at = ?, "
        "failed_attempts = 0, locked_until = NULL, token_version = token_version + ? WHERE id = ?",
        (password_hash, int(must_change), now_iso(), int(end_sessions), user_id),
    )


def get_user_for_token(user_id: int, jti: str | None) -> dict | None:
    """As get_user, plus `token_revoked` (1 when this token was signed out), in one round trip: it runs on every request."""
    select = _USER_SELECT.replace(" FROM users u ", ", (SELECT COUNT(*) FROM revoked_tokens t WHERE t.jti = ?) AS token_revoked FROM users u ", 1)
    return _one(select + " WHERE u.id = ?", (jti or "", user_id))


def token_version(user_id: int) -> int:
    row = _one("SELECT token_version FROM users WHERE id = ?", (user_id,))
    return int(row["token_version"]) if row else 0


def revoke_token(jti: str, expires_at: str) -> None:
    """End one token before it expires (signing out). Rows of tokens that have expired anyway are removed here."""
    c = conn()
    c.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (now_iso(),))
    c.execute("INSERT INTO revoked_tokens (jti, expires_at) VALUES (?, ?) ON CONFLICT (jti) DO NOTHING", (jti, expires_at))


def record_auth_event(username: str, user_id: int | None, success: bool, reason: str, ip: str | None) -> None:
    conn().execute(
        "INSERT INTO auth_events (at, username, user_id, success, reason, ip) VALUES (?, ?, ?, ?, ?, ?)",
        (now_iso(), username[:80], user_id, int(success), reason, ip),
    )


_WRONG_KEY_REASONS = ("NO_KEY_SET", "BAD_REGISTRATION_KEY")  # a throttled attempt is NOT counted, so waiting is never extended
_THROTTLE_RESET_IP = "*"  # a marker row's address; the index on (ip, at) finds the latest one fast


def recent_wrong_registration_keys(ip: str | None, since: str) -> list[str]:
    """Times (oldest first) of the wrong registration keys from this address since `since`, after the latest throttle reset.
    Read from the auth log, so every instance of the API shares one limit."""
    c = conn()
    marker = c.execute("SELECT MAX(at) AS at FROM auth_events WHERE ip = ?", (_THROTTLE_RESET_IP,)).fetchone()["at"]
    rows = c.execute(
        "SELECT at FROM auth_events WHERE ip = ? AND at > ? AND username = 'app-register' AND success = 0 "
        "AND reason IN (?, ?) ORDER BY at",
        (ip or "?", max(since, marker or ""), *_WRONG_KEY_REASONS),
    ).fetchall()
    return [r["at"] for r in rows]


_FAILED_LOGIN_REASONS = ("UNKNOWN_USER", "BAD_PASSWORD", "BAD_PASSWORD_ACCOUNT_LOCKED")  # a throttled attempt is NOT counted


def recent_failed_logins(ip: str | None, since: str) -> list[str]:
    """Times (oldest first) of the failed sign-ins from this address since `since`, after the latest throttle reset.
    Read from the auth log, so every instance of the API shares one limit. No address: nothing to count."""
    if not ip:
        return []
    c = conn()
    marker = c.execute("SELECT MAX(at) AS at FROM auth_events WHERE ip = ?", (_THROTTLE_RESET_IP,)).fetchone()["at"]
    rows = c.execute(
        "SELECT at FROM auth_events WHERE ip = ? AND at > ? AND success = 0 AND reason IN (?, ?, ?) ORDER BY at",
        (ip, max(since, marker or ""), *_FAILED_LOGIN_REASONS),
    ).fetchall()
    return [r["at"] for r in rows]


_ANY = object()


def recent_auth_events(since: str, reasons: tuple[str, ...], *, ip=_ANY, username=_ANY) -> list[str]:
    """Times (oldest first) of the logged sign-in events with one of `reasons` since `since`, after the latest throttle
    reset, from this address and/or for this name (None matches a missing address). Read from the auth log, so every
    instance of the API shares one limit."""
    c = conn()
    marker = c.execute("SELECT MAX(at) AS at FROM auth_events WHERE ip = ?", (_THROTTLE_RESET_IP,)).fetchone()["at"]
    where = ["at > ?", f"reason IN ({', '.join('?' * len(reasons))})"]
    args: list = [max(since, marker or ""), *reasons]
    if ip is not _ANY:
        where.append("ip IS NULL" if ip is None else "ip = ?")
        args += [] if ip is None else [ip]
    if username is not _ANY:
        where.append("username = ?")
        args.append(username)
    rows = c.execute(f"SELECT at FROM auth_events WHERE {' AND '.join(where)} ORDER BY at", tuple(args)).fetchall()
    return [r["at"] for r in rows]


def reset_sign_in_throttles(what: str) -> None:
    """Forget the earlier codes asked for and refused sign-ins (dev reset, tests). The log is kept; a marker row says
    where counting starts again, for every limit read from the log."""
    record_auth_event(what, None, True, "THROTTLE_RESET", _THROTTLE_RESET_IP)


def reset_registration_throttle() -> None:
    """Forget earlier wrong keys (dev reset). The log is kept; a marker row says where counting starts again."""
    record_auth_event("app-register", None, True, "REGISTRATION_THROTTLE_RESET", _THROTTLE_RESET_IP)


def register_login_failure(user_id: int) -> bool:
    """Count a wrong password. On reaching the limit, lock the account and restart the count.
    Returns True if this failure locked the account."""
    conn().execute("UPDATE users SET failed_attempts = failed_attempts + 1 WHERE id = ?", (user_id,))
    attempts = conn().execute("SELECT failed_attempts FROM users WHERE id = ?", (user_id,)).fetchone()[0]
    if attempts < config.MAX_FAILED_LOGINS:
        return False
    until = (datetime.now(timezone.utc) + timedelta(minutes=config.LOCKOUT_MINUTES)).isoformat(timespec="milliseconds")
    conn().execute("UPDATE users SET failed_attempts = 0, locked_until = ? WHERE id = ?", (until, user_id))
    return True


def register_login_success(user_id: int) -> None:
    conn().execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL, last_login_at = ? WHERE id = ?",
        (now_iso(), user_id),
    )


def lock_seconds_left(user: dict) -> int:
    """Seconds until the account unlocks; 0 if it is not locked."""
    if not user["locked_until"]:
        return 0
    return max(0, int((parse_iso(user["locked_until"]) - datetime.now(timezone.utc)).total_seconds()) + 1)


# ---------------------------------------------------------------- riders: sign-in by phone code

def normalize_phone(text: str) -> str:
    """+<country><number>. A ten-digit number, with or without a leading 0 or 91, is taken as an Indian mobile."""
    digits = re.sub(r"[ ()\-]", "", text.strip())
    if re.fullmatch(r"(0|91)?[6-9][0-9]{9}", digits):
        return "+91" + digits[-10:]
    if re.fullmatch(r"\+91[6-9][0-9]{9}|\+(?!91)[1-9][0-9]{7,14}", digits):
        return digits
    raise BadRequest("Enter a valid mobile phone number, for example 98765 43210")


_IST = timezone(timedelta(hours=5, minutes=30))
_RIDER_SELECT = (
    "SELECT d.*, r.code AS responder_code, "
    "(SELECT MIN(u.id) FROM users u WHERE u.responder_id = d.responder_id AND u.active = 1) AS user_id "
    "FROM riders d JOIN responders r ON r.id = d.responder_id"
)


def get_rider(rider_id: int) -> dict | None:
    """`user_id` is the bike's own account, the one a rider acts as (None: the bike has no active account)."""
    rider = _one(_RIDER_SELECT + " WHERE d.id = ?", (rider_id,))
    if rider:
        # Where the photo file is stays inside; `photo_at` says whether there is one.
        rider.pop("photo", None)
        rider.pop("photo_mime", None)
        rider["missing_details"] = crew_rules.missing_details(rider, datetime.now(_IST).date().isoformat())
    return rider


def check_details_complete(rider: dict) -> None:
    """Nobody works before the dashboard team has their ID proof and (for those who drive) a valid licence."""
    if rider["missing_details"]:
        raise Conflict("DETAILS_MISSING", "You cannot go online yet. Ask the dashboard team to update: " + ", ".join(rider["missing_details"]) + ".")


def find_rider(phone: str) -> dict | None:
    return _one(_RIDER_SELECT + " WHERE d.phone = ?", (phone,))


def set_rider_code(rider_id: int, code_hash: str, ttl_sec: int) -> None:
    """Replaces any earlier code."""
    until = (datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).isoformat(timespec="milliseconds")
    conn().execute(
        "INSERT INTO rider_codes (rider_id, code_hash, expires_at, tries) VALUES (?, ?, ?, 0) "
        "ON CONFLICT(rider_id) DO UPDATE SET code_hash = excluded.code_hash, expires_at = excluded.expires_at, tries = 0",
        (rider_id, code_hash, until),
    )


def use_rider_code(rider_id: int, code_hash: str) -> bool:
    """One try at the rider's code. It works once, until it expires, and for a limited number of tries."""
    with _tx():  # hosted, several instances check codes at once: the check and the use must be one step
        row = _one("SELECT * FROM rider_codes WHERE rider_id = ?", (rider_id,))
        if not row or row["tries"] >= config.OTP_MAX_TRIES or parse_iso(row["expires_at"]) <= datetime.now(timezone.utc):
            return False
        if not hmac.compare_digest(row["code_hash"], code_hash):
            conn().execute("UPDATE rider_codes SET tries = tries + 1 WHERE rider_id = ?", (rider_id,))
            return False
        conn().execute("DELETE FROM rider_codes WHERE rider_id = ?", (rider_id,))
        conn().execute("UPDATE riders SET last_login_at = ? WHERE id = ?", (now_iso(), rider_id))
        return True


# ---------------------------------------------------------------- push: which phones to tell about an offer

def save_push_token(token: str, user_id: int, rider_id: int | None) -> None:
    """A phone belongs to whoever signed in on it last."""
    conn().execute(
        "INSERT INTO push_tokens (token, user_id, rider_id, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(token) DO UPDATE SET user_id = excluded.user_id, rider_id = excluded.rider_id, updated_at = excluded.updated_at",
        (token, user_id, rider_id, now_iso()),
    )


def remove_push_token(token: str, user_id: int | None = None) -> None:
    conn().execute("DELETE FROM push_tokens WHERE token = ? AND user_id = COALESCE(?, user_id)", (token, user_id))


def push_tokens(responder_id: int) -> list[str]:
    """Not the phones of riders who were deactivated or moved to another bike since they signed in."""
    return [r["token"] for r in _all(
        "SELECT p.token FROM push_tokens p JOIN users u ON u.id = p.user_id LEFT JOIN riders d ON d.id = p.rider_id "
        "WHERE u.responder_id = ? AND u.active = 1 AND (p.rider_id IS NULL OR (d.active = 1 AND d.responder_id = u.responder_id))",
        (responder_id,),
    )]


def claim_push(assignment_id: int) -> bool:
    """True once per assignment, whoever asks first: that caller sends the push message for the offer."""
    done = conn().execute("UPDATE responder_assignments SET pushed_at = ? WHERE id = ? AND pushed_at IS NULL", (now_iso(), assignment_id))
    return done.rowcount == 1


def open_offer(case: dict) -> dict | None:
    """The assignment waiting for an answer on this case: {responder_id, assignment_id, started_at}, or None."""
    field = {S.BIKE_ASSIGNED.value: "bike_id", S.AMBULANCE_ASSIGNED.value: "ambulance_id"}.get(case["status"])
    if not field:
        return None
    return _one(
        "SELECT id AS assignment_id, responder_id, started_at FROM responder_assignments "
        "WHERE case_id = ? AND responder_id = ? AND ended_at IS NULL ORDER BY id DESC",
        (case["id"], case[field]),
    )


# ---------------------------------------------------------------- stats

def stats() -> dict:
    active = list_cases("active", watch=True)
    today = datetime.now(timezone.utc).date().isoformat()
    closed_today = _all("SELECT id FROM cases WHERE closed_at >= ? AND deleted_at IS NULL", (today,))
    closed_ids = [c["id"] for c in closed_today]
    on_scene_times = []
    if closed_ids:
        for row in _all(
            f"SELECT c.created_at, MIN(e.at) AS on_scene_at FROM cases c JOIN case_events e ON e.case_id = c.id "
            f"WHERE c.id IN ({','.join('?' * len(closed_ids))}) AND e.to_status IN ('BIKE_ON_SCENE','PATIENT_PICKED_UP') "
            f"GROUP BY c.id",
            tuple(closed_ids),
        ):
            on_scene_times.append(_minutes(row["created_at"], row["on_scene_at"]))
    fleet = fleet_counts()
    areas = list_areas()
    return {
        "active": len(active),
        "buckets": {name: sum(1 for c in active if c["bucket"] == name) for name in BUCKETS},
        "needs_dispatcher": sum(1 for c in active if c["needs_dispatcher"]),
        "sla_breaches_active": sum(1 for c in active if c["sla"]["assign_breached"] or c["sla"]["on_scene_breached"]),
        "closed_today": len(closed_today),
        "avg_on_scene_min_today": round(sum(on_scene_times) / len(on_scene_times), 1) if on_scene_times else None,
        "bikes": fleet["BIKE"],
        "ambulances": fleet["AMBULANCE"],
        "coverage_gaps": [a["name"] for a in areas if a["coverage_gap"]],
        "sla_targets": load_rules()["sla"],  # per priority: {"CRITICAL": {"assign_min", "on_scene_min"}, ...}
    }


# ---------------------------------------------------------------- the Operations overview

_IST = timezone(timedelta(hours=5, minutes=30))
_OVERVIEW_DONE = ("CLOSED", "CLOSED_NO_TRANSPORT")


def overview() -> dict:
    """The numbers on the Operations command centre, for anyone who sees the emergency queue: request totals, requests per
    day this week (Sunday to Saturday, India time) and per hour today, today's requests by priority, the last 7 days
    against the 7 before, average response times, fleet counts and the latest status changes. Counts, minutes and
    request codes only, no patient or caller details. A deleted request is in none of it."""
    now = parse_iso(now_iso()).astimezone(_IST)
    today = now.date()
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    first = min(sunday, today - timedelta(days=13))
    ist_start = lambda d: datetime.combine(d, datetime.min.time(), _IST).astimezone(timezone.utc).isoformat(timespec="milliseconds")
    from .state_machine import TERMINAL
    marks = ",".join("?" * len(TERMINAL))
    done = ",".join("?" * len(_OVERVIEW_DONE))
    totals = _one(
        "SELECT COUNT(*) AS total, "
        f"SUM(CASE WHEN status NOT IN ({marks}) THEN 1 ELSE 0 END) AS in_progress, "
        f"SUM(CASE WHEN status IN ({done}) THEN 1 ELSE 0 END) AS closed "
        "FROM cases WHERE deleted_at IS NULL",
        (*(t.value for t in TERMINAL), *_OVERVIEW_DONE))
    per_day: dict[str, int] = {}
    hours = [0] * 24
    by_priority = {p.value: 0 for p in Priority}
    for r in _all("SELECT created_at, priority FROM cases WHERE deleted_at IS NULL AND created_at >= ?", (ist_start(first),)):
        at = parse_iso(r["created_at"]).astimezone(_IST)
        day = at.date().isoformat()
        per_day[day] = per_day.get(day, 0) + 1
        if at.date() == today:
            hours[at.hour] += 1
            by_priority[r["priority"]] = by_priority.get(r["priority"], 0) + 1
    days = lambda start, n: sum(per_day.get((start + timedelta(days=i)).isoformat(), 0) for i in range(n))
    week = [{"day": (sunday + timedelta(days=i)).isoformat(), "count": per_day.get((sunday + timedelta(days=i)).isoformat(), 0)}
            for i in range(7)]

    # Average minutes from the request to the first assignment, to someone on scene (bike on scene or patient picked
    # up) and to arrival at hospital, over the requests of the last 7 days that reached that step.
    timing = _all(
        "SELECT c.created_at, "
        "MIN(CASE WHEN e.to_status IN ('BIKE_ASSIGNED', 'AMBULANCE_ASSIGNED') THEN e.at END) AS assigned_at, "
        "MIN(CASE WHEN e.to_status IN ('BIKE_ON_SCENE', 'PATIENT_PICKED_UP') THEN e.at END) AS on_scene_at, "
        "MIN(CASE WHEN e.to_status = 'AT_HOSPITAL' THEN e.at END) AS hospital_at "
        "FROM cases c JOIN case_events e ON e.case_id = c.id "
        "WHERE c.deleted_at IS NULL AND c.created_at >= ? GROUP BY c.id, c.created_at",
        (ist_start(today - timedelta(days=6)),))

    def avg(col: str) -> float | None:
        mins = [_minutes(t["created_at"], t[col]) for t in timing if t[col]]
        return round(sum(mins) / len(mins), 1) if mins else None

    counts = fleet_counts()
    online = [_enrich_responder(r) for r in _all("SELECT last_seen FROM responders WHERE active = 1 AND status != 'OFFLINE'")]
    recent = _all(
        "SELECT e.id, e.case_id, c.code, e.at, e.from_status, e.to_status, e.actor, a.name AS area "
        "FROM case_events e JOIN cases c ON c.id = e.case_id LEFT JOIN areas a ON a.id = c.area_id "
        "WHERE c.deleted_at IS NULL AND e.kind IS NULL ORDER BY e.at DESC, e.id DESC LIMIT 8")
    for r in recent:
        r["actor_kind"] = r.pop("actor").split(":", 1)[0]  # who, by kind only: dispatch, doctor, bike, user-app...
    return {
        "totals": {"total": totals["total"] or 0, "today": per_day.get(today.isoformat(), 0),
                   "in_progress": totals["in_progress"] or 0, "closed": totals["closed"] or 0},
        "week": week,
        "today": today.isoformat(),
        "hours": hours,
        "today_by_priority": by_priority,
        "last_7_days": days(today - timedelta(days=6), 7),
        "previous_7_days": days(today - timedelta(days=13), 7),
        "metrics": {"response_min": avg("assigned_at"), "on_scene_min": avg("on_scene_at"), "to_hospital_min": avg("hospital_at")},
        "bikes": counts["BIKE"],
        "ambulances": counts["AMBULANCE"],
        "tracking": {"reporting": sum(1 for r in online if not r["stale"]), "online": len(online)},
        "recent": recent,
    }


# ---------------------------------------------------------------- hospital coordination: pre-alerts, ranking, beds

PREALERT_DECLINE_REASONS = {"NO_BEDS": "no beds", "NO_SPECIALIST": "no specialist available", "OTHER": "other reason"}


def _live_prealert(case_id: int) -> dict | None:
    return _one("SELECT * FROM hospital_prealerts WHERE case_id = ? AND status IN ('SENT', 'ACCEPTED') ORDER BY id DESC LIMIT 1", (case_id,))


def _cancel_live_prealerts(case_id: int, at: str, actor: str) -> None:
    conn().execute(
        "UPDATE hospital_prealerts SET status = 'CANCELLED', responded_at = ?, responded_by = ? "
        "WHERE case_id = ? AND status IN ('SENT', 'ACCEPTED')", (at, actor, case_id),
    )


def _set_destination(case: dict, hospital_id: int | None, actor: str) -> None:
    """Make `hospital_id` the case's destination and make sure it has a live pre-alert. Changing hospital cancels the old
    pre-alert and sends a new one. Runs inside the caller's transaction."""
    if not hospital_id:
        return
    live = _live_prealert(case["id"])
    if live and live["hospital_id"] == hospital_id and case["hospital_id"] == hospital_id:
        return  # already pre-alerted
    ts = now_iso()
    new = get_hospital(hospital_id)
    status = case["status"]
    if live:
        old = get_hospital(live["hospital_id"])["name"]
        _cancel_live_prealerts(case["id"], ts, actor)
        _event(case["id"], status, status, actor, f"Pre-alert to {old} cancelled: destination changed to {new['name']}", ts, "PREALERT_CANCELLED")
    conn().execute("UPDATE cases SET hospital_id = ?, updated_at = ? WHERE id = ?", (hospital_id, ts, case["id"]))
    conn().execute(
        "INSERT INTO hospital_prealerts (case_id, hospital_id, status, sent_at, sent_by) VALUES (?, ?, 'SENT', ?, ?)",
        (case["id"], hospital_id, ts, actor),
    )
    _event(case["id"], status, status, actor, f"Pre-alert sent to {new['name']}", ts, "PREALERT_SENT")


def _prealert_view(p: dict, case: dict, amb_pos: dict | None) -> dict:
    """What the hospital is told, read from the case now: priority, needed specialty, the responder's assessment, the
    ambulance and its ETA to this hospital."""
    eta = None
    if amb_pos:
        eta = eta_minutes(haversine_km(amb_pos["lat"], amb_pos["lng"], p["h_lat"], p["h_lng"]), "AMBULANCE")
    return {
        "id": p["id"], "hospital_id": p["hospital_id"], "hospital_name": p["hospital_name"], "status": p["status"],
        "decline_reason": p["decline_reason"], "decline_note": p["decline_note"],
        "sent_at": p["sent_at"], "sent_by": p["sent_by"], "responded_at": p["responded_at"], "responded_by": p["responded_by"],
        "priority": case["priority"], "needed_specialty": case.get("needed_specialty"),
        "assessment_note": case.get("assessment_note"), "ambulance_code": case.get("ambulance_code"), "eta_min": eta,
    }


def _attach_prealerts(cases: list[dict]) -> None:
    """Add `prealert` (the newest one that was not cancelled, or None) and, after a decline, `hospital_suggestion`."""
    if not cases:
        return
    ids = [c["id"] for c in cases]
    marks = ",".join("?" * len(ids))
    latest: dict[int, dict] = {}
    for r in _all(
        "SELECT p.*, h.name AS hospital_name, h.lat AS h_lat, h.lng AS h_lng FROM hospital_prealerts p "
        f"JOIN hospitals h ON h.id = p.hospital_id WHERE p.case_id IN ({marks}) AND p.status != 'CANCELLED' ORDER BY p.id", tuple(ids),
    ):
        latest[r["case_id"]] = r
    amb_ids = [c["ambulance_id"] for c in cases if c.get("ambulance_id") and c["id"] in latest]
    pos = {}
    if amb_ids:
        pos = {r["id"]: r for r in _all(f"SELECT id, lat, lng FROM responders WHERE id IN ({','.join('?' * len(amb_ids))})", tuple(amb_ids))}
    for c in cases:
        p = latest.get(c["id"])
        c["prealert"] = _prealert_view(p, c, pos.get(c.get("ambulance_id"))) if p else None
        c["hospital_suggestion"] = None
        if p and p["status"] == "DECLINED" and c["hospital_id"] is None and c.get("is_active"):
            best = _rank_hospitals(c)["suggested"]
            c["hospital_suggestion"] = {"id": best["id"], "name": best["name"]} if best else None


def hospital_options(case_id: int) -> dict:
    return _rank_hospitals(get_case(case_id, include_events=False))


def _rank_hospitals(case: dict) -> dict:
    """Hospitals ranked for this case: with free beds first, then those with the needed specialty, then shortest ETA.
    Hospitals that declined this case go last. Without any specialty match the order falls back to nearest with beds."""
    case_id = case["id"]
    needed = case["needed_specialty_id"]
    declined = {r["hospital_id"] for r in _all("SELECT hospital_id FROM hospital_prealerts WHERE case_id = ? AND status = 'DECLINED'", (case_id,))}
    options = []
    for h in list_hospitals():
        km = haversine_km(case["lat"], case["lng"], h["lat"], h["lng"])
        options.append({
            "id": h["id"], "name": h["name"], "area": h["area"], "beds_available": h["beds_available"],
            "beds_updated_at": h["beds_updated_at"], "bed_age_min": h["bed_age_min"], "beds_stale": h["beds_stale"],
            "specialties": h["specialties"], "specialty_match": None if needed is None else needed in h["specialty_ids"],
            "distance_km": round(km, 1), "eta_min": eta_minutes(km, "AMBULANCE"), "declined": h["id"] in declined,
        })
    options.sort(key=lambda o: (o["declined"], o["beds_available"] <= 0, o["specialty_match"] is False, o["eta_min"]))
    usable = [o for o in options if not o["declined"] and o["beds_available"] > 0]
    return {
        "needed_specialty": case["needed_specialty"],
        "no_specialty_match": needed is not None and not any(o["specialty_match"] for o in usable),
        "suggested": usable[0] if usable else None,
        "options": options,
    }


def choose_hospital(case_id: int) -> dict:
    best = hospital_options(case_id)["suggested"]
    if not best:
        raise Unavailable("No hospital currently has a free bed")
    return best


def respond_prealert(case_id: int, accept: bool, actor: str, reason: str | None = None, note: str | None = None) -> dict:
    """The hospital's answer. Declining clears the destination (the dispatcher is alerted and offered the next best)."""
    with _tx():
        case = get_case(case_id, include_events=False)
        p = _live_prealert(case_id)
        if not case["is_active"] or not p or p["status"] != "SENT":
            raise BadRequest("There is no pre-alert waiting for an answer on this case")
        ts = now_iso()
        name = get_hospital(p["hospital_id"])["name"]
        if accept:
            conn().execute("UPDATE hospital_prealerts SET status = 'ACCEPTED', responded_at = ?, responded_by = ? WHERE id = ?", (ts, actor, p["id"]))
            conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
            _event(case_id, case["status"], case["status"], actor, f"{name} accepted the pre-alert", ts, "PREALERT_ACCEPTED")
        else:
            if reason not in PREALERT_DECLINE_REASONS:
                raise BadRequest("Give a reason: NO_BEDS, NO_SPECIALIST or OTHER")
            if reason == "OTHER" and not (note or "").strip():
                raise BadRequest("Say what the other reason is")
            conn().execute(
                "UPDATE hospital_prealerts SET status = 'DECLINED', decline_reason = ?, decline_note = ?, responded_at = ?, responded_by = ? WHERE id = ?",
                (reason, (note or "").strip() or None, ts, actor, p["id"]),
            )
            conn().execute("UPDATE cases SET hospital_id = NULL, updated_at = ? WHERE id = ?", (ts, case_id))
            _event(case_id, case["status"], case["status"], actor, f"{name} declined the pre-alert: {PREALERT_DECLINE_REASONS[reason]}", ts, "PREALERT_DECLINED")
    return get_case(case_id)


def update_beds(hospital_id: int, beds: int) -> dict:
    h = require_active_hospital(hospital_id)
    conn().execute("UPDATE hospitals SET beds_available = ?, beds_updated_at = ? WHERE id = ?", (beds, now_iso(), h["id"]))
    return get_hospital(hospital_id)


# ---------------------------------------------------------------- clinical details, treatment, outcome, feedback

OUTCOMES = {
    "TREATED_ON_SCENE": "treated on scene", "TRANSPORTED_ADMITTED": "transported and admitted",
    "TRANSPORTED_DISCHARGED": "transported and discharged", "REFERRED": "referred", "REFUSED_CARE": "refused care",
    "DECEASED": "deceased", "OTHER": "other",
}
NO_TRANSPORT_OUTCOMES = {"TREATED_ON_SCENE", "REFUSED_CARE", "DECEASED", "OTHER"}
TREATMENT_STATUSES = {"UNDER_TREATMENT": "under treatment", "ADMITTED": "admitted", "ICU": "in ICU", "REFERRED": "referred", "DISCHARGED": "discharged"}


def _outcome_fields(target: Status, actor: str, note: str | None, outcome: str | None, outcome_note: str | None) -> tuple[dict, str | None]:
    """Closing needs an outcome. A close without transport defaults to treated on scene. Returns the case fields to set
    and the event note."""
    if target not in (S.CLOSED, S.CLOSED_NO_TRANSPORT):
        if outcome:
            raise BadRequest("An outcome is only recorded when a case is closed")
        return {}, note
    if target == S.CLOSED_NO_TRANSPORT:
        outcome = outcome or "TREATED_ON_SCENE"
    if not outcome:
        raise BadRequest("An outcome is required to close a case")
    allowed = OUTCOMES if target == S.CLOSED else NO_TRANSPORT_OUTCOMES
    if outcome not in allowed:
        raise BadRequest(f"Outcome must be one of: {', '.join(sorted(allowed))}")
    outcome_note = (outcome_note or "").strip() or None
    if outcome == "OTHER" and not outcome_note:
        raise BadRequest("Describe the outcome when it is 'other'")
    text = f"Outcome: {OUTCOMES[outcome]}" + (f" ({outcome_note})" if outcome_note else "")
    return {"outcome": outcome, "outcome_note": outcome_note, "outcome_by": actor, "outcome_at": now_iso()}, f"{note}. {text}" if note else text


# The responder's findings, one field each, with the heading each has in the combined assessment_note (the text the
# hospital, the records and older apps read). The biker app wrote these headings itself before the fields existed.
CARE_FIELDS = {"care_condition": "Condition", "care_first_aid": "First aid", "care_treatment": "Treatment", "care_notes": "Notes"}


def care_text(care: dict) -> str | None:
    """assessment_note built from the fields: "Condition: ...", one heading per filled field, in a fixed order."""
    return "\n".join(f"{head}: {care[k]}" for k, head in CARE_FIELDS.items() if care.get(k)) or None


def update_clinical(case_id: int, actor: str, changes: dict) -> dict:
    """Needed specialty and the responder's assessment note. Only the keys present in `changes` are touched."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        sets: dict = {}
        notes = []
        if "needed_specialty_id" in changes:
            sid = changes["needed_specialty_id"]
            if sid is not None:
                sp = _one("SELECT name FROM specialties WHERE id = ? AND active = 1", (sid,))
                if not sp:
                    raise NotFound(f"Specialty {sid} not found")
            sets["needed_specialty_id"] = sid
            notes.append(f"Needed specialty: {sp['name']}" if sid is not None else "Needed specialty cleared")
        fields = [k for k in CARE_FIELDS if k in changes]
        if fields and "assessment_note" in changes:
            raise BadRequest("Send either the assessment fields or one assessment note, not both")
        if "assessment_note" in changes:
            sets["assessment_note"] = (changes["assessment_note"] or "").strip() or None
            sets.update({k: None for k in CARE_FIELDS})  # one free text now: the fields would contradict it
            notes.append("Assessment note updated")  # the text itself is shown on the case, not copied into the timeline
        if fields:
            care = {k: case.get(k) for k in CARE_FIELDS} | {k: (changes[k] or "").strip() or None for k in fields}
            sets.update(care)
            sets["assessment_note"] = care_text(care)
            notes.append("Assessment updated: " + ", ".join(CARE_FIELDS[k].lower() for k in fields))
        if not sets:
            raise BadRequest("Send a needed specialty or an assessment")
        ts = now_iso()
        cols = ", ".join(f"{k} = ?" for k in sets)
        conn().execute(f"UPDATE cases SET {cols}, updated_at = ? WHERE id = ?", (*sets.values(), ts, case_id))
        _event(case_id, case["status"], case["status"], actor, "; ".join(notes), ts, "CLINICAL")
    return get_case(case_id)


def add_treatment(case_id: int, hospital_id: int, status: str, text: str, actor: str) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["hospital_id"] != hospital_id:
            raise BadRequest("This case is not going to that hospital")
        if case["status"] not in (S.HANDED_OVER.value, S.CLOSED.value):
            raise BadRequest("Treatment updates start after the hospital has taken over the patient")
        if status not in TREATMENT_STATUSES:
            raise BadRequest(f"status must be one of: {', '.join(TREATMENT_STATUSES)}")
        ts = now_iso()
        conn().execute(
            "INSERT INTO treatment_updates (case_id, hospital_id, status, text, actor, at) VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, hospital_id, status, (text or "").strip(), actor, ts),
        )
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
    return get_case(case_id)


def give_feedback(case_id: int, rating: int, comment: str | None, actor: str) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] not in (S.CLOSED.value, S.CLOSED_NO_TRANSPORT.value):
            raise BadRequest("Feedback can be recorded once the case is closed")
        ts = now_iso()
        conn().execute(
            "UPDATE cases SET feedback_rating = ?, feedback_comment = ?, feedback_by = ?, feedback_at = ?, updated_at = ? WHERE id = ?",
            (rating, (comment or "").strip() or None, actor, ts, ts, case_id),
        )
        _event(case_id, case["status"], case["status"], actor, f"Feedback recorded: {rating}/5", ts, "FEEDBACK")
    return get_case(case_id)


# ---------------------------------------------------------------- patient record, vitals, guidance, case history

PATIENT_KEYS = ("name", "age", "age_approx", "sex", "conditions", "allergies", "phone")
VITAL_KEYS = ("pulse", "bp_systolic", "bp_diastolic", "spo2", "resp_rate", "temperature_c", "avpu", "glucose_mgdl")


def _write_patient(case_id: int, patient: dict) -> None:
    """Set the patient columns named in `patient` (short names: name, age, ...). Blank text clears a field."""
    sets: dict = {}
    for key in PATIENT_KEYS:
        if key not in patient:
            continue
        value = patient[key]
        if key == "age_approx":
            value = 1 if value else 0
        elif isinstance(value, str):
            value = value.strip() or None
        sets[f"patient_{key}"] = value
    if sets:
        conn().execute(f"UPDATE cases SET {', '.join(f'{c} = ?' for c in sets)} WHERE id = ?", (*sets.values(), case_id))


def update_patient(case_id: int, actor: str, patient: dict) -> dict:
    """Fill in or correct who the patient is. Every field is optional; only the keys sent are changed."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        if not any(k in patient for k in PATIENT_KEYS):
            raise BadRequest("Send at least one patient detail")
        ts = now_iso()
        _write_patient(case_id, patient)
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
        _event(case_id, case["status"], case["status"], actor, "Patient details updated", ts, "PATIENT")  # what changed is not copied here
    return get_case(case_id)


def record_vitals(case_id: int, actor: str, values: dict, taken_at: str | None) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        present = {k: values[k] for k in VITAL_KEYS if values.get(k) is not None}
        if not present:
            raise BadRequest("Send at least one measurement")
        if (present.get("bp_systolic") is None) != (present.get("bp_diastolic") is None):
            raise BadRequest("Blood pressure needs both the systolic and the diastolic value")
        ts = now_iso()
        taken = taken_at or ts
        if parse_iso(taken) > parse_iso(ts) + timedelta(minutes=5):
            raise BadRequest("The reading time is in the future")
        cols = list(present)
        conn().execute(
            f"INSERT INTO case_vitals ({', '.join(cols)}, taken_at, recorded_at, actor, case_id) VALUES ({', '.join('?' * len(cols))}, ?, ?, ?, ?)",
            (*present.values(), taken, ts, actor, case_id),
        )
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
    return get_case(case_id)


def add_guidance(case_id: int, actor: str, text: str) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        text = (text or "").strip()
        if not text:
            raise BadRequest("Write the guidance")
        ts = now_iso()
        conn().execute("INSERT INTO case_guidance (case_id, actor, text, at) VALUES (?, ?, ?, ?)", (case_id, actor, text, ts))
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
    return get_case(case_id)


def add_body_mark(case_id: int, actor: str, region: str, finding: str, note: str | None) -> dict:
    """A doctor marks a body area on the patient's figure. The timeline records who, not what (health data)."""
    with _tx():  # read and decide under the write lock, like every other change
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        note = (note or "").strip() or None
        ts = now_iso()
        conn().execute(
            "INSERT INTO case_body_marks (case_id, region, finding, note, actor, at) VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, region, finding, note, actor, ts),
        )
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
        _event(case_id, case["status"], case["status"], actor, "Body area marked", ts, "BODY_MARK")
    return get_case(case_id)


def remove_body_mark(case_id: int, mark_id: int, actor: str) -> dict:
    """Take a mark off the figure. The row stays, with who removed it and when."""
    with _tx():  # two doctors removing the same mark: the second one sees it removed and gets 400, not a second removal
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        mark = _one("SELECT id, removed_at FROM case_body_marks WHERE id = ? AND case_id = ?", (mark_id, case_id))
        if not mark:
            raise NotFound(f"Body mark {mark_id} not found on this case")
        if mark["removed_at"]:
            raise BadRequest("This mark was already removed")
        ts = now_iso()
        conn().execute("UPDATE case_body_marks SET removed_at = ?, removed_by = ? WHERE id = ?", (ts, actor, mark_id))
        conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
        _event(case_id, case["status"], case["status"], actor, "Body area mark removed", ts, "BODY_MARK")
    return get_case(case_id)


def _digits(phone: str | None) -> str:
    """The last 10 digits of a phone number, so '+91 98765-43210' and '9876543210' are the same number."""
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 7 else ""


def case_history(case_id: int) -> list[dict]:
    """Earlier cases from the same caller phone or patient phone (either way round), newest first."""
    case = get_case(case_id, include_events=False)
    phones = {p for p in (_digits(case["caller_phone"]), _digits(case["patient_phone"])) if p}
    if not phones:
        return []
    rows = _all(
        "SELECT id, code, created_at, priority, status, outcome, caller_phone, patient_phone FROM cases "
        "WHERE id != ? AND created_at < ? AND deleted_at IS NULL AND (caller_phone IS NOT NULL OR patient_phone IS NOT NULL) "
        "ORDER BY created_at DESC LIMIT 2000", (case_id, case["created_at"]),
    )
    out = [
        {k: r[k] for k in ("id", "code", "created_at", "priority", "status", "outcome")}
        for r in rows if phones & {_digits(r["caller_phone"]), _digits(r["patient_phone"])}
    ][:50]
    # The areas the doctor marked on each earlier case, for the "diagnosis history" beside the body figure.
    marks: dict[int, list[dict]] = {}
    if out:
        ids = [r["id"] for r in out]
        for m in _all(
            "SELECT id, case_id, region, finding, note, actor, at FROM case_body_marks "
            f"WHERE removed_at IS NULL AND case_id IN ({', '.join('?' * len(ids))}) ORDER BY at, id", tuple(ids),
        ):
            marks.setdefault(m["case_id"], []).append({k: m[k] for k in ("id", "region", "finding", "note", "actor", "at")})
    for r in out:
        r["body_marks"] = marks.get(r["id"], [])
    return out



# ---------------------------------------------------------------- customer-app installs and SOS limits

def registration_key_hash() -> str | None:
    row = _one("SELECT value FROM app_config WHERE key = 'registration_key_hash'")
    return row["value"] if row else None


def create_install(at: str) -> dict:
    """A new customer-app install: a USER_APP account with no password (its hash can never verify) plus its install row."""
    with _tx():
        for _ in range(5):
            username = f"install-{secrets.token_hex(4)}"
            if not _one("SELECT 1 AS x FROM users WHERE LOWER(username) = LOWER(?)", (username,)):
                break
        cur = conn().execute(
            "INSERT INTO users (username, display_name, password_hash, role, created_at) VALUES (?, 'App install', '!', 'USER_APP', ?)",
            (username, at),
        )
        conn().execute("INSERT INTO app_installs (user_id, created_at) VALUES (?, ?)", (cur.lastrowid, at))
    return get_user(cur.lastrowid)


def is_install(user_id: int) -> bool:
    return _one("SELECT 1 AS x FROM app_installs WHERE user_id = ?", (user_id,)) is not None


def touch_install(user_id: int) -> None:
    """Remember when an install was last seen, at most once a minute (this runs on every request it makes)."""
    ts = now_iso()
    row = _one("SELECT last_seen_at FROM app_installs WHERE user_id = ?", (user_id,))
    if row and (row["last_seen_at"] is None or parse_iso(ts) - parse_iso(row["last_seen_at"]) >= timedelta(seconds=60)):
        conn().execute("UPDATE app_installs SET last_seen_at = ? WHERE user_id = ?", (ts, user_id))


def own_cases(actor: str, scope: str = "active", limit: int = 50) -> list[dict]:
    """Cases an install raised, newest first, as the customer screen sees them."""
    clause = f" AND c.status NOT IN ({','.join('?' * len(TERMINAL))})" if scope == "active" else ""
    args = [actor, *([s.value for s in TERMINAL] if scope == "active" else []), limit]
    rows = _all(_CASE_SELECT + " WHERE c.created_by = ? AND c.deleted_at IS NULL" + clause + " ORDER BY c.created_at DESC, c.id DESC LIMIT ?", tuple(args))
    return [customer_view(_decorate(r, [], False)) for r in rows]


def _sos_in_last_hour(install_id: int, now: str) -> int:
    since = (parse_iso(now) - timedelta(hours=1)).isoformat(timespec="milliseconds")
    return _one("SELECT COUNT(*) AS n FROM install_sos WHERE install_id = ? AND at > ?", (install_id, since))["n"]


def app_sos(data: dict, user_id: int, actor: str) -> dict:
    """One SOS from a customer-app install, with the abuse limits applied. An emergency is never dropped:
    - with an open SOS of its own (up to `max_open_sos_per_install`), the new one is attached to it as an additional caller;
    - beyond `max_sos_per_hour_per_install` it is still created or attached, but flagged and an alert is raised.
    Returns {"case": full case, "attached": bool, "flag": alert or None}."""
    ts = now_iso()
    max_open = int(dispatch_setting("max_open_sos_per_install", config.MAX_OPEN_SOS_PER_INSTALL))
    per_hour = int(dispatch_setting("max_sos_per_hour_per_install", config.MAX_SOS_PER_HOUR_PER_INSTALL))
    with _tx():
        open_cases = _all(_CASE_SELECT + f" WHERE c.created_by = ? AND c.status NOT IN ({','.join('?' * len(TERMINAL))}) ORDER BY c.created_at DESC, c.id DESC",
                          (actor, *[t.value for t in TERMINAL]))
        attached = max_open > 0 and len(open_cases) >= max_open
        if attached:
            case_id = open_cases[0]["id"]
            line = _caller_line({"caller_name": data.get("caller_name"), "caller_phone": data.get("caller_phone"), "description": data.get("description", "")})
            _event(case_id, open_cases[0]["status"], open_cases[0]["status"], actor, line + " (second SOS from the same app)", ts, "ADDITIONAL_CALLER")
            conn().execute("UPDATE cases SET updated_at = ? WHERE id = ?", (ts, case_id))
        else:
            case_id = create_case(data, actor)["id"]
        conn().execute("INSERT INTO install_sos (install_id, at, case_id, attached) VALUES (?, ?, ?, ?)", (user_id, ts, case_id, int(attached)))
        conn().execute("UPDATE app_installs SET sos_count = sos_count + 1 WHERE user_id = ?", (user_id,))
        flag = None
        n = _sos_in_last_hour(user_id, ts)
        if per_hour > 0 and n > per_hour:
            note = f"Flagged: this app install has sent {n} SOS in the last hour (limit {per_hour})"
            case = get_case(case_id, include_events=False)
            _event(case_id, case["status"], case["status"], actor, note, ts, "SOS_RATE_EXCEEDED")
            setting = alert_setting("SOS_RATE_EXCEEDED")
            if setting and setting["enabled"] and setting["roles"]:
                flag = create_alert("SOS_RATE_EXCEEDED", case_id, n, "WARNING", f"{case['code']}: {note}", setting["roles"], ts)
    return {"case": get_case(case_id), "attached": attached, "flag": flag}

# ---------------------------------------------------------------- what the customer app may see



def customer_view(case: dict) -> dict:
    """The only case data the customer app gets: code, status, priority, created time and the assigned bike/ambulance.
    While the case is open the caller also gets the vehicle's crew name, contact number and registration, and its position
    until it arrives (decided 15 Dec 2026, so the caller can call and watch help coming). After the case ends: the code only.
    No caller or patient data, no other cases, no clinical or hospital detail."""
    def vehicle(rid: int | None, kind: str) -> dict | None:
        if not rid:
            return None
        r = _one("SELECT code, lat, lng, crew_name, contact_phone, registration_no FROM responders WHERE id = ?", (rid,))
        if not r:
            return None
        arrived = case["status"] in ("BIKE_ON_SCENE", "AMBULANCE_REQUESTED", "AMBULANCE_ASSIGNED", "AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER") if kind == "BIKE" else case["status"] in ("PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER")
        coming = case["is_active"] and not arrived
        eta = eta_minutes(haversine_km(case["lat"], case["lng"], r["lat"], r["lng"]), kind) if coming else None
        out = {"code": r["code"], "eta_min": eta}
        if case["is_active"]:
            out.update(crew_name=r["crew_name"], contact_phone=r["contact_phone"], registration_no=r["registration_no"])
            out.update(lat=r["lat"] if coming else None, lng=r["lng"] if coming else None)
        return out

    return {
        "id": case["id"], "code": case["code"], "status": case["status"], "priority": case["priority"], "created_at": case["created_at"],
        "bike": vehicle(case.get("bike_id"), "BIKE"), "ambulance": vehicle(case.get("ambulance_id"), "AMBULANCE"),
    }


# ---------------------------------------------------------------- team chat (one append-only thread per case)

CALL_OUTCOMES = ("ANSWERED", "NO_ANSWER", "BUSY", "VOICEMAIL")
_MESSAGE_COLUMNS = "id, case_id, kind, sender_actor, sender_name, sender_role, text, call_with, call_outcome, at"


def chat_messages(case_id: int) -> list[dict]:
    get_case(case_id, include_events=False)  # 404 for an unknown case
    return _all(f"SELECT {_MESSAGE_COLUMNS} FROM case_messages WHERE case_id = ? ORDER BY id", (case_id,))


def _add_message(case_id: int, kind: str, sender: dict, text: str, call_with: str | None = None, call_outcome: str | None = None) -> dict:
    ts = now_iso()
    with _tx():
        cur = conn().execute(
            "INSERT INTO case_messages (case_id, kind, sender_actor, sender_name, sender_role, text, call_with, call_outcome, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, kind, sender["actor"], sender["name"], sender["role"], text, call_with, call_outcome, ts),
        )
        # The sender has obviously seen the thread up to their own message.
        mark_chat_read(case_id, sender["actor"], cur.lastrowid)
    return _one(f"SELECT {_MESSAGE_COLUMNS} FROM case_messages WHERE id = ?", (cur.lastrowid,))


def post_message(case_id: int, sender: dict, text: str) -> dict:
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        text = (text or "").strip()
        if not text:
            raise BadRequest("Write a message")
        return _add_message(case_id, "MESSAGE", sender, text)


def log_call(case_id: int, sender: dict, who: str, outcome: str, note: str | None) -> dict:
    """A call made outside the system, recorded as a note in the thread: who was called, how it went, and a short note."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if not case["is_active"]:
            raise BadRequest("Case is closed")
        who = (who or "").strip()
        if not who:
            raise BadRequest("Say who was called")
        if outcome not in CALL_OUTCOMES:
            raise BadRequest(f"outcome must be one of: {', '.join(CALL_OUTCOMES)}")
        return _add_message(case_id, "CALL", sender, (note or "").strip(), call_with=who, call_outcome=outcome)


def mark_chat_read(case_id: int, reader_actor: str, up_to: int | None = None) -> int:
    """Move this reader's marker forward (never back) to `up_to` (default: the newest message). Returns the marker."""
    if up_to is None:
        row = _one("SELECT MAX(id) AS m FROM case_messages WHERE case_id = ?", (case_id,))
        up_to = (row or {}).get("m") or 0
    conn().execute(
        "INSERT INTO chat_reads (case_id, reader_actor, last_read_id) VALUES (?, ?, ?) "
        "ON CONFLICT(case_id, reader_actor) DO UPDATE SET last_read_id = CASE WHEN excluded.last_read_id > chat_reads.last_read_id THEN excluded.last_read_id ELSE chat_reads.last_read_id END",
        (case_id, reader_actor, up_to),
    )
    return chat_last_read(case_id, reader_actor)


def chat_last_read(case_id: int, reader_actor: str) -> int:
    row = _one("SELECT last_read_id FROM chat_reads WHERE case_id = ? AND reader_actor = ?", (case_id, reader_actor))
    return row["last_read_id"] if row else 0


def chat_unread(reader_actor: str) -> dict[int, int]:
    """Messages from other people that this reader has not seen, per case (cases with none are left out)."""
    rows = _all(
        "SELECT m.case_id AS case_id, COUNT(*) AS n FROM case_messages m "
        "LEFT JOIN chat_reads r ON r.case_id = m.case_id AND r.reader_actor = ? "
        "WHERE m.id > COALESCE(r.last_read_id, 0) AND m.sender_actor != ? GROUP BY m.case_id",
        (reader_actor, reader_actor),
    )
    return {r["case_id"]: r["n"] for r in rows}


# ---------------------------------------------------------------- ambulance crew: shifts and the vehicle check

class Conflict(RuntimeError):
    """The request is valid but the record is not in a state that allows it. `code` tells the app which case it is."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def crew_member(rider_id: int | None, responder_id: int | None) -> dict:
    """The signed-in ambulance crew member, or Conflict: a password sign-in for the vehicle is not a person,
    and a bike rider is not crew."""
    rider = get_rider(rider_id) if rider_id else None
    if not rider or rider["crew_role"] not in crew_rules.CREW_ROLES:
        raise Conflict("NOT_CREW", "Sign in with your phone number as ambulance crew to go on duty")
    if not rider["active"] or rider["responder_id"] != responder_id:
        raise Conflict("NOT_CREW", "You are no longer on this ambulance. Sign in again.")
    return rider


_SHIFT_SELECT = (
    "SELECT s.*, d.name AS crew_name, d.crew_role, r.code AS responder_code FROM crew_shifts s "
    "JOIN riders d ON d.id = s.rider_id JOIN responders r ON r.id = s.responder_id"
)


def _shift_out(s: dict) -> dict:
    check = _one(
        "SELECT id, readiness, problems, submitted_at, template_version FROM vehicle_checklists WHERE shift_id = ? ORDER BY id DESC LIMIT 1",
        (s["id"],),
    )
    if check:
        check["problems"] = json.loads(check["problems"])
    return {**s, "open": s["ended_at"] is None, "checklist": check}


def get_shift(shift_id: int) -> dict:
    s = _one(_SHIFT_SELECT + " WHERE s.id = ?", (shift_id,))
    if not s:
        raise NotFound(f"Shift {shift_id} not found")
    return _shift_out(s)


def open_shift(rider_id: int) -> dict | None:
    s = _one(_SHIFT_SELECT + " WHERE s.rider_id = ? AND s.ended_at IS NULL", (rider_id,))
    return _shift_out(s) if s else None


def list_shifts(responder_id: int | None = None, open_only: bool = False, limit: int = 200) -> list[dict]:
    where = [w for w in ("s.responder_id = ?" if responder_id else "", "s.ended_at IS NULL" if open_only else "") if w]
    sql = _SHIFT_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.id DESC LIMIT ?"
    return [_shift_out(s) for s in _all(sql, ((responder_id,) if responder_id else ()) + (limit,))]


def _close_shift(shift_id: int, actor: str, reason: str, odometer_km: int | None = None, note: str | None = None) -> None:
    conn().execute(
        "UPDATE crew_shifts SET ended_at = ?, ended_by = ?, end_reason = ?, odometer_end_km = ?, end_note = ? WHERE id = ? AND ended_at IS NULL",
        (now_iso(), actor, reason, odometer_km, note, shift_id),
    )


def start_shift(rider: dict, actor: str, odometer_km: int | None) -> tuple[dict, bool]:
    """Opens this person's shift on their ambulance. Pressing Start again returns the open shift (False: nothing new)."""
    with _tx():
        current = _one("SELECT * FROM crew_shifts WHERE rider_id = ? AND ended_at IS NULL", (rider["id"],))
        if current and current["responder_id"] == rider["responder_id"]:
            return get_shift(current["id"]), False
        if current:  # moved to another ambulance since: that shift is over
            _close_shift(current["id"], actor, "MOVED_TO_OTHER_VEHICLE")
        cur = conn().execute(
            "INSERT INTO crew_shifts (rider_id, responder_id, started_at, odometer_start_km) VALUES (?, ?, ?, ?)",
            (rider["id"], rider["responder_id"], now_iso(), odometer_km),
        )
    return get_shift(cur.lastrowid), True


def end_shift(rider: dict, actor: str, odometer_km: int | None, note: str | None = None, lat: float | None = None,
              lng: float | None = None, accuracy_m: float | None = None) -> tuple[dict, dict | None]:
    """Closes this person's shift, with the note they must write (duty.NoteNeeded without one). When nobody of the crew
    is left on duty, the ambulance goes OFFLINE (it cannot take a case nobody will drive) and its shift record ends with
    the same note and the phone's position. Refused while the ambulance is on a case. Returns the shift and the
    responder when its status changed."""
    with _tx():
        current = _one("SELECT * FROM crew_shifts WHERE rider_id = ? AND ended_at IS NULL", (rider["id"],))
        if not current:
            raise Conflict("SHIFT_CLOSED", "You are not on duty")
        r = get_responder(current["responder_id"])
        if r["status"] == "BUSY":
            raise Conflict("ON_TRIP", f"{r['code']} is on case {r['case_code']}. Finish the trip first.")
        note = duty.clean_note(note)
        _close_shift(current["id"], actor, "ENDED_BY_CREW", odometer_km, note)
        others = _one("SELECT COUNT(*) AS n FROM crew_shifts WHERE responder_id = ? AND ended_at IS NULL", (r["id"],))["n"]
        changed = None
        if not others:
            duty.end(r["id"], actor, duty.BY_CREW, note, lat, lng, accuracy_m)
        if not others and r["status"] != "OFFLINE":
            conn().execute("UPDATE responders SET status = 'OFFLINE' WHERE id = ?", (r["id"],))
            changed = get_responder(r["id"])
    return get_shift(current["id"]), changed


def close_shifts_not_held(rider: dict, actor: str) -> list[dict]:
    """After an admin deactivated a crew member or moved them to another vehicle, their open shift ends."""
    current = _one("SELECT * FROM crew_shifts WHERE rider_id = ? AND ended_at IS NULL", (rider["id"],))
    if not current or (rider["active"] and rider["responder_id"] == current["responder_id"]):
        return []
    _close_shift(current["id"], actor, "DEACTIVATED" if not rider["active"] else "MOVED_TO_OTHER_VEHICLE")
    return [get_shift(current["id"])]


def checklist_template(responder_id: int) -> dict:
    return crew_rules.template(get_responder(responder_id)["ambulance_level"])


def submit_checklist(rider: dict, shift_id: int, template_version: int, items: list[dict]) -> dict:
    """Stores the crew's vehicle check and computes whether the ambulance is ready. A NOT_READY check while the
    ambulance is AVAILABLE takes it off the board (OFFLINE): it must not be sent on a case."""
    with _tx():
        shift = _one("SELECT * FROM crew_shifts WHERE id = ?", (shift_id,))
        if not shift or shift["rider_id"] != rider["id"] or shift["ended_at"] or shift["responder_id"] != rider["responder_id"]:
            raise Conflict("SHIFT_CLOSED", "This shift is over. Start a new one.")
        tpl = checklist_template(shift["responder_id"])
        if template_version != tpl["version"]:
            raise Conflict("VERSION_CONFLICT", "The checklist has changed. Load it again.")
        known = {i["key"] for i in tpl["items"]}
        answers = {i["key"]: i for i in items if i["key"] in known}
        missing = crew_rules.missing(tpl, answers)
        if missing:
            raise BadRequest("Answer every required item: " + ", ".join(missing))
        readiness, problems = crew_rules.readiness(tpl, answers)
        cur = conn().execute(
            "INSERT INTO vehicle_checklists (shift_id, responder_id, rider_id, template_version, items, readiness, problems, submitted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (shift_id, shift["responder_id"], rider["id"], template_version, json.dumps(list(answers.values())), readiness,
             json.dumps(problems), now_iso()),
        )
        changed = None
        if readiness == crew_rules.NOT_READY:
            r = get_responder(shift["responder_id"])
            if r["status"] == "AVAILABLE":
                conn().execute("UPDATE responders SET status = 'OFFLINE' WHERE id = ?", (r["id"],))
                duty.end(r["id"], "system", duty.NOT_READY)
                changed = get_responder(r["id"])
    out = get_checklist(cur.lastrowid)
    return {**out, "responder": changed}


def get_checklist(checklist_id: int) -> dict:
    row = _one("SELECT * FROM vehicle_checklists WHERE id = ?", (checklist_id,))
    if not row:
        raise NotFound(f"Checklist {checklist_id} not found")
    return {**row, "items": json.loads(row["items"]), "problems": json.loads(row["problems"])}


def check_crew_may_go_available(rider: dict) -> None:
    """A crew member signed in by phone puts the ambulance on the board only during their shift and after a vehicle
    check that passed. (Password sign-ins for the vehicle, such as the simulator, are not people and are not held.)"""
    shift = open_shift(rider["id"])
    if not shift or shift["responder_id"] != rider["responder_id"]:
        raise Conflict("SHIFT_CLOSED", "Start your shift first")
    check = shift["checklist"]
    if not check:
        raise Conflict("CHECKLIST_INCOMPLETE", "Do the vehicle check first")
    if check["readiness"] == crew_rules.NOT_READY:
        raise Conflict("VEHICLE_NOT_READY", "The vehicle check did not pass: " + ", ".join(check["problems"]))


# ---------------------------------------------------------------- ambulance tracking
#
# Decided 23 Dec 2026: from accepting a case until the hospital takes the patient over, an ambulance must stay visible on
# the dashboard, because every vehicle is tracked through its position. Its app reports at once when the crew turn
# location off (POST /responders/{id}/location-status), and the escalation pass notices an ambulance that went quiet.
TRACKED_STATUSES = (S.AMBULANCE_EN_ROUTE.value, S.PATIENT_PICKED_UP.value, S.AT_HOSPITAL.value)
LOCATION_SILENCE_SEC = 120


def is_tracked(case: dict) -> bool:
    """Must this case's ambulance be visible right now?"""
    return bool(case.get("ambulance_id")) and case["status"] in TRACKED_STATUSES


def tracked_case_of(responder_id: int) -> dict | None:
    """The case this ambulance must be visible for right now, or None."""
    r = get_responder(responder_id)
    if r["type"] != "AMBULANCE" or not r["current_case_id"]:
        return None
    case = get_case(r["current_case_id"], include_events=False)
    return case if case["ambulance_id"] == responder_id and is_tracked(case) else None


def tracked_since(case_id: int) -> str | None:
    """When the ambulance accepted the case (the last time, if it was reassigned): silence is counted from then at most."""
    row = _one("SELECT MAX(at) AS at FROM case_events WHERE case_id = ? AND to_status = ?", (case_id, S.AMBULANCE_EN_ROUTE.value))
    return row["at"] if row else None


def crew_on(responder_id: int) -> str:
    """Who is on duty in this ambulance, for an alert: "Ravi Kumar (driver), Asha (paramedic)", or "" when unknown."""
    rows = _all(
        "SELECT d.name, d.crew_role FROM crew_shifts s JOIN riders d ON d.id = s.rider_id "
        "WHERE s.responder_id = ? AND s.ended_at IS NULL ORDER BY d.crew_role, d.name",
        (responder_id,),
    )
    return ", ".join(f"{r['name']} ({r['crew_role'].lower()})" for r in rows)


def alerts_of(alert_type: str, case_id: int) -> list[dict]:
    """Every alert of this type on this case, open or resolved, oldest first."""
    return [_alert(r) for r in _all(_ALERT_SELECT + " WHERE al.alert_type = ? AND al.case_id = ? ORDER BY al.id", (alert_type, case_id))]


def note_location(case: dict, actor: str, note: str) -> None:
    """Puts a line about the ambulance's location in the case's history."""
    with _tx():
        _event(case["id"], case["status"], case["status"], actor, note, now_iso(), "LOCATION")
