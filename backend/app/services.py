"""Business operations behind every API call. Each change to a case goes through _move()."""

import json
import sqlite3
from functools import lru_cache
from datetime import datetime, timedelta, timezone

from . import config
from .db import conn, now_iso, parse_iso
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


class NotFound(LookupError):
    pass


class Unavailable(RuntimeError):
    """No responder / hospital can take the job right now."""


class BadRequest(ValueError):
    pass


# ---------------------------------------------------------------- reads

def _one(sql: str, args: tuple = ()) -> dict | None:
    row = conn().execute(sql, args).fetchone()
    return dict(row) if row else None


def _all(sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def load_rules() -> dict:
    """The editable rules, read from the database: SLA targets per priority and the dispatch settings."""
    return {
        "sla": {
            r["priority"]: {"assign_min": r["assign_min"], "on_scene_min": r["on_scene_min"]}
            for r in _all("SELECT * FROM sla_rules")
        },
        "dispatch": {r["key"]: r["value"] for r in _all("SELECT key, value FROM settings")},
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
            "SELECT area_id, SUM(status='AVAILABLE') AS available, COUNT(*) AS total "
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


def list_hospitals(include_inactive: bool = False) -> list[dict]:
    where = "" if include_inactive else " WHERE h.active = 1"
    return _with_specialties(_all(_HOSPITAL_SELECT + where + " ORDER BY h.name"))


def get_hospital(hospital_id: int) -> dict:
    h = _one(_HOSPITAL_SELECT + " WHERE h.id = ?", (hospital_id,))
    if not h:
        raise NotFound(f"Hospital {hospital_id} not found")
    return _with_specialties([h])[0]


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


def get_responder(responder_id: int) -> dict:
    r = _one(_RESPONDER_SELECT + " WHERE r.id = ?", (responder_id,))
    if not r:
        raise NotFound(f"Responder {responder_id} not found")
    return _enrich_responder(r)


_CASE_SELECT = (
    "SELECT c.*, a.name AS area, w.name AS ward, w.number AS ward_number, "
    "b.code AS bike_code, m.code AS ambulance_code, h.name AS hospital_name "
    "FROM cases c LEFT JOIN areas a ON a.id = c.area_id LEFT JOIN wards w ON w.id = c.ward_id "
    "LEFT JOIN responders b ON b.id = c.bike_id LEFT JOIN responders m ON m.id = c.ambulance_id "
    "LEFT JOIN hospitals h ON h.id = c.hospital_id"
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


def _decorate(case: dict, events: list[dict], include_events: bool, rules: dict | None = None) -> dict:
    status = Status(case["status"])
    case["bucket"] = bucket_of(status)
    case["is_active"] = status not in TERMINAL
    case["needs_dispatcher"] = status in NEEDS_DISPATCHER
    case["sla"] = _sla(case, events, rules or load_rules())
    if include_events:
        case["events"] = events
    return case


def get_case(case_id: int, include_events: bool = True) -> dict:
    case = _one(_CASE_SELECT + " WHERE c.id = ?", (case_id,))
    if not case:
        raise NotFound(f"Case {case_id} not found")
    events = _all("SELECT * FROM case_events WHERE case_id = ? ORDER BY at, id", (case_id,))
    return _decorate(case, events, include_events)


def list_cases(scope: str = "active", limit: int = 200, hospital_id: int | None = None) -> list[dict]:
    where: list[str] = []
    args: list = []
    if scope == "active":
        where.append(f"c.status NOT IN ({','.join('?' * len(TERMINAL))})")
        args += [s.value for s in TERMINAL]
    if hospital_id is not None:  # a hospital device only sees cases routed to it
        where.append("c.hospital_id = ?")
        args.append(hospital_id)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    rows = _all(_CASE_SELECT + clause + " ORDER BY c.created_at DESC LIMIT ?", (*args, limit))
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    events: dict[int, list[dict]] = {i: [] for i in ids}
    for e in _all(
        f"SELECT * FROM case_events WHERE case_id IN ({','.join('?' * len(ids))}) ORDER BY at, id", tuple(ids)
    ):
        events[e["case_id"]].append(e)
    rules = load_rules()  # once per list, not once per case
    return [_decorate(r, events[r["id"]], include_events=False, rules=rules) for r in rows]


def candidates(case_id: int, responder_type: str, limit: int = 5, skip_tried: bool = False) -> list[dict]:
    """Available responders of a type, nearest (by estimated ETA) first. Responders that already failed to accept
    this case are marked `already_tried` and listed after the others (or left out with skip_tried)."""
    if responder_type not in config.SPEED_KMH:
        raise BadRequest("type must be BIKE or AMBULANCE")
    case = get_case(case_id, include_events=False)
    tried = tried_reasons(case_id)
    out = []
    for r in list_responders():
        if r["type"] != responder_type or r["status"] != "AVAILABLE":
            continue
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
    return out[:limit]


def nearest_hospital(lat: float, lng: float) -> dict:
    hospitals = [h for h in list_hospitals() if h["beds_available"] > 0]  # active hospitals only
    if not hospitals:
        raise Unavailable("No hospital currently has a free bed")
    return min(hospitals, key=lambda h: haversine_km(lat, lng, h["lat"], h["lng"]))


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


def _event(case_id: int, from_s: str | None, to_s: str, actor: str, note: str | None, at: str) -> None:
    conn().execute(
        "INSERT INTO case_events (case_id, at, from_status, to_status, actor, note) VALUES (?, ?, ?, ?, ?, ?)",
        (case_id, at, from_s, to_s, actor, note),
    )


def _release(responder_id: int | None) -> None:
    if responder_id:
        conn().execute(
            "UPDATE responders SET status = 'AVAILABLE', current_case_id = NULL WHERE id = ?", (responder_id,)
        )


def _move(case: dict, target: Status, actor: str, note: str | None = None, **fields) -> None:
    """Validate and apply one status transition plus its side effects. Caller manages the transaction."""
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
            "UPDATE hospitals SET beds_available = MAX(beds_available - 1, 0) WHERE id = ?", (case["hospital_id"],)
        )
    cols = ", ".join(f"{k} = ?" for k in sets)
    conn().execute(f"UPDATE cases SET {cols} WHERE id = ?", (*sets.values(), case["id"]))
    _event(case["id"], current.value, target.value, actor, note, ts)


class _tx:
    def __enter__(self):
        conn().execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, *_):
        conn().execute("ROLLBACK" if exc_type else "COMMIT")


def create_case(data: dict, actor: str) -> dict:
    ts = now_iso()
    priority = data.get("priority")
    area_id, ward_id = locate(data["lat"], data["lng"])
    with _tx():
        cur = conn().execute(
            "INSERT INTO cases (code, status, priority, source, caller_name, caller_phone, description, lat, lng, "
            "area_id, ward_id, created_at, updated_at) VALUES ('pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                S.NEW.value,
                priority or Priority.NORMAL.value,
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
            ),
        )
        case_id = cur.lastrowid
        code = f"EMT-{datetime.now(timezone.utc):%y%m%d}-{case_id:04d}"
        conn().execute("UPDATE cases SET code = ? WHERE id = ?", (code, case_id))
        _event(case_id, None, S.NEW.value, actor, f"SOS via {data.get('source', 'APP')}", ts)
    return get_case(case_id)


def triage(case_id: int, priority: Priority, actor: str, note: str | None = None) -> dict:
    case = get_case(case_id, include_events=False)
    with _tx():
        if case["status"] == S.NEW.value:
            _move(case, S.TRIAGED, actor, note or f"Priority {priority.value}", priority=priority.value)
        elif case["is_active"]:  # re-prioritise without changing status
            conn().execute("UPDATE cases SET priority = ?, updated_at = ? WHERE id = ?", (priority.value, now_iso(), case_id))
            _event(case_id, case["status"], case["status"], actor, f"Priority changed to {priority.value}", now_iso())
        else:
            raise BadRequest("Case is closed")
    return get_case(case_id)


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
    case = get_case(case_id, include_events=False)
    if case["status"] == S.NEW.value:
        raise BadRequest("Set a priority (triage) before assigning")
    bike = _pick_responder(case_id, "BIKE", responder_id)
    with _tx():
        _move(case, S.BIKE_ASSIGNED, actor, note or f"Assigned {bike['code']}", bike_id=bike["id"])
        conn().execute("UPDATE responders SET status = 'BUSY', current_case_id = ? WHERE id = ?", (case_id, bike["id"]))
    return get_case(case_id)


def request_ambulance(case_id: int, actor: str, note: str | None = None) -> dict:
    case = get_case(case_id, include_events=False)
    with _tx():
        _move(case, S.AMBULANCE_REQUESTED, actor, note or "Ambulance needed")
    return get_case(case_id)


def assign_ambulance(case_id: int, responder_id: int | None, hospital_id: int | None, actor: str, note: str | None = None) -> dict:
    case = get_case(case_id, include_events=False)
    if case["status"] == S.TRIAGED.value:  # critical: straight to ambulance
        request_ambulance(case_id, actor, "Direct ambulance dispatch")
        case = get_case(case_id, include_events=False)
    amb = _pick_responder(case_id, "AMBULANCE", responder_id)
    if hospital_id is not None:
        require_active_hospital(hospital_id)
    if hospital_id is None and case["hospital_id"] is None:
        hospital_id = nearest_hospital(case["lat"], case["lng"])["id"]
    extra = {"hospital_id": hospital_id} if hospital_id else {}
    with _tx():
        _move(case, S.AMBULANCE_ASSIGNED, actor, note or f"Assigned {amb['code']}", ambulance_id=amb["id"], **extra)
        conn().execute("UPDATE responders SET status = 'BUSY', current_case_id = ? WHERE id = ?", (case_id, amb["id"]))
    return get_case(case_id)


def assign_hospital(case_id: int, hospital_id: int, actor: str) -> dict:
    case = get_case(case_id, include_events=False)
    if not case["is_active"]:
        raise BadRequest("Case is closed")
    h = require_active_hospital(hospital_id)
    with _tx():
        conn().execute("UPDATE cases SET hospital_id = ?, updated_at = ? WHERE id = ?", (hospital_id, now_iso(), case_id))
        _event(case_id, case["status"], case["status"], actor, f"Hospital set to {h['name']} (pre-alert sent)", now_iso())
    return get_case(case_id)


# Assignment states need a responder, so they go through assign_* instead.
_GENERIC_FORBIDDEN = {S.BIKE_ASSIGNED, S.AMBULANCE_ASSIGNED, S.TRIAGED}


def transition(case_id: int, target: Status, actor: str, note: str | None = None) -> dict:
    case = get_case(case_id, include_events=False)
    if target in _GENERIC_FORBIDDEN and not (target == S.TRIAGED and case["status"] == S.BIKE_ASSIGNED.value):
        raise BadRequest(f"Use the dedicated endpoint to move a case to {target.value}")
    if target == S.PATIENT_PICKED_UP and not case["hospital_id"]:
        raise BadRequest("Choose a destination hospital before pickup")
    with _tx():
        status = Status(case["status"])
        if status in _WITHDRAW and target == _WITHDRAW[status][0]:
            # Going back from an assigned state means this responder is not taking the case: remember it. A responder's own
            # app declining is DECLINED; anyone else moving it back (a dispatcher override) is NO_ANSWER.
            _record_tried(case, "DECLINED" if actor.startswith(("bike:", "ambulance:")) else "NO_ANSWER")
        _move(case, target, actor, note)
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
        return assign_bike(case_id, None, actor, "Reassigned after no answer") if role == "BIKE" else assign_ambulance(case_id, None, None, actor, "Reassigned after no answer")
    except Unavailable:
        return get_case(case_id)


def update_location(responder_id: int, lat: float, lng: float) -> dict:
    if not get_responder(responder_id)["active"]:
        raise BadRequest("This responder is deactivated")
    conn().execute("UPDATE responders SET lat = ?, lng = ?, last_seen = ? WHERE id = ?", (lat, lng, now_iso(), responder_id))
    return get_responder(responder_id)


def set_responder_status(responder_id: int, status: str) -> dict:
    r = get_responder(responder_id)
    if not r["active"]:
        raise BadRequest(f"{r['code']} is deactivated")
    if status not in ("AVAILABLE", "OFFLINE"):
        raise BadRequest("status must be AVAILABLE or OFFLINE")
    if r["status"] == "BUSY":
        raise BadRequest(f"{r['code']} is on case {r['case_code']}")
    conn().execute("UPDATE responders SET status = ? WHERE id = ?", (status, responder_id))
    return get_responder(responder_id)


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
            "INSERT OR REPLACE INTO case_tried_responders (case_id, responder_id, reason, at) VALUES (?, ?, ?, ?)",
            (case["id"], case[column], reason, at or now_iso()),
        )


def dispatch_setting(key: str, default: float) -> float:
    row = _one("SELECT value FROM settings WHERE key = ?", (key,))
    return float(row["value"]) if row else default


def assigned_since(case_id: int, status: str) -> str | None:
    """When the case last entered an assigned state (the start of the accept timer)."""
    row = _one("SELECT MAX(at) AS at FROM case_events WHERE case_id = ? AND to_status = ?", (case_id, status))
    return row["at"] if row and row["at"] else None


def expire_assignment(case_id: int, actor: str, at: str) -> dict | None:
    """The assigned responder did not accept in time: remember them as tried, withdraw the assignment (the case goes
    back to TRIAGED / AMBULANCE_REQUESTED, the responder is released) and log it as `actor`. Does nothing, and returns
    None, if the case has already moved on, so running the escalation loop twice cannot withdraw twice."""
    with _tx():
        case = get_case(case_id, include_events=False)
        if case["status"] == S.BIKE_ASSIGNED.value:
            responder_id, target, role = case["bike_id"], S.TRIAGED, "BIKE"
        elif case["status"] == S.AMBULANCE_ASSIGNED.value:
            responder_id, target, role = case["ambulance_id"], S.AMBULANCE_REQUESTED, "AMBULANCE"
        else:
            return None
        code = get_responder(responder_id)["code"]
        conn().execute(
            "INSERT OR REPLACE INTO case_tried_responders (case_id, responder_id, reason, at) VALUES (?, ?, 'TIMED_OUT', ?)",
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


def create_alert(alert_type: str, case_id: int | None, stage: int, severity: str, message: str, roles: list[str], at: str) -> dict | None:
    """Insert an alert unless one with the same (type, case, stage) already exists, open or resolved. Returns the new
    alert, or None when it was a duplicate: this is what makes the loop safe to run again and again."""
    cur = conn().execute(
        "INSERT OR IGNORE INTO alerts (alert_type, case_id, stage, severity, message, roles, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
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
    a = get_alert(alert_id)
    if a["acknowledged_at"]:
        return a, False
    conn().execute("UPDATE alerts SET acknowledged_by = ?, acknowledged_at = ? WHERE id = ?", (actor, now_iso(), alert_id))
    return get_alert(alert_id), True


# ---------------------------------------------------------------- users and the login log

_USER_SELECT = (
    "SELECT u.*, r.code AS responder_code, r.type AS responder_type FROM users u "
    "LEFT JOIN responders r ON r.id = u.responder_id"
)


def get_user(user_id: int) -> dict | None:
    return _one(_USER_SELECT + " WHERE u.id = ?", (user_id,))


def find_user(username: str) -> dict | None:
    return _one(_USER_SELECT + " WHERE u.username = ?", (username,))  # column is COLLATE NOCASE


def create_user(
    username: str, display_name: str, password_hash: str, role: str,
    responder_id: int | None = None, hospital_id: int | None = None,
) -> dict:
    """Insert a user. Refuses a duplicate username (case-insensitive) and a link to a record that doesn't exist."""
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


def set_password(user_id: int, password_hash: str, must_change: bool) -> None:
    """Replace a user's password hash. Clears any lockout; `must_change` forces a new password at next use."""
    conn().execute(
        "UPDATE users SET password_hash = ?, must_change_password = ?, password_changed_at = ?, "
        "failed_attempts = 0, locked_until = NULL WHERE id = ?",
        (password_hash, int(must_change), now_iso(), user_id),
    )


def record_auth_event(username: str, user_id: int | None, success: bool, reason: str, ip: str | None) -> None:
    conn().execute(
        "INSERT INTO auth_events (at, username, user_id, success, reason, ip) VALUES (?, ?, ?, ?, ?, ?)",
        (now_iso(), username[:80], user_id, int(success), reason, ip),
    )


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


# ---------------------------------------------------------------- stats

def stats() -> dict:
    active = list_cases("active", limit=1000)
    today = datetime.now(timezone.utc).date().isoformat()
    closed_today = _all("SELECT * FROM cases WHERE closed_at >= ? ", (today,))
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
    responders = list_responders()  # active fleet only
    areas = list_areas()
    return {
        "active": len(active),
        "buckets": {name: sum(1 for c in active if c["bucket"] == name) for name in BUCKETS},
        "needs_dispatcher": sum(1 for c in active if c["needs_dispatcher"]),
        "sla_breaches_active": sum(1 for c in active if c["sla"]["assign_breached"] or c["sla"]["on_scene_breached"]),
        "closed_today": len(closed_today),
        "avg_on_scene_min_today": round(sum(on_scene_times) / len(on_scene_times), 1) if on_scene_times else None,
        "bikes": {s: sum(1 for r in responders if r["type"] == "BIKE" and r["status"] == s) for s in ("AVAILABLE", "BUSY", "OFFLINE")},
        "ambulances": {s: sum(1 for r in responders if r["type"] == "AMBULANCE" and r["status"] == s) for s in ("AVAILABLE", "BUSY", "OFFLINE")},
        "coverage_gaps": [a["name"] for a in areas if a["coverage_gap"]],
        "sla_targets": load_rules()["sla"],  # per priority: {"CRITICAL": {"assign_min", "on_scene_min"}, ...}
    }
