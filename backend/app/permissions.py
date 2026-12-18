"""Roles and what each may do. Pure data: no database, no web framework.

A permission is a plain string. `auth.require("cases.triage")` guards an endpoint with it. Device roles
(responder, hospital) also need a per-record check (their own case / their own hospital): those live in
auth.py next to the endpoint guards, and the permissions below only say that the role is *eligible*.
"""

from enum import Enum


class Role(str, Enum):
    # Staff
    ADMIN = "ADMIN"
    DISPATCH = "DISPATCH"
    OPERATIONS = "OPERATIONS"
    DOCTOR = "DOCTOR"
    AUDITOR = "AUDITOR"
    # Devices (field apps); responder and hospital accounts are bound to one record
    USER_APP = "USER_APP"
    RESPONDER = "RESPONDER"
    HOSPITAL = "HOSPITAL"


DEVICE_ROLES = {Role.USER_APP, Role.RESPONDER, Role.HOSPITAL}

ALL = "*"  # ADMIN holds every permission

# Permission names, with the endpoints they guard:
#   cases.view            GET /cases, /cases/{id}                       (all cases)
#   cases.view_scoped     same endpoints, but only the device's own case(s)
#   cases.create          POST /cases (source APP, no priority)
#   cases.create_call     ...with source=CALL or a priority set (phone call-taker)
#   cases.triage          POST /cases/{id}/triage
#   cases.assign          candidates, assign-bike, request-ambulance, assign-ambulance
#   cases.assign_hospital POST /cases/{id}/assign-hospital
#   cases.transition.any            POST /cases/{id}/transition, any target
#   cases.transition.handover_close ...only HANDED_OVER and CLOSED
#   cases.transition.assigned       ...only the responder's own assigned case, targets by vehicle type
#   cases.transition.own_hospital   ...only HANDED_OVER, only for cases going to the device's hospital
#   ops.view              GET /areas, /responders (all), /stats
#   hospitals.view        GET /hospitals
#   responders.view_self  GET /responders returns just the device's own record
#   responders.manage     POST /responders/{id}/status for any responder
#   responders.self       POST /responders/{id}/location and /status for the device's own responder only
#   master.view           GET divisions, wards, specialties, doctors, partners, rules, alert settings, and
#                         ?include_inactive=true on /areas, /hospitals, /responders
#   master.manage         POST/PATCH /admin/{divisions,areas,wards,specialties,hospitals,doctors,partners,responders,riders}
#   rules.manage          PUT /admin/rules/..., /admin/alert-settings/...
#   users.manage          GET /admin/riders, /admin/users (list, create, change role, deactivate, reset password),
#                         POST /admin/responders/{id}/login (a vehicle's app login)
#   cases.merge           POST /cases/{id}/merge, /cases/{id}/duplicates/{other}/dismiss, /cases/{id}/callers (duplicate handling)
#   cases.clinical        POST /cases/{id}/clinical (needed specialty, assessment note); a responder only on its own case
#   prealerts.respond     POST /cases/{id}/prealert/accept and /decline; a hospital device only for its own hospital
#   hospitals.update_beds POST /hospitals/{id}/beds; a hospital device only for its own hospital
#   treatment.update      POST /cases/{id}/treatment; a hospital device only for the destination hospital, after handover
#   feedback.give         POST /cases/{id}/feedback; the user app only for a case it created
#   clinical.view         patient details, vitals, assessment, guidance, treatment updates and case history (health data).
#                         Without it a role that can view cases sees them with names and phones masked and no clinical fields.
#                         The responder on a case and the hospital it is going to see that case's clinical data too (per-record rule).
#   patient.edit          POST /cases/{id}/patient; the user app only for a case it raised, a responder only for the case it is on
#   vitals.record         POST /cases/{id}/vitals; only the responder assigned to the case
#   guidance.give         POST /cases/{id}/guidance (a doctor's medical guidance)
#   chat.view             GET /cases/{id}/chat, chat read marker and unread counts, WebSocket "chat" (staff: any case)
#   chat.post             POST /cases/{id}/chat on an open case
#   body.mark             POST /cases/{id}/body-marks, DELETE /cases/{id}/body-marks/{mark_id} (the doctor's body figure)
#   chat.call             POST /cases/{id}/chat/call (log a call made outside the system)
#   chat.scoped           responder devices (the case they are on) and hospital devices (while they are the destination):
#                         read and post in that one thread only, per-record rule in auth.chat_access
#   reports.view          GET /reports/{name} and its CSV export (counts and times only; no patient data)
#   audit.view            GET /audit-log and its CSV export (read-only; patient names and phones masked without clinical.view)
#   cases.view_own        GET /cases and /cases/{id} for the user app: only cases its install created, customer fields only
#   installs.manage       GET /admin/installs, block and unblock an install, set the app registration key
#   alerts.view           GET /alerts (the open ones addressed to your role), GET /cases/{id}/alerts, WebSocket "alert"
#   alerts.ack            POST /alerts/{id}/acknowledge (only for an alert your role is a recipient of)
#   config.audit_view     GET /admin/audit
#   sos.raise             POST /responders/{id}/sos (and GET, and .../sos/{sos_id}/cancel): a responder device for its own vehicle
#                         only. Staff resolve an SOS with alerts.ack (POST /sos/{id}/resolve) and list them with alerts.view (GET /sos).
#   push.receive          POST /me/push-token and /me/push-token/remove: a responder device asks for push messages about its own offers
#   crew.duty             GET /crew/me, POST /crew/shift/start and /end, GET /crew/checklist/template, POST /crew/checklist:
#                         a responder device only, and only when an ambulance DRIVER or PARAMEDIC signed in with a phone code
#   crew.view             GET /crew/shifts and /crew/checklists/{id} (who is on duty in which ambulance, and their vehicle checks)
#   cases.caller          POST /cases/{id}/caller-cancel, /caller-location and /photos: the user app, only for a case it raised
#   bookings.view         GET /bookings, /bookings/{id}: customer home-visit and ambulance bookings, WebSocket "booking"
#   bookings.manage       POST /bookings/{id}/assign, /mark-paid, /cancel (staff)
#   services.manage       PUT /services/{option}: change a bookable service's price, pause or resume it
#   customer.self         /api/app/v1/...: the customer app's own profile, consent, records, bookings, notifications
#                         and devices (USER_APP only; each install sees only its own data)
#   patients.view         GET /patients...: customers' family profiles and the documents they chose to share with doctors
#                         (health data; every opening is logged), WebSocket "patient"
#   dev.reset             POST /dev/reset (also needs EMT_ENV=dev)
PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.ADMIN: frozenset({ALL}),
    Role.DISPATCH: frozenset({
        "cases.view", "cases.create", "cases.create_call", "cases.triage", "cases.assign",
        "cases.assign_hospital", "cases.transition.any", "cases.merge", "cases.clinical", "feedback.give",
        "clinical.view", "patient.edit", "chat.view", "chat.post", "chat.call",
        "ops.view", "hospitals.view", "responders.manage", "master.view", "alerts.view", "alerts.ack", "crew.view",
        "bookings.view", "bookings.manage",
    }),
    Role.OPERATIONS: frozenset({
        "cases.view", "clinical.view", "cases.assign_hospital", "cases.transition.handover_close", "chat.view", "chat.post", "chat.call", "reports.view",
        "ops.view", "hospitals.view", "master.view", "alerts.view", "alerts.ack", "crew.view", "bookings.view", "bookings.manage",
        "services.manage",
    }),
    Role.DOCTOR: frozenset({"cases.view", "patients.view", "alerts.view", "clinical.view", "guidance.give", "body.mark", "treatment.update", "chat.view", "chat.post", "chat.call"}),
    Role.AUDITOR: frozenset({"cases.view", "ops.view", "hospitals.view", "master.view", "config.audit_view", "alerts.view", "chat.view", "reports.view", "audit.view", "crew.view"}),
    Role.USER_APP: frozenset({"cases.create", "cases.view_own", "feedback.give", "patient.edit", "customer.self", "cases.caller"}),
    Role.RESPONDER: frozenset({
        "cases.view_scoped", "cases.transition.assigned", "hospitals.view",
        "responders.view_self", "responders.self", "cases.clinical", "patient.edit", "vitals.record", "chat.scoped", "push.receive", "sos.raise", "crew.duty",
    }),
    Role.HOSPITAL: frozenset({
        "cases.view_scoped", "cases.transition.own_hospital", "prealerts.respond", "hospitals.update_beds", "treatment.update", "chat.scoped",
    }),
}


def has_permission(role: Role, permission: str) -> bool:
    granted = PERMISSIONS[role]
    return ALL in granted or permission in granted


def permissions_of(role: Role) -> list[str]:
    granted = PERMISSIONS[role]
    return ["*"] if ALL in granted else sorted(granted)
