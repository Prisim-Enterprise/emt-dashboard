"""Tunable operational settings. Later these move to the Master & Configuration screens."""

import os
from pathlib import Path

DB_PATH = Path(os.environ.get("EMT_DB_PATH", Path(__file__).resolve().parent.parent / "emt.db"))

# SLA targets in minutes. Placeholders: confirm the real numbers with operations.
SLA_ASSIGN_MIN = float(os.environ.get("EMT_SLA_ASSIGN_MIN", 2))      # SOS received -> responder assigned
SLA_ON_SCENE_MIN = float(os.environ.get("EMT_SLA_ON_SCENE_MIN", 8))  # SOS received -> first responder on scene

# Minimum available bikes per area before the dashboard flags a coverage gap.
MIN_BIKES_PER_AREA = int(os.environ.get("EMT_MIN_BIKES_PER_AREA", 3))

# Average city speeds used for straight-line ETA estimates.
# Production should use a road-routing ETA (Google / Ola Maps), not straight-line distance.
SPEED_KMH = {"BIKE": 25.0, "AMBULANCE": 30.0}

# A responder with no GPS ping for this long is shown as stale.
STALE_LOCATION_SEC = 60

CORS_ORIGINS = os.environ.get("EMT_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
