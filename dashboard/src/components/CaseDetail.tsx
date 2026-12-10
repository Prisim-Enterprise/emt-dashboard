import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { liveSla, overrideTargets } from "../flow";
import { DECLINE_LABEL, OUTCOME_LABEL, STATUS_LABEL, TREATMENT_LABEL, actorLabel, ageLabel, clock, since } from "../format";
import { http } from "../api";
import { CloseCaseDialog } from "./CloseCaseDialog";
import { can, canMoveTo } from "../auth";
import { ALERT_LABEL } from "../alerts";
import type { AlertItem, Case, DuplicateLink, Hospital, HospitalOptions, Me, Priority, Responder, Specialty, Status } from "../types";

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

function Candidates({ caseId, type, onAssign }: { caseId: number; type: "BIKE" | "AMBULANCE"; onAssign: (r?: Responder) => void }) {
  const [list, setList] = useState<Responder[] | null>(null);
  useEffect(() => {
    let live = true;
    const load = () => api.candidates(caseId, type).then((l) => live && setList(l)).catch(() => undefined);
    load();
    const t = window.setInterval(load, 5000);
    return () => {
      live = false;
      window.clearInterval(t);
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
          </span>
          <span className="muted">
            {r.distance_km} km · ~{r.eta_min} min
          </span>
          <button className={i === 0 ? "primary" : ""} onClick={() => onAssign(r)}>
            Assign
          </button>
        </div>
      ))}
    </div>
  );
}

type TimelineItem =
  | { kind: "event"; at: string; event: NonNullable<Case["events"]>[number] }
  | { kind: "alert"; at: string; key: string; title: string; note?: string }
  | { kind: "treatment"; at: string; key: string; title: string; note?: string };

/** Status changes and the case's alerts (raised, escalated, acknowledged, resolved) in one time-ordered list. */
function timeline(c: Case, history: AlertItem[]): TimelineItem[] {
  const items: TimelineItem[] = (c.events ?? []).map((event) => ({ kind: "event", at: event.at, event }));
  for (const t of c.treatment_updates ?? []) {
    items.push({ kind: "treatment", at: t.at, key: `t${t.id}`, title: `Treatment: ${TREATMENT_LABEL[t.status] ?? t.status}`, note: `${t.text ? `${t.text} · ` : ""}${t.hospital_name}` });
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

export function CaseDetail({ user, summary, lastUpdate, hospitals, now, alerts, alertsVersion, canAck, onAck, onError, onClose, onOpenCase }: Props) {
  const [detail, setDetail] = useState<Case>(summary);
  const [busy, setBusy] = useState(false);
  const [hospitalId, setHospitalId] = useState<number | "">(summary.hospital_id ?? "");
  const [note, setNote] = useState("");
  const [history, setHistory] = useState<AlertItem[]>([]);
  const [closing, setClosing] = useState(false);
  const [opts, setOpts] = useState<HospitalOptions | null>(null);
  const [specialties, setSpecialties] = useState<Specialty[]>([]);

  // Live summary (from the WebSocket) wins when it's newer; the timeline comes from the fetched detail.
  const c: Case = summary.updated_at > detail.updated_at ? { ...summary, events: detail.events, duplicate_links: detail.duplicate_links, merged_cases: detail.merged_cases } : detail;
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
      onError((e as Error).message);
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
      <div className="detail-head">
        <div>
          <div className="row">
            <span className={`prio ${c.priority}`}>{c.priority}</span>
            <h2>{c.code}</h2>
          </div>
          <div className="muted small">
            {STATUS_LABEL[st]} · {c.area}{c.ward ? ` · ward ${c.ward_number} ${c.ward}` : ""} · SOS {since(c.created_at, now)} ago · via {c.source === "CALL" ? "phone" : "app"}
          </div>
        </div>
        <button className="icon" onClick={onClose} aria-label="Close">
          ✕
        </button>
      </div>

      <section>
        <p className="desc-lg">{c.description || "No description"}</p>
        <div className="small">
          Caller: {c.caller_name ?? "unknown"} {c.caller_phone && <a href={`tel:${c.caller_phone}`}>{c.caller_phone}</a>}
        </div>
        <div className="small muted">
          {c.bike_code && <>🏍 {c.bike_code} </>}
          {c.ambulance_code && <>· 🚑 {c.ambulance_code} </>}
          {c.hospital_name && <>· 🏥 {c.hospital_name}</>}
        </div>
      </section>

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
          {c.assessment_note && <div className="small"><span className="muted">Responder's assessment:</span> {c.assessment_note}</div>}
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

      {c.is_active && !canAct && (
        <section>
          <p className="muted small readonly-note">Read only: your role can view this case but not change it.</p>
        </section>
      )}

      {c.is_active && canAct && (
        <section className="actions-box">
          <h3>Next step</h3>
          {st === "NEW" && (
            <>
              <p className="small">{canTriage ? "Set the priority to start dispatch." : "Waiting for a dispatcher to set the priority."}</p>
              {canTriage && <div className="btns">
                <button className="crit" disabled={busy} onClick={() => triage("CRITICAL")}>Critical</button>
                <button className="high" disabled={busy} onClick={() => triage("HIGH")}>High</button>
                <button disabled={busy} onClick={() => triage("NORMAL")}>Normal</button>
              </div>}
            </>
          )}

          {st === "TRIAGED" && (
            <>
              {canAssign ? (
                <Candidates caseId={c.id} type="BIKE" onAssign={(r) => act(() => api.assignBike(c.id, r?.id))} />
              ) : (
                <p className="small">Waiting for a dispatcher to assign a bike.</p>
              )}
              {canAssign && c.priority === "CRITICAL" && (
                <div className="alt">
                  <div className="small">Or skip the bike and send an ambulance now:</div>
                  {hospitalPicker}
                  <button className="crit" disabled={busy} onClick={() => act(() => api.assignAmbulance(c.id, undefined, hid))}>
                    Send nearest ambulance
                  </button>
                </div>
              )}
            </>
          )}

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
      {closing && (
        <CloseCaseDialog
          c={c} canFeedback={canFeedback} onCancel={() => setClosing(false)} onError={onError}
          onClosed={(done) => { setClosing(false); setC(done); reload(); }}
        />
      )}
    </aside>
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
