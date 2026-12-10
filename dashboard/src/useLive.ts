import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Area, Case, Hospital, Responder, Stats } from "./types";

type Msg =
  | { type: "case"; case: Case }
  | { type: "responder"; responder: Responder }
  | { type: "stats"; stats: Stats }
  | { type: "reset" };

export interface Live {
  cases: Map<number, Case>;
  responders: Map<number, Responder>;
  hospitals: Hospital[];
  areas: Area[];
  stats: Stats | null;
  connected: boolean;
  lastCaseUpdate: Case | null;
}

const byId = <T extends { id: number }>(xs: T[]) => new Map(xs.map((x) => [x.id, x]));

/** Loads everything once, then keeps it current from the /ws push channel. Reconnects with backoff. */
export function useLive(): Live {
  const [cases, setCases] = useState(new Map<number, Case>());
  const [responders, setResponders] = useState(new Map<number, Responder>());
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [areas, setAreas] = useState<Area[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [connected, setConnected] = useState(false);
  const [lastCaseUpdate, setLastCaseUpdate] = useState<Case | null>(null);
  const areasTimer = useRef<number | undefined>(undefined);

  const loadAll = useCallback(async () => {
    const [c, r, h, a, s] = await Promise.all([api.cases(), api.responders(), api.hospitals(), api.areas(), api.stats()]);
    setCases(byId(c));
    setResponders(byId(r));
    setHospitals(h);
    setAreas(a);
    setStats(s);
  }, []);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retry = 0;
    let stopped = false;
    let timer: number | undefined;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => {
        retry = 0;
        setConnected(true);
        loadAll().catch(() => undefined); // catch up on anything missed while disconnected
      };
      ws.onclose = () => {
        setConnected(false);
        if (!stopped) timer = window.setTimeout(connect, Math.min(1000 * 2 ** retry++, 10000));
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
            api.areas().then(setAreas).catch(() => undefined);
            api.hospitals().then(setHospitals).catch(() => undefined);
          }, 1000);
        } else if (msg.type === "reset") {
          loadAll().catch(() => undefined);
        }
      };
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      ws?.close();
    };
  }, [loadAll]);

  return { cases, responders, hospitals, areas, stats, connected, lastCaseUpdate };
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
