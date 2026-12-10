import { useEffect, useRef, useState, type ReactNode } from "react";
import { ROLE_LABEL } from "../auth";
import type { Me, Stats } from "../types";

export interface NavTab { key: string; label: string; href: string; active: boolean }

interface Props {
  user: Me;
  tabs: NavTab[];
  connected: boolean;
  liveError: string | null;
  /** Shown between the tabs and the user menu (the alert bell). */
  extra?: ReactNode;
  onChangePassword: () => void;
  onLogout: () => void;
}

/** Brand, view tabs (only the ones this user may open), live status and the user menu. */
export function TopBar({ user, tabs, connected, liveError, extra, onChangePassword, onLogout }: Props) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const on = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", on);
    return () => document.removeEventListener("mousedown", on);
  }, [open]);

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark">EMT</span>
        <div>
          <div className="brand-title">Central Dashboard</div>
          <div className={`live ${connected ? "on" : "off"}`}>
            {connected ? "● Live" : liveError ? "● Live updates unavailable" : "● Reconnecting…"}
          </div>
        </div>
      </div>
      <nav className="tabs main-tabs" aria-label="Views">
        {tabs.map((t) => (
          <a key={t.key} href={t.href} className={t.active ? "tab on" : "tab"} aria-current={t.active ? "page" : undefined}>{t.label}</a>
        ))}
      </nav>
      {extra && <div className="topbar-extra">{extra}</div>}
      <div className="user-box" ref={box}>
        <button className="user-btn" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}>
          <div className="user-id">
            <div className="user-name" title={`Signed in as ${user.username}`}>{user.display_name}</div>
            <span className={`role-badge role-${user.role}`}>{ROLE_LABEL[user.role]}</span>
          </div>
          <span aria-hidden>▾</span>
        </button>
        {open && (
          <div className="user-menu" role="menu">
            <button role="menuitem" onClick={() => { setOpen(false); onChangePassword(); }}>Change password</button>
            <button role="menuitem" onClick={onLogout}>Log out</button>
          </div>
        )}
      </div>
    </header>
  );
}

function Kpi({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className={`kpi ${tone ?? ""}`}>
      <div className="kpi-value">{value}</div>
      <div className="kpi-label">{label}</div>
    </div>
  );
}

/** The KPI strip of the Operations view (with the "New call" button for users who log phone calls). */
export function KpiBar({ stats, onNewCall }: { stats: Stats | null; onNewCall?: () => void }) {
  const s = stats;
  if (!s && !onNewCall) return null;
  return (
    <div className="kpibar">
      {s ? (
        <div className="kpis">
          <Kpi label="Needs action" value={s.needs_dispatcher} tone={s.needs_dispatcher ? "warn" : ""} />
          <Kpi label="Responding" value={s.buckets.responding} />
          <Kpi label="On scene" value={s.buckets.on_scene} />
          <Kpi label="To hospital" value={s.buckets.in_transit} />
          <Kpi label="At hospital" value={s.buckets.at_hospital} />
          <Kpi label="SLA breaches" value={s.sla_breaches_active} tone={s.sla_breaches_active ? "bad" : "good"} />
          <Kpi label="Bikes free" value={`${s.bikes.AVAILABLE}/${s.bikes.AVAILABLE + s.bikes.BUSY + s.bikes.OFFLINE}`} tone={s.coverage_gaps.length ? "warn" : ""} />
          <Kpi label="Ambulances free" value={`${s.ambulances.AVAILABLE}/${s.ambulances.AVAILABLE + s.ambulances.BUSY + s.ambulances.OFFLINE}`} />
          <Kpi label="Closed today" value={s.closed_today} />
          <Kpi label="Avg to scene" value={s.avg_on_scene_min_today != null ? `${s.avg_on_scene_min_today}m` : "–"} />
        </div>
      ) : (
        <div className="kpis" />
      )}
      {onNewCall && <button className="primary" onClick={onNewCall}>+ New call</button>}
    </div>
  );
}
