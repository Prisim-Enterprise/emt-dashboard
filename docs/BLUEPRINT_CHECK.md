# Blueprint check

Every item of the blueprint, where it lives in the dashboard, and the test that covers it. Test names are in `backend/tests/`
(`file::test`). The browser UI has no automated tests; those rows say **Manual** and are on the manual checklist in the README or were
checked in the browser when the feature was built. One end-to-end test drives a whole case through the public API:
`test_end_to_end.py::test_a_case_from_the_customer_sos_to_the_closed_report`.

Status: **Done** (built and tested), **Partly** (built, with a stated gap), **Not covered** (not built; the reason is given).
Outcomes and benefits listed in the blueprint (faster response, less manual work, transparency) are goals, not features, and are not in this table.

## Core modules

| Blueprint item | Where in the dashboard | Test | Status |
|---|---|---|---|
| Live Operations | Operations view: map, case queue, alert bell, counters | `test_auth.py::test_websocket_streams_live_updates_to_staff`; Manual (screen) | Done |
| Dispatch & Allocation | Case detail: triage, assign bike or ambulance, reassign, merge duplicates | `test_flow.py::test_full_flow_with_ambulance`; `test_escalation.py::test_the_dispatchers_no_answer_reassign_withdraws_and_offers_the_next_nearest` | Done |
| Resource Management | Admin > Fleet, responder list and status on the map | `test_master_data.py::test_fleet_create_edit_and_validation`; `test_master_data.py::test_deactivated_responder_is_excluded_from_candidates_assignment_and_the_fleet_list` | Done |
| Patient & Case Management | Case detail: patient, vitals, assessment, history, close with outcome | `test_patient_record.py` (all); `test_hospital.py::test_closing_needs_an_outcome` | Done |
| Hospital & Doctor Coordination | Case detail hospital panel, pre-alert; Admin > Hospitals and doctors; doctor guidance | `test_hospital.py` (pre-alert, ranking, beds, treatment); `test_patient_record.py::test_guidance_and_treatment_updates_come_only_from_the_doctor_and_admin` | Done |
| Reports & Analytics | Reports view | `test_reports.py` (all) | Done |

## The 7-step business flow

| Step | Where | Test | Status |
|---|---|---|---|
| 1. SOS raised (customer app or phone call) | Customer app via `POST /api/cases`; dashboard New call dialog | `test_app_installs.py` (registration, own cases); `test_flow.py::test_full_flow_with_ambulance`; `test_end_to_end.py` | Done |
| 2. Case created and prioritised | New case in the queue, Triage action | `test_flow.py::test_full_flow_with_ambulance`; `test_auto_priority.py` (all); `test_rules.py::test_sla_block_and_stats_use_the_rule_for_each_cases_priority` | Done: an SOS with an emergency type is prioritised by the rule table at creation; without one it waits for the dispatcher |
| 3. Nearest bike assigned (target 2 to 5 minutes) | Assign bike with ranked candidates and ETA; SLA timers and breach alerts | `test_escalation.py::test_sla_breach_alerts_are_created_once_and_resolve_when_the_condition_clears`; `test_escalation.py::test_timeout_withdraws_the_assignment_and_reassigns_to_someone_who_has_not_been_tried` | Done (the SLA numbers are placeholders until operations confirms them) |
| 4. On-site assessment by the bike responder | Case detail: patient, vitals, assessment, needed specialty | `test_patient_record.py::test_vitals_come_only_from_the_assigned_responder_and_show_newest_first_with_the_recorder`; `test_hospital.py::test_the_bike_on_its_own_case_may_set_clinical_details_but_no_one_else_in_the_field` | Done |
| 5. Ambulance dispatched if needed | Request and assign ambulance, decline and reassign | `test_flow.py::test_full_flow_with_ambulance`; `test_flow.py::test_critical_direct_ambulance_and_out_of_city_rejected`; `test_escalation.py::test_ambulance_timeout_goes_back_to_ambulance_requested_and_reassigns` | Done |
| 6. Hospital handover and treatment, with ETA and updates | Hospital panel: pre-alert, accept or decline, ETA, treatment updates | `test_hospital.py::test_the_hospital_accepts_and_it_is_recorded_with_who_and_when`; `test_hospital.py::test_treatment_updates_come_only_from_the_destination_hospital_and_only_after_handover` | Done |
| 7. Closure and report: treatment, time, feedback | Close dialog with outcome; feedback; Reports (turnaround, outcomes, feedback) | `test_hospital.py::test_feedback_from_dispatch_is_stored_with_who_and_when`; `test_hospital.py::test_the_user_app_can_rate_only_a_case_it_raised_and_gets_no_case_data_back`; `test_reports.py::test_outcomes_and_feedback_are_counted_and_low_ratings_link_to_the_case` | Done |

## Detailed flow

| Item | Where | Test | Status |
|---|---|---|---|
| Receive and log the SOS | Queue; every SOS is a `case_events` row with its actor | `test_end_to_end.py` (audit log has the install as actor) | Done |
| Prioritisation: auto or manual, Critical / High / Normal | Case header "Auto: CRITICAL (chest pain)" with Confirm or change buttons; Rules page table of priority per emergency type; emergency type in the phone-call dialog; Reports > Volume "Prioritisation" table | `test_auto_priority.py` (each mapped type, no type, same-transaction event, dispatcher confirm and override with actor, audited rule change applied to the next case, critical alert, report counts) | Done |
| Check the nearest resources | Candidate lists ranked by stale GPS then ETA | `test_escalation.py::test_each_timeout_excludes_everyone_already_tried`; `test_hospital.py::test_ranking_prefers_beds_then_specialty_then_eta_and_reports_a_gap` | Done; ETAs are straight-line estimates, because road routing is out of scope (agreed) |
| Assign and dispatch with alerts | Assign actions; accept timeout; alerts to dispatch | `test_escalation.py::test_a_critical_sos_alerts_the_configured_roles_at_once`; `test_escalation.py::test_no_responder_available_alert_raises_once_and_resolves_when_one_appears` | Done |
| Live tracking: GPS and status | Map markers, status colours, stale GPS marking | `test_end_to_end.py` (location update by the bike); `test_hospital.py::test_the_hospital_updates_its_beds_and_old_counts_show_as_stale`; Manual (map) | Done (positions come from the apps; the simulator stands in today) |
| Hospital coordination: pre-alert and bed availability | Hospital panel, bed counts on the map | `test_hospital.py::test_assigning_an_ambulance_sends_a_prealert_with_what_the_hospital_needs`; `test_hospital.py::test_changing_hospital_cancels_the_old_prealert_and_sends_a_new_one` | Done |
| Monitor treatment | Treatment updates in the timeline | `test_hospital.py::test_treatment_updates_come_only_from_the_destination_hospital_and_only_after_handover` | Done |
| Closure and reporting: outcome, TAT, feedback | Close dialog, Reports | `test_reports.py::test_each_turnaround_stage_is_computed_from_the_case_events`; `test_end_to_end.py` (case in the TAT report and audit log) | Done |

## Master and configuration

| Item | Where | Test | Status |
|---|---|---|---|
| Divisions, Areas, Wards | Admin > Hierarchy, with ward boundaries deciding the area of a case | `test_master_data.py::test_divisions_areas_wards_hierarchy_crud`; `test_master_data.py::test_ward_polygon_decides_ward_and_area_of_a_new_case`; `test_geo.py` | Done |
| Hospitals, doctors, specialties | Admin > Hospitals and doctors | `test_master_data.py::test_hospital_create_edit_specialties_and_deactivate`; `test_master_data.py::test_doctors_crud_and_deactivation` | Done |
| Bike teams, at least 3 per area | Admin > Fleet; coverage-gap warning | `test_master_data.py::test_dropping_below_the_minimum_bikes_warns_but_does_not_block`; `test_reports.py::test_coverage_gaps_are_recorded_by_the_escalation_pass_and_reported_with_their_length` | Done (the minimum is a rule, default 3) |
| Ambulance fleet and partners | Admin > Fleet (vehicles and partner organisations) | `test_master_data.py::test_fleet_create_edit_and_validation` | Done |
| SLA and response-time rules | Admin > Rules and alerts | `test_rules.py` (all); `test_escalation.py::test_the_accept_timeout_comes_from_the_rules_table` | Done |
| Users, roles, access control | Admin > Users; role and permission table | `test_user_admin.py` (all); `test_permissions.py::test_permission_matrix`; `test_permissions.py::test_every_api_route_requires_a_token` | Done |
| Alert and notification settings | Admin > Rules and alerts: per alert type, roles and escalation | `test_rules.py::test_alert_settings_store_and_validate`; `test_escalation.py::test_an_unacknowledged_alert_escalates_after_the_delay_and_adds_roles` | Done |
| App installs and SOS limits (added by the app-contract feature) | Admin > App installs; Rules and alerts (SOS limits) | `test_app_installs.py` | Done |

## User roles

| Role | Where | Test | Status |
|---|---|---|---|
| Admin | Everything, including Admin pages | `test_permissions.py::test_admin_holds_every_permission_other_roles_never_do` | Done |
| Dispatch | Operations, case actions, duplicates | `test_permissions.py::test_permission_matrix`; `test_duplicates.py` (handling is dispatch and admin only) | Done |
| Doctor | Read open cases, guidance, treatment notes; no dispatch | `test_patient_record.py::test_the_doctor_can_open_any_open_case_but_cannot_dispatch_assign_merge_close_or_change_master_data` | Done |
| Operations staff | Operations view, reports, fleet reads | `test_permissions.py::test_permission_matrix` | Done |
| Auditor / Management | Reports, audit log, masked patient data | `test_patient_record.py::test_the_auditor_sees_the_case_with_name_and_phone_masked_and_no_clinical_fields`; `test_reports.py::test_audit_log_masks_patient_data_for_roles_without_clinical_view` | Done |
| Field and customer apps (device accounts) | Their own records only | `test_permissions.py::test_a_responder_cannot_act_on_another_responders_case`; `test_app_installs.py` | Done |

## Notifications and communication

| Item | Where | Test | Status |
|---|---|---|---|
| Real-time case and assignment alerts | Alert bell with sound, live case updates | `test_escalation.py::test_alert_messages_reach_only_clients_whose_role_is_a_recipient`; `test_auth.py::test_hub_delivers_each_message_only_to_roles_allowed_to_read_it` | Done |
| Updates from bike responders and ambulances | Status changes and locations arrive over the API and are pushed live | `test_end_to_end.py`; `test_permissions.py::test_ambulance_crew_and_bike_each_keep_to_their_own_phase`; `test_live_view.py::test_a_bike_released_at_pickup_and_an_ambulance_released_at_handover_stop_receiving_and_lose_the_chat` | Done |
| Hospital and doctor notifications | Pre-alert to the hospital; guidance to the responder | `test_hospital.py::test_assigning_an_ambulance_sends_a_prealert_with_what_the_hospital_needs`; `test_patient_record.py::test_guidance_reaches_the_assigned_responder_live_but_not_another_responder` | Done |
| SLA breach and escalation alerts | Alert bell, case alert history | `test_escalation.py::test_sla_breach_alerts_are_created_once_and_resolve_when_the_condition_clears`; `test_escalation.py::test_an_unacknowledged_alert_escalates_after_the_delay_and_adds_roles` | Done |
| Abuse alert for the customer app | Alert type `SOS_RATE_EXCEEDED` to dispatch | `test_app_installs.py` (the hourly limit raises the alert) | Done |
| Internal team chat and call | Chat panel per case, call notes, unread counts | `test_chat.py` (all) | Done: chat and call notes; dialling a call (click-to-call) is out of scope with SMS and push (agreed) |
| Push notifications and SMS to people | Not built | none | **Out of scope (agreed)**: ROADMAP "Out of scope"; the apps use the live feed |

## Real-time view

| Item | Where | Test | Status |
|---|---|---|---|
| Bengaluru map with ambulances, case locations, hospitals | Operations view map | Manual (map); `test_geo.py` covers the ward and area lookup it relies on | Done (the map itself is checked in the browser only) |
| Counters: Active, On scene, In transit, At hospital | Top bar KPI | `test_live_view.py` (every counter against the state machine's `BUCKETS` through each stage; merged, cancelled, closed and closed-without-transport cases leave; the live `stats` message); the screen itself is Manual | Done |

## Key features

| Feature | Where | Test | Status |
|---|---|---|---|
| Live case dashboard | Operations view | `test_auth.py::test_websocket_streams_live_updates_to_staff` | Done |
| Resource availability | Responder list and map, hospital beds | `test_hospital.py::test_the_hospital_updates_its_beds_and_old_counts_show_as_stale` | Done |
| GPS tracking | Map with last-update age | `test_end_to_end.py` (location update by the bike) | Done |
| Patient records and case history | Case detail; earlier cases for the same phone | `test_patient_record.py::test_case_history_matches_earlier_cases_by_caller_phone_or_patient_phone` | Done |
| Hospital and doctor network | Admin > Hospitals and doctors; hospital ranking | `test_hospital.py::test_ranking_prefers_beds_then_specialty_then_eta_and_reports_a_gap` | Done |
| SLA and response-time monitoring | Case timers; Reports > SLA | `test_reports.py::test_sla_is_grouped_by_shift_including_the_overnight_boundaries_and_lists_breaches` | Done |
| Reports and analytics | Reports (turnaround, SLA, volume, resources, hospitals, outcomes; CSV) | `test_reports.py` | Done |
| Data and audit logs | Audit log view; configuration audit | `test_reports.py::test_audit_log_is_filtered_by_case_actor_type_and_date_and_links_each_case_event`; `test_master_data.py::test_every_admin_change_is_audited_with_before_and_after` | Done |

## What is not covered, and why

1. **Road routing and traffic.** ETAs use straight-line distance at a placeholder speed per vehicle type. Out of scope (agreed); a routing service needs a decision on the provider.
2. **SMS, push and click-to-call.** Out of scope (agreed). Every app uses the live feed or the HTTP API; a logged call is a note in the case chat.
3. **Browser UI.** The dashboard has a type-checked build but no automated browser tests; screens are checked by hand (manual checklist in the README and in each feature's report).
4. **Placeholders, not gaps:** SLA targets, fleet sizes, the emergency-type to priority rules, the SOS limits (one open SOS and five per hour per install), the install token lifetime (180 days),
   and the recommended location frequency are placeholders until operations confirms them (README "Placeholders to confirm with operations").
