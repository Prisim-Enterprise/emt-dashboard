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
BED_STALE_MIN = 120                 # placeholder: hospital bed counts older than this are shown as stale
HOSPITAL_RESPONSE_TIMEOUT_MIN = 3     # placeholder: a pre-alert unanswered for this long raises an alert

# Average city speeds used for straight-line ETA estimates.
# Production should use a road-routing ETA (Google / Ola Maps), not straight-line distance.
SPEED_KMH = {"BIKE": 25.0, "AMBULANCE": 30.0}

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
        return
    if not CORS_ORIGINS:
        raise RuntimeError("EMT_CORS_ORIGINS is not set: give the dashboard's https address")
    for origin in CORS_ORIGINS:
        if origin == "*" or not origin.startswith("https://"):
            raise RuntimeError("EMT_CORS_ORIGINS must list https:// origins only (no wildcard)")
    if os.environ.get("VERCEL") and not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set: a hosted server cannot use the SQLite file")


JWT_SECRET_FILE = Path(__file__).resolve().parent.parent / ".jwt_secret"  # dev only; git-ignored
TOKEN_TTL_HOURS = 12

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

# scrypt cost. Stored inside each hash, so raising it later keeps old passwords working.
# N=2**14, r=8 uses 16 MiB and about 50 ms per hash. Tests lower N to keep database resets fast.
SCRYPT_N = int(os.environ.get("EMT_SCRYPT_N", 2**14))
SCRYPT_R = 8
SCRYPT_P = 1
