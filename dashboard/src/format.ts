import type { Priority, Status } from "./types";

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
