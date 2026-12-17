import { useEffect, useMemo, useState } from "react";
import { reportsApi } from "../api";
import type { AuditFeed, AuditItem, AuditType } from "../types";
import { istTime } from "./ReportsView";

const TYPES: { key: AuditType; label: string }[] = [
  { key: "CASE_EVENT", label: "Case events" },
  { key: "CONFIG_CHANGE", label: "Configuration changes" },
  { key: "LOGIN", label: "Sign-ins" },
  { key: "LOGIN_FAILED", label: "Failed sign-ins" },
  { key: "ALERT_ESCALATED", label: "Alerts escalated" },
  { key: "ALERT_ACKNOWLEDGED", label: "Alerts acknowledged" },
  { key: "REPORT_EXPORT", label: "Report exports" },
  { key: "PATIENT_ACCESS", label: "Patient files opened" },
];
const PAGE_SIZE = 50;

function show(key: string, v: unknown): string {
  if (v === null || v === undefined) return "–";
  if (key === "active") return v ? "active" : "inactive";
  if (key === "boundary") {
    const g = v as { type?: string; coordinates?: unknown };
    return `${g.type ?? "shape"} outline (${JSON.stringify(g.coordinates ?? []).length} characters)`;
  }
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "none";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

/** Readable before/after: a created row lists its fields, anything else lists only what changed. */
function Changes({ row }: { row: { before: Record<string, unknown> | null; after: Record<string, unknown> | null } }) {
  const before = row.before ?? {};
  const after = row.after ?? {};
  const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)])).filter((k) => k !== "id");
  if (!row.before) {
    return (
      <dl className="diff">
        {keys.filter((k) => after[k] !== null && after[k] !== undefined).map((k) => (
          <div key={k}><dt>{k.replaceAll("_", " ")}</dt><dd className="new">{show(k, after[k])}</dd></div>
        ))}
      </dl>
    );
  }
  const changed = keys.filter((k) => JSON.stringify(before[k]) !== JSON.stringify(after[k]));
  if (!changed.length) return <span className="muted">No field changed</span>;
  return (
    <dl className="diff">
      {changed.map((k) => (
        <div key={k}>
          <dt>{k.replaceAll("_", " ")}</dt>
          <dd><span className="old">{show(k, before[k])}</span> → <span className="new">{show(k, after[k])}</span></dd>
        </div>
      ))}
    </dl>
  );
}

const today = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const daysAgo = (n: number) => new Date(Date.now() - n * 86_400_000).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

function Detail({ item }: { item: AuditItem }) {
  const d = item.detail as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  if (item.type === "CONFIG_CHANGE") return <Changes row={{ before: d.before ?? null, after: d.after ?? null }} />;
  if (item.type === "CASE_EVENT") return d.note ? <span>{String(d.note)}</span> : <span className="muted">–</span>;
  if (item.type === "REPORT_EXPORT") {
    const f = (d.filters ?? {}) as Record<string, unknown>;
    const parts = Object.entries(f).filter(([, v]) => v !== null && v !== "").map(([k, v]) => `${k.replaceAll("_", " ")}: ${String(v)}`);
    return <span>{String(d.report)} · {String(d.rows)} rows{parts.length ? ` · ${parts.join(", ")}` : ""}</span>;
  }
  if (item.type === "PATIENT_ACCESS") return <span className="muted">customer account {String(d.account)} · {d.document ? `document ${String(d.document)}` : `patient ${String(d.profile)}`}</span>;
  if (item.type === "LOGIN_FAILED" || item.type === "LOGIN") return <span className="muted">{d.ip ? `from ${String(d.ip)}` : ""}</span>;
  if (item.type === "ALERT_ESCALATED" || item.type === "ALERT_ACKNOWLEDGED") return <span className="muted">level {String(d.escalation_level)}</span>;
  return null;
}

export function AuditView({ onOpenCase }: { onOpenCase: (id: number) => void }) {
  const [from, setFrom] = useState(daysAgo(6));
  const [to, setTo] = useState(today());
  const [actor, setActor] = useState("");
  const [type, setType] = useState("");
  const [caseCode, setCaseCode] = useState("");
  const [page, setPage] = useState(1);
  const [feed, setFeed] = useState<AuditFeed | null>(null);
  const [error, setError] = useState<string | null>(null);

  const filters = useMemo(() => ({ from, to, actor: actor.trim(), type, case_code: caseCode.trim() }), [from, to, actor, type, caseCode]);
  useEffect(() => { setPage(1); }, [filters]);
  useEffect(() => {
    let live = true;
    reportsApi.audit({ ...filters, page, page_size: PAGE_SIZE })
      .then((f) => { if (live) { setFeed(f); setError(null); } })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [filters, page]);

  const exportCsv = async () => {
    try { await reportsApi.auditCsv(filters); setError(null); } catch (e) { setError((e as Error).message); }
  };
  const filtered = actor || type || caseCode;

  return (
    <div className="scroll-page">
      <div className="page audit">
        <div className="page-head"><h2>Audit log</h2><span className="muted small">Everything the system recorded, newest first. Read only. Times are India time.</span></div>
        <div className="toolbar">
          <label className="toggle inline">From <input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="toggle inline">To <input type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} /></label>
          <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Type">
            <option value="">All types</option>
            {TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
          </select>
          <input className="search" type="search" placeholder="Who (e.g. asha)…" value={actor} onChange={(e) => setActor(e.target.value)} aria-label="Who" />
          <input className="search" type="search" placeholder="Case code (e.g. EMT-…)" value={caseCode} onChange={(e) => setCaseCode(e.target.value)} aria-label="Case code" />
          {filtered && <button onClick={() => { setActor(""); setType(""); setCaseCode(""); }}>Clear filters</button>}
          <button onClick={exportCsv} disabled={!feed}>Download CSV</button>
        </div>
        {error && <div className="login-msg error">{error}</div>}
        <table className="table">
          <thead><tr><th>When</th><th>Type</th><th>Who</th><th>Case</th><th>What</th><th>Details</th></tr></thead>
          <tbody>
            {(feed?.items ?? []).map((it, i) => (
              <tr key={`${it.at}-${i}`}>
                <td className="small nowrap">{istTime(it.at)}</td>
                <td className="small"><span className={`pill type-${it.type.toLowerCase()}`}>{TYPES.find((t) => t.key === it.type)?.label ?? it.type}</span></td>
                <td>{it.actor}</td>
                <td className="nowrap">{it.case_id && it.case_code ? <button className="linkbtn" onClick={() => onOpenCase(it.case_id as number)} title="Open this case">{it.case_code}</button> : <span className="muted">–</span>}</td>
                <td>{it.summary}</td>
                <td><Detail item={it} /></td>
              </tr>
            ))}
            {feed && !feed.items.length && <tr><td colSpan={6} className="muted">No entries match.</td></tr>}
          </tbody>
        </table>
        {feed && (
          <div className="pager">
            <button disabled={page <= 1} onClick={() => setPage(page - 1)}>Newer</button>
            <span className="muted small">Page {feed.page} of {feed.pages} · {feed.total} entries</span>
            <button disabled={page >= feed.pages} onClick={() => setPage(page + 1)}>Older</button>
          </div>
        )}
      </div>
    </div>
  );
}
