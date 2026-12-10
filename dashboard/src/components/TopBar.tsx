import { ROLE_LABEL } from "../auth";
import type { Me, Stats } from "../types";

function Kpi({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className={`kpi ${tone ?? ""}`}>
      <div className="kpi-value">{value}</div>
      <div className="kpi-label">{label}</div>
    </div>
  );
}

interface Props {
  user: Me;
  stats: Stats | null; // null for roles without access to the KPIs (e.g. doctor): the bar is simply not shown
  connected: boolean;
  liveError: string | null;
  onNewCall?: () => void; // only given to users who may log phone calls
  onLogout: () => void;
}

export function TopBar({ user, stats, connected, liveError, onNewCall, onLogout }: Props) {
  const s = stats;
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
      {s ? (
        <div className="kpis">
          <Kpi label="Needs action" value={s.needs_dispatcher} tone={s.needs_dispatcher ? "warn" : ""} />
          <Kpi label="Responding" value={s.buckets.responding} />
          <Kpi label="On scene" value={s.buckets.on_scene} />
          <Kpi label="To hospital" value={s.buckets.in_transit} />
          <Kpi label="At hospital" value={s.buckets.at_hospital} />
          <Kpi label="SLA breaches" value={s.sla_breaches_active} tone={s.sla_breaches_active ? "bad" : "good"} />
          <Kpi
            label="Bikes free"
            value={`${s.bikes.AVAILABLE}/${s.bikes.AVAILABLE + s.bikes.BUSY + s.bikes.OFFLINE}`}
            tone={s.coverage_gaps.length ? "warn" : ""}
          />
          <Kpi label="Ambulances free" value={`${s.ambulances.AVAILABLE}/${s.ambulances.AVAILABLE + s.ambulances.BUSY + s.ambulances.OFFLINE}`} />
          <Kpi label="Closed today" value={s.closed_today} />
          <Kpi label="Avg to scene" value={s.avg_on_scene_min_today != null ? `${s.avg_on_scene_min_today}m` : "–"} />
        </div>
      ) : (
        <div className="kpis" />
      )}
      {onNewCall && (
        <button className="primary" onClick={onNewCall}>
          + New call
        </button>
      )}
      <div className="user-box">
        <div className="user-id">
          <div className="user-name" title={`Signed in as ${user.username}`}>{user.display_name}</div>
          <span className={`role-badge role-${user.role}`}>{ROLE_LABEL[user.role]}</span>
        </div>
        <button onClick={onLogout}>Log out</button>
      </div>
    </header>
  );
}
