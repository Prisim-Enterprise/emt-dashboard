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
}

export interface Case {
  id: number;
  code: string;
  status: Status;
  priority: Priority;
  source: "APP" | "CALL";
  caller_name: string | null;
  caller_phone: string | null;
  description: string;
  lat: number;
  lng: number;
  area: string | null;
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
  needs_dispatcher: boolean;
  sla: Sla;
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
}

export interface Hospital {
  id: number;
  name: string;
  area: string;
  lat: number;
  lng: number;
  beds_available: number;
  specialties: string;
}

export interface Area {
  id: number;
  name: string;
  division: string;
  lat: number;
  lng: number;
  bikes_available: number;
  bikes_total: number;
  coverage_gap: boolean;
}

type Counts = Record<"AVAILABLE" | "BUSY" | "OFFLINE", number>;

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
