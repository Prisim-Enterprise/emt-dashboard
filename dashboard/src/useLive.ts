import { useCallback, useEffect, useRef, useState } from "react";
import { api, http } from "./api";
import { can, updateUser } from "./auth";
import { openLive, type LiveLink } from "./live";
import type { AlertItem, Area, Case, ChatMessage, CrewShift, Hospital, Me, Responder, Stats } from "./types";

type Msg =
  | { type: "case"; case: Case }
  | { type: "responder"; responder: Responder }
  | { type: "stats"; stats: Stats }
  | { type: "alert"; event: "created" | "updated" | "resolved"; alert: AlertItem }
  | { type: "config"; entity: string; action: string; id: number | string | null }
  | { type: "hospital"; hospital: Hospital }
  | { type: "chat"; case_id: number; message: ChatMessage }
  | { type: "crew_shift"; shift: CrewShift }
  | { type: "booking"; id: string }
  | { type: "patient" }
  | { type: "attendance"; id: number }
  | { type: "duty"; responder_id: number }
  | { type: "roster" }
  | { type: "reset" };

export interface Live {
  cases: Map<number, Case>;
  /** Requests the caller cancelled in the app lately: no longer active, but kept on the board so nobody wonders where they went. */
  cancelled: Map<number, Case>;
  responders: Map<number, Responder>;
  hospitals: Hospital[];
  areas: Area[];
  stats: Stats | null;
  /** Open alerts addressed to this user's role (empty for roles without alerts.view). */
  alerts: Map<number, AlertItem>;
  /** Apply an alert returned by an API call (for example after acknowledging) without waiting for the push. */
  applyAlert: (alert: AlertItem) => void;
  connected: boolean;
  /** Set when the server refuses the live feed for this account (no reconnecting). */
  liveError: string | null;
  lastCaseUpdate: Case | null;
  /** Bumps every time an admin changes master data or rules; screens that show it refetch when it changes. */
  configVersion: number;
  /** Bumps when a customer booking changes (created, paid, assigned, cancelled); the Bookings page refetches. */
  bookingsVersion: number;
  /** Bumps when a customer changes a family profile or a shared document; the Patients page refetches. */
  patientsVersion: number;
  /** Bumps when someone checks in or out, a record is reviewed, or a vehicle goes online or offline; the Attendance page refetches. */
  attendanceVersion: number;
  /** Unread chat messages per case id (only cases with some). */
  unread: Map<number, number>;
  /** The newest chat message pushed live. */
  lastChat: ChatMessage | null;
  /** Say that a case's chat thread is on screen (or not): messages arriving for it are then not counted as unread. */
  setChatVisible: (caseId: number, visible: boolean) => void;
}

const byId = <T extends { id: number }>(xs: T[]) => new Map(xs.map((x) => [x.id, x]));

/**
 * Loads what this user may see, then keeps it current from the push channel (live.ts: the API WebSocket locally, Supabase
 * Realtime when hosted). Reconnects with backoff.
 * It only asks for data the user's permissions cover, so a role with less access never triggers a 403.
 */
export type AlertHandler = (event: "created" | "updated" | "resolved", alert: AlertItem, previous?: AlertItem) => void;

export function useLive(user: Me, onAlert?: AlertHandler): Live {
  const [cases, setCases] = useState(new Map<number, Case>());
  const [cancelled, setCancelled] = useState(new Map<number, Case>());
  const [responders, setResponders] = useState(new Map<number, Responder>());
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [areas, setAreas] = useState<Area[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [alerts, setAlerts] = useState(new Map<number, AlertItem>());
  const alertsRef = useRef(alerts);
  alertsRef.current = alerts;
  const onAlertRef = useRef(onAlert);
  onAlertRef.current = onAlert;
  const [connected, setConnected] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [lastCaseUpdate, setLastCaseUpdate] = useState<Case | null>(null);
  const [configVersion, setConfigVersion] = useState(0);
  const [bookingsVersion, setBookingsVersion] = useState(0);
  const [patientsVersion, setPatientsVersion] = useState(0);
  const [attendanceVersion, setAttendanceVersion] = useState(0);
  const [unread, setUnread] = useState(new Map<number, number>());
  const [lastChat, setLastChat] = useState<ChatMessage | null>(null);
  const visibleChat = useRef<number | null>(null);
  const userActor = user.actor;
  const areasTimer = useRef<number | undefined>(undefined);
  const configTimer = useRef<number | undefined>(undefined);

  const seeCases = can(user, "cases.view");
  const seeOps = can(user, "ops.view"); // fleet, areas, KPIs
  const seeHospitals = can(user, "hospitals.view");
  const seeAlerts = can(user, "alerts.view");
  const seeChat = can(user, "chat.view");

  const loadAll = useCallback(async () => {
    const [c, cc, r, h, a, s, al, un] = await Promise.all([
      seeCases ? api.cases() : [],
      seeCases ? api.callerCancelled().catch(() => [] as Case[]) : [],
      seeOps ? api.responders() : [],
      seeHospitals ? api.hospitals() : [],
      seeOps ? api.areas() : [],
      seeOps ? api.stats() : null,
      seeAlerts ? api.alerts() : [],
      seeChat ? api.chatUnread() : ({} as Record<string, number>),
    ]);
    setUnread(new Map(Object.entries(un).map(([k, v]) => [Number(k), v])));
    setCases(byId(c));
    setCancelled(byId(cc));
    setResponders(byId(r));
    setHospitals(h);
    setAreas(a);
    setStats(s);
    setAlerts(byId(al));
  }, [seeCases, seeOps, seeHospitals, seeAlerts, seeChat]);

  useEffect(() => {
    let link: LiveLink | null = null;
    let retry = 0;
    let stopped = false;
    let timer: number | undefined;

    const connect = () => {
      link = openLive({
       onOpen: () => {
        retry = 0;
        setConnected(true);
        setLiveError(null);
        loadAll().catch(() => undefined); // catch up on anything missed while disconnected (a 401 logs out via api.ts)
        setBookingsVersion((v) => v + 1); // a booking made while disconnected: the list and its pop-up catch up too
       },
       onClose: (reason) => {
        setConnected(false);
        if (stopped) return;
        if (reason === "forbidden") {
          stopped = true; // retrying can't help: this role may not use the live feed
          setLiveError("Live updates are not available for your account.");
        } else {
          // The live feed refused the token: ask the API, which signs the user out only if the session has really ended.
          if (reason === "unauthorized") http.get("/me").catch(() => undefined);
          timer = window.setTimeout(connect, Math.min(1000 * 2 ** retry++, 10000));
        }
       },
       onMessage: (data) => {
        const msg = JSON.parse(data) as Msg;
        if (msg.type === "case") {
          setCases((prev) => {
            const next = new Map(prev);
            if (msg.case.is_active) next.set(msg.case.id, msg.case);
            else next.delete(msg.case.id);
            return next;
          });
          // A request its caller cancelled stays listed; anything else that changes it later (deleted, reopened) takes it off.
          setCancelled((prev) => {
            if (!msg.case.cancelled_by_caller && !prev.has(msg.case.id)) return prev;
            const next = new Map(prev);
            if (msg.case.cancelled_by_caller) next.set(msg.case.id, msg.case);
            else next.delete(msg.case.id);
            return next;
          });
          setLastCaseUpdate(msg.case);
        } else if (msg.type === "responder") {
          setResponders((prev) => new Map(prev).set(msg.responder.id, msg.responder));
        } else if (msg.type === "alert") {
          // Only recipients of this alert are sent it. Resolved alerts leave the open list.
          const previous = alertsRef.current.get(msg.alert.id);
          setAlerts((prev) => {
            const next = new Map(prev);
            if (msg.alert.open) next.set(msg.alert.id, msg.alert);
            else next.delete(msg.alert.id);
            return next;
          });
          onAlertRef.current?.(msg.event, msg.alert, previous);
        } else if (msg.type === "chat") {
          setLastChat(msg.message);
          // Someone else's message counts as unread unless that thread is open on screen right now.
          if (msg.message.sender_actor !== userActor && visibleChat.current !== msg.case_id) {
            setUnread((prev) => new Map(prev).set(msg.case_id, (prev.get(msg.case_id) ?? 0) + 1));
          }
        } else if (msg.type === "hospital") {
          // A hospital updated its own bed count.
          setHospitals((prev) => prev.map((h) => (h.id === msg.hospital.id ? { ...h, ...msg.hospital } : h)));
        } else if (msg.type === "stats") {
          setStats(msg.stats);
          // Bed counts and area coverage change with case progress; refresh them, at most once a second.
          window.clearTimeout(areasTimer.current);
          areasTimer.current = window.setTimeout(() => {
            if (seeOps) api.areas().then(setAreas).catch(() => undefined);
            if (seeHospitals) api.hospitals().then(setHospitals).catch(() => undefined);
          }, 1000);
        } else if (msg.type === "config") {
          // An admin changed master data: refetch what the map and dropdowns show, once, after a short pause
          // so a burst of edits causes one refresh. No page reload needed.
          // Role permissions changed: read this user's own permissions again, so menus and buttons follow without a new sign-in.
          if (msg.entity === "role_permission") http.get<Me>("/me").then(updateUser).catch(() => undefined);
          window.clearTimeout(configTimer.current);
          configTimer.current = window.setTimeout(() => {
            if (seeOps) api.responders().then((r) => setResponders(byId(r))).catch(() => undefined);
            if (seeOps) api.areas().then(setAreas).catch(() => undefined);
            if (seeHospitals) api.hospitals().then(setHospitals).catch(() => undefined);
            if (seeOps) api.stats().then(setStats).catch(() => undefined);
            setConfigVersion((v) => v + 1);
          }, 400);
        } else if (msg.type === "crew_shift") {
          // Ambulance crew went on or off duty or did a vehicle check: the screens that show it refetch.
          setConfigVersion((v) => v + 1);
        } else if (msg.type === "booking") {
          setBookingsVersion((v) => v + 1);
        } else if (msg.type === "patient") {
          setPatientsVersion((v) => v + 1);
        } else if (msg.type === "attendance" || msg.type === "duty" || msg.type === "roster") {
          setAttendanceVersion((v) => v + 1);
        } else if (msg.type === "reset") {
          loadAll().catch(() => undefined);
        }
       },
      });
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      window.clearTimeout(areasTimer.current);
      window.clearTimeout(configTimer.current);
      link?.close();
    };
  }, [loadAll, seeOps, seeHospitals, userActor]);

  const applyAlert = useCallback((a: AlertItem) => {
    setAlerts((prev) => {
      const next = new Map(prev);
      if (a.open) next.set(a.id, a);
      else next.delete(a.id);
      return next;
    });
  }, []);

  const setChatVisible = useCallback((caseId: number, visible: boolean) => {
    if (visible) {
      visibleChat.current = caseId;
      setUnread((prev) => {
        if (!prev.has(caseId)) return prev;
        const next = new Map(prev);
        next.delete(caseId); // the thread is open and is marked read on the server
        return next;
      });
    } else if (visibleChat.current === caseId) {
      visibleChat.current = null;
    }
  }, []);

  return { cases, cancelled, responders, hospitals, areas, stats, alerts, applyAlert, connected, liveError, lastCaseUpdate, configVersion, bookingsVersion, patientsVersion, attendanceVersion, unread, lastChat, setChatVisible };
}

/** Re-renders every second so timers and SLA countdowns stay live. */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(t);
  }, [intervalMs]);
  return now;
}
