"""Tunable operational settings. Later these move to the Master & Configuration screens."""

import os
from pathlib import Path

DB_PATH = Path(os.environ.get("EMT_DB_PATH", Path(__file__).resolve().parent.parent / "emt.db"))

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
