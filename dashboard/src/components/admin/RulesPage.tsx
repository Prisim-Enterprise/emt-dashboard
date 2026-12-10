import { useEffect, useState } from "react";
import { http } from "../../api";
import type { AlertSetting, Priority, Rules } from "../../types";
import { Field, FormErrors, useHiddenErrors, useRemote, useSubmit } from "./ui";

const PRIORITIES: Priority[] = ["CRITICAL", "HIGH", "NORMAL"];
const STAFF_ROLES = ["ADMIN", "DISPATCH", "OPERATIONS", "DOCTOR", "AUDITOR"];
const ALERT_LABEL: Record<string, string> = {
  NEW_CRITICAL_SOS: "New critical SOS",
  SLA_BREACH: "SLA breach",
  NO_RESPONDER_AVAILABLE: "No responder available",
  ACCEPT_TIMEOUT: "Responder did not accept in time",
};

export function RulesPage({ refresh }: { refresh: number }) {
  const rules = useRemote<Rules>("/rules", refresh);
  const alerts = useRemote<AlertSetting[]>("/alert-settings", refresh);
  return (
    <div className="page">
      <div className="page-head"><h2>Rules and alerts</h2></div>
      {(rules.error || alerts.error) && <div className="login-msg error">{rules.error ?? alerts.error}</div>}
      {rules.data && (
        <>
          <section className="card">
            <h3>SLA targets per priority</h3>
            <p className="muted small">Minutes counted from the moment the SOS arrives. Each case is judged by the target of its own priority.</p>
            <table className="table narrow">
              <thead><tr><th>Priority</th><th>Assigned within (min)</th><th>First responder on scene within (min)</th><th /></tr></thead>
              <tbody>
                {PRIORITIES.map((p) => <SlaRow key={p} priority={p} value={rules.data!.sla[p]} onSaved={rules.reload} />)}
              </tbody>
            </table>
          </section>
          <DispatchForm value={rules.data.dispatch} onSaved={rules.reload} />
        </>
      )}
      <section className="card">
        <h3>Alerts</h3>
        <p className="muted small">Which events raise an alert and which roles receive it. These are stored now; alert delivery and escalation come with the escalation feature.</p>
        {(alerts.data ?? []).map((a) => <AlertRow key={a.alert_type} alert={a} onSaved={alerts.reload} />)}
      </section>
    </div>
  );
}

function SlaRow({ priority, value, onSaved }: { priority: Priority; value: { assign_min: number; on_scene_min: number }; onSaved: () => void }) {
  const [assign, setAssign] = useState(String(value.assign_min));
  const [scene, setScene] = useState(String(value.on_scene_min));
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["assign_min", "on_scene_min"]);
  const { ref, hidden } = useHiddenErrors<HTMLTableRowElement>(s);
  useEffect(() => { setAssign(String(value.assign_min)); setScene(String(value.on_scene_min)); }, [value.assign_min, value.on_scene_min]);
  const dirty = Number(assign) !== value.assign_min || Number(scene) !== value.on_scene_min;
  const save = async () => {
    const r = await s.run(() => http.put(`/admin/rules/sla/${priority}`, { assign_min: Number(assign), on_scene_min: Number(scene) }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <tr ref={ref}>
      <td><span className={`prio ${priority}`}>{priority}</span></td>
      <td><Field label="" error={s.fields.assign_min}><input value={assign} onChange={(e) => setAssign(e.target.value)} inputMode="decimal" aria-label={`${priority} assign minutes`} /></Field></td>
      <td><Field label="" error={s.fields.on_scene_min}><input value={scene} onChange={(e) => setScene(e.target.value)} inputMode="decimal" aria-label={`${priority} on-scene minutes`} /></Field></td>
      <td className="row-actions">
        <button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>
        {saved && <span className="good small">Saved</span>}
        <FormErrors submit={s} hidden={hidden} />
      </td>
    </tr>
  );
}

function DispatchForm({ value, onSaved }: { value: Rules["dispatch"]; onSaved: () => void }) {
  const [timeout, setTimeoutV] = useState(String(value.accept_timeout_sec));
  const [minBikes, setMinBikes] = useState(String(value.min_bikes_per_area));
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["accept_timeout_sec", "min_bikes_per_area"]);
  const { ref, hidden } = useHiddenErrors<HTMLElement>(s);
  useEffect(() => { setTimeoutV(String(value.accept_timeout_sec)); setMinBikes(String(value.min_bikes_per_area)); }, [value.accept_timeout_sec, value.min_bikes_per_area]);
  const dirty = Number(timeout) !== value.accept_timeout_sec || Number(minBikes) !== value.min_bikes_per_area;
  const save = async () => {
    const r = await s.run(() => http.put("/admin/rules/dispatch", { accept_timeout_sec: Number(timeout), min_bikes_per_area: Number(minBikes) }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <section className="card" ref={ref}>
      <h3>Dispatch rules</h3>
      <div className="two narrow">
        <Field label="Responder accept timeout (seconds)" error={s.fields.accept_timeout_sec} hint="5 to 3600">
          <input value={timeout} onChange={(e) => setTimeoutV(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label="Minimum bikes per area" error={s.fields.min_bikes_per_area} hint="Areas below this are flagged as coverage gaps">
          <input value={minBikes} onChange={(e) => setMinBikes(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <FormErrors submit={s} hidden={hidden} />
      <div className="row-actions"><button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>{saved && <span className="good small">Saved</span>}</div>
    </section>
  );
}

function AlertRow({ alert, onSaved }: { alert: AlertSetting; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(alert.enabled);
  const [roles, setRoles] = useState<string[]>(alert.roles);
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["roles", "enabled"]);
  const { ref, hidden } = useHiddenErrors<HTMLDivElement>(s);
  useEffect(() => { setEnabled(alert.enabled); setRoles(alert.roles); }, [alert]);
  const dirty = enabled !== alert.enabled || roles.slice().sort().join() !== alert.roles.slice().sort().join();
  const toggle = (r: string) => setRoles((cur) => (cur.includes(r) ? cur.filter((x) => x !== r) : [...cur, r]));
  const save = async () => {
    const r = await s.run(() => http.put(`/admin/alert-settings/${alert.alert_type}`, { enabled, roles }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <div className="alert-row" ref={ref}>
      <label className="toggle inline"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> <b>{ALERT_LABEL[alert.alert_type] ?? alert.alert_type}</b></label>
      <div className="roles">
        {STAFF_ROLES.map((r) => (
          <label key={r} className="toggle inline"><input type="checkbox" checked={roles.includes(r)} onChange={() => toggle(r)} /> {r.charAt(0) + r.slice(1).toLowerCase()}</label>
        ))}
      </div>
      <div className="row-actions">
        <button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>
        {saved && <span className="good small">Saved</span>}
      </div>
      <FormErrors submit={s} hidden={hidden} />
    </div>
  );
}
