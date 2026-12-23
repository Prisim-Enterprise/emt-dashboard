import { getToken, logout, markMustChangePassword } from "./auth";
import { API_BASE } from "./config";
import type { AlertItem, AuditFeed, BodyFinding, BodyRegion, Report, Area, Case, ChatMessage, ChatThread, HistoryItem, Hospital, HospitalOptions, NearbyCase, PatientInput, Priority, Responder, Stats, Status } from "./types";

export class ApiError extends Error {
  /** `outcomeUnknown`: the connection dropped while the server was saving, so the change may or may not be recorded. Never retry blindly. */
  constructor(message: string, readonly status: number, readonly fields: Record<string, string> = {}, readonly outcomeUnknown = false) {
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

const ENDED = "Your session has ended or expired. Please sign in again.";
let checking: Promise<void> | null = null;

/** A request was refused as not signed in. One refusal does not end the session: the server is asked once more who this
 *  token is, and the user is signed out only if that is refused too. A request sent with an older token (from before a new
 *  sign-in in this tab) is ignored. */
function unauthorized(usedToken: string | null): void {
  if (!usedToken || usedToken !== getToken() || checking) return;
  checking = (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/me`, { headers: { Authorization: `Bearer ${usedToken}` } });
      if (res.status === 401 && getToken() === usedToken) {
        // The server says which it was (expired, not valid on the server, account no longer active): show it.
        let why = "";
        try { const j = await res.json(); if (typeof j.detail === "string") why = j.detail; } catch { /* no reason given */ }
        logout(why ? `${ENDED} (${why}.)` : ENDED);
      }
    } catch {
      /* the network failed: that is not a sign-out */
    } finally {
      checking = null;
    }
  })();
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = getToken();
  const res = await fetch(`${API_BASE}/api${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) unauthorized(token);
  if (res.status === 403 && res.headers.get("X-Must-Change-Password")) markMustChangePassword(); // an admin reset it mid-session
  if (!res.ok) {
    let detail = res.statusText;
    let fields: Record<string, string> = {};
    let outcomeUnknown = false;
    try {
      const j = await res.json();
      outcomeUnknown = j.outcome_unknown === true;
      if (typeof j.detail === "string") detail = j.detail;
      else {
        fields = fieldErrors(j.detail);
        detail = Object.entries(fields).map(([k, v]) => `${k}: ${v}`).join("; ") || JSON.stringify(j.detail);
      }
    } catch {
      /* keep statusText */
    }
    throw new ApiError(detail, res.status, fields, outcomeUnknown); // a 403 carries the server's own wording
  }
  return res.json() as Promise<T>;
}

/** Downloads a CSV the server builds (needs the token, so it is fetched and saved rather than linked). */
async function download(path: string): Promise<void> {
  const token = getToken();
  const res = await fetch(`${API_BASE}/api${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (res.status === 401) unauthorized(token);
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); if (typeof j.detail === "string") detail = j.detail; } catch { /* keep statusText */ }
    throw new ApiError(detail, res.status);
  }
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? "export.csv";
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** A file the server only gives with the token (a caller's photo), as a temporary object URL. Revoke it when done. */
export async function blobUrl(path: string): Promise<string> {
  const token = getToken();
  const res = await fetch(`${API_BASE}/api${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (res.status === 401) unauthorized(token);
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); if (typeof j.detail === "string") detail = j.detail; } catch { /* keep statusText */ }
    throw new ApiError(detail, res.status); // the server's own reason, so a missing file reads differently from storage being down
  }
  return URL.createObjectURL(await res.blob());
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

const query = (params: Record<string, string | number | null | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  const text = q.toString();
  return text ? `?${text}` : "";
};

/** Patient records (admin only). The CSV is built by the server and logged there. */
export const recordsApi = {
  csv: (params: Record<string, string | number | null | undefined>) => download(`/records/export${query(params)}`),
};

export const reportsApi = {
  get: (name: string, params: Record<string, string | number | null | undefined>) => get<Report>(`/reports/${name}${query(params)}`),
  csv: (name: string, params: Record<string, string | number | null | undefined>) => download(`/reports/${name}${query({ ...params, format: "csv" })}`),
  audit: (params: Record<string, string | number | null | undefined>) => get<AuditFeed>(`/audit-log${query(params)}`),
  auditCsv: (params: Record<string, string | number | null | undefined>) => download(`/audit-log${query({ ...params, format: "csv" })}`),
};

export const api = {
  cases: () => get<Case[]>("/cases?scope=active"),
  callerCancelled: () => get<Case[]>("/cases?scope=caller_cancelled"),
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
    source: "CALL" | "APP"; priority?: Priority; emergency_type?: string;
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
  bodyMark: (id: number, b: { region: BodyRegion; finding: BodyFinding; note?: string }) => post<Case>(`/cases/${id}/body-marks`, b),
  removeBodyMark: (id: number, markId: number) => req<Case>("DELETE", `/cases/${id}/body-marks/${markId}`),
  treatment: (id: number, status: string, text?: string) => post<Case>(`/cases/${id}/treatment`, { status, text }),
  chat: (id: number) => get<ChatThread>(`/cases/${id}/chat`),
  chatPost: (id: number, text: string) => post<ChatMessage>(`/cases/${id}/chat`, { text }),
  chatCall: (id: number, b: { who: string; outcome: string; note?: string }) => post<ChatMessage>(`/cases/${id}/chat/call`, b),
  chatRead: (id: number) => post<{ last_read_id: number }>(`/cases/${id}/chat/read`),
  chatUnread: () => get<Record<string, number>>("/chat/unread"),
  history: (id: number) => get<HistoryItem[]>(`/cases/${id}/history`),
  triage: (id: number, priority: Priority) => post<Case>(`/cases/${id}/triage`, { priority }),
  doctorDecision: (id: number, vehicle: "BIKE" | "AMBULANCE", priority: Priority, note?: string) =>
    post<Case>(`/cases/${id}/doctor-decision`, { vehicle, priority, note }),
  reassign: (id: number) => post<Case>(`/cases/${id}/reassign`),
  assignBike: (id: number, responder_id?: number) => post<Case>(`/cases/${id}/assign-bike`, { responder_id }),
  requestAmbulance: (id: number) => post<Case>(`/cases/${id}/request-ambulance`),
  assignAmbulance: (id: number, responder_id?: number, hospital_id?: number) =>
    post<Case>(`/cases/${id}/assign-ambulance`, { responder_id, hospital_id }),
  assignHospital: (id: number, hospital_id: number) => post<Case>(`/cases/${id}/assign-hospital`, { hospital_id }),
  transition: (id: number, to: Status, note?: string) => post<Case>(`/cases/${id}/transition`, { to, note }),
};
