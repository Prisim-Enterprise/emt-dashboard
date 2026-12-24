import { useEffect, useMemo, useState } from "react";
import { api, blobUrl, http } from "../api";
import { can } from "../auth";
import bodyFront from "../assets/body-front.webp";
import { PRIORITY_RANK, STATUS_LABEL } from "../format";
import { href } from "../router";
import type { Case, Me, Overview, Priority, Status } from "../types";
import type { Live } from "../useLive";
import { figurePercent, regionAnchor } from "./BodyFigure";
import { Icon, type IconName } from "./icons";

/** The Operations overview: live counts, the active cases, the fleet, and one request in focus (its vitals, injuries,
 *  photos and crew). Every number is real; a box with nothing to show says so with a dash. The queue and map are one
 *  click away ("Live map"), and opening a request goes to its full page as before. */
interface Props {
  user: Me;
  live: Live;
  now: number;
  onOpen: (id: number) => void;
  onMap: () => void;
  onNewCall?: () => void;
}

const DAY = ["S", "M", "T", "W", "T", "F", "S"];
const PRIORITY_NAME: Record<Priority, string> = { CRITICAL: "Critical", HIGH: "High", NORMAL: "Normal" };

/** Which body systems a request involves, from what the caller reported and the injuries marked on the figure. */
interface System { key: string; label: string; icon: IconName; types: string[]; regions: string[]; findings: string[] }
const SYSTEMS: System[] = [
  { key: "lungs", label: "Lungs", icon: "lungs", types: ["NOT_BREATHING", "BREATHING_DIFFICULTY"], regions: ["CHEST_R"], findings: [] },
  { key: "heart", label: "Heart", icon: "heart", types: ["CHEST_PAIN", "NOT_BREATHING"], regions: ["CHEST_L"], findings: [] },
  { key: "brain", label: "Brain", icon: "brain", types: ["UNCONSCIOUS", "STROKE_SIGNS", "SEIZURE"], regions: ["HEAD", "FACE"], findings: ["NUMBNESS_WEAKNESS"] },
  { key: "bones", label: "Bones", icon: "front", types: ["FALL_INJURY", "ROAD_ACCIDENT"], regions: [], findings: ["SUSPECTED_FRACTURE"] },
  { key: "blood", label: "Bleeding", icon: "drop", types: ["SEVERE_BLEEDING"], regions: [], findings: ["BLEEDING", "WOUND"] },
  { key: "skin", label: "Burns", icon: "thermo", types: ["BURNS"], regions: [], findings: ["BURN"] },
];

function involved(s: System, c: Case | null): boolean {
  if (!c) return false;
  if (c.emergency_type && s.types.includes(c.emergency_type)) return true;
  return (c.body_marks ?? []).some((m) => s.regions.includes(m.region) || s.findings.includes(m.finding));
}

const ago = (iso: string, now: number) => {
  const m = Math.max(0, Math.round((now - Date.parse(iso)) / 60000));
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.floor(m / 60)} h ago` : `${Math.floor(m / 1440)} d ago`;
};
const time = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
const dash = (v: number | null | undefined, unit = "") => (v == null ? "–" : `${v}${unit}`);

export function OverviewView({ user, live, now, onOpen, onMap, onNewCall }: Props) {
  const [data, setData] = useState<Overview | null>(null);
  const [failed, setFailed] = useState(false);
  const [tab, setTab] = useState<"all" | "ongoing" | "queued">("all");
  const [focusId, setFocusId] = useState<number | null>(null);
  const [focus, setFocus] = useState<Case | null>(null);
  const [more, setMore] = useState(false);

  // The counts follow every case change pushed over the live connection (no polling), at most once a second.
  useEffect(() => {
    let on = true;
    const t = window.setTimeout(() => {
      http.get<Overview>("/overview").then((o) => { if (on) { setData(o); setFailed(false); } }).catch(() => on && setFailed(true));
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

  // The request in focus: its full record (vitals, injuries, photos), fetched again when it changes.
  const summary = focusId != null ? live.cases.get(focusId) ?? null : null;
  useEffect(() => { if (focusId != null && !summary) setFocusId(null); }, [focusId, summary]);
  useEffect(() => {
    if (focusId == null) { setFocus(null); return; }
    let on = true;
    api.case(focusId).then((c) => on && setFocus(c)).catch(() => on && setFocus(null));
    return () => { on = false; };
  }, [focusId, summary?.updated_at]); // eslint-disable-line react-hooks/exhaustive-deps
  const c = focus && focus.id === focusId ? focus : null;
  const vitals = c?.vitals?.[0] ?? null;

  const byPriority = (p: Priority) => active.filter((x) => x.priority === p).length;
  const bikes = data?.bikes; const ambs = data?.ambulances;
  const total = (x?: { AVAILABLE: number; BUSY: number; OFFLINE: number }) => (x ? x.AVAILABLE + x.BUSY + x.OFFLINE : 0);
  const pct = (x?: { AVAILABLE: number; BUSY: number; OFFLINE: number }) => (x && total(x) ? Math.round((x.AVAILABLE / total(x)) * 100) : 0);

  return (
    <div className="ov">
      {/* ------------------------------------------------ left column */}
      <div className="ov-col">
        <section className="card ov-card">
          <div className="ov-head">
            <h3 className="ov-title"><Icon name="pulse" size={20} /> Live Operations</h3>
            <span className={`ov-live ${live.connected ? "" : "off"}`}><i /> {live.connected ? "Live" : "Offline"}</span>
          </div>
          <div className="ov-tiles">
            <Tile icon="alert" tone="crit" value={active.filter((x) => x.needs_dispatcher).length} label="Needs Action" />
            <Tile icon="bike" value={count("responding")} label="Responding" />
            <Tile icon="ambulance" value={count("on_scene")} label="On Scene" />
            <Tile icon="hospital" value={count("in_transit")} label="To Hospital" />
          </div>
        </section>

        <section className="card ov-card ov-cases">
          <div className="ov-head">
            <h3 className="ov-title"><Icon name="calcheck" size={20} /> Active Cases ({active.length})</h3>
            <button className="ov-icon-btn" onClick={onMap} title="Open the queue and live map"><Icon name="layers" size={18} /></button>
          </div>
          <div className="ov-chips">
            <button className={tab === "all" ? "on" : ""} onClick={() => setTab("all")}>All ({active.length})</button>
            <button className={tab === "ongoing" ? "on" : ""} onClick={() => setTab("ongoing")}>Ongoing ({active.length - queued.length})</button>
            <button className={tab === "queued" ? "on" : ""} onClick={() => setTab("queued")}>Queued ({queued.length})</button>
          </div>
          <div className="ov-case-list">
            {shown.map((x) => (
              <button key={x.id} className={`ov-case ${x.id === focusId ? "on" : ""}`} onClick={() => setFocusId(x.id === focusId ? null : x.id)} onDoubleClick={() => onOpen(x.id)}>
                <span className={`ov-dot ${x.priority}`} />
                <span className="ov-case-main">
                  <b>{x.code}</b>
                  <small>{STATUS_LABEL[x.status]}{x.area ? ` · ${x.area}` : ""}</small>
                </span>
                <small className="ov-case-age">{ago(x.created_at, now)}</small>
              </button>
            ))}
            {shown.length === 0 && (
              <div className="ov-empty">
                <span className="ov-empty-ico"><Icon name="plus" size={28} /></span>
                <p>No active cases.</p>
              </div>
            )}
          </div>
          {shown.length > 0 && <p className="ov-hint">Click a case to see it here, double-click to open it.</p>}
        </section>

        <section className="card ov-card">
          <h3 className="ov-title"><Icon name="ambulance" size={20} /> Fleet Status</h3>
          <FleetRow icon="bike" tone="good" label="Bike EMT" counts={bikes} pct={pct(bikes)} total={total(bikes)} />
          <FleetRow icon="ambulance" tone="amb" label="Ambulances" counts={ambs} pct={pct(ambs)} total={total(ambs)} />
        </section>
      </div>

      {/* ------------------------------------------------ centre */}
      <section className="card ov-center">
        <div className="ov-hero-img" aria-hidden>
          <div className="ov-fig">
            <img src={bodyFront} alt="" />
            {(c?.body_marks ?? []).map((m) => {
              const at = regionAnchor("front", m.region);
              return at ? <span key={m.id} className="ov-mark" style={figurePercent("front", at).style} /> : null;
            })}
          </div>
        </div>

        <div className="ov-intro">
          <h1>EMT Operations Overview</h1>
          <p>Real-time emergency response and patient care</p>
          <div className="ov-ecg"><svg viewBox="0 0 120 24" preserveAspectRatio="none"><path d="M0 12h30l4-7 5 14 5-17 5 20 4-10h67" /></svg></div>
          <div className="ov-stats">
            <Stat label="Total Cases" value={data?.totals.total} />
            <Stat label="Today" value={data?.totals.today} />
            <Stat label="In Progress" value={data?.totals.in_progress} />
            <Stat label="Closed" value={data?.totals.closed} />
          </div>
          <div className="ov-intro-actions">
            {onNewCall && <button className="primary ov-newcall" onClick={onNewCall}><Icon name="plus" size={16} /> New call</button>}
            {c
              ? <span className="ov-focus">Showing <b>{c.code}</b> <button onClick={() => setFocusId(null)} aria-label="Stop showing this case"><Icon name="close" size={13} /></button></span>
              : <span className="ov-focus muted">Pick a case to see its details</span>}
          </div>
        </div>

        <div className="ov-systems">
          <h4>Body Systems <small>(for EMT Assessment)</small></h4>
          <div className="ov-system-row">
            {(more ? SYSTEMS.slice(3) : SYSTEMS.slice(0, 3)).map((s) => (
              <span key={s.key} className={`ov-system ${involved(s, c) ? "on" : ""}`} title={involved(s, c) ? "Involved in this request" : ""}>
                <Icon name={s.icon} size={24} />{s.label}
              </span>
            ))}
            <button className="ov-more" onClick={() => setMore(!more)} aria-label={more ? "Show lungs, heart and brain" : "Show bones, bleeding and burns"}>
              <Icon name="back" size={14} />
            </button>
          </div>
        </div>

        <div className="ov-indicators">
          <h4>Key Indicators <small>(Live){vitals ? ` · ${time(vitals.taken_at)}` : ""}</small></h4>
          <div className="ov-ind-row">
            <Indicator icon="thermo" label="Temp" value={dash(vitals?.temperature_c, "°C")} />
            <Indicator icon="heart" label="Heart Rate" value={dash(vitals?.pulse)} unit={vitals?.pulse != null ? "bpm" : ""} />
            <Indicator icon="lungs" label="SpO₂" value={dash(vitals?.spo2, "%")} />
            <Indicator icon="wind" label="Resp. Rate" value={dash(vitals?.resp_rate)} unit={vitals?.resp_rate != null ? "/min" : ""} />
          </div>
        </div>

        <div className="ov-side">
          <div className="ov-condition">
            <h4><Icon name="heart" size={17} /> Patient Condition</h4>
            {(["CRITICAL", "HIGH", "NORMAL"] as Priority[]).map((p) => (
              <div key={p} className="ov-cond-row"><span>{PRIORITY_NAME[p]}</span><b className={`ov-count ${p}`}>{byPriority(p)}</b></div>
            ))}
            <small className="muted">Open requests by priority</small>
          </div>
          <div className="ov-actions">
            <button className="primary" disabled={!c} onClick={() => c && onOpen(c.id)} title={c ? "" : "Pick a case first"}><Icon name="users" size={17} /> Assign Team</button>
            <button disabled={!c} onClick={() => c && onOpen(c.id)} title={c ? "" : "Pick a case first"}><Icon name="hospital" size={17} /> Nearest Hospital</button>
            <button onClick={() => (c ? onOpen(c.id) : onMap())}><Icon name="pin" size={17} /> {c ? "Start Dispatch" : "Live Map"}</button>
            <button disabled={!c} onClick={() => c && (window.location.hash = href("case", String(c.id)))} title={c ? "Patient page" : "Pick a case first"}><Icon name="more" size={17} /> More Actions</button>
          </div>
        </div>

        <div className="ov-bottom">
          <div className="ov-box">
            <h5>Photos / Scan</h5>
            <FirstPhoto c={c} />
          </div>
          <div className="ov-box">
            <h5>Scan Reports</h5>
            {c && can(user, "patients.view") && c.source === "APP"
              ? <a className="ov-link" href={href("patients", `case-${c.id}`)}><Icon name="doc" size={22} /> Shared documents</a>
              : <span className="ov-none">–</span>}
          </div>
          <div className="ov-box">
            <h5>Vitals Trend</h5>
            <Trend values={(c?.vitals ?? []).map((v) => v.pulse).filter((v): v is number => v != null).reverse()} />
          </div>
          <div className="ov-box">
            <h5>Assigned EMT</h5>
            {c && (c.bike_code || c.ambulance_code)
              ? <div className="ov-crew"><span className="ov-crew-ico"><Icon name={c.ambulance_code ? "ambulance" : "bike"} size={20} /></span><span><b>{c.ambulance_code ?? c.bike_code}</b><small>{c.ambulance_code ? "Ambulance" : "Bike team"}</small></span></div>
              : <span className="ov-none">{c ? "Not assigned yet" : "–"}</span>}
          </div>
          <div className="ov-box">
            <h5>Dispatch Status</h5>
            {c ? <span className={`ov-status ${statusTone(c.status)}`}><Icon name="check" size={14} /> {STATUS_LABEL[c.status]}</span> : <span className="ov-status idle">Standby</span>}
          </div>
        </div>
      </section>

      {/* ------------------------------------------------ right column */}
      <div className="ov-col">
        <section className="card ov-card">
          <div className="ov-head">
            <h3 className="ov-title"><Icon name="chart" size={20} /> Today's Operations</h3>
            {can(user, "reports.view") && <a className="ov-viewall" href={href("reports")}>View All →</a>}
          </div>
          <WeekChart data={data} />
        </section>

        <section className="card ov-card">
          <h3 className="ov-title"><Icon name="layers" size={20} /> System Status</h3>
          <StatusRow icon="pin" label="Map & Tracking" ok={!!data && data.tracking.reporting > 0}
            text={!data ? "–" : data.tracking.online === 0 ? "No vehicles online" : `${data.tracking.reporting} of ${data.tracking.online} reporting`} />
          <StatusRow icon="phone" label="Communication (Calls/SOS)" ok={live.connected} text={live.connected ? "Online" : "Reconnecting"} />
          <StatusRow icon="hospital" label="Server & Database" ok={!!data && !failed} text={failed ? "Not reachable" : data ? "Online" : "–"} />
        </section>

        <section className="card ov-card ov-recent">
          <div className="ov-head">
            <h3 className="ov-title"><Icon name="clock" size={20} /> Recent Activity</h3>
            {can(user, "audit.view") && <a className="ov-viewall" href={href("audit")}>View All →</a>}
          </div>
          {(data?.recent ?? []).slice(0, 5).map((r) => (
            <button key={r.id} className="ov-act" onClick={() => onOpen(r.case_id)}>
              <span className="ov-act-ico"><Icon name={activityIcon(r.to_status)} size={18} /></span>
              <span className="ov-act-main">
                <b>Case {r.code} {activityText(r.to_status, r.actor_kind)}</b>
                <small>{r.area ? `${r.area} · ` : ""}{time(r.at)}</small>
              </span>
              <span className={`ov-act-dot ${r.to_status === "CANCELLED" ? "bad" : ""}`} />
            </button>
          ))}
          {data && data.recent.length === 0 && <p className="muted small">Nothing has happened yet.</p>}
        </section>
      </div>
    </div>
  );
}

function Tile({ icon, value, label, tone = "" }: { icon: IconName; value: number; label: string; tone?: string }) {
  return (
    <div className={`ov-tile ${tone} ${value ? "has" : ""}`}>
      <span className="ov-tile-ico"><Icon name={icon} size={24} /></span>
      <span><b>{value}</b><small>{label}</small></span>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number | undefined }) {
  return <div className="ov-stat"><small>{label}</small><b>{value == null ? "–" : value.toLocaleString("en-IN")}</b></div>;
}

function Indicator({ icon, label, value, unit = "" }: { icon: IconName; label: string; value: string; unit?: string }) {
  return <div className="ov-ind"><Icon name={icon} size={22} /><small>{label}</small><b>{value} {unit && <em>{unit}</em>}</b></div>;
}

function FleetRow({ icon, tone, label, counts, pct, total }: { icon: IconName; tone: string; label: string; counts?: { AVAILABLE: number }; pct: number; total: number }) {
  return (
    <div className="ov-fleet">
      <span className={`ov-fleet-ico ${tone}`}><Icon name={icon} size={22} /></span>
      <span className="ov-fleet-main">
        <span className="ov-fleet-top"><span>{label}</span><b>{pct}%</b></span>
        <b className="ov-fleet-n">{counts ? `${counts.AVAILABLE} / ${total}` : "–"} <small>free</small></b>
        <span className="ov-bar"><i className={tone} style={{ width: `${pct}%` }} /></span>
      </span>
    </div>
  );
}

function StatusRow({ icon, label, ok, text }: { icon: IconName; label: string; ok: boolean; text: string }) {
  return (
    <div className="ov-sys">
      <Icon name={icon} size={20} />
      <span>{label}</span>
      <span className={`ov-sys-pill ${ok ? "ok" : "warn"}`}><i /> {text}</span>
    </div>
  );
}

/** Requests per day this week, Sunday to Saturday; today is the big dot. */
function WeekChart({ data }: { data: Overview | null }) {
  const week = data?.week ?? DAY.map((_, i) => ({ day: String(i), count: 0 }));
  const todayIdx = data ? week.findIndex((d) => d.day === data.today) : -1;
  const max = Math.max(1, ...week.map((d) => d.count));
  const W = 300, H = 96, x = (i: number) => 18 + i * ((W - 36) / 6), y = (n: number) => H - 14 - (n / max) * (H - 38);
  const upto = week.slice(0, todayIdx >= 0 ? todayIdx + 1 : 7);
  const path = upto.map((d, i) => {
    if (i === 0) return `M${x(0)} ${y(d.count)}`;
    const px = x(i - 1), py = y(upto[i - 1].count), cx = (px + x(i)) / 2;
    return `C${cx} ${py} ${cx} ${y(d.count)} ${x(i)} ${y(d.count)}`;
  }).join(" ");
  const today = todayIdx >= 0 ? week[todayIdx] : null;
  return (
    <div className="ov-week">
      <svg viewBox={`0 0 ${W} ${H}`} className="ov-week-svg">
        <defs>
          <linearGradient id="ovfill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#2f9e5b" stopOpacity="0.28" /><stop offset="1" stopColor="#2f9e5b" stopOpacity="0" /></linearGradient>
        </defs>
        {upto.length > 1 && <path d={`${path} L${x(upto.length - 1)} ${H} L${x(0)} ${H} Z`} fill="url(#ovfill)" />}
        <path d={path} fill="none" stroke="#2f8f55" strokeWidth="2.5" strokeLinecap="round" />
        {upto.map((d, i) => <circle key={i} cx={x(i)} cy={y(d.count)} r={i === todayIdx ? 5.5 : 3.5} fill={i === todayIdx ? "#2f8f55" : "#fff"} stroke="#2f8f55" strokeWidth="2" />)}
      </svg>
      {today && (
        <span className="ov-week-bubble" style={{ left: `${(x(todayIdx) / W) * 100}%` }}>{today.count} {today.count === 1 ? "Case" : "Cases"}</span>
      )}
      <div className="ov-days">
        {week.map((d, i) => (
          <span key={i} className={`ov-day ${i === todayIdx ? "today" : todayIdx >= 0 && i > todayIdx ? "future" : "past"}`} title={`${d.count} requests`}>
            <small>{DAY[i]}</small>
            <i>{i === todayIdx ? <Icon name="pulse" size={18} /> : <Icon name="check" size={12} />}</i>
          </span>
        ))}
      </div>
    </div>
  );
}

function Trend({ values }: { values: number[] }) {
  if (values.length === 0) return <span className="ov-none">–</span>;
  const pts = values.length === 1 ? [values[0], values[0]] : values;
  const lo = Math.min(...pts), hi = Math.max(...pts), span = Math.max(1, hi - lo);
  const d = pts.map((v, i) => `${i === 0 ? "M" : "L"}${(i / (pts.length - 1)) * 100} ${30 - ((v - lo) / span) * 24}`).join(" ");
  return (
    <div className="ov-trend">
      <svg viewBox="0 0 100 34" preserveAspectRatio="none"><path d={d} /></svg>
      <small>Pulse {values[values.length - 1]} bpm · {values.length} {values.length === 1 ? "reading" : "readings"}</small>
    </div>
  );
}

/** The newest photo the caller sent from the app, or the patient's profile photo. */
function FirstPhoto({ c }: { c: Case | null }) {
  const photo = c?.caller_photos?.length ? `/cases/${c.id}/photos/${c.caller_photos[c.caller_photos.length - 1].id}` : c?.patient_photo ? `/cases/${c?.id}/patient-photo` : null;
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    setUrl(null);
    if (!photo) return;
    let on = true, made: string | null = null;
    blobUrl(photo).then((u) => { made = u; if (on) setUrl(u); else URL.revokeObjectURL(u); }).catch(() => undefined);
    return () => { on = false; if (made) URL.revokeObjectURL(made); };
  }, [photo]);
  if (!photo) return <span className="ov-none">{c ? "No photos" : "–"}</span>;
  return url ? <img className="ov-photo" src={url} alt="Photo from the caller" /> : <span className="ov-none">Loading…</span>;
}

function statusTone(s: Status): string {
  if (s === "NEW" || s === "TRIAGED" || s === "AMBULANCE_REQUESTED") return "warn";
  return "ok";
}

function activityIcon(s: Status): IconName {
  if (s === "CANCELLED") return "ambulance";
  if (s === "CLOSED" || s === "CLOSED_NO_TRANSPORT" || s === "HANDED_OVER") return "check";
  if (s.startsWith("BIKE")) return "bike";
  if (s === "NEW") return "sos";
  return "ambulance";
}

function activityText(s: Status, kind: string): string {
  if (s === "CANCELLED") return kind === "user-app" ? "cancelled by caller" : "cancelled";
  if (s === "NEW") return "received";
  return `· ${STATUS_LABEL[s].toLowerCase()}`;
}
