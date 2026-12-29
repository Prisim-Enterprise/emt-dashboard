import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ApiError, api, blobUrl } from "../api";
import { liveSla, overrideTargets } from "../flow";
import { AVPU_LABEL, DECLINE_LABEL, EMERGENCY_LABEL, OUTCOME_LABEL, SEX_LABEL, STATUS_LABEL, TREATMENT_LABEL, actorLabel, ageLabel, caseClock, clock, since } from "../format";
import { http } from "../api";
import { CloseCaseDialog } from "./CloseCaseDialog";
import { ChatPanel } from "./ChatPanel";
import { Icon } from "./icons";
import { can, canMoveTo } from "../auth";
import { ALERT_LABEL } from "../alerts";
import { href } from "../router";
import type { AlertItem, Case, ChatMessage, DuplicateLink, HistoryItem, Hospital, HospitalOptions, Me, PatientInput, Priority, Responder, Specialty, Status, Vitals } from "../types";

interface Props {
  user: Me;
  summary: Case;
  lastUpdate: Case | null;
  hospitals: Hospital[];
  now: number;
  /** Open alerts for this case (from the live feed) and the whole open set, which changes whenever one does. */
  alerts: AlertItem[];
  alertsVersion: unknown;
  canAck: boolean;
  onAck: (id: number) => Promise<void>;
  onError: (msg: string) => void;
  onClose: () => void;
  /** Open another case (a duplicate link in the timeline or the comparison). */
  onOpenCase: (id: number) => void;
  /** Unread chat messages on this case, the newest live chat message, and "the chat tab is on screen" for the shell. */
  unread: number;
  lastChat: ChatMessage | null;
  onChatVisible: (visible: boolean) => void;
}

/** Changes when the phones that the history is matched on change. */
function c_phones(c: Case): string {
  return `${c.caller_phone ?? ""}|${c.patient_phone ?? ""}`;
}

function SlaBar({ label, value, target, done, breached }: { label: string; value: number; target: number; done: boolean; breached: boolean }) {
  const pct = Math.min(100, (value / target) * 100);
  return (
    <div className="sla">
      <div className="row small">
        <span>{label}</span>
        <span className={breached ? "bad" : done ? "good" : ""}>
          {value.toFixed(1)} / {target} min {done ? "✓" : ""}
        </span>
      </div>
      <div className="bar">
        <div className={`fill ${breached ? "bad" : done ? "good" : ""}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

const EVENT_TITLE: Record<string, string> = {
  ADDITIONAL_CALLER: "Additional caller",
  MERGED_INTO: "Merged as duplicate",
  NOT_DUPLICATE: "Not a duplicate",
  PREALERT_SENT: "Pre-alert sent",
  PREALERT_ACCEPTED: "Pre-alert accepted",
  PREALERT_DECLINED: "Pre-alert declined",
  PREALERT_CANCELLED: "Pre-alert cancelled",
  CLINICAL: "Clinical details",
  FEEDBACK: "Feedback",
};
const PRIO_RANK: Record<Priority, number> = { NORMAL: 0, HIGH: 1, CRITICAL: 2 };

const TRIED_REASON: Record<string, string> = { DECLINED: "declined", TIMED_OUT: "timed out", NO_ANSWER: "no answer" };

/** The nearest free vehicles of one type with their details. Without `onAssign` the list is for information only. */
function Candidates({ caseId, type, onAssign }: { caseId: number; type: "BIKE" | "AMBULANCE"; onAssign?: (r?: Responder) => void }) {
  const [list, setList] = useState<Responder[] | null>(null);
  useEffect(() => {
    let live = true;
    const load = () => api.candidates(caseId, type).then((l) => live && setList(l)).catch(() => undefined);
    load();
    // Every reload is paid for (database traffic): none while this browser tab is in the background, one when it is back.
    const t = window.setInterval(() => { if (!document.hidden) load(); }, 15000);
    const back = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", back);
    return () => {
      live = false;
      window.clearInterval(t);
      document.removeEventListener("visibilitychange", back);
    };
  }, [caseId, type]);

  if (!list) return <p className="muted small">Finding nearest {type === "BIKE" ? "bikes" : "ambulances"}…</p>;
  if (!list.length) return <p className="bad small">No {type === "BIKE" ? "bike" : "ambulance"} available. Escalate.</p>;
  return (
    <div className="cands">
      <div className="small muted">Nearest available (straight-line ETA estimate)</div>
      {list.map((r, i) => (
        <div key={r.id} className="cand">
          <span>
            <b>{r.code}</b> <span className="muted">{r.area}</span>
            {r.stale && <span className="warn"> · GPS stale</span>}
            {r.already_tried && <span className="tried"> · already tried: {TRIED_REASON[r.tried_reason ?? ""] ?? "did not accept"}</span>}
            <span className="cand-info" data-testid="cand-info">
              {[
                r.registration_no,
                r.ambulance_level,
                r.operator === "PARTNER" ? `Partner${r.partner ? `: ${r.partner}` : ""}` : r.ownership === "RENTED" ? `Rented${r.rented_from ? ` from ${r.rented_from}` : ""}` : "Own fleet",
                r.crew_name ? `Crew: ${r.crew_name}` : "No crew name on record",
              ].filter(Boolean).join(" · ")}
              {r.contact_phone && <> · <a href={`tel:${r.contact_phone}`}>{r.contact_phone}</a></>}
            </span>
          </span>
          <span className="muted">
            {r.distance_km} km · ~{r.eta_min} min
          </span>
          {onAssign ? (
            <button className={i === 0 ? "primary" : ""} onClick={() => onAssign(r)}>
              Assign
            </button>
          ) : <span />}
        </div>
      ))}
    </div>
  );
}

/** Dispatch sees both fleets for a case waiting for a vehicle, side by side, and assigns from either list. */
function VehiclePicker({ caseId, decision, hospitalPicker, onBike, onAmbulance }: {
  caseId: number; decision: "BIKE" | "AMBULANCE" | null; hospitalPicker: ReactNode;
  onBike: (r?: Responder) => void; onAmbulance: (r?: Responder) => void;
}) {
  const [tab, setTab] = useState<"BIKE" | "AMBULANCE">(decision ?? "BIKE");
  return (
    <div className="vehicle-picker" data-testid="vehicle-picker">
      <div className="seg">
        {(["BIKE", "AMBULANCE"] as const).map((t) => (
          <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
            {t === "BIKE" ? "Bikes" : "Ambulances"}{decision === t ? " · doctor's choice" : ""}
          </button>
        ))}
      </div>
      {tab === "BIKE" && (
        <>
          {decision === "AMBULANCE" && <p className="small warn" data-testid="locked-note">The doctor decided an ambulance for this case, so a bike cannot be assigned. The bikes are listed for information; the doctor can change the decision.</p>}
          <Candidates caseId={caseId} type="BIKE" onAssign={decision === "AMBULANCE" ? undefined : onBike} />
        </>
      )}
      {tab === "AMBULANCE" && (
        <>
          {decision === "BIKE" && <p className="small warn" data-testid="locked-note">The doctor decided a bike for this case, so an ambulance cannot be assigned yet. The ambulances are listed for information; the doctor can change the decision, and the bike crew can ask for an ambulance from the scene.</p>}
          {decision !== "BIKE" && hospitalPicker}
          <Candidates caseId={caseId} type="AMBULANCE" onAssign={decision === "BIKE" ? undefined : onAmbulance} />
        </>
      )}
    </div>
  );
}

type TimelineItem =
  | { kind: "event"; at: string; event: NonNullable<Case["events"]>[number] }
  | { kind: "alert"; at: string; key: string; title: string; note?: string }
  | { kind: "treatment"; at: string; key: string; title: string; note?: string }
  | { kind: "guidance"; at: string; key: string; title: string; note?: string };

/** Status changes and the case's alerts (raised, escalated, acknowledged, resolved) in one time-ordered list. */
function timeline(c: Case, history: AlertItem[]): TimelineItem[] {
  const items: TimelineItem[] = (c.events ?? []).map((event) => ({ kind: "event", at: event.at, event }));
  for (const t of c.treatment_updates ?? []) {
    items.push({ kind: "treatment", at: t.at, key: `t${t.id}`, title: `Treatment: ${TREATMENT_LABEL[t.status] ?? t.status}`, note: `${t.text ? `${t.text} · ` : ""}${t.hospital_name} · ${actorLabel(t.actor)}` });
  }
  for (const g of c.guidance ?? []) {
    items.push({ kind: "guidance", at: g.at, key: `g${g.id}`, title: `Medical guidance · ${actorLabel(g.actor)}`, note: g.text });
  }
  for (const a of history) {
    const label = ALERT_LABEL[a.alert_type] ?? a.alert_type;
    items.push({ kind: "alert", at: a.created_at, key: `a${a.id}`, title: `Alert: ${label}`, note: a.message });
    if (a.escalated_at) items.push({ kind: "alert", at: a.escalated_at, key: `a${a.id}x`, title: `Escalated: ${label}`, note: `Also sent to ${a.roles.join(", ")}` });
    if (a.acknowledged_at) items.push({ kind: "alert", at: a.acknowledged_at, key: `a${a.id}k`, title: `Acknowledged: ${label}`, note: actorLabel(a.acknowledged_by ?? "") });
    if (a.resolved_at) items.push({ kind: "alert", at: a.resolved_at, key: `a${a.id}r`, title: `Resolved: ${label}` });
  }
  return items.sort((x, y) => x.at.localeCompare(y.at));
}

function DuplicateCard({ c, link, busy, onMerge, onDismiss, onOpenCase }: {
  c: Case; link: DuplicateLink; busy: boolean; onMerge: (raisePriority: boolean) => void; onDismiss: () => void; onOpenCase: (id: number) => void;
}) {
  const higher = PRIO_RANK[c.priority] > PRIO_RANK[link.other_priority];
  const [asking, setAsking] = useState(false);
  const [raise, setRaise] = useState(false);
  const ago = (min: number) => (min < 1 ? "under a minute" : `${Math.round(min)} min`);
  return (
    <div className="dup-card">
      <div className="small">
        {link.distance_m} m away, opened {ago(link.minutes_apart)} before this one.
      </div>
      <table className="dup-compare">
        <thead>
          <tr><th /><th>This case<br />{c.code}</th><th>Other case<br /><button className="dup-link" onClick={() => onOpenCase(link.other_case_id)}>{link.other_code}</button></th></tr>
        </thead>
        <tbody>
          <tr><th>Time</th><td>{clock(c.created_at)}</td><td>{clock(link.other_created_at)}</td></tr>
          <tr><th>Distance</th><td>-</td><td>{link.distance_m} m</td></tr>
          <tr><th>What happened</th><td>{c.description || "No description"}</td><td>{link.other_description || "No description"}</td></tr>
          <tr><th>Caller</th><td>{c.caller_name ?? "unknown"}{c.caller_phone ? `, ${c.caller_phone}` : ""}</td><td>{link.other_caller_name ?? "unknown"}{link.other_caller_phone ? `, ${link.other_caller_phone}` : ""}</td></tr>
          <tr><th>Status</th><td>{STATUS_LABEL[c.status]} ({c.priority.toLowerCase()})</td><td>{STATUS_LABEL[link.other_status]} ({link.other_priority.toLowerCase()})</td></tr>
        </tbody>
      </table>
      {asking ? (
        <div className="dup-note">
          <p className="small">
            Merge {c.code} into {link.other_code}? {c.code} is closed as a duplicate{c.bike_code || c.ambulance_code ? " and its responder is released" : ""}, and this caller is added to {link.other_code}.
          </p>
          {higher && (
            <label className="small toggle inline">
              <input type="checkbox" checked={raise} onChange={(e) => setRaise(e.target.checked)} />
              Also raise {link.other_code} from {link.other_priority.toLowerCase()} to {c.priority.toLowerCase()} (this case was triaged higher)
            </label>
          )}
          <div className="btns">
            <button className="primary" disabled={busy} onClick={() => onMerge(raise)}>Confirm merge</button>
            <button disabled={busy} onClick={() => setAsking(false)}>Back</button>
          </div>
        </div>
      ) : (
        <div className="btns">
          <button className="primary" disabled={busy} onClick={() => setAsking(true)}>Merge into {link.other_code}</button>
          <button disabled={busy} onClick={onDismiss}>Not a duplicate</button>
        </div>
      )}
    </div>
  );
}

/** Keep whichever copy is newer, so a slow fetch can't overwrite a fresher live update. */
function newer(prev: Case, next: Case): Case {
  return next.updated_at >= prev.updated_at ? next : prev;
}

export function CaseDetail({ user, summary, lastUpdate, hospitals, now, alerts, alertsVersion, canAck, onAck, onError, onClose, onOpenCase, unread, lastChat, onChatVisible }: Props) {
  const [detail, setDetail] = useState<Case>(summary);
  const [busy, setBusy] = useState(false);
  const [hospitalId, setHospitalId] = useState<number | "">(summary.hospital_id ?? "");
  const [note, setNote] = useState("");
  const [history, setHistory] = useState<AlertItem[]>([]);
  const [closing, setClosing] = useState(false);
  const [opts, setOpts] = useState<HospitalOptions | null>(null);
  const [specialties, setSpecialties] = useState<Specialty[]>([]);
  const [past, setPast] = useState<HistoryItem[]>([]);
  const [tab, setTab] = useState<"case" | "chat">("case");

  // Live summary (from the WebSocket) wins when it's newer; the timeline comes from the fetched detail.
  const c: Case = summary.updated_at > detail.updated_at ? { ...summary, events: detail.events, duplicate_links: detail.duplicate_links, merged_cases: detail.merged_cases, vitals: detail.vitals, guidance: detail.guidance, body_marks: detail.body_marks, treatment_updates: detail.treatment_updates } : detail;
  const setC = useCallback((x: Case) => setDetail((p) => newer(p, x)), []);
  const reload = useCallback(() => api.case(summary.id).then(setC).catch(() => undefined), [summary.id, setC]);
  useEffect(() => {
    reload();
  }, [reload]);
  // Another app moved this case: refresh the timeline.
  useEffect(() => {
    if (lastUpdate?.id === summary.id) reload();
  }, [lastUpdate, summary.id, reload]);
  // The case's alert history (resolved ones too), refreshed whenever the live set of alerts changes.
  useEffect(() => {
    if (!can(user, "alerts.view")) return;
    let on = true;
    api.caseAlerts(summary.id).then((h) => on && setHistory(h)).catch(() => undefined);
    return () => { on = false; };
  }, [summary.id, alertsVersion, user]);
  useEffect(() => {
    if (c.hospital_id) setHospitalId(c.hospital_id);
  }, [c.hospital_id]);
  // Hospitals ranked for this case (beds, specialty, ETA); refreshed when the case or the bed data changes.
  useEffect(() => {
    if (!can(user, "cases.assign_hospital") || !c.is_active) { setOpts(null); return; }
    let on = true;
    api.hospitalOptions(c.id).then((o) => on && setOpts(o)).catch(() => undefined);
    return () => { on = false; };
  }, [c.id, c.needed_specialty_id, c.hospital_id, c.status, c.is_active, hospitals, user]);
  // Earlier cases from the same caller or patient phone (only for roles that may view clinical data).
  const clinical = can(user, "clinical.view");
  useEffect(() => {
    if (!clinical) { setPast([]); return; }
    let on = true;
    api.history(summary.id).then((h) => on && setPast(h)).catch(() => undefined);
    return () => { on = false; };
  }, [summary.id, clinical, c_phones(detail)]);
  useEffect(() => {
    if (!can(user, "master.view")) return;
    http.get<Specialty[]>("/specialties").then((s) => setSpecialties(s.filter((x) => x.active))).catch(() => undefined);
  }, [user]);

  async function act(fn: () => Promise<Case>) {
    setBusy(true);
    try {
      setC(await fn());
      setNote("");
    } catch (e) {
      if (e instanceof ApiError && e.outcomeUnknown) {
        // The connection dropped while saving: do not offer a blind retry; show what is really recorded.
        onError("This may or may not have been saved. Refreshing the case; check it before trying again.");
        await reload();
      } else {
        onError((e as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }

  // What this user may do (from /api/me). Controls they can't use are hidden; the server still enforces it.
  const canTriage = can(user, "cases.triage");
  const canAssign = can(user, "cases.assign");
  const canHospital = can(user, "cases.assign_hospital");
  const canReassign = canMoveTo(user, "TRIAGED"); // "no answer: reassign" is a manual move
  const canHandover = canMoveTo(user, "HANDED_OVER");
  const canCloseCase = canMoveTo(user, "CLOSED");
  const canOverride = can(user, "cases.transition.any");
  const canDecide = can(user, "cases.decide");
  // A new case is the doctor's first; it comes to dispatch when the doctor decides or the wait runs out.
  const doctorWaitLeft = c.status === "NEW" && c.doctor_wait_until ? Math.ceil((Date.parse(c.doctor_wait_until) - now) / 1000) : 0;
  const withDoctor = doctorWaitLeft > 0;
  const decision = c.doctor_decision ?? null;
  const canAct = canTriage || canAssign || canHospital || canHandover || canCloseCase || canOverride;

  const canMerge = can(user, "cases.merge");
  // A merge answers with the primary case; this case itself is now closed as a duplicate, so reload it.
  async function mergeInto(l: DuplicateLink, raise: boolean): Promise<Case> {
    await api.merge(c.id, l.other_case_id, raise);
    return api.case(c.id);
  }
  const sla = liveSla(c, now);
  const st: Status = c.status;
  const hid = hospitalId === "" ? undefined : hospitalId;
  const triage = (p: Priority) => act(() => api.triage(c.id, p));
  const canClinical = can(user, "cases.clinical");
  const canFeedback = can(user, "feedback.give");
  // Closing needs an outcome, so it goes through the dialog.
  const go = (to: Status) => (to === "CLOSED" ? Promise.resolve(setClosing(true)) : act(() => api.transition(c.id, to, note || undefined)));

  const hospitalPicker = !canHospital ? null : (
    <label className="small">
      Destination hospital
      <select
        value={hospitalId}
        onChange={(e) => {
          const v = e.target.value === "" ? "" : Number(e.target.value);
          setHospitalId(v);
          if (v !== "" && ["AMBULANCE_ASSIGNED", "AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "BIKE_ON_SCENE"].includes(st))
            act(() => api.assignHospital(c.id, v));
        }}
      >
        <option value="">{opts?.suggested ? `Suggested: ${opts.suggested.name} (auto)` : "Best available (auto)"}</option>
        {(opts?.options ?? hospitals.map((h) => ({ id: h.id, name: h.name, beds_available: h.beds_available, beds_stale: h.beds_stale, bed_age_min: h.bed_age_min, specialty_match: null, eta_min: 0, declined: false }))).map((h) => (
          <option key={h.id} value={h.id} disabled={h.beds_available === 0}>
            {h.name} · {h.beds_available} beds ({h.beds_stale ? "stale, " : ""}{ageLabel(h.bed_age_min)} old)
            {h.eta_min ? ` · ETA ${h.eta_min} min` : ""}
            {h.specialty_match === true ? ` · has ${opts?.needed_specialty}` : h.specialty_match === false ? ` · no ${opts?.needed_specialty}` : ""}
            {h.declined ? " · declined" : ""}
          </option>
        ))}
      </select>
      {opts?.no_specialty_match && (
        <span className="warn small">No hospital with {opts.needed_specialty} has a free bed: showing the nearest with beds.</span>
      )}
    </label>
  );

  return (
    <aside className="detail">
      <button className="back-ops" onClick={onClose}>
        <Icon name="back" size={16} /> Back to Operations
      </button>
      <div className="detail-head">
        <div>
          <div className="row">
            <span className={`prio ${c.priority}`}>{c.priority}</span>
            <h2>{c.code}</h2>
          </div>
          <div className="muted small">
            {STATUS_LABEL[st]} · {c.area}{c.ward ? ` · ward ${c.ward_number} ${c.ward}` : ""} · {c.closed_at ? `lasted ${caseClock(c, now)}` : `SOS ${since(c.created_at, now)} ago`} · via {c.source === "CALL" ? "phone" : "app"}
            {c.source !== "CALL" && can(user, "patients.view") && <> · <a href={href("patients", `case-${c.id}`)}>Patient profiles and documents</a></>}
          </div>
          {c.cancelled_by_caller && (
            <div className="small cancel-note" data-testid="cancel-note">
              Cancelled by the caller in the app{c.closed_at ? ` at ${clock(c.closed_at)}` : ""}. {c.cancel_reason ? <>Reason: <b>{c.cancel_reason}</b></> : "No reason given."}
            </div>
          )}
          {c.auto_priority && (
            <div className="small auto-prio" data-testid="auto-priority">
              Auto: <b>{c.auto_priority}</b>{c.emergency_type ? ` (${(EMERGENCY_LABEL[c.emergency_type] ?? c.emergency_type).toLowerCase()})` : ""}
              {c.priority !== c.auto_priority ? <span className="warn"> · changed to {c.priority.toLowerCase()} by dispatch</span> : st === "NEW" ? " · waiting for you to confirm or change it" : " · confirmed"}
            </div>
          )}
        </div>
        <div className="row" style={{ flex: "none" }}>
          {clinical && (
            <a className="open-patient" href={href("case", String(c.id))}>Patient view ›</a>
          )}
          <button className="icon" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
      </div>

      {can(user, "chat.view") && (
        <div className="tabs detail-tabs" role="tablist">
          <button role="tab" aria-selected={tab === "case"} className={`tab ${tab === "case" ? "on" : ""}`} onClick={() => setTab("case")}>Case</button>
          <button role="tab" aria-selected={tab === "chat"} className={`tab ${tab === "chat" ? "on" : ""}`} onClick={() => setTab("chat")}>
            Chat{unread > 0 && tab !== "chat" && <span className="chat-badge">{unread}</span>}
          </button>
        </div>
      )}

      {tab === "chat" && can(user, "chat.view") && (
        <ChatPanel user={user} caseId={c.id} lastChat={lastChat} canCall={can(user, "chat.call")} onError={onError} onVisible={onChatVisible} />
      )}

      {tab === "case" && (<>
      <section>
        <p className="desc-lg">{c.description || "No description"}</p>
        <div className="small">
          Caller: {c.caller_name ?? "unknown"} {c.caller_phone && (clinical ? <a href={`tel:${c.caller_phone}`}>{c.caller_phone}</a> : <span>{c.caller_phone}</span>)}
        </div>
        <div className="small muted">
          {c.bike_code && <>🏍 {c.bike_code} </>}
          {c.ambulance_code && <>· 🚑 {c.ambulance_code} </>}
          {c.hospital_name && <>· 🏥 {c.hospital_name}</>}
        </div>
      </section>

      <CallerAppSection c={c} now={now} clinical={clinical} />

      {!clinical && (
        <section>
          <p className="muted small readonly-note">Patient details, vitals and medical notes are hidden for your role. Names and phone numbers are masked.</p>
        </section>
      )}

      {clinical && (
        <PatientSection c={c} busy={busy} canEdit={can(user, "patient.edit") && c.is_active} onSave={(p) => act(() => api.patient(c.id, p))} />
      )}

      {clinical && <VitalsSection rows={c.vitals ?? []} />}

      {clinical && (
        <GuidanceSection
          c={c} busy={busy} canGive={can(user, "guidance.give") && c.is_active}
          canTreat={can(user, "treatment.update") && !!c.hospital_id && (c.status === "HANDED_OVER" || c.status === "CLOSED")}
          onGuide={(text) => act(() => api.guidance(c.id, text))}
          onTreat={(status, text) => act(() => api.treatment(c.id, status, text))}
        />
      )}

      {clinical && past.length > 0 && (
        <section>
          <h3>Earlier cases from this phone ({past.length})</h3>
          <ul className="history">
            {past.map((h) => (
              <li key={h.id}>
                <button className="dup-link" onClick={() => onOpenCase(h.id)}>{h.code}</button>
                <span className="muted small"> {new Date(h.created_at).toLocaleDateString("en-IN")} · {h.priority.toLowerCase()} · {h.outcome ? OUTCOME_LABEL[h.outcome] ?? h.outcome : STATUS_LABEL[h.status]}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {c.duplicate_of != null && (
        <section>
          <div className="dup-note">
            Merged as a duplicate of{" "}
            <button className="dup-link" onClick={() => onOpenCase(c.duplicate_of!)}>{c.duplicate_of_code}</button>. This caller is listed on that case.
          </div>
        </section>
      )}

      {!!c.merged_cases?.length && (
        <section>
          <div className="dup-note">
            Also reported by {c.merged_cases.length} merged {c.merged_cases.length === 1 ? "case" : "cases"}:{" "}
            {c.merged_cases.map((m, i) => (
              <span key={m.id}>{i > 0 && ", "}<button className="dup-link" onClick={() => onOpenCase(m.id)}>{m.code}</button></span>
            ))}
          </div>
        </section>
      )}

      {c.is_active && canMerge && (c.duplicate_links ?? []).some((l) => l.status === "SUGGESTED") && (
        <section>
          <h3>Possible duplicate</h3>
          {(c.duplicate_links ?? []).filter((l) => l.status === "SUGGESTED").map((l) => (
            <DuplicateCard key={l.id} c={c} link={l} busy={busy} onOpenCase={onOpenCase}
              onMerge={(raise) => act(() => mergeInto(l, raise))}
              onDismiss={() => act(async () => { await api.notDuplicate(c.id, l.other_case_id); return api.case(c.id); })} />
          ))}
        </section>
      )}

      {(c.prealert || c.hospital_id || c.is_active) && (c.is_active || c.prealert) && (
        <section>
          <h3>Hospital</h3>
          {c.is_active && canClinical && (
            <label className="small">
              Needed specialty
              <select
                value={c.needed_specialty_id ?? ""} disabled={busy}
                onChange={(e) => act(() => api.clinical(c.id, { needed_specialty_id: e.target.value === "" ? null : Number(e.target.value) }))}
              >
                <option value="">Not specified</option>
                {specialties.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </label>
          )}
          {!canClinical && c.needed_specialty && <div className="small">Needed specialty: <b>{c.needed_specialty}</b></div>}
          {c.care_condition || c.care_first_aid || c.care_treatment || c.care_notes ? (
            <div className="small">
              <div className="muted">Responder's assessment:</div>
              {([["Condition", c.care_condition], ["First aid", c.care_first_aid], ["Treatment", c.care_treatment], ["Notes", c.care_notes]] as const)
                .filter(([, v]) => v)
                .map(([label, v]) => <div key={label} style={{ whiteSpace: "pre-line" }}><b>{label}:</b> {v}</div>)}
            </div>
          ) : (
            c.assessment_note && <div className="small" style={{ whiteSpace: "pre-line" }}><span className="muted">Responder's assessment:</span> {c.assessment_note}</div>
          )}
          {c.prealert ? (
            <div className={`prealert ${c.prealert.status}`}>
              <div>
                <b>
                  {c.prealert.status === "SENT" && `Pre-alert sent to ${c.prealert.hospital_name}: waiting for an answer`}
                  {c.prealert.status === "ACCEPTED" && `${c.prealert.hospital_name} accepted the pre-alert`}
                  {c.prealert.status === "DECLINED" && `${c.prealert.hospital_name} declined the pre-alert`}
                </b>
              </div>
              <div className="small muted">
                Sent {clock(c.prealert.sent_at)} by {actorLabel(c.prealert.sent_by)}
                {c.prealert.responded_at && ` · answered ${clock(c.prealert.responded_at)} by ${actorLabel(c.prealert.responded_by ?? "")}`}
              </div>
              {c.prealert.status === "DECLINED" && (
                <div className="small">
                  Reason: {DECLINE_LABEL[c.prealert.decline_reason ?? "OTHER"]}{c.prealert.decline_note ? `: ${c.prealert.decline_note}` : ""}
                </div>
              )}
              {c.prealert.status !== "DECLINED" && (
                <dl>
                  <dt>Priority</dt><dd>{c.prealert.priority.toLowerCase()}</dd>
                  <dt>Specialty</dt><dd>{c.prealert.needed_specialty ?? "not specified"}</dd>
                  <dt>Ambulance</dt><dd>{c.prealert.ambulance_code ? `${c.prealert.ambulance_code}${c.prealert.eta_min != null ? `, ETA ${c.prealert.eta_min} min` : ""}` : "not assigned yet"}</dd>
                </dl>
              )}
              {c.prealert.status === "DECLINED" && !c.hospital_id && c.is_active && canHospital && (
                c.hospital_suggestion ? (
                  <div className="btns">
                    <button className="primary" disabled={busy} onClick={() => act(() => api.assignHospital(c.id, c.hospital_suggestion!.id))}>
                      Send pre-alert to {c.hospital_suggestion.name}
                    </button>
                  </div>
                ) : <span className="bad small">No other hospital has a free bed. Choose one manually below.</span>
              )}
            </div>
          ) : c.is_active ? <p className="muted small">No destination hospital yet. A pre-alert is sent when one is chosen.</p> : null}
        </section>
      )}

      {!c.is_active && c.outcome && (
        <section>
          <h3>Outcome</h3>
          <div className="outcome-box">
            <div><b>{OUTCOME_LABEL[c.outcome] ?? c.outcome}</b>{c.outcome_note ? `: ${c.outcome_note}` : ""}</div>
            <div className="small muted">Recorded by {actorLabel(c.outcome_by ?? "")} at {c.outcome_at ? clock(c.outcome_at) : ""}</div>
            {c.feedback_rating ? (
              <div className="small">
                Feedback: <b>{c.feedback_rating} of 5</b>{c.feedback_comment ? ` · "${c.feedback_comment}"` : ""}
                <span className="muted"> · {actorLabel(c.feedback_by ?? "")}, {c.feedback_at ? clock(c.feedback_at) : ""}</span>
              </div>
            ) : canFeedback ? (
              <FeedbackForm busy={busy} onSave={(r, text) => act(() => api.feedback(c.id, r, text))} />
            ) : <div className="small muted">No feedback recorded.</div>}
          </div>
        </section>
      )}

      {c.is_active && (
        <section>
          <SlaBar label="SOS → assigned" value={sla.assign} target={sla.assignTarget} done={sla.assignDone} breached={sla.assignBreached} />
          <SlaBar label="SOS → on scene" value={sla.onScene} target={sla.onSceneTarget} done={sla.onSceneDone} breached={sla.onSceneBreached} />
        </section>
      )}

      {c.is_active && canDecide && (c.status === "NEW" || c.status === "TRIAGED") && (
        <DoctorDecisionForm key={c.id} c={c} busy={busy} waitLeft={doctorWaitLeft} onDecide={(v, p, n) => act(() => api.doctorDecision(c.id, v, p, n))} />
      )}

      {c.is_active && !canAct && !canDecide && (
        <section>
          <p className="muted small readonly-note">Read only: your role can view this case but not change it.</p>
        </section>
      )}

      {c.is_active && canAct && (
        <section className="actions-box">
          <h3>Next step</h3>
          {st === "NEW" && (
            <>
              {withDoctor && <p className="small">With the doctor, who calls the caller and decides the priority and bike or ambulance. Comes to dispatch in <b>{doctorWaitLeft} s</b> if there is no decision.</p>}
              {!withDoctor && c.doctor_forwarded_at && <p className="small warn">The doctor did not respond in time. Dispatch decides this case.</p>}
              {!withDoctor && <p className="small">{canTriage ? "Set the priority to start dispatch." : "Waiting for a dispatcher to set the priority."}</p>}
              {canTriage && !withDoctor && <div className="btns">
                <button className="crit" disabled={busy} onClick={() => triage("CRITICAL")}>{c.auto_priority === "CRITICAL" ? "Confirm critical" : "Critical"}</button>
                <button className="high" disabled={busy} onClick={() => triage("HIGH")}>{c.auto_priority === "HIGH" ? "Confirm high" : "High"}</button>
                <button disabled={busy} onClick={() => triage("NORMAL")}>{c.auto_priority === "NORMAL" ? "Confirm normal" : "Normal"}</button>
              </div>}
            </>
          )}

          {st === "TRIAGED" && decision && (
            <p className="small doctor-decision">
              <b>Doctor's decision: send {decision === "BIKE" ? "a bike" : "an ambulance"}.</b>
              {c.doctor_decision_by && <> {actorLabel(c.doctor_decision_by)}{c.doctor_decision_at && <>, {clock(c.doctor_decision_at)}</>}.</>}
              {c.doctor_decision_note && <><br />{c.doctor_decision_note}</>}
            </p>
          )}

          {st === "TRIAGED" && (canAssign ? (
            <VehiclePicker
              caseId={c.id} decision={decision} hospitalPicker={hospitalPicker}
              onBike={(r) => act(() => api.assignBike(c.id, r?.id))} onAmbulance={(r) => act(() => api.assignAmbulance(c.id, r?.id, hid))}
            />
          ) : (
            <>
              {decision === "AMBULANCE" && hospitalPicker}
              <p className="small">Waiting for a dispatcher to assign {decision === "AMBULANCE" ? "an ambulance" : decision === "BIKE" ? "a bike" : "a bike or an ambulance"}.</p>
            </>
          ))}

          {st === "BIKE_ASSIGNED" && (
            <>
              <p className="small">Waiting for {c.bike_code} to accept…</p>
              {canReassign && <button disabled={busy} onClick={() => act(() => api.reassign(c.id))}>No answer: reassign</button>}
            </>
          )}

          {(st === "BIKE_EN_ROUTE" || st === "BIKE_ON_SCENE") && (
            <>
              <p className="small">
                {st === "BIKE_EN_ROUTE" ? `${c.bike_code} is on the way.` : `${c.bike_code} is assessing the patient.`}
              </p>
              {st === "BIKE_ON_SCENE" && canAssign && (
                <div className="btns">
                  <button className="high" disabled={busy} onClick={() => act(() => api.requestAmbulance(c.id))}>
                    Request ambulance
                  </button>
                </div>
              )}
            </>
          )}

          {st === "AMBULANCE_REQUESTED" && (
            <>
              {hospitalPicker}
              {canAssign ? (
                <Candidates caseId={c.id} type="AMBULANCE" onAssign={(r) => act(() => api.assignAmbulance(c.id, r?.id, hid))} />
              ) : (
                <p className="small">Waiting for a dispatcher to assign an ambulance.</p>
              )}
            </>
          )}

          {st === "AMBULANCE_ASSIGNED" && (
            <>
              <p className="small">Waiting for {c.ambulance_code} to accept…</p>
              {hospitalPicker}
              {canReassign && <button disabled={busy} onClick={() => act(() => api.reassign(c.id))}>No answer: reassign</button>}
            </>
          )}

          {(st === "AMBULANCE_EN_ROUTE" || st === "PATIENT_PICKED_UP") && (
            <>
              <p className="small">{st === "AMBULANCE_EN_ROUTE" ? `${c.ambulance_code} is on the way.` : "Patient in transit. Hospital pre-alerted."}</p>
              {hospitalPicker}
            </>
          )}

          {st === "AT_HOSPITAL" && (
            <>
              <p className="small">Arrived at {c.hospital_name}. Waiting for the hospital to confirm handover.</p>
              {canHandover && <button disabled={busy} onClick={() => go("HANDED_OVER")}>Confirm handover</button>}
            </>
          )}

          {st === "HANDED_OVER" && (
            <>
              <p className="small">Record the outcome and close the case.</p>
              {canCloseCase && <button className="primary" disabled={busy} onClick={() => setClosing(true)}>Close case…</button>}
            </>
          )}

          {(canReassign || canHandover || canCloseCase) && (
            <input className="note" placeholder="Note for the log (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
          )}

          {(canTriage || canOverride) && (
          <details className="override">
            <summary>Manual override / change priority</summary>
            {canTriage && (
              <div className="btns">
                {(["CRITICAL", "HIGH", "NORMAL"] as Priority[])
                  .filter((p) => p !== c.priority && st !== "NEW")
                  .map((p) => (
                    <button key={p} disabled={busy} onClick={() => triage(p)}>Set {p.toLowerCase()}</button>
                  ))}
              </div>
            )}
            {canOverride && (
              <div className="btns">
                {overrideTargets(c).map((to) => (
                  <button key={to} disabled={busy} className={to === "CANCELLED" || to === "DUPLICATE" ? "danger" : ""} onClick={() => go(to)}>
                    {STATUS_LABEL[to]}
                  </button>
                ))}
              </div>
            )}
            <p className="muted small">Use when a field app can't update the case itself. Every action is logged with your name.</p>
          </details>
          )}
        </section>
      )}

      {alerts.length > 0 && (
        <section>
          <h3>Open alerts</h3>
          {alerts.map((a) => (
            <div key={a.id} className={`alert-banner ${a.severity === "CRITICAL" ? "crit" : ""}`}>
              <div><b>{ALERT_LABEL[a.alert_type] ?? a.alert_type}</b>{a.escalation_level > 0 && <span className="pill warnpill">Escalated</span>}</div>
              <div className="small">{a.message}</div>
              {a.acknowledged_at ? (
                <span className="muted small">Acknowledged by {actorLabel(a.acknowledged_by ?? "")}</span>
              ) : (
                canAck && <div><button className="primary" onClick={() => void onAck(a.id)}>Acknowledge</button></div>
              )}
            </div>
          ))}
        </section>
      )}

      <section>
        <h3>Timeline</h3>
        <ol className="timeline">
          {timeline(c, history).map((item) =>
            item.kind === "event" ? (
              <li key={`e${item.event.id}`}>
                <span className="t">{clock(item.at)}</span>
                <span>
                  <b>{EVENT_TITLE[item.event.kind ?? ""] ?? (item.event.from_status === item.event.to_status ? "Update" : STATUS_LABEL[item.event.to_status])}</b>
                  <span className="muted"> · {actorLabel(item.event.actor)}</span>
                  {item.event.note && <div className="small">{item.event.note}</div>}
                  {item.event.ref_case_id != null && (
                    <div className="small">
                      {item.event.kind === "MERGED_INTO" ? "Merged into " : item.event.kind === "ADDITIONAL_CALLER" ? "From case " : "Compared with "}
                      <button className="dup-link" onClick={() => onOpenCase(item.event.ref_case_id!)}>{item.event.ref_case_code ?? `#${item.event.ref_case_id}`}</button>
                    </div>
                  )}
                </span>
              </li>
            ) : item.kind === "treatment" ? (
              <li key={item.key} className="is-treatment">
                <span className="t">{clock(item.at)}</span>
                <span>
                  <b>🏥 {item.title}</b>
                  {item.note && <div className="small">{item.note}</div>}
                </span>
              </li>
            ) : item.kind === "guidance" ? (
              <li key={item.key} className="is-guidance">
                <span className="t">{clock(item.at)}</span>
                <span>
                  <b>🩺 {item.title}</b>
                  {item.note && <div className="small">{item.note}</div>}
                </span>
              </li>
            ) : (
              <li key={item.key} className="is-alert">
                <span className="t">{clock(item.at)}</span>
                <span>
                  <b>⚠ {item.title}</b>
                  {item.note && <div className="small">{item.note}</div>}
                </span>
              </li>
            ),
          )}
        </ol>
      </section>
      </>)}
      {closing && (
        <CloseCaseDialog
          c={c} canFeedback={canFeedback} onCancel={() => setClosing(false)} onError={onError}
          onClosed={(done) => { setClosing(false); setC(done); reload(); }}
        />
      )}
    </aside>
  );
}

const SEXES = ["M", "F", "OTHER"] as const;
const blank = (v: string) => (v.trim() === "" ? null : v.trim());

/** The doctor's step: after speaking to the caller, set the priority and choose the vehicle dispatch will send. */
function DoctorDecisionForm({ c, busy, waitLeft, onDecide }: {
  c: Case; busy: boolean; waitLeft: number; onDecide: (vehicle: "BIKE" | "AMBULANCE", priority: Priority, note?: string) => void;
}) {
  const [priority, setPriority] = useState<Priority>(c.doctor_decision ? c.priority : c.auto_priority ?? c.priority);
  const [vehicle, setVehicle] = useState<"BIKE" | "AMBULANCE" | null>(c.doctor_decision ?? null);
  const [note, setNote] = useState(c.doctor_decision_note ?? "");
  const decided = !!c.doctor_decision;
  const same = decided && vehicle === c.doctor_decision && priority === c.priority && note.trim() === (c.doctor_decision_note ?? "");
  return (
    <section className="actions-box doctor-box">
      <h3>Doctor's decision</h3>
      {!decided && (
        <p className="small">
          Call the caller{c.caller_phone && <> on <a href={`tel:${c.caller_phone}`}>{c.caller_phone}</a></>}, then set the priority and choose what dispatch sends.
          {waitLeft > 0 && <> Goes to dispatch in <b>{waitLeft} s</b> if there is no decision.</>}
          {c.doctor_forwarded_at && c.status === "NEW" && <span className="warn"> The wait is over and dispatch has this case; your decision still applies if you give it now.</span>}
          {c.status === "TRIAGED" && <span className="warn"> Dispatch has already set the priority; your decision still applies until a vehicle is assigned.</span>}
        </p>
      )}
      {decided && <p className="small">Decided: {c.doctor_decision === "BIKE" ? "bike" : "ambulance"}, {c.priority.toLowerCase()} priority. You can change it until dispatch assigns a vehicle.</p>}
      <div className="small">Priority</div>
      <div className="btns">
        {(["CRITICAL", "HIGH", "NORMAL"] as Priority[]).map((p) => (
          <button key={p} type="button" aria-pressed={priority === p} className={`${p === "CRITICAL" ? "crit" : p === "HIGH" ? "high" : ""} pick ${priority === p ? "on" : ""}`} disabled={busy} onClick={() => setPriority(p)}>
            {p[0] + p.slice(1).toLowerCase()}
          </button>
        ))}
      </div>
      <div className="small">Send</div>
      <div className="btns">
        <button type="button" aria-pressed={vehicle === "BIKE"} className={`pick ${vehicle === "BIKE" ? "on" : ""}`} disabled={busy} onClick={() => setVehicle("BIKE")}>🏍 Bike</button>
        <button type="button" aria-pressed={vehicle === "AMBULANCE"} className={`pick ${vehicle === "AMBULANCE" ? "on" : ""}`} disabled={busy} onClick={() => setVehicle("AMBULANCE")}>🚑 Ambulance</button>
      </div>
      <textarea rows={2} maxLength={500} placeholder="Note for dispatch (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
      <button className="primary" disabled={busy || !vehicle || same} onClick={() => vehicle && onDecide(vehicle, priority, note.trim() || undefined)}>
        {decided ? "Change decision" : "Send decision to dispatch"}
      </button>
    </section>
  );
}

function PatientSection({ c, busy, canEdit, onSave }: { c: Case; busy: boolean; canEdit: boolean; onSave: (p: PatientInput) => void }) {
  const [editing, setEditing] = useState(false);
  const [f, setF] = useState({ name: "", age: "", approx: false, sex: "", conditions: "", allergies: "", phone: "" });
  const known = c.patient_name || c.patient_age != null || c.patient_sex || c.patient_conditions || c.patient_allergies || c.patient_phone;
  function open() {
    setF({
      name: c.patient_name ?? "", age: c.patient_age != null ? String(c.patient_age) : "", approx: !!c.patient_age_approx, sex: c.patient_sex ?? "",
      conditions: c.patient_conditions ?? "", allergies: c.patient_allergies ?? "", phone: c.patient_phone ?? "",
    });
    setEditing(true);
  }
  function save() {
    onSave({
      name: blank(f.name), age: f.age === "" ? null : Number(f.age), age_approx: f.approx, sex: (f.sex || null) as PatientInput["sex"],
      conditions: blank(f.conditions), allergies: blank(f.allergies), phone: blank(f.phone),
    });
    setEditing(false);
  }
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF((p) => ({ ...p, [k]: e.target.value }));
  return (
    <section className="patient">
      <div className="row"><h3>Patient</h3>{canEdit && !editing && <button className="link" onClick={open}>{known ? "Edit" : "Add details"}</button>}</div>
      {editing ? (
        <div className="patient-form">
          <label className="small">Name<input value={f.name} maxLength={120} onChange={set("name")} /></label>
          <div className="row">
            <label className="small">Age<input type="number" min={0} max={120} value={f.age} onChange={set("age")} /></label>
            <label className="small toggle inline"><input type="checkbox" checked={f.approx} onChange={(e) => setF((p) => ({ ...p, approx: e.target.checked }))} />approximate</label>
            <label className="small">Sex
              <select value={f.sex} onChange={set("sex")}><option value="">Unknown</option>{SEXES.map((s) => <option key={s} value={s}>{SEX_LABEL[s]}</option>)}</select>
            </label>
          </div>
          <label className="small">Known conditions<input value={f.conditions} maxLength={500} onChange={set("conditions")} /></label>
          <label className="small">Allergies<input value={f.allergies} maxLength={500} onChange={set("allergies")} /></label>
          <label className="small">Patient's phone (if not the caller's)<input value={f.phone} maxLength={20} onChange={set("phone")} /></label>
          <div className="btns"><button className="primary" disabled={busy} onClick={save}>Save</button><button onClick={() => setEditing(false)}>Cancel</button></div>
        </div>
      ) : known ? (
        <dl className="patient-dl">
          <dt>Name</dt><dd>{c.patient_name ?? "unknown"}</dd>
          <dt>Age</dt><dd>{c.patient_age != null ? `${c.patient_age_approx ? "about " : ""}${c.patient_age}` : "unknown"}</dd>
          <dt>Sex</dt><dd>{c.patient_sex ? SEX_LABEL[c.patient_sex] : "unknown"}</dd>
          <dt>Conditions</dt><dd>{c.patient_conditions ?? "none recorded"}</dd>
          <dt>Allergies</dt><dd>{c.patient_allergies ?? "none recorded"}</dd>
          {c.patient_phone && <><dt>Phone</dt><dd><a href={`tel:${c.patient_phone}`}>{c.patient_phone}</a></dd></>}
        </dl>
      ) : <p className="muted small">Patient not identified yet.</p>}
    </section>
  );
}

function VitalsSection({ rows }: { rows: Vitals[] }) {
  if (!rows.length) return <section><h3>Vitals</h3><p className="muted small">No readings yet.</p></section>;
  const dash = (v: number | null) => (v == null ? "·" : String(v));
  return (
    <section>
      <h3>Vitals</h3>
      <div className="table-scroll">
        <table className="vitals">
          <thead><tr><th>Taken</th><th>Pulse</th><th>BP</th><th>SpO₂</th><th>Resp</th><th>Temp °C</th><th>AVPU</th><th>Glucose</th><th>By</th></tr></thead>
          <tbody>
            {rows.map((v) => (
              <tr key={v.id}>
                <td>{clock(v.taken_at)}</td><td>{dash(v.pulse)}</td>
                <td>{v.bp_systolic != null ? `${v.bp_systolic}/${v.bp_diastolic}` : "·"}</td>
                <td>{dash(v.spo2)}</td><td>{dash(v.resp_rate)}</td><td>{dash(v.temperature_c)}</td>
                <td title={v.avpu ? AVPU_LABEL[v.avpu] : undefined}>{v.avpu ?? "·"}</td><td>{dash(v.glucose_mgdl)}</td>
                <td>{actorLabel(v.actor)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function GuidanceSection({ c, busy, canGive, canTreat, onGuide, onTreat }: {
  c: Case; busy: boolean; canGive: boolean; canTreat: boolean; onGuide: (text: string) => void; onTreat: (status: string, text?: string) => void;
}) {
  const [text, setText] = useState("");
  const [status, setStatus] = useState("");
  const [tnote, setTnote] = useState("");
  const list = c.guidance ?? [];
  if (!list.length && !canGive && !canTreat) return null;
  return (
    <section className="guidance">
      <h3>Medical guidance</h3>
      {list.length === 0 && <p className={c.is_active ? "warn small" : "muted small"}>No guidance has been given on this case.</p>}
      {[...list].reverse().map((g) => (
        <div key={g.id} className="guide-item">
          <div className="small muted">{clock(g.at)} · {actorLabel(g.actor)}</div>
          <div className="small">{g.text}</div>
        </div>
      ))}
      {canGive && (
        <div className="guide-form">
          <textarea rows={3} maxLength={1000} placeholder="Medical guidance for the responders (sent to them live)" value={text} onChange={(e) => setText(e.target.value)} />
          <div className="btns">
            <button className="primary" disabled={busy || !text.trim()} onClick={() => { onGuide(text.trim()); setText(""); }}>Send guidance</button>
          </div>
        </div>
      )}
      {canTreat && (
        <div className="guide-form">
          <div className="small muted">Treatment update (after handover)</div>
          <div className="btns">
            <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Treatment status">
              <option value="">Status…</option>
              {Object.entries(TREATMENT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <input placeholder="Note (optional)" value={tnote} maxLength={1000} onChange={(e) => setTnote(e.target.value)} />
            <button disabled={busy || !status} onClick={() => { onTreat(status, tnote.trim() || undefined); setStatus(""); setTnote(""); }}>Save</button>
          </div>
        </div>
      )}
    </section>
  );
}

function FeedbackForm({ busy, onSave }: { busy: boolean; onSave: (rating: number, comment?: string) => void }) {
  const [rating, setRating] = useState("");
  const [comment, setComment] = useState("");
  return (
    <div className="small">
      <span className="muted">Record feedback from a follow-up call:</span>
      <div className="btns">
        <select value={rating} onChange={(e) => setRating(e.target.value)} aria-label="Rating">
          <option value="">Rating…</option>
          {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{n} of 5</option>)}
        </select>
        <input placeholder="Comment (optional)" value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} />
        <button disabled={busy || !rating} onClick={() => onSave(Number(rating), comment || undefined)}>Save</button>
      </div>
    </div>
  );
}

function metresBetween(lat1: number, lng1: number, lat2: number, lng2: number): number {
  const r = 6371000, rad = Math.PI / 180;
  const a = Math.sin(((lat2 - lat1) * rad) / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(((lng2 - lng1) * rad) / 2) ** 2;
  return 2 * r * Math.asin(Math.sqrt(a));
}

/** What the customer app sent: the patient's profile photo, the caller's live position and photos. */
function CallerAppSection({ c, now, clinical }: { c: Case; now: number; clinical: boolean }) {
  const photos = clinical ? c.caller_photos ?? [] : [];
  const patientPhoto = clinical ? c.patient_photo ?? null : null;
  const located = c.caller_lat != null && c.caller_lng != null && c.caller_located_at;
  if (!located && !photos.length && !patientPhoto) return null;
  const moved = located ? Math.round(metresBetween(c.lat, c.lng, c.caller_lat!, c.caller_lng!)) : 0;
  const ageMin = located ? Math.floor((now - Date.parse(c.caller_located_at!)) / 60000) : 0;
  return (
    <section>
      <h3>From the caller's app</h3>
      {patientPhoto && (
        <div className="small">
          Patient (from their family profile, to recognise them)
          <div className="caller-photos"><CallerPhoto caseId={c.id} path={`/cases/${c.id}/patient-photo`} at={patientPhoto.at} /></div>
        </div>
      )}
      {located && (
        <div className="small">
          Live position{" "}
          <a href={`https://www.google.com/maps?q=${c.caller_lat},${c.caller_lng}`} target="_blank" rel="noreferrer">
            {c.caller_lat!.toFixed(5)}, {c.caller_lng!.toFixed(5)}
          </a>
          {c.caller_accuracy_m != null && <> (±{Math.round(c.caller_accuracy_m)} m)</>}
          <span className="muted"> · {ageMin < 1 ? "just now" : `${ageMin} min ago`} · {moved < 30 ? "at the SOS location" : `${moved} m from the SOS location`}</span>
        </div>
      )}
      {photos.length > 0 && (
        <div className="caller-photos">
          {photos.map((p) => <CallerPhoto key={p.id} caseId={c.id} path={`/cases/${c.id}/photos/${p.id}`} at={p.at} />)}
        </div>
      )}
    </section>
  );
}

function CallerPhoto({ caseId, path, at }: { caseId: number; path: string; at: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let made: string | null = null;
    let live = true;
    let again: number | undefined;
    blobUrl(path)
      .then((u) => { made = u; if (live) setUrl(u); else URL.revokeObjectURL(u); })
      .catch((e) => {
        if (!live) return;
        // One quiet second try: the first request after a pause can fail while the server wakes up.
        if (attempt === 0) again = window.setTimeout(() => setAttempt(1), 2000);
        else setFailed(e instanceof Error && e.message ? e.message : "it could not be loaded");
      });
    return () => { live = false; window.clearTimeout(again); if (made) URL.revokeObjectURL(made); };
  }, [caseId, path, attempt]);
  if (failed) {
    return (
      <span className="muted small">
        Photo unavailable: {failed}{" "}
        <button className="link" onClick={() => { setFailed(null); setAttempt((n) => n + 1); }}>Try again</button>
      </span>
    );
  }
  if (!url) return <span className="muted small">Loading photo…</span>;
  return (
    <a href={url} target="_blank" rel="noreferrer" title={`Sent ${clock(at)}`}>
      <img src={url} alt={`Photo from the caller, sent ${clock(at)}`} className="caller-photo" />
    </a>
  );
}
