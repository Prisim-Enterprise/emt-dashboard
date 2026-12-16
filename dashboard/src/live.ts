/**
 * The live feed's transport. Two interchangeable ways to receive the same JSON messages:
 *  - local development: the API's own WebSocket (/ws?token=...);
 *  - hosted: Supabase Realtime Broadcast on private channels (the serverless API cannot hold sockets). The API issues a
 *    5-minute token that lists the channels this user may join; we join them, send a fresh token before the old one
 *    expires, and rejoin with a new one if anything goes wrong.
 * Either way the caller (useLive) gets onOpen / onMessage / onClose and keeps the reconnect backoff. No polling: when the
 * link is down, the caller reloads everything once it is back.
 */
import { ApiError, http } from "./api";
import { API_BASE, SUPABASE_PUBLISHABLE_KEY, SUPABASE_URL, USE_REALTIME } from "./config";
import { getToken } from "./auth";

export type CloseReason = "unauthorized" | "forbidden" | "retry";

export interface LiveHandlers {
  onOpen(): void;
  onMessage(json: string): void;
  onClose(reason: CloseReason): void;
}

export interface LiveLink {
  close(): void;
}

// Close codes sent by the backend's own WebSocket (backend/app/realtime.py).
const WS_UNAUTHORIZED = 4401;
const WS_FORBIDDEN = 4403;

export function openLive(h: LiveHandlers): LiveLink {
  return USE_REALTIME ? openRealtime(h) : openSocket(h);
}

function openSocket(h: LiveHandlers): LiveLink {
  const base = API_BASE ? API_BASE.replace(/^http/, "ws") : `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}`;
  const ws = new WebSocket(`${base}/ws?token=${encodeURIComponent(getToken() ?? "")}`);
  ws.onopen = () => h.onOpen();
  ws.onmessage = (ev) => h.onMessage(ev.data as string);
  ws.onclose = (ev) => h.onClose(ev.code === WS_UNAUTHORIZED ? "unauthorized" : ev.code === WS_FORBIDDEN ? "forbidden" : "retry");
  return { close: () => ws.close() };
}

interface IssuedToken {
  token: string;
  expires_in: number;
  topics: string[];
}

function openRealtime(h: LiveHandlers): LiveLink {
  let ws: WebSocket | null = null;
  let finished = false;
  let heartbeat: number | undefined;
  let refresh: number | undefined;
  let ref = 0;
  const joinRefs = new Map<string, string>(); // message ref -> channel, for the join replies
  let joined = 0;
  let wanted = 0;
  let channels: string[] = [];

  const send = (topic: string, event: string, payload: unknown) =>
    ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ topic, event, payload, ref: String(++ref) }));

  const finish = (reason: CloseReason) => {
    if (finished) return;
    finished = true;
    window.clearInterval(heartbeat);
    window.clearTimeout(refresh);
    ws?.close();
    h.onClose(reason);
  };

  const scheduleRefresh = (expiresIn: number) => {
    window.clearTimeout(refresh);
    refresh = window.setTimeout(async () => {
      try {
        const t = await http.get<IssuedToken>("/realtime/token");
        if (finished) return;
        for (const c of channels) send(`realtime:${c}`, "access_token", { access_token: t.token });
        scheduleRefresh(t.expires_in);
      } catch (e) {
        finish(e instanceof ApiError && e.status === 401 ? "unauthorized" : e instanceof ApiError && e.status === 403 ? "forbidden" : "retry");
      }
    }, Math.max(5, expiresIn * 0.8) * 1000); // refresh well before the token expires, or Realtime closes the channel
  };

  (async () => {
    let issued: IssuedToken;
    try {
      issued = await http.get<IssuedToken>("/realtime/token");
    } catch (e) {
      return finish(e instanceof ApiError && e.status === 401 ? "unauthorized" : e instanceof ApiError && e.status === 403 ? "forbidden" : "retry");
    }
    if (finished) return;
    channels = issued.topics;
    wanted = channels.length;
    const url = `${SUPABASE_URL.replace(/^http/, "ws")}/realtime/v1/websocket?apikey=${encodeURIComponent(SUPABASE_PUBLISHABLE_KEY)}&vsn=1.0.0`;
    ws = new WebSocket(url);
    ws.onopen = () => {
      for (const c of channels) {
        const r = String(ref + 1);
        joinRefs.set(r, c);
        send(`realtime:${c}`, "phx_join", {
          config: { broadcast: { self: false }, presence: { key: "" }, private: true },
          access_token: issued.token,
        });
      }
      heartbeat = window.setInterval(() => send("phoenix", "heartbeat", {}), 25000);
      scheduleRefresh(issued.expires_in);
    };
    ws.onmessage = (ev) => {
      let m: { topic?: string; event?: string; ref?: string; payload?: any };
      try {
        m = JSON.parse(ev.data as string);
      } catch {
        return;
      }
      if (m.event === "phx_reply" && m.ref && joinRefs.has(m.ref)) {
        joinRefs.delete(m.ref);
        // An error here is a refusal or a start-up hiccup (for example a brand-new project has no message partition yet):
        // reconnect with a fresh token, the caller backs off.
        if (m.payload?.status !== "ok") return finish("retry");
        if (++joined === wanted) h.onOpen();
      } else if (m.event === "broadcast") {
        const inner = m.payload?.payload ?? m.payload;
        if (inner) h.onMessage(JSON.stringify(inner));
      } else if (m.event === "phx_error" || m.event === "phx_close" || (m.event === "system" && m.payload?.status === "error")) {
        finish("retry");
      }
    };
    ws.onclose = () => finish("retry");
  })();

  return { close: () => { if (!finished) { finished = true; window.clearInterval(heartbeat); window.clearTimeout(refresh); ws?.close(); } } };
}
