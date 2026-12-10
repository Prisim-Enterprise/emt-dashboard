import { useMemo, useState } from "react";
import type { AuditRow } from "../types";
import { useRemote } from "./admin/ui";

const ENTITIES = [
  "division", "area", "ward", "specialty", "hospital", "doctor", "partner", "responder",
  "sla_rule", "dispatch_settings", "alert_setting", "user",
];

const NICE: Record<string, string> = {
  create: "Created", update: "Edited", deactivate: "Deactivated", activate: "Activated", reset_password: "Password reset",
};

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
function Changes({ row }: { row: AuditRow }) {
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

function label(row: AuditRow): string {
  const a = row.after ?? row.before ?? {};
  const name = (a.name ?? a.username ?? a.code ?? a.alert_type ?? a.priority) as string | undefined;
  return `${row.entity.replaceAll("_", " ")}${name ? ` “${name}”` : row.entity_id ? ` #${row.entity_id}` : ""}`;
}

export function AuditView({ refresh }: { refresh: number }) {
  const [entity, setEntity] = useState("");
  const [actor, setActor] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const path = useMemo(() => {
    const q = new URLSearchParams({ limit: "300" });
    if (entity) q.set("entity", entity);
    if (actor.trim()) q.set("actor", actor.trim());
    if (since) q.set("since", since);
    if (until) q.set("until", until);
    return `/admin/audit?${q}`;
  }, [entity, actor, since, until]);
  const { data, error } = useRemote<AuditRow[]>(path, refresh);

  return (
    <div className="page audit">
      <div className="page-head"><h2>Audit log</h2><span className="muted small">Every change to master data, rules and users. Read only.</span></div>
      <div className="toolbar">
        <select value={entity} onChange={(e) => setEntity(e.target.value)} aria-label="Entity filter">
          <option value="">All entities</option>
          {ENTITIES.map((x) => <option key={x} value={x}>{x.replaceAll("_", " ")}</option>)}
        </select>
        <input className="search" type="search" placeholder="Changed by (e.g. admin)…" value={actor} onChange={(e) => setActor(e.target.value)} aria-label="User filter" />
        <label className="toggle inline">From <input type="date" value={since} onChange={(e) => setSince(e.target.value)} /></label>
        <label className="toggle inline">To <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} /></label>
        {(entity || actor || since || until) && <button onClick={() => { setEntity(""); setActor(""); setSince(""); setUntil(""); }}>Clear filters</button>}
      </div>
      {error && <div className="login-msg error">{error}</div>}
      <table className="table">
        <thead><tr><th>When</th><th>Who</th><th>What</th><th>Change</th></tr></thead>
        <tbody>
          {(data ?? []).map((r) => (
            <tr key={r.id}>
              <td className="small nowrap">{new Date(r.at).toLocaleString()}</td>
              <td>{r.actor}</td>
              <td><b>{NICE[r.action] ?? r.action}</b> {label(r)}</td>
              <td><Changes row={r} /></td>
            </tr>
          ))}
          {data && !data.length && <tr><td colSpan={4} className="muted">No entries match.</td></tr>}
        </tbody>
      </table>
      {data && data.length >= 300 && <p className="muted small">Showing the newest 300 entries. Narrow the filters to see older ones.</p>}
    </div>
  );
}
