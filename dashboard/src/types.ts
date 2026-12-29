// Mirrors the FastAPI responses in backend/app/services.py.

export type Role =
  | "ADMIN" | "DISPATCH" | "OPERATIONS" | "DOCTOR" | "AUDITOR"
  | "USER_APP" | "RESPONDER" | "HOSPITAL";

/** GET /api/me. `permissions` is the only thing the UI uses to decide what to show; ["*"] means everything. */
export interface Me {
  id: number;
  username: string;
  display_name: string;
  role: Role;
  responder_id: number | null;
  hospital_id: number | null;
  actor: string;
  must_change_password: boolean;
  permissions: string[];
}

export type Priority = "CRITICAL" | "HIGH" | "NORMAL";

export type Status =
  | "NEW" | "TRIAGED" | "BIKE_ASSIGNED" | "BIKE_EN_ROUTE" | "BIKE_ON_SCENE"
  | "AMBULANCE_REQUESTED" | "AMBULANCE_ASSIGNED" | "AMBULANCE_EN_ROUTE"
  | "PATIENT_PICKED_UP" | "AT_HOSPITAL" | "HANDED_OVER"
  | "CLOSED" | "CLOSED_NO_TRANSPORT" | "CANCELLED" | "DUPLICATE";

export type Bucket = "waiting" | "responding" | "on_scene" | "in_transit" | "at_hospital";

export interface Sla {
  elapsed_min: number;
  assigned_at: string | null;
  on_scene_at: string | null;
  assign_min: number;
  on_scene_min: number;
  assign_target_min: number;
  on_scene_target_min: number;
  assign_breached: boolean;
  on_scene_breached: boolean;
}

export interface CaseEvent {
  id: number;
  at: string;
  from_status: Status | null;
  to_status: Status;
  actor: string;
  note: string | null;
  /** ADDITIONAL_CALLER, MERGED_INTO, NOT_DUPLICATE, ... ; null for ordinary status changes. */
  kind?: string | null;
  ref_case_id?: number | null;
  ref_case_code?: string | null;
}

export interface DuplicateLink {
  id: number;
  other_case_id: number;
  other_code: string;
  other_status: Status;
  other_priority: Priority;
  other_description: string;
  other_caller_name: string | null;
  other_caller_phone: string | null;
  other_created_at: string;
  other_source: "APP" | "CALL";
  distance_m: number;
  minutes_apart: number;
  status: "SUGGESTED" | "DISMISSED" | "MERGED";
  resolved_by: string | null;
  resolved_at: string | null;
}

/** An open case near a point, for the phone-call "Same incident?" step. */
export interface NearbyCase {
  id: number; code: string; status: Status; priority: Priority; description: string;
  caller_name: string | null; caller_phone: string | null; created_at: string; source: "APP" | "CALL";
  distance_m: number; minutes_apart: number;
}

export interface Case {
  id: number;
  code: string;
  status: Status;
  priority: Priority;
  /** What the caller reported (health data: null for roles without clinical view) and the priority the rules suggested from it. */
  emergency_type?: string | null;
  auto_priority?: Priority | null;
  /** The doctor's call after speaking to the caller: which vehicle dispatch must send. Null until decided. */
  doctor_decision?: "BIKE" | "AMBULANCE" | null;
  doctor_decision_by?: string | null;
  doctor_decision_at?: string | null;
  /** Health data: null for roles without clinical view. */
  doctor_decision_note?: string | null;
  /** Set when no doctor decided in time and the case went to dispatch. */
  doctor_forwarded_at?: string | null;
  /** While a new case is the doctor's to decide: when it goes to dispatch. Null otherwise. */
  doctor_wait_until?: string | null;
  source: "APP" | "CALL";
  caller_name: string | null;
  caller_phone: string | null;
  description: string;
  lat: number;
  lng: number;
  area: string | null;
  ward: string | null;
  ward_number: number | null;
  bike_id: number | null;
  bike_code: string | null;
  ambulance_id: number | null;
  ambulance_code: string | null;
  hospital_id: number | null;
  hospital_name: string | null;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
  bucket: Bucket | null;
  is_active: boolean;
  /** True when the caller cancelled this request in the app; it then stays on the board, marked as cancelled. */
  cancelled_by_caller?: boolean;
  /** The reason the caller chose when cancelling, if the app sent one. */
  cancel_reason?: string | null;
  needs_dispatcher: boolean;
  sla: Sla;
  /** Number of open "possible duplicate of" suggestions on this case. */
  duplicate_suggestions?: number;
  // hospital coordination
  needed_specialty_id?: number | null;
  needed_specialty?: string | null;
  assessment_note?: string | null;
  /** The responder's findings, one field each. When any is set, assessment_note is built from them. */
  care_condition?: string | null;
  care_first_aid?: string | null;
  care_treatment?: string | null;
  care_notes?: string | null;
  prealert?: Prealert | null;
  /** After a hospital declined and no destination is set: the next best hospital. */
  hospital_suggestion?: { id: number; name: string } | null;
  treatment_updates?: TreatmentUpdate[];
  // patient record (clinical view only; masked or null for other roles)
  patient_name?: string | null;
  patient_age?: number | null;
  patient_age_approx?: number;
  patient_sex?: "M" | "F" | "OTHER" | null;
  patient_conditions?: string | null;
  patient_allergies?: string | null;
  patient_phone?: string | null;
  /** Newest first. Absent for roles without clinical view. */
  vitals?: Vitals[];
  guidance?: Guidance[];
  /** Body areas the doctor marked on the patient's figure (clinical view only). */
  body_marks?: BodyMark[];
  guidance_count?: number;
  outcome?: string | null;
  outcome_note?: string | null;
  outcome_by?: string | null;
  outcome_at?: string | null;
  feedback_rating?: number | null;
  feedback_comment?: string | null;
  feedback_by?: string | null;
  feedback_at?: string | null;
  /** The caller's live position from the customer app, until someone is on scene. */
  caller_lat?: number | null;
  caller_lng?: number | null;
  caller_accuracy_m?: number | null;
  caller_located_at?: string | null;
  /** Photos the caller added from the app (health data: only with clinical view). */
  caller_photos?: { id: number; mime_type: string; size_bytes: number; at: string }[];
  /** The patient's photo from the caller's family profile, copied when the SOS was raised (clinical view only). */
  patient_photo?: { mime_type: string; size_bytes: number; at: string } | null;
  duplicate_of?: number | null;
  duplicate_of_code?: string | null;
  duplicate_links?: DuplicateLink[];
  merged_cases?: { id: number; code: string; caller_name: string | null; caller_phone: string | null; description: string; created_at: string }[];
  /** Set on the response of a merge: the duplicate's priority was higher and the dispatcher may raise the primary's. */
  priority_offer?: { from: Priority; to: Priority } | null;
  events?: CaseEvent[];
}

export interface Responder {
  id: number;
  code: string;
  type: "BIKE" | "AMBULANCE";
  area: string;
  lat: number;
  lng: number;
  status: "AVAILABLE" | "BUSY" | "OFFLINE";
  current_case_id: number | null;
  case_code: string | null;
  last_seen: string;
  location_age_sec: number;
  stale: boolean;
  distance_km?: number;
  eta_min?: number;
  /** Candidates only: this responder was offered the case and did not accept in time. */
  already_tried?: boolean;
  tried_reason?: "DECLINED" | "TIMED_OUT" | "NO_ANSWER" | null;
  // fleet details (admin)
  active: number;
  registration_no: string | null;
  crew_name?: string | null;
  contact_phone?: string | null;
  ambulance_level: "BLS" | "ALS" | null;
  operator: "OWN" | "PARTNER";
  partner_id: number | null;
  /** Own fleet or rented (a partner's ambulance is neither); who it is rented from and until when. */
  ownership?: "OWNED" | "RENTED";
  rented_from?: string | null;
  rent_until?: string | null;
  partner: string | null;
  area_id: number;
}

export interface Hospital {
  id: number;
  name: string;
  area: string;
  lat: number;
  lng: number;
  beds_available: number;
  specialties: string; // comma separated, kept for the map popup
  specialty_list: { id: number; name: string }[];
  specialty_ids: number[];
  area_id: number;
  phone: string | null;
  partner: number;
  active: number;
  /** When the bed count was last set (by the hospital or an admin), how old that is, and whether it is past the stale limit. */
  beds_updated_at: string | null;
  bed_age_min: number | null;
  beds_stale: boolean;
  bed_stale_after_min: number;
}

export type PrealertStatus = "SENT" | "ACCEPTED" | "DECLINED" | "CANCELLED";
export interface Prealert {
  id: number; hospital_id: number; hospital_name: string; status: PrealertStatus;
  decline_reason: "NO_BEDS" | "NO_SPECIALIST" | "OTHER" | null; decline_note: string | null;
  sent_at: string; sent_by: string; responded_at: string | null; responded_by: string | null;
  // what the hospital is told (read from the case)
  priority: Priority; needed_specialty: string | null; assessment_note: string | null; ambulance_code: string | null; eta_min: number | null;
}
export interface HospitalOption {
  id: number; name: string; area: string; beds_available: number; beds_updated_at: string | null; bed_age_min: number | null;
  beds_stale: boolean; specialties: string; specialty_match: boolean | null; distance_km: number; eta_min: number; declined: boolean;
}
export interface HospitalOptions {
  needed_specialty: string | null; no_specialty_match: boolean; suggested: HospitalOption | null; options: HospitalOption[];
}
export interface Vitals {
  id: number; pulse: number | null; bp_systolic: number | null; bp_diastolic: number | null; spo2: number | null;
  resp_rate: number | null; temperature_c: number | null; avpu: "A" | "V" | "P" | "U" | null; glucose_mgdl: number | null;
  taken_at: string; recorded_at: string; actor: string;
}

export interface ChatMessage {
  id: number; case_id: number; kind: "MESSAGE" | "CALL"; sender_actor: string; sender_name: string; sender_role: string;
  text: string; call_with: string | null; call_outcome: "ANSWERED" | "NO_ANSWER" | "BUSY" | "VOICEMAIL" | null; at: string;
}
export interface ChatThread { messages: ChatMessage[]; last_read_id: number; can_post: boolean }

export interface Guidance { id: number; actor: string; text: string; at: string }

/** Copy of backend/app/body.py: left/right are the patient's own. */
export type BodyRegion =
  | "HEAD" | "FACE" | "NECK" | "CHEST_R" | "CHEST_L" | "ABDOMEN_UPPER" | "ABDOMEN_LOWER" | "PELVIS"
  | "SHOULDER_R" | "SHOULDER_L" | "UPPER_ARM_R" | "UPPER_ARM_L" | "FOREARM_R" | "FOREARM_L" | "HAND_R" | "HAND_L"
  | "THIGH_R" | "THIGH_L" | "KNEE_R" | "KNEE_L" | "LOWER_LEG_R" | "LOWER_LEG_L" | "FOOT_R" | "FOOT_L" | "UPPER_BACK" | "LOWER_BACK";
export type BodyFinding = "PAIN" | "BLEEDING" | "WOUND" | "SUSPECTED_FRACTURE" | "BURN" | "SWELLING" | "NUMBNESS_WEAKNESS" | "OTHER";
export interface BodyMark { id: number; region: BodyRegion; finding: BodyFinding; note: string | null; actor: string; at: string }

export interface PatientInput {
  name?: string | null; age?: number | null; age_approx?: boolean; sex?: "M" | "F" | "OTHER" | null;
  conditions?: string | null; allergies?: string | null; phone?: string | null;
}

/** An earlier case from the same caller or patient phone. */
export interface HistoryItem { id: number; code: string; created_at: string; priority: Priority; status: Status; outcome: string | null; body_marks?: BodyMark[] }

export interface TreatmentUpdate {
  id: number; hospital_id: number; hospital_name: string; status: "UNDER_TREATMENT" | "ADMITTED" | "ICU" | "REFERRED" | "DISCHARGED";
  text: string; actor: string; at: string;
}

export interface Area {
  id: number;
  name: string;
  division: string;
  division_id: number;
  active: number;
  lat: number;
  lng: number;
  bikes_available: number;
  bikes_total: number;
  coverage_gap: boolean;
}

type Counts = Record<"AVAILABLE" | "BUSY" | "OFFLINE", number>;

/** GET /api/overview: the Operations overview's counts (no patient details). */
export interface Overview {
  totals: { total: number; today: number; in_progress: number; closed: number };
  week: { day: string; count: number }[]; // Sunday to Saturday, India time
  today: string;
  hours: number[]; // today's requests per hour, 0-23 India time
  today_by_priority: Record<Priority, number>;
  last_7_days: number;
  previous_7_days: number;
  metrics: { response_min: number | null; on_scene_min: number | null; to_hospital_min: number | null }; // last 7 days
  bikes: Counts;
  ambulances: Counts;
  tracking: { reporting: number; online: number };
  recent: { id: number; case_id: number; code: string; at: string; from_status: Status | null; to_status: Status; actor_kind: string; area: string | null }[];
}

export interface Stats {
  active: number;
  buckets: Record<Bucket, number>;
  needs_dispatcher: number;
  sla_breaches_active: number;
  closed_today: number;
  avg_on_scene_min_today: number | null;
  bikes: Counts;
  ambulances: Counts;
  coverage_gaps: string[];
  sla_targets: Record<Priority, { assign_min: number; on_scene_min: number }>; // per priority, from the rules table
}

// ---------------------------------------------------------------- master data (admin)

export interface Division { id: number; name: string; active: number }
export interface Ward {
  id: number; area_id: number; name: string; number: number; active: number;
  has_boundary: boolean; boundary: GeoJsonGeometry | null;
}
export interface GeoJsonGeometry { type: "Polygon" | "MultiPolygon"; coordinates: unknown }
export interface Specialty { id: number; name: string; active: number }
export interface Doctor {
  id: number; name: string; hospital_id: number; specialty_id: number; phone: string | null; active: number;
  hospital: string; specialty: string;
}
export interface Partner { id: number; name: string; contact: string | null; active: number }

export interface Rules {
  sla: Record<Priority, { assign_min: number; on_scene_min: number }>;
  dispatch: {
    accept_timeout_sec: number; min_bikes_per_area: number; auto_reassign: number;
    duplicate_radius_m: number; duplicate_window_min: number;
    hospital_response_timeout_min: number; bed_stale_min: number;
    max_open_sos_per_install: number; max_sos_per_hour_per_install: number;
    /** Seconds a new case waits for the doctor before it goes to dispatch. 0 = no doctor step. */
    doctor_decision_timeout_sec: number;
  };
  /** Suggested priority per emergency type code. */
  priority: Record<string, Priority>;
}
export type AnnouncementAudience = "USER_APP" | "BIKE" | "AMBULANCE";
/** A message the admin sent to the field apps. */
export interface Announcement {
  id: number; title: string; body: string; audiences: AnnouncementAudience[]; created_at: string; created_by: string;
  withdrawn_at: string | null; withdrawn_by: string | null; active: boolean;
}
export interface AppInstall {
  id: number; name: string; created_at: string; last_seen_at: string | null; sos_count: number; blocked: boolean; blocked_at: string | null; blocked_by: string | null;
}
export interface AlertSetting {
  alert_type: string; enabled: boolean; roles: string[]; escalate_after_minutes: number; escalate_to_roles: string[];
}

export type AlertSeverity = "INFO" | "WARNING" | "CRITICAL";
export interface AlertItem {
  id: number;
  alert_type: string;
  case_id: number | null;
  case_code: string | null;
  /** For RESPONDER_SOS: the SOS id (POST /sos/{id}/resolve). */
  stage: number;
  area: string | null;
  severity: AlertSeverity;
  message: string;
  roles: string[];
  created_at: string;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
  resolved_at: string | null;
  escalation_level: number;
  escalated_at: string | null;
  open: boolean;
}

export interface AdminUser {
  id: number; username: string; display_name: string; role: Role; active: boolean;
  responder_id: number | null; hospital_id: number | null; must_change_password: boolean;
  created_at: string; last_login_at: string | null;
}

/** A person who rides a bike and signs in to the biker app with a phone code. user_id: the bike's own account. */
export interface Rider {
  id: number; name: string; phone: string; responder_id: number; responder_code: string; active: number;
  last_login_at: string | null; user_id: number | null; crew_role: CrewRole;
  id_type: IdType | null; id_number: string | null; licence_no: string | null; licence_expiry: string | null;
  /** What must still be entered before this person can check in or go online. */
  missing_details: string[];
  /** When they last added a photo in their app (null: none). Fetched from /admin/riders/{id}/photo. */
  photo_at: string | null;
}

export type IdType = "AADHAAR" | "PAN" | "VOTER_ID" | "PASSPORT";

export interface AttendanceSide { at: string; lat: number | null; lng: number | null; accuracy_m: number | null; distance_km: number | null }

/** One period on duty of a vehicle, from going online to going offline (GET /duty). */
export interface DutyRecord {
  id: number; responder_id: number; responder_code: string; responder_type: "BIKE" | "AMBULANCE"; area: string;
  rider_id: number | null; person: string | null; crew_role: CrewRole | null; day: string;
  start: AttendanceSide & { by: string }; end: (AttendanceSide & { by: string }) | null;
  open: boolean; hours: number; end_reason: string | null; note: string | null;
}

/** One person's working day (GET /attendance). */
export interface AttendanceRecord {
  id: number; rider_id: number; name: string; crew_role: CrewRole; responder_id: number; responder_code: string;
  operator: string; partner_name: string | null; area: string; day: string;
  check_in: AttendanceSide; check_out: AttendanceSide | null; open: boolean; hours: number | null;
  flags: string[]; needs_review: boolean;
  review: "APPROVED" | "REJECTED" | null; review_note: string | null; reviewed_by: string | null; reviewed_at: string | null;
}

/** What one day present is worth for a role, from `from_day` until its next rate starts (GET /pay/rates). */
export interface PayRate { crew_role: CrewRole; from_day: string; rate_inr: number; set_by: string; set_at: string }

/** The weekly bonus for a good average rating, from the week starting `from_week` (GET /pay/bonus). */
export interface PayBonus { from_week: string; bonus_inr: number; set_by: string; set_at: string }

/** Weekly pay per person (GET /pay/week). `pay_inr` is null while a rate it needs is not set. */
export interface PayWeek {
  from: string; to: string; ended: boolean; total_inr: number; missing_rates: CrewRole[];
  /** The bonus amount of this week; null when none was ever set for it. */
  bonus_inr: number | null; bonus_min_rating: number;
  people: (AttendanceWeek["people"][number] & {
    lines: { crew_role: CrewRole; rate_inr: number | null; days: number }[];
    pay_inr: number | null; bonus_earned: boolean; bonus_inr: number; rating: number | null; rated_cases: number;
  })[];
}

/** Days and hours per person, Monday to Sunday (GET /attendance/week). */
export interface AttendanceWeek {
  from: string; to: string; days: string[];
  people: {
    rider_id: number; name: string; crew_role: CrewRole; active: number; responder_code: string; operator: string; partner_name: string | null;
    days: string[]; days_present: number; hours: number; to_review: number; rejected: number;
  }[];
}

/** One line of the admin's patient records (GET /records). */
export interface RecordRow {
  id: number; code: string; status: Status; priority: Priority; source: "APP" | "CALL"; created_at: string; closed_at: string | null;
  outcome: string | null; description: string; emergency_type: string | null; emergency: string | null;
  patient_name: string | null; patient_age: number | null; patient_age_approx: number | null; patient_sex: "M" | "F" | "OTHER" | null;
  patient_phone: string | null; caller_name: string | null; caller_phone: string | null; area: string | null; ward: string | null;
  bike_code: string | null; ambulance_code: string | null; hospital_name: string | null;
  /** "Name (Role)" for staff, "Name (bike rider)" for the people on the vehicles that served the patient. */
  handled_by: string[];
}
export interface RecordList { total: number; page: number; page_size: number; items: RecordRow[]; filters: Record<string, string | null> }

/** Someone who did something on a request, and what (GET /records/{id}). */
export interface RecordHandler { actor: string; role: string; name: string; did: string[]; first_at: string; last_at: string }
export interface RecordVehicle {
  code: string; type: "BIKE" | "AMBULANCE"; assigned_at: string; released_at: string | null;
  /** True for the vehicle that stayed on the request (served the patient); false for one that was offered and did not take it. */
  stayed: boolean; people: string[];
}
/** One whole patient record: the request as staff see it, with the chat, the vehicles and everyone who handled it. */
export type PatientRecord = Case & { emergency: string | null; handlers: RecordHandler[]; vehicles: RecordVehicle[]; chat: ChatMessage[] };

/** RIDER rides a bike; DRIVER and PARAMEDIC work on an ambulance. */
export type CrewRole = "RIDER" | "DRIVER" | "PARAMEDIC";

/** The three shifts of the Rules page; a night shift belongs to the day it starts. */
export type ShiftNo = 1 | 2 | 3;
export interface RosterShift { n: ShiftNo; name: string; start: number; end: number }

/** A person as the roster shows them (no ID numbers; only what is still missing before they can check in). */
export interface RosterPerson {
  rider_id: number; name: string; crew_role: CrewRole; active: number; responder_id: number; responder_code: string;
  responder_type: "BIKE" | "AMBULANCE"; operator: string; partner_name: string | null; area: string; missing_details: string[];
}

/** The shift plan of one Monday-to-Sunday week (GET /roster/week). */
export interface RosterWeek {
  from: string; to: string; days: string[]; today: string; shifts: RosterShift[]; min_bikes_per_area: number;
  people: (RosterPerson & { plan: Record<string, ShiftNo[]> })[];
  /** Per day, per shift number: bikes and ambulances planned, and the areas with fewer bikes than the minimum. */
  cover: Record<string, Record<string, { bikes: number; ambulances: number; short: { area: string; have: number; need: number }[] }>>;
  /** Per day, the shifts that are over and can no longer change. */
  over: Record<string, ShiftNo[]>;
}

/** The shift running now compared with check-ins, and who is planned next (GET /roster/now). */
export interface RosterNow {
  day: string; shift: RosterShift; starts: string; ends: string; late_after_min: number;
  planned: (RosterPerson & { status: "CHECKED_IN" | "CHECKED_OUT" | "LATE" | "DUE"; since: string | null })[];
  unplanned: (RosterPerson & { since: string })[];
  next: { day: string; shift: RosterShift; starts: string; planned: RosterPerson[] };
}

export type Readiness = "READY" | "READY_WITH_WARNINGS" | "NOT_READY";

/** An ambulance crew member's shift, with their latest vehicle check (GET /crew/shifts). */
export interface CrewShift {
  id: number; rider_id: number; responder_id: number; responder_code: string; crew_name: string; crew_role: CrewRole;
  started_at: string; ended_at: string | null; end_reason: string | null; odometer_start_km: number | null; odometer_end_km: number | null;
  open: boolean;
  checklist: { id: number; readiness: Readiness; problems: string[]; submitted_at: string } | null;
}

export interface AuditRow {
  id: number; at: string; actor: string; entity: string; entity_id: string | null; action: string;
  before: Record<string, unknown> | null; after: Record<string, unknown> | null;
}

// ---------------------------------------------------------------- reports and the audit log

export interface ReportColumn { key: string; label: string; link?: "case" }
export interface ReportTable {
  name: string; title: string; columns: ReportColumn[];
  rows: Record<string, string | number | null>[];
}
export interface ReportFilters { from: string; to: string; division_id: number | null; area_id: number | null; priority: Priority | null }
export interface Report {
  report: string; title: string; filters: ReportFilters; generated_at: string; notes: string[]; tables: ReportTable[];
}

export type AuditType =
  | "CASE_EVENT" | "CONFIG_CHANGE" | "LOGIN" | "LOGIN_FAILED" | "ALERT_ESCALATED" | "ALERT_ACKNOWLEDGED" | "REPORT_EXPORT" | "PATIENT_ACCESS";
export interface AuditItem {
  at: string; type: AuditType; actor: string; case_id: number | null; case_code: string | null; summary: string;
  detail: Record<string, unknown>;
}
export interface AuditFeed { items: AuditItem[]; total: number; page: number; page_size: number; pages: number }
