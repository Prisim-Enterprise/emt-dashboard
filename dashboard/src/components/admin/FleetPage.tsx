import { useState } from "react";
import { http } from "../../api";
import { can } from "../../auth";
import type { AdminUser, Area, Me, Partner, Responder } from "../../types";
import { ActiveToggle, Field, FormModal, Modal, StatusPill, Toolbar, Warnings, matches, useRemote, useSubmit } from "./ui";
import { ResetPasswordDialog, TempPassword } from "./UsersPage";

type Tab = "vehicles" | "partners";

export function FleetPage({ me, refresh }: { me: Me; refresh: number }) {
  const [tab, setTab] = useState<Tab>("vehicles");
  const fleet = useRemote<Responder[]>("/responders?include_inactive=true", refresh);
  const areas = useRemote<Area[]>("/areas?include_inactive=true", refresh);
  const partners = useRemote<Partner[]>("/partners?include_inactive=true", refresh);
  const reloadAll = () => { fleet.reload(); areas.reload(); partners.reload(); };
  const [warnings, setWarnings] = useState<string[]>([]);
  const err = fleet.error ?? areas.error ?? partners.error;
  return (
    <div className="page">
      <div className="page-head">
        <h2>Fleet</h2>
        <div className="tabs">
          <button className={tab === "vehicles" ? "tab on" : "tab"} onClick={() => setTab("vehicles")}>Bikes and ambulances</button>
          <button className={tab === "partners" ? "tab on" : "tab"} onClick={() => setTab("partners")}>Partner network</button>
        </div>
      </div>
      <Warnings list={warnings} onDismiss={() => setWarnings([])} />
      {err && <div className="login-msg error">{err}</div>}
      {tab === "vehicles" && (
        <Vehicles rows={fleet.data ?? []} areas={areas.data ?? []} partners={partners.data ?? []} logins={can(me, "users.manage")} refresh={refresh}
          onChanged={reloadAll} onWarnings={setWarnings} />
      )}
      {tab === "partners" && <Partners rows={partners.data ?? []} fleet={fleet.data ?? []} onChanged={reloadAll} onWarnings={setWarnings} />}
    </div>
  );
}

/** How a vehicle is held: the organisation's own, rented from a vendor, or (ambulances) run by a partner. */
type VehicleClass = "OWN" | "RENTED" | "PARTNER";
const classOf = (r: Responder): VehicleClass => (r.operator === "PARTNER" ? "PARTNER" : r.ownership === "RENTED" ? "RENTED" : "OWN");
const CLASS_LABEL: Record<VehicleClass, string> = { OWN: "Own fleet", RENTED: "Rented", PARTNER: "Partner" };

/** "Ended" or "ends in N days" for a rental agreement that needs attention (within 30 days). */
function RentEnds({ day }: { day: string }) {
  const days = Math.ceil((Date.parse(`${day}T23:59:59`) - Date.now()) / 86_400_000);
  if (Number.isNaN(days) || days > 30) return null;
  return <span className={`pill ${days < 0 ? "expired" : "warnpill"}`}>{days < 0 ? "Rental ended" : days === 0 ? "Ends today" : `Ends in ${days} day${days === 1 ? "" : "s"}`}</span>;
}

function Vehicles({ rows, areas, partners, logins, refresh, onChanged, onWarnings }: {
  rows: Responder[]; areas: Area[]; partners: Partner[]; logins: boolean; refresh: number; onChanged: () => void; onWarnings: (w: string[]) => void;
}) {
  // Apps cannot sign up: the dashboard team makes each vehicle's login here and gives it to the crew.
  const users = useRemote<AdminUser[]>(logins ? "/admin/users" : null, refresh);
  const loginOf = (id: number) => (users.data ?? []).find((u) => u.role === "RESPONDER" && u.responder_id === id);
  const [making, setMaking] = useState<Responder | null>(null);
  const [secret, setSecret] = useState<{ username: string; password: string } | null>(null);
  const mSub = useSubmit(["password"]);
  const [chosen, setChosen] = useState("");
  const [resetting, setResetting] = useState<AdminUser | null>(null);
  const tooShort = chosen.length > 0 && chosen.length < 12;
  const makeLogin = async () => {
    if (!making) return;
    const r = await mSub.run(() => http.post<{ user: AdminUser; temporary_password: string }>(`/admin/responders/${making.id}/login`, chosen ? { password: chosen } : {}));
    if (r) { setSecret({ username: r.user.username, password: r.temporary_password }); setMaking(null); setChosen(""); users.reload(); }
  };
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [type, setType] = useState("");
  const [area, setArea] = useState("");
  const [klass, setKlass] = useState("");
  const [editing, setEditing] = useState<Responder | "new" | null>(null);
  const shown = rows.filter(
    (r) => (inactive || r.active) && (matches(r.code, search) || matches(r.registration_no ?? "", search) || matches(r.rented_from ?? "", search))
      && (!type || r.type === type) && (!area || String(r.area_id) === area) && (!klass || classOf(r) === klass),
  );
  const count = (k: VehicleClass) => rows.filter((r) => r.active && classOf(r) === k).length;
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search code or registration…">
        <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Type filter">
          <option value="">Bikes and ambulances</option><option value="BIKE">Bikes</option><option value="AMBULANCE">Ambulances</option>
        </select>
        <select value={area} onChange={(e) => setArea(e.target.value)} aria-label="Area filter">
          <option value="">All areas</option>
          {areas.filter((a) => a.active).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <select value={klass} onChange={(e) => setKlass(e.target.value)} aria-label="Class filter">
          <option value="">Own, rented and partner</option>
          {(["OWN", "RENTED", "PARTNER"] as VehicleClass[]).map((k) => <option key={k} value={k}>{CLASS_LABEL[k]} ({count(k)})</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New vehicle</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Code</th><th>Type</th><th>Area</th><th>Registration</th><th>Level</th><th>Class</th><th>Now</th><th>Status</th>{logins && <th>App login</th>}<th /></tr></thead>
        <tbody>
          {shown.map((r) => (
            <tr key={r.id} className={r.active ? "" : "inactive"}>
              <td><b>{r.code}</b></td>
              <td>{r.type === "BIKE" ? "Bike" : "Ambulance"}</td>
              <td>{r.area}</td>
              <td>{r.registration_no ?? <span className="muted">–</span>}</td>
              <td>{r.ambulance_level ?? <span className="muted">–</span>}</td>
              <td>
                {classOf(r) === "PARTNER" ? `Partner: ${r.partner ?? "?"}` : classOf(r) === "RENTED" ? <><span className="pill rented">Rented</span> {r.rented_from}</> : "Own fleet"}
                {classOf(r) === "RENTED" && r.rent_until && <div className="muted small">until {r.rent_until} <RentEnds day={r.rent_until} /></div>}
              </td>
              <td className="small">{r.status.toLowerCase()}{r.case_code ? ` · ${r.case_code}` : ""}</td>
              <td><StatusPill active={r.active} /></td>
              {logins && <td className="small"><AppLogin login={loginOf(r.id)} loading={!users.data} vehicleActive={!!r.active} onCreate={() => setMaking(r)} onReset={setResetting} /></td>}
              <td className="row-actions">
                <button onClick={() => setEditing(r)}>Edit</button>
                <ActiveToggle base="/admin/responders" row={r} noun={r.type === "BIKE" ? "bike" : "ambulance"} onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={logins ? 10 : 9} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">
        A new vehicle starts OFFLINE until its crew's app sets it available. A busy vehicle cannot be deactivated.
        {logins && " Bike and ambulance apps cannot sign up: create each vehicle's login here and give the username and password to its crew. Reset or block a login on the Users page."}
      </p>
      {making && (
        <Modal title="Create app login" onClose={() => { setMaking(null); setChosen(""); }}>
          <div className="form" data-testid="vehicle-login-form">
            <div>Create the {making.type === "BIKE" ? "bike" : "ambulance"} app login for <b>{making.code}</b>? Its username is <b>{making.code}</b>. Give the username and password to the crew.</div>
            <Field label="Password" error={mSub.fields.password ?? (tooShort ? "At least 12 characters" : undefined)} hint="Type the password for this login, or leave empty to have one generated. It is shown once after you create the login.">
              <input type="text" value={chosen} maxLength={256} autoComplete="off" onChange={(e) => setChosen(e.target.value)} />
            </Field>
            {mSub.error && <div className="login-msg error" role="alert">{mSub.error}</div>}
            <div className="actions">
              <button onClick={() => { setMaking(null); setChosen(""); }}>Cancel</button>
              <button className="primary" disabled={mSub.busy || tooShort} onClick={makeLogin}>{mSub.busy ? "Working…" : "Create login"}</button>
            </div>
          </div>
        </Modal>
      )}
      {resetting && <ResetPasswordDialog target={resetting} onClose={() => setResetting(null)} onDone={(x) => { setSecret(x); setResetting(null); users.reload(); }} />}
      {secret && <TempPassword username={secret.username} password={secret.password} vehicle onClose={() => setSecret(null)} />}
      {editing && (
        <VehicleForm existing={editing === "new" ? null : editing} areas={areas} partners={partners}
          onClose={() => setEditing(null)} onSaved={(w) => { setEditing(null); onWarnings(w); onChanged(); }} />
      )}
    </>
  );
}

function AppLogin({ login, loading, vehicleActive, onCreate, onReset }: { login: AdminUser | undefined; loading: boolean; vehicleActive: boolean; onCreate: () => void; onReset: (u: AdminUser) => void }) {
  if (loading) return <span className="muted">…</span>;
  if (login) return <>{login.active ? <span>{login.username}</span> : <span className="warn">{login.username} (blocked)</span>} <button onClick={() => onReset(login)}>Reset password</button></>;
  if (!vehicleActive) return <span className="muted">None</span>;
  return <button onClick={onCreate}>Create login</button>;
}

function VehicleForm({ existing, areas, partners, onClose, onSaved }: {
  existing: Responder | null; areas: Area[]; partners: Partner[]; onClose: () => void; onSaved: (warnings: string[]) => void;
}) {
  const [v, setV] = useState({
    type: existing?.type ?? "BIKE", code: existing?.code ?? "", area_id: existing ? String(existing.area_id) : "",
    registration_no: existing?.registration_no ?? "", crew_name: existing?.crew_name ?? "", contact_phone: existing?.contact_phone ?? "",
    ambulance_level: existing?.ambulance_level ?? "",
    klass: (existing ? classOf(existing) : "OWN") as VehicleClass, partner_id: existing?.partner_id ? String(existing.partner_id) : "",
    rented_from: existing?.rented_from ?? "", rent_until: existing?.rent_until ?? "",
  });
  const s = useSubmit(["code", "area_id", "registration_no", "crew_name", "contact_phone", "ambulance_level", "operator", "partner_id", "type", "ownership", "rented_from", "rent_until"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const amb = v.type === "AMBULANCE";
  const save = async () => {
    const common = { code: v.code, area_id: v.area_id ? Number(v.area_id) : undefined, registration_no: v.registration_no.trim() || null,
      crew_name: v.crew_name.trim() || null, contact_phone: v.contact_phone.trim() || null,
      ownership: v.klass === "RENTED" ? "RENTED" : "OWNED",
      ...(v.klass === "RENTED" ? { rented_from: v.rented_from.trim() || null, rent_until: v.rent_until || null } : {}) }; // owned: the server clears the rental details
    const ambFields = amb
      ? { ambulance_level: v.ambulance_level || null, operator: v.klass === "PARTNER" ? "PARTNER" : "OWN", ...(v.klass === "PARTNER" && v.partner_id ? { partner_id: Number(v.partner_id) } : {}) } // OWN: the server clears the partner itself
      : {};
    const r = await s.run(() =>
      existing
        ? http.patch<{ warnings: string[] }>(`/admin/responders/${existing.id}`, { ...common, ...ambFields })
        : http.post<{ warnings: string[] }>("/admin/responders", { type: v.type, ...common, ...ambFields }),
    );
    if (r) onSaved(r.warnings ?? []);
  };
  return (
    <FormModal title={existing ? `Edit ${existing.code}` : "New vehicle"} onClose={onClose} onSubmit={save} submit={s}>
      <div className="two">
        <Field label="Type" error={s.fields.type}>
          <select value={v.type} onChange={set("type")} disabled={!!existing}>
            <option value="BIKE">Bike</option><option value="AMBULANCE">Ambulance</option>
          </select>
        </Field>
        <Field label="Code" error={s.fields.code} hint="Letters, digits and '-', e.g. B-JAY-4 or AMB-09"><input value={v.code} onChange={set("code")} autoFocus /></Field>
        <Field label="Area" error={s.fields.area_id}>
          <select value={v.area_id} onChange={set("area_id")}>
            <option value="">Choose…</option>
            {areas.filter((a) => a.active || String(a.id) === v.area_id).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </Field>
        <Field label="Registration number" error={s.fields.registration_no}><input value={v.registration_no} onChange={set("registration_no")} placeholder="KA-01-AB-1234" /></Field>
      </div>
      <div className="two">
        <Field label="Crew name" error={s.fields.crew_name} hint="Shown to the caller while this vehicle is on its way"><input value={v.crew_name} onChange={set("crew_name")} /></Field>
        <Field label="Contact number" error={s.fields.contact_phone} hint="The caller can call this while the vehicle is on its way"><input value={v.contact_phone} onChange={set("contact_phone")} placeholder="98450 00000" /></Field>
      </div>
      <div className="two">
        <Field label="Class" error={s.fields.ownership ?? s.fields.operator} hint="Own fleet, rented from a vendor, or (ambulances) run by a partner">
          <select value={!amb && v.klass === "PARTNER" ? "OWN" : v.klass} onChange={set("klass")}>
            <option value="OWN">Own fleet</option><option value="RENTED">Rented</option>{amb && <option value="PARTNER">Partner</option>}
          </select>
        </Field>
        {v.klass === "RENTED" && <Field label="Rented from" error={s.fields.rented_from}><input value={v.rented_from} onChange={set("rented_from")} placeholder="Vendor name" /></Field>}
        {v.klass === "RENTED" && <Field label="Rented until" error={s.fields.rent_until} hint="Optional: when the rental agreement ends"><input type="date" value={v.rent_until} onChange={set("rent_until")} /></Field>}
      </div>
      {amb && (
        <div className="two">
          <Field label="Level" error={s.fields.ambulance_level}>
            <select value={v.ambulance_level} onChange={set("ambulance_level")}>
              <option value="">Choose…</option><option value="BLS">BLS (basic life support)</option><option value="ALS">ALS (advanced life support)</option>
            </select>
          </Field>
          {v.klass === "PARTNER" && (
            <Field label="Partner" error={s.fields.partner_id}>
              <select value={v.partner_id} onChange={set("partner_id")}>
                <option value="">Choose…</option>
                {partners.filter((p) => p.active || String(p.id) === v.partner_id).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </Field>
          )}
        </div>
      )}
    </FormModal>
  );
}

function Partners({ rows, fleet, onChanged, onWarnings }: { rows: Partner[]; fleet: Responder[]; onChanged: () => void; onWarnings: (w: string[]) => void }) {
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [editing, setEditing] = useState<Partner | "new" | null>(null);
  const shown = rows.filter((p) => (inactive || p.active) && matches(p.name, search));
  return (
    <>
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive}>
        <button className="primary" onClick={() => setEditing("new")}>+ New partner</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Contact</th><th>Ambulances</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((p) => (
            <tr key={p.id} className={p.active ? "" : "inactive"}>
              <td>{p.name}</td><td>{p.contact ?? <span className="muted">–</span>}</td>
              <td>{fleet.filter((r) => r.partner_id === p.id && r.active).length}</td>
              <td><StatusPill active={p.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(p)}>Edit</button>
                <ActiveToggle base="/admin/partners" row={p} noun="partner" onDone={onChanged} onWarnings={onWarnings} />
              </td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={5} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      {editing && <PartnerForm existing={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />}
    </>
  );
}

function PartnerForm({ existing, onClose, onSaved }: { existing: Partner | null; onClose: () => void; onSaved: () => void }) {
  const [v, setV] = useState({ name: existing?.name ?? "", contact: existing?.contact ?? "" });
  const s = useSubmit(["name", "contact"]);
  const save = async () => {
    const body = { name: v.name, contact: v.contact.trim() || null };
    const r = await s.run(() => (existing ? http.patch(`/admin/partners/${existing.id}`, body) : http.post("/admin/partners", body)));
    if (r) onSaved();
  };
  return (
    <FormModal title={existing ? "Edit partner" : "New partner"} onClose={onClose} onSubmit={save} submit={s}>
      <Field label="Name" error={s.fields.name}><input value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} autoFocus /></Field>
      <Field label="Contact" error={s.fields.contact}><input value={v.contact} onChange={(e) => setV({ ...v, contact: e.target.value })} /></Field>
    </FormModal>
  );
}
