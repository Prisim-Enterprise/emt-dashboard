# EMT Central Dashboard

The command-and-control hub for Bengaluru emergency operations. Every other app (User SOS app,
Bike Responder app, Ambulance app, Hospital portal) talks to the same backend API; this
dashboard is where dispatchers see and act on all of it live.

```
 User app (SOS) â”€â”
 Bike app â”€â”€â”€â”€â”€â”€â”€â”¤                       â”Œâ”€â”€ Dispatch dashboard (dashboard/)
 Ambulance app â”€â”€â”¼â”€â”€â–º  backend/ (API) â—„â”€â”€â”¤
 Hospital portal â”˜   FastAPI + SQLite    â””â”€â”€ simulator/ (stands in for the field apps today)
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
NEW â†’ TRIAGED â†’ BIKE_ASSIGNED â†’ BIKE_EN_ROUTE â†’ BIKE_ON_SCENE â”€â”¬â†’ CLOSED_NO_TRANSPORT
                     â”‚  â†‘ declined                               â””â†’ AMBULANCE_REQUESTED
                     â””â†’ (critical) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â†’ AMBULANCE_REQUESTED
AMBULANCE_REQUESTED â†’ AMBULANCE_ASSIGNED â†’ AMBULANCE_EN_ROUTE â†’ PATIENT_PICKED_UP
                         â†‘ declined
â†’ AT_HOSPITAL â†’ HANDED_OVER â†’ CLOSED            (CANCELLED / DUPLICATE from early states)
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
| `dr.rao` | DOCTOR (decides bike or ambulance on new cases, gives guidance) |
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
| `EMT_DB_PATH` | `backend/emt.db` | SQLite file (used when `DATABASE_URL` is not set). |
| `DATABASE_URL` | none | PostgreSQL address, with its password: on the server only. See [docs/HOSTING.md](docs/HOSTING.md). |
| `EMT_SUPABASE_URL` | `SUPABASE_URL` | The Supabase project the customer app signs in with by phone OTP. Set it when that is a different project from the one hosting the database. Sign-in is off when neither is set. |
| `SUPABASE_SECRET_KEY` | none | The Supabase project's secret key (`sb_secret_...`). When set (with `SUPABASE_URL`), uploaded files go to a **private** Supabase Storage bucket instead of `EMT_UPLOAD_DIR`. It can read everything in the project: set it on the server only. Run `python -m app.manage check-files` once: it creates the bucket, refuses a public one and tries a made-up file. |
| `EMT_FILES_BUCKET` | `emt-files` | The bucket's name. Supabase's database backups do not include these files: back the bucket up separately. |
| `EMT_MSG91_AUTH_KEY`, `EMT_MSG91_TEMPLATE_ID` | none | MSG91 account and DLT-approved template for riders' sign-in codes. Without them phone sign-in is off (in dev the API shows the code instead). |
| `EMT_MSG91_CODE_VARIABLE` | `otp` | Name of the code's variable in that template. |
| `EMT_FIREBASE_PROJECT_ID` | none | Firebase project whose phone sign-ins are accepted at `POST /api/auth/firebase` (rider and crew apps), for example `emt-customer-app`. Not a secret: tokens are checked against Google's public keys. Without it that sign-in answers `503`. |
| `EMT_FCM_CREDENTIALS` | none | Path of the Firebase service-account file, for push messages to the rider app. Without it no push is sent. A secret: keep it outside the repo. |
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
Later users are created in the dashboard (Admin, Users) or the same way.

## Dashboard login and what each role sees

The dashboard shows a login screen first. The token is kept in memory and `sessionStorage` (cleared when the tab
closes; never `localStorage`), sent as `Authorization: Bearer`, and any 401 or the 12-hour expiry returns you to the
login screen with a message. Field-app accounts are refused ("This account is for the field app"). What is shown comes
only from the permission list in `GET /api/me`; the server still enforces every rule, and shows its message if it says no.

| Role | Sees | Can do |
|---|---|---|
| ADMIN, DISPATCH | Everything | New call, triage, assign bike/ambulance, hospital, handover, close, manual override |
| OPERATIONS | Everything | Only change hospital, confirm handover, close case |
| DOCTOR | Case queue (critical first, cases without guidance highlighted), case markers, case details with patient, vitals and guidance | Post medical guidance, post treatment updates after handover; cannot dispatch, assign, merge, close or change master data |
| AUDITOR | Everything except clinical data: patient name and phone masked, no patient details, vitals, guidance, treatment or notes | Nothing (read only) |

## Master data, rules and user administration (backend)

All writes are **ADMIN only** and every one is stored in `config_audit` (who, when, entity, before and after as
JSON; never passwords or hashes). Nothing is hard-deleted: master data is **deactivated**
(`POST .../{id}/deactivate`, `.../activate`). Deactivated hospitals and responders are left out of candidates and
automatic assignment and cannot be picked by hand, but old cases keep showing them. Every change is announced to
open dashboards as a WebSocket message `{"type": "config", "entity": ..., "action": ..., "id": ...}` so they can
re-fetch hospitals, responders and areas. Lists hide inactive rows unless `?include_inactive=true` (needs `master.view`).

Data model (new and changed tables, see [backend/app/db.py](backend/app/db.py)):

| Table | Key fields |
|---|---|
| `divisions` | `name` (unique), `active` |
| `areas` | `name`, `division_id`, `lat`, `lng`, `active` (was a `division` text column; migrated) |
| `wards` | `area_id`, `name`, `number` (unique), `boundary` (GeoJSON Polygon / MultiPolygon, `[lng, lat]`, optional), `active` |
| `specialties`, `hospital_specialties` | proper tables instead of the old comma text; the API still returns `specialties` as a comma string plus `specialty_list` |
| `hospitals` | + `phone` (emergency contact), `partner`, `active`; `beds_available` |
| `doctors` | `name`, `hospital_id`, `specialty_id`, `phone`, `active` |
| `ambulance_partners` | `name`, `contact`, `active` |
| `responders` | + `registration_no` (unique), `ambulance_level` (BLS/ALS), `operator` (OWN/PARTNER), `partner_id`, `active` |
| `cases` | + `ward_id` (ward by polygon containment when wards have boundaries, otherwise nearest area centre) |
| `sla_rules` | per priority: `assign_min`, `on_scene_min` (seeded from `config.py`) |
| `settings` | `accept_timeout_sec`, `min_bikes_per_area`, `auto_reassign` (1 = on) |
| `alert_settings` | per alert type (`NEW_CRITICAL_SOS`, `ACCEPT_TIMEOUT`, `NO_RESPONDER_AVAILABLE`, `SLA_ASSIGN_BREACH`, `SLA_ON_SCENE_BREACH`): `enabled`, `roles`, `escalate_after_minutes`, `escalate_to_roles`. The old `SLA_BREACH` row is split into the two SLA types on upgrade |
| `alerts` | `alert_type`, `case_id`, `stage`, `severity`, `message`, `roles` (who may see it now), `created_at`, `acknowledged_by/at`, `resolved_at`, `escalation_level`. Unique per (type, case, stage) |
| `case_tried_responders` | responders that were offered a case and are not to be offered it again, with `reason`: `DECLINED` (the responder moved it back), `TIMED_OUT` (accept timeout) or `NO_ANSWER` (the dispatcher's "no answer: reassign", or any other move back from an assigned state). Automatic assignment skips them; candidate lists show `already_tried` and `tried_reason` |
| `users` | + `must_change_password`, `password_changed_at` |
| `config_audit` | `at`, `actor`, `entity`, `entity_id`, `action`, `before`, `after` |

An existing database is upgraded in place at start-up (idempotent, in one transaction): `areas.division` becomes
`divisions` rows, `hospitals.specialties` becomes specialty rows, new columns get defaults, rules are seeded. No data is lost.

| Who | Call | Purpose |
|---|---|---|
| Admin, dispatch, operations, auditor (`master.view`) | `GET /api/divisions`, `/api/wards?area_id=`, `/api/specialties`, `/api/doctors?hospital_id=`, `/api/partners` | Master data lists |
| same | `GET /api/rules`, `GET /api/alert-settings` | SLA per priority and dispatch settings; alert settings |
| same | `GET /api/areas`, `/api/hospitals`, `/api/responders` with `?include_inactive=true` | Include deactivated records |
| Admin (`master.manage`) | `POST /api/admin/{divisions,areas,wards,specialties,hospitals,doctors,partners,responders}`, `PATCH .../{id}`, `POST .../{id}/deactivate`, `POST .../{id}/activate` | Create, edit, deactivate. Responses carry `warnings` (for example an area dropping below the minimum bikes: warned, never blocked). A BUSY responder cannot be deactivated (409) |
| Admin (`rules.manage`) | `PUT /api/admin/rules/sla/{CRITICAL\|HIGH\|NORMAL}`, `PUT /api/admin/rules/dispatch`, `PUT /api/admin/alert-settings/{type}` | Edit rules and alert settings |
| Admin (`users.manage`) | `GET /api/admin/users`, `POST /api/admin/users`, `PATCH /api/admin/users/{id}`, `POST .../{id}/deactivate`, `.../activate`, `.../reset-password` | User management. Create and reset give a temporary password (shown once) and set `must_change_password` (not for a vehicle login: see the next row). An admin cannot deactivate themselves or the last active admin |
| Admin (`users.manage`) | `POST /api/admin/responders/{id}/login` | The app login of a bike or ambulance: username = its code, a generated password shown once. One per vehicle; the vehicle must be active. Apps cannot sign up, so this (Admin > Fleet > Create login) is how every bike and ambulance app gets its login. It is not forced to change, because the dashboard team hands it to the crew and the ambulance app cannot change it |
| Admin, auditor (`config.audit_view`) | `GET /api/admin/audit?entity=&entity_id=&actor=&since=&until=&limit=` | The change log |
| Any signed-in account | `POST /api/me/password` `{current_password, new_password}` | Change your own password (12+ characters; wrong current passwords count towards the lockout) |

**Forced password change.** After a reset (or when an admin creates an account) login returns
`must_change_password: true`. Until `POST /api/me/password` succeeds, every other endpoint answers 403
"You must change your temporary password" (header `X-Must-Change-Password: 1`) and the WebSocket is refused with 4403.
The dashboard has no change-password screen yet, so such an account is told to use the API for now.

SLA targets, coverage gaps and the stats all read these rules, using each case's own priority:
`case.sla.assign_target_min` / `on_scene_target_min` are those of its priority, and `stats.sla_targets` is a map per priority.

## Dashboard: Admin and Audit log views

The top bar shows only the views the signed-in role may open (`#/ops`, `#/admin/<page>`, `#/reports/<report>`, `#/audit`; a reload keeps the view).
- **Admin** (ADMIN): Hierarchy (divisions, areas, wards with a pasted or uploaded GeoJSON boundary and a map preview), Hospitals and doctors (location picked on a map, specialties), Fleet (bikes, ambulances, partners), Rules and alerts (SLA per priority, accept timeout, minimum bikes, alert recipients), Users (create, change role, deactivate, reset password; a temporary password is shown once). Fleet also has an "App login" column: **Create login** makes a vehicle's app login and shows its password once. Nothing is deleted; lists have "Show inactive". Server validation errors appear next to the field and `warnings` are shown after saving.
- **Reports** and **Audit log**: see "Reports and the audit log" below.
- **Operations** refreshes hospitals, vehicles and areas when an admin saves (WebSocket `config` message); "Ward boundaries" is an optional map layer.
- **Passwords:** a temporary password forces a change screen before anything else; everyone has "Change password" in the user menu.

## Escalations and alerts

A background loop (`backend/app/escalation.py`, started in the app lifespan, every 5 s; `EMT_ESCALATION_INTERVAL_SEC`, 0 turns it off)
does four things on every pass, as the actor `system:escalation`:

1. **Accept timeout.** A case in `BIKE_ASSIGNED` / `AMBULANCE_ASSIGNED` for longer than the accept timeout (Rules page, default 60 s)
   goes back to `TRIAGED` / `AMBULANCE_REQUESTED` through `services._move`, the responder is released and remembered as *tried* for that case.
   If **auto reassign** is on (default), the next nearest available responder that has not been tried is assigned. Manual candidate lists
   mark tried responders (`already_tried`); an assignment with no `responder_id` never picks one.
2. **Alerts** (only for types enabled in the alert settings, sent to their configured roles, one per type, case and stage):
   `NEW_CRITICAL_SOS` (critical case still waiting for a dispatcher), `AMBULANCE_NEEDED` (the bike on scene asked for an ambulance; also sounds the alarm), `ACCEPT_TIMEOUT`, `NO_RESPONDER_AVAILABLE` (nobody untried is free for a waiting
   case), `SLA_ASSIGN_BREACH`, `SLA_ON_SCENE_BREACH`.
3. **Auto-resolve** when the condition clears (critical case assigned, responder accepted, a responder is free again, the SLA step reached, the case closed).
4. **Escalation.** An alert not acknowledged within `escalate_after_minutes` gets `escalate_to_roles` added and its `escalation_level` raised to 1 (once).

| Who | Endpoint | What |
|---|---|---|
| Staff with `alerts.view` | `GET /api/alerts` | Open alerts addressed to your role |
| Staff with `alerts.view` | `GET /api/cases/{id}/alerts` | Every alert of a case, resolved ones too |
| Dispatch, operations, admin (`alerts.ack`), only if your role is a recipient | `POST /api/alerts/{id}/acknowledge` | Acknowledge (idempotent; the actor is your login) |
| Admin, dispatch (`cases.assign`) | `POST /api/cases/{id}/reassign` | "No answer: reassign": record the assigned responder as `NO_ANSWER`, release them, offer the case to the next nearest untried one |
| Admin, dev only | `POST /api/dev/escalation/run` `{"advance_sec": 90}` | Run one pass now with the clock moved forward (tests and demos) |

The WebSocket message `{"type": "alert", "event": "created|updated|resolved", "alert": {...}}` is sent only to clients whose role is a recipient.

Tests never sleep: the pass takes an injectable clock (`run_once(now)`, or `advance_sec` over HTTP), and everything it writes is stamped with that clock.

**Production needs a single-worker lock.** The loop runs inside the API process. With more than one worker or instance every copy would run it
(duplicate reassignments are prevented by the database, but they would still race). Before scaling out, run it in one process only,
for example behind a PostgreSQL advisory lock or as its own worker.

The dashboard shows a bell with the unread count and a panel (most severe, newest first; acknowledge, open the case), a toast for critical alerts and
escalations, an alarm sound for a new critical SOS (with a mute toggle; browsers allow sound only after your first click on the page), an alert badge on case cards,
and the alert history inside the case timeline. The simulator's `--ignore-rate 0.3` makes responders sometimes never answer, to exercise the timeout.

## Duplicate SOS detection

When a case is created, `services._detect_duplicates` looks for other **open** cases created within `duplicate_window_min` (default 10) and
`duplicate_radius_m` (default 200 m), both dispatch rules on the Rules page. Each hit is stored in `case_duplicate_links`
(`case_id` = the newer case, `other_case_id`, `distance_m`, `minutes_apart`, `status` SUGGESTED / DISMISSED / MERGED, `resolved_by/at`) and the newer case
raises a `POSSIBLE_DUPLICATE` alert (default recipients Dispatch; configurable like the others). The alert resolves when every suggestion is settled.
Cases also gain `duplicate_of`; `case_events` gain `kind` (`ADDITIONAL_CALLER`, `MERGED_INTO`, `NOT_DUPLICATE`) and `ref_case_id`.

| Who | Endpoint | What |
|---|---|---|
| Dispatch, Admin (`cases.create_call`) | `GET /api/cases/nearby?lat&lng` | Open cases near a point, for the phone dialog |
| Dispatch, Admin (`cases.merge`) | `POST /api/cases/{id}/merge` `{into_case_id, raise_priority}` | Moves the case to DUPLICATE through the state machine, releases its responder, adds an "Additional caller" event to the primary. The primary's priority is never lowered; with a higher duplicate the reply has `priority_offer`, and `raise_priority: true` applies it. Refused once a responder has reached the patient |
| Dispatch, Admin | `POST /api/cases/{id}/duplicates/{other_id}/dismiss` | "Not a duplicate", recorded with who and when |
| Dispatch, Admin | `POST /api/cases/{id}/callers` `{caller_name, caller_phone, description}` | Adds a caller to an existing case without creating one |

Dashboard: a "Possible duplicate" badge on the case card, a side-by-side comparison with **Merge** / **Not a duplicate** in the case detail, links between
the two cases in both timelines (closed and merged cases open by link), and a "Same incident?" step in the New call dialog.
The simulator's `--dup-rate 1` reports every SOS a second time from about 30 m away, a minute later.

## Hospital coordination, treatment and closure

* **Pre-alert** (`hospital_prealerts`): choosing a destination (`assign-ambulance` or `assign-hospital`) sends a pre-alert (SENT). The hospital device answers its own
  hospital's pre-alert only: `POST /api/cases/{id}/prealert/accept` or `/decline {reason: NO_BEDS | NO_SPECIALIST | OTHER, note}`. Changing hospital cancels the
  old one and sends a new one; cancelling or merging the case cancels it. A decline clears the destination, raises **HOSPITAL_DECLINED** and the case carries
  `hospital_suggestion` (the next best hospital). A pre-alert unanswered for `hospital_response_timeout_min` raises **HOSPITAL_NO_RESPONSE**. The pre-alert shows priority,
  needed specialty, the responder's assessment note, ambulance code and ETA, read from the case.
* **Ranking** `GET /api/cases/{id}/hospital-options` (Dispatch, Operations): free beds, then needed-specialty match, then ETA; hospitals that declined go last; with no
  specialty match it says so and falls back to the nearest with beds. The auto-choice at ambulance assignment uses the same ranking.
* **Beds**: `POST /api/hospitals/{id}/beds` (hospital device, own hospital). `hospitals.beds_updated_at` is stamped there and on admin edits; counts older than the rule
  `bed_stale_min` are `beds_stale` (dashboard: dashed marker, "stale" in the tooltip and picker).
* **Clinical**: `POST /api/cases/{id}/clinical {needed_specialty_id, assessment_note}` (Dispatch, or the bike/ambulance on its own case).
* **Treatment**: `POST /api/cases/{id}/treatment {status: UNDER_TREATMENT | ADMITTED | ICU | REFERRED | DISCHARGED, text}`, only from the destination hospital and
  only after handover; shown in the case timeline.
* **Closing**: `POST /transition` to `CLOSED` needs `outcome` (TREATED_ON_SCENE, TRANSPORTED_ADMITTED, TRANSPORTED_DISCHARGED, REFERRED, REFUSED_CARE, DECEASED, OTHER with
  `outcome_note`); `CLOSED_NO_TRANSPORT` defaults to TREATED_ON_SCENE. **Feedback**: `POST /api/cases/{id}/feedback {rating 1-5, comment}` from Dispatch, or from the user app for a
  case it raised (it gets only an acknowledgement back). Both store who and when.
* **Health data** (assessment notes, treatment updates, outcome and feedback text) travels only inside case records, which go to roles that can view cases. Alert
  messages carry codes, hospital names and the decline reason label only; device accounts cannot open the live feed; nothing is written to logs (tested).

The simulator: `--hospital-decline-rate 0.5` makes hospitals decline half the pre-alerts; hospitals also update beds and post treatment updates, bikes name a needed
specialty, and the auto-dispatcher closes with an outcome and sometimes records feedback.

## Doctor decides first

A new case (from the app or a phone call logged by dispatch) goes to the Doctor first. The doctor calls the caller, then sets the
priority and chooses **bike** or **ambulance**: `POST /api/cases/{id}/doctor-decision {vehicle, priority, note?}` (permission
`cases.decide`: Doctor, Admin). Dispatch then assigns exactly that vehicle; the other one is refused. The decision can be changed
until a vehicle is assigned. The note is clinical data and is not written to the timeline.

* While the case waits, the Doctor gets the alert `DOCTOR_DECISION_NEEDED` and dispatch cannot set the priority.
* If no doctor decides within `doctor_decision_timeout_sec` (default 60, Admin > Rules; 0 switches the doctor step off), the case is
  forwarded to dispatch: the timeline records it, dispatch gets `DOCTOR_NO_RESPONSE` and decides as before. A late decision from the
  doctor still applies until a vehicle is assigned.
* The 60 seconds is a placeholder until operations confirms it.

## Patient record, vitals and doctor guidance

* **Patient details** (columns `patient_*` on `cases`; all optional, an unknown patient is normal): name, age (0 to 120, `patient_age_approx` when estimated), sex (M, F, OTHER),
  known conditions, allergies, and the patient's own phone if different from the caller's. `POST /api/cases/{id}/patient` (only the fields sent change; `null` clears one) from
  Dispatch/Admin, the bike or ambulance on that case, or the user app for a case it raised (it gets `{ok: true}` back). The SOS itself may carry a `patient` object.
  The timeline records who changed them, not the values.
* **Vitals** (`case_vitals`): `POST /api/cases/{id}/vitals` from the assigned bike or ambulance only: pulse, `bp_systolic` + `bp_diastolic`, `spo2`, `resp_rate`, `temperature_c`,
  `avpu` (A, V, P, U), `glucose_mgdl`, each optional (at least one), plus `taken_at` (default now, not in the future). Shown newest first with who recorded each reading.
* **Guidance** (`case_guidance`): `POST /api/cases/{id}/guidance {text}` from the Doctor (and Admin), on an open case. It appears in the case timeline and is pushed live
  to every watcher of the case, including the assigned responders. The Doctor can also `POST /treatment` once the hospital has taken the patient over.
* **Case history**: `GET /api/cases/{id}/history` lists earlier cases with the same caller phone or patient phone (matched on the last 10 digits, either way round): code, date,
  priority, outcome. Clinical-view roles only.
* **Who sees clinical data** (permission `clinical.view`: Dispatch, Operations, Doctor, Admin): patient details, vitals, guidance, treatment updates, assessment notes, outcome
  and feedback text. Everyone else is served `privacy.redact_case`: names and phones masked (`R•••`, `••••••11`), clinical fields null, the lists left out. This applies to
  `GET /api/cases`, `GET /api/cases/{id}` and to `case` messages on the live feed (`realtime.Hub`). A responder device may open `/ws`, but receives only `case` messages for
  the case it is on, in full (it treats the patient); it sees nothing else. Alerts carry codes and names only, and nothing clinical is logged (tested).
* **Simulator**: about half the app SOS calls carry demo patient details ("Demo Patient NN"), the bike posts a reading on scene and the ambulance one in transit.

## Team chat

One thread per case (`case_messages`), text only, shown with sender name, role and time. Stored in the database and never edited or deleted: there is no endpoint for it and
database triggers refuse `UPDATE` and `DELETE`. The sender is always taken from the login.

* `GET /api/cases/{id}/chat` → `{messages, last_read_id, can_post}`; `POST /api/cases/{id}/chat {text}` (1 to 1000 characters, open cases only);
  `POST /api/cases/{id}/chat/call {who, outcome: ANSWERED | NO_ANSWER | BUSY | VOICEMAIL, note}` logs a call made outside the system as a note in the thread (nothing is dialled);
  `POST /api/cases/{id}/chat/read` marks the thread read for the caller; `GET /api/chat/unread` → `{case id: count}` for the caller.
* **Who**: Dispatch, Operations, Doctor and Admin read and post (and log calls) on any case; the Auditor reads only; a bike or ambulance only for the case it is on; a hospital only while
  it is the destination (it loses access when the destination changes, and sees the earlier messages if it becomes the destination); the customer app has none.
  Closed cases can be read, not posted to.
* **Live**: a `chat` message `{case_id, message, bike_id, ambulance_id, hospital_id}` on `/ws` goes to staff with `chat.view`, to the responder on the case and to the destination hospital, nobody else.
  Hospital devices may now open `/ws` but receive only `chat` for their own case.
* **Unread** is per user: your own messages never count, and sending or opening the thread moves your marker.
* **Privacy**: chat text is case data. It is not in alert messages, case records, `GET /api/cases`, or logs (tested). The Auditor sees the thread as typed; the system adds no
  patient names or phone numbers to it, and the case header the Auditor sees is masked as before.
* **Dashboard**: a Chat tab in the case detail (thread, message box, Log a call), an unread badge on the case cards and on the tab; opening the thread marks it read.
* **Simulator**: the bike sometimes tells dispatch "On scene, patient conscious"; a hospital sometimes answers a pre-alert in chat.

## Reports and the audit log

**Permissions.** `reports.view`: Operations, Auditor, Admin (Dispatch, Doctor, responder and hospital devices are refused). `audit.view`: Auditor, Admin.

**Endpoints** (all read only, all guarded):
* `GET /api/reports/{tat|sla|volume|resources|hospitals|outcomes}` with `from`, `to` (India dates, inclusive; default the last 7 days; at most 800 days), `division_id`, `area_id`, `priority`.
  Every report has the same shape `{report, title, filters, generated_at, notes, tables: [{name, title, columns: [{key, label, link?}], rows}]}`, so the dashboard has one table renderer and one CSV writer.
  `format=csv` downloads the same tables (sections headed `# title`; `table=<name>` limits it to one table). Cells starting with `=`, `+`, `@` are prefixed with `'` so a spreadsheet does not run them.
* `GET /api/audit-log` with `from`, `to`, `actor` (contains), `type`, `case_code`, `page`, `page_size` (max 200) → `{items, total, page, pages, ...}`, newest first; `format=csv` exports up to 5000 matching entries.
  Types: `CASE_EVENT`, `CONFIG_CHANGE` (old and new values as stored), `LOGIN`, `LOGIN_FAILED`, `ALERT_ESCALATED`, `ALERT_ACKNOWLEDGED`, `REPORT_EXPORT`.

**How the numbers are made.**
* Case reports select cases by creation time in the chosen India-day range plus division, area and priority. Times are UTC in the data and India time on screen.
* Turnaround uses closed cases only, from `case_events` (plain status changes). Median, and 90th percentile by nearest rank. A stage a case skipped (for example no ambulance) is left out of that stage's count.
* SLA uses the same definitions as the live SLA alerts: assigned = first bike/ambulance assigned; on scene = first bike on scene or patient picked up; against the **current** target of the case's priority.
  A case still open and past a target with the stage not reached counts as breached. Shifts come from the dispatch settings `shift1/2/3_start_hour` (default 06:00, 14:00, 22:00, so 22:00-06:00 runs overnight), set with `PUT /api/admin/rules/dispatch`; they must be increasing hours.
* Resource use needs data the prototype did not keep, so two tables were added and are filled **from now on** (earlier cases have no busy time):
  `responder_assignments(responder_id, case_id, started_at, ended_at)` (written when a bike/ambulance is assigned, closed when it is released) and
  `coverage_gaps(area_id, started_at, ended_at, min_required, lowest_available)` (opened by the escalation pass when an area has fewer available bikes than the minimum). Busy share is busy time within the period over the period length.
  Also `export_log(at, actor, report, filters, row_count)`, kept on a dev reset like `auth_events`. Indexes were added on `cases.created_at`, `case_events.at`, `alerts` and `config_audit.at`.
* Declines are a responder moving a case back to triage; timeouts are an assignment that expired or was reassigned by dispatch.

**Privacy.** Reports contain counts, times, codes, areas and priorities only: no patient names, phones, vitals or clinical notes. Feedback comments appear only for roles with clinical view (not the Auditor).
In the audit log, event notes follow the same masking as the case view for roles without clinical view. Passwords, hashes and tokens are never recorded. Every CSV export (report or audit log) writes a `REPORT_EXPORT` entry with who, which report and which filters; looking at the screen does not.

**Dashboard.** `#/reports/<tat|sla|volume|resources|hospitals|outcomes>` (filter bar, SVG charts, tables, "Download CSV"; case codes open the case on the Operations view) and `#/audit` (filters, paging, CSV).

## API contract for the other apps

The contract for the customer app, the rider (bike) app and the ambulance app (sign-in and token refresh, every endpoint with request and
response examples and error codes, the order of calls through the case lifecycle, location update frequency, live WebSocket messages and what each app can never see)
is in [docs/API_CONTRACT.md](docs/API_CONTRACT.md). It is generated from the running API; do not edit it by hand:

```powershell
cd backend; ..\.venv\Scripts\python.exe -m tools.gen_api_contract
```

A test (`tests/test_api_contract.py`) fails if a route a device role may call is missing from the document. The role-to-permission table is
[backend/app/permissions.py](backend/app/permissions.py). How each blueprint item maps to the dashboard and its tests: [docs/BLUEPRINT_CHECK.md](docs/BLUEPRINT_CHECK.md).

## Automatic prioritisation

* An SOS (customer app, or the dashboard's New phone call dialog) may carry an optional `emergency_type`: `NOT_BREATHING`, `BREATHING_DIFFICULTY`, `UNCONSCIOUS`, `CHEST_PAIN`,
  `SEVERE_BLEEDING`, `ROAD_ACCIDENT`, `STROKE_SIGNS`, `SEIZURE`, `BURNS`, `PREGNANCY`, `FALL_INJURY`, `OTHER` (list and labels: `backend/app/emergency.py`, also in `GET /api/meta`).
* The suggested priority per type is a rule table (**Admin > Rules and alerts**, `PUT /api/admin/rules/priority/{type}`, written through `master.py` with a `config_audit` row).
  Defaults: not breathing, unconscious, chest pain, severe bleeding, stroke signs = CRITICAL; breathing difficulty, road accident, seizure, burns, pregnancy = HIGH; fall / injury, other = NORMAL.
  A change applies to the next case only.
* When a case is created with a type (and no preset priority), the case, its first event and an `AUTO_PRIORITY` event by `system:priority-rules` ("Auto: CRITICAL (chest pain). Rule: Chest pain = CRITICAL")
  are written in one transaction. The case stays `NEW` until a dispatcher triages. The critical alert fires at once for auto-critical cases. No type: the case waits for manual triage, as before.
* The dispatcher sees "Auto: CRITICAL (chest pain)" on the case and confirms it (`PRIORITY_CONFIRMED`) or changes it (`PRIORITY_OVERRIDE`, with their own name as actor), both through the normal triage call.
* The type is health information: hidden from the Auditor and never sent to the customer app. **Reports > Volume > Prioritisation** counts cases prioritised automatically, confirmed, changed by dispatch, and handled by hand.

## Riders and push messages

* **Admin > Riders** lists the people who ride the bikes: name, mobile number, bike. Several riders may share a bike. A rider signs in to the biker app with a
  code sent to that number (`/api/auth/otp/request`, `/verify`) and then acts as the bike: case events still show `bike:<code>`; the login log shows `rider:<id>`.
  The bike's own code and password keep working as a fallback.
* **Sign-in with Firebase (18 Dec 2026).** The ambulance crew app can let Firebase send the SMS and check the code
  (no DLT registration needed for that). The app then sends Firebase's ID token to `POST /api/auth/firebase`.
  `app/firebase_auth.py` checks it against Google's public keys (signature, project, phone sign-in, code entered at
  most 30 days ago); `auth.login_with_firebase` signs in only an active rider or crew member with that number, with
  the same answer as `/api/auth/otp/verify`. Set `EMT_FIREBASE_PROJECT_ID`; without it the address answers `503`.
  Refused tries are in the login log (`FIREBASE_*`), never the token. Not yet tried with a real phone.
* Deactivating a rider, or moving them to another bike, ends their session at once. A code lasts 5 minutes and 5 tries; 5 codes per number and 60 per address per hour
  (`config.py`, placeholders). An unknown number gets the same answer as a known one.
* When a case is offered to a bike, phones signed in for it get a push message (`backend/app/push.py`), so a closed app is woken. It says only the priority: no place, names or patient details.
  If `EMT_FCM_CREDENTIALS` is set but unusable, the API refuses to start.

## Customer app installs and SOS limits

* Each install of the customer app registers once: `POST /api/app/register {registration_key}` (no username or password) and gets its own device token
  (role `USER_APP`, valid 180 days, `POST /api/auth/refresh` renews it). The key is set by an admin on **Admin > App installs** (stored hashed; never shown again);
  in dev it is `dev-registration-key` (`EMT_DEV_APP_KEY`). Ten wrong keys from one address in ten minutes lock registration for that address (429).
* An install can create SOS, add patient details and feedback, and read only the cases it created (customer fields only). Over `/ws` it receives only its own cases, in the same customer fields.
* **Admin > App installs** lists installs (registered, last seen, SOS count) and blocks or unblocks one. A blocked install gets 403 on every call and its live feed is closed. Nothing about the person or phone is stored; only what each SOS carries.
* SOS limits are rules on **Admin > Rules and alerts**: at most **1** open SOS per install (a second one is added to the open case as an additional caller and the response says `attached: true`), and at most **5** SOS per hour per install.
  Beyond the hourly limit the SOS is still created (an emergency is never dropped), the case is flagged, and an `SOS_RATE_EXCEEDED` alert goes to Dispatch.
* The shared `demo-app` account stays for dev only.

## Notes for this PC

Windows Application Control blocks some compiled packages here, so:
- Install Python packages with `& ".\.venv\Scripts\python.exe" -m pip ...` (`pip.exe` itself is blocked).
- No SQLAlchemy (its DLL is blocked). Storage is Python's built-in `sqlite3` in [backend/app/db.py](backend/app/db.py).
- Rollup's native module is blocked, so [dashboard/package.json](dashboard/package.json) overrides it with `@rollup/wasm-node`.

The hosted system does not have these limits and uses PostgreSQL on Supabase (next section). PostGIS is not used yet: distances are straight-line in Python.

## Hosting (Supabase + Vercel)

The same code runs hosted: Supabase Postgres (Mumbai) for the database, Supabase Realtime Broadcast for live updates, Supabase `pg_cron` for the escalation schedule, and Vercel for the
Python API (`bom1`) and the dashboard. Everything about it (channels, tokens, environment variable names, set-up and deployment steps, costs) is in [docs/HOSTING.md](docs/HOSTING.md).
Locally nothing changes: with no `DATABASE_URL` the API uses the SQLite file, the in-process WebSocket and the in-process escalation loop.

- **Database.** Set `DATABASE_URL` (the Supabase pooler connection string; set it for one PowerShell session with `$env:DATABASE_URL = Read-Host "Paste the Supabase connection string"`, never in a file) and the API
  uses PostgreSQL. `python -m app.manage init-db` creates the tables (Row Level Security on, no policy, so the public Supabase key reads nothing) and `python -m app.manage check-database` proves it.
- **First admin on the hosted database.** With `DATABASE_URL` set, from `backend`: `..\.venv\Scripts\python.exe -m app.manage create-user --username <name> --role ADMIN`. Production creates no demo accounts.
- **Live updates.** Hosted, the API publishes to private Realtime channels and a client gets a 5-minute token from `GET /api/realtime/token` (after the normal login) that lists the channels it may join.
  **Revocation delay:** blocking an install, deactivating a user or changing a role takes effect on the REST API at once, but a live feed that is already open stays open until its current token expires:
  **at most 5 minutes**; after that the client cannot get a new token. (Locally the in-process hub drops a blocked install immediately.)
- **Escalation.** Hosted, `POST /api/internal/escalate` (secret header only, never a user token) runs one pass; `pg_cron` calls it every 5 seconds. An advisory lock makes overlapping calls safe.
- **Tests.** The suite runs on SQLite by default (Python 3.11 and 3.12). To run it on PostgreSQL set `EMT_TEST_DATABASE_URL` (a session-mode string, port 5432) and `EMT_ALLOW_TEST_ON_THIS_DB=yes`; it uses a throwaway
  schema and refuses to start without the opt-in. Never set that opt-in once the system holds real data.

## Placeholders to confirm with operations

- SLA targets: 2 min to assign, 8 min to first responder on scene, for every priority. These are only the seed values in
  [backend/app/config.py](backend/app/config.py); after first start they live in the database (`sla_rules`) and are edited with `PUT /api/admin/rules/sla/{priority}`.
- Responder accept timeout 60 s and minimum 3 bikes per area (same: seeded, then edited in `settings`).
- Alert recipients per alert type are my defaults, not confirmed.
- Hospital response timeout 3 min, bed data stale after 2 h, HOSPITAL_DECLINED / HOSPITAL_NO_RESPONSE to Dispatch; the outcome and treatment-status lists (fixed in code, not editable).
- Duplicate SOS radius 200 m and window 10 min (rules, editable); POSSIBLE_DUPLICATE goes to Dispatch.
- Shift hours 06:00-14:00, 14:00-22:00, 22:00-06:00 (editable setting) and reporting SLA against today's targets (not the targets in force when the case happened) are my choices; the 90th percentile uses nearest rank.
- ETAs are straight-line estimates; production needs road routing (Google / Ola Maps).
- Emergency type to priority rules (the defaults above) and the rule that a priority sent by the call-taker beats the suggestion are my choices, not confirmed.
- Customer-app limits: 1 open SOS and 5 SOS per hour per install (rules, 0 = no limit); `SOS_RATE_EXCEEDED` goes to Dispatch; install token valid 180 days; 10 wrong registration keys per address per 10 minutes. All my defaults.
- Location update frequency the apps should keep (every 5 s en route, every 15 s otherwise; the dashboard marks a position stale after 60 s) is my recommendation, not confirmed.
- Hospitals and fleet in the seed data are demo values.
- Hosting: Realtime token life 5 minutes (so a revoked account's live feed can stay open up to 5 minutes), escalation pass every 5 seconds, the Vercel function time limit (30 s) and the Pro-plan costs in docs/HOSTING.md are my choices and estimates, not confirmed.
- Masking for the Auditor (first letter of names, last two digits of phones), the vitals ranges accepted, and the Doctor posting treatment only after handover are my choices, not confirmed.

## What's next

See [docs/ROADMAP.md](docs/ROADMAP.md) for the full build plan, milestone by milestone.

## Announcements to the apps

Admin > Announcements sends a message to the kinds of app the admin ticks: user app, biker app, ambulance app.

- Field apps read `GET /api/announcements` with their own login: it returns the current announcements addressed to
  that kind of app (`id`, `title`, `body`, `created_at`), newest first. A bike sees bike announcements, an ambulance
  sees ambulance ones.
- Apps with an open live feed also get `{"type": "announcement", "action": "new" | "withdrawn", "announcement": {...}}`.
- The user app gets a copy in each install's notification inbox (type `general`, `announcement: true`) and pops it up
  until the user taps OK; an announcement sent while the app was closed pops up when it is next opened.
- Withdrawing an announcement hides it from the apps and removes it from the user app inboxes; it stays in the admin's list.
