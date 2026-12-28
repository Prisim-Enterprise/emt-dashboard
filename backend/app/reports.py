"""Reports and the audit-log feed. All SQL for them lives here (beside services.py and master.py), so moving to
PostgreSQL replaces one layer.

Every report is returned in one shape, so the dashboard has one table renderer and the CSV export has one writer, and
the two can never disagree:

    {"report": "tat", "title": ..., "filters": {...}, "generated_at": ..., "notes": [...],
     "tables": [{"name", "title", "columns": [{"key", "label", "link"?}], "rows": [{...}]}]}

Rules that hold for all of them:
* Dates are IST days (inclusive) on the way in and on screen; stored times stay UTC. The default period is the last 7 days.
* A case-based report looks at the cases *created* in the period (and filtered by division, area and priority); the
  pre-alerts, outcomes and feedback of those cases follow them. Busy time and coverage gaps are measured in the period itself.
* Counts, times and case codes only. No patient names, phones, vitals or clinical notes ever enter a report.
  Feedback comments are included only when the caller may view clinical data.
"""

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .db import conn, now_iso, parse_iso
from .privacy import redact_event_note
from .services import BadRequest, NotFound, _all, _one, load_rules

IST = timezone(timedelta(hours=5, minutes=30))
PRIORITIES = ("CRITICAL", "HIGH", "NORMAL")
FINAL_STATUSES = ("CLOSED", "CLOSED_NO_TRANSPORT", "CANCELLED", "DUPLICATE")
MAX_DAYS = 800
LIST_LIMIT = 500


# ---------------------------------------------------------------- filters and small helpers

@dataclass
class Filters:
    date_from: date
    date_to: date          # inclusive, IST
    division_id: int | None = None
    area_id: int | None = None
    priority: str | None = None

    @property
    def start(self) -> datetime:
        return datetime.combine(self.date_from, datetime.min.time(), tzinfo=IST).astimezone(timezone.utc)

    @property
    def end(self) -> datetime:  # exclusive
        return datetime.combine(self.date_to + timedelta(days=1), datetime.min.time(), tzinfo=IST).astimezone(timezone.utc)

    def public(self) -> dict:
        return {"from": self.date_from.isoformat(), "to": self.date_to.isoformat(), "division_id": self.division_id,
                "area_id": self.area_id, "priority": self.priority}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def today_ist() -> date:
    return parse_iso(now_iso()).astimezone(IST).date()


def _parse_day(value: str | None, what: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise BadRequest(f"{what} must look like 2026-12-31") from e


def parse_filters(date_from: str | None, date_to: str | None, division_id: int | None = None, area_id: int | None = None,
                  priority: str | None = None) -> Filters:
    to = _parse_day(date_to, "'to'") or today_ist()
    frm = _parse_day(date_from, "'from'") or (to - timedelta(days=6))
    if frm > to:
        raise BadRequest("'from' must not be after 'to'")
    if (to - frm).days >= MAX_DAYS:
        raise BadRequest(f"Choose a period of at most {MAX_DAYS} days")
    if priority and priority not in PRIORITIES:
        raise BadRequest("priority must be CRITICAL, HIGH or NORMAL")
    return Filters(frm, to, division_id, area_id, priority)


def _where(f: Filters, alias: str = "c", dates: bool = True) -> tuple[str, list]:
    """SQL condition and arguments selecting the cases this report looks at."""
    where, args = [f"{alias}.deleted_at IS NULL"], []  # a request an admin deleted is in no report
    if dates:
        where += [f"{alias}.created_at >= ?", f"{alias}.created_at < ?"]
        args += [_iso(f.start), _iso(f.end)]
    if f.area_id is not None:
        where.append(f"{alias}.area_id = ?")
        args.append(f.area_id)
    if f.division_id is not None:
        where.append(f"{alias}.area_id IN (SELECT id FROM areas WHERE division_id = ?)")
        args.append(f.division_id)
    if f.priority:
        where.append(f"{alias}.priority = ?")
        args.append(f.priority)
    return (" AND ".join(where) or "1=1"), args


def minutes_between(a: str, b: str) -> float:
    return (parse_iso(b) - parse_iso(a)).total_seconds() / 60


def median(values: list[float]) -> float | None:
    if not values:
        return None
    v = sorted(values)
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile: the smallest value that at least p percent of the values are at or below."""
    if not values:
        return None
    v = sorted(values)
    return v[max(1, math.ceil(p / 100 * len(v))) - 1]


def _r(x: float | None, digits: int = 1) -> float | None:
    return None if x is None else round(x, digits)


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def ist_day(iso: str) -> str:
    return parse_iso(iso).astimezone(IST).date().isoformat()


def _hhmm(hour: float) -> str:
    h, m = divmod(round(hour * 60), 60)
    return f"{h % 24:02d}:{m:02d}"


def shifts() -> list[dict]:
    """The three shifts from the settings (IST hours), each running to the next one's start; the last wraps past midnight."""
    s = {r["key"]: r["value"] for r in _all("SELECT key, value FROM settings WHERE key LIKE 'shift%_start_hour'")}
    starts = [s.get("shift1_start_hour", 6), s.get("shift2_start_hour", 14), s.get("shift3_start_hour", 22)]
    ends = [starts[1], starts[2], starts[0]]
    return [{"name": f"{_hhmm(a)}-{_hhmm(b)}", "start": a, "end": b} for a, b in zip(starts, ends)]


def shift_of(iso: str, table: list[dict]) -> str:
    local = parse_iso(iso).astimezone(IST)
    hour = local.hour + local.minute / 60 + local.second / 3600
    for sh in table[:2]:
        if sh["start"] <= hour < sh["end"]:
            return sh["name"]
    return table[2]["name"]  # from the third start past midnight up to the first start


def _table(name: str, title: str, columns: list[tuple], rows: list[dict]) -> dict:
    """columns: (key, label) or (key, label, link) where link "case" makes the cell open the case (the row has case_id)."""
    return {"name": name, "title": title, "rows": rows,
            "columns": [{"key": c[0], "label": c[1], **({"link": c[2]} if len(c) > 2 else {})} for c in columns]}


def _report(name: str, title: str, f: Filters, tables: list[dict], notes: list[str]) -> dict:
    return {"report": name, "title": title, "filters": f.public(), "generated_at": now_iso(), "notes": notes, "tables": tables}


def _cases(f: Filters, extra: str = "") -> list[dict]:
    where, a = _where(f)
    return _all(
        "SELECT c.id, c.code, c.status, c.priority, c.created_at, c.closed_at, c.area_id, c.hospital_id, c.outcome, "
        "c.feedback_rating, c.feedback_comment, c.feedback_at, c.emergency_type, c.auto_priority, ar.name AS area "
        "FROM cases c LEFT JOIN areas ar ON ar.id = c.area_id "
        f"WHERE {where}" + (f" AND {extra}" if extra else "") + " ORDER BY c.created_at, c.id",
        tuple(a),
    )


def _plain_events(f: Filters, statuses: tuple[str, ...]) -> dict[int, list[tuple[str, str]]]:
    """case id -> [(status, time)] in order, for plain status changes to `statuses` on this report's cases. Events that only
    annotate a case (patient details, clinical notes, priority changes...) keep the status and are left out."""
    where, a = _where(f)
    marks = ",".join("?" * len(statuses))
    out: dict[int, list[tuple[str, str]]] = {}
    for r in _all(
        "SELECT e.case_id, e.to_status, e.at FROM case_events e JOIN cases c ON c.id = e.case_id "
        f"WHERE {where} AND e.to_status IN ({marks}) AND (e.from_status IS NULL OR e.from_status != e.to_status) "
        "ORDER BY e.case_id, e.id",
        (*a, *statuses),
    ):
        out.setdefault(r["case_id"], []).append((r["to_status"], r["at"]))
    return out


def _first(events: list[tuple[str, str]], *statuses: str, after: str | None = None) -> str | None:
    for status, at in events:
        if status in statuses and (after is None or at >= after):
            return at
    return None


# ---------------------------------------------------------------- turnaround times

STAGES = [
    ("sos_triage", "SOS to triage"),
    ("triage_bike", "Triage to bike assigned"),
    ("bike_scene", "Bike assigned to on scene"),
    ("scene_ambulance", "On scene to ambulance assigned"),
    ("ambulance_pickup", "Ambulance assigned to pickup"),
    ("pickup_hospital", "Pickup to at hospital"),
    ("hospital_handover", "At hospital to handed over"),
    ("sos_closure", "SOS to closure"),
]


def stage_minutes(created_at: str, closed_at: str | None, ev: list[tuple[str, str]]) -> dict[str, float]:
    """The minutes of each stage this case went through. A stage whose start or end never happened is left out."""
    t = lambda *s, after=None: _first(ev, *s, after=after)  # noqa: E731
    triaged, bike, scene = t("TRIAGED"), t("BIKE_ASSIGNED"), t("BIKE_ON_SCENE")
    amb = t("AMBULANCE_ASSIGNED")
    amb_after_scene = t("AMBULANCE_ASSIGNED", after=scene) if scene else None  # an ambulance asked for from the scene
    pairs = {
        "sos_triage": (created_at, triaged), "triage_bike": (triaged, bike), "bike_scene": (bike, scene),
        "scene_ambulance": (scene, amb_after_scene), "ambulance_pickup": (amb, t("PATIENT_PICKED_UP")),
        "pickup_hospital": (t("PATIENT_PICKED_UP"), t("AT_HOSPITAL")), "hospital_handover": (t("AT_HOSPITAL"), t("HANDED_OVER")),
        "sos_closure": (created_at, closed_at),
    }
    out = {}
    for key, (a, b) in pairs.items():
        if a and b and b >= a:
            out[key] = minutes_between(a, b)
    return out


def tat_report(f: Filters) -> dict:
    cases = _cases(f, "c.status IN ('CLOSED', 'CLOSED_NO_TRANSPORT')")
    events = _plain_events(f, ("TRIAGED", "BIKE_ASSIGNED", "BIKE_ON_SCENE", "AMBULANCE_ASSIGNED", "PATIENT_PICKED_UP", "AT_HOSPITAL", "HANDED_OVER"))
    samples: dict[str, list[float]] = {k: [] for k, _ in STAGES}
    for c in cases:
        for key, m in stage_minutes(c["created_at"], c["closed_at"], events.get(c["id"], [])).items():
            samples[key].append(m)
    rows = [{"stage": label, "cases": len(samples[k]), "median_min": _r(median(samples[k]), 2), "p90_min": _r(percentile(samples[k], 90), 2)}
            for k, label in STAGES]
    return _report("tat", "Turnaround times", f, [_table(
        "stages", "Turnaround time per stage (minutes)",
        [("stage", "Stage"), ("cases", "Cases"), ("median_min", "Median (min)"), ("p90_min", "90th percentile (min)")], rows)],
        [f"Closed cases created in the period: {len(cases)}. A case counts in a stage only if both ends of the stage happened.",
         "The first time a case reached each status is used. 90th percentile is the nearest-rank value."])


# ---------------------------------------------------------------- SLA compliance

def sla_report(f: Filters) -> dict:
    rules, table = load_rules(), shifts()
    cases = _cases(f, "c.status NOT IN ('CANCELLED', 'DUPLICATE')")
    events = _plain_events(f, ("BIKE_ASSIGNED", "AMBULANCE_ASSIGNED", "BIKE_ON_SCENE", "PATIENT_PICKED_UP"))
    now = now_iso()
    groups: dict[str, dict[str, dict]] = {"priority": {}, "area": {}, "shift": {}}
    breaches = []
    for c in cases:
        ev = events.get(c["id"], [])
        target = rules["sla"].get(c["priority"]) or rules["sla"]["NORMAL"]
        reached = {"assign": _first(ev, "BIKE_ASSIGNED", "AMBULANCE_ASSIGNED"), "on_scene": _first(ev, "BIKE_ON_SCENE", "PATIENT_PICKED_UP")}
        limits = {"assign": target["assign_min"], "on_scene": target["on_scene_min"]}
        active = c["closed_at"] is None
        shift = shift_of(c["created_at"], table)
        keys = {"priority": c["priority"], "area": c["area"] or "No area", "shift": shift}
        for stage in ("assign", "on_scene"):
            if reached[stage]:
                actual = minutes_between(c["created_at"], reached[stage])
            elif active and minutes_between(c["created_at"], now) > limits[stage]:
                actual = minutes_between(c["created_at"], now)  # still waiting and already over the target
            else:
                continue  # the stage never happened (case closed without it) or is still within its target: not counted yet
            breached = actual > limits[stage]
            for kind, key in keys.items():
                g = groups[kind].setdefault(key, {"cases": set(), "assign_met": 0, "assign_breached": 0, "on_scene_met": 0, "on_scene_breached": 0})
                g["cases"].add(c["id"])
                g[f"{stage}_{'breached' if breached else 'met'}"] += 1
            if breached:
                breaches.append({"case_id": c["id"], "code": c["code"], "area": c["area"] or "No area", "priority": c["priority"], "shift": shift,
                                 "stage": "SOS to assigned" if stage == "assign" else "SOS to on scene", "target_min": limits[stage],
                                 "actual_min": _r(actual, 2), "minutes_over": _r(actual - limits[stage], 2), "created_at": c["created_at"]})

    def rows(kind: str, label: str, order: list[str] | None = None) -> list[dict]:
        keys = order if order is not None else sorted(groups[kind])
        out = []
        for k in keys:
            g = groups[kind].get(k) or {"cases": set(), "assign_met": 0, "assign_breached": 0, "on_scene_met": 0, "on_scene_breached": 0}
            out.append({label: k, "cases": len(g["cases"]), "assign_met": g["assign_met"], "assign_breached": g["assign_breached"],
                        "assign_met_pct": _pct(g["assign_met"], g["assign_met"] + g["assign_breached"]),
                        "on_scene_met": g["on_scene_met"], "on_scene_breached": g["on_scene_breached"],
                        "on_scene_met_pct": _pct(g["on_scene_met"], g["on_scene_met"] + g["on_scene_breached"])})
        return out

    def cols(first: tuple) -> list[tuple]:
        return [first, ("cases", "Cases"), ("assign_met", "Assign met"), ("assign_breached", "Assign breached"), ("assign_met_pct", "Assign met %"),
                ("on_scene_met", "On scene met"), ("on_scene_breached", "On scene breached"), ("on_scene_met_pct", "On scene met %")]

    breaches.sort(key=lambda b: (-b["minutes_over"], b["code"]))
    notes = [f"Cases created in the period, not cancelled or duplicates: {len(cases)}. A case is counted for a stage once the stage happened, or when it is "
             "still waiting and already past its target. Targets are the current SLA rules for the case's priority.",
             "Shifts (IST) from the settings: " + ", ".join(s["name"] for s in table) + " (placeholder hours, to be confirmed)."]
    if len(breaches) > LIST_LIMIT:
        notes.append(f"Showing the {LIST_LIMIT} worst of {len(breaches)} breaches.")
    return _report("sla", "SLA compliance", f, [
        _table("by_priority", "By priority", cols(("priority", "Priority")), rows("priority", "priority", list(PRIORITIES))),
        _table("by_area", "By area", cols(("area", "Area")), rows("area", "area")),
        _table("by_shift", "By shift (IST)", cols(("shift", "Shift")), rows("shift", "shift", [s["name"] for s in table])),
        _table("breaches", "Breached cases", [("code", "Case", "case"), ("area", "Area"), ("priority", "Priority"), ("shift", "Shift"), ("stage", "Stage"),
                                              ("target_min", "Target (min)"), ("actual_min", "Actual (min)"), ("minutes_over", "Minutes over")],
               breaches[:LIST_LIMIT]),
    ], notes)


# ---------------------------------------------------------------- case volume

def _volume_row(key: str, label: str, bucket: dict) -> dict:
    return {label: key, "total": bucket["total"], "critical": bucket["CRITICAL"], "high": bucket["HIGH"], "normal": bucket["NORMAL"],
            "closed": bucket["CLOSED"], "closed_no_transport": bucket["CLOSED_NO_TRANSPORT"], "cancelled": bucket["CANCELLED"],
            "duplicate": bucket["DUPLICATE"], "open": bucket["open"]}


def _prioritisation_table(f: Filters) -> dict:
    """How many cases the rules prioritised and how often dispatch changed the suggestion. Counts only; no emergency types."""
    cases = _cases(f)
    where, a = _where(f)
    by_kind: dict[str, set[int]] = {"PRIORITY_OVERRIDE": set(), "PRIORITY_CONFIRMED": set()}
    for r in _all(
        "SELECT DISTINCT e.case_id, e.kind FROM case_events e JOIN cases c ON c.id = e.case_id "
        f"WHERE {where} AND e.kind IN ('PRIORITY_OVERRIDE', 'PRIORITY_CONFIRMED')", tuple(a),
    ):
        by_kind[r["kind"]].add(r["case_id"])
    auto = [c for c in cases if c["auto_priority"]]
    changed = [c for c in auto if c["id"] in by_kind["PRIORITY_OVERRIDE"]]
    confirmed = [c for c in auto if c["id"] not in by_kind["PRIORITY_OVERRIDE"] and c["id"] in by_kind["PRIORITY_CONFIRMED"]]
    pending = len(auto) - len(changed) - len(confirmed)
    n = len(cases)
    row = lambda label, count, base: {"measure": label, "cases": count, "share_pct": _pct(count, base)}  # noqa: E731
    return _table("prioritisation", "Prioritisation: automatic and manual", [("measure", "Measure"), ("cases", "Cases"), ("share_pct", "Share %")], [
        row("Cases created (share of all cases)", n, n),
        row("Prioritised automatically (of all cases)", len(auto), n),
        row("Confirmed by dispatch, unchanged (of auto)", len(confirmed), len(auto)),
        row("Changed by dispatch (of auto)", len(changed), len(auto)),
        row("Not yet reviewed by dispatch (of auto)", pending, len(auto)),
        row("No emergency type, triaged by hand (of all cases)", sum(1 for c in cases if not c["auto_priority"]), n),
    ])


def volume_report(f: Filters) -> dict:
    empty = lambda: {"total": 0, "CRITICAL": 0, "HIGH": 0, "NORMAL": 0, "CLOSED": 0, "CLOSED_NO_TRANSPORT": 0, "CANCELLED": 0, "DUPLICATE": 0, "open": 0}  # noqa: E731
    days = {(f.date_from + timedelta(days=i)).isoformat(): empty() for i in range((f.date_to - f.date_from).days + 1)}
    areas: dict[str, dict] = {}
    total = empty()
    for c in _cases(f):
        for bucket in (days[ist_day(c["created_at"])], areas.setdefault(c["area"] or "No area", empty()), total):
            bucket["total"] += 1
            bucket[c["priority"]] += 1
            bucket[c["status"] if c["status"] in FINAL_STATUSES else "open"] += 1
    cols = lambda first: [first, ("total", "Cases"), ("critical", "Critical"), ("high", "High"), ("normal", "Normal"), ("closed", "Closed"),  # noqa: E731
                          ("closed_no_transport", "Closed, no transport"), ("cancelled", "Cancelled"), ("duplicate", "Duplicate"), ("open", "Still open")]
    return _report("volume", "Case volume", f, [
        _table("totals", "Total", cols(("period", "Period")), [_volume_row(f"{f.date_from} to {f.date_to}", "period", total)]),
        _prioritisation_table(f),
        _table("by_day", "Cases per day (IST)", cols(("date", "Date")), [_volume_row(d, "date", b) for d, b in days.items()]),
        _table("by_area", "Cases per area", cols(("area", "Area")), [_volume_row(a, "area", b) for a, b in sorted(areas.items())]),
    ], ["Cases created in the period. The status columns are each case's current status; 'Still open' is everything not yet finished."])


# ---------------------------------------------------------------- resource use

def _overlap_minutes(start: str, end: str | None, win_start: datetime, win_end: datetime) -> float:
    s = max(parse_iso(start), win_start)
    e = min(parse_iso(end) if end else win_end, win_end)
    return max(0.0, (e - s).total_seconds() / 60)


def resources_report(f: Filters) -> dict:
    now = parse_iso(now_iso())
    win_start, win_end = f.start, min(f.end, now)
    period_min = max(0.0, (win_end - win_start).total_seconds() / 60)
    where, a = _where(f, "c", dates=False)
    per: dict[int, dict] = {}

    def slot(rid: int, code: str, kind: str, area: str | None) -> dict:
        return per.setdefault(rid, {"code": code, "type": kind, "area": area, "cases": set(), "busy": 0.0, "declines": 0, "timeouts": 0})

    for r in _all(
        "SELECT r.id AS rid, r.code, r.type, ar.name AS area, ra.case_id, ra.started_at, ra.ended_at FROM responder_assignments ra "
        "JOIN responders r ON r.id = ra.responder_id JOIN cases c ON c.id = ra.case_id LEFT JOIN areas ar ON ar.id = r.area_id "
        f"WHERE ra.started_at < ? AND (ra.ended_at IS NULL OR ra.ended_at > ?) AND {where}",
        (_iso(win_end), _iso(win_start), *a),
    ):
        s = slot(r["rid"], r["code"], r["type"], r["area"])
        s["cases"].add(r["case_id"])
        s["busy"] += _overlap_minutes(r["started_at"], r["ended_at"], win_start, win_end)
    for r in _all(
        "SELECT r.id AS rid, r.code, r.type, ar.name AS area, t.reason FROM case_tried_responders t "
        "JOIN responders r ON r.id = t.responder_id JOIN cases c ON c.id = t.case_id LEFT JOIN areas ar ON ar.id = r.area_id "
        f"WHERE t.at >= ? AND t.at < ? AND {where}",
        (_iso(f.start), _iso(f.end), *a),
    ):
        s = slot(r["rid"], r["code"], r["type"], r["area"])
        s["declines" if r["reason"] == "DECLINED" else "timeouts"] += 1
    rows = [{"code": s["code"], "type": s["type"].title(), "area": s["area"], "cases_handled": len(s["cases"]), "busy_min": _r(s["busy"], 2),
             "busy_share_pct": _pct(s["busy"], period_min), "declines": s["declines"], "timeouts": s["timeouts"]}
            for s in sorted(per.values(), key=lambda s: (s["type"], s["code"]))]

    gap_where, ga = [], []
    if f.area_id is not None:
        gap_where.append("g.area_id = ?")
        ga.append(f.area_id)
    if f.division_id is not None:
        gap_where.append("ar.division_id = ?")
        ga.append(f.division_id)
    gaps: dict[str, dict] = {}
    for g in _all(
        "SELECT g.*, ar.name AS area FROM coverage_gaps g JOIN areas ar ON ar.id = g.area_id "
        "WHERE g.started_at < ? AND (g.ended_at IS NULL OR g.ended_at > ?)" + "".join(f" AND {w}" for w in gap_where) + " ORDER BY g.started_at",
        (_iso(win_end), _iso(win_start), *ga),
    ):
        m = _overlap_minutes(g["started_at"], g["ended_at"], win_start, win_end)
        s = gaps.setdefault(g["area"], {"gaps": 0, "total": 0.0, "longest": 0.0, "lowest": g["lowest_available"], "required": g["min_required"], "open": False})
        s["gaps"] += 1
        s["total"] += m
        s["longest"] = max(s["longest"], m)
        s["lowest"] = min(s["lowest"], g["lowest_available"])
        s["required"] = g["min_required"]
        s["open"] = s["open"] or g["ended_at"] is None
    gap_rows = [{"area": area, "gaps": s["gaps"], "total_min": _r(s["total"], 2), "longest_min": _r(s["longest"], 2), "lowest_available": s["lowest"],
                 "min_required": s["required"], "still_below": "yes" if s["open"] else "no"} for area, s in sorted(gaps.items())]
    return _report("resources", "Resource use", f, [
        _table("responders", "Bikes and ambulances", [("code", "Vehicle"), ("type", "Type"), ("area", "Home area"), ("cases_handled", "Cases handled"),
                                                     ("busy_min", "Busy (min)"), ("busy_share_pct", "Share of period busy %"), ("declines", "Declines"),
                                                     ("timeouts", "No answer / timeouts")], rows),
        _table("coverage_gaps", "Areas below the minimum bike count", [("area", "Area"), ("gaps", "Times"), ("total_min", "Total time below (min)"),
                                                                       ("longest_min", "Longest (min)"), ("lowest_available", "Lowest bikes free"),
                                                                       ("min_required", "Minimum"), ("still_below", "Still below")], gap_rows),
    ], ["Busy time counts from assignment to release and is cut to the period. Assignments and coverage gaps are recorded from the day this "
        "feature was added, so earlier periods show nothing. Coverage is sampled by the escalation pass.",
        "Declines and timeouts are for the cases created in the period."])


# ---------------------------------------------------------------- hospitals

def hospitals_report(f: Filters) -> dict:
    where, a = _where(f)
    per: dict[int, dict] = {}

    def slot(hid: int, name: str) -> dict:
        return per.setdefault(hid, {"name": name, "sent": 0, "accepted": 0, "NO_BEDS": 0, "NO_SPECIALIST": 0, "OTHER": 0, "unanswered": 0, "times": [], "handovers": 0})

    for p in _all(
        "SELECT h.id AS hid, h.name, p.decline_reason, p.sent_at, p.responded_at FROM hospital_prealerts p JOIN hospitals h ON h.id = p.hospital_id "
        f"JOIN cases c ON c.id = p.case_id WHERE {where}", tuple(a),
    ):
        s = slot(p["hid"], p["name"])
        s["sent"] += 1
        if not p["responded_at"]:
            s["unanswered"] += 1
            continue
        s["times"].append(minutes_between(p["sent_at"], p["responded_at"]))
        if p["decline_reason"]:
            s[p["decline_reason"]] += 1
        else:
            s["accepted"] += 1
    for h in _all(
        "SELECT h.id AS hid, h.name, COUNT(*) AS n FROM cases c JOIN hospitals h ON h.id = c.hospital_id "
        f"WHERE {where} AND EXISTS (SELECT 1 FROM case_events e WHERE e.case_id = c.id AND e.to_status = 'HANDED_OVER' "
        "AND (e.from_status IS NULL OR e.from_status != e.to_status)) GROUP BY h.id", tuple(a),
    ):
        slot(h["hid"], h["name"])["handovers"] = h["n"]
    rows = [{"hospital": s["name"], "sent": s["sent"], "accepted": s["accepted"], "declined": s["NO_BEDS"] + s["NO_SPECIALIST"] + s["OTHER"],
             "declined_no_beds": s["NO_BEDS"], "declined_no_specialist": s["NO_SPECIALIST"], "declined_other": s["OTHER"], "not_answered": s["unanswered"],
             "median_response_min": _r(median(s["times"]), 2), "handovers": s["handovers"]} for s in sorted(per.values(), key=lambda s: s["name"])]
    return _report("hospitals", "Hospitals", f, [_table(
        "hospitals", "Pre-alerts and handovers per hospital",
        [("hospital", "Hospital"), ("sent", "Pre-alerts sent"), ("accepted", "Accepted"), ("declined", "Declined"), ("declined_no_beds", "No beds"),
         ("declined_no_specialist", "No specialist"), ("declined_other", "Other reason"), ("not_answered", "Not answered"),
         ("median_response_min", "Median response (min)"), ("handovers", "Handovers")], rows)],
        ["Pre-alerts and handovers of the cases created in the period. 'Not answered' includes pre-alerts cancelled before an answer."])


# ---------------------------------------------------------------- outcomes and feedback

def outcomes_report(f: Filters, clinical: bool) -> dict:
    from .services import OUTCOMES  # the fixed outcome list
    cases = _cases(f)
    counts: dict[str, int] = {}
    for c in cases:
        if c["outcome"]:
            counts[c["outcome"]] = counts.get(c["outcome"], 0) + 1
    total = sum(counts.values())
    outcome_rows = [{"outcome": k.replace("_", " ").capitalize(), "cases": counts[k], "share_pct": _pct(counts[k], total)}
                    for k in list(OUTCOMES) + sorted(set(counts) - set(OUTCOMES)) if k in counts]
    rated = [c for c in cases if c["feedback_rating"]]
    by_area: dict[str, list[int]] = {}
    by_day: dict[str, list[int]] = {}
    for c in rated:
        by_area.setdefault(c["area"] or "No area", []).append(c["feedback_rating"])
        by_day.setdefault(ist_day(c["feedback_at"] or c["created_at"]), []).append(c["feedback_rating"])
    avg = lambda xs: _r(sum(xs) / len(xs), 2)  # noqa: E731
    low = [{"case_id": c["id"], "code": c["code"], "area": c["area"] or "No area", "rating": c["feedback_rating"], "feedback_at": c["feedback_at"],
            **({"comment": c["feedback_comment"]} if clinical else {})} for c in rated if c["feedback_rating"] <= 2]
    low.sort(key=lambda r: (r["feedback_at"] or "", r["code"]), reverse=True)
    low_cols = [("code", "Case", "case"), ("area", "Area"), ("rating", "Rating"), ("feedback_at", "Recorded (UTC)")] + ([("comment", "Comment")] if clinical else [])
    notes = ["Outcomes and feedback of the cases created in the period."]
    if not clinical:
        notes.append("Feedback comments are shown only to roles that can view clinical data.")
    return _report("outcomes", "Outcomes and feedback", f, [
        _table("outcomes", "Cases per outcome", [("outcome", "Outcome"), ("cases", "Cases"), ("share_pct", "Share %")], outcome_rows),
        _table("rating_by_area", "Feedback by area", [("area", "Area"), ("ratings", "Ratings"), ("average", "Average rating")],
               [{"area": k, "ratings": len(v), "average": avg(v)} for k, v in sorted(by_area.items())]),
        _table("rating_by_day", "Feedback by day (IST)", [("date", "Date"), ("ratings", "Ratings"), ("average", "Average rating")],
               [{"date": k, "ratings": len(v), "average": avg(v)} for k, v in sorted(by_day.items())]),
        _table("low_ratings", "Low ratings (1 or 2)", low_cols, low[:LIST_LIMIT]),
    ], notes)


REPORTS = {"tat": tat_report, "sla": sla_report, "volume": volume_report, "resources": resources_report, "hospitals": hospitals_report}


def build(name: str, f: Filters, clinical: bool) -> dict:
    if name == "outcomes":
        return outcomes_report(f, clinical)
    if name not in REPORTS:
        raise NotFound(f"There is no report called {name}")
    return REPORTS[name](f)


# ---------------------------------------------------------------- CSV and the export log

def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _cell(v) -> str:
    if v is None:
        return ""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") and not _is_number(s) else s  # keep a spreadsheet from running text as a formula


def to_csv(report: dict, table: str | None = None) -> tuple[str, int]:
    """The report (or one of its tables) as CSV text, plus the number of data rows. Same rows the screen shows."""
    tables = [t for t in report["tables"] if table in (None, t["name"])]
    if not tables:
        raise NotFound(f"The {report['report']} report has no table called {table}")
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["# " + report["title"], "; ".join(f"{k}={v}" for k, v in report["filters"].items() if v is not None), "days are IST, stored times UTC"])
    rows = 0
    for t in tables:
        w.writerow([])
        w.writerow(["# " + t["title"]])
        w.writerow([c["label"] for c in t["columns"]])
        for r in t["rows"]:
            w.writerow([_cell(r.get(c["key"])) for c in t["columns"]])
            rows += 1
    return out.getvalue(), rows


def log_export(actor: str, report: str, filters: dict, rows: int) -> None:
    conn().execute("INSERT INTO export_log (at, actor, report, filters, row_count) VALUES (?, ?, ?, ?, ?)",
                   (now_iso(), actor, report, json.dumps(filters, sort_keys=True), rows))


# ---------------------------------------------------------------- audit-log feed

AUDIT_TYPES = ("CASE_EVENT", "CONFIG_CHANGE", "LOGIN", "LOGIN_FAILED", "ALERT_ESCALATED", "ALERT_ACKNOWLEDGED", "REPORT_EXPORT", "PATIENT_ACCESS")


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def audit_feed(date_from: str | None, date_to: str | None, actor: str | None, kind: str | None, case_code: str | None,
               page: int, page_size: int, clinical: bool) -> dict:
    """What the system already records, newest first, as one list. Each source is queried on its own index and the
    sources are merged, so a page costs about (page x page_size) rows per source, not the whole history."""
    f = parse_filters(date_from, date_to)
    if kind and kind not in AUDIT_TYPES:
        raise BadRequest(f"type must be one of: {', '.join(AUDIT_TYPES)}")
    start, end = _iso(f.start), _iso(f.end)
    case_id = None
    if case_code:
        row = _one("SELECT id FROM cases WHERE LOWER(code) = LOWER(?)", (case_code.strip(),))
        case_id = row["id"] if row else -1  # an unknown code matches nothing
    take = page * page_size
    items: list[dict] = []
    total = 0

    def actor_sql(col: str) -> tuple[str, list]:
        return (f" AND LOWER({col}) LIKE LOWER(?) ESCAPE '\\'", [_like(actor)]) if actor else ("", [])

    def run(count_sql: str, rows_sql: str, args: list, convert) -> None:
        nonlocal total
        total += _one(count_sql, tuple(args))["n"]
        items.extend(convert(r) for r in _all(rows_sql + " LIMIT ?", (*args, take)))

    if kind in (None, "CASE_EVENT"):
        a_sql, a_args = actor_sql("e.actor")
        c_sql, c_args = ("", []) if case_id is None else (" AND e.case_id = ?", [case_id])
        where = f"e.at >= ? AND e.at < ?{a_sql}{c_sql}"
        run(f"SELECT COUNT(*) AS n FROM case_events e WHERE {where}",
            "SELECT e.id, e.at, e.actor, e.from_status, e.to_status, e.note, e.kind, e.case_id, c.code, c.outcome FROM case_events e "
            f"JOIN cases c ON c.id = e.case_id WHERE {where} ORDER BY e.at DESC, e.id DESC", [start, end, *a_args, *c_args],
            lambda r: _event_item(r, clinical))
    if kind in (None, "CONFIG_CHANGE") and case_id is None:
        a_sql, a_args = actor_sql("actor")
        where = f"at >= ? AND at < ?{a_sql}"
        run(f"SELECT COUNT(*) AS n FROM config_audit WHERE {where}",
            f"SELECT * FROM config_audit WHERE {where} ORDER BY at DESC, id DESC", [start, end, *a_args], _config_item)
    if kind in (None, "LOGIN", "LOGIN_FAILED") and case_id is None:
        a_sql, a_args = actor_sql("username")
        flt = {"LOGIN": " AND success = 1", "LOGIN_FAILED": " AND success = 0"}.get(kind or "", "")
        # Bookkeeping rows for the sign-in limits (reset markers, a code asked for) are not sign-ins: they stay in the table only.
        where = f"at >= ? AND at < ?{a_sql}{flt} AND reason NOT IN ('REGISTRATION_THROTTLE_RESET', 'THROTTLE_RESET', 'CODE_ASKED')"
        run(f"SELECT COUNT(*) AS n FROM auth_events WHERE {where}",
            f"SELECT id, at, username, success, reason, ip FROM auth_events WHERE {where} ORDER BY at DESC, id DESC", [start, end, *a_args], _auth_item)
    for what, col in (("ALERT_ESCALATED", "escalated_at"), ("ALERT_ACKNOWLEDGED", "acknowledged_at")):
        if kind not in (None, what):
            continue
        if what == "ALERT_ESCALATED":  # raised by the system itself
            a_sql, a_args = (" AND 'system:escalation' LIKE LOWER(?) ESCAPE '\\'", [_like(actor)]) if actor else ("", [])
        else:
            a_sql, a_args = actor_sql("a.acknowledged_by")
        c_sql, c_args = ("", []) if case_id is None else (" AND a.case_id = ?", [case_id])
        where = f"a.{col} >= ? AND a.{col} < ?{a_sql}{c_sql}"
        run(f"SELECT COUNT(*) AS n FROM alerts a WHERE {where}",
            f"SELECT a.id, a.{col} AS at, a.alert_type, a.escalation_level, a.acknowledged_by, a.case_id, c.code FROM alerts a "
            f"LEFT JOIN cases c ON c.id = a.case_id WHERE {where} ORDER BY a.{col} DESC, a.id DESC",
            [start, end, *a_args, *c_args], lambda r, what=what: _alert_item(r, what))
    if kind in (None, "REPORT_EXPORT") and case_id is None:
        a_sql, a_args = actor_sql("actor")
        where = f"at >= ? AND at < ?{a_sql}"
        run(f"SELECT COUNT(*) AS n FROM export_log WHERE {where}",
            f"SELECT * FROM export_log WHERE {where} ORDER BY at DESC, id DESC", [start, end, *a_args], _export_item)

    if kind in (None, "PATIENT_ACCESS") and case_id is None:
        a_sql, a_args = actor_sql("actor")
        where = f"at >= ? AND at < ?{a_sql}"
        run(f"SELECT COUNT(*) AS n FROM patient_access_log WHERE {where}",
            f"SELECT * FROM patient_access_log WHERE {where} ORDER BY at DESC, id DESC", [start, end, *a_args], lambda r: _access_item(r, 7, "profile", r["patient_id"]))
        where += " AND action = 'OPENED'"
        run(f"SELECT COUNT(*) AS n FROM record_access_log WHERE {where}",
            f"SELECT * FROM record_access_log WHERE {where} ORDER BY at DESC, id DESC", [start, end, *a_args], lambda r: _access_item(r, 8, "document", r["record_id"]))

    items.sort(key=lambda i: (i["at"], i["_order"]), reverse=True)
    page_items = items[(page - 1) * page_size: page * page_size]
    for i in page_items:
        i.pop("_order")
    return {"items": page_items, "total": total, "page": page, "page_size": page_size, "pages": max(1, math.ceil(total / page_size)), "filters": f.public()}


def _event_item(r: dict, clinical: bool) -> dict:
    note = r["note"] if clinical else redact_event_note(r["kind"], r["to_status"], r["note"], r["outcome"])
    if r["kind"]:
        summary = r["kind"].replace("_", " ").capitalize()
    else:
        summary = f"{r['from_status'] or 'new'} to {r['to_status']}".replace("_", " ").lower().capitalize()
    return {"at": r["at"], "_order": (1, r["id"]), "type": "CASE_EVENT", "actor": r["actor"], "case_id": r["case_id"], "case_code": r["code"],
            "summary": summary, "detail": {"from": r["from_status"], "to": r["to_status"], "kind": r["kind"], "note": note}}


def _config_item(r: dict) -> dict:
    ident = f" {r['entity_id']}" if r["entity_id"] else ""
    return {"at": r["at"], "_order": (2, r["id"]), "type": "CONFIG_CHANGE", "actor": r["actor"], "case_id": None, "case_code": None,
            "summary": f"{r['action'].replace('_', ' ').capitalize()} {r['entity'].replace('_', ' ')}{ident}",
            "detail": {"entity": r["entity"], "entity_id": r["entity_id"], "action": r["action"],
                       "before": json.loads(r["before"]) if r["before"] else None, "after": json.loads(r["after"]) if r["after"] else None}}


def _auth_item(r: dict) -> dict:
    ok = bool(r["success"])
    return {"at": r["at"], "_order": (3, r["id"]), "type": "LOGIN" if ok else "LOGIN_FAILED", "actor": r["username"], "case_id": None, "case_code": None,
            "summary": "Signed in" if ok else f"Failed sign-in: {r['reason'].replace('_', ' ')}", "detail": {"reason": r["reason"], "ip": r["ip"]}}


def _alert_item(r: dict, what: str) -> dict:
    esc = what == "ALERT_ESCALATED"
    return {"at": r["at"], "_order": (4 if esc else 5, r["id"]), "type": what, "actor": "system:escalation" if esc else r["acknowledged_by"],
            "case_id": r["case_id"], "case_code": r["code"],
            "summary": f"{'Escalated' if esc else 'Acknowledged'}: {r['alert_type'].replace('_', ' ').lower()}",
            "detail": {"alert_type": r["alert_type"], "escalation_level": r["escalation_level"]}}


def _export_item(r: dict) -> dict:
    return {"at": r["at"], "_order": (6, r["id"]), "type": "REPORT_EXPORT", "actor": r["actor"], "case_id": None, "case_code": None,
            "summary": f"Exported {r['report']} as CSV", "detail": {"report": r["report"], "filters": json.loads(r["filters"]), "rows": r["row_count"]}}


def _access_item(r: dict, order: int, what: str, ident: str) -> dict:
    """Ids only: the audit log never shows a patient's name."""
    return {"at": r["at"], "_order": (order, r["id"]), "type": "PATIENT_ACCESS", "actor": r["actor"], "case_id": None, "case_code": None,
            "summary": f"Opened a patient {what}", "detail": {"account": r["install_id"], what: ident}}


def audit_csv(feed: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["# Audit log", "; ".join(f"{k}={v}" for k, v in feed["filters"].items() if v is not None), "times in UTC"])
    w.writerow(["Time (UTC)", "Type", "Actor", "Case", "What", "Details"])
    for i in feed["items"]:
        w.writerow([_cell(i["at"]), i["type"], _cell(i["actor"]), i["case_code"] or "", _cell(i["summary"]), _cell(json.dumps(i["detail"], sort_keys=True))])
    return out.getvalue()
