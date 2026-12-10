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
   $env:EMT_ENV = "dev"   # demo accounts, dev reset and an auto-generated JWT secret exist only in dev
   & ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir backend --reload --port 8000
   ```

   Without `EMT_ENV=dev` the API runs in production mode: it refuses to start unless `EMT_JWT_SECRET` is set,
   creates no demo accounts and disables `/api/dev/reset`. See [Sign-in, roles and demo accounts](#sign-in-roles-and-demo-accounts).

2. Dashboard (http://localhost:5173)

   ```powershell
   npm --prefix dashboard run dev
   ```

3. Simulator: creates SOS calls and plays the bike, ambulance and hospital apps

   ```powershell
   & ".\.venv\Scripts\python.exe" simulator\simulate.py --speed 3
   ```

   Add `--auto-dispatch` to have it play the dispatcher too (hands-off demo). Every actor in it signs in with its
   own demo account (user app, each bike and ambulance, each hospital, and `asha` as dispatcher), so run it with the
   same `EMT_DEV_PASSWORD` as the API (the default works if you set nothing).

   Start over with a clean database (admin only, dev only):

   ```powershell
   $pw = if ($env:EMT_DEV_PASSWORD) { $env:EMT_DEV_PASSWORD } else { "change-me-dev" }
   $t = (Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/auth/login -ContentType application/json `
         -Body (@{username="admin"; password=$pw} | ConvertTo-Json)).access_token
   Invoke-WebRequest -Method Post http://127.0.0.1:8000/api/dev/reset -Headers @{Authorization="Bearer $t"}
   ```

   (The VS Code task "Reset database" does the same.)

   Open the dashboard and sign in with a demo account (see "Sign-in, roles and demo accounts" below).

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

## Sign-in, roles and demo accounts

Every endpoint except `GET /api/health` and `POST /api/auth/login` needs `Authorization: Bearer <token>`.
The token is an HS256 JWT valid for 12 hours; role and active flag are re-read from the database on every
request, so deactivating a user or changing a role takes effect at once. The audit actor in `case_events` comes
from the login (`dispatcher:asha`, `bike:B-JAY-1`, `ambulance:AMB-01`, `hospital:hosp-1`, `user-app:demo-app`);
there is no `X-Actor` header any more. Five wrong passwords lock an account for 5 minutes (HTTP 429); every
login success and failure is stored in the `auth_events` table.

**Demo accounts** (created only when `EMT_ENV=dev`; all use `EMT_DEV_PASSWORD`, each with its own salt):

| Username | Role |
|---|---|
| `admin` | ADMIN: everything |
| `asha` | DISPATCH |
| `vikram` | OPERATIONS |
| `dr.rao` | DOCTOR (read only) |
| `auditor` | AUDITOR (read only) |
| `demo-app` | USER_APP device |
| `B-JAY-1` ... , `AMB-01` ... (the responder code) | RESPONDER device, bound to that responder |
| `hosp-1` ... `hosp-7` | HOSPITAL device, bound to that hospital |

**Environment variables**

| Variable | Default | Meaning |
|---|---|---|
| `EMT_ENV` | `prod` | Set `dev` for local work. Anything else is production: no demo accounts, no `/api/dev/reset`, `EMT_JWT_SECRET` required. |
| `EMT_JWT_SECRET` | none | Token signing key, 32+ characters. In dev only, if unset, one is generated into `backend/.jwt_secret` (git-ignored) and reused. |
| `EMT_DEV_PASSWORD` | `change-me-dev` | Password given to the demo accounts when they are seeded (dev only). Never a real credential. |
| `EMT_SCRYPT_N` | `16384` | Password hashing cost (stored inside each hash, so it can be raised later). Tests set it very low. |
| `EMT_DB_PATH` | `backend/emt.db` | SQLite file. |
| `EMT_CORS_ORIGINS` | the Vite dev URLs | Comma-separated allowed browser origins. |

Existing development databases upgrade in place: the new tables are created and demo accounts are added at the
next start (or after a dev reset).

**Creating the first admin (production).** Production starts with **no users**. Create one on the server with the
CLI; it needs neither `EMT_ENV=dev` nor a JWT secret, asks for the password with `getpass` (never as an argument),
hashes it exactly like the login does and refuses a username that already exists:

```powershell
& ".\.venv\Scripts\python.exe" -m app.manage create-user --username jane.admin --role ADMIN --display-name "Jane Admin"
# Password: ********   (12+ characters)
# Repeat password: ********
# Created user 'jane.admin' with role ADMIN (id 12).
```

Run it from `backend/`, with `EMT_DB_PATH` pointing at the production
database. Roles: `ADMIN DISPATCH OPERATIONS DOCTOR AUDITOR` for staff; device accounts use `USER_APP RESPONDER HOSPITAL`.
Later users are created the same way until the Admin screens (roadmap item 2) exist.

## Dashboard login and what each role sees

The dashboard shows a login screen first. The token is kept in memory and `sessionStorage` (cleared when the tab
closes; never `localStorage`), sent as `Authorization: Bearer`, and any 401 or the 12-hour expiry returns you to the
login screen with a message. Field-app accounts are refused ("This account is for the field app"). What is shown comes
only from the permission list in `GET /api/me`; the server still enforces every rule, and shows its message if it says no.

| Role | Sees | Can do |
|---|---|---|
| ADMIN, DISPATCH | Everything | New call, triage, assign bike/ambulance, hospital, handover, close, manual override |
| OPERATIONS | Everything | Only change hospital, confirm handover, close case |
| DOCTOR | Case queue, case markers, case details | Nothing (read only); no KPI bar, no fleet layer |
| AUDITOR | Everything | Nothing (read only) |

## API contract for the other apps

| Who may call | Call | Purpose |
|---|---|---|
| Anyone | `GET /api/health` | Liveness |
| Anyone | `POST /api/auth/login` | `{username, password}` returns `{access_token, expires_at, user}`; 401 on bad credentials, 429 when locked |
| Any signed-in account | `GET /api/me` | Current user, role, permissions |
| Any signed-in account | `GET /api/meta` | Statuses, priorities, allowed transitions |
| Admin, dispatch, operations, auditor | `GET /api/areas`, `GET /api/stats` | Areas with coverage; today's KPIs |
| Admin, dispatch, operations, auditor, responder devices | `GET /api/hospitals` | Hospitals and free beds |
| Admin, dispatch, operations, auditor; a responder device gets only itself | `GET /api/responders` | Fleet and live positions |
| Admin, dispatch, operations, doctor, auditor; a responder device gets only its current case, a hospital device only cases routed to it | `GET /api/cases`, `GET /api/cases/{id}` | Case list and detail with events |
| User app (app SOS, no priority); admin and dispatch (also `source: CALL` and a preset priority) | `POST /api/cases` | New SOS (lat, lng, description, caller) |
| Admin, dispatch | `POST /api/cases/{id}/triage` | Set priority CRITICAL / HIGH / NORMAL |
| Admin, dispatch | `GET /api/cases/{id}/candidates?type=BIKE` | Nearest available responders with ETA |
| Admin, dispatch | `POST /api/cases/{id}/assign-bike` | Assign (omit `responder_id` for nearest) |
| Admin, dispatch | `POST /api/cases/{id}/request-ambulance` | Transport needed (a bike asks for one with a transition) |
| Admin, dispatch | `POST /api/cases/{id}/assign-ambulance` | Assign ambulance (+ hospital, auto if omitted) |
| Admin, dispatch, operations | `POST /api/cases/{id}/assign-hospital` | Change destination hospital |
| Admin, dispatch: any move. Operations: `HANDED_OVER` and `CLOSED` only. Responder device: only the case it is on, only its own vehicle's moves (see below). Hospital device: `HANDED_OVER` for cases routed to its hospital | `POST /api/cases/{id}/transition` | Accept, en route, on scene, picked up, at hospital, handed over, close |
| A responder device for itself; admin | `POST /api/responders/{id}/location` | GPS ping (every few seconds while moving, ~20 s idle) |
| Admin, dispatch; a responder device for itself | `POST /api/responders/{id}/status` | `AVAILABLE` / `OFFLINE` |
| Staff roles (admin, dispatch, operations, doctor, auditor); device accounts are refused | `WS /ws?token=<jwt>` | Live push: `case`, `responder`, `stats`; each client only receives what its role may read |
| Admin, and only with `EMT_ENV=dev` | `POST /api/dev/reset` | Wipe cases and re-seed (including demo accounts) |

Responder-device moves (nothing else, and never cancel, handover or close):
- Bike: `BIKE_ASSIGNED` to `BIKE_EN_ROUTE` or back to `TRIAGED` (decline); `BIKE_EN_ROUTE` to `BIKE_ON_SCENE`;
  `BIKE_ON_SCENE` to `AMBULANCE_REQUESTED` or `CLOSED_NO_TRANSPORT`.
- Ambulance: `AMBULANCE_ASSIGNED` to `AMBULANCE_EN_ROUTE` or back to `AMBULANCE_REQUESTED` (decline);
  `AMBULANCE_EN_ROUTE` to `PATIENT_PICKED_UP`; `PATIENT_PICKED_UP` to `AT_HOSPITAL`.

Errors: 401 not signed in or token invalid/expired; 403 signed in but not allowed (including a device touching a
case or responder that is not its own); 429 account locked. The WebSocket closes with code 4401 (bad token) or
4403 (role not allowed). The token travels in the URL for `/ws`, so keep access logs private.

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

See [docs/ROADMAP.md](docs/ROADMAP.md) for the full build plan, milestone by milestone.
