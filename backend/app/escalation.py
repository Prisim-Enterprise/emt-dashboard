"""The escalation loop: accept timeouts, alerts and their escalation.

`run_once(now)` does one pass over the active cases and returns what changed; `tick(now)` runs it and publishes the
changes over the WebSocket; `loop()` calls `tick()` every few seconds from the app's lifespan.

* The clock is injectable (`now`, or the module-level `clock`), so tests move time forward instead of sleeping.
* A pass is idempotent: a timeout is acted on once (the case leaves the assigned state), an alert is unique per
  (type, case, stage), a resolved alert stays resolved, and an alert escalates once. Running it twice changes nothing.
* All case changes go through services (`_move` inside a transaction), with the actor "system:escalation". On PostgreSQL
  each case is its own transaction, so dispatchers and field apps are not held up for the length of a pass.
* Production note: this runs inside the API process. With several workers every one would run the loop, so production
  needs a single-worker lock (for example one PostgreSQL advisory lock) before it is scaled out. See README.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import config, pg
from . import push
from . import services as svc
from .db import clock_override, parse_iso
from .realtime import hub
from .state_machine import TERMINAL, Status

log = logging.getLogger("emt.escalation")
S = Status
ACTOR = "system:escalation"

SEVERITY = {
    "NEW_CRITICAL_SOS": "CRITICAL",
    "NO_RESPONDER_AVAILABLE": "CRITICAL",
    "AMBULANCE_NEEDED": "CRITICAL",
    "ACCEPT_TIMEOUT": "WARNING",
    "POSSIBLE_DUPLICATE": "WARNING",
    "HOSPITAL_DECLINED": "CRITICAL",
    "HOSPITAL_NO_RESPONSE": "WARNING",
    "SOS_RATE_EXCEEDED": "WARNING",
    "RESPONDER_SOS": "CRITICAL",
    "BIKE_DECLINED": "WARNING",
    "SLA_ASSIGN_BREACH": "WARNING",
    "SLA_ON_SCENE_BREACH": "WARNING",
    "DOCTOR_DECISION_NEEDED": "CRITICAL",
    "DOCTOR_NO_RESPONSE": "CRITICAL",
    "AMBULANCE_LOCATION_OFF": "CRITICAL",
    "AMBULANCE_NOT_TRACKED": "CRITICAL",
}
# The accept timer has been won once the responder is moving: these statuses end an ACCEPT_TIMEOUT alert.
_ACCEPTED = {
    S.BIKE_EN_ROUTE, S.BIKE_ON_SCENE, S.AMBULANCE_EN_ROUTE, S.PATIENT_PICKED_UP, S.AT_HOSPITAL, S.HANDED_OVER,
}

clock = lambda: datetime.now(timezone.utc)  # noqa: E731  (replace in tests, or pass `now`)


@dataclass
class Changes:
    cases: set[int] = field(default_factory=set)
    responders: set[int] = field(default_factory=set)
    alerts: list[tuple[str, dict]] = field(default_factory=list)  # (created | updated | resolved, alert)

    def __bool__(self) -> bool:
        return bool(self.cases or self.alerts)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="milliseconds")


# ---------------------------------------------------------------- one pass

# A pass asks its lock "still mine?" (a round trip on the lock connection) at most this often. Asked before every case and
# alert it was most of a pass's statements; within a quarter of a second it can only give the same answer.
LOCK_CHECK_SEC = 0.25


def _every(check, seconds: float):
    """`check`, but run at most once per `seconds`; the first call always runs it."""
    last = float("-inf")

    def guard() -> None:
        nonlocal last
        if time.monotonic() - last >= seconds:
            check()
            last = time.monotonic()
    return guard


# What a pass reads once instead of once per case and alert: the alert settings by type, and the keys of the alerts its
# cases already have (create_alert() refuses those anyway). Set only while a pass runs; a pass has no await, so nothing
# else in this process runs in between. The unique key in the database still decides when another instance races it.
_memo: dict | None = None


def _setting(alert_type: str) -> dict | None:
    if _memo is None:
        return svc.alert_setting(alert_type)
    settings = _memo["settings"]
    if alert_type not in settings:
        settings[alert_type] = svc.alert_setting(alert_type)
    return settings[alert_type]


def run_once(now: datetime | None = None, guard=lambda: None) -> Changes:
    """One pass. `guard` is called before every unit of work (at most every LOCK_CHECK_SEC) and raises LockLost when the
    pass no longer holds its lock."""
    global _memo
    now = now or clock()
    _memo = {"settings": {}, "keys": None}
    try:
        with clock_override(now):  # events and timestamps written by this pass carry the pass's clock
            return _pass(now, _every(guard, LOCK_CHECK_SEC))
    finally:
        _memo = None


def _pass(now: datetime, guard) -> Changes:
    changes = Changes()
    try:
        _phases(now, guard, changes)
    except (svc.LockLost, pg.DeadlineExceeded) as e:  # stop here; what was committed stays, and is published
        log.warning("escalation pass stopped early: %s", e)
    return changes


def _phases(now: datetime, guard, changes: Changes) -> None:
    # No open case and no open alert: nothing can time out, be raised, resolved or escalated, so nothing more is read.
    # Hosted, the pass runs every 5 seconds around the clock, and what it reads from the database is paid for.
    watching = svc.anything_to_watch()
    if watching:
        _expire_unaccepted(now, changes, guard)
    svc.record_coverage()  # for the coverage-gap report; it follows the vehicles, so it runs with no case open too
    if not watching:
        return
    # Read before the cases: an alert another instance raises in between must not be judged against an older case list.
    open_before = svc.open_alerts()
    cases = {c["id"]: c for c in svc.list_cases("active", limit=1000)}
    if _memo is not None:
        _memo["keys"] = svc.alert_keys(list(cases))
    available = _available_responders()
    guard()
    _raise_alerts(now, cases, available, changes, guard)
    guard()
    _resolve_alerts(now, open_before, cases, available, changes, guard)
    guard()
    _escalate(now, changes, guard)


def _available_responders() -> dict[str, set[int]]:
    out: dict[str, set[int]] = {"BIKE": set(), "AMBULANCE": set()}
    for r in svc.list_responders():
        if r["status"] == "AVAILABLE":
            out[r["type"]].add(r["id"])
    return out


def _expire_unaccepted(now: datetime, changes: Changes, guard) -> None:
    timeout = timedelta(seconds=svc.dispatch_setting("accept_timeout_sec", config.ACCEPT_TIMEOUT_SEC))
    waiting = [
        c for c in svc.list_cases("active")
        if c["status"] in (S.BIKE_ASSIGNED.value, S.AMBULANCE_ASSIGNED.value)
    ]
    for c in waiting:
        since = svc.assigned_since(c["id"], c["status"])
        if since is None or now - parse_iso(since) < timeout:
            continue
        guard()
        with svc._tx():  # one case at a time: withdraw, alert and reassign together, then let other writers in
            done = svc.expire_assignment(c["id"], ACTOR, _iso(now), timeout)  # decided again under the lock
            if not done:
                continue
            changes.cases.add(c["id"])
            changes.responders.add(done["responder_id"])
            _alert(
                "ACCEPT_TIMEOUT", c, len(svc.tried_responders(c["id"])),
                f"{done['responder_code']} did not accept {c['code']} in time", now, changes,
            )
            if svc.dispatch_setting("auto_reassign", 1) >= 1:
                _reassign(c["id"], done["role"], changes)


def _reassign(case_id: int, role: str, changes: Changes) -> None:
    note = "Automatically reassigned after the accept timeout"
    try:
        after = (
            svc.assign_bike(case_id, None, ACTOR, note) if role == "BIKE"
            else svc.assign_ambulance(case_id, None, None, ACTOR, note)
        )
    except (svc.Unavailable, svc.BadRequest) as e:  # nobody left: the case waits for the dispatcher, and NO_RESPONDER fires
        log.info("no automatic reassignment for case %s: %s", case_id, e)
        return
    for rid in (after.get("bike_id"), after.get("ambulance_id")):
        if rid:
            changes.responders.add(rid)


def _alert(alert_type: str, case: dict, stage: int, message: str, now: datetime, changes: Changes) -> None:
    key = (alert_type, case["id"], stage)
    known = _memo["keys"] if _memo is not None else None
    if known is not None and key in known:
        return  # it exists already, open or resolved: create_alert() would refuse it
    setting = _setting(alert_type)
    if not setting or not setting["enabled"] or not setting["roles"]:
        return  # a disabled type is never created
    created = svc.create_alert(alert_type, case["id"], stage, SEVERITY[alert_type], message, setting["roles"], _iso(now))
    if known is not None:
        known.add(key)
    if created:
        changes.alerts.append(("created", created))


def location_report(responder_id: int, state: str, who: str, actor: str, at: str) -> dict | None:
    """The ambulance's app says its location is off on the phone (OFF), has no fix (NO_FIX) or works again (OK). While the
    ambulance must be tracked, OFF raises AMBULANCE_LOCATION_OFF at once, naming who turned it off; OFF and OK also go in
    the case's history. Returns the new alert, if any (None when this alert type is switched off)."""
    case = svc.tracked_case_of(responder_id)
    if case is None or state == "NO_FIX":  # a lost signal is caught by the silence check (AMBULANCE_NOT_TRACKED)
        return None
    if state == "OK":
        if any(not a["resolved_at"] for a in svc.alerts_of("AMBULANCE_LOCATION_OFF", case["id"])):
            svc.note_location(case, actor, f"{case['ambulance_code']}: location is on again ({who})")
        return None
    earlier = svc.alerts_of("AMBULANCE_LOCATION_OFF", case["id"])
    if any(not a["resolved_at"] and not a["acknowledged_at"] for a in earlier):
        return None  # already told, and nobody has read it yet
    svc.note_location(case, actor, f"{case['ambulance_code']}: location turned off ({who})")
    setting = svc.alert_setting("AMBULANCE_LOCATION_OFF")
    if not setting or not setting["enabled"] or not setting["roles"]:
        return None
    message = (f"{who} turned off location on {case['ambulance_code']} during {case['code']}: "
               "the ambulance cannot be tracked until it is on again")
    return svc.create_alert("AMBULANCE_LOCATION_OFF", case["id"], len(earlier), SEVERITY["AMBULANCE_LOCATION_OFF"], message,
                            setting["roles"], at)


def _silent_for(c: dict, now: datetime) -> float | None:
    """Seconds since this case's ambulance was last heard of, or None when it is not being tracked right now."""
    if not svc.is_tracked(c):
        return None
    heard = [parse_iso(t) for t in (svc.get_responder(c["ambulance_id"]).get("last_seen"), svc.tracked_since(c["id"])) if t]
    return (now - max(heard)).total_seconds() if heard else None


def _tracking_alert(now: datetime, c: dict, changes: Changes) -> None:
    """No position from the ambulance for LOCATION_SILENCE_SEC while it must be tracked: phone off, app closed, location
    off, or no signal. Raised again after it was resolved, if the ambulance goes quiet again."""
    silent = _silent_for(c, now)
    if silent is None or silent < svc.LOCATION_SILENCE_SEC:
        return
    earlier = svc.alerts_of("AMBULANCE_NOT_TRACKED", c["id"])
    if any(not a["resolved_at"] for a in earlier):
        return
    crew = svc.crew_on(c["ambulance_id"])
    _alert("AMBULANCE_NOT_TRACKED", c, len(earlier),
           f"No position from {c['ambulance_code']} for {int(silent // 60)} min during {c['code']}{f' (crew: {crew})' if crew else ''}: "
           "it cannot be tracked. Call the crew", now, changes)


# The reason a rider may give only while the dashboard has them on another case. A bike that is offered a case is
# free, so the alert says when the dashboard knows of no such case.
BUSY_REASON = "Handling another incident"


def bike_declined(before: dict, reason: str | None, at: str) -> dict | None:
    """The alert that tells dispatch a rider declined an offer, with the reason they gave. `before`: the case while it
    was still offered to that bike. None when this alert type is switched off."""
    setting = svc.alert_setting("BIKE_DECLINED")
    if not setting or not setting["enabled"] or not setting["roles"]:
        return None
    reason = " ".join((reason or "").split())
    message = f"{before['bike_code']} declined {before['code']} in {before['area']}: {reason or 'no reason given'}"
    if reason.lower() == BUSY_REASON.lower() and not svc.other_open_case_of_bike(before["bike_id"], before["id"]):
        message += ". The dashboard shows no other case for this bike."
    stage = len(svc.tried_responders(before["id"]))  # each decline of the same case is its own alert
    return svc.create_alert("BIKE_DECLINED", before["id"], stage, SEVERITY["BIKE_DECLINED"], message, setting["roles"], at)


def _needs_responder(case: dict) -> list[str]:
    """Responder types a case is waiting for, or [] if it is not waiting for one."""
    if case["status"] == S.TRIAGED.value:
        if case.get("doctor_decision"):  # dispatch sends what the doctor decided
            return [case["doctor_decision"]]
        return ["BIKE", "AMBULANCE"] if case["priority"] == "CRITICAL" else ["BIKE"]
    if case["status"] == S.AMBULANCE_REQUESTED.value:
        return ["AMBULANCE"]
    return []


def _nobody_free(case: dict, available: dict[str, set[int]]) -> bool:
    types = _needs_responder(case)
    if not types:
        return False
    tried = svc.tried_responders(case["id"])
    return all(not (available[t] - tried) for t in types)


def _raise_alerts(now: datetime, cases: dict[int, dict], available: dict, changes: Changes, guard) -> None:
    for c in cases.values():
        guard()
        _doctor_step(now, c, changes)
        if c["priority"] == "CRITICAL" and c["status"] in (S.NEW.value, S.TRIAGED.value):
            _alert("NEW_CRITICAL_SOS", c, 0, f"Critical SOS {c['code']} in {c['area']}: {c['description'] or 'no description'}", now, changes)
        if c["status"] == S.AMBULANCE_REQUESTED.value and c["bike_id"]:  # the bike reported that the patient needs a hospital
            _alert("AMBULANCE_NEEDED", c, len(svc.tried_responders(c["id"])),  # again if an ambulance declined or timed out
                   f"{c['bike_code']} needs an ambulance for {c['code']} in {c['area']}", now, changes)
        if _nobody_free(c, available):
            tried = len(svc.tried_responders(c["id"]))
            extra = f" ({tried} already tried)" if tried else ""
            _alert("NO_RESPONDER_AVAILABLE", c, tried, f"No responder available for {c['code']} in {c['area']}{extra}", now, changes)
        if c.get("duplicate_suggestions"):
            best = svc.suggested_links(c["id"])[0]
            more = f" (+{c['duplicate_suggestions'] - 1} more)" if c["duplicate_suggestions"] > 1 else ""
            _alert("POSSIBLE_DUPLICATE", c, 0,
                   f"{c['code']} may be the same incident as {best['other_code']} ({best['distance_m']:g} m, {best['minutes_apart']:g} min apart){more}", now, changes)
        _hospital_alerts(now, c, changes)
        _tracking_alert(now, c, changes)
        sla = c["sla"]
        if sla["assign_breached"] and sla["assigned_at"] is None:
            _alert("SLA_ASSIGN_BREACH", c, 0, f"{c['code']} has waited {sla['assign_min']:g} min for a responder (target {sla['assign_target_min']:g})", now, changes)
        if sla["on_scene_breached"] and sla["on_scene_at"] is None:
            _alert("SLA_ON_SCENE_BREACH", c, 0, f"{c['code']}: no responder on scene after {sla['on_scene_min']:g} min (target {sla['on_scene_target_min']:g})", now, changes)


def _doctor_step(now: datetime, c: dict, changes: Changes) -> None:
    """A new case is the doctor's first: they are alerted. With no decision in time it is forwarded to dispatch, once."""
    until = c.get("doctor_wait_until")
    if until and now < parse_iso(until):
        _alert("DOCTOR_DECISION_NEEDED", c, 0, f"New SOS {c['code']} in {c['area']}: call the caller, then set the priority and the vehicle", now, changes)
    elif until and svc.forward_to_dispatch(c["id"], _iso(now), ACTOR):
        c["doctor_forwarded_at"], c["doctor_wait_until"] = _iso(now), None  # the rest of this pass sees it forwarded
        changes.cases.add(c["id"])
    if c.get("doctor_forwarded_at") and c["status"] == S.NEW.value:
        _alert("DOCTOR_NO_RESPONSE", c, 0, f"No doctor's decision for {c['code']} in {c['area']}: set the priority and assign", now, changes)


def _hospital_alerts(now: datetime, c: dict, changes: Changes) -> None:
    """Pre-alert problems. The stage is the pre-alert's id, so a new pre-alert to another hospital can alert again.
    Messages carry codes, hospital names and the decline reason label only: never clinical details."""
    pre = c.get("prealert")
    if not pre:
        return
    if pre["status"] == "DECLINED" and c["hospital_id"] is None:
        next_best = c.get("hospital_suggestion")
        hint = f". Suggested next: {next_best['name']}" if next_best else ". No other hospital has a free bed"
        _alert("HOSPITAL_DECLINED", c, pre["id"],
               f"{pre['hospital_name']} declined {c['code']} ({svc.PREALERT_DECLINE_REASONS[pre['decline_reason']]}){hint}", now, changes)
    if pre["status"] == "SENT":
        limit = svc.dispatch_setting("hospital_response_timeout_min", config.HOSPITAL_RESPONSE_TIMEOUT_MIN)
        if now - parse_iso(pre["sent_at"]) >= timedelta(minutes=limit):
            _alert("HOSPITAL_NO_RESPONSE", c, pre["id"],
                   f"{pre['hospital_name']} has not answered the pre-alert for {c['code']} after {limit:g} min", now, changes)


def _still_true(alert: dict, case: dict | None, available: dict, now: datetime | None = None) -> bool:
    """Is the condition behind an open alert still true? A closed or missing case clears everything."""
    if alert["alert_type"] == "RESPONDER_SOS":  # a person in danger: open until resolved, whatever the case does
        return svc.sos_is_open(alert["stage"])
    if case is None or not case["is_active"]:
        return False
    kind, status = alert["alert_type"], Status(case["status"])
    if kind == "BIKE_DECLINED":  # something to read, not a state of the case: open until a dispatcher has seen it
        return not alert["acknowledged_at"]
    if kind == "AMBULANCE_LOCATION_OFF":  # who turned it off: open until a dispatcher has seen it, or the patient is handed over
        return svc.is_tracked(case) and not alert["acknowledged_at"]
    if kind == "AMBULANCE_NOT_TRACKED":  # over once positions come in again, or the patient is handed over
        silent = _silent_for(case, now or clock())
        return silent is not None and silent >= svc.LOCATION_SILENCE_SEC
    if kind == "NEW_CRITICAL_SOS":
        return case["priority"] == "CRITICAL" and status in (S.NEW, S.TRIAGED)
    if kind == "DOCTOR_DECISION_NEEDED":
        return bool(case.get("doctor_wait_until"))  # over once the doctor decided, dispatch took it or it was forwarded
    if kind == "DOCTOR_NO_RESPONSE":
        return status == S.NEW
    if kind == "ACCEPT_TIMEOUT":
        return status not in _ACCEPTED
    if kind == "AMBULANCE_NEEDED":
        return status == S.AMBULANCE_REQUESTED
    if kind == "NO_RESPONDER_AVAILABLE":
        return _nobody_free(case, available)
    if kind == "POSSIBLE_DUPLICATE":
        return bool(case.get("duplicate_suggestions"))
    if kind == "HOSPITAL_DECLINED":
        return case["hospital_id"] is None  # resolved as soon as a new destination is chosen
    if kind == "HOSPITAL_NO_RESPONSE":
        pre = case.get("prealert")
        return bool(pre) and pre["status"] == "SENT" and pre["id"] == alert["stage"]
    if kind == "SLA_ASSIGN_BREACH":
        return case["sla"]["assigned_at"] is None
    if kind == "SLA_ON_SCENE_BREACH":
        return case["sla"]["on_scene_at"] is None
    return True


def _resolve_alerts(now: datetime, alerts: list[dict], cases: dict[int, dict], available: dict, changes: Changes, guard) -> None:
    for a in alerts:
        guard()
        case = cases.get(a["case_id"]) if a["case_id"] else None
        if a["case_id"] and case is None:  # not active any more (closed, cancelled)
            case = None
        if not _still_true(a, case, available, now):
            changes.alerts.append(("resolved", svc.resolve_alert(a["id"], _iso(now))))


def _escalate(now: datetime, changes: Changes, guard) -> None:
    for a in svc.open_alerts():
        guard()
        if a["acknowledged_at"] or a["escalation_level"] >= 1:
            continue
        setting = _setting(a["alert_type"])
        if not setting or not setting["enabled"]:
            continue
        if now - parse_iso(a["created_at"]) >= timedelta(minutes=setting["escalate_after_minutes"]):
            with svc._tx():
                current = svc.get_alert(a["id"])  # it may have been acknowledged meanwhile
                if current["open"] and not current["acknowledged_at"] and current["escalation_level"] < 1:
                    changes.alerts.append(("updated", svc.escalate_alert(a["id"], setting["escalate_to_roles"], _iso(now))))


# ---------------------------------------------------------------- publishing and the loop

async def publish(changes: Changes) -> None:
    for case_id in changes.cases:
        case = svc.get_case(case_id)
        await hub.broadcast({"type": "case", "case": case}, on_case=svc.responders_on_case(case))
        push.offer(case)
    for rid in changes.responders:
        await hub.broadcast({"type": "responder", "responder": svc.get_responder(rid)})
    if changes.cases or changes.responders:
        await hub.broadcast({"type": "stats", "stats": svc.stats()})
    for event, alert in changes.alerts:
        # Resolved alerts are re-read so the message carries the final state; only recipient roles get it.
        await hub.broadcast({"type": "alert", "event": event, "alert": svc.get_alert(alert["id"])}, roles=alert["roles"])


async def tick(now: datetime | None = None) -> Changes:
    """One pass, then publish what changed. Only one pass runs at a time across all instances (see services.exclusive): a
    caller that finds another pass running returns at once with no changes, and the running pass does the work."""
    token = None if pg.has_deadline() else pg.start_deadline(config.PG_PASS_DEADLINE_SEC)  # from a request: its own deadline applies
    try:
        with svc.exclusive() as lock:
            if not lock.acquired:
                return Changes()
            changes = run_once(now, lock.check)
    finally:
        if token is not None:
            pg.end_deadline(token)
    if changes:  # published after the pass committed, so a dashboard that re-reads sees the new state
        await publish(changes)
    return changes


async def loop(interval: float) -> None:
    while True:
        try:
            await tick()
        except Exception:  # a bad pass must not stop the loop
            log.exception("escalation pass failed")
        await asyncio.sleep(interval)
