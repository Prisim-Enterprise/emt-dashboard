# EMT Central Dashboard

Central command dashboard for Bengaluru emergency medical operations. Backend API in `backend/` (FastAPI),
dispatch UI in `dashboard/` (React + TypeScript + Leaflet), `simulator/` stands in for the user, bike,
ambulance and hospital apps. What to build next: [docs/ROADMAP.md](docs/ROADMAP.md).

## Commands (PowerShell, from the repo root)

- API: `$env:EMT_ENV = "dev"; & ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir backend --reload --port 8000`
  (`EMT_ENV` defaults to production, which has no demo accounts, no dev reset and requires `EMT_JWT_SECRET`)
- Dashboard: `npm --prefix dashboard run dev` → http://localhost:5173
- Simulator: `& ".\.venv\Scripts\python.exe" simulator\simulate.py --speed 3` (add `--auto-dispatch` for a hands-off demo)
- Backend tests: `cd backend; ..\.venv\Scripts\python.exe -m pytest -q tests`
- Create a user (works in production, password via getpass): `cd backend; ..\.venv\Scripts\python.exe -m app.manage create-user --username X --role ADMIN`
- Dashboard type check + build: `npm --prefix dashboard run build`
- Reset dev DB (admin token needed, dev only): see the snippet in README.md, "Run it"
- Hosted (Supabase + Vercel), tests on PostgreSQL, first admin on the hosted database: [docs/HOSTING.md](docs/HOSTING.md). Postgres tests run only with `EMT_TEST_DATABASE_URL` + `EMT_ALLOW_TEST_ON_THIS_DB=yes` (never set the opt-in once real data exists)
- Riders, ambulance crew, push messages, responder SOS and Firebase sign-in were merged with the hosted version on 18 Dec 2026 (branch `feature/ambulance-crew`). They are tested on SQLite only and have never run hosted: [docs/HOSTING.md](docs/HOSTING.md) section 11 lists what does not fit a serverless function yet (push, the field apps' WebSocket; the sign-in limits moved to the database on 23 Dec 2026). Run the PostgreSQL suite before the first deploy.

## Windows Application Control on the dev PC (important)

Unsigned compiled binaries are blocked. Before adding any dependency, check it is pure Python / pure JS
or already known to load.
- Never run `pip`; use `& ".\.venv\Scripts\python.exe" -m pip install ...`.
- Blocked: SQLAlchemy's C extension (so storage is stdlib `sqlite3` in `backend/app/db.py`), Rollup's native
  module (overridden with `@rollup/wasm-node` in `dashboard/package.json`; regenerate the lockfile if it returns).
- Known to load: pydantic-core, uvicorn[standard], httptools, watchfiles, websockets, esbuild.
- After installing something new, test it with `python -c "import x"` and say so if it is blocked.

## Architecture rules

- `backend/app/state_machine.py` is the single definition of the case lifecycle. Every app depends on it;
  change it only deliberately, and update `dashboard/src/flow.ts` (a display copy) to match.
- Every change to a case goes through `services._move()` inside `_tx()`, so it is validated and logged as a
  `case_events` row with the actor. Never update `cases.status` directly.
- All SQL lives in `backend/app/db.py` (with its PostgreSQL half `backend/app/pg.py`), `backend/app/services.py` (cases, fleet reads), `backend/app/master.py`
  (master data, rules, user admin), `backend/app/customer.py` (customer-app profile, records, bookings, inbox) and `backend/app/reports.py`. It runs on SQLite (local, tests) and Supabase Postgres (hosted): write portable SQL (`ON CONFLICT`, `CASE` not two-argument `MAX`/`MIN`, `LOWER(x) = LOWER(?)`), and define tables only in `db.py`.
- Customer-app functions that check something and then save it carry `@_atomic` (customer.py): hosted, several instances write at once, so the check must happen inside the transaction.
- Uploaded files go through `backend/app/files.py` (local folder, or a private Supabase bucket). Its calls are async so a slow transfer never holds up the event loop: never call them inside `_tx()`. To delete a file, queue it with `customer._forget_file` in the same transaction; `purge_files` removes it and retries.
  Every admin write goes through `master.py` inside one transaction together with its `config_audit` row.
- Endpoints that change data broadcast over the WebSocket hub (`push_case`, `hub.broadcast`) so every
  dashboard stays live. The dashboard never polls for cases.
- Field apps (and the simulator) use only the public HTTP API; no shortcuts into the database.
- Every endpoint is guarded with `auth.require(<permission>)` (or `current_user`); the role-to-permission table is
  `backend/app/permissions.py`, and per-record rules for device accounts are in `backend/app/auth.py`. A new endpoint
  without a guard fails `test_every_api_route_requires_a_token`; add it to the matrix in `tests/test_permissions.py`.
- The audit actor is always `user.actor` from the login. Never accept an actor from the client, and never log
  passwords or tokens.
- Timestamps are UTC ISO strings with milliseconds (`db.now_iso()`); the UI compares them to keep the newest copy.

## Working conventions

- One feature per branch (`feature/<name>`), merged into `main` when tests pass.
- Backend changes come with tests in `backend/tests/` that go through the HTTP API (see `test_flow.py`).
- Run the backend tests and the dashboard build before saying a change is done.
- This is health data: no real patient data in seeds, tests or logs; seed data stays clearly marked as demo.
- SLA numbers and fleet sizes in `backend/app/config.py` are placeholders until operations confirms them.
