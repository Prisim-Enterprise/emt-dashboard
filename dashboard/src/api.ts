import { getToken, logout } from "./auth";
import type { Area, Case, Hospital, Priority, Responder, Stats, Status } from "./types";

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = getToken();
  const res = await fetch(`/api${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) logout("Your session has ended or expired. Please sign in again.");
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(detail, res.status); // a 403 carries the server's own wording
  }
  return res.json() as Promise<T>;
}

const get = <T>(p: string) => req<T>("GET", p);
const post = <T>(p: string, b: unknown = {}) => req<T>("POST", p, b);

export const api = {
  cases: () => get<Case[]>("/cases?scope=active"),
  case: (id: number) => get<Case>(`/cases/${id}`),
  candidates: (id: number, type: "BIKE" | "AMBULANCE") => get<Responder[]>(`/cases/${id}/candidates?type=${type}`),
  responders: () => get<Responder[]>("/responders"),
  hospitals: () => get<Hospital[]>("/hospitals"),
  areas: () => get<Area[]>("/areas"),
  stats: () => get<Stats>("/stats"),

  createCase: (b: {
    lat: number; lng: number; description: string; caller_name?: string; caller_phone?: string;
    source: "CALL" | "APP"; priority?: Priority;
  }) => post<Case>("/cases", b),
  triage: (id: number, priority: Priority) => post<Case>(`/cases/${id}/triage`, { priority }),
  assignBike: (id: number, responder_id?: number) => post<Case>(`/cases/${id}/assign-bike`, { responder_id }),
  requestAmbulance: (id: number) => post<Case>(`/cases/${id}/request-ambulance`),
  assignAmbulance: (id: number, responder_id?: number, hospital_id?: number) =>
    post<Case>(`/cases/${id}/assign-ambulance`, { responder_id, hospital_id }),
  assignHospital: (id: number, hospital_id: number) => post<Case>(`/cases/${id}/assign-hospital`, { hospital_id }),
  transition: (id: number, to: Status, note?: string) => post<Case>(`/cases/${id}/transition`, { to, note }),
};
