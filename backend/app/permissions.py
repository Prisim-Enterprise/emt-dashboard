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
#   cases.view            GET /cases, /cases/{id}                       (all cases), GET /overview (the Operations overview's counts)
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
#   ops.view              GET /areas, /responders (all), /stats, /responders/{id}/assignments (any vehicle's mission history)
#   hospitals.view        GET /hospitals
#   responders.view_self  GET /responders returns just the device's own record; GET /responders/{id}/assignments for its own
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
#   cases.decide          POST /cases/{id}/doctor-decision: the doctor's priority and vehicle (bike or ambulance) for a case
#                         nobody is assigned to yet; dispatch then assigns that vehicle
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
#   attendance.self       GET /me/attendance, POST /me/attendance/check-in and /check-out: a person signed in with their phone
#   attendance.view       GET /attendance, /attendance/week and the photos (personal data of staff); GET /duty (shift
#                         records: when and where each vehicle went online and offline, and the crew's note)
#   attendance.review     POST /attendance/{id}/review: approve or reject a record
#   roster.view           GET /roster/week and /roster/now: the shift plan, its cover, and who is on shift now (names, roles,
#                         vehicles; no ID numbers), WebSocket "roster"
#   roster.manage         PUT /roster/{day}/{rider_id}, POST /roster/copy-week: plan shifts
#                         (a person's own shifts, GET /me/roster, come with attendance.self)
#   pay.manage            GET /pay/week, GET and PUT /pay/rates and /pay/bonus: what each person earns (ADMIN only)
#   cases.caller          POST /cases/{id}/caller-cancel, /caller-location and /photos: the user app, only for a case it raised
#   bookings.view         GET /bookings, /bookings/{id}: customer home-visit and ambulance bookings, WebSocket "booking"
#   bookings.manage       POST /bookings/{id}/assign, /mark-paid, /cancel (staff)
#   services.manage       PUT /services/{option}: change a bookable service's price, pause or resume it
#   customer.self         /api/app/v1/...: the customer app's own profile, consent, records, bookings, notifications
#                         and devices (USER_APP only; each install sees only its own data)
#   patients.view         GET /patients...: customers' family profiles and the documents they chose to share with doctors
#                         (health data; every opening is logged), WebSocket "patient"
#   announcements.manage  GET/POST /admin/announcements, withdraw one (admin: messages to the field apps)
#   announcements.read    GET /announcements: the announcements addressed to the caller's own kind of app
#   cases.delete          GET /admin/requests, /admin/requests/deleted, POST /cases/{id}/delete: an admin removes a finished
#                         request with a reason, POST /cases/{id}/restore brings a deleted one back with a reason
#                         (admin only, never grantable)
#   roles.manage          GET/PUT /admin/role-permissions: what each staff role may do (admin only, never grantable)
#   demo.remove           GET /admin/demo-data, POST /admin/demo-data/remove: delete the demo data and test requests (admin only, never grantable)
#   apps.connect          GET /admin/connected-apps and /admin/connected-apps/{id} (who has the app, with their details), POST /admin/connected-apps/{id}/disconnect and /connect: see which field apps
#                         are connected, disconnect one with a reason, connect it again (admin only, never grantable)
#   records.view          GET /records, /records/{id}, /records/export (CSV), POST /records/{id}/printed: every patient record
#                         with all its details and who handled it (admin only, never grantable; exports and printouts are logged)
#   dev.reset             POST /dev/reset (also needs EMT_ENV=dev)
PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.ADMIN: frozenset({ALL}),
    Role.DISPATCH: frozenset({
        "cases.view", "cases.create", "cases.create_call", "cases.triage", "cases.assign",
        "cases.assign_hospital", "cases.transition.any", "cases.merge", "cases.clinical", "feedback.give",
        "clinical.view", "patient.edit", "chat.view", "chat.post", "chat.call",
        "ops.view", "hospitals.view", "responders.manage", "master.view", "alerts.view", "alerts.ack", "crew.view",
        "bookings.view", "bookings.manage", "roster.view",
    }),
    Role.OPERATIONS: frozenset({
        "cases.view", "clinical.view", "cases.assign_hospital", "cases.transition.handover_close", "chat.view", "chat.post", "chat.call", "reports.view",
        "ops.view", "hospitals.view", "master.view", "alerts.view", "alerts.ack", "crew.view", "bookings.view", "bookings.manage",
        "services.manage",
        "attendance.view", "attendance.review", "roster.view", "roster.manage",
    }),
    Role.DOCTOR: frozenset({"cases.view", "patients.view", "alerts.view", "clinical.view", "guidance.give", "cases.decide", "body.mark", "treatment.update", "chat.view", "chat.post", "chat.call"}),
    Role.AUDITOR: frozenset({"cases.view", "ops.view", "hospitals.view", "master.view", "config.audit_view", "alerts.view", "chat.view", "reports.view", "audit.view", "crew.view", "roster.view"}),
    Role.USER_APP: frozenset({"cases.create", "cases.view_own", "feedback.give", "patient.edit", "customer.self", "cases.caller", "announcements.read"}),
    Role.RESPONDER: frozenset({
        "cases.view_scoped", "cases.transition.assigned", "hospitals.view",
        "responders.view_self", "responders.self", "cases.clinical", "patient.edit", "vitals.record", "chat.scoped", "announcements.read", "push.receive", "sos.raise", "crew.duty", "attendance.self",
    }),
    Role.HOSPITAL: frozenset({
        "cases.view_scoped", "cases.transition.own_hospital", "prealerts.respond", "hospitals.update_beds", "treatment.update", "chat.scoped",
    }),
}


# The roles an admin may adjust on the Roles page. ADMIN always holds everything; device roles are fixed, because their
# permissions go with per-record rules in auth.py.
EDITABLE_ROLES = (Role.DISPATCH, Role.OPERATIONS, Role.DOCTOR, Role.AUDITOR)

# What the admin may give to or take from those roles: (permission, group, what it allows, health data?).
# Anything not listed here stays as written above: account and role administration (users.manage, roles.manage),
# dev.reset, and the permissions that only make sense for a field device.
EDITABLE: tuple[tuple[str, str, str, bool], ...] = (
    ("cases.view", "Emergencies", "See the emergency queue and open a case", False),
    ("clinical.view", "Emergencies", "See patient names, phones and clinical details on a case", True),
    ("cases.create", "Emergencies", "Raise a new case", False),
    ("cases.create_call", "Emergencies", "Log a phone call as a case and set its priority", False),
    ("cases.triage", "Emergencies", "Set or change a case's priority", False),
    ("cases.decide", "Emergencies", "Make the doctor's decision: priority and bike or ambulance", False),
    ("cases.assign", "Emergencies", "Assign a bike or an ambulance", False),
    ("cases.assign_hospital", "Emergencies", "Choose the destination hospital", False),
    ("cases.transition.any", "Emergencies", "Move a case to any status", False),
    ("cases.transition.handover_close", "Emergencies", "Mark a case handed over or closed", False),
    ("cases.merge", "Emergencies", "Join duplicate cases", False),
    ("cases.clinical", "Emergencies", "Write the assessment note and needed specialty", True),
    ("patient.edit", "Emergencies", "Edit patient details on a case", True),
    ("guidance.give", "Emergencies", "Give medical guidance on a case", True),
    ("body.mark", "Emergencies", "Mark injuries on the body figure", True),
    ("treatment.update", "Emergencies", "Record treatment updates after handover", True),
    ("feedback.give", "Emergencies", "Record caller feedback on a case", False),
    ("chat.view", "Case chat", "Read case chat threads", False),
    ("chat.post", "Case chat", "Post in case chat threads", False),
    ("chat.call", "Case chat", "Log a call made outside the system", False),
    ("alerts.view", "Alerts", "See the alerts addressed to the role", False),
    ("alerts.ack", "Alerts", "Acknowledge alerts", False),
    ("ops.view", "Fleet and map", "See areas, vehicles and the live numbers", False),
    ("hospitals.view", "Fleet and map", "See hospitals and their beds", False),
    ("responders.manage", "Fleet and map", "Change a vehicle's status", False),
    ("roster.view", "Fleet and map", "See the shift roster and who is on shift now", False),
    ("roster.manage", "Fleet and map", "Plan shifts on the roster", False),
    ("patients.view", "Patient records", "Open customers' family profiles and the documents they shared with doctors", True),
    ("bookings.view", "Bookings", "See customer bookings", False),
    ("bookings.manage", "Bookings", "Assign, mark paid and cancel bookings", False),
    ("services.manage", "Bookings", "Change service prices, pause or resume a service", False),
    ("reports.view", "Reports and audit", "See and export reports", False),
    ("audit.view", "Reports and audit", "See and export the audit log", False),
    ("config.audit_view", "Reports and audit", "See the log of admin changes", False),
    ("master.view", "Administration", "See master data and rules", False),
    ("master.manage", "Administration", "Change hierarchy, hospitals, doctors and fleet", False),
    ("rules.manage", "Administration", "Change SLA rules, priorities and alert settings", False),
    ("installs.manage", "Administration", "Block app installs and set the registration key", False),
    ("announcements.manage", "Administration", "Send announcements to the apps", False),
)
EDITABLE_KEYS = frozenset(e[0] for e in EDITABLE)

# Admin changes to the table above, as {role name: {permission: granted}}. services.py supplies it from the database
# (role_permission_overrides); until then, and for anything not overridden, the table above decides.
_overrides_source = lambda: {}  # noqa: E731


def set_overrides_source(source) -> None:
    global _overrides_source
    _overrides_source = source


def granted_to(role: Role) -> frozenset[str]:
    """What the role holds right now: its defaults with the admin's changes applied."""
    base = PERMISSIONS[role]
    if role not in EDITABLE_ROLES:
        return base
    changes = _overrides_source().get(role.value)
    if not changes:
        return base
    changes = {p: on for p, on in changes.items() if p in EDITABLE_KEYS}  # a stale row can never grant anything else
    return frozenset((base | {p for p, on in changes.items() if on}) - {p for p, on in changes.items() if not on})


def has_permission(role: Role, permission: str) -> bool:
    granted = granted_to(role)
    return ALL in granted or permission in granted


def permissions_of(role: Role) -> list[str]:
    granted = granted_to(role)
    return ["*"] if ALL in granted else sorted(granted)
