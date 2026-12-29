# Hosting: Supabase + Vercel

How the EMT Central Dashboard runs when hosted. Local development is unchanged (SQLite file, in-process WebSocket and escalation loop;
see README "Run it"). This page is the reference for the hosted set-up; the deployment steps are in section 9.

| Part | Runs on | Region | Notes |
|---|---|---|---|
| Database | Supabase Postgres, project `emt-dashboard` | Mumbai (ap-south-1) | pure-Python driver `pg8000`, through the Supabase connection pooler |
| Live updates | Supabase Realtime Broadcast, private channels | Mumbai | the API publishes; dashboards and apps subscribe with a short-lived token from our own login |
| Escalation schedule | Supabase `pg_cron` + `pg_net` | Mumbai | calls the API every 5 seconds |
| API (FastAPI) | Vercel Python Function, Vercel project 1 (root `backend/`) | `bom1` (Mumbai) | the same `app.main:app`; every endpoint, guard and audit rule unchanged |
| Dashboard (React) | Vercel static site, Vercel project 2 (root `dashboard/`) | Vercel CDN | built with `VITE_*` settings |

Users, passwords and roles stay in our own database. Supabase Auth is not used.

## 1. Environment variables (names only; values are never in git or in a file)

API project (Vercel, **Production** scope only; see "Previews" in section 6):

| Name | Secret | What it is |
|---|---|---|
| `EMT_ENV` | no | `production` (or leave unset: anything but `dev` is production). Production has no demo accounts and no dev reset |
| `EMT_JWT_SECRET` | **yes** | Signs the password-login tokens. 32+ random characters, never reused |
| `DATABASE_URL` | **yes** | Supabase connection string, **transaction pooler, port 6543**, `?sslmode=require`. Carries the database password |
| `SUPABASE_URL` | no | `https://<project ref>.supabase.co` |
| `SUPABASE_SECRET_KEY` | **yes** | Supabase secret key (`sb_secret_...`). Publishes live updates from the server and stores customers' uploaded files. Never in a browser |
| `EMT_SUPABASE_URL` | no | Only when the customer app signs in with a different Supabase project from `SUPABASE_URL` |
| `EMT_FILES_BUCKET` | no | Private bucket for uploaded files (default `emt-files`) |
| `REALTIME_JWT_PRIVATE_JWK` | **yes** | The private ES256 signing key (JWK as JSON) whose public half is registered in Supabase. Signs the Realtime tokens |
| `EMT_ESCALATION_SECRET` | **yes** | Shared secret of `POST /api/internal/escalate`. 32+ random characters |
| `EMT_CORS_ORIGINS` | no | The dashboard's own `https://` address (comma-separated for more than one). The API refuses to start with a wildcard, an `http://` origin or none |
| `EMT_ESCALATION_INTERVAL_SEC` | no | `0`: no in-process loop (a serverless function cannot run one; the cron job does it) |
| `EMT_FIREBASE_PROJECT_ID` | no | Firebase project whose phone sign-ins the rider and ambulance crew apps may use (`POST /api/auth/firebase`), for example `emt-customer-app`. Empty: that sign-in answers 503 |
| `EMT_FCM_CREDENTIALS_JSON` | **yes** | The Firebase service-account key that sends push messages to the field apps, as text: paste the whole JSON file as the value. Use this on Vercel, which has no disk for `EMT_FCM_CREDENTIALS` (a file path, for a server with one). Empty = no push |
| `EMT_FCM_CREDENTIALS` | **yes** | **Path of a file**: the Firebase service-account key that sends push messages to the field apps. See section 11: it needs a server with a disk |
| `EMT_MSG91_AUTH_KEY`, `EMT_MSG91_TEMPLATE_ID` | **yes** (the key) | Only if this server itself sends the riders' sign-in codes by SMS (`/api/auth/otp/*`). Not needed when the apps sign in through Firebase |

Dashboard project (Vercel, build-time; none is a secret):

| Name | What it is |
|---|---|
| `VITE_API_URL` | The API's `https://` address |
| `VITE_SUPABASE_URL` | `https://<project ref>.supabase.co` |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | The publishable key (`sb_publishable_...`). Public by design: the database is closed to it (section 3) |

Supabase side (SQL editor, section 9): the Vault secrets `emt_escalation_secret` (same value as `EMT_ESCALATION_SECRET`) and, while the API is on a
`*.vercel.app` address, `emt_vercel_bypass` (Vercel's protection-bypass secret for automation).

On this PC, set a value for one PowerShell session only, for example `$env:DATABASE_URL = Read-Host "Paste the Supabase connection string"`.

## 2. The database

* The tables are defined once, in SQLite syntax, in `backend/app/db.py`; `backend/app/pg.py` translates them to PostgreSQL (identity ids, `LOWER()` unique
  indexes instead of `COLLATE NOCASE`, a trigger function that keeps chat append-only). `services.py`, `master.py`, `customer.py` and `reports.py` run unchanged on both.
  Write portable SQL there: `ON CONFLICT` instead of `INSERT OR ...`, `CASE` instead of two-argument `MAX`/`MIN`, `LOWER(x) = LOWER(?)` for case-insensitive matches.
* **Connection pooler.** Serverless functions open many short connections, so the API uses the Supabase pooler in *transaction* mode (port 6543). In that mode
  there is no session state and no prepared statements: `pg8000` runs in autocommit mode and the app's own `BEGIN` / `COMMIT` statements delimit each
  transaction, which the pooler keeps on one server connection. The connection string comes from the Supabase dashboard (Connect); the host name cannot be derived.
* **Creating the tables.** `python -m app.manage init-db` (with `DATABASE_URL` set) creates the tables, turns on Row Level Security, and loads the demo master
  data on an empty database. The API also checks a `schema_version` row at start-up and skips the DDL when it is current. It never creates a user.
* **First admin.** With `DATABASE_URL` set: `python -m app.manage create-user --username <name> --role ADMIN` (asks for the password; not echoed).
* **Demo data.** Production gets only the demo master data (areas, hospitals named "(demo)", a fleet), clearly marked; no demo accounts, no patients.
  Replace it through the admin screens when operations confirms the real data.
* **Migrations.** A change to a table bumps `SCHEMA_VERSION` in `db.py` and adds an idempotent step to `migrate()`; the next start applies it under an advisory lock.

* **Uploaded files.** Customers' documents and photos go to a **private** Supabase Storage bucket, never the function's disk: the API refuses to start on Vercel without
  `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. Run `python -m app.manage check-files` once: it creates the bucket, refuses a public one and tries a made-up file. Database backups do not include the bucket.
  **Vercel limits a request body to about 4.5 MB**, while the API accepts records up to 10 MB: on Vercel, larger uploads fail until uploads go straight to storage.
* **Customer app chores.** Asking for a rating, sending new inbox entries and deleting removed files run in `customer_chores()`, on the escalation schedule (section 5).

## 3. Nothing is readable with the public key

Every table has Row Level Security **on**, **no policies**, and all privileges revoked from the `anon` and `authenticated` API roles (and from future tables:
`ALTER DEFAULT PRIVILEGES`). The API's own connection is the table owner, which bypasses RLS. Check it any time:

* `python -m app.manage check-database` (inside the database: RLS on, no policy, no privilege for the API roles, per table);
* `python -m tools.check_public_access` (from outside: the publishable key tries to read and write every table through the project's data API; every answer must be 401/403/404).

## 4. Live updates (Supabase Realtime)

A serverless function cannot hold WebSockets, so the API **publishes** every change to private Realtime channels and each dashboard / app **subscribes** to the
channels its own token allows. The in-process hub's per-audience filtering is done by the publisher (`realtime.plan()`), and a test runs the hub and the plan on the same
messages to prove they agree:

| Channel | Who | Receives |
|---|---|---|
| `emt:staff:<ROLE>` | staff of that role | the message types the role may read; a clinical copy or a masked copy per role |
| `emt:responder:<id>` | one responder device | its case (full), only while it is on it, and that case's chat |
| `emt:hospital:<id>` | one hospital device | the chat of cases it is the destination of |
| `emt:install:<actor>` | one customer install | its own cases, customer fields only, and its inbox entries |

* **Token.** After a normal login the client calls `GET /api/realtime/token`. The API signs a token with our own ES256 key (`aud` and `role` `authenticated`, `exp` 5 minutes,
  a `topics` claim listing the client's channels). Supabase verifies it with the public half, registered under Settings > JWT Keys. The Realtime policy (`supabase/01_realtime_policies.sql`)
  lets a client join a channel only if it is in `topics`. There is no insert policy: clients cannot publish.
* **Refresh.** The dashboard asks for a new token at 80% of its life and sends it on each channel as an `access_token` event.
* **Revocation delay.** A blocked install, a deactivated user or a changed role gets no new token, but a channel already joined stays open until its current token expires:
  **at most 5 minutes.** The REST API refuses them at once (every call re-reads the user); only the live feed lags. (The local in-process hub drops a blocked install immediately.)
* **Public access.** Realtime Settings > "Allow public access" is off, so the publishable key alone cannot join any channel.
* **Brand-new project.** The first join on a project that has never carried a Broadcast message can fail with `MissingPartition` for a short while; the dashboard retries with
  back-off, so it heals itself. Open the dashboard once after set-up.
* **Failure.** If Supabase is unreachable the API still saves and answers; the publish is retried twice and logged without content. Dashboards reload everything when they reconnect.

## 5. Escalation (accept timeouts, alerts, reassignment)

`POST /api/internal/escalate` runs one pass. It opens only with the `X-Escalation-Secret` header (a user token never works; with no secret configured it is closed for everyone).
Supabase `pg_cron` calls it through `pg_net` every 5 seconds (`supabase/02_escalation_cron.sql`; the secrets live in Vault and are not in the job text).
A pass holds a PostgreSQL advisory try-lock (`pg_try_advisory_xact_lock`) on its own dedicated connection, in a transaction that is never committed until the pass ends, so it is safe behind the
transaction pooler and a crashed run can never keep it: a second overlapping call answers `{"skipped": true}` at once. The pass itself works in short transactions, one per timed-out case. Before
each unit of work it checks that the lock connection is still the one that took the lock (`exclusive.check()`); if the server cut it, the pass stops without writing anything more and a later
pass can take the lock. The pass has a deadline (`PG_PASS_DEADLINE_SEC`, 90 s) below the lock connection's idle limit (`PG_PASS_LOCK_IDLE_SEC`, 120 s). A pass is idempotent (an alert is unique per type, case and stage; a timed-out assignment leaves the
assigned state once), so a late or doubled call never raises an alert twice or reassigns a case twice. Locally the loop still runs inside the API.

### Time limits and concurrent writers

All of these are placeholders in `backend/app/config.py` (like the SLA numbers), overridable with `EMT_`-prefixed variables, and checked at start-up (`validate_db_limits`): the server refuses to start
if they contradict each other. Order: lock wait (10 s) < statement limit (15 s) < socket timeout (30 s); idle-in-transaction limit (20 s) > lock wait; request deadline (25 s) >= statement limit; pass
deadline (90 s) < pass lock idle (120 s); dev reset 180 s.

* Every write transaction takes one advisory write lock (`WRITE_LOCK`), together with per-transaction `lock_timeout`, `statement_timeout` and `idle_in_transaction_session_timeout` (`SET LOCAL`, so it
  works behind the pooler). A writer that waits too long gets **409 "busy, try again"** and nothing is saved; a writer that goes quiet inside a transaction is cut off by the server and frees the lock.
* Each HTTP request has a deadline. When it passes, the transaction is rolled back and the answer is **503 "busy; try again"** with `Retry-After`. Only `POST /api/dev/reset` (development only) has its own longer deadline. On a year of data (6,000 cases) each report
  took 0.6 to 1.7 s and the audit feed about 1.3 s in three runs on their own. One earlier run, made while other test runs were going, got a 503 on a report
  whose cause was not captured; watch the `request failed` log lines after deployment.
* **A connection lost while committing** leaves the outcome unknown. The reply is 503 with `"outcome_unknown": true` and the text that the change may or may not have been recorded; the case screen reloads the case and shows "this may or may not have been saved" without offering a blind retry (other dialogs show the server's text only: open item). Repeating is safe: the state machine refuses a second assignment (409), and a unique index allows one open assignment per responder.
* **Finding out why a request failed.** Every 503, and every 409 "busy", writes one `request failed` line (logger `emt.api`, visible in the Vercel logs): `reason`
  (`request_deadline`, `request_deadline_waiting_on_network`, `statement_timeout`, `commit_outcome_unknown`, `lock_wait`, `realtime_not_configured`, `other`), method, route
  template, elapsed time, time spent connecting and in SQL, and the slowest statement's verb and table. It never contains ids, query strings, headers, bodies or patient data.
* Wrong registration keys are counted from the shared `auth_events` log (index `ix_auth_events_ip_at`), so every instance applies one limit. Behind Vercel the client address is the
  `x-vercel-forwarded-for` header, which Vercel sets itself; it is trusted only when `VERCEL` is set, and ignored everywhere else.

## 6. Production settings

* `EMT_ENV` is not `dev`: no demo accounts, no `/api/dev/*`, no auto-generated JWT secret (`EMT_JWT_SECRET` is required).
* CORS is limited to `EMT_CORS_ORIGINS` (https only); responses carry `Strict-Transport-Security` and `X-Content-Type-Options`; Vercel serves HTTPS only.
* No secret is in git. The Supabase secret key never reaches a browser: only the publishable key is in the dashboard build.
* Previews: Vercel preview deployments do not receive production variables (set every secret for Production only). A preview of the API therefore refuses to start
  (no `DATABASE_URL`), and a preview of the dashboard shows the screens without data. This is deliberate: a preview can never touch the production database.

## 7. Tests

* `cd backend; ..\.venv\Scripts\python.exe -m pytest -q tests` runs everything on SQLite (Python 3.11 and 3.12).
* The same suite on PostgreSQL: set `EMT_TEST_DATABASE_URL` to a **session-mode** connection string (pooler port 5432) and `EMT_ALLOW_TEST_ON_THIS_DB=yes`. It works in a throwaway schema
  `emt_test_<random>` (created first, dropped last) and never touches the application's tables. **The suite refuses to start without `EMT_ALLOW_TEST_ON_THIS_DB=yes`; never set it once
  the system holds real data.**
* `python -m tools.verify_hosting` checks the live Realtime set-up (joins, refusals, publishing) against the real project.

## 8. Costs (confirm on the day of the first deploy)

| | Free | Paid |
|---|---|---|
| Supabase | $0; project pauses after 1 week of inactivity; no backups; 60 database connections; 200 Realtime connections, 100 messages/s, 2M messages/month | Pro from $25/month (a Micro database is covered by the $10 credit); no pausing; 7-day backups; 5M messages, then $2.50 per 1M; 500 peak connections, then $10 per 1,000 |
| Vercel | $0 on Hobby: non-commercial use, one region, cannot deploy a private repository owned by a GitHub organisation | Pro $20 per seat per month |

The 5-second cron job is about 518,000 function invocations a month.

**Database egress.** Supabase bills what the database sends out, and the API on Vercel is outside it, so every row a pass reads counts.
A pass therefore asks first whether any case is open or any alert unresolved (`services.anything_to_watch`, one row of two numbers) and
reads nothing else when there is neither; the coverage check reads a few numbers per area that is below its minimum, and the chores
read one column. Before this (December 2026) every pass read all open cases twice, all vehicles, all areas with their boundaries and all
open alerts, which came to 400-580 MB a day on an idle test system (17,280 passes). `tests/test_idle_pass.py` keeps the idle pass
small. While a case is open it reads a few columns of the open cases, the open alerts and the ids of the free vehicles (about 6 KB a pass with one case, 95 MB a day; it was 21 KB, 360 MB, until 29 Dec 2026), so close test requests and their alerts. If egress climbs again, look at what runs on this schedule first.

## 9. Deployment steps (done by the owner in the Supabase and Vercel dashboards)

The first production deploy waits for the owner's go. Order:

1. **Supabase, clean up.** SQL editor: run `supabase/03_remove_spike_leftovers.sql`; its three check queries return no rows.
2. **Supabase, signing key.** Generate a fresh production key (the spike key is retired): the PowerShell lines are in the hosting report. Import it under Settings > JWT Keys as the
   current key; revoke the spike key. Keep the private key only in the Vercel variable `REALTIME_JWT_PRIVATE_JWK`.
3. **Supabase, Realtime.** Settings: "Allow public access" off. SQL editor: run `supabase/01_realtime_policies.sql`.
4. **Database.** On this PC: `$env:DATABASE_URL = Read-Host "..."` (transaction pooler string), then from `backend/`: `python -m app.manage init-db`, `python -m app.manage check-database`,
   `python -m app.manage create-user --username <name> --role ADMIN`.
5. **Vercel, API project.** New project from the GitHub repository `Prisim-Enterprise/emt-dashboard`, Root Directory `backend`, Framework "FastAPI/Python" (detected), Function Region `bom1` (also in
   `backend/vercel.json`). Add the API variables of section 1 for **Production** only. Production branch `main`.
6. **Vercel, dashboard project.** Second project from the same repository, Root Directory `dashboard`, framework Vite, the three `VITE_*` variables for Production.
7. **Domains.** Add the custom domains to both projects (DNS records are in the hosting report). Until a domain exists the API is on its `*.vercel.app` address, which Vercel protects with
   login: create a "Protection Bypass for Automation" secret in the API project and store it in Supabase Vault as `emt_vercel_bypass`. Set `EMT_CORS_ORIGINS` to the dashboard's address.
8. **Supabase, schedule.** Store the Vault secrets, replace `<API-ADDRESS>`, and run `supabase/02_escalation_cron.sql`.
9. **Upgrade** Supabase to Pro and Vercel to Pro before real use.
10. **Verify** with the checklist in the hosting report (sign in, live update in a second browser, a cron-driven accept timeout, no errors in the Vercel and Supabase logs), then
    `python -m tools.check_public_access` and `python -m tools.verify_hosting`.

## 10. Known items to watch after deployment

* **First Realtime join.** In the final pre-deploy check (`python -m tools.verify_hosting`, 16 December 2026) the first run failed one check: the ADMIN staff channel, the
  first join of the run, got no confirmation (the tool does not record the reason; most likely a slow first connection, not proven). Two re-runs without any change passed
  24 of 24. After deployment, watch whether a dashboard's first connection of the day misses live updates; the dashboard reconnects, but note any delay.
* **Two 503s under load, unexplained.** During test runs that loaded the database heavily, one report request and one case merge each got a 503 whose cause was not captured;
  neither reproduced when run alone. Every 503 now writes a `request failed` line with its reason and its connect and SQL times (section 5): check the Vercel logs for them.
* **"May or may not have been saved".** The case screen reloads the case after a lost COMMIT; the close-case, new-call and chat dialogs show the server's message but do not reload.
* **SOS alert timing.** An SOS runs an escalation pass at once; if the scheduled pass holds the lock at that moment, it is skipped and the alert can be up to 5 s later.

## 11. Riders, ambulance crew and the field apps (merged 18 and 21 December 2026; not yet run hosted)

The rider and ambulance work (riders and crew, phone sign-in, shifts and the vehicle check, the ambulance board, push messages, responder SOS, `POST /api/auth/firebase`)
was written against SQLite and an always-running API, and was merged with the hosted version on 18 December 2026. Its tables are part of the one schema in `db.py`
(`SCHEMA_VERSION` 5), its SQL uses `ON CONFLICT`, and an SOS reaches the vehicle's own Realtime channel. **It has been tested on SQLite only: the suite has not been run on
PostgreSQL since the merge, and nothing of it has run on Vercel.** Run section 7's PostgreSQL suite before the first deploy.

Added on 21 December 2026 (`SCHEMA_VERSION` 11): attendance with a photo and position (`attendance.py`; photos go through `files.py` into the private
bucket, under `attendance/`), person details (ID proof, driving licence), weekly pay and bonus (`pay.py`), and a vehicle's mission history
(`GET /api/responders/{id}/assignments`). The first start after the deploy creates the new tables and columns (`migrate()`).

What works the same hosted: sign-in, shifts, the vehicle check, SOS, the admin screens, and every rule and audit entry (they are ordinary requests).

What does **not** fit a serverless function as it is, and needs either an always-running server for the API or more work:

* **Push messages** (`push.py`) work on a function since 21 December 2026: the key can be given as text (`EMT_FCM_CREDENTIALS_JSON`), a function
  sends the message before it answers (`config.SERVERLESS`, set by Vercel's `VERCEL` variable), and "already told this vehicle" is written on the
  assignment (`responder_assignments.pushed_at`), so several instances never send twice. Sending adds the time of one call to Google to the request
  that offers the case. **Not yet seen on a real phone from Vercel.**
* **Sign-in limits** are counted in the shared sign-in log (`auth_events`) since 23 December 2026, so every instance keeps one limit: codes per number
  (the number is stored only as a keyed hash, `code:<hash>`) and per address, wrong codes per address, and refused Firebase sign-ins per address. The
  code itself (5 tries, 5 minutes) is in the database. Firebase applies its own SMS limits.
* **Signing out** (`POST /api/auth/logout`) ends the token on every instance at once (`revoked_tokens`, checked in the same query that reads the user),
  and an admin's password reset ends the account's older password sessions (`users.token_version`). A server with `EMT_ENV=dev` refuses to start on Vercel.
* **The SMS with a sign-in code** (`/api/auth/otp/request` with MSG91) is sent before the answer on a function, for the same reason. The answer for a
  registered number then takes longer than for an unknown one; the limits per number and per address still apply. Not used when the apps sign in through Firebase.
* **The field apps' live feed.** The ambulance crew app connects to the API's own WebSocket (`/ws`) and also reads the server every 5 seconds. A function has no WebSocket,
  so the app would rely on the 5-second reads alone until it learns to use the Realtime channels (`GET /api/realtime/token`).
* **Ending a moved or deactivated rider's feed at once** (`hub.drop_rider`) acts on the local hub only; hosted, the channel closes when its token expires (at most 5 minutes), as in section 4.
  Every request is refused at once either way.
* **Google's signing keys** for Firebase sign-in are cached in memory for an hour; a cold function fetches them again (one extra request to Google).
