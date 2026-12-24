import { createPortal } from "react-dom";
import { PATIENT_SEARCH_KEY } from "./GlobalSearch";
import { useEffect, useState } from "react";
import { blobUrl, http } from "../api";
import { href } from "../router";
import { STATUS_LABEL } from "../format";
import type { Status } from "../types";
import { istTime } from "./ReportsView";

interface PatientRow {
  id: string;
  installId: number;
  name: string;
  relation: string | null;
  gender: string | null;
  dateOfBirth: string | null;
  bloodGroup: string | null;
  phone: string | null;
  sharedRecords: number;
  updatedAt: string;
}
interface PatientList { items: PatientRow[]; total: number; page: number; pages: number }
interface PatientRecord {
  id: string;
  type: string;
  title: string;
  documentDate: string;
  fileName: string;
  mimeType: string;
  notes: string | null;
}
interface Patient extends Omit<PatientRow, "sharedRecords"> {
  allergies?: string[];
  conditions?: string[];
  medicines?: string[];
  insuranceProvider?: string | null;
  insurancePolicyNumber?: string | null;
  hasPhoto: boolean;
  /** Every SOS the account raised, newest first; cancelled ones stay listed. */
  requests?: { caseId: number; code: string; status: Status; priority: string; createdAt: string; updatedAt: string; cancelledAt?: string; cancelledByCaller?: boolean; cancelReason?: string | null }[];
  emergencyContacts: { id: string; name?: string; phone?: string; relation?: string }[];
  addresses: { id: string; label?: string; addressLine?: string; landmark?: string | null }[];
  records: PatientRecord[];
  otherRecords: PatientRecord[];
}

const TYPE: Record<string, string> = {
  prescription: "Prescription", labReport: "Lab report", medicalReport: "Medical report", scan: "Scan", bill: "Bill", other: "Other",
};
const words = (s: string | null | undefined) => (s ? s[0].toUpperCase() + s.slice(1) : "–");
const key = (p: { installId: number; id: string }) => `/patients/${p.installId}/${encodeURIComponent(p.id)}`;

function age(dob: string | null): string {
  if (!dob) return "–";
  const [y, m, d] = dob.slice(0, 10).split("-").map(Number);
  const now = new Date();
  const years = now.getFullYear() - y - (now.getMonth() + 1 < m || (now.getMonth() + 1 === m && now.getDate() < d) ? 1 : 0);
  return Number.isFinite(years) ? `${years}` : "–";
}

/** Customers' family profiles from the app, for doctors. `page` is "case-<id>" when opened from an SOS. */
export function PatientsView({ page, refresh }: { page: string; refresh: number }) {
  const caseId = /^case-(\d+)$/.exec(page)?.[1] ?? null;
  // A search typed in the top bar's box arrives once, then is forgotten.
  const [text, setText] = useState(() => {
    try { const q = sessionStorage.getItem(PATIENT_SEARCH_KEY) ?? ""; sessionStorage.removeItem(PATIENT_SEARCH_KEY); return q; } catch { return ""; }
  });
  const [search, setSearch] = useState("");
  const [pageNo, setPageNo] = useState(1);
  const [list, setList] = useState<PatientList | null>(null);
  const [selected, setSelected] = useState<PatientRow | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => { setSearch(text.trim()); setPageNo(1); }, 300);
    return () => window.clearTimeout(t);
  }, [text]);
  useEffect(() => { setSelected(null); setPageNo(1); }, [caseId]);

  useEffect(() => {
    let live = true;
    const q = new URLSearchParams({ page: String(pageNo), ...(search ? { q: search } : {}), ...(caseId ? { case_id: caseId } : {}) });
    http.get<PatientList>(`/patients?${q}`)
      .then((r) => { if (live) { setList(r); setError(null); } })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [search, pageNo, caseId, refresh]);

  return (
    <div className="scroll-page">
      <div className="page bookings">
        <div className="page-head">
          <h2>Patients</h2>
          <span className="muted small">Family profiles from the customer app. Health data: everything you open is recorded in the audit log.</span>
        </div>
        <div className="toolbar">
          <input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Name or phone number" aria-label="Search patients" />
          {caseId && <span className="pill">Family of the caller, SOS #{caseId}</span>}
          {caseId && <a href={href("patients")}>Show all patients</a>}
          {list && <span className="muted small">{list.total} found</span>}
          {list && list.pages > 1 && (
            <>
              <button disabled={pageNo <= 1} onClick={() => setPageNo(pageNo - 1)}>Previous</button>
              <span className="small">Page {list.page} of {list.pages}</span>
              <button disabled={pageNo >= list.pages} onClick={() => setPageNo(pageNo + 1)}>Next</button>
            </>
          )}
        </div>
        {error && <div className="login-msg error">{error}</div>}
        <div className="bookings-layout">
          <table className="table">
            <thead><tr><th>Patient</th><th>Age</th><th>Sex</th><th>Blood group</th><th>Account phone</th><th>Shared documents</th></tr></thead>
            <tbody>
              {(list?.items ?? []).map((p) => (
                <tr key={key(p)} className={`clickable${selected && key(selected) === key(p) ? " selected" : ""}`} onClick={() => setSelected(p)}>
                  <td><button className="link" onClick={() => setSelected(p)}>{p.name}</button><div className="muted small">{words(p.relation)}</div></td>
                  <td>{age(p.dateOfBirth)}</td>
                  <td>{words(p.gender)}</td>
                  <td>{p.bloodGroup ?? "–"}</td>
                  <td className="nowrap">{p.phone ?? "–"}</td>
                  <td>{p.sharedRecords || <span className="muted">None</span>}</td>
                </tr>
              ))}
              {list && !list.items.length && (
                <tr><td colSpan={6} className="muted">{caseId ? "This caller has no family profile that can be shown." : "No patients found."}</td></tr>
              )}
            </tbody>
          </table>
          {selected && <PatientPanel key={key(selected)} row={selected} refresh={refresh} onClose={() => setSelected(null)} />}
        </div>
      </div>
    </div>
  );
}

function PatientPanel({ row, refresh, onClose }: { row: PatientRow; refresh: number; onClose: () => void }) {
  const [p, setP] = useState<Patient | null>(null);
  const [photo, setPhoto] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<PatientRecord | null>(null);
  const path = key(row);

  useEffect(() => {
    let live = true;
    http.get<Patient>(path)
      .then((r) => { if (live) { setP(r); setError(null); } })
      .catch((e: Error) => { if (live) { setP(null); setOpen(null); setError(e.message); } }); // consent withdrawn or deleted meanwhile
    return () => { live = false; };
  }, [path, refresh]);

  const hasPhoto = p?.hasPhoto ?? false;
  useEffect(() => {
    if (!hasPhoto) return;
    let live = true;
    let url: string | null = null;
    blobUrl(`${path}/photo`).then((u) => { if (live) setPhoto(url = u); else URL.revokeObjectURL(u); }).catch(() => undefined);
    return () => { live = false; setPhoto(null); if (url) URL.revokeObjectURL(url); };
  }, [path, hasPhoto, p?.updatedAt]);

  const records = p ? [...p.records, ...p.otherRecords] : [];
  // Sharing was switched off while the document was open: close it.
  const shown = open && records.some((r) => r.id === open.id) ? open : null;

  return (
    <aside className="card booking-panel patient-panel">
      <div className="row"><h3>{p?.name ?? row.name}</h3><button className="link" onClick={onClose} aria-label="Close">✕</button></div>
      {error && <div className="login-msg error">{error}</div>}
      {!p && !error && <p className="muted">Loading…</p>}
      {p && (
        <>
          {photo && <img className="patient-photo" src={photo} alt={`Photo of ${p.name}`} />}
          <dl className="facts">
            <div><dt>Relation to account</dt><dd>{words(p.relation)}</dd></div>
            <div><dt>Date of birth</dt><dd>{p.dateOfBirth ? `${p.dateOfBirth.slice(0, 10)} (age ${age(p.dateOfBirth)})` : "–"}</dd></div>
            <div><dt>Sex</dt><dd>{words(p.gender)}</dd></div>
            <div><dt>Blood group</dt><dd>{p.bloodGroup ?? "–"}</dd></div>
            <div><dt>Allergies</dt><dd>{p.allergies?.join(", ") || "None entered"}</dd></div>
            <div><dt>Conditions</dt><dd>{p.conditions?.join(", ") || "None entered"}</dd></div>
            <div><dt>Medicines</dt><dd>{p.medicines?.join(", ") || "None entered"}</dd></div>
            <div><dt>Insurance</dt><dd>{[p.insuranceProvider, p.insurancePolicyNumber].filter(Boolean).join(" · ") || "–"}</dd></div>
            <div><dt>Account phone</dt><dd>{p.phone ?? "–"}</dd></div>
            <div><dt>Last changed</dt><dd>{istTime(p.updatedAt)}</dd></div>
          </dl>
          <h4>SOS requests from this account</h4>
          <p className="muted small">Every request stays here, including ones the caller cancelled.</p>
          {!p.requests?.length && <p className="muted">None yet.</p>}
          <ul className="patient-records">
            {(p.requests ?? []).map((r) => (
              <li key={r.caseId}>
                <a href={href("case", String(r.caseId))}>{r.code}</a>
                <div className={`small ${r.status === "CANCELLED" ? "warn" : "muted"}`}>
                  {STATUS_LABEL[r.status] ?? r.status} · {r.priority[0] + r.priority.slice(1).toLowerCase()} · {istTime(r.createdAt)}
                </div>
                {r.status === "CANCELLED" && r.cancelledAt && (
                  <div className="small warn" data-testid="patient-cancel">
                    Cancelled by {r.cancelledByCaller ? "the caller in the app" : "EMT staff"} · {istTime(r.cancelledAt)}
                    {r.cancelledByCaller && <> · {r.cancelReason ? `Reason: ${r.cancelReason}` : "No reason given"}</>}
                  </div>
                )}
              </li>
            ))}
          </ul>
          <h4>Shared documents</h4>
          <p className="muted small">Only documents the customer chose to share with EMT doctors appear here.</p>
          {!records.length && <p className="muted">None shared.</p>}
          <ul className="patient-records">
            {records.map((r) => (
              <li key={r.id}>
                <button onClick={() => setOpen(r)}>{r.title}</button>
                <div className="muted small">
                  {TYPE[r.type] ?? r.type} · {r.documentDate}{p.otherRecords.includes(r) ? " · for a family member no longer in the app" : ""}
                </div>
                {r.notes && <div className="small">{r.notes}</div>}
              </li>
            ))}
          </ul>
          {shown && <RecordViewer key={shown.id} installId={p.installId} record={shown} onClose={() => setOpen(null)} />}
          <h4>Emergency contacts</h4>
          {!p.emergencyContacts.length && <p className="muted">None entered.</p>}
          {p.emergencyContacts.map((c) => <div key={c.id}>{c.name} · {c.phone}{c.relation ? ` · ${words(c.relation)}` : ""}</div>)}
          <h4>Addresses</h4>
          {!p.addresses.length && <p className="muted">None entered.</p>}
          {p.addresses.map((a) => <div key={a.id}>{a.label ? `${words(a.label)}: ` : ""}{a.addressLine}{a.landmark ? ` (${a.landmark})` : ""}</div>)}
        </>
      )}
    </aside>
  );
}

function RecordViewer({ installId, record, onClose }: { installId: number; record: PatientRecord; onClose: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    let made: string | null = null;
    blobUrl(`/patients/${installId}/records/${encodeURIComponent(record.id)}/file`)
      .then((u) => { if (live) setUrl(made = u); else URL.revokeObjectURL(u); })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [installId, record.id]);
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose]);

  return createPortal(
    <div className="record-viewer" role="dialog" aria-modal="true" aria-label={record.title}>
      <div className="row"><h3>{record.title}</h3><button autoFocus onClick={onClose}>Close</button></div>
      {error && <div className="login-msg error">The document could not be opened: {error}</div>}
      {!url && !error && <p>Loading…</p>}
      {url && (record.mimeType === "application/pdf" ? <iframe src={url} title={record.title} /> : <img src={url} alt={record.title} />)}
    </div>,
    document.body, // outside the frosted panels: a blurred ancestor would trap a fixed pop-up inside itself
  );
}
