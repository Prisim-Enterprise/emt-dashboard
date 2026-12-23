import { useState } from "react";
import { http } from "../../api";
import type { CrewRole, CrewShift, IdType, Readiness, Responder, Rider } from "../../types";
import { ActiveToggle, Field, FormModal, ProfilePhoto, StatusPill, Toolbar, Warnings, matches, useRemote, useSubmit } from "./ui";

const ROLE_LABEL: Record<CrewRole, string> = { RIDER: "Bike rider", DRIVER: "Ambulance driver", PARAMEDIC: "Paramedic" };
const READINESS_LABEL: Record<Readiness, string> = { READY: "Ready", READY_WITH_WARNINGS: "Ready with warnings", NOT_READY: "Not ready" };
const ID_LABEL: Record<IdType, string> = { AADHAAR: "Aadhaar", PAN: "PAN card", VOTER_ID: "Voter ID", PASSPORT: "Passport" };
const ID_HINT: Record<IdType, string> = { AADHAAR: "The last 4 digits only", PAN: "Like ABCDE1234F", VOTER_ID: "Like ABC1234567", PASSPORT: "Like A1234567" };
const vehicleType = (role: CrewRole) => (role === "RIDER" ? "BIKE" : "AMBULANCE");

export function RidersPage({ refresh }: { refresh: number }) {
  const riders = useRemote<Rider[]>("/admin/riders", refresh);
  const fleet = useRemote<Responder[]>("/responders", refresh);
  const shifts = useRemote<CrewShift[]>("/crew/shifts?open_only=true", refresh);
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [editing, setEditing] = useState<Rider | "new" | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);

  const onDuty = new Map((shifts.data ?? []).map((s) => [s.rider_id, s]));
  const shown = (riders.data ?? []).filter(
    (r) => (inactive || r.active) && [r.name, r.phone, r.responder_code, ROLE_LABEL[r.crew_role]].some((t) => matches(t, search)),
  );
  return (
    <div className="page">
      <div className="page-head"><h2>Riders and crew</h2></div>
      {(riders.error || fleet.error) && <div className="login-msg error">{riders.error ?? fleet.error}</div>}
      <Warnings list={warnings} onDismiss={() => setWarnings([])} />
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search name, phone, vehicle or role…">
        <button className="primary" onClick={() => setEditing("new")}>+ New person</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Name</th><th>Role</th><th>Mobile</th><th>Vehicle</th><th>Details</th><th>On duty</th><th>Last sign-in</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((r) => (
            <tr key={r.id} className={r.active ? "" : "inactive"}>
              <td><b>{r.name}</b></td>
              <td>{ROLE_LABEL[r.crew_role]}</td>
              <td>{r.phone}</td>
              <td>{r.responder_code}{r.user_id === null && <span className="pill warnpill">No app account</span>}</td>
              <td className="small">{r.missing_details.length ? <span className="pill warnpill">Missing: {r.missing_details.join(", ")}</span> : "Complete"}</td>
              <td className="small"><Duty role={r.crew_role} shift={onDuty.get(r.id)} /></td>
              <td className="small">{r.last_login_at ? new Date(r.last_login_at).toLocaleString() : <span className="muted">never</span>}</td>
              <td><StatusPill active={r.active} /></td>
              <td className="row-actions">
                <button onClick={() => setEditing(r)}>Edit</button>
                <ActiveToggle base="/admin/riders" row={r} noun="person" onDone={riders.reload} onWarnings={setWarnings} />
              </td>
            </tr>
          ))}
          {riders.data && !shown.length && <tr><td colSpan={9} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">
        Each person signs in to their app with a code sent to their mobile, and then works as the vehicle chosen here: a bike rider on a bike, an
        ambulance driver or paramedic on an ambulance. Several people may share a vehicle. Deactivating someone, or moving them to another vehicle,
        signs them out at once and ends their shift. Ambulance crew go on duty in the app and must pass the vehicle check before the ambulance can
        take cases. Nobody can check in or go online until their ID proof and, for riders and drivers, a valid driving licence are entered here.
      </p>
      {editing && (
        <RiderForm
          existing={editing === "new" ? null : editing}
          fleet={fleet.data ?? []}
          onClose={() => setEditing(null)}
          onSaved={(w) => { setEditing(null); setWarnings(w); riders.reload(); shifts.reload(); }}
        />
      )}
    </div>
  );
}

function Duty({ role, shift }: { role: CrewRole; shift: CrewShift | undefined }) {
  if (role === "RIDER") return <span className="muted">—</span>;
  if (!shift) return <span className="muted">Off duty</span>;
  const since = new Date(shift.started_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const check = shift.checklist;
  return (
    <>
      Since {since} ·{" "}
      {check ? (
        <span className={check.readiness === "NOT_READY" ? "pill warnpill" : ""} title={check.problems.join(", ")}>
          {READINESS_LABEL[check.readiness]}{check.problems.length > 0 && ` (${check.problems.join(", ")})`}
        </span>
      ) : (
        <span className="pill warnpill">No vehicle check yet</span>
      )}
    </>
  );
}

function RiderForm({ existing, fleet, onClose, onSaved }: {
  existing: Rider | null; fleet: Responder[]; onClose: () => void; onSaved: (warnings: string[]) => void;
}) {
  const [v, setV] = useState({
    name: existing?.name ?? "", phone: existing?.phone ?? "", responder_id: String(existing?.responder_id ?? ""),
    crew_role: (existing?.crew_role ?? "RIDER") as CrewRole,
    id_type: existing?.id_type ?? "", id_number: existing?.id_number ?? "", licence_no: existing?.licence_no ?? "", licence_expiry: existing?.licence_expiry ?? "",
  });
  const s = useSubmit(["id_type", "id_number", "licence_no", "licence_expiry", "name", "phone", "responder_id", "crew_role"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const vehicles = fleet.filter((b) => b.type === vehicleType(v.crew_role));
  const setRole = (e: { target: { value: string } }) => {
    const role = e.target.value as CrewRole;
    // A bike rider cannot keep an ambulance, nor the other way round: choose again.
    const keep = fleet.some((b) => String(b.id) === v.responder_id && b.type === vehicleType(role));
    setV({ ...v, crew_role: role, responder_id: keep ? v.responder_id : "" });
  };
  const save = async () => {
    const body = {
      name: v.name, phone: v.phone, responder_id: Number(v.responder_id), crew_role: v.crew_role,
      id_type: v.id_type || null, id_number: v.id_number || null, licence_no: v.licence_no || null, licence_expiry: v.licence_expiry || null,
    };
    const r = await s.run(() =>
      existing ? http.patch<{ warnings: string[] }>(`/admin/riders/${existing.id}`, body) : http.post<{ warnings: string[] }>("/admin/riders", body),
    );
    if (r) onSaved(r.warnings);
  };
  const moving = existing && v.responder_id !== String(existing.responder_id);
  const noun = v.crew_role === "RIDER" ? "bike" : "ambulance";
  return (
    <FormModal title={existing ? `Edit ${existing.name}` : "New person"} onClose={onClose} onSubmit={save} submit={s} wide>
      {existing?.photo_at && <ProfilePhoto key={existing.photo_at} path={`/admin/riders/${existing.id}/photo`} name={existing.name} at={existing.photo_at} />}
      <Field label="Name" error={s.fields.name}><input value={v.name} onChange={set("name")} required autoFocus /></Field>
      <Field label="Mobile number" error={s.fields.phone} hint="Sign-in codes are sent here"><input type="tel" value={v.phone} onChange={set("phone")} required /></Field>
      <Field label="Role" error={s.fields.crew_role}>
        <select value={v.crew_role} onChange={setRole}>
          {(Object.keys(ROLE_LABEL) as CrewRole[]).map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
        </select>
      </Field>
      <Field label={noun === "bike" ? "Bike" : "Ambulance"} error={s.fields.responder_id}>
        <select value={v.responder_id} onChange={set("responder_id")} required>
          <option value="">Choose a {noun}…</option>
          {existing && v.responder_id === String(existing.responder_id) && !vehicles.some((b) => b.id === existing.responder_id) && (
            <option value={existing.responder_id}>{existing.responder_code}</option>
          )}
          {vehicles.map((b) => <option key={b.id} value={b.id}>{b.code}</option>)}
        </select>
      </Field>
      <div className="two">
        <Field label="ID proof" error={s.fields.id_type}>
          <select value={v.id_type} onChange={(e) => setV({ ...v, id_type: e.target.value, id_number: "" })}>
            <option value="">Not given yet</option>
            {(Object.keys(ID_LABEL) as IdType[]).map((t) => <option key={t} value={t}>{ID_LABEL[t]}</option>)}
          </select>
        </Field>
        <Field label="ID number" error={s.fields.id_number} hint={v.id_type ? ID_HINT[v.id_type as IdType] : undefined}>
          <input value={v.id_number} onChange={set("id_number")} disabled={!v.id_type} required={!!v.id_type} autoComplete="off" />
        </Field>
        <Field label="Driving licence number" error={s.fields.licence_no} hint={v.crew_role === "PARAMEDIC" ? "Not needed for a paramedic" : undefined}>
          <input value={v.licence_no} onChange={set("licence_no")} autoComplete="off" />
        </Field>
        <Field label="Licence valid until" error={s.fields.licence_expiry}>
          <input type="date" value={v.licence_expiry} onChange={set("licence_expiry")} required={!!v.licence_no} />
        </Field>
      </div>
      {moving && <div className="login-msg locked">Saving signs {existing.name} out of {existing.responder_code} at once, even during a case.</div>}
    </FormModal>
  );
}
