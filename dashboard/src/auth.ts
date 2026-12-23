import { useSyncExternalStore } from "react";
import { API_BASE } from "./config";
import type { Me, Role, Status } from "./types";

// The session lives in memory and is mirrored to sessionStorage (so a page reload keeps you signed in, but a
// closed tab or browser does not). Never localStorage: it outlives the tab and is readable by every page script.
const KEY = "emt.session";

/** Field-app accounts. They exist for the mobile apps and are refused here. */
const DEVICE_ROLES: Role[] = ["USER_APP", "RESPONDER", "HOSPITAL"];

export const ROLE_LABEL: Record<Role, string> = {
  ADMIN: "Admin", DISPATCH: "Dispatch", OPERATIONS: "Operations", DOCTOR: "Doctor", AUDITOR: "Auditor",
  USER_APP: "User app", RESPONDER: "Responder", HOSPITAL: "Hospital",
};

export interface Session {
  token: string;
  expiresAt: number; // ms since epoch
  user: Me;
}
interface State {
  session: Session | null;
  notice: string | null; // why the user was sent back to the login screen
}

export class LoginError extends Error {
  constructor(message: string, readonly kind: "credentials" | "locked" | "field-app" | "network" | "other" = "other") {
    super(message);
  }
}

function restore(): Session | null {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return null;
    const s = JSON.parse(raw) as Session;
    if (!s.token || !s.user || !Array.isArray(s.user.permissions) || s.expiresAt <= Date.now()) {
      sessionStorage.removeItem(KEY);
      return null;
    }
    return s;
  } catch {
    sessionStorage.removeItem(KEY);
    return null;
  }
}

let state: State = { session: restore(), notice: null };
const listeners = new Set<() => void>();
let expiryTimer: number | undefined;

function set(next: State) {
  state = next;
  window.clearTimeout(expiryTimer);
  if (state.session) {
    // Sign out the moment the 12-hour token runs out, rather than at the next failed request.
    const ms = Math.max(0, state.session.expiresAt - Date.now());
    expiryTimer = window.setTimeout(() => logout("Your session expired. Please sign in again."), ms);
  }
  listeners.forEach((l) => l());
}
set(state); // arm the timer for a session restored from sessionStorage
// Timers stand still while a computer sleeps, so the session's end is also checked whenever the tab is looked at again.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state.session && state.session.expiresAt <= Date.now()) logout("Your session expired. Please sign in again.");
});

export function getToken(): string | null {
  return state.session?.token ?? null;
}

/** Clears the token everywhere and returns to the login screen. Safe to call more than once. */
export function logout(notice: string | null = null): void {
  sessionStorage.removeItem(KEY);
  if (state.session || notice !== state.notice) set({ session: null, notice });
}

/** The person chose to sign out: the server ends the token at once (so a copy of it is useless), then the session is cleared.
 * Does not wait for the answer; with no connection the token still runs out at its expiry. */
export function signOut(): void {
  const token = getToken();
  if (token) {
    fetch(`${API_BASE}/api/auth/logout`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, keepalive: true }).catch(() => {});
  }
  logout();
}

export async function login(username: string, password: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: username.trim(), password }),
    });
  } catch {
    throw new LoginError("Cannot reach the server. Check your connection and try again.", "network");
  }
  const body = await res.json().catch(() => ({}) as Record<string, unknown>);
  if (res.status === 401) throw new LoginError("Wrong username or password.", "credentials");
  if (res.status === 429) {
    const detail = typeof body.detail === "string" ? body.detail : "Too many failed logins. Try again in a few minutes.";
    throw new LoginError(detail, "locked");
  }
  if (res.status === 422) throw new LoginError("Enter your username and password.", "credentials");
  if (res.status >= 500) throw new LoginError("The server is not responding. Try again shortly.", "network");
  if (!res.ok) throw new LoginError(typeof body.detail === "string" ? body.detail : `Sign-in failed (${res.status}).`);

  const { access_token, expires_at, user, must_change_password } = body as {
    access_token: string; expires_at: string; user: Me; must_change_password?: boolean;
  };
  // When a change is required the session still starts, but the app shows only the change-password screen
  // (the server refuses every other call until it succeeds).
  if (must_change_password) user.must_change_password = true;
  if (DEVICE_ROLES.includes(user.role)) {
    // The token is simply dropped; nothing is stored.
    throw new LoginError("This account is for the field app. It can't be used in the dashboard.", "field-app");
  }
  const session: Session = { token: access_token, expiresAt: Date.parse(expires_at), user };
  sessionStorage.setItem(KEY, JSON.stringify(session));
  set({ session, notice: null });
}

/** Replace the signed-in user's details (after a password change, say) without touching the token. */
export function updateUser(user: Me): void {
  if (!state.session) return;
  const session = { ...state.session, user };
  sessionStorage.setItem(KEY, JSON.stringify(session));
  set({ session, notice: state.notice });
}

/** The server says this account must change its password: show the change-password screen. */
export function markMustChangePassword(): void {
  if (state.session && !state.session.user.must_change_password) {
    updateUser({ ...state.session.user, must_change_password: true });
  }
}

export function useSession(): State {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => state,
  );
}

// ---------------------------------------------------------------- permissions (from /api/me, never a copy of the role table)

export function can(user: Me, permission: string): boolean {
  return user.permissions.includes("*") || user.permissions.includes(permission);
}

/** Whether this user may move a case to `to` by hand (the server still checks the lifecycle). */
export function canMoveTo(user: Me, to: Status): boolean {
  if (can(user, "cases.transition.any")) return true;
  return can(user, "cases.transition.handover_close") && (to === "HANDED_OVER" || to === "CLOSED");
}
