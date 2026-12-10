import { useMemo, useState } from "react";
import { http } from "../../api";
import type { Area, Division, GeoJsonGeometry, Ward } from "../../types";
import { BoundaryPreview, LocationPicker, parseGeoJson } from "./maps";
import { ActiveToggle, Field, FormModal, StatusPill, Toolbar, Warnings, matches, num, useRemote, useSubmit } from "./ui";

type Tab = "divisions" | "areas" | "wards";

export function HierarchyPage({ refresh }: { refresh: number }) {
  const [tab, setTab] = useState<Tab>("divisions");
  const divisions = useRemote<Division[]>("/divisions?include_inactive=true", refresh);
  const areas = useRemote<Area[]>("/areas?include_inactive=true", refresh);
  const wards = useRemote<Ward[]>("/wards?include_inactive=true", refresh);
  const reloadAll = () => { divisions.reload(); areas.reload(); wards.reload(); };
  const [warnings, setWarnings] = useState<string[]>([]);

  return (
    <div className="page">
      <div className="page-head">
        <h2>Hierarchy</h2>
        <div className="tabs">
          {(["divisions", "areas", "wards"] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? "tab on" : "tab"} onClick={() => setTab(t)}>
              {t[0].toUpperCase() + t.slice(1)}
            </button>
          ))}
        </div>
      </div>
      <Warnings list={warnings} onDismiss={() => setWarnings([])} />
      {(divisions.error || areas.error || wards.error) && <div className="login-msg error">{divisions.error ?? areas.error ?? wards.error}</div>}
      {tab === "divisions" && <Divisions rows={divisions.data ?? []} areas={areas.data ?? []} onChanged={reloadAll} onWarnings={setWarnings} />}
      {tab === "areas" && <Areas rows={areas.data ?? []} divisions={divisions.data ?? []} onChanged={reloadAll} onWarnings={setWarnings} />}
      {tab === "wards" && <Wards rows={wards.data ?? []} areas={areas.data ?? []} onChanged={reloadAll} onWarnings={setWarnings} />}
    </div>
  );
}

interface SectionProps<T> { rows: T[]; onChanged: () => void; onWarnings: (w: string[]) => void }

// ---------------------------------------------------------------- divisions

function Divisions({ rows, areas, onChanged, onWarnings }: SectionProps<Division> & { areas: Area[] }) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [editing, setEditing] = useState<Division | "new" | null>(null);
  const shown = rows.filter((d) => (inactive || d.active) && matches(d.name, search));
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive}>
        <button className="primary" onClick={() => setEditing("new")}>+ New division</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Areas</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((d) => (
            <tr key={d.id} className={d.active ? "" : "inactive"}>
              <td>{d.name}</td>
              <td>{areas.filter((a) => a.division_id === d.id && a.active).length}</td>
              <td><StatusPill active={d.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(d)}>Edit</button>
                <ActiveToggle base="/admin/divisions" row={d} noun="division" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={4} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && <DivisionForm existing={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />}
    </>
  );
}

function DivisionForm({ existing, onClose, onSaved }: { existing: Division | null; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(existing?.name ?? "");
  const s = useSubmit(["name"]);
  const save = async () => {
    const r = await s.run(() => (existing ? http.patch(`/admin/divisions/${existing.id}`, { name }) : http.post("/admin/divisions", { name })));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Edit division" : "New division"} onClose={onClose} onSubmit={save} submit={s}>
      <Field label="Name" error={s.fields.name}><input value={name} onChange={(e) => setName(e.target.value)} autoFocus /></Field>
    </FormModal>
  );
}

// ---------------------------------------------------------------- areas

function Areas({ rows, divisions, onChanged, onWarnings }: SectionProps<Area> & { divisions: Division[] }) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [division, setDivision] = useState("");
  const [editing, setEditing] = useState<Area | "new" | null>(null);
  const shown = rows.filter((a) => (inactive || a.active) && matches(a.name, search) && (!division || String(a.division_id) === division));
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive}>
        <select value={division} onChange={(e) => setDivision(e.target.value)} aria-label="Division filter">
          <option value="">All divisions</option>
          {divisions.filter((d) => d.active).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New area</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Division</th><th>Centre</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((a) => (
            <tr key={a.id} className={a.active ? "" : "inactive"}>
              <td>{a.name}</td><td>{a.division}</td>
              <td className="muted small">{a.lat.toFixed(4)}, {a.lng.toFixed(4)}</td>
              <td><StatusPill active={a.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(a)}>Edit</button>
                <ActiveToggle base="/admin/areas" row={a} noun="area" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={5} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && (
        <AreaForm existing={editing === "new" ? null : editing} divisions={divisions} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />
      )}
    </>
  );
}

function AreaForm({ existing, divisions, onClose, onSaved }: { existing: Area | null; divisions: Division[]; onClose: () => void; onSaved: () => void }) {
  const [v, setV] = useState({
    name: existing?.name ?? "", division_id: existing ? String(existing.division_id) : "",
    lat: existing ? String(existing.lat) : "", lng: existing ? String(existing.lng) : "",
  });
  const s = useSubmit(["name", "division_id", "lat", "lng"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const save = async () => {
    const body = { name: v.name, division_id: num(v.division_id), lat: num(v.lat), lng: num(v.lng) };
    const r = await s.run(() => (existing ? http.patch(`/admin/areas/${existing.id}`, body) : http.post("/admin/areas", body)));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Edit area" : "New area"} onClose={onClose} onSubmit={save} submit={s} wide>
      <div className="two">
        <Field label="Name" error={s.fields.name}><input value={v.name} onChange={set("name")} autoFocus /></Field>
        <Field label="Division" error={s.fields.division_id}>
          <select value={v.division_id} onChange={set("division_id")}>
            <option value="">Choose…</option>
            {divisions.filter((d) => d.active || String(d.id) === v.division_id).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
        </Field>
        <Field label="Centre latitude" error={s.fields.lat}><input value={v.lat} onChange={set("lat")} inputMode="decimal" /></Field>
        <Field label="Centre longitude" error={s.fields.lng}><input value={v.lng} onChange={set("lng")} inputMode="decimal" /></Field>
      </div>
      <div className="muted small">Click the map to set the centre. New cases outside every ward outline go to the nearest area centre.</div>
      <LocationPicker lat={num(v.lat)} lng={num(v.lng)} onChange={(lat, lng) => setV({ ...v, lat: String(lat), lng: String(lng) })} />
    </FormModal>
  );
}

// ---------------------------------------------------------------- wards

function Wards({ rows, areas, onChanged, onWarnings }: SectionProps<Ward> & { areas: Area[] }) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [area, setArea] = useState("");
  const [editing, setEditing] = useState<Ward | "new" | null>(null);
  const areaName = useMemo(() => new Map(areas.map((a) => [a.id, a.name])), [areas]);
  const shown = rows.filter(
    (w) => (inactive || w.active) && (matches(w.name, search) || String(w.number) === search.trim()) && (!area || String(w.area_id) === area),
  );
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search name or number…">
        <select value={area} onChange={(e) => setArea(e.target.value)} aria-label="Area filter">
          <option value="">All areas</option>
          {areas.filter((a) => a.active).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New ward</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>No.</th><th>Name</th><th>Area</th><th>Boundary</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((w) => (
            <tr key={w.id} className={w.active ? "" : "inactive"}>
              <td>{w.number}</td><td>{w.name}</td><td>{areaName.get(w.area_id) ?? w.area_id}</td>
              <td>{w.has_boundary ? <span className="good">Outlined</span> : <span className="muted">None yet</span>}</td>
              <td><StatusPill active={w.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(w)}>Edit</button>
                <ActiveToggle base="/admin/wards" row={w} noun="ward" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={6} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && (
        <WardForm existing={editing === "new" ? null : editing} areas={areas} wards={rows} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />
      )}
    </>
  );
}

function WardForm({ existing, areas, wards, onClose, onSaved }: { existing: Ward | null; areas: Area[]; wards: Ward[]; onClose: () => void; onSaved: () => void }) {
  const [v, setV] = useState({
    name: existing?.name ?? "", number: existing ? String(existing.number) : "", area_id: existing ? String(existing.area_id) : "",
    boundary: existing?.boundary ? JSON.stringify(existing.boundary) : "",
  });
  const s = useSubmit(["name", "number", "area_id", "boundary"]);
  const parsed = useMemo(() => parseGeoJson(v.boundary), [v.boundary]);
  const others = wards.filter((w) => w.boundary && w.id !== existing?.id && w.active).map((w) => w.boundary as GeoJsonGeometry);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });

  const loadFile = (file: File | undefined) => {
    if (file) void file.text().then((t) => setV((p) => ({ ...p, boundary: t })));
  };
  const save = async () => {
    if (v.boundary.trim() && !parsed.geometry) return; // the preview already says what is wrong
    const body = {
      name: v.name, number: num(v.number), area_id: num(v.area_id),
      // The boundary is only sent when it was changed or the ward is new, so editing a name never rewrites the outline.
      ...(!existing || v.boundary !== (existing.boundary ? JSON.stringify(existing.boundary) : "")
        ? { boundary: parsed.geometry ?? null }
        : {}),
    };
    const r = await s.run(() => (existing ? http.patch(`/admin/wards/${existing.id}`, body) : http.post("/admin/wards", body)));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Edit ward" : "New ward"} onClose={onClose} onSubmit={save} submit={s} wide>
      <div className="two">
        <Field label="Name" error={s.fields.name}><input value={v.name} onChange={set("name")} autoFocus /></Field>
        <Field label="Ward number" error={s.fields.number}><input value={v.number} onChange={set("number")} inputMode="numeric" /></Field>
        <Field label="Area" error={s.fields.area_id}>
          <select value={v.area_id} onChange={set("area_id")}>
            <option value="">Choose…</option>
            {areas.filter((a) => a.active || String(a.id) === v.area_id).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </Field>
        <Field label="…or choose a .geojson file">
          <input type="file" accept=".geojson,.json,application/geo+json,application/json" onChange={(e) => loadFile(e.target.files?.[0])} />
        </Field>
      </div>
      <Field
        label="Boundary (GeoJSON Polygon or MultiPolygon, optional)"
        error={s.fields.boundary ?? parsed.error}
        hint="Paste it here. Coordinates are [longitude, latitude]. Leave empty if the ward has no outline yet."
      >
        <textarea rows={5} value={v.boundary} onChange={set("boundary")} spellCheck={false} placeholder='{"type":"Polygon","coordinates":[[[77.58,12.92],…]]}' />
      </Field>
      {parsed.geometry && (
        <>
          <div className="small good">Preview: the red shape is where new cases will be assigned to this ward (grey: other wards).</div>
          <BoundaryPreview geometry={parsed.geometry} others={others} />
        </>
      )}
    </FormModal>
  );
}
