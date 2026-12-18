import { Fragment, useEffect, useState } from "react";
import { http } from "../../api";
import { ConfirmDialog, useRemote, useSubmit } from "./ui";

interface RolePermissions {
  roles: string[];
  permissions: { key: string; group: string; label: string; health_data: boolean }[];
  granted: Record<string, string[]>;
  defaults: Record<string, string[]>;
}

const ROLE_LABEL: Record<string, string> = { DISPATCH: "Dispatch", OPERATIONS: "Operations", DOCTOR: "Doctor", AUDITOR: "Auditor" };

export function RolesPage({ refresh }: { refresh: number }) {
  const remote = useRemote<RolePermissions>("/admin/role-permissions", refresh);
  const [data, setData] = useState<RolePermissions | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [resetRole, setResetRole] = useState<string | null>(null);
  const sub = useSubmit();
  useEffect(() => { if (remote.data) setData(remote.data); }, [remote.data]);

  const toggle = async (role: string, key: string, granted: boolean) => {
    setBusy(`${role}:${key}`);
    const r = await sub.run(() => http.put<RolePermissions>(`/admin/role-permissions/${role}`, { permission: key, granted }));
    if (r) setData(r);
    setBusy(null);
  };
  const reset = async () => {
    if (!resetRole) return;
    const r = await sub.run(() => http.post<RolePermissions>(`/admin/role-permissions/${resetRole}/reset`));
    if (r) { setData(r); setResetRole(null); }
  };

  const groups = data ? [...new Set(data.permissions.map((p) => p.group))] : [];
  const changed = (role: string) => data ? data.permissions.filter((p) => data.granted[role].includes(p.key) !== data.defaults[role].includes(p.key)).length : 0;
  return (
    <div className="page">
      <div className="page-head">
        <h2>Role permissions</h2>
        <button onClick={remote.reload}>Refresh</button>
      </div>
      <p className="muted small">
        Tick what each role may do. A change is saved at once and applies to everyone with that role within a few seconds; they do not need to sign in again.
        Admin always has every permission, and only Admin can manage users and this page. A highlighted box differs from the default.
        Rows marked <span className="pill health">Health data</span> open patient information: give them only to roles that need it.
      </p>
      {(remote.error || sub.error) && <div className="login-msg error">{remote.error ?? sub.error}</div>}
      {data && (
        <section className="card">
          <table className="table roles">
            <thead>
              <tr>
                <th>Permission</th>
                <th className="role">Admin</th>
                {data.roles.map((r) => <th key={r} className="role">{ROLE_LABEL[r] ?? r}</th>)}
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <Fragment key={g}>
                  <tr className="group"><td colSpan={data.roles.length + 2}>{g}</td></tr>
                  {data.permissions.filter((p) => p.group === g).map((p) => (
                    <tr key={p.key}>
                      <td>{p.label}{p.health_data && <span className="pill health">Health data</span>}</td>
                      <td className="role always">Always</td>
                      {data.roles.map((r) => {
                        const on = data.granted[r].includes(p.key);
                        const isDefault = on === data.defaults[r].includes(p.key);
                        return (
                          <td key={r} className={`role${isDefault ? "" : " changed"}`}>
                            <input
                              type="checkbox" checked={on} disabled={busy !== null}
                              aria-label={`${ROLE_LABEL[r] ?? r}: ${p.label}`}
                              title={isDefault ? "Default" : on ? "Added by an admin" : "Removed by an admin"}
                              onChange={() => toggle(r, p.key, !on)}
                            />
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </Fragment>
              ))}
              <tr>
                <td className="muted">Changes from the default</td>
                <td />
                {data.roles.map((r) => (
                  <td key={r} className="role">
                    {changed(r) > 0 ? <button onClick={() => { sub.clear(); setResetRole(r); }}>Reset ({changed(r)})</button> : <span className="muted small">Default</span>}
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </section>
      )}
      {resetRole && (
        <ConfirmDialog
          title={`Reset ${ROLE_LABEL[resetRole] ?? resetRole} to the default permissions?`}
          message="Every change made to this role on this page is undone."
          confirmLabel="Reset"
          danger
          onConfirm={reset}
          onCancel={() => setResetRole(null)}
          error={sub.error}
          busy={sub.busy}
        />
      )}
    </div>
  );
}
