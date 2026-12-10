import { minutesSince } from "./format";
import type { Case, Status } from "./types";

// Copy of backend/app/state_machine.py TRANSITIONS, used only to offer manual overrides.
// The backend is the authority and rejects anything not allowed.
export const TRANSITIONS: Partial<Record<Status, Status[]>> = {
  NEW: ["TRIAGED", "CANCELLED", "DUPLICATE"],
  TRIAGED: ["BIKE_ASSIGNED", "AMBULANCE_REQUESTED", "CANCELLED", "DUPLICATE"],
  BIKE_ASSIGNED: ["BIKE_EN_ROUTE", "TRIAGED", "CANCELLED", "DUPLICATE"],
  BIKE_EN_ROUTE: ["BIKE_ON_SCENE", "CANCELLED", "DUPLICATE"],
  BIKE_ON_SCENE: ["AMBULANCE_REQUESTED", "CLOSED_NO_TRANSPORT"],
  AMBULANCE_REQUESTED: ["AMBULANCE_ASSIGNED", "CANCELLED", "DUPLICATE"],
  AMBULANCE_ASSIGNED: ["AMBULANCE_EN_ROUTE", "AMBULANCE_REQUESTED", "CANCELLED", "DUPLICATE"],
  AMBULANCE_EN_ROUTE: ["PATIENT_PICKED_UP", "CANCELLED"],
  PATIENT_PICKED_UP: ["AT_HOSPITAL"],
  AT_HOSPITAL: ["HANDED_OVER"],
  HANDED_OVER: ["CLOSED"],
};

// These need a responder or priority, so they have their own buttons instead of the override menu.
const DEDICATED: Status[] = ["TRIAGED", "BIKE_ASSIGNED", "AMBULANCE_ASSIGNED"];

export function overrideTargets(c: Case): Status[] {
  const next = TRANSITIONS[c.status] ?? [];
  return next.filter((s) => !DEDICATED.includes(s));
}

/** SLA figures that keep counting between server updates. */
export function liveSla(c: Case, now: number) {
  const s = c.sla;
  const assign = s.assigned_at ? s.assign_min : minutesSince(c.created_at, now);
  const onScene = s.on_scene_at ? s.on_scene_min : minutesSince(c.created_at, now);
  return {
    assign,
    onScene,
    assignDone: !!s.assigned_at,
    onSceneDone: !!s.on_scene_at,
    assignBreached: assign > s.assign_target_min,
    onSceneBreached: onScene > s.on_scene_target_min,
    assignTarget: s.assign_target_min,
    onSceneTarget: s.on_scene_target_min,
  };
}
