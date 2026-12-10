import { useMemo, useState } from "react";
import { http } from "../../api";
import type { Area, Doctor, Hospital, Specialty } from "../../types";
import { LocationPicker } from "./maps";
import { ActiveToggle, Field, FormModal, StatusPill, Toolbar, Warnings, matches, num, useRemote, useSubmit } from "./ui";

type Tab = "hospitals" | "doctors" | "specialties";

export function HospitalsPage({ refresh }: { refresh: number }) {
  const [tab, setTab] = useState<Tab>("hospitals");
  const [doctorHospital, setDoctorHospital] = useState("");
  const hospitals = useRemote<Hospital[]>("/hospitals?include_inactive=true", refresh);
  const areas = useRemote<Area[]>("/areas?include_inactive=true", refresh);
  const specialties = useRemote<Specialty[]>("/specialties?include_inactive=true", refresh);
  const doctors = useRemote<Doctor[]>("/doctors?include_inactive=true", refresh);
  const reloadAll = () => { hospitals.reload(); areas.reload(); specialties.reload(); doctors.reload(); };
  const [warnings, setWarnings] = useState<string[]>([]);
  const err = hospitals.error ?? areas.error ?? specialties.error ?? doctors.error;

  return (
    <div className="page">
      <div className="page-head">
        <h2>Hospitals and doctors</h2>
        <div className="tabs">
          {(["hospitals", "doctors", "specialties"] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? "tab on" : "tab"} onClick={() => setTab(t)}>{t[0].toUpperCase() + t.slice(1)}</button>
          ))}
        </div>
      </div>
      <Warnings list={warnings} onDismiss={() => setWarnings([])} />
      {err && <div className="login-msg error">{err}</div>}
      {tab === "hospitals" && (
        <HospitalList
          rows={hospitals.data ?? []} areas={areas.data ?? []} specialties={specialties.data ?? []} doctors={doctors.data ?? []}
          onChanged={reloadAll} onWarnings={setWarnings}
          onShowDoctors={(id) => { setDoctorHospital(String(id)); setTab("doctors"); }}
        />
      )}
      {tab === "doctors" && (
        <DoctorList
          rows={doctors.data ?? []} hospitals={hospitals.data ?? []} specialties={specialties.data ?? []}
          hospital={doctorHospital} setHospital={setDoctorHospital} onChanged={reloadAll} onWarnings={setWarnings}
        />
      )}
      {tab === "specialties" && <SpecialtyList rows={specialties.data ?? []} onChanged={reloadAll} onWarnings={setWarnings} />}
    </div>
  );
}

// ---------------------------------------------------------------- hospitals

function HospitalList({ rows, areas, specialties, doctors, onChanged, onWarnings, onShowDoctors }: {
  rows: Hospital[]; areas: Area[]; specialties: Specialty[]; doctors: Doctor[];
  onChanged: () => void; onWarnings: (w: string[]) => void; onShowDoctors: (id: number) => void;
}) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [area, setArea] = useState("");
  const [editing, setEditing] = useState<Hospital | "new" | null>(null);
  const shown = rows.filter((h) => (inactive || h.active) && (matches(h.name, search) || matches(h.specialties, search)) && (!area || String(h.area_id) === area));
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search name or specialty…">
        <select value={area} onChange={(e) => setArea(e.target.value)} aria-label="Area filter">
          <option value="">All areas</option>
          {areas.filter((a) => a.active).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New hospital</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Area</th><th>Beds</th><th>Phone</th><th>Specialties</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((h) => (
            <tr key={h.id} className={h.active ? "" : "inactive"}>
              <td>{h.name}{h.partner ? <span className="pill partner">Partner</span> : null}</td>
              <td>{h.area}</td><td>{h.beds_available}</td><td>{h.phone ?? <span className="muted">–</span>}</td>
              <td className="small">{h.specialties.replaceAll(",", ", ") || <span className="muted">–</span>}</td>
              <td><StatusPill active={h.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(h)}>Edit</button>
                <button onClick={() => onShowDoctors(h.id)}>Doctors ({doctors.filter((d) => d.hospital_id === h.id && d.active).length})</button>
                <ActiveToggle base="/admin/hospitals" row={h} noun="hospital" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={7} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && (
        <HospitalForm existing={editing === "new" ? null : editing} areas={areas} specialties={specialties}
          onClose={() => setEditing(null)} onSaved={(w) => { setEditing(null); onWarnings(w); onChanged(); }} />
      )}
    </>
  );
}

function HospitalForm({ existing, areas, specialties, onClose, onSaved }: {
  existing: Hospital | null; areas: Area[]; specialties: Specialty[]; onClose: () => void; onSaved: (warnings: string[]) => void;
}) {
  const [v, setV] = useState({
    name: existing?.name ?? "", area_id: existing ? String(existing.area_id) : "",
    lat: existing ? String(existing.lat) : "", lng: existing ? String(existing.lng) : "",
    beds_available: existing ? String(existing.beds_available) : "0", phone: existing?.phone ?? "", partner: !!existing?.partner,
  });
  const [chosen, setChosen] = useState<number[]>(existing?.specialty_ids ?? []);
  const [filter, setFilter] = useState("");
  const s = useSubmit(["name", "area_id", "lat", "lng", "beds_available", "phone", "specialty_ids", "partner"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const options = specialties.filter((sp) => (sp.active || chosen.includes(sp.id)) && matches(sp.name, filter));
  const toggle = (id: number) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));

  const save = async () => {
    const body = {
      name: v.name, area_id: num(v.area_id), lat: num(v.lat), lng: num(v.lng), beds_available: num(v.beds_available),
      phone: v.phone.trim() || null, partner: v.partner, specialty_ids: chosen,
    };
    const r = await s.run(() =>
      existing ? http.patch<{ warnings: string[] }>(`/admin/hospitals/${existing.id}`, body) : http.post<{ warnings: string[] }>("/admin/hospitals", body),
    );
    if (r) onSaved(r.warnings ?? []);
  };
  return (
    <FormModal title={existing ? "Edit hospital" : "New hospital"} onClose={onClose} onSubmit={save} submit={s} wide>
      <div className="two">
        <Field label="Name" error={s.fields.name}><input value={v.name} onChange={set("name")} autoFocus /></Field>
        <Field label="Area" error={s.fields.area_id}>
          <select value={v.area_id} onChange={set("area_id")}>
            <option value="">Choose…</option>
            {areas.filter((a) => a.active || String(a.id) === v.area_id).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </Field>
        <Field label="Beds available" error={s.fields.beds_available}><input value={v.beds_available} onChange={set("beds_available")} inputMode="numeric" /></Field>
        <Field label="Emergency contact phone" error={s.fields.phone}><input value={v.phone} onChange={set("phone")} inputMode="tel" placeholder="080-0000-0000" /></Field>
        <Field label="Latitude" error={s.fields.lat}><input value={v.lat} onChange={set("lat")} inputMode="decimal" /></Field>
        <Field label="Longitude" error={s.fields.lng}><input value={v.lng} onChange={set("lng")} inputMode="decimal" /></Field>
      </div>
      <div className="muted small">Click the map to place the hospital.</div>
      <LocationPicker lat={num(v.lat)} lng={num(v.lng)} onChange={(lat, lng) => setV({ ...v, lat: String(lat), lng: String(lng) })} />
      <label className="toggle inline"><input type="checkbox" checked={v.partner} onChange={(e) => setV({ ...v, partner: e.target.checked })} /> Partner hospital</label>
      <Field label={`Specialties (${chosen.length} chosen)`} error={s.fields.specialty_ids}>
        <div className="multi">
          <input type="search" placeholder="Filter specialties…" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="multi-list">
            {options.map((sp) => (
              <label key={sp.id} className="toggle inline">
                <input type="checkbox" checked={chosen.includes(sp.id)} onChange={() => toggle(sp.id)} /> {sp.name}
                {!sp.active && <span className="muted"> (inactive)</span>}
              </label>
            ))}
            {!options.length && <span className="muted small">No match. Add specialties on the Specialties tab.</span>}
          </div>
        </div>
      </Field>
    </FormModal>
  );
}

// ---------------------------------------------------------------- doctors

function DoctorList({ rows, hospitals, specialties, hospital, setHospital, onChanged, onWarnings }: {
  rows: Doctor[]; hospitals: Hospital[]; specialties: Specialty[]; hospital: string; setHospital: (v: string) => void;
  onChanged: () => void; onWarnings: (w: string[]) => void;
}) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [editing, setEditing] = useState<Doctor | "new" | null>(null);
  const shown = rows.filter((d) => (inactive || d.active) && (matches(d.name, search) || matches(d.specialty, search)) && (!hospital || String(d.hospital_id) === hospital));
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search name or specialty…">
        <select value={hospital} onChange={(e) => setHospital(e.target.value)} aria-label="Hospital filter">
          <option value="">All hospitals</option>
          {hospitals.filter((h) => h.active).map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New doctor</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Hospital</th><th>Specialty</th><th>Phone</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((d) => (
            <tr key={d.id} className={d.active ? "" : "inactive"}>
              <td>{d.name}</td><td>{d.hospital}</td><td>{d.specialty}</td><td>{d.phone ?? <span className="muted">–</span>}</td>
              <td><StatusPill active={d.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(d)}>Edit</button>
                <ActiveToggle base="/admin/doctors" row={d} noun="doctor" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={6} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && (
        <DoctorForm existing={editing === "new" ? null : editing} hospitals={hospitals} specialties={specialties} defaultHospital={hospital}
          onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />
      )}
    </>
  );
}

function DoctorForm({ existing, hospitals, specialties, defaultHospital, onClose, onSaved }: {
  existing: Doctor | null; hospitals: Hospital[]; specialties: Specialty[]; defaultHospital: string; onClose: () => void; onSaved: () => void;
}) {
  const [v, setV] = useState({
    name: existing?.name ?? "", hospital_id: existing ? String(existing.hospital_id) : defaultHospital,
    specialty_id: existing ? String(existing.specialty_id) : "", phone: existing?.phone ?? "",
  });
  const s = useSubmit(["name", "hospital_id", "specialty_id", "phone"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const save = async () => {
    const body = { name: v.name, hospital_id: num(v.hospital_id), specialty_id: num(v.specialty_id), phone: v.phone.trim() || null };
    const r = await s.run(() => (existing ? http.patch(`/admin/doctors/${existing.id}`, body) : http.post("/admin/doctors", body)));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Edit doctor" : "New doctor"} onClose={onClose} onSubmit={save} submit={s}>
      <Field label="Name" error={s.fields.name}><input value={v.name} onChange={set("name")} autoFocus /></Field>
      <Field label="Hospital" error={s.fields.hospital_id}>
        <select value={v.hospital_id} onChange={set("hospital_id")}>
          <option value="">Choose…</option>
          {hospitals.filter((h) => h.active || String(h.id) === v.hospital_id).map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select>
      </Field>
      <Field label="Specialty" error={s.fields.specialty_id}>
        <select value={v.specialty_id} onChange={set("specialty_id")}>
          <option value="">Choose…</option>
          {specialties.filter((sp) => sp.active || String(sp.id) === v.specialty_id).map((sp) => <option key={sp.id} value={sp.id}>{sp.name}</option>)}
        </select>
      </Field>
      <Field label="Phone" error={s.fields.phone}><input value={v.phone} onChange={set("phone")} inputMode="tel" /></Field>
    </FormModal>
  );
}

// ---------------------------------------------------------------- specialties

function SpecialtyList({ rows, onChanged, onWarnings }: { rows: Specialty[]; onChanged: () => void; onWarnings: (w: string[]) => void }) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [editing, setEditing] = useState<Specialty | "new" | null>(null);
  const shown = useMemo(() => rows.filter((x) => (inactive || x.active) && matches(x.name, search)), [rows, inactive, search]);
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive}>
        <button className="primary" onClick={() => setEditing("new")}>+ New specialty</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((x) => (
            <tr key={x.id} className={x.active ? "" : "inactive"}>
              <td>{x.name}</td><td><StatusPill active={x.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(x)}>Rename</button>
                <ActiveToggle base="/admin/specialties" row={x} noun="specialty" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={3} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && <SpecialtyForm existing={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />}
    </>
  );
}

function SpecialtyForm({ existing, onClose, onSaved }: { existing: Specialty | null; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(existing?.name ?? "");
  const s = useSubmit(["name"]);
  const save = async () => {
    const r = await s.run(() => (existing ? http.patch(`/admin/specialties/${existing.id}`, { name }) : http.post("/admin/specialties", { name })));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Rename specialty" : "New specialty"} onClose={onClose} onSubmit={save} submit={s}>
      <Field label="Name" error={s.fields.name}><input value={name} onChange={(e) => setName(e.target.value)} autoFocus /></Field>
    </FormModal>
  );
}
