import { useEffect, useRef, useState, type ReactNode } from "react";
import { ROLE_LABEL } from "../auth";
import type { Me, Stats } from "../types";
import { BrandMark, Icon, type IconName } from "./icons";

export interface NavTab { key: string; label: string; href: string; active: boolean }

interface Props {
  user: Me;
  connected: boolean;
  liveError: string | null;
  /** The search box (Ctrl K). */
  search?: ReactNode;
  /** Shown before the theme switch and the user menu (the alert bell). */
  extra?: ReactNode;
  onChangePassword: () => void;
  onLogout: () => void;
}

/** Light or dark look, remembered on this computer (a display choice only, nothing about the user). */
const THEME_KEY = "emt.theme";
function savedTheme(): "light" | "dark" {
  try { return localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light"; } catch { return "light"; }
}
document.documentElement.dataset.theme = savedTheme(); // before the first paint, so the page does not flash light

function ThemeSwitch() {
  const [theme, setTheme] = useState(savedTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem(THEME_KEY, theme); } catch { /* the choice lasts until the page is closed */ }
  }, [theme]);
  const dark = theme === "dark";
  return (
    <button className="bell theme-switch" role="switch" aria-checked={dark} onClick={() => setTheme(dark ? "light" : "dark")}
      title={dark ? "Switch to the light theme" : "Switch to the dark theme"} aria-label="Dark theme">
      <Icon name={dark ? "sun" : "moon"} size={19} />
    </button>
  );
}

const TAB_ICON: Record<string, IconName> = {
  ops: "layers", bookings: "calendar", patients: "users", attendance: "calcheck", admin: "shield", reports: "chart", audit: "doc", records: "folder",
};

/** The left sidebar: the brand, the views this user may open, and today's date and time. Below 1500 px it shows icons only. */
export function Sidebar({ tabs }: { tabs: NavTab[] }) {
  return (
    <aside className="side" aria-label="Main menu">
      <div className="side-brand">
        <span className="brand-logo"><BrandMark /></span>
        <div className="side-brand-text">
          <b>EMT</b>
          <small>Emergency Medical Team</small>
        </div>
      </div>
      <nav className="side-nav" aria-label="Views">
        {tabs.map((t) => (
          <a key={t.key} href={t.href} className={t.active ? "on" : ""} aria-current={t.active ? "page" : undefined} title={t.label}>
            <Icon name={TAB_ICON[t.key] ?? "layers"} size={20} stroke={2} /><span>{t.label}</span>
          </a>
        ))}
      </nav>
      <DatePill />
    </aside>
  );
}

/** Live status, search, the alert bell, the theme switch and the user menu. */
export function TopBar({ user, connected, liveError, search, extra, onChangePassword, onLogout }: Props) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const on = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", on);
    return () => document.removeEventListener("mousedown", on);
  }, [open]);

  return (
    <header className="topbar topbar2">
      <span className={`live-pill ${connected ? "on" : "off"}`}>
        <i /> {connected ? "Live · Bengaluru Command" : liveError ? "Live updates unavailable" : "Reconnecting…"}
      </span>
      {search}
      <span className="topbar-gap" />
      {extra && <div className="topbar-extra">{extra}</div>}
      <ThemeSwitch />
      <div className="user-box" ref={box}>
        <button className="user-btn" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}>
          <span className="avatar" aria-hidden>{initials(user.display_name)}</span>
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

const initials = (name: string) => name.replace(/[^\p{L}\s]/gu, " ").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("") || "?";

/** Today's date and the time in India, with the seconds running. */
function DatePill() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(t);
  }, []);
  const tz = { timeZone: "Asia/Kolkata" } as const;
  return (
    <div className="date-pill" aria-label="Date and time (IST)">
      <span className="ico"><Icon name="calendar" size={18} stroke={2} /></span>
      <div>
        <div className="d1">{now.toLocaleDateString("en-IN", { ...tz, weekday: "long" })}</div>
        <div className="d2">{now.toLocaleDateString("en-IN", { ...tz, day: "numeric", month: "short" })} · {now.toLocaleTimeString("en-IN", { ...tz, hour: "2-digit", minute: "2-digit", second: "2-digit" })}</div>
      </div>
    </div>
  );
}

function Kpi({ label, value, tone, icon }: { label: string; value: string | number; tone?: string; icon: IconName }) {
  return (
    <div className={`kpi ${tone ?? ""}`}>
      <div className="kpi-top">
        <div className="kpi-value">{value}</div>
        <span className="kpi-ico" aria-hidden><Icon name={icon} size={15} /></span>
      </div>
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
          <Kpi icon="alert" label="Needs action" value={s.needs_dispatcher} tone={s.needs_dispatcher ? "warn" : ""} />
          <Kpi icon="bike" label="Responding" value={s.buckets.responding} />
          <Kpi icon="scene" label="On scene" value={s.buckets.on_scene} />
          <Kpi icon="ambulance" label="To hospital" value={s.buckets.in_transit} />
          <Kpi icon="hospital" label="At hospital" value={s.buckets.at_hospital} />
          <Kpi icon="clock" label="SLA breaches" value={s.sla_breaches_active} tone={s.sla_breaches_active ? "bad" : "good"} />
          <Kpi icon="bike" label="Bikes free" value={`${s.bikes.AVAILABLE}/${s.bikes.AVAILABLE + s.bikes.BUSY + s.bikes.OFFLINE}`} tone={s.coverage_gaps.length ? "warn" : ""} />
          <Kpi icon="ambulance" label="Ambulances free" value={`${s.ambulances.AVAILABLE}/${s.ambulances.AVAILABLE + s.ambulances.BUSY + s.ambulances.OFFLINE}`} />
          <Kpi icon="check" label="Closed today" value={s.closed_today} />
          <Kpi icon="pulse" label="Avg to scene" value={s.avg_on_scene_min_today != null ? `${s.avg_on_scene_min_today}m` : "–"} />
        </div>
      ) : (
        <div className="kpis" />
      )}
      {onNewCall && <button className="primary new-call" onClick={onNewCall}>+ New call</button>}
    </div>
  );
}
