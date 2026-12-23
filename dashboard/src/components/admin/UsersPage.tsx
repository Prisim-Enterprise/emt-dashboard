import { useEffect, useState } from "react";
import { blobUrl, http } from "../../api";
import type { AdminUser, Me, Priority, Role, Status } from "../../types";
import { STATUS_LABEL } from "../../format";
import { href } from "../../router";
import { ROLE_LABEL } from "../../auth";
import { ConfirmDialog, Field, FormModal, Modal, StatusPill, Toolbar, matches, useRemote, useSubmit } from "./ui";

const STAFF: Role[] = ["ADMIN", "DISPATCH", "OPERATIONS", "DOCTOR", "AUDITOR"];
const DEVICE: Role[] = ["USER_APP", "RESPONDER", "HOSPITAL"];

/** A temporary password is shown exactly once: the server never returns it again. A vehicle's app login keeps the
 *  password it is given (the team hands it to the crew); a person must choose their own at first sign-in. */
export function TempPassword({ username, password, vehicle, onClose }: { username: string; password: string; vehicle?: boolean; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(password);
      setCopied(true);
    } catch {
      /* clipboard blocked: the text is selectable below */
    }
  };
  return (
    <Modal title={vehicle ? "App login" : "Temporary password"} onClose={onClose}>
      <div className="form">
        {vehicle
          ? <div>Sign-in for the app of <b>{username}</b>: username <b>{username}</b> and this password. Give both to the crew; the app keeps using this password until you reset it.</div>
          : <div>Temporary password for <b>{username}</b>. They must choose their own at first sign-in.</div>}
        <div className="secret" data-testid="temp-password">{password}</div>
        <div className="login-msg locked"><b>This won't be shown again.</b> Copy it now and pass it on securely; if it is lost, reset the password again.</div>
        <div className="actions">
          <button onClick={copy}>{copied ? "Copied ✓" : "Copy"}</button>
          <button className="primary" onClick={onClose}>I have copied it</button>
        </div>
      </div>
    </Modal>
  );
}

/** Reset any account's password: the admin types one (12 characters or more) or leaves it empty to have one generated. */
export function ResetPasswordDialog({ target, onClose, onDone }: {
  target: AdminUser; onClose: () => void; onDone: (secret: { username: string; password: string; vehicle?: boolean }) => void;
}) {
  const [chosen, setChosen] = useState("");
  const s = useSubmit(["password"]);
  const vehicle = target.role === "RESPONDER";
  const tooShort = chosen.length > 0 && chosen.length < 12;
  const go = async () => {
    const r = await s.run(() => http.post<{ temporary_password: string }>(`/admin/users/${target.id}/reset-password`, chosen ? { password: chosen } : {}));
    if (r) onDone({ username: target.username, password: r.temporary_password, vehicle });
  };
  return (
    <Modal title="Reset password" onClose={onClose}>
      <div className="form" data-testid="reset-password-form">
        <div>
          {vehicle
            ? <>Reset the app password of <b>{target.username}</b>? The app is signed out at once and the current password stops working. Give the new password to the crew.</>
            : <>Reset the password of <b>{target.username}</b>? Their current password stops working now, and they must choose their own when they next sign in.</>}
        </div>
        <Field label="New password" error={s.fields.password ?? (tooShort ? "At least 12 characters" : undefined)} hint="Type the new password, or leave empty to have one generated. It is shown once after the reset.">
          <input type="text" value={chosen} maxLength={256} autoComplete="off" onChange={(e) => setChosen(e.target.value)} />
        </Field>
        {s.error && <div className="login-msg error" role="alert">{s.error}</div>}
        <div className="actions">
          <button onClick={onClose}>Cancel</button>
          <button className="crit" disabled={s.busy || tooShort} onClick={go}>{s.busy ? "Working…" : "Reset password"}</button>
        </div>
      </div>
    </Modal>
  );
}

export function UsersPage({ me, refresh }: { me: Me; refresh: number }) {
  const users = useRemote<AdminUser[]>("/admin/users", refresh);
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [role, setRole] = useState("");
  const [editing, setEditing] = useState<AdminUser | "new" | null>(null);
  const [toggling, setToggling] = useState<AdminUser | null>(null);
  const [resetting, setResetting] = useState<AdminUser | null>(null);
  const [secret, setSecret] = useState<{ username: string; password: string; vehicle?: boolean } | null>(null);
  const [viewing, setViewing] = useState<AdminUser | null>(null);
  const tSub = useSubmit();

  const shown = (users.data ?? []).filter(
    (u) => (inactive || u.active) && (matches(u.username, search) || matches(u.display_name, search)) && (!role || u.role === role),
  );

  const doToggle = async () => {
    if (!toggling) return;
    const r = await tSub.run(() => http.post(`/admin/users/${toggling.id}/${toggling.active ? "deactivate" : "activate"}`));
    if (r) { setToggling(null); users.reload(); }
  };

  return (
    <div className="page">
      <div className="page-head"><h2>Users</h2></div>
      {users.error && <div className="login-msg error">{users.error}</div>}
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search username or name…">
        <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role filter">
          <option value="">All roles</option>
          {STAFF.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
        </select>
        <button className="primary" onClick={() => setEditing("new")}>+ New user</button>
      </Toolbar>
      <table className="table">
        <thead><tr><th>Username</th><th>Name</th><th>Role</th><th>Last sign-in</th><th>Status</th><th /></tr></thead>
        <tbody>
          {shown.map((u) => {
            const self = u.id === me.id;
            return (
              <tr key={u.id} className={u.active ? "" : "inactive"}>
                <td><button className="link" onClick={() => setViewing(u)} title="Open details"><b>{u.username}</b></button>{self && <span className="pill partner">You</span>}</td>
                <td>{u.display_name}</td>
                <td><span className={`role-badge role-${u.role}`}>{ROLE_LABEL[u.role]}</span></td>
                <td className="small">{u.last_login_at ? new Date(u.last_login_at).toLocaleString() : <span className="muted">never</span>}</td>
                <td><StatusPill active={u.active} />{u.must_change_password && <span className="pill warnpill">Must change password</span>}</td>
                <td className="row-actions">
                  <button onClick={() => setViewing(u)}>Details</button>
                  <button onClick={() => setEditing(u)}>Edit</button>
                  {!self && <button onClick={() => setResetting(u)}>Reset password</button>}
                  {!self && <button className={u.active ? "danger" : ""} onClick={() => { tSub.clear(); setToggling(u); }}>{u.active ? "Deactivate" : "Activate"}</button>}
                </td>
              </tr>
            );
          })}
          {!shown.length && <tr><td colSpan={6} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">Your own password is changed from the menu under your name, top right. Bike and ambulance app logins are created on the Fleet page (Create login); hospital devices with the command line tool. Device accounts keep their role.</p>

      {editing && (
        <UserForm existing={editing === "new" ? null : editing} self={editing !== "new" && editing.id === me.id} onClose={() => setEditing(null)}
          onSaved={(temp) => { setEditing(null); users.reload(); if (temp) setSecret(temp); }} />
      )}
      {toggling && (
        <ConfirmDialog
          title={`${toggling.active ? "Deactivate" : "Activate"} user`}
          message={toggling.active ? <>Deactivate <b>{toggling.username}</b>? They are signed out at once and cannot sign in until activated again. Their history is kept.</> : <>Activate <b>{toggling.username}</b> again?</>}
          confirmLabel={toggling.active ? "Deactivate" : "Activate"} danger={toggling.active} busy={tSub.busy} error={tSub.error ?? Object.values(tSub.fields)[0] ?? null}
          onConfirm={doToggle} onCancel={() => setToggling(null)}
        />
      )}
      {resetting && <ResetPasswordDialog target={resetting} onClose={() => setResetting(null)} onDone={(x) => { setSecret(x); setResetting(null); users.reload(); }} />}
      {viewing && <UserProfileDialog user={viewing} onClose={() => setViewing(null)} />}
      {secret && <TempPassword username={secret.username} password={secret.password} vehicle={secret.vehicle} onClose={() => setSecret(null)} />}
    </div>
  );
}

function UserForm({ existing, self, onClose, onSaved }: {
  existing: AdminUser | null; self: boolean; onClose: () => void; onSaved: (temp?: { username: string; password: string }) => void;
}) {
  const device = !!existing && DEVICE.includes(existing.role);
  const [v, setV] = useState({
    username: existing?.username ?? "", display_name: existing?.display_name ?? "", role: (existing?.role ?? "DISPATCH") as Role, password: "",
  });
  const s = useSubmit(["username", "display_name", "role", "password"]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const save = async () => {
    if (existing) {
      // Never offer or send a role for the signed-in admin's own row or a device account.
      const body = self || device ? { display_name: v.display_name } : { display_name: v.display_name, role: v.role };
      const r = await s.run(() => http.patch(`/admin/users/${existing.id}`, body));
      if (r) onSaved();
    } else {
      const r = await s.run(() =>
        http.post<{ temporary_password?: string }>("/admin/users", {
          username: v.username, display_name: v.display_name, role: v.role, ...(v.password ? { password: v.password } : {}),
        }),
      );
      if (r) onSaved(r.temporary_password ? { username: v.username, password: r.temporary_password } : undefined);
    }
  };
  return (
    <FormModal title={existing ? `Edit ${existing.username}` : "New user"} onClose={onClose} onSubmit={save} submit={s}>
      {!existing && <Field label="Username" error={s.fields.username} hint="3 to 80 characters: letters, digits, '.', '_' or '-'"><input value={v.username} onChange={set("username")} autoFocus autoCapitalize="none" /></Field>}
      <Field label="Display name" error={s.fields.display_name}><input value={v.display_name} onChange={set("display_name")} /></Field>
      {!self && !device && (
        <Field label="Role" error={s.fields.role}>
          <select value={v.role} onChange={set("role")}>{STAFF.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}</select>
        </Field>
      )}
      {self && <div className="muted small">You cannot change your own role or deactivate yourself.</div>}
      {device && <div className="muted small">Device accounts keep their role.</div>}
      {!existing && (
        <Field label="Temporary password" error={s.fields.password} hint="Leave empty to generate one (shown once). At least 12 characters if you type one. They must change it at first sign-in.">
          <input type="text" value={v.password} onChange={set("password")} autoComplete="off" />
        </Field>
      )}
    </FormModal>
  );
}

// ---------------------------------------------------------------- profile (personal, licence, certification)

type ProfileKey =
  | "phone" | "email" | "date_of_birth" | "gender" | "blood_group" | "address" | "emergency_contact_name" | "emergency_contact_phone"
  | "employee_id" | "designation" | "joined_on" | "licence_number" | "licence_class" | "licence_expires_on"
  | "certification" | "certification_expires_on" | "notes";
interface UserProfile {
  user: AdminUser;
  vehicle: { code: string; type: "BIKE" | "AMBULANCE"; registration_no: string | null } | null;
  profile: Record<ProfileKey, string | null>;
  /** When the person added their photo in the bike or ambulance app; null: no photo. */
  photo_at: string | null;
  updated_at: string | null;
  updated_by: string | null;
}
/** The photo the rider or crew added in their app. It is fetched with the admin's sign-in, never by a public link. */
function ProfilePhoto({ userId, name, at }: { userId: number; name: string; at: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let made: string | null = null;
    let live = true;
    blobUrl(`/admin/users/${userId}/photo`)
      .then((u) => { made = u; if (live) setUrl(u); else URL.revokeObjectURL(u); })
      .catch(() => live && setFailed(true));
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [userId]);
  return (
    <div className="profile-photo">
      {url ? <img src={url} alt={`Photo of ${name}`} /> : <div className="muted small">{failed ? "Photo unavailable" : "Loading photo…"}</div>}
      <div className="muted small">Added in the app on {new Date(at).toLocaleString()}</div>
    </div>
  );
}

interface ProfileField { key: ProfileKey; label: string; kind?: "date" | "long" | "email" | "tel"; options?: string[]; expiry?: boolean }
const PROFILE_SECTIONS: { title: string; fields: ProfileField[] }[] = [
  { title: "Personal details", fields: [
    { key: "phone", label: "Phone", kind: "tel" }, { key: "email", label: "Email", kind: "email" },
    { key: "date_of_birth", label: "Date of birth", kind: "date" }, { key: "gender", label: "Gender", options: ["MALE", "FEMALE", "OTHER"] },
    { key: "blood_group", label: "Blood group", options: ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"] },
    { key: "address", label: "Address", kind: "long" },
  ] },
  { title: "Emergency contact", fields: [
    { key: "emergency_contact_name", label: "Name" }, { key: "emergency_contact_phone", label: "Phone", kind: "tel" },
  ] },
  { title: "Employment", fields: [
    { key: "employee_id", label: "Employee ID" }, { key: "designation", label: "Designation" }, { key: "joined_on", label: "Joined on", kind: "date" },
  ] },
  { title: "Driving licence", fields: [
    { key: "licence_number", label: "Licence number" }, { key: "licence_class", label: "Class", },
    { key: "licence_expires_on", label: "Valid until", kind: "date", expiry: true },
  ] },
  { title: "Certification", fields: [
    { key: "certification", label: "Certificate / registration" }, { key: "certification_expires_on", label: "Valid until", kind: "date", expiry: true },
  ] },
  { title: "Notes", fields: [{ key: "notes", label: "Notes", kind: "long" }] },
];
const ALL_PROFILE_KEYS = PROFILE_SECTIONS.flatMap((s) => s.fields.map((f) => f.key));
const nice = (s: string) => s[0] + s.slice(1).toLowerCase();

/** "Expired" or "expires in N days" next to a licence or certificate date that needs attention (within 60 days). */
function Expiry({ day }: { day: string }) {
  const days = Math.ceil((Date.parse(`${day}T23:59:59`) - Date.now()) / 86_400_000);
  if (Number.isNaN(days) || days > 60) return null;
  return <span className={`pill ${days < 0 ? "expired" : "warnpill"}`}>{days < 0 ? "Expired" : days === 0 ? "Expires today" : `Expires in ${days} day${days === 1 ? "" : "s"}`}</span>;
}

interface AttendedRequest {
  case_id: number; code: string; priority: Priority; status: Status; area: string | null;
  first_at: string; last_at: string;
  steps: { at: string; from_status: Status | null; to_status: Status; kind: string | null }[];
}
const IST = "Asia/Kolkata";
const dayOf = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { timeZone: IST, weekday: "short", day: "2-digit", month: "short", year: "numeric" });
const timeOf = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { timeZone: IST, hour: "2-digit", minute: "2-digit", hour12: true });
const STEP_KIND: Record<string, string> = { CLINICAL: "Patient details recorded", DOCTOR_DECISION: "Doctor's decision", DOCTOR_TIMEOUT: "Forwarded to dispatch", PRIORITY_RAISED: "Priority raised", ADDITIONAL_CALLER: "Another caller added" };
const stepLabel = (s: AttendedRequest["steps"][number]) =>
  (s.kind && (STEP_KIND[s.kind] ?? nice(s.kind.replace(/_/g, " ")))) || (s.from_status === s.to_status ? "Updated" : STATUS_LABEL[s.to_status] ?? s.to_status);

/** Which requests this account attended, with the day and time of every step it took (India time). */
function RequestsAttended({ userId }: { userId: number }) {
  const remote = useRemote<{ actor: string; items: AttendedRequest[] }>(`/admin/users/${userId}/requests`);
  const items = remote.data?.items;
  return (
    <section>
      <h3>Requests attended{items ? ` (${items.length})` : ""}</h3>
      {remote.error && <div className="login-msg error">{remote.error}</div>}
      {!items && !remote.error && <p className="muted">Loading…</p>}
      {items && !items.length && <p className="muted">This account has not worked on any request yet.</p>}
      {items && items.length > 0 && (
        <table className="table attended">
          <thead><tr><th>Request</th><th>Day</th><th>What they did, and when</th><th>Now</th></tr></thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.case_id}>
                <td><a href={href("case", String(r.case_id))}><b>{r.code}</b></a><div className="muted small">{r.area ?? "–"} · {nice(r.priority)}</div></td>
                <td className="small">{dayOf(r.first_at)}{dayOf(r.last_at) !== dayOf(r.first_at) && <><br />to {dayOf(r.last_at)}</>}</td>
                <td className="small">{r.steps.map((s, i) => <div key={i}><b>{timeOf(s.at)}</b> {stepLabel(s)}</div>)}</td>
                <td className="small">{STATUS_LABEL[r.status] ?? r.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {items && items.length > 0 && <p className="muted small">Times are India time. The newest 100 requests are shown.</p>}
    </section>
  );
}

/** One user's account, personal, employment, licence and certification details. Admins fill these in; nobody else sees them. */
function UserProfileDialog({ user, onClose }: { user: AdminUser; onClose: () => void }) {
  const [reload, setReload] = useState(0);
  const remote = useRemote<UserProfile>(`/admin/users/${user.id}/profile`, reload);
  const [draft, setDraft] = useState<Record<ProfileKey, string> | null>(null);
  const s = useSubmit(ALL_PROFILE_KEYS);
  const p = remote.data;

  const startEdit = () => {
    if (!p) return;
    s.clear();
    setDraft(Object.fromEntries(ALL_PROFILE_KEYS.map((k) => [k, p.profile[k] ?? ""])) as Record<ProfileKey, string>);
  };
  const save = async () => {
    if (!draft || !p) return;
    const changed = Object.fromEntries(ALL_PROFILE_KEYS.filter((k) => draft[k].trim() !== (p.profile[k] ?? "")).map((k) => [k, draft[k]]));
    if (!Object.keys(changed).length) { setDraft(null); return; }
    const r = await s.run(() => http.put(`/admin/users/${user.id}/profile`, changed));
    if (r) { setDraft(null); setReload((n) => n + 1); }
  };

  const input = (f: ProfileField) => {
    const value = draft![f.key];
    const on = (e: { target: { value: string } }) => setDraft({ ...draft!, [f.key]: e.target.value });
    if (f.options) return <select value={value} onChange={on}><option value="">Not set</option>{f.options.map((o) => <option key={o} value={o}>{f.key === "gender" ? nice(o) : o}</option>)}</select>;
    if (f.kind === "long") return <textarea rows={2} value={value} onChange={on} maxLength={f.key === "notes" ? 1000 : 400} />;
    return <input type={f.kind === "date" ? "date" : f.kind === "email" ? "email" : "text"} inputMode={f.kind === "tel" ? "tel" : undefined} value={value} onChange={on} />;
  };

  return (
    <Modal title={user.display_name} onClose={onClose} wide>
      {remote.error && <div className="login-msg error">{remote.error}</div>}
      {!p && !remote.error && <p className="muted">Loading…</p>}
      {p && (
        <div className="profile">
          <section>
            <h3>Account</h3>
            {p.photo_at && <ProfilePhoto key={p.photo_at} userId={p.user.id} name={p.user.display_name} at={p.photo_at} />}
            <dl className="facts">
              <div><dt>Username</dt><dd><b>{p.user.username}</b></dd></div>
              <div><dt>Role</dt><dd><span className={`role-badge role-${p.user.role}`}>{ROLE_LABEL[p.user.role]}</span> <StatusPill active={p.user.active} /></dd></div>
              {p.vehicle && <div><dt>{p.vehicle.type === "BIKE" ? "Bike" : "Ambulance"}</dt><dd>{p.vehicle.code}{p.vehicle.registration_no ? ` · ${p.vehicle.registration_no}` : ""}</dd></div>}
              <div><dt>Created</dt><dd>{new Date(p.user.created_at).toLocaleDateString()}</dd></div>
              <div><dt>Last sign-in</dt><dd>{p.user.last_login_at ? new Date(p.user.last_login_at).toLocaleString() : "Never"}</dd></div>
            </dl>
          </section>
          {PROFILE_SECTIONS.map((sec) => (
            <section key={sec.title}>
              <h3>{sec.title}</h3>
              {draft ? (
                <div className="two">
                  {sec.fields.map((f) => <Field key={f.key} label={f.label} error={s.fields[f.key]}>{input(f)}</Field>)}
                </div>
              ) : (
                <dl className="facts">
                  {sec.fields.map((f) => {
                    const v = p.profile[f.key];
                    return (
                      <div key={f.key}>
                        <dt>{f.label}</dt>
                        <dd>{v ? <>{f.key === "gender" ? nice(v) : v}{f.expiry && <> <Expiry day={v} /></>}</> : <span className="muted">Not entered</span>}</dd>
                      </div>
                    );
                  })}
                </dl>
              )}
            </section>
          ))}
          {!draft && <RequestsAttended userId={user.id} />}
          {s.error && <div className="login-msg error">{s.error}</div>}
          {!draft && p.updated_at && <p className="muted small">Details last changed {new Date(p.updated_at).toLocaleString()} by {p.updated_by}.</p>}
          <div className="actions">
            {draft ? (
              <>
                <button onClick={() => setDraft(null)} disabled={s.busy}>Cancel</button>
                <button className="primary" onClick={save} disabled={s.busy}>{s.busy ? "Saving…" : "Save details"}</button>
              </>
            ) : (
              <>
                <button onClick={onClose}>Close</button>
                <button className="primary" onClick={startEdit}>Edit details</button>
              </>
            )}
          </div>
        </div>
      )}
    </Modal>
  );
}
