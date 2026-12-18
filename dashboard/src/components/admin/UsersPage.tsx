import { useState } from "react";
import { http } from "../../api";
import type { AdminUser, Me, Role } from "../../types";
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

export function UsersPage({ me, refresh }: { me: Me; refresh: number }) {
  const users = useRemote<AdminUser[]>("/admin/users", refresh);
  const [search, setSearch] = useState("");
  const [inactive, setInactive] = useState(false);
  const [role, setRole] = useState("");
  const [editing, setEditing] = useState<AdminUser | "new" | null>(null);
  const [toggling, setToggling] = useState<AdminUser | null>(null);
  const [resetting, setResetting] = useState<AdminUser | null>(null);
  const [secret, setSecret] = useState<{ username: string; password: string; vehicle?: boolean } | null>(null);
  const tSub = useSubmit();
  const rSub = useSubmit();

  const shown = (users.data ?? []).filter(
    (u) => (inactive || u.active) && (matches(u.username, search) || matches(u.display_name, search)) && (!role || u.role === role),
  );

  const doToggle = async () => {
    if (!toggling) return;
    const r = await tSub.run(() => http.post(`/admin/users/${toggling.id}/${toggling.active ? "deactivate" : "activate"}`));
    if (r) { setToggling(null); users.reload(); }
  };
  const doReset = async () => {
    if (!resetting) return;
    const r = await rSub.run(() => http.post<{ temporary_password: string }>(`/admin/users/${resetting.id}/reset-password`));
    if (r) { setSecret({ username: resetting.username, password: r.temporary_password, vehicle: resetting.role === "RESPONDER" }); setResetting(null); users.reload(); }
  };

  return (
    <div className="page">
      <div className="page-head"><h2>Users</h2></div>
      {users.error && <div className="login-msg error">{users.error}</div>}
      <Toolbar search={search} onSearch={setSearch} showInactive={inactive} onShowInactive={setInactive} placeholder="Search username or name…">
        <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role filter">
          <option value="">All roles</option>
          {[...STAFF, ...DEVICE].map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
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
                <td><b>{u.username}</b>{self && <span className="pill partner">You</span>}</td>
                <td>{u.display_name}</td>
                <td><span className={`role-badge role-${u.role}`}>{ROLE_LABEL[u.role]}</span></td>
                <td className="small">{u.last_login_at ? new Date(u.last_login_at).toLocaleString() : <span className="muted">never</span>}</td>
                <td><StatusPill active={u.active} />{u.must_change_password && <span className="pill warnpill">Must change password</span>}</td>
                <td className="row-actions">
                  <button onClick={() => setEditing(u)}>Edit</button>
                  {!self && <button onClick={() => { rSub.clear(); setResetting(u); }}>Reset password</button>}
                  {!self && <button className={u.active ? "danger" : ""} onClick={() => { tSub.clear(); setToggling(u); }}>{u.active ? "Deactivate" : "Activate"}</button>}
                </td>
              </tr>
            );
          })}
          {!shown.length && <tr><td colSpan={6} className="muted">Nothing to show.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">Bike and ambulance app logins are created on the Fleet page (Create login); hospital devices with the command line tool. Device accounts keep their role.</p>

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
      {resetting && (
        <ConfirmDialog
          title="Reset password" confirmLabel="Reset password" danger busy={rSub.busy} error={rSub.error ?? Object.values(rSub.fields)[0] ?? null} onConfirm={doReset} onCancel={() => setResetting(null)}
          message={resetting.role === "RESPONDER"
            ? <>Reset the app password of <b>{resetting.username}</b>? The app is signed out at once and the current password stops working. You will get a new password to give the crew.</>
            : <>Reset the password of <b>{resetting.username}</b>? Their current password stops working now. You will get a temporary password to pass on, and they must change it when they sign in.</>}
        />
      )}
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
