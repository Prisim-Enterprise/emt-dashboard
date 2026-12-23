"""Tunable operational settings. Later these move to the Master & Configuration screens."""

import os
from pathlib import Path

DB_PATH = Path(os.environ.get("EMT_DB_PATH", Path(__file__).resolve().parent.parent / "emt.db"))

# Hosting: set DATABASE_URL (the Supabase connection pooler string) to use PostgreSQL instead of the SQLite file.
# Never put it in a file or in git: it carries the database password.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
PG_SCHEMA = os.environ.get("EMT_PG_SCHEMA", "").strip() or None  # tests only: a throwaway schema (needs the session-mode port 5432)

# Live updates when hosted: Supabase Realtime Broadcast on private channels (see realtime.py and docs/HOSTING.md).
# The secret key publishes from the server and must never reach a browser. Without both, live updates use the in-process WebSocket hub.
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip()
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY", "").strip()
# Our own login signs the short-lived Realtime token with this ES256 private key (a JWK as JSON); Supabase holds the public half.
REALTIME_JWT_PRIVATE_JWK = os.environ.get("REALTIME_JWT_PRIVATE_JWK", "").strip()
REALTIME_TOKEN_TTL_SEC = 300  # revoking someone's access takes effect within this time (README, "Hosting")

# The hosted escalation endpoint (POST /api/internal/escalate) accepts only this secret in the X-Escalation-Secret header.
ESCALATION_SECRET = os.environ.get("EMT_ESCALATION_SECRET", "").strip()

# DEFAULTS. These only seed the database (sla_rules / settings tables) the first time it is created;
# after that the rules are edited through the admin API and read from the database.
# SLA targets in minutes. Placeholders: confirm the real numbers with operations.
SLA_ASSIGN_MIN = float(os.environ.get("EMT_SLA_ASSIGN_MIN", 2))      # SOS received -> responder assigned
SLA_ON_SCENE_MIN = float(os.environ.get("EMT_SLA_ON_SCENE_MIN", 8))  # SOS received -> first responder on scene

# Minimum available bikes per area before the dashboard flags a coverage gap.
MIN_BIKES_PER_AREA = int(os.environ.get("EMT_MIN_BIKES_PER_AREA", 3))

# A dispatched responder who has not accepted within this many seconds counts as "no answer" (placeholder).
ACCEPT_TIMEOUT_SEC = int(os.environ.get("EMT_ACCEPT_TIMEOUT_SEC", 60))
# A new case goes to the doctor first, who calls the caller, sets the priority and decides: a bike or an ambulance. With no
# decision after this many seconds the case is forwarded to dispatch, who then decide themselves. 0 switches the doctor step
# off (dispatch triages and chooses at once). Placeholder until operations confirms it.
DOCTOR_DECISION_TIMEOUT_SEC = int(os.environ.get("EMT_DOCTOR_DECISION_TIMEOUT_SEC", 60))
BED_STALE_MIN = 120                 # placeholder: hospital bed counts older than this are shown as stale
HOSPITAL_RESPONSE_TIMEOUT_MIN = 3     # placeholder: a pre-alert unanswered for this long raises an alert

# Average city speeds used for straight-line ETA estimates.
# Production should use a road-routing ETA (Google / Ola Maps), not straight-line distance.
SPEED_KMH = {"BIKE": 25.0, "AMBULANCE": 30.0}

# Attendance (attendance.py). Placeholders until operations confirms them.
ATTENDANCE_FAR_KM = 5.0     # a check-in or check-out further than this from the vehicle's area is flagged for review
PAY_BONUS_MIN_RATING = 4.5  # average rating of the week that earns the weekly bonus
ATTENDANCE_MAX_HOURS = 16   # still checked in after this long: taken as a forgotten check-out
ROSTER_LATE_MIN = 15        # a person on the roster not checked in this long after their shift starts is shown as late

# A responder with no GPS ping for this long is shown as stale.
STALE_LOCATION_SEC = 60


# ---------------------------------------------------------------- environment and auth

# Fails closed: anything other than the exact value "dev" is treated as production. Only dev gets demo
# accounts, /api/dev/reset and an auto-generated JWT secret.
ENV = os.environ.get("EMT_ENV", "prod").strip().lower()


def is_dev() -> bool:
    return ENV == "dev"


# Browsers may call the API only from these origins. Dev defaults to the local dashboard; production has no default:
# set EMT_CORS_ORIGINS to the dashboard's own https address (comma-separated for more than one).
_cors_default = "http://localhost:5173,http://127.0.0.1:5173" if is_dev() else ""
CORS_ORIGINS = [o.strip() for o in os.environ.get("EMT_CORS_ORIGINS", _cors_default).split(",") if o.strip()]


def validate_production() -> None:
    """Refuse to start a production server that is misconfigured: no wildcard or plain-http origin, a database that is not a local
    file on a read-only host. Called at start-up; the message names the setting, never a value."""
    if is_dev():
        if os.environ.get("VERCEL"):
            # Dev mode turns off the production checks and hands out sign-in codes in replies: never on a hosted server.
            raise RuntimeError("EMT_ENV=dev is not allowed on a hosted server: set EMT_ENV=prod")
        return
    if not CORS_ORIGINS:
        raise RuntimeError("EMT_CORS_ORIGINS is not set: give the dashboard's https address")
    for origin in CORS_ORIGINS:
        if origin == "*" or not origin.startswith("https://"):
            raise RuntimeError("EMT_CORS_ORIGINS must list https:// origins only (no wildcard)")
    if os.environ.get("VERCEL") and not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set: a hosted server cannot use the SQLite file")
    if os.environ.get("VERCEL") and not (SUPABASE_URL and SUPABASE_SECRET_KEY):
        raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY are needed: a hosted server cannot keep customers' documents on its own disk")


JWT_SECRET_FILE = Path(__file__).resolve().parent.parent / ".jwt_secret"  # dev only; git-ignored
TOKEN_TTL_HOURS = 12
# A request the caller cancelled in the app stays on the dispatch board this long (placeholder until operations confirms it).
CALLER_CANCELLED_STAY_HOURS = float(os.environ.get("EMT_CALLER_CANCELLED_STAY_HOURS", "24"))
# How long an instance keeps the admin's role-permission changes before reading them again: a change made on one
# instance reaches the others within this time.
ROLE_PERMISSIONS_CACHE_SEC = float(os.environ.get("EMT_ROLE_PERMISSIONS_CACHE_SEC", "10"))

# How often finished visits are checked for "How was our service?" inbox entries. Runs only when the escalation loop does.
FEEDBACK_ASK_INTERVAL_SEC = 60
# A visit that ended longer ago than this is not asked about (the server was off, or the booking is from before this existed).
FEEDBACK_ASK_WITHIN_HOURS = 48
# How often the escalation loop runs (seconds). 0 turns it off (tests drive it by hand).
ESCALATION_INTERVAL_SEC = float(os.environ.get("EMT_ESCALATION_INTERVAL_SEC", 5))

# Database time limits, in seconds. PLACEHOLDERS until real hosted traffic shows what is sensible (like the SLA numbers).
# They must stay in this order, or a slower limit hides a faster one; validate_db_limits() checks it at start-up:
#   lock wait < statement limit < socket timeout;  idle-in-transaction limit > lock wait;  request deadline >= statement limit.
# Each can be overridden with the environment variable of the same name with an EMT_ prefix (EMT_PG_LOCK_WAIT_SEC ...).
PG_LOCK_WAIT_SEC = float(os.environ.get("EMT_PG_LOCK_WAIT_SEC", 10))                  # waiting for the write lock, then "busy, try again"
PG_STATEMENT_TIMEOUT_SEC = float(os.environ.get("EMT_PG_STATEMENT_TIMEOUT_SEC", 15))  # the server stops one statement of a write transaction
PG_SOCKET_TIMEOUT_SEC = float(os.environ.get("EMT_PG_SOCKET_TIMEOUT_SEC", 30))        # connecting, and each wait for the server's answer
PG_IDLE_IN_TX_SEC = float(os.environ.get("EMT_PG_IDLE_IN_TX_SEC", 20))                # the server ends a transaction whose client went quiet (frees its write lock)
PG_REQUEST_DEADLINE_SEC = float(os.environ.get("EMT_PG_REQUEST_DEADLINE_SEC", 25))    # all database work of one request; then it is rolled back
PG_PASS_LOCK_IDLE_SEC = float(os.environ.get("EMT_PG_PASS_LOCK_IDLE_SEC", 120))       # the escalation pass's own lock connection may idle this long
PG_PASS_DEADLINE_SEC = float(os.environ.get("EMT_PG_PASS_DEADLINE_SEC", 90))          # one escalation pass stops itself after this (it must end before its lock idles out)
PG_DEV_RESET_DEADLINE_SEC = float(os.environ.get("EMT_PG_DEV_RESET_DEADLINE_SEC", 180))  # development only: re-seeding a real database row by row is slow


def validate_db_limits() -> None:
    """Refuse to start when the database time limits contradict each other. The message names the settings and their values."""
    limits = {
        "PG_LOCK_WAIT_SEC": PG_LOCK_WAIT_SEC, "PG_STATEMENT_TIMEOUT_SEC": PG_STATEMENT_TIMEOUT_SEC,
        "PG_SOCKET_TIMEOUT_SEC": PG_SOCKET_TIMEOUT_SEC, "PG_IDLE_IN_TX_SEC": PG_IDLE_IN_TX_SEC,
        "PG_REQUEST_DEADLINE_SEC": PG_REQUEST_DEADLINE_SEC, "PG_PASS_LOCK_IDLE_SEC": PG_PASS_LOCK_IDLE_SEC,
        "PG_PASS_DEADLINE_SEC": PG_PASS_DEADLINE_SEC, "PG_DEV_RESET_DEADLINE_SEC": PG_DEV_RESET_DEADLINE_SEC,
    }
    for name, value in limits.items():
        if value <= 0:
            raise RuntimeError(f"{name} must be above zero (it is {value:g})")
    ordered = [
        ("PG_LOCK_WAIT_SEC", "<", "PG_STATEMENT_TIMEOUT_SEC"), ("PG_STATEMENT_TIMEOUT_SEC", "<", "PG_SOCKET_TIMEOUT_SEC"),
        ("PG_LOCK_WAIT_SEC", "<", "PG_IDLE_IN_TX_SEC"), ("PG_STATEMENT_TIMEOUT_SEC", "<=", "PG_REQUEST_DEADLINE_SEC"),
        ("PG_IDLE_IN_TX_SEC", "<", "PG_PASS_LOCK_IDLE_SEC"), ("PG_REQUEST_DEADLINE_SEC", "<=", "PG_PASS_DEADLINE_SEC"),
        ("PG_PASS_DEADLINE_SEC", "<", "PG_PASS_LOCK_IDLE_SEC"), ("PG_REQUEST_DEADLINE_SEC", "<=", "PG_DEV_RESET_DEADLINE_SEC"),
    ]
    for low, op, high in ordered:
        a, b = limits[low], limits[high]
        if not (a < b if op == "<" else a <= b):
            raise RuntimeError(f"{low} ({a:g} s) must be {'below' if op == '<' else 'at most'} {high} ({b:g} s)")


MIN_PASSWORD_LEN = 12  # new passwords (CLI, password change)
USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,79}$"

MAX_FAILED_LOGINS = 5   # consecutive wrong passwords before the account locks
LOCKOUT_MINUTES = 5

# Demo-account password (dev seeding only). Never put a real credential here.
DEV_PASSWORD = os.environ.get("EMT_DEV_PASSWORD", "change-me-dev")

# Customer-app registration key for dev seeding only (production starts with none: an admin sets it).
DEV_APP_KEY = os.environ.get("EMT_DEV_APP_KEY", "dev-registration-key")

# Customer-app SOS limits: placeholders until operations confirms them (editable on the Rules page).
MAX_OPEN_SOS_PER_INSTALL = 1
MAX_SOS_PER_HOUR_PER_INSTALL = 5
INSTALL_TOKEN_TTL_HOURS = 24 * 180   # a registered install keeps its token about six months; POST /api/auth/refresh renews it
REGISTRATION_FAILS_PER_IP = 10       # wrong registration keys from one address within the window, then 429
REGISTRATION_WINDOW_MIN = 10
LOGIN_FAILS_PER_IP = 30              # failed sign-ins from one address within the window, then 429 (a control room shares one address)
LOGIN_WINDOW_MIN = 10

# Rider sign-in with a phone number and a one-time code (auth.py). Placeholders until operations confirms them.
OTP_TTL_SEC = 300
OTP_MAX_TRIES = 5            # wrong entries before a code stops working
OTP_RESEND_SEC = 30          # between two codes for one number
OTP_PER_PHONE_PER_HOUR = 5
OTP_PER_IP_PER_HOUR = 60     # several riders may share one address (a mobile network, a depot)
OTP_BAD_CODES_PER_IP_PER_HOUR = 30  # wrong codes from one address across all numbers, then 429 (each code also has OTP_MAX_TRIES)

# SMS for those codes (sms.py). Without the first two, phone sign-in is off, except in dev, where the API shows the code itself.
MSG91_AUTH_KEY = os.environ.get("EMT_MSG91_AUTH_KEY", "")
MSG91_TEMPLATE_ID = os.environ.get("EMT_MSG91_TEMPLATE_ID", "")
MSG91_CODE_VARIABLE = os.environ.get("EMT_MSG91_CODE_VARIABLE", "otp")  # the variable's name in the template

# Firebase service-account file for push messages (push.py). Empty = no push. A secret: keep it outside the repo.
FCM_CREDENTIALS = os.environ.get("EMT_FCM_CREDENTIALS", "")
# The same key as text (the whole JSON file), for a host without a disk such as Vercel. Wins over the file when both are set.
FCM_CREDENTIALS_JSON = os.environ.get("EMT_FCM_CREDENTIALS_JSON", "")
# A serverless function may be frozen as soon as it has answered, so what would run "after the response" on an
# always-running server (a push message, the SMS with a sign-in code) is sent before answering there.
SERVERLESS = bool(os.environ.get("VERCEL"))
# The control room's phone number, shown in the field apps next to the SOS button ("Call control room"). Empty: not shown.
CONTROL_ROOM_PHONE = os.environ.get("EMT_CONTROL_ROOM_PHONE", "").strip()

# scrypt cost. Stored inside each hash, so raising it later keeps old passwords working.
# N=2**14, r=8 uses 16 MiB and about 50 ms per hash. Tests lower N to keep database resets fast.
SCRYPT_N = int(os.environ.get("EMT_SCRYPT_N", 2**14))
SCRYPT_R = 8
SCRYPT_P = 1

# ---------------------------------------------------------------- customer app: profile, records, bookings

# Uploaded medical records. Kept outside the code folder in production (set EMT_UPLOAD_DIR); git-ignored in dev.
UPLOAD_DIR = Path(os.environ.get("EMT_UPLOAD_DIR", Path(__file__).resolve().parent.parent / "uploads"))
# Hosted (SUPABASE_SECRET_KEY above is set) files go to a private Supabase Storage bucket instead: a serverless function keeps no files.
FILES_BUCKET = os.environ.get("EMT_FILES_BUCKET", "emt-files")
FILE_DELETE_INTERVAL_SEC = 60  # how often deletions that could not be done at once are tried again
MAX_RECORD_BYTES = 10 * 1024 * 1024
MAX_EMERGENCY_CONTACTS = 5

# Bookable services: code -> (kind, starting price in rupees, slot length in hours, first hour, last hour) in India time.
# The list order is the display order. The price here only seeds the service_prices table: after that staff change
# prices and pause services in the dashboard (Bookings, Services and prices). PLACEHOLDER prices from the customer app
# until operations confirms the catalog.
SERVICE_CATALOG: dict[str, tuple[str, int, int, int, int]] = {
    "generalPhysician": ("doctorVisit", 799, 2, 8, 20),
    "doctorFollowUp": ("doctorVisit", 599, 2, 8, 20),
    "injection": ("nurseVisit", 499, 2, 8, 20),
    "woundDressing": ("nurseVisit", 399, 2, 8, 20),
    "elderCare": ("nurseVisit", 999, 2, 8, 20),
    "firstAid": ("responderCare", 299, 2, 8, 20),
    "sampleCollection": ("responderCare", 199, 2, 8, 20),
    "vitalsCheck": ("responderCare", 249, 2, 8, 20),
    "basicAmbulance": ("ambulance", 1499, 1, 6, 22),
    "advancedAmbulance": ("ambulance", 2999, 1, 6, 22),
    "dischargeDrop": ("ambulance", 1299, 1, 6, 22),
    "neonatalAmbulance": ("ambulance", 3999, 1, 6, 22),
    "hearseVan": ("deceasedCare", 2499, 1, 0, 24),
    "freezerBox": ("deceasedCare", 2999, 1, 0, 24),
}
# Length of one visit in minutes (GET /services), and services charged per day instead of per visit.
SERVICE_DURATION_MIN = {
    "generalPhysician": 45, "doctorFollowUp": 30, "injection": 45, "woundDressing": 30, "elderCare": 240, "firstAid": 30,
    "sampleCollection": 20, "vitalsCheck": 20, "basicAmbulance": 60, "advancedAmbulance": 60, "dischargeDrop": 60,
    "neonatalAmbulance": 60, "hearseVan": 60, "freezerBox": 1440,
}
SERVICE_PER_DAY = {"freezerBox"}
MAX_SERVICE_PRICE_INR = 100_000
BOOKING_MIN_LEAD_MIN = 60        # a slot must start at least this long from now
BOOKING_DAYS_AHEAD = 7
BOOKING_CHANGE_CUTOFF_MIN = 120  # no cancel or reschedule this close to the start (the app says: call support)
REFUND_SETTLE_DAYS = 5           # test payments: a refund reads as completed after this long

# Razorpay. Until both are set, only test payments work, and only in dev.
RAZORPAY_KEY_ID = os.environ.get("EMT_RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.environ.get("EMT_RAZORPAY_KEY_SECRET", "")

# ---------------------------------------------------------------- Supabase sign-in (customer app)
# The customer app signs in with phone OTP through Supabase Auth and swaps the Supabase access token for a
# dashboard token at POST /api/app/v1/auth/supabase. Only the project URL is needed: tokens are checked against
# the project's public signing keys (JWKS), never with a secret. EMT_SUPABASE_URL names the project the app signs in with;
# without it the hosting project (SUPABASE_URL) is used. Both empty = Supabase sign-in is off (503).
LOGIN_SUPABASE_URL = (os.environ.get("EMT_SUPABASE_URL", "").strip() or SUPABASE_URL).rstrip("/")
SUPABASE_AUDIENCE = "authenticated"
SUPABASE_JWKS_TTL_SEC = 600          # signing keys are fetched again after this long, or at once for an unknown key id
SUPABASE_CLOCK_SKEW_SEC = 30

# ---------------------------------------------------------------- Firebase phone sign-in (rider and crew apps)
# The app signs in by phone through Firebase Authentication (Firebase sends the SMS and checks the code) and swaps
# the Firebase ID token for a dashboard token at POST /api/auth/firebase. Only the project id is needed: tokens are
# checked against Google's public signing keys, never with a secret. Empty = Firebase sign-in is off (503).
FIREBASE_PROJECT_ID = os.environ.get("EMT_FIREBASE_PROJECT_ID", "").strip()
FIREBASE_JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
FIREBASE_JWKS_TTL_SEC = 3600         # signing keys are fetched again after this long, or at once for an unknown key id
FIREBASE_CLOCK_SKEW_SEC = 30
FIREBASE_LOGIN_MAX_AGE_DAYS = 30     # after this long since the SMS code was entered, the phone must ask for a new code
FIREBASE_FAILS_PER_IP = 20           # refused Firebase sign-ins from one address within the window, then 429
FIREBASE_WINDOW_MIN = 10
