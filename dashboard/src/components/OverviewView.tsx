import { useEffect, useMemo, useState } from "react";
import { http } from "../api";
import { can } from "../auth";
import { EMERGENCY_LABEL, PRIORITY_RANK, STATUS_LABEL } from "../format";
import { href } from "../router";
import type { Case, Me, Overview, Priority } from "../types";
import type { Live } from "../useLive";
import { Icon, type IconName } from "./icons";
import { MapView } from "./MapView";

/** Operations Command Centre (#/ops): live counts, the active cases beside the live map, today's activity, quick
 *  actions, the fleet, today's cases by priority and response times. Every number is real; a request opens on its own
 *  page, and the full queue with the map is at #/ops/map. */
interface Props {
  user: Me;
  live: Live;
  now: number;
  onOpen: (id: number) => void;
  onMap: () => void;
  onNewCall?: () => void;
}

const PRIORITY_NAME: Record<Priority, string> = { CRITICAL: "Critical", HIGH: "High", NORMAL: "Normal" };
const PRIORITY_COLOR: Record<Priority, string> = { CRITICAL: "#e5484d", HIGH: "#f2a516", NORMAL: "#2f9e5b" };
const TYPE_ICON: Record<string, IconName> = {
  NOT_BREATHING: "lungs", BREATHING_DIFFICULTY: "lungs", UNCONSCIOUS: "brain", CHEST_PAIN: "heart", SEVERE_BLEEDING: "drop",
  ROAD_ACCIDENT: "ambulance", STROKE_SIGNS: "brain", SEIZURE: "brain", BURNS: "thermo", PREGNANCY: "user", FALL_INJURY: "front", OTHER: "sos",
};

const ago = (iso: string, now: number) => {
  const m = Math.max(0, Math.round((now - Date.parse(iso)) / 60000));
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.floor(m / 60)} h ago` : `${Math.floor(m / 1440)} d ago`;
};
const what = (c: Case) => (c.emergency_type ? EMERGENCY_LABEL[c.emergency_type] ?? "Emergency" : c.source === "CALL" ? "Phone call" : "SOS from the app");
const mins = (v: number | null | undefined) => (v == null ? "–" : `${v} min`);

export function OverviewView({ user, live, now, onOpen, onMap, onNewCall }: Props) {
  const [data, setData] = useState<Overview | null>(null);
  const [tab, setTab] = useState<"all" | "ongoing" | "queued">("all");

  // The counts follow every case change pushed over the live connection (no polling), at most once a second.
  useEffect(() => {
    let on = true;
    const t = window.setTimeout(() => {
      http.get<Overview>("/overview").then((o) => on && setData(o)).catch(() => undefined);
    }, data ? 1000 : 0);
    return () => { on = false; window.clearTimeout(t); };
  }, [live.lastCaseUpdate, live.configVersion, live.connected]); // eslint-disable-line react-hooks/exhaustive-deps

  const active = useMemo(
    () => [...live.cases.values()].filter((c) => c.is_active)
      .sort((a, b) => PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority] || Date.parse(a.created_at) - Date.parse(b.created_at)),
    [live.cases],
  );
  const queued = active.filter((c) => c.bucket === "waiting");
  const shown = tab === "queued" ? queued : tab === "ongoing" ? active.filter((c) => c.bucket !== "waiting") : active;
  const count = (b: string) => active.filter((c) => c.bucket === b).length;
  const needsAction = active.filter((x) => x.needs_dispatcher);

  const responders = [...live.responders.values()];
  const trend = data && data.previous_7_days > 0 ? Math.round(((data.last_7_days - data.previous_7_days) / data.previous_7_days) * 100) : null;

  const actions: { key: string; icon: IconName; label: string; tone: string; go: () => void; disabled?: boolean; hint?: string }[] = [];
  if (onNewCall) actions.push({ key: "new", icon: "send", label: "New Dispatch", tone: "green", go: onNewCall });
  if (can(user, "hospitals.view")) actions.push({ key: "hosp", icon: "hospital", label: "Nearest Hospital", tone: "violet", go: onMap, hint: "Hospitals on the live map" });
  if (can(user, "cases.assign") || can(user, "cases.decide")) {
    actions.push({ key: "assign", icon: "users", label: can(user, "cases.assign") ? "Assign Team" : "Decide Next", tone: "plain",
      go: () => needsAction[0] && onOpen(needsAction[0].id), disabled: needsAction.length === 0,
      hint: needsAction.length ? `Opens ${needsAction[0].code}, waiting longest` : "Nothing is waiting" });
  }
  if (can(user, "announcements.manage")) actions.push({ key: "alert", icon: "broadcast", label: "Broadcast Alert", tone: "red", go: () => { window.location.hash = href("admin", "announcements"); } });

  return (
    <div className="cc">
      <header className="cc-hero">
        <div>
          <h1>Operations Command Centre</h1>
          <p>Real-time emergency response, dispatch and patient care</p>
        </div>
        <svg className="cc-ecg" viewBox="0 0 400 60" preserveAspectRatio="none" aria-hidden>
          <path d="M0 34h150l8-14 10 28 10-40 10 44 8-18h204" />
        </svg>
      </header>

      <div className="cc-kpis">
        <Kpi icon="alert" tone="red" value={needsAction.length} label="Needs Action" onClick={onMap} />
        <Kpi icon="bike" tone="green" value={count("responding")} label="Responding" onClick={onMap} />
        <Kpi icon="ambulance" tone="green" value={count("on_scene")} label="On Scene" onClick={onMap} />
        <Kpi icon="hospital" tone="green" value={count("in_transit")} label="To Hospital" onClick={onMap} />
        <Kpi icon="calcheck" tone="green" value={data?.totals.today ?? "–"} label="Cases Today" onClick={can(user, "reports.view") ? () => { window.location.hash = href("reports"); } : undefined} />
        <Kpi icon={trend != null && trend < 0 ? "trenddown" : "trendup"} tone="green"
          value={trend == null ? (data ? data.last_7_days : "–") : `${trend > 0 ? "+" : ""}${trend}%`}
          label={trend == null ? "Cases, last 7 days" : "vs. previous 7 days"} />
      </div>

      <div className="cc-main">
        <section className="card cc-card cc-cases">
          <div className="cc-head">
            <h3><Icon name="calcheck" size={19} /> Active Cases ({active.length})</h3>
            <button className="cc-link" onClick={onMap}>View All →</button>
          </div>
          <div className="cc-chips">
            <button className={tab === "all" ? "on" : ""} onClick={() => setTab("all")}>All ({active.length})</button>
            <button className={tab === "ongoing" ? "on" : ""} onClick={() => setTab("ongoing")}>Ongoing ({active.length - queued.length})</button>
            <button className={tab === "queued" ? "on" : ""} onClick={() => setTab("queued")}>Queued ({queued.length})</button>
          </div>
          <div className="cc-case-list">
            {shown.map((c) => (
              <button key={c.id} className="cc-case" onClick={() => onOpen(c.id)}>
                <span className={`cc-case-ico ${c.priority}`}><Icon name={TYPE_ICON[c.emergency_type ?? "OTHER"] ?? "sos"} size={22} /></span>
                <span className="cc-case-main">
                  <span className="cc-case-top"><span className={`cc-badge ${c.priority}`}>{PRIORITY_NAME[c.priority]}</span><small>{ago(c.created_at, now)}</small></span>
                  <b>{what(c)}</b>
                  <small><Icon name="pin" size={12} /> {c.area ?? "Area not known"} · {STATUS_LABEL[c.status]}</small>
                </span>
                <Icon name="chev" size={16} />
              </button>
            ))}
            {shown.length === 0 && (
              <div className="cc-empty">
                <span><Icon name="check" size={24} /></span>
                <p>{tab === "all" ? "No active cases" : tab === "queued" ? "Nothing waiting" : "Nothing in progress"}</p>
                <small>New requests appear here as they come in.</small>
              </div>
            )}
          </div>
        </section>

        <section className="card cc-card cc-map">
          <div className="cc-map-box">
            <MapView
              cases={active} responders={responders} hospitals={live.hospitals} areas={live.areas}
              selected={null} picking={false} pulse={can(user, "cases.triage")} allRoutes
              onPick={() => undefined} onSelect={onOpen}
            />
            <button className="cc-map-btn" onClick={onMap} title="Open the full map with the queue" aria-label="Open the full map"><Icon name="expand" size={18} /></button>
          </div>
          <div className="cc-legend">
            <span><Icon name="ambulance" size={16} /> Ambulance{legendCount(responders.filter((r) => r.type === "AMBULANCE").length)}</span>
            <span><Icon name="bike" size={16} /> Bike EMT{legendCount(responders.filter((r) => r.type === "BIKE").length)}</span>
            <span className="red"><Icon name="hospital" size={16} /> Hospital{legendCount(live.hospitals.length)}</span>
            <span><i className="cc-route" /> Active Route</span>
          </div>
        </section>

        <div className="cc-side">
          <section className="card cc-card">
            <div className="cc-head">
              <h3><Icon name="trendup" size={19} /> Today's Activity</h3>
              {can(user, "reports.view") && <a className="cc-link" href={href("reports")}>View All →</a>}
            </div>
            <HourChart hours={data?.hours ?? null} total={data?.totals.today ?? 0} now={now} />
          </section>
          {actions.length > 0 && (
            <section className="card cc-card">
              <h3 className="cc-h3"><Icon name="route" size={19} /> Quick Actions</h3>
              <div className="cc-actions">
                {actions.map((a) => (
                  <button key={a.key} className={`cc-action ${a.tone}`} onClick={a.go} disabled={a.disabled} title={a.hint}>
                    <Icon name={a.icon} size={18} /> {a.label}
                  </button>
                ))}
              </div>
            </section>
          )}
        </div>
      </div>

      <div className="cc-bottom">
        <section className="card cc-card">
          <div className="cc-head">
            <h3><Icon name="bike" size={19} /> Fleet Availability</h3>
            {can(user, "master.manage") && <a className="cc-link" href={href("admin", "fleet")}>View All →</a>}
          </div>
          <div className="cc-fleet">
            <Fleet icon="bike" tone="green" label="Bike EMT" counts={data?.bikes} />
            <Fleet icon="ambulance" tone="red" label="Ambulances" counts={data?.ambulances} />
          </div>
        </section>
        <section className="card cc-card">
          <h3 className="cc-h3">Case Insights <small>today</small></h3>
          <Donut by={data?.today_by_priority ?? null} />
        </section>
        <section className="card cc-card">
          <h3 className="cc-h3">Response Metrics <small>last 7 days</small></h3>
          <div className="cc-metrics">
            <Metric icon="clock" value={mins(data?.metrics.response_min)} label="Avg. Response" hint="From the request to a bike or ambulance assigned" />
            <Metric icon="route" value={mins(data?.metrics.on_scene_min)} label="Avg. On Scene" hint="From the request to someone with the patient" />
            <Metric icon="hospital" value={mins(data?.metrics.to_hospital_min)} label="Avg. To Hospital" hint="From the request to arrival at hospital" />
          </div>
        </section>
      </div>
    </div>
  );
}

/** A legend count, left out when there is nothing to count (or the role cannot see that list). */
const legendCount = (n: number) => (n ? ` (${n})` : "");

function Kpi({ icon, tone, value, label, onClick }: { icon: IconName; tone: string; value: number | string; label: string; onClick?: () => void }) {
  const body = (
    <>
      <span className={`cc-kpi-ico ${tone}`}><Icon name={icon} size={24} /></span>
      <span className="cc-kpi-text"><b>{value}</b><small>{label}</small></span>
      {onClick && <Icon name="chev" size={16} />}
    </>
  );
  return onClick
    ? <button className={`card cc-kpi ${tone === "red" && value ? "alert" : ""}`} onClick={onClick}>{body}</button>
    : <div className={`card cc-kpi ${tone === "green" && typeof value === "string" && value.startsWith("-") ? "down" : ""}`}>{body}</div>;
}

function Fleet({ icon, tone, label, counts }: { icon: IconName; tone: string; label: string; counts?: { AVAILABLE: number; BUSY: number; OFFLINE: number } }) {
  const total = counts ? counts.AVAILABLE + counts.BUSY + counts.OFFLINE : 0;
  const pct = counts && total ? Math.round((counts.AVAILABLE / total) * 100) : 0;
  return (
    <div className="cc-fleet-box">
      <div className="cc-fleet-top">
        <span className={`cc-fleet-ico ${tone}`}><Icon name={icon} size={22} /></span>
        <span><small>{label}</small><b>{counts ? `${counts.AVAILABLE} / ${total}` : "–"}</b></span>
      </div>
      <span className="cc-bar"><i style={{ width: `${pct}%` }} /></span>
      <small className="cc-pct">{pct}% free</small>
    </div>
  );
}

function Metric({ icon, value, label, hint }: { icon: IconName; value: string; label: string; hint: string }) {
  return <div className="cc-metric" title={hint}><Icon name={icon} size={22} /><b>{value}</b><small>{label}</small></div>;
}

/** Today's requests by priority as a ring, with the total in the middle. */
function Donut({ by }: { by: Record<Priority, number> | null }) {
  const order: Priority[] = ["CRITICAL", "HIGH", "NORMAL"];
  const total = by ? order.reduce((n, p) => n + (by[p] ?? 0), 0) : 0;
  const R = 42, C = 2 * Math.PI * R;
  let offset = 0;
  return (
    <div className="cc-donut">
      <svg viewBox="0 0 110 110" aria-hidden>
        <circle cx="55" cy="55" r={R} fill="none" stroke="rgba(140,155,147,0.22)" strokeWidth="16" />
        {total > 0 && order.map((p) => {
          const part = ((by?.[p] ?? 0) / total) * C;
          const el = part > 0 ? <circle key={p} cx="55" cy="55" r={R} fill="none" stroke={PRIORITY_COLOR[p]} strokeWidth="16"
            strokeDasharray={`${part} ${C - part}`} strokeDashoffset={-offset} transform="rotate(-90 55 55)" /> : null;
          offset += part;
          return el;
        })}
        <text x="55" y="54" textAnchor="middle" className="cc-donut-n">{by ? total : "–"}</text>
        <text x="55" y="70" textAnchor="middle" className="cc-donut-l">Cases</text>
      </svg>
      <ul>
        {order.map((p) => (
          <li key={p}><i style={{ background: PRIORITY_COLOR[p] }} />{PRIORITY_NAME[p]}<b>{by?.[p] ?? 0}</b><small>({total ? Math.round(((by?.[p] ?? 0) / total) * 100) : 0}%)</small></li>
        ))}
      </ul>
    </div>
  );
}

/** Today's requests per hour (India time) as a line, with the total in a bubble at the current hour. */
function HourChart({ hours, total, now }: { hours: number[] | null; total: number; now: number }) {
  const h = hours ?? new Array(24).fill(0);
  const current = Number(new Date(now).toLocaleString("en-US", { timeZone: "Asia/Kolkata", hour: "numeric", hour12: false })) % 24;
  // Two-hour steps keep the line readable: 12 points across the day, up to the current hour.
  const steps = Array.from({ length: 12 }, (_, i) => h[i * 2] + h[i * 2 + 1]);
  const upto = Math.floor(current / 2);
  const max = Math.max(1, ...steps);
  const W = 300, H = 100, x = (i: number) => 10 + i * ((W - 20) / 11), y = (n: number) => H - 22 - (n / max) * (H - 50);
  const pts = steps.slice(0, upto + 1);
  const path = pts.map((n, i) => {
    if (i === 0) return `M${x(0)} ${y(n)}`;
    const cx = (x(i - 1) + x(i)) / 2;
    return `C${cx} ${y(pts[i - 1])} ${cx} ${y(n)} ${x(i)} ${y(n)}`;
  }).join(" ");
  const labels = [[0, "12 AM"], [3, "6 AM"], [6, "12 PM"], [9, "6 PM"], [11, "10 PM"]] as const;
  return (
    <div className="cc-hours">
      <svg viewBox={`0 0 ${W} ${H}`}>
        <defs><linearGradient id="ccfill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#2f9e5b" stopOpacity="0.25" /><stop offset="1" stopColor="#2f9e5b" stopOpacity="0" /></linearGradient></defs>
        {pts.length > 1 && <path d={`${path} L${x(pts.length - 1)} ${H - 22} L${x(0)} ${H - 22} Z`} fill="url(#ccfill)" />}
        <path d={path} fill="none" stroke="#2f8f55" strokeWidth="2.5" strokeLinecap="round" />
        {pts.map((n, i) => <circle key={i} cx={x(i)} cy={y(n)} r={i === upto ? 5 : 3} fill={i === upto ? "#2f8f55" : "#fff"} stroke="#2f8f55" strokeWidth="2" />)}
        {labels.map(([i, t]) => <text key={t} x={x(i)} y={H - 4} textAnchor="middle" className="cc-axis">{t}</text>)}
      </svg>
      <span className="cc-bubble" style={{ left: `${(x(upto) / W) * 100}%` }}>{total} {total === 1 ? "Case" : "Cases"}</span>
    </div>
  );
}
