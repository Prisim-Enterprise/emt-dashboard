import { PRIORITY_RANK, STATUS_LABEL } from "../format";
import type { Case, Responder } from "../types";

/** Where an ambulance stands with a request, in words a dispatcher can act on. */
export function ambulanceStep(c: Case): string {
  switch (c.status) {
    case "AMBULANCE_ASSIGNED": return "waiting for crew to accept";
    case "AMBULANCE_EN_ROUTE": return "accepted, on the way";
    case "PATIENT_PICKED_UP": return `taking patient to ${c.hospital_name ?? "hospital"}`;
    case "AT_HOSPITAL": return `at ${c.hospital_name ?? "hospital"}`;
    case "HANDED_OVER": return "patient handed over";
    default: return STATUS_LABEL[c.status];
  }
}

interface Props {
  ambulances: Responder[];
  cases: Map<number, Case>;
  selectedId: number | null;
  onSelect: (id: number) => void;
}

/** Every ambulance and the request it is on: the busy ones first (most urgent on top), then free, then offline. */
export function AmbulanceBoard({ ambulances, cases, selectedId, onSelect }: Props) {
  const caseOf = (r: Responder) => (r.current_case_id == null ? undefined : cases.get(r.current_case_id));
  const rank = (r: Responder) => {
    if (r.current_case_id != null) return PRIORITY_RANK[caseOf(r)?.priority ?? "NORMAL"];
    return r.status === "OFFLINE" ? 11 : 10;
  };
  const sorted = [...ambulances].sort((a, b) => rank(a) - rank(b) || a.code.localeCompare(b.code));

  return (
    <div className="queue-list">
      {sorted.length === 0 && <p className="muted pad">No ambulances.</p>}
      {sorted.map((r) => {
        const c = caseOf(r);
        const head = (
          <div className="row">
            <span className="code">🚑 {r.code}</span>
            {r.ambulance_level && <span className="muted small">{r.ambulance_level}</span>}
            {r.stale && r.status !== "OFFLINE" && <span className="small warn" title="The ambulance has not sent its position recently">GPS old</span>}
            <span className={`amb-state ${r.status.toLowerCase()}`}>
              {r.current_case_id != null ? "On a request" : r.status === "AVAILABLE" ? "Free" : r.status === "OFFLINE" ? "Offline" : "Busy"}
            </span>
          </div>
        );
        if (r.current_case_id == null) {
          return <div key={r.id} className="case-card">{head}<div className="muted small">{r.area}</div></div>;
        }
        const id = r.current_case_id;
        return (
          <button key={r.id} className={`case-card ${id === selectedId ? "selected" : ""}`} onClick={() => onSelect(id)}>
            {head}
            <div className="row small">
              {c && <span className={`prio ${c.priority}`}>{c.priority}</span>}
              <span className="code">{c?.code ?? r.case_code}</span>
              <span className="muted">{c?.area}</span>
            </div>
            {c && <div className="desc">{c.description || "No description"}</div>}
            {c && <div className="small unit-line">{ambulanceStep(c)}</div>}
          </button>
        );
      })}
    </div>
  );
}
