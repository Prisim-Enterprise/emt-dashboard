"""Patient records (admin only): every request raised, with the patient, the emergency, the times, the clinical details
and everyone who handled it; listed, opened, printed and exported as CSV. Read only: nothing here changes a request.

Requests an admin deleted (test requests) are not records and are left out, as everywhere else. Every CSV export and
every printed record goes into the export log, which the Audit log page shows.

Who handled a request comes from what is already stored: the actor of each step (case_events), the doctor's decision,
guidance, vitals, injury marks, treatment updates, the closing outcome, feedback and chat; and for each vehicle that was
assigned, the person on it at the time (from the duty and crew-shift records).
"""

import csv
import io
from datetime import datetime, timezone

from . import services as svc
from .db import parse_iso
from .emergency import EMERGENCY_LABEL
from .reports import IST, PRIORITIES, _cell, _where, log_export, parse_filters
from .services import BadRequest, _all, _one

STATUS_GROUPS = {
    "open": None,  # anything not finished
    "closed": ("CLOSED", "CLOSED_NO_TRANSPORT"),
    "cancelled": ("CANCELLED", "DUPLICATE"),
}
FINISHED = STATUS_GROUPS["closed"] + STATUS_GROUPS["cancelled"]
EXPORT_LIMIT = 5000
_KIND_ROLE = {
    "dispatcher": "Dispatch", "doctor": "Doctor", "operations": "Operations", "admin": "Admin", "auditor": "Auditor",
    "bike": "Bike", "ambulance": "Ambulance", "hospital": "Hospital", "user-app": "Caller (user app)", "system": "System",
}
# What a step with a kind (case_events.kind) means, in "what they did". None: said elsewhere (the doctor's decision).
_KIND_DID = {
    "PATIENT": "patient details", "AUTO_PRIORITY": "automatic priority", "PRIORITY_CONFIRMED": "confirmed the priority",
    "PRIORITY_OVERRIDE": "changed the priority", "PRIORITY_RAISED": "raised the priority", "DOCTOR_DECISION": None,
    "DOCTOR_TIMEOUT": "passed to dispatch (no doctor's decision in time)", "PREALERT_SENT": "hospital pre-alert",
    "PREALERT_ACCEPTED": "accepted the pre-alert", "PREALERT_DECLINED": "declined the pre-alert", "PREALERT_CANCELLED": "cancelled the pre-alert",
    "ADDITIONAL_CALLER": "added a caller", "MERGED_INTO": "joined a duplicate", "NOT_DUPLICATE": "marked not a duplicate",
    "BODY_MARK": "marked injuries", "FEEDBACK": "feedback",
}
_CREW_ROLE = {"RIDER": "bike rider", "DRIVER": "driver", "PARAMEDIC": "paramedic"}
_SEX = {"M": "Male", "F": "Female", "OTHER": "Other"}

_LIST_SELECT = (
    "SELECT c.id, c.code, c.status, c.priority, c.source, c.created_at, c.closed_at, c.outcome, c.emergency_type, c.description, "
    "c.patient_name, c.patient_age, c.patient_age_approx, c.patient_sex, c.patient_phone, c.patient_conditions, c.patient_allergies, "
    "c.caller_name, c.caller_phone, c.lat, c.lng, c.assessment_note, c.outcome_note, c.doctor_decision, c.doctor_decision_by, "
    "c.doctor_decision_note, c.doctor_decision_at, c.feedback_rating, c.feedback_comment, c.created_by, c.outcome_by, c.outcome_at, "
    "c.feedback_by, c.feedback_at, "
    "a.name AS area, w.name AS ward, b.code AS bike_code, m.code AS ambulance_code, h.name AS hospital_name "
    "FROM cases c LEFT JOIN areas a ON a.id = c.area_id LEFT JOIN wards w ON w.id = c.ward_id "
    "LEFT JOIN responders b ON b.id = c.bike_id LEFT JOIN responders m ON m.id = c.ambulance_id LEFT JOIN hospitals h ON h.id = c.hospital_id"
)


def _filters(date_from: str | None, date_to: str | None, q: str | None, status: str | None, priority: str | None):
    if status and status not in STATUS_GROUPS:
        raise BadRequest("status must be open, closed or cancelled")
    if priority and priority not in PRIORITIES:
        raise BadRequest("priority must be CRITICAL, HIGH or NORMAL")
    f = parse_filters(date_from, date_to, priority=priority or None)
    where, args = _where(f)
    if status == "open":
        where += f" AND c.status NOT IN ({', '.join('?' * len(FINISHED))})"
        args += list(FINISHED)
    elif status:
        where += f" AND c.status IN ({', '.join('?' * len(STATUS_GROUPS[status]))})"
        args += list(STATUS_GROUPS[status])
    text = " ".join((q or "").split())[:80]
    if text:
        like = f"%{text.lower()}%"
        where += (" AND (LOWER(c.code) LIKE ? OR LOWER(COALESCE(c.patient_name, '')) LIKE ? OR LOWER(COALESCE(c.caller_name, '')) LIKE ?"
                  " OR COALESCE(c.caller_phone, '') LIKE ? OR COALESCE(c.patient_phone, '') LIKE ? OR LOWER(c.description) LIKE ?)")
        digits = f"%{''.join(ch for ch in text if ch.isdigit()) or text}%"
        args += [like, like, like, digits, digits, like]
    public = {**f.public(), "q": text or None, "status": status or None}
    return where, args, public


def _role(actor: str) -> str:
    return _KIND_ROLE.get(actor.split(":", 1)[0], "Other")


def _staff_names(actors: set[str]) -> dict[str, str]:
    """Display names of staff and hospital accounts, by actor ("dispatcher:asha" -> "Asha Rao")."""
    staff = {a: a.split(":", 1)[1] for a in actors if ":" in a and a.split(":", 1)[0] not in ("bike", "ambulance", "system", "user-app")}
    if not staff:
        return {}
    marks = ", ".join("?" * len(set(staff.values())))
    shown = {r["username"]: r["display_name"] or r["username"]
             for r in _all(f"SELECT username, display_name FROM users WHERE username IN ({marks})", tuple(set(staff.values())))}
    return {a: shown[u] for a, u in staff.items() if u in shown}


def _vehicles(case_ids: list[int]) -> dict[int, list[dict]]:
    """Per request, every vehicle assigned to it (also those that did not take it), with the people on it at the time."""
    if not case_ids:
        return {}
    marks = ", ".join("?" * len(case_ids))
    rows = _all(
        "SELECT ra.case_id, ra.responder_id, ra.started_at, ra.ended_at, r.code, r.type FROM responder_assignments ra "
        f"JOIN responders r ON r.id = ra.responder_id WHERE ra.case_id IN ({marks}) ORDER BY ra.started_at, ra.id", tuple(case_ids))
    final = {c["id"]: {c["bike_id"], c["ambulance_id"]} for c in _all(f"SELECT id, bike_id, ambulance_id FROM cases WHERE id IN ({marks})", tuple(case_ids))}
    out: dict[int, list[dict]] = {}
    for r in rows:
        until = r["ended_at"] or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        people = _all(
            "SELECT DISTINCT p.name, p.crew_role FROM duty_logs d JOIN riders p ON p.id = d.rider_id "
            "WHERE d.responder_id = ? AND d.started_at <= ? AND (d.ended_at IS NULL OR d.ended_at >= ?) "
            "UNION SELECT DISTINCT p.name, p.crew_role FROM crew_shifts s JOIN riders p ON p.id = s.rider_id "
            "WHERE s.responder_id = ? AND s.started_at <= ? AND (s.ended_at IS NULL OR s.ended_at >= ?)",
            (r["responder_id"], until, r["started_at"], r["responder_id"], until, r["started_at"]))
        out.setdefault(r["case_id"], []).append({
            "code": r["code"], "type": r["type"], "assigned_at": r["started_at"], "released_at": r["ended_at"],
            "stayed": r["responder_id"] in final.get(r["case_id"], set()),
            "people": [f"{p['name']} ({_CREW_ROLE.get(p['crew_role'], p['crew_role'].lower())})" for p in people],
        })
    return out


def _handlers(cases: list[dict]) -> dict[int, list[dict]]:
    """Per request, everyone who did something on it: their role, name, what they did and when, first one first."""
    ids = [c["id"] for c in cases]
    if not ids:
        return {}
    marks, args = ", ".join("?" * len(ids)), tuple(ids)
    acts: list[tuple[int, str, str, str, str | None]] = []  # case id, actor, what, at, name given with it
    for e in _all(f"SELECT case_id, actor, from_status, to_status, kind, at FROM case_events WHERE case_id IN ({marks})", args):
        if e["kind"]:
            what = _KIND_DID.get(e["kind"], e["kind"].replace("_", " ").lower())
        else:
            what = "raised the request" if e["from_status"] is None else e["to_status"].replace("_", " ").lower()
        if what:
            acts.append((e["case_id"], e["actor"], what, e["at"], None))
    for table, what, col in (("case_guidance", "medical guidance", "actor"), ("case_vitals", "vitals", "actor"),
                             ("case_body_marks", "marked injuries", "actor"), ("treatment_updates", "treatment update", "actor")):
        at = "recorded_at" if table == "case_vitals" else "at"
        for r in _all(f"SELECT case_id, {col} AS actor, {at} AS at FROM {table} WHERE case_id IN ({marks})", args):
            acts.append((r["case_id"], r["actor"], what, r["at"], None))
    for m in _all(f"SELECT case_id, sender_actor, sender_name, kind, at FROM case_messages WHERE case_id IN ({marks})", args):
        acts.append((m["case_id"], m["sender_actor"], "logged a call" if m["kind"] == "CALL" else "chat", m["at"], m["sender_name"]))
    for c in cases:
        if c.get("doctor_decision_by"):
            acts.append((c["id"], c["doctor_decision_by"], f"decided: {(c['doctor_decision'] or '').lower()}", c.get("doctor_decision_at") or c["created_at"], None))
        if c.get("outcome_by"):
            acts.append((c["id"], c["outcome_by"], "recorded the outcome", c.get("outcome_at") or c["closed_at"] or c["created_at"], None))
        if c.get("feedback_by"):
            acts.append((c["id"], c["feedback_by"], "feedback", c.get("feedback_at") or c["created_at"], None))
    names = _staff_names({a[1] for a in acts})
    out: dict[int, dict[str, dict]] = {}
    for case_id, actor, what, at, given in sorted(acts, key=lambda a: (a[0], a[3])):
        h = out.setdefault(case_id, {}).setdefault(actor, {
            "actor": actor, "role": _role(actor), "name": given or names.get(actor) or actor.split(":", 1)[-1],
            "did": [], "first_at": at, "last_at": at})
        if what not in h["did"]:
            h["did"].append(what)
        h["last_at"] = max(h["last_at"], at)
    return {k: list(v.values()) for k, v in out.items()}


def _label(etype: str | None) -> str | None:
    return EMERGENCY_LABEL.get(etype, etype) if etype else None


def _summary(row: dict, handlers: list[dict], vehicles: list[dict]) -> dict:
    """One line of the list: who, what, when, and the people who handled it."""
    people = [h for h in handlers if h["role"] not in ("System", "Caller (user app)", "Bike", "Ambulance")]
    crew = [p for v in vehicles if v["stayed"] for p in v["people"]]
    return {
        **{k: row[k] for k in ("id", "code", "status", "priority", "source", "created_at", "closed_at", "outcome", "description",
                               "patient_name", "patient_age", "patient_age_approx", "patient_sex", "patient_phone", "caller_name",
                               "caller_phone", "area", "ward", "bike_code", "ambulance_code", "hospital_name")},
        "emergency_type": row["emergency_type"], "emergency": _label(row["emergency_type"]),
        "handled_by": [f"{h['name']} ({h['role']})" for h in people] + crew,
    }


def list_records(date_from: str | None, date_to: str | None, q: str | None, status: str | None, priority: str | None,
                 page: int = 1, page_size: int = 50) -> dict:
    where, args, public = _filters(date_from, date_to, q, status, priority)
    total = _one(f"SELECT COUNT(*) AS n FROM cases c WHERE {where}", tuple(args))["n"]
    rows = _all(_LIST_SELECT + f" WHERE {where} ORDER BY c.created_at DESC, c.id DESC LIMIT ? OFFSET ?",
                (*args, page_size, (page - 1) * page_size))
    handlers, vehicles = _handlers(rows), _vehicles([r["id"] for r in rows])
    return {"filters": public, "total": total, "page": page, "page_size": page_size,
            "items": [_summary(r, handlers.get(r["id"], []), vehicles.get(r["id"], [])) for r in rows]}


def get_record(case_id: int) -> dict:
    """The whole record: the request as staff see it (patient, clinical details, timeline), the chat, every vehicle and the
    people on it, and everyone who handled it."""
    case = svc.get_case(case_id)  # NotFound for a deleted request
    case["emergency"] = _label(case.get("emergency_type"))
    case["handlers"] = _handlers([case]).get(case_id, [])
    case["vehicles"] = _vehicles([case_id]).get(case_id, [])
    case["chat"] = svc.chat_messages(case_id)
    return case


def printed(case_id: int, actor: str) -> dict:
    """An admin printed (or saved as PDF) one record: logged like a CSV export."""
    row = _one("SELECT code FROM cases WHERE id = ? AND deleted_at IS NULL", (case_id,))
    if not row:
        raise svc.NotFound(f"Case {case_id} not found")
    with svc._tx():
        log_export(actor, f"patient_record/{row['code']}", {"case": row["code"]}, 1)
    return {"logged": True}


# ---------------------------------------------------------------- CSV

def _ist(iso: str | None) -> str:
    return parse_iso(iso).astimezone(IST).strftime("%d-%m-%Y %H:%M:%S") if iso else ""


def _age(row: dict) -> str:
    if row["patient_age"] is None:
        return ""
    return f"about {row['patient_age']}" if row["patient_age_approx"] else str(row["patient_age"])


COLUMNS = (
    "Request", "Raised (IST)", "Closed (IST)", "Status", "Outcome", "Priority", "Emergency", "What the caller said",
    "Patient", "Age", "Sex", "Patient phone", "Conditions", "Allergies", "Caller", "Caller phone", "Raised from",
    "Area", "Ward", "Latitude", "Longitude", "Doctor's decision", "Doctor's note", "Bike", "Ambulance", "People on the vehicles",
    "Hospital", "Assessment", "Latest vitals", "Medical guidance", "Injuries marked", "Treatment updates", "Outcome note",
    "Feedback", "Handled by",
)


def _vitals_text(v: dict | None) -> str:
    if not v:
        return ""
    parts = [("pulse", v["pulse"]), ("BP", f"{v['bp_systolic']}/{v['bp_diastolic']}" if v["bp_systolic"] else None), ("SpO2", v["spo2"]),
             ("resp", v["resp_rate"]), ("temp °C", v["temperature_c"]), ("AVPU", v["avpu"]), ("glucose", v["glucose_mgdl"])]
    return f"{_ist(v['taken_at'])}: " + ", ".join(f"{k} {x}" for k, x in parts if x is not None)


def export_csv(actor: str, date_from: str | None, date_to: str | None, q: str | None, status: str | None, priority: str | None) -> tuple[str, str]:
    """Every matching record (up to EXPORT_LIMIT, newest first), one row each, with the clinical details and who handled
    it. Logged in the export log with the filters and the row count. Returns (csv text, file name)."""
    where, args, public = _filters(date_from, date_to, q, status, priority)
    rows = _all(_LIST_SELECT + f" WHERE {where} ORDER BY c.created_at DESC, c.id DESC LIMIT ?", (*args, EXPORT_LIMIT))
    ids = [r["id"] for r in rows]
    handlers, vehicles = _handlers(rows), _vehicles(ids)
    by_case = lambda sql: _group(sql, ids)  # noqa: E731
    vitals = by_case("SELECT * FROM case_vitals WHERE case_id IN ({}) ORDER BY taken_at DESC, id DESC")
    guidance = by_case("SELECT case_id, text, at FROM case_guidance WHERE case_id IN ({}) ORDER BY at, id")
    injuries = by_case("SELECT case_id, region, finding, note FROM case_body_marks WHERE removed_at IS NULL AND case_id IN ({}) ORDER BY at, id")
    treatment = by_case("SELECT case_id, status, text, at FROM treatment_updates WHERE case_id IN ({}) ORDER BY at, id")
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLUMNS)
    for r in rows:
        cid, vs = r["id"], vehicles.get(r["id"], [])
        w.writerow([_cell(x) for x in (
            r["code"], _ist(r["created_at"]), _ist(r["closed_at"]), r["status"].replace("_", " ").lower(),
            svc.OUTCOMES.get(r["outcome"], r["outcome"] or ""), r["priority"], _label(r["emergency_type"]) or "", r["description"],
            r["patient_name"] or "", _age(r), _SEX.get(r["patient_sex"], ""), r["patient_phone"] or "", r["patient_conditions"] or "",
            r["patient_allergies"] or "", r["caller_name"] or "", r["caller_phone"] or "", "Phone call" if r["source"] == "CALL" else "App",
            r["area"] or "", r["ward"] or "", r["lat"], r["lng"], (r["doctor_decision"] or "").lower(), r["doctor_decision_note"] or "",
            r["bike_code"] or "", r["ambulance_code"] or "",
            "; ".join(f"{v['code']}: {', '.join(v['people']) or 'nobody recorded'}" for v in vs if v["stayed"]),
            r["hospital_name"] or "", r["assessment_note"] or "", _vitals_text((vitals.get(cid) or [None])[0]),
            " | ".join(f"{_ist(g['at'])} {g['text']}" for g in guidance.get(cid, [])),
            "; ".join(f"{m['region']} {m['finding']}{': ' + m['note'] if m['note'] else ''}".replace("_", " ").lower() for m in injuries.get(cid, [])),
            " | ".join(f"{_ist(t['at'])} {t['status'].replace('_', ' ').lower()}{': ' + t['text'] if t['text'] else ''}" for t in treatment.get(cid, [])),
            r["outcome_note"] or "", f"{r['feedback_rating']}/5 {r['feedback_comment'] or ''}".strip() if r["feedback_rating"] else "",
            "; ".join(f"{h['name']} ({h['role']}): {', '.join(h['did'])}" for h in handlers.get(cid, []) if h["role"] != "System"),
        )])
    with svc._tx():
        log_export(actor, "patient_records", public, len(rows))
    return out.getvalue(), f"patient-records-{public['from']}-to-{public['to']}.csv"


def _group(sql: str, ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    if ids:
        for r in _all(sql.format(", ".join("?" * len(ids))), tuple(ids)):
            out.setdefault(r["case_id"], []).append(r)
    return out

