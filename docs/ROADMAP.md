# EMT Central Dashboard: what needs to be built

Mapped to the business-flow blueprint. ✅ done in the prototype, 🟡 partly, ⬜ not started.
Build in milestone order; each numbered item is roughly one feature branch.

## Where the prototype is

| Blueprint area | Status | Notes |
|---|---|---|
| Business flow steps 1–7 (SOS → closure) | ✅ | Case state machine, every step logged |
| Live operations (real-time) | ✅ | WebSocket push, live map, KPI bar |
| Dispatch & allocation | 🟡 | Nearest bike/ambulance by straight-line ETA; no auto-reassign |
| Resource management | 🟡 | Availability + coverage gaps; no shifts, no fleet editing |
| Patient & case management | 🟡 | Case + caller; no patient record, vitals or history |
| Hospital & doctor coordination | 🟡 | Nearest hospital with a bed; no hospital acknowledgement, no doctors |
| Reports & analytics | 🟡 | Today's counts and average time to scene only |
| SLA & response-time monitoring | 🟡 | Timers + breach flags; targets are placeholders |
| Notifications & communication | ⬜ | |
| User roles & access | 🟡 | Backend login, roles and per-record device rules done; dashboard login screen not yet |
| Master & configuration | 🟡 | Admin screens for hierarchy, hospitals, doctors, fleet, rules, alerts, users; roster/shifts not yet |
| Data & audit logs | 🟡 | Case events recorded; no viewer, no login/access log |

## Milestone 1: Identity and master data (foundation)

1. **Login and roles** ✅ (backend and dashboard done on `feature/auth`, pending the owner's manual test)
   - Users table, password hashing with stdlib `hashlib.scrypt` (compiled hash libraries are blocked on the dev PC), JWT sessions.
   - Roles: Admin, Dispatch, Doctor, Operations, Auditor, plus device accounts for Bike, Ambulance and Hospital apps.
   - Every endpoint checks the role; the audit actor comes from the login, not the `X-Actor` header.
   - Dashboard: login screen, role-based menus, logout, session expiry.
   - Done when: each role can only do its blueprint actions, and every case event shows a real user.
2. **Master & configuration screens (Admin)** ✅ (backend and dashboard done on `feature/master-data`, pending the owner's manual test)
   - Bengaluru hierarchy Divisions → Areas → Wards (ward boundaries as polygons).
   - Hospitals, doctors, specialties; bike teams (≥3 per area); ambulance fleet and partner network.
   - SLA rules and alert settings editable in the UI (move constants out of `config.py`).
   - Users and roles management.

## Milestone 2: Complete dispatch operations

3. **Escalations and alerts** ✅ (backend and dashboard done on `feature/escalations`, pending the owner's manual test)
   - Auto-reassign when a responder doesn't accept within N seconds.
   - SLA breach and no-responder-available alerts to supervisors; escalation levels.
   - Notification centre (bell) in the dashboard, sound for new critical SOS.
4. **Duplicate SOS detection** ✅ (backend and dashboard done on `feature/duplicates`, pending the owner's manual test). Flags a new case within the radius and window of an open case; merge, "not a duplicate", and attaching a phone caller to an existing case.
5. **Hospital coordination, treatment follow-up and case closure** ✅ (backend and dashboard done on `feature/hospital-coordination`, pending the owner's manual test)
   - Hospital pre-alert (sent, accepted, declined with a reason, cancelled when the destination changes) with HOSPITAL_DECLINED and HOSPITAL_NO_RESPONSE alerts.
   - Hospital device updates its beds; stale bed data is marked. Match hospital by needed specialty, then free beds and ETA, not only distance.
   - Treatment updates from the destination hospital after handover ("monitor treatment").
   - Outcome/feedback (blueprint step 7, "Case closure & report: treatment, time, feedback"): closing needs an outcome; optional 1 to 5 feedback from dispatch or the user app. Reports on outcomes and feedback are item 9.
6. **Patient record and doctor view** ⬜
   - Patient details, bike responder's assessment and vitals, treatment updates, case history.
   - Doctor screen to view cases and add medical guidance.
   - Field masking per role (DPDP: least access to health data).
7. **Case communication** ⬜. Notes/chat thread per case between dispatcher, responders, doctor and hospital.
8. **Address search for phone calls** ⬜. Geocode a typed address instead of clicking the map.

## Milestone 3: Reports, analytics, audit

9. **Reports** ⬜. Response time and TAT per stage, SLA compliance by area/division/day/shift, resource
   utilisation, outcomes, feedback; CSV/PDF export; date filters.
10. **Audit log viewer** ⬜. Who did what, when (case actions, logins, config changes); Auditor read-only.

## Milestone 4: Connect the real apps

11. **API contract v1** ⬜. Version the API (`/api/v1`), publish the OpenAPI spec to the app teams, field-app device auth.
12. **Push, SMS, calls** ⬜. FCM push to responder apps, SMS fallback (e.g. MSG91), click-to-call via telephony (e.g. Exotel).
13. **Road-network ETA** ⬜. Google Maps or Ola Maps routing for "nearest" and ETAs.

## Milestone 5: Production

14. **Infrastructure** ⬜. PostgreSQL + PostGIS, Redis for live locations, migrations, Docker,
    hosting in an India region, HTTPS, backups, monitoring and uptime alerts.
15. **Compliance and hardening** ⬜. DPDP Act consent and retention, access logging, rate limiting,
    security review, load test (peak SOS volume), disaster-recovery drill.

## Decisions needed from the business

- SLA targets (assign / first responder on scene / ambulance on scene).
- Who decides an ambulance is needed: bike responder, dispatcher or doctor?
- Accept timeout before auto-reassign; escalation chain and contacts. **Placeholders in use** (all editable in the
  Admin screens, none confirmed by operations): accept timeout **60 s**; auto-reassign **on**; an alert nobody
  acknowledges is escalated after **2 min** to **Operations and Admin**; default recipients: new critical SOS
  Dispatch + Operations, accept timeout Dispatch, no responder available Dispatch + Operations, SLA assignment and
  on-scene breaches Dispatch + Operations. Still open: more than one escalation level, contacts outside the
  dashboard (SMS, phone), quiet hours.
- Duplicate SOS detection. **Placeholders in use** (editable on the Rules page): radius **200 m**, time window **10 min**; the
  POSSIBLE_DUPLICATE alert goes to **Dispatch** by default. Still open: whether the same caller sending twice should be
  merged automatically, and whether a case a responder has already reached may ever be merged (now: no).
- Hospital coordination. **Placeholders in use** (editable on the Rules and Alerts pages): hospital response timeout **3 min**; bed data stale after
  **2 h**; HOSPITAL_DECLINED and HOSPITAL_NO_RESPONSE go to **Dispatch**. The outcome list (treated on scene, transported and admitted / discharged,
  referred, refused care, deceased, other) and the five treatment statuses are my reading of the blueprint: operations should confirm them. Still open:
  whether a hospital may decline after accepting, whether a decline should auto-send the next hospital (now: suggested, dispatcher confirms), who may
  see treatment details beyond the roles that view cases (DPDP masking is item 6), and how long feedback may be given after closing (now: any time).
- Source of hospital bed data; which hospitals are partners.
- Ward data source (Greater Bengaluru Authority ward boundaries).
- Data retention period for patient and call data.
