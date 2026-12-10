# EMT Central Dashboard

Central command dashboard for Bengaluru emergency medical operations. Backend API in `backend/` (FastAPI),
dispatch UI in `dashboard/` (React + TypeScript + Leaflet), `simulator/` stands in for the user, bike,
ambulance and hospital apps. What to build next: [docs/ROADMAP.md](docs/ROADMAP.md).

## Commands (PowerShell, from the repo root)

- API: `& ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir backend --reload --port 8000`
- Dashboard: `npm --prefix dashboard run dev` → http://localhost:5173
- Simulator: `& ".\.venv\Scripts\python.exe" simulator\simulate.py --speed 3` (add `--auto-dispatch` for a hands-off demo)
- Backend tests: `cd backend; ..\.venv\Scripts\python.exe -m pytest -q tests`
- Dashboard type check + build: `npm --prefix dashboard run build`
- Reset dev DB: `Invoke-WebRequest -Method Post http://127.0.0.1:8000/api/dev/reset`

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
- All SQL lives in `backend/app/db.py` and `backend/app/services.py`, so the later move to PostgreSQL + PostGIS
  replaces one layer, not the API.
- Endpoints that change data broadcast over the WebSocket hub (`push_case`, `hub.broadcast`) so every
  dashboard stays live. The dashboard never polls for cases.
- Field apps (and the simulator) use only the public HTTP API; no shortcuts into the database.
- Timestamps are UTC ISO strings with milliseconds (`db.now_iso()`); the UI compares them to keep the newest copy.

## Working conventions

- One feature per branch (`feature/<name>`), merged into `main` when tests pass.
- Backend changes come with tests in `backend/tests/` that go through the HTTP API (see `test_flow.py`).
- Run the backend tests and the dashboard build before saying a change is done.
- This is health data: no real patient data in seeds, tests or logs; seed data stays clearly marked as demo.
- SLA numbers and fleet sizes in `backend/app/config.py` are placeholders until operations confirms them.
