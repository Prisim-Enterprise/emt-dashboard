import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { api } from "../api";
import { can } from "../auth";
import { BACK_REGIONS, FINDING_LABEL, FRONT_ONLY, REGION_LABEL, URGENT_FINDINGS } from "../body";
import { liveSla } from "../flow";
import { AVPU_LABEL, EMERGENCY_LABEL, SEX_LABEL, STATUS_LABEL, actorLabel, caseClock, clock } from "../format";
import { href } from "../router";
import type { BodyFinding, BodyMark, BodyRegion, Case, HistoryItem, Me, Status, Vitals } from "../types";
import type { Live } from "../useLive";
import { STATE_LABEL, VITAL_AREA, areaStates, latestWith, vitalState, type VState, type VitalKey } from "../vitals";
import { BodyFigure, figurePercent, regionAnchor, regionsOn, type BodyView } from "./BodyFigure";
import { Icon, type IconName } from "./icons";

interface Props {
  user: Me;
  caseId: number;
  live: Live;
  now: number;
  onError: (msg: string) => void;
}

const newer = (prev: Case | null, next: Case) => (!prev || next.updated_at >= prev.updated_at ? next : prev);

/* ---------------------------------------------------------------- the case's steps */
const STEPS: { label: string; full: string; icon: IconName }[] = [
  { label: "SOS", full: "SOS received", icon: "sos" }, { label: "Triage", full: "Triaged", icon: "triage" },
  { label: "Bike", full: "Bike responding", icon: "bike" }, { label: "Scene", full: "Responder on scene", icon: "scene" },
  { label: "Amb.", full: "Ambulance", icon: "ambulance" }, { label: "Hosp.", full: "At hospital", icon: "hospital" },
  { label: "Closed", full: "Closed", icon: "check" },
];
const STEP_OF: Partial<Record<Status, number>> = {
  NEW: 0, TRIAGED: 1, BIKE_ASSIGNED: 2, BIKE_EN_ROUTE: 2, BIKE_ON_SCENE: 3, AMBULANCE_REQUESTED: 4, AMBULANCE_ASSIGNED: 4,
  AMBULANCE_EN_ROUTE: 4, PATIENT_PICKED_UP: 4, AT_HOSPITAL: 5, HANDED_OVER: 5, CLOSED: 7, CLOSED_NO_TRANSPORT: 7,
};

function Journey({ status }: { status: Status }) {
  const at = STEP_OF[status] ?? 0;
  return (
    <div className="journey" role="list" aria-label="Case progress">
      {STEPS.map((s, i) => (
        <div key={s.label} role="listitem" title={s.full} aria-label={`${s.full}: ${i < at ? "done" : i === at ? "now" : "not yet"}`}
          className={`jstep ${i < at ? "done" : i === at ? "now" : ""}`}>
          <span className="jdot"><Icon name={i < at ? "check" : s.icon} size={15} /></span>
          <span aria-hidden>{s.label}</span>
        </div>
      ))}
    </div>
  );
}

/* ---------------------------------------------------------------- small charts drawn from the readings */
function smooth(pts: [number, number][]): string {
  if (pts.length === 1) return `M0,${pts[0][1]} L200,${pts[0][1]}`;
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1];
    const [x1, y1] = pts[i];
    const mx = (x0 + x1) / 2;
    d += ` C${mx},${y0} ${mx},${y1} ${x1},${y1}`;
  }
  return d;
}

function WaveArea({ id, values, color, min, max }: { id: string; values: number[]; color: string; min: number; max: number }) {
  const n = values.length;
  const pts: [number, number][] = values.map((v, i) => [n === 1 ? 100 : (i / (n - 1)) * 200, 58 - Math.max(0, Math.min(1, (v - min) / (max - min))) * 50]);
  const line = smooth(pts);
  return (
    <svg className="vchart" viewBox="0 0 200 64" preserveAspectRatio="none" aria-hidden="true">
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity="0.32" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${line} L200,64 L0,64 Z`} fill={`url(#${id})`} />
      <path d={line} fill="none" stroke={color} strokeWidth="2.2" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/** An ECG-style trace whose beat spacing follows the latest pulse. */
function Ecg({ bpm }: { bpm: number | null }) {
  if (bpm == null) return <svg className="vchart" viewBox="0 0 200 64" aria-hidden="true"><path d="M0,36 H200" stroke="#d3ddd8" strokeDasharray="4 4" /></svg>;
  const beats = Math.max(2, Math.min(8, Math.round(bpm / 18)));
  const gap = 200 / beats;
  let d = "M0,36";
  for (let i = 0; i < beats; i++) {
    const o = i * gap + gap * 0.3;
    d += ` L${o},36 L${o + 4},32 L${o + 8},36 L${o + 12},36 L${o + 14},41 L${o + 18},8 L${o + 22},54 L${o + 25},36 L${o + 33},36 L${o + 39},30 L${o + 45},36`;
  }
  d += " L200,36";
  return (
    <svg className="vchart" viewBox="0 0 200 64" preserveAspectRatio="none" aria-hidden="true">
      <path d={d} fill="none" stroke="#e5484d" strokeWidth="1.8" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/** One bar per blood-pressure reading: diastolic to systolic, the systolic end in red. */
function BpBars({ rows }: { rows: Vitals[] }) {
  const bp = rows.filter((r) => r.bp_systolic != null).slice(-14);
  const y = (v: number) => 62 - Math.max(0, Math.min(1, (v - 40) / 160)) * 58;
  const step = 200 / Math.max(bp.length, 6);
  return (
    <svg className="vchart" viewBox="0 0 200 64" aria-hidden="true">
      {bp.map((r, i) => {
        const x = step * (i + 0.5);
        return (
          <g key={r.id}>
            <line x1={x} x2={x} y1={y(r.bp_diastolic ?? 40)} y2={y(r.bp_systolic!)} stroke="#cfd6d3" strokeWidth="3" strokeLinecap="round" />
            <circle cx={x} cy={y(r.bp_systolic!)} r="3.4" fill="#e5484d" />
            <circle cx={x} cy={y(r.bp_diastolic ?? 40)} r="2.4" fill="#9aa6a0" />
          </g>
        );
      })}
    </svg>
  );
}

/** A drawn heart that beats at the latest pulse. */
function HeartArt({ bpm }: { bpm: number | null }) {
  const style = { "--beat": `${bpm ? Math.max(0.35, Math.min(2, 60 / bpm)) : 1}s` } as CSSProperties;
  return (
    <svg className="heart" viewBox="0 0 120 120" aria-hidden="true" style={style}>
      <defs>
        <radialGradient id="ha-body" cx="0.35" cy="0.35" r="0.75">
          <stop offset="0" stopColor="#ff9a88" />
          <stop offset="0.45" stopColor="#e2483b" />
          <stop offset="1" stopColor="#8f1d17" />
        </radialGradient>
        <linearGradient id="ha-vein" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#9db5f2" />
          <stop offset="1" stopColor="#4d6bc9" />
        </linearGradient>
        <linearGradient id="ha-art" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#ff8a78" />
          <stop offset="1" stopColor="#c0302a" />
        </linearGradient>
      </defs>
      <g className={bpm ? "heart-beat" : undefined}>
        <path d="M40,42 C38,30 40,20 44,14 L50,16 C47,22 46,32 48,42 Z" fill="url(#ha-vein)" />
        <path d="M54,40 C52,26 58,14 70,12 C82,10 90,18 88,30 L80,30 C81,22 76,18 70,19 C63,20 61,28 62,40 Z" fill="url(#ha-art)" />
        <path d="M66,13 L64,4 L70,4 L71,12 Z M74,12 L76,3 L82,4 L79,13 Z" fill="url(#ha-art)" />
        <path d="M58,108 C36,100 20,82 22,60 C24,44 36,34 50,36 C56,37 60,40 63,44 C68,38 78,34 88,38 C100,43 104,58 100,72 C95,90 78,104 58,108 Z" fill="url(#ha-body)" />
        <path d="M66,46 C70,36 80,32 92,34 L92,42 C84,41 77,44 73,50 Z" fill="url(#ha-vein)" />
        <path d="M50,60 C58,70 62,84 60,100 M70,52 C80,64 86,74 88,86" fill="none" stroke="#ffd2c8" strokeOpacity="0.7" strokeWidth="1.6" strokeLinecap="round" />
        <ellipse cx="42" cy="56" rx="9" ry="6" fill="#fff" opacity="0.25" />
      </g>
    </svg>
  );
}

/* ---------------------------------------------------------------- cards */
function StateTag({ s }: { s: VState }) {
  return <span className={`vstate ${s === "NORMAL" ? "" : s}`}>{STATE_LABEL[s]}</span>;
}

function VCard({ k, name, icon, value, unit, state, chart, small, onHover, linked }: {
  k: VitalKey; name: string; icon: IconName; value: ReactNode; unit?: string; state: VState; chart?: ReactNode; small?: boolean;
  onHover: (k: VitalKey | null) => void; linked: boolean;
}) {
  return (
    <div
      className={`vcard ${small ? "small" : ""} ${linked ? "linked" : ""}`} tabIndex={0}
      onMouseEnter={() => onHover(k)} onMouseLeave={() => onHover(null)} onFocus={() => onHover(k)} onBlur={() => onHover(null)}
      aria-label={`${name}: ${typeof value === "string" || typeof value === "number" ? value : ""} ${unit ?? ""}, ${STATE_LABEL[state]}`}
    >
      <div className="vhead">
        <span className="vname">{name}</span>
        {state !== "NONE" ? <StateTag s={state} /> : <span className="vico" style={{ color: "#c3ccc8" }}><Icon name={icon} size={22} /></span>}
      </div>
      <div className="vnum">{value}{unit && <small>{unit}</small>}</div>
      {chart ?? (state === "NONE" ? <div className="vempty">No reading yet</div> : null)}
    </div>
  );
}

function Score({ label, value, target, done }: { label: string; value: number; target: number; done: boolean }) {
  const scale = target * 1.5;
  const breached = value > target;
  return (
    <div className="score">
      <div className="lbl"><span>{label}</span><span>{value.toFixed(1)} / {target} min {done ? "· done" : ""}</span></div>
      <div className="track" role="meter" aria-valuenow={Number(value.toFixed(1))} aria-valuemin={0} aria-valuemax={scale} aria-label={label}>
        <div className={`fillbar ${breached ? "bad" : ""}`} style={{ width: `${Math.min(100, (value / scale) * 100)}%` }} />
        <div className="marker" style={{ left: `${(target / scale) * 100}%` }} title={`Target ${target} min`} />
      </div>
    </div>
  );
}

function worst(r: Vitals): VState {
  const order: VState[] = ["CRIT", "HIGH", "LOW", "NORMAL"];
  const all = (["bp", "pulse", "spo2", "glucose", "resp", "temp", "avpu"] as VitalKey[]).map((k) => vitalState(k, r));
  return order.find((s) => all.includes(s)) ?? "NONE";
}

/** A mark as shown on the figure: one of this request, or of an earlier request from the same number. */
type ShownMark = BodyMark & { caseId?: number; code?: string };
/** What a mark says: the finding, or its note when the finding is only "Other" (an area the caller reported in the app). */
const complaint = (m: BodyMark) => (m.finding === "OTHER" && m.note ? m.note : FINDING_LABEL[m.finding]);
const yearOf = (iso: string) => new Date(iso).getFullYear();
const dayLabel = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

/* ---------------------------------------------------------------- the page */
export function PatientView({ user, caseId, live, now, onError }: Props) {
  const [detail, setDetail] = useState<Case | null>(null);
  const [view, setView] = useState<BodyView>("front");
  const [selected, setSelected] = useState<BodyRegion | null>(null);
  const [finding, setFinding] = useState<BodyFinding>("PAIN");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [hoverVital, setHoverVital] = useState<VitalKey | null>(null);
  const [activeMark, setActiveMark] = useState<number | null>(null);
  const [guide, setGuide] = useState("");
  const [past, setPast] = useState<HistoryItem[]>([]);
  const [year, setYear] = useState<number | null>(null); // null: this request
  const [openRegion, setOpenRegion] = useState<BodyRegion | null>(null);
  const [showDetail, setShowDetail] = useState(false);
  const mayReadHistory = can(user, "clinical.view");
  useEffect(() => {
    if (!mayReadHistory) return;
    let on = true;
    api.history(caseId).then((rows) => { if (on) setPast(rows); }).catch(() => undefined);
    return () => { on = false; };
  }, [caseId, mayReadHistory]);

  const reload = useCallback(() => api.case(caseId).then((c) => setDetail((p) => newer(p, c))).catch((e) => onError((e as Error).message)), [caseId, onError]);
  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { if (live.lastCaseUpdate?.id === caseId) reload(); }, [live.lastCaseUpdate, caseId, reload]);

  const summary = live.cases.get(caseId);
  const c: Case | null = detail && summary && summary.updated_at > detail.updated_at
    ? { ...summary, events: detail.events, vitals: detail.vitals, guidance: detail.guidance, body_marks: detail.body_marks, treatment_updates: detail.treatment_updates }
    : detail;

  if (!c) return <div className="pv"><div className="pv-card">Loading patient…</div></div>;

  const clinical = can(user, "clinical.view");
  const canMark = can(user, "body.mark") && c.is_active;
  const canGuide = can(user, "guidance.give") && c.is_active;

  async function act(fn: () => Promise<Case>) {
    setBusy(true);
    try {
      const next = await fn();
      setDetail((p) => newer(p, next));
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const rows = c.vitals ?? [];
  const chron = [...rows].reverse();
  const marks = c.body_marks ?? [];
  const pastYears = [...new Set(past.filter((h) => (h.body_marks ?? []).length > 0).map((h) => yearOf(h.created_at)))].sort((a, b) => b - a);
  const shown: ShownMark[] = year == null ? marks
    : past.filter((h) => yearOf(h.created_at) === year).flatMap((h) => (h.body_marks ?? []).map((m) => ({ ...m, caseId: h.id, code: h.code })));
  const onView = regionsOn(view);
  const hiddenMarks = shown.filter((m) => !onView.has(m.region)).length;
  const openMarks = openRegion ? shown.filter((m) => m.region === openRegion) : [];
  const openAnchor = openRegion && openMarks.length ? regionAnchor(view, openRegion) : null;
  const openAt = openAnchor ? figurePercent(view, openAnchor) : null;
  const pickYear = (y: number | null) => { setYear(y); setOpenRegion(null); setShowDetail(false); setSelected(null); };
  const active = marks.find((m) => m.id === activeMark);
  const linked = new Set<BodyRegion>(hoverVital ? VITAL_AREA[hoverVital] : active ? [active.region] : []);
  const sla = liveSla(c, now);

  const pick = (r: BodyRegion) => {
    setSelected(r);
    if (BACK_REGIONS.includes(r)) setView("back");
    else if (FRONT_ONLY.includes(r)) setView("front");
  };
  const lastGuide = (c.guidance ?? []).at(-1);
  const pulse = latestWith(rows, "pulse");
  const bp = latestWith(rows, "bp");
  const spo2 = latestWith(rows, "spo2");
  const glucose = latestWith(rows, "glucose");
  const resp = latestWith(rows, "resp");
  const temp = latestWith(rows, "temp");
  const avpu = latestWith(rows, "avpu");
  const vc = (k: VitalKey) => ({ k, onHover: setHoverVital, linked: hoverVital === k });
  const initials = (c.patient_name ?? "").split(/\s+/).filter(Boolean).slice(0, 2).map((s) => s[0]?.toUpperCase()).join("") || "?";

  return (
    <div className="pv">
      <div className="pv-frame">
        <div className="pv-crumbs">
          <a href={href("ops", String(c.id))}><Icon name="back" size={14} /> Operations</a>
          <span aria-hidden>‹</span>
          <b>{c.code}</b>
          <span className={`prio ${c.priority}`}>{c.priority}</span>
          <span className={`status s-${c.bucket ?? "none"}`}>{STATUS_LABEL[c.status]}</span>
          <span className="spacer" />
          <span className="small">{c.area}{c.ward ? ` · ward ${c.ward_number} ${c.ward}` : ""} · via {c.source === "CALL" ? "phone" : "app"}</span>
        </div>

        {!clinical ? (
          <div className="pv-card"><p className="muted">Patient details, vitals and the body figure are hidden for your role.</p></div>
        ) : (
          <div className="pv-grid">
            {/* ---------------- left: who and what */}
            <div className="pv-col">
              <div className="pv-card flat">
                <h1 className="pv-title">Patient's<br />insights</h1>
                <div className="pv-stat" style={{ marginTop: 14 }}>
                  <span className={`v ${c.priority}`}>{c.priority.charAt(0) + c.priority.slice(1).toLowerCase()}</span>
                  <span className="l">{c.emergency_type ? EMERGENCY_LABEL[c.emergency_type] ?? c.emergency_type : "Priority"}</span>
                </div>
                <div className="pv-stat" style={{ marginTop: 12 }}>
                  <span className="v">{caseClock(c, now)}</span>
                  <span className="l">{c.closed_at ? "From SOS until it was closed" : "Since SOS"}</span>
                </div>
              </div>

              <div className="pv-card">
                <div className="pv-patient">
                  <div className="avatar lg" aria-hidden>{initials}</div>
                  <div className="pv-kv"><div className="k">Name</div><div className="v">{c.patient_name ?? "Not identified"}</div></div>
                  <div className="pv-kv"><div className="k">Doctor assigned</div><div className="v">{lastGuide ? actorLabel(lastGuide.actor).replace(/^Doctor /, "Dr ") : "Not yet"}</div></div>
                  <div className="pv-kv"><div className="k">Age</div><div className="v">{c.patient_age != null ? `${c.patient_age_approx ? "~" : ""}${c.patient_age} yrs` : "Unknown"}</div></div>
                  <div className="pv-kv"><div className="k">Sex</div><div className="v">{c.patient_sex ? SEX_LABEL[c.patient_sex] : "Unknown"}</div></div>
                </div>
                <div className="pv-chips">
                  <span className="chip">Conditions: {c.patient_conditions ?? "none recorded"}</span>
                  <span className="chip">Allergies: {c.patient_allergies ?? "none recorded"}</span>
                </div>
                <p className="small" style={{ margin: 0 }}>{c.description || "No description"}</p>
              </div>

              <div className="pv-card">
                <div className="row"><h4>Case progress</h4><span className="small muted">{STATUS_LABEL[c.status]}</span></div>
                <Journey status={c.status} />
              </div>

              <div className="pv-card pv-guide">
                <h3>Medical guidance</h3>
                {(c.guidance ?? []).length === 0 && <p className={c.is_active ? "warn small" : "muted small"} style={{ margin: 0 }}>No guidance given yet.</p>}
                {[...(c.guidance ?? [])].reverse().slice(0, 3).map((g) => (
                  <div key={g.id} className="g-item">
                    <div className="small muted">{clock(g.at)} · {actorLabel(g.actor)}</div>
                    <div>{g.text}</div>
                  </div>
                ))}
                {canGuide && (
                  <>
                    <textarea rows={3} maxLength={1000} placeholder="Guidance for the responders (sent to them live)" value={guide} onChange={(e) => setGuide(e.target.value)} />
                    <button className="dark" disabled={busy || !guide.trim()} onClick={() => { const t = guide.trim(); setGuide(""); void act(() => api.guidance(c.id, t)); }}>
                      Send guidance
                    </button>
                  </>
                )}
              </div>
            </div>

            {/* ---------------- centre: the body */}
            <div className="pv-col">
              <div className="pv-card body-card">
                <div className="body-view-tag">
                  <span className="chip">{view === "front" ? "Front view" : "Back view"}</span>
                  {hiddenMarks > 0 && <span className="chip dot CRIT">{hiddenMarks} on the {view === "front" ? "back" : "front"}</span>}
                  {year != null && <span className="chip">Earlier requests, {year} · read only</span>}
                </div>
                <div className="body-years" role="group" aria-label="Diagnosis history">
                  <b>Diagnosis history</b>
                  <button className={year == null ? "on" : ""} aria-pressed={year == null} onClick={() => pickYear(null)}>This request</button>
                  {pastYears.map((y) => (
                    <button key={y} className={year === y ? "on" : ""} aria-pressed={year === y} onClick={() => pickYear(y)}>{y}</button>
                  ))}
                  {pastYears.length === 0 && <span className="small muted">No earlier marks<br />from this number</span>}
                </div>
                <div className={`body-stage ${view === "front" ? "photo" : ""}`}>
                  <BodyFigure
                    view={view} marks={shown} canMark={canMark && year == null} selected={selected} onSelect={pick}
                    linked={linked} vitalState={year == null ? areaStates(rows) : new Map()} activeMark={activeMark} onHoverMark={setActiveMark}
                    openRegion={openRegion} onPickMark={(r) => { setShowDetail(false); setOpenRegion((p) => (p === r ? null : r)); }}
                  />
                  {openRegion && openAt && (
                    <div className={`mark-pop ${openAt.rightHalf ? "left" : ""} ${openAt.lowerHalf ? "up" : ""}`} style={openAt.style} role="dialog" aria-label={`${REGION_LABEL[openRegion]} details`}>
                      <button className="x" aria-label="Close" onClick={() => setOpenRegion(null)}><Icon name="close" size={12} /></button>
                      <div className="where">{REGION_LABEL[openRegion]}</div>
                      <div><span className="muted">Complaint:</span> {[...new Set(openMarks.map(complaint))].join(", ")}</div>
                      <div><span className="muted">Last update:</span> {dayLabel(openMarks.map((m) => m.at).sort().at(-1)!)}</div>
                      {showDetail && (
                        <ul>
                          {openMarks.map((m) => (
                            <li key={m.id}>
                              <b>{complaint(m)}</b>{m.note && m.note !== complaint(m) ? `: ${m.note}` : ""}
                              <div className="small muted">
                                {dayLabel(m.at)}, {clock(m.at)} · {actorLabel(m.actor)}
                                {m.caseId != null && <> · <a href={href("case", String(m.caseId))}>{m.code}</a></>}
                              </div>
                            </li>
                          ))}
                        </ul>
                      )}
                      <button className="show" onClick={() => setShowDetail((s) => !s)}>{showDetail ? "Hide detail" : "Show detail"}</button>
                    </div>
                  )}
                </div>
                <div className="body-legend" aria-hidden>
                  <span><i style={{ background: "#3aa935" }} /> Marked by the doctor (click for details)</span>
                  <span><i style={{ background: "#f2a516" }} /> Vital out of range</span>
                  <span><i style={{ background: "#1fae5b" }} /> Linked to a vital</span>
                </div>
                <div className="body-tools">
                  <button className={`round ${view === "front" ? "on" : ""}`} title="Front view" aria-label="Front view" aria-pressed={view === "front"} onClick={() => setView("front")}><Icon name="front" /></button>
                  <button className={`round ${view === "back" ? "on" : ""}`} title="Back view" aria-label="Back view" aria-pressed={view === "back"} onClick={() => setView("back")}><Icon name="rotate" /></button>
                  {selected && <button className="round" title="Clear selection" aria-label="Clear selection" onClick={() => setSelected(null)}><Icon name="close" /></button>}
                </div>
              </div>

              <div className="pv-card">
                <div className="row"><h4>Marked areas ({marks.length})</h4>{canMark && <span className="small muted">Click the body or choose an area</span>}</div>
                {marks.length === 0 && <p className="muted small" style={{ margin: 0 }}>No areas marked yet.</p>}
                <ul className="mark-list">
                  {marks.map((m) => (
                    <li key={m.id} className={m.id === activeMark ? "active" : ""} onMouseEnter={() => setActiveMark(m.id)} onMouseLeave={() => setActiveMark(null)}>
                      <span className="mdot" style={URGENT_FINDINGS.includes(m.finding) ? undefined : { background: "#f2a516", boxShadow: "0 0 0 4px #fff3dc" }} />
                      <span className="mtext">
                        <b>{complaint(m)}</b> · {REGION_LABEL[m.region]}
                        {m.note && m.note !== complaint(m) && <div className="small">{m.note}</div>}
                        <div className="small muted">{clock(m.at)} · {actorLabel(m.actor)}</div>
                      </span>
                      {canMark && <button className="danger" disabled={busy} onClick={() => act(() => api.removeBodyMark(c.id, m.id))} aria-label={`Remove ${FINDING_LABEL[m.finding]} on ${REGION_LABEL[m.region]}`}>Remove</button>}
                    </li>
                  ))}
                </ul>
                {canMark && (
                  <div className="mark-form">
                    <label className="small">Area
                      <select value={selected ?? ""} onChange={(e) => e.target.value && pick(e.target.value as BodyRegion)}>
                        <option value="">Choose…</option>
                        {(Object.keys(REGION_LABEL) as BodyRegion[]).map((r) => <option key={r} value={r}>{REGION_LABEL[r]}</option>)}
                      </select>
                    </label>
                    <label className="small">Finding
                      <select value={finding} onChange={(e) => setFinding(e.target.value as BodyFinding)}>
                        {(Object.keys(FINDING_LABEL) as BodyFinding[]).map((f) => <option key={f} value={f}>{FINDING_LABEL[f]}</option>)}
                      </select>
                    </label>
                    <input className="full" placeholder="Note (optional)" maxLength={300} value={note} onChange={(e) => setNote(e.target.value)} />
                    <button className="primary full" disabled={busy || !selected}
                      onClick={() => { const r = selected!; const n = note.trim(); setNote(""); setSelected(null); void act(() => api.bodyMark(c.id, { region: r, finding, note: n || undefined })); }}>
                      {selected ? `Mark ${FINDING_LABEL[finding].toLowerCase()} on ${REGION_LABEL[selected].toLowerCase()}` : "Choose an area to mark"}
                    </button>
                  </div>
                )}
              </div>

              <div className="pv-card">
                <div className="row">
                  <div>
                    <div className="small muted">{c.hospital_name ? "Destination hospital" : "Location"}</div>
                    <div style={{ fontSize: 22, fontWeight: 500, letterSpacing: "-0.02em" }}>{c.hospital_name ?? c.area ?? "Unknown area"}</div>
                  </div>
                  <span className={`chip dot ${c.prealert?.status === "DECLINED" ? "CRIT" : c.prealert?.status === "SENT" ? "HIGH" : ""}`}>
                    {c.prealert ? { SENT: "Pre-alert sent", ACCEPTED: "Accepted", DECLINED: "Declined", CANCELLED: "Cancelled" }[c.prealert.status] : c.is_active ? "Active" : "Closed"}
                  </span>
                </div>
                <Score label="SOS → responder assigned" value={sla.assign} target={sla.assignTarget} done={sla.assignDone} />
                <Score label="SOS → first responder on scene" value={sla.onScene} target={sla.onSceneTarget} done={sla.onSceneDone} />
              </div>
            </div>

            {/* ---------------- right: vitals linked to the body */}
            <div className="pv-col right">
              <div className="vgrid">
                <VCard {...vc("bp")} name="Blood pressure" icon="drop" value={bp ? `${bp.bp_systolic}/${bp.bp_diastolic}` : "–"} state={vitalState("bp", bp)}
                  chart={bp ? <BpBars rows={chron} /> : undefined} />
                <VCard {...vc("pulse")} name="Heart rate" icon="heart" value={pulse ? pulse.pulse : "–"} unit={pulse ? "BPM" : undefined} state={vitalState("pulse", pulse)}
                  chart={pulse ? <Ecg bpm={pulse.pulse} /> : undefined} />
                <VCard {...vc("spo2")} name="Oxygen (SpO₂)" icon="lungs" value={spo2 ? spo2.spo2 : "–"} unit={spo2 ? "%" : undefined} state={vitalState("spo2", spo2)}
                  chart={spo2 ? <WaveArea id="w-spo2" values={chron.filter((r) => r.spo2 != null).map((r) => r.spo2!)} color="#3b7fd9" min={80} max={100} /> : undefined} />
                <VCard {...vc("glucose")} name="Glucose level" icon="drop" value={glucose ? glucose.glucose_mgdl : "–"} unit={glucose ? "mg/dL" : undefined} state={vitalState("glucose", glucose)}
                  chart={glucose ? <WaveArea id="w-glu" values={chron.filter((r) => r.glucose_mgdl != null).map((r) => r.glucose_mgdl!)} color="#1fae5b" min={40} max={300} /> : undefined} />
              </div>
              <div className="vgrid3">
                <VCard {...vc("resp")} small name="Breathing" icon="wind" value={resp ? resp.resp_rate : "–"} unit={resp ? "/min" : undefined} state={vitalState("resp", resp)} />
                <VCard {...vc("temp")} small name="Temperature" icon="thermo" value={temp ? temp.temperature_c : "–"} unit={temp ? "°C" : undefined} state={vitalState("temp", temp)} />
                <VCard {...vc("avpu")} small name="Consciousness" icon="brain" value={avpu?.avpu ?? "–"} unit={avpu?.avpu ? AVPU_LABEL[avpu.avpu].replace("Responds to ", "") : undefined} state={vitalState("avpu", avpu)} />
              </div>
              <div className={`vcard heart-card ${hoverVital === "pulse" ? "linked" : ""}`} tabIndex={0}
                onMouseEnter={() => setHoverVital("pulse")} onMouseLeave={() => setHoverVital(null)} onFocus={() => setHoverVital("pulse")} onBlur={() => setHoverVital(null)}>
                <div style={{ fontSize: 26, fontWeight: 500, letterSpacing: "-0.02em" }}>Heart-rate activity</div>
                <div style={{ fontWeight: 500 }}>Latest pulse{pulse ? ` · ${clock(pulse.taken_at)}` : ""}</div>
                <div className="small muted" style={{ maxWidth: "60%" }}>An adult's resting heart rate is usually 60–100 beats per minute (indicative only).</div>
                <div className="big">{pulse?.pulse ?? "–"}<small>bpm</small></div>
                <HeartArt bpm={pulse?.pulse ?? null} />
              </div>
              <div className="res-tiles">
                <div className="res-tile">
                  <span className="n">01</span>
                  <span className="t">{c.bike_code ?? "No bike yet"}</span>
                  <span className="s">First responder{c.bike_code ? ` · ${STATUS_LABEL[c.status]}` : ""}</span>
                  <span style={{ color: "#2f6b4f" }}><Icon name="bike" size={40} stroke={1.5} className="tile-ico" /></span>
                </div>
                <div className="res-tile">
                  <span className="n">02</span>
                  <span className="t">{c.ambulance_code ?? "No ambulance"}</span>
                  <span className="s">{c.ambulance_code ? (c.prealert?.eta_min != null ? `ETA ${c.prealert.eta_min} min` : "Assigned") : "Not requested"}</span>
                  <span style={{ color: "#3b7fd9" }}><Icon name="ambulance" size={40} stroke={1.5} /></span>
                </div>
                <div className="res-tile">
                  <span className="n">03</span>
                  <span className="t">{c.hospital_name ?? "No hospital"}</span>
                  <span className="s">{c.needed_specialty ?? "Specialty not set"}</span>
                  <span style={{ color: "#e5484d" }}><Icon name="hospital" size={40} stroke={1.5} /></span>
                </div>
              </div>
            </div>
          </div>
        )}

        {clinical && (
          <div className="pv-card" style={{ marginTop: 16 }}>
            <div className="row"><h2>Vitals readings</h2><span className="pv-note">Status uses indicative adult ranges, not a diagnosis.</span></div>
            {rows.length === 0 ? <p className="muted small">No readings yet. They appear here as soon as the responder records them.</p> : (
              <div className="table-scroll">
                <table className="vt-table">
                  <thead><tr><th>Time</th><th>Blood pressure</th><th>Heart rate</th><th>SpO₂</th><th>Breathing</th><th>Glucose</th><th>Consciousness</th><th>By</th><th>Summary</th></tr></thead>
                  <tbody>
                    {rows.map((r) => {
                      const s = worst(r);
                      return (
                        <tr key={r.id}>
                          <td>{clock(r.taken_at)}</td>
                          <td>{r.bp_systolic != null ? `${r.bp_systolic}/${r.bp_diastolic} mmHg` : "–"}</td>
                          <td>{r.pulse != null ? `${r.pulse} bpm` : "–"}</td>
                          <td>{r.spo2 != null ? `${r.spo2}%` : "–"}</td>
                          <td>{r.resp_rate != null ? `${r.resp_rate}/min` : "–"}</td>
                          <td>{r.glucose_mgdl != null ? `${r.glucose_mgdl} mg/dL` : "–"}</td>
                          <td>{r.avpu ? AVPU_LABEL[r.avpu] : "–"}</td>
                          <td className="muted">{actorLabel(r.actor)}</td>
                          <td><span className={`vt-pill ${s === "NORMAL" ? "" : s}`}>{STATE_LABEL[s]}</span></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
