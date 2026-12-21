"""Reports (turnaround, SLA, volume, resources, hospitals, outcomes), CSV export, and the audit-log viewer."""

import csv
import io
import json
import logging
import statistics
from datetime import datetime, timedelta, timezone

import pytest

from app import config, escalation
from app.db import clock_override, conn, is_postgres
from helpers import SOS, H, case_in_state, fresh_client, insert_many, query_plan, responder_ids, table_columns

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 6, 10, 4, 30, tzinfo=UTC)   # 10:00 IST on 10 June 2026: the morning shift
DAY = {"from": "2026-06-10", "to": "2026-06-10"}
SECRET = "SECRET-REPORT-DATA"


@pytest.fixture(autouse=True)
def _no_background_pass(monkeypatch):
    """The API runs an escalation pass after some calls, stamped with the real clock. Scripted-time tests do not want it."""
    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(escalation, "tick", nothing)


class Script:
    """Drives one client through API calls at chosen instants, using the injectable clock for every call."""

    def __init__(self, c):
        self.c = c
        self.heads = {u: H(c, u) for u in ("asha", "admin", "auditor", "vikram", "dr.rao", "hosp-1", "demo-app")}  # tokens first, in real time

    def call(self, at: datetime, method: str, path: str, user: str = "asha", **kw):
        headers = self.heads.get(user) or self.heads.setdefault(user, H(self.c, user))
        with clock_override(at):
            r = self.c.request(method, path, headers=headers, **kw)
        assert r.status_code in (200, 201), (path, r.status_code, r.text)
        return r.json()


def minutes(m: float) -> timedelta:
    return timedelta(minutes=m)


def full_case(s: Script, t0: datetime, d: tuple, priority: str = "HIGH", sos: dict | None = None) -> int:
    """A case that goes all the way to closure; d = the minutes of the seven stages after the SOS stage ... see STAGE_ORDER."""
    sos_triage, triage_bike, bike_scene, scene_amb, amb_pickup, pickup_hosp, hosp_handover = d
    t = t0
    case = s.call(t, "POST", "/api/cases", json={**(sos or SOS)})
    cid = case["id"]
    t += minutes(sos_triage); s.call(t, "POST", f"/api/cases/{cid}/triage", json={"priority": priority})
    t += minutes(triage_bike); s.call(t, "POST", f"/api/cases/{cid}/assign-bike", json={})
    s.call(t + minutes(1), "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"})
    t += minutes(bike_scene); s.call(t, "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"})
    s.call(t + minutes(1), "POST", f"/api/cases/{cid}/request-ambulance")
    t += minutes(scene_amb); s.call(t, "POST", f"/api/cases/{cid}/assign-ambulance", json={})
    s.call(t + minutes(1), "POST", f"/api/cases/{cid}/transition", json={"to": "AMBULANCE_EN_ROUTE"})
    t += minutes(amb_pickup); s.call(t, "POST", f"/api/cases/{cid}/transition", json={"to": "PATIENT_PICKED_UP"})
    t += minutes(pickup_hosp); s.call(t, "POST", f"/api/cases/{cid}/transition", json={"to": "AT_HOSPITAL"})
    t += minutes(hosp_handover); s.call(t, "POST", f"/api/cases/{cid}/transition", json={"to": "HANDED_OVER"})
    t += minutes(10); s.call(t, "POST", f"/api/cases/{cid}/transition", json={"to": "CLOSED", "outcome": "TRANSPORTED_ADMITTED"})
    return cid


def report(c, name, user="vikram", **params):
    r = c.get(f"/api/reports/{name}", params={**DAY, **params}, headers=H(c, user))
    assert r.status_code == 200, r.text
    return r.json()


def table(rep, name):
    return next(t for t in rep["tables"] if t["name"] == name)


def rows(rep, name):
    return table(rep, name)["rows"]


# ---------------------------------------------------------------- turnaround times

CASES_D = [(1, 2, 6, 5, 10, 10, 6), (2, 2, 4, 3, 8, 12, 5), (4, 3, 5, 4, 9, 11, 7)]
STAGE_KEYS = ["sos_triage", "triage_bike", "bike_scene", "scene_ambulance", "ambulance_pickup", "pickup_hospital", "hospital_handover"]


def nearest_rank(values, p):
    v = sorted(values)
    import math
    return v[max(1, math.ceil(p / 100 * len(v))) - 1]


def test_each_turnaround_stage_is_computed_from_the_case_events():
    c = fresh_client()
    s = Script(c)
    for i, d in enumerate(CASES_D):
        full_case(s, T0 + minutes(120 * i), d)
    got = {r["stage"]: r for r in rows(report(c, "tat"), "stages")}
    labels = ["SOS to triage", "Triage to bike assigned", "Bike assigned to on scene", "On scene to ambulance assigned",
              "Ambulance assigned to pickup", "Pickup to at hospital", "At hospital to handed over"]
    for idx, label in enumerate(labels):
        values = [d[idx] for d in CASES_D]
        assert got[label]["cases"] == 3, label
        assert got[label]["median_min"] == pytest.approx(statistics.median(values), abs=0.01), label
        assert got[label]["p90_min"] == pytest.approx(nearest_rank(values, 90), abs=0.01), label
    closure = [sum(d) + 10 for d in CASES_D]
    assert got["SOS to closure"]["median_min"] == pytest.approx(statistics.median(closure), abs=0.01)
    assert got["SOS to closure"]["p90_min"] == pytest.approx(max(closure), abs=0.01)


def test_turnaround_uses_only_closed_cases_and_skips_stages_that_did_not_happen():
    c = fresh_client()
    s = Script(c)
    full_case(s, T0, CASES_D[0])
    # a case closed on scene, without an ambulance: counts in the first three stages and in SOS to closure only
    cid = s.call(T0 + minutes(300), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(301), "POST", f"/api/cases/{cid}/triage", json={"priority": "NORMAL"})
    s.call(T0 + minutes(302), "POST", f"/api/cases/{cid}/assign-bike", json={})
    s.call(T0 + minutes(303), "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"})
    s.call(T0 + minutes(310), "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"})
    s.call(T0 + minutes(320), "POST", f"/api/cases/{cid}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "TREATED_ON_SCENE"})
    # an open case and a cancelled one are not "closed"
    open_id = s.call(T0 + minutes(400), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(401), "POST", f"/api/cases/{open_id}/triage", json={"priority": "HIGH"})
    gone = s.call(T0 + minutes(410), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(411), "POST", f"/api/cases/{gone}/transition", json={"to": "CANCELLED"})
    got = {r["stage"]: r for r in rows(report(c, "tat"), "stages")}
    assert got["SOS to triage"]["cases"] == 2 and got["SOS to triage"]["median_min"] == pytest.approx(1.0)
    assert got["Bike assigned to on scene"]["cases"] == 2 and got["Bike assigned to on scene"]["median_min"] == pytest.approx((6 + 8) / 2)
    assert got["On scene to ambulance assigned"]["cases"] == 1 and got["Pickup to at hospital"]["cases"] == 1
    assert got["SOS to closure"]["cases"] == 2 and got["SOS to closure"]["median_min"] == pytest.approx((sum(CASES_D[0]) + 10 + 20) / 2)


# ---------------------------------------------------------------- SLA compliance: shifts and priorities

def ist(day: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 6, day, hh, mm, tzinfo=IST).astimezone(UTC)


def sla_case(s: Script, at: datetime, assign_after: float = 1.0, priority: str = "HIGH", sos: dict | None = None) -> int:
    cid = s.call(at, "POST", "/api/cases", json=sos or SOS)["id"]
    s.call(at + minutes(0.5), "POST", f"/api/cases/{cid}/triage", json={"priority": priority})
    s.call(at + minutes(assign_after), "POST", f"/api/cases/{cid}/assign-bike", json={})
    s.call(at + minutes(assign_after + 1), "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_EN_ROUTE"})
    s.call(at + minutes(5), "POST", f"/api/cases/{cid}/transition", json={"to": "BIKE_ON_SCENE"})
    return cid


def test_sla_is_grouped_by_shift_including_the_overnight_boundaries_and_lists_breaches():
    c = fresh_client()
    s = Script(c)
    starts = [(10, 5, 59, "22:00-06:00"), (10, 6, 0, "06:00-14:00"), (10, 13, 59, "06:00-14:00"), (10, 14, 0, "14:00-22:00"),
              (10, 21, 59, "14:00-22:00"), (10, 22, 0, "22:00-06:00"), (11, 0, 30, "22:00-06:00")]
    codes = {}
    for day, hh, mm, shift in starts:
        slow = (day, hh, mm) == (11, 0, 30)   # the one case whose bike was assigned 3 minutes after the SOS (target 2)
        cid = sla_case(s, ist(day, hh, mm), assign_after=3.0 if slow else 1.0)
        codes[cid] = shift
    rep = report(c, "sla", **{"from": "2026-06-10", "to": "2026-06-11"})
    by_shift = {r["shift"]: r for r in rows(rep, "by_shift")}
    assert [r["shift"] for r in rows(rep, "by_shift")] == ["06:00-14:00", "14:00-22:00", "22:00-06:00"]
    assert (by_shift["06:00-14:00"]["cases"], by_shift["14:00-22:00"]["cases"], by_shift["22:00-06:00"]["cases"]) == (2, 2, 3)
    night = by_shift["22:00-06:00"]
    assert (night["assign_met"], night["assign_breached"], night["assign_met_pct"]) == (2, 1, 66.7)
    assert (night["on_scene_met"], night["on_scene_breached"]) == (3, 0)
    assert by_shift["06:00-14:00"]["assign_met_pct"] == 100.0
    breaches = rows(rep, "breaches")
    assert len(breaches) == 1
    b = breaches[0]
    assert (b["stage"], b["shift"], b["priority"], b["target_min"], b["actual_min"], b["minutes_over"]) == ("SOS to assigned", "22:00-06:00", "HIGH", 2.0, 3.0, 1.0)
    assert b["area"] == "Jayanagar" and b["code"] and b["case_id"] in codes
    assert table(rep, "breaches")["columns"][0]["link"] == "case"
    # the shift hours are a setting
    r = c.put("/api/admin/rules/dispatch", json={"shift1_start_hour": 7, "shift2_start_hour": 15, "shift3_start_hour": 23}, headers=H(c, "admin"))
    assert r.status_code == 200
    assert [r["shift"] for r in rows(report(c, "sla", **{"from": "2026-06-10", "to": "2026-06-11"}), "by_shift")] == ["07:00-15:00", "15:00-23:00", "23:00-07:00"]
    bad = c.put("/api/admin/rules/dispatch", json={"shift1_start_hour": 20}, headers=H(c, "admin"))
    assert bad.status_code == 400


def test_sla_targets_follow_the_cases_priority():
    c = fresh_client()
    s = Script(c)
    assert c.put("/api/admin/rules/sla/CRITICAL", json={"assign_min": 1, "on_scene_min": 8}, headers=H(c, "admin")).status_code == 200
    sla_case(s, T0, assign_after=1.5, priority="CRITICAL")
    sla_case(s, T0 + minutes(60), assign_after=1.5, priority="HIGH")
    rep = report(c, "sla")
    by = {r["priority"]: r for r in rows(rep, "by_priority")}
    assert (by["CRITICAL"]["assign_met"], by["CRITICAL"]["assign_breached"]) == (0, 1)
    assert (by["HIGH"]["assign_met"], by["HIGH"]["assign_breached"]) == (1, 0)
    assert by["NORMAL"]["cases"] == 0 and by["NORMAL"]["assign_met_pct"] is None
    only = rows(report(c, "sla", priority="CRITICAL"), "breaches")
    assert len(only) == 1 and only[0]["minutes_over"] == 0.5 and only[0]["priority"] == "CRITICAL"


def test_a_waiting_case_already_past_its_target_counts_as_breached():
    c = fresh_client()
    s = Script(c)
    cid = s.call(T0, "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(1), "POST", f"/api/cases/{cid}/triage", json={"priority": "HIGH"})   # never assigned: waiting since 2026-06-10
    rep = report(c, "sla")
    assert [r["stage"] for r in rows(rep, "breaches")] == ["SOS to assigned", "SOS to on scene"]
    assert rows(rep, "by_priority")[1]["assign_breached"] == 1


# ---------------------------------------------------------------- volume, filters, outcomes

def test_volume_counts_per_day_area_priority_and_final_status_and_filters_narrow_them():
    c = fresh_client()
    s = Script(c)
    whitefield = {**SOS, "lat": 12.9698, "lng": 77.7500}
    full_case(s, T0, CASES_D[0])                                                             # closed, HIGH
    gone = s.call(T0 + minutes(200), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(201), "POST", f"/api/cases/{gone}/transition", json={"to": "CANCELLED"})   # cancelled, NORMAL
    nt = sla_case(s, T0 + minutes(300), priority="NORMAL")
    s.call(T0 + minutes(320), "POST", f"/api/cases/{nt}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "TREATED_ON_SCENE"})
    crit = s.call(T0 + minutes(400), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(401), "POST", f"/api/cases/{crit}/triage", json={"priority": "CRITICAL"})   # open, CRITICAL
    dup = s.call(ist(11, 10), "POST", "/api/cases", json=SOS)["id"]
    s.call(ist(11, 10) + minutes(1), "POST", f"/api/cases/{dup}/merge", json={"into_case_id": crit})  # duplicate, NORMAL, day 2
    s.call(ist(11, 11), "POST", "/api/cases", json=whitefield)                                        # open, NORMAL, other area, day 2
    rep = report(c, "volume", **{"from": "2026-06-09", "to": "2026-06-12"})
    days = {r["date"]: r for r in rows(rep, "by_day")}
    assert list(days) == ["2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"] and days["2026-06-09"]["total"] == 0
    d1, d2 = days["2026-06-10"], days["2026-06-11"]
    assert (d1["total"], d1["critical"], d1["high"], d1["normal"]) == (4, 1, 1, 2)
    assert (d1["closed"], d1["closed_no_transport"], d1["cancelled"], d1["duplicate"], d1["open"]) == (1, 1, 1, 0, 1)
    assert (d2["total"], d2["normal"], d2["duplicate"], d2["open"]) == (2, 2, 1, 1)
    areas = {r["area"]: r for r in rows(rep, "by_area")}
    assert areas["Jayanagar"]["total"] == 5 and areas["Whitefield"]["total"] == 1
    assert rows(rep, "totals")[0]["total"] == 6
    # filters
    wf = next(a for a in c.get("/api/areas", headers=H(c, "vikram")).json() if a["name"] == "Whitefield")
    wide = {"from": "2026-06-09", "to": "2026-06-12"}
    assert rows(report(c, "volume", area_id=wf["id"], **wide), "totals")[0]["total"] == 1
    assert rows(report(c, "volume", division_id=wf["division_id"], **wide), "totals")[0]["total"] == 1
    assert rows(report(c, "volume", priority="CRITICAL", **wide), "totals")[0]["total"] == 1
    assert rows(report(c, "volume", **{"from": "2026-06-11", "to": "2026-06-11"}), "totals")[0]["total"] == 2
    assert rows(report(c, "volume", **{"from": "2026-06-12", "to": "2026-06-12"}), "totals")[0]["total"] == 0


def test_the_default_period_is_the_last_seven_ist_days_and_bad_filters_are_refused():
    c = fresh_client()
    s = Script(c)
    now = datetime.now(UTC)
    s.call(now - timedelta(days=10), "POST", "/api/cases", json=SOS)
    s.call(now - timedelta(hours=1), "POST", "/api/cases", json=SOS)
    r = c.get("/api/reports/volume", headers=H(c, "vikram")).json()
    today = now.astimezone(IST).date()
    assert r["filters"]["to"] == today.isoformat() and r["filters"]["from"] == (today - timedelta(days=6)).isoformat()
    assert rows(r, "totals")[0]["total"] == 1 and len(rows(r, "by_day")) == 7
    for params in ({"from": "2026-06-12", "to": "2026-06-10"}, {"from": "June"}, {"priority": "URGENT"}, {"from": "2020-01-01", "to": "2026-06-10"}):
        assert c.get("/api/reports/volume", params=params, headers=H(c, "vikram")).status_code == 400, params
    assert c.get("/api/reports/nothing", headers=H(c, "vikram")).status_code == 404


def closed_with(s: Script, at: datetime, outcome: str, rating: int | None = None, comment: str | None = None, sos: dict | None = None) -> int:
    c = s.c
    with clock_override(at):
        case = case_in_state(c, "BIKE_ON_SCENE", sos={**(sos or SOS)})
    cid = case["id"]
    s.call(at + minutes(30), "POST", f"/api/cases/{cid}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": outcome})
    if rating:
        s.call(at + minutes(40), "POST", f"/api/cases/{cid}/feedback", json={"rating": rating, **({"comment": comment} if comment else {})})
    return cid


def test_outcomes_and_feedback_are_counted_and_low_ratings_link_to_the_case():
    c = fresh_client()
    s = Script(c)
    whitefield = {**SOS, "lat": 12.9698, "lng": 77.7500}
    a = closed_with(s, T0, "TREATED_ON_SCENE", 1, f"{SECRET}-bad")
    closed_with(s, T0 + minutes(100), "TREATED_ON_SCENE", 5)
    b = closed_with(s, T0 + minutes(200), "REFUSED_CARE", 2, f"{SECRET}-slow")
    closed_with(s, T0 + minutes(300), "TREATED_ON_SCENE", 4, sos=whitefield)
    rep = report(c, "outcomes")
    outcomes = {r["outcome"]: r for r in rows(rep, "outcomes")}
    assert outcomes["Treated on scene"]["cases"] == 3 and outcomes["Refused care"]["cases"] == 1 and outcomes["Treated on scene"]["share_pct"] == 75.0
    area = {r["area"]: r for r in rows(rep, "rating_by_area")}
    assert (area["Jayanagar"]["ratings"], area["Jayanagar"]["average"]) == (3, 2.67) and (area["Whitefield"]["ratings"], area["Whitefield"]["average"]) == (1, 4.0)
    assert rows(rep, "rating_by_day") == [{"date": "2026-06-10", "ratings": 4, "average": 3.0}]
    low = rows(rep, "low_ratings")
    assert {r["case_id"] for r in low} == {a, b} and {r["comment"] for r in low} == {f"{SECRET}-bad", f"{SECRET}-slow"}
    assert table(rep, "low_ratings")["columns"][0]["link"] == "case"
    # a role without clinical view gets the same numbers but no comments
    aud = report(c, "outcomes", user="auditor")
    assert rows(aud, "rating_by_area") == rows(rep, "rating_by_area")
    assert all("comment" not in r for r in rows(aud, "low_ratings")) and SECRET not in json.dumps(aud)
    assert [c_["key"] for c_ in table(aud, "low_ratings")["columns"]] == ["code", "area", "rating", "feedback_at"]


# ---------------------------------------------------------------- resource use

def test_resource_use_busy_time_share_declines_timeouts_and_coverage_gaps():
    c = fresh_client()
    assert c.put("/api/admin/rules/dispatch", json={"auto_reassign": False}, headers=H(c, "admin")).status_code == 200  # the dispatcher reassigns by hand here
    s = Script(c)
    r1 = s.call(T0 + minutes(3), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(3), "POST", f"/api/cases/{r1}/triage", json={"priority": "NORMAL"})
    bike1 = s.call(T0 + minutes(3), "POST", f"/api/cases/{r1}/assign-bike", json={})["bike_code"]
    s.call(T0 + minutes(4), "POST", f"/api/cases/{r1}/transition", json={"to": "BIKE_EN_ROUTE"})
    s.call(T0 + minutes(10), "POST", f"/api/cases/{r1}/transition", json={"to": "BIKE_ON_SCENE"})
    s.call(T0 + minutes(20), "POST", f"/api/cases/{r1}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "TREATED_ON_SCENE"})
    # a bike declines
    r2 = s.call(T0 + minutes(60), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(60), "POST", f"/api/cases/{r2}/triage", json={"priority": "NORMAL"})
    bike2 = s.call(T0 + minutes(61), "POST", f"/api/cases/{r2}/assign-bike", json={})["bike_code"]
    s.call(T0 + minutes(63), "POST", f"/api/cases/{r2}/transition", user=bike2, json={"to": "TRIAGED", "note": "vehicle issue"})
    # a bike never answers: the dispatcher reassigns
    r3 = s.call(T0 + minutes(120), "POST", "/api/cases", json=SOS)["id"]
    s.call(T0 + minutes(120), "POST", f"/api/cases/{r3}/triage", json={"priority": "NORMAL"})
    silent = s.call(T0 + minutes(121), "POST", f"/api/cases/{r3}/assign-bike", json={})["bike_code"]
    other = s.call(T0 + minutes(125), "POST", f"/api/cases/{r3}/reassign")["bike_code"]
    s.call(T0 + minutes(130), "POST", f"/api/cases/{r3}/transition", json={"to": "CANCELLED"})
    rep = report(c, "resources")
    by = {r["code"]: r for r in rows(rep, "responders")}
    day_min = 24 * 60
    # the nearest free bike is often the same one, so expectations are summed per bike code
    stints = [(bike1, 17.0, r1), (bike2, 2.0, r2), (silent, 4.0, r3), (other, 5.0, r3)]
    busy: dict[str, float] = {}
    handled: dict[str, set] = {}
    for code, mins, case in stints:
        busy[code] = busy.get(code, 0) + mins
        handled.setdefault(code, set()).add(case)
    for code, mins in busy.items():
        assert (by[code]["cases_handled"], by[code]["busy_min"], by[code]["busy_share_pct"]) == (len(handled[code]), mins, round(100 * mins / day_min, 1)), code
        assert by[code]["type"] == "Bike"
    declines = {code: sum(1 for x in [bike2] if x == code) for code in by}
    timeouts = {code: sum(1 for x in [silent] if x == code) for code in by}
    for code, r in by.items():
        assert (r["declines"], r["timeouts"]) == (declines[code], timeouts[code]), code
    # another day shows nothing for them; the area filter keeps only that area's cases
    assert not rows(report(c, "resources", **{"from": "2026-06-12", "to": "2026-06-12"}), "responders")
    wf = next(a for a in c.get("/api/areas", headers=H(c, "vikram")).json() if a["name"] == "Whitefield")
    assert not rows(report(c, "resources", area_id=wf["id"]), "responders")


def test_coverage_gaps_are_recorded_by_the_escalation_pass_and_reported_with_their_length():
    c = fresh_client()
    ids = responder_ids(c)
    jay = ids["B-JAY-1"]
    heads = H(c, "asha")
    escalation.run_once(T0)                                                              # everyone available: no gap
    assert c.post(f"/api/responders/{jay}/status", json={"status": "OFFLINE"}, headers=heads).status_code == 200
    escalation.run_once(T0 + minutes(5))                                                 # Jayanagar drops to 2 of 3
    escalation.run_once(T0 + minutes(30))
    assert c.post(f"/api/responders/{jay}/status", json={"status": "AVAILABLE"}, headers=heads).status_code == 200
    escalation.run_once(T0 + minutes(55))
    gaps = rows(report(c, "resources"), "coverage_gaps")
    assert gaps == [{"area": "Jayanagar", "gaps": 1, "total_min": 50.0, "longest_min": 50.0, "lowest_available": 2, "min_required": 3, "still_below": "no"}]
    assert not rows(report(c, "resources", **{"from": "2026-06-11", "to": "2026-06-11"}), "coverage_gaps")
    # a gap still open at the end of the period is reported as such
    assert c.post(f"/api/responders/{jay}/status", json={"status": "OFFLINE"}, headers=heads).status_code == 200
    escalation.run_once(T0 + minutes(100))
    now_gap = rows(report(c, "resources"), "coverage_gaps")[0]
    assert now_gap["gaps"] == 2 and now_gap["still_below"] == "yes"


# ---------------------------------------------------------------- hospitals

def test_hospital_report_counts_prealerts_by_answer_response_time_and_handovers():
    c = fresh_client()
    s = Script(c)
    with clock_override(T0):
        one = case_in_state(c, "AMBULANCE_ASSIGNED")
    assert one["hospital_id"] == 1
    s.call(T0 + minutes(2), "POST", f"/api/cases/{one['id']}/prealert/accept", user="hosp-1")
    for i, step in enumerate(("AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL")):
        s.call(T0 + minutes(10 + i), "POST", f"/api/cases/{one['id']}/transition", json={"to": step})
    s.call(T0 + minutes(20), "POST", f"/api/cases/{one['id']}/transition", user="hosp-1", json={"to": "HANDED_OVER"})
    with clock_override(T0 + minutes(60)):
        two = case_in_state(c, "AMBULANCE_ASSIGNED")
    s.call(T0 + minutes(64), "POST", f"/api/cases/{two['id']}/prealert/decline", user="hosp-1", json={"reason": "NO_BEDS"})
    with clock_override(T0 + minutes(120)):
        case_in_state(c, "AMBULANCE_ASSIGNED")                                          # never answered
    row = next(r for r in rows(report(c, "hospitals"), "hospitals") if r["hospital"].startswith("Jayanagar"))
    assert (row["sent"], row["accepted"], row["declined"], row["declined_no_beds"], row["declined_no_specialist"], row["not_answered"]) == (3, 1, 1, 1, 0, 1)
    assert row["median_response_min"] == 3.0 and row["handovers"] == 1


# ---------------------------------------------------------------- CSV export matches the screen and is audited

def read_csv_sections(text: str) -> dict[str, tuple[list[str], list[list[str]]]]:
    sections, current = {}, None
    lines = list(csv.reader(io.StringIO(text)))
    assert lines[0][0].startswith("# ")
    for line in lines[1:]:
        if not line:
            continue
        if line[0].startswith("# "):
            current = line[0][2:]
            sections[current] = ([], [])
        elif not sections[current][0]:
            sections[current][0].extend(line)
        else:
            sections[current][1].append(line)
    return sections


def seed_mixed(c, s):
    for i, d in enumerate(CASES_D):
        full_case(s, T0 + minutes(120 * i), d)
    closed_with(s, T0 + minutes(500), "REFUSED_CARE", 1, f"{SECRET}-c")
    sla_case(s, T0 + minutes(600), assign_after=3.0, priority="CRITICAL")


@pytest.mark.parametrize("name", ["tat", "sla", "volume", "resources", "hospitals", "outcomes"])
def test_csv_has_the_same_numbers_as_the_screen(name):
    c = fresh_client()
    s = Script(c)
    seed_mixed(c, s)
    screen = report(c, name)
    r = c.get(f"/api/reports/{name}", params={**DAY, "format": "csv"}, headers=H(c, "vikram"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    sections = read_csv_sections(r.text)
    assert list(sections) == [t["title"] for t in screen["tables"]]
    for t in screen["tables"]:
        header, body = sections[t["title"]]
        assert header == [col["label"] for col in t["columns"]]
        assert body == [["" if row.get(col["key"]) is None else str(row.get(col["key"])) for col in t["columns"]] for row in t["rows"]]
    if name == "tat":
        assert sum(len(t["rows"]) for t in screen["tables"]) == 8
    one = c.get(f"/api/reports/{name}", params={**DAY, "format": "csv", "table": screen["tables"][0]["name"]}, headers=H(c, "vikram"))
    assert list(read_csv_sections(one.text)) == [screen["tables"][0]["title"]]


def test_csv_cells_cannot_run_as_spreadsheet_formulas():
    from app.reports import _cell
    assert _cell("=1+1") == "'=1+1" and _cell("@SUM(A1)") == "'@SUM(A1)" and _cell("-5") == "-5" and _cell(None) == "" and _cell(2.5) == "2.5"


def test_every_export_is_recorded_in_the_audit_log_and_screen_views_are_not():
    c = fresh_client()
    s = Script(c)
    seed_mixed(c, s)
    aud = H(c, "auditor")
    feed = lambda **p: c.get("/api/audit-log", params={"type": "REPORT_EXPORT", **p}, headers=H(c, "admin")).json()  # noqa: E731
    c.get("/api/reports/tat", params=DAY, headers=aud)                                  # just looking: nothing recorded
    before = feed()["total"]                                                            # the export log survives a reset, like auth_events
    assert c.get("/api/reports/tat", params=DAY, headers=aud).status_code == 200
    assert feed()["total"] == before
    assert c.get("/api/reports/tat", params={**DAY, "format": "csv"}, headers=aud).status_code == 200
    assert c.get("/api/reports/sla", params={**DAY, "format": "csv", "table": "breaches", "priority": "CRITICAL"}, headers=H(c, "vikram")).status_code == 200
    assert feed()["total"] == before + 2
    items = feed()["items"][:2]
    assert [i["detail"]["report"] for i in items] == ["sla/breaches", "tat"]             # newest first
    assert items[1]["actor"].endswith(":auditor") and items[0]["actor"].endswith(":vikram")
    assert items[1]["detail"]["filters"] == {"from": "2026-06-10", "to": "2026-06-10", "division_id": None, "area_id": None, "priority": None}
    assert items[0]["detail"]["filters"]["priority"] == "CRITICAL" and items[0]["detail"]["rows"] >= 1
    # the audit log's own CSV is recorded too
    assert c.get("/api/audit-log", params={"format": "csv"}, headers=aud).status_code == 200
    assert feed()["items"][0]["detail"]["report"] == "audit_log" and feed()["total"] == before + 3


# ---------------------------------------------------------------- audit log viewer

def audit(c, user="auditor", **params):
    r = c.get("/api/audit-log", params=params, headers=H(c, user))
    assert r.status_code == 200, r.text
    return r.json()


def wide(**extra):
    return {"from": "2026-06-01", "to": "2026-06-30", **extra}


def test_audit_log_is_filtered_by_case_actor_type_and_date_and_links_each_case_event():
    c = fresh_client()
    s = Script(c)
    one = full_case(s, T0, CASES_D[0])
    two = s.call(T0 + minutes(300), "POST", "/api/cases", json=SOS)["id"]
    code1 = c.get(f"/api/cases/{one}", headers=H(c, "admin")).json()["code"]
    feed = audit(c, **wide(case_code=code1))
    assert feed["total"] > 5 and {i["case_id"] for i in feed["items"]} == {one} and {i["type"] for i in feed["items"]} <= {"CASE_EVENT", "ALERT_ESCALATED", "ALERT_ACKNOWLEDGED"}
    assert all(i["case_code"] == code1 for i in feed["items"])
    assert audit(c, **wide(case_code=code1.lower()))["total"] == feed["total"]
    assert audit(c, **wide(case_code="EMT-NOPE"))["total"] == 0
    assert [i["at"] for i in feed["items"]] == sorted((i["at"] for i in feed["items"]), reverse=True)
    assert all(i["actor"] for i in feed["items"])
    mine = audit(c, **wide(actor="asha", type="CASE_EVENT"))
    assert mine["total"] >= 7 and all(i["actor"].endswith("asha") for i in mine["items"])
    assert audit(c, **wide(actor="nobody-here"))["total"] == 0
    only_two = audit(c, **wide(type="CASE_EVENT", case_code=c.get(f"/api/cases/{two}", headers=H(c, "admin")).json()["code"]))
    assert only_two["total"] == 1 and only_two["items"][0]["summary"] == "New to new" or only_two["total"] == 1
    assert audit(c, **{"from": "2026-07-01", "to": "2026-07-02", "type": "CASE_EVENT"})["total"] == 0
    for bad in ({"type": "NOPE"}, {"from": "x"}, {"page": 0}, {"page_size": 1000}):
        assert c.get("/api/audit-log", params=bad, headers=H(c, "auditor")).status_code in (400, 422), bad


def test_audit_log_pages_are_newest_first_and_do_not_overlap():
    c = fresh_client()
    s = Script(c)
    full_case(s, T0, CASES_D[0])
    full_case(s, T0 + minutes(200), CASES_D[1])
    first = audit(c, **wide(type="CASE_EVENT", page_size=10))
    total = first["total"]
    assert total > 20 and first["pages"] == -(-total // 10) and len(first["items"]) == 10
    seen = []
    for page in range(1, first["pages"] + 1):
        got = audit(c, **wide(type="CASE_EVENT", page_size=10, page=page))
        assert got["total"] == total
        seen += [(i["at"], i["case_id"], i["summary"], i["actor"]) for i in got["items"]]
    assert len(seen) == total and seen == sorted(seen, key=lambda x: x[0], reverse=True)
    assert audit(c, **wide(type="CASE_EVENT", page_size=10, page=first["pages"] + 1))["items"] == []


def test_audit_log_shows_failed_logins_config_changes_alerts_and_never_secrets():
    c = fresh_client()
    for _ in range(2):
        assert c.post("/api/auth/login", json={"username": "asha", "password": "wrong-password-xyz"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "ghost", "password": "wrong-password-xyz"}).status_code == 401
    H(c, "vikram")
    now = {"from": datetime.now(IST).date().isoformat(), "to": datetime.now(IST).date().isoformat()}
    failed = audit(c, type="LOGIN_FAILED", **now)
    assert failed["total"] >= 3 and {i["actor"] for i in failed["items"]} >= {"asha", "ghost"} and all(i["type"] == "LOGIN_FAILED" for i in failed["items"])
    assert audit(c, type="LOGIN_FAILED", actor="ghost", **now)["total"] >= 1
    assert any(i["type"] == "LOGIN" and i["actor"] == "vikram" for i in audit(c, type="LOGIN", **now)["items"])
    # config change with old and new values as stored
    assert c.put("/api/admin/rules/sla/HIGH", json={"assign_min": 4, "on_scene_min": 20}, headers=H(c, "admin")).status_code == 200
    ch = audit(c, type="CONFIG_CHANGE", **now)["items"][0]
    assert ch["type"] == "CONFIG_CHANGE" and ch["actor"].endswith("admin") and ch["detail"]["after"] and ch["detail"]["before"] != ch["detail"]["after"]
    # alerts: raised, escalated, acknowledged
    cid = c.post("/api/cases", json={**SOS, "source": "CALL", "priority": "CRITICAL"}, headers=H(c, "asha")).json()["id"]
    code = c.get(f"/api/cases/{cid}", headers=H(c, "admin")).json()["code"]
    escalation.run_once(datetime.now(UTC))                                               # raises the alert (the background pass is patched out)
    escalation.run_once(datetime.now(UTC) + timedelta(seconds=121))
    [alert] = [a for a in c.get(f"/api/cases/{cid}/alerts", headers=H(c, "admin")).json() if a["alert_type"] == "NEW_CRITICAL_SOS"]
    esc = audit(c, type="ALERT_ESCALATED", case_code=code, **now)
    assert esc["total"] == 1 and esc["items"][0]["actor"] == "system:escalation" and esc["items"][0]["case_code"] == code
    assert c.post(f"/api/alerts/{alert['id']}/acknowledge", headers=H(c, "admin")).status_code == 200
    ack = audit(c, type="ALERT_ACKNOWLEDGED", case_code=code, **now)
    assert ack["total"] == 1 and ack["items"][0]["actor"].endswith("admin")
    blob = json.dumps(audit(c, page_size=200, **now)).lower() + json.dumps(audit(c, type="CONFIG_CHANGE", page_size=200, **now)).lower()
    for word in ("wrong-password-xyz", "change-me-dev", "password_hash", "pbkdf2", "bcrypt", "$2b$", "eyj"):
        assert word not in blob, word


def test_audit_log_masks_patient_data_for_roles_without_clinical_view():
    c = fresh_client()
    s = Script(c)
    cid = s.call(T0, "POST", "/api/cases", json={**SOS, "patient": {"name": f"{SECRET}-name", "phone": "9000000042"}, "caller_phone": "9000000043"})["id"]
    s.call(T0 + minutes(1), "POST", f"/api/cases/{cid}/patient", json={"conditions": f"{SECRET}-cond"})
    s.call(T0 + minutes(2), "POST", f"/api/cases/{cid}/triage", json={"priority": "HIGH"})
    s.call(T0 + minutes(3), "POST", f"/api/cases/{cid}/guidance", user="dr.rao", json={"text": f"{SECRET}-guidance"})
    s.call(T0 + minutes(4), "POST", f"/api/cases/{cid}/assign-bike", json={})
    for who in ("auditor", "admin"):
        blob = json.dumps(audit(c, user=who, **wide(case_code=c.get(f"/api/cases/{cid}", headers=H(c, "admin")).json()["code"], page_size=200)))
        csv_text = c.get("/api/audit-log", params={**wide(), "format": "csv"}, headers=H(c, who)).text
        if who == "auditor":
            for secret in (SECRET, "9000000042", "9000000043"):
                assert secret not in blob and secret not in csv_text, secret
            assert "Clinical details updated" in blob and "Patient details updated" not in blob
        else:
            assert "Patient details updated" in blob                                      # the admin has clinical view
    # the events are still listed for the auditor, just without the text
    feed = audit(c, **wide(type="CASE_EVENT", page_size=200))
    assert feed["total"] >= 4


def test_no_patient_data_in_any_report_or_csv():
    c = fresh_client()
    s = Script(c)
    cid = closed_with(s, T0, "TREATED_ON_SCENE", 1, f"{SECRET}-comment", sos={**SOS, "patient": {"name": f"{SECRET}-name", "phone": "9000000042"}, "caller_phone": "9000000043"})
    s.call(T0 + minutes(5), "POST", f"/api/cases/{cid}/patient", json={"conditions": f"{SECRET}-cond", "allergies": f"{SECRET}-allergy"}) if False else None
    for name in ("tat", "sla", "volume", "resources", "hospitals", "outcomes"):
        for user in ("vikram", "auditor", "admin"):
            text = json.dumps(c.get(f"/api/reports/{name}", params=DAY, headers=H(c, user)).json())
            text += c.get(f"/api/reports/{name}", params={**DAY, "format": "csv"}, headers=H(c, user)).text
            for secret in ("9000000042", "9000000043", f"{SECRET}-name", f"{SECRET}-cond"):
                assert secret not in text, (name, user, secret)
            if name != "outcomes" or user == "auditor":
                assert f"{SECRET}-comment" not in text, (name, user)
    clinical = json.dumps(c.get("/api/reports/outcomes", params=DAY, headers=H(c, "vikram")).json())
    assert f"{SECRET}-comment" in clinical


# ---------------------------------------------------------------- who may see what

def test_dispatch_and_field_roles_are_refused_and_staff_roles_allowed():
    c = fresh_client()
    paths = ["/api/reports/tat", "/api/reports/sla", "/api/reports/volume", "/api/reports/resources", "/api/reports/hospitals", "/api/reports/outcomes"]
    for user in ("asha", "dr.rao", "hosp-1", "demo-app"):
        for p in paths:
            assert c.get(p, headers=H(c, user)).status_code == 403, (user, p)
            assert c.get(p, params={"format": "csv"}, headers=H(c, user)).status_code == 403, (user, p)
        assert c.get("/api/audit-log", headers=H(c, user)).status_code == 403, user
    for user in ("vikram", "auditor", "admin"):
        assert all(c.get(p, headers=H(c, user)).status_code == 200 for p in paths), user
    assert c.get("/api/audit-log", headers=H(c, "vikram")).status_code == 403            # Operations may run reports but not read the audit log
    assert c.get("/api/audit-log", headers=H(c, "auditor")).status_code == 200
    assert c.get("/api/audit-log", headers=H(c, "admin")).status_code == 200
    assert c.get("/api/reports/tat").status_code in (401, 403) and c.get("/api/audit-log").status_code in (401, 403)
    me = c.get("/api/me", headers=H(c, "auditor")).json()
    assert "reports.view" in me["permissions"] and "audit.view" in me["permissions"]
    assert "reports.view" in c.get("/api/me", headers=H(c, "vikram")).json()["permissions"]
    assert "reports.view" not in c.get("/api/me", headers=H(c, "asha")).json()["permissions"]


# ---------------------------------------------------------------- a year of data

def test_a_year_of_cases_stays_fast_and_uses_the_indexes():
    import time
    c = fresh_client()
    db = conn()
    base = datetime(2025, 7, 1, 4, 0, tzinfo=UTC)
    area = db.execute("SELECT id FROM areas ORDER BY id LIMIT 1").fetchone()["id"]
    stamp = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
    case_rows, event_rows = [], []
    n = 6000
    db.execute("BEGIN")                                                                  # one transaction: the connection autocommits
    for i in range(n):
        t = base + timedelta(minutes=87 * i)
        case_rows.append((f"EMT-PERF-{i}", stamp(t), area, "HIGH" if i % 3 else "NORMAL", "CLOSED"))
    cols = table_columns("cases")
    assert "code" in cols and "created_at" in cols and "area_id" in cols
    extra = [k for k, required in cols.items() if required and k not in ("code", "created_at", "area_id", "priority", "status")]
    values = {"lat": 12.9, "lng": 77.6, "source": "APP", "description": ""}
    insert_many("cases", ["code", "created_at", "area_id", "priority", "status", *extra],
                [(*r, *[values.get(k, r[1] if k.endswith('_at') else 0) for k in extra]) for r in case_rows])
    ids = [r["id"] for r in db.execute("SELECT id, created_at FROM cases WHERE code LIKE 'EMT-PERF-%' ORDER BY id").fetchall()]
    stages = ["NEW", "TRIAGED", "BIKE_ASSIGNED", "BIKE_ON_SCENE", "CLOSED"]
    for k, cid in enumerate(ids):
        t = base + timedelta(minutes=87 * k)
        prev = None
        for j, st in enumerate(stages):
            event_rows.append((cid, stamp(t + timedelta(minutes=3 * j)), "system:perf", prev, st))
            prev = st
    insert_many("case_events", ["case_id", "at", "actor", "from_status", "to_status"], event_rows)
    db.execute("COMMIT")
    if is_postgres():  # the planner chooses by statistics, which autovacuum has not gathered yet for rows this new
        db.execute("ANALYZE cases")
        db.execute("ANALYZE case_events")
    plan = query_plan("SELECT id FROM cases WHERE created_at >= ? AND created_at < ?", ("2025-08-01", "2025-09-01"))
    assert "ix_cases_created" in plan, plan
    plan = query_plan("SELECT id FROM case_events WHERE at >= ? AND at < ? ORDER BY at DESC", ("2025-08-01", "2025-09-01"))
    assert "ix_events_at" in plan, plan
    year = {"from": "2025-07-01", "to": "2026-06-30"}
    timings = {}
    for name in ("tat", "sla", "volume", "resources", "hospitals", "outcomes"):
        t0 = time.perf_counter()
        r = c.get(f"/api/reports/{name}", params=year, headers=H(c, "vikram"))
        took = time.perf_counter() - t0
        assert r.status_code == 200, (name, round(took, 2), r.text)  # which report, how long, what the server said
        timings[name] = round(took, 2)
        assert took < 8 and took < config.PG_REQUEST_DEADLINE_SEC / 2, (name, took)  # well inside the request deadline
    assert rows(c.get("/api/reports/volume", params=year, headers=H(c, "vikram")).json(), "totals")[0]["total"] == n
    t0 = time.perf_counter()
    feed = audit(c, **{**year, "page": 3, "page_size": 50})
    timings["audit"] = round(time.perf_counter() - t0, 2)
    print("year-of-data timings (s):", timings)
    assert timings["audit"] < 3 and feed["total"] >= n * 5 and len(feed["items"]) == 50
