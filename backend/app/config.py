"""Tunable operational settings. Later these move to the Master & Configuration screens."""

import os
from pathlib import Path

DB_PATH = Path(os.environ.get("EMT_DB_PATH", Path(__file__).resolve().parent.parent / "emt.db"))

# PostgreSQL (Supabase). When set it is used instead of the SQLite file. Holds the password: environment only, never in the repo.
DATABASE_URL = os.environ.get("EMT_DATABASE_URL", "").strip()
DATABASE_CA = os.environ.get("EMT_DATABASE_CA", "").strip() or None  # the server's CA certificate file; required unless it is local
ALLOW_DATABASE_RESET = os.environ.get("EMT_ALLOW_DATABASE_RESET") == "1"  # throwaway test databases only

# DEFAULTS. These only seed the database (sla_rules / settings tables) the first time it is created;
# after that the rules are edited through the admin API and read from the database.
# SLA targets in minutes. Placeholders: confirm the real numbers with operations.
SLA_ASSIGN_MIN = float(os.environ.get("EMT_SLA_ASSIGN_MIN", 2))      # SOS received -> responder assigned
SLA_ON_SCENE_MIN = float(os.environ.get("EMT_SLA_ON_SCENE_MIN", 8))  # SOS received -> first responder on scene

# Minimum available bikes per area before the dashboard flags a coverage gap.
MIN_BIKES_PER_AREA = int(os.environ.get("EMT_MIN_BIKES_PER_AREA", 3))

# A dispatched responder who has not accepted within this many seconds counts as "no answer" (placeholder).
ACCEPT_TIMEOUT_SEC = int(os.environ.get("EMT_ACCEPT_TIMEOUT_SEC", 60))
BED_STALE_MIN = 120                 # placeholder: hospital bed counts older than this are shown as stale
HOSPITAL_RESPONSE_TIMEOUT_MIN = 3     # placeholder: a pre-alert unanswered for this long raises an alert

# Average city speeds used for straight-line ETA estimates.
# Production should use a road-routing ETA (Google / Ola Maps), not straight-line distance.
SPEED_KMH = {"BIKE": 25.0, "AMBULANCE": 30.0}

# A responder with no GPS ping for this long is shown as stale.
STALE_LOCATION_SEC = 60

CORS_ORIGINS = os.environ.get("EMT_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")

# ---------------------------------------------------------------- environment and auth

# Fails closed: anything other than the exact value "dev" is treated as production. Only dev gets demo
# accounts, /api/dev/reset and an auto-generated JWT secret.
ENV = os.environ.get("EMT_ENV", "prod").strip().lower()


def is_dev() -> bool:
    return ENV == "dev"


JWT_SECRET_FILE = Path(__file__).resolve().parent.parent / ".jwt_secret"  # dev only; git-ignored
TOKEN_TTL_HOURS = 12

# How often finished visits are checked for "How was our service?" inbox entries. Runs only when the escalation loop does.
FEEDBACK_ASK_INTERVAL_SEC = 60
# A visit that ended longer ago than this is not asked about (the server was off, or the booking is from before this existed).
FEEDBACK_ASK_WITHIN_HOURS = 48
# How often the escalation loop runs (seconds). 0 turns it off (tests drive it by hand).
ESCALATION_INTERVAL_SEC = float(os.environ.get("EMT_ESCALATION_INTERVAL_SEC", 5))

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

# scrypt cost. Stored inside each hash, so raising it later keeps old passwords working.
# N=2**14, r=8 uses 16 MiB and about 50 ms per hash. Tests lower N to keep database resets fast.
SCRYPT_N = int(os.environ.get("EMT_SCRYPT_N", 2**14))
SCRYPT_R = 8
SCRYPT_P = 1

# ---------------------------------------------------------------- customer app: profile, records, bookings

# Uploaded medical records. Kept outside the code folder in production (set EMT_UPLOAD_DIR); git-ignored in dev.
UPLOAD_DIR = Path(os.environ.get("EMT_UPLOAD_DIR", Path(__file__).resolve().parent.parent / "uploads"))
# With the project's secret key set, files go to a private Supabase Storage bucket instead of UPLOAD_DIR. The key can read
# everything in the project: server environment only, never in the repo or an app.
SUPABASE_SECRET_KEY = os.environ.get("EMT_SUPABASE_SECRET_KEY", "").strip()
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
# the project's public signing keys (JWKS), never with a secret. Empty = Supabase sign-in is off (503).
SUPABASE_URL = os.environ.get("EMT_SUPABASE_URL", "").rstrip("/")
SUPABASE_AUDIENCE = "authenticated"
SUPABASE_JWKS_TTL_SEC = 600          # signing keys are fetched again after this long, or at once for an unknown key id
SUPABASE_CLOCK_SKEW_SEC = 30
