import { useEffect, useMemo, useState } from "react";
import { api, reportsApi } from "../api";
import { href } from "../router";
import type { Area, Priority, Report, ReportTable } from "../types";

const TABS: { key: string; label: string; what: string }[] = [
  { key: "tat", label: "Turnaround", what: "How long each stage of a closed case took." },
  { key: "sla", label: "SLA", what: "Cases that met the assign and on-scene targets, and the ones that did not." },
  { key: "volume", label: "Volume", what: "How many cases, by day and area, how they ended, and how many were prioritised automatically." },
  { key: "resources", label: "Resources", what: "Bike and ambulance use, declines, timeouts and areas short of bikes." },
  { key: "hospitals", label: "Hospitals", what: "Pre-alerts and how each hospital answered." },
  { key: "outcomes", label: "Outcomes & feedback", what: "How cases ended and what patients rated." },
];

const IST = "Asia/Kolkata";
const today = () => new Date().toLocaleDateString("en-CA", { timeZone: IST });
const daysAgo = (n: number) => new Date(Date.now() - n * 86_400_000).toLocaleDateString("en-CA", { timeZone: IST });

/** Times arrive as UTC ISO strings; the screen shows India time. */
export function istTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("en-IN", { timeZone: IST, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }) + " IST";
}

const isTime = (key: string) => key === "at" || key.endsWith("_at");

function Cell({ table, col, row, onOpenCase }: { table: ReportTable; col: ReportTable["columns"][number]; row: ReportTable["rows"][number]; onOpenCase: (id: number) => void }) {
  void table;
  const v = row[col.key];
  if (v === null || v === undefined || v === "") return <span className="muted">–</span>;
  if (col.link === "case" && typeof row.case_id === "number") {
    return <button className="linkbtn" onClick={() => onOpenCase(row.case_id as number)} title="Open this case">{String(v)}</button>;
  }
  if (typeof v === "string" && isTime(col.key)) return <>{istTime(v)}</>;
  if (col.key.endsWith("_pct")) return <>{v}%</>;
  return <>{String(v)}</>;
}

function DataTable({ table, onOpenCase }: { table: ReportTable; onOpenCase: (id: number) => void }) {
  return (
    <section className="report-block">
      <h3>{table.title}</h3>
      <div className="table-scroll">
        <table className="table">
          <thead><tr>{table.columns.map((c) => <th key={c.key}>{c.label}</th>)}</tr></thead>
          <tbody>
            {table.rows.map((row, i) => (
              <tr key={i}>{table.columns.map((c) => <td key={c.key} className={typeof row[c.key] === "number" ? "num" : ""}><Cell table={table} col={c} row={row} onOpenCase={onOpenCase} /></td>)}</tr>
            ))}
            {!table.rows.length && <tr><td colSpan={table.columns.length} className="muted">Nothing in this period.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  );
}

interface Bar { label: string; values: { value: number; className: string; name: string }[] }

/** Plain SVG bars: one row per label, one bar per series. No chart library. */
function HBars({ title, unit, bars }: { title: string; unit: string; bars: Bar[] }) {
  const max = Math.max(1, ...bars.flatMap((b) => b.values.map((v) => v.value)));
  const rowH = 30, left = 190, width = 560, h = bars.length * rowH + 28;
  const names = bars[0]?.values.map((v) => ({ name: v.name, cls: v.className })) ?? [];
  return (
    <figure className="chart">
      <figcaption>{title}</figcaption>
      <svg viewBox={`0 0 ${left + width + 60} ${h}`} role="img" aria-label={title}>
        {bars.map((b, i) => (
          <g key={b.label} transform={`translate(0 ${i * rowH + 4})`}>
            <text x={left - 8} y={14} textAnchor="end" className="axis">{b.label}</text>
            {b.values.map((v, j) => (
              <g key={v.name}>
                <rect x={left} y={j * 11} width={Math.max(1, (v.value / max) * width)} height={9} rx={2} className={v.className}><title>{`${b.label} – ${v.name}: ${v.value} ${unit}`}</title></rect>
                <text x={left + Math.max(1, (v.value / max) * width) + 6} y={j * 11 + 8} className="axis small">{v.value}</text>
              </g>
            ))}
          </g>
        ))}
        <g transform={`translate(${left} ${h - 12})`}>
          {names.map((n, i) => <g key={n.name} transform={`translate(${i * 110} 0)`}><rect width={10} height={10} y={-9} className={n.cls} /><text x={14} className="axis small">{n.name}</text></g>)}
          <text x={width} textAnchor="end" className="axis small">{unit}</text>
        </g>
      </svg>
    </figure>
  );
}

function VBars({ title, rows }: { title: string; rows: { label: string; critical: number; high: number; normal: number }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.critical + r.high + r.normal));
  const w = Math.max(320, rows.length * 34 + 50), h = 180, base = h - 34;
  const bw = Math.min(26, (w - 50) / rows.length - 6);
  return (
    <figure className="chart">
      <figcaption>{title}</figcaption>
      <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label={title}>
        <text x={4} y={12} className="axis small">{max}</text>
        <line x1={30} x2={w} y1={base} y2={base} className="axis-line" />
        {rows.map((r, i) => {
          const x = 36 + i * ((w - 50) / rows.length);
          let y = base;
          return (
            <g key={r.label}>
              {([["critical", r.critical, "bar-crit"], ["high", r.high, "bar-high"], ["normal", r.normal, "bar-normal"]] as const).map(([name, n, cls]) => {
                const bh = (n / max) * (base - 20);
                y -= bh;
                return n ? <rect key={name} x={x} y={y} width={bw} height={bh} className={cls}><title>{`${r.label}: ${n} ${name}`}</title></rect> : null;
              })}
              <text x={x + bw / 2} y={base + 12} textAnchor="middle" className="axis small">{r.label.slice(5)}</text>
            </g>
          );
        })}
        <g transform={`translate(36 ${h - 6})`}>
          {[["Critical", "bar-crit"], ["High", "bar-high"], ["Normal", "bar-normal"]].map(([n, c], i) => (
            <g key={n} transform={`translate(${i * 80} 0)`}><rect width={10} height={10} y={-9} className={c} /><text x={14} className="axis small">{n}</text></g>
          ))}
        </g>
      </svg>
    </figure>
  );
}

function Charts({ report }: { report: Report }) {
  const t = (name: string) => report.tables.find((x) => x.name === name);
  if (report.report === "tat") {
    const stages = t("stages")?.rows ?? [];
    return <HBars title="Median and 90th percentile, minutes per stage" unit="minutes" bars={stages.map((r) => ({
      label: String(r.stage),
      values: [{ name: "Median", value: Number(r.median_min ?? 0), className: "bar-median" }, { name: "90th percentile", value: Number(r.p90_min ?? 0), className: "bar-p90" }],
    }))} />;
  }
  if (report.report === "volume") {
    const days = t("by_day")?.rows ?? [];
    return <VBars title="Cases per day (IST), by priority" rows={days.map((r) => ({ label: String(r.date), critical: Number(r.critical), high: Number(r.high), normal: Number(r.normal) }))} />;
  }
  if (report.report === "sla") {
    const rows = t("by_priority")?.rows ?? [];
    return <HBars title="Share of cases within target, per priority" unit="% met" bars={rows.map((r) => ({
      label: String(r.priority),
      values: [{ name: "Assigned in time", value: Number(r.assign_met_pct ?? 0), className: "bar-median" }, { name: "On scene in time", value: Number(r.on_scene_met_pct ?? 0), className: "bar-p90" }],
    }))} />;
  }
  return null;
}

export function ReportsView({ page, onOpenCase }: { page: string; onOpenCase: (id: number) => void }) {
  const tab = TABS.find((t) => t.key === page) ?? TABS[0];
  const [from, setFrom] = useState(daysAgo(6));
  const [to, setTo] = useState(today());
  const [divisionId, setDivisionId] = useState("");
  const [areaId, setAreaId] = useState("");
  const [priority, setPriority] = useState<"" | Priority>("");
  const [areas, setAreas] = useState<Area[]>([]);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => { api.areas().then(setAreas).catch(() => setAreas([])); }, []);
  const divisions = useMemo(() => {
    const m = new Map<number, string>();
    for (const a of areas) m.set(a.division_id, a.division);
    return [...m].sort((a, b) => a[1].localeCompare(b[1]));
  }, [areas]);
  const shownAreas = areas.filter((a) => !divisionId || a.division_id === Number(divisionId));

  const params = useMemo(() => ({ from, to, division_id: divisionId, area_id: areaId, priority }), [from, to, divisionId, areaId, priority]);
  useEffect(() => {
    let live = true;
    setBusy(true);
    reportsApi.get(tab.key, params)
      .then((r) => { if (live) { setReport(r); setError(null); } })
      .catch((e: Error) => { if (live) { setError(e.message); setReport(null); } })
      .finally(() => { if (live) setBusy(false); });
    return () => { live = false; };
  }, [tab.key, params]);

  const exportCsv = async () => {
    try { await reportsApi.csv(tab.key, params); setError(null); } catch (e) { setError((e as Error).message); }
  };

  return (
    <div className="scroll-page">
      <div className="page reports">
        <div className="page-head"><h2>Reports</h2><span className="muted small">Counts and times only: no patient names, phone numbers or clinical notes. Times are India time.</span></div>
        <nav className="tabs" aria-label="Reports">
          {TABS.map((t) => <a key={t.key} className={`tab${t.key === tab.key ? " on" : ""}`} href={href("reports", t.key)}>{t.label}</a>)}
        </nav>
        <p className="muted small" style={{ margin: 0 }}>{tab.what}</p>
        <div className="toolbar">
          <label className="toggle inline">From <input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="toggle inline">To <input type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} /></label>
          <select value={divisionId} onChange={(e) => { setDivisionId(e.target.value); setAreaId(""); }} aria-label="Division">
            <option value="">All divisions</option>
            {divisions.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>
          <select value={areaId} onChange={(e) => setAreaId(e.target.value)} aria-label="Area">
            <option value="">All areas</option>
            {shownAreas.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
          <select value={priority} onChange={(e) => setPriority(e.target.value as "" | Priority)} aria-label="Priority">
            <option value="">All priorities</option>
            <option value="CRITICAL">Critical</option><option value="HIGH">High</option><option value="NORMAL">Normal</option>
          </select>
          <button onClick={exportCsv} disabled={!report}>Download CSV</button>
          {busy && <span className="muted small">Loading…</span>}
        </div>
        {error && <div className="login-msg error">{error}</div>}
        {report && (
          <>
            {report.notes.map((n) => <p key={n} className="muted small note">{n}</p>)}
            <Charts report={report} />
            {report.tables.map((t) => <DataTable key={t.name} table={t} onOpenCase={onOpenCase} />)}
          </>
        )}
      </div>
    </div>
  );
}
