import { useEffect, useState } from "react";
import { http, recordsApi } from "../api";
import { FINDING_LABEL, REGION_LABEL } from "../body";
import { EMERGENCY_LABEL, OUTCOME_LABEL, STATUS_LABEL, actorLabel } from "../format";
import { href, navigate } from "../router";
import type { PatientRecord, RecordList } from "../types";
import { useRemote } from "./admin/ui";

/** India-time date and time with seconds, as the records keep them. */
const when = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "–";
const todayIst = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const daysBefore = (day: string, n: number) => new Date(Date.parse(`${day}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);
const SEX: Record<string, string> = { M: "Male", F: "Female", OTHER: "Other" };
const age = (r: { patient_age?: number | null; patient_age_approx?: number | null }) =>
  r.patient_age == null ? null : `${r.patient_age_approx ? "about " : ""}${r.patient_age}`;
const statusText = (s: string) => STATUS_LABEL[s as keyof typeof STATUS_LABEL] ?? s;

/** Admin only: every patient record with its details and who handled it; open one, print it, or download them as CSV. */
export function RecordsView({ page }: { page: string }) {
  if (/^\d+$/.test(page)) return <RecordPage id={Number(page)} />;
  return <RecordList />;
}

function RecordList() {
  const [from, setFrom] = useState(() => daysBefore(todayIst(), 29));
  const [to, setTo] = useState(todayIst);
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [pageNo, setPageNo] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { const t = window.setTimeout(() => setSearch(q.trim()), 350); return () => window.clearTimeout(t); }, [q]);
  useEffect(() => setPageNo(1), [from, to, search, status, priority]);
  const params = { from, to, q: search, status, priority };
  const qs = new URLSearchParams(Object.entries({ ...params, page: String(pageNo), page_size: "50" }).filter(([, v]) => v)).toString();
  const list = useRemote<RecordList>(`/records?${qs}`);
  const download = async () => {
    setBusy(true); setError(null);
    try { await recordsApi.csv(params); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const pages = list.data ? Math.max(1, Math.ceil(list.data.total / list.data.page_size)) : 1;
  return (
    <div className="page records">
      <div className="page-head">
        <h2>Patient records</h2>
        <p className="muted small">Every request with the patient, the emergency and everyone who handled it. Admin only. Times are India time; downloads and printouts are in the audit log.</p>
      </div>
      <div className="toolbar">
        <label className="inline">From <input type="date" value={from} max={to} onChange={(e) => e.target.value && setFrom(e.target.value)} /></label>
        <label className="inline">To <input type="date" value={to} min={from} onChange={(e) => e.target.value && setTo(e.target.value)} /></label>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="">Every status</option><option value="open">Still open</option><option value="closed">Closed</option><option value="cancelled">Cancelled or duplicate</option>
        </select>
        <select value={priority} onChange={(e) => setPriority(e.target.value)} aria-label="Priority">
          <option value="">Every priority</option><option value="CRITICAL">Critical</option><option value="HIGH">High</option><option value="NORMAL">Normal</option>
        </select>
        <input className="search" type="search" placeholder="Search request, name, phone or what was said…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search" />
        <button onClick={download} disabled={busy || !list.data?.total}>{busy ? "Preparing…" : "Download CSV"}</button>
      </div>
      {(error || list.error) && <div className="login-msg error">{error ?? list.error}</div>}
      <div className="table-scroll">
        <table className="table">
          <thead><tr><th>Raised</th><th>Request</th><th>Emergency</th><th>Patient</th><th>Caller</th><th>Area</th><th>Status</th><th>Vehicles and hospital</th><th>Handled by</th></tr></thead>
          <tbody>
            {list.data?.items.map((r) => (
              <tr key={r.id} className="clickable" onClick={() => navigate("records", String(r.id))}>
                <td className="num">{when(r.created_at)}</td>
                <td><a href={href("records", String(r.id))} onClick={(e) => e.stopPropagation()}><b>{r.code}</b></a><div className={`prio ${r.priority}`}>{r.priority}</div></td>
                <td>{r.emergency ?? <span className="muted">Not given</span>}<div className="small muted clip">{r.description}</div></td>
                <td>{r.patient_name ?? <span className="muted">Unknown</span>}<div className="small muted">{[age(r), r.patient_sex && SEX[r.patient_sex]].filter(Boolean).join(", ")}</div></td>
                <td>{r.caller_name ?? ""}<div className="small">{r.caller_phone ?? ""}</div></td>
                <td>{r.area ?? "–"}</td>
                <td>{statusText(r.status)}{r.outcome && <div className="small muted">{OUTCOME_LABEL[r.outcome] ?? r.outcome}</div>}</td>
                <td className="small">{[r.bike_code, r.ambulance_code].filter(Boolean).join(", ") || "–"}{r.hospital_name && <div className="muted">{r.hospital_name}</div>}</td>
                <td className="small">{r.handled_by.length ? r.handled_by.join(", ") : <span className="muted">Nobody yet</span>}</td>
              </tr>
            ))}
            {list.data && !list.data.items.length && <tr><td colSpan={9} className="muted">No records match.</td></tr>}
            {!list.data && !list.error && <tr><td colSpan={9} className="muted">Loading…</td></tr>}
          </tbody>
        </table>
      </div>
      {list.data && list.data.total > 0 && (
        <div className="toolbar pager">
          <span className="small muted">{list.data.total} record{list.data.total === 1 ? "" : "s"} · page {pageNo} of {pages}</span>
          <button disabled={pageNo <= 1} onClick={() => setPageNo(pageNo - 1)}>‹ Newer</button>
          <button disabled={pageNo >= pages} onClick={() => setPageNo(pageNo + 1)}>Older ›</button>
        </div>
      )}
    </div>
  );
}

/** One whole record, laid out to be read and printed (Print saves it as a PDF too). */
function RecordPage({ id }: { id: number }) {
  const rec = useRemote<PatientRecord>(`/records/${id}`);
  const [error, setError] = useState<string | null>(null);
  const print = async () => {
    setError(null);
    try { await http.post(`/records/${id}/printed`); window.print(); } catch (e) { setError((e as Error).message); }
  };
  const r = rec.data;
  return (
    <div className="page record-page">
      <div className="toolbar no-print">
        <button onClick={() => (window.history.length > 1 ? window.history.back() : navigate("records"))}>‹ All records</button>
        <a className="button-link" href={href("case", String(id))}>Open the live request page</a>
        <button className="primary" onClick={print} disabled={!r}>Print or save as PDF</button>
      </div>
      {(error || rec.error) && <div className="login-msg error">{error ?? rec.error}</div>}
      {!r && !rec.error && <p className="muted">Loading…</p>}
      {r && (
        <article className="record">
          <header className="record-head">
            <div>
              <h2>{r.code}</h2>
              <div className="small muted">Patient record · EMT Central Dashboard · printed records are confidential health data</div>
            </div>
            <div className="record-tags">
              <span className={`prio ${r.priority}`}>{r.priority}</span>
              <span className="pill off">{statusText(r.status)}</span>
            </div>
          </header>

          <section className="record-grid">
            <Item label="Emergency" value={r.emergency ?? (r.emergency_type ? EMERGENCY_LABEL[r.emergency_type] : null)} />
            <Item label="What the caller said" value={r.description} />
            <Item label="Raised" value={`${when(r.created_at)} · ${r.source === "CALL" ? "phone call" : "app"}`} />
            <Item label="Closed" value={r.closed_at ? when(r.closed_at) : "Still open"} />
            <Item label="Outcome" value={r.outcome ? `${OUTCOME_LABEL[r.outcome] ?? r.outcome}${r.outcome_note ? `: ${r.outcome_note}` : ""}` : null} />
            <Item label="Feedback" value={r.feedback_rating ? `${r.feedback_rating}/5${r.feedback_comment ? `, ${r.feedback_comment}` : ""}` : null} />
          </section>

          <h3>Patient</h3>
          <section className="record-grid">
            <Item label="Name" value={r.patient_name ?? "Unknown"} />
            <Item label="Age and sex" value={[age(r), r.patient_sex && SEX[r.patient_sex]].filter(Boolean).join(", ") || null} />
            <Item label="Patient phone" value={r.patient_phone} />
            <Item label="Known conditions" value={r.patient_conditions} />
            <Item label="Allergies" value={r.patient_allergies} />
            <Item label="Caller" value={[r.caller_name, r.caller_phone].filter(Boolean).join(", ") || null} />
            <Item label="Place" value={[r.area, r.ward && `ward ${r.ward}`, `${r.lat.toFixed(5)}, ${r.lng.toFixed(5)}`].filter(Boolean).join(" · ")} />
          </section>

          <h3>Care</h3>
          <section className="record-grid">
            <Item label="Doctor's decision" value={r.doctor_decision ? `${r.doctor_decision === "BIKE" ? "Bike" : "Ambulance"}${r.doctor_decision_by ? ` (${actorLabel(r.doctor_decision_by)}, ${when(r.doctor_decision_at)})` : ""}${r.doctor_decision_note ? `: ${r.doctor_decision_note}` : ""}` : null} />
            <Item label="Assessment" value={r.assessment_note} />
            <Item label="Needed specialty" value={r.needed_specialty} />
            <Item label="Hospital" value={r.hospital_name} />
          </section>
          {!!r.body_marks?.length && (
            <p><b>Injuries marked:</b> {r.body_marks.map((m) => `${REGION_LABEL[m.region] ?? m.region}: ${FINDING_LABEL[m.finding] ?? m.finding}${m.note ? ` (${m.note})` : ""}`).join("; ")}</p>
          )}
          {!!r.vitals?.length && (
            <table className="table compact">
              <thead><tr><th>Vitals taken</th><th>Pulse</th><th>BP</th><th>SpO₂</th><th>Resp.</th><th>Temp °C</th><th>AVPU</th><th>Glucose</th><th>By</th></tr></thead>
              <tbody>{r.vitals.map((v) => (
                <tr key={v.id}><td>{when(v.taken_at)}</td><td>{v.pulse ?? ""}</td><td>{v.bp_systolic ? `${v.bp_systolic}/${v.bp_diastolic ?? ""}` : ""}</td>
                  <td>{v.spo2 ?? ""}</td><td>{v.resp_rate ?? ""}</td><td>{v.temperature_c ?? ""}</td><td>{v.avpu ?? ""}</td><td>{v.glucose_mgdl ?? ""}</td><td>{actorLabel(v.actor)}</td></tr>
              ))}</tbody>
            </table>
          )}
          {!!r.guidance?.length && (
            <ul className="record-list">{r.guidance.map((g) => <li key={g.id}><span className="muted">{when(g.at)} · {actorLabel(g.actor)}:</span> {g.text}</li>)}</ul>
          )}
          {!!r.treatment_updates?.length && (
            <ul className="record-list">{r.treatment_updates.map((t) => <li key={t.id}><span className="muted">{when(t.at)} · {t.hospital_name}:</span> {t.status.replace(/_/g, " ").toLowerCase()}{t.text ? `, ${t.text}` : ""}</li>)}</ul>
          )}

          <h3>Who handled this patient</h3>
          <table className="table compact">
            <thead><tr><th>Role</th><th>Name</th><th>What they did</th><th>First</th><th>Last</th></tr></thead>
            <tbody>
              {r.handlers.map((h) => (
                <tr key={h.actor}><td>{h.role}</td><td><b>{h.name}</b></td><td>{h.did.join(", ")}</td><td className="num">{when(h.first_at)}</td><td className="num">{when(h.last_at)}</td></tr>
              ))}
              {!r.handlers.length && <tr><td colSpan={5} className="muted">Nobody has acted on this request yet.</td></tr>}
            </tbody>
          </table>
          {r.vehicles.length > 0 && (
            <table className="table compact">
              <thead><tr><th>Vehicle</th><th>People on it</th><th>Assigned</th><th>Released</th><th /></tr></thead>
              <tbody>{r.vehicles.map((v, i) => (
                <tr key={`${v.code}-${i}`}>
                  <td><b>{v.code}</b> <span className="small muted">{v.type === "BIKE" ? "bike" : "ambulance"}</span></td>
                  <td>{v.people.join(", ") || <span className="muted">Not recorded</span>}</td>
                  <td className="num">{when(v.assigned_at)}</td><td className="num">{v.released_at ? when(v.released_at) : "–"}</td>
                  <td className="small">{v.stayed ? "Served the patient" : "Offered, did not take it"}</td>
                </tr>
              ))}</tbody>
            </table>
          )}

          <h3>Timeline</h3>
          <table className="table compact">
            <thead><tr><th>When</th><th>Step</th><th>By</th><th>Note</th></tr></thead>
            <tbody>{(r.events ?? []).map((e) => (
              <tr key={e.id}><td className="num">{when(e.at)}</td><td>{!e.from_status ? statusText(e.to_status) : e.from_status === e.to_status ? "Update" : `${statusText(e.from_status)} → ${statusText(e.to_status)}`}</td>
                <td>{actorLabel(e.actor)}</td><td className="small">{e.note ?? ""}</td></tr>
            ))}</tbody>
          </table>

          {r.chat.length > 0 && (
            <>
              <h3>Case chat and calls</h3>
              <ul className="record-list">{r.chat.map((m) => (
                <li key={m.id}><span className="muted">{when(m.at)} · {m.sender_name} ({m.sender_role.toLowerCase()}):</span>{" "}
                  {m.kind === "CALL" ? `call with ${m.call_with ?? "?"}, ${(m.call_outcome ?? "").replace("_", " ").toLowerCase()}${m.text ? `: ${m.text}` : ""}` : m.text}</li>
              ))}</ul>
            </>
          )}
        </article>
      )}
    </div>
  );
}

function Item({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="record-item">
      <div className="record-label">{label}</div>
      <div>{value || <span className="muted">–</span>}</div>
    </div>
  );
}
