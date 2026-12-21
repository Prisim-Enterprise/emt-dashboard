import { useEffect, useRef, useState } from "react";
import { ALERT_LABEL, sortAlerts, useAlarmSound } from "../alerts";
import { http } from "../api";
import { actorLabel, since } from "../format";
import type { AlertItem } from "../types";

interface Props {
  alerts: AlertItem[];
  now: number;
  /** Acknowledging needs the alerts.ack permission; without it the button is not shown. */
  canAck: boolean;
  onAck: (id: number) => Promise<void>;
  onOpenCase: (caseId: number) => void;
}

/** The bell in the top bar: unread count, a panel of open alerts (most severe, then newest), mute toggle. */
export function AlertBell({ alerts, now, canAck, onAck, onOpenCase }: Props) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const { muted, setMuted, ready } = useAlarmSound();
  const list = sortAlerts(alerts);
  const unread = list.filter((a) => !a.acknowledged_at).length;
  const hasCritical = list.some((a) => a.severity === "CRITICAL" && !a.acknowledged_at);

  useEffect(() => {
    if (!open) return;
    const on = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", on);
    return () => document.removeEventListener("mousedown", on);
  }, [open]);

  const ack = async (id: number) => {
    setBusy(id);
    try {
      await onAck(id);
    } finally {
      setBusy(null);
    }
  };

  // A rider's SOS stays open until someone here says what was done; the alert then leaves every dashboard.
  const [resolving, setResolving] = useState<{ id: number; text: string; error?: string } | null>(null);
  const resolve = async (a: AlertItem) => {
    if (!resolving?.text.trim()) return;
    setBusy(a.id);
    try {
      await http.post(`/sos/${a.stage}/resolve`, { resolution: resolving.text.trim() });
      setResolving(null);
    } catch (e) {
      setResolving({ ...resolving, error: e instanceof Error ? e.message : "Could not resolve" });
    } finally {
      setBusy(null);
    }
  };
  const mapLink = (a: AlertItem) => {
    const m = a.message.match(/at (-?\d+\.\d+), (-?\d+\.\d+)/);
    return m ? `https://www.google.com/maps?q=${m[1]},${m[2]}` : null;
  };

  return (
    <div className="bell-box" ref={box}>
      <button
        className={`bell ${hasCritical ? "ring" : ""}`} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open}
        aria-label={`Alerts, ${unread} unread`} title={unread ? `${unread} alert${unread === 1 ? "" : "s"} to acknowledge` : "No unread alerts"}
      >
        <span aria-hidden>🔔</span>
        {unread > 0 && <span className={`bell-count ${hasCritical ? "crit" : ""}`}>{unread > 99 ? "99+" : unread}</span>}
      </button>
      {open && (
        <div className="bell-panel" role="dialog" aria-label="Alerts">
          <div className="bell-head">
            <b>Alerts ({list.length})</b>
            <label className="toggle inline" title="Sound for new critical SOS">
              <input type="checkbox" checked={!muted} onChange={(e) => setMuted(!e.target.checked)} /> Sound
            </label>
          </div>
          {!muted && !ready && (
            <div className="bell-hint">Sound for a new critical SOS starts after your first click anywhere on this page (a browser rule). Click once to turn it on.</div>
          )}
          {list.length === 0 && <p className="muted pad">No open alerts.</p>}
          <ul className="bell-list">
            {list.map((a) => (
              <li key={a.id} className={`alert-item sev-${a.severity} ${a.acknowledged_at ? "acked" : ""}`}>
                <div className="alert-top">
                  <span className={`sev-dot ${a.severity}`} aria-hidden />
                  <b>{ALERT_LABEL[a.alert_type] ?? a.alert_type}</b>
                  {a.escalation_level > 0 && <span className="pill warnpill" title="Nobody acknowledged it in time">Escalated</span>}
                  <span className="muted small age">{since(a.created_at, now)}</span>
                </div>
                <div className="small">{a.message}</div>
                <div className="alert-actions">
                  {a.case_id && (
                    <button className="link" onClick={() => { setOpen(false); onOpenCase(a.case_id!); }}>
                      Open {a.case_code ?? "case"}
                    </button>
                  )}
                  {a.alert_type === "RESPONDER_SOS" && mapLink(a) && (
                    <a className="link" href={mapLink(a)!} target="_blank" rel="noreferrer">Show on map</a>
                  )}
                  {a.acknowledged_at ? (
                    <span className="muted small">Acknowledged by {actorLabel(a.acknowledged_by ?? "")}</span>
                  ) : (
                    canAck && <button className="primary" disabled={busy === a.id} onClick={() => ack(a.id)}>Acknowledge</button>
                  )}
                  {a.alert_type === "RESPONDER_SOS" && canAck && resolving?.id !== a.id && (
                    <button onClick={() => setResolving({ id: a.id, text: "" })}>Resolve</button>
                  )}
                </div>
                {resolving?.id === a.id && (
                  <div className="alert-actions">
                    <input autoFocus placeholder="What was done? e.g. Police sent, rider safe" value={resolving.text} maxLength={300}
                      onChange={(e) => setResolving({ id: a.id, text: e.target.value })} onKeyDown={(e) => e.key === "Enter" && resolve(a)} />
                    <button className="primary" disabled={!resolving.text.trim() || busy === a.id} onClick={() => resolve(a)}>Resolve</button>
                    <button onClick={() => setResolving(null)}>Cancel</button>
                    {resolving.error && <span className="error small">{resolving.error}</span>}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export interface AlertToast { key: number; alert: AlertItem; text: string }

/** Banner toasts for critical alerts and escalations. Clicking one opens the case. */
export function AlertToasts({ toasts, onOpen, onDismiss }: { toasts: AlertToast[]; onOpen: (caseId: number) => void; onDismiss: (key: number) => void }) {
  if (!toasts.length) return null;
  return (
    <div className="alert-toasts" role="region" aria-label="New alerts">
      {toasts.map((t) => (
        <div key={t.key} className={`alert-toast sev-${t.alert.severity}`} role="alert">
          <div>
            <b>{t.text}</b>
            <div className="small">{t.alert.message}</div>
          </div>
          <div className="alert-actions">
            {t.alert.case_id && <button onClick={() => { onOpen(t.alert.case_id!); onDismiss(t.key); }}>Open case</button>}
            <button className="icon" aria-label="Dismiss" onClick={() => onDismiss(t.key)}>✕</button>
          </div>
        </div>
      ))}
    </div>
  );
}
