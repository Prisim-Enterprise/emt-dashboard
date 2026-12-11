import { getToken, logout, markMustChangePassword } from "./auth";
import type { AlertItem, Area, Case, ChatMessage, ChatThread, HistoryItem, Hospital, HospitalOptions, NearbyCase, PatientInput, Priority, Responder, Stats, Status } from "./types";

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly fields: Record<string, string> = {}) {
    super(message);
  }
}

/** FastAPI sends validation errors (422) as [{loc: ["body", "name"], msg}]. Map them to {field: message}. */
function fieldErrors(detail: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (Array.isArray(detail)) {
    for (const d of detail) {
      const loc = Array.isArray(d?.loc) ? d.loc : [];
      const field = String(loc[loc.length - 1] ?? "");
      if (field && field !== "body" && !(field in out)) out[field] = String(d.msg ?? "Invalid value").replace(/^Value error, /, "");
    }
  }
  return out;
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = getToken();
  const res = await fetch(`/api${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) logout("Your session has ended or expired. Please sign in again.");
  if (res.status === 403 && res.headers.get("X-Must-Change-Password")) markMustChangePassword(); // an admin reset it mid-session
  if (!res.ok) {
    let detail = res.statusText;
    let fields: Record<string, string> = {};
    try {
      const j = await res.json();
      if (typeof j.detail === "string") detail = j.detail;
      else {
        fields = fieldErrors(j.detail);
        detail = Object.entries(fields).map(([k, v]) => `${k}: ${v}`).join("; ") || JSON.stringify(j.detail);
      }
    } catch {
      /* keep statusText */
    }
    throw new ApiError(detail, res.status, fields); // a 403 carries the server's own wording
  }
  return res.json() as Promise<T>;
}

const get = <T>(p: string) => req<T>("GET", p);
const post = <T>(p: string, b: unknown = {}) => req<T>("POST", p, b);

/** Plain verbs for the admin screens: paths are relative to /api. */
export const http = {
  get,
  post,
  patch: <T>(p: string, b: unknown) => req<T>("PATCH", p, b),
  put: <T>(p: string, b: unknown) => req<T>("PUT", p, b),
};

export const api = {
  cases: () => get<Case[]>("/cases?scope=active"),
  case: (id: number) => get<Case>(`/cases/${id}`),
  candidates: (id: number, type: "BIKE" | "AMBULANCE") => get<Responder[]>(`/cases/${id}/candidates?type=${type}`),
  alerts: () => get<AlertItem[]>("/alerts"),
  caseAlerts: (id: number) => get<AlertItem[]>(`/cases/${id}/alerts`),
  ackAlert: (id: number) => post<AlertItem>(`/alerts/${id}/acknowledge`),
  responders: () => get<Responder[]>("/responders"),
  hospitals: () => get<Hospital[]>("/hospitals"),
  areas: () => get<Area[]>("/areas"),
  stats: () => get<Stats>("/stats"),

  createCase: (b: {
    lat: number; lng: number; description: string; caller_name?: string; caller_phone?: string;
    source: "CALL" | "APP"; priority?: Priority;
  }) => post<Case>("/cases", b),
  nearby: (lat: number, lng: number) => get<NearbyCase[]>(`/cases/nearby?lat=${lat}&lng=${lng}`),
  merge: (id: number, into_case_id: number, raise_priority = false) =>
    post<Case>(`/cases/${id}/merge`, { into_case_id, raise_priority }),
  notDuplicate: (id: number, otherId: number) => post<Case>(`/cases/${id}/duplicates/${otherId}/dismiss`),
  addCaller: (id: number, b: { caller_name?: string; caller_phone?: string; description?: string }) =>
    post<Case>(`/cases/${id}/callers`, b),
  hospitalOptions: (id: number) => get<HospitalOptions>(`/cases/${id}/hospital-options`),
  clinical: (id: number, b: { needed_specialty_id?: number | null; assessment_note?: string }) => post<Case>(`/cases/${id}/clinical`, b),
  close: (id: number, outcome: string, outcome_note?: string, note?: string) =>
    post<Case>(`/cases/${id}/transition`, { to: "CLOSED", outcome, outcome_note, note }),
  feedback: (id: number, rating: number, comment?: string) => post<Case>(`/cases/${id}/feedback`, { rating, comment }),
  patient: (id: number, b: PatientInput) => post<Case>(`/cases/${id}/patient`, b),
  guidance: (id: number, text: string) => post<Case>(`/cases/${id}/guidance`, { text }),
  treatment: (id: number, status: string, text?: string) => post<Case>(`/cases/${id}/treatment`, { status, text }),
  chat: (id: number) => get<ChatThread>(`/cases/${id}/chat`),
  chatPost: (id: number, text: string) => post<ChatMessage>(`/cases/${id}/chat`, { text }),
  chatCall: (id: number, b: { who: string; outcome: string; note?: string }) => post<ChatMessage>(`/cases/${id}/chat/call`, b),
  chatRead: (id: number) => post<{ last_read_id: number }>(`/cases/${id}/chat/read`),
  chatUnread: () => get<Record<string, number>>("/chat/unread"),
  history: (id: number) => get<HistoryItem[]>(`/cases/${id}/history`),
  triage: (id: number, priority: Priority) => post<Case>(`/cases/${id}/triage`, { priority }),
  reassign: (id: number) => post<Case>(`/cases/${id}/reassign`),
  assignBike: (id: number, responder_id?: number) => post<Case>(`/cases/${id}/assign-bike`, { responder_id }),
  requestAmbulance: (id: number) => post<Case>(`/cases/${id}/request-ambulance`),
  assignAmbulance: (id: number, responder_id?: number, hospital_id?: number) =>
    post<Case>(`/cases/${id}/assign-ambulance`, { responder_id, hospital_id }),
  assignHospital: (id: number, hospital_id: number) => post<Case>(`/cases/${id}/assign-hospital`, { hospital_id }),
  transition: (id: number, to: Status, note?: string) => post<Case>(`/cases/${id}/transition`, { to, note }),
};
