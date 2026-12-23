# EMT Central Dashboard: what needs to be built

Mapped to the business-flow blueprint. ✅ done in the prototype, 🟡 partly, ⬜ not started.
Build in milestone order; each numbered item is roughly one feature branch.

## Where the prototype is

| Blueprint area | Status | Notes |
|---|---|---|
| Business flow steps 1–7 (SOS → closure) | ✅ | Case state machine, every step logged |
| Live operations (real-time) | ✅ | WebSocket push, live map, KPI bar |
| Dispatch & allocation | ✅ | Nearest bike/ambulance by straight-line ETA, auto-reassign, duplicate detection |
| Resource management | ✅ | Availability + coverage gaps, fleet editing, and the shift roster (Attendance > Roster: plan per person and shift, cover per area, who is on shift now vs check-ins) |
| Patient & case management | 🟡 | Case, caller, outcome and feedback; patient record, vitals and history in progress (item 6) |
| Hospital & doctor coordination | ✅ | Pre-alerts, beds, specialty ranking, treatment updates; doctor view in item 6 |
| Reports & analytics | 🟡 | Today's counts and average time to scene only |
| SLA & response-time monitoring | 🟡 | Timers + breach flags; targets are placeholders |
| Notifications & communication | 🟡 | Alerts and bell done; case chat not yet |
| User roles & access | 🟡 | Backend login, roles and per-record device rules done; dashboard login screen not yet |
| Master & configuration | ✅ | Admin screens for hierarchy, hospitals, doctors, fleet, rules (including the three shift times), alerts, users |
| Data & audit logs | 🟡 | Case events and config audit recorded; no viewer yet (item 9) |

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
   - Outcome/feedback (blueprint step 7, "Case closure & report: treatment, time, feedback"): closing needs an outcome; optional 1 to 5 feedback from dispatch or the user app. Reports on outcomes and feedback are item 8.
6. **Patient record and doctor view** ✅ (backend, dashboard and simulator done on `feature/patient-record`, pending the owner's manual test) (blueprint: "Patient Records & Case History"; Doctor: view patient details, give medical guidance, update treatment)
   - Patient details on a case, vitals from the bike and ambulance responders, the Doctor role (guidance, treatment updates), case history by phone, and clinical-view access with a masked view for the Auditor.
7. **Case communication (chat)** ✅ (backend, dashboard and simulator done on `feature/team-chat`, pending the owner's manual test). Internal notes/chat thread per case between dispatcher, responders, doctor and hospital.

## Milestone 3: Reports, audit, API contract

8. **Reports and analytics** ✅ (backend and dashboard done on `feature/reports`, pending the owner's manual test). Turnaround per stage, SLA compliance by priority/area/shift with a breach list, volume, resource use and coverage gaps, hospitals, outcomes and feedback; filters (dates, division, area, priority); CSV export, which is audited.
9. **Audit log viewer** ✅ (done on `feature/reports`, pending the owner's manual test). One searchable, paged, read-only page over case events, config changes, sign-ins and failed sign-ins, alert escalations and acknowledgements, report exports; CSV export (audited).
10. **API contract document** ✅ (done on `feature/app-contract`, pending the owner's manual test; see [API_CONTRACT.md](API_CONTRACT.md) and [BLUEPRINT_CHECK.md](BLUEPRINT_CHECK.md)). Customer-app installs with their own tokens, an admin Installs page with block, SOS abuse limits and a live customer feed were added with it. One document for the three apps that send data to the dashboard (customer app, rider/bike app, ambulance app):
    endpoints, request and response fields, login, the case lifecycle each app drives, and example calls. Generated from the running API where possible.
11. **Automatic prioritisation** ✅ (done on `feature/auto-priority`, pending the owner's manual test). An emergency type on the SOS sets the starting priority from a rule table; dispatch confirms or changes it; the volume report counts both. Also: tests for the live counters against the state machine, and a released bike or ambulance stops receiving its old case's live messages. See [BLUEPRINT_CHECK.md](BLUEPRINT_CHECK.md).

## Out of scope for the dashboard

- Address search for phone calls
- Push notifications, SMS and click-to-call
- Road-network ETA
- Compliance (the hosting set-up is described in [HOSTING.md](HOSTING.md); health-data legal review is still open)

## Decisions needed from the business

- SLA targets (assign / first responder on scene / ambulance on scene).
- Who decides an ambulance is needed: bike responder, dispatcher or doctor?
- Accept timeout before auto-reassign; escalation chain and contacts. **Placeholders in use** (all editable in the
  Admin screens, none confirmed by operations): accept timeout **60 s**; auto-reassign **on**; an alert nobody
  acknowledges is escalated after **2 min** to **Operations and Admin**; default recipients: new critical SOS
  Dispatch + Operations, accept timeout Dispatch, no responder available Dispatch + Operations, SLA assignment and
  on-scene breaches Dispatch + Operations. Still open: more than one escalation level, contacts outside the
  dashboard, quiet hours.
- Duplicate SOS detection. **Placeholders in use** (editable on the Rules page): radius **200 m**, time window **10 min**; the
  POSSIBLE_DUPLICATE alert goes to **Dispatch** by default. Still open: whether the same caller sending twice should be
  merged automatically, and whether a case a responder has already reached may ever be merged (now: no).
- Hospital coordination. **Placeholders in use** (editable on the Rules and Alerts pages): hospital response timeout **3 min**; bed data stale after
  **2 h**; HOSPITAL_DECLINED and HOSPITAL_NO_RESPONSE go to **Dispatch**. The outcome list (treated on scene, transported and admitted / discharged,
  referred, refused care, deceased, other) and the five treatment statuses are my reading of the blueprint: operations should confirm them. Still open:
  whether a hospital may decline after accepting, whether a decline should auto-send the next hospital (now: suggested, dispatcher confirms), who may
  see treatment details beyond the roles that view cases (masking by role is item 6), and how long feedback may be given after closing (now: any time).
- Customer app and abuse limits. **Placeholders in use** (limits editable on the Rules page): **1** open SOS per install, **5** SOS per hour per install, `SOS_RATE_EXCEEDED` to **Dispatch**, install token valid **180 days**, registration locked for an address after **10** wrong keys in **10 min**; location updates every **5 s** en route and **15 s** otherwise (recommendation). Still open: whether a blocked install should also be told why, how the registration key is distributed and rotated, and whether the phone number should be verified.
- Automatic prioritisation. **Placeholders in use** (editable on the Rules page): not breathing, unconscious, chest pain, severe bleeding and stroke signs = **CRITICAL**; breathing difficulty, road accident, seizure, burns and pregnancy = **HIGH**; fall / injury and other = **NORMAL**. A priority the call-taker sets when creating a case beats the suggestion. Still open: the clinical review of the list and the mapping, whether a case with no type should default to HIGH instead of waiting, whether auto-critical cases may be dispatched without a dispatcher's confirmation (now: no), and whether the customer app should show the type picker.
- Source of hospital bed data; which hospitals are partners.
- Ward data source (Greater Bengaluru Authority ward boundaries).
