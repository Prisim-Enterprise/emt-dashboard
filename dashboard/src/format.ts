import type { Priority, Status } from "./types";

/** Display copy of backend/app/emergency.py (the API also serves the list in GET /api/meta). */
export const EMERGENCY_LABEL: Record<string, string> = {
  NOT_BREATHING: "Not breathing", BREATHING_DIFFICULTY: "Breathing difficulty", UNCONSCIOUS: "Unconscious", CHEST_PAIN: "Chest pain",
  SEVERE_BLEEDING: "Severe bleeding", ROAD_ACCIDENT: "Road accident", STROKE_SIGNS: "Stroke signs", SEIZURE: "Seizure", BURNS: "Burns",
  PREGNANCY: "Pregnancy / childbirth", FALL_INJURY: "Fall / injury", OTHER: "Other",
};

export const STATUS_LABEL: Record<Status, string> = {
  NEW: "New SOS",
  TRIAGED: "Triaged",
  BIKE_ASSIGNED: "Bike assigned",
  BIKE_EN_ROUTE: "Bike en route",
  BIKE_ON_SCENE: "Bike on scene",
  AMBULANCE_REQUESTED: "Ambulance needed",
  AMBULANCE_ASSIGNED: "Ambulance assigned",
  AMBULANCE_EN_ROUTE: "Ambulance en route",
  PATIENT_PICKED_UP: "To hospital",
  AT_HOSPITAL: "At hospital",
  HANDED_OVER: "Handed over",
  CLOSED: "Closed",
  CLOSED_NO_TRANSPORT: "Closed, no transport",
  CANCELLED: "Cancelled",
  DUPLICATE: "Duplicate",
};

export const PRIORITY_RANK: Record<Priority, number> = { CRITICAL: 0, HIGH: 1, NORMAL: 2 };

/** Minutes since an ISO timestamp, as m:ss, for live timers. */
export function since(iso: string, now: number): string {
  const s = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

/** A request's clock: it runs from the SOS while the request is open and stops at the moment it was closed or cancelled. */
export function caseClock(c: { created_at: string; closed_at?: string | null }, now: number): string {
  return since(c.created_at, c.closed_at ? Date.parse(c.closed_at) : now);
}

export function minutesSince(iso: string, now: number): number {
  return (now - Date.parse(iso)) / 60000;
}

export function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function actorLabel(actor: string): string {
  const [role, who] = actor.split(":");
  // Actors look like "dispatcher:asha", "bike:B-JAY-1", "hospital:hosp-6" (kind from the login, then who).
  const names: Record<string, string> = {
    system: "System", admin: "Admin", dispatcher: "Dispatcher", operations: "Operations", doctor: "Doctor", auditor: "Auditor",
    "user-app": "User app", bike: "Bike", ambulance: "Ambulance", hospital: "Hospital",
    // Older events written before accounts existed:
    "auto-dispatcher": "Auto-dispatch (sim)", "hospital-portal": "Hospital",
  };
  return who ? `${names[role] ?? role} ${who}` : names[role] ?? role;
}

/** "12 min", "3 h 5 min" for an age given in minutes. */
export function ageLabel(min: number | null | undefined): string {
  if (min == null) return "unknown";
  if (min < 1) return "just now";
  if (min < 60) return `${Math.round(min)} min`;
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

export const OUTCOME_LABEL: Record<string, string> = {
  TREATED_ON_SCENE: "Treated on scene",
  TRANSPORTED_ADMITTED: "Transported and admitted",
  TRANSPORTED_DISCHARGED: "Transported and discharged",
  REFERRED: "Referred",
  REFUSED_CARE: "Refused care",
  DECEASED: "Deceased",
  OTHER: "Other",
};

export const TREATMENT_LABEL: Record<string, string> = {
  UNDER_TREATMENT: "Under treatment", ADMITTED: "Admitted", ICU: "In ICU", REFERRED: "Referred", DISCHARGED: "Discharged",
};

export const AVPU_LABEL: Record<string, string> = { A: "Alert", V: "Responds to voice", P: "Responds to pain", U: "Unresponsive" };
export const SEX_LABEL: Record<string, string> = { M: "Male", F: "Female", OTHER: "Other" };

export const DECLINE_LABEL: Record<string, string> = { NO_BEDS: "no beds", NO_SPECIALIST: "no specialist available", OTHER: "other reason" };
