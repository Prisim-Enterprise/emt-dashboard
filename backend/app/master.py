"""Master data, rules, alert settings and user administration: the admin side of the system.

Every write here runs inside one transaction together with its `config_audit` row (who, what, before, after), so a
change can never happen without a record. Nothing is hard-deleted: master data is deactivated, and old cases keep
showing the hospital / responder that served them.

SQL lives here and in db.py / services.py, so the later move to PostgreSQL replaces one layer.
"""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from . import config, crew, duty
from . import customer
from .db import ALERT_DEFAULTS, now_iso
from .geo import BoundaryError, validate_boundary
from .permissions import DEVICE_ROLES, EDITABLE, EDITABLE_KEYS, EDITABLE_ROLES, PERMISSIONS, Role, granted_to
from .services import forget_role_overrides
from .services import (
    BadRequest,
    NotFound,
    Unavailable,
    _all,
    _one,
    _tx,
    conn,
    create_user,
    get_responder,
    get_rider,
    min_bikes_per_area,
    normalize_phone,
    set_password,
)

STAFF_ROLES = [r for r in Role if r not in DEVICE_ROLES]
PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()\-]{4,19}$")
USERNAME_RE = re.compile(config.USERNAME_PATTERN)

# Keys that must never reach the audit log, wherever they appear.
_SECRET_KEYS = {"password", "password_hash", "temporary_password", "new_password", "current_password", "token"}


# ---------------------------------------------------------------- audit

# Identity numbers: the log shows that they changed and the last four characters, never the whole number.
_MASKED_KEYS = {"id_number", "licence_no"}


def _mask(value):
    return value if not value else "••••" + str(value)[-4:]


def _scrub(value):
    if isinstance(value, dict):
        return {k: _mask(v) if k in _MASKED_KEYS else _scrub(v) for k, v in value.items() if k not in _SECRET_KEYS}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def audit(actor: str, entity: str, entity_id, action: str, before: dict | None, after: dict | None) -> None:
    """Write one config_audit row. Call inside the same transaction as the change."""
    conn().execute(
        "INSERT INTO config_audit (at, actor, entity, entity_id, action, before, after) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            now_iso(), actor, entity, None if entity_id is None else str(entity_id), action,
            None if before is None else json.dumps(_scrub(before), default=str),
            None if after is None else json.dumps(_scrub(after), default=str),
        ),
    )


def _next_day(day: str) -> str:
    from datetime import date, timedelta

    try:
        return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    except ValueError as e:
        raise BadRequest("Dates must look like 2026-12-31") from e


def list_audit(
    entity: str | None = None, entity_id: str | None = None, limit: int = 200,
    actor: str | None = None, since: str | None = None, until: str | None = None,
) -> list[dict]:
    """Newest first. `actor` matches part of the actor name; `since` / `until` are ISO dates or times (UTC);
    a bare `until` date includes that whole day."""
    where, args = [], []
    if entity:
        where.append("entity = ?")
        args.append(entity)
    if entity_id:
        where.append("entity_id = ?")
        args.append(entity_id)
    if actor:
        where.append("LOWER(actor) LIKE LOWER(?) ESCAPE '\\'")
        args.append("%" + actor.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if since:
        where.append("at >= ?")
        args.append(since)
    if until:
        where.append("at < ?" if len(until) == 10 else "at <= ?")
        args.append(_next_day(until) if len(until) == 10 else until)
    rows = _all(
        "SELECT * FROM config_audit" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY id DESC LIMIT ?",
        (*args, limit),
    )
    for r in rows:
        for k in ("before", "after"):
            r[k] = json.loads(r[k]) if r[k] else None
    return rows


# ---------------------------------------------------------------- generic engine for simple master-data tables

def _noop(*_a, **_k):
    return None


@dataclass
class Spec:
    entity: str                       # name used in the audit log and the live "config" message
    table: str
    label: str                        # for error messages
    cols: tuple[str, ...]             # columns an admin may set
    prepare: Callable[[dict, dict | None], dict] = lambda values, current: values  # validate + normalise
    can_deactivate: Callable[[dict], list[str]] = lambda row: []   # raise to block; returns warnings
    can_activate: Callable[[dict], None] = _noop                   # raise if a parent is inactive
    after_write: Callable[[int, dict], None] = _noop               # e.g. specialties of a hospital
    extra: Callable[[dict], dict] = lambda row: row                # add joined data to the snapshot
    initial: dict = field(default_factory=dict)                    # column defaults on create


def _snapshot(spec: Spec, row_id: int) -> dict | None:
    row = _one(f"SELECT * FROM {spec.table} WHERE id = ?", (row_id,))
    if not row:
        return None
    if "boundary" in row and row["boundary"]:
        row["boundary"] = json.loads(row["boundary"])
    return spec.extra(row)


def _unique_message(spec: Spec, e: sqlite3.IntegrityError) -> str:
    text = str(e)
    if "UNIQUE" in text:
        column = text.rsplit(".", 1)[-1].strip()
        return f"A {spec.label} with that {column.replace('_', ' ')} already exists"
    if "FOREIGN KEY" in text:
        return f"{spec.label.capitalize()} refers to something that does not exist"
    return f"Rejected by the database: {text}"


def _get(spec: Spec, row_id: int) -> dict:
    row = _snapshot(spec, row_id)
    if row is None:
        raise NotFound(f"{spec.label.capitalize()} {row_id} not found")
    return row


def create(spec: Spec, values: dict, actor: str) -> tuple[dict, list[str]]:
    try:
        with _tx():
            values = spec.prepare({**spec.initial, **values}, None)  # checks (active parents, ...) under the lock
            cols = [c for c in spec.cols if c in values]
            cur = conn().execute(
                f"INSERT INTO {spec.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [values[c] for c in cols],
            )
            spec.after_write(cur.lastrowid, values)
            after = _snapshot(spec, cur.lastrowid)
            audit(actor, spec.entity, cur.lastrowid, "create", None, after)
    except sqlite3.IntegrityError as e:
        raise BadRequest(_unique_message(spec, e)) from e
    return after, []


def update(spec: Spec, row_id: int, changes: dict, actor: str) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    try:
        with _tx():
            current = _get(spec, row_id)
            raw = _one(f"SELECT * FROM {spec.table} WHERE id = ?", (row_id,))
            merged = spec.prepare({**raw, **changes}, raw)
            cols = [c for c in spec.cols if c in changes or (c in merged and merged[c] != raw.get(c))]
            if cols:
                conn().execute(
                    f"UPDATE {spec.table} SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
                    [merged[c] for c in cols] + [row_id],
                )
            spec.after_write(row_id, {**merged, **{k: v for k, v in changes.items() if k not in merged}})
            after = _snapshot(spec, row_id)
            if after != current:
                audit(actor, spec.entity, row_id, "update", current, after)
            warnings = _update_warnings(spec, raw, merged)
    except sqlite3.IntegrityError as e:
        raise BadRequest(_unique_message(spec, e)) from e
    return after, warnings


def set_active(spec: Spec, row_id: int, active: bool, actor: str) -> tuple[dict, list[str]]:
    with _tx():
        current = _get(spec, row_id)
        if bool(current["active"]) == active:
            return current, []
        raw = _one(f"SELECT * FROM {spec.table} WHERE id = ?", (row_id,))
        warnings: list[str] = []
        if active:
            spec.can_activate(raw)
        else:
            warnings = spec.can_deactivate(raw)
        conn().execute(f"UPDATE {spec.table} SET active = ? WHERE id = ?", (int(active), row_id))
        if spec is RESPONDER and not active:
            conn().execute("UPDATE responders SET status = 'OFFLINE' WHERE id = ?", (row_id,))
            duty.end(row_id, actor, duty.DEACTIVATED)
        after = _snapshot(spec, row_id)
        audit(actor, spec.entity, row_id, "activate" if active else "deactivate", current, after)
        if spec is RESPONDER and not active:
            warnings = _bike_coverage_warning(raw["area_id"]) if raw["type"] == "BIKE" else []
    return after, warnings


def _update_warnings(spec: Spec, before: dict, after: dict) -> list[str]:
    if spec is RESPONDER and before["type"] == "BIKE" and before["area_id"] != after["area_id"]:
        return _bike_coverage_warning(before["area_id"])  # the bike left this area
    return []


def _bike_coverage_warning(area_id: int) -> list[str]:
    """A warning (never a block) when an area has fewer active bikes than the configured minimum."""
    minimum = min_bikes_per_area()
    area = _one("SELECT name FROM areas WHERE id = ?", (area_id,))
    n = conn().execute(
        "SELECT COUNT(*) FROM responders WHERE type = 'BIKE' AND active = 1 AND area_id = ?", (area_id,)
    ).fetchone()[0]
    if n < minimum:
        return [f"{area['name']} now has {n} active bike{'s' if n != 1 else ''}, below the minimum of {minimum}"]
    return []


# ---------------------------------------------------------------- shared validation helpers

def _need(table: str, row_id, label: str, must_be_active: bool = True) -> dict:
    row = _one(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    if not row:
        raise NotFound(f"{label.capitalize()} {row_id} not found")
    if must_be_active and not row["active"]:
        raise BadRequest(f"{label.capitalize()} '{row.get('name') or row_id}' is deactivated")
    return row


def _phone(value):
    if value in (None, ""):
        return None
    if not PHONE_RE.match(value):
        raise BadRequest("Phone numbers use digits, spaces, '-', '(' ')' and an optional leading '+' (5 to 20 characters)")
    return value


def _count(sql: str, *args) -> int:
    return conn().execute(sql, args).fetchone()[0]


# ---------------------------------------------------------------- hierarchy: divisions -> areas -> wards

def _division_deactivate(row: dict) -> list[str]:
    n = _count("SELECT COUNT(*) FROM areas WHERE division_id = ? AND active = 1", row["id"])
    if n:
        raise BadRequest(f"Division '{row['name']}' still has {n} active area{'s' if n != 1 else ''}; deactivate or move them first")
    return []


DIVISION = Spec("division", "divisions", "division", ("name",), can_deactivate=_division_deactivate)


def _area_prepare(v: dict, current: dict | None) -> dict:
    _need("divisions", v["division_id"], "division")
    return v


def _area_deactivate(row: dict) -> list[str]:
    for table, noun in (("wards", "ward"), ("hospitals", "hospital"), ("responders", "responder")):
        n = _count(f"SELECT COUNT(*) FROM {table} WHERE area_id = ? AND active = 1", row["id"])
        if n:
            raise BadRequest(f"Area '{row['name']}' still has {n} active {noun}{'s' if n != 1 else ''}; deactivate or move them first")
    return []


AREA = Spec(
    "area", "areas", "area", ("name", "division_id", "lat", "lng"), prepare=_area_prepare,
    can_deactivate=_area_deactivate, can_activate=lambda r: _need("divisions", r["division_id"], "division"),
)


def _ward_prepare(v: dict, current: dict | None) -> dict:
    _need("areas", v["area_id"], "area")
    boundary = v.get("boundary")
    if isinstance(boundary, str):  # already stored text (re-validated when merged with the current row)
        boundary = json.loads(boundary)
    if boundary is not None:
        try:
            boundary = validate_boundary(boundary)
        except BoundaryError as e:
            raise BadRequest(f"Invalid ward boundary: {e}") from e
        v = {**v, "boundary": json.dumps(boundary)}
    return v


WARD = Spec(
    "ward", "wards", "ward", ("area_id", "name", "number", "boundary"), prepare=_ward_prepare,
    can_activate=lambda r: _need("areas", r["area_id"], "area"),
)


# ---------------------------------------------------------------- specialties, hospitals, doctors

SPECIALTY = Spec("specialty", "specialties", "specialty", ("name",))


def _hospital_prepare(v: dict, current: dict | None) -> dict:
    _need("areas", v["area_id"], "area")
    v = {**v, "phone": _phone(v.get("phone"))}
    if v.get("beds_available", 0) < 0:
        raise BadRequest("beds_available cannot be negative")
    if current is None or v.get("beds_available", 0) != current.get("beds_available"):
        v["beds_updated_at"] = now_iso()  # the bed count was just set by a person: its age restarts
    for sid in v.get("specialty_ids") or []:
        _need("specialties", sid, "specialty")
    return v


def _hospital_write_specialties(hospital_id: int, v: dict) -> None:
    ids = v.get("specialty_ids")
    if ids is None:  # not part of this request: leave the hospital's specialties alone
        return
    conn().execute("DELETE FROM hospital_specialties WHERE hospital_id = ?", (hospital_id,))
    for sid in dict.fromkeys(ids):
        conn().execute("INSERT INTO hospital_specialties (hospital_id, specialty_id) VALUES (?, ?)", (hospital_id, sid))


def _hospital_extra(row: dict) -> dict:
    row["specialties"] = [
        r["name"]
        for r in _all(
            "SELECT s.name FROM hospital_specialties hs JOIN specialties s ON s.id = hs.specialty_id "
            "WHERE hs.hospital_id = ? ORDER BY s.name",
            (row["id"],),
        )
    ]
    return row


def _hospital_deactivate(row: dict) -> list[str]:
    n = _count(
        "SELECT COUNT(*) FROM cases WHERE hospital_id = ? AND status NOT IN "
        "('CLOSED', 'CLOSED_NO_TRANSPORT', 'CANCELLED', 'DUPLICATE')",
        row["id"],
    )
    return [f"{n} active case{'s are' if n != 1 else ' is'} still routed to this hospital; reassign {'them' if n != 1 else 'it'}"] if n else []


HOSPITAL = Spec(
    "hospital", "hospitals", "hospital", ("name", "area_id", "lat", "lng", "beds_available", "beds_updated_at", "phone", "partner"),
    prepare=_hospital_prepare, can_deactivate=_hospital_deactivate, after_write=_hospital_write_specialties,
    can_activate=lambda r: _need("areas", r["area_id"], "area"), extra=_hospital_extra,
)


def _doctor_prepare(v: dict, current: dict | None) -> dict:
    _need("hospitals", v["hospital_id"], "hospital")
    _need("specialties", v["specialty_id"], "specialty")
    return {**v, "phone": _phone(v.get("phone"))}


def _doctor_activate(row: dict) -> None:
    _need("hospitals", row["hospital_id"], "hospital")
    _need("specialties", row["specialty_id"], "specialty")


DOCTOR = Spec(
    "doctor", "doctors", "doctor", ("name", "hospital_id", "specialty_id", "phone"),
    prepare=_doctor_prepare, can_activate=_doctor_activate,
)


# ---------------------------------------------------------------- fleet and partner network

def _partner_deactivate(row: dict) -> list[str]:
    n = _count("SELECT COUNT(*) FROM responders WHERE partner_id = ? AND active = 1", row["id"])
    if n:
        raise BadRequest(f"Partner '{row['name']}' still operates {n} active ambulance{'s' if n != 1 else ''}")
    return []


PARTNER = Spec("partner", "ambulance_partners", "ambulance partner", ("name", "contact"), can_deactivate=_partner_deactivate)


def _responder_prepare(v: dict, current: dict | None) -> dict:
    _need("areas", v["area_id"], "area")
    if current is not None and v["type"] != current["type"]:
        raise BadRequest("A responder's type (bike or ambulance) cannot be changed; create a new one instead")
    if v["type"] == "BIKE":
        if v.get("ambulance_level") or v.get("operator", "OWN") != "OWN" or v.get("partner_id"):
            raise BadRequest("Ambulance level, operator and partner apply to ambulances only")
        v = {**v, "ambulance_level": None, "operator": "OWN", "partner_id": None}
    else:
        if v.get("ambulance_level") not in ("BLS", "ALS"):
            raise BadRequest("An ambulance needs ambulance_level BLS or ALS")
        if v.get("operator") == "PARTNER":
            if not v.get("partner_id"):
                raise BadRequest("A partner-operated ambulance needs a partner_id")
            _need("ambulance_partners", v["partner_id"], "ambulance partner")
        else:
            switching = current is not None and current.get("operator") == "PARTNER"
            if v.get("partner_id") and not switching:  # moving a partner ambulance to OWN just clears the partner
                raise BadRequest("Only partner-operated ambulances have a partner_id")
            v = {**v, "operator": "OWN", "partner_id": None}
    reg = (v.get("registration_no") or "").strip().upper() or None
    out = {**v, "registration_no": reg}
    for key in ("crew_name", "contact_phone"):
        if key in out:
            out[key] = (out[key] or "").strip() or None
    # Own fleet, rented, or (ambulances) a partner's: a partner's vehicle is neither ours nor rented by us.
    ownership = out.get("ownership") or "OWNED"
    rented_from = (out.get("rented_from") or "").strip() or None
    if ownership == "RENTED":
        if out.get("operator") == "PARTNER":
            raise BadRequest("A partner's ambulance cannot also be marked as rented")
        if not rented_from:
            raise BadRequest("A rented vehicle needs who it is rented from")
        out = {**out, "ownership": "RENTED", "rented_from": rented_from, "rent_until": out.get("rent_until") or None}
    else:
        out = {**out, "ownership": "OWNED", "rented_from": None, "rent_until": None}
    return out


def _responder_deactivate(row: dict) -> list[str]:
    if row["status"] == "BUSY":
        case = _one("SELECT code FROM cases WHERE id = ?", (row["current_case_id"],))
        raise Unavailable(f"{row['code']} is on case {case['code'] if case else row['current_case_id']} and cannot be deactivated")
    return []


def _responder_activate(row: dict) -> None:
    _need("areas", row["area_id"], "area")
    if row["partner_id"]:
        _need("ambulance_partners", row["partner_id"], "ambulance partner")


RESPONDER = Spec(
    "responder", "responders", "responder",
    ("code", "type", "area_id", "lat", "lng", "status", "last_seen", "registration_no", "ambulance_level", "operator", "partner_id",
     "crew_name", "contact_phone", "ownership", "rented_from", "rent_until"),
    prepare=_responder_prepare, can_deactivate=_responder_deactivate, can_activate=_responder_activate,
)


def create_responder(values: dict, actor: str) -> tuple[dict, list[str]]:
    with _tx():
        area = _need("areas", values["area_id"], "area")
        values = {
            **values,
            "lat": values.get("lat") if values.get("lat") is not None else area["lat"],
            "lng": values.get("lng") if values.get("lng") is not None else area["lng"],
            "status": "OFFLINE",  # a new vehicle is not dispatchable until its crew goes AVAILABLE
            "last_seen": now_iso(),
        }
        row, warnings = create(RESPONDER, values, actor)
    return get_responder(row["id"]), warnings


def update_responder(row_id: int, changes: dict, actor: str) -> tuple[dict, list[str]]:
    row, warnings = update(RESPONDER, row_id, changes, actor)
    return get_responder(row["id"]), warnings


def set_responder_active(row_id: int, active: bool, actor: str) -> tuple[dict, list[str]]:
    row, warnings = set_active(RESPONDER, row_id, active, actor)
    return get_responder(row["id"]), warnings


def _rider_prepare(v: dict, current: dict | None) -> dict:
    """A rider (crew_role RIDER) rides a bike; a DRIVER or PARAMEDIC works on an ambulance."""
    if v["crew_role"] not in crew.ROLES:
        raise BadRequest(f"crew_role must be one of {', '.join(crew.ROLES)}")
    if current is None or v["responder_id"] != current["responder_id"] or v["crew_role"] != current["crew_role"]:
        r = get_responder(v["responder_id"])
        if v["crew_role"] == "RIDER" and r["type"] != "BIKE":
            raise BadRequest(f"{r['code']} is not a bike")
        if v["crew_role"] != "RIDER" and r["type"] != "AMBULANCE":
            raise BadRequest(f"{r['code']} is not an ambulance")
        if not r["active"]:
            raise BadRequest(f"{r['code']} is deactivated")
    return {**v, "phone": normalize_phone(v["phone"]), **_person_details(v)}


_ID_NUMBER = {
    "AADHAAR": (r"[0-9]{4}", "the last 4 digits only"),
    "PAN": (r"[A-Z]{5}[0-9]{4}[A-Z]", "like ABCDE1234F"),
    "VOTER_ID": (r"[A-Z]{3}[0-9]{7}", "like ABC1234567"),
    "PASSPORT": (r"[A-Z][0-9]{7}", "like A1234567"),
}


def _person_details(v: dict) -> dict:
    """ID proof and driving licence, tidied and checked. All may be empty: the person can then be saved but not work."""
    tidy = lambda k: re.sub(r"[ \-/]", "", v.get(k) or "").upper() or None  # noqa: E731
    id_type, id_number, licence, expiry = v.get("id_type") or None, tidy("id_number"), tidy("licence_no"), v.get("licence_expiry") or None
    if (id_type is None) != (id_number is None):
        raise BadRequest("id_number: give both the ID type and its number")
    if id_type:
        pattern, example = _ID_NUMBER[id_type]
        if not re.fullmatch(pattern, id_number):
            raise BadRequest(f"id_number: for this ID, enter {example}")
    if licence and not re.fullmatch(r"[A-Z0-9]{8,20}", licence):
        raise BadRequest("licence_no: enter the driving licence number, for example KA01 20110012345")
    if (licence is None) != (expiry is None):
        raise BadRequest("licence_expiry: give both the licence number and its expiry date")
    return {"id_type": id_type, "id_number": id_number, "licence_no": licence, "licence_expiry": str(expiry) if expiry else None}


RIDER = Spec(
    "rider", "riders", "rider", ("name", "phone", "responder_id", "crew_role", "id_type", "id_number", "licence_no", "licence_expiry"),
    prepare=_rider_prepare, initial={"crew_role": "RIDER"},
)


def _rider_result(result: tuple[dict, list[str]]) -> tuple[dict, list[str]]:
    rider = get_rider(result[0]["id"])
    if rider["active"] and rider["user_id"] is None:
        return rider, [f"{rider['responder_code']} has no active app account, so this rider cannot sign in yet", *_details_warning(rider)]
    return rider, result[1] + _details_warning(rider)


def _details_warning(rider: dict) -> list[str]:
    if not rider["active"] or not rider["missing_details"]:
        return []
    return [f"{rider['name']} cannot check in or go online until these are entered: {', '.join(rider['missing_details'])}"]


def create_rider(values: dict, actor: str) -> tuple[dict, list[str]]:
    return _rider_result(create(RIDER, values, actor))


def update_rider(row_id: int, changes: dict, actor: str) -> tuple[dict, list[str]]:
    return _rider_result(update(RIDER, row_id, changes, actor))


def set_rider_active(row_id: int, active: bool, actor: str) -> tuple[dict, list[str]]:
    return _rider_result(set_active(RIDER, row_id, active, actor))


def list_riders() -> list[dict]:
    return [get_rider(r["id"]) for r in _all("SELECT id FROM riders ORDER BY name, id")]


# ---------------------------------------------------------------- reads for the admin screens

def list_table(table: str, order: str, include_inactive: bool, where: str = "", args: tuple = ()) -> list[dict]:
    clauses = [c for c in (where, "" if include_inactive else "active = 1") if c]
    return _all(f"SELECT * FROM {table}" + (f" WHERE {' AND '.join(clauses)}" if clauses else "") + f" ORDER BY {order}", args)


def list_divisions(include_inactive: bool) -> list[dict]:
    return list_table("divisions", "name", include_inactive)


def list_wards(include_inactive: bool, area_id: int | None = None) -> list[dict]:
    rows = list_table(
        "wards", "number", include_inactive, "area_id = ?" if area_id is not None else "",
        (area_id,) if area_id is not None else (),
    )
    for w in rows:
        w["has_boundary"] = w["boundary"] is not None
        w["boundary"] = json.loads(w["boundary"]) if w["boundary"] else None
    return rows


def list_specialties(include_inactive: bool) -> list[dict]:
    return list_table("specialties", "name", include_inactive)


def list_doctors(include_inactive: bool, hospital_id: int | None = None) -> list[dict]:
    conditions = ["1 = 1"] + ([] if include_inactive else ["d.active = 1"]) + (["d.hospital_id = ?"] if hospital_id is not None else [])
    return _all(
        "SELECT d.*, h.name AS hospital, s.name AS specialty FROM doctors d "
        "JOIN hospitals h ON h.id = d.hospital_id JOIN specialties s ON s.id = d.specialty_id "
        f"WHERE {' AND '.join(conditions)} ORDER BY h.name, d.name",
        (hospital_id,) if hospital_id is not None else (),
    )


def list_partners(include_inactive: bool) -> list[dict]:
    return list_table("ambulance_partners", "name", include_inactive)


# ---------------------------------------------------------------- service prices (customer bookings)

def set_service(option: str, changes: dict, actor: str) -> dict:
    """Change a bookable service's price (whole rupees) and/or pause it. Existing bookings keep their price.
    One transaction with its config_audit row."""
    if option not in config.SERVICE_CATALOG:
        raise NotFound(f"No service {option}")
    price = changes.get("price_inr")
    if price is not None and not 0 < price <= config.MAX_SERVICE_PRICE_INR:
        raise BadRequest(f"The price must be between 1 and {config.MAX_SERVICE_PRICE_INR} rupees")
    before = _one("SELECT * FROM service_prices WHERE option = ?", (option,))
    with _tx():
        if not before:
            conn().execute(
                "INSERT INTO service_prices (option, price_inr, active) VALUES (?, ?, 1)", (option, config.SERVICE_CATALOG[option][1])
            )
            before = _one("SELECT * FROM service_prices WHERE option = ?", (option,))
        new_price = before["price_inr"] if price is None else price
        new_active = before["active"] if changes.get("active") is None else (1 if changes["active"] else 0)
        if (new_price, new_active) != (before["price_inr"], before["active"]):
            conn().execute(
                "UPDATE service_prices SET price_inr = ?, active = ?, updated_at = ? WHERE option = ?",
                (new_price, new_active, now_iso(), option),
            )
        after = _one("SELECT * FROM service_prices WHERE option = ?", (option,))
        if after != before:
            audit(actor, "service", option, "update", before, after)
    return after


# ---------------------------------------------------------------- rules and alert settings

def set_sla_rule(priority: str, assign_min: float, on_scene_min: float, actor: str) -> dict:
    if on_scene_min < assign_min:
        raise BadRequest("The on-scene target cannot be shorter than the assignment target (both count from the SOS)")
    with _tx():
        before = _one("SELECT * FROM sla_rules WHERE priority = ?", (priority,))
        if not before:
            raise NotFound(f"No SLA rule for priority {priority}")
        conn().execute(
            "UPDATE sla_rules SET assign_min = ?, on_scene_min = ? WHERE priority = ?", (assign_min, on_scene_min, priority)
        )
        after = _one("SELECT * FROM sla_rules WHERE priority = ?", (priority,))
        if after != before:
            audit(actor, "sla_rule", priority, "update", before, after)
    return after


def set_priority_rule(emergency_type: str, priority: str, actor: str) -> dict:
    """Which priority a new case of this emergency type starts with. One transaction with its config_audit row."""
    with _tx():
        before = _one("SELECT * FROM priority_rules WHERE emergency_type = ?", (emergency_type,))
        if not before:
            raise NotFound(f"No priority rule for {emergency_type}")
        conn().execute("UPDATE priority_rules SET priority = ? WHERE emergency_type = ?", (priority, emergency_type))
        after = _one("SELECT * FROM priority_rules WHERE emergency_type = ?", (emergency_type,))
        if after != before:
            audit(actor, "priority_rule", emergency_type, "update", before, after)
    return after


def set_dispatch_settings(changes: dict, actor: str) -> dict:
    with _tx():
        current = {r["key"]: r["value"] for r in _all("SELECT key, value FROM settings")}
        starts = [{**current, **changes}.get(f"shift{i}_start_hour") for i in (1, 2, 3)]
        if any(f"shift{i}_start_hour" in changes for i in (1, 2, 3)) and not (None not in starts and 0 <= starts[0] < starts[1] < starts[2] < 24):
            raise BadRequest("Shift starts must be increasing hours between 0 and 24 (shift 1 < shift 2 < shift 3)")
        for key, value in changes.items():
            conn().execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        after = {r["key"]: r["value"] for r in _all("SELECT key, value FROM settings")}
        if after != current:
            audit(actor, "dispatch_settings", None, "update", current, after)
    return after


def list_alert_settings() -> list[dict]:
    return [
        {
            "alert_type": r["alert_type"], "enabled": bool(r["enabled"]), "roles": json.loads(r["roles"]),
            "escalate_after_minutes": r["escalate_after_minutes"], "escalate_to_roles": json.loads(r["escalate_to_roles"]),
        }
        for r in _all("SELECT * FROM alert_settings ORDER BY alert_type")
    ]


def _staff_roles(roles: list[str], what: str) -> list[str]:
    allowed = {r.value for r in STAFF_ROLES}
    unknown = sorted(set(roles) - allowed)
    if unknown:
        raise BadRequest(f"{what} go to staff roles only; not allowed: {', '.join(unknown)}")
    return sorted(set(roles))


def set_alert_setting(
    alert_type: str, enabled: bool, roles: list[str], actor: str,
    escalate_after_minutes: float | None = None, escalate_to_roles: list[str] | None = None,
) -> dict:
    """Edit one alert type. The escalation fields are optional: left out, they keep their stored value."""
    if alert_type not in ALERT_DEFAULTS:
        raise NotFound(f"Unknown alert type '{alert_type}'")
    roles = _staff_roles(roles, "Alerts")
    if enabled and not roles:
        raise BadRequest("An enabled alert needs at least one role to receive it")
    with _tx():
        before = next(a for a in list_alert_settings() if a["alert_type"] == alert_type)
        minutes = before["escalate_after_minutes"] if escalate_after_minutes is None else escalate_after_minutes
        esc_roles = before["escalate_to_roles"] if escalate_to_roles is None else _staff_roles(escalate_to_roles, "Escalations")
        conn().execute(
            "UPDATE alert_settings SET enabled = ?, roles = ?, escalate_after_minutes = ?, escalate_to_roles = ? "
            "WHERE alert_type = ?",
            (int(enabled), json.dumps(roles), minutes, json.dumps(esc_roles), alert_type),
        )
        after = {
            "alert_type": alert_type, "enabled": enabled, "roles": roles,
            "escalate_after_minutes": minutes, "escalate_to_roles": esc_roles,
        }
        if after != before:
            audit(actor, "alert_setting", alert_type, "update", before, after)
    return after


# ---------------------------------------------------------------- user administration

USER_COLUMNS = (
    "id", "username", "display_name", "role", "active", "responder_id", "hospital_id",
    "must_change_password", "created_at", "last_login_at",
)


def public_user(row: dict) -> dict:
    """A user as the admin API shows it: never the hash, never the lockout counters."""
    out = {k: row[k] for k in USER_COLUMNS}
    out["active"] = bool(out["active"])
    out["must_change_password"] = bool(out["must_change_password"])
    return out


def list_users() -> list[dict]:
    # App installs are accounts too, but they have their own page (Admin > App installs), not the staff list.
    return [public_user(r) for r in _all("SELECT * FROM users WHERE id NOT IN (SELECT user_id FROM app_installs) ORDER BY username")]


def _user(user_id: int) -> dict:
    row = _one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not row:
        raise NotFound(f"User {user_id} not found")
    return row


def _other_active_admins(user_id: int) -> int:
    return _count("SELECT COUNT(*) FROM users WHERE role = 'ADMIN' AND active = 1 AND id != ?", user_id)


def create_staff_user(username: str, display_name: str, role: str, password_hash: str, actor: str) -> dict:
    """Admin-created staff account. It starts with a temporary password that must be changed at first login."""
    if Role(role) in DEVICE_ROLES:
        raise BadRequest("Device accounts are linked to a vehicle or hospital: create a vehicle's login on the Fleet page, a hospital's with the command line tool")
    with _tx():
        user = create_user(username, display_name, password_hash, role)  # same duplicate checks as the CLI
        conn().execute("UPDATE users SET must_change_password = 1 WHERE id = ?", (user["id"],))
        after = public_user(_user(user["id"]))
        audit(actor, "user", user["id"], "create", None, after)
    return after


def create_vehicle_login(responder_id: int, password_hash: str, actor: str) -> dict:
    """The app login of a bike or ambulance, made by the dashboard team (apps cannot sign themselves up).

    The username is the vehicle's code. One login per vehicle: an existing one is reset or reactivated on the
    Users page instead. The team keeps the password and hands it to the crew, so it is not forced to change."""
    vehicle = get_responder(responder_id)
    if not vehicle["active"]:
        raise BadRequest(f"{vehicle['code']} is inactive; activate it before giving it an app login")
    existing = _one("SELECT username FROM users WHERE responder_id = ? AND role = 'RESPONDER'", (responder_id,))
    if existing:
        raise BadRequest(
            f"{vehicle['code']} already has an app login ('{existing['username']}'); reset its password or activate it on the Users page"
        )
    noun = "bike" if vehicle["type"] == "BIKE" else "ambulance"
    with _tx():
        user = create_user(vehicle["code"], f"{vehicle['code']} {noun} app", password_hash, Role.RESPONDER.value, responder_id=responder_id)
        after = public_user(_user(user["id"]))
        audit(actor, "user", user["id"], "create", None, after)
    return after


def update_user(user_id: int, changes: dict, actor: str) -> dict:
    with _tx():
        row = _user(user_id)
        before = public_user(row)
        new_role = changes.get("role", row["role"])
        if new_role != row["role"]:
            if Role(row["role"]) in DEVICE_ROLES or Role(new_role) in DEVICE_ROLES:
                raise BadRequest("Roles can be changed between staff roles only; device accounts keep their role")
            if row["role"] == "ADMIN" and row["active"] and _other_active_admins(user_id) == 0:
                raise BadRequest("This is the last active admin; make someone else an admin first")
        conn().execute(
            "UPDATE users SET role = ?, display_name = ? WHERE id = ?",
            (new_role, changes.get("display_name", row["display_name"]), user_id),
        )
        after = public_user(_user(user_id))
        if after != before:
            audit(actor, "user", user_id, "update", before, after)
    return after


def set_user_active(user_id: int, active: bool, acting_user_id: int, actor: str) -> dict:
    with _tx():
        row = _user(user_id)
        before = public_user(row)
        if not active:
            if user_id == acting_user_id:
                raise BadRequest("You cannot deactivate your own account")
            if row["role"] == "ADMIN" and row["active"] and _other_active_admins(user_id) == 0:
                raise BadRequest("This is the last active admin and cannot be deactivated")
        conn().execute("UPDATE users SET active = ? WHERE id = ?", (int(active), user_id))
        after = public_user(_user(user_id))
        if after != before:
            audit(actor, "user", user_id, "activate" if active else "deactivate", before, after)
    return after


PROFILE_FIELDS = (
    "phone", "email", "date_of_birth", "gender", "blood_group", "address", "emergency_contact_name", "emergency_contact_phone",
    "employee_id", "designation", "joined_on", "licence_number", "licence_class", "licence_expires_on",
    "certification", "certification_expires_on", "notes",
)


def _profiled_user(user_id: int) -> dict:
    row = _user(user_id)
    if row["role"] == "USER_APP":
        raise BadRequest("App installs have no staff profile")
    return row


def get_user_profile(user_id: int) -> dict:
    """The account plus its personal and employment details (every field None until an admin fills it in)."""
    user = public_user(_profiled_user(user_id))
    row = _one("SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)) or {}
    vehicle = _one("SELECT code, type, registration_no FROM responders WHERE id = ?", (user["responder_id"],)) if user["responder_id"] else None
    return {"user": user, "vehicle": vehicle, "profile": {k: row.get(k) for k in PROFILE_FIELDS},
            "photo_at": row.get("photo_at"),  # when the person added their photo in the app; None: no photo
            "updated_at": row.get("updated_at"), "updated_by": row.get("updated_by")}


def update_user_profile(user_id: int, changes: dict, actor: str) -> dict:
    """Set the given profile fields (an empty text clears one). The change log keeps which fields changed, not their
    values: phone numbers, addresses and licence numbers stay out of the audit trail."""
    with _tx():
        _profiled_user(user_id)
        before = _one("SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)) or {}
        after = {k: before.get(k) for k in PROFILE_FIELDS}
        for k, v in changes.items():
            after[k] = (v.strip() or None) if isinstance(v, str) else v
        changed = sorted(k for k in PROFILE_FIELDS if after[k] != before.get(k))
        if changed:
            cols = ", ".join(PROFILE_FIELDS)
            marks = ", ".join("?" * len(PROFILE_FIELDS))
            sets = ", ".join(f"{k} = excluded.{k}" for k in (*PROFILE_FIELDS, "updated_at", "updated_by"))
            conn().execute(
                f"INSERT INTO user_profiles (user_id, {cols}, updated_at, updated_by) VALUES (?, {marks}, ?, ?) "
                f"ON CONFLICT (user_id) DO UPDATE SET {sets}",
                (user_id, *(after[k] for k in PROFILE_FIELDS), now_iso(), actor),
            )
            audit(actor, "user_profile", user_id, "update", None, {"fields_changed": changed})
    return get_user_profile(user_id)


def user_requests(user_id: int, limit: int = 100) -> dict:
    """The requests (cases) this account worked on, newest first, with every step it took and when. It is read from the
    case timeline by the account's audit name, so it shows what the person really did, not what they were assigned."""
    from .auth import _KIND  # here, not at the top: auth is the layer above this one

    row = _profiled_user(user_id)
    if row["role"] == "RESPONDER":
        unit = _one("SELECT code, type FROM responders WHERE id = ?", (row["responder_id"],))
        actor = f"{'bike' if unit['type'] == 'BIKE' else 'ambulance'}:{unit['code']}"
    else:
        actor = f"{_KIND[Role(row['role'])]}:{row['username']}"
    events = _all("SELECT case_id, at, from_status, to_status, kind FROM case_events WHERE actor = ? ORDER BY at DESC, id DESC LIMIT 5000", (actor,))
    by_case: dict[int, list[dict]] = {}
    for e in events:
        if e["case_id"] in by_case or len(by_case) < limit:
            by_case.setdefault(e["case_id"], []).append(e)
    if not by_case:
        return {"actor": actor, "items": []}
    marks = ",".join("?" * len(by_case))
    cases = {c["id"]: c for c in _all(
        f"SELECT c.id, c.code, c.priority, c.status, c.created_at, a.name AS area FROM cases c LEFT JOIN areas a ON a.id = c.area_id "
        f"WHERE c.id IN ({marks}) AND c.deleted_at IS NULL", tuple(by_case))}
    by_case = {cid: steps for cid, steps in by_case.items() if cid in cases}  # without the requests an admin deleted
    return {"actor": actor, "items": [
        {"case_id": cid, "code": cases[cid]["code"], "priority": cases[cid]["priority"], "status": cases[cid]["status"],
         "area": cases[cid]["area"], "case_created_at": cases[cid]["created_at"],
         "first_at": steps[-1]["at"], "last_at": steps[0]["at"],
         "steps": [{"at": s["at"], "from_status": s["from_status"], "to_status": s["to_status"], "kind": s["kind"]} for s in reversed(steps)]}
        for cid, steps in by_case.items()]}


def reset_user_password(user_id: int, password_hash: str, actor: str) -> dict:
    """Set a new password; the password itself is never logged. A person must change it at next sign-in. A vehicle
    login does not: the dashboard team owns that password and gives it to the crew (the ambulance app has no way to
    change it)."""
    with _tx():
        row = _user(user_id)
        before = public_user(row)
        set_password(user_id, password_hash, must_change=row["role"] != Role.RESPONDER.value, end_sessions=True)
        after = public_user(_user(user_id))
        audit(actor, "user", user_id, "reset_password", before, after)
    return after


# ---------------------------------------------------------------- deleting a request (admin)

_FINISHED = ("CLOSED", "CLOSED_NO_TRANSPORT", "CANCELLED", "DUPLICATE")
DELETE_REASON_MIN = 5


def list_requests(limit: int = 300) -> list[dict]:
    """The admin's list of requests as they are stored, newest first: no patient or caller details."""
    rows = _all(
        "SELECT c.id, c.code, c.status, c.priority, c.source, c.created_at, c.closed_at, c.created_by, c.outcome, a.name AS area "
        "FROM cases c LEFT JOIN areas a ON a.id = c.area_id WHERE c.deleted_at IS NULL ORDER BY c.created_at DESC, c.id DESC LIMIT ?", (limit,))
    for r in rows:
        r["finished"] = r["status"] in _FINISHED
    return rows


def list_deleted_requests(limit: int = 300) -> list[dict]:
    """What was deleted, by whom, when and why."""
    return _all(
        "SELECT c.id, c.code, c.status, c.priority, c.source, c.created_at, c.deleted_at, c.deleted_by, c.delete_reason, a.name AS area "
        "FROM cases c LEFT JOIN areas a ON a.id = c.area_id WHERE c.deleted_at IS NOT NULL ORDER BY c.deleted_at DESC, c.id DESC LIMIT ?", (limit,))


def delete_request(case_id: int, reason: str, actor: str) -> dict:
    """Remove a finished request from every screen, app and report. A reason is required and is kept with who deleted it
    and when. The row stays in the database (marked deleted) so the removal itself can be audited; nothing shows it
    again except the admin's list of deleted requests. One transaction with its config_audit row."""
    reason = " ".join((reason or "").split())
    if len(reason) < DELETE_REASON_MIN:
        raise BadRequest("Give the reason for deleting this request")
    with _tx():
        row = _one("SELECT id, code, status, priority, created_at, deleted_at FROM cases WHERE id = ?", (case_id,))
        if not row or row["deleted_at"] is not None:
            raise NotFound(f"Case {case_id} not found")
        if row["status"] not in _FINISHED:
            raise BadRequest("Only a finished request can be deleted. Cancel or close it first")
        at = now_iso()
        conn().execute("UPDATE cases SET deleted_at = ?, deleted_by = ?, delete_reason = ? WHERE id = ?", (at, actor, reason, case_id))
        conn().execute("UPDATE alerts SET resolved_at = COALESCE(resolved_at, ?) WHERE case_id = ?", (at, case_id))
        audit(actor, "case", case_id, "delete",
              {"code": row["code"], "status": row["status"], "priority": row["priority"], "created_at": row["created_at"]}, {"reason": reason})
    return {"id": case_id, "code": row["code"], "deleted_at": at, "deleted_by": actor, "delete_reason": reason}


def restore_request(case_id: int, reason: str, actor: str) -> dict:
    """Bring back a request that was deleted, by mistake or otherwise, with the reason. It returns exactly as it was, to
    the dashboard, the apps, the patient records and the reports. Who deleted it, when and why stay in the audit log,
    next to this restore. One transaction with its config_audit row."""
    reason = " ".join((reason or "").split())
    if len(reason) < DELETE_REASON_MIN:
        raise BadRequest("Give the reason for restoring this request")
    with _tx():
        row = _one("SELECT id, code, status, deleted_at, deleted_by, delete_reason FROM cases WHERE id = ?", (case_id,))
        if not row or row["deleted_at"] is None:
            raise NotFound(f"No deleted request {case_id}")
        conn().execute("UPDATE cases SET deleted_at = NULL, deleted_by = NULL, delete_reason = NULL WHERE id = ?", (case_id,))
        audit(actor, "case", case_id, "restore",
              {"code": row["code"], "status": row["status"], "deleted_at": row["deleted_at"], "deleted_by": row["deleted_by"],
               "delete_reason": row["delete_reason"]}, {"reason": reason})
    return {"id": case_id, "code": row["code"], "restored_at": now_iso(), "restored_by": actor, "restore_reason": reason}


# ---------------------------------------------------------------- removing the demo data a new database starts with

# What the first start-up put in: hospitals and the partner are named "(demo)", vehicles carry a "Demo crew" or a
# KA-00-DEMO registration. A record an admin has since renamed or re-crewed no longer matches and is kept.
_DEMO_NAME = "name LIKE '%(demo)'"
_DEMO_VEHICLE = "(crew_name LIKE 'Demo crew %' OR registration_no LIKE 'KA-00-DEMO-%')"
DEMO_CONFIRM = "REMOVE"
DEMO_REASON = "Demo data removed"


def _demo_count(sql: str) -> int:
    return _one(f"SELECT COUNT(*) AS n FROM {sql}")["n"]


def _open_requests() -> list[dict]:
    from .state_machine import TERMINAL
    marks = ",".join("?" * len(TERMINAL))
    return _all(f"SELECT id, code, status FROM cases WHERE deleted_at IS NULL AND status NOT IN ({marks}) ORDER BY id",
                tuple(t.value for t in TERMINAL))


def _cancellable(status: str) -> bool:
    from .state_machine import TRANSITIONS, Status
    return Status.CANCELLED in TRANSITIONS.get(Status(status), set())


def demo_data() -> dict:
    """What "Remove demo data" would remove right now, as counts. The areas stay: they are real localities and a request
    cannot be placed without one. `blocking` lists open requests that are past the point where they can be cancelled
    (a responder is with the patient): they have to be closed by hand first."""
    open_now = _open_requests()
    return {
        "hospitals": _demo_count(f"hospitals WHERE {_DEMO_NAME}"),
        "vehicles": _demo_count(f"responders WHERE {_DEMO_VEHICLE}"),
        "partners": _demo_count(f"ambulance_partners WHERE {_DEMO_NAME}"),
        "logins": _demo_count(f"users WHERE responder_id IN (SELECT id FROM responders WHERE {_DEMO_VEHICLE}) "
                              f"OR hospital_id IN (SELECT id FROM hospitals WHERE {_DEMO_NAME})"),
        "requests": _demo_count("cases WHERE deleted_at IS NULL"),
        "open_requests": len(open_now),
        "blocking": [r["code"] for r in open_now if not _cancellable(r["status"])],
    }


def remove_demo_data(confirm: str, actor: str) -> dict:
    """Remove the demo hospitals, vehicles and partner and the logins made for them, and take every request raised so far
    off every screen (they were test requests and refer to the demo vehicles and hospitals).

    Requests are not erased: open ones are cancelled the normal way, then all are marked deleted exactly as "Delete request"
    does, so their history and chat stay on record and the admin's list of deleted requests shows them. They are detached
    from the demo vehicles and hospitals so those can go. Areas, rules, staff accounts, app installs, patient profiles and
    bookings are not touched. One transaction with its config_audit row."""
    from .services import transition
    from .state_machine import Status

    if confirm != DEMO_CONFIRM:
        raise BadRequest(f"Type {DEMO_CONFIRM} to confirm")
    with _tx():
        before = demo_data()
        if before["blocking"]:
            raise BadRequest("Close these requests first, a responder is with the patient: " + ", ".join(before["blocking"][:20]))
        for r in _open_requests():
            transition(r["id"], Status.CANCELLED, actor, DEMO_REASON)
        c, at = conn(), now_iso()
        c.execute("UPDATE cases SET deleted_at = ?, deleted_by = ?, delete_reason = ? WHERE deleted_at IS NULL", (at, actor, DEMO_REASON))
        c.execute("UPDATE alerts SET resolved_at = COALESCE(resolved_at, ?) WHERE case_id IS NOT NULL", (at,))
        c.execute("UPDATE responders SET current_case_id = NULL, status = CASE WHEN status = 'BUSY' THEN 'AVAILABLE' ELSE status END "
                  "WHERE current_case_id IS NOT NULL")
        # What ties the (now deleted) requests to vehicles and hospitals.
        for t in ("case_tried_responders", "responder_assignments", "hospital_prealerts", "treatment_updates"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE cases SET bike_id = NULL, ambulance_id = NULL, hospital_id = NULL "
                  "WHERE bike_id IS NOT NULL OR ambulance_id IS NOT NULL OR hospital_id IS NOT NULL")
        demo_users = (f"SELECT id FROM users WHERE responder_id IN (SELECT id FROM responders WHERE {_DEMO_VEHICLE}) "
                      f"OR hospital_id IN (SELECT id FROM hospitals WHERE {_DEMO_NAME})")
        c.execute(f"DELETE FROM user_profiles WHERE user_id IN ({demo_users})")
        c.execute(f"DELETE FROM app_disconnects WHERE user_id IN ({demo_users})")
        c.execute(f"DELETE FROM users WHERE id IN ({demo_users})")
        c.execute(f"DELETE FROM responders WHERE {_DEMO_VEHICLE}")
        c.execute(f"DELETE FROM ambulance_partners WHERE {_DEMO_NAME} AND id NOT IN (SELECT partner_id FROM responders WHERE partner_id IS NOT NULL)")
        c.execute(f"DELETE FROM hospital_specialties WHERE hospital_id IN (SELECT id FROM hospitals WHERE {_DEMO_NAME})")
        c.execute(f"DELETE FROM doctors WHERE hospital_id IN (SELECT id FROM hospitals WHERE {_DEMO_NAME})")
        c.execute(f"DELETE FROM hospitals WHERE {_DEMO_NAME}")
        left = demo_data()
        audit(actor, "demo_data", None, "remove", before, left)
    return {"removed": before, "left": left}


# ---------------------------------------------------------------- what each staff role may do

def role_permissions() -> dict:
    """The Roles page: every permission an admin may give or take, and what each editable role holds now and by default."""
    forget_role_overrides()  # the admin's page always shows what is stored
    return {
        "roles": [r.value for r in EDITABLE_ROLES],
        "permissions": [{"key": k, "group": g, "label": label, "health_data": health} for k, g, label, health in EDITABLE],
        "granted": {r.value: sorted(granted_to(r) & EDITABLE_KEYS) for r in EDITABLE_ROLES},
        "defaults": {r.value: sorted(PERMISSIONS[r] & EDITABLE_KEYS) for r in EDITABLE_ROLES},
    }


def _editable_role(role: str) -> Role:
    found = next((r for r in EDITABLE_ROLES if r.value == role), None)
    if not found:
        raise BadRequest("Only the Dispatch, Operations, Doctor and Auditor roles can be changed")
    return found


def set_role_permission(role: str, permission: str, granted: bool, actor: str) -> dict:
    """Give a permission to a staff role or take it away. Setting it back to the default removes the stored change.
    One transaction with its config_audit row."""
    r = _editable_role(role)
    if permission not in EDITABLE_KEYS:
        raise BadRequest(f"{permission} cannot be changed here")
    with _tx():
        forget_role_overrides()
        before = permission in granted_to(r)
        if granted == (permission in PERMISSIONS[r]):
            conn().execute("DELETE FROM role_permission_overrides WHERE role = ? AND permission = ?", (r.value, permission))
        else:
            conn().execute(
                "INSERT INTO role_permission_overrides (role, permission, granted, updated_at, updated_by) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (role, permission) DO UPDATE SET granted = excluded.granted, updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (r.value, permission, 1 if granted else 0, now_iso(), actor),
            )
        if before != granted:
            audit(actor, "role_permission", r.value, "grant" if granted else "revoke", {permission: before}, {permission: granted})
    forget_role_overrides()
    return role_permissions()


def reset_role_permissions(role: str, actor: str) -> dict:
    """Put one role back to its defaults."""
    r = _editable_role(role)
    with _tx():
        rows = _all("SELECT permission, granted FROM role_permission_overrides WHERE role = ? ORDER BY permission", (r.value,))
        if rows:
            conn().execute("DELETE FROM role_permission_overrides WHERE role = ?", (r.value,))
            audit(actor, "role_permission", r.value, "reset", {x["permission"]: bool(x["granted"]) for x in rows}, None)
    forget_role_overrides()
    return role_permissions()


# ---------------------------------------------------------------- announcements to the field apps

# Which apps an announcement can go to, and the column that says so.
ANNOUNCEMENT_AUDIENCES = {"USER_APP": "to_user_app", "BIKE": "to_bike", "AMBULANCE": "to_ambulance"}


def _announcement_out(r: dict) -> dict:
    return {
        "id": r["id"], "title": r["title"], "body": r["body"],
        "audiences": [a for a, col in ANNOUNCEMENT_AUDIENCES.items() if r[col]],
        "created_at": r["created_at"], "created_by": r["created_by"],
        "withdrawn_at": r["withdrawn_at"], "withdrawn_by": r["withdrawn_by"], "active": r["withdrawn_at"] is None,
    }


def _announcement(announcement_id: int) -> dict:
    row = _one("SELECT * FROM announcements WHERE id = ?", (announcement_id,))
    if not row:
        raise NotFound(f"Announcement {announcement_id} not found")
    return row


def list_announcements(limit: int = 200) -> list[dict]:
    """Every announcement, newest first, withdrawn ones included (the admin's list)."""
    return [_announcement_out(r) for r in _all("SELECT * FROM announcements ORDER BY id DESC LIMIT ?", (limit,))]


def announcements_for(audience: str | None, limit: int = 50) -> list[dict]:
    """What one kind of app shows: the announcements addressed to it that are not withdrawn, newest first.
    `audience` None = all of them (an admin looking at the same endpoint)."""
    where = "withdrawn_at IS NULL"
    if audience is not None:
        where += f" AND {ANNOUNCEMENT_AUDIENCES[audience]} = 1"
    rows = _all(f"SELECT * FROM announcements WHERE {where} ORDER BY id DESC LIMIT ?", (limit,))
    return [{"id": r["id"], "title": r["title"], "body": r["body"], "created_at": r["created_at"]} for r in rows]


def create_announcement(title: str, body: str, audiences: list[str], actor: str) -> dict:
    """Store an announcement for the chosen apps. For the customer app it is also copied into every install's inbox.
    One transaction with its config_audit row."""
    title, body = title.strip(), body.strip()
    chosen = [a for a in ANNOUNCEMENT_AUDIENCES if a in audiences]
    if not title or not body:
        raise BadRequest("An announcement needs a title and a message")
    if not chosen:
        raise BadRequest("Choose at least one app to send the announcement to")
    with _tx():
        at = now_iso()
        cols = ", ".join(ANNOUNCEMENT_AUDIENCES.values())
        cur = conn().execute(
            f"INSERT INTO announcements (title, body, {cols}, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, body, *(1 if a in chosen else 0 for a in ANNOUNCEMENT_AUDIENCES), at, actor),
        )
        new_id = cur.lastrowid
        inboxes = customer.deliver_announcement(new_id, title, body, at) if "USER_APP" in chosen else 0
        audit(actor, "announcement", new_id, "create", None, {"title": title, "audiences": chosen, "customer_inboxes": inboxes})
    return {**_announcement_out(_announcement(new_id)), "customer_inboxes": inboxes}


def withdraw_announcement(announcement_id: int, actor: str) -> dict:
    """Stop showing an announcement in the apps (and take it out of the customer inboxes). It stays in the admin's list."""
    with _tx():
        row = _announcement(announcement_id)
        if row["withdrawn_at"] is None:
            conn().execute("UPDATE announcements SET withdrawn_at = ?, withdrawn_by = ? WHERE id = ?", (now_iso(), actor, announcement_id))
            customer.remove_announcement(announcement_id)
            audit(actor, "announcement", announcement_id, "withdraw", {"active": True}, {"active": False})
    return _announcement_out(_announcement(announcement_id))


# ---------------------------------------------------------------- customer-app installs

def app_registration_status() -> dict:
    row = _one("SELECT value FROM app_config WHERE key = 'registration_key_hash'")
    return {"registration_key_set": row is not None}


def set_registration_key(key_hash: str, actor: str) -> dict:
    """Store the (hashed) registration key. The audit row says it was set or replaced, never what it is."""
    with _tx():
        had = _one("SELECT 1 AS x FROM app_config WHERE key = 'registration_key_hash'") is not None
        conn().execute(
            "INSERT INTO app_config (key, value) VALUES ('registration_key_hash', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key_hash,),
        )
        audit(actor, "app_registration_key", None, "update" if had else "create", {"set": had}, {"set": True})
    return app_registration_status()


# ---------------------------------------------------------------- connected apps (admin only)

DISCONNECT_REASON_MIN = 5
_APPS_SELECT = (
    "SELECT u.id, u.username, u.display_name, u.role, u.active, u.last_login_at, u.responder_id, r.code AS vehicle, r.type AS vehicle_type, "
    "r.crew_name, r.contact_phone, r.last_seen AS vehicle_seen_at, r.status AS vehicle_status, r.current_case_id, i.created_at AS registered_at, "
    "i.last_seen_at AS install_seen_at, i.blocked_at, i.blocked_by, d.at AS disconnected_at, d.actor AS disconnected_by, d.reason AS disconnect_reason "
    "FROM users u LEFT JOIN responders r ON r.id = u.responder_id LEFT JOIN app_installs i ON i.user_id = u.id "
    "LEFT JOIN app_disconnects d ON d.user_id = u.id WHERE (u.role = 'USER_APP' OR u.role = 'RESPONDER')"
)


def _app_out(r: dict) -> dict:
    app = "USER" if r["role"] == "USER_APP" else "BIKER" if r["vehicle_type"] == "BIKE" else "AMBULANCE"
    off = r["disconnected_at"] or r["blocked_at"]  # an install blocked on the App installs page counts as disconnected
    return {
        "id": r["id"], "app": app, "name": r["username"],
        "label": None if app == "USER" else " · ".join(x for x in (r["vehicle"], r["crew_name"] or r["display_name"]) if x),
        "account_active": bool(r["active"]),
        "registered_at": r["registered_at"], "last_login_at": r["last_login_at"],
        "last_seen_at": r["install_seen_at"] if app == "USER" else r["vehicle_seen_at"],
        "disconnected": off is not None, "disconnected_at": off,
        "disconnected_by": r["disconnected_by"] or r["blocked_by"],
        "disconnect_reason": r["disconnect_reason"] or ("Blocked on the App installs page" if r["blocked_at"] else None),
    }


def _app_row(user_id: int) -> dict:
    row = _one(_APPS_SELECT + " AND u.id = ?", (user_id,))
    if not row:
        raise NotFound(f"App {user_id} not found")
    return row


def connected_apps() -> dict:
    """Every field app account (customer-app installs, bike and ambulance crew logins) with its connection state, and the
    log of disconnects and connects, newest first."""
    rows = _all(_APPS_SELECT + " ORDER BY u.role, u.username")
    log = _all("SELECT id, at, actor, user_id, app, name, action, reason FROM app_connection_log ORDER BY id DESC LIMIT 500")
    owners = _install_owners()
    phones = {r["install_id"]: r["phone"] for r in _all("SELECT install_id, phone FROM customer_accounts")}
    crew = {r["user_id"]: r["phone"] for r in _all("SELECT user_id, phone FROM user_profiles")}
    out = []
    for r in rows:
        a = _app_out(r)
        if a["app"] == "USER":
            a["owner_name"], a["phone"] = owners.get(r["id"]), phones.get(r["id"])
        else:
            a["owner_name"], a["phone"] = r["crew_name"] or r["display_name"], crew.get(r["id"]) or r["contact_phone"]
        out.append(a)
    return {"apps": out, "log": log}


def _install_owners(install_id: int | None = None) -> dict[int, str]:
    """The name each customer-app install goes by: the family profile marked "self", otherwise the first one saved.
    Only the name is read from the profile; nothing clinical."""
    where, args = ("AND install_id = ?", (install_id,)) if install_id is not None else ("", ())
    best: dict[int, tuple[int, str]] = {}
    for r in _all(f"SELECT install_id, data FROM customer_items WHERE kind = 'patient' {where} ORDER BY created_at, id", args):
        p = customer._profile(r["data"])
        if not p.get("name"):
            continue
        rank = 0 if (p.get("relation") or "").lower() == "self" else 1
        if r["install_id"] not in best or rank < best[r["install_id"]][0]:
            best[r["install_id"]] = (rank, p["name"])
    return {k: v[1] for k, v in best.items()}


def connected_app_details(user_id: int) -> dict:
    """Who has this app: for a customer-app install the verified phone number, the account holder's name, the phone it runs on
    and how much it has been used; for a crew login the person's details and the vehicle. No clinical data."""
    row = _app_row(user_id)
    out = _app_out(row)
    if out["app"] == "USER":
        account = _one("SELECT phone, created_at, last_login_at FROM customer_accounts WHERE install_id = ?", (user_id,)) or {}
        install = _one("SELECT sos_count FROM app_installs WHERE user_id = ?", (user_id,)) or {}
        count = lambda sql: _one(sql, (user_id,))["n"]  # noqa: E731
        out["user"] = {
            "owner_name": _install_owners(user_id).get(user_id),
            "phone": account.get("phone"),
            "phone_verified_at": account.get("created_at"), "last_phone_sign_in_at": account.get("last_login_at"),
            "devices": _all("SELECT platform, app_env, updated_at FROM customer_devices WHERE install_id = ? ORDER BY updated_at DESC", (user_id,)),
            "sos_sent": install.get("sos_count") or 0,
            "bookings": count("SELECT COUNT(*) AS n FROM bookings WHERE install_id = ?"),
            "family_profiles": count("SELECT COUNT(*) AS n FROM customer_items WHERE install_id = ? AND kind = 'patient'"),
            "emergency_contacts": count("SELECT COUNT(*) AS n FROM customer_items WHERE install_id = ? AND kind = 'contact'"),
            "saved_addresses": count("SELECT COUNT(*) AS n FROM customer_items WHERE install_id = ? AND kind = 'address'"),
        }
    else:
        p = get_user_profile(user_id)
        out["crew"] = {
            "display_name": row["display_name"], "crew_name": row["crew_name"],
            "vehicle": p["vehicle"], "vehicle_phone": row["contact_phone"], "vehicle_status": row["vehicle_status"],
            "profile": p["profile"],
        }
    return out


def _connection_logged(actor: str, row: dict, action: str, reason: str | None, before: dict, after: dict) -> None:
    out = _app_out(row)
    conn().execute(
        "INSERT INTO app_connection_log (at, actor, user_id, app, name, action, reason) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now_iso(), actor, row["id"], out["app"], out["name"], action, reason),
    )
    audit(actor, "app_connection", row["id"], action.lower(), before, after)


def disconnect_app(user_id: int, reason: str, actor: str) -> tuple[dict, int | None]:
    """An admin disconnects one field app, with a reason: every call from it is refused from now on. A crew on a request is
    refused (the patient would lose its responder). Returns the app and, if its vehicle went offline, the vehicle id."""
    reason = " ".join(reason.split())
    if len(reason) < DISCONNECT_REASON_MIN:
        raise BadRequest("Give the reason for disconnecting this app (at least a few words)")
    offline = None
    with _tx():
        row = _app_row(user_id)
        if row["disconnected_at"] or row["blocked_at"]:
            raise BadRequest(f"{row['username']} is already disconnected")
        if row["current_case_id"]:
            case = _one("SELECT code FROM cases WHERE id = ?", (row["current_case_id"],))
            raise BadRequest(f"{row['vehicle']} is on request {case['code'] if case else row['current_case_id']}: reassign or finish it first")
        conn().execute("INSERT INTO app_disconnects (user_id, at, actor, reason) VALUES (?, ?, ?, ?)", (user_id, now_iso(), actor, reason))
        if row["responder_id"] and row["vehicle_status"] == "AVAILABLE":
            others = _one(
                "SELECT COUNT(*) AS n FROM users u WHERE u.responder_id = ? AND u.active = 1 AND u.id <> ? "
                "AND u.id NOT IN (SELECT user_id FROM app_disconnects)", (row["responder_id"], user_id))["n"]
            if not others:  # nobody is left to answer for this vehicle: dispatch must not be offered it
                conn().execute("UPDATE responders SET status = 'OFFLINE' WHERE id = ? AND status = 'AVAILABLE'", (row["responder_id"],))
                duty.end(row["responder_id"], actor, duty.DISCONNECTED)
                offline = row["responder_id"]
        _connection_logged(actor, row, "DISCONNECT", reason, {"connected": True}, {"connected": False, "reason": reason})
    return _app_out(_app_row(user_id)), offline


def connect_app(user_id: int, actor: str) -> dict:
    """An admin connects a disconnected app again. The crew sets its own vehicle available in the app."""
    with _tx():
        row = _app_row(user_id)
        if not (row["disconnected_at"] or row["blocked_at"]):
            raise BadRequest(f"{row['username']} is not disconnected")
        conn().execute("DELETE FROM app_disconnects WHERE user_id = ?", (user_id,))
        conn().execute("UPDATE app_installs SET blocked_at = NULL, blocked_by = NULL WHERE user_id = ?", (user_id,))
        _connection_logged(actor, row, "CONNECT", None, {"connected": False}, {"connected": True})
    return _app_out(_app_row(user_id))


def list_installs() -> list[dict]:
    rows = _all(
        "SELECT i.user_id AS id, u.username AS name, i.created_at, i.last_seen_at, i.sos_count, i.blocked_at, i.blocked_by "
        "FROM app_installs i JOIN users u ON u.id = i.user_id ORDER BY i.created_at DESC, i.user_id DESC"
    )
    for r in rows:
        r["blocked"] = r["blocked_at"] is not None
    return rows


def _install(install_id: int) -> dict:
    row = _one("SELECT i.user_id AS id, u.username AS name, i.blocked_at FROM app_installs i JOIN users u ON u.id = i.user_id WHERE i.user_id = ?", (install_id,))
    if not row:
        raise NotFound(f"Install {install_id} not found")
    return row


def set_install_blocked(install_id: int, blocked: bool, actor: str) -> dict:
    with _tx():
        row = _install(install_id)
        if (row["blocked_at"] is not None) == blocked:
            return next(i for i in list_installs() if i["id"] == install_id)  # already in that state: nothing to change or audit
        conn().execute(
            "UPDATE app_installs SET blocked_at = ?, blocked_by = ? WHERE user_id = ?",
            (now_iso() if blocked else None, actor if blocked else None, install_id),
        )
        audit(actor, "app_install", install_id, "block" if blocked else "unblock", {"blocked": not blocked}, {"blocked": blocked})
    return next(i for i in list_installs() if i["id"] == install_id)
