import { Icon } from "./icons";
import { useState } from "react";
import { liveSla } from "../flow";
import { PRIORITY_RANK, STATUS_LABEL, caseClock, since } from "../format";
import type { AlertItem, Area, Case, Responder } from "../types";
import { AmbulanceBoard, ambulanceStep } from "./AmbulanceBoard";

interface Props {
  cases: Case[];
  /** Requests the caller cancelled in the app lately; shown below the active ones. */
  cancelled?: Case[];
  areas: Area[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  now: number;
  /** True for users who dispatch: only they get the "needs action" highlighting and filter. */
  actionable: boolean;
  /** Open alerts per case id, for the badge on each card. */
  alertsByCase?: Map<number, AlertItem[]>;
  /** True for the doctor: cases without guidance are highlighted and can be filtered. */
  guidanceDesk?: boolean;
  /** Unread chat messages per case id. */
  unreadByCase?: Map<number, number>;
  /** For the Ambulances tab; empty for roles that do not see the fleet, which hides the tab. */
  ambulances?: Responder[];
}

export function CaseQueue({ cases, cancelled = [], areas, selectedId, onSelect, now, actionable, alertsByCase, guidanceDesk, unreadByCase, ambulances = [] }: Props) {
  const [tab, setTab] = useState<"cases" | "ambulances">("cases");
  const [onlyAction, setOnlyAction] = useState(false);
  const needsGuidance = (c: Case) => !!guidanceDesk && !(c.guidance_count ?? c.guidance?.length);
  const needsAction = (c: Case) => (actionable && c.needs_dispatcher) || needsGuidance(c);
  const sorted = [...cases]
    .filter((c) => !onlyAction || needsAction(c))
    .sort(
      (a, b) =>
        (guidanceDesk
          ? PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority] || Number(needsAction(b)) - Number(needsAction(a))   // doctor: critical first
          : Number(needsAction(b)) - Number(needsAction(a)) || PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority]) ||
        a.created_at.localeCompare(b.created_at),
    );
  const gaps = areas.filter((a) => a.coverage_gap);
  const gone = [...cancelled].sort((a, b) => (b.closed_at ?? b.updated_at).localeCompare(a.closed_at ?? a.updated_at));

  const onRequest = ambulances.filter((r) => r.current_case_id != null).length;
  const tabs = ambulances.length > 0 && (
    <div className="tabs queue-tabs">
      <button className={`tab ${tab === "cases" ? "on" : ""}`} aria-pressed={tab === "cases"} onClick={() => setTab("cases")}>Cases ({cases.length})</button>
      <button className={`tab ${tab === "ambulances" ? "on" : ""}`} aria-pressed={tab === "ambulances"} onClick={() => setTab("ambulances")}>
        Ambulances ({onRequest}/{ambulances.length} busy)
      </button>
    </div>
  );

  if (tabs && tab === "ambulances") {
    return (
      <aside className="queue">
        <div className="queue-head">{tabs}</div>
        <AmbulanceBoard ambulances={ambulances} cases={new Map(cases.map((c) => [c.id, c]))} selectedId={selectedId} onSelect={onSelect} />
      </aside>
    );
  }

  return (
    <aside className="queue">
      <div className="queue-head">
        {tabs || <h2>Active cases ({cases.length})</h2>}
        {(actionable || guidanceDesk) && (
          <label className="toggle">
            <input type="checkbox" checked={onlyAction} onChange={(e) => setOnlyAction(e.target.checked)} />
            {guidanceDesk ? "No guidance yet" : "Needs action only"}
          </label>
        )}
      </div>
      <div className="queue-list">
        {sorted.length === 0 && (
          <div className="empty-state">
            <span className="empty-ico" aria-hidden><Icon name="triage" size={34} stroke={1.5} /></span>
            <p className="muted">No active cases.</p>
          </div>
        )}
        {sorted.map((c) => {
          const sla = liveSla(c, now);
          const breached = (!sla.assignDone && sla.assignBreached) || (!sla.onSceneDone && sla.onSceneBreached);
          return (
            <button
              key={c.id}
              className={`case-card ${c.id === selectedId ? "selected" : ""} ${needsAction(c) ? "action" : ""}`}
              onClick={() => onSelect(c.id)}
            >
              <div className="row">
                <span className={`prio ${c.priority}`}>{c.priority}</span>
                <span className="code">{c.code}</span>
                {(() => {
                  const open = alertsByCase?.get(c.id) ?? [];
                  if (!open.length) return null;
                  const crit = open.some((a) => a.severity === "CRITICAL");
                  return <span className={`alert-badge ${crit ? "crit" : ""}`} title={open.map((a) => a.message).join("\n")}>⚠ {open.length}</span>;
                })()}
                {!!unreadByCase?.get(c.id) && <span className="chat-badge" title="Unread chat messages">💬 {unreadByCase.get(c.id)}</span>}
                {c.status === "NEW" && !!c.doctor_wait_until && Date.parse(c.doctor_wait_until) > now && <span className="dup-badge" title="Waiting for the doctor to call the caller and decide">With doctor</span>}
                {c.status === "NEW" && !!c.doctor_forwarded_at && <span className="dup-badge" title="No doctor decided in time. Dispatch decides">Doctor did not respond</span>}
                {c.status === "TRIAGED" && !!c.doctor_decision && <span className="dup-badge" title="The doctor's decision">Doctor: {c.doctor_decision === "BIKE" ? "bike" : "ambulance"}</span>}
                {needsGuidance(c) && <span className="dup-badge" title="No doctor has given guidance on this case yet">No guidance</span>}
                {!!c.duplicate_suggestions && <span className="dup-badge" title="Another open case is close by and recent. Open this case to compare.">Possible duplicate</span>}
                <span className={`timer ${breached ? "bad" : ""}`} title={c.closed_at ? "From SOS until it was closed" : "Time since SOS"}>
                  {caseClock(c, now)}
                </span>
              </div>
              <div className="desc">{c.description || "No description"}</div>
              <div className="row small">
                <span className={`status s-${c.bucket ?? "none"}`}>{STATUS_LABEL[c.status]}</span>
                <span className="muted">
                  {c.area} · {c.source === "CALL" ? "Phone" : "App"}
                </span>
              </div>
              {c.ambulance_code && <div className="small unit-line">🚑 <b>{c.ambulance_code}</b> {ambulanceStep(c)}</div>}
              {breached && <div className="sla-flag">SLA breached</div>}
            </button>
          );
        })}
        {gone.length > 0 && <h3 className="queue-sub">Cancelled by caller ({gone.length})</h3>}
        {gone.map((c) => (
          <button key={c.id} className={`case-card cancelled ${c.id === selectedId ? "selected" : ""}`} onClick={() => onSelect(c.id)} data-testid="cancelled-card">
            <div className="row">
              <span className={`prio ${c.priority}`}>{c.priority}</span>
              <span className="code">{c.code}</span>
              <span className="cancel-badge">Cancelled</span>
              <span className="timer" title="Time since the caller cancelled">{since(c.closed_at ?? c.updated_at, now)}</span>
            </div>
            <div className="desc">{c.description || "No description"}</div>
            <div className="small muted">{c.cancel_reason ? `Reason: ${c.cancel_reason}` : "No reason given"} · {c.area}</div>
          </button>
        ))}
      </div>
      {gaps.length > 0 && (
        <div className="coverage">
          <h3>Coverage gaps</h3>
          {gaps.map((a) => (
            <div key={a.id} className="row small">
              <span>{a.name}</span>
              <span className={a.bikes_available === 0 ? "bad" : "warn"}>
                {a.bikes_available}/{a.bikes_total} bikes free
              </span>
            </div>
          ))}
        </div>
      )}
    </aside>
  );
}
