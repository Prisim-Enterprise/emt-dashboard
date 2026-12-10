# EMT Central Dashboard

The command-and-control hub for Bengaluru emergency operations. Every other app (User SOS app,
Bike Responder app, Ambulance app, Hospital portal) talks to the same backend API; this
dashboard is where dispatchers see and act on all of it live.

```
 User app (SOS) ─┐
 Bike app ───────┤                       ┌── Dispatch dashboard (dashboard/)
 Ambulance app ──┼──►  backend/ (API) ◄──┤
 Hospital portal ┘   FastAPI + SQLite    └── simulator/ (stands in for the field apps today)
                     + WebSocket push
```

## Run it (Windows, PowerShell)

Three terminals, all from `D:\EMT Dashboard`.

1. API (http://127.0.0.1:8000, docs at http://127.0.0.1:8000/docs)

   ```powershell
   & ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir backend --reload --port 8000
   ```

2. Dashboard (http://localhost:5173)

   ```powershell
   npm --prefix dashboard run dev
   ```

3. Simulator: creates SOS calls and plays the bike, ambulance and hospital apps

   ```powershell
   & ".\.venv\Scripts\python.exe" simulator\simulate.py --speed 3
   ```

   Add `--auto-dispatch` to have it play the dispatcher too (hands-off demo).
   Start over with a clean database: `Invoke-WebRequest -Method Post http://127.0.0.1:8000/api/dev/reset`

First-time setup on a new machine:

```powershell
python -m venv .venv
& ".\.venv\Scripts\python.exe" -m pip install -r backend\requirements.txt pytest
npm --prefix dashboard install
```

Tests: `cd backend; ..\.venv\Scripts\python.exe -m pytest -q tests`

## Case lifecycle

Defined once in [backend/app/state_machine.py](backend/app/state_machine.py). Every app moves a case only through these steps,
and each step is stored as an event (who, when, note). SLA timers, reports and the audit trail come from those events.

```
NEW → TRIAGED → BIKE_ASSIGNED → BIKE_EN_ROUTE → BIKE_ON_SCENE ─┬→ CLOSED_NO_TRANSPORT
                     │  ↑ declined                               └→ AMBULANCE_REQUESTED
                     └→ (critical) ──────────────────────────────→ AMBULANCE_REQUESTED
AMBULANCE_REQUESTED → AMBULANCE_ASSIGNED → AMBULANCE_EN_ROUTE → PATIENT_PICKED_UP
                         ↑ declined
→ AT_HOSPITAL → HANDED_OVER → CLOSED            (CANCELLED / DUPLICATE from early states)
```

## API contract for the other apps

| Who | Call | Purpose |
|---|---|---|
| User app | `POST /api/cases` | New SOS (lat, lng, description, caller) |
| Dashboard | `POST /api/cases/{id}/triage` | Set priority CRITICAL / HIGH / NORMAL |
| Dashboard | `GET /api/cases/{id}/candidates?type=BIKE` | Nearest available responders with ETA |
| Dashboard | `POST /api/cases/{id}/assign-bike` | Assign (omit `responder_id` for nearest) |
| Dashboard / bike | `POST /api/cases/{id}/request-ambulance` | Transport needed |
| Dashboard | `POST /api/cases/{id}/assign-ambulance` | Assign ambulance (+ hospital, auto if omitted) |
| Dashboard | `POST /api/cases/{id}/assign-hospital` | Change destination hospital |
| Bike / ambulance / hospital | `POST /api/cases/{id}/transition` | Accept, en route, on scene, picked up, at hospital, handed over, close |
| Bike / ambulance | `POST /api/responders/{id}/location` | GPS ping (every few seconds while moving, ~20 s idle) |
| Everyone | `WS /ws` | Live push: `case`, `responder`, `stats` messages |

Send `X-Actor: bike:B-JAY-1` (etc.) with each call; it goes into the audit trail. Real login and roles replace this header later.

## Notes for this PC

Windows Application Control blocks some compiled packages here, so:
- Install Python packages with `& ".\.venv\Scripts\python.exe" -m pip ...` (`pip.exe` itself is blocked).
- No SQLAlchemy (its DLL is blocked). Storage is Python's built-in `sqlite3` in [backend/app/db.py](backend/app/db.py).
- Rollup's native module is blocked, so [dashboard/package.json](dashboard/package.json) overrides it with `@rollup/wasm-node`.

The production server won't have these limits; PostgreSQL + PostGIS replaces SQLite there.

## Placeholders to confirm with operations

- SLA targets: 2 min to assign, 8 min to first responder on scene ([backend/app/config.py](backend/app/config.py)).
- Minimum 3 free bikes per area before a coverage gap is flagged.
- ETAs are straight-line estimates; production needs road routing (Google / Ola Maps).
- Hospitals and fleet in the seed data are demo values.

## What's next

- Real login and role-based access (Admin, Dispatch, Doctor, Operations, Auditor).
- Master-data screens (areas/wards, hospitals, fleet, SLA rules).
- Auto-reassign when a responder doesn't accept in time; escalation alerts.
- Reports: response times, SLA compliance, TAT per area.
- PostgreSQL + PostGIS, Redis for live locations, deployment in an India region.
