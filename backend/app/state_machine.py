"""Case lifecycle: the single source of truth for what can happen to an emergency case.

Every app (user SOS app, bike responder app, ambulance app, hospital portal, dashboard)
moves a case only through these transitions. Each transition is stored as a CaseEvent,
which is what SLA timers, TAT reports and the audit trail are built from.
"""

from enum import Enum


class Status(str, Enum):
    NEW = "NEW"                                  # SOS received, not yet reviewed
    TRIAGED = "TRIAGED"                          # priority set by dispatcher
    BIKE_ASSIGNED = "BIKE_ASSIGNED"              # waiting for bike responder to accept
    BIKE_EN_ROUTE = "BIKE_EN_ROUTE"
    BIKE_ON_SCENE = "BIKE_ON_SCENE"              # first responder assessing patient
    AMBULANCE_REQUESTED = "AMBULANCE_REQUESTED"  # transport needed, no ambulance yet
    AMBULANCE_ASSIGNED = "AMBULANCE_ASSIGNED"    # waiting for ambulance crew to accept
    AMBULANCE_EN_ROUTE = "AMBULANCE_EN_ROUTE"
    PATIENT_PICKED_UP = "PATIENT_PICKED_UP"      # in transit to hospital
    AT_HOSPITAL = "AT_HOSPITAL"
    HANDED_OVER = "HANDED_OVER"                  # hospital has taken over treatment
    CLOSED = "CLOSED"
    CLOSED_NO_TRANSPORT = "CLOSED_NO_TRANSPORT"  # treated on scene, no hospital needed
    CANCELLED = "CANCELLED"
    DUPLICATE = "DUPLICATE"


class Priority(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    NORMAL = "NORMAL"


S = Status

TRANSITIONS: dict[Status, set[Status]] = {
    # DUPLICATE (merged into another case) is possible until a responder has reached the scene; services refuses it
    # for a case where care has already started. An ambulance on its way is not stopped by a merge.
    S.NEW: {S.TRIAGED, S.CANCELLED, S.DUPLICATE},
    # Critical cases may skip the bike and go straight to an ambulance.
    S.TRIAGED: {S.BIKE_ASSIGNED, S.AMBULANCE_REQUESTED, S.CANCELLED, S.DUPLICATE},
    # Back to TRIAGED = bike declined or did not accept in time; dispatcher reassigns.
    S.BIKE_ASSIGNED: {S.BIKE_EN_ROUTE, S.TRIAGED, S.CANCELLED, S.DUPLICATE},
    S.BIKE_EN_ROUTE: {S.BIKE_ON_SCENE, S.CANCELLED, S.DUPLICATE},
    S.BIKE_ON_SCENE: {S.AMBULANCE_REQUESTED, S.CLOSED_NO_TRANSPORT},
    S.AMBULANCE_REQUESTED: {S.AMBULANCE_ASSIGNED, S.CANCELLED, S.DUPLICATE},
    # Back to AMBULANCE_REQUESTED = ambulance declined.
    S.AMBULANCE_ASSIGNED: {S.AMBULANCE_EN_ROUTE, S.AMBULANCE_REQUESTED, S.CANCELLED, S.DUPLICATE},
    S.AMBULANCE_EN_ROUTE: {S.PATIENT_PICKED_UP, S.CANCELLED},
    S.PATIENT_PICKED_UP: {S.AT_HOSPITAL},
    S.AT_HOSPITAL: {S.HANDED_OVER},
    S.HANDED_OVER: {S.CLOSED},
}

TERMINAL = {S.CLOSED, S.CLOSED_NO_TRANSPORT, S.CANCELLED, S.DUPLICATE}

# Cases a dispatcher must act on right now.
NEEDS_DISPATCHER = {S.NEW, S.TRIAGED, S.AMBULANCE_REQUESTED}

# KPI buckets shown on the dashboard (Waiting / Responding / On-scene / In transit / At hospital).
BUCKETS: dict[str, set[Status]] = {
    "waiting": {S.NEW, S.TRIAGED},
    "responding": {S.BIKE_ASSIGNED, S.BIKE_EN_ROUTE},
    "on_scene": {S.BIKE_ON_SCENE, S.AMBULANCE_REQUESTED, S.AMBULANCE_ASSIGNED, S.AMBULANCE_EN_ROUTE},
    "in_transit": {S.PATIENT_PICKED_UP},
    "at_hospital": {S.AT_HOSPITAL, S.HANDED_OVER},
}

# When the case reaches one of these, the bike / ambulance is free for the next case.
RELEASES_BIKE = {S.TRIAGED, S.PATIENT_PICKED_UP, S.CLOSED_NO_TRANSPORT, S.CANCELLED, S.DUPLICATE}
RELEASES_AMBULANCE = {S.AMBULANCE_REQUESTED, S.HANDED_OVER, S.CANCELLED, S.DUPLICATE}


class TransitionError(ValueError):
    pass


def check(current: Status, target: Status) -> None:
    if target not in TRANSITIONS.get(current, set()):
        allowed = sorted(t.value for t in TRANSITIONS.get(current, set()))
        raise TransitionError(
            f"Cannot move case from {current.value} to {target.value}. Allowed: {allowed or 'none (case is closed)'}"
        )


def bucket_of(status: Status) -> str | None:
    for name, members in BUCKETS.items():
        if status in members:
            return name
    return None
