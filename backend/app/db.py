"""SQLite storage using Python's built-in sqlite3.

SQLAlchemy's compiled extension is blocked by Windows Application Control on the dev PC,
so Phase 0 talks to SQLite directly. All SQL lives in this file, services.py, master.py, reports.py and customer.py; moving
to PostgreSQL + PostGIS later means replacing this layer, not the API.
"""

import logging
import random
import sqlite3
from datetime import datetime, timezone

from . import config, emergency, pg
from .config import DB_PATH
from .permissions import Role
from .security import hash_password

log = logging.getLogger("emt.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS divisions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS areas (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    division_id INTEGER NOT NULL REFERENCES divisions(id),
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
-- boundary is a GeoJSON Polygon / MultiPolygon as text, or NULL while the ward has no outline yet.
CREATE TABLE IF NOT EXISTS wards (
    id INTEGER PRIMARY KEY,
    area_id INTEGER NOT NULL REFERENCES areas(id),
    name TEXT NOT NULL,
    number INTEGER NOT NULL UNIQUE,
    boundary TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS specialties (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS hospitals (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    area_id INTEGER NOT NULL REFERENCES areas(id),
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    beds_available INTEGER NOT NULL DEFAULT 0,
    beds_updated_at TEXT,                       -- when the bed count was last set by the hospital or an admin
    phone TEXT,
    partner INTEGER NOT NULL DEFAULT 0 CHECK (partner IN (0, 1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS hospital_specialties (
    hospital_id INTEGER NOT NULL REFERENCES hospitals(id),
    specialty_id INTEGER NOT NULL REFERENCES specialties(id),
    PRIMARY KEY (hospital_id, specialty_id)
);
CREATE TABLE IF NOT EXISTS doctors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    hospital_id INTEGER NOT NULL REFERENCES hospitals(id),
    specialty_id INTEGER NOT NULL REFERENCES specialties(id),
    phone TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS ambulance_partners (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    contact TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS responders (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL CHECK (type IN ('BIKE', 'AMBULANCE')),
    area_id INTEGER NOT NULL REFERENCES areas(id),
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'BUSY', 'OFFLINE')),
    current_case_id INTEGER REFERENCES cases(id),
    last_seen TEXT NOT NULL,
    registration_no TEXT,
    ambulance_level TEXT CHECK (ambulance_level IN ('BLS', 'ALS')),
    operator TEXT NOT NULL DEFAULT 'OWN' CHECK (operator IN ('OWN', 'PARTNER')),
    partner_id INTEGER REFERENCES ambulance_partners(id),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'NORMAL',
    source TEXT NOT NULL DEFAULT 'APP' CHECK (source IN ('APP', 'CALL')),
    caller_name TEXT,
    caller_phone TEXT,
    description TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    area_id INTEGER REFERENCES areas(id),
    ward_id INTEGER REFERENCES wards(id),
    bike_id INTEGER REFERENCES responders(id),
    ambulance_id INTEGER REFERENCES responders(id),
    hospital_id INTEGER REFERENCES hospitals(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    duplicate_of INTEGER REFERENCES cases(id),  -- the primary case this one was merged into
    created_by TEXT,                            -- actor that raised the SOS (lets the user app give feedback on its own case)
    needed_specialty_id INTEGER REFERENCES specialties(id),
    assessment_note TEXT,                       -- the responder's assessment (health data); built from care_* when those are used
    care_condition TEXT,                        -- the responder's findings, one field each (health data, 1000 characters)
    care_first_aid TEXT,
    care_treatment TEXT,
    care_notes TEXT,
    outcome TEXT,                               -- see services.OUTCOMES; required to close
    outcome_note TEXT,
    outcome_by TEXT,
    outcome_at TEXT,
    feedback_rating INTEGER CHECK (feedback_rating BETWEEN 1 AND 5),
    feedback_comment TEXT,
    feedback_by TEXT,
    feedback_at TEXT,
    -- Who the patient is, as far as anyone knows. Every field is optional: an unknown patient is normal. Health data.
    patient_name TEXT,
    patient_age INTEGER CHECK (patient_age BETWEEN 0 AND 120),
    patient_age_approx INTEGER NOT NULL DEFAULT 0 CHECK (patient_age_approx IN (0, 1)),
    patient_sex TEXT CHECK (patient_sex IN ('M', 'F', 'OTHER')),
    patient_conditions TEXT,
    patient_allergies TEXT,
    patient_phone TEXT,                         -- only when different from the caller's
    emergency_type TEXT,                        -- what the caller reported, from emergency.EmergencyType (health data)
    auto_priority TEXT,                         -- the priority the rules suggested at creation (NULL: no type, left for triage)
    -- The doctor's decision after calling the caller: which vehicle goes. Dispatch then assigns that vehicle.
    doctor_decision TEXT CHECK (doctor_decision IN ('BIKE', 'AMBULANCE')),
    doctor_decision_by TEXT,
    doctor_decision_at TEXT,
    doctor_decision_note TEXT,                  -- the doctor's own words for dispatch and the crew (health data)
    doctor_forwarded_at TEXT                    -- no decision in time: when the case was handed to dispatch to decide
);
-- Vitals readings from the responder on the case (health data). Every measurement is optional; taken_at is when it was measured.
CREATE TABLE IF NOT EXISTS case_vitals (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    pulse INTEGER,
    bp_systolic INTEGER,
    bp_diastolic INTEGER,
    spo2 INTEGER,
    resp_rate INTEGER,
    temperature_c REAL,
    avpu TEXT CHECK (avpu IN ('A', 'V', 'P', 'U')),
    glucose_mgdl INTEGER,
    taken_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_vitals_case ON case_vitals(case_id, taken_at);
-- Medical guidance a doctor gives to the people on a case (health data).
CREATE TABLE IF NOT EXISTS case_guidance (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    actor TEXT NOT NULL,
    text TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_guidance_case ON case_guidance(case_id, at);
-- Body areas a doctor marked on the patient's body figure (health data). A mark is never deleted: removing it
-- sets removed_at / removed_by, so who marked and who corrected what stays on record.
CREATE TABLE IF NOT EXISTS case_body_marks (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    region TEXT NOT NULL,                       -- body.Region
    finding TEXT NOT NULL,                      -- body.Finding
    note TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL,
    removed_at TEXT,
    removed_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_body_marks_case ON case_body_marks(case_id, at);
-- The team chat thread of a case (one per case). Append-only: the triggers below refuse any edit or delete.
-- sender_* come from the login; for a CALL row, call_with / call_outcome / text (the note) describe a call made outside the system.
CREATE TABLE IF NOT EXISTS case_messages (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    kind TEXT NOT NULL CHECK (kind IN ('MESSAGE', 'CALL')),
    sender_actor TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    sender_role TEXT NOT NULL,
    text TEXT NOT NULL,
    call_with TEXT,
    call_outcome TEXT CHECK (call_outcome IN ('ANSWERED', 'NO_ANSWER', 'BUSY', 'VOICEMAIL')),
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_messages_case ON case_messages(case_id, id);
CREATE TRIGGER IF NOT EXISTS case_messages_no_update BEFORE UPDATE ON case_messages
BEGIN SELECT RAISE(ABORT, 'chat messages cannot be edited'); END;
CREATE TRIGGER IF NOT EXISTS case_messages_no_delete BEFORE DELETE ON case_messages
BEGIN SELECT RAISE(ABORT, 'chat messages cannot be deleted'); END;
-- Per reader: the last message of a case's thread they have seen.
CREATE TABLE IF NOT EXISTS chat_reads (
    case_id INTEGER NOT NULL REFERENCES cases(id),
    reader_actor TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (case_id, reader_actor)
);
-- A pre-alert tells a hospital a patient is coming. Only one is live (SENT or ACCEPTED) per case; the rest are history.
-- What the hospital needs to see (priority, specialty, assessment, ambulance, ETA) is read from the case when shown.
CREATE TABLE IF NOT EXISTS hospital_prealerts (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    hospital_id INTEGER NOT NULL REFERENCES hospitals(id),
    status TEXT NOT NULL CHECK (status IN ('SENT', 'ACCEPTED', 'DECLINED', 'CANCELLED')),
    decline_reason TEXT CHECK (decline_reason IN ('NO_BEDS', 'NO_SPECIALIST', 'OTHER')),
    decline_note TEXT,
    sent_at TEXT NOT NULL,
    sent_by TEXT NOT NULL,
    responded_at TEXT,
    responded_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_prealerts_case ON hospital_prealerts(case_id, id);
-- Updates the destination hospital posts after handover (health data: shown only to roles that may view cases).
CREATE TABLE IF NOT EXISTS treatment_updates (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    hospital_id INTEGER NOT NULL REFERENCES hospitals(id),
    status TEXT NOT NULL CHECK (status IN ('UNDER_TREATMENT', 'ADMITTED', 'ICU', 'REFERRED', 'DISCHARGED')),
    text TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_treatment_case ON treatment_updates(case_id, id);
CREATE TABLE IF NOT EXISTS case_events (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    at TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT,
    kind TEXT,                                  -- ADDITIONAL_CALLER, MERGED_INTO, NOT_DUPLICATE, PRIORITY_RAISED; NULL = a plain status change
    ref_case_id INTEGER REFERENCES cases(id)    -- the other case an event points at
);
CREATE INDEX IF NOT EXISTS ix_cases_status ON cases(status);
CREATE INDEX IF NOT EXISTS ix_events_case ON case_events(case_id, at);

-- Possible duplicates found when a case is created: this case (case_id) may be the same incident as an open one
-- (other_case_id). SUGGESTED until a dispatcher merges it or says it is not a duplicate.
CREATE TABLE IF NOT EXISTS case_duplicate_links (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    other_case_id INTEGER NOT NULL REFERENCES cases(id),
    distance_m REAL NOT NULL,
    minutes_apart REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'SUGGESTED' CHECK (status IN ('SUGGESTED', 'DISMISSED', 'MERGED')),
    created_at TEXT NOT NULL,
    resolved_by TEXT,
    resolved_at TEXT,
    UNIQUE (case_id, other_case_id)
);

-- Editable rules, seeded from config.py. One SLA row per priority.
-- Current price and on/off of each bookable service (codes in config.SERVICE_CATALOG). Seeded from config; staff edit
-- it in the dashboard. A booking copies the price when it is made, so a later change never touches it.
CREATE TABLE IF NOT EXISTS service_prices (
    option TEXT PRIMARY KEY,
    price_inr INTEGER NOT NULL CHECK (price_inr > 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sla_rules (
    priority TEXT PRIMARY KEY CHECK (priority IN ('CRITICAL', 'HIGH', 'NORMAL')),
    assign_min REAL NOT NULL CHECK (assign_min > 0),
    on_scene_min REAL NOT NULL CHECK (on_scene_min > 0)
);
-- The suggested priority for each emergency type (edited on the Rules page, every change in config_audit).
CREATE TABLE IF NOT EXISTS priority_rules (
    emergency_type TEXT PRIMARY KEY,
    priority TEXT NOT NULL CHECK (priority IN ('CRITICAL', 'HIGH', 'NORMAL'))
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL
);
-- roles is a JSON list of staff role names that receive the alert.
CREATE TABLE IF NOT EXISTS alert_settings (
    alert_type TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    roles TEXT NOT NULL,
    escalate_after_minutes REAL NOT NULL DEFAULT 2 CHECK (escalate_after_minutes > 0),
    escalate_to_roles TEXT NOT NULL DEFAULT '["OPERATIONS","ADMIN"]'
);
-- Alerts raised by the escalation loop. roles = who may see it now (grows when it escalates). One alert per
-- (type, case, stage): the unique index is what keeps the loop from raising the same alert on every pass.
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    alert_type TEXT NOT NULL,
    case_id INTEGER REFERENCES cases(id),
    stage INTEGER NOT NULL DEFAULT 0,
    severity TEXT NOT NULL CHECK (severity IN ('INFO', 'WARNING', 'CRITICAL')),
    message TEXT NOT NULL,
    roles TEXT NOT NULL,
    created_at TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    resolved_at TEXT,
    escalation_level INTEGER NOT NULL DEFAULT 0,
    escalated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alerts_key ON alerts(alert_type, case_id, stage) WHERE case_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_alerts_open ON alerts(resolved_at, created_at);
-- Responders that were offered a case and did not take it (a timeout). Auto-assignment skips them for this case.
CREATE TABLE IF NOT EXISTS case_tried_responders (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    reason TEXT NOT NULL,
    at TEXT NOT NULL,
    UNIQUE (case_id, responder_id)
);
-- When a responder was on a case (reports: cases handled, busy time). Written by services when it assigns and releases a responder,
-- so it exists from the day this table was added. ended_at stays NULL while the responder is still on the case.
CREATE TABLE IF NOT EXISTS responder_assignments (
    id INTEGER PRIMARY KEY,
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    pushed_at TEXT  -- when the push message for this offer was handed to Firebase (push.py); NULL: not sent
);
CREATE INDEX IF NOT EXISTS ix_assign_responder ON responder_assignments(responder_id, started_at);
CREATE INDEX IF NOT EXISTS ix_assign_case ON responder_assignments(case_id);
-- A responder is on one case at a time, whatever the application does.
CREATE UNIQUE INDEX IF NOT EXISTS ux_assign_open ON responder_assignments(responder_id) WHERE ended_at IS NULL;
-- Spells when an area had fewer available bikes than the minimum, recorded by the escalation pass (so at its interval),
-- from the day this table was added. ended_at is NULL while the gap is still open.
CREATE TABLE IF NOT EXISTS coverage_gaps (
    id INTEGER PRIMARY KEY,
    area_id INTEGER NOT NULL REFERENCES areas(id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    min_required INTEGER NOT NULL,
    lowest_available INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_gaps_area ON coverage_gaps(area_id, started_at);
-- Every report and audit-log CSV export: who, which report, with which filters (JSON). An audit trail, kept across dev resets.
CREATE TABLE IF NOT EXISTS export_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    report TEXT NOT NULL,
    filters TEXT NOT NULL,
    row_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_export_log_at ON export_log(at);
-- Indexes for date-range reports and the audit viewer (a year of data).
CREATE INDEX IF NOT EXISTS ix_cases_created ON cases(created_at);
CREATE INDEX IF NOT EXISTS ix_events_at ON case_events(at);
CREATE INDEX IF NOT EXISTS ix_alerts_created ON alerts(created_at);
CREATE INDEX IF NOT EXISTS ix_alerts_escalated ON alerts(escalated_at) WHERE escalated_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_alerts_acked ON alerts(acknowledged_at) WHERE acknowledged_at IS NOT NULL;
-- Every admin change to master data, rules and users. before / after are JSON; never passwords or hashes.
-- No foreign keys: the log must outlive the rows it describes.
CREATE TABLE IF NOT EXISTS config_audit (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT,
    action TEXT NOT NULL,
    before TEXT,
    after TEXT
);
CREATE INDEX IF NOT EXISTS ix_config_audit_entity ON config_audit(entity, id);
CREATE INDEX IF NOT EXISTS ix_config_audit_at ON config_audit(at);
"""

_ROLES_SQL = ", ".join(f"'{r.value}'" for r in Role)

AUTH_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ({_ROLES_SQL})),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    responder_id INTEGER REFERENCES responders(id),  -- RESPONDER devices only
    hospital_id INTEGER REFERENCES hospitals(id),    -- HOSPITAL devices only
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
    password_changed_at TEXT,
    token_version INTEGER NOT NULL DEFAULT 0,        -- raised by an admin password reset: every older token stops working
    CHECK ((role = 'RESPONDER') = (responder_id IS NOT NULL)),
    CHECK ((role = 'HOSPITAL') = (hospital_id IS NOT NULL))
);
-- Personal and employment details of a staff or crew account, kept by an admin. Personal data: admins only.
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    phone TEXT, email TEXT, date_of_birth TEXT, gender TEXT, blood_group TEXT, address TEXT,
    emergency_contact_name TEXT, emergency_contact_phone TEXT,
    employee_id TEXT, designation TEXT, joined_on TEXT,
    licence_number TEXT, licence_class TEXT, licence_expires_on TEXT,
    certification TEXT, certification_expires_on TEXT,
    notes TEXT,
    photo TEXT, photo_mime TEXT, photo_at TEXT,  -- the face photo the person added in their app (a file under profile/)
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
-- A field app an admin has disconnected: a customer-app install or a bike / ambulance crew login. A row here = disconnected;
-- every call from that account is refused until an admin connects it again.
CREATE TABLE IF NOT EXISTS app_disconnects (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL
);
-- Every disconnect and connect, kept for good. No foreign key on user_id: the log must outlive the account.
CREATE TABLE IF NOT EXISTS app_connection_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    app TEXT NOT NULL CHECK (app IN ('USER', 'BIKER', 'AMBULANCE')),
    name TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('DISCONNECT', 'CONNECT')),
    reason TEXT
);
-- A message from the admin to the field apps. Each to_* flag is one kind of app that receives it. Never deleted:
-- withdrawing one only hides it from the apps.
CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    to_user_app INTEGER NOT NULL DEFAULT 0 CHECK (to_user_app IN (0, 1)),
    to_bike INTEGER NOT NULL DEFAULT 0 CHECK (to_bike IN (0, 1)),
    to_ambulance INTEGER NOT NULL DEFAULT 0 CHECK (to_ambulance IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    withdrawn_at TEXT,
    withdrawn_by TEXT
);
-- The admin's changes to what a staff role may do (permissions.py holds the defaults). granted 1 = given, 0 = taken away.
CREATE TABLE IF NOT EXISTS role_permission_overrides (
    role TEXT NOT NULL,
    permission TEXT NOT NULL,
    granted INTEGER NOT NULL CHECK (granted IN (0, 1)),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    PRIMARY KEY (role, permission)
);
-- Every login attempt. No foreign key on user_id: the log must outlive the user row.
CREATE TABLE IF NOT EXISTS auth_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    username TEXT NOT NULL,
    user_id INTEGER,
    success INTEGER NOT NULL CHECK (success IN (0, 1)),
    reason TEXT NOT NULL,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS ix_auth_events_at ON auth_events(at);
-- The registration limit counts wrong keys per address in a time window; every instance reads this same log.
CREATE INDEX IF NOT EXISTS ix_auth_events_ip_at ON auth_events(ip, at);
CREATE INDEX IF NOT EXISTS ix_auth_events_username_at ON auth_events(username, at);  -- codes asked for, counted per number
-- Tokens ended by signing out before they expired (by their jti claim). A row can go once its token has expired.
CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_revoked_tokens_expires ON revoked_tokens(expires_at);
-- One customer-app install = one USER_APP account (no password) plus this row. Nothing about the phone is stored.
CREATE TABLE IF NOT EXISTS app_installs (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    sos_count INTEGER NOT NULL DEFAULT 0,
    blocked_at TEXT,
    blocked_by TEXT
);
-- Every SOS an install sent (a new case, or attached to its open case), for the per-hour limit.
CREATE TABLE IF NOT EXISTS install_sos (
    id INTEGER PRIMARY KEY,
    install_id INTEGER NOT NULL REFERENCES app_installs(user_id),
    at TEXT NOT NULL,
    case_id INTEGER NOT NULL,
    attached INTEGER NOT NULL DEFAULT 0 CHECK (attached IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_install_sos ON install_sos(install_id, at);
-- The people who ride the bikes. A rider signs in with a code sent to the phone and then acts for the bike named here;
-- several riders may share a bike (shifts). phone is +<country><number>.
CREATE TABLE IF NOT EXISTS riders (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    last_login_at TEXT,
    crew_role TEXT NOT NULL DEFAULT 'RIDER' CHECK (crew_role IN ('RIDER', 'DRIVER', 'PARAMEDIC')),  -- RIDER: on a bike; the others: on an ambulance
    -- Entered by the dashboard team before the person can work (crew.missing_details). Aadhaar: the last 4 digits only.
    id_type TEXT, id_number TEXT, licence_no TEXT, licence_expiry TEXT,
    -- The face photo the person added in their app after a phone sign-in (a file under profile/). A bike's password
    -- sign-in is nobody, so its photo stays on the account (user_profiles).
    photo TEXT, photo_mime TEXT, photo_at TEXT
);
-- A person's working day: check-in and check-out, each with a photo (a file in UPLOAD_DIR/attendance) and a position.
-- day: the India-time date of the check-in. distance_km: from the centre of the vehicle's area at that moment.
CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY,
    rider_id INTEGER NOT NULL REFERENCES riders(id),
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    crew_role TEXT NOT NULL CHECK (crew_role IN ('RIDER', 'DRIVER', 'PARAMEDIC')),  -- their role that day: pay depends on it
    day TEXT NOT NULL,
    in_at TEXT NOT NULL,
    in_lat REAL, in_lng REAL, in_accuracy_m REAL, in_distance_km REAL,
    in_photo TEXT NOT NULL, in_mime TEXT NOT NULL,
    out_at TEXT,
    out_lat REAL, out_lng REAL, out_accuracy_m REAL, out_distance_km REAL,
    out_photo TEXT, out_mime TEXT,
    missed_check_out INTEGER NOT NULL DEFAULT 0 CHECK (missed_check_out IN (0, 1)),
    review TEXT CHECK (review IN ('APPROVED', 'REJECTED')),
    review_note TEXT, reviewed_by TEXT, reviewed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_attendance_open ON attendance(rider_id) WHERE out_at IS NULL AND missed_check_out = 0;
CREATE INDEX IF NOT EXISTS ix_attendance_day ON attendance(day);
-- What one day present is worth per role, from from_day (an India-time date) until the next rate starts.
CREATE TABLE IF NOT EXISTS pay_rates (
    crew_role TEXT NOT NULL CHECK (crew_role IN ('RIDER', 'DRIVER', 'PARAMEDIC')),
    from_day TEXT NOT NULL,
    rate_inr INTEGER NOT NULL CHECK (rate_inr > 0),
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL,
    PRIMARY KEY (crew_role, from_day)
);
-- The weekly bonus for a good average rating, from the week starting from_week (a Monday). 0 = no bonus from then on.
CREATE TABLE IF NOT EXISTS pay_bonuses (
    from_week TEXT PRIMARY KEY,
    bonus_inr INTEGER NOT NULL CHECK (bonus_inr >= 0),
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL
);
-- The one sign-in code a rider may use now (only a keyed hash of it).
CREATE TABLE IF NOT EXISTS rider_codes (
    rider_id INTEGER PRIMARY KEY REFERENCES riders(id),
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    tries INTEGER NOT NULL DEFAULT 0
);
-- Phones (token: the app's Firebase Installation ID) that get a push message when their vehicle is offered a case.
-- rider_id is NULL after a password sign-in.
CREATE TABLE IF NOT EXISTS push_tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    rider_id INTEGER REFERENCES riders(id),
    updated_at TEXT NOT NULL
);
-- A rider or crew in danger pressed SOS in their app. Open until dispatch resolves it or the crew cancels it.
-- lat/lng: the phone's position, or the vehicle's last known one when the phone had none (accuracy_m NULL).
CREATE TABLE IF NOT EXISTS responder_sos (
    id INTEGER PRIMARY KEY,
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    rider_id INTEGER REFERENCES riders(id),
    raised_by TEXT NOT NULL,
    case_id INTEGER REFERENCES cases(id),
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    accuracy_m REAL,
    note TEXT,
    created_at TEXT NOT NULL,
    alert_id INTEGER REFERENCES alerts(id),
    resolved_at TEXT,
    resolved_by TEXT,
    resolution TEXT
);
CREATE INDEX IF NOT EXISTS ix_responder_sos ON responder_sos(responder_id, id);
-- An ambulance crew member's time on duty in one ambulance, from Start shift in the app to End shift.
-- A person has at most one open shift; the driver and the paramedic of one ambulance each have their own.
CREATE TABLE IF NOT EXISTS crew_shifts (
    id INTEGER PRIMARY KEY,
    rider_id INTEGER NOT NULL REFERENCES riders(id),
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    started_at TEXT NOT NULL,
    odometer_start_km INTEGER,
    ended_at TEXT,
    odometer_end_km INTEGER,
    ended_by TEXT,
    end_reason TEXT,
    end_note TEXT  -- what the crew member wrote to end the shift
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_crew_shifts_open ON crew_shifts(rider_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_crew_shifts_vehicle ON crew_shifts(responder_id, id);
-- One period on duty of a bike or ambulance, from going online to going offline (duty.py). The position at each end is
-- the phone's; NULL when it had none or when someone else changed the status. end_note: what the crew wrote to end it.
CREATE TABLE IF NOT EXISTS duty_logs (
    id INTEGER PRIMARY KEY,
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    rider_id INTEGER REFERENCES riders(id),  -- the person, when they signed in with their phone number
    day TEXT NOT NULL,  -- the India-time date it started
    started_at TEXT NOT NULL, started_by TEXT NOT NULL,
    start_lat REAL, start_lng REAL, start_accuracy_m REAL,
    ended_at TEXT, ended_by TEXT, end_reason TEXT, end_note TEXT,
    end_lat REAL, end_lng REAL, end_accuracy_m REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_duty_logs_open ON duty_logs(responder_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_duty_logs_day ON duty_logs(day);
-- The shift roster (roster.py): who is planned to work which shift on which India-time day. shift: 1, 2 or 3, the shifts
-- on the Rules page (shiftN_start_hour); a night shift belongs to the day it starts. The vehicle is the person's own.
CREATE TABLE IF NOT EXISTS roster (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    shift INTEGER NOT NULL CHECK (shift IN (1, 2, 3)),
    rider_id INTEGER NOT NULL REFERENCES riders(id),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_roster ON roster(day, shift, rider_id);
CREATE INDEX IF NOT EXISTS ix_roster_rider ON roster(rider_id, day);
-- The vehicle check a crew member did during a shift. items: JSON list of the answers as sent (key, status, value, note);
-- readiness is computed by the server (crew.readiness), problems: JSON list of the item keys that are not right.
CREATE TABLE IF NOT EXISTS vehicle_checklists (
    id INTEGER PRIMARY KEY,
    shift_id INTEGER NOT NULL REFERENCES crew_shifts(id),
    responder_id INTEGER NOT NULL REFERENCES responders(id),
    rider_id INTEGER NOT NULL REFERENCES riders(id),
    template_version INTEGER NOT NULL,
    items TEXT NOT NULL,
    readiness TEXT NOT NULL CHECK (readiness IN ('READY', 'READY_WITH_WARNINGS', 'NOT_READY')),
    problems TEXT NOT NULL,
    submitted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_vehicle_checklists_shift ON vehicle_checklists(shift_id, id);
-- Small key/value store for app settings that are not numbers (the registration key, stored as a hash only).
CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Customer-app data, owned by one install (users.id of a USER_APP account). Ids of patients, contacts, addresses and
# records are made on the phone (offline-first), so they are unique per install only.
CUSTOMER_SCHEMA = """
-- Patients, emergency contacts and saved addresses: the phone's own JSON copy, stored as sent.
CREATE TABLE IF NOT EXISTS customer_items (
    install_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('patient', 'contact', 'address')),
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',         -- list order; '' = saved before this column existed
    PRIMARY KEY (install_id, kind, id)
);
CREATE TABLE IF NOT EXISTS customer_consent (
    install_id INTEGER PRIMARY KEY REFERENCES users(id),
    version TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
-- Proof of consent: every acceptance and withdrawal. No foreign key: it must outlive the install's data.
CREATE TABLE IF NOT EXISTS customer_consent_log (
    id INTEGER PRIMARY KEY,
    install_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ACCEPTED', 'WITHDRAWN', 'ACCOUNT_DELETED')),
    version TEXT,
    accepted_at TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS customer_records (
    install_id INTEGER NOT NULL REFERENCES users(id),
    id TEXT NOT NULL,
    patient_id TEXT NOT NULL,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    document_date TEXT NOT NULL,
    notes TEXT,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    stored_as TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    shared_with_doctors_at TEXT,
    PRIMARY KEY (install_id, id)
);
-- Every change to a record's doctor-sharing consent and every deletion. Kept after the record is gone.
CREATE TABLE IF NOT EXISTS record_access_log (
    id INTEGER PRIMARY KEY,
    install_id INTEGER NOT NULL,
    record_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('SHARED', 'UNSHARED', 'OPENED', 'DELETED')),
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_record_access_at ON record_access_log(at);
-- Which staff member opened which patient's profile. Kept after the profile is gone; ids only, no names.
CREATE TABLE IF NOT EXISTS patient_access_log (
    id INTEGER PRIMARY KEY,
    install_id INTEGER NOT NULL,
    patient_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_patient_access_at ON patient_access_log(at);
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY,
    install_id INTEGER NOT NULL REFERENCES users(id),
    reference TEXT NOT NULL UNIQUE,
    option TEXT NOT NULL,
    patient_id TEXT,
    patient_name TEXT NOT NULL,
    address TEXT NOT NULL,
    slot_start TEXT NOT NULL,
    slot_end TEXT NOT NULL,
    price_inr INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('confirmed', 'cancelled')),
    notes TEXT,
    assigned_to TEXT,
    payment_mode TEXT NOT NULL CHECK (payment_mode IN ('payNow', 'payLater')),
    payment_status TEXT NOT NULL DEFAULT 'pending' CHECK (payment_status IN ('pending', 'paid', 'refundInitiated', 'refunded')),
    payment TEXT,
    order_id TEXT,
    created_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancel_reason TEXT,  -- what staff read: the reason chosen, with the customer's own words (erased with the account)
    cancelled_by TEXT    -- the actor who cancelled: the customer's app account or a staff login
);
CREATE INDEX IF NOT EXISTS ix_bookings_install ON bookings(install_id);
-- Everything that happened to a booking and who did it (customer app or staff).
CREATE TABLE IF NOT EXISTS booking_events (
    id INTEGER PRIMARY KEY,
    booking_id TEXT NOT NULL REFERENCES bookings(id),
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_booking_events ON booking_events(booking_id, at);
CREATE INDEX IF NOT EXISTS ix_bookings_slot ON bookings(slot_start);
CREATE TABLE IF NOT EXISTS customer_notifications (
    id INTEGER PRIMARY KEY,
    install_id INTEGER NOT NULL REFERENCES users(id),
    type TEXT NOT NULL CHECK (type IN ('sos', 'booking', 'payment', 'record', 'general')),
    title TEXT NOT NULL,
    body TEXT,
    route TEXT,
    created_at TEXT NOT NULL,
    read_at TEXT,
    announcement_id INTEGER                      -- the admin announcement this entry is a copy of, if any
);
CREATE INDEX IF NOT EXISTS ix_customer_notifications ON customer_notifications(install_id, created_at);
-- A family member's photo from the customer app's profile, so responders can recognise the patient. One per patient;
-- the file is patients/<install>/<stored_as> (app/files.py). Personal data: erased with "Delete my data".
CREATE TABLE IF NOT EXISTS customer_patient_photos (
    install_id INTEGER NOT NULL REFERENCES users(id),
    patient_id TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    stored_as TEXT,                              -- file name; NULL = from before this column: <patient_id>.img
    PRIMARY KEY (install_id, patient_id)
);
-- Files whose row is gone but which still have to be removed from storage. Written in the same transaction as the
-- delete, so "Delete my data" is finished even if the storage was unreachable at that moment.
CREATE TABLE IF NOT EXISTS file_deletions (
    path TEXT PRIMARY KEY,
    at TEXT NOT NULL
);
-- The patient's photo as it was when the SOS was raised (copied from the profile, so later changes don't touch the
-- case). Health data: staff with clinical view, and the responder or hospital on the case.
CREATE TABLE IF NOT EXISTS case_patient_photos (
    case_id INTEGER PRIMARY KEY REFERENCES cases(id),
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    at TEXT NOT NULL
);
-- Photos the caller added to their SOS from the app (at most 3 per case). Health data: staff with clinical view only.
CREATE TABLE IF NOT EXISTS case_photos (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    stored_as TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_case_photos ON case_photos(case_id);
-- Push tokens (Firebase). Sending push needs the Firebase server credentials, which come later.
CREATE TABLE IF NOT EXISTS customer_devices (
    token TEXT PRIMARY KEY,
    install_id INTEGER NOT NULL REFERENCES users(id),
    platform TEXT NOT NULL,
    app_env TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- A person signed in with phone OTP (Supabase Auth user id) and the one customer account that is theirs.
CREATE TABLE IF NOT EXISTS customer_accounts (
    supabase_user_id TEXT PRIMARY KEY,
    install_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
    phone TEXT,
    created_at TEXT NOT NULL,
    last_login_at TEXT NOT NULL
);
"""

# Demo master data. Areas are real Bengaluru localities with approximate centres;
# hospital names, beds and fleet sizes are made up for the prototype.
AREAS = [
    ("Jayanagar", "South", 12.9250, 77.5838),
    ("Koramangala", "South", 12.9352, 77.6245),
    ("Indiranagar", "East", 12.9719, 77.6412),
    ("Whitefield", "East", 12.9698, 77.7500),
    ("Marathahalli", "East", 12.9569, 77.7011),
    ("Hebbal", "North", 13.0358, 77.5970),
    ("Yelahanka", "North", 13.1007, 77.5963),
    ("Malleshwaram", "West", 13.0031, 77.5643),
    ("Rajajinagar", "West", 12.9910, 77.5520),
    ("Electronic City", "South", 12.8452, 77.6602),
]

HOSPITALS = [
    ("Jayanagar General Hospital (demo)", "Jayanagar", 12.9298, 77.5801, 8, "Trauma,Cardiac,General"),
    ("Koramangala Multi-Speciality (demo)", "Koramangala", 12.9330, 77.6170, 5, "Cardiac,Neuro,General"),
    ("Indiranagar City Hospital (demo)", "Indiranagar", 12.9780, 77.6380, 4, "General,Orthopaedic"),
    ("Whitefield Medical Centre (demo)", "Whitefield", 12.9750, 77.7420, 6, "Trauma,General"),
    ("Hebbal North Hospital (demo)", "Hebbal", 13.0410, 77.5920, 7, "Cardiac,Trauma,General"),
    ("Malleshwaram Memorial (demo)", "Malleshwaram", 13.0060, 77.5700, 3, "Neuro,General"),
    ("Electronic City Care (demo)", "Electronic City", 12.8490, 77.6650, 5, "Trauma,General"),
]
DEMO_PHONE = "080-0000-0000"  # obviously fake; real emergency contacts are entered by an admin

# Demo partner network and the one partner-operated ambulance (placeholder data).
DEMO_PARTNER = ("Demo Partner Ambulance Network (demo)", "080-0000-0001")
DEMO_PARTNER_AMBULANCE = "AMB-08"

BIKES_PER_AREA = 3
AMBULANCE_AREAS = ["Jayanagar", "Koramangala", "Indiranagar", "Whitefield", "Hebbal", "Malleshwaram", "Electronic City", "Yelahanka"]


_clock_override: datetime | None = None


class clock_override:
    """Make now_iso() return a fixed instant while the block runs. The escalation pass uses it so that everything it
    writes is stamped with the pass's own (possibly injected) clock. Only for synchronous code on the event loop.
    Blocks nest: leaving one puts back the clock that was in force before it (a pass inside a test's moved clock must
    not reset the test to the real time)."""

    def __init__(self, at: datetime) -> None:
        self.at = at
        self._before: datetime | None = None

    def __enter__(self) -> None:
        global _clock_override
        self._before = _clock_override
        _clock_override = self.at

    def __exit__(self, *_) -> None:
        global _clock_override
        _clock_override = self._before


def now_iso() -> str:
    # Milliseconds, so clients can tell apart two updates in the same second.
    return (_clock_override or datetime.now(timezone.utc)).isoformat(timespec="milliseconds")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


_conn = None  # sqlite3.Connection, or pg.PgConnection when DATABASE_URL is set


def is_postgres() -> bool:
    """True when the app talks to PostgreSQL (hosting). Without DATABASE_URL it uses the SQLite file (local development, tests)."""
    return bool(config.DATABASE_URL)


def conn():
    """One shared connection. All DB work runs on the server's event-loop thread (or, hosted, one request at a time per
    function instance). Both kinds offer execute(sql, args) with `?` placeholders and rows readable by name."""
    global _conn
    if _conn is None:
        if is_postgres():
            # The adapter needs to know which tables return an id and which column each case-insensitive index protects.
            # Translating the schema is what records that, so do it for every process, not only the one that runs the DDL
            # (on an existing database, and so on almost every serverless instance, the DDL is skipped).
            pg.translate_schema(SCHEMA + AUTH_SCHEMA + CUSTOMER_SCHEMA)
            _conn = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)
        else:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA foreign_keys = ON")
            _conn.execute("PRAGMA journal_mode = WAL")
    return _conn


_lock_conn = None


def lock_conn():
    """A second PostgreSQL connection that only holds the escalation lock (services.exclusive): the pass commits its work in
    short transactions on conn(), and the lock has to outlive them."""
    global _lock_conn
    if _lock_conn is None:
        _lock_conn = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)
    return _lock_conn


# Bump when SCHEMA / AUTH_SCHEMA / migrate() change. A PostgreSQL database that already carries this version skips the DDL at
# start-up (a serverless function cold-starts often, and 60 CREATE statements per start is wasted work and a race).
SCHEMA_VERSION = "19"  # 19: cases.care_condition, care_first_aid, care_treatment, care_notes; 18: roster; 17: users.token_version, revoked_tokens, ix_auth_events_username_at; 16: riders.photo (one photo per person); 15: bookings.cancel_reason, cancelled_by; 14: user_profiles.photo; 13: duty_logs, crew_shifts.end_note; 12: app_disconnects, app_connection_log (10 on main before the rider work was merged); 11: attendance, pay rates and bonus, person details, responder_assignments.pushed_at; 10: riders and crew, push, responder SOS, shifts; 9: cases.deleted_at (admin delete); 8: role_permission_overrides; 3: case_body_marks; 4: customer app (profile, records, bookings, inbox); 5: the doctor's decision on a case; 6: user_profiles, rented vehicles; 7: announcements
_PG_LOCK = 7_243_001  # advisory-lock key that serialises schema creation between instances starting at the same time


def _pg_schema_current(c) -> bool:
    if c.execute("SELECT to_regclass('app_config') IS NOT NULL AS ok").fetchone()["ok"] is False:
        return False
    row = c.execute("SELECT value FROM app_config WHERE key = 'schema_version'").fetchone()
    return bool(row) and row["value"] == SCHEMA_VERSION


def _create_pg_schema(c) -> None:
    statements = pg.translate_schema(SCHEMA + AUTH_SCHEMA + CUSTOMER_SCHEMA)
    c.execute("BEGIN")
    try:
        c.execute("SELECT pg_advisory_xact_lock(?)", (_PG_LOCK,))  # released at COMMIT; a second instance waits here, then finds the work done
        if _pg_schema_current(c):  # another instance did the work while this one waited for the lock
            c.execute("COMMIT")
            return
        # The whole DDL in ONE round trip. Sent statement by statement (a few hundred round trips) it does not fit in a
        # serverless function's time limit, and a start that is cut off never records the new version.
        try:
            c.execute("; ".join(s.strip().rstrip(";") for s in statements if s.strip()))
        except Exception:
            # The batch was refused as a whole: start again and send the statements one by one (slow, but it is what
            # every earlier version did). Out of time or a lost connection still ends the start-up below.
            log.warning("schema batch refused; applying the statements one by one")
            c.execute("ROLLBACK")
            c.execute("BEGIN")
            c.execute("SELECT pg_advisory_xact_lock(?)", (_PG_LOCK,))
            c.executescript(statements)
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    migrate(c)
    c.execute(
        "INSERT INTO app_config (key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (SCHEMA_VERSION,),
    )


def init_db(seed: bool = True) -> None:
    c = conn()
    if is_postgres():
        if not _pg_schema_current(c):
            _create_pg_schema(c)
    else:
        c.executescript(SCHEMA)
        c.executescript(AUTH_SCHEMA)
        c.executescript(CUSTOMER_SCHEMA)
        migrate(c)
    try:
        if seed and c.execute("SELECT COUNT(*) FROM areas").fetchone()[0] == 0:
            _seed(c)
        seed_rules(c)
        # Demo accounts exist only in dev. Outside dev the users table starts empty.
        if seed and config.is_dev() and c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            _seed_users(c)
    except BaseException:
        if c.in_transaction:  # the connection is shared: a seeding transaction must not stay open behind an error
            c.execute("ROLLBACK")
        raise


_RESET_TABLES = (
    "booking_events", "bookings", "customer_items", "customer_consent", "customer_consent_log", "customer_records",
    "record_access_log", "patient_access_log", "customer_notifications", "customer_patient_photos", "file_deletions",
    "case_patient_photos", "case_photos", "customer_devices", "customer_accounts", "service_prices",
    "install_sos", "app_installs", "app_config", "case_duplicate_links", "hospital_prealerts", "responder_assignments",
    "coverage_gaps", "chat_reads", "case_messages", "case_vitals", "case_guidance", "case_body_marks", "treatment_updates", "alerts",
    "case_tried_responders", "case_events", "user_profiles", "app_disconnects", "app_connection_log", "announcements", "role_permission_overrides", "users", "responders", "cases", "doctors", "hospital_specialties", "hospitals",
    "specialties", "ambulance_partners", "wards", "areas", "divisions", "sla_rules", "priority_rules", "settings",
    "alert_settings", "config_audit",
)


def _restore_script(tpl: str) -> str:
    """One multi-statement script (a single round trip, a single transaction): empty the tables, copy the seeded rows back
    parents first (the responders -> cases foreign key is deferred), and move each identity counter past the copied ids."""
    parts = ["TRUNCATE TABLE " + ", ".join(_RESET_TABLES) + " RESTART IDENTITY CASCADE"]
    parts += [f'INSERT INTO {t} SELECT * FROM "{tpl}".{t}' for t in reversed(_RESET_TABLES)]
    parts += [
        f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)"
        for t in _RESET_TABLES if t in pg.ID_TABLES
    ]
    # The seed stamps these with "now". The copy keeps the time it was taken, so a test late in a run would find every
    # bed count and GPS position minutes old.
    now = now_iso()
    parts += [
        f"UPDATE {t} SET {col} = '{now}' WHERE {col} IS NOT NULL"
        for t, col in (("hospitals", "beds_updated_at"), ("responders", "last_seen"), ("users", "created_at"))
    ]
    return "; ".join(parts)


def reset_db() -> None:
    c = conn()
    if is_postgres():
        # Dev and tests only (the endpoint needs EMT_ENV=dev). Emptying the tables keeps the schema, its RLS and its triggers.
        if not config.is_dev():
            raise RuntimeError("reset_db is for development and tests only")
        tpl = f"{config.PG_SCHEMA}_tpl" if config.PG_SCHEMA else None
        if tpl and c.execute("SELECT to_regnamespace(?) IS NOT NULL AS ok", (tpl,)).fetchone()["ok"]:
            # Tests: restore the seeded rows from the copy taken on the first reset, in ONE round trip (seeding row by row
            # over a network takes about 20 s per test).
            c.execute(_restore_script(tpl))
            return
        c.execute("TRUNCATE TABLE " + ", ".join(_RESET_TABLES) + " RESTART IDENTITY CASCADE")
        c.execute(
            "INSERT INTO app_config (key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (SCHEMA_VERSION,),
        )
        init_db(seed=True)
        if tpl:  # a throwaway test schema: keep a copy of the seeded state for the next reset
            c.execute(f'CREATE SCHEMA "{tpl}"; ' + "; ".join(f'CREATE TABLE "{tpl}".{t} AS TABLE {t}' for t in _RESET_TABLES))
        return
    # responders and cases reference each other, so drop with FK checks off.
    # auth_events is kept: the login log is an audit trail, not demo data. config_audit is cleared because it
    # describes the demo rows being wiped, and their ids restart from 1 (dev only; production has no reset).
    c.execute("PRAGMA foreign_keys = OFF")
    c.executescript(
        "DROP TABLE IF EXISTS file_deletions; DROP TABLE IF EXISTS patient_access_log; DROP TABLE IF EXISTS customer_items; DROP TABLE IF EXISTS customer_consent; DROP TABLE IF EXISTS customer_consent_log; DROP TABLE IF EXISTS customer_records; DROP TABLE IF EXISTS record_access_log; DROP TABLE IF EXISTS booking_events; DROP TABLE IF EXISTS bookings; DROP TABLE IF EXISTS customer_notifications; DROP TABLE IF EXISTS customer_devices; DROP TABLE IF EXISTS case_photos; DROP TABLE IF EXISTS case_patient_photos; DROP TABLE IF EXISTS customer_patient_photos; DROP TABLE IF EXISTS customer_accounts;"
        "DROP TABLE IF EXISTS service_prices;"
        "DROP TABLE IF EXISTS roster; DROP TABLE IF EXISTS pay_bonuses; DROP TABLE IF EXISTS pay_rates; DROP TABLE IF EXISTS attendance; DROP TABLE IF EXISTS duty_logs; DROP TABLE IF EXISTS vehicle_checklists; DROP TABLE IF EXISTS crew_shifts; DROP TABLE IF EXISTS responder_sos; DROP TABLE IF EXISTS push_tokens; DROP TABLE IF EXISTS rider_codes; DROP TABLE IF EXISTS riders; DROP TABLE IF EXISTS install_sos; DROP TABLE IF EXISTS app_installs; DROP TABLE IF EXISTS app_config; DROP TABLE IF EXISTS case_duplicate_links; DROP TABLE IF EXISTS hospital_prealerts; DROP TABLE IF EXISTS responder_assignments; DROP TABLE IF EXISTS coverage_gaps; DROP TABLE IF EXISTS chat_reads; DROP TABLE IF EXISTS case_messages; DROP TABLE IF EXISTS case_vitals; DROP TABLE IF EXISTS case_guidance; DROP TABLE IF EXISTS case_body_marks; DROP TABLE IF EXISTS treatment_updates; DROP TABLE IF EXISTS alerts; DROP TABLE IF EXISTS case_tried_responders; DROP TABLE IF EXISTS case_events; DROP TABLE IF EXISTS user_profiles; DROP TABLE IF EXISTS app_disconnects; DROP TABLE IF EXISTS app_connection_log; DROP TABLE IF EXISTS announcements; DROP TABLE IF EXISTS role_permission_overrides; DROP TABLE IF EXISTS users; DROP TABLE IF EXISTS responders;"
        "DROP TABLE IF EXISTS cases; DROP TABLE IF EXISTS doctors; DROP TABLE IF EXISTS hospital_specialties;"
        "DROP TABLE IF EXISTS hospitals; DROP TABLE IF EXISTS specialties; DROP TABLE IF EXISTS ambulance_partners;"
        "DROP TABLE IF EXISTS wards; DROP TABLE IF EXISTS areas; DROP TABLE IF EXISTS divisions;"
        "DROP TABLE IF EXISTS sla_rules; DROP TABLE IF EXISTS priority_rules; DROP TABLE IF EXISTS settings; DROP TABLE IF EXISTS alert_settings; DROP TABLE IF EXISTS service_prices;"
        "DROP TABLE IF EXISTS config_audit;"
    )
    c.execute("PRAGMA foreign_keys = ON")
    init_db(seed=True)


# ---------------------------------------------------------------- migration of databases made by earlier versions

# PostgreSQL only, while migrate() runs: every table's columns, read once ({table: {column}}). Asking per column check
# is a round trip each, about a hundred per start-up update, which is too slow for a serverless function.
_pg_columns: dict[str, set[str]] | None = None


def _columns(c, table: str) -> set[str]:
    if is_postgres() and _pg_columns is not None:
        return _pg_columns.get(table, set())
    if is_postgres():
        rows = c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ?", (table,))
        return {r[0] for r in rows.fetchall()}
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(c, table: str, column: str, ddl: str) -> None:
    if column not in _columns(c, table):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        if _pg_columns is not None:
            _pg_columns.setdefault(table, set()).add(column)


def migrate(c: sqlite3.Connection) -> None:
    """Bring an older database up to the current shape. Idempotent: safe on every start, and a no-op on a
    fresh database. Existing rows are kept; text columns that became tables are converted, then dropped."""
    global _pg_columns
    _pg_columns = None
    if is_postgres():
        known: dict[str, set[str]] = {}
        for r in c.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = current_schema()").fetchall():
            known.setdefault(r[0], set()).add(r[1])
        _pg_columns = known
    try:
        _migrate(c)
    finally:
        _pg_columns = None


def _migrate(c: sqlite3.Connection) -> None:
    c.execute("BEGIN")
    try:
        # areas.division (text) -> divisions table + areas.division_id
        if "division" in _columns(c, "areas"):
            _add_column(c, "areas", "division_id", "INTEGER REFERENCES divisions(id)")
            c.execute("INSERT OR IGNORE INTO divisions (name) SELECT DISTINCT division FROM areas ORDER BY division")
            c.execute("UPDATE areas SET division_id = (SELECT d.id FROM divisions d WHERE d.name = areas.division)")
            c.execute("ALTER TABLE areas DROP COLUMN division")
        _add_column(c, "areas", "active", "INTEGER NOT NULL DEFAULT 1")

        # hospitals.specialties (comma text) -> specialties + hospital_specialties
        _add_column(c, "hospitals", "phone", "TEXT")
        _add_column(c, "hospitals", "partner", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "hospitals", "active", "INTEGER NOT NULL DEFAULT 1")
        if "specialties" in _columns(c, "hospitals"):
            for h in c.execute("SELECT id, specialties FROM hospitals").fetchall():
                for name in {n.strip() for n in (h["specialties"] or "").split(",") if n.strip()}:
                    c.execute("INSERT INTO specialties (name) VALUES (?) ON CONFLICT DO NOTHING", (name,))
                    sid = c.execute("SELECT id FROM specialties WHERE name = ?", (name,)).fetchone()[0]
                    c.execute("INSERT INTO hospital_specialties (hospital_id, specialty_id) VALUES (?, ?) ON CONFLICT DO NOTHING", (h["id"], sid))
            c.execute("ALTER TABLE hospitals DROP COLUMN specialties")

        _add_column(c, "responders", "registration_no", "TEXT")
        _add_column(c, "responders", "ambulance_level", "TEXT CHECK (ambulance_level IN ('BLS', 'ALS'))")
        _add_column(c, "responders", "operator", "TEXT NOT NULL DEFAULT 'OWN' CHECK (operator IN ('OWN', 'PARTNER'))")
        _add_column(c, "responders", "partner_id", "INTEGER REFERENCES ambulance_partners(id)")
        _add_column(c, "responders", "active", "INTEGER NOT NULL DEFAULT 1")
        _add_column(c, "cases", "ward_id", "INTEGER REFERENCES wards(id)")
        _add_column(c, "cases", "duplicate_of", "INTEGER REFERENCES cases(id)")
        _add_column(c, "hospitals", "beds_updated_at", "TEXT")
        for col, decl in (
            ("created_by", "TEXT"), ("needed_specialty_id", "INTEGER REFERENCES specialties(id)"), ("assessment_note", "TEXT"),
            ("outcome", "TEXT"), ("outcome_note", "TEXT"), ("outcome_by", "TEXT"), ("outcome_at", "TEXT"),
            ("feedback_rating", "INTEGER CHECK (feedback_rating BETWEEN 1 AND 5)"), ("feedback_comment", "TEXT"),
            ("feedback_by", "TEXT"), ("feedback_at", "TEXT"),
            ("patient_name", "TEXT"), ("patient_age", "INTEGER CHECK (patient_age BETWEEN 0 AND 120)"),
            ("patient_age_approx", "INTEGER NOT NULL DEFAULT 0 CHECK (patient_age_approx IN (0, 1))"),
            ("patient_sex", "TEXT CHECK (patient_sex IN ('M', 'F', 'OTHER'))"), ("patient_conditions", "TEXT"),
            ("patient_allergies", "TEXT"), ("patient_phone", "TEXT"), ("emergency_type", "TEXT"), ("auto_priority", "TEXT"),
        ):
            _add_column(c, "cases", col, decl)
        # Who is on each vehicle and how the caller reaches them (shared with the caller while the vehicle is coming).
        _add_column(c, "responders", "crew_name", "TEXT")
        _add_column(c, "responders", "contact_phone", "TEXT")
        # Whether a vehicle is the organisation's own or rented, and from whom and until when.
        _add_column(c, "responders", "ownership", "TEXT NOT NULL DEFAULT 'OWNED' CHECK (ownership IN ('OWNED', 'RENTED'))")
        _add_column(c, "responders", "rented_from", "TEXT")
        _add_column(c, "responders", "rent_until", "TEXT")
        # Bookings: the customer's number (for the visit), who was assigned and how to reach them.
        if _columns(c, "bookings"):  # the table comes with the customer schema; an older database may not have it yet
            for col in ("contact_phone", "assigned_phone"):
                _add_column(c, "bookings", col, "TEXT")
            # Why a booking was cancelled and by whom, for the Bookings page.
            for col in ("cancel_reason", "cancelled_by"):
                _add_column(c, "bookings", col, "TEXT")
            # The customer's rating after the visit, and when their inbox asked for it.
            for col, decl in (("feedback_rating", "INTEGER CHECK (feedback_rating BETWEEN 1 AND 5)"), ("feedback_comment", "TEXT"),
                              ("feedback_at", "TEXT"), ("feedback_asked_at", "TEXT")):
                _add_column(c, "bookings", col, decl)
        if _columns(c, "customer_notifications"):
            _add_column(c, "customer_notifications", "announcement_id", "INTEGER")
        if _columns(c, "customer_patient_photos"):
            _add_column(c, "customer_patient_photos", "stored_as", "TEXT")
        if _columns(c, "customer_items"):
            _add_column(c, "customer_items", "created_at", "TEXT NOT NULL DEFAULT ''")
        # The caller's live position from the customer app, until someone is on scene.
        for col, decl in (("caller_lat", "DOUBLE PRECISION"), ("caller_lng", "DOUBLE PRECISION"), ("caller_accuracy_m", "DOUBLE PRECISION"), ("caller_located_at", "TEXT")):
            _add_column(c, "cases", col, decl)
        # The doctor's decision (bike or ambulance) and the hand-over to dispatch when none came in time.
        for col, decl in (("doctor_decision", "TEXT CHECK (doctor_decision IN ('BIKE', 'AMBULANCE'))"), ("doctor_decision_by", "TEXT"),
                          ("doctor_decision_at", "TEXT"), ("doctor_decision_note", "TEXT"), ("doctor_forwarded_at", "TEXT")):
            _add_column(c, "cases", col, decl)
        c.execute("UPDATE cases SET created_by = (SELECT e.actor FROM case_events e WHERE e.case_id = cases.id ORDER BY e.id LIMIT 1) WHERE created_by IS NULL")
        # A request an admin deleted (with a reason): hidden from every screen, app and report; the row itself stays.
        for col in ("deleted_at", "deleted_by", "delete_reason"):
            _add_column(c, "cases", col, "TEXT")
        _add_column(c, "case_events", "kind", "TEXT")
        _add_column(c, "case_events", "ref_case_id", "INTEGER REFERENCES cases(id)")
        c.execute("UPDATE case_tried_responders SET reason = 'TIMED_OUT' WHERE reason = 'ACCEPT_TIMEOUT'")
        _add_column(c, "alert_settings", "escalate_after_minutes", "REAL NOT NULL DEFAULT 2")
        _add_column(c, "alert_settings", "escalate_to_roles", "TEXT NOT NULL DEFAULT '[\"OPERATIONS\",\"ADMIN\"]'")
        # SLA_BREACH became two alert types (assignment and on-scene): the new rows inherit its settings.
        old = c.execute("SELECT * FROM alert_settings WHERE alert_type = 'SLA_BREACH'").fetchone()
        if old:
            for t in ("SLA_ASSIGN_BREACH", "SLA_ON_SCENE_BREACH"):
                c.execute(
                    "INSERT INTO alert_settings (alert_type, enabled, roles, escalate_after_minutes, escalate_to_roles) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (t, old["enabled"], old["roles"], old["escalate_after_minutes"], old["escalate_to_roles"]),
                )
            c.execute("DELETE FROM alert_settings WHERE alert_type = 'SLA_BREACH'")
        _add_column(c, "users", "must_change_password", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "users", "password_changed_at", "TEXT")
        _add_column(c, "users", "token_version", "INTEGER NOT NULL DEFAULT 0")
        for col in ("care_condition", "care_first_aid", "care_treatment", "care_notes"):  # 19
            _add_column(c, "cases", col, "TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_responders_registration ON responders(registration_no) WHERE registration_no IS NOT NULL")
        c.execute("CREATE INDEX IF NOT EXISTS ix_wards_area ON wards(area_id)")
        # Ambulance crew sign in like bike riders, with a role saying what they are.
        _add_column(c, "riders", "crew_role", "TEXT NOT NULL DEFAULT 'RIDER' CHECK (crew_role IN ('RIDER', 'DRIVER', 'PARAMEDIC'))")
        for column in ("id_type", "id_number", "licence_no", "licence_expiry"):
            _add_column(c, "riders", column, "TEXT")
        _add_column(c, "responder_assignments", "pushed_at", "TEXT")
        _add_column(c, "crew_shifts", "end_note", "TEXT")
        for column in ("photo", "photo_mime", "photo_at"):
            _add_column(c, "user_profiles", column, "TEXT")
            _add_column(c, "riders", column, "TEXT")
        if "crew_role" not in _columns(c, "attendance"):
            _add_column(c, "attendance", "crew_role", "TEXT CHECK (crew_role IN ('RIDER', 'DRIVER', 'PARAMEDIC'))")
            c.execute("UPDATE attendance SET crew_role = (SELECT d.crew_role FROM riders d WHERE d.id = attendance.rider_id)")
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


# Alert types and who gets them by default (placeholders until operations confirms them).
ALERT_DEFAULTS = {
    "NEW_CRITICAL_SOS": ["DISPATCH", "OPERATIONS"],
    "ACCEPT_TIMEOUT": ["DISPATCH"],
    "NO_RESPONDER_AVAILABLE": ["DISPATCH", "OPERATIONS"],
    "AMBULANCE_NEEDED": ["DISPATCH"],  # the bike on scene reported a patient who needs a hospital (placeholder)
    "SLA_ASSIGN_BREACH": ["DISPATCH", "OPERATIONS"],
    "SLA_ON_SCENE_BREACH": ["DISPATCH", "OPERATIONS"],
    "POSSIBLE_DUPLICATE": ["DISPATCH"],
    "HOSPITAL_DECLINED": ["DISPATCH"],
    "HOSPITAL_NO_RESPONSE": ["DISPATCH"],
    "SOS_RATE_EXCEEDED": ["DISPATCH"],  # one app install sent more SOS in an hour than the rule allows (placeholder)
    "DOCTOR_DECISION_NEEDED": ["DOCTOR"],  # a new case is waiting for the doctor's call and decision
    "DOCTOR_NO_RESPONSE": ["DISPATCH"],    # no decision in time: the case is now dispatch's to decide
    "RESPONDER_SOS": ["DISPATCH", "OPERATIONS"],  # a rider or crew pressed SOS in their app: they are in danger
    "BIKE_DECLINED": ["DISPATCH"],  # a rider declined an offer: the alert carries the reason they gave
    "AMBULANCE_LOCATION_OFF": ["DISPATCH", "OPERATIONS"],  # a crew member turned location off while the ambulance must be tracked
    "AMBULANCE_NOT_TRACKED": ["DISPATCH", "OPERATIONS"],   # no position from an ambulance on a case for 2 minutes
}
# Escalation placeholders: an alert nobody acknowledges within this many minutes is also sent to these roles.
ESCALATE_AFTER_MIN = 2
ESCALATE_TO = ["OPERATIONS", "ADMIN"]


def seed_rules(c: sqlite3.Connection) -> None:
    """Insert the default rules from config.py for anything that is missing. Never overwrites an edit."""
    import json

    c.execute("BEGIN")
    for priority in ("CRITICAL", "HIGH", "NORMAL"):
        c.execute(
            "INSERT INTO sla_rules (priority, assign_min, on_scene_min) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (priority, config.SLA_ASSIGN_MIN, config.SLA_ON_SCENE_MIN),
        )
    for etype, priority in emergency.DEFAULT_PRIORITY.items():
        c.execute("INSERT INTO priority_rules (emergency_type, priority) VALUES (?, ?) ON CONFLICT DO NOTHING", (etype, priority))
    for key, value in (
        ("accept_timeout_sec", config.ACCEPT_TIMEOUT_SEC),
        ("doctor_decision_timeout_sec", config.DOCTOR_DECISION_TIMEOUT_SEC),  # 0 = no doctor step (placeholder: 60 s)
        ("min_bikes_per_area", config.MIN_BIKES_PER_AREA),
        ("auto_reassign", 1),  # after an accept timeout, offer the case to the next nearest responder
        ("duplicate_radius_m", 200),   # a new case within this distance of an open case may be the same incident...
        ("duplicate_window_min", 10),  # ...if the two SOS arrived within this many minutes (placeholders)
        ("hospital_response_timeout_min", 3),  # a pre-alert nobody answered for this long raises HOSPITAL_NO_RESPONSE (placeholder)
        ("bed_stale_min", 120),                # bed counts older than this are shown as stale (placeholder)
        ("max_open_sos_per_install", config.MAX_OPEN_SOS_PER_INSTALL),      # 0 = no limit; a further SOS is attached to the open case (placeholder)
        ("max_sos_per_hour_per_install", config.MAX_SOS_PER_HOUR_PER_INSTALL),  # beyond this the SOS is still created, but flagged (placeholder)
        ("shift1_start_hour", 6), ("shift2_start_hour", 14), ("shift3_start_hour", 22),  # report shifts, IST hours (placeholder: 06-14, 14-22, 22-06)
    ):
        c.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING", (key, value))
    for option, (_, price, *_) in config.SERVICE_CATALOG.items():
        c.execute("INSERT INTO service_prices (option, price_inr, active) VALUES (?, ?, 1) ON CONFLICT DO NOTHING", (option, price))
    for alert_type, roles in ALERT_DEFAULTS.items():
        c.execute(
            "INSERT INTO alert_settings (alert_type, enabled, roles, escalate_after_minutes, escalate_to_roles) "
            "VALUES (?, 1, ?, ?, ?) ON CONFLICT DO NOTHING",
            (alert_type, json.dumps(roles), ESCALATE_AFTER_MIN, json.dumps(ESCALATE_TO)),
        )
    c.execute("COMMIT")


def _seed(c: sqlite3.Connection) -> None:
    rnd = random.Random(42)
    ts = now_iso()
    c.execute("BEGIN")
    division_ids = {}
    for name in dict.fromkeys(d for _, d, _, _ in AREAS):
        division_ids[name] = c.execute("INSERT INTO divisions (name) VALUES (?)", (name,)).lastrowid
    area_ids = {}
    for name, division, lat, lng in AREAS:
        cur = c.execute(
            "INSERT INTO areas (name, division_id, lat, lng) VALUES (?, ?, ?, ?)", (name, division_ids[division], lat, lng)
        )
        area_ids[name] = (cur.lastrowid, lat, lng)
    specialty_ids: dict[str, int] = {}
    for name, area, lat, lng, beds, spec in HOSPITALS:
        hid = c.execute(
            "INSERT INTO hospitals (name, area_id, lat, lng, beds_available, beds_updated_at, phone) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, area_ids[area][0], lat, lng, beds, ts, DEMO_PHONE),
        ).lastrowid
        for sp in spec.split(","):
            if sp not in specialty_ids:
                specialty_ids[sp] = c.execute("INSERT INTO specialties (name) VALUES (?)", (sp,)).lastrowid
            c.execute("INSERT INTO hospital_specialties (hospital_id, specialty_id) VALUES (?, ?)", (hid, specialty_ids[sp]))
    partner_id = c.execute("INSERT INTO ambulance_partners (name, contact) VALUES (?, ?)", DEMO_PARTNER).lastrowid
    for name, (aid, lat, lng) in area_ids.items():
        prefix = "".join(w[0] for w in name.split()).upper() if " " in name else name[:3].upper()
        for i in range(1, BIKES_PER_AREA + 1):
            c.execute(
                "INSERT INTO responders (code, type, area_id, lat, lng, last_seen) VALUES (?, 'BIKE', ?, ?, ?, ?)",
                (f"B-{prefix}-{i}", aid, lat + rnd.uniform(-0.012, 0.012), lng + rnd.uniform(-0.012, 0.012), ts),
            )
    for i, name in enumerate(AMBULANCE_AREAS, start=1):
        aid, lat, lng = area_ids[name]
        code = f"AMB-{i:02d}"
        partner = code == DEMO_PARTNER_AMBULANCE
        c.execute(
            "INSERT INTO responders (code, type, area_id, lat, lng, last_seen, registration_no, ambulance_level, "
            "operator, partner_id) VALUES (?, 'AMBULANCE', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code, aid, lat + rnd.uniform(-0.006, 0.006), lng + rnd.uniform(-0.006, 0.006), ts,
                f"KA-00-DEMO-{i:04d}", "ALS" if i % 2 else "BLS", "PARTNER" if partner else "OWN",
                partner_id if partner else None,
            ),
        )
    # Demo crew and a clearly fake number on every vehicle (real ones are entered on the Fleet page).
    c.execute("UPDATE responders SET crew_name = 'Demo crew ' || code, contact_phone = ?", (DEMO_PHONE,))
    c.execute("COMMIT")


# Staff demo accounts: (username, display name, role).
DEMO_STAFF = [
    ("admin", "Admin (demo)", Role.ADMIN),
    ("asha", "Asha, dispatcher (demo)", Role.DISPATCH),
    ("vikram", "Vikram, operations (demo)", Role.OPERATIONS),
    ("dr.rao", "Dr. Rao (demo)", Role.DOCTOR),
    ("auditor", "Auditor (demo)", Role.AUDITOR),
    ("demo-app", "User SOS app (demo device)", Role.USER_APP),
]


def _seed_users(c: sqlite3.Connection) -> None:
    """Dev-only demo accounts: one per staff role, a user-app device, one device per responder (username =
    responder code) and per hospital (username hosp-<id>). They all use EMT_DEV_PASSWORD, but every
    account still gets its own random salt."""
    ts = now_iso()
    sql = (
        "INSERT INTO users (username, display_name, password_hash, role, responder_id, hospital_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)"
    )
    rows = [(u, name, role, None, None) for u, name, role in DEMO_STAFF]
    for r in c.execute("SELECT id, code, type FROM responders ORDER BY id").fetchall():
        rows.append((r["code"], f"{r['code']} device (demo)", Role.RESPONDER, r["id"], None))
    for h in c.execute("SELECT id FROM hospitals ORDER BY id").fetchall():
        rows.append((f"hosp-{h['id']}", f"Hospital {h['id']} portal (demo)", Role.HOSPITAL, None, h["id"]))
    c.execute("BEGIN")
    for username, display, role, rid, hid in rows:
        c.execute(sql, (username, display, hash_password(config.DEV_PASSWORD), role.value, rid, hid, ts))
    c.execute("INSERT INTO app_config (key, value) VALUES ('registration_key_hash', ?) ON CONFLICT DO NOTHING", (hash_password(config.DEV_APP_KEY),))  # dev only
    c.execute("COMMIT")
