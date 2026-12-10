import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { can, getToken, logout } from "./auth";
import type { Area, Case, Hospital, Me, Responder, Stats } from "./types";

type Msg =
  | { type: "case"; case: Case }
  | { type: "responder"; responder: Responder }
  | { type: "stats"; stats: Stats }
  | { type: "config"; entity: string; action: string; id: number | string | null }
  | { type: "reset" };

export interface Live {
  cases: Map<number, Case>;
  responders: Map<number, Responder>;
  hospitals: Hospital[];
  areas: Area[];
  stats: Stats | null;
  connected: boolean;
  /** Set when the server refuses the live feed for this account (no reconnecting). */
  liveError: string | null;
  lastCaseUpdate: Case | null;
  /** Bumps every time an admin changes master data or rules; screens that show it refetch when it changes. */
  configVersion: number;
}

const byId = <T extends { id: number }>(xs: T[]) => new Map(xs.map((x) => [x.id, x]));

// Close codes sent by the backend (backend/app/realtime.py).
const WS_UNAUTHORIZED = 4401;
const WS_FORBIDDEN = 4403;

/**
 * Loads what this user may see, then keeps it current from the /ws push channel. Reconnects with backoff.
 * It only asks for data the user's permissions cover, so a role with less access never triggers a 403.
 */
export function useLive(user: Me): Live {
  const [cases, setCases] = useState(new Map<number, Case>());
  const [responders, setResponders] = useState(new Map<number, Responder>());
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [areas, setAreas] = useState<Area[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [connected, setConnected] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [lastCaseUpdate, setLastCaseUpdate] = useState<Case | null>(null);
  const [configVersion, setConfigVersion] = useState(0);
  const areasTimer = useRef<number | undefined>(undefined);
  const configTimer = useRef<number | undefined>(undefined);

  const seeCases = can(user, "cases.view");
  const seeOps = can(user, "ops.view"); // fleet, areas, KPIs
  const seeHospitals = can(user, "hospitals.view");

  const loadAll = useCallback(async () => {
    const [c, r, h, a, s] = await Promise.all([
      seeCases ? api.cases() : [],
      seeOps ? api.responders() : [],
      seeHospitals ? api.hospitals() : [],
      seeOps ? api.areas() : [],
      seeOps ? api.stats() : null,
    ]);
    setCases(byId(c));
    setResponders(byId(r));
    setHospitals(h);
    setAreas(a);
    setStats(s);
  }, [seeCases, seeOps, seeHospitals]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retry = 0;
    let stopped = false;
    let timer: number | undefined;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(getToken() ?? "")}`);
      ws.onopen = () => {
        retry = 0;
        setConnected(true);
        setLiveError(null);
        loadAll().catch(() => undefined); // catch up on anything missed while disconnected (a 401 logs out via api.ts)
      };
      ws.onclose = (ev) => {
        setConnected(false);
        if (stopped) return;
        if (ev.code === WS_UNAUTHORIZED) {
          stopped = true;
          logout("Your session has ended or expired. Please sign in again.");
        } else if (ev.code === WS_FORBIDDEN) {
          stopped = true; // retrying can't help: this role may not use the live feed
          setLiveError("Live updates are not available for your account.");
        } else {
          timer = window.setTimeout(connect, Math.min(1000 * 2 ** retry++, 10000));
        }
      };
      ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data) as Msg;
        if (msg.type === "case") {
          setCases((prev) => {
            const next = new Map(prev);
            if (msg.case.is_active) next.set(msg.case.id, msg.case);
            else next.delete(msg.case.id);
            return next;
          });
          setLastCaseUpdate(msg.case);
        } else if (msg.type === "responder") {
          setResponders((prev) => new Map(prev).set(msg.responder.id, msg.responder));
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
          window.clearTimeout(configTimer.current);
          configTimer.current = window.setTimeout(() => {
            if (seeOps) api.responders().then((r) => setResponders(byId(r))).catch(() => undefined);
            if (seeOps) api.areas().then(setAreas).catch(() => undefined);
            if (seeHospitals) api.hospitals().then(setHospitals).catch(() => undefined);
            if (seeOps) api.stats().then(setStats).catch(() => undefined);
            setConfigVersion((v) => v + 1);
          }, 400);
        } else if (msg.type === "reset") {
          loadAll().catch(() => undefined);
        }
      };
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      window.clearTimeout(areasTimer.current);
      window.clearTimeout(configTimer.current);
      ws?.close();
    };
  }, [loadAll, seeOps, seeHospitals]);

  return { cases, responders, hospitals, areas, stats, connected, liveError, lastCaseUpdate, configVersion };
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
