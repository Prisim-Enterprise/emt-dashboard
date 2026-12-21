import { useState } from "react";
import { http } from "../../api";
import { ConfirmDialog, Modal, useRemote, useSubmit } from "./ui";

type AppKind = "USER" | "BIKER" | "AMBULANCE";
interface ConnectedApp {
  id: number; app: AppKind; name: string; label: string | null; account_active: boolean;
  registered_at: string | null; last_login_at: string | null; last_seen_at: string | null;
  disconnected: boolean; disconnected_at: string | null; disconnected_by: string | null; disconnect_reason: string | null;
}
interface LogEntry { id: number; at: string; actor: string; user_id: number; app: AppKind; name: string; action: "DISCONNECT" | "CONNECT"; reason: string | null }

const KIND: Record<AppKind, string> = { USER: "User app", BIKER: "Biker app", AMBULANCE: "Ambulance app" };
const REASON_MIN = 5;
const ACTIVE_MIN = 5; // seen within this many minutes = in use right now
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "Never");
const who = (actor: string | null) => (actor ? actor.split(":").pop() ?? actor : "");
const activeNow = (a: ConnectedApp) => !!a.last_seen_at && Date.now() - Date.parse(a.last_seen_at) < ACTIVE_MIN * 60_000;

function State({ a }: { a: ConnectedApp }) {
  if (a.disconnected) return <span className="pill off">Disconnected</span>;
  if (!a.account_active) return <span className="pill off">Login switched off</span>;
  if (activeNow(a)) return <span className="pill on">Connected · active now</span>;
  return <span className="pill on">Connected</span>;
}

function DisconnectDialog({ target, onClose, onDone }: { target: ConnectedApp; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const s = useSubmit(["reason"]);
  const enough = reason.trim().length >= REASON_MIN;
  const go = async () => {
    const r = await s.run(() => http.post(`/admin/connected-apps/${target.id}/disconnect`, { reason }));
    if (r) onDone();
  };
  return (
    <Modal title={`Disconnect ${target.name}?`} onClose={onClose}>
      <div className="form">
        <div className="login-msg error" role="note">
          <b>Please read before disconnecting.</b> This {KIND[target.app].toLowerCase()} stops working at once: it is signed out of the live feed and every
          call from it is refused, {target.app === "USER" ? "including a new SOS" : "and its vehicle is taken off the available list"}.
          It stays disconnected until an admin connects it again. Your name, the time and the reason are kept in the log below.
        </div>
        <label>
          Reason for disconnecting (required)
          <textarea rows={3} value={reason} maxLength={300} autoFocus onChange={(e) => setReason(e.target.value)} placeholder="For example: phone reported lost" />
        </label>
        {(s.error || s.fields.reason) && <div className="login-msg error" role="alert">{s.fields.reason ?? s.error}</div>}
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="crit" disabled={!enough || s.busy} onClick={go} title={enough ? "" : "Write the reason first"}>{s.busy ? "Disconnecting…" : "Disconnect app"}</button>
        </div>
      </div>
    </Modal>
  );
}

/** Admin only: which field apps are connected, disconnect one with a reason, connect it again, and the log of both. */
export function ConnectedAppsPage({ refresh }: { refresh: number }) {
  const data = useRemote<{ apps: ConnectedApp[]; log: LogEntry[] }>("/admin/connected-apps", refresh);
  const [kind, setKind] = useState<AppKind | "ALL">("ALL");
  const [off, setOff] = useState<ConnectedApp | null>(null);
  const [on, setOn] = useState<ConnectedApp | null>(null);
  const sub = useSubmit();

  const all = data.data?.apps ?? [];
  const list = all.filter((a) => kind === "ALL" || a.app === kind);
  const count = (k: AppKind | "ALL") => all.filter((a) => k === "ALL" || a.app === k).length;
  const connect = async () => {
    if (!on) return;
    const r = await sub.run(() => http.post(`/admin/connected-apps/${on.id}/connect`));
    if (r) { setOn(null); data.reload(); }
  };

  return (
    <div className="page">
      <div className="page-head"><h2>Connected apps</h2><button onClick={data.reload}>Refresh</button></div>
      {data.error && <div className="login-msg error">{data.error}</div>}
      <section className="card">
        <h3>Apps</h3>
        <p className="muted small">
          Every phone with the user app, and every bike and ambulance crew login. "Active now" means the app was in touch in the last {ACTIVE_MIN} minutes.
          Only an admin can disconnect or connect an app, and a disconnect needs a reason.
        </p>
        <div className="row-actions" role="tablist">
          {(["ALL", "USER", "BIKER", "AMBULANCE"] as const).map((k) => (
            <button key={k} role="tab" aria-selected={kind === k} className={kind === k ? "primary" : ""} onClick={() => setKind(k)}>
              {k === "ALL" ? "All" : KIND[k]} ({count(k)})
            </button>
          ))}
        </div>
        <table className="table" data-testid="connected-apps">
          <thead><tr><th>App</th><th>Device or login</th><th>Last in touch</th><th>Last sign-in</th><th>Status</th><th /></tr></thead>
          <tbody>
            {list.map((a) => (
              <tr key={a.id} className={a.disconnected ? "inactive" : ""}>
                <td>{KIND[a.app]}</td>
                <td><b>{a.name}</b>{a.label && <div className="muted small">{a.label}</div>}</td>
                <td>{when(a.last_seen_at)}</td>
                <td>{a.app === "USER" ? (a.registered_at ? `Registered ${when(a.registered_at)}` : "") : when(a.last_login_at)}</td>
                <td>
                  <State a={a} />
                  {a.disconnected && <div className="muted small">{a.disconnect_reason}{a.disconnected_by ? ` · by ${who(a.disconnected_by)}` : ""} · {when(a.disconnected_at)}</div>}
                </td>
                <td className="row-actions">
                  {a.disconnected
                    ? <button onClick={() => { sub.clear(); setOn(a); }}>Connect</button>
                    : <button className="crit" onClick={() => setOff(a)}>Disconnect</button>}
                </td>
              </tr>
            ))}
            {data.data && list.length === 0 && <tr><td colSpan={6} className="muted">No app here yet.</td></tr>}
          </tbody>
        </table>
      </section>
      <section className="card">
        <h3>Disconnect and connect log</h3>
        <table className="table" data-testid="connection-log">
          <thead><tr><th>When</th><th>Admin</th><th>Action</th><th>App</th><th>Device or login</th><th>Reason</th></tr></thead>
          <tbody>
            {(data.data?.log ?? []).map((e) => (
              <tr key={e.id}>
                <td>{when(e.at)}</td>
                <td>{who(e.actor)}</td>
                <td>{e.action === "DISCONNECT" ? <span className="pill off">Disconnected</span> : <span className="pill on">Connected</span>}</td>
                <td>{KIND[e.app]}</td>
                <td>{e.name}</td>
                <td className="reason">{e.reason ?? ""}</td>
              </tr>
            ))}
            {data.data && data.data.log.length === 0 && <tr><td colSpan={6} className="muted">Nothing has been disconnected or connected yet.</td></tr>}
          </tbody>
        </table>
      </section>
      {off && <DisconnectDialog target={off} onClose={() => setOff(null)} onDone={() => { setOff(null); data.reload(); }} />}
      {on && (
        <ConfirmDialog
          title="Connect app"
          message={<>Connect <b>{on.name}</b> again? It can sign in and work as before. This is added to the log.</>}
          confirmLabel="Connect" busy={sub.busy}
          error={sub.error ?? Object.values(sub.fields)[0] ?? null} onConfirm={connect} onCancel={() => setOn(null)}
        />
      )}
    </div>
  );
}
