import { useState } from "react";
import { http } from "../../api";
import type { AppInstall } from "../../types";
import { ConfirmDialog, Field, FormErrors, useHiddenErrors, useRemote, useSubmit } from "./ui";

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "Never");

function KeyForm({ isSet, onSaved }: { isSet: boolean; onSaved: () => void }) {
  const [key, setKey] = useState("");
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["key"]);
  const { ref, hidden } = useHiddenErrors<HTMLElement>(s);
  const save = async () => {
    const r = await s.run(() => http.put("/admin/app/registration-key", { key }));
    if (r) { setKey(""); setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <section className="card" ref={ref}>
      <h3>Registration key</h3>
      <p className="muted small">
        The customer app sends this key once, when it is first installed, and gets its own device token back. The key is stored only as a hash and cannot be shown again.
        Changing it does not sign out installs that are already registered; it only decides who can register from now on.
      </p>
      <p>{isSet ? <span className="good">A key is set.</span> : <span className="warn">No key is set: no new install can register.</span>}</p>
      <div className="two narrow">
        <Field label={isSet ? "New registration key" : "Registration key"} error={s.fields.key} hint="At least 16 characters">
          <input type="password" autoComplete="new-password" value={key} onChange={(e) => setKey(e.target.value)} />
        </Field>
      </div>
      <FormErrors submit={s} hidden={hidden} />
      <div className="row-actions"><button className="primary" disabled={key.length < 16 || s.busy} onClick={save}>{isSet ? "Replace key" : "Set key"}</button>{saved && <span className="good small">Saved</span>}</div>
    </section>
  );
}

export function InstallsPage({ refresh }: { refresh: number }) {
  const installs = useRemote<AppInstall[]>("/admin/installs", refresh);
  const status = useRemote<{ registration_key_set: boolean }>("/admin/app", refresh);
  const [target, setTarget] = useState<AppInstall | null>(null);
  const sub = useSubmit();

  const toggle = async () => {
    if (!target) return;
    const r = await sub.run(() => http.post(`/admin/installs/${target.id}/${target.blocked ? "unblock" : "block"}`));
    if (r) { setTarget(null); installs.reload(); }
  };

  const list = installs.data ?? [];
  return (
    <div className="page">
      <div className="page-head">
        <h2>App installs</h2>
        <button onClick={installs.reload}>Refresh</button>
      </div>
      {(installs.error || status.error) && <div className="login-msg error">{installs.error ?? status.error}</div>}
      {status.data && <KeyForm isSet={status.data.registration_key_set} onSaved={status.reload} />}
      <section className="card">
        <h3>Registered installs</h3>
        <p className="muted small">
          Each install of the customer app has its own device token and can only see the emergencies it sent. Nothing about the person or phone is stored here.
          Blocking an install ends its live feed and refuses every further call from it, including a new SOS.
        </p>
        <table className="table">
          <thead><tr><th>Install</th><th>Registered</th><th>Last seen</th><th>SOS sent</th><th>Status</th><th /></tr></thead>
          <tbody>
            {list.map((i) => (
              <tr key={i.id} className={i.blocked ? "inactive" : ""}>
                <td><b>{i.name}</b></td>
                <td>{when(i.created_at)}</td>
                <td>{when(i.last_seen_at)}</td>
                <td>{i.sos_count}</td>
                <td>{i.blocked ? <span className="pill off">Blocked</span> : <span className="pill on">Active</span>}</td>
                <td className="row-actions"><button className={i.blocked ? "" : "crit"} onClick={() => { sub.clear(); setTarget(i); }}>{i.blocked ? "Unblock" : "Block"}</button></td>
              </tr>
            ))}
            {installs.data && list.length === 0 && <tr><td colSpan={6} className="muted">No install has registered yet.</td></tr>}
          </tbody>
        </table>
      </section>
      {target && (
        <ConfirmDialog
          title={`${target.blocked ? "Unblock" : "Block"} install`}
          message={target.blocked
            ? <>Unblock <b>{target.name}</b>? It can send an SOS and read its own cases again.</>
            : <>Block <b>{target.name}</b>? Every call from it is refused with 403 and its live feed is closed. Cases it already sent stay on the dashboard.</>}
          confirmLabel={target.blocked ? "Unblock" : "Block"} danger={!target.blocked} busy={sub.busy}
          error={sub.error ?? Object.values(sub.fields)[0] ?? null} onConfirm={toggle} onCancel={() => setTarget(null)}
        />
      )}
    </div>
  );
}
